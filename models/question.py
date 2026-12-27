from datetime import datetime, timezone

from extensions import db


def utcnow():
    return datetime.now(timezone.utc)


question_knowledge_table_name = "question_knowledge"


class Question(db.Model):
    __tablename__ = "questions"

    id = db.Column(db.Integer, primary_key=True)
    question_id = db.Column(db.String(16), unique=True, nullable=False, index=True)  # QWC + 6位36进制序号
    content = db.Column(db.Text, nullable=False)
    plain_text = db.Column(db.Text, default="", nullable=False)
    question_type = db.Column(db.String(30), nullable=False, index=True)
    grade = db.Column(db.String(10), default="高三", nullable=False, index=True)
    difficulty = db.Column(db.String(20), default="中等", nullable=False, index=True)
    score = db.Column(db.Float, default=3.0, nullable=False)
    score_rate = db.Column(db.Float, nullable=True)  # 来源页公开得分率（若有）
    source_type = db.Column(db.String(30), default="自主原创题", nullable=False, index=True)
    source_name = db.Column(db.String(240), default="", nullable=False)
    source_url = db.Column(db.Text, default="", nullable=False)
    year = db.Column(db.Integer, nullable=True, index=True)
    region = db.Column(db.String(40), default="", index=True)
    exam_type = db.Column(db.String(40), default="", nullable=False)
    school = db.Column(db.String(120), default="", nullable=False)
    license_note = db.Column(db.String(240), default="", nullable=False)
    authorization_status = db.Column(db.String(30), default="待核验", nullable=False)
    is_ai_generated = db.Column(db.Boolean, default=False, nullable=False)
    audit_status = db.Column(db.String(20), default="pending", nullable=False, index=True)  # pending / approved / rejected
    answer_status = db.Column(db.String(20), default="complete", nullable=False)  # complete / missing_answer
    analysis_status = db.Column(db.String(20), default="missing_analysis", nullable=False)
    content_hash = db.Column(db.String(64), default="", index=True)
    views_count = db.Column(db.Integer, default=0, nullable=False)
    created_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    options = db.relationship("QuestionOption", back_populates="question", cascade="all, delete-orphan", order_by="QuestionOption.sort_order", lazy="selectin")
    answer = db.relationship("Answer", back_populates="question", cascade="all, delete-orphan", uselist=False, lazy="selectin")
    analysis = db.relationship("Analysis", back_populates="question", cascade="all, delete-orphan", uselist=False, lazy="selectin")
    knowledge_links = db.relationship("QuestionKnowledge", back_populates="question", cascade="all, delete-orphan", lazy="selectin")
    question_images = db.relationship("QuestionImage", back_populates="question", cascade="all, delete-orphan", lazy="selectin")

    @property
    def knowledge_points(self):
        return [link.knowledge_point for link in self.knowledge_links if link.knowledge_point]

    @property
    def images(self):
        urls = [img.url or img.storage_key for img in self.question_images]
        return [u for u in urls if u]

    @property
    def correct_answer(self):
        return self.answer.content if self.answer else ""

    @property
    def detailed_analysis(self):
        return self.analysis.content if self.analysis else ""

    def is_choice(self):
        return self.question_type in ("单项选择题", "不定项选择题")

    def __repr__(self):
        return f"<Question {self.question_id}>"


class QuestionOption(db.Model):
    __tablename__ = "question_options"

    id = db.Column(db.Integer, primary_key=True)
    question_id = db.Column(db.Integer, db.ForeignKey("questions.id", ondelete="CASCADE"), nullable=False, index=True)
    label = db.Column(db.String(8), nullable=False)  # A/B/C/D...
    content = db.Column(db.Text, nullable=False)
    sort_order = db.Column(db.Integer, default=0, nullable=False)

    question = db.relationship("Question", back_populates="options")


class Answer(db.Model):
    __tablename__ = "answers"

    id = db.Column(db.Integer, primary_key=True)
    question_id = db.Column(db.Integer, db.ForeignKey("questions.id", ondelete="CASCADE"), unique=True, nullable=False, index=True)
    content = db.Column(db.Text, default="", nullable=False)
    answer_type = db.Column(db.String(30), default="standard", nullable=False)
    is_ai_generated = db.Column(db.Boolean, default=False, nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    question = db.relationship("Question", back_populates="answer")


class Analysis(db.Model):
    __tablename__ = "analyses"

    id = db.Column(db.Integer, primary_key=True)
    question_id = db.Column(db.Integer, db.ForeignKey("questions.id", ondelete="CASCADE"), unique=True, nullable=False, index=True)
    content = db.Column(db.Text, default="", nullable=False)
    is_ai_generated = db.Column(db.Boolean, default=False, nullable=False)
    review_status = db.Column(db.String(20), default="approved", nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    question = db.relationship("Question", back_populates="analysis")


class QuestionKnowledge(db.Model):
    __tablename__ = "question_knowledge"

    question_id = db.Column(db.Integer, db.ForeignKey("questions.id", ondelete="CASCADE"), primary_key=True)
    knowledge_point_id = db.Column(db.Integer, db.ForeignKey("knowledge_points.id", ondelete="CASCADE"), primary_key=True)
    weight = db.Column(db.Float, default=1.0, nullable=False)

    question = db.relationship("Question", back_populates="knowledge_links")
    knowledge_point = db.relationship("KnowledgePoint", back_populates="question_links")


class QuestionImage(db.Model):
    __tablename__ = "question_images"

    id = db.Column(db.Integer, primary_key=True)
    question_id = db.Column(db.Integer, db.ForeignKey("questions.id", ondelete="CASCADE"), nullable=False, index=True)
    url = db.Column(db.Text, default="", nullable=False)
    storage_key = db.Column(db.String(500), default="", nullable=False)
    alt = db.Column(db.String(200), default="", nullable=False)
    sort_order = db.Column(db.Integer, default=0, nullable=False)

    question = db.relationship("Question", back_populates="question_images")


class IdCounter(db.Model):
    __tablename__ = "id_counters"

    name = db.Column(db.String(40), primary_key=True)
    value = db.Column(db.BigInteger, default=0, nullable=False)
