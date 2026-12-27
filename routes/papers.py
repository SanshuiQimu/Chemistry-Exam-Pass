import io
from datetime import datetime, timezone

from flask import Blueprint, flash, jsonify, make_response, redirect, render_template, render_template_string, request, session, url_for
from flask_login import current_user
from sqlalchemy import or_

from extensions import db
from models.knowledge import KnowledgePoint
from models.paper import Paper, PaperQuestion
from models.question import Question
from models.user import ExamRecord, WrongQuestion
from services.export_service import VERSION_LABELS, export_paper_docx, export_paper_pdf
from services.paper_service import DEFAULT_TYPE_SCORES, smart_select, write_questions_to_paper
from services.question_service import check_user_answer, record_wrong

bp = Blueprint("papers", __name__)

TYPE_ORDER = ["单项选择题", "不定项选择题", "填空题", "推断题", "实验题", "工艺流程题", "计算题", "综合题"]


def _can_edit(paper: Paper) -> bool:
    return current_user.is_authenticated and (paper.user_id == current_user.id or current_user.is_admin)


def _can_view(paper: Paper) -> bool:
    return _can_edit(paper) or (paper.status == "published" and paper.is_public)


def _basket() -> list[dict]:
    return session.get("paper_basket", [])


def _save_basket(items: list[dict]):
    session["paper_basket"] = items
    session.modified = True


def _basket_context():
    raw = _basket()
    qids = [int(x["qid"]) for x in raw]
    qmap = {q.id: q for q in Question.query.filter(Question.id.in_(qids)).all()} if qids else {}
    rows = []
    for idx, item in enumerate(raw):
        q = qmap.get(int(item["qid"]))
        if q:
            rows.append({"index": idx, "qid": q.id, "q": q, "score": float(item.get("score") or q.score)})
    return {
        "basket_rows": rows,
        "basket_total": round(sum(r["score"] for r in rows), 2),
        "editing_paper_id": session.get("editing_paper_id"),
    }


def _basket_html() -> str:
    ctx = _basket_context()
    return render_template("papers/_basket_fragment.html", **ctx)


def _parse_smart_form(form) -> dict:
    question_types = []
    type_counts = {}
    type_scores = {}
    for qt in TYPE_ORDER:
        raw = form.get(f"tc_{qt}", "").strip()
        cnt = int(raw) if raw.isdigit() else 0
        type_counts[qt] = max(0, min(50, cnt))
        if cnt > 0:
            question_types.append(qt)
        score_raw = form.get(f"ts_{qt}", "")
        try:
            if score_raw:
                type_scores[qt] = max(0.5, float(score_raw))
        except ValueError:
            pass
    if not question_types:
        question_types = ["单项选择题", "填空题", "实验题", "综合题"]

    diff_ratio = {}
    for d in ["基础", "中等", "较难", "高考压轴"]:
        try:
            diff_ratio[d] = max(0.0, float(form.get(f"diff_{d}", 0) or 0))
        except ValueError:
            diff_ratio[d] = 0.0
    if sum(diff_ratio.values()) <= 0:
        diff_ratio = {"基础": 30, "中等": 50, "较难": 20, "高考压轴": 0}

    years = []
    for y in (form.get("years") or "").replace("，", ",").split(","):
        y = y.strip()
        if y.isdigit() and 1990 <= int(y) <= 2100:
            years.append(int(y))

    knowledge_ids = [int(x) for x in form.getlist("knowledge_ids") if str(x).isdigit()]
    source_types = form.getlist("source_types")
    return {
        "title": (form.get("title") or "高三化学智能模拟卷").strip()[:200],
        "school_name": (form.get("school_name") or "").strip()[:120],
        "exam_name": (form.get("exam_name") or form.get("title") or "化学智能组卷测试").strip()[:200],
        "exam_type": form.get("exam_type") or "模拟考试",
        "grade": form.get("grade") or "高三",
        "duration_minutes": max(10, min(300, int(form.get("duration_minutes") or 90))),
        "total_score": max(10, min(300, float(form.get("total_score") or 100))),
        "total_questions": max(1, int(form.get("total_questions") or sum(type_counts.values()) or 22)),
        "question_types": question_types,
        "type_counts": type_counts,
        "type_scores": type_scores,
        "difficulty_ratio": diff_ratio,
        "knowledge_ids": knowledge_ids,
        "years": years,
        "source_types": source_types,
        "allow_difficulty_fallback": form.get("allow_difficulty_fallback", "1") in ("1", "on", True),
        "seed": int(form.get("seed")) if str(form.get("seed") or "").isdigit() else None,
    }


