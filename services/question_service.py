import hashlib
import re

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

from extensions import db
from models.knowledge import KnowledgePoint
from models.paper import PaperQuestion
from models.question import (
    Analysis,
    Answer,
    IdCounter,
    Question,
    QuestionImage,
    QuestionKnowledge,
    QuestionOption,
)
from models.user import Favorite, WrongQuestion
from services.security import clean_html, html_to_plain, plain_multiline, text_to_html

BASE36_DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

TYPE_ALIASES = {
    "单选题": "单项选择题", "单选": "单项选择题", "选择题": "单项选择题", "单项选择题": "单项选择题",
    "多选题": "不定项选择题", "多选": "不定项选择题", "不定项选择题": "不定项选择题", "不定项选择题": "不定项选择题",
    "填空题": "填空题", "填空": "填空题",
    "实验题": "实验题", "实验": "实验题", "实验探究题": "实验题",
    "推断题": "推断题", "推断": "推断题",
    "工艺流程题": "工艺流程题", "工艺流程": "工艺流程题", "化工流程题": "工艺流程题", "流程题": "工艺流程题",
    "计算题": "计算题", "计算": "计算题",
    "综合题": "综合题", "解答题": "综合题", "解答": "综合题", "简答题": "综合题", "非选择题": "综合题",
}

DIFF_ALIASES = {
    "基础": "基础", "容易": "基础", "较易": "基础", "简单": "基础", "d1": "基础", "d2": "基础",
    "中等": "中等", "适中": "中等", "d3": "中等",
    "较难": "较难", "困难": "较难", "较难(0.4)": "较难", "d4": "较难",
    "高考压轴": "高考压轴", "压轴": "高考压轴", "困难": "较难", "d5": "高考压轴",
}

GRADE_ALIASES = {
    "高一": "高一", "高中一年级": "高一", "高一上": "高一", "高一下": "高一", "必修一": "高一", "必修第一册": "高一", "必修二": "高一", "必修第二册": "高一",
    "高二": "高二", "高中二年级": "高二", "高二上": "高二", "高二下": "高二", "选择性必修一": "高二", "选择性必修二": "高二",
    "高三": "高三", "高中三年级": "高三", "高考": "高三", "高三一轮": "高三", "高三二轮": "高三", "通用": "高三",
}


def int_to_base36(n: int) -> str:
    if n <= 0:
        return "0"
    out = []
    while n:
        n, r = divmod(n, 36)
        out.append(BASE36_DIGITS[r])
    return "".join(reversed(out))


def next_question_code() -> str:
    """QWC + 6位36进制序号：QWC000001, ..., QWC00000Z, QWC000010..."""
    counter = IdCounter.query.filter_by(name="question_code").first()
    if not counter:
        counter = IdCounter(name="question_code", value=0)
        db.session.add(counter)
        try:
            db.session.flush()
        except IntegrityError:
            db.session.rollback()
            counter = IdCounter.query.filter_by(name="question_code").first()
    # PostgreSQL 生产并发时行锁保护；SQLite 单写锁自动串行化
    if db.engine.dialect.name != "sqlite":
        counter = db.session.query(IdCounter).filter_by(name="question_code").with_for_update().first()
    counter.value = int(counter.value or 0) + 1
    code = "QWC" + int_to_base36(counter.value).zfill(6)
    db.session.flush()
    return code


def normalize_question_type(raw: str, answer: str = "") -> str:
    raw = (raw or "").strip().split(":")[-1].strip()
    if raw in TYPE_ALIASES:
        return TYPE_ALIASES[raw]
    for key, val in TYPE_ALIASES.items():
        if key in raw:
            if val == "单项选择题" and len(re.findall(r"[A-D]", answer or "")) >= 2 and len(answer or "") <= 8:
                return "不定项选择题"
            return val
    return "综合题" if not raw else (raw if raw in ("实验题", "推断题", "工艺流程题", "计算题") else "综合题")


