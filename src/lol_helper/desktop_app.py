from __future__ import annotations

import argparse
import logging
import sys
import threading
import traceback
from pathlib import Path
from typing import Any

import uvicorn

from lol_helper.config import load_config
from lol_helper.data.updater import DataRepository
from lol_helper.overlay.window import launch_overlay_gui
from lol_helper.web.app import create_app


def _setup_logging(log_file: Path) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.FileHandler(log_file, encoding="utf-8"),
    ]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=handlers,
        force=True,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

    def _excepthook(exc_type, exc_value, exc_tb) -> None:  # type: ignore[no-untyped-def]
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logging.error("未捕获异常:\n%s", text)

    sys.excepthook = _excepthook


def start_embedded_web_server(
    app: Any, host: str, port: int
) -> tuple[uvicorn.Server, threading.Thread]:
    """在后台线程安全启动内置 FastAPI 服务（兼容 pythonw.exe 无控制台环境，不注册子线程信号）。"""
    uv_cfg = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(uv_cfg)
    # 关键修复：uvicorn 默认在 run() 中注册 SIGINT/SIGTERM，在子线程会抛 ValueError！
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    def _serve() -> None:
        try:
            logging.info("内置 Web 服务正在监听 http://%s:%d", host, port)
            server.run()
        except Exception:
            logging.exception("内置 Web 服务启动失败")

    thread = threading.Thread(target=_serve, name="EmbeddedWebServer", daemon=True)
    thread.start()
    return server, thread


def cli_desktop() -> None:
    """单进程无黑框桌面入口：内置 FastAPI 后端 + 极速预热 OCR + PySide6 悬浮窗 + 系统托盘。"""
    parser = argparse.ArgumentParser(description="LOL 海克斯大乱斗一体化桌面助手")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-sync", action="store_true")
    args = parser.parse_args()

    cfg = load_config()
    cfg.host = args.host
    cfg.port = args.port
    _setup_logging(cfg.data_dir / "helper.log")

    app = create_app(cfg)
    repo: DataRepository = app.state.repo
    router = app.state.router
    hextech_plugin = app.state.hextech
    vision_pipeline = app.state.vision

    # 1. 后台线程执行热更新检查（不阻塞桌面窗口秒开）
    if not args.no_sync:
        def _bg_sync() -> None:
            try:
                res = repo.sync_all(force=False)
                logging.info("后台热更新检查完成: updated=%s", res.get("updated"))
            except Exception as exc:
                logging.warning("后台热更新跳过（沿用本地缓存）: %s", exc)

        threading.Thread(target=_bg_sync, daemon=True).start()

    # 2. 安全启动内置 Web 服务（修复 pythonw.exe 与子线程信号导致的 8765 端口无法访问）
    web_server, _ = start_embedded_web_server(app, cfg.host, cfg.port)

    def _shutdown_web() -> None:
        web_server.should_exit = True

    # 3. 主线程运行 PySide6 透明置顶悬浮窗 + 右下角系统托盘
    try:
        code = launch_overlay_gui(
            config=cfg,
            repo=repo,
            router=router,
            hextech_plugin=hextech_plugin,
            vision_pipeline=vision_pipeline,
            web_url=f"http://127.0.0.1:{cfg.port}",
            on_quit=_shutdown_web,
        )
    finally:
        _shutdown_web()
    raise SystemExit(code)


if __name__ == "__main__":
    cli_desktop()
