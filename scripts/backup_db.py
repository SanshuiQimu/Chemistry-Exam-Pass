"""SQLite / PostgreSQL 数据库备份脚本。

SQLite：使用在线备份 API 生成一致性快照到 instance/backups/。
PostgreSQL：调用本机 pg_dump（需在 PATH 中）输出 custom 格式备份，并给出恢复命令。
"""
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def backup_database(db_uri: str, backup_dir: Path) -> str:
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    if db_uri.startswith("sqlite:///"):
        db_path = Path(db_uri.replace("sqlite:///", "", 1))
        dest = backup_dir / f"chemistry_backup_{stamp}.db"
        src_conn = sqlite3.connect(str(db_path))
        dst_conn = sqlite3.connect(str(dest))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()
        return str(dest)

    if db_uri.startswith(("postgresql", "postgres")):
        if not shutil.which("pg_dump"):
            raise RuntimeError("未在 PATH 找到 pg_dump。请安装 PostgreSQL 客户端工具，或在云数据库控制台使用一键备份/导出功能。")
        clean_uri = db_uri.replace("postgresql+psycopg2://", "postgresql://", 1)
        dest = backup_dir / f"chemistry_pg_{stamp}.dump"
        cmd = ["pg_dump", "--format=custom", "--no-owner", "--file", str(dest), clean_uri]
        subprocess.run(cmd, check=True)
        return str(dest)
    raise ValueError(f"不支持的数据库 URL：{db_uri}")


if __name__ == "__main__":
    from app import create_app

    app = create_app({"AUTO_MIGRATE": False, "AUTO_SEED": False})
    with app.app_context():
        out = backup_database(app.config["SQLALCHEMY_DATABASE_URI"], Path(app.instance_path) / "backups")
        print(f"备份完成：{out}")
