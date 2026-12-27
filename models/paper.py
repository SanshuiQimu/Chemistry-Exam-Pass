import secrets
from datetime import datetime, timezone

from extensions import db


def utcnow():
    return datetime.now(timezone.utc)


class Paper(db.Model):
    __tablename__ = "papers"

    id = db.Column(db.Integer, primary_key=True)
    paper_code = db.Column(db.String(20), unique=True, nullable=False, default=lambda: "P" + secrets.token_hex(5).upper())
    title = db.Column(db.String(200), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    school_name = db.Column(db.String(120), default="", nullable=False)
    exam_name = db.Column(db.String(200), default="", nullable=False)
    grade = db.Column(db.String(20), default="高三", nullable=False, index=True)
    exam_type = db.Column(db.String(40), default="综合测试", nullable=False)
    duration_minutes = db.Column(db.Integer, default=90, nullable=False)
    total_score = db.Column(db.Float, default=100.0, nullable=False)
    mode = db.Column(db.String(20), default="manual", nullable=False)  # manual / smart
    config = db.Column(db.JSON, default=dict, nullable=False)
    status = db.Column(db.String(20), default="draft", nullable=False, index=True)  # draft / published
    is_public = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    questions = db.relationship("PaperQuestion", back_populates="paper", cascade="all, delete-orphan", order_by="PaperQuestion.sequence", lazy="selectin")
    owner = db.relationship("User", foreign_keys=[user_id])

    def recalc_total(self):
        self.total_score = round(sum(item.score for item in self.questions), 2)

    def to_summary(self):
        return {
            "id": self.id,
            "title": self.title,
            "grade": self.grade,
            "total_score": self.total_score,
            "count": len(self.questions),
            "status": self.status,
        }


class PaperQuestion(db.Model):
    __tablename__ = "paper_questions"

    id = db.Column(db.Integer, primary_key=True)
    paper_id = db.Column(db.Integer, db.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False, index=True)
    question_id = db.Column(db.Integer, db.ForeignKey("questions.id", ondelete="CASCADE"), nullable=False, index=True)
    sequence = db.Column(db.Integer, default=1, nullable=False)
    score = db.Column(db.Float, default=3.0, nullable=False)

    paper = db.relationship("Paper", back_populates="questions")
    question = db.relationship("Question")

    __table_args__ = (db.UniqueConstraint("paper_id", "question_id", name="uq_paper_question"),)
