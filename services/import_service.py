import json
import logging
import re
import secrets
import os
import threading
import time
import urllib.robotparser
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from flask import current_app

from extensions import db
from models.question import Question
from models.source import DataSource, ImportTask, ImportTaskItem, UploadedFile
from services.adapters.base import ZujuanAdapter, assert_safe_public_url, get_adapter
from services.document_parser import parse_file_bytes
from services.question_service import upsert_question
from services.security import clean_html, plain_multiline
from services.storage_service import fetch_remote_bytes, save_bytes

logger = logging.getLogger(__name__)

_active_tasks = set()
_active_lock = threading.Lock()
_robots_cache = {}
_robots_lock = threading.Lock()

MAX_ITEMS_PER_TASK = 120


def _now():
    return datetime.now(timezone.utc)


_thread_local = threading.local()


def _http_session():
    """线程内复用持久 requests.Session 连接池（keep-alive 复用 TCP/TLS，加速批量页面抓取）。"""
    s = getattr(_thread_local, "http_session", None)
    if s is not None:
        return s
    from requests.adapters import HTTPAdapter

    s = requests.Session()
    s.headers.update({
        "User-Agent": "ChemistryQuestionPlatform/1.0 (educational question management; respects robots.txt)",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Connection": "keep-alive",
    })
    adapter = HTTPAdapter(pool_connections=16, pool_maxsize=32, max_retries=1)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    _thread_local.http_session = s
    return s


def check_robots_allowed(url: str) -> bool:
    parsed = urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    host_key = robots_url
    now = time.time()
    with _robots_lock:
        cached = _robots_cache.get(host_key)
        if cached and now - cached[0] < 3600:
            rp = cached[1]
        else:
            rp = urllib.robotparser.RobotFileParser()
            try:
                resp = requests.get(robots_url, headers={"User-Agent": "ChemistryQuestionPlatform/1.0"}, timeout=8)
                if resp.status_code == 200:
                    rp.parse(resp.text.splitlines())
                elif resp.status_code in (401, 403):
                    rp.disallow_all = True
                else:
                    rp.allow_all = True
            except requests.RequestException:
                rp.allow_all = True
            _robots_cache[host_key] = (now, rp)
    return rp.can_fetch("ChemistryQuestionPlatform", url)


def fetch_public_html(url: str, source: DataSource | None, task: ImportTask) -> str:
    cfg = task.config or {}
    allowed = cfg.get("allowed_domains") or []
    if not allowed and source and source.url:
        src_host = urlparse(source.url).hostname
        if src_host:
            allowed = [src_host]
    assert_safe_public_url(url, allowed_domains=allowed or None)
    if not check_robots_allowed(url):
        raise PermissionError(f"目标网站 robots.txt 不允许自动抓取该路径：{url}")

    # 数据源频率限制（跨任务持久生效）
    min_interval = max(5, int((source.min_interval_seconds if source else None) or cfg.get("interval_seconds") or 5))
    if source and source.last_collected_at:
        last = source.last_collected_at
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        elapsed = (datetime.now(timezone.utc) - last).total_seconds()
        if elapsed < min_interval:
            time.sleep(min(min_interval - elapsed, 30))

    resp = None
    with _http_session() as session:
        try:
            with session.get(url, timeout=(10, 20), stream=True, allow_redirects=True, max_redirects=3) as r:
                final_url = r.url
                if final_url and urlparse(final_url).netloc != urlparse(url).netloc:
                    assert_safe_public_url(final_url, allowed_domains=None)
                if r.status_code in (401, 403):
                    raise PermissionError(f"HTTP {r.status_code}：目标页面拒绝未授权访问，已停止（不绕过登录或反爬）。")
                if r.status_code == 429:
                    raise RuntimeError("HTTP 429 请求过于频繁，建议调大采集间隔并稍后重试")
                r.raise_for_status()
                chunks = []
                total = 0
                for chunk in r.iter_content(65536):
                    total += len(chunk)
                    if total > 10 * 1024 * 1024:
                        raise ValueError("网页 HTML 超过 10MB 上限，已停止读取")
                    chunks.append(chunk)
                raw = b"".join(chunks)
                encoding = r.encoding or r.apparent_encoding or "utf-8"
                try:
                    html = raw.decode(encoding, errors="replace")
                except LookupError:
                    html = raw.decode("utf-8", errors="replace")
        finally:
            if source:
                source.last_collected_at = _now()
                db.session.commit()
    return html


