from datetime import datetime, timezone

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

from extensions import db
from models.paper import Paper
from models.source import ImportTask, UploadedFile
from models.user import ActivatedDevice, ExamRecord, Favorite, ViewHistory, WrongQuestion
from services.activation_service import logout_device
from services.activation_service import decrypt_code

bp = Blueprint("users", __name__)

VALID_TABS = {"profile", "favorites", "wrong", "papers", "records", "uploads", "history", "devices"}


@bp.route("/me")
def user_center():
    tab = request.args.get("tab", "profile")
    if tab not in VALID_TABS:
        tab = "profile"
    uid = current_user.id
    code = current_user.activation_code
    active_devices = ActivatedDevice.query.filter_by(user_id=uid, revoked_at=None).order_by(ActivatedDevice.last_used_at.desc()).all()
    counts = {
        "favorites": Favorite.query.filter_by(user_id=uid).count(),
        "wrong": WrongQuestion.query.filter_by(user_id=uid, mastered=False).count(),
        "papers": Paper.query.filter_by(user_id=uid).count(),
        "records": ExamRecord.query.filter_by(user_id=uid).count(),
        "uploads": UploadedFile.query.filter_by(uploader_id=uid).count(),
        "history": ViewHistory.query.filter_by(user_id=uid).count(),
        "devices": len(active_devices),
    }
    ctx = {"tab": tab, "code_obj": code, "counts": counts, "active_devices": active_devices}
    if tab == "favorites":
        page = max(1, request.args.get("page", 1, type=int))
        p = Favorite.query.filter_by(user_id=uid).order_by(Favorite.created_at.desc()).paginate(page=page, per_page=15, error_out=False)
        ctx["pagination"] = p
        ctx["favorites"] = p.items
    elif tab == "wrong":
        only_unmastered = request.args.get("unmastered") == "1"
        q = WrongQuestion.query.filter_by(user_id=uid)
        if only_unmastered:
            q = q.filter_by(mastered=False)
        page = max(1, request.args.get("page", 1, type=int))
        p = q.order_by(WrongQuestion.last_wrong_at.desc()).paginate(page=page, per_page=15, error_out=False)
        ctx["pagination"] = p
        ctx["wrongs"] = p.items
        ctx["only_unmastered"] = only_unmastered
    elif tab == "papers":
        page = max(1, request.args.get("page", 1, type=int))
        p = Paper.query.filter_by(user_id=uid).order_by(Paper.updated_at.desc()).paginate(page=page, per_page=12, error_out=False)
        ctx["pagination"] = p
        ctx["papers"] = p.items
    elif tab == "records":
        page = max(1, request.args.get("page", 1, type=int))
        p = ExamRecord.query.filter_by(user_id=uid).order_by(ExamRecord.created_at.desc()).paginate(page=page, per_page=15, error_out=False)
        ctx["pagination"] = p
        ctx["records"] = p.items
    elif tab == "uploads":
        page = max(1, request.args.get("page", 1, type=int))
        p = UploadedFile.query.filter_by(uploader_id=uid).order_by(UploadedFile.created_at.desc()).paginate(page=page, per_page=15, error_out=False)
        tasks = ImportTask.query.filter_by(user_id=uid).order_by(ImportTask.created_at.desc()).limit(20).all()
        ctx["pagination"] = p
        ctx["files"] = p.items
        ctx["my_tasks"] = tasks
    elif tab == "history":
        page = max(1, request.args.get("page", 1, type=int))
        p = ViewHistory.query.filter_by(user_id=uid).order_by(ViewHistory.viewed_at.desc()).paginate(page=page, per_page=20, error_out=False)
        ctx["pagination"] = p
        ctx["histories"] = p.items

    ctx["import_dir"] = "本地存储 uploads/" if not current_app_is_s3() else "S3 对象存储"
    return render_template("user_center.html", **ctx)


def current_app_is_s3():
    from services.storage_service import s3_enabled

    return s3_enabled()


@bp.route("/api/me/activation-code")
def my_activation_code():
    code = decrypt_code(current_user.activation_code)
    return jsonify({"ok": True, "code": code})


@bp.route("/me/profile", methods=["POST"])
def update_profile():
    name = (request.form.get("display_name") or "").strip()[:40]
    if not name:
        flash("昵称不能为空。", "warning")
    else:
        current_user.display_name = name
        db.session.commit()
        flash("个人昵称已更新（仅修改本激活码对应的用户昵称）。", "success")
    return redirect(url_for("users.user_center", tab="profile"))


@bp.route("/me/wrong/<int:wid>", methods=["POST"])
def wrong_action(wid):
    w = WrongQuestion.query.get_or_404(wid)
    if w.user_id != current_user.id:
        flash("无权操作该错题。", "danger")
        return redirect(url_for("users.user_center", tab="wrong"))
    action = request.form.get("action")
    if action == "mastered":
        w.mastered = True
        flash("已标记为“已掌握”。", "success")
    elif action == "unmaster":
        w.mastered = False
        flash("已重新移回待复习错题。", "info")
    elif action == "delete":
        db.session.delete(w)
        flash("已从错题本移除（不会删除原题）。", "info")
    db.session.commit()
    return redirect(request.referrer or url_for("users.user_center", tab="wrong"))


@bp.route("/me/history/clear", methods=["POST"])
def clear_history():
    ViewHistory.query.filter_by(user_id=current_user.id).delete()
    db.session.commit()
    flash("浏览历史已清空。", "info")
    return redirect(url_for("users.user_center", tab="history"))


@bp.route("/me/history/<int:hid>/delete", methods=["POST"])
def delete_history(hid):
    h = ViewHistory.query.get_or_404(hid)
    if h.user_id == current_user.id:
        db.session.delete(h)
        db.session.commit()
    return redirect(request.referrer or url_for("users.user_center", tab="history"))


@bp.route("/me/devices/<int:did>/revoke", methods=["POST"])
def revoke_device(did):
    dev = ActivatedDevice.query.get_or_404(did)
    if dev.user_id != current_user.id:
        flash("无权吊销其他用户的设备。", "danger")
        return redirect(url_for("users.user_center", tab="devices"))
    cookie_token = request.cookies.get(__import__("flask").current_app.config["DEVICE_COOKIE_NAME"])
    from services.activation_service import find_device_by_token

    cur_dev = find_device_by_token(cookie_token)
    is_self = cur_dev and cur_dev.id == dev.id
    logout_device(dev)
    flash("该设备的登录凭证已吊销，再次访问需重新输入激活码。" if not is_self else "本设备已退出并吊销凭证。", "info")
    if is_self:
        from flask import current_app

        resp = redirect(url_for("auth.activate"))
        resp.delete_cookie(current_app.config["DEVICE_COOKIE_NAME"], path="/")
        return resp
    return redirect(url_for("users.user_center", tab="devices"))
