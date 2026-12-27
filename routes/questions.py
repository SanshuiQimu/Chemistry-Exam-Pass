import re
from datetime import datetime, timezone

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import case, func, or_

from extensions import db
from models.knowledge import KnowledgePoint
from models.question import Question, QuestionKnowledge
from models.user import ExamRecord, Favorite, ViewHistory, WrongQuestion
from services.question_service import (
    check_user_answer,
    descendant_ids,
    find_similar_questions,
    get_favorite_ids,
    record_wrong,
)

bp = Blueprint("questions", __name__)


def _multi(name: str) -> list[str]:
    vals = request.args.getlist(name)
    out = []
    for v in vals:
        for part in re.split(r"[,，]", str(v)):
            if part.strip():
                out.append(part.strip())
    return list(dict.fromkeys(out))


def build_question_filter(args=None, approved_only=True):
    args = args or request.args
    query = Question.query
    if approved_only:
        query = query.filter(Question.audit_status == "approved")

    def mvals(name):
        vals = args.getlist(name) if hasattr(args, "getlist") else []
        if not vals and args.get(name):
            vals = [args.get(name)]
        out = []
        for v in vals:
            out.extend(x.strip() for x in re.split(r"[,，]", str(v)) if x.strip())
        return list(dict.fromkeys(out))

    keyword = (args.get("q") or args.get("keyword") or "").strip()[:200]
    if keyword:
        like = f"%{keyword}%"
        from models.question import QuestionOption

        query = query.outerjoin(QuestionOption, QuestionOption.question_id == Question.id).filter(
            or_(Question.plain_text.ilike(like), Question.content.ilike(like), Question.source_name.ilike(like), Question.question_id.ilike(like), QuestionOption.content.ilike(like))
        ).distinct()

    for param, column in [
        ("grade", Question.grade), ("question_type", Question.question_type),
        ("difficulty", Question.difficulty), ("source_type", Question.source_type),
        ("region", Question.region), ("year", Question.year),
    ]:
        vals = mvals(param)
        if vals:
            if column == Question.year:
                query = query.filter(column.in_([int(v) for v in vals if v.isdigit()]))
            else:
                query = query.filter(column.in_(vals))

    kps = [int(x) for x in mvals("kp") if x.isdigit()]
    if kps:
        ids = descendant_ids(kps)
        query = query.filter(Question.knowledge_links.any(QuestionKnowledge.knowledge_point_id.in_(ids)))

    if args.get("has_answer") == "1":
        query = query.filter(Question.answer_status == "complete")
    if args.get("has_analysis") == "1":
        query = query.filter(Question.analysis_status == "complete")
    return query, keyword


def _sidebar_data():
    grades = current_app_grades()
    types = current_app_types()
    diffs = ["基础", "中等", "较难", "高考压轴"]
    sources = ["全国高考真题", "各省市高考真题", "模拟考试", "月考", "期中考试", "期末考试", "专题训练", "自主原创题"]
    years = [r[0] for r in db.session.query(Question.year).filter(Question.audit_status == "approved", Question.year.isnot(None)).distinct().order_by(Question.year.desc()).all()]
    regions = [r[0] for r in db.session.query(Question.region).filter(Question.audit_status == "approved", Question.region.isnot(None), Question.region != "").distinct().order_by(Question.region).all()]
    kps = KnowledgePoint.query.order_by(KnowledgePoint.sort_order).all()
    top_kps = [p for p in kps if p.parent_id is None]
    children_map = {}
    for p in kps:
        if p.parent_id:
            children_map.setdefault(p.parent_id, []).append(p)
    # 题型与难度数据库实际数量（仅已审核）
    type_counts = dict(db.session.query(Question.question_type, func.count(Question.id)).filter(Question.audit_status == "approved").group_by(Question.question_type).all())
    return {"grades": grades, "types": types, "diffs": diffs, "sources": sources, "years": years, "regions": regions, "top_kps": top_kps, "children_map": children_map, "type_counts": type_counts}


def current_app_grades():
    from flask import current_app

    return current_app.config["GRADES"]


def current_app_types():
    from flask import current_app

    return current_app.config["QUESTION_TYPES"]


@bp.route("/questions")
def question_list():
    query, keyword = build_question_filter()
    sort = request.args.get("sort", "relevance" if keyword else "newest")
    page = max(1, request.args.get("page", 1, type=int))
    per_page = request.args.get("per_page", 12, type=int)
    if per_page not in (12, 20, 40):
        per_page = 12

    if sort == "hot":
        query = query.order_by(Question.views_count.desc(), Question.id.desc())
    elif sort == "oldest":
        query = query.order_by(Question.id.asc())
    elif sort == "score":
        query = query.order_by(Question.score.desc(), Question.id.desc())
    elif sort == "relevance" and keyword:
        like = f"%{keyword}%"
        rel = case(
            (Question.plain_text.ilike(like), 4),
            (Question.source_name.ilike(like), 2),
            else_=0,
        )
        query = query.order_by(rel.desc(), Question.views_count.desc(), Question.id.desc())
    else:
        sort = "newest"
        query = query.order_by(Question.id.desc())

    pagination = query.paginate(page=page, per_page=per_page, error_out=False)
    fav_ids = get_favorite_ids(current_user.id)
    data = _sidebar_data()
    selected = {k: _multi(k) for k in ("grade", "question_type", "difficulty", "source_type", "region", "year", "kp")}
    return render_template(
        "questions.html", pagination=pagination, questions=pagination.items, fav_ids=fav_ids,
        keyword=keyword, sort=sort, per_page=per_page, selected=selected, **data,
    )


