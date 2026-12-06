from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from lol_helper.core.models import GameModeType, LiveGameSnapshot


class ModePlugin(ABC):
    """模式插件抽象基类：统一接入双模式路由器。"""

    mode_type: GameModeType
    display_name: str
    enabled: bool = True

    @abstractmethod
    def on_snapshot(self, snapshot: LiveGameSnapshot) -> dict[str, Any]:
        """接收最新客户端状态并返回前端可渲染的视图状态。"""

    @abstractmethod
    def get_status(self) -> dict[str, Any]:
        """返回插件当前元信息与状态。"""
