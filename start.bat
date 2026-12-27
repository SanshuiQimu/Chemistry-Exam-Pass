@echo off
chcp 65001 >nul
title 化学智能题库 (http://127.0.0.1:5000)
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo 尚未安装依赖，请先双击运行 install.bat。
    pause
    exit /b 1
)

if not exist "instance\initial_activation_code.txt" (
    echo 首次启动提示：数据库初始化完成后，管理员初始激活码将保存在：
    echo   %cd%\instance\initial_activation_code.txt
    echo 稍等数秒后在记事本中打开该文件即可查看初始激活码。
    echo.
)

echo 正在启动化学智能题库，请稍候... 启动后请在浏览器访问 http://127.0.0.1:5000
start "" cmd /c "timeout /t 3 /nobreak >nul && start http://127.0.0.1:5000"
".venv\Scripts\python.exe" app.py
pause
