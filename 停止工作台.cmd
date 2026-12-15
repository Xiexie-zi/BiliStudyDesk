@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo 当前目录未找到工作台运行环境。
    pause
    exit /b 1
)
"%PY%" -X utf8 -m app --stop
if errorlevel 1 (
    pause
    exit /b 1
)
exit /b 0