@bp.route("/papers")
def paper_list():
    tab = request.args.get("tab", "public")
    grade = request.args.get("grade") or ""
    mode = request.args.get("mode") or ""
    query = Paper.query
    if tab == "mine":
        query = query.filter(Paper.user_id == current_user.id)
    else:
        tab = "public"
        query = query.filter(Paper.status == "published", Paper.is_public == True)  # noqa: E712
        if current_user.is_admin and request.args.get("all") == "1":
            query = Paper.query
    if grade:
        query = query.filter(Paper.grade == grade)
    if mode:
        query = query.filter(Paper.mode == mode)
    page = max(1, request.args.get("page", 1, type=int))
    pagination = query.order_by(Paper.updated_at.desc()).paginate(page=page, per_page=12, error_out=False)
    return render_template("paper_list.html", pagination=pagination, papers=pagination.items, tab=tab, grade=grade, mode=mode)


@bp.route("/smart-paper", methods=["GET", "POST"])
def smart_paper():
    top_kps = KnowledgePoint.query.filter_by(parent_id=None).order_by(KnowledgePoint.sort_order).all()
    all_kps = KnowledgePoint.query.order_by(KnowledgePoint.sort_order).all()
    if request.method == "POST":
        try:
            params = _parse_smart_form(request.form)
            selection, report = smart_select(params)
            if not selection:
                raise ValueError("题库中没有符合当前条件的已审核试题，请放宽知识点/年份/来源限制，或先到导入中心补充试题。")
            paper = Paper(
                title=params["title"], user_id=current_user.id,
                school_name=params["school_name"], exam_name=params["exam_name"],
                grade=params["grade"] if params["grade"] != "全部" else "高三",
                exam_type=params["exam_type"], duration_minutes=params["duration_minutes"],
                total_score=report["actual_total_score"], mode="smart", status="draft", is_public=False,
                config={"params": params, "report": report},
            )
            db.session.add(paper)
            db.session.flush()
            write_questions_to_paper(paper, selection)
            paper.config = {"params": params, "report": report}
            db.session.commit()
            if report["shortages"]:
                flash(f"试卷已生成，但部分题型/难度题源不足：{'；'.join(report['shortages'][:5])}。可查看明细并手动替换或放宽条件重新生成。", "warning")
            else:
                flash(f"智能组卷完成：共 {len(selection)} 题，总分 {paper.total_score:g} 分，已自动保存到“我的组卷”。", "success")
            return redirect(url_for("papers.paper_detail", pid=paper.id))
        except (ValueError, TypeError) as exc:
            flash(f"智能组卷失败：{exc}", "danger")

    cfg = current_app_config()
    preset = {
        "title": "高三化学模拟考试（智能组卷）", "grade": "高三", "total_score": 100, "duration_minutes": 90,
        "total_questions": 22,
    }
    return render_template(
        "smart_paper.html", top_kps=top_kps, all_kps=all_kps,
        question_types=cfg["QUESTION_TYPES"], difficulties=cfg["DIFFICULTIES"], source_types=cfg["SOURCE_TYPES"],
        default_scores=DEFAULT_TYPE_SCORES, preset=preset,
        children_map={top.id: [c for c in all_kps if c.parent_id == top.id] for top in top_kps},
    )


def current_app_config():
    from flask import current_app

    return current_app.config


