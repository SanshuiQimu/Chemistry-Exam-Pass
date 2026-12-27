from datetime import datetime, timezone

from extensions import db


def utcnow():
    return datetime.now(timezone.utc)


class DataSource(db.Model):
    __tablename__ = "data_sources"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    url = db.Column(db.String(500), default="", nullable=False)
    source_type = db.Column(db.String(40), default="网页", nullable=False)
    authorization_status = db.Column(db.String(60), default="未核验授权", nullable=False)
    allowed_method = db.Column(db.String(120), default="本地HTML文件导入", nullable=False)
    adapter = db.Column(db.String(60), default="generic", nullable=False)
    config = db.Column(db.JSON, default=dict, nullable=False)  # CSS选择器、题型码映射、学科前缀等
    status = db.Column(db.String(30), default="active", nullable=False)
    min_interval_seconds = db.Column(db.Integer, default=5, nullable=False)
    last_collected_at = db.Column(db.DateTime(timezone=True), nullable=True)
    notes = db.Column(db.Text, default="", nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)


class ImportTask(db.Model):
    __tablename__ = "import_tasks"

    id = db.Column(db.Integer, primary_key=True)
    task_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    name = db.Column(db.String(200), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    data_source_id = db.Column(db.Integer, db.ForeignKey("data_sources.id", ondelete="SET NULL"), nullable=True)
    task_type = db.Column(db.String(30), default="file", nullable=False)  # file / url / json / text
    fetch_method = db.Column(db.String(20), default="http", nullable=False)  # http / browser_local
    status = db.Column(db.String(20), default="pending", nullable=False, index=True)  # pending running paused cancelled completed failed
    config = db.Column(db.JSON, default=dict, nullable=False)
    total_count = db.Column(db.Integer, default=0, nullable=False)
    processed_count = db.Column(db.Integer, default=0, nullable=False)
    success_count = db.Column(db.Integer, default=0, nullable=False)
    failed_count = db.Column(db.Integer, default=0, nullable=False)
    duplicate_count = db.Column(db.Integer, default=0, nullable=False)
    current_item = db.Column(db.String(300), default="", nullable=False)
    error_log = db.Column(db.Text, default="", nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    started_at = db.Column(db.DateTime(timezone=True), nullable=True)
    finished_at = db.Column(db.DateTime(timezone=True), nullable=True)
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    items = db.relationship("ImportTaskItem", back_populates="task", cascade="all, delete-orphan", lazy="dynamic")
    data_source = db.relationship("DataSource")


class ImportTaskItem(db.Model):
    __tablename__ = "import_task_items"

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("import_tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    sequence = db.Column(db.Integer, default=0, nullable=False)
    label = db.Column(db.String(400), default="", nullable=False)
    payload = db.Column(db.JSON, default=dict, nullable=False)
    status = db.Column(db.String(20), default="pending", nullable=False, index=True)  # pending running success failed duplicate skipped
    result_question_id = db.Column(db.String(16), default="", nullable=False)
    error_message = db.Column(db.Text, default="", nullable=False)
    retry_count = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    processed_at = db.Column(db.DateTime(timezone=True), nullable=True)

    task = db.relationship("ImportTask", back_populates="items")


class AuditRecord(db.Model):
    __tablename__ = "audit_records"

    id = db.Column(db.Integer, primary_key=True)
    question_id = db.Column(db.Integer, db.ForeignKey("questions.id", ondelete="CASCADE"), nullable=False, index=True)
    reviewer_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    action = db.Column(db.String(30), default="approve", nullable=False)  # approve reject batch_approve
    checklist = db.Column(db.JSON, default=dict, nullable=False)
    comment = db.Column(db.Text, default="", nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    question = db.relationship("Question")
    reviewer = db.relationship("User")


class UploadedFile(db.Model):
    __tablename__ = "uploaded_files"

    id = db.Column(db.Integer, primary_key=True)
    original_name = db.Column(db.String(300), nullable=False)
    storage_key = db.Column(db.String(500), nullable=False)
    url = db.Column(db.Text, default="", nullable=False)
    file_type = db.Column(db.String(30), default="", nullable=False)
    mime_type = db.Column(db.String(100), default="", nullable=False)
    size_bytes = db.Column(db.Integer, default=0, nullable=False)
    sha256 = db.Column(db.String(64), default="", index=True)
    uploader_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    question_id = db.Column(db.Integer, db.ForeignKey("questions.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    uploader = db.relationship("User")
    question = db.relationship("Question")


class AIGenerationRecord(db.Model):
    __tablename__ = "ai_generation_records"

    id = db.Column(db.Integer, primary_key=True)
    question_id = db.Column(db.Integer, db.ForeignKey("questions.id", ondelete="CASCADE"), nullable=True, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    task_type = db.Column(db.String(40), default="analysis", nullable=False)
    provider = db.Column(db.String(60), default="openai-compatible", nullable=False)
    model = db.Column(db.String(100), default="", nullable=False)
    prompt_summary = db.Column(db.Text, default="", nullable=False)
    output_content = db.Column(db.Text, default="", nullable=False)
    parsed_json = db.Column(db.JSON, nullable=True)
    is_ai_generated = db.Column(db.Boolean, default=True, nullable=False)
    status = db.Column(db.String(20), default="pending", nullable=False, index=True)  # pending approved rejected
    applied = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    reviewed_at = db.Column(db.DateTime(timezone=True), nullable=True)

    question = db.relationship("Question")
    user = db.relationship("User")
