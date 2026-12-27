import json
from datetime import datetime, timezone

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user

from extensions import db
from models.source import DataSource, ImportTask, ImportTaskItem
from services.adapters import ADAPTERS, ZujuanAdapter, get_adapter
from services.document_parser import make_excel_template_bytes
from services.import_service import (
    cancel_task, create_file_tasks_from_uploads, create_url_task, is_task_thread_active,
    pause_task, process_pending_items, retry_failed_task, start_task_background,
    task_to_dict,
)
from services.storage_service import s3_enabled

bp = Blueprint("importer", __name__, url_prefix="/importer")


def _require_admin():
    if not current_user.is_admin:
        abort(403)


def _can_access_task(task: ImportTask) -> bool:
    return current_user.is_admin or task.user_id == current_user.id


def _kick_task(task):
    """本地后台线程启动；Serverless 下先执行一小批，返回是否需要前端继续 step 轮询。"""
    db.session.refresh(task)
    started_thread = start_task_background(task)
    db.session.refresh(task)
    return started_thread, task.status in ("running", "pending")


@bp.route("/")
def import_center():
    tab = request.args.get("tab", "file")
    if tab not in ("file", "url", "tasks"):
        tab = "file"
    if tab == "url" and not current_user.is_admin:
        tab = "file"
        flash("在线 URL 采集仅管理员可配置；普通激活用户可使用文件/文本导入，或联系管理员采集。", "warning")

    sources = DataSource.query.order_by(DataSource.id.asc()).all()
    tq = ImportTask.query
    if not current_user.is_admin:
        tq = tq.filter(ImportTask.user_id == current_user.id)
    page = max(1, request.args.get("page", 1, type=int))
    status_filter = request.args.get("status") or ""
    if status_filter:
        tq = tq.filter(ImportTask.status == status_filter)
    pagination = tq.order_by(ImportTask.created_at.desc()).paginate(page=page, per_page=15, error_out=False)

    auto_start_ids = [int(x) for x in (request.args.get("auto_start") or "").split(",") if x.strip().isdigit()]
    need_step_ids = []
    for tid in auto_start_ids:
        t = db.session.get(ImportTask, tid)
        if t and _can_access_task(t) and t.status in ("pending", "paused"):
            try:
                started, need_step = _kick_task(t)
                if need_step:
                    need_step_ids.append(tid)
            except Exception as exc:
                flash(f"自动启动任务 #{tid} 失败：{exc}", "warning")

    return render_template(
        "importer/index.html", tab=tab, sources=sources, pagination=pagination, tasks=pagination.items,
        status_filter=status_filter, s3_on=s3_enabled(), serverless=bool(current_app.config.get("IS_SERVERLESS")),
        adapters=list(ADAPTERS.keys()), need_step_ids=need_step_ids, grades=current_app.config["GRADES"],
        types=current_app.config["QUESTION_TYPES"], difficulties=current_app.config["DIFFICULTIES"],
        source_types=current_app.config["SOURCE_TYPES"],
    )


@bp.route("/upload", methods=["POST"])
def upload_import():
    files = [f for f in request.files.getlist("files") if f and f.filename]
    pasted_text = (request.form.get("pasted_text") or "").strip()
    pasted_kind = request.form.get("pasted_kind") or ("json" if pasted_text.startswith(("{", "[")) else "text")
    try:
        tasks = create_file_tasks_from_uploads(
            files, pasted_text, pasted_kind, request.form.to_dict(), current_user.id,
            data_source_id=request.form.get("data_source_id", type=int),
        )
    except Exception as exc:
        db.session.rollback()
        current_app.logger.exception("文件导入解析失败")
        flash(f"文件解析失败：{str(exc)[:240]}", "danger")
        return redirect(url_for("importer.import_center", tab="file"))

    ids = [t.id for t in tasks]
    # 文件任务由后台统一从条目队列入库为 pending 草稿，避免重复跑
    for t in tasks:
        try:
            _kick_task(t)
        except Exception as exc:
            t.status = "pending"
            db.session.rollback()
            flash(f"任务 #{t.id} 已建立但自动启动失败：{str(exc)[:150]}，可稍后在列表手动启动。", "warning")
    flash(f"已解析并建立 {len(tasks)} 个导入任务（ID：{', '.join('#' + str(i) for i in ids)}）。所有题目入库后默认为待审核状态，审核通过前不会在公开题库展示。", "success")
    return redirect(url_for("importer.import_center", tab="tasks"))


@bp.route("/url-task", methods=["POST"])
def url_task_create():
    _require_admin()
    urls = [u.strip() for u in (request.form.get("urls") or "").replace("，", "\n").splitlines() if u.strip()]
    try:
        task = create_url_task(urls, request.form.to_dict(), current_user.id, request.form.get("source_id", type=int) or 0)
    except Exception as exc:
        db.session.rollback()
        flash(f"创建在线采集任务失败：{str(exc)[:240]}", "danger")
        return redirect(url_for("importer.import_center", tab="url"))

    if request.form.get("auto_start") == "1":
        try:
            _kick_task(task)
        except Exception as exc:
            flash(f"任务已创建，但启动失败：{exc}", "warning")
    flash(f"在线采集任务 #{task.id} 已创建（{task.total_count} 个页面，最小间隔 {int(task.config.get('interval_seconds', 8))} 秒）。", "success")
    return redirect(url_for("importer.task_detail", tid=task.id))