def _localize_images_in_html(html: str, enabled: bool) -> tuple[str, list[str]]:
    if not html:
        return "", []
    soup = BeautifulSoup(html, "html.parser")
    found_urls = []
    for img in soup.find_all("img"):
        src = (img.get("src") or "").strip()
        if not src or src.startswith("data:"):
            continue
        found_urls.append(src)
        if enabled and src.startswith(("http://", "https://")):
            try:
                data = fetch_remote_bytes(src, timeout=15, max_bytes=10 * 1024 * 1024)
                ext = Path(urlparse(src).path).suffix.lower()[:8]
                if ext not in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
                    ext = ".png"
                _, local_url, _ = save_bytes(data, f"question_img{ext}", prefix="question-images")
                img["src"] = local_url
            except Exception as exc:
                logger.warning("图片保存失败，保留原图链接 %s: %s", src[:80], exc)
    return clean_html(str(soup)), found_urls


def _process_one_question(qdata: dict, task: ImportTask, user_id=None) -> tuple[bool, Question]:
    """单条题目入库，返回 (是否新建成功, 题目对象)。重复返回 (False, 已有题)。"""
    cfg = task.config or {}
    merged = dict(qdata)
    # 表单默认值（只在解析器未给值或用户强制覆盖时填入）
    for key in ("grade", "difficulty", "year", "region", "source_type"):
        override_key = f"default_{key}"
        if cfg.get(override_key):
            merged[key] = cfg[override_key]
        elif cfg.get(key) and not merged.get(key):
            merged[key] = cfg[key]
    if not merged.get("source_name") or merged.get("source_name") in ("HTML导入", "用户导入"):
        merged["source_name"] = cfg.get("source_name") or (task.data_source.name if task.data_source else "批量导入")
    if merged.get("grade") in (None, "") and "grade" not in merged:
        merged["grade"] = "高三"
    merged.setdefault("license_note", "批量导入内容仅作草稿，审核时须确认授权与内容准确性")
    merged.setdefault("authorization_status", cfg.get("authorization_status") or "待审核确认")
    localize = bool(cfg.get("localize_images", True))

    merged["content"], imgs1 = _localize_images_in_html(str(merged.get("content") or ""), localize)
    ans_html = str(merged.get("answer") or "")
    ans_html, _ = _localize_images_in_html(ans_html, localize)
    if not ans_html and merged.get("answer_images"):
        ans_html = "<p><strong>来源页答案图片：</strong></p>" + "".join(f'<p><img src="{u}" alt="答案图片"></p>' for u in merged["answer_images"])
    merged["answer"] = ans_html
    merged["analysis"], _ = _localize_images_in_html(str(merged.get("analysis") or ""), localize)
    merged["images"] = list(dict.fromkeys(list(merged.get("images") or []) + imgs1))

    question, created, is_dup = upsert_question(merged, user_id=user_id, default_audit="pending", allow_duplicate=False)
    return (created and not is_dup), question


def _refresh_task_counters(task: ImportTask):
    items = task.items.all()
    task.total_count = len(items)
    non_pending = sum(1 for it in items if it.status not in ("pending", "running"))
    task.processed_count = non_pending
    task.failed_count = sum(1 for it in items if it.status == "failed")
    success_items = [it for it in items if it.status == "success"]
    task.success_count = sum(int((it.payload or {}).get("_imported_count", 1)) for it in success_items)
    dup_items = [it for it in items if it.status in ("duplicate", "success")]
    dup_total = sum(int((it.payload or {}).get("_dup_count", 0)) for it in dup_items)
    # success 条目里也可能包含一部分重复题
    task.duplicate_count = sum(int((it.payload or {}).get("_dup_count", 0)) for it in items)


