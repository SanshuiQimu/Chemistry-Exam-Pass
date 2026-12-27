import csv
import io
import json
from datetime import datetime, timezone
from difflib import SequenceMatcher

from flask import Blueprint, current_app, flash, jsonify, make_response, redirect, render_template, request, session, url_for
from flask_login import current_user

from extensions import db
from models.knowledge import KnowledgePoint
from models.paper import Paper
from models.question import Answer, Analysis, Question
from models.source import AIGenerationRecord, AuditRecord, DataSource, ImportTask, UploadedFile
from models.user import ActivationCode, User
from services.activation_service import create_activation_code, decrypt_code
from services.adapters import ADAPTERS, ZujuanAdapter, get_adapter
from services.adapters.base import ZUJUAN_SELECTORS
from services.ai_analysis import ai_enabled, generate_ai_draft, review_ai_record
from services.question_service import next_question_code, update_question_from_form, upsert_question
from services.storage_service import save_bytes

bp = Blueprint("admin", __name__, url_prefix="/admin")

CHECKLIST_FIELDS = {
    "completeness": "题目完整性（题干、选项/子问、必要图表齐全）",
    "answer": "答案准确性（已核对参考答案正确无误）",
    "analysis": "解析完整性（解析非空且逻辑合理，或已确认暂缺并说明）",
    "images": "图片完整性（配图清晰、链接可访问或已本地保存）",
    "formula": "公式正确性（化学式、离子电荷、方程式配平与上下标正确）",
    "knowledge": "知识点匹配（已勾选正确的年级、题型与知识点）",
}


@bp.before_request
def admin_guard():
    if not current_user.is_authenticated or not current_user.is_admin:
        flash("当前激活码不是管理员码，无法进入后台管理。", "warning")
        return redirect(url_for("index.home"))


@bp.route("/")
def dashboard():
    q_counts = {st: Question.query.filter_by(audit_status=st).count() for st in ("pending", "approved", "rejected")}
    data = {
        "questions_by_status": q_counts,
        "missing_answer": Question.query.filter_by(audit_status="approved", answer_status="missing_answer").count(),
        "missing_analysis": Question.query.filter_by(audit_status="approved", analysis_status="missing_analysis").count(),
        "papers": Paper.query.count(),
        "users": User.query.count(),
        "codes": ActivationCode.query.count(),
        "sources": DataSource.query.count(),
        "active_tasks": ImportTask.query.filter(ImportTask.status.in_(["pending", "running", "paused"])).count(),
        "pending_ai": AIGenerationRecord.query.filter_by(status="pending").count(),
        "recent_tasks": ImportTask.query.order_by(ImportTask.created_at.desc()).limit(8).all(),
        "recent_pending": Question.query.filter_by(audit_status="pending").order_by(Question.created_at.desc()).limit(8).all(),
        "ai_enabled": ai_enabled(),
    }
    return render_template("admin/dashboard.html", **data)


def _form_question_data(form) -> dict:
    opts = {label: form.get(f"opt_{label}", "") for label in ["A", "B", "C", "D", "E", "F"] if form.get(f"opt_{label}", "").strip()}
    return {
        "content": form.get("content", ""), "question_type": form.get("question_type") or "单项选择题",
        "grade": form.get("grade") or "高一", "difficulty": form.get("difficulty") or "中等",
        "score": form.get("score") or 3, "options": opts, "answer": form.get("answer", ""),
        "analysis": form.get("analysis", ""), "source_type": form.get("source_type") or "自主原创题",
        "source_name": form.get("source_name") or "管理员录入", "source_url": form.get("source_url") or "",
        "year": form.get("year") or "", "region": form.get("region") or "", "exam_type": form.get("exam_type") or "",
        "authorization_status": form.get("authorization_status") or "自有/已授权",
        "license_note": form.get("license_note") or "管理员录入自有或已授权试题",
        "knowledge_ids": [int(x) for x in form.getlist("knowledge_ids") if str(x).isdigit()],
    }


