@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
title 化学智能题库 - 安装依赖
cd /d "%~dp0"

echo ======================================================
echo   化学智能题库 - 一键安装依赖 (Windows 10/11)
echo ======================================================
echo.

set "PY_CMD="
where py >nul 2>nul
if %errorlevel%==0 (
    py -3.12 --version >nul 2>nul
    if !errorlevel!==0 set "PY_CMD=py -3.12"
)
if "%PY_CMD%"=="" (
    py -3.11 --version >nul 2>nul
    if !errorlevel!==0 set "PY_CMD=py -3.11"
)
if "%PY_CMD%"=="" (
    python --version >nul 2>nul
    if !errorlevel!==0 (
        for /f "tokens=2" %%v in ('python --version 2^>^&1') do set "PY_VER=%%v"
        echo 检测到 python 版本 %PY_VER%
        echo %PY_VER% | findstr /b "3.11 3.12 3.13" >nul && set "PY_CMD=python"
    )
)
if "%PY_CMD%"=="" (
    echo [错误] 未找到 Python 3.11+，请先前往 https://www.python.org/downloads/ 安装 Python 3.12（安装时勾选 Add to PATH）。
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] 正在创建虚拟环境 .venv ...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [错误] 创建虚拟环境失败。
        pause
        exit /b 1
    )
) else (
    echo [1/3] 检测到已存在的 .venv 虚拟环境，继续使用。
)

echo [2/3] 升级 pip 并安装依赖...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [错误] 依赖安装失败，请检查网络后重新双击 install.bat。
    pause
    exit /b 1
)

if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo 已生成 .env 配置文件（本地默认即可运行）。
)

echo [3/3] 预初始化本地 SQLite 数据库（首次启动会自动建表与导入知识点示例）...
".venv\Scripts\python.exe" scripts\init_db.py

echo.
echo ======================================================
echo   安装完成！双击 start.bat 启动网站。
echo   首次启动初始激活码保存在：instance\initial_activation_code.txt
echo   如需安装 PaddleOCR 图片文字识别，可另运行：.venv\Scripts\pip install -r requirements-ocr.txt
echo ======================================================
pause
