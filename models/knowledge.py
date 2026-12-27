from datetime import datetime, timezone

from extensions import db


def utcnow():
    return datetime.now(timezone.utc)


class KnowledgePoint(db.Model):
    __tablename__ = "knowledge_points"

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(60), unique=True, nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False, index=True)
    module = db.Column(db.String(120), nullable=False, index=True)
    grade = db.Column(db.String(20), default="通用", nullable=False, index=True)
    parent_id = db.Column(db.Integer, db.ForeignKey("knowledge_points.id", ondelete="CASCADE"), nullable=True, index=True)
    external_id = db.Column(db.String(60), default="", index=True)  # 外部知识点ID（如组卷网 zsd...）
    description = db.Column(db.Text, default="", nullable=False)
    core_concepts = db.Column(db.Text, default="", nullable=False)
    formulas = db.Column(db.Text, default="", nullable=False)
    equations = db.Column(db.Text, default="", nullable=False)
    exam_points = db.Column(db.Text, default="", nullable=False)
    common_mistakes = db.Column(db.Text, default="", nullable=False)
    sort_order = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    parent = db.relationship("KnowledgePoint", remote_side=[id], backref=db.backref("children", lazy="selectin", order_by="KnowledgePoint.sort_order"))
    question_links = db.relationship("QuestionKnowledge", back_populates="knowledge_point", cascade="all, delete-orphan", lazy="dynamic")

    @property
    def question_count(self):
        return self.question_links.join(Question, QuestionKnowledge.question_id == Question.id).filter(Question.audit_status == "approved").count()


from models.question import Question, QuestionKnowledge  # noqa: E402  避免循环导入