@bp.route("/papers/builder", methods=["GET"])
def paper_builder():
    load_id = request.args.get("load", type=int)
    if load_id:
        paper = db.session.get(Paper, load_id)
        if not paper or not _can_edit(paper):
            flash("无权编辑该试卷。", "danger")
            return redirect(url_for("papers.paper_builder"))
        _save_basket([{"qid": pq.question_id, "score": pq.score} for pq in paper.questions])
        session["editing_paper_id"] = paper.id
        flash(f"已载入试卷「{paper.title}」到组卷篮，修改后点击保存。", "info")

    if request.args.get("clear") == "1":
        _save_basket([])
        session.pop("editing_paper_id", None)

    query = Question.query.filter(Question.audit_status == "approved")
    kw = (request.args.get("q") or "").strip()
    if kw:
        query = query.filter(Question.plain_text.ilike(f"%{kw}%"))
    qt = request.args.get("question_type") or ""
    if qt:
        query = query.filter(Question.question_type == qt)
    grade = request.args.get("grade") or ""
    if grade:
        query = query.filter(Question.grade == grade)
    kp_id = request.args.get("kp", type=int)
    if kp_id:
        from services.question_service import descendant_ids
        from models.question import QuestionKnowledge

        query = query.filter(Question.knowledge_links.any(QuestionKnowledge.knowledge_point_id.in_(descendant_ids([kp_id]))))
    page = max(1, request.args.get("page", 1, type=int))
    pagination = query.order_by(Question.id.desc()).paginate(page=page, per_page=8, error_out=False)
    top_kps = KnowledgePoint.query.filter_by(parent_id=None).order_by(KnowledgePoint.sort_order).all()
    from flask import current_app

    editing_paper = db.session.get(Paper, session.get("editing_paper_id")) if session.get("editing_paper_id") else None
    if editing_paper and not _can_edit(editing_paper):
        editing_paper = None
    bctx = _basket_context()
    return render_template(
        "paper_builder.html", pagination=pagination, questions=pagination.items,
        top_kps=top_kps, types=current_app.config["QUESTION_TYPES"], grades=current_app.config["GRADES"],
        editing_paper=editing_paper, kw=kw, qt=qt, grade=grade, kp_id=kp_id, **bctx,
    )


@bp.route("/api/builder/add", methods=["POST"])
def builder_add():
    data = request.get_json(silent=True) or request.form
    q = None
    if str(data.get("qid") or data.get("question_id") or "").isdigit():
        q = db.session.get(Question, int(data.get("qid") or data.get("question_id")))
    elif data.get("question_id"):
        q = Question.query.filter_by(question_id=str(data["question_id"]).upper()).first()
    if not q or q.audit_status != "approved":
        return jsonify({"ok": False, "error": "试题不存在或未审核"}), 404
    basket = _basket()
    if any(int(x["qid"]) == q.id for x in basket):
        return jsonify({"ok": False, "error": "该题已在组卷篮中，请勿重复添加", "basket_html": _basket_html()}), 400
    if len(basket) >= 200:
        return jsonify({"ok": False, "error": "组卷篮最多容纳 200 道题"}), 400
    try:
        sc = float(data.get("score") or (3.0 if q.is_choice() else q.score))
    except ValueError:
        sc = q.score
    basket.append({"qid": q.id, "score": sc})
    _save_basket(basket)
    return jsonify({"ok": True, "basket_html": _basket_html(), "count": len(basket), "message": f"已将 {q.question_id} 加入组卷篮"})


@bp.route("/api/builder/action", methods=["POST"])
def builder_action():
    data = request.get_json(silent=True) or request.form
    action = data.get("action")
    basket = _basket()
    idx = data.get("index")
    try:
        idx = int(idx) if idx is not None else None
    except (ValueError, TypeError):
        idx = None

    if action == "clear":
        basket = []
        session.pop("editing_paper_id", None)
    elif action == "remove" and idx is not None and 0 <= idx < len(basket):
        basket.pop(idx)
    elif action == "up" and idx is not None and 0 < idx < len(basket):
        basket[idx - 1], basket[idx] = basket[idx], basket[idx - 1]
    elif action == "down" and idx is not None and 0 <= idx < len(basket) - 1:
        basket[idx + 1], basket[idx] = basket[idx], basket[idx + 1]
    elif action == "score" and idx is not None and 0 <= idx < len(basket):
        try:
            score = float(data.get("score"))
            if score < 0.5 or score > 100:
                raise ValueError
            basket[idx]["score"] = score
        except (ValueError, TypeError):
            return jsonify({"ok": False, "error": "分值须在 0.5~100 之间"}), 400
    elif action == "sort_by_type":
        order = {t: i for i, t in enumerate(TYPE_ORDER)}
        qmap = {q.id: q for q in Question.query.filter(Question.id.in_([int(x["qid"]) for x in basket])).all()} if basket else {}
        basket = sorted(basket, key=lambda x: order.get(qmap[x["qid"]].question_type, 99) if x["qid"] in qmap else 99)
    else:
        return jsonify({"ok": False, "error": "不支持的组卷篮操作"}), 400

    _save_basket(basket)
    return jsonify({"ok": True, "basket_html": _basket_html(), "count": len(basket)})


