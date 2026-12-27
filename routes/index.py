from sqlalchemy import func

from flask import Blueprint, current_app, jsonify, redirect, send_from_directory, url_for
from flask_login import current_user

from extensions import db
from models.knowledge import KnowledgePoint
from models.paper import Paper
from models.question import Question, QuestionKnowledge
from models.source import DataSource, ImportTask, UploadedFile
from models.user import Favorite, WrongQuestion
from services.storage_service import media_response, s3_enabled

bp = Blueprint("index", __name__)


@bp.route("/health")
def health():
    db_ok = True
    db_error = ""
    try:
        db.session.execute(db.text("SELECT 1"))
    except Exception as exc:
        db_ok = False
        db_error = str(exc)[:120]
    return jsonify({
        "status": "ok" if db_ok else "degraded",
        "database": "connected" if db_ok else "error",
        "db_type": db.engine.url.get_backend_name(),
        "database_detail": db_error,
        "storage": "s3" if s3_enabled() else "local",
        "ai_configured": bool(current_app.config.get("AI_API_KEY")),
    }), (200 if db_ok else 503)


@bp.route("/")
def home():
    approved_q = Question.query.filter_by(audit_status="approved")
    total_questions = approved_q.count()
    total_papers = Paper.query.filter(db.or_(Paper.is_public == True, Paper.status == "published")).count()  # noqa: E712
    total_kp = KnowledgePoint.query.count()
    pending_count = Question.query.filter_by(audit_status="pending").count() if current_user.is_admin else 0

    # 专区只统计数据库中真实 source_type 与 year 的已审核题目
    zone_defs = [
        ("高考真题专区", "汇聚全国卷与各省份高考真题（按来源字段严格区分，不以模拟题冒充真题）", ["全国高考真题", "各省市高考真题"], "linear-gradient(135deg,#1d4ed8,#3b82f6)"),
        ("各省市模拟试题专区", "收录各省市调研考、一模二模与联考模拟试卷精选试题", ["模拟考试"], "linear-gradient(135deg,#0f766e,#14b8a6)"),
        ("月考·期中·期末专区", "覆盖同步教学进度的阶段性检测试题", ["月考", "期中考试", "期末考试"], "linear-gradient(135deg,#b45309,#f59e0b)"),
        ("专题训练专区", "按化学核心模块与易错专题组织的专项突破训练", ["专题训练", "自主原创题"], "linear-gradient(135deg,#7c3aed,#a855f7)"),
    ]
    zones = []
    for title, desc, stypes, bg in zone_defs:
        count = approved_q.filter(Question.source_type.in_(stypes)).count()
        sample_qs = approved_q.filter(Question.source_type.in_(stypes)).order_by(Question.id.desc()).limit(3).all()
        zones.append({"title": title, "desc": desc, "stypes": stypes, "count": count, "bg": bg, "samples": sample_qs})

    latest_questions = approved_q.order_by(Question.created_at.desc(), Question.id.desc()).limit(8).all()
    hot_questions = approved_q.order_by(Question.views_count.desc(), Question.id.desc()).limit(10).all()
    recommended_papers = Paper.query.filter(db.or_(Paper.is_public == True, Paper.status == "published")).order_by(Paper.updated_at.desc()).limit(6).all()  # noqa: E712

    # 高频知识点：按已审核题目的关联次数聚合
    top_rows = (
        db.session.query(KnowledgePoint, func.count(QuestionKnowledge.question_id).label("cnt"))
        .join(QuestionKnowledge, KnowledgePoint.id == QuestionKnowledge.knowledge_point_id)
        .join(Question, Question.id == QuestionKnowledge.question_id)
        .filter(Question.audit_status == "approved")
        .group_by(KnowledgePoint.id)
        .order_by(func.count(QuestionKnowledge.question_id).desc())
        .limit(12)
        .all()
    )
    hot_kps = [(kp, int(cnt)) for kp, cnt in top_rows]

    recent_papers = Paper.query.filter(Paper.user_id == current_user.id).order_by(Paper.updated_at.desc()).limit(5).all()
    my_stats = {
        "favorites": Favorite.query.filter_by(user_id=current_user.id).count(),
        "wrong": WrongQuestion.query.filter_by(user_id=current_user.id, mastered=False).count(),
        "papers": Paper.query.filter_by(user_id=current_user.id).count(),
        "tasks": ImportTask.query.filter_by(user_id=current_user.id).count(),
    }
    stats = {"questions": total_questions, "papers": total_papers, "knowledge": total_kp, "pending": pending_count}
    return render_template("index.html", stats=stats, zones=zones, latest_questions=latest_questions, hot_questions=hot_questions, recommended_papers=recommended_papers, hot_kps=hot_kps, recent_papers=recent_papers, my_stats=my_stats)


from flask import render_template  # noqa: E402


@bp.route("/uploads/<path:filename>")
def uploaded_file(filename):
    return send_from_directory(current_app.config["UPLOAD_DIR"], filename, conditional=True)


@bp.route("/media/<path:storage_key>")
def media_file(storage_key):
    return media_response(storage_key)


@bp.route("/favicon.ico")
def favicon():
    return redirect(url_for("static", filename="images/favicon.svg"))