def process_pending_items(task_id: int, batch_size: int = 5, browser_fetcher=None, app=None) -> dict:
    """处理一批待办项；供后台线程或服务端单步推进共同调用。"""
    task = db.session.get(ImportTask, task_id)
    if not task or task.status not in ("running",):
        return {"processed": 0, "status": task.status if task else "missing"}

    app = app or current_app
    adapter_name = task.data_source.adapter if task.data_source else "generic"
    adapter_cfg = dict(task.data_source.config or {}) if task.data_source else {}
    adapter_cfg["subject_code"] = adapter_cfg.get("subject_code", "gzhx")

    items = task.items.filter(ImportTaskItem.status.in_(["pending"])).order_by(ImportTaskItem.sequence.asc()).limit(batch_size).all()
    done_count = 0
    is_url_task = task.task_type == "url"
    if not is_url_task and items:
        # 非 URL 批量文件任务：整批一次标记 running 提交，减少数据库往返次数
        for it in items:
            it.status = "running"
        task.current_item = (items[0].label or "")[:300]
        db.session.commit()

    for pos, item in enumerate(items):
        if is_url_task or pos % 5 == 0:
            db.session.refresh(task)
        if task.status != "running":
            break
        if item.status != "running":
            item.status = "running"
        task.current_item = (item.label or "")[:300]
        if is_url_task:
            db.session.commit()

        try:
            payload = dict(item.payload or {})
            if task.task_type == "url":
                url = payload["url"]
                if task.fetch_method == "browser_local":
                    if browser_fetcher is None:
                        raise RuntimeError("浏览器采集器未初始化")
                    html = browser_fetcher.fetch_html(url)
                else:
                    html = fetch_public_html(url, task.data_source, task)
                adapter = get_adapter(adapter_name, adapter_cfg)
                parsed_page = adapter.parse_html(html, base_url=url)
                if parsed_page.blocked_reason:
                    raise PermissionError(parsed_page.blocked_reason)
                q_list = parsed_page.questions
                if not q_list:
                    warn = "；".join(parsed_page.warnings)
                    raise ValueError(f"页面未解析到题目。{warn or '页面可能需要登录、采用动态渲染或 CSS 选择器需要调整。'}")
                imported_n = 0
                dup_n = 0
                last_qid = ""
                last_any_qid = ""
                with db.session.begin_nested():
                    for qd in q_list[:int(task.config.get("per_page_question_limit", 40))]:
                        ok_new, q_obj = _process_one_question(qd, task, task.user_id)
                        last_any_qid = q_obj.question_id
                        if ok_new:
                            imported_n += 1
                            last_qid = q_obj.question_id
                        else:
                            dup_n += 1
                payload["_imported_count"] = imported_n
                payload["_dup_count"] = dup_n
                item.payload = payload
                if imported_n == 0 and dup_n > 0:
                    item.status = "duplicate"
                    item.result_question_id = last_any_qid
                    item.error_message = f"全部为重复题（跳过 {dup_n} 道），已自动去重"
                else:
                    item.status = "success"
                    item.result_question_id = last_qid
                    item.error_message = f"入库 {imported_n} 道" + (f"，去重跳过 {dup_n} 道" if dup_n else "") + ("；" + "；".join(parsed_page.warnings[:2]) if parsed_page.warnings else "")
            else:
                qd = payload.get("question_data") or {}
                ok_new, q_obj = _process_one_question(qd, task, task.user_id)
                payload["_imported_count"] = 1 if ok_new else 0
                payload["_dup_count"] = 0 if ok_new else 1
                item.payload = payload
                item.status = "success" if ok_new else "duplicate"
                item.result_question_id = q_obj.question_id
                item.error_message = "" if ok_new else "重复内容，已自动跳过"
            item.processed_at = _now()
            done_count += 1
        except Exception as exc:
            db.session.rollback()
            # rollback 后重新绑定对象并记录失败
            item = db.session.get(ImportTaskItem, item.id)
            task = db.session.get(ImportTask, task_id)
            if item:
                item.status = "failed"
                item.retry_count = int(item.retry_count or 0) + 1
                item.error_message = str(exc)[:1800]
                item.processed_at = _now()
            if task:
                task.error_log = ((task.error_log or "") + f"\n[{_now().strftime('%H:%M:%S')}] {item.label[:80] if item else ''}: {str(exc)[:300]}").strip()[-20000:]
                if "429" in str(exc) and (task.config or {}).get("auto_pause_on_429", True):
                    task.status = "paused"
                    task.error_log += "\n触发 429 限流，系统已自动暂停任务，请稍后调大间隔再恢复。"
            app.logger.warning("导入任务 %s 条目 %s 失败：%s", task_id, item.id if item else "?", exc)
        finally:
            task = db.session.get(ImportTask, task_id)
            _refresh_task_counters(task)
            db.session.commit()
    # 若中途因暂停退出循环，将本批尚未实际处理的 running 项退回 pending，避免卡在执行中状态
    stale_running = task.items.filter(ImportTaskItem.status == "running").all()
    for st in stale_running:
        st.status = "pending"
    if stale_running:
        db.session.commit()
    return {"processed": done_count, "status": task.status}


