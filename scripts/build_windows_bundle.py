from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = PROJECT_ROOT / "dist"
STAGE_DIR = DIST_DIR / "lol-hextech-helper-windows"
ZIP_PATH = DIST_DIR / "lol-hextech-helper-windows.zip"
UV_EXE_SRC = DIST_DIR / "uv_tmp" / "extracted" / "uv.exe"

VBS_LAUNCHER = """Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = baseDir & "\\.venv\\Scripts\\pythonw.exe"
setupBat = baseDir & "\\1_FirstTime_Setup.bat"

sh.CurrentDirectory = baseDir
If fso.FileExists(pyw) Then
    ' 静默无黑框启动单进程桌面悬浮窗 + 内置网页后端 + 系统托盘
    sh.Run Chr(34) & pyw & Chr(34) & " -m lol_helper.desktop_app --host 0.0.0.0 --port 8765", 0, False
Else
    ' 首次运行自动安装隔离环境（完成后自动无黑框拉起）
    sh.Run Chr(34) & setupBat & Chr(34), 1, False
End If
"""

BAT_SETUP = """@echo off
chcp 65001 >nul
setlocal EnableExtensions
title LOL 海克斯大乱斗助手 · 首次环境初始化

pushd "%~dp0"

set "UV_BIN=%CD%\\bin\\uv.exe"
set "UV_PYTHON_PREFERENCE=only-managed"
set "UV_PYTHON_DOWNLOADS=automatic"
set "UV_PYTHON_INSTALL_DIR=%CD%\\.python"
set "UV_CACHE_DIR=%CD%\\.uv-cache"
set "UV_PROJECT_ENVIRONMENT=%CD%\\.venv"
set "UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple"

echo ============================================================
echo   LOL 海克斯大乱斗实时助手 · 首次初始化（仅需运行一次）
echo   * 初始化完成后，本黑框会自动关闭，今后双击 Start_LOL_Helper.vbs
echo     即可【全程无黑框】静默启动，右下角系统托盘可随时呼出/退出！
echo ============================================================
echo.

if not exist "%UV_BIN%" (
    echo [错误] 缺少 bin\\uv.exe，请确保已将压缩包完整解压！
    pause
    exit /b 1
)

echo [1/2] 正在隔离安装 Python 3.11 + 极速 OCR + 悬浮窗组件（约 15~60 秒）...
"%UV_BIN%" sync --python 3.11 --extra vision --extra overlay
if errorlevel 1 (
    echo [提示] 清华源拉取失败，切换官方源重试...
    set "UV_DEFAULT_INDEX=https://pypi.org/simple"
    "%UV_BIN%" sync --python 3.11 --extra vision --extra overlay
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请检查网络连接后重试。
        pause
        exit /b 1
    )
)

echo.
echo [2/2] 初始化完成！正在以【无黑框模式】启动海克斯桌面助手...
start "" /D "%CD%" "%CD%\\.venv\\Scripts\\pythonw.exe" -m lol_helper.desktop_app --host 0.0.0.0 --port 8765
timeout /t 2 /nobreak >nul

popd
endlocal
"""

BAT_WEB_ONLY = """@echo off
chcp 65001 >nul
setlocal EnableExtensions
title LOL 海克斯大乱斗助手（纯网页版）

pushd "%~dp0"

set "UV_BIN=%CD%\\bin\\uv.exe"
set "UV_PYTHON_PREFERENCE=only-managed"
set "UV_PYTHON_DOWNLOADS=automatic"
set "UV_PYTHON_INSTALL_DIR=%CD%\\.python"
set "UV_CACHE_DIR=%CD%\\.uv-cache"
set "UV_PROJECT_ENVIRONMENT=%CD%\\.venv"
set "UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple"

if not exist "%CD%\\.venv\\Scripts\\python.exe" (
    echo 首次运行，准备轻量网页运行环境...
    "%UV_BIN%" sync --python 3.11
)

start "" /min cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:8765"
"%CD%\\.venv\\Scripts\\python.exe" -m lol_helper.main --host 0.0.0.0 --port 8765

popd
endlocal
"""

BAT_STOP = """@echo off
chcp 65001 >nul
echo 正在关闭 LOL 海克斯助手...
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":8765" ^| findstr "LISTENING"') do (
    taskkill /F /PID %%a >nul 2>nul
)
echo 已彻底退出。
timeout /t 2 /nobreak >nul
"""

