import os
import secrets
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def normalize_database_url(url: str | None) -> str:
    """统一处理 Render / Neon / Supabase 常见的 postgres:// 连接串。"""
    if not url:
        return ""
    url = url.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg2://" + url[len("postgresql://"):]
    # 避免 Supabase 等连接串尾部特殊字符导致驱动解析异常，同时保留原 query
    return url


def _as_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class Config:
    APP_NAME = "化学智能题库"
    MAX_CONTENT_LENGTH = 50 * 1024 * 1024  # 50MB 上传上限
    JSON_AS_ASCII = False

    SECRET_KEY = os.getenv("SECRET_KEY") or ""
    DATABASE_URL = normalize_database_url(os.getenv("DATABASE_URL"))
    SQLALCHEMY_DATABASE_URI = DATABASE_URL  # 为空时由 create_app 指向 instance/chemistry.db
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_recycle": 280,
    }

    FLASK_ENV = os.getenv("FLASK_ENV", "development")
    PORT = int(os.getenv("PORT", "5000"))
    IS_SERVERLESS = bool(os.getenv("VERCEL")) or os.getenv("FLASK_ENV") == "serverless"
    AUTO_MIGRATE = _as_bool("AUTO_MIGRATE", True)
    AUTO_SEED = _as_bool("AUTO_SEED", True)
    INITIAL_ACTIVATION_CODE = os.getenv("INITIAL_ACTIVATION_CODE", "")
    # 超级管理员专用激活码（用户指定 ADMINSSQM007，可用环境变量覆盖；空字符串则不启用自动确保）
    SUPER_ADMIN_CODE = os.getenv("SUPER_ADMIN_CODE", "ADMINSSQM007")

    REMEMBER_COOKIE_DURATION = timedelta(days=180)
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _as_bool("SESSION_COOKIE_SECURE", _as_bool("IS_PRODUCTION", False))
    PERMANENT_SESSION_LIFETIME = timedelta(days=180)
    DEVICE_COOKIE_NAME = "chem_device_token"
    DEVICE_COOKIE_DAYS = 180

    WTF_CSRF_TIME_LIMIT = 60 * 60 * 12

    AI_API_KEY = os.getenv("AI_API_KEY", "")
    AI_BASE_URL = os.getenv("AI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    AI_MODEL = os.getenv("AI_MODEL", "gpt-4o-mini")
    AI_VISION_MODEL = os.getenv("AI_VISION_MODEL", os.getenv("AI_MODEL", "gpt-4o-mini"))
    AI_TIMEOUT = int(os.getenv("AI_TIMEOUT", "75"))

    ENABLE_PADDLE_OCR = _as_bool("ENABLE_PADDLE_OCR", False)
    ALLOW_BROWSER_FETCH = _as_bool("ALLOW_BROWSER_FETCH", False)
    BROWSER_HEADLESS = _as_bool("BROWSER_HEADLESS", False)

    STORAGE_ENDPOINT = os.getenv("STORAGE_ENDPOINT", "")
    STORAGE_REGION = os.getenv("STORAGE_REGION", "auto")
    STORAGE_BUCKET = os.getenv("STORAGE_BUCKET", "chemistry-question-bucket")
    STORAGE_ACCESS_KEY = os.getenv("STORAGE_ACCESS_KEY", "")
    STORAGE_SECRET_KEY = os.getenv("STORAGE_SECRET_KEY", "")
    STORAGE_PUBLIC_URL = os.getenv("STORAGE_PUBLIC_URL", "").rstrip("/")

    UPLOAD_DIR = os.getenv("UPLOAD_DIR", "")
    BROWSER_PROFILE_DIR = os.getenv("BROWSER_PROFILE_DIR", "")

    GRADES = ["高一", "高二", "高三"]
    QUESTION_TYPES = ["单项选择题", "不定项选择题", "填空题", "实验题", "推断题", "工艺流程题", "计算题", "综合题"]
    DIFFICULTIES = ["基础", "中等", "较难", "高考压轴"]
    SOURCE_TYPES = ["全国高考真题", "各省市高考真题", "模拟考试", "月考", "期中考试", "期末考试", "专题训练", "自主原创题"]
    REGIONS = ["全国", "浙江", "北京", "上海", "江苏", "广东", "山东", "湖北", "湖南", "福建", "四川", "其他"]

    @staticmethod
    def ensure_runtime_secrets(app):
        """本地缺省 SECRET_KEY 时持久保存到 gitignored instance，绝不写进源码。"""
        import tempfile

        serverless = bool(app.config.get("IS_SERVERLESS"))
        instance_dir = Path(app.instance_path)
        try:
            instance_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass  # Serverless 只读代码目录

        if serverless and not app.config.get("SECRET_KEY"):
            app.config["SECRET_KEY"] = secrets.token_hex(32)
            app.logger.warning("未设置 SECRET_KEY：已使用临时密钥，重启后登录状态失效，请在云端环境变量中配置。")
        elif not app.config.get("SECRET_KEY"):
            key_file = instance_dir / "secret_key"
            try:
                if key_file.exists():
                    app.config["SECRET_KEY"] = key_file.read_text(encoding="utf-8").strip()
                else:
                    key = secrets.token_hex(32)
                    key_file.write_text(key, encoding="utf-8")
                    try:
                        key_file.chmod(0o600)
                    except OSError:
                        pass
                    app.config["SECRET_KEY"] = key
            except OSError:
                app.config["SECRET_KEY"] = secrets.token_hex(32)

        upload_dir = app.config.get("UPLOAD_DIR")
        if not upload_dir:
            if serverless:
                upload_dir = str(Path(tempfile.gettempdir()) / "chemistry_uploads")
            else:
                upload_dir = str(BASE_DIR / "uploads")
        try:
            Path(upload_dir).mkdir(parents=True, exist_ok=True)
        except OSError:
            upload_dir = tempfile.mkdtemp(prefix="chemistry_uploads_")
        app.config["UPLOAD_DIR"] = upload_dir

        if not app.config.get("SQLALCHEMY_DATABASE_URI"):
            if serverless:
                db_dir = str(Path(tempfile.gettempdir()) / "chemistry_data")
            else:
                db_dir = str(instance_dir)
            try:
                Path(db_dir).mkdir(parents=True, exist_ok=True)
            except OSError:
                db_dir = tempfile.mkdtemp(prefix="chemistry_data_")
            app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + str(Path(db_dir) / "chemistry.db")

        uri = app.config["SQLALCHEMY_DATABASE_URI"]
        if uri.startswith("sqlite"):
            app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"connect_args": {"check_same_thread": False, "timeout": 30}}
        else:
            app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True, "pool_recycle": 280}

        profile_dir = app.config.get("BROWSER_PROFILE_DIR") or str(instance_dir / "browser_profile")
        app.config["BROWSER_PROFILE_DIR"] = profile_dir
