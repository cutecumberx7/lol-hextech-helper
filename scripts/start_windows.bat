@echo off
chcp 65001 >nul
title LOL 海克斯大乱斗实时助手 (Windows 启动器)

echo ==================================================
echo   LOL 海克斯大乱斗实时助手 · 零污染启动
echo   提示：单屏悬浮窗与自动识卡需游戏设为「无边框模式」
echo   快捷键：F8 折叠/展开悬浮窗  ^|  F9 截屏识别三选一
echo ==================================================

where uv >nul 2>nul
if %errorlevel% neq 0 (
    echo [错误] 未检测到 uv，请先在 PowerShell 执行以下命令安装（约 30MB，零污染）:
    echo   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    pause
    exit /b 1
)

cd /d "%~dp0\.."

echo [1/3] 检查并同步依赖（含视觉 OCR 与单屏悬浮窗）...
uv sync --extra vision --extra overlay

echo [2/3] 后台启动本地核心引擎（http://127.0.0.1:8765）...
start "LOL-Helper-Backend" /min cmd /c "uv run lol-helper --host 0.0.0.0 --port 8765"

timeout /t 3 /nobreak >nul

echo [3/3] 启动单屏透明悬浮窗...
uv run lol-helper-overlay --server http://127.0.0.1:8765
