from __future__ import annotations

import logging
from typing import Any

import httpx

from lol_helper.config import AppConfig
from lol_helper.core.models import (
    AugmentInfo,
    AugmentItemLift,
    ChampionInfo,
    CoreBuild,
    HeroAugmentStat,
    ItemInfo,
    Rarity,
)
from lol_helper.data.tagger import strip_html

logger = logging.getLogger(__name__)

CDRAGON_RARITY_MAP = {
    "kSilver": Rarity.SILVER,
    "kGold": Rarity.GOLD,
    "kPrismatic": Rarity.PRISMATIC,
    "silver": Rarity.SILVER,
    "gold": Rarity.GOLD,
    "prismatic": Rarity.PRISMATIC,
}


def _cdragon_icon_url(cdragon_base: str, raw_path: str) -> str:
    if not raw_path:
        return ""
    cleaned = raw_path.lstrip("/")
    prefix = "lol-game-data/assets/"
    if cleaned.lower().startswith(prefix):
        cleaned = cleaned[len(prefix) :]
    return f"{cdragon_base.rstrip('/')}/plugins/rcp-be-lol-game-data/global/default/{cleaned.lower()}"


class OfficialMetadataProvider:
    """拉取 Riot Data Dragon (zh_cn) 与 CommunityDragon (zh_cn) 官方权威静态数据。"""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def _get_json(self, client: httpx.Client, url: str) -> Any:
        resp = client.get(url)
        resp.raise_for_status()
        return resp.json()

    def fetch_latest_ddragon_version(self, client: httpx.Client) -> str:
        versions = self._get_json(
            client, f"{self.config.ddragon_base}/api/versions.json"
        )
        return str(versions[0])

    def fetch_champions_and_items(
        self, client: httpx.Client, version: str
    ) -> tuple[dict[str, ChampionInfo], dict[str, ItemInfo]]:
        base = f"{self.config.ddragon_base}/cdn/{version}"
        champ_raw = self._get_json(client, f"{base}/data/zh_CN/champion.json")["data"]
        item_raw = self._get_json(client, f"{base}/data/zh_CN/item.json")["data"]

        champions: dict[str, ChampionInfo] = {}
        for eng_id, info in champ_raw.items():
            num_id = str(info["key"])
            champions[num_id] = ChampionInfo(
                id=num_id,
                key=eng_id,
                name=info.get("name", eng_id),
                title=info.get("title", ""),
                tags=list(info.get("tags", [])),
                icon_url=f"{base}/img/champion/{eng_id}.png",
            )

        items: dict[str, ItemInfo] = {}
        for item_id, info in item_raw.items():
            tags = list(info.get("tags", []))
            items[str(item_id)] = ItemInfo(
                id=str(item_id),
                name=info.get("name", str(item_id)),
                gold_total=int(info.get("gold", {}).get("total", 0)),
                description=strip_html(info.get("plaintext") or info.get("description") or ""),
                tags=tags,
                icon_url=f"{base}/img/item/{item_id}.png",
                is_boots=("Boots" in tags),
            )

        return champions, items

    def fetch_augments(
        self, client: httpx.Client, active_augment_ids: set[str] | None = None
    ) -> dict[str, AugmentInfo]:
        cherry_url = (
            f"{self.config.cdragon_base}/plugins/rcp-be-lol-game-data/global/"
            "zh_cn/v1/cherry-augments.json"
        )
        cherry_list = self._get_json(client, cherry_url)

        # 尽量从 CommunityDragon arena/zh_cn.json 补齐完整中文效果描述
        arena_desc_by_name: dict[str, str] = {}
        arena_desc_by_api: dict[str, str] = {}
        try:
            arena_data = self._get_json(
                client, f"{self.config.cdragon_base}/cdragon/arena/zh_cn.json"
            )
            for entry in arena_data.get("augments", []):
                desc = strip_html(entry.get("desc") or "")
                if not desc:
                    continue
                if entry.get("name"):
                    arena_desc_by_name[str(entry["name"])] = desc
                api = (
                    str(entry.get("apiName", ""))
                    .replace("Cherry_", "")
                    .replace("ARAM_", "")
                    .replace("Kiwi_", "")
                )
                if api:
                    arena_desc_by_api[api] = desc
        except Exception as exc:
            logger.warning("拉取 CommunityDragon arena 描述失败（跳过，不影响核心）: %s", exc)

        augments: dict[str, AugmentInfo] = {}
        for entry in cherry_list:
            aug_id = str(entry.get("id", ""))
            if not aug_id:
                continue
            if active_augment_ids is not None and aug_id not in active_augment_ids:
                continue
            name = str(entry.get("nameTRA") or entry.get("simpleNameTRA") or aug_id)
            api_name = str(entry.get("augmentNameId") or "")
            short_api = (
                api_name.replace("ARAM_", "")
                .replace("Cherry_", "")
                .replace("Kiwi_", "")
            )
            desc = (
                strip_html(entry.get("summaryDescription") or "")
                or arena_desc_by_name.get(name, "")
                or arena_desc_by_api.get(short_api, "")
            )
            rarity = CDRAGON_RARITY_MAP.get(str(entry.get("rarity", "")), Rarity.SILVER)
            icon_path = entry.get("augmentLargeIconPath") or entry.get(
                "augmentSmallIconPath", ""
            )
            augments[aug_id] = AugmentInfo(
                id=aug_id,
                name=name,
                api_name=api_name,
                rarity=rarity,
                description=desc,
                icon_url=_cdragon_icon_url(self.config.cdragon_base, icon_path),
                display_tags=list(entry.get("augmentDisplayTags", [])),
            )

        return augments


