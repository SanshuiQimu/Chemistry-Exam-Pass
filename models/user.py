from datetime import datetime, timezone

from flask_login import UserMixin

from extensions import db


def utcnow():
    return datetime.now(timezone.utc)


class ActivationCode(db.Model):
    __tablename__ = "activation_codes"

    id = db.Column(db.Integer, primary_key=True)
    code_hash = db.Column(db.String(64), unique=True, nullable=False, index=True)
    code_encrypted = db.Column(db.Text, nullable=False)
    code_hint = db.Column(db.String(24), nullable=False)
    label = db.Column(db.String(120), default="", nullable=False)
    is_admin = db.Column(db.Boolean, default=False, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    users = db.relationship("User", back_populates="activation_code")
    devices = db.relationship("ActivatedDevice", back_populates="activation_code", lazy="dynamic")

    def is_valid(self):
        if not self.is_active:
            return False, "该激活码已被停用"
        if self.expires_at:
            now = datetime.now(timezone.utc)
            exp = self.expires_at.replace(tzinfo=timezone.utc) if self.expires_at.tzinfo is None else self.expires_at
            if exp < now:
                return False, "该激活码已过期"
        return True, ""


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    activation_code_id = db.Column(db.Integer, db.ForeignKey("activation_codes.id"), unique=True, nullable=False, index=True)
    display_name = db.Column(db.String(80), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    last_active_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    activation_code = db.relationship("ActivationCode", back_populates="users")
    devices = db.relationship("ActivatedDevice", back_populates="user", lazy="dynamic")
    favorites = db.relationship("Favorite", back_populates="user", cascade="all, delete-orphan", lazy="dynamic")
    wrong_questions = db.relationship("WrongQuestion", back_populates="user", cascade="all, delete-orphan", lazy="dynamic")
    exam_records = db.relationship("ExamRecord", back_populates="user", cascade="all, delete-orphan", lazy="dynamic")

    @property
    def is_admin(self):
        return bool(self.activation_code and self.activation_code.is_admin)

    def __repr__(self):
        return f"<User {self.id} {self.display_name}>"


class ActivatedDevice(db.Model):
    __tablename__ = "activated_devices"

    id = db.Column(db.Integer, primary_key=True)
    token_hash = db.Column(db.String(64), unique=True, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    activation_code_id = db.Column(db.Integer, db.ForeignKey("activation_codes.id"), nullable=False, index=True)
    device_name = db.Column(db.String(160), default="", nullable=False)
    user_agent = db.Column(db.String(300), default="", nullable=False)
    ip_hash = db.Column(db.String(64), default="", nullable=False)
    is_current_hint = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    last_used_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    revoked_at = db.Column(db.DateTime(timezone=True), nullable=True)

    user = db.relationship("User", back_populates="devices")
    activation_code = db.relationship("ActivationCode", back_populates="devices")


class Favorite(db.Model):
    __tablename__ = "favorites"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    question_id = db.Column(db.Integer, db.ForeignKey("questions.id", ondelete="CASCADE"), primary_key=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    user = db.relationship("User", back_populates="favorites")
    question = db.relationship("Question")


class WrongQuestion(db.Model):
    __tablename__ = "wrong_questions"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    question_id = db.Column(db.Integer, db.ForeignKey("questions.id", ondelete="CASCADE"), nullable=False, index=True)
    wrong_count = db.Column(db.Integer, default=1, nullable=False)
    last_answer = db.Column(db.Text, default="", nullable=False)
    last_wrong_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    mastered = db.Column(db.Boolean, default=False, nullable=False)

    user = db.relationship("User", back_populates="wrong_questions")
    question = db.relationship("Question")

    __table_args__ = (db.UniqueConstraint("user_id", "question_id", name="uq_wrong_user_question"),)


class ExamRecord(db.Model):
    __tablename__ = "exam_records"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    paper_id = db.Column(db.Integer, db.ForeignKey("papers.id", ondelete="SET NULL"), nullable=True, index=True)
    mode = db.Column(db.String(20), default="paper", nullable=False)  # paper / practice
    answers = db.Column(db.JSON, default=dict, nullable=False)
    detail = db.Column(db.JSON, default=list, nullable=False)
    score = db.Column(db.Float, default=0.0, nullable=False)
    total_score = db.Column(db.Float, default=0.0, nullable=False)
    duration_seconds = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    user = db.relationship("User", back_populates="exam_records")
    paper = db.relationship("Paper")


class ViewHistory(db.Model):
    __tablename__ = "view_histories"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    question_id = db.Column(db.Integer, db.ForeignKey("questions.id", ondelete="CASCADE"), nullable=False, index=True)
    viewed_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    question = db.relationship("Question")

    __table_args__ = (db.UniqueConstraint("user_id", "question_id", name="uq_history_user_question"),)