@bp.route("/api/builder/preview")
def builder_preview():
    bctx = _basket_context()
    version = request.args.get("version", "student")
    if version not in VERSION_LABELS:
        version = "student"
    html = render_template("papers/_builder_preview.html", basket_rows=bctx["basket_rows"], version=version, version_label=VERSION_LABELS[version], title=request.args.get("title") or "未保存组卷预览", total=bctx["basket_total"])
    return jsonify({"ok": True, "html": html})


@bp.route("/papers/builder/save", methods=["POST"])
def builder_save():
    bctx = _basket_context()
    rows = bctx["basket_rows"]
    if not rows:
        flash("组卷篮为空，请先添加题目。", "warning")
        return redirect(url_for("papers.paper_builder"))

    edit_id = request.form.get("editing_id", type=int)
    paper = db.session.get(Paper, edit_id) if edit_id else None
    if paper and not _can_edit(paper):
        flash("无权修改该试卷，已另存为新试卷。", "warning")
        paper = None
    if not paper:
        paper = Paper(user_id=current_user.id, mode="manual", status="draft", is_public=False)
        db.session.add(paper)
    paper.title = (request.form.get("title") or "未命名化学试卷").strip()[:200]
    paper.school_name = (request.form.get("school_name") or "").strip()[:120]
    paper.exam_name = (request.form.get("exam_name") or paper.title).strip()[:200]
    paper.grade = request.form.get("grade") or "高三"
    paper.exam_type = request.form.get("exam_type") or "综合测试"
    paper.duration_minutes = max(10, int(request.form.get("duration_minutes") or 90))
    paper.mode = "manual"
    paper.config = dict(paper.config or {})
    paper.config["sort_mode"] = "custom"

    paper.questions.clear()
    db.session.flush()
    for seq, r in enumerate(rows, 1):
        paper.questions.append(PaperQuestion(question_id=r["q"].id, sequence=seq, score=r["score"]))
    db.session.flush()
    paper.recalc_total()
    db.session.commit()

    _save_basket([])
    session.pop("editing_paper_id", None)
    flash(f"试卷「{paper.title}」已保存（{len(rows)} 题，{paper.total_score:g} 分）。", "success")
    return redirect(url_for("papers.paper_detail", pid=paper.id))


@bp.route("/papers/<int:pid>")
def paper_detail(pid):
    paper = db.session.get(Paper, pid)
    if not paper:
        flash("试卷不存在或已被删除。", "warning")
        return redirect(url_for("papers.paper_list"))
    if not _can_view(paper):
        flash("该试卷为私密草稿，仅创建者本人或管理员可查看。", "warning")
        return redirect(url_for("papers.paper_list"))
    version = request.args.get("version", "student")
    if version not in VERSION_LABELS:
        version = "student"
    report = (paper.config or {}).get("report") or {}
    return render_template("paper_detail.html", paper=paper, version=version, version_label=VERSION_LABELS[version], report=report, can_edit=_can_edit(paper), types=current_app_config()["QUESTION_TYPES"])


@bp.route("/papers/<int:pid>/preview")
def paper_print_preview(pid):
    paper = db.session.get(Paper, pid)
    if not paper or not _can_view(paper):
        flash("无权预览该试卷。", "warning")
        return redirect(url_for("papers.paper_list"))
    version = request.args.get("version", "student")
    if version not in VERSION_LABELS:
        version = "student"
    auto_print = request.args.get("print") == "1"
    return render_template("paper_print.html", paper=paper, version=version, version_label=VERSION_LABELS[version], auto_print=auto_print)


