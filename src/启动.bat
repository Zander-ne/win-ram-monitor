@echo off
chcp 65001 >nul
cd /d "%~dp0"

where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw "%~dp0ram_monitor.pyw"
    exit /b 0
)

where pyw >nul 2>&1
if %errorlevel%==0 (
    start "" pyw -3 "%~dp0ram_monitor.pyw"
    exit /b 0
)

echo [错误] 未检测到 Python 3（pythonw.exe / pyw.exe）。
echo 请先在测试机安装 Python 3.10+（勾选 Add Python to PATH）。
pause
exit /b 1
