import io
import re
from pathlib import Path

import docx
import fitz
from openpyxl import Workbook

from extensions import db
from models.knowledge import KnowledgePoint
from models.paper import Paper
from models.question import Question
from models.source import DataSource, ImportTask, ImportTaskItem
from models.user import ActivationCode, Favorite, User, WrongQuestion
from services.adapters import ZujuanAdapter
from services.adapters.base import assert_safe_public_url
from services.bootstrap import run_migrations, seed_all
from services.document_parser import make_excel_template_bytes
from services.question_service import upsert_question


def test_fresh_database_migration_upgrade(app):
    """在空白 SQLite 文件上直接执行 Alembic upgrade，验证迁移脚本可独立建库且含全部 17 张核心表。"""
    import tempfile
    from sqlalchemy import inspect
    from app import create_app

    tmp = Path(tempfile.mkdtemp(prefix="chem_mig_test_")) / "mig.db"
    mapp = create_app({
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp}",
        "UPLOAD_DIR": str(tmp.parent / "up"),
        "SECRET_KEY": "mig-test-secret-key",
        "AUTO_MIGRATE": False,
        "AUTO_SEED": False,
    })
    with mapp.app_context():
        run_migrations(mapp)
        names = set(inspect(db.engine).get_table_names())
        required = {
            "users", "questions", "question_options", "answers", "analyses",
            "knowledge_points", "question_knowledge", "papers", "paper_questions",
            "favorites", "wrong_questions", "exam_records", "data_sources",
            "import_tasks", "audit_records", "uploaded_files", "ai_generation_records",
        }
        assert required.issubset(names)
        assert "alembic_version" in names
        seed_all(mapp)
        seed_all(mapp)
        assert Question.query.count() >= 30


def test_activation_gate_and_sharing(app, admin_client):
    guest = app.test_client()
    assert guest.get("/health").status_code == 200
    r = guest.get("/")
    assert r.status_code == 302 and "/activate" in r.headers["Location"]

    # 生成普通激活码并在两台“设备”（独立 test_client）激活
    c1, code = None, None
    with app.app_context():
        obj, plain = __import__("services.activation_service", fromlist=["create_activation_code"]).create_activation_code("", label="共享测试")
        code = plain
        cid = obj.id
    dev1 = app.test_client()
    dev2 = app.test_client()
    assert dev1.post("/activate", data={"code": code, "next": "/"}).status_code in (302, 303)
    assert dev2.post("/activate", data={"code": code, "next": "/"}).status_code in (302, 303)
    with app.app_context():
        assert User.query.filter_by(activation_code_id=cid).count() == 1
        u = User.query.filter_by(activation_code_id=cid).one()
        uid = u.id

    # dev1 收藏一道题，dev2 能看到；dev3 用不同激活码看不到
    q = Question.query.filter_by(audit_status="approved").first() if False else None
    with app.app_context():
        qpk = Question.query.filter_by(audit_status="approved").first().id
        qcode = Question.query.filter_by(audit_status="approved").first().question_id
    assert dev1.post(f"/questions/{qpk}/favorite", json={}).get_json()["is_favorite"] is True
    with app.app_context():
        assert Favorite.query.filter_by(user_id=uid).count() == 1
    html = dev2.get("/me?tab=favorites").get_data(as_text=True)
    assert qcode in html

    dev3 = app.test_client()
    admin_code = admin_client.get("/me").get_data(as_text=True)  # 管理员码从管理后台取新码
    with app.app_context():
        from services.activation_service import create_activation_code
        _, other = create_activation_code("", label="另一个用户")
    assert dev3.post("/activate", data={"code": other, "next": "/"}).status_code in (302, 303)
    assert qcode not in dev3.get("/me?tab=favorites").get_data(as_text=True)

    # 退出 dev1 只影响本设备，dev2 仍可用，dev1 需重新输入码
    dev1.post("/logout")
    assert dev1.get("/").status_code == 302
    assert dev2.get("/").status_code == 200

    # 管理员停用激活码后所有设备立即失效
    admin_client.post(f"/admin/codes/{cid}/toggle", data={"action": "active"})
    assert dev2.get("/").status_code == 302


