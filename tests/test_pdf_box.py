import io
import re

import pytest

from extensions import db
from models.question import Question
from services.pdf_box_service import analyze_pdf, extract_group_data, run_pdf_box_import


def _pdf_bytes(page_texts):
    import fitz

    doc = fitz.open()
    for lines in page_texts:
        page = doc.new_page(width=595, height=842)
        y = 70
        for ln in lines:
            page.insert_text((54, y), ln, fontsize=12, fontname="helv")
            y += 26
    out = io.BytesIO()
    doc.save(out)
    doc.close()
    return out.getvalue()


@pytest.fixture(scope="module")
def sample_pdfs():
    exam = _pdf_bytes([
        [
            "1. Which gas turns limewater milky white?",
            "A. O2",
            "B. CO2",
            "C. H2",
            "D. N2",
            "2. Which of the following is a metal element?",
            "A. Sulfur",
            "B. Phosphorus",
            "C. Silicon",
        ],
        [
            "Continuation of question two: pure metal property description text.",
            "3. Write the coefficient of oxygen in water formation.",
            "(1) Explain briefly in words for the blank.",
        ],
    ])
    answers = _pdf_bytes([
        ["1. B"],
    ])
    boxes = [
        {"id": 1, "number": 1, "page_index": 0, "bbox": [45, 50, 560, 182], "linked_prev": False, "qtype": "choice"},
        {"id": 2, "number": 2, "page_index": 0, "bbox": [45, 184, 560, 282], "linked_prev": False, "qtype": "choice"},
        {"id": 3, "number": 2, "page_index": 1, "bbox": [45, 48, 560, 76], "linked_prev": True, "qtype": "auto"},
        {"id": 4, "number": 3, "page_index": 1, "bbox": [45, 78, 560, 140], "linked_prev": False, "qtype": "nonchoice"},
    ]
    return exam, answers, boxes


def test_analyze_and_crosspage_link_and_answer_rules(sample_pdfs):
    exam, answers, boxes = sample_pdfs
    ana = analyze_pdf(exam)
    assert ana["page_count"] == 2 and len(ana["pages"]) == 2
    assert ana["pages"][0]["img_data_url"].startswith("data:image/")
    assert ana["anchors_count"] >= 3

    groups, meta = extract_group_data(exam, answers, boxes, {"ocr_mode": "auto"})
    assert [g["number"] for g in groups] == [1, 2, 3]
    g1, g2, g3 = groups
    assert g1["is_choice"] and g1["options"].keys() >= set("ABCD") and g1["missing_options"] == []
    assert g1["answer"] == "B"
    assert g2["missing_options"] == ["D"], f"Q2 missing D should be flagged, got {g2['options']}"
    assert ("Continuation of question two" in (g2["stem"] + " ".join(g2["options"].values()))) and g2["linked_boxes"] >= 2
    assert g2["answer"] == "", "no official answer for Q2 -> must stay empty, never guessed"
    assert g3["answer"] == "" and not g3["is_choice"]
    assert meta["groups_count"] == 3


def test_run_pdf_box_import_no_crops_saved_and_empty_answers_kept(app, sample_pdfs):
    exam, answers, boxes = sample_pdfs
    with app.app_context():
        summary = run_pdf_box_import(
            exam, answers, boxes,
            {"source_name": "Pytest框题零截图测试卷", "auto_approve": True, "auto_ai_analysis": True, "ocr_mode": "auto"},
        )
        assert summary["crop_images_saved"] == 0
        assert summary["questions_count"] == 3
        assert summary["missing_answer_count"] == 2
        assert summary["incomplete_abcd_count"] == 1
        assert summary["ai_filled_count"] == 0  # AI_API_KEY 未配置，不伪造解析

        qs = Question.query.filter_by(source_name="Pytest框题零截图测试卷").all()
        assert len(qs) == 3
        by_stem = {("CO2" in q.plain_text and "limewater" in q.plain_text): q for q in qs if q.is_choice()}
        q1 = [q for q in qs if "limewater" in q.plain_text][0]
        assert "B" in (q1.correct_answer or "")
        for q in qs:
            if q.id != q1.id:
                assert not (q.correct_answer or "").replace("<p>", "").replace("</p>", "").strip(), "missing answers must remain blank"
            assert not (q.detailed_analysis or "").strip(), "analysis must remain blank when AI disabled"

    # 纯文字合成 PDF 无任何必要附图 -> 导入后磁盘不应多出任何整题截图文件
    from pathlib import Path
    up = Path(app.config["UPLOAD_DIR"])
    saved_files = [p for p in up.rglob("*") if p.is_file()]
    assert len(saved_files) == 0, f"unexpected uploaded files: {saved_files}"