class AramHexStatsProvider:
    """国服海克斯大乱斗开源统计适配器（czgreat/aramhex-data）。

    通过独立适配器隔离外部格式：未来若更换其他统计源，仅需替换本类即可。
    """

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def _get_json(self, client: httpx.Client, url: str) -> Any:
        resp = client.get(url)
        resp.raise_for_status()
        return resp.json()

    def fetch_latest_manifest(self, client: httpx.Client) -> dict[str, Any]:
        return self._get_json(client, f"{self.config.aramhex_base}/latest.json")

    def fetch_stats(
        self, client: httpx.Client, manifest: dict[str, Any]
    ) -> dict[str, Any]:
        patch_path = str(manifest.get("path", "")).strip("/")
        base = f"{self.config.aramhex_base}/{patch_path}"
        band = self.config.stats_band

        augments_raw = self._get_json(client, f"{base}/augments.json")

        if band in {"casual", "mid", "high", "top"}:
            heroes_url = f"{base}/bands/{band}/heroes.json"
            hero_aug_url = f"{base}/bands/{band}/hero_augments.json"
        else:
            heroes_url = f"{base}/heroes.json"
            hero_aug_url = f"{base}/hero_augments.json"

        heroes_raw = self._get_json(client, heroes_url)
        hero_aug_raw = self._get_json(client, hero_aug_url)
        core_builds_raw = self._get_json(client, f"{base}/core_builds.json")
        hero_aug_items_raw = self._get_json(client, f"{base}/hero_augment_items.json")

        hero_stats: dict[str, dict[str, Any]] = {}
        for hid, h in heroes_raw.items():
            games = int(h.get("games", 0))
            wins = int(h.get("wins", 0))
            wr = float(h.get("win_rate", wins / games if games else 0.5))
            hero_stats[str(hid)] = {
                "name": h.get("name", str(hid)),
                "games": games,
                "wins": wins,
                "win_rate": wr,
            }

        hero_augments: dict[str, dict[str, HeroAugmentStat]] = {}
        for hid, aug_map in hero_aug_raw.items():
            parsed_map: dict[str, HeroAugmentStat] = {}
            for aid, st in aug_map.items():
                games = int(st.get("games", 0))
                wins = int(st.get("wins", 0))
                wr = float(st.get("win_rate", wins / games if games else 0.5))
                parsed_map[str(aid)] = HeroAugmentStat(
                    augment_id=str(aid),
                    games=games,
                    wins=wins,
                    win_rate=wr,
                    low_sample=bool(st.get("low_sample", games < 30)),
                )
            hero_augments[str(hid)] = parsed_map

        core_builds: dict[str, list[CoreBuild]] = {}
        for hid, blist in core_builds_raw.items():
            core_builds[str(hid)] = [
                CoreBuild(
                    items=[str(i) for i in b.get("items", [])],
                    games=int(b.get("games", 0)),
                    wins=int(b.get("wins", 0)),
                    win_rate=float(b.get("win", 0.5)),
                    pick_rate=float(b.get("pick", 0.0)),
                )
                for b in blist
            ]

        hero_augment_items: dict[str, dict[str, list[AugmentItemLift]]] = {}
        for hid, aug_item_map in hero_aug_items_raw.items():
            parsed_aug: dict[str, list[AugmentItemLift]] = {}
            for aid, payload in aug_item_map.items():
                baseline = payload.get("baseline") or {}
                base_games = int(baseline.get("games", 0))
                base_wins = int(baseline.get("wins", 0))
                base_wr = base_wins / base_games if base_games else 0.5
                lifts: list[AugmentItemLift] = []
                for it in payload.get("items", []):
                    ig = int(it.get("games", 0))
                    iw = int(it.get("wins", 0))
                    if ig < 20:
                        continue
                    iwr = iw / ig
                    ctrl = it.get("control") or {}
                    cg = int(ctrl.get("games", 0))
                    cw = int(ctrl.get("wins", 0))
                    ctrl_wr = cw / cg if cg else base_wr
                    lifts.append(
                        AugmentItemLift(
                            item_id=str(it.get("item", "")),
                            name=str(it.get("name", "")),
                            games=ig,
                            wins=iw,
                            win_rate=round(iwr, 4),
                            delta_win_rate=round(iwr - ctrl_wr, 4),
                        )
                    )
                lifts.sort(key=lambda x: (x.delta_win_rate, x.win_rate), reverse=True)
                if lifts:
                    parsed_aug[str(aid)] = lifts[:6]
            hero_augment_items[str(hid)] = parsed_aug

        return {
            "patch": manifest.get("patch", ""),
            "snapshot_at": manifest.get("snapshot_at", ""),
            "matches": int(manifest.get("matches", 0)),
            "band": band,
            "active_augments": augments_raw,
            "hero_stats": hero_stats,
            "hero_augments": hero_augments,
            "core_builds": core_builds,
            "hero_augment_items": hero_augment_items,
        }
