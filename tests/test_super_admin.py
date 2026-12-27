from extensions import db
from models.user import ActivationCode
from services.activation_service import decrypt_code


def test_super_admin_code_direct_and_cloud_like_sync(app):
    # 1. ADMINSSQM007 已由启动初始化自动创建且为管理员码
    with app.app_context():
        codes = ActivationCode.query.filter_by(is_admin=True).all()
        plains = [decrypt_code(c) for c in codes]
        norm = [p.replace("-", "") for p in plains]
        assert "ADMINSSQM007" in norm
        health = app.test_client().get("/health").get_json()
        assert health["db_type"] == "sqlite"

    # 2. 用 ADMINSSQM007 激活（小写、无横线输入同样生效）后直达超级激活码管理页
    c1 = app.test_client()
    page = c1.get("/activate").get_data(as_text=True)
    import re
    csrf = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page).group(1)
    r = c1.post("/activate", data={"code": "adminssqm007", "csrf_token": csrf}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["Location"].endswith("/admin/codes")
    admin_page = c1.get("/admin/codes")
    assert admin_page.status_code == 200
    html = admin_page.get_data(as_text=True)
    assert "超级激活码管理台" in html and "随机生成" in html and "自定义设置" in html

    # 3. 自定义设置一个普通有效激活码，新设备客户端立刻可用并进入普通首页
    csrf2 = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', html).group(1)
    rc = c1.post("/admin/codes", data={
        "csrf_token": csrf2, "mode": "custom", "custom_code": "VIP-SYNC-8888", "label": "指定同步测试码", "is_admin": "0",
    }, follow_redirects=True)
    assert rc.status_code == 200 and "VIP" in rc.get_data(as_text=True)

    c2 = app.test_client()
    pg2 = c2.get("/activate").get_data(as_text=True)
    csrf_b = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', pg2).group(1)
    rb = c2.post("/activate", data={"code": "vipsync8888", "csrf_token": csrf_b}, follow_redirects=False)
    assert rb.status_code == 302 and rb.headers["Location"] != "/admin/codes"
    assert c2.get("/").status_code == 200
    # 普通码不能进超级管理台
    assert c2.get("/admin/codes").status_code in (302, 403)

    # 4. 随机批量生成 3 个激活码
    r_rand = c1.post("/admin/codes", data={"csrf_token": csrf2, "mode": "random", "count": "3", "label": "批量随机测试"}, follow_redirects=True)
    assert r_rand.status_code == 200 and "批量随机测试" in r_rand.get_data(as_text=True)
