import math
import random
from collections import Counter

from extensions import db
from models.knowledge import KnowledgePoint
from models.paper import Paper, PaperQuestion
from models.question import Question, QuestionKnowledge
from services.question_service import descendant_ids

DEFAULT_TYPE_SCORES = {
    "单项选择题": 3.0, "不定项选择题": 4.0, "填空题": 4.0, "实验题": 10.0,
    "推断题": 8.0, "工艺流程题": 10.0, "计算题": 10.0, "综合题": 10.0,
}
DIFFICULTIES = ["基础", "中等", "较难", "高考压轴"]


def _largest_remainder(total: int, weights: dict) -> dict:
    s = sum(max(0.0, float(v)) for v in weights.values())
    if s <= 0:
        out = {k: 0 for k in weights}
        out[next(iter(out))] = total
        return out
    raw = {k: total * max(0.0, float(v)) / s for k, v in weights.items()}
    base = {k: int(math.floor(v)) for k, v in raw.items()}
    rem = total - sum(base.values())
    order = sorted(weights.keys(), key=lambda k: (raw[k] - base[k], weights[k]), reverse=True)
    for i in range(rem):
        base[order[i % len(order)]] += 1
    return base


def smart_select(params: dict) -> tuple[list[tuple[Question, float]], dict]:
    """智能抽题：难度配额 + 知识点多样性惩罚 + 邻近难度替补（明确报告）。"""
    rng = random.Random(params.get("seed") or random.randint(1, 99999999))
    question_types = params.get("question_types") or [
        "单项选择题", "填空题", "实验题", "综合题",
    ]
    total_questions = max(1, min(100, int(params.get("total_questions") or 22)))
    default_weights = {"单项选择题": 7, "填空题": 3, "实验题": 2, "推断题": 1, "工艺流程题": 2, "计算题": 1, "综合题": 2, "不定项选择题": 2}
    type_counts_input = params.get("type_counts") or {}
    weights = {}
    for qt in question_types:
        raw_c = type_counts_input.get(qt)
        weights[qt] = int(raw_c) if raw_c is not None and str(raw_c).strip().isdigit() and int(raw_c) >= 0 else default_weights.get(qt, 1)
    if sum(weights.values()) <= 0:
        weights[question_types[0]] = 1
    # 若用户显式给了各题型数量，以各题型数量为准；否则按 total_questions 与权重分配
    explicit_counts = any(type_counts_input.get(qt) not in (None, "") for qt in question_types)
    if explicit_counts:
        desired_counts = {qt: max(0, int(weights[qt])) for qt in question_types}
    else:
        desired_counts = _largest_remainder(total_questions, weights)
    total_slots = sum(desired_counts.values())

    diff_ratio_input = params.get("difficulty_ratio") or {"基础": 30, "中等": 50, "较难": 20, "高考压轴": 0}
    diff_ratio = {d: max(0.0, float(diff_ratio_input.get(d, 0) or 0)) for d in DIFFICULTIES}
    if sum(diff_ratio.values()) <= 0:
        diff_ratio = {"基础": 30, "中等": 50, "较难": 20, "高考压轴": 0}
    desired_diff = _largest_remainder(total_slots, diff_ratio)

    q = Question.query.filter(Question.audit_status == "approved")
    grade = params.get("grade") or "高三"
    if grade != "全部":
        q = q.filter(Question.grade == grade)
    source_types = params.get("source_types") or []
    if source_types:
        q = q.filter(Question.source_type.in_(source_types))
    years = params.get("years") or []
    if years:
        q = q.filter(Question.year.in_([int(y) for y in years if str(y).isdigit()]))
    kp_scope = [int(x) for x in (params.get("knowledge_ids") or []) if x]
    scope_kp_ids = descendant_ids(kp_scope) if kp_scope else set()
    if scope_kp_ids:
        q = q.filter(Question.knowledge_links.any(QuestionKnowledge.knowledge_point_id.in_(scope_kp_ids)))

    pool = q.all()
    pool_by_type = {}
    for item in pool:
        pool_by_type.setdefault(item.question_type, []).append(item)

    selected = []
    selected_ids = set()
    knowledge_counter = Counter()
    top_knowledge_counter = Counter()
    point_parent = {p.id: (p.parent_id or p.id) for p in KnowledgePoint.query.all()}
    shortages = []
    adjustments = []
    used_diff_actual = Counter()

    def choose_one(candidates, desired_d, used_this_type):
        fresh = [c for c in candidates if c.id not in selected_ids]
        if not fresh:
            return None
        scored = []
        for c in fresh:
            kp_ids = [k.id for k in c.knowledge_points]
            top_ids = {point_parent.get(k, k) for k in kp_ids}
            overlap_cost = sum(knowledge_counter[k] ** 1.5 for k in kp_ids) * 2.2
            top_overlap = sum(max(0, top_knowledge_counter[t] - 1) for t in top_ids) * 1.5
            same_type_repeat_penalty = used_this_type.get(c.id, 0)
            noise = rng.random() * 2.2
            # 保留原始分值参考权重，优先分值接近题型均值的题
            scored.append((overlap_cost + top_overlap + noise, c))
        scored.sort(key=lambda x: x[0])
        return scored[0][1]

    fallback_map = {
        "基础": ["中等"], "中等": ["基础", "较难"], "较难": ["中等", "高考压轴"], "高考压轴": ["较难", "中等"],
    }
    allow_fallback = params.get("allow_difficulty_fallback", True)

    for qt, n in desired_counts.items():
        if n <= 0:
            continue
        candidates = pool_by_type.get(qt, [])
        type_diff_target = _largest_remainder(n, diff_ratio)
        used_this_type = Counter()
        type_selected = 0
        for d in DIFFICULTIES:
            need = type_diff_target[d]
            for _ in range(need):
                if type_selected >= n:
                    break
                pick = choose_one([c for c in candidates if c.difficulty == d], d, used_this_type)
                used_label = d
                if not pick and allow_fallback:
                    for alt_d in fallback_map.get(d, []):
                        pick = choose_one([c for c in candidates if c.difficulty == alt_d], alt_d, used_this_type)
                        if pick:
                            used_label = alt_d
                            adjustments.append(f"{qt}原定“{d}”题源不足，1 道替补为“{alt_d}”")
                            break
                if pick:
                    selected.append((pick, float(params.get("type_scores", {}).get(qt) or DEFAULT_TYPE_SCORES.get(qt, 5.0))))
                    selected_ids.add(pick.id)
                    for kp in pick.knowledge_points:
                        knowledge_counter[kp.id] += 1
                    for kp in pick.knowledge_points:
                        top_id = point_parent.get(kp.id, kp.id)
                        top_knowledge_counter[top_id] += 1
                    type_selected += 1
                    used_diff_actual[pick.difficulty] += 1
                else:
                    shortages.append(f"{qt}（难度：{d}）缺少可用题目")

        if type_selected < n:
            # 题型内跨难度补齐剩余名额
            extra = n - type_selected
            for _ in range(extra):
                pick = choose_one(candidates, "任意", used_this_type)
                if pick:
                    selected.append((pick, float(params.get("type_scores", {}).get(qt) or DEFAULT_TYPE_SCORES.get(qt, 5.0))))
                    selected_ids.add(pick.id)
                    for kp in pick.knowledge_points:
                        knowledge_counter[kp.id] += 1
                        top_id = point_parent.get(kp.id, kp.id)
                        top_knowledge_counter[top_id] += 1
                    type_selected += 1
                    used_diff_actual[pick.difficulty] += 1
                else:
                    shortages.append(f"{qt}总题量不足，缺少 {n - type_selected} 道（当前题型题库仅 {len(candidates)} 道符合条件）")
                    break

    target_total = float(params.get("total_score") or 100)
    scores = _fit_scores([s for _, s in selected], target_total)
    final_selection = [(pair[0], scores[i]) for i, pair in enumerate(selected)]
    actual_total = round(sum(sc for _, sc in final_selection), 2)

    report = {
        "requested_total_score": target_total,
        "actual_total_score": actual_total,
        "desired_question_count": total_slots,
        "actual_question_count": len(selected),
        "desired_type_counts": desired_counts,
        "actual_type_counts": {},
        "actual_difficulty": {d: used_diff_actual.get(d, 0) for d in DIFFICULTIES},
        "desired_difficulty_count": desired_diff,
        "shortages": list(dict.fromkeys(shortages)),
        "adjustments": adjustments[:30],
        "pool_count": len(pool),
    }
    tc = Counter(q.question_type for q, _ in final_selection)
    report["actual_type_counts"] = {qt: tc.get(qt, 0) for qt in question_types if desired_counts.get(qt, 0) > 0 or tc.get(qt, 0)}
    # 题型顺序按常用试卷结构排序：选择→填空→推断/实验→流程/计算→综合
    order_map = {qt: i for i, qt in enumerate(["单项选择题", "不定项选择题", "填空题", "推断题", "实验题", "工艺流程题", "计算题", "综合题"])}
    final_selection.sort(key=lambda pair: order_map.get(pair[0].question_type, 99))
    return final_selection, report


def _fit_scores(default_scores: list[float], target_total: float) -> list[float]:
    """按题型默认分值比例缩放到目标总分（保留 0.5 分步进，并尽量精确等于目标总分）。"""
    if not default_scores:
        return []
    base_sum = sum(default_scores) or len(default_scores)
    raw = [s * target_total / base_sum for s in default_scores]
    rounded = [max(0.5, round(x * 2) / 2) for x in raw]
    diff_steps = round((target_total - sum(rounded)) * 2)
    idx = 0
    guard = 0
    while diff_steps != 0 and guard < 10000:
        pos = idx % len(rounded)
        if diff_steps > 0:
            rounded[pos] = round(rounded[pos] + 0.5, 2)
            diff_steps -= 1
        elif rounded[pos] > 0.5:
            rounded[pos] = round(rounded[pos] - 0.5, 2)
            diff_steps += 1
        idx += 1
        guard += 1
    return rounded


def write_questions_to_paper(paper: Paper, selection: list[tuple[Question, float]]):
    paper.questions.clear()
    db.session.flush()
    for seq, (q, score) in enumerate(selection, start=1):
        paper.questions.append(PaperQuestion(question_id=q.id, sequence=seq, score=float(score)))
    db.session.flush()
    paper.recalc_total()
