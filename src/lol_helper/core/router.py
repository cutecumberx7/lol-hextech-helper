from __future__ import annotations

import logging
import threading
import time
from typing import Any

from lol_helper.config import AppConfig
from lol_helper.core.lcu_client import LcuClient, classify_game_mode
from lol_helper.core.live_client import LiveClientReader
from lol_helper.core.models import GameModeType, GamePhase, LiveGameSnapshot
from lol_helper.data.updater import DataRepository
from lol_helper.modes.base import ModePlugin

logger = logging.getLogger(__name__)


class ModeRouter:
    """双模式路由器：根据游戏阶段与模式自动分流到经典模式（空壳）或海克斯大乱斗。"""

    def __init__(
        self,
        config: AppConfig,
        repo: DataRepository,
        plugins: dict[GameModeType, ModePlugin],
    ) -> None:
        self.config = config
        self.repo = repo
        self.plugins = plugins
        self.lcu = LcuClient(config)
        self.live = LiveClientReader(config)
        self.last_snapshot = LiveGameSnapshot()
        self._last_log_sig: str = ""
        self._poll_lock = threading.Lock()
        self._last_poll_ts: float = 0.0

    def _log_state_change(self, snap: LiveGameSnapshot) -> None:
        sig = f"{snap.source}|{snap.phase.value}|{snap.mode.value}|{snap.champion_id}"
        if sig != self._last_log_sig:
            self._last_log_sig = sig
            logger.info(
                "对局状态更新 -> 来源=%s | 阶段=%s | 模式=%s(%s) | 英雄=%s(%s)",
                snap.source,
                snap.phase.value,
                snap.mode.value,
                snap.raw_game_mode or "-",
                snap.champion_name or "未锁定",
                snap.champion_id or "-",
            )

    def get_diagnostics(self) -> dict[str, Any]:
        return {
            "lcu_connected": self.lcu.connected,
            "lcu_status": self.lcu.last_status,
            "live_2999_url": self.config.live_client_url,
            "last_snapshot": self.last_snapshot.model_dump(),
        }

    def poll_once(self) -> LiveGameSnapshot:
        """线程安全轮询（带 0.6s 防重合并，悬浮窗与网页版同时开时绝不并发冲突）。"""
        with self._poll_lock:
            now = time.monotonic()
            if now - self._last_poll_ts < 0.6:
                return self.last_snapshot
            self._last_poll_ts = now
            return self._poll_unlocked()

    def _poll_unlocked(self) -> LiveGameSnapshot:
        # 1. 优先探测局内 2999 接口（进泉水后最直接、含实时装备与属性）
        raw_live = self.live.fetch_raw()
        if raw_live is not None:
            snap = self.live.build_snapshot(raw_live, self.repo.champions)
            is_same_match = (
                snap.champion_id == self.last_snapshot.champion_id
                and snap.game_time + 5.0 >= self.last_snapshot.game_time
            )
            if is_same_match:
                snap.selected_augment_ids = list(self.last_snapshot.selected_augment_ids)
                snap.target_fun_build_id = self.last_snapshot.target_fun_build_id
            self.last_snapshot = snap
            self._log_state_change(snap)
            return snap

        # 2. 否则探测 LCU 客户端（大厅 / 选人阶段 / 加载界面）
        phase = self.lcu.get_gameflow_phase()
        if phase == GamePhase.NONE:
            self.last_snapshot = LiveGameSnapshot(phase=GamePhase.NONE, source="idle")
            self._log_state_change(self.last_snapshot)
            return self.last_snapshot

        session = self.lcu.get_gameflow_session() or {}
        game_data = session.get("gameData") or {}
        queue = game_data.get("queue") or {}
        raw_mode = str(queue.get("gameMode") or "")
        queue_id = queue.get("id")
        mode = classify_game_mode(raw_mode, queue_id=queue_id)

        champ_id: str | None = None
        champ_name = ""
        allies: list[str] = []
        enemies: list[str] = []
        bench: list[str] = []

        if phase == GamePhase.CHAMP_SELECT:
            cs = self.lcu.get_champ_select_state() or {}
            champ_id = cs.get("champion_id")
            allies = cs.get("ally_champion_ids", [])
            bench = cs.get("bench_champion_ids", [])
        elif phase == GamePhase.IN_PROGRESS:
            # 2999 在加载界面返回 404 时，无缝从 LCU gameflow session 读取己方英雄和双方阵容！
            in_prog = self.lcu.extract_in_progress_from_session(session) or {}
            champ_id = in_prog.get("champion_id")
            allies = in_prog.get("ally_champion_ids", [])
            enemies = in_prog.get("enemy_champion_ids", [])

        if champ_id and champ_id in self.repo.champions:
            champ_name = self.repo.champions[champ_id].name

        snap = LiveGameSnapshot(
            phase=phase,
            mode=mode,
            raw_game_mode=f"{raw_mode}#{queue_id}" if queue_id else raw_mode,
            champion_id=champ_id,
            champion_name=champ_name,
            bench_champion_ids=bench,
            ally_champion_ids=allies,
            enemy_champion_ids=enemies,
            source="lcu",
        )
        if champ_id and champ_id == self.last_snapshot.champion_id:
            snap.selected_augment_ids = list(self.last_snapshot.selected_augment_ids)
            snap.target_fun_build_id = self.last_snapshot.target_fun_build_id
        self.last_snapshot = snap
        self._log_state_change(snap)
        return snap

    def dispatch(self, snapshot: LiveGameSnapshot | None = None) -> dict[str, Any]:
        snap = snapshot or self.last_snapshot
        plugin = self.plugins.get(snap.mode)
        if plugin is None:
            return {
                "mode": snap.mode.value,
                "phase": snap.phase.value,
                "active_plugin": None,
                "diagnostics": self.get_diagnostics(),
                "plugins": [p.get_status() for p in self.plugins.values()],
            }
        return {
            "mode": snap.mode.value,
            "phase": snap.phase.value,
            "active_plugin": plugin.display_name,
            "data": plugin.on_snapshot(snap),
            "diagnostics": self.get_diagnostics(),
            "plugins": [p.get_status() for p in self.plugins.values()],
        }
