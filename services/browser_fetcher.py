"""可选本地 Playwright 浏览器抓取（不使用 Node.js 服务，不在 Vercel 启用）。

设计原则：
- 使用用户本人电脑上正常安装的 Chromium/Edge 持久化配置目录；
- 遇到登录页时让用户在可见浏览器窗口自行登录，绝不破解验证码、账号限制或每日额度；
- 页面加载完成后直接读取 DOM HTML，交由 zujuan/generic 适配器解析。
"""
import time
from flask import current_app


class BrowserFetcher:
    def __init__(self):
        self._pw = None
        self._context = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        if not current_app.config.get("ALLOW_BROWSER_FETCH"):
            raise RuntimeError("未启用本地浏览器采集：请在 .env 设置 ALLOW_BROWSER_FETCH=true，并安装 requirements-browser.txt。")
        if current_app.config.get("IS_SERVERLESS"):
            raise RuntimeError("Vercel Serverless 环境不支持本地持久浏览器，请使用 HTTP 公开页或本地 HTML 文件导入。")
        self._pw = sync_playwright().start()
        self._context = self._pw.chromium.launch_persistent_context(
            user_data_dir=current_app.config["BROWSER_PROFILE_DIR"],
            headless=bool(current_app.config.get("BROWSER_HEADLESS")),
            viewport={"width": 1440, "height": 960},
            args=[],  # 不做反检测伪装
        )
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if self._context:
                self._context.close()
        finally:
            if self._pw:
                self._pw.stop()

    def fetch_html(self, url: str, wait_seconds: float = 3.0, auto_scroll: bool = True) -> str:
        page = self._context.pages[0] if self._context.pages else self._context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(int(wait_seconds * 1000))

        # 若未登录，在可见窗口等待本人手动扫码/登录（最多 150 秒），不代填账号、不绕验证码
        for _ in range(30):
            login_btn = page.query_selector("a.login-btn")
            body_text = page.inner_text("body")[:2000] if page.query_selector("body") else ""
            needs_login = bool(login_btn) or ("安全验证" in body_text and page.query_selector(".tk-quest-item") is None)
            if not needs_login:
                break
            if current_app.config.get("BROWSER_HEADLESS"):
                raise RuntimeError("页面要求登录或浏览器安全验证；当前为无头模式。请改本地 HTML 导入，或设置 BROWSER_HEADLESS=false 在弹出窗口手动登录。")
            page.wait_for_timeout(5000)

        if auto_scroll:
            last_height = 0
            stable_rounds = 0
            for _ in range(8):
                height = page.evaluate("document.documentElement.scrollHeight")
                page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
                page.wait_for_timeout(600)
                if height == last_height:
                    stable_rounds += 1
                    if stable_rounds >= 2:
                        break
                else:
                    stable_rounds = 0
                last_height = height
            page.evaluate("window.scrollTo(0, 0)")

        return page.content()
