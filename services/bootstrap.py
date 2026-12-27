import logging
import secrets
from pathlib import Path

from flask_migrate import stamp, upgrade
from sqlalchemy import inspect, text

from extensions import db
from models.knowledge import KnowledgePoint
from models.source import DataSource
from models.system import SystemSetting
from services.activation_service import create_activation_code
from services.question_service import upsert_question
from services.sample_questions import SAMPLE_QUESTIONS
from services.seed_data import KNOWLEDGE_TREE


def get_setting(key: str, default=None):
    row = SystemSetting.query.get(key)
    return row.value if row else default


def set_setting(key: str, value):
    row = SystemSetting.query.get(key)
    if not row:
        row = SystemSetting(key=key)
        db.session.add(row)
    row.value = value


def run_migrations(app):
    """数据库结构升级：不删表、不清空数据。若历史库无 alembic_version 则先 stamp。"""
    with app.app_context():
        inspector = inspect(db.engine)
        tables = set(inspector.get_table_names())
        migrations_dir = Path(app.root_path) / "migrations"
        mdir = str(migrations_dir)
        has_versions = migrations_dir.joinpath("env.py").exists() and any(migrations_dir.joinpath("versions").glob("*.py"))
        if not tables:
            if has_versions:
                upgrade(directory=mdir)
            else:
                db.create_all()
                try:
                    stamp(directory=mdir)
                except Exception as exc:
                    app.logger.warning("stamp 跳过: %s", exc)
        else:
            if "alembic_version" not in tables:
                db.create_all()
                try:
                    stamp(directory=mdir)
                except Exception as exc:
                    app.logger.warning("stamp 跳过: %s", exc)
            else:
                upgrade(directory=mdir)


def ensure_super_admin_code(app):
    """确保指定的超级管理员激活码在数据库中存在（幂等：已存在时不重复创建、不修改启停状态）。"""
    raw_super = (app.config.get("SUPER_ADMIN_CODE") or "").strip()
    if not raw_super:
        return
    from models.user import ActivationCode
    from services.activation_service import code_hash

    try:
        with app.app_context():
            ch = code_hash(raw_super, app.config["SECRET_KEY"])
            if ActivationCode.query.filter_by(code_hash=ch).first() is None:
                create_activation_code(raw_super, label="超级管理员激活码", is_admin=True)
                app.logger.info("超级管理员激活码已就绪：%s", raw_super)
    except Exception as exc:
        from extensions import db as _db

        _db.session.rollback()
        app.logger.warning("超级管理员激活码初始化跳过（并发已创建或数据库未就绪）：%s", exc)