@bp.route("/questions")
def question_manage():
    status = request.args.get("status") or ""
    kw = (request.args.get("q") or "").strip()
    query = Question.query
    if status:
        query = query.filter(Question.audit_status == status)
    if kw:
        query = query.filter(db.or_(Question.plain_text.ilike(f"%{kw}%"), Question.question_id.ilike(f"%{kw.upper()}%")))
    page = max(1, request.args.get("page", 1, type=int))
    pagination = query.order_by(Question.updated_at.desc()).paginate(page=page, per_page=20, error_out=False)
    return render_template("admin/questions.html", pagination=pagination, questions=pagination.items, status=status, kw=kw)


@bp.route("/questions/new", methods=["GET", "POST"])
@bp.route("/questions/<int:qid>/edit", methods=["GET", "POST"])
def question_edit(qid=None):
    q = db.session.get(Question, qid) if qid else None
    if qid and not q:
        flash("试题不存在。", "warning")
        return redirect(url_for("admin.question_manage"))
    all_kps = KnowledgePoint.query.order_by(KnowledgePoint.sort_order).all()
    top_kps = [k for k in all_kps if k.parent_id is None]
    children_map = {}
    for k in all_kps:
        if k.parent_id:
            children_map.setdefault(k.parent_id, []).append(k)

    if request.method == "POST":
        try:
            data = _form_question_data(request.form)
            if q:
                update_question_from_form(q, request.form)
                target = q
            else:
                target, created, dup = upsert_question(data, user_id=current_user.id, default_audit="pending", allow_duplicate=False)
                if not created and not request.form.get("allow_dup"):
                    db.session.rollback()
                    flash(f"检测到重复题（已有编号 {target.question_id}），未重复新建。如确认为变式题可勾选“强制另建变式”或在原题上编辑。", "warning")
                    return redirect(url_for("admin.question_edit", qid=target.id))
            if request.form.get("submit_action") == "approve":
                target.audit_status = "approved"
                db.session.commit()
                flash(f"试题 {target.question_id} 已保存并直接通过审核公开。", "success")
            else:
                db.session.commit()
                flash(f"试题 {target.question_id} 已保存（当前审核状态：{target.audit_status}）。", "success")
            return redirect(url_for("admin.audit_detail", qid=target.id) if target.audit_status == "pending" else url_for("admin.question_edit", qid=target.id))
        except ValueError as exc:
            db.session.rollback()
            flash(f"保存失败：{exc}", "danger")

    return render_template(
        "admin/question_form.html", q=q, top_kps=top_kps, children_map=children_map,
        types=current_app.config["QUESTION_TYPES"], grades=current_app.config["GRADES"],
        difficulties=current_app.config["DIFFICULTIES"], source_types=current_app.config["SOURCE_TYPES"],
    )


@bp.route("/questions/<int:qid>/preview")
def question_preview(qid):
    q = Question.query.get_or_404(qid)
    return render_template(
        "question_detail.html", q=q, is_fav=False, similar=[], prev_q=None, next_q=None,
        in_basket=False, admin_preview=True,
    )


@bp.route("/questions/<int:qid>/delete", methods=["POST"])
def question_delete(qid):
    q = Question.query.get_or_404(qid)
    from models.paper import PaperQuestion
    from models.user import Favorite, ViewHistory, WrongQuestion

    # 若已被试卷引用或收藏，不物理删除以免破坏历史试卷，改为归档隐藏；未引用则彻底删除
    referenced = PaperQuestion.query.filter_by(question_id=q.id).first()
    if referenced:
        q.audit_status = "archived"
        db.session.add(AuditRecord(question_id=q.id, reviewer_id=current_user.id, action="archive", checklist={}, comment="管理员归档下架（保留历史试卷关联）"))
        msg = f"试题 {q.question_id} 已被试卷引用，已归档下架（公开题库不再显示，原试卷保留）。"
    else:
        Favorite.query.filter_by(question_id=q.id).delete()
        WrongQuestion.query.filter_by(question_id=q.id).delete()
        ViewHistory.query.filter_by(question_id=q.id).delete()
        AuditRecord.query.filter_by(question_id=q.id).delete()
        AIGenerationRecord.query.filter_by(question_id=q.id).delete()
        db.session.delete(q)
        msg = "试题已彻底删除（历史答题快照仍保留在记录中）。"
    db.session.commit()
    flash(msg, "info")
    return redirect(request.referrer or url_for("admin.question_manage"))