@bp.route("/questions/<qcode>")
def question_detail(qcode):
    q = None
    if qcode.upper().startswith("QWC"):
        q = Question.query.filter_by(question_id=qcode.upper()).first()
    elif qcode.isdigit():
        q = db.session.get(Question, int(qcode))
    if not q:
        flash("未找到该试题（可能已被删除或编号有误）。", "warning")
        return redirect(url_for("questions.question_list"))
    if q.audit_status != "approved" and not current_user.is_admin and q.created_by_id != current_user.id:
        flash("该试题尚未审核公开，暂不可查看。", "warning")
        return redirect(url_for("questions.question_list"))

    q.views_count = (q.views_count or 0) + 1
    hist = ViewHistory.query.filter_by(user_id=current_user.id, question_id=q.id).first()
    if hist:
        hist.viewed_at = datetime.now(timezone.utc)
    else:
        db.session.add(ViewHistory(user_id=current_user.id, question_id=q.id))
    db.session.commit()

    is_fav = Favorite.query.filter_by(user_id=current_user.id, question_id=q.id).first() is not None
    similar = find_similar_questions(q)
    prev_q = Question.query.filter(Question.id < q.id, Question.audit_status == "approved").order_by(Question.id.desc()).first()
    next_q = Question.query.filter(Question.id > q.id, Question.audit_status == "approved").order_by(Question.id.asc()).first()
    basket_ids = [item.get("qid") for item in (session_get_basket())]
    return render_template("question_detail.html", q=q, is_fav=is_fav, similar=similar, prev_q=prev_q, next_q=next_q, in_basket=q.id in basket_ids)


def session_get_basket():
    from flask import session

    return session.get("paper_basket", [])


@bp.route("/questions/<int:qid>/favorite", methods=["POST"])
def toggle_favorite(qid):
    q = db.session.get(Question, qid)
    if not q:
        return jsonify({"ok": False, "error": "试题不存在"}), 404
    fav = Favorite.query.filter_by(user_id=current_user.id, question_id=qid).first()
    if fav:
        db.session.delete(fav)
        is_fav = False
    else:
        db.session.add(Favorite(user_id=current_user.id, question_id=qid))
        is_fav = True
    db.session.commit()
    if request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify({"ok": True, "is_favorite": is_fav})
    flash("已收藏本题" if is_fav else "已取消收藏", "success")
    return redirect(request.referrer or url_for("questions.question_detail", qcode=q.question_id))


@bp.route("/questions/<int:qid>/practice", methods=["POST"])
def practice(qid):
    q = db.session.get(Question, qid)
    if not q or q.audit_status != "approved":
        return jsonify({"ok": False, "error": "试题不可练习"}), 404
    data = request.get_json(silent=True) or request.form
    ua = data.get("answer", "")
    self_correct = data.get("self_correct")
    if self_correct is not None and str(self_correct) in ("0", "1"):
        correct = str(self_correct) == "1"
        score = q.score if correct else 0.0
        needs_self = False
    else:
        correct, score = check_user_answer(q, ua)
        needs_self = correct is None
        if needs_self:
            score = 0.0

    if not needs_self:
        rec = ExamRecord(
            user_id=current_user.id, paper_id=None, mode="practice",
            answers={q.question_id: str(ua)}, score=score, total_score=q.score,
            detail=[{"question_id": q.question_id, "question_pk": q.id, "user_answer": str(ua), "correct": correct, "score": score, "max_score": q.score}],
            duration_seconds=int(data.get("duration_seconds") or 0),
        )
        db.session.add(rec)
        if correct is False:
            record_wrong(current_user.id, q, str(ua))
        elif correct is True:
            WrongQuestion.query.filter_by(user_id=current_user.id, question_id=q.id).update({"mastered": True})
        db.session.commit()

    return jsonify({
        "ok": True, "correct": correct, "needs_self_check": needs_self, "score": score, "max_score": q.score,
        "answer_html": q.correct_answer or "<p>暂未收录参考答案</p>",
        "analysis_html": q.detailed_analysis or "<p>暂未收录详细解析</p>",
        "question_id": q.question_id,
    })


@bp.route("/api/questions/candidates")
def candidates_api():
    """试卷手动替换候选接口（供组卷页调用）。"""
    qid = request.args.get("exclude_ids", "")
    exclude = {int(x) for x in re.findall(r"\d+", qid)}
    query = Question.query.filter(Question.audit_status == "approved")
    if exclude:
        query = query.filter(Question.id.notin_(exclude))
    qt = request.args.get("question_type")
    if qt:
        query = query.filter(Question.question_type == qt)
    grade = request.args.get("grade")
    if grade and grade != "全部":
        query = query.filter(Question.grade == grade)
    diff = request.args.get("difficulty")
    if diff:
        query = query.filter(Question.difficulty == diff)
    kw = (request.args.get("q") or "").strip()
    if kw:
        query = query.filter(Question.plain_text.ilike(f"%{kw}%"))
    rows = query.order_by(Question.id.desc()).limit(20).all()
    return jsonify({"ok": True, "items": [{
        "id": x.id, "question_id": x.question_id, "question_type": x.question_type,
        "difficulty": x.difficulty, "grade": x.grade, "score": x.score,
        "preview": x.plain_text[:110],
        "knowledge": [k.name for k in x.knowledge_points],
        "url": url_for("questions.question_detail", qcode=x.question_id),
    } for x in rows]})
