from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user

from services.activation_service import activate_code, logout_device
from services.security import is_safe_next_url

bp = Blueprint("auth", __name__)


@bp.route("/activate", methods=["GET", "POST"])
def activate():
    next_url = request.args.get("next") or request.form.get("next") or url_for("index.home")
    if not is_safe_next_url(next_url):
        next_url = url_for("index.home")

    if current_user.is_authenticated and request.args.get("switch") != "1" and request.method == "GET":
        if current_user.is_admin and not request.args.get("next"):
            return redirect(url_for("admin.codes_manage"))
        return redirect(next_url)

    if request.method == "POST":
        code = request.form.get("code", "")
        try:
            user, raw_token, code_obj = activate_code(code, request.remote_addr or "", request.user_agent.string or "")
            # 清除可能残留的旧 session 中题目篮？保留篮内选题，切换账号仍能继续组卷
            flash(f"激活成功！本设备已绑定为「{user.display_name}」{'（管理员权限）' if user.is_admin else ''}。同一激活码在其他设备激活后对应同一用户。", "success")
            # 管理员码（含超级管理员码 ADMINSSQM007）激活后直接进入超级激活码管理界面
            target = url_for("admin.codes_manage") if code_obj.is_admin else next_url
            response = redirect(target)
            response.set_cookie(
                current_app.config["DEVICE_COOKIE_NAME"],
                raw_token,
                max_age=int(current_app.config["DEVICE_COOKIE_DAYS"]) * 86400,
                httponly=True,
                samesite="Lax",
                secure=bool(current_app.config.get("SESSION_COOKIE_SECURE")),
                path="/",
            )
            return response
        except ValueError as exc:
            flash(str(exc), "danger")

    return render_template("activate.html", next_url=next_url)


@bp.route("/logout", methods=["POST"])
def logout():
    current_dev = getattr(request, "_device", None)
    # 优先从 cookie 找到本设备记录，使“本设备退出”同时吊销设备令牌
    from services.activation_service import find_device_by_token

    token = request.cookies.get(current_app.config["DEVICE_COOKIE_NAME"])
    dev = find_device_by_token(token)
    logout_device(dev)
    resp = redirect(url_for("auth.activate"))
    resp.delete_cookie(current_app.config["DEVICE_COOKIE_NAME"], path="/")
    flash("已退出本设备。激活码仍可随时在本设备或其他设备再次使用。", "info")
    return resp