@bp.route("/api/admin/upload-image", methods=["POST"])
def upload_image_api():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False, "error": "未选择图片文件"}), 400
    ext = (f.filename.rsplit(".", 1)[-1] or "").lower()
    if ext not in ("png", "jpg", "jpeg", "gif", "webp"):
        return jsonify({"ok": False, "error": "仅支持 png/jpg/jpeg/gif/webp 图片"}), 400
    data = f.read()
    if len(data) > 10 * 1024 * 1024:
        return jsonify({"ok": False, "error": "单张图片不能超过 10MB"}), 400
    key, url, mime = save_bytes(data, f"stem_{next_question_code()}.{ext}", prefix="question-images")
    db.session.add(UploadedFile(original_name=f.filename, storage_key=key, url=url, file_type=ext, mime_type=mime, size_bytes=len(data), uploader_id=current_user.id))
    db.session.commit()
    return jsonify({"ok": True, "url": url, "storage_key": key})


def _find_duplicates(q: Question, limit=5):
    pool = Question.query.filter(Question.id != q.id, Question.audit_status != "rejected").order_by(Question.id.desc()).limit(400).all()
    scored = []
    for other in pool:
        ratio = SequenceMatcher(None, q.plain_text[:600], other.plain_text[:600]).ratio()
        if ratio >= 0.65 or (q.content_hash and q.content_hash == other.content_hash):
            scored.append((ratio, other))
    scored.sort(key=lambda x: -x[0])
    return scored[:limit]


@bp.route("/audit")
def audit_queue():
    status = request.args.get("status", "pending")
    page = max(1, request.args.get("page", 1, type=int))
    query = Question.query
    if status != "all":
        query = query.filter(Question.audit_status == status)
    pagination = query.order_by(Question.updated_at.desc()).paginate(page=page, per_page=15, error_out=False)
    return render_template("admin/audit.html", pagination=pagination, questions=pagination.items, status=status)


@bp.route("/audit/batch", methods=["POST"])
def audit_batch():
    ids = [int(x) for x in request.form.getlist("q_ids") if x.isdigit()]
    action = request.form.get("action")
    if not ids:
        flash("请先勾选至少一道试题。", "warning")
        return redirect(request.referrer or url_for("admin.audit_queue"))
    if action == "approve" and request.form.get("batch_confirmed") != "1":
        flash("批量通过前必须在弹窗中确认已完成六项审核清单并勾选确认。", "warning")
        return redirect(request.referrer or url_for("admin.audit_queue"))
    done = 0
    for qid in ids[:100]:
        q = db.session.get(Question, qid)
        if not q:
            continue
        q.audit_status = "approved" if action == "approve" else ("rejected" if action == "reject" else q.audit_status)
        db.session.add(AuditRecord(
            question_id=q.id, reviewer_id=current_user.id, action="batch_approve" if action == "approve" else "batch_reject",
            checklist={"batch_confirmed": action == "approve"}, comment=request.form.get("comment") or ("批量审核通过" if action == "approve" else "批量驳回"),
        ))
        done += 1
    db.session.commit()
    flash(f"已完成 {done} 道题的批量{'通过' if action == 'approve' else '驳回'}。", "success")
    return redirect(request.referrer or url_for("admin.audit_queue"))


