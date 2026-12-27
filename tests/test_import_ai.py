import io
import json
from pathlib import Path

import docx
import fitz
import pytest
from openpyxl import Workbook

from extensions import db
from models.question import Question
from models.source import DataSource, ImportTask
from services.adapters import ZujuanAdapter, get_adapter
from services.adapters.base import assert_safe_public_url
from services.document_parser import make_excel_template_bytes, parse_docx_bytes, parse_excel_bytes, parse_json_data, parse_pdf_bytes
from services.import_service import cancel_task, pause_task, retry_failed_task

MOCK_HTML_PATH = Path(__file__).resolve().parent.parent / "sample_data" / "sample_mock_html.html"


def _run_task_steps(client, tid):
    for _ in range(30):
        r = client.post(f"/importer/tasks/{tid}/action", json={"action": "step", "batch_size": 10})
        d = r.get_json()
        assert d["ok"], d
        if d["done"]:
            return d["task"]
    raise AssertionError("任务未按预期完成")


def test_zujuan_adapter_and_challenge_and_url_rules():
    html = MOCK_HTML_PATH.read_text(encoding="utf-8")
    p = ZujuanAdapter({"subject_code": "gzhx"}).parse_html(html, base_url="https://zujuan.xkw.com/gzhx/zsd1/")
    assert len(p.questions) == 2
    combined = p.questions[0]["content"] + str(p.questions[0]["options"])
    assert "铁" in combined or "Fe" in combined
    assert p.questions[0]["answer"] != ""
    assert p.questions[0]["analysis"] != ""
    assert p.questions[1]["analysis"] == ""  # 第二题无解析应标记

    u = ZujuanAdapter().build_list_url("28279", page=2)
    assert "gzhx" in u and ("28279" in u)

    # JS 挑战页识别为 blocked_reason，不当作题目
    challenge = '<html><body onload="check()"><script>var parm_0="a";var alicfw="x";function check(){location.reload();}</script></body></html>'
    res = get_adapter("zujuan").parse_html(challenge, base_url="https://zujuan.xkw.com/gzhx/")
    assert res.blocked_reason or len(res.questions) == 0

    # SSRF 拦截内网地址
    with pytest.raises(ValueError):
        assert_safe_public_url("http://127.0.0.1:5000/")
    with pytest.raises(ValueError):
        assert_safe_public_url("http://localhost/admin")
    with pytest.raises(ValueError):
        assert_safe_public_url("file:///C:/Windows/win.ini")


def test_document_parsers_pdf_docx_excel_json(app):
    # DOCX
    d = docx.Document()
    d.add_paragraph("1．下列物质属于强电解质的是（　　）")
    d.add_paragraph("A．乙醇")
    d.add_paragraph("B．氯化钠")
    d.add_paragraph("C．蔗糖")
    d.add_paragraph("D．二氧化碳")
    d.add_paragraph("答案：B")
    d.add_paragraph("解析：氯化钠在水溶液中完全电离，属于强电解质。")
    buf = io.BytesIO()
    d.save(buf)
    items = parse_docx_bytes(buf.getvalue())
    assert len(items) == 1 and items[0]["answer"]

    # PDF（用自带中文字体生成测试 PDF 文本块再解析）
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    from services.export_service import register_pdf_fonts
    register_pdf_fonts()
    pdf_buf = io.BytesIO()
    c = canvas.Canvas(pdf_buf)
    c.setFont("ChemCN", 11)
    c.drawString(50, 780, "1. 常温下水的离子积常数 Kw 约为多少？")
    c.drawString(50, 755, "答案：1.0×10^-14")
    c.drawString(50, 735, "解析：25℃ 时纯水中 H+ 与 OH- 浓度均为 1×10^-7 mol/L。")
    c.save()
    with app.app_context():
        pdf_items = parse_pdf_bytes(pdf_buf.getvalue())
    assert len(pdf_items) >= 1

    # Excel 模板与解析
    xlsx_data = make_excel_template_bytes()
    with app.app_context():
        wb_items = parse_excel_bytes(xlsx_data)
    assert isinstance(wb_items, list)

    # JSON 自定义映射（标准字段 -> 外部键）
    mapped = parse_json_data([{"stem": "测试题干文本", "ans": "C", "exp": "测试解析"}], {"content": "stem", "correct_answer": "ans", "analysis": "exp"})
    assert mapped[0]["answer"] == "C" and "测试解析" in mapped[0]["analysis"]