@bp.route("/papers/<int:pid>/export.<fmt>")
def paper_export(pid, fmt):
    paper = db.session.get(Paper, pid)
    if not paper or not _can_view(paper):
        flash("无权导出该试卷。", "warning")
        return redirect(url_for("papers.paper_list"))
    version = request.args.get("version", "student")
    if version not in VERSION_LABELS:
        version = "student"
    suffix = VERSION_LABELS[version]
    try:
        if fmt == "pdf":
            data = export_paper_pdf(paper, version)
            mimetype = "application/pdf"
            filename = f"{paper.title}_{suffix}.pdf"
        elif fmt == "docx":
            data = export_paper_docx(paper, version)
            mimetype = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            filename = f"{paper.title}_{suffix}.docx"
        else:
            flash("仅支持 PDF 与 Word DOCX 导出。", "warning")
            return redirect(url_for("papers.paper_detail", pid=pid))
        resp = make_response(data)
        resp.headers["Content-Type"] = mimetype
        resp.headers["Content-Disposition"] = _content_disposition(filename)
        return resp
    except Exception as exc:
        db.session.rollback()
        from flask import current_app

        current_app.logger.exception("试卷导出失败 paper=%s fmt=%s", pid, fmt)
        flash(f"导出失败：{str(exc)[:200]}。可改用“打印预览”通过浏览器打印为 PDF。", "danger")
        return redirect(url_for("papers.paper_detail", pid=pid))


def _content_disposition(filename: str) -> str:
    from urllib.parse import quote

    fallback = "chemistry_paper" + (".pdf" if filename.lower().endswith(".pdf") else ".docx")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename)}"


@bp.route("/papers/<int:pid>/meta", methods=["POST"])
def paper_meta_update(pid):
    paper = db.session.get(Paper, pid)
    if not paper or not _can_edit(paper):
        flash("无权修改该试卷。", "danger")
        return redirect(url_for("papers.paper_list"))
    paper.title = (request.form.get("title") or paper.title).strip()[:200]
    paper.school_name = (request.form.get("school_name") or "").strip()[:120]
    paper.exam_type = (request.form.get("exam_type") or paper.exam_type).strip()[:40]
    paper.grade = request.form.get("grade") if request.form.get("grade") in ("高一", "高二", "高三") else paper.grade
    try:
        paper.duration_minutes = max(10, min(300, int(request.form.get("duration_minutes") or paper.duration_minutes)))
    except ValueError:
        pass
    db.session.commit()
    flash("试卷基本信息已更新。", "success")
    return redirect(url_for("papers.paper_detail", pid=pid))


@bp.route("/papers/<int:pid>/publish", methods=["POST"])
def paper_publish_toggle(pid):
    paper = db.session.get(Paper, pid)
    if not paper or not _can_edit(paper):
        return jsonify({"ok": False, "error": "无权操作"}), 403
    jdata = request.get_json(silent=True) or {}
    make_public = (request.form.get("public") or jdata.get("public")) in ("1", "true", True, "on")
    paper.is_public = bool(make_public)
    paper.status = "published" if make_public else "draft"
    db.session.commit()
    flash("试卷已发布公开，其他激活用户可在试卷中心查看与在线答题。" if make_public else "试卷已转为私有草稿。", "success")
    return redirect(url_for("papers.paper_detail", pid=pid))


@bp.route("/papers/<int:pid>/delete", methods=["POST"])
def paper_delete(pid):
    paper = db.session.get(Paper, pid)
    if not paper or not _can_edit(paper):
        flash("无权删除该试卷。", "danger")
        return redirect(url_for("papers.paper_list"))
    db.session.delete(paper)
    db.session.commit()
    flash("试卷已删除（历史答题记录保留，试卷关联置空）。", "success")
    return redirect(url_for("papers.paper_list", tab="mine"))


