import re
import secrets
from datetime import datetime, timezone

from flask import current_app
from flask_login import login_user, logout_user
from sqlalchemy.exc import IntegrityError

from extensions import db
from models.user import ActivatedDevice, ActivationCode, User
from services.security import (
    SecretBox,
    SlidingWindowRateLimiter,
    code_hash,
    normalize_code,
    sha256_hex,
)

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 去除易混淆 0/O、1/I
activation_limiter = SlidingWindowRateLimiter(limit=15, window_seconds=300)


def generate_code_string() -> str:
    groups = ["".join(secrets.choice(CODE_ALPHABET) for _ in range(4)) for _ in range(3)]
    return "HX-" + "-".join(groups)


def format_code_input(code: str) -> str:
    norm = normalize_code(code)
    if norm.startswith("HX") and len(norm) > 2:
        body = norm[2:]
    else:
        body = norm
    parts = [body[i:i + 4] for i in range(0, len(body), 4)]
    prefix = "HX" if norm.startswith("HX") else ""
    return "-".join(([prefix] if prefix else []) + parts)


def create_activation_code(code: str = "", label: str = "", is_admin: bool = False, expires_at=None):
    raw_code = format_code_input(code) if code.strip() else generate_code_string()
    norm = normalize_code(raw_code)
    if len(norm) < 6:
        raise ValueError("激活码至少需要 6 位字母或数字")
    secret = current_app.config["SECRET_KEY"]
    exists = ActivationCode.query.filter_by(code_hash=code_hash(raw_code, secret)).first()
    if exists:
        raise ValueError("该激活码已存在，请直接激活或换一个")
    box = SecretBox(secret)
    obj = ActivationCode(
        code_hash=code_hash(raw_code, secret),
        code_encrypted=box.encrypt(raw_code),
        code_hint="****-" + norm[-4:],
        label=label.strip()[:120] or ("管理员激活码" if is_admin else "通用激活码"),
        is_admin=bool(is_admin),
        expires_at=expires_at,
    )
    db.session.add(obj)
    db.session.commit()
    return obj, raw_code


def decrypt_code(obj: ActivationCode) -> str:
    return SecretBox(current_app.config["SECRET_KEY"]).decrypt(obj.code_encrypted)


def _device_name(user_agent: str) -> str:
    ua = user_agent or ""
    os_name = "未知系统"
    for key, label in [("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iPhone"), ("Mac OS", "macOS"), ("Linux", "Linux")]:
        if key in ua:
            os_name = label
            break
    browser = "浏览器"
    for key, label in [("Edg/", "Edge"), ("Chrome/", "Chrome"), ("Firefox/", "Firefox"), ("Safari/", "Safari")]:
        if key in ua:
            browser = label
            break
    return f"{os_name} · {browser}"


def activate_code(raw_input: str, ip: str, user_agent: str):
    ip_key = sha256_hex(ip or "unknown")
    if not activation_limiter.check_and_hit(ip_key):
        raise ValueError("尝试次数过多，请 5 分钟后再试")

    secret = current_app.config["SECRET_KEY"]
    norm = normalize_code(raw_input)
    if len(norm) < 6:
        raise ValueError("请输入有效的激活码")
    code_obj = ActivationCode.query.filter_by(code_hash=code_hash(raw_input, secret)).first()
    if not code_obj:
        raise ValueError("激活码不存在，请核对后重试")
    ok, msg = code_obj.is_valid()
    if ok is False:
        raise ValueError(msg)

    user = User.query.filter_by(activation_code_id=code_obj.id).first()
    try:
        if not user:
            display = f"化学用户-{norm[-4:]}"
            user = User(activation_code_id=code_obj.id, display_name=display)
            db.session.add(user)
            db.session.flush()
        user.last_active_at = datetime.now(timezone.utc)
        raw_token = secrets.token_urlsafe(32)
        device = ActivatedDevice(
            token_hash=sha256_hex(raw_token),
            user_id=user.id,
            activation_code_id=code_obj.id,
            device_name=_device_name(user_agent),
            user_agent=(user_agent or "")[:300],
            ip_hash=sha256_hex((ip or "") + secret[:16]),
        )
        db.session.add(device)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        user = User.query.filter_by(activation_code_id=code_obj.id).first()
        if not user:
            raise ValueError("激活失败，请重试")
        raw_token = secrets.token_urlsafe(32)
        device = ActivatedDevice(
            token_hash=sha256_hex(raw_token), user_id=user.id, activation_code_id=code_obj.id,
            device_name=_device_name(user_agent), user_agent=(user_agent or "")[:300],
        )
        db.session.add(device)
        db.session.commit()

    activation_limiter.reset(ip_key)
    login_user(user, remember=True, duration=current_app.config["REMEMBER_COOKIE_DURATION"])
    return user, raw_token, code_obj


def find_device_by_token(raw_token: str):
    if not raw_token:
        return None
    device = ActivatedDevice.query.filter_by(token_hash=sha256_hex(raw_token)).first()
    if not device or device.revoked_at is not None:
        return None
    code_obj = device.activation_code
    ok, _ = code_obj.is_valid() if code_obj else (False, "")
    if not ok:
        return None
    now = datetime.now(timezone.utc)
    last = device.last_used_at
    if last and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if not last or (now - last).total_seconds() > 300:
        device.last_used_at = now
        db.session.commit()
    return device


def logout_device(current_device=None):
    if current_device and current_device.revoked_at is None:
        current_device.revoked_at = datetime.now(timezone.utc)
        db.session.commit()
    logout_user()
