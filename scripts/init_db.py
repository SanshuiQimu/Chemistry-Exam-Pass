"""数据库初始化/升级脚本：执行 Flask-Migrate 迁移（不删表、不清空数据）并填充知识点与示例数据（幂等）。

用法：python scripts/init_db.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from services.bootstrap import run_migrations, seed_all  # noqa: E402

app = create_app({"AUTO_MIGRATE": False, "AUTO_SEED": False})
with app.app_context():
    run_migrations(app)
    seed_all(app)

print(f"数据库初始化/升级完成：{app.config['SQLALCHEMY_DATABASE_URI'].split('://')[0]}")
print(f"本地初始激活码提示文件（若首次生成）：{Path(app.instance_path) / 'initial_activation_code.txt'}")