@bp.route("/audit/<int:qid>", methods=["GET", "POST"])
def audit_detail(qid):
    q = Question.query.get_or_404(qid)
    all_kps = KnowledgePoint.query.order_by(KnowledgePoint.sort_order).all()
    top_kps = [k for k in all_kps if k.parent_id is None]
    children_map = {}
    for k in all_kps:
        if k.parent_id:
            children_map.setdefault(k.parent_id, []).append(k)
    records = AuditRecord.query.filter_by(question_id=q.id).order_by(AuditRecord.created_at.desc()).limit(10).all()
    dup_candidates = _find_duplicates(q) if request.args.get("check_dup") != "0" else []

    if request.method == "POST":
        action = request.form.get("action")
        comment = (request.form.get("comment") or "").strip()
        try:
            if action in ("save", "approve", "reject"):
                if action == "save":
                    update_question_from_form(q, request.form)
                    flash(f"试题 {q.question_id} 修改已保存（尚未改变审核状态）。", "success")
                    return redirect(url_for("admin.audit_detail", qid=q.id))

                checklist = {k: (request.form.get(f"chk_{k}") == "1") for k in CHECKLIST_FIELDS}
                if action == "approve":
                    missing = [CHECKLIST_FIELDS[k] for k, ok in checklist.items() if not ok and k != "analysis"]
                    if missing or not checklist.get("analysis") and not comment:
                        msg = "、".join(missing) if missing else "解析尚未完整时请勾选解析检查并在审核意见中说明缺解析原因"
                        flash(f"审核通过未执行，请先确认检查项：{msg}。", "warning")
                        return render_template("admin/audit_detail.html", q=q, top_kps=top_kps, children_map=children_map, records=records, dup_candidates=dup_candidates, checklist_fields=CHECKLIST_FIELDS)
                elif not comment:
                    flash("驳回时请填写审核意见，方便后续修改或重新导入。", "warning")
                    return render_template("admin/audit_detail.html", q=q, top_kps=top_kps, children_map=children_map, records=records, dup_candidates=dup_candidates, checklist_fields=CHECKLIST_FIELDS)

                if request.form.get("save_before_audit") == "1":
                    update_question_from_form(q, request.form)
                q.audit_status = "approved" if action == "approve" else "rejected"
                if request.form.get("authorization_status"):
                    q.authorization_status = request.form["authorization_status"][:30]
                if request.form.get("source_type") in current_app.config["SOURCE_TYPES"]:
                    q.source_type = request.form["source_type"]
                db.session.add(AuditRecord(question_id=q.id, reviewer_id=current_user.id, action=action, checklist=checklist, comment=comment or ("六项审核检查确认通过" if action == "approve" else "审核驳回")))
                db.session.commit()
                flash(f"试题 {q.question_id} 已{'审核通过并公开进入题库' if action == 'approve' else '驳回（不在公开题库展示）'}。", "success")
                return redirect(url_for("admin.audit_queue", status="pending"))
        except ValueError as exc:
            db.session.rollback()
            flash(f"处理失败：{exc}", "danger")

    return render_template("admin/audit_detail.html", q=q, top_kps=top_kps, children_map=children_map, records=records, dup_candidates=dup_candidates, checklist_fields=CHECKLIST_FIELDS)


@bp.route("/sources", methods=["GET", "POST"])
def sources_manage():
    if request.method == "POST":
        try:
            cfg = {}
            raw_cfg = (request.form.get("config_json") or "").strip()
            if raw_cfg:
                cfg = json.loads(raw_cfg)
                if not isinstance(cfg, dict):
                    raise ValueError("配置 JSON 必须是对象")
            ds = DataSource(
                name=(request.form.get("name") or "").strip()[:120],
                url=(request.form.get("url") or "").strip()[:500],
                source_type=request.form.get("source_type") or "开放资源",
                authorization_status=request.form.get("authorization_status") or "未核验授权",
                allowed_method=request.form.get("allowed_method") or "本地HTML文件导入",
                adapter=request.form.get("adapter") if request.form.get("adapter") in ADAPTERS else "generic",
                config=cfg, status=request.form.get("status") or "active",
                min_interval_seconds=max(5, int(request.form.get("min_interval_seconds") or 8)),
                notes=(request.form.get("notes") or "").strip(),
            )
            if not ds.name:
                raise ValueError("数据源名称不能为空")
            if DataSource.query.filter_by(name=ds.name).first():
                raise ValueError("已存在同名数据源")
            db.session.add(ds)
            db.session.commit()
            flash(f"数据源「{ds.name}」已创建。", "success")
            return redirect(url_for("admin.sources_manage"))
        except (ValueError, json.JSONDecodeError) as exc:
            db.session.rollback()
            flash(f"创建数据源失败：{exc}", "danger")

    sources = DataSource.query.order_by(DataSource.id.asc()).all()
    return render_template("admin/sources.html", sources=sources, adapters=list(ADAPTERS.keys()), zujuan_defaults=ZUJUAN_SELECTORS)


