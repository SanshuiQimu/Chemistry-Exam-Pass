import json
import re
from datetime import datetime, timezone
import html as html_mod

import requests
from flask import current_app

from extensions import db
from models.knowledge import KnowledgePoint
from models.question import Analysis, Question
from models.source import AIGenerationRecord
from services.question_service import normalize_difficulty, upsert_question
from services.security import clean_html


def ai_enabled() -> bool:
    return bool(current_app.config.get("AI_API_KEY"))


def _strip_json_fences(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        lines = t.splitlines()
        t = "\n".join(lines[1:-1] if lines[-1].strip().startswith("```") else lines[1:]).strip()
    start = t.find("{")
    end = t.rfind("}")
    if start != -1 and end > start:
        return t[start:end + 1]
    return t


def chat_json(system_prompt: str, user_prompt: str, max_tokens=4096) -> dict:
    if not ai_enabled():
        raise RuntimeError("AI 接口未配置：请在 .env 或云端环境变量中设置 AI_API_KEY、AI_BASE_URL、AI_MODEL。")
    url = f"{current_app.config['AI_BASE_URL']}/chat/completions"
    headers = {"Authorization": f"Bearer {current_app.config['AI_API_KEY']}", "Content-Type": "application/json"}
    payload = {
        "model": current_app.config["AI_MODEL"],
        "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=current_app.config.get("AI_TIMEOUT", 75))
    if resp.status_code >= 400 and "response_format" in resp.text:
        payload.pop("response_format", None)
        resp = requests.post(url, headers=headers, json=payload, timeout=current_app.config.get("AI_TIMEOUT", 75))
    if resp.status_code >= 400:
        raise RuntimeError(f"AI 接口返回 {resp.status_code}：{resp.text[:400]}")
    data = resp.json()
    content = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
    if not content:
        raise RuntimeError("AI 返回内容为空")
    try:
        return json.loads(_strip_json_fences(content))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"AI 返回不是有效 JSON，请重试：{content[:200]}") from exc


def _question_context(q: Question) -> str:
    opts = "\n".join(f"{o.label}. {html_mod.unescape(re.sub('<[^>]+>', '', o.content))}" for o in q.options)
    kps = "、".join(k.name for k in q.knowledge_points)
    return (
        f"题号：{q.question_id}\n题型：{q.question_type}\n年级：{q.grade}\n当前难度标签：{q.difficulty}\n"
        f"题干：{q.plain_text}\n选项：\n{opts}\n参考答案：{q.correct_answer or '（缺失）'}\n"
        f"原解析：{(q.detailed_analysis and re.sub('<[^>]+>', ' ', q.detailed_analysis)) or '（无）'}\n已有知识点标签：{kps}"
    )


def generate_ai_draft(question: Question, task_type: str, user_id=None) -> AIGenerationRecord:
    context = _question_context(question)
    system = (
        "你是严谨的高中化学教研专家，熟悉人教版高中化学必修与选择性必修教材和浙江学考、高考要求。"
        "所有化学式注意化合价、电荷与上下标，方程式必须配平并注明必要条件，不得编造事实。"
        "严格只输出 JSON 对象，不要输出 Markdown 代码围栏。所有 HTML 字段只允许 p、br、strong、ul、ol、li、sub、sup 标签。"
    )
    prompts = {
        "analysis": (
            "请对本题生成详细解析草稿。返回 JSON 结构："
            '{"knowledge_points":["知识点1"],"solution_idea":"总体解题思路","key_points":"关键知识",'
            '"formulas":"相关公式","equations":"相关化学或离子方程式","steps":["步骤1","步骤2"],'
            '"option_analysis":{"A":"选项A分析","B":"选项B分析"},"experiment_principle":"实验原理或流程说明（非实验题可空字符串）",'
            '"common_mistakes":"常见错误与易错提醒","difficulty":"基础|中等|较难|高考压轴"}'
        ),
        "knowledge": '请识别本题考查的高中化学知识点，返回 JSON：{"knowledge_points":["最匹配的标准知识点名，优先：物质的量、阿伏加德罗常数、离子反应、氧化还原反应、元素周期律、化学反应与能量、化学反应速率、化学平衡、电解质溶液、电化学、金属及其化合物、非金属及其化合物、有机化学基础、化学实验、物质结构与性质、化学工艺流程及常见二级分支"],"reason":"匹配理由"}',
        "difficulty": '请结合思维步骤、知识跨度、计算量与易错程度判断难度，返回 JSON：{"difficulty":"基础|中等|较难|高考压轴","score_suggestion":3,"reason":"判断依据"}',
        "check": '请核查参考答案与题干、解析是否一致（计算、方程式配平、选项字母、单位），返回 JSON：{"consistent":true,"verdict":"一致|疑似不一致|需人工核对","problems":["问题1"],"suggested_answer":"仅供参考的建议修正答案（不自动覆盖）","explanation":"核查过程"}',
        "similar": '请生成 2 道考查相同核心知识点但情境或数据不同的高中化学原创练习题，不得照抄原题。返回 JSON：{"questions":[{"content":"题干（HTML，化学式用上下标标签或Unicode）","question_type":"题型","options":{"A":"...","B":"...","C":"...","D":"..."},"answer":"参考答案","analysis":"详细解析（HTML）","difficulty":"基础|中等|较难|高考压轴","grade":"高一|高二|高三","knowledge_points":["知识点名"]}]}（非选择题 options 可为空对象）',
    }
    if task_type not in prompts:
        raise ValueError("不支持的 AI 任务类型")
    user_prompt = prompts[task_type] + "\n\n题目信息：\n" + context
    parsed = chat_json(system, user_prompt)

    html_output = ""
    if task_type == "analysis":
        def esc(x):
            return html_mod.escape(str(x or "")).replace("\n", "<br>")

        parts = ["<p><strong>【AI 生成解析草稿 · 待审核】</strong></p>"]
        if parsed.get("knowledge_points"):
            parts.append(f"<p><strong>本题考查知识点：</strong>{esc('、'.join(parsed['knowledge_points']))}</p>")
        parts.append(f"<p><strong>解题思路：</strong>{esc(parsed.get('solution_idea'))}</p>")
        parts.append(f"<p><strong>关键知识：</strong>{esc(parsed.get('key_points'))}</p>")
        if parsed.get("formulas"):
            parts.append(f"<p><strong>相关公式：</strong>{esc(parsed.get('formulas'))}</p>")
        if parsed.get("equations"):
            parts.append(f"<p><strong>反应方程式：</strong>{esc(parsed.get('equations'))}</p>")
        steps = parsed.get("steps") or []
        if steps:
            parts.append("<p><strong>分步解析：</strong></p><ol>" + "".join(f"<li>{esc(s)}</li>" for s in steps) + "</ol>")
        if parsed.get("experiment_principle"):
            parts.append(f"<p><strong>实验/工艺原理说明：</strong>{esc(parsed.get('experiment_principle'))}</p>")
        opts_a = parsed.get("option_analysis") or {}
        if isinstance(opts_a, dict) and opts_a:
            parts.append("<p><strong>各选项分析：</strong></p><ul>" + "".join(f"<li><strong>{esc(k)}：</strong>{esc(v)}</li>" for k, v in opts_a.items()) + "</ul>")
        parts.append(f"<p><strong>易错提醒：</strong>{esc(parsed.get('common_mistakes'))}</p>")
        html_output = clean_html("".join(parts))
    elif task_type == "check":
        html_output = clean_html(
            f"<p><strong>一致性结论：</strong>{html_mod.escape(str(parsed.get('verdict', '')))}</p>"
            f"<p><strong>核查说明：</strong>{html_mod.escape(str(parsed.get('explanation', '')))}</p>"
            + ("<p><strong>AI 建议答案（仅供人工核对，不会自动覆盖）：</strong>" + html_mod.escape(str(parsed.get("suggested_answer", ""))) + "</p>" if parsed.get("suggested_answer") else "")
            + ("<ul>" + "".join(f"<li>{html_mod.escape(str(p))}</li>" for p in parsed.get("problems", [])) + "</ul>" if parsed.get("problems") else "")
        )
    else:
        html_output = "<pre>" + html_mod.escape(json.dumps(parsed, ensure_ascii=False, indent=2)) + "</pre>"

    record = AIGenerationRecord(
        question_id=question.id, user_id=user_id, task_type=task_type,
        model=current_app.config["AI_MODEL"], prompt_summary=f"{task_type} for {question.question_id}",
        output_content=html_output, parsed_json=parsed, is_ai_generated=True, status="pending",
    )
    db.session.add(record)
    db.session.commit()
    return record


def auto_fill_analysis_for_question(question: Question, user_id=None) -> tuple[bool, str]:
    """自动为缺解析题目调用 AI 补全解析并直接应用；绝不修改或编造参考答案。
    仅在当前解析为空且已配置 AI_API_KEY 时执行。返回 (是否成功, 说明)。
    """
    if question.detailed_analysis and question.analysis_status == "complete":
        return True, "已有解析，跳过"
    if not ai_enabled():
        return False, "未配置 AI_API_KEY，已保留空解析待补"
    try:
        rec = generate_ai_draft(question, "analysis", user_id=user_id)
        # 复用审核应用逻辑，但去掉“待审核”字样并直接标记已审核的 AI 辅助解析
        content = (rec.output_content or "").replace("【AI 生成解析草稿 · 待审核】", "【AI 辅助解析 · 自动补全】")
        if not content or len(content) < 30:
            return False, "AI 返回解析内容过短，未写入"
        if not question.analysis:
            question.analysis = Analysis()
        question.analysis.content = content
        question.analysis.is_ai_generated = True
        question.analysis.review_status = "approved"
        question.analysis_status = "complete"
        rec.status = "approved"
        rec.applied = True
        from datetime import datetime, timezone

        rec.reviewed_at = datetime.now(timezone.utc)
        db.session.commit()
        return True, "AI 解析已自动补全（参考答案未改动）"
    except Exception as exc:
        db.session.rollback()
        return False, str(exc)[:240]


def review_ai_record(record: AIGenerationRecord, approve: bool, apply_analysis: bool = True, overwrite_human_analysis: bool = False, reviewer_id=None):
    if record.status != "pending":
        raise ValueError("该 AI 记录已审核，请勿重复操作")
    now = datetime.now(timezone.utc)
    record.status = "approved" if approve else "rejected"
    record.reviewed_at = now

    if approve and record.task_type == "analysis" and record.question_id:
        q = db.session.get(Question, record.question_id)
        apply_analysis_flag = apply_analysis
        if q and apply_analysis_flag:
            has_human = q.analysis and q.analysis.content and not q.analysis.is_ai_generated
            if not has_human or overwrite_human_analysis:
                if not q.analysis:
                    q.analysis = Analysis()
                q.analysis.content = record.output_content
                q.analysis.is_ai_generated = True
                q.analysis.review_status = "approved"
                q.analysis_status = "complete"
                record.applied = True

    elif approve and record.task_type == "knowledge" and record.question_id and record.parsed_json:
        q = db.session.get(Question, record.question_id)
        if q:
            names = record.parsed_json.get("knowledge_points") or []
            from models.question import QuestionKnowledge

            q.knowledge_links.clear()
            for name in names:
                kp = KnowledgePoint.query.filter_by(name=str(name).strip()).first()
                if not kp:
                    kp = KnowledgePoint.query.filter(KnowledgePoint.name.contains(str(name).strip())).first()
                if kp:
                    q.knowledge_links.append(QuestionKnowledge(knowledge_point_id=kp.id))
            record.applied = True

    elif approve and record.task_type == "difficulty" and record.question_id and record.parsed_json:
        q = db.session.get(Question, record.question_id)
        if q:
            q.difficulty = normalize_difficulty(record.parsed_json.get("difficulty", q.difficulty))
            record.applied = True

    elif approve and record.task_type == "similar" and record.parsed_json:
        created_ids = []
        for item in (record.parsed_json.get("questions") or [])[:5]:
            item["is_ai_generated"] = True
            item["source_name"] = "AI 辅助生成练习题（人工审核通过入库）"
            item["source_type"] = "自主原创题"
            item["license_note"] = "AI 生成内容，经人工审核后入库；不含第三方原题复制"
            q_new, _, _ = upsert_question(item, user_id=reviewer_id, default_audit="pending", allow_duplicate=True)
            created_ids.append(q_new.question_id)
        record.prompt_summary += f"；已生成待审核新题: {', '.join(created_ids)}"
        record.applied = True

    db.session.commit()
    return record