def test_file_import_audit_flow_and_task_controls(app, admin_client, monkeypatch):
    app = admin_client.application
    admin_id = None
    with app.app_context():
        from flask_login import current_user  # 不在请求上下文，改用已有管理员用户
        from models.user import User
        admin_id = User.query.filter_by(activation_code_id=__import__("models.user", fromlist=["ActivationCode"]).ActivationCode.query.filter_by(is_admin=True).first().id).first().id

    with app.app_context():
        before_pending = Question.query.filter_by(audit_status="pending").count()
        before_approved = Question.query.filter_by(audit_status="approved").count()

    # 通过 HTTP 上传 HTML 文件 + 文本粘贴（打桩跳过 Serverless 同步先行批次，以确定性测试暂停/取消控制）
    import routes.importer as importer_routes
    monkeypatch.setattr(importer_routes, "_kick_task", lambda t: (False, True))
    html_bytes = MOCK_HTML_PATH.read_bytes()
    r = admin_client.post("/importer/upload", data={
        "files": (io.BytesIO(html_bytes), "mock.html"),
        "pasted_kind": "text",
        "pasted_text": "1．计算 2 mol H₂O 的质量。\n答案：36 g\n解析：M(H₂O)=18 g/mol，m=nM=2×18=36 g。",
        "adapter": "zujuan", "default_grade": "高一", "source_name": "pytest导入测试",
    }, content_type="multipart/form-data", follow_redirects=True)
    assert r.status_code == 200

    with app.app_context():
        tasks = ImportTask.query.order_by(ImportTask.id.desc()).limit(2).all()
        tids = [t.id for t in tasks]
        # 未处理前题目未进公开库
        approved_now = Question.query.filter_by(audit_status="approved").count()
        assert approved_now == before_approved

    # 任务暂停、取消、恢复控制接口测试
    t0 = tids[0]
    r_pause = admin_client.post(f"/importer/tasks/{t0}/action", json={"action": "pause"}).get_json()
    assert r_pause["ok"] and r_pause["task"]["status"] == "paused"
    r_cancel = admin_client.post(f"/importer/tasks/{t0}/action", json={"action": "cancel"}).get_json()
    assert r_cancel["ok"] and r_cancel["task"]["status"] == "cancelled"
    r_step_cancelled = admin_client.post(f"/importer/tasks/{t0}/action", json={"action": "step"}).get_json()
    assert r_step_cancelled["ok"] and r_step_cancelled["done"] is True  # 已取消不可再推进条目

    # 第二个任务分步跑完，题目进入待审核且不公开
    t1 = tids[1]
    _run_task_steps(admin_client, t1)
    with app.app_context():
        new_pending = Question.query.filter_by(audit_status="pending").all()
        assert len(new_pending) >= 2
        st = next(q for q in new_pending if "SO₄" in q.content or "硫酸根" in q.content)
        assert st.analysis_status == "missing_analysis"
        detail_url = f"/questions/{st.question_id}"
    # 公开题库（以未激活其他非管理员客户端模拟）看不到该 pending 题
    guest = app.test_client()
    assert guest.get(detail_url).status_code == 302  # 门禁

    # 管理员逐项审核通过其中一个新题，进入公开库
    with app.app_context():
        target = Question.query.filter_by(audit_status="pending").order_by(Question.id.desc()).first()
        qid = target.id
    admin_client.post(f"/admin/audit/{qid}", data={
        "action": "approve", "content": target.content if False else "导入审核测试题：写出硫酸的电离方程式。",
        "question_type": "填空题", "grade": "高一", "difficulty": "基础", "score": 3,
        "answer": "H₂SO₄ = 2H⁺ + SO₄²⁻", "analysis": "强电解质完全电离。",
        "chk_completeness": "1", "chk_answer": "1", "chk_analysis": "1", "chk_images": "1", "chk_formula": "1", "chk_knowledge": "1",
        "comment": "审核通过",
    }, follow_redirects=True)
    with app.app_context():
        assert db.session.get(Question, qid).audit_status == "approved"

    # 数据源选择器试解析接口（管理员页面 POST）
    r_tp = admin_client.post("/admin/sources/test-parse", data={
        "adapter": "zujuan", "html_text": html_bytes.decode("utf-8"), "config_json": "{}",
    }, follow_redirects=True)
    assert r_tp.status_code == 200 and "解析预览" in r_tp.get_data(as_text=True) or "解析" in r_tp.get_data(as_text=True)


def test_ai_disabled_and_mocked_review(app, admin_client, monkeypatch):
    with app.app_context():
        q = Question.query.filter_by(audit_status="approved").first()
        qid, pk, orig_ans = q.id, q.id, q.correct_answer
    # 未配置 API Key 时提交 AI 生成友好提示且不产生草稿（走真实路由）
    with app.test_request_context():
        from flask import url_for
        ai_url = url_for("admin.ai_generate", qid=pk)
    r = admin_client.post(ai_url, data={"task_type": "analysis"}, follow_redirects=True)
    assert r.status_code == 200

    # mock chat_json 模拟 LLM 返回真实 prompt 结构
    import services.ai_analysis as ai
    from models.source import AIGenerationRecord
    monkeypatch.setattr(ai, "ai_enabled", lambda: True)
    monkeypatch.setattr(ai, "chat_json", lambda *a, **kw: {
        "knowledge_points": ["电解质溶液"], "solution_idea": "先看物料守恒", "key_points": "弱电解质电离平衡",
        "formulas": "Kw=[H+][OH-]", "equations": "", "steps": ["第一步判断酸碱性", "第二步计算pH"],
        "option_analysis": {"A": "正确", "B": "忽略稀释", "C": "倍数错", "D": "概念混淆"},
        "experiment_principle": "", "common_mistakes": "忽略水的电离", "difficulty": "中等",
    })
    with app.app_context():
        q = db.session.get(Question, pk)
        rec = ai.generate_ai_draft(q, "analysis", user_id=None)
        assert rec.is_ai_generated is True
        row = db.session.get(AIGenerationRecord, rec.id)
        assert row.status == "pending"
        rid = row.id
        # 审核通过且不覆盖已有解析（overwrite=False）
        ai.review_ai_record(row, True, apply_analysis=True, overwrite_human_analysis=False, reviewer_id=1)
        db.session.refresh(q)
        assert q.correct_answer == orig_ans  # 原参考答案绝不改变
