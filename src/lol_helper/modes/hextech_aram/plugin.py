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
    """【模块二】海克斯大乱斗实时助手插件（含对局生命周期与高性能状态签名缓存）。"""

    mode_type = GameModeType.HEXTECH_ARAM
    display_name = "海克斯大乱斗实时助手"
    enabled = True

    def __init__(self, repo: DataRepository) -> None:
        self.repo = repo
        self.engine = HextechAramEngine(repo)
        self.active_champion_id: str | None = None
        self.last_offer: OfferEvaluation | None = None
        self._cached_sig: tuple[Any, ...] | None = None
        self._cached_plan_dump: dict[str, Any] | None = None
        self._plan_version: int = 0

    def reset_match_state(self) -> None:
        self.active_champion_id = None
        self.last_offer = None
        self._cached_sig = None
        self._cached_plan_dump = None

    def set_last_offer(self, evaluation: OfferEvaluation | None) -> None:
        self.last_offer = evaluation

    def on_snapshot(self, snapshot: LiveGameSnapshot) -> dict[str, Any]:
        if snapshot.phase in {GamePhase.NONE, GamePhase.LOBBY, GamePhase.END_OF_GAME}:
            self.reset_match_state()
            return {
                "mode": self.mode_type.value,
                "phase": snapshot.phase.value,
                "message": "等待选人或进入海克斯大乱斗对局...",
                "plan": None,
                "plan_version": self._plan_version,
                "last_offer": None,
            }

        if not snapshot.champion_id:
            return {
                "mode": self.mode_type.value,
                "phase": snapshot.phase.value,
                "message": "选人中，等待锁定英雄...",
                "plan": None,
                "plan_version": self._plan_version,
                "last_offer": None,
            }

        if self.active_champion_id and self.active_champion_id != snapshot.champion_id:
            self.last_offer = None
        self.active_champion_id = snapshot.champion_id

        # 关键性能优化：只有英雄 / 已选海克斯 / 目标娱乐流派 / 敌方阵容 / 已买装备 / 备选池变化时才重算！
        sig = (
            snapshot.champion_id,
            tuple(snapshot.selected_augment_ids),
            snapshot.target_fun_build_id,
            tuple(snapshot.enemy_champion_ids),
            tuple(snapshot.owned_item_ids),
            tuple(snapshot.bench_champion_ids),
        )
        if sig != self._cached_sig or self._cached_plan_dump is None:
            plan = self.engine.build_next_plan(
                champion_id=snapshot.champion_id,
                selected_augment_ids=snapshot.selected_augment_ids,
                enemy_champion_ids=snapshot.enemy_champion_ids,
                owned_item_ids=snapshot.owned_item_ids,
                bench_champion_ids=snapshot.bench_champion_ids,
                target_fun_build_id=snapshot.target_fun_build_id,
            )
            self._cached_sig = sig
            self._cached_plan_dump = plan.model_dump()
            self._plan_version += 1

        return {
            "mode": self.mode_type.value,
            "phase": snapshot.phase.value,
            "level": snapshot.level,
            "game_time": snapshot.game_time,
            "owned_item_ids": snapshot.owned_item_ids,
            "plan": self._cached_plan_dump,
            "plan_version": self._plan_version,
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