def normalize_difficulty(raw: str) -> str:
    raw = (raw or "").strip()
    m = re.match(r"^([^\(（]+)[\(（]([0-9.]+)[\)）]", raw)
    if m:
        label, rate = m.group(1), float(m.group(2))
        if label in DIFF_ALIASES:
            return DIFF_ALIASES[label]
        return "基础" if rate >= 0.65 else ("中等" if rate >= 0.45 else "较难")
    for k, v in DIFF_ALIASES.items():
        if k in raw and raw != "困难":
            return v
    return DIFF_ALIASES.get(raw, "中等")


def normalize_grade(raw: str, difficulty: str = "") -> str:
    raw = (raw or "").strip()
    for k, v in GRADE_ALIASES.items():
        if k in raw:
            return v
    return "高一" if difficulty == "基础" else "高三"


def make_content_hash(plain: str, options: dict) -> str:
    opt_text = "|".join(f"{k}:{re.sub(r'\s+', '', plain_text_value(v))}" for k, v in sorted(options.items()))
    norm = re.sub(r"\s+", "", plain or "")
    # 去掉前导题号（如 1. 或 （3））降低同源不同位置重复率
    norm = re.sub(r"^[（(]?\d{1,3}[)）.、．]+", "", norm)
    return hashlib.sha256((norm + "|" + opt_text).encode("utf-8")).hexdigest()


def plain_text_value(v) -> str:
    if isinstance(v, str):
        return plain_multiline(v) if "<" in v else v
    return str(v or "")


def descendant_ids(root_ids: list[int], all_points=None) -> set[int]:
    points = all_points or KnowledgePoint.query.all()
    children = {}
    for p in points:
        children.setdefault(p.parent_id, []).append(p.id)
    result = set(int(x) for x in root_ids if x)
    stack = list(result)
    while stack:
        cur = stack.pop()
        for cid in children.get(cur, []):
            if cid not in result:
                result.add(cid)
                stack.append(cid)
    return result


def auto_match_knowledge(text: str, keywords: list[str] | None = None) -> list[KnowledgePoint]:
    points = KnowledgePoint.query.all()
    found = {}
    for kw in keywords or []:
        kw_clean = re.sub(r"\s+", "", str(kw)).strip("（）()0123456789.-_")
        if not kw_clean:
            continue
        for p in points:
            if p.name == kw_clean or (len(kw_clean) >= 3 and kw_clean in p.name):
                found[p.id] = p
    if len(found) < 4:
        aliases = {
            "离子反应": ["离子方程式", "离子共存"], "氧化还原反应": ["氧化还原", "电子转移", "化合价升降"],
            "阿伏加德罗常数": ["N_A", "NA", "阿伏加德罗"], "物质的量": ["摩尔质量", "物质的量浓度", "气体摩尔体积"],
            "化学平衡": ["平衡常数", "平衡移动", "转化率"], "电解质溶液": ["pH", "水解", "Ksp", "电离平衡"],
            "电化学": ["原电池", "电解池", "电极反应", "电池"], "有机化学基础": ["官能团", "同分异构", "加成", "取代", "酯化"],
            "化学实验": ["实验装置", "滴定", "检验", "除杂", "收集"], "工艺流程题": ["工艺流程", "浸出", "滤渣"],
        }
        for p in points:
            candidates = [p.name] + aliases.get(p.name, [])
            if p.parent_id is None and any(c and c in (text or "") for c in candidates):
                found.setdefault(p.id, p)
        # 再补充题干命中的二级名称
        for p in points:
            if len(found) >= 4:
                break
            if p.parent_id and len(p.name) >= 4 and p.name in (text or ""):
                found.setdefault(p.id, p)
    return list(found.values())[:4]


