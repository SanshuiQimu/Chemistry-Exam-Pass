"""Vercel Serverless Python WSGI 入口。

Vercel 原生托管 Flask WSGI 应用（不使用 Gunicorn；Gunicorn 用于 Render 等常驻容器平台）。
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("FLASK_ENV", "production")
# Vercel 无持久文件系统；上传目录与 SQLite（若未配 DATABASE_URL）自动落到 /tmp（见 config.py）

from app import app  # noqa: E402,F401
