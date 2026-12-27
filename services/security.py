import base64
import hashlib
import hmac
import re
import threading
import time
from urllib.parse import urlparse

import bleach
from bleach.css_sanitizer import CSSSanitizer
from bs4 import BeautifulSoup
from cryptography.fernet import Fernet, InvalidToken

ALLOWED_TAGS = [
    "p", "br", "div", "span", "strong", "b", "em", "i", "u", "sub", "sup",
    "table", "thead", "tbody", "tr", "th", "td", "caption", "ul", "ol", "li",
    "img", "h3", "h4", "blockquote", "pre", "code", "hr",
]
ALLOWED_ATTRS = {
    "*": ["class", "title"],
    "img": ["src", "alt", "width", "height"],
    "td": ["colspan", "rowspan"],
    "th": ["colspan", "rowspan"],
}
CSS_SANITIZER = CSSSanitizer(allowed_css_properties=["text-align", "width", "max-width", "font-weight", "color"])


def clean_html(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    cleaned = bleach.clean(
        raw,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRS,
        css_sanitizer=CSS_SANITIZER,
        strip=True,
    )
    # 过滤危险图片协议（仅允许 http(s)、本站相对路径与 data:image/png;base64 小图）
    soup = BeautifulSoup(cleaned, "html.parser")
    for img in soup.find_all("img"):
        src = (img.get("src") or "").strip()
        low = src.lower()
        if low.startswith("javascript:") or low.startswith("data:text"):
            img.decompose()
            continue
        if low.startswith("data:") and not low.startswith("data:image/"):
            img.decompose()
            continue
        if src.startswith("//"):
            img["src"] = "https:" + src
    return str(soup)


def text_to_html(text: str) -> str:
    """纯文本/Markdown OCR 转 HTML，保留已有 HTML 标签与 LaTeX。"""
    text = (text or "").strip()
    if not text:
        return ""
    if re.search(r"</?(p|div|br|table|span|sub|sup|img|ul|ol|h\d)\b", text, re.I):
        return clean_html(text)
    import html as html_mod

    blocks = re.split(r"\n\s*\n", text)
    out = []
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        escaped = "<br>".join(html_mod.escape(line) for line in lines)
        # 简单支持 OCR 常见加粗标记
        escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
        out.append(f"<p>{escaped}</p>")
    return clean_html("".join(out))


def html_to_plain(html: str) -> str:
    return plain_multiline(html)


def plain_multiline(html: str) -> str:
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup.find_all(["p", "div", "tr", "li"]):
        tag.append("\n")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    text = soup.get_text("", strip=False)
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def normalize_code(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())


def code_hash(code: str, secret_key: str) -> str:
    return hmac.new(secret_key.encode("utf-8"), normalize_code(code).encode("ascii"), hashlib.sha256).hexdigest()


def sha256_hex(value: str | bytes) -> str:
    data = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(data).hexdigest()


class SecretBox:
    """使用 SECRET_KEY 派生 Fernet 密钥，加密保存激活码便于本人在个人中心备份。"""

    def __init__(self, secret_key: str):
        key = base64.urlsafe_b64encode(hashlib.sha256(secret_key.encode("utf-8")).digest())
        self.fernet = Fernet(key)

    def encrypt(self, value: str) -> str:
        return self.fernet.encrypt(value.encode("utf-8")).decode("ascii")

    def decrypt(self, token: str) -> str:
        try:
            return self.fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError):
            return ""


class SlidingWindowRateLimiter:
    def __init__(self, limit=12, window_seconds=300):
        self.limit = limit
        self.window_seconds = window_seconds
        self.events = {}
        self.lock = threading.Lock()

    def check_and_hit(self, key: str) -> bool:
        now = time.time()
        with self.lock:
            arr = [t for t in self.events.get(key, []) if now - t < self.window_seconds]
            if len(arr) >= self.limit:
                self.events[key] = arr
                return False
            arr.append(now)
            self.events[key] = arr
            return True

    def reset(self, key: str):
        with self.lock:
            self.events.pop(key, None)


def is_safe_next_url(url: str) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    return not parsed.scheme and not parsed.netloc and url.startswith("/") and not url.startswith("//")
