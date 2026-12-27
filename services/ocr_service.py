import base64
from flask import current_app

_paddle_instance = None


def ai_ocr_available() -> bool:
    return bool(current_app.config.get("AI_API_KEY") and current_app.config.get("AI_VISION_MODEL"))


def paddle_ocr_available() -> bool:
    if not current_app.config.get("ENABLE_PADDLE_OCR"):
        return False
    try:
        import paddleocr  # noqa: F401

        return True
    except ImportError:
        return False


def ocr_status() -> dict:
    return {
        "ai_ocr": ai_ocr_available(),
        "paddle_ocr": paddle_ocr_available(),
        "any": ai_ocr_available() or paddle_ocr_available(),
    }


def ocr_image_bytes(data: bytes, mime_type: str = "image/png") -> str:
    """优先使用已配置视觉大模型识别化学公式，否则使用可选 PaddleOCR。都不存在时抛清晰提示。"""
    if ai_ocr_available():
        b64 = base64.b64encode(data).decode("ascii")
        url = f"{current_app.config['AI_BASE_URL']}/chat/completions"
        headers = {"Authorization": f"Bearer {current_app.config['AI_API_KEY']}", "Content-Type": "application/json"}
        prompt = (
            "你是高中化学试题 OCR 专家。请完整、忠实识别这张化学试题图片中的文字，按 Markdown 输出。"
            "要求：1）化学式、离子电荷、上下标使用 Unicode（如 Fe³⁺、SO₄²⁻、H₂SO₄）或 LaTeX（$...$）；"
            "2）化学方程式保留反应条件、可逆号或箭头；3）表格转 Markdown 表格；"
            "4）实验装置图、流程图用文字简要注明【图：...】以便保留语义；5）若有答案与解析请分开标注【答案】和【解析】；"
            "6）只输出识别结果，不要解题、不要解释，去掉外层 ```markdown 代码块。"
        )
        payload = {
            "model": current_app.config["AI_VISION_MODEL"],
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
            ]}],
            "temperature": 0.1,
            "max_tokens": 4096,
        }
        import requests

        resp = requests.post(url, headers=headers, json=payload, timeout=current_app.config.get("AI_TIMEOUT", 75))
        if resp.status_code >= 400:
            raise RuntimeError(f"视觉 OCR 接口返回 {resp.status_code}：{resp.text[:300]}")
        content = (resp.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
        content = content.strip()
        if content.startswith("```"):
            lines = content.splitlines()
            content = "\n".join(lines[1:-1] if lines[-1].startswith("```") else lines[1:]).strip()
        if not content:
            raise RuntimeError("视觉 OCR 返回内容为空")
        return content

    if paddle_ocr_available():
        global _paddle_instance
        if _paddle_instance is None:
            from paddleocr import PaddleOCR

            _paddle_instance = PaddleOCR(use_angle_cls=True, lang="ch", show_log=False)
        import numpy as np
        from PIL import Image
        import io

        img = np.array(Image.open(io.BytesIO(data)).convert("RGB"))
        result = _paddle_instance.ocr(img, cls=True)
        texts = []
        for page in result or []:
            for line in page or []:
                if isinstance(line, (list, tuple)) and len(line) >= 2 and isinstance(line[1], (list, tuple)):
                    texts.append(str(line[1][0]))
        out = "\n".join(texts)
        if not out.strip():
            raise RuntimeError("PaddleOCR 未识别到文字")
        return out

    raise RuntimeError("未启用 OCR：可在 .env 配置 AI_API_KEY 与 AI_VISION_MODEL 使用视觉 OCR，或本地安装 requirements-ocr.txt 并设 ENABLE_PADDLE_OCR=true。未配置时图片也会作为图片题保存并进入待审核区。")
