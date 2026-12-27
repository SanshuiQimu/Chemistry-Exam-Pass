import logging
import os
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from flask import Flask, flash, g, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, login_user, logout_user
from flask_wtf.csrf import CSRFError
from sqlalchemy import event
from sqlalchemy.engine import Engine
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config
from extensions import csrf, db, login_manager, migrate
from models.user import ActivatedDevice, User
from services.security import is_safe_next_url


@event.listens_for(Engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record):
    try:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
    except Exception:
        pass


@login_manager.user_loader
def load_user(user_id: int | str):
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None
    user = db.session.get(User, uid)
    if not user or not user.activation_code:
        return None
    ok, _ = user.activation_code.is_valid()
    if not ok:
        return None
    return user


def _wants_json() -> bool:
    if request.path.startswith("/api/") or request.is_json:
        return True
    best = request.accept_mimetypes.best_match(["application/json", "text/html"])
    return best == "application/json" and request.accept_mimetypes[best] > request.accept_mimetypes["text/html"]


def _request_device():
    """按请求缓存当前持久设备 Cookie 对应的 ActivatedDevice（含吊销与激活码状态检查）。"""
    if hasattr(g, "_chem_device_loaded"):
        return g._chem_device
    from services.activation_service import find_device_by_token

    token = request.cookies.get(Config.DEVICE_COOKIE_NAME) or request.cookies.get("chem_device_token")
    dev = find_device_by_token(token) if token else None
    g._chem_device_loaded = True
    g._chem_device = dev
    return dev


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(Config)
    app.config["DEVICE_COOKIE_NAME"] = "chem_device_token"
    if test_config:
        app.config.update(test_config)

    try:
        Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    except OSError:
        # Vercel 等 Serverless 平台代码目录 /var/task 只读，无法创建 instance 目录属正常情况
        pass
    Config.ensure_runtime_secrets(app)

    if app.config.get("IS_SERVERLESS") or os.getenv("RENDER") or os.getenv("VERCEL"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    _configure_logging(app)

    db.init_app(app)
    login_manager.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)

    import models  # noqa: F401  确保 SQLAlchemy 元数据包含全部数据表

    from routes.admin import bp as admin_bp
    from routes.auth import bp as auth_bp
    from routes.importer import bp as importer_bp
    from routes.index import bp as index_bp
    from routes.knowledge import bp as knowledge_bp
    from routes.papers import bp as papers_bp
    from routes.questions import bp as questions_bp
    from routes.users import bp as users_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(index_bp)
    app.register_blueprint(questions_bp)
    app.register_blueprint(knowledge_bp)
    app.register_blueprint(papers_bp)
    app.register_blueprint(users_bp)
    app.register_blueprint(importer_bp)
    app.register_blueprint(admin_bp)

    # 导入后迁移幂等升级、种子初始化、上次中断任务恢复
    def _init_database_once():
        if app.config.get("_DB_INIT_DONE"):
            return
        try:
            with app.app_context():
                from services.bootstrap import ensure_super_admin_code, run_migrations, seed_all
                from services.import_service import recover_interrupted_tasks

                if app.config.get("AUTO_MIGRATE", True):
                    run_migrations(app)
                    recover_interrupted_tasks()
                if app.config.get("AUTO_SEED", True):
                    from services.builtin_papers import seed_builtin_papers

                    seed_all(app)
                    seed_builtin_papers(app)
                ensure_super_admin_code(app)
            app.config["_DB_INIT_DONE"] = True
        except Exception as exc:
            from extensions import db as _db

            _db.session.rollback()
            app.logger.warning("数据库初始化/迁移暂未就绪（并发冷启动或环境原因，将在下次请求重试）：%s", exc)

    _init_database_once()

    @app.before_request
    def ensure_database_ready():
        if not app.config.get("_DB_INIT_DONE") and not app.config.get("TESTING"):
            _init_database_once()

    @app.before_request
    def device_access_gate():
        exempt_endpoints = {"auth.activate", "index.health", "index.favicon", "static"}
        endpoint = request.endpoint or ""
        dev = _request_device()

        if current_user.is_authenticated:
            # 必须同时持有有效且未吊销的本设备 Cookie，避免仅凭 session/remember cookie 绕过吊销
            if dev and dev.user_id == current_user.id:
                return None
            logout_user()
            session.pop("_user_id", None)

        if endpoint in exempt_endpoints or endpoint.startswith("static"):
            return None

        if dev and dev.user:
            login_user(dev.user, remember=True, duration=app.config["REMEMBER_COOKIE_DURATION"])
            session.permanent = True
            return None

        if _wants_json():
            return jsonify({"ok": False, "error": "本设备尚未激活，请先输入激活码", "activate_url": url_for("auth.activate")}), 401

        nxt = request.full_path if request.method == "GET" and len(request.full_path) < 500 else url_for("index.home")
        return redirect(url_for("auth.activate", next=nxt))

    @app.context_processor
    def inject_globals():
        from services.ai_analysis import ai_enabled
        from services.storage_service import s3_enabled

        return {
            "app_name": app.config["APP_NAME"],
            "basket_count": len(session.get("paper_basket", [])),
            "ai_enabled": ai_enabled(),
            "s3_enabled": s3_enabled(),
            "now_year": datetime.now().year,
            "page_url": _page_url,
            "query_url": _query_url,
        }

    def _query_url(**updates):
        from urllib.parse import urlencode

        args = request.args.to_dict(flat=False)
        for k, v in updates.items():
            if v is None:
                args.pop(k, None)
            else:
                args[k] = [str(x) for x in v] if isinstance(v, (list, tuple)) else [str(v)]
        return request.path + "?" + urlencode(args, doseq=True)

    def _page_url(page: int) -> str:
        args = request.args.to_dict(flat=True)
        args["page"] = page
        view = dict(request.view_args or {})
        view.update(args)
        return url_for(request.endpoint, **view)

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        if request.path.startswith("/admin") or request.path.startswith("/activate"):
            resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    @login_manager.unauthorized_handler
    def unauthorized():
        if _wants_json():
            return jsonify({"ok": False, "error": "请先激活本设备"}), 401
        return redirect(url_for("auth.activate", next=request.url))

    @app.errorhandler(CSRFError)
    def csrf_error(e):
        if _wants_json():
            return jsonify({"ok": False, "error": "页面会话已过期或 CSRF 校验失败，请刷新页面后重试"}), 400
        return render_template("errors/error.html", code=400, title="页面安全校验未通过", message="页面长时间未刷新导致安全令牌过期，请刷新页面后重新提交。"), 400

    @app.errorhandler(403)
    def forbidden(e):
        if _wants_json():
            return jsonify({"ok": False, "error": "没有访问该资源的权限"}), 403
        return render_template("errors/error.html", code=403, title="无权访问", message=str(getattr(e, "description", "当前账号权限不足或无权访问该资源。"))), 403

    @app.errorhandler(404)
    def not_found(e):
        if _wants_json():
            return jsonify({"ok": False, "error": "接口不存在"}), 404
        return render_template("errors/error.html", code=404, title="页面不存在", message="您访问的页面或试题不存在，可能已被移动或删除。"), 404

    @app.errorhandler(413)
    def too_large(e):
        if _wants_json():
            return jsonify({"ok": False, "error": "上传文件总大小超过 50MB 上限"}), 413
        return render_template("errors/error.html", code=413, title="上传文件过大", message="单次上传总量不能超过 50MB，请分批导入或压缩后再试。"), 413

    @app.errorhandler(Exception)
    def internal_error(e):
        from werkzeug.exceptions import HTTPException

        if isinstance(e, HTTPException):
            return e
        app.logger.exception("未处理的请求异常 path=%s", request.path)
        try:
            db.session.rollback()
        except Exception:
            pass
        if _wants_json():
            return jsonify({"ok": False, "error": "服务器处理异常，请稍后重试或查看运行日志"}), 500
        return render_template("errors/error.html", code=500, title="服务器内部错误", message="系统遇到了一个未预期的错误，错误详情已写入运行日志。您的数据已安全回滚，不会写入半截数据。"), 500

    _register_cli(app)
    return app


