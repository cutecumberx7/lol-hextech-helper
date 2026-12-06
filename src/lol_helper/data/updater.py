from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from lol_helper.config import AppConfig, load_config
from lol_helper.core.models import (
    AugmentInfo,
    AugmentItemLift,
    ChampionInfo,
    CoreBuild,
    FunBuildSpec,
    HeroAugmentStat,
    ItemInfo,
    Rarity,
    SynergyRule,
)
from lol_helper.data.providers import (
    AramHexStatsProvider,
    OfficialMetadataProvider,
)
from lol_helper.data.tagger import incremental_tag_diff

logger = logging.getLogger(__name__)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_json(path: Path, payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return _sha256_bytes(raw)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


class DataRepository:
    """内存热加载的数据仓库（程序与数据彻底解耦，免打包热更新）。"""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.manifest: dict[str, Any] = {}
        self.champions: dict[str, ChampionInfo] = {}
        self.items: dict[str, ItemInfo] = {}
        self.augments: dict[str, AugmentInfo] = {}
        self.hero_augments: dict[str, dict[str, HeroAugmentStat]] = {}
        self.core_builds: dict[str, list[CoreBuild]] = {}
        self.hero_augment_items: dict[str, dict[str, list[AugmentItemLift]]] = {}
        self.synergy_rules: list[SynergyRule] = []
        self.fun_builds: list[FunBuildSpec] = []
        self._load_seeds()

    def _load_seeds(self) -> None:
        synergy_path = self.config.seeds_dir / "synergy_rules.json"
        fun_path = self.config.seeds_dir / "fun_builds.json"
        if synergy_path.exists():
            self.synergy_rules = [
                SynergyRule.model_validate(x) for x in _read_json(synergy_path)
            ]
        if fun_path.exists():
            self.fun_builds = [
                FunBuildSpec.model_validate(x) for x in _read_json(fun_path)
            ]

    @property
    def manifest_path(self) -> Path:
        return self.config.data_dir / "manifest.json"

    @property
    def is_loaded(self) -> bool:
        return bool(self.champions and self.augments)

    def has_local_cache(self) -> bool:
        return (
            self.manifest_path.exists()
            and (self.config.data_dir / "champions.json").exists()
            and (self.config.data_dir / "augments.json").exists()
        )

    def load_from_disk(self) -> bool:
        if not self.has_local_cache():
            return False

        self.manifest = _read_json(self.manifest_path)
        self.champions = {
            k: ChampionInfo.model_validate(v)
            for k, v in _read_json(self.config.data_dir / "champions.json").items()
        }
        self.items = {
            k: ItemInfo.model_validate(v)
            for k, v in _read_json(self.config.data_dir / "items.json").items()
        }
        self.augments = {
            k: AugmentInfo.model_validate(v)
            for k, v in _read_json(self.config.data_dir / "augments.json").items()
        }
        raw_ha = _read_json(self.config.data_dir / "hero_augments.json")
        self.hero_augments = {
            hid: {
                aid: HeroAugmentStat.model_validate(st) for aid, st in aug_map.items()
            }
            for hid, aug_map in raw_ha.items()
        }
        raw_cb = _read_json(self.config.data_dir / "core_builds.json")
        self.core_builds = {
            hid: [CoreBuild.model_validate(b) for b in blist]
            for hid, blist in raw_cb.items()
        }
        raw_hai = _read_json(self.config.data_dir / "hero_augment_items.json")
        self.hero_augment_items = {
            hid: {
                aid: [AugmentItemLift.model_validate(it) for it in ilist]
                for aid, ilist in amap.items()
            }
            for hid, amap in raw_hai.items()
        }
        self._load_seeds()
        return True

    def sync_all(self, force: bool = False) -> dict[str, Any]:
        """执行一次完整的免打包热更新检查与数据构建。

        流程：
        1. 检查远端版本/快照哈希是否变化（未变化且本地有缓存时直接跳过，秒开）；
        2. 拉取 Data Dragon + CommunityDragon + aramhex-data；
        3. 仅对大版本新增的海克斯执行增量标签打标（已有标签自动复用）；
        4. 原子写入本地 data_cache/ 与 manifest.json，并在内存热重载。
        """
        official = OfficialMetadataProvider(self.config)
        stats_provider = AramHexStatsProvider(self.config)

        headers = {"User-Agent": "lol-hextech-helper/0.1"}
        with httpx.Client(timeout=self.config.http_timeout, headers=headers) as client:
            dd_version = official.fetch_latest_ddragon_version(client)
            ah_manifest = stats_provider.fetch_latest_manifest(client)
            remote_sig = (
                f"{dd_version}|{ah_manifest.get('patch')}|"
                f"{ah_manifest.get('seq')}|{self.config.stats_band}"
            )

            if not force and self.has_local_cache():
                local_manifest = _read_json(self.manifest_path)
                if local_manifest.get("source_signature") == remote_sig:
                    self.load_from_disk()
                    return {
                        "updated": False,
                        "reason": "already_up_to_date",
                        "manifest": self.manifest,
                    }

            logger.info("检测到新版本数据 (%s)，开始同步...", remote_sig)
            stats_bundle = stats_provider.fetch_stats(client, ah_manifest)
            active_aug_raw: dict[str, dict[str, Any]] = stats_bundle["active_augments"]
            active_ids = set(active_aug_raw.keys())

            champions, items = official.fetch_champions_and_items(client, dd_version)
            augments = official.fetch_augments(client, active_augment_ids=active_ids)

            # 补全可能未出现在 CDragon 中的兜底海克斯条目，并统一稀有度
            for aid, info in active_aug_raw.items():
                rar_str = str(info.get("rarity", "silver")).lower()
                rar = (
                    Rarity(rar_str)
                    if rar_str in {"silver", "gold", "prismatic"}
                    else Rarity.SILVER
                )
                if aid not in augments:
                    augments[aid] = AugmentInfo(
                        id=aid,
                        name=str(info.get("name", aid)),
                        rarity=rar,
                    )
                else:
                    augments[aid].rarity = rar
                    if info.get("name"):
                        augments[aid].name = str(info["name"])

            # 合并英雄胜率与场次
            for hid, hst in stats_bundle["hero_stats"].items():
                if hid in champions:
                    champions[hid].games = hst["games"]
                    champions[hid].win_rate = hst["win_rate"]

            # 增量机制标签打标（已有海克斯零开销复用，大版本新增时自动 diff）
            tags_path = self.config.data_dir / "augment_tags.json"
            existing_tags: dict[str, list[str]] = (
                _read_json(tags_path) if tags_path.exists() else {}
            )
            updated_tags, newly_tagged = incremental_tag_diff(augments, existing_tags)
            for aid, aug in augments.items():
                aug.mechanism_tags = updated_tags.get(aid, ["通用强化"])

            # 落盘并计算 SHA-256 清单
            files_sha: dict[str, str] = {}
            files_sha["champions.json"] = _write_json(
                self.config.data_dir / "champions.json",
                {k: v.model_dump() for k, v in champions.items()},
            )
            files_sha["items.json"] = _write_json(
                self.config.data_dir / "items.json",
                {k: v.model_dump() for k, v in items.items()},
            )
            files_sha["augments.json"] = _write_json(
                self.config.data_dir / "augments.json",
                {k: v.model_dump() for k, v in augments.items()},
            )
            files_sha["augment_tags.json"] = _write_json(tags_path, updated_tags)
            files_sha["hero_augments.json"] = _write_json(
                self.config.data_dir / "hero_augments.json",
                {
                    hid: {aid: st.model_dump() for aid, st in amap.items()}
                    for hid, amap in stats_bundle["hero_augments"].items()
                },
            )
            files_sha["core_builds.json"] = _write_json(
                self.config.data_dir / "core_builds.json",
                {
                    hid: [b.model_dump() for b in blist]
                    for hid, blist in stats_bundle["core_builds"].items()
                },
            )
            files_sha["hero_augment_items.json"] = _write_json(
                self.config.data_dir / "hero_augment_items.json",
                {
                    hid: {
                        aid: [it.model_dump() for it in ilist]
                        for aid, ilist in amap.items()
                    }
                    for hid, amap in stats_bundle["hero_augment_items"].items()
                },
            )

            manifest = {
                "schema_version": 1,
                "source_signature": remote_sig,
                "ddragon_version": dd_version,
                "stats_patch": stats_bundle["patch"],
                "stats_snapshot_at": stats_bundle["snapshot_at"],
                "stats_matches": stats_bundle["matches"],
                "stats_band": stats_bundle["band"],
                "champions_count": len(champions),
                "augments_count": len(augments),
                "items_count": len(items),
                "newly_tagged_count": len(newly_tagged),
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "files": files_sha,
            }
            _write_json(self.manifest_path, manifest)

        self.load_from_disk()
        return {
            "updated": True,
            "newly_tagged_count": len(newly_tagged),
            "manifest": self.manifest,
        }


def cli_sync() -> None:
    logging.basicConfig(
        level=logging.INFO, format="[%(levelname)s] %(message)s"
    )
    cfg = load_config()
    repo = DataRepository(cfg)
    result = repo.sync_all(force=False)
    m = result["manifest"]
    print(
        f"数据同步完成 (updated={result['updated']}): "
        f"版本={m.get('ddragon_version')} / 统计版本={m.get('stats_patch')} "
        f"(样本量 {m.get('stats_matches', 0):,} 场) | "
        f"英雄={m.get('champions_count')} 海克斯={m.get('augments_count')} "
        f"装备={m.get('items_count')}"
    )


if __name__ == "__main__":
    cli_sync()
