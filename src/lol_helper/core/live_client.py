from __future__ import annotations

from typing import Any

import httpx

from lol_helper.config import AppConfig
from lol_helper.core.lcu_client import classify_game_mode
from lol_helper.core.models import ChampionInfo, GamePhase, LiveGameSnapshot


def _player_identities(obj: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    for field in ("riotId", "summonerName", "riotIdGameName"):
        val = str(obj.get(field) or "").strip()
        if val:
            ids.add(val)
            if "#" in val:
                ids.add(val.split("#", 1)[0])
    return ids


class LiveClientReader:
    """官方局内只读接口读取器 (https://127.0.0.1:2999/liveclientdata/allgamedata)。"""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.last_status: str = "等待进入游戏对局 (2999)"

    def fetch_raw(self) -> dict[str, Any] | None:
        try:
            with httpx.Client(verify=False, trust_env=False, timeout=1.2) as client:
                resp = client.get(self.config.live_client_url)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict):
                        self.last_status = "已连接局内 2999 实时数据"
                        return data
                elif resp.status_code == 404:
                    # 加载界面或刚进房间时 2999 返回 404 属于正常现象，静默回退到 LCU
                    self.last_status = "对局加载中 (2999 尚未就绪，自动使用 LCU 数据)"
        except Exception:
            self.last_status = "未在局内对局中 (2999 未开启)"
        return None

    def build_snapshot(
        self,
        raw: dict[str, Any],
        champions_by_id: dict[str, ChampionInfo],
    ) -> LiveGameSnapshot:
        name_to_id: dict[str, str] = {}
        key_to_id: dict[str, str] = {}
        for cid, info in champions_by_id.items():
            if info.name:
                name_to_id[info.name] = cid
            if info.title:
                name_to_id[info.title] = cid
            if info.key:
                key_to_id[info.key.lower()] = cid

        def resolve_champ_id(player: dict[str, Any]) -> str | None:
            raw_name = str(player.get("rawChampionName", ""))
            if raw_name:
                tail = raw_name.split("_")[-1].lower()
                if tail in key_to_id:
                    return key_to_id[tail]
            cname = str(player.get("championName", "")).strip()
            return name_to_id.get(cname)

        active = raw.get("activePlayer") or {}
        active_ids = _player_identities(active)
        level = int(active.get("level", 3))

        all_players = raw.get("allPlayers") or []
        my_team = ""
        my_player: dict[str, Any] | None = None
        for p in all_players:
            if active_ids and (active_ids & _player_identities(p)):
                my_player = p
                my_team = str(p.get("team", ""))
                break

        ally_ids: list[str] = []
        enemy_ids: list[str] = []
        for p in all_players:
            cid = resolve_champ_id(p)
            if not cid:
                continue
            if my_team and str(p.get("team", "")) == my_team:
                ally_ids.append(cid)
            elif my_team:
                enemy_ids.append(cid)

        my_champ_id = resolve_champ_id(my_player) if my_player else None
        my_champ_name = (
            champions_by_id[my_champ_id].name
            if my_champ_id and my_champ_id in champions_by_id
            else str((my_player or {}).get("championName", ""))
        )
        owned_items = [
            str(it.get("itemID"))
            for it in (my_player or {}).get("items", [])
            if it.get("itemID")
        ]

        game_data = raw.get("gameData") or {}
        raw_mode = str(game_data.get("gameMode", ""))
        game_time = float(game_data.get("gameTime", 0.0))

        return LiveGameSnapshot(
            phase=GamePhase.IN_PROGRESS,
            mode=classify_game_mode(raw_mode),
            raw_game_mode=raw_mode,
            champion_id=my_champ_id,
            champion_name=my_champ_name,
            ally_champion_ids=ally_ids,
            enemy_champion_ids=enemy_ids,
            owned_item_ids=owned_items,
            level=level,
            game_time=game_time,
            source="live_client_2999",
        )
