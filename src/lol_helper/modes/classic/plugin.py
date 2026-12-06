from __future__ import annotations

from typing import Any

from lol_helper.core.models import GameModeType, LiveGameSnapshot
from lol_helper.modes.base import ModePlugin


class ClassicModePlugin(ModePlugin):
    """【模块一】匹配 / 排位等经典模式助手（当前留空占位，后续直接扩展）。"""

    mode_type = GameModeType.CLASSIC
    display_name = "经典模式助手（匹配/排位）"
    enabled = False

    def on_snapshot(self, snapshot: LiveGameSnapshot) -> dict[str, Any]:
        return {
            "mode": self.mode_type.value,
            "display_name": self.display_name,
            "enabled": self.enabled,
            "message": "经典模式助手已预留架构插槽，当前版本暂未启用。",
            "phase": snapshot.phase.value,
            "champion_name": snapshot.champion_name,
        }

    def get_status(self) -> dict[str, Any]:
        return {
            "mode": self.mode_type.value,
            "display_name": self.display_name,
            "enabled": self.enabled,
            "status": "placeholder",
        }