def _run_task_loop(app, task_id: int):
    try:
        with app.app_context():
            task = db.session.get(ImportTask, task_id)
            if not task:
                return
            interval = max(1.0, float((task.config or {}).get("interval_seconds") or (task.data_source.min_interval_seconds if task.data_source else 3) or 3))

            if task.task_type == "url" and task.fetch_method == "browser_local":
                from services.browser_fetcher import BrowserFetcher

                with BrowserFetcher() as browser:
                    _loop_inner(task_id, interval, browser, app)
            else:
                _loop_inner(task_id, interval, None, app)
    except Exception as exc:
        logger.exception("导入后台线程异常退出 task=%s", task_id)
        with app.app_context():
            t = db.session.get(ImportTask, task_id)
            if t and t.status == "running":
                t.status = "paused"
                t.error_log = (t.error_log or "") + f"\n后台执行异常已自动暂停：{str(exc)[:300]}"
                db.session.commit()
    finally:
        with _active_lock:
            _active_tasks.discard(task_id)


def _loop_inner(task_id: int, interval: float, browser, app):
    last_url_finished = 0.0
    while True:
        task = db.session.get(ImportTask, task_id)
        if task is None:
            break
        db.session.refresh(task)
        if task.status != "running":
            break
        pending = task.items.filter_by(status="pending").count()
        if pending == 0:
            _refresh_task_counters(task)
            task.status = "completed"
            task.finished_at = _now()
            task.current_item = ""
            db.session.commit()
            break
        if task.task_type == "url":
            elapsed = time.time() - last_url_finished
            if elapsed < interval:
                wait_s = min(interval - elapsed, 30)
                slept = 0.0
                while slept < wait_s:
                    db.session.refresh(task)
                    if task.status != "running":
                        return
                    time.sleep(min(0.5, wait_s - slept))
                    slept += 0.5
            last_url_finished = time.time()
        # URL 采集必须逐页受 interval 限速；文件/文本类任务批量并发消化（单批最多 20 项），大幅缩短入库时间
        batch_sz = 1 if task.task_type == "url" else max(1, min(20, int(os.environ.get("IMPORT_FILE_BATCH_SIZE", "15"))))
        result = process_pending_items(task_id, batch_size=batch_sz, browser_fetcher=browser, app=app)
        if task.status == "paused" and "429" in (task.error_log or "")[-400:]:
            break


def is_task_thread_active(task_id: int) -> bool:
    with _active_lock:
        return task_id in _active_tasks


def start_task_background(task: ImportTask):
    """本地启动守护线程；Serverless 下只处理一小批并返回，由前端继续调用 step。"""
    app = current_app._get_current_object()
    task_id = task.id

    # 将中断遗留的 running 条目恢复为 pending
    for it in task.items.filter_by(status="running").all():
        it.status = "pending"
    if task.status in ("pending", "paused"):
        task.status = "running"
        if not task.started_at:
            task.started_at = _now()
    task.finished_at = None
    db.session.commit()

    if app.config.get("IS_SERVERLESS"):
        process_pending_items(task_id, batch_size=min(3, int(app.config.get("SERVERLESS_TASK_BATCH", 3))), app=app)
        task = db.session.get(ImportTask, task_id)
        if task and task.status == "running" and task.items.filter_by(status="pending").count() == 0:
            task.status = "completed"
            task.finished_at = _now()
            db.session.commit()
        return False

    with _active_lock:
        if task_id in _active_tasks:
            return False
        _active_tasks.add(task_id)
    t = threading.Thread(target=_run_task_loop, args=(app, task_id), daemon=True, name=f"import-task-{task_id}")
    t.start()
    return True


def pause_task(task: ImportTask):
    if task.status in ("running", "pending"):
        task.status = "paused"
        db.session.commit()


def cancel_task(task: ImportTask):
    task.status = "cancelled"
    task.finished_at = _now()
    db.session.commit()


def retry_failed_task(task: ImportTask):
    if task.status == "running":
        raise ValueError("任务正在运行中，请先暂停后再重试失败项")
    failed = task.items.filter_by(status="failed").all()
    for it in failed:
        it.status = "pending"
        it.error_message = ""
    _refresh_task_counters(task)
    task.status = "pending"
    task.finished_at = None
    db.session.commit()