@bp.route("/sources/<int:sid>", methods=["POST"])
def source_update(sid):
    ds = DataSource.query.get_or_404(sid)
    action = request.form.get("action") or "save"
    try:
        if action == "delete":
            if ImportTask.query.filter_by(data_source_id=ds.id).count() > 0:
                ds.status = "disabled"
                flash("该数据源已有采集任务历史，已改为停用（保留历史记录）。", "info")
            else:
                db.session.delete(ds)
                flash("数据源已删除。", "info")
            db.session.commit()
            return redirect(url_for("admin.sources_manage"))
        if action == "preset_zujuan":
            cfg = dict(ds.config or {})
            cfg["selectors"] = ZUJUAN_SELECTORS
            cfg["subject_code"] = "gzhx"
            cfg.setdefault("type_codes", {})
            ds.config = cfg
        else:
            raw_cfg = (request.form.get("config_json") or "").strip()
            cfg = json.loads(raw_cfg) if raw_cfg else {}
            if not isinstance(cfg, dict):
                raise ValueError("配置 JSON 必须是对象")
            ds.config = cfg
            ds.name = (request.form.get("name") or ds.name).strip()[:120]
            ds.url = (request.form.get("url") or "").strip()[:500]
            ds.source_type = request.form.get("source_type") or ds.source_type
            ds.authorization_status = request.form.get("authorization_status") or ds.authorization_status
            ds.allowed_method = request.form.get("allowed_method") or ds.allowed_method
            if request.form.get("adapter") in ADAPTERS:
                ds.adapter = request.form["adapter"]
            ds.status = request.form.get("status") or ds.status
            ds.min_interval_seconds = max(5, int(request.form.get("min_interval_seconds") or ds.min_interval_seconds))
            ds.notes = (request.form.get("notes") or "").strip()
        db.session.commit()
        flash(f"数据源「{ds.name}」已更新。", "success")
    except (ValueError, json.JSONDecodeError) as exc:
        db.session.rollback()
        flash(f"更新失败：{exc}", "danger")
    return redirect(url_for("admin.sources_manage"))


@bp.route("/sources/test-parse", methods=["POST"])
def source_test_parse():
    html_text = request.form.get("html_text") or ""
    f = request.files.get("html_file")
    if f and f.filename:
        from services.document_parser import decode_html_bytes

        html_text = decode_html_bytes(f.read())
    cfg = {}
    raw_cfg = request.form.get("config_json") or "{}"
    try:
        cfg = json.loads(raw_cfg)
        ad_name = request.form.get("adapter") or "generic"
        if ad_name == "zujuan":
            cfg.setdefault("subject_code", "gzhx")
        parsed = get_adapter(ad_name, cfg).parse_html(html_text, base_url=request.form.get("base_url") or "")
    except Exception as exc:
        flash(f"解析测试失败：{exc}", "danger")
        return redirect(url_for("admin.sources_manage"))

    return render_template("admin/source_parse_result.html", parsed=parsed, adapter_name=request.form.get("adapter") or "generic")