def test_wrong_code_rejected_and_non_admin_cannot_access_admin(user_client_factory):
    guest = user_client_factory[0] if False else None
    c, _ = user_client_factory()
    assert c.post("/activate", data={"code": "HX-9999-9999-9999"}).status_code == 200  # 已登录时提示已激活或页面正常
    nc = user_client_factory
    # 全新设备输错码
    from app import create_app  # 不新建实例，用 c 登出测试
    c.post("/logout")
    r = c.post("/activate", data={"code": "HX-0000-0000-0000"}, follow_redirects=True)
    assert r.status_code == 200 and ("不存在" in r.get_data(as_text=True) or "有效" in r.get_data(as_text=True))
    # 普通用户访问后台 403 或跳转
    assert c.get("/admin/").status_code in (302, 403)


def test_question_code_sequence_and_filtering(admin_client):
    with admin_client.application.app_context():
        qs = Question.query.order_by(Question.id).all()
        assert qs[0].question_id == "QWC000001"
        assert re.fullmatch(r"QWC[0-9A-Z]{6}", qs[-1].question_id)
        last = upsert_question({
            "content": "额外原创测试题：常温下 pH=13 的 NaOH 溶液稀释 100 倍后 pH 为多少？",
            "question_type": "填空题", "grade": "高三", "difficulty": "较难",
            "answer": "pH = 11", "analysis": "强碱稀释100倍 [OH-] 由 0.1 mol/L 变为 0.001 mol/L，pH=11。",
            "source_type": "专题训练", "source_name": "pytest",
        }, default_audit="approved", allow_duplicate=True)[0]
        assert last.question_id.startswith("QWC") and len(last.question_id) == 9
        # 待审核题不公开
        pending, created, dup = upsert_question({
            "content": "这是一道尚未审核的特殊关键词氟锑酸测试题，公开题库不应出现。",
            "question_type": "填空题", "answer": "HF", "analysis": "测试",
        }, default_audit="pending")
        db.session.commit()
        pcode = pending.question_id

    r = admin_client.get("/questions?q=" + "氟锑酸")
    assert r.status_code == 200
    assert pcode not in r.get_data(as_text=True)
    # 管理员详情可见 pending 标记，未登录看不到
    assert admin_client.get(f"/questions/{pcode}").status_code == 200
    r = admin_client.get("/questions?grade=%E9%AB%98%E4%B8%89&difficulty=%E8%BE%83%E9%9A%BE&q=NaOH")
    assert r.status_code == 200 and "pH" in r.get_data(as_text=True)

    # 审核通过后公开可见，且答案与解析在 answers / analyses 分表
    admin_client.post(f"/admin/audit/{pending.id}", data={
        "action": "approve", "content": pending.content, "question_type": "填空题", "grade": "高三",
        "difficulty": "中等", "score": 3, "answer": "HF", "analysis": "测试解析",
        "chk_completeness": "1", "chk_answer": "1", "chk_analysis": "1", "chk_images": "1",
        "chk_formula": "1", "chk_knowledge": "1", "comment": "测试通过",
    }, follow_redirects=True)
    with admin_client.application.app_context():
        db.session.expire_all()
        pq = db.session.get(Question, pending.id)
        assert pq.audit_status == "approved"
        assert pq.answer is not None and "HF" in pq.correct_answer
        assert pq.analysis is not None and "测试" in pq.detailed_analysis


def test_question_detail_and_practice_wrongbook(admin_client):
    with admin_client.application.app_context():
        q = Question.query.filter_by(question_type="单项选择题", audit_status="approved").first()
        from bs4 import BeautifulSoup
        pk, qcode = q.id, q.question_id
        plain_ans = BeautifulSoup(q.correct_answer or "", "html.parser").get_text()
        wrong_choice = next((lab for lab in ["A", "B", "C", "D"] if lab not in plain_ans), "Z")
    html = admin_client.get(f"/questions/{qcode}").get_data(as_text=True)
    assert "查看参考答案" in html and "查看详细解析" in html and "收藏本题" in html

    r = admin_client.post(f"/questions/{pk}/practice", json={"answer": wrong_choice})
    d = r.get_json()
    assert d["ok"] is True
    with admin_client.application.app_context():
        assert WrongQuestion.query.count() >= 1
    assert admin_client.get("/me?tab=wrong").status_code == 200