def test_pdf_box_routes_permissions_and_auto_approve_guard(app, admin_client, user_client_factory, sample_pdfs):
    exam, answers, boxes = sample_pdfs
    fresh = app.test_client()
    r = fresh.get("/importer/pdf-box")
    assert r.status_code == 302 and "/activate" in r.headers["Location"]

    pg = admin_client.get("/importer/pdf-box")
    assert pg.status_code == 200 and "PDF 智能框题工作台" in pg.get_data(as_text=True) and "链接到上一题" in pg.get_data(as_text=True)

    ar = admin_client.post("/importer/pdf-box/analyze", data={"exam_pdf": (io.BytesIO(exam), "exam.pdf")}, content_type="multipart/form-data")
    assert ar.status_code == 200 and ar.get_json()["ok"] is True

    # 普通用户不能开启 auto_approve 强制公开，但仍可导入进待审核区
    uc, _ = user_client_factory()
    ur = uc.post("/importer/pdf-box/run", data={
        "exam_pdf": (io.BytesIO(exam), "exam.pdf"),
        "answer_pdf": (io.BytesIO(answers), "ans.pdf"),
        "boxes_json": __import__("json").dumps(boxes[:1]),
        "auto_approve": "1",
        "source_name": "普通用户直审测试卷",
        "source_type": "各省市高考真题",
    }, content_type="multipart/form-data")
    assert ur.status_code == 200 and "PDF 框题识别与导入报告" in ur.get_data(as_text=True)
    with app.app_context():
        uq = Question.query.filter_by(source_name="普通用户直审测试卷").all()
        assert len(uq) == 1 and uq[0].audit_status == "pending"
    # 普通用户不能调用管理员批量 AI 接口
    r_user_ai = uc.post("/admin/ai/auto-fill-batch")
    assert r_user_ai.status_code in (302, 403)

    # 管理员直审第 3 题（非选择、答案 PDF 中无答案）：应 approved 且答案留空；未配 AI 时批量接口明确返回 400
    arun = admin_client.post("/importer/pdf-box/run", data={
        "exam_pdf": (io.BytesIO(exam), "exam.pdf"),
        "answer_pdf": (io.BytesIO(answers), "ans.pdf"),
        "boxes_json": __import__("json").dumps(boxes[3:4]),
        "auto_approve": "1",
        "source_name": "管理员直审测试卷",
        "source_type": "各省市高考真题",
    }, content_type="multipart/form-data")
    assert arun.status_code == 200 and "PDF 框题识别与导入报告" in arun.get_data(as_text=True)
    with app.app_context():
        aq = Question.query.filter_by(source_name="管理员直审测试卷").first()
        assert aq is not None and aq.audit_status == "approved"
        assert not (aq.correct_answer or "").strip(), "Q3 has no official answer -> must stay blank"
        ans_snapshot = aq.correct_answer

    r_ai = admin_client.post("/admin/ai/auto-fill-batch", data={"limit": "5"})
    assert r_ai.status_code == 400 and r_ai.get_json()["ai_enabled"] is False
    with app.app_context():
        aq2 = Question.query.filter_by(source_name="管理员直审测试卷").first()
        assert aq2.correct_answer == ans_snapshot


def test_builtin_zj2023_seed_idempotent(app):
    from pathlib import Path
    from services.builtin_papers import seed_builtin_papers, load_zj2023_payload

    s1 = seed_builtin_papers(app)
    assert s1["created"] == 21 and s1["skipped"] == 0
    with app.app_context():
        src = load_zj2023_payload()["source_name"]
        qs1 = Question.query.filter_by(source_name=src).order_by(Question.id.asc()).all()
        assert len(qs1) == 21 and {q.audit_status for q in qs1} == {"approved"}
        ids1 = [q.id for q in qs1]
        choice_qs = [q for q in qs1 if q.is_choice()]
        assert len(choice_qs) == 16
        for q in choice_qs:
            labels = {o.label for o in q.options if (o.content or "").strip()}
            assert set("ABCD").issubset(labels)
        assert all(q.correct_answer and q.correct_answer.strip() for q in qs1)

    s2 = seed_builtin_papers(app)
    assert s2["created"] == 0 and s2["skipped"] == 0
    with app.app_context():
        src = load_zj2023_payload()["source_name"]
        qs2 = Question.query.filter_by(source_name=src).order_by(Question.id.asc()).all()
        assert [q.id for q in qs2] == ids1

    rootp = Path(app.root_path)
    missing = []
    for item in load_zj2023_payload()["items"]:
        for u in re.findall(r'<img[^>]+src="([^"]+)"', item["content"] + item["answer"] + " ".join(item["options"].values())):
            if u.startswith("/static/") and not (rootp / u.lstrip("/")).exists():
                missing.append(u)
    assert missing == []
