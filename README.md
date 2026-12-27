# 化学智能题库

> 当前官方代码仓库：<https://github.com/SanshuiQimu/Chemistry-Exam-Pass>（源码位于仓库根目录，导入 Vercel / Render 时 Root Directory 保持默认 `./` 即可）。

一个独立设计、独立数据库结构与业务逻辑的**高中化学试题搜索、详细解析、智能/手动组卷、在线答题、文件导入审核与题库管理平台**。

- 产品定位参考「学科网」「组卷网」的教研使用场景，但**不复制其代码、页面源码、数据库或未授权题库数据**。
- 严格采用 **Python Flask 单体架构（服务端渲染）**：前端与后端运行在同一个 Flask 项目中。
- **不使用** React、Vue、Node.js、独立前端项目或前后端分离部署。
- 适配 **Windows 10 / 11** 本地一键运行，以及 **GitHub + Vercel**、**GitHub + Render** 公网部署。

---

## 目录

1. [功能总览](#一功能总览)
2. [技术栈与项目结构](#二技术栈与项目结构)
3. [Windows 本地一键运行](#三windows-10--11-本地一键运行)
4. [激活码使用机制（重要）](#四激活码使用机制替代账号密码登录)
5. [GitHub 上传完整教程](#五github-上传完整教程)
6. [Vercel 部署完整教程](#六vercel-部署完整教程)
7. [Render 部署完整教程](#七render-部署完整教程)
8. [数据库初始化、迁移与备份](#八数据库初始化迁移与备份)
9. [环境变量说明](#九环境变量说明)
10. [数据导入、网页解析与附件爬虫核查说明](#十数据导入网页解析与附件爬虫核查说明)
11. [AI 化学解析模块](#十一ai-化学解析模块)
12. [数据库表结构说明](#十二数据库表结构说明)
13. [运行自动化测试](#十三运行自动化测试)
14. [常见问题排查](#十四常见问题排查)

---

## 一、功能总览

| 模块 | 说明 |
| --- | --- |
| 激活码门禁 | 无用户名密码登录；首次进入必须输入激活码；激活后本设备 180 天免重复输入；同一激活码重复使用始终对应同一个用户（User） |
| 首页 | 全局搜索、高考真题专区、各省市模拟专区、月考/期中/期末专区、专题训练、最新上传、热门排行、推荐试卷、高频知识点、数据库实时统计 |
| 试题中心 | 年级（高一/高二/高三）、8 种题型、4 档难度、16 个一级 + 64 个二级知识点、年份、地区、试题来源多条件组合筛选；关键词搜索、分页、相关度/热度/最新排序 |
| 试题编号 | 自动按 `QWC` + 6 位 36 进制字符（`0-9A-Z`）递增生成，例如 `QWC000001`，按导入先后顺序编排，唯一不重复 |
| 题目详情 | 题干、选项、方程式、上下标/电荷（MathJax 3 渲染）、图片、表格、分值；「查看参考答案」「查看详细解析」「收藏本题」三个按钮独立展开/收起；同类题推荐与上一题/下一题 |
| 答案与解析分表 | `answers`（参考答案）与 `analyses`（详细解析）独立数据表存储；缺答案标记 `missing_answer`，缺解析标记 `missing_analysis`；AI 解析标记 `is_ai_generated`，绝不自动覆盖原参考答案 |
| 知识点库 | 完整 16 个一级模块 + 64 个二级知识点；含知识点介绍、核心概念、重点公式、相关方程式、常见考点、易错点、关联试题与题目数量统计 |
| 手动组卷 | 组卷篮逐题添加/移除、上下移动排序、按题型排序、修改分值、查看总分、预览、保存试卷 |
| 智能组卷 | 按年级、考试类型、总分、各题型数量、难度比例（基础/中等/较难/压轴）、知识点范围、年份与来源抽题；不重复、兼顾知识点分散度、题目不足明确提示；支持换题、重抽、保存历史组卷 |
| 在线答题与错题 | 试卷在线作答、自动判分与主观题自评、生成考试记录；错题本自动收录、标记掌握、移除；收藏夹与浏览历史 |
| 试卷导出与打印 | 三种版本：**学生版**（仅题目+答题区）、**教师版**（每题后附答案解析）、**答案版**（试卷后附答案与解析）；导出 **A4 PDF**（ReportLab，内置中文字体）与 **Word DOCX**（python-docx）；支持浏览器打印 |
| 题库导入中心 | 支持 **HTML、PDF、Word（.docx）、图片（OCR 可选）、粘贴文本/OCR 结果、JSON、Excel 批量导入**（提供 Excel 模板下载）；导入文件登记到 `uploaded_files` |
| 采集任务管理 | 新建、开始、暂停、恢复、取消、失败重试、单条重试、进度与成功/失败/重复数统计、错误日志查看；请求频率限制；重复内容自动检测（哈希指纹 + 相似题干） |
| 数据审核 | 所有导入题目默认进入**待审核区**（`audit_status=pending`），审核通过才公开进入试题中心；审核页核对完整性/答案/解析/图片/公式/知识点与查重，写入 `audit_records` |
| 数据源管理 | 名称、网址、来源类型、授权情况、允许访问方式（HTTP 直接读取 / 本地另存 HTML 导入 / 本地授权浏览器）、适配器、自定义 CSS 选择器 JSON 覆盖、最近采集时间 |
| AI 解析模块 | 预留 OpenAI 兼容 API（从环境变量读取 `AI_API_KEY`）；支持分析解析、识别知识点、判断难度、一致性检查、生成相似练习；结果先存草稿记录并进入审核，通过后才应用；未配置 Key 不影响任何其他功能 |
| 个人中心 | 个人资料、修改备注名、激活码查看与复制（脱敏/完整查看）、已激活设备列表与远程吊销、收藏、错题本、我的组卷、答题记录、上传记录、浏览历史 |
| 后台管理 | 仪表盘、全部试题管理（含新增/编辑/预览/删除）、待审核审核台、数据源管理、激活码生成与停用/管理员权限开关、AI 草稿审核、知识点维护 |

---

## 二、技术栈与项目结构

### 技术栈

- **后端**：Python 3.11+、Flask 3、Flask-SQLAlchemy 3、Flask-Login、Flask-WTF（CSRF 防护）、Flask-Migrate（Alembic）
- **前端**：HTML5、CSS3、JavaScript（原生 JS）、Bootstrap 5.3、Jinja2、MathJax 3（CDN）
- **数据库**：本地默认 SQLite（`instance/chemistry.db`）；云端 PostgreSQL（通过 `DATABASE_URL` 自动切换，兼容 `postgres://` 前缀）
- **文件与导出**：python-docx、PyMuPDF、BeautifulSoup4、openpyxl、ReportLab、Pillow、bleach（HTML 安全过滤）；PaddleOCR 与 Playwright 均为可选额外组件
- **存储**：本地 `uploads/` 目录 或 S3 兼容对象存储（通过 `boto3`，支持阿里云 OSS / 腾讯云 COS / Cloudflare R2 / AWS S3）
- **部署**：GitHub、Vercel（原生托管 Python WSGI）、Render（Gunicorn + PostgreSQL）

### 目录结构

```text
chemistry_platform/
├── app.py                  # Flask 应用工厂、激活码设备门禁、/health、CLI 命令、错误处理
├── config.py               # 配置类、DATABASE_URL 归一化、运行期密钥生成
├── extensions.py           # db / login_manager / csrf / migrate 扩展单例
├── requirements.txt        # 核心依赖
├── requirements-dev.txt    # 测试依赖（pytest）
├── requirements-ocr.txt    # 可选：PaddleOCR 图片文字识别
├── requirements-browser.txt# 可选：Playwright 本地授权浏览器读取
├── install.bat             # Windows 一键安装依赖并初始化数据库
├── start.bat               # Windows 一键启动网站并打开浏览器
├── Procfile                # Render 进程定义（gunicorn）
├── render.yaml             # Render Blueprint 一键编排（Web + PostgreSQL）
├── vercel.json             # Vercel 路由与函数配置
├── public/static/          # Vercel CDN 静态资源镜像（与 static/ 同步，云端 CDN 直接加速 CSS/JS）
├── .env.example            # 环境变量模板（不含真实密钥）
├── .gitignore              # 忽略 .env、instance/、.venv/、数据库与运行产物
├── models/                 # SQLAlchemy 数据模型（用户/激活码/题目/试卷/知识点/来源系统）
├── routes/                 # 蓝图路由（index, auth, questions, knowledge, papers, users, importer, admin）
├── services/               # 业务服务层
│   ├── activation_service.py
│   ├── question_service.py
│   ├── paper_service.py
│   ├── import_service.py
│   ├── document_parser.py
│   ├── export_service.py
│   ├── ai_analysis.py
│   ├── ocr_service.py
│   ├── storage_service.py
│   ├── browser_fetcher.py
│   └── adapters/           # 独立网页解析适配器（base / generic / zujuan / zxxk）
├── templates/              # Jinja2 模板（含 admin/、importer/ 子目录）
├── static/                 # CSS、JS、SVG Logo
├── fonts/                  # Noto Sans SC 中文字体（Regular/Bold + OFL 许可证）
├── migrations/             # Flask-Migrate / Alembic 初始迁移脚本
├── scripts/                # init_db.py / create_code.py / backup_db.py
├── database/               # 数据库说明文档
├── sample_data/            # 原创示例 JSON、自建模拟 DOM HTML、Excel 导入说明素材
├── tests/                  # pytest 自动化测试
└── uploads/                # 本地文件上传目录（仅 .gitkeep 入库）
```

> **内置示例数据说明**：首次启动仅在没有初始化过数据时写入 **16 个一级 + 64 个二级知识点** 和 **39 道注明「示例·非真题」的自主原创化学题**（含答案与详细解析）。所有高考真题、模拟、月考期中期末专区均按数据库 `source_type` 真实统计，初始为 0 时如实显示 0，绝不拿假数据冒充高考真题。

---

## 三、Windows 10 / 11 本地一键运行

### 1. 安装 Python

前往 <https://www.python.org/downloads/> 下载 **Python 3.12**（或 3.11），安装时务必勾选 **Add python.exe to PATH**。

### 2. 一键安装

解压项目后进入 `chemistry_platform` 文件夹，**双击 `install.bat`**。脚本会自动：

1. 优先探测 `py -3.12` / `py -3.11` / `python`；
2. 创建 `.venv` 虚拟环境并安装 `requirements.txt`；
3. 首次复制 `.env.example` → `.env`（本地默认配置即可直接运行）；
4. 执行 `python scripts/init_db.py` 自动建表与写入知识点、原创示例题和初始管理员激活码。

### 3. 一键启动

**双击 `start.bat`**，稍等 3 秒会自动打开浏览器访问：

```text
http://127.0.0.1:5000
```

- 若未自动打开浏览器，手动输入上述地址即可。
- 停止网站：在启动的黑色命令行窗口按 `Ctrl + C`。

### 4. 手动命令行启动（等价方式）

```powershell
cd chemistry_platform
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts\init_db.py
.\.venv\Scripts\python.exe app.py
```

> 初始激活码保存在 `instance/initial_activation_code.txt`（首次启动时生成，同时打印在启动日志中）。如果 `install.bat` 已经初始化过数据库，直接打开该文件即可查看。

### 5. 可选：启用图片 OCR

未安装 PaddleOCR 时，图片导入会明确提示未启用 OCR（或走已配置的 AI 视觉模型识别，视配置而定），其他导入方式完全不受影响。需要本地 OCR 时在项目目录运行：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-ocr.txt
# 然后在 .env 中设置 ENABLE_PADDLE_OCR=true
```

---

## 四、激活码使用机制（替代账号密码登录）

本系统**没有传统的注册/账号密码登录，也没有「修改密码」功能**（个人中心对应位置为激活码查看、复制与备份说明）。

### 核心规则

1. **进门先输激活码**：任何页面都会经过 `device_access_gate` 检查；未激活访问网页自动跳转 `/activate`，未激活调用 AJAX 接口返回 `401 JSON`。只有 `/activate`、`/health`、`/static/...` 无需激活可访问。
2. **本设备持久有效**：激活成功后，服务器向浏览器写入名为 `chem_device_token` 的 **HttpOnly Cookie（有效期 180 天）**，数据库仅保存令牌的 **SHA-256 哈希**（不存明文令牌）。之后在这台电脑的这个浏览器打开网站无需再输码。
3. **激活码可重复使用，且始终对应同一个用户**：
   - `User.activation_code_id` 设置了 `UNIQUE` 约束——**一个激活码在数据库中只会关联一个 `User` 行**。
   - 第一次在某台电脑输入激活码 `HX-XXXX-XXXX-XXXX` 时，若该码尚未绑定用户则自动创建 `User` 并绑定；之后这台电脑再用同一个码，或者**另一台电脑、另一台手机浏览器**再次输入这同一个码，都会直接复用**同一个 `User`**。
   - 因此，用同一个激活码激活的多台设备之间**完全共享所有个人数据**：个人资料、收藏夹、错题本、组卷记录、试卷、答题记录、上传记录和浏览历史实时一致。
   - **不同激活码之间相互隔离**，各自对应各自独立的 `User`。
4. **大小写与横线容错**：数据库保存的是规范化后的码（去横线/非字母数字分隔符、转大写）的 **HMAC-SHA256** 哈希（密钥为 `SECRET_KEY`），输入小写或不带横线形式同样能识别。激活码本体以 Fernet 加密存储（密钥派生自 `SECRET_KEY`），以便本人在个人中心查看备份。**⚠️ 生产环境一旦正式使用，请务必将 `SECRET_KEY` 固定，切勿中途更换**：更换 `SECRET_KEY` 后，数据库里已存的激活码 HMAC 哈希会与新密钥算出的哈希不一致，导致所有已发出的激活码无法再通过校验（只能重新生成新码绑定新用户，或恢复原 `SECRET_KEY`）。
5. **退出与设备管理**：点击顶部「退出本设备」会吊销当前这台设备的 Cookie 令牌（不影响其他已激活设备）。个人中心「设备管理」可远程吊销其他设备。若某台设备 Cookie 失效而会话仍在，门禁会自动 `logout` 强制回到激活页。
6. **管理员权限**：完全由激活码的 `is_admin` 属性决定，**没有任何硬编码管理员密码**。普通码无法访问 `/admin/`（会被拦截并跳转首页）。管理员可在后台「激活码管理」生成新码、启用/停用码、切换管理员权限；**停用某个激活码后，使用该码的所有设备在下一次请求时立即失效**。
7. **初始管理员激活码从哪来（三种方式任选）**：
   - **本地默认**：首次初始化自动生成随机 `HX-XXXX-XXXX-XXXX` 管理员码，写入 `instance/initial_activation_code.txt` 并在控制台日志打印。
   - **环境变量指定**：在 `.env` 或云平台环境变量中提前设置 `INITIAL_ACTIVATION_CODE=你自定义的码`，首次建库初始化时创建的就是这个码（部署到 Vercel/Render 时强烈建议这样做，因为云平台首次打开网页前你可能不方便查文件系统）。
   - **命令行随时新建**（在项目目录执行）：

     ```bash
     python scripts/create_code.py --admin --label "我的管理员码"
     # 或指定自定义码：
     python scripts/create_code.py --admin --code "MY-CUSTOM-2026"
     # 普通用户码：
     python scripts/create_code.py --label "高二备课组"
     ```

     也可使用 Flask CLI：`flask --app app make-code --admin`。
   - 初始管理员码成功使用后，也可以登录个人中心直接**查看/复制完整激活码**发给自己的另一台电脑或手机激活。

---

### 超级激活码管理台（`/admin/codes`）

- 默认超级管理员激活码：`ADMINSSQM007`（输入不区分大小写、横线可省略，系统自动按 4 位分组存储；可用环境变量 `SUPER_ADMIN_CODE` 覆盖或在配置中留空关闭自动确保）。首次启动会在 `activation_codes` 表中幂等创建该码，已存在则不重复创建、不覆盖启停状态。
- 使用任意管理员码激活成功后，直接进入 `/admin/codes`「超级激活码管理台」（已激活管理员直接访问 `/activate` 也会直达该页）；普通用户激活码进入题库首页。
- 管理台支持：一键随机批量生成（1–50 个）、自定义指定码（如 `VIP2026`）、设置管理员权限、到期时间、备注标签、一键复制、启用/停用（停用后已激活设备立即失效）、导出 CSV。
- 云端自动同步原理：所有激活码的生成、校验、停用均直接实时读写数据库 `activation_codes` 表，无进程内存缓存。当 Vercel 环境变量 `DATABASE_URL` 配置为共享 PostgreSQL（如 Neon/Supabase）时，任意实例生成的激活码对其他所有实例与设备立即生效；若未配置 `DATABASE_URL` 而使用 `/tmp` SQLite，实例回收后数据会丢失且实例之间不互通。访问 `/health` 可查看 `db_type`（`postgresql` 或 `sqlite`）确认当前云端实际数据库类型。

## 五、GitHub 上传完整教程

### 1. 上传前安全检查（非常重要）

本项目 `.gitignore` 已经默认拦截以下内容，**请勿强行 `git add -f` 绕过**：

- `.env`、`.env.*`（除 `.env.example` 模板外）；
- `instance/`（含本机 SQLite 数据库 `chemistry.db`、密钥 `secret_key`、初始激活码文件 `initial_activation_code.txt`、日志 `logs/`、浏览器配置）；
- `.venv/`、`__pycache__/`、`.pytest_cache/`；
- 运行期 `uploads/` 目录里的上传文件（只保留空的 `.gitkeep`）；
- 所有 `*.db`、`*.log`、浏览器本地缓存。

**绝对不要上传**：数据库密码、AI API Key、管理员真实激活码（如不想公开的话）、`SECRET_KEY`、用户隐私数据、未经授权抓取的第三方题库文件。

字体文件 `fonts/NotoSansSC-Regular.ttf`、`fonts/NotoSansSC-Bold.ttf`（SIL Open Font License）**会被正常提交**——这是 Vercel/Render 云端导出中文 PDF 正常显示汉字的保障，请勿删除。

### 2. 在 GitHub 创建空仓库

1. 登录 <https://github.com> → 右上角 **+** → **New repository**。
2. Repository name 例如填 `chemistry-question-bank`，设为 Public 或 Private（Private 也可免费部署到 Vercel/Render）。
3. **不要勾选**「Add a README file」（避免首次推送冲突），点击 **Create repository**。

### 3. 本地初始化并推送

在项目文件夹 `chemistry_platform` 中打开 PowerShell 执行：

```bash
git init
git add .
git status
```

> **检查 `git status` 输出**：确认没有 `.env`、`instance/`、`.venv/` 或 `*.db` 文件出现在待提交列表里。若发现误加，执行 `git rm --cached 文件名` 移除。

```bash
git commit -m "Initial commit: 化学智能题库 Flask platform"
git branch -M main
git remote add origin https://github.com/你的用户名/chemistry-question-bank.git
git push -u origin main
```

若未安装 Git，先去 <https://git-scm.com/download/win> 安装 Git for Windows（安装后重开 PowerShell）。

### 4. 日常更新自动部署

后续修改代码后只需：

```bash
git add .
git commit -m "描述你的修改"
git push
```

只要 Vercel 或 Render 已连接该 GitHub 仓库的 `main` 分支，**每次 `git push` 后都会自动重新构建并部署**。

---

## 六、Vercel 部署完整教程

> **关于 Gunicorn 的说明**：用户原需求中提及 Gunicorn。在 Vercel 平台上，Python 应用是由 Vercel 官方 Flask 运行时直接检测根目录 `app.py` 中的顶层 `app` 对象并托管为单个 Serverless WSGI 函数（自动将原始 URL 路径映射给 Flask 全部路由，**不要手动添加 `/(.*) → /api` 重写**，否则会破坏 `PATH_INFO` 导致重定向死循环）。因此 **Vercel 部署不需要、也不走 Gunicorn 命令**；Gunicorn 已在 `requirements.txt`（非 Windows 平台自动安装）和 `Procfile` / `render.yaml` 中为 **Render** 等常驻容器平台配置好。

### 1. 准备云端 PostgreSQL 数据库（必需）

Vercel 是 Serverless 架构，**不能把 SQLite 或本地 `uploads/` 目录当作持久存储**（容器临时 `/tmp` 文件随实例回收而丢失）。生产环境必须使用外部 PostgreSQL：

任选一家支持免费额度的 PostgreSQL 服务商：

- **Neon**（<https://neon.tech>，Vercel 生态集成最顺畅，免费额度充足）
- **Supabase**（<https://supabase.com>）
- **Vercel Postgres / Storage**（Vercel 控制台 Storage 标签创建 Postgres）
- **Render PostgreSQL**

创建后在数据库后台复制连接字符串（形如 `postgresql://user:password@ep-xxx.neon.tech/neondb?sslmode=require`）。代码中的 `normalize_database_url` 会自动把 `postgres://` 或 `postgresql://` 转换为 SQLAlchemy 需要的 `postgresql+psycopg2://`，无需手工改。

### 2. 在 Vercel 导入 GitHub 仓库

1. 登录 <https://vercel.com>，使用 **Continue with GitHub** 授权登录。
2. 点击 **Add New... → Project**，找到刚上传的 `chemistry-question-bank` 仓库，点击 **Import**。
3. **Root Directory（根目录）**：
   - 如果你把仓库根目录直接作为 Flask 项目根目录（推荐：上传时进入 `chemistry_platform` 文件夹里 `git init` 再 push，使 `app.py`、`requirements.txt` 位于仓库根目录），**保持默认 `./` 即可**。
   - 如果你上传的是包含外层 `chemistry_platform/` 文件夹的父目录，点 Root Directory 旁的 **Edit**，选择 `chemistry_platform` 子文件夹（保证 `requirements.txt` 在该根目录下被识别，Vercel 会自动执行 `pip install -r requirements.txt`）。
4. **Framework Preset**：选 **Other**（或 **Flask**，Vercel 检测到 `requirements.txt` 含 flask 且根目录 `app.py` 导出顶层 `app` 后会自动走原生 Flask 托管；`vercel.json` 仅设置 `app.py` 的 `maxDuration: 60`，无任何手动 `rewrites`；静态文件已镜像到 `public/static/` 由 Vercel CDN 直接分发 `/static/...`）。
5. **Build / Output Settings**：保持默认（无需前端构建命令，因为没有 Node.js 构建步骤）。

### 3. 配置环境变量（在 Environment Variables 面板添加）

| Key | Value（示例/说明） |
| --- | --- |
| `SECRET_KEY` | 强随机字符串（本地运行 `python -c "import secrets; print(secrets.token_hex(32))"` 生成，生产必须固定不变） |
| `DATABASE_URL` | 第 1 步复制的 PostgreSQL 连接字符串（勾选 Production、Preview、Development 或至少 Production） |
| `FLASK_ENV` | `production` |
| `INITIAL_ACTIVATION_CODE` | **强烈建议填写**你自定义的初始管理员激活码，例如 `HX-8888-MYAD-MIN1`。这样第一次部署后你不用查数据库就能直接激活管理员账号（此变量仅在空库首次初始化时生效一次） |
| `SESSION_COOKIE_SECURE` | `true`（Vercel 默认提供 HTTPS） |
| `AI_API_KEY` | 可选，不配也能正常使用其他全部功能 |
| `AI_BASE_URL` | 可选，默认 `https://api.openai.com/v1`，兼容 DeepSeek/通义等 OpenAI 格式接口 |
| `AI_MODEL` | 可选，默认 `gpt-4o-mini` |
| `STORAGE_ENDPOINT` / `STORAGE_ACCESS_KEY` / `STORAGE_SECRET_KEY` / `STORAGE_BUCKET` | 可选但**生产强烈建议配置**：S3 兼容对象存储。不配置时上传的图片/文件保存在 Serverless 临时目录，实例回收后会丢失；数据库数据不受影响（已在 PostgreSQL 中） |

> **关于 S3 私有读写**：只要填了 `STORAGE_ENDPOINT`（如 `https://s3.oss-cn-hangzhou.aliyuncs.com` 或 R2 端点）、Bucket 与 Access/Secret Key，上传文件即写入对象存储。若 `STORAGE_PUBLIC_URL` 留空，图片会自动通过本站 `/media/<key>` 接口从私有桶安全读取（读取接口同样受激活码门禁保护），无需把存储桶设为全网公开。

### 4. 执行部署与数据库初始化

1. 点击 **Deploy**，等待约 1～3 分钟构建完成。
2. 本项目默认 `AUTO_MIGRATE=true`、`AUTO_SEED=true`：
   - **全新空库第一次被请求时**，`before_request` / 启动引导会自动执行 Alembic `upgrade` 建表与一次性初始化（幂等，后续请求不会重复建表或重复导入示例题，更不会清空数据库）。
   - 如果你希望先显式初始化或升级数据库，也可以在本地把 `.env` 的 `DATABASE_URL` 临时填成云端 PostgreSQL 连接串，运行：

     ```bash
     python scripts/init_db.py
     # 或
     flask --app app db upgrade
     flask --app app init-db
     ```
3. 部署完成后访问 Vercel 分配的公网地址（如 `https://chemistry-question-bank-xxx.vercel.app`）：
   - 健康检查：打开 `https://你的域名/health`，应返回 JSON `"status": "ok", "database": "connected"`。
   - 输入第 3 步设定的 `INITIAL_ACTIVATION_CODE` 激活管理员账号。

### 5. 绑定自定义公网域名

1. 在 Vercel 项目页面点 **Settings → Domains**。
2. 输入你自己的域名（如 `chem.example.com`）点 **Add**。
3. 按页面提示到你的域名 DNS 服务商（阿里云/腾讯云/Cloudflare 等）添加解析记录：
   - 子域名：添加 `CNAME` 指向 `cname.vercel-dns.com`；
   - 根域名：添加 `A` 记录指向 `76.76.21.21`（以 Vercel 页面实时提示为准）。
4. DNS 生效后 Vercel 自动签发免费 HTTPS 证书。

### 6. Vercel Serverless 特性须知（诚实说明）

- **导入任务推进**：在本地（非 Serverless），导入任务用守护线程连续跑完；在 Vercel 上（自动检测环境变量 `VERCEL` 进入 Serverless 模式），为避免请求结束后后台线程被冻结，创建/点击「开始」时会先同步处理一小批（默认 3 条），任务详情页前端 JS 检测到 `need_step` 或 `data-autorun="1"` 会自动循环调用 `/importer/tasks/<id>/action` 的 `step` 接口逐条推进，直到全部完成。期间保持任务详情页打开即可。
- **函数超时**：`vercel.json` 已将 `app.py` 的 `maxDuration` 设为 60 秒（Pro 套餐支持；Hobby 套餐若平台限制为 10～60 秒，单步 `step` 每次只处理 1 条，仍能在限制内稳定完成）。
- **静态文件修改同步**：在本地修改了 `static/css/style.css`、`static/js/app.js` 或图标后，请同步复制一份到 `public/static/` 对应路径再提交推送，以保证 Vercel CDN 上是最新静态资源。
- **PaddleOCR**：PaddleOCR 依赖较大，不建议装在 Vercel Serverless 函数包中（容易超出 250MB 无压缩包体限制）。图片识别在 Vercel 上推荐配置 `AI_API_KEY` 使用多模态接口，或在本地电脑识别后以文本/JSON 导入。

---

## 七、Render 部署完整教程

Render 是常驻容器平台，使用 Gunicorn 运行，适合运行持续后台导入线程、需要持久磁盘保存上传文件的场景。项目已自带 `render.yaml`、`Procfile` 和 `/health` 接口。

### 方式 A：使用 Blueprint（`render.yaml`）一键部署（推荐）

1. 确认代码已推送到 GitHub。
2. 登录 <https://render.com>，用 GitHub 账号授权登录。
3. 点击 **New + → Blueprint**，选择你的 `chemistry-question-bank` 仓库。
4. Render 会自动识别根目录的 `render.yaml`，列出：
   - Web Service：`chemistry-question-bank`（自动执行 `pip install -r requirements.txt`，以 `gunicorn app:app --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120` 启动）；
   - PostgreSQL 数据库：`chemistry-postgres`；
   - 自动注入 `DATABASE_URL`（fromDatabase connectionString）与随机生成的 `SECRET_KEY`。
5. **费用套餐说明**：仓库中 `render.yaml` 的默认 `plan` 是 `starter`（付费稳定版，含持久磁盘能力）。如果你想先免费试用，部署前可把 `render.yaml` 中 Web 和 database 的 `plan: starter` 改为 `plan: free`（Render 免费 PostgreSQL 有使用期限与规格限制，以 Render 官网当前政策为准；免费 Web 实例闲置会休眠）。
6. 在 Web Service 的环境变量列表里手动再加一项：
   - `INITIAL_ACTIVATION_CODE` = 你想设置的初始管理员激活码（首次空库初始化生效）。
7. 点击 **Apply / Deploy Blueprint**，等待构建与部署完成。
8. 访问 `https://你的服务名.onrender.com/health` 验证返回 `"database": "connected"`，再访问首页输入初始激活码。

### 方式 B：手动创建 Web Service + PostgreSQL

1. Render 控制台 **New + → PostgreSQL**：创建数据库，记下 Internal/External Database URL。
2. Render 控制台 **New + → Web Service**：连接你的 GitHub 仓库。
   - Runtime：**Python 3**
   - Build Command：`pip install -r requirements.txt`
   - Start Command：`gunicorn app:app --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120`（或直接由 `Procfile` 读取）
   - Health Check Path：`/health`
3. Environment 标签添加环境变量：
   - `DATABASE_URL` = 数据库连接串
   - `SECRET_KEY` = 随机长字符串（也可点 Generate）
   - `FLASK_ENV` = `production`
   - `SESSION_COOKIE_SECURE` = `true`
   - `INITIAL_ACTIVATION_CODE` = 自定义初始管理员码
4. **持久保存上传文件（二选一）**：
   - **推荐 S3 对象存储**：在 Web Service 环境变量中填写 `STORAGE_ENDPOINT`、`STORAGE_BUCKET`、`STORAGE_ACCESS_KEY`、`STORAGE_SECRET_KEY`（以及可选的 `STORAGE_PUBLIC_URL`），文件存云端桶，不受 Render 实例重建影响。
   - **或使用 Render 持久磁盘**：在服务页 **Disks → Add Disk**，挂载路径填 `/var/data/uploads`，并在环境变量中设置 `UPLOAD_DIR=/var/data/uploads`（注意免费套餐不支持挂载持久磁盘）。
5. **Shell 手动初始化/迁移（可选）**：Render Web Service 详情页左侧点 **Shell** 进入终端，执行：

   ```bash
   python scripts/init_db.py
   # 或手动新建管理员码：
   python scripts/create_code.py --admin
   ```

6. **更新代码自动部署**：在 Render 服务的 Settings → Build & Deploy 中确认 **Auto-Deploy** 为 `Yes`（Blueprint 默认已开启 `autoDeploy: true`）。每次推送 `main` 分支都会自动重新部署；启动时若 `AUTO_MIGRATE=true` 会自动执行 Alembic 增量迁移，不会删表或重新导入已有题目。

### 绑定 Render 自定义域名

进入 Render Web Service → **Settings → Custom Domains → Add Custom Domain**，输入你的域名（如 `chem.yourdomain.com`），按提示添加 CNAME 记录指向 `<服务名>.onrender.com`，Render 自动提供 Let's Encrypt HTTPS 证书。

---

## 八、数据库初始化、迁移与备份

### 1. 初始化脚本

```bash
# 执行 Alembic 升级 + 幂等种子数据（知识点、原创示例、初始管理员码）
python scripts/init_db.py

# 等价 Flask CLI：
flask --app app init-db
flask --app app db upgrade
```

初始化逻辑：
- 首次空库执行 `flask_migrate.upgrade()` 建出全部数据表；
- 用 `system_settings` 表中的 `seed_version` 与 `bootstrap_activation_created` 标记控制幂等性——重复执行不会重复插入示例题、知识点或重复生成初始管理员码；
- **绝不 `DROP` 表，绝不每次启动清空数据库**。

### 2. 数据库结构升级（Flask-Migrate）

修改 `models/` 里的模型字段后，生成新的迁移版本并升级：

```bash
# 1. 自动生成迁移脚本（生成在 migrations/versions/ 下）
flask --app app db migrate -m "描述本次结构变更"

# 2. 检查生成的脚本无误后应用到当前数据库
flask --app app db upgrade

# 3. 把 migrations/versions/ 下新脚本一起 commit & push 到 GitHub
```

云端（`AUTO_MIGRATE=true`）在应用启动时会自动执行 `upgrade()` 把数据库结构平滑升级到新版本；也可以手动将云端 `DATABASE_URL` 配置在本地 `.env` 后运行 `flask --app app db upgrade`。

### 3. 数据库备份方案

```bash
python scripts/backup_db.py
# 或 Flask CLI：
flask --app app backup-db
```

- **SQLite**：使用 Python `sqlite3.Connection.backup()` 在线一致性快照 API（即使服务运行中也能安全备份，不会拷出半写入坏文件），输出到 `instance/backups/chemistry_backup_YYYYMMDD_HHMMSS.db`。恢复时先停服务，将备份文件重命名/复制回 `instance/chemistry.db` 再启动。
- **PostgreSQL**：自动调用本机 `pg_dump`（需安装 PostgreSQL 客户端并把 `bin` 加入 PATH），输出 custom 格式文件到 `instance/backups/*.dump`。
  - 恢复命令参考：`pg_restore --no-owner --clean --if-exists -d "postgresql://用户:密码@主机/库名" 备份文件.dump`
  - 生产云库建议同时开启云服务商自带的自动快照/PITR（Neon、Supabase、Render 控制台均提供）。

---

## 九、环境变量说明

所有变量均可写入本地 `.env`（复制自 `.env.example`）或云平台后台 Environment Variables。**请勿把填好真实密码的 `.env` 提交到 GitHub。**

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `SECRET_KEY` | 本地自动生成并存入 `instance/secret_key` | Flask Session、CSRF 与激活码 HMAC/加密密钥；生产环境必须显式设置固定强随机值且**之后不要修改**（修改会导致已发激活码哈希失配） |
| `DATABASE_URL` | 空 → `instance/chemistry.db` | 数据库连接串；留空用 SQLite，填 PostgreSQL 自动转 `postgresql+psycopg2://` |
| `FLASK_ENV` | `development` | 运行环境标识；设 `serverless` 可强制开启 Serverless 任务模式 |
| `PORT` | `5000` | 本地 `python app.py` 监听端口（云平台通常由平台自动注入） |
| `AUTO_MIGRATE` | `true` | 启动/初始化时是否自动执行 Alembic `upgrade`（增量升级，不清库） |
| `AUTO_SEED` | `true` | 空库首次初始化是否写入知识点体系、原创示例题与初始管理员码 |
| `INITIAL_ACTIVATION_CODE` | 空 → 随机生成 | 首次建库时的初始管理员激活码；不填则生成随机码并写入 `instance/initial_activation_code.txt` |
| `AI_API_KEY` | 空 | 大语言模型 API Key；留空时 AI 功能显示未配置，不影响题库其他所有功能 |
| `AI_BASE_URL` | `https://api.openai.com/v1` | OpenAI 兼容接口根地址（可填 DeepSeek、Moonshot、通义兼容模式等地址） |
| `AI_MODEL` | `gpt-4o-mini` | 文本模型名称 |
| `AI_VISION_MODEL` | 同 `AI_MODEL` | 图片题目/答案视觉识别使用的模型名称 |
| `AI_TIMEOUT` | `75` | AI 接口请求超时秒数 |
| `STORAGE_ENDPOINT` | 空 | S3 兼容存储端点 URL；留空则文件写本地 `uploads/` |
| `STORAGE_REGION` | `auto` | S3 区域（AWS 如 `us-east-1`，OSS 如 `oss-cn-hangzhou` 或按需） |
| `STORAGE_BUCKET` | `chemistry-question-bucket` | 存储桶名称 |
| `STORAGE_ACCESS_KEY` | 空 | S3 Access Key ID |
| `STORAGE_SECRET_KEY` | 空 | S3 Secret Access Key |
| `STORAGE_PUBLIC_URL` | 空 | 可选公开访问前缀；留空通过本站 `/media/<key>` 读取（兼容私有桶） |
| `UPLOAD_DIR` | 项目下 `uploads` | 本地存储模式下的文件目录；Render 挂持久盘时设为挂载路径 |
| `SESSION_COOKIE_SECURE` | `false` | 设为 `true` 后 Cookie 仅通过 HTTPS 发送（公网 HTTPS 部署建议 `true`） |
| `ENABLE_PADDLE_OCR` | `false` | 是否启用 PaddleOCR（需额外安装 `requirements-ocr.txt`） |
| `ALLOW_BROWSER_FETCH` | `false` | 是否允许本地 Playwright 浏览器读取页面（仅本机可用，需另装 `requirements-browser.txt` 且自行承担网站授权与规则责任） |
| `BROWSER_HEADLESS` | `false` | Playwright 是否无头运行（遇人机交互校验建议保持 `false` 由人工在本机浏览器处理） |

---

## 十、数据导入、网页解析与附件爬虫核查说明

### 1. 支持的导入方式（题库导入 `/importer/`）

进入顶部「我的题库」下拉菜单即可看到「文件/文本/JSON/Excel 导入」「导入任务进度与日志」「在线采集任务（管理员）」和「待审核题库（管理员）」（或直接访问 `/importer/`），支持：

1. **HTML 文件上传**：浏览器在组卷网/学科网或任何试题页面按 `Ctrl+S`「网页另存为」保存的 `.html` 或 `.htm` 文件，直接上传解析。
2. **PDF 文件**：PyMuPDF 提取文本并按题号切分；如果是扫描件 PDF 文本为空，会提示走 OCR 识别。
3. **Word 文件（.docx）**：解析段落与表格；**保留 `w:vertAlign` 上下标格式**转换为 `<sub>` / `<sup>` HTML，化学式和电荷不会在 Word 导入时丢失上下标。
4. **图片文件**（`.png/.jpg/.jpeg/.webp/.bmp`）：文件本身存入存储并与题目关联，文字部分可通过本地 PaddleOCR（安装后）或 AI 视觉识别；无 OCR 时可先存图后人工补录。
5. **粘贴文本 / OCR 识别结果**：按 `1．题干 ... A．... B．... 答案：... 解析：...` 常见排版智能切分题干、选项、答案与解析；支持多道连续题目批量粘贴。
6. **自定义 JSON**：支持单题对象数组，键名如 `content, question_type, grade, difficulty, score, options（数组或字典）, answer, analysis, knowledge_points（名称数组）, source_name, source_type, year, region`。
7. **Excel 批量导入**：提供一键下载 Excel 模板接口（导入页「下载 Excel 模板」按钮），按列填写后用 openpyxl 批量读取。

### 2. 解析器模块化设计

网页解析不在核心业务代码中写死网站 DOM，而是采用**适配器模式**（`services/adapters/`）：

- `base.py`：抽象基类 `BaseAdapter` + `ZUJUAN_SELECTORS` 默认选择器组 + 通用清洗（bleach 白名单过滤危险标签与脚本，保留公式、表格、图片与上下标）。
- `zujuan.py`：组卷网页面适配器（针对组卷网 DOM 提取题目块、题干、选项、答案、解析、图片）。
- `zxxk.py`：学科网页面适配器。
- `generic.py`：通用兜底适配器（智能识别题目编号块与 A/B/C/D 选项列表）。
- **自定义选择器覆盖**：在后台「数据源管理」中新增或编辑数据源时，可以选择适配器并在 `config` JSON 中填写 `{"selectors": {"question_block": "...", "content": "...", "answer": "...", "analysis": "..."}}` 覆盖默认选择器，网站小改版无需修改 Python 代码。
- 后台提供**「试解析」功能**：粘贴一段网页 HTML 或 URL 即可预览提取出的题目、选项、答案、解析与图片列表，确认无误再正式导入。
- **图片本地化**：勾选「本地化图片」后，解析器会把 HTML 中的外链图片下载到本地 `uploads/` 或 S3，避免外站防盗链导致图片裂图（记录原图来源 URL 到 `source_url`）。

### 3. 附件 `zujuan-main.zip` 核查结论（重要，请务必阅读）

我完整解包并研究了你提供的 `C:\Users\Administrator\Desktop\zujuan-main.zip`，事实如下：

1. **附件实际是「数学」爬虫，不是化学爬虫**：`zujuan-main` 是一个基于 **TypeScript / Node.js + Playwright** 编写的组卷网**初高中数学**题库抓取工具（配置中学科代码为 `gzsx`（高中数学），题型代码如 `qt2701` 也是数学题型编码），并且不是纯 Python 项目。
2. **附件的原始工作原理**：用 Playwright 通过 CDP 连接本机 Chrome 浏览器 → 滚动加载题目列表 → 点击 `div.wrapper.quesdiv` 展开隐藏区域 → 等待并下载答案**图片** → 调用外部视觉模型对答案图片做 OCR。它的学科代码、题型代码和重型 Node 依赖都不能直接照搬到化学单体 Flask 项目。
3. **本项目的移植与改造**：
   - 保留并集中移植了附件中针对组卷网题目 DOM 结构研究的 **CSS 选择器经验**（放在 `services/adapters/base.py` 的 `ZUJUAN_SELECTORS` 常量与 `zujuan.py` 中，可在数据源 `config.selectors` 中随时调整）；
   - 用**纯 Python（requests + BeautifulSoup）**重写了适配器，学科前缀默认改为**高中化学 `gzhx`**（`/gzhx/`）；
   - 由于化学题型编码未经官方公开核实，代码**没有硬套附件里的数学题型码 `qt2701` 等**（`type_codes` 默认空字典，按页面实际解析出的文字题型映射到本平台 8 种标准题型），避免错题类型。
4. **实测反爬与平台合规策略**：实测直接以普通 HTTP 请求访问 `https://zujuan.xkw.com/gzhx/` 会返回 **HTTP 200 但内容为 JS 安全校验挑战页**（含 `onload="check()"` 等动态计算逻辑），并非真实题库 HTML。对此本项目**明确不编写绕过 JS 安全校验、滑块验证码、登录鉴权或每日免费额度的代码**：
   - 适配器会自动识别挑战页/权限不足/额度用尽提示，写入 `ParsedPage.blocked_reason`；
   - 遇到 HTTP `401/403` 自动停止任务并提示，遇到 `429` 自动暂停任务；
   - 在线 URL 任务强制校验「权利与授权确认」勾选，任务强制配置最小访问间隔（默认 ≥ 8 秒，防高频封禁）；
   - **推荐合规使用路径**：在你自己有权限正常浏览网页时，用浏览器「另存为 HTML」保存到本地，然后在本平台「题库导入 → HTML 文件」上传解析——这条路完全绕开网络反爬挑战、稳定且支持完整答案解析提取（项目内置的 `sample_data/sample_mock_html.html` 就是用于测试这条链路的模拟 DOM 样例，非抓取的受版权保护内容）。
   - 对确认自己账号有访问权限、且目标站点服务条款允许的低频批量需求，可在**本机**开启 `ALLOW_BROWSER_FETCH=true` 并安装 `requirements-browser.txt`（Playwright），使用**非无头**浏览器在你本人已登录的可见窗口中低频读取；该功能在 Vercel 等云端不可用。
5. **版权提醒**：组卷网、学科网上的真题解析与题库汇编内容受平台服务协议及著作权保护。请仅导入你拥有使用权、已购买授权或公开授权开放的教育资源内容；导入的数据默认全部进入**待审核区**，由你审核确认后才会公开到题库。

### 4. 答案与解析完整性标记

入库时系统自动判断：

- 有题干无答案：`answer_status = "missing_answer"`（在列表与审核台显示橙色「缺少答案」标记）；
- 有答案无解析：`analysis_status = "missing_analysis"`（显示「缺少解析」标记）；
- 题目、选项（`question_options` 表）、参考答案（`answers` 表）、详细解析（`analyses` 表）分表独立保存，可在后台编辑时分别修改，或在题目详情页分别展开。

---

## 十一、AI 化学解析模块

- **配置方式**：在 `.env` 或云平台设置 `AI_API_KEY`（以及可选 `AI_BASE_URL`、`AI_MODEL`、`AI_VISION_MODEL`）。支持任何 OpenAI 兼容的 `/chat/completions` 接口。
- **支持的 AI 任务类型**（后台「AI 解析中心」或审核详情页触发）：
  1. `analysis` 生成解题思路与详细解析草稿（知识点、思路、关键概念、公式、方程式、分步过程、各选项分析、常见错误与易错提醒）；
  2. `knowledge` 识别匹配平台知识点；
  3. `difficulty` 辅助判断难度；
  4. `check` 检查参考答案与解析是否一致、指出疑点；
  5. `similar` 生成同知识点相似练习题。
- **安全与审核规则**：
  - 所有 AI 返回内容写入 `ai_generation_records` 表，`is_ai_generated = True`，**绝不直接写入公开题目，绝不自动覆盖 `answers` 表中的原始参考答案**。
  - 只有管理员在后台「AI 草稿审核」点击「采纳」后，AI 解析才会写入 `analyses` 表并带 AI 标识（默认仍不覆盖人工已审核解析，除非明确勾选强制覆盖选项）；`similar` 生成的相似题通过后也会作为 `pending` 待审核题入库，需再走一遍题目审核流程。
  - 未配置 `AI_API_KEY` 时，后台 AI 页面正常打开并显示配置指引，其余网站功能 100% 可用（`pytest` 已覆盖未配置与 mock 调用两种场景）。

---

## 十二、数据库表结构说明

全部通过 SQLAlchemy ORM 定义于 `models/`，建表与结构变更由 Flask-Migrate 管理。共 24 张业务表 + `alembic_version`：

**需求指定的 17 张核心表（全部精确同名实现）**：

1. `users`：用户表（由激活码绑定生成，`activation_code_id` 唯一，无密码字段）
2. `questions`：试题主表（`question_id` 唯一编号 `QWCXXXXXX`、`content`、`question_type`、`grade`、`difficulty`、`score`、`source_name`、`source_url`、`source_type`、`year`、`region`、`audit_status`、`answer_status`、`analysis_status`、指纹哈希、浏览量、`created_at`、`updated_at`）
3. `question_options`：题目选项表（`label` A/B/C/D...、`content`、`question_id`）
4. `answers`：参考答案表（`question_id` 一对一、答案 HTML、创建/更新时间）
5. `analyses`：详细解析表（`question_id` 一对一、解析 HTML、思路/步骤/易错点结构字段、`is_ai_generated`）
6. `knowledge_points`：知识点表（`name`、`parent_id` 多级自关联、`module`、`grade`、介绍、核心概念、公式、方程式、考点、易错点、排序）
7. `question_knowledge`：题目与知识点关联表（多对多，`question_id` + `knowledge_point_id`）
8. `papers`：试卷表（标题、学校、考试名称、年级、考试类型、时长、总分、手动/智能模式、组卷配置 JSON、创建者 `user_id`）
9. `paper_questions`：试卷题目关联表（`paper_id`、`question_id`、顺序 `sequence`、分值 `score`）
10. `favorites`：收藏表（`user_id` + `question_id` 唯一约束）
11. `wrong_questions`：错题表（`user_id` + `question_id`、错误答案、正确答案快照、错误次数、是否掌握）
12. `exam_records`：考试/在线答题记录表（`user_id`、`paper_id`、得分、满分、作答明细 JSON、用时）
13. `data_sources`：数据源表（名称、网址、类型、授权情况、允许访问方式、适配器、自定义配置 JSON、最近采集时间）
14. `import_tasks`：导入/采集任务表（任务编号、状态、总数/已处理/成功/失败/重复数、进度、错误日志、频率配置、开始/结束时间）
15. `audit_records`：审核记录表（题目、审核人、动作 approve/reject/edit、意见、检查项快照）
16. `uploaded_files`：文件信息表（原始文件名、存储 key、URL、MIME、大小、SHA256、上传者）
17. `ai_generation_records`：AI 生成记录表（题目、任务类型、Prompt/模型摘要、输出草稿 JSON、`is_ai_generated`、审核状态与审核人）

**为激活码认证与任务可靠性补充的辅助表**：

18. `activation_codes`：激活码表（HMAC 哈希、Fernet 加密明文、提示尾号、是否管理员、是否启用、使用次数）
19. `activated_devices`：已激活设备表（设备令牌哈希、`user_id`、激活码 ID、设备名称/IP 摘要、最后使用时间、吊销时间）
20. `view_histories`：浏览历史表（用户 + 题目最近查看时间）
21. `system_settings`：系统键值表（种子版本标记、初始码已生成标记）
22. `import_task_items`：导入任务条目表（每条待导入 URL/文件/文本片段的独立状态、结果题目 ID、错误信息）
23. `question_images`：题目图片关联表（题干/选项/答案/解析图片的存储 key、URL、说明）
24. `id_counters`：题目编号计数器表（36 进制递增原子计数，保证并发导入也不重号）

`Question` 模型同时提供了需求中列出的便利属性（如 `options`、`correct_answer`、`detailed_analysis`、`images`、`knowledge_points` 等），底层读写分别落到关联分表，实现「题目、答案、解析和授权信息分别管理」。

---

## 十三、运行自动化测试

项目内置 pytest 测试套件（`tests/`），覆盖激活码设备隔离与跨设备共享、管理员停用码立即吊销、QWC 编号 36 进制递增与多条件搜索筛选、答案解析独立、手动与智能组卷、PDF/DOCX 三版本导出、在线答题与错题本、HTML/PDF/DOCX/JSON/Excel 文件解析导入、任务暂停/取消/分步推进/缺解析标记/审核公开、数据源试解析、AI 未配置降级与 mock 审核流程、非管理员后台拦截等。

运行方法：

```powershell
# 安装测试依赖（pytest 在 requirements-dev.txt 中）
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
# 运行测试（测试使用独立临时目录 SQLite，不会碰你的正式 instance/chemistry.db）
.venv\Scripts\python.exe -m pytest -v
```

> Windows 若遇到 pip 或编译缓存写入权限报错，可先在当前 PowerShell 会话执行 `$env:PYTHONDONTWRITEBYTECODE="1"` 再运行测试。

---

## 十四、常见问题排查

1. **双击 `start.bat` 闪退或提示找不到 `.venv`**：先双击一次 `install.bat` 完成依赖安装；安装窗口报错先看是否为网络问题导致 pip 超时，可换网络重试或配置国内 pip 镜像。
2. **浏览器打开显示「请输入激活码」且我不知道初始码**：查看项目文件夹下 `instance\initial_activation_code.txt`。若文件不存在，运行 `.venv\Scripts\python.exe scripts\create_code.py --admin` 立即生成一个新的管理员码。
3. **忘记自己管理员激活码或换了电脑/手机**：只要原电脑还在登录状态，进入顶部「个人中心」即可查看并复制完整激活码；或在服务器项目目录运行 `scripts/create_code.py --admin` 新建一个码。多个码也可绑定为不同用户——只有输**同一个码**才会共享同一个用户数据。
4. **换电脑/换浏览器后仍需激活**：这是设计行为（按设备 Cookie 授权）。在新设备输入同一个激活码激活后，即可看到与原电脑完全一致的个人收藏、错题、试卷与答题记录。
5. **部署到 Vercel/Render 后打开 `/health` 数据库显示未连接**：检查云平台环境变量 `DATABASE_URL` 是否已填写且值正确、PostgreSQL 是否允许当前网络连接（Supabase 注意用 Session Pooler 或 Transaction Pooler 连接串并带 `sslmode=require`）；修改环境变量后需要在 Vercel/Render 点 **Redeploy / 重新部署** 才会生效。
6. **导出的 PDF 中文变方块/空白**：确认 `fonts/NotoSansSC-Regular.ttf` 和 `fonts/NotoSansSC-Bold.ttf` 已随仓库一起上传到 GitHub（未被误删或被 `.gitignore` 排除）。项目默认内置了这两个字体，正常部署开箱即用。
7. **MathJax 公式在前端没有渲染成数学符号**：MathJax 从 jsDelivr CDN 加载，请确认浏览器能访问外网 CDN；若学校内网完全隔离外网，可将 `mathjax` 下载到 `static/js/` 并修改 `templates/base.html` 中的 script 地址为本地静态路径。
8. **上传的 Word/PDF 公式显示为 LaTeX 源码**：Word/PDF 导出服务已内置常见 LaTeX 化学与数学记号（`\frac`、上下标、`\xrightarrow` 等）到 HTML/文本的转换；极特殊的宏包公式建议在题目编辑页用标准化学上下标格式（如 H₂SO₄、Fe³⁺ 或 `$...$`）规范录入。
9. **导入网页链接提示「目标站触发安全校验」**：这是组卷网等平台正常的反爬保护，不是程序故障。请用浏览器正常打开页面后「另存为 HTML」上传到「题库导入」解析，支持完整提取题干、选项、答案和解析。

---

### 许可证与字体声明

- 项目代码可自由用于教学与学习部署。
- 内置 `fonts/NotoSansSC-*.ttf` 源自 Google Noto Sans SC（SIL Open Font License 1.1，许可证原文见 `fonts/OFL.txt`）。
- 初始内置的 39 道示例题为本项目原创编写，仅作功能演示，标注「非真题」。

## PDF 智能框题工作台与 2023 浙江卷内置真题（2026-12-27 更新）

### 1. 内置 2023 年浙江高考化学真题（21 题自动入库）
- 代码仓库已随附清洗后的结构化真题 `services/builtin_data/zj2023.json` 与全部做题必要附图 `static/builtin_figures/zj2023/`（并镜像到 `public/static/builtin_figures/zj2023/` 供 Vercel CDN 直接加速）。
- 启动时 `seed_builtin_papers`（位于 `app.py` 的 `AUTO_SEED` 初始化分支）会**幂等**写入 21 题（1–16 单项选择题、17–21 非选择题），来源为「2023年高考浙江卷化学真题（内置）」，年份 2023、地区 浙江，可在题库中心直接筛选或搜索。
- 21 题参考答案均已对照官方答案 PDF 核验；16 道选择题 A/B/C/D 选项 100% 齐全；整题裁切截图数为 0，仅保留模型图、装置图、流程图、晶胞图、结构图等必要附图。
- 原「答案与解析」PDF 只含答案无文字解析，故解析默认留空，绝不伪造。配置 `AI_API_KEY` 后可一键批量补全。

### 2. PDF 智能框题工作台（`/importer/pdf-box`）
入口：题库导入中心 → 「PDF 智能框题（推荐）」，或后台导航「PDF 框题导入」。
- 上传试卷 PDF（必选）+ 答案解析 PDF（可选）→ 点击「开始自动框选」约 1 秒生成预览页与自动框线。
- 手动微调：拖动蓝框移动位置、右下角圆点缩放、开启「画新框模式」在页面任意空白处画新框、右侧列表改题号/删框/改题型，并可按从上到下自动重排题号。
- 跨页拼接：勾选橙色框的「链接到上一题（跨页内容拼接进上一题）」，自动跨页把多页内容合并为同一道题。
- 识别规则：
  - 默认「极速混合模式」：有文字层的 PDF 直接字符级提取（自动还原 `H₂S`、`SO₄²⁻`、化学键符号等上下标）+ 无文字层区域/表格选项用本地 RapidOCR 并发识别，21 题全套识别入库约 3 秒。
  - 扫描件可切换「整框 OCR 模式」。本地安装轻量 OCR：`pip install rapidocr-onnxruntime==1.4.4 -i https://mirrors.huaweicloud.com/repository/pypi/simple`（已写入 `requirements-ocr.txt`，无需装体积庞大的 PaddleOCR）。
  - **ABCD 完整性自动核对**：缺哪个选项在结果报告里红色标出并给出「去补全」编辑链接。
  - **答案严格不编造**：答案 PDF 提取到的官方答案自动填入；未识别到答案的题目**一律留空**等你手动填写（也支持框列表里手动指定答案）。
  - **解析自动 AI 补全**：默认开启。若已配置 `AI_API_KEY` / `AI_BASE_URL` / `AI_MODEL` 则自动补全缺失解析（只写解析，绝不改答案）；未配置时解析留空并提示。后台「AI 解析审核」与结果报告页均提供「一键 AI 补全全部缺失解析」按钮（分批循环调用，避免 Serverless 超时）。
  - **整题截图零落盘**：选框渲染图只在内存中用于 OCR，识别完立即释放，绝不写入磁盘或数据库；只保存做题必需附图。空框自动跳过且不产生任何孤儿文件。

### 3. 采集爬虫与文件导入提速
- HTTP 会话改为线程局部 `requests.Session` + 连接池复用（TCP keep-alive），减少重复握手。
- 非 URL 文件/文本导入任务由逐条单事务改为批量处理（单批默认 15 条，可用环境变量 `IMPORT_FILE_BATCH_SIZE` 调整），减少数据库重复 commit 与 refresh 次数；URL 在线采集仍严格保留 `interval` 间隔与 robots 合规限速。
