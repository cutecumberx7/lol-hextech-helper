from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resolve_bundle_root() -> Path:
    """兼容源码运行与 PyInstaller 独立 .exe（sys._MEIPASS）的资源根目录。"""
    if _is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent.parent


def resolve_package_resource(rel_path: str) -> Path:
    if _is_frozen():
        cand = resolve_bundle_root() / "lol_helper" / rel_path
        if cand.exists():
            return cand
    return Path(__file__).resolve().parent / rel_path


PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = resolve_bundle_root()
SEEDS_DIR = resolve_package_resource("data/seeds")
STATIC_WEB_DIR = resolve_package_resource("web/static")


def default_data_cache_dir() -> Path:
    env_dir = os.getenv("LOL_HELPER_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    if _is_frozen():
        # .exe 模式下把可写数据目录放在 exe 同级 data_cache，首次启动自动从内置包拷贝初始缓存
        writable_dir = Path(sys.executable).resolve().parent / "data_cache"
        bundled_cache = resolve_bundle_root() / "data_cache"
        if not (writable_dir / "manifest.json").exists() and bundled_cache.exists():
            try:
                shutil.copytree(bundled_cache, writable_dir, dirs_exist_ok=True)
            except Exception:
                pass
        return writable_dir
    return PROJECT_ROOT / "data_cache"


@dataclass(slots=True)
class AppConfig:
    data_dir: Path = field(default_factory=default_data_cache_dir)
    seeds_dir: Path = SEEDS_DIR
    static_dir: Path = STATIC_WEB_DIR
    host: str = field(default_factory=lambda: os.getenv("LOL_HELPER_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(os.getenv("LOL_HELPER_PORT", "8765")))

    ddragon_base: str = field(
        default_factory=lambda: os.getenv(
            "LOL_DDRAGON_BASE", "https://ddragon.leagueoflegends.com"
        )
    )
    cdragon_base: str = field(
        default_factory=lambda: os.getenv(
            "LOL_CDRAGON_BASE", "https://raw.communitydragon.org/latest"
        )
    )
    aramhex_base: str = field(
        default_factory=lambda: os.getenv(
            "LOL_ARAMHEX_BASE",
            "https://raw.githubusercontent.com/czgreat/aramhex-data/main",
        )
    )
    remote_manifest_url: str | None = field(
        default_factory=lambda: os.getenv("LOL_REMOTE_MANIFEST_URL")
    )

    lockfile_path: str | None = field(
        default_factory=lambda: os.getenv("LOL_LOCKFILE_PATH")
    )
    cn_lockfile_candidates: tuple[str, ...] = (
        r"C:\WeGameApps\英雄联盟\LeagueClient\lockfile",
        r"D:\WeGameApps\英雄联盟\LeagueClient\lockfile",
        r"E:\WeGameApps\英雄联盟\LeagueClient\lockfile",
        r"C:\Program Files\Tencent\WeGameApps\英雄联盟\LeagueClient\lockfile",
        r"D:\Program Files\Tencent\WeGameApps\英雄联盟\LeagueClient\lockfile",
        r"C:\Riot Games\League of Legends\lockfile",
    )

    live_client_url: str = "https://127.0.0.1:2999/liveclientdata/allgamedata"
    http_timeout: float = 20.0
    stats_band: str = field(
        default_factory=lambda: os.getenv("LOL_STATS_BAND", "all")
    )


def load_config() -> AppConfig:
    cfg = AppConfig()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    return cfg