def upsert_question(data: dict, user_id=None, default_audit="pending", allow_duplicate=False, **kwargs):
    """创建或更新试题。答案存 answers、解析存 analyses，绝不混在同一字段。

    返回 (question, created, duplicate_of_existing_bool)。
    """
    options_raw = data.get("options") or {}
    options = {}
    if isinstance(options_raw, dict):
        for idx, (k, v) in enumerate(options_raw.items()):
            label = re.sub(r"[^A-Z]", "", str(k).upper())[:2] or chr(65 + idx)
            val_html = text_to_html(str(v)) if not str(v).strip().startswith("<") else clean_html(str(v))
            if val_html:
                options[label] = val_html
    elif isinstance(options_raw, list):
        for idx, item in enumerate(options_raw):
            if isinstance(item, dict):
                label = str(item.get("label") or chr(65 + idx)).strip().rstrip(".、")[:2]
                val = item.get("content", "")
            else:
                label = chr(65 + idx)
                val = item
            label = label.upper()
            val_html = text_to_html(str(val)) if not str(val).strip().startswith("<") else clean_html(str(val))
            if val_html:
                options[label] = val_html

    content_html = text_to_html(str(data.get("content") or "")) if not str(data.get("content") or "").strip().startswith("<") else clean_html(str(data.get("content")))
    plain = plain_multiline(content_html)
    if len(plain) < 4 and not data.get("images"):
        raise ValueError("题干内容为空或过短，无法入库")

    answer_text = str(data.get("answer") or data.get("correct_answer") or "").strip()
    analysis_text = str(data.get("analysis") or "").strip()
    answer_html = clean_html(answer_text) if answer_text.startswith("<") else text_to_html(answer_text)
    analysis_html = clean_html(analysis_text) if analysis_text.startswith("<") else text_to_html(analysis_text)

    diff = normalize_difficulty(str(data.get("difficulty") or "中等"))
    qtype = normalize_question_type(str(data.get("question_type") or "单项选择题"), plain_multiline(answer_html))
    grade = normalize_grade(str(data.get("grade") or ""), diff)
    source_type = str(data.get("source_type") or "自主原创题").strip()
    c_hash = make_content_hash(plain, options)

    target = None
    if data.get("id"):
        target = db.session.get(Question, int(data["id"]))
    elif allow_duplicate is False and c_hash:
        target = Question.query.filter_by(content_hash=c_hash).filter(Question.audit_status != "rejected").first()
    if target and not data.get("id"):
        return target, False, True

    if target is None:
        target = Question(question_id=next_question_code())
        db.session.add(target)

    target.content = content_html or f"<p>{data.get('image_note') or '图片试题，详见配图'}</p>"
    target.plain_text = plain or str(data.get("image_note") or "图片试题")
    target.question_type = qtype
    target.grade = grade
    target.difficulty = diff
    try:
        target.score = float(data.get("score") or (3.0 if "选择" in qtype else 6.0))
    except (TypeError, ValueError):
        target.score = 3.0
    target.source_type = source_type
    target.source_name = str(data.get("source_name") or "用户导入")[:240]
    target.source_url = str(data.get("source_url") or "")[:2000]
    try:
        target.year = int(data["year"]) if data.get("year") and int(data["year"]) >= 1950 else None
    except (TypeError, ValueError):
        target.year = None
    target.region = str(data.get("region") or "")[:40]
    target.exam_type = str(data.get("exam_type") or "")[:40]
    target.school = str(data.get("school") or "")[:120]
    target.license_note = str(data.get("license_note") or "来源权利归原权利人所有，仅限已授权范围使用")[:240]
    target.authorization_status = str(data.get("authorization_status") or "待核验")[:30]
    target.is_ai_generated = bool(data.get("is_ai_generated", False))
    target.content_hash = c_hash
    if data.get("score_rate") is not None:
        try:
            target.score_rate = float(data.get("score_rate"))
        except (TypeError, ValueError):
            pass
    if target.created_by_id is None and user_id:
        target.created_by_id = user_id
    if data.get("audit_status"):
        target.audit_status = data["audit_status"]
    else:
        target.audit_status = default_audit

    # 替换选项（仅新建或显式传 options 时）
    if options or target.id is None:
        target.options.clear()
        db.session.flush()
        for idx, (label, val_html) in enumerate(options.items()):
            target.options.append(QuestionOption(label=label, content=val_html, sort_order=idx))

    if target.answer is None:
        target.answer = Answer()
    target.answer.content = answer_html
    target.answer.answer_type = "choice" if qtype in ("单项选择题", "不定项选择题") else "subjective"
    target.answer_status = "complete" if plain_multiline(answer_html) else "missing_answer"

    if analysis_html or target.analysis is None:
        if target.analysis is None:
            target.analysis = Analysis()
        target.analysis.content = analysis_html
        target.analysis.is_ai_generated = bool(data.get("analysis_is_ai", target.analysis.is_ai_generated or False))
        target.analysis.review_status = data.get("analysis_review_status", "approved")
    target.analysis_status = "complete" if analysis_html and len(plain_multiline(analysis_html)) >= 15 else "missing_analysis"

    # 知识点关联
    kp_objs = []
    for kid in data.get("knowledge_ids") or []:
        kp = db.session.get(KnowledgePoint, int(kid))
        if kp:
            kp_objs.append(kp)
    names = data.get("knowledge_names") or data.get("knowledge_keywords") or []
    all_kps = KnowledgePoint.query.all()
    for name in names:
        for kp in all_kps:
            if kp.name == str(name).strip():
                kp_objs.append(kp)
                break
    if not kp_objs:
        kp_objs = auto_match_knowledge(plain + " " + " ".join(names), names if isinstance(names, list) else [names])
    if target.knowledge_links or kp_objs:
        target.knowledge_links.clear()
        db.session.flush()
        for kp in list({k.id: k for k in kp_objs}.values())[:6]:
            target.knowledge_links.append(QuestionKnowledge(knowledge_point_id=kp.id))

    # 图片关联
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(content_html + "<br>" + analysis_html, "html.parser")
    img_urls = [img.get("src") for img in soup.find_all("img") if img.get("src")]
    for u in data.get("images") or []:
        if u and u not in img_urls:
            img_urls.append(u)
    target.question_images.clear()
    db.session.flush()
    for idx, u in enumerate(img_urls[:20]):
        target.question_images.append(QuestionImage(url=u, sort_order=idx))

    db.session.flush()
    return target, True, False