def _configure_logging(app: Flask):
    level = logging.DEBUG if app.config.get("FLASK_ENV") == "development" else logging.INFO
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    app.logger.setLevel(level)
    app.logger.addHandler(stream_handler)

    if not app.config.get("IS_SERVERLESS"):
        log_dir = Path(app.instance_path) / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(log_dir / "app.log", maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8")
        file_handler.setFormatter(formatter)
        file_handler.setLevel(level)
        app.logger.addHandler(file_handler)
        for logger_name in ("werkzeug", "sqlalchemy.engine"):
            logging.getLogger(logger_name).setLevel(logging.INFO if logger_name == "werkzeug" else logging.WARNING)


def _register_cli(app: Flask):
    @app.cli.command("init-db")
    def cli_init_db():
        from services.bootstrap import run_migrations, seed_all

        run_migrations(app)
        seed_all(app)
        print("数据库迁移与幂等初始化完成。初始管理员激活码见 instance/initial_activation_code.txt（若已生成过请登录后台查看）。")

    @app.cli.command("make-code")
    def cli_make_code():
        import click

        from services.activation_service import create_activation_code

        label = click.prompt("备注标签", default="CLI创建")
        is_admin = click.confirm("是否为管理员激活码？", default=False)
        obj, plain = create_activation_code("", label=label, is_admin=is_admin)
        print(f"已创建激活码：{plain}（ID={obj.id}）")

    @app.cli.command("backup-db")
    def cli_backup_db():
        from scripts.backup_db import backup_database

        p = backup_database(app.config["SQLALCHEMY_DATABASE_URI"], Path(app.instance_path) / "backups")
        print(f"数据库备份完成：{p}")


app = create_app()

if __name__ == "__main__":
    port = int(os.getenv("PORT") or app.config.get("PORT") or 5000)
    host = os.getenv("HOST") or "127.0.0.1"
    app.logger.info("化学智能题库启动中：http://%s:%s（初始激活码见 instance/initial_activation_code.txt）", host, port)
    # 关闭 debug reloader，避免 Windows 下迁移和后台导入线程被执行两次
    app.run(host=host, port=port, debug=False, use_reloader=False, threaded=True)
