from __future__ import annotations

from typing import Any

from lol_helper.core.models import (
    GameModeType,
    GamePhase,
    LiveGameSnapshot,
    OfferEvaluation,
)
from lol_helper.data.updater import DataRepository
from lol_helper.modes.base import ModePlugin
from lol_helper.modes.hextech_aram.engine import HextechAramEngine


class HextechAramPlugin(ModePlugin):
    """【模块二】海克斯大乱斗实时助手插件（含对局生命周期状态机）。"""

    mode_type = GameModeType.HEXTECH_ARAM
    display_name = "海克斯大乱斗实时助手"
    enabled = True

    def __init__(self, repo: DataRepository) -> None:
        self.repo = repo
        self.engine = HextechAramEngine(repo)
        self.active_champion_id: str | None = None
        self.last_offer: OfferEvaluation | None = None

    def reset_match_state(self) -> None:
        self.active_champion_id = None
        self.last_offer = None

    def set_last_offer(self, evaluation: OfferEvaluation | None) -> None:
        self.last_offer = evaluation

    def on_snapshot(self, snapshot: LiveGameSnapshot) -> dict[str, Any]:
        # 对局结束或切回大厅时自动清空上一局状态
        if snapshot.phase in {GamePhase.NONE, GamePhase.LOBBY, GamePhase.END_OF_GAME}:
            self.reset_match_state()
            return {
                "mode": self.mode_type.value,
                "phase": snapshot.phase.value,
                "message": "等待选人或进入海克斯大乱斗对局...",
                "plan": None,
                "last_offer": None,
            }

        if not snapshot.champion_id:
            return {
                "mode": self.mode_type.value,
                "phase": snapshot.phase.value,
                "message": "选人中，等待锁定英雄...",
                "plan": None,
                "last_offer": None,
            }

        # 换英雄 / 开启新局时自动清理旧弹窗评估
        if self.active_champion_id and self.active_champion_id != snapshot.champion_id:
            self.last_offer = None
        self.active_champion_id = snapshot.champion_id

        plan = self.engine.build_next_plan(
            champion_id=snapshot.champion_id,
            selected_augment_ids=snapshot.selected_augment_ids,
            enemy_champion_ids=snapshot.enemy_champion_ids,
            owned_item_ids=snapshot.owned_item_ids,
            bench_champion_ids=snapshot.bench_champion_ids,
        )
        return {
            "mode": self.mode_type.value,
            "phase": snapshot.phase.value,
            "level": snapshot.level,
            "game_time": snapshot.game_time,
            "owned_item_ids": snapshot.owned_item_ids,
            "plan": plan.model_dump(),
            "last_offer": self.last_offer.model_dump() if self.last_offer else None,
        }

    def get_status(self) -> dict[str, Any]:
        return {
            "mode": self.mode_type.value,
            "display_name": self.display_name,
            "enabled": self.enabled,
            "status": "active",
            "augments_loaded": len(self.repo.augments),
        }