def update_question_from_form(question: Question, form, files=None) -> Question:
    options = {}
    for label in ["A", "B", "C", "D", "E", "F"]:
        val = form.get(f"opt_{label}", "").strip()
        if val:
            options[label] = val
    data = {
        "content": form.get("content", ""),
        "question_type": form.get("question_type"),
        "grade": form.get("grade"),
        "difficulty": form.get("difficulty"),
        "score": form.get("score", 3),
        "source_type": form.get("source_type", "自主原创题"),
        "source_name": form.get("source_name", ""),
        "source_url": form.get("source_url", ""),
        "year": form.get("year", ""),
        "region": form.get("region", ""),
        "exam_type": form.get("exam_type", ""),
        "authorization_status": form.get("authorization_status", "待核验"),
        "license_note": form.get("license_note", ""),
        "answer": form.get("answer", ""),
        "analysis": form.get("analysis", ""),
        "options": options,
        "knowledge_ids": [int(x) for x in form.getlist("knowledge_ids") if str(x).isdigit()],
    }
    # 直接更新当前对象，避免 content_hash 触发查重到其他题
    opts_html = {k: text_to_html(v) for k, v in options.items()}
    question.content = text_to_html(data["content"])
    question.plain_text = plain_multiline(question.content)
    if len(question.plain_text) < 2:
        raise ValueError("题干不能为空")
    question.question_type = normalize_question_type(data["question_type"])
    question.grade = data["grade"] if data["grade"] in ("高一", "高二", "高三") else "高三"
    question.difficulty = data["difficulty"] if data["difficulty"] in ("基础", "中等", "较难", "高考压轴") else "中等"
    try:
        question.score = float(data["score"])
    except ValueError:
        question.score = 3.0
    question.source_type = data["source_type"]
    question.source_name = data["source_name"]
    question.source_url = data["source_url"]
    question.year = int(data["year"]) if str(data["year"]).isdigit() else None
    question.region = data["region"]
    question.exam_type = data["exam_type"]
    question.authorization_status = data["authorization_status"]
    question.license_note = data["license_note"]
    question.content_hash = make_content_hash(question.plain_text, opts_html)
    question.options.clear()
    db.session.flush()
    for i, (label, val) in enumerate(opts_html.items()):
        question.options.append(QuestionOption(label=label, content=val, sort_order=i))
    if not question.answer:
        question.answer = Answer()
    question.answer.content = text_to_html(data["answer"])
    question.answer_status = "complete" if data["answer"].strip() else "missing_answer"
    if not question.analysis:
        question.analysis = Analysis(review_status="approved")
    question.analysis.content = text_to_html(data["analysis"])
    question.analysis_status = "complete" if len(data["analysis"].strip()) >= 15 else "missing_analysis"
    question.knowledge_links.clear()
    db.session.flush()
    for kid in data["knowledge_ids"][:6]:
        question.knowledge_links.append(QuestionKnowledge(knowledge_point_id=kid))
    db.session.commit()
    return question