@bp.route("/tasks/<int:tid>")
def task_detail(tid):
    task = ImportTask.query.get_or_404(tid)
    if not _can_access_task(task):
        abort(403)
    status_filter = request.args.get("item_status") or ""
    iq = task.items
    if status_filter:
        iq = iq.filter(ImportTaskItem.status == status_filter)
    page = max(1, request.args.get("page", 1, type=int))
    pagination = iq.order_by(ImportTaskItem.sequence.asc()).paginate(page=page, per_page=30, error_out=False)
    running_bg = is_task_thread_active(task.id)
    return render_template(
        "importer/task_detail.html", task=task, pagination=pagination, items=pagination.items,
        status_filter=status_filter, running_bg=running_bg, serverless=bool(current_app.config.get("IS_SERVERLESS")),
        td=task_to_dict(task),
    )


@bp.route("/tasks/<int:tid>/action", methods=["POST"])
def task_action(tid):
    task = ImportTask.query.get_or_404(tid)
    if not _can_access_task(task):
        return jsonify({"ok": False, "error": "无权操作此任务"}), 403
    data = request.get_json(silent=True) or request.form
    action = data.get("action")
    try:
        if action in ("start", "resume"):
            if task.status == "running" and is_task_thread_active(task.id):
                return jsonify({"ok": True, "task": task_to_dict(task), "running_bg": True, "message": "后台线程已在运行中"})
            task.status = "running"
            if not task.started_at:
                from datetime import datetime, timezone
                task.started_at = datetime.now(timezone.utc)
            db.session.commit()
            started, need_step = _kick_task(task)
            msg = "已在本地后台启动运行" if started else ("已执行一小批，前端将继续推进" if need_step else "本批已完成")
            return jsonify({"ok": True, "task": task_to_dict(task), "running_bg": started, "need_step": need_step, "message": msg})
        if action == "pause":
            pause_task(task)
        elif action == "cancel":
            cancel_task(task)
        elif action == "retry":
            # 仅管理员可重置失败项；先暂停避免与运行中线程冲突
            if not current_user.is_admin and task.user_id != current_user.id:
                return jsonify({"ok": False, "error": "无权重试该任务"}), 403
            if is_task_thread_active(task.id):
                pause_task(task)
            retry_failed_task(task)
        elif action == "step":
            if task.status == "pending":
                task.status = "running"
                if not task.started_at:
                    from datetime import datetime, timezone
                    task.started_at = datetime.now(timezone.utc)
                db.session.commit()
            r = process_pending_items(task.id, batch_size=int(data.get("batch_size") or 1), app=current_app)
            db.session.refresh(task)
            # 若全部处理完毕则更新状态为 completed
            if task.status == "running" and task.items.filter_by(status="pending").count() == 0:
                task.status = "completed"
                task.finished_at = datetime.now(timezone.utc)
                db.session.commit()
            done = task.status not in ("running", "pending")
            return jsonify({"ok": True, "task": task_to_dict(task), "done": done, "result": r})
        else:
            return jsonify({"ok": False, "error": f"未知操作：{action}"}), 400
    except Exception as exc:
        db.session.rollback()
        current_app.logger.exception("任务控制失败")
        return jsonify({"ok": False, "error": str(exc)}), 500
    db.session.refresh(task)
    return jsonify({"ok": True, "task": task_to_dict(task), "running_bg": is_task_thread_active(task.id)})


@bp.route("/tasks/<int:tid>/status")
def task_status_api(tid):
    task = ImportTask.query.get_or_404(tid)
    if not _can_access_task(task):
        return jsonify({"ok": False, "error": "无权查看"}), 403
    recent = task.items.filter(ImportTaskItem.status.in_(["success", "failed", "duplicate", "running"])).order_by(ImportTaskItem.processed_at.desc(), ImportTaskItem.id.desc()).limit(8).all()
    return jsonify({
        "ok": True, "task": task_to_dict(task), "running_bg": is_task_thread_active(task.id),
        "serverless": bool(current_app.config.get("IS_SERVERLESS")),
        "recent": [{"id": x.id, "status": x.status, "error": x.error_message, "label": x.label} for x in recent],
    })


@bp.route("/tasks/<int:tid>/items/<int:iid>/retry", methods=["POST"])
def retry_single_item(tid, iid):
    task = ImportTask.query.get_or_404(tid)
    if not _can_access_task(task):
        abort(403)
    item = ImportTaskItem.query.filter_by(id=iid, task_id=task.id).first_or_404()
    if item.status in ("failed", "skipped") and not is_task_thread_active(task.id):
        item.status = "pending"
        item.error_message = ""
        task.status = "pending"
        db.session.commit()
        flash("该条目已重新加入待处理队列。", "success")
    return redirect(url_for("importer.task_detail", tid=tid))


