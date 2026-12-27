import io
import mimetypes
import uuid
from pathlib import Path
from urllib.parse import urlparse

import requests
from flask import Response, current_app, send_file, send_from_directory
from werkzeug.utils import secure_filename

from services.security import sha256_hex


def s3_enabled() -> bool:
    cfg = current_app.config
    return bool(cfg.get("STORAGE_ENDPOINT") and cfg.get("STORAGE_ACCESS_KEY") and cfg.get("STORAGE_SECRET_KEY") and cfg.get("STORAGE_BUCKET"))


def _s3_client():
    import boto3

    cfg = current_app.config
    return boto3.client(
        "s3",
        endpoint_url=cfg["STORAGE_ENDPOINT"],
        region_name=cfg.get("STORAGE_REGION") or "auto",
        aws_access_key_id=cfg["STORAGE_ACCESS_KEY"],
        aws_secret_access_key=cfg["STORAGE_SECRET_KEY"],
    )


def save_bytes(data: bytes, original_name: str, prefix="uploads") -> tuple[str, str, str]:
    """返回 (storage_key, 外部可访问URL, content_type)。"""
    safe_name = secure_filename(original_name) or "file.bin"
    # secure_filename 对纯中文可能返回空，保留原扩展名
    ext = Path(original_name).suffix.lower()[:12] or ".bin"
    digest = sha256_hex(data)[:12]
    key = f"{prefix}/{digest}_{uuid.uuid4().hex[:8]}{ext}"
    mime = mimetypes.guess_type(original_name)[0] or "application/octet-stream"

    if s3_enabled():
        cfg = current_app.config
        _s3_client().put_object(Bucket=cfg["STORAGE_BUCKET"], Key=key, Body=data, ContentType=mime)
        if cfg.get("STORAGE_PUBLIC_URL"):
            url = f"{cfg['STORAGE_PUBLIC_URL']}/{key}"
        else:
            url = f"/media/{key}"
        return key, url, mime

    upload_dir = Path(current_app.config["UPLOAD_DIR"])
    full = upload_dir / key
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_bytes(data)
    return key, f"/uploads/{key}", mime


def read_bytes_by_key(key: str) -> bytes:
    if s3_enabled():
        cfg = current_app.config
        obj = _s3_client().get_object(Bucket=cfg["STORAGE_BUCKET"], Key=key)
        return obj["Body"].read()
    upload_dir = Path(current_app.config["UPLOAD_DIR"]).resolve()
    full = (upload_dir / key).resolve()
    if not str(full).startswith(str(upload_dir)):
        raise ValueError("非法文件路径")
    return full.read_bytes()


def fetch_remote_bytes(url: str, timeout=20, max_bytes=15 * 1024 * 1024) -> bytes:
    """下载图片或公开资源（带私网地址防护）。"""
    from services.adapters.base import assert_safe_public_url

    assert_safe_public_url(url)
    headers = {"User-Agent": "Mozilla/5.0 (compatible; ChemistryQuestionPlatform/1.0)"}
    with requests.get(url, headers=headers, timeout=timeout, stream=True, allow_redirects=False) as r:
        if 300 <= r.status_code < 400:
            # 不跟随跨域重定向，避免绕过 SSRF 检查
            raise ValueError("远程资源发生重定向，已停止下载")
        r.raise_for_status()
        chunks = []
        total = 0
        for chunk in r.iter_content(65536):
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("远程文件超过大小上限")
            chunks.append(chunk)
        return b"".join(chunks)


def media_response(storage_key: str):
    if s3_enabled():
        cfg = current_app.config
        obj = _s3_client().get_object(Bucket=cfg["STORAGE_BUCKET"], Key=storage_key)
        data = obj["Body"].read()
        mime = obj.get("ContentType") or mimetypes.guess_type(storage_key)[0] or "application/octet-stream"
        resp = Response(data, mimetype=mime)
        resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp
    return send_from_directory(current_app.config["UPLOAD_DIR"], storage_key, conditional=True)


def resolve_image_bytes(src: str) -> bytes | None:
    try:
        if not src or src.startswith("data:image/svg"):
            return None
        if src.startswith("data:image/") and ";base64," in src:
            import base64

            return base64.b64decode(src.split(";base64,", 1)[1])
        if src.startswith("/media/"):
            return read_bytes_by_key(src[len("/media/"):])
        if src.startswith("/uploads/"):
            return read_bytes_by_key(src[len("/uploads/"):])
        if src.startswith("/static/"):
            static_root = Path(current_app.root_path) / "static"
            full_static = (static_root / src[len("/static/"):]).resolve()
            if str(full_static).startswith(str(static_root.resolve())) and full_static.is_file():
                return full_static.read_bytes()
        parsed = urlparse(src)
        if parsed.scheme in ("http", "https"):
            return fetch_remote_bytes(src, timeout=15, max_bytes=10 * 1024 * 1024)
        full = Path(current_app.config["UPLOAD_DIR"]) / src.lstrip("/")
        if full.exists() and full.is_file():
            return full.read_bytes()
    except Exception as exc:
        current_app.logger.warning("读取试卷图片失败 %s: %s", src[:80], exc)
    return None