def check_user_answer(question: Question, user_answer) -> tuple[bool | None, float]:
    """客观题自动判分；主观题返回 (None, 0.0) 供自评。"""
    ua_raw = "".join(user_answer) if isinstance(user_answer, list) else str(user_answer or "")
    ua = plain_multiline(ua_raw).strip()
    standard = plain_multiline(question.correct_answer or "").strip()
    if question.is_choice() and standard:
        letters = sorted(set(re.findall(r"[A-F]", standard.split("（")[0].split("(")[0].upper())))
        u_letters = sorted(set(re.findall(r"[A-F]", ua.upper())))
        ok = bool(letters) and letters == u_letters
        return ok, (float(question.score) if ok else 0.0)
    norm_ua = re.sub(r"\s+", "", ua)
    norm_std = re.sub(r"\s+", "", standard)
    if norm_ua and norm_std and (norm_ua == norm_std or (len(norm_ua) >= 2 and norm_ua in norm_std)):
        return True, float(question.score)
    return None, 0.0


def record_wrong(user_id: int, question: Question, user_answer: str):
    wq = WrongQuestion.query.filter_by(user_id=user_id, question_id=question.id).first()
    if wq:
        wq.wrong_count += 1
        wq.last_answer = str(user_answer or "")[:500]
        wq.mastered = False
    else:
        wq = WrongQuestion(user_id=user_id, question_id=question.id, last_answer=str(user_answer or "")[:500])
        db.session.add(wq)


def find_similar_questions(question: Question, limit=4):
    kp_ids = [k.id for k in question.knowledge_points]
    q = Question.query.filter(Question.id != question.id, Question.audit_status == "approved")
    conds = [Question.question_type == question.question_type]
    if kp_ids:
        conds.append(Question.knowledge_links.any(QuestionKnowledge.knowledge_point_id.in_(kp_ids)))
    return q.filter(or_(*conds)).order_by(Question.views_count.desc(), Question.id.desc()).limit(limit).all()


def get_favorite_ids(user_id: int) -> set[int]:
    return {r[0] for r in db.session.query(Favorite.question_id).filter(Favorite.user_id == user_id).all()}


def remove_question_dependencies(question: Question):
    PaperQuestion.query.filter_by(question_id=question.id).delete(synchronize_session=False)
