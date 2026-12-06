from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parent.parent
SEEDS_DIR = PACKAGE_DIR / "data" / "seeds"


def default_data_cache_dir() -> Path:
    env_dir = os.getenv("LOL_HELPER_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return PROJECT_ROOT / "data_cache"


@dataclass(slots=True)
class AppConfig:
    data_dir: Path = field(default_factory=default_data_cache_dir)
    seeds_dir: Path = SEEDS_DIR
    host: str = field(default_factory=lambda: os.getenv("LOL_HELPER_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(os.getenv("LOL_HELPER_PORT", "8765")))

    # 官方与开源社区数据源（可通过环境变量覆盖为国内镜像/自建 R2）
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
    # 未来可配置你自己的云端数据包 manifest.json，实现免打包一键热更新
    remote_manifest_url: str | None = field(
        default_factory=lambda: os.getenv("LOL_REMOTE_MANIFEST_URL")
    )

    # 国服常见 WeGame / 英雄联盟客户端 lockfile 探测路径（支持手动覆盖）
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
    # 默认选用的国服统计分段：all / casual / mid / high / top
    stats_band: str = field(
        default_factory=lambda: os.getenv("LOL_STATS_BAND", "all")
    )


def load_config() -> AppConfig:
    cfg = AppConfig()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    return cfg