@bp.route("/templates/questions.xlsx")
def download_excel_template():
    data = make_excel_template_bytes()
    import io

    return send_file(
        io.BytesIO(data), as_attachment=True, download_name="化学题库导入模板.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@bp.route("/templates/questions.json")
def download_json_sample():
    payload = {
        "mapping": {
            "content": "stem", "question_type": "type", "grade": "grade", "difficulty": "difficulty",
            "answer": "ans", "analysis": "exp", "knowledge_points": "kps", "source_name": "source",
        },
        "questions": [{
            "stem": "常温下，下列溶液中水的电离程度最大的是（　　）",
            "A": "0.01 mol/L HCl", "B": "0.01 mol/L NaOH", "C": "0.01 mol/L NaCl", "D": "0.01 mol/L CH₃COONH₄",
            "type": "单项选择题", "grade": "高二", "difficulty": "基础",
            "ans": "D", "exp": "酸碱抑制水的电离，盐类水解促进水的电离。醋酸铵中 CH₃COO⁻ 与 NH₄⁺ 水解程度相当使溶液呈中性，但两者均促进水电离。",
            "kps": ["电解质溶液", "盐类的水解"], "source": "自定义JSON示例（原创非真题）",
        }],
    }
    import io

    b = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    return send_file(io.BytesIO(b), as_attachment=True, download_name="custom_questions_example.json", mimetype="application/json")


# ---------------- PDF 智能框题工作台 ----------------

MAX_PDF_BYTES = 45 * 1024 * 1024


def _read_pdf_upload(field_name: str, required: bool = True) -> bytes:
    f = request.files.get(field_name)
    if not f or not (f.filename or "").strip():
        if required:
            raise ValueError("请上传试卷 PDF 文件")
        return None
    if not (f.filename or "").lower().endswith(".pdf"):
        raise ValueError("仅支持 PDF 格式文件")
    data = f.read()
    if not data or len(data) > MAX_PDF_BYTES:
        raise ValueError("PDF 为空或超过 45MB 大小限制")
    return data


@bp.route("/pdf-box", methods=["GET"])
def pdf_box_workbench():
    return render_template(
        "importer/pdf_box.html",
        source_types=current_app.config["SOURCE_TYPES"],
        difficulties=current_app.config["DIFFICULTIES"],
        question_types=current_app.config["QUESTION_TYPES"],
        rapid_ocr=__import__("services.pdf_box_service", fromlist=["rapid_ocr_available"]).rapid_ocr_available(),
    )


@bp.route("/pdf-box/analyze", methods=["POST"])
def pdf_box_analyze():
    from services.pdf_box_service import analyze_pdf

    try:
        data = _read_pdf_upload("exam_pdf", required=True)
        result = analyze_pdf(data)
        result["ok"] = True
        return jsonify(result)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        current_app.logger.warning("PDF 自动框选失败：%s", exc)
        return jsonify({"ok": False, "error": f"PDF 解析失败：{str(exc)[:200]}"}), 500


@bp.route("/pdf-box/run", methods=["POST"])
def pdf_box_run():
    from services.pdf_box_service import run_pdf_box_import

    try:
        exam_bytes = _read_pdf_upload("exam_pdf", required=True)
        answer_bytes = _read_pdf_upload("answer_pdf", required=False)
        raw_boxes = request.form.get("boxes_json") or "[]"
        boxes = json.loads(raw_boxes)
        if not isinstance(boxes, list) or not boxes:
            raise ValueError("没有可导入的题框，请先在页面上框选题目")

        auto_approve = (request.form.get("auto_approve") == "1") and current_user.is_admin
        options = {
            "ocr_mode": request.form.get("ocr_mode") or "auto",
            "source_name": (request.form.get("source_name") or "PDF框选导入").strip()[:200],
            "source_type": request.form.get("source_type") or "各省市高考真题",
            "year": request.form.get("year") or "",
            "region": (request.form.get("region") or "").strip(),
            "grade": request.form.get("grade") or "高三",
            "difficulty": request.form.get("difficulty") or "中等",
            "default_question_type": request.form.get("default_question_type") or "单项选择题",
            "score": request.form.get("score") or "",
            "exam_type": request.form.get("exam_type") or "高考",
            "auto_approve": auto_approve,
            "auto_ai_analysis": request.form.get("auto_ai_analysis") == "1",
        }
        summary = run_pdf_box_import(exam_bytes, answer_bytes, boxes, options, user_id=current_user.id)
        return render_template("importer/pdf_box_result.html", summary=summary)
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("importer.pdf_box_workbench"))
    except Exception as exc:
        db.session.rollback()
        current_app.logger.exception("PDF 框题导入失败")
        flash(f"PDF 框题导入失败：{str(exc)[:240]}", "danger")
        return redirect(url_for("importer.pdf_box_workbench"))