def task_to_dict(task: ImportTask) -> dict:
    _refresh_task_counters(task)
    return {
        "id": task.id, "task_no": task.task_no, "name": task.name, "status": task.status,
        "task_type": task.task_type, "fetch_method": task.fetch_method,
        "total": task.total_count, "processed": task.processed_count, "success": task.success_count,
        "failed": task.failed_count, "duplicates": task.duplicate_count,
        "current_item": task.current_item, "error_log": (task.error_log or "")[-3000:],
        "percent": round(task.processed_count / task.total_count * 100, 1) if task.total_count else 0,
    }


def create_file_tasks_from_uploads(files_list, pasted_text: str, pasted_kind: str, form: dict, user_id: int, data_source_id=None) -> list[ImportTask]:
    """解析上传文件并建立 ImportTask + 待导入条目。原始文件单独存储到 storage_service。"""
    adapter_name = form.get("adapter") or "generic"
    source = db.session.get(DataSource, int(data_source_id)) if data_source_id else None
    if source and adapter_name == "generic":
        adapter_name = source.adapter
    adapter_config = dict(source.config or {}) if source else {}
    if form.get("adapter") == "zujuan" and not adapter_config.get("subject_code"):
        adapter_config["subject_code"] = "gzhx"

    defaults = {
        "default_grade": form.get("default_grade") or "",
        "default_difficulty": form.get("default_difficulty") or "",
        "default_source_type": form.get("default_source_type") or "",
        "default_year": int(form["default_year"]) if str(form.get("default_year", "")).isdigit() else "",
        "default_region": form.get("default_region") or "",
        "source_name": form.get("source_name") or "",
        "localize_images": form.get("localize_images") in ("1", "on", True, "true"),
        "authorization_status": form.get("authorization_status") or "待审核确认",
    }
    json_mapping = None
    if form.get("json_mapping"):
        try:
            json_mapping = json.loads(form["json_mapping"])
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON 字段映射不是合法 JSON：{exc}") from exc

    task_specs = []
    for f in files_list:
        if not f or not f.filename:
            continue
        data = f.read()
        if not data:
            continue
        if len(data) > 45 * 1024 * 1024:
            raise ValueError(f"文件 {f.filename} 超过 45MB 上限")
        saved_key, saved_url, mime = save_bytes(data, f.filename, prefix="import-files")
        items = parse_file_bytes(f.filename, data, adapter_name=adapter_name, adapter_config=adapter_config, json_mapping=json_mapping)
        items = items[:MAX_ITEMS_PER_TASK]
        task_specs.append((f"文件导入：{f.filename[:80]}", items, saved_key, saved_url, mime, f.filename, len(data)))

    if pasted_text and pasted_text.strip():
        if pasted_kind in ("json", "auto") and pasted_text.lstrip().startswith(("{", "[")):
            pasted_kind = "json"
        if pasted_kind == "json":
            try:
                obj = json.loads(pasted_text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"粘贴的 JSON 格式错误：{exc}") from exc
            items = parse_json_data(obj, json_mapping)[:MAX_ITEMS_PER_TASK]
        elif pasted_kind == "html":
            from services.adapters.base import get_adapter

            p = get_adapter(adapter_name, adapter_config).parse_html(pasted_text, base_url=form.get("source_url") or "")
            items = p.questions or []
            if not items:
                raise ValueError("粘贴的 HTML 未解析出题目：" + "；".join(p.warnings[:2]))
        else:
            from services.adapters.base import parse_text_blocks

            items = parse_text_blocks(pasted_text, source_name=form.get("source_name") or "OCR/文本导入")
        items = items[:MAX_ITEMS_PER_TASK]
        task_specs.append(("文本/JSON/OCR 导入", items, "", "", "text/plain", "", 0))

    if not task_specs:
        raise ValueError("未选择文件，也未粘贴任何文本或 JSON 内容")

    created_tasks = []
    for name, items, saved_key, saved_url, mime, orig_name, size in task_specs:
        task = ImportTask(
            task_no="IT" + datetime.now().strftime("%Y%m%d%H%M%S") + secrets.token_hex(2).upper(),
            name=name, user_id=user_id, data_source_id=source.id if source else None,
            task_type="file", status="pending", config=defaults,
            total_count=len(items),
        )
        db.session.add(task)
        db.session.flush()
        for idx, qd in enumerate(items, 1):
            db.session.add(ImportTaskItem(task_id=task.id, sequence=idx, label=f"#{idx} {plain_preview(qd)}", payload={"question_data": qd}))
        if orig_name:
            db.session.add(UploadedFile(
                original_name=orig_name, storage_key=saved_key,
                url=saved_url, file_type=Path(orig_name).suffix.lower().lstrip("."),
                mime_type=mime, size_bytes=size, uploader_id=user_id,
            ))
        created_tasks.append(task)
    db.session.commit()
    return created_tasks


