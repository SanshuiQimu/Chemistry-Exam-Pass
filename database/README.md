# 数据库目录说明

本项目的 SQLAlchemy ORM 模型位于 `models/` 目录，不使用分散的裸 SQL 建库文件。

- 本地 SQLite 默认位置：`instance/chemistry.db`（已被 `.gitignore` 忽略，不上传 GitHub）。
- 生产 PostgreSQL：通过环境变量 `DATABASE_URL` 自动连接（自动兼容 `postgres://` 前缀）。
- 表结构变更与迁移：Flask-Migrate（Alembic），版本脚本位于 `migrations/versions/`。
- 手动初始化/升级：
  - Windows：`scripts\init_db.py`（用项目 `.venv` 解释器执行）
  - 或执行 `flask --app app db upgrade` 后 `flask --app app init-db`
- 备份：
  - SQLite：执行 `python scripts/backup_db.py`，备份文件生成于 `instance/backups/`（使用 SQLite 在线 Backup API，运行中也可安全快照）。
  - PostgreSQL：执行 `python scripts/backup_db.py` 调用 `pg_dump`（需在 PATH 安装 PostgreSQL Client），或在 Render / Neon / Supabase 控制台使用数据库快照与 PITR 备份功能。
- 升级规则：应用启动不会 `DROP` 任何表，也不会清空数据库；`seed_version` 与 `bootstrap_activation_created` 标记保证示例题和初始激活码只初始化一次。