@bp.route("/codes", methods=["GET", "POST"])
def codes_manage():
    if request.method == "POST":
        try:
            mode = (request.form.get("mode") or "").strip()
            count = min(50, max(1, int(request.form.get("count") or 1)))
            is_admin = request.form.get("is_admin") == "1"
            label = (request.form.get("label") or "").strip()[:120]
            expires_at = None
            exp_str = request.form.get("expires_at")
            if exp_str:
                from datetime import datetime as dt

                expires_at = dt.strptime(exp_str, "%Y-%m-%dT%H:%M")
            custom = (request.form.get("custom_code") or "").strip()
            if mode == "random":
                custom = ""
            elif mode == "custom":
                count = 1
                if not custom:
                    raise ValueError("自定义设置激活码时，自定义码不能为空")
            if custom and count > 1:
                raise ValueError("自定义指定激活码时生成数量只能为 1；批量生成请留空自定义码以自动随机生成")
            made = []
            for i in range(count):
                raw = custom if custom else ""
                obj, plain = create_activation_code(raw, label=label or ("超级/管理员码" if is_admin else "普通用户码"), is_admin=is_admin, expires_at=expires_at)
                made.append(plain)
            session["last_created_codes"] = made
            flash(f"已成功创建 {len(made)} 个有效{'管理员' if is_admin else '普通'}激活码，已写入数据库并立即生效（所有云端实例与设备共享）！", "success")
        except ValueError as exc:
            flash(f"生成失败：{exc}", "danger")
        return redirect(url_for("admin.codes_manage"))

    last_created = session.pop("last_created_codes", [])
    codes = ActivationCode.query.order_by(ActivationCode.created_at.desc()).all()
    code_rows = []
    for c in codes:
        users_count = len(c.users)
        try:
            plain = decrypt_code(c)
        except Exception:
            plain = "（密钥已变更，无法解密明文）"
        code_rows.append({"obj": c, "plain": plain, "users_count": users_count, "devices_count": c.devices.filter_by(revoked_at=None).count()})
    db_engine = db.engine.url.get_backend_name()
    active_count = sum(1 for c in codes if c.is_active)
    return render_template("admin/codes.html", code_rows=code_rows, last_created=last_created, db_engine=db_engine, active_count=active_count)


@bp.route("/codes/<int:cid>/toggle", methods=["POST"])
def code_toggle(cid):
    c = ActivationCode.query.get_or_404(cid)
    action = request.form.get("action")
    if action == "active":
        c.is_active = not c.is_active
        msg = "已启用" if c.is_active else "已停用（使用该码的所有已激活设备立即失效）"
    elif action == "admin":
        c.is_admin = not c.is_admin
        msg = "已设为管理员码" if c.is_admin else "已取消管理员权限"
    else:
        msg = ""
    if c.id == current_user.activation_code_id and action in ("active", "admin"):
        # 允许取消自己的管理员，但防呆提示
        pass
    db.session.commit()
    flash(f"激活码 {c.code_hint} {msg}", "info")
    return redirect(url_for("admin.codes_manage"))


@bp.route("/codes/export.csv")
def codes_export():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["激活码", "备注", "是否管理员", "是否启用", "到期时间", "绑定用户数", "活跃设备数", "创建时间"])
    for c in ActivationCode.query.order_by(ActivationCode.id.asc()).all():
        try:
            plain = decrypt_code(c)
        except Exception:
            plain = ""
        w.writerow([plain, c.label, "是" if c.is_admin else "否", "是" if c.is_active else "否", c.expires_at.isoformat() if c.expires_at else "长期有效", len(c.users), c.devices.filter_by(revoked_at=None).count(), c.created_at.isoformat() if c.created_at else ""])
    out = "\ufeff" + buf.getvalue()
    resp = make_response(out.encode("utf-8"))
    resp.headers["Content-Type"] = "text/csv; charset=utf-8"
    resp.headers["Content-Disposition"] = "attachment; filename=activation_codes.csv"
    return resp


@bp.route("/ai", methods=["GET"])
def ai_records():
    status = request.args.get("status", "pending")
    task_type = request.args.get("task_type") or ""
    query = AIGenerationRecord.query
    if status != "all":
        query = query.filter_by(status=status)
    if task_type:
        query = query.filter_by(task_type=task_type)
    page = max(1, request.args.get("page", 1, type=int))
    pagination = query.order_by(AIGenerationRecord.created_at.desc()).paginate(page=page, per_page=15, error_out=False)
    q_ids = [r.question_id for r in pagination.items if r.question_id]
    qmap = {q.id: q for q in Question.query.filter(Question.id.in_(q_ids)).all()} if q_ids else {}
    return render_template("admin/ai.html", pagination=pagination, records=pagination.items, status=status, task_type=task_type, qmap=qmap, ai_enabled=ai_enabled())


