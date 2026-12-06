from __future__ import annotations

import argparse
import logging

import uvicorn

from lol_helper.config import load_config
from lol_helper.data.updater import DataRepository
from lol_helper.web.app import create_app


def cli() -> None:
    parser = argparse.ArgumentParser(description="LOL 双模式实时助手")
    parser.add_argument(
        "--host",
        default=None,
        help="监听地址（默认 127.0.0.1；设 0.0.0.0 可供手机/iPad 副屏访问）",
    )
    parser.add_argument("--port", type=int, default=None, help="监听端口（默认 8765）")
    parser.add_argument(
        "--no-sync", action="store_true", help="启动时跳过热更新检查，直接使用本地缓存"
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
    # 屏蔽 httpx 轮询 2999/LCU 时的常规 404/请求刷屏，仅保留清晰的中文状态日志
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    cfg = load_config()
    if args.host:
        cfg.host = args.host
    if args.port:
        cfg.port = args.port

    repo = DataRepository(cfg)
    if not args.no_sync:
        try:
            res = repo.sync_all(force=False)
            logging.info("热更新检查完成: updated=%s", res.get("updated"))
        except Exception as exc:
            logging.warning("远端热更新检查失败，将回退本地缓存: %s", exc)

    app = create_app(cfg)
    # 启动时做一次 LCU 诊断探测并输出清晰中文提示
    app.state.router.lcu.connect()
    logging.info("客户端连接状态: %s", app.state.router.lcu.last_status)
    logging.info("LOL 实时助手已启动：http://%s:%d", cfg.host, cfg.port)
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="warning")


if __name__ == "__main__":
    cli()