def seed_all(app):
    with app.app_context():
        # 1. 激活码（只在系统从未生成过初始激活码时创建一次）
        if not get_setting("bootstrap_activation_created"):
            raw = app.config.get("INITIAL_ACTIVATION_CODE") or ""
            if raw:
                try:
                    from services.activation_service import format_code_input, normalize_code

                    norm = normalize_code(raw)
                    formatted = format_code_input(raw) if norm.startswith("HX") else "-".join([norm[i:i + 4] for i in range(0, len(norm), 4)])
                    # create_activation_code 会按 format_code_input 规范化，保证 hash 与输入一致
                    _, created_plain = create_activation_code(raw, label="初始管理员激活码（环境变量/首次生成）", is_admin=True)
                    code_plain = created_plain
                except ValueError as exc:
                    app.logger.warning("INITIAL_ACTIVATION_CODE 已存在或无效（%s），继续沿用已有记录。", exc)
                    from services.activation_service import format_code_input
                    from models.user import ActivationCode
                    from services.activation_service import code_hash

                    code_obj = ActivationCode.query.filter_by(code_hash=code_hash(raw, app.config["SECRET_KEY"])).first()
                    code_plain = format_code_input(raw)
            else:
                _, code_plain = create_activation_code("", label="初始管理员激活码（请妥善保管）", is_admin=True)
            try:
                out_file = Path(app.instance_path) / "initial_activation_code.txt"
                out_file.parent.mkdir(parents=True, exist_ok=True)
                out_file.write_text(
                    "化学智能题库 - 初始管理员激活码（仅本地记录，请勿上传到 GitHub）\n"
                    f"{code_plain}\n\n"
                    "用法：浏览器打开网站首页会自动跳转到激活页，输入该码即可激活本设备。\n"
                    "同一激活码可在多台设备重复使用，且对应同一个用户；管理员可在后台新建普通或管理员激活码。\n",
                    encoding="utf-8",
                )
            except OSError as exc:
                app.logger.warning("写入初始激活码文件失败: %s", exc)
            set_setting("bootstrap_activation_created", True)
            db.session.commit()
            app.logger.info("初始管理员激活码已就绪：%s（同时保存在 instance/initial_activation_code.txt）", code_plain)

        # 2. 知识点体系
        if not get_setting("seed_version"):
            parent_map = {}
            order = 0
            for item in KNOWLEDGE_TREE:
                name, code, module, grade, desc, concepts, formulas, eqs, points, mistakes, children = item
                order += 1
                parent = KnowledgePoint(
                    code=code, name=name, module=module, grade=grade, parent_id=None,
                    description=desc, core_concepts=concepts, formulas=formulas, equations=eqs,
                    exam_points=points, common_mistakes=mistakes, sort_order=order,
                )
                db.session.add(parent)
                db.session.flush()
                parent_map[name] = parent
                for idx, (cname, cgrade, ccore, cformula, cmistake) in enumerate(children, start=1):
                    child = KnowledgePoint(
                        code=f"{code}_{idx:02d}", name=cname, module=module, grade=cgrade if cgrade != "高一/高二" else grade,
                        parent_id=parent.id, description=f"{cname}是“{name}”模块的重要分支：{ccore}",
                        core_concepts=ccore, formulas=cformula, equations=eqs or formulas,
                        exam_points=f"{cname}相关概念辨析、定量计算与综合情境应用。",
                        common_mistakes=cmistake, sort_order=order * 100 + idx,
                    )
                    db.session.add(child)
            db.session.flush()

            # 3. 默认数据源（可配置选择器，不把 DOM 写死在核心业务）
            default_sources = [
                {
                    "name": "组卷网高中化学（公开/授权页面）", "url": "https://zujuan.xkw.com/gzhx/",
                    "source_type": "商业题库公开页", "authorization_status": "需用户自行确认账号权限与网站条款",
                    "allowed_method": "本地浏览器保存HTML导入；授权确认后低频访问", "adapter": "zujuan",
                    "min_interval_seconds": 8,
                    "notes": "附件 zujuan-main 原为数学爬虫（gzsx）。本平台已改写为纯 Python 化学适配器（默认 gzhx）。实测该站有 JS 安全校验，纯 requests 遇到校验页不会绕过，请改用本地 HTML 文件导入。",
                    "config": {"subject_code": "gzhx", "type_codes": {}},
                },
                {
                    "name": "学科网公开试题页", "url": "https://www.zxxk.com/",
                    "source_type": "教育资源平台", "authorization_status": "未核验授权（默认仅允许本地文件导入）",
                    "allowed_method": "本地HTML/Word/PDF文件导入", "adapter": "zxxk", "min_interval_seconds": 10,
                    "notes": "仅处理你有权使用的公开或本人账号可见内容，不支持绕过登录、验证码或会员权限。",
                    "config": {},
                },
                {
                    "name": "通用网页/开放教育资源（自定义选择器）", "url": "",
                    "source_type": "开放资源", "authorization_status": "开放许可或自有资料",
                    "allowed_method": "HTTP公开页面 / 本地HTML", "adapter": "generic", "min_interval_seconds": 5,
                    "notes": "可在数据源管理中修改 CSS 选择器 JSON 以适配不同页面结构。",
                    "config": {},
                },
            ]
            for src in default_sources:
                if not DataSource.query.filter_by(name=src["name"]).first():
                    db.session.add(DataSource(**src))

            # 4. 原创示例题（明确标注非真题）
            for item in SAMPLE_QUESTIONS:
                upsert_question(item, default_audit="approved", allow_duplicate=False)
            set_setting("seed_version", 1)
            db.session.commit()
            app.logger.info("数据库种子初始化完成：知识点体系与 %d 道原创示例题（非真题）。", len(SAMPLE_QUESTIONS))