@bp.route("/ai/generate/<int:qid>", methods=["POST"])
def ai_generate(qid):
    q = Question.query.get_or_404(qid)
    task_type = request.form.get("task_type") or "analysis"
    try:
        rec = generate_ai_draft(q, task_type, user_id=current_user.id)
        flash(f"AI 草稿已生成（记录 #{rec.id}，明确标记 AI 生成）。请人工审核通过后再应用；AI 不会自动覆盖参考答案。", "success")
    except Exception as exc:
        flash(f"AI 生成失败：{str(exc)[:220]}", "danger")
        return redirect(request.referrer or url_for("admin.ai_records"))
    return redirect(url_for("admin.ai_records", status="pending"))


@bp.route("/ai/<int:rid>/review", methods=["POST"])
def ai_review(rid):
    rec = AIGenerationRecord.query.get_or_404(rid)
    try:
        review_ai_record(
            rec, approve=request.form.get("action") == "approve",
            apply_analysis=request.form.get("apply_analysis") == "1",
            overwrite_human_analysis=request.form.get("overwrite_human") == "1",
            reviewer_id=current_user.id,
        )
        flash(f"AI 草稿 #{rid} 审核处理完成。", "success")
    except ValueError as exc:
        flash(str(exc), "warning")
    return redirect(request.referrer or url_for("admin.ai_records"))


@bp.route("/knowledge/<int:kid>", methods=["GET", "POST"])
def knowledge_edit(kid):
    kp = KnowledgePoint.query.get_or_404(kid)
    if request.method == "POST":
        kp.name = (request.form.get("name") or kp.name).strip()[:120]
        kp.grade = request.form.get("grade") or kp.grade
        kp.description = request.form.get("description") or ""
        kp.core_concepts = request.form.get("core_concepts") or ""
        kp.formulas = request.form.get("formulas") or ""
        kp.equations = request.form.get("equations") or ""
        kp.exam_points = request.form.get("exam_points") or ""
        kp.common_mistakes = request.form.get("common_mistakes") or ""
        kp.external_id = (request.form.get("external_id") or "").strip()[:60]
        db.session.commit()
        flash(f"知识点「{kp.name}」资料已更新。", "success")
        return redirect(url_for("knowledge.knowledge_detail", kid=kp.id))
    return render_template("admin/knowledge_edit.html", kp=kp)


@bp.route("/ai/auto-fill-batch", methods=["POST"])
def ai_auto_fill_batch():
    """一键批量 AI 补全缺失解析（只写解析，绝不修改参考答案）。支持 JSON 或表单请求，返回 JSON 进度。"""
    from services.ai_analysis import ai_enabled, auto_fill_analysis_for_question

    if not ai_enabled():
        return jsonify({"ok": False, "ai_enabled": False, "error": "未配置 AI_API_KEY。请在 .env 或 Vercel 环境变量中配置 AI_API_KEY、AI_BASE_URL、AI_MODEL 后重试。"}), 400

    payload = request.get_json(silent=True) or request.form
    limit = min(20, max(1, int(payload.get("limit", 10) or 10)))
    qrows = (
        Question.query.filter(Question.audit_status != "rejected", Question.analysis_status == "missing_analysis")
        .order_by(Question.id.asc())
        .limit(limit)
        .all()
    )
    filled, failed, details = 0, 0, []
    for q in qrows:
        ok, msg = auto_fill_analysis_for_question(q, user_id=current_user.id)
        if ok:
            filled += 1
        else:
            failed += 1
        details.append({"qid": q.question_id, "ok": ok, "msg": msg[:160]})

    remaining = Question.query.filter(Question.audit_status != "rejected", Question.analysis_status == "missing_analysis").count()
    return jsonify({
        "ok": True, "ai_enabled": True, "filled": filled, "failed": failed,
        "remaining": remaining, "results": details,
    })