@bp.route("/papers/<int:pid>/item/<int:item_id>", methods=["POST"])
def paper_item_action(pid, item_id):
    paper = db.session.get(Paper, pid)
    if not paper or not _can_edit(paper):
        if request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"ok": False, "error": "无权修改该试卷"}), 403
        flash("无权修改该试卷。", "danger")
        return redirect(url_for("papers.paper_list"))
    data = request.get_json(silent=True) or request.form
    action = data.get("action")
    pq = next((x for x in paper.questions if x.id == item_id), None)
    if not pq:
        flash("未找到该试卷条目。", "warning")
        return redirect(url_for("papers.paper_detail", pid=pid))

    ordered = list(paper.questions)
    idx = ordered.index(pq)
    if action == "remove":
        paper.questions.remove(pq)
        db.session.delete(pq)
        ordered = [x for x in ordered if x.id != item_id]
    elif action == "up" and idx > 0:
        ordered[idx - 1], ordered[idx] = ordered[idx], ordered[idx - 1]
    elif action == "down" and idx < len(ordered) - 1:
        ordered[idx + 1], ordered[idx] = ordered[idx], ordered[idx + 1]
    elif action == "score":
        try:
            sc = float(data.get("score"))
            if not (0.5 <= sc <= 100):
                raise ValueError
            pq.score = sc
        except (ValueError, TypeError):
            flash("分值须在 0.5~100 之间。", "warning")
            return redirect(url_for("papers.paper_detail", pid=pid))
    elif action == "move_to":
        try:
            new_pos = max(0, min(len(ordered) - 1, int(data.get("position", idx + 1)) - 1))
            ordered.pop(idx)
            ordered.insert(new_pos, pq)
        except (ValueError, TypeError):
            pass
    else:
        flash("不支持的操作。", "warning")
        return redirect(url_for("papers.paper_detail", pid=pid))

    for seq, item in enumerate(ordered, 1):
        item.sequence = seq
    paper.recalc_total()
    db.session.commit()
    if request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify({"ok": True})
    flash("题目顺序或分值已更新。", "success")
    return redirect(url_for("papers.paper_detail", pid=pid))


@bp.route("/papers/<int:pid>/replace", methods=["POST"])
def paper_replace(pid):
    paper = db.session.get(Paper, pid)
    if not paper or not _can_edit(paper):
        return jsonify({"ok": False, "error": "无权修改"}), 403
    data = request.get_json(silent=True) or request.form
    old_item = None
    if data.get("paper_question_id"):
        old_item = next((x for x in paper.questions if x.id == int(data["paper_question_id"])), None)
    if old_item is None and data.get("old_question_pk"):
        old_item = next((x for x in paper.questions if x.question_id == int(data["old_question_pk"])), None)
    new_q = db.session.get(Question, int(data["new_question_id"])) if str(data.get("new_question_id", "")).isdigit() else None
    if not old_item or not new_q or new_q.audit_status != "approved":
        return jsonify({"ok": False, "error": "替换参数无效"}), 400
    if new_q.id != old_item.question_id and any(x.question_id == new_q.id for x in paper.questions):
        return jsonify({"ok": False, "error": "该候选题已在试卷中，不能重复替换"}), 400
    old_item.question_id = new_q.id
    if not data.get("keep_score"):
        old_item.score = 3.0 if new_q.is_choice() else new_q.score
    db.session.flush()
    paper.recalc_total()
    db.session.commit()
    return jsonify({"ok": True, "message": f"已替换为 {new_q.question_id}"})


@bp.route("/papers/<int:pid>/regenerate", methods=["POST"])
def paper_regenerate(pid):
    paper = db.session.get(Paper, pid)
    if not paper or not _can_edit(paper):
        flash("无权重新生成该试卷。", "danger")
        return redirect(url_for("papers.paper_list"))
    if paper.mode != "smart" or not (paper.config or {}).get("params"):
        flash("手动组卷试卷不支持按智能条件重新生成，请在手动组卷页编辑。", "warning")
        return redirect(url_for("papers.paper_detail", pid=pid))
    import random

    params = dict(paper.config["params"])
    params["seed"] = random.randint(1, 99999999)
    selection, report = smart_select(params)
    if not selection:
        flash("重新生成失败：没有符合条件的题目，原试卷未改动。", "danger")
        return redirect(url_for("papers.paper_detail", pid=pid))
    write_questions_to_paper(paper, selection)
    paper.config = {"params": params, "report": report}
    db.session.commit()
    flash(f"已按原条件重新抽取试卷（新随机种子），当前 {len(selection)} 题，{paper.total_score:g} 分。" + (f" 仍有提示：{'；'.join(report['shortages'][:3])}" if report["shortages"] else ""), "success" if not report["shortages"] else "warning")
    return redirect(url_for("papers.paper_detail", pid=pid))


@bp.route("/papers/<int:pid>/answer")
def paper_answer(pid):
    paper = db.session.get(Paper, pid)
    if not paper or not _can_view(paper):
        flash("无权作答该试卷。", "warning")
        return redirect(url_for("papers.paper_list"))
    if not paper.questions:
        flash("该试卷暂无题目。", "warning")
        return redirect(url_for("papers.paper_detail", pid=pid))
    return render_template("paper_answer.html", paper=paper)


