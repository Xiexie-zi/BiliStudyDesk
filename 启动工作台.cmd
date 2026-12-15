@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PY=.venv\Scripts\python.exe"
if exist "%PY%" goto ready
echo 首次使用，正在项目目录创建 Python 环境...
where py.exe >nul 2>nul
if not errorlevel 1 (
    py -3 -m venv .venv
) else (
    python -m venv .venv
)
if errorlevel 1 goto failed
:ready
"%PY%" scripts\prepare_env.py
if errorlevel 1 goto failed
echo 正在打开 B 站字幕与笔记工作台...
"%PY%" -X utf8 -m app --desktop %*
if errorlevel 1 goto failed
exit /b 0
:failed
echo 请检查 Python 3.11 或更新版本、网络及目录写入权限，详见 README.md。
pause
exit /b 1