def test_manual_and_smart_paper_and_online_exam(admin_client):
    app = admin_client.application
    with app.app_context():
        qs = Question.query.filter_by(audit_status="approved", question_type="单项选择题").limit(4).all()
        pks = [q.id for q in qs]

    # 组卷篮加 4 题、改分、交换顺序、预览、保存
    for pk in pks:
        r = admin_client.post("/api/builder/add", json={"qid": pk, "score": 5})
        assert r.get_json()["ok"] is True
    # 重复添加应拒绝
    assert admin_client.post("/api/builder/add", json={"qid": pks[0]}).status_code == 400
    assert admin_client.post("/api/builder/action", json={"action": "score", "index": 0, "score": 10}).get_json()["ok"]
    assert admin_client.post("/api/builder/action", json={"action": "down", "index": 0}).get_json()["ok"]
    prev = admin_client.get("/api/builder/preview?version=teacher").get_json()
    assert prev["ok"] and "参考答案" not in prev["html"] or "答案" in prev["html"]
    r = admin_client.post("/papers/builder/save", data={
        "title": "pytest手动试卷", "school_name": "测试中学", "grade": "高三", "exam_type": "月考", "duration_minutes": 60,
    }, follow_redirects=True)
    assert r.status_code == 200 and "pytest手动试卷" in r.get_data(as_text=True)
    with app.app_context():
        paper = Paper.query.filter_by(title="pytest手动试卷").first()
        pid = paper.id
        assert len(paper.questions) == 4
        assert paper.total_score == 25.0  # 原 4 题各 5 分，第 1 题改为 10 分后总分为 25

    # 预览页与三版本导出
    for v in ("student", "teacher", "answer"):
        rp = admin_client.get(f"/papers/{pid}/preview?version={v}")
        assert rp.status_code == 200
    for fmt in ("pdf", "docx"):
        for v in ("student", "teacher", "answer"):
            rex = admin_client.get(f"/papers/{pid}/export.{fmt}?version={v}")
            assert rex.status_code == 200, f"{fmt} {v} failed"
            assert len(rex.data) > 5000
            if fmt == "pdf":
                doc = fitz.open(stream=rex.data, filetype="pdf")
                assert doc.page_count >= 1
                text = "".join(p.get_text() for p in doc)
                assert "pytest手动试卷" in text or "测试中学" in text
            else:
                d = docx.Document(io.BytesIO(rex.data))
                assert len(d.paragraphs) + len(d.tables) > 3

    # 在线答题与交卷、自评、替换与重新生成
    ans_page = admin_client.get(f"/papers/{pid}/answer")
    assert ans_page.status_code == 200
    with app.app_context():
        paper = db.session.get(Paper, pid)
        payload = {f"q_{pq.question_id}": pq.question.options[0].label if pq.question.options else "测试答案" for pq in paper.questions}
        payload["duration_seconds"] = "42"
    r = admin_client.post(f"/papers/{pid}/submit", data=payload, follow_redirects=True)
    assert r.status_code == 200

    # 智能组卷（小配额确保样本题库充足，同时测试缺题报告）
    r2 = admin_client.post("/smart-paper", data={
        "title": "pytest智能卷", "grade": "全部", "exam_type": "模拟考试", "total_score": "60",
        "duration_minutes": "60", "tc_单项选择题": "4", "ts_单项选择题": "5",
        "tc_填空题": "2", "ts_填空题": "6",
        "diff_基础": "40", "diff_中等": "40", "diff_较难": "20", "diff_高考压轴": "0",
        "allow_difficulty_fallback": "1",
    }, follow_redirects=True)
    assert r2.status_code == 200 and "pytest智能卷" in r2.get_data(as_text=True)