def plain_preview(qd: dict) -> str:
    return plain_multiline(str(qd.get("content") or "图片/无文字题"))[:70]


def create_url_task(urls: list[str], form: dict, user_id: int, source_id: int) -> ImportTask:
    urls = [u.strip() for u in urls if u and u.strip()]
    # 支持知识点ID批量构造组卷网化学列表 URL
    knowledge_id = (form.get("knowledge_id") or "").strip()
    subject_code = form.get("subject_code") or "gzhx"
    if knowledge_id:
        base_kid = re.sub(r"^zsd", "", knowledge_id)
        pages = min(10, max(1, int(form.get("pages") or 1)))
        for p in range(1, pages + 1):
            zb = ZujuanAdapter({"subject_code": subject_code})
            u = zb.build_list_url(base_kid, question_type_code=form.get("type_code") or "", difficulty_code=form.get("difficulty_code") or "", year=form.get("list_year") or None, order=form.get("order") or "o2", page=p)
            urls.append(u)
    urls = list(dict.fromkeys(urls))
    if not urls:
        raise ValueError("请至少填写一个页面 URL，或填写知识点 ID 自动构造列表链接")
    if len(urls) > MAX_ITEMS_PER_TASK:
        raise ValueError(f"单次 URL 任务最多 {MAX_ITEMS_PER_TASK} 个页面")
    if form.get("rights_confirmed") not in ("1", "on", True, "true"):
        raise ValueError("请先勾选确认：你对目标内容拥有访问或导入权限，并遵守来源平台服务条款与 robots.txt")

    source = db.session.get(DataSource, source_id)
    if not source:
        raise ValueError("请选择有效的数据源")
    fetch_method = form.get("fetch_method") or "http"
    if fetch_method == "browser_local":
        if current_app.config.get("IS_SERVERLESS") or not current_app.config.get("ALLOW_BROWSER_FETCH"):
            raise ValueError("当前环境未启用本地浏览器采集（Vercel 不支持）。请使用本地 HTML 文件导入，或在本地电脑设置 ALLOW_BROWSER_FETCH=true 并安装浏览器依赖。")
    interval = max(5.0, float(form.get("interval_seconds") or source.min_interval_seconds or 5))
    source.min_interval_seconds = max(source.min_interval_seconds, int(interval))
    source.status = "active"
    allowed_domains = [x.strip() for x in re.split(r"[,\s]+", form.get("allowed_domains") or "") if x.strip()]

    task = ImportTask(
        task_no="IT" + datetime.now().strftime("%Y%m%d%H%M%S") + secrets.token_hex(2).upper(),
        name=(form.get("task_name") or f"URL采集：{source.name}")[:200],
        user_id=user_id, data_source_id=source.id, task_type="url", fetch_method=fetch_method, status="pending",
        config={
            "interval_seconds": interval, "rights_confirmed": True,
            "allowed_domains": allowed_domains, "localize_images": form.get("localize_images") in ("1", "on", True, "true"),
            "default_grade": form.get("default_grade") or "", "default_difficulty": form.get("default_difficulty") or "",
            "default_source_type": form.get("default_source_type") or "",
            "default_year": int(form["default_year"]) if str(form.get("default_year", "")).isdigit() else "",
            "source_name": form.get("source_name") or source.name,
            "authorization_status": form.get("authorization_status") or "用户确认已授权/有权使用",
            "per_page_question_limit": min(50, max(1, int(form.get("per_page_question_limit") or 20))),
            "auto_pause_on_429": True,
        },
        total_count=len(urls),
    )
    db.session.add(task)
    db.session.flush()
    for idx, u in enumerate(urls, 1):
        parsed = urlparse(u)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"非法 URL：{u}")
        db.session.add(ImportTaskItem(task_id=task.id, sequence=idx, label=u, payload={"url": u}))
    db.session.commit()
    return task


def recover_interrupted_tasks():
    """进程启动时把上次运行遗留的 running 任务改为 paused，防止多进程重复跑同一任务。"""
    from sqlalchemy import text as sql_text

    try:
        ImportTask.query.filter_by(status="running").update({"status": "paused"}, synchronize_session=False)
        ImportTaskItem.query.filter_by(status="running").update({"status": "pending"}, synchronize_session=False)
        db.session.commit()
    except Exception:
        db.session.rollback()
