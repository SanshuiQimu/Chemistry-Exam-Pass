"""命令行创建激活码：python scripts/create_code.py [--admin] [--label 高三备课组] [--code 自定义码]"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from services.activation_service import create_activation_code  # noqa: E402


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--admin", action="store_true")
    p.add_argument("--label", default="脚本创建")
    p.add_argument("--code", default="")
    args = p.parse_args()
    app = create_app({"AUTO_MIGRATE": False, "AUTO_SEED": False})
    with app.app_context():
        _, plain = create_activation_code(args.code, label=args.label, is_admin=args.admin)
        print(f"创建成功：{plain}（管理员={args.admin}，重复使用对应同一用户）")


if __name__ == "__main__":
    main()
