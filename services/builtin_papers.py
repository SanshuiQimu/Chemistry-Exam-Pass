"""内置高考真题种子（随代码与静态资源一起部署，重启或云端临时库重建后自动幂等恢复）。

数据来源：用户提供的 2023 浙江化学真题 PDF，经 PDF 智能框选 + 字符级上下标还原 + 官方答案核对生成。
图片全部为做题必要附图（存放于 static/builtin_figures/ 与 public/static/builtin_figures/，CDN 直供），
不含任何整题裁切截图；解析在原答案 PDF 中未提供，默认留空待用户或 AI 补全，绝不编造。
"""
import json
import re
from pathlib import Path

from extensions import db
from models.question import Question
from services.question_service import upsert_question

BUILTIN_JSON = Path(__file__).resolve().parent / "builtin_data" / "zj2023.json"


def _plain(html_str: str) -> str:
    """提取纯文字并去除全部空白字符，便于跨 HTML 标签边界做稳定前缀匹配。"""
    return re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", html_str or ""))


def load_zj2023_payload() -> dict:
    return json.loads(BUILTIN_JSON.read_text(encoding="utf-8"))


def seed_builtin_papers(app) -> dict:
    """幂等写入内置真题；已存在则原地更新官方内容与静态附图引用，不重复插入。"""
    stats = {"created": 0, "updated": 0, "skipped": 0}
    if not BUILTIN_JSON.exists():
        return stats
    payload = load_zj2023_payload()
    items = payload.get("items") or []
    source_name = payload.get("source_name") or "2023年高考浙江卷化学真题（内置）"

    with app.app_context():
        existing = Question.query.filter_by(source_name=source_name).all()
        for item in items:
            prefix = _plain(item.get("content", ""))[:24]
            target = next((q for q in existing if _plain(q.plain_text or "").startswith(prefix[:16])), None)
            data = dict(item)
            data["audit_status"] = "approved"
            data["images"] = []
            try:
                if target is not None:
                    data["id"] = target.id
                q_obj, _ok, is_dup = upsert_question(data, default_audit="approved", allow_duplicate=False)
                # 若因用户已自行导入同内容而命中去重，确保它也处于公开可用状态
                if is_dup and q_obj.audit_status != "approved":
                    q_obj.audit_status = "approved"
                if target is None and not is_dup:
                    stats["created"] += 1
                else:
                    stats["updated"] += 1
            except Exception as exc:
                db.session.rollback()
                stats["skipped"] += 1
                app.logger.warning("内置真题条目 %s 写入跳过：%s", item.get("builtin_key"), exc)
        try:
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            app.logger.warning("内置真题提交跳过：%s", exc)
    if stats["created"] or stats["updated"]:
        app.logger.info("内置 2023 浙江化学真题已就绪：新增 %s，更新 %s", stats["created"], stats["updated"])
    return stats
