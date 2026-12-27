from collections import Counter

from flask import Blueprint, render_template, request
from sqlalchemy import func

from extensions import db
from models.knowledge import KnowledgePoint
from models.question import Question, QuestionKnowledge
from services.question_service import descendant_ids, get_favorite_ids

bp = Blueprint("knowledge", __name__)


@bp.route("/knowledge")
def knowledge_index():
    all_kps = KnowledgePoint.query.order_by(KnowledgePoint.sort_order).all()
    top_kps = [p for p in all_kps if p.parent_id is None]
    children_map = {}
    for p in all_kps:
        if p.parent_id:
            children_map.setdefault(p.parent_id, []).append(p)

    counts_rows = (
        db.session.query(QuestionKnowledge.knowledge_point_id, func.count(func.distinct(Question.id)))
        .join(Question, Question.id == QuestionKnowledge.question_id)
        .filter(Question.audit_status == "approved")
        .group_by(QuestionKnowledge.knowledge_point_id).all()
    )
    direct_counts = {kid: int(cnt) for kid, cnt in counts_rows}
    # 父节点统计包含全部子节点并去重
    agg_counts = {}
    for top in top_kps:
        ids = descendant_ids([top.id], all_kps)
        agg_counts[top.id] = Question.query.filter(Question.audit_status == "approved", Question.knowledge_links.any(QuestionKnowledge.knowledge_point_id.in_(ids))).count()

    modules = {}
    for top in top_kps:
        modules.setdefault(top.module, []).append(top)
    return render_template("knowledge.html", modules=modules, children_map=children_map, direct_counts=direct_counts, agg_counts=agg_counts, total_kp=len(all_kps))


@bp.route("/knowledge/<int:kid>")
def knowledge_detail(kid):
    kp = KnowledgePoint.query.get_or_404(kid)
    include_children = request.args.get("include_children", "1") != "0"
    ids = descendant_ids([kp.id]) if include_children else {kp.id}
    page = max(1, request.args.get("page", 1, type=int))
    qtype = request.args.get("question_type") or ""
    diff = request.args.get("difficulty") or ""
    query = Question.query.filter(Question.audit_status == "approved", Question.knowledge_links.any(QuestionKnowledge.knowledge_point_id.in_(ids)))
    if qtype:
        query = query.filter(Question.question_type == qtype)
    if diff:
        query = query.filter(Question.difficulty == diff)
    pagination = query.order_by(Question.views_count.desc(), Question.id.desc()).paginate(page=page, per_page=10, error_out=False)
    children = [p for p in KnowledgePoint.query.filter_by(parent_id=kp.id).order_by(KnowledgePoint.sort_order).all()]
    parent = kp.parent
    siblings = [p for p in (parent.children if parent else [kp]) if p.id != kp.id][:12]
    from flask import current_app
    from flask_login import current_user

    return render_template(
        "knowledge_detail.html", kp=kp, children=children, parent=parent, siblings=siblings,
        pagination=pagination, questions=pagination.items, include_children=include_children,
        fav_ids=get_favorite_ids(current_user.id),
        types=current_app.config["QUESTION_TYPES"], difficulties=current_app.config["DIFFICULTIES"],
    )
