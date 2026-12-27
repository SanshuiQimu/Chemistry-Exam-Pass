"""pytest 全局夹具。

注意：app.py 在模块底部有 `app = create_app()`。在导入 app 前先设置测试专用 DATABASE_URL 与 SECRET_KEY，
确保模块级默认 app 也指向临时测试库，绝不污染开发者本地 instance/chemistry.db。
"""
import os
import tempfile
from pathlib import Path

_TEST_BOOT_DIR = tempfile.mkdtemp(prefix="chem_test_boot_")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_TEST_BOOT_DIR) / 'boot.db'}"
os.environ["SECRET_KEY"] = "pytest-secret-key-for-encryption-32chars"
os.environ["AUTO_MIGRATE"] = "false"
os.environ["AUTO_SEED"] = "false"
os.environ.pop("AI_API_KEY", None)
os.environ.pop("STORAGE_BUCKET", None)

import pytest  # noqa: E402

from app import create_app  # noqa: E402
from extensions import db  # noqa: E402
from models.user import ActivationCode  # noqa: E402
from services.activation_service import create_activation_code, decrypt_code  # noqa: E402
from services.bootstrap import seed_all  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    db_path = tmp_path / "test.db"
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    application = create_app({
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "PROPAGATE_EXCEPTIONS": True,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_path}",
        "UPLOAD_DIR": str(upload_dir),
        "SECRET_KEY": "pytest-secret-key-for-encryption-32chars",
        "AUTO_MIGRATE": False,
        "AUTO_SEED": False,
        "IS_SERVERLESS": True,  # 测试中使用 step 同步推进，避免后台线程并发干扰断言
    })
    with application.app_context():
        db.create_all()
        seed_all(application)
        from services.bootstrap import ensure_super_admin_code

        ensure_super_admin_code(application)
    # 保留原始错误处理器用于错误页验证的场景可单独覆盖
    yield application
    with application.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def admin_code(app):
    with app.app_context():
        c = ActivationCode.query.filter_by(is_admin=True).first()
        return decrypt_code(c)


@pytest.fixture()
def admin_client(app, admin_code):
    c = app.test_client()
    r = c.post("/activate", data={"code": admin_code, "next": "/"}, follow_redirects=False)
    assert r.status_code in (302, 303)
    return c


@pytest.fixture()
def user_client_factory(app):
    made = []

    def make(code=None, is_admin=False):
        if not code:
            with app.app_context():
                _, code = create_activation_code("", label="pytest普通码", is_admin=is_admin)
        c = app.test_client()
        r = c.post("/activate", data={"code": code, "next": "/"}, follow_redirects=False)
        assert r.status_code in (302, 303)
        made.append((c, code))
        return c, code

    return make