README_WIN = """============================================================
  LOL 海克斯大乱斗实时助手（Windows 无黑框便携版 v0.3）
============================================================

【一、全新升级亮点】
  1. 无黑框单进程：双击【Start_LOL_Helper.vbs】即可静默启动，不再弹出黑框 CMD！
  2. 右下角系统托盘：最小化/误关悬浮窗时，点击右下角青色「H」托盘图标或按 F8 随时找回！
  3. 35ms 极速识卡：已按国服实机 16:9 截图精确标定三卡坐标，彻底修复 F9 超时与闪退；
     且支持开启「自动识卡」，局内弹出三选一时自动识别！
  4. 左/中/右原序决策 + 清晰流派卡片：直接标明【左卡/中卡/右卡】选哪张、选完锁定什么流派、
     大白话怎么玩、带图出装与下一轮按品质分层追梦清单。

【二、2 步上手】
  第 1 步：把压缩包【完整解压】到普通文件夹（例如 D:\\lol-hextech-helper\\）。
           * 如果你之前解压过旧版，直接覆盖解压（保留原来的 .python 和 .venv 目录）可免重下依赖！
  第 2 步：直接双击【Start_LOL_Helper.vbs】启动！
           - 首次运行会自动弹一次安装窗口装好隔离依赖，装完自动关闭黑框并拉起无黑框悬浮窗；
           - 以后每次双击【Start_LOL_Helper.vbs】全程无黑框、2 秒直接弹出悬浮窗！
           - 如果国服 WeGame 以管理员权限运行导致连不上英雄，右键【1_FirstTime_Setup.bat】
             选择「以管理员身份运行」启动即可。

【三、快捷键与自动识别】
  - 游戏画面请设为【无边框】模式（画面与全屏一致）
  - Alt + F8：收起 / 展开 / 找回悬浮窗（已避开 LOL 原生单键 F8/F9，绝不误触展开）
  - Alt + F9：弹出海克斯三选一时，35ms 极速识别左/中/右三张卡并给出选择与刷新建议
  - 选卡自动录入：识别三选一后，你在游戏里直接点中哪张卡，弹窗消失后助手会【自动识别并录入你选了哪张】，无需手动确认；
    点下方 [↻] 刷新按钮时也会在 0.65 秒后自动帮你重扫新卡！
  - 退出程序：点悬浮窗右上角「✕」，或右键右下角「H」托盘图标 ->「彻底退出助手」
  - 排查日志：程序日志保存在 data_cache\\helper.log
"""


def write_crlf(path: Path, text: str) -> None:
    content = text.replace("\r\n", "\n").replace("\n", "\r\n")
    path.write_bytes(content.encode("utf-8"))


def build_bundle() -> Path:
    if not UV_EXE_SRC.exists():
        raise FileNotFoundError(f"未找到 Windows uv.exe: {UV_EXE_SRC}")

    if STAGE_DIR.exists():
        shutil.rmtree(STAGE_DIR)
    STAGE_DIR.mkdir(parents=True, exist_ok=True)

    shutil.copy2(PROJECT_ROOT / "pyproject.toml", STAGE_DIR / "pyproject.toml")
    shutil.copy2(PROJECT_ROOT / "README.md", STAGE_DIR / "README.md")
    shutil.copytree(
        PROJECT_ROOT / "src",
        STAGE_DIR / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
    )
    shutil.copytree(
        PROJECT_ROOT / "data_cache",
        STAGE_DIR / "data_cache",
        ignore=shutil.ignore_patterns(".DS_Store", "*.log", "roi_overrides.json"),
    )

    bin_dir = STAGE_DIR / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(UV_EXE_SRC, bin_dir / "uv.exe")

    # VBS 需用纯 ASCII/ANSI 兼容编码避免中文 Windows WScript 乱码，去掉中文注释保 100% 兼容
    vbs_ascii = """Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = baseDir & "\\.venv\\Scripts\\pythonw.exe"
setupBat = baseDir & "\\1_FirstTime_Setup.bat"

sh.CurrentDirectory = baseDir
If fso.FileExists(pyw) Then
    sh.Run Chr(34) & pyw & Chr(34) & " -m lol_helper.desktop_app --host 0.0.0.0 --port 8765", 0, False
Else
    sh.Run Chr(34) & setupBat & Chr(34), 1, False
End If
"""
    write_crlf(STAGE_DIR / "Start_LOL_Helper.vbs", vbs_ascii)
    write_crlf(STAGE_DIR / "1_FirstTime_Setup.bat", BAT_SETUP)
    write_crlf(STAGE_DIR / "2_Start_Web_Only.bat", BAT_WEB_ONLY)
    write_crlf(STAGE_DIR / "3_Stop_Helper.bat", BAT_STOP)
    (STAGE_DIR / "README_WINDOWS.txt").write_bytes(
        README_WIN.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8-sig")
    )

    if ZIP_PATH.exists():
        ZIP_PATH.unlink()

    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(STAGE_DIR.rglob("*")):
            if file_path.is_file():
                arcname = Path("lol-hextech-helper") / file_path.relative_to(STAGE_DIR)
                zf.write(file_path, arcname.as_posix())

    return ZIP_PATH


if __name__ == "__main__":
    out = build_bundle()
    size_mb = out.stat().st_size / (1024 * 1024)
    print(f"Windows 无黑框便携包已生成: {out} ({size_mb:.2f} MB)")