@bp.route("/papers/<int:pid>/submit", methods=["POST"])
def paper_submit(pid):
    paper = db.session.get(Paper, pid)
    if not paper or not _can_view(paper):
        flash("无权提交该试卷。", "warning")
        return redirect(url_for("papers.paper_list"))
    detail = []
    answers = {}
    total_score = 0.0
    for pq in paper.questions:
        q = pq.question
        raw_vals = request.form.getlist(f"q_{q.id}")
        ua = "、".join([x for x in raw_vals if x]) if q.question_type == "不定项选择题" else (raw_vals[0] if raw_vals else "")
        ua = ua.strip()
        correct, auto_score = check_user_answer(q, ua)
        # 按试卷分值计算本题得分
        earned = (pq.score if correct is True else (auto_score if correct is False else 0.0)) if q.is_choice() else (pq.score if correct is True else 0.0)
        if correct is False:
            earned = 0.0
        total_score += earned
        answers[q.question_id] = ua
        detail.append({
            "paper_question_id": pq.id, "question_pk": q.id, "question_id": q.question_id,
            "question_type": q.question_type, "user_answer": ua, "correct": correct,
            "score": earned, "max_score": pq.score, "needs_self_grade": correct is None,
        })
        if correct is False:
            record_wrong(current_user.id, q, ua)
        elif correct is True:
            WrongQuestion.query.filter_by(user_id=current_user.id, question_id=q.id).update({"mastered": True})

    duration = request.form.get("duration_seconds", 0, type=int)
    rec = ExamRecord(
        user_id=current_user.id, paper_id=paper.id, mode="paper", answers=answers,
        detail=detail, score=round(total_score, 2), total_score=round(sum(x["max_score"] for x in detail), 2),
        duration_seconds=max(0, duration),
    )
    db.session.add(rec)
    db.session.commit()
    flash("交卷成功！客观题已自动批改；主观题可在成绩页对照参考答案进行自评，自评后错题本与得分会自动更新。", "success")
    return redirect(url_for("papers.exam_record_detail", rid=rec.id))


@bp.route("/exam-records/<int:rid>")
def exam_record_detail(rid):
    rec = ExamRecord.query.get_or_404(rid)
    if rec.user_id != current_user.id and not current_user.is_admin:
        flash("无权查看他人的答题记录。", "danger")
        return redirect(url_for("index.home"))
    # 组装题目对象避免页面逐条查询
    pks = [d.get("question_pk") for d in rec.detail if d.get("question_pk")]
    qmap = {q.id: q for q in Question.query.filter(Question.id.in_(pks)).all()} if pks else {}
    return render_template("exam_record.html", rec=rec, qmap=qmap)


@bp.route("/exam-records/<int:rid>/self-grade", methods=["POST"])
def exam_record_self_grade(rid):
    rec = ExamRecord.query.get_or_404(rid)
    if rec.user_id != current_user.id:
        return jsonify({"ok": False, "error": "只能对自己的答卷进行自评"}), 403
    data = request.get_json(silent=True) or request.form
    qpk = int(data.get("question_pk") or 0)
    correct = str(data.get("correct")) in ("1", "true", "True", True)
    detail = []
    changed = False
    for d in rec.detail:
        d = dict(d)
        if d.get("question_pk") == qpk and (d.get("correct") is None or d.get("self_graded")):
            d["correct"] = correct
            d["self_graded"] = True
            d["needs_self_grade"] = False
            d["score"] = d["max_score"] if correct else 0.0
            q = db.session.get(Question, qpk)
            if q:
                if not correct:
                    record_wrong(current_user.id, q, d.get("user_answer", ""))
                else:
                    wq = WrongQuestion.query.filter_by(user_id=current_user.id, question_id=q.id).first()
                    if wq:
                        wq.mastered = True
            changed = True
        detail.append(d)
    if not changed:
        return jsonify({"ok": False, "error": "未找到可自评的主观题条目"}), 400
    rec.detail = detail
    rec.score = round(sum(d.get("score", 0) for d in detail), 2)
    db.session.commit()
    return jsonify({"ok": True, "score": rec.score, "correct": correct})
