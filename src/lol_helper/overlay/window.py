from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable

from lol_helper.config import AppConfig, load_config
from lol_helper.core.models import GameModeType
from lol_helper.core.router import ModeRouter
from lol_helper.data.updater import DataRepository
from lol_helper.modes.classic.plugin import ClassicModePlugin
from lol_helper.modes.hextech_aram.plugin import HextechAramPlugin
from lol_helper.modes.hextech_aram.vision.pipeline import AugmentVisionPipeline

if sys.platform == "win32":
    import ctypes.wintypes  # noqa: F401

logger = logging.getLogger(__name__)

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_NOREPEAT = 0x4000
VK_F8 = 0x77
VK_F9 = 0x78
VK_LBUTTON = 0x01
SM_CXSCREEN = 0
SM_CYSCREEN = 1
HOTKEY_TOGGLE_ID = 1001
HOTKEY_SCAN_ID = 1002


def _register_win_hotkeys(hwnd: int) -> bool:
    """注册 Alt+F8 / Alt+F9 组合热键（绝不与 LOL 原生单键 F8/F9 冲突，防误触展开）。"""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        mods = MOD_ALT | MOD_NOREPEAT
        ok1 = bool(user32.RegisterHotKey(hwnd, HOTKEY_TOGGLE_ID, mods, VK_F8))
        ok2 = bool(user32.RegisterHotKey(hwnd, HOTKEY_SCAN_ID, mods, VK_F9))
        return ok1 or ok2
    except Exception as exc:
        logger.warning("注册热键失败: %s", exc)
        return False


def _get_win_cursor_and_lbutton() -> tuple[int, int, int, int, bool] | None:
    """只读 Windows 鼠标坐标与左键状态（无全局钩子、无内存读取，仅在三选一弹窗期间运行）。"""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        pt = ctypes.wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return None
        pressed = bool(user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
        sw = int(user32.GetSystemMetrics(SM_CXSCREEN))
        sh = int(user32.GetSystemMetrics(SM_CYSCREEN))
        return int(pt.x), int(pt.y), sw, sh, pressed
    except Exception:
        return None


def _unregister_win_hotkeys(hwnd: int) -> None:
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        user32.UnregisterHotKey(hwnd, HOTKEY_TOGGLE_ID)
        user32.UnregisterHotKey(hwnd, HOTKEY_SCAN_ID)
    except Exception:
        pass


def _extract_win_hotkey_id(message: Any) -> int | None:
    """安全解析 Windows WM_HOTKEY 的 wParam，避免 PySide6 64 位指针转换闪退。"""
    if sys.platform != "win32":
        return None
    try:
        addr = int(message)
        msg = ctypes.wintypes.MSG.from_address(addr)
        if msg.message == WM_HOTKEY:
            return int(msg.wParam)
    except Exception:
        return None
    return None


def _tier_colors(tier: str) -> tuple[str, str]:
    mapping = {
        "S+": ("#ef4444", "#ffffff"),
        "S": ("#d97706", "#fffbeb"),
        "A": ("#0d9488", "#ecfeff"),
        "B": ("#475569", "#e2e8f0"),
        "C": ("#7f1d1d", "#fecaca"),
    }
    return mapping.get(tier, ("#334155", "#e2e8f0"))


def launch_overlay_gui(
    config: AppConfig,
    repo: DataRepository,
    router: ModeRouter,
    hextech_plugin: HextechAramPlugin,
    vision_pipeline: AugmentVisionPipeline,
    web_url: str = "http://127.0.0.1:8765",
    on_quit: Callable[[], None] | None = None,
) -> int:
    """启动单进程实战级悬浮窗 + 系统托盘图标（所有数据内存直连，零 HTTP 超时，零 UI 阻塞）。"""
    from PySide6.QtCore import QObject, QPoint, QSize, Qt, QTimer, Signal  # type: ignore[import-untyped]
    from PySide6.QtGui import QAction, QColor, QCursor, QIcon, QPainter, QPixmap  # type: ignore[import-untyped]
    from PySide6.QtWidgets import (  # type: ignore[import-untyped]
        QApplication,
        QFrame,
        QHBoxLayout,
        QLabel,
        QMenu,
        QPushButton,
        QScrollArea,
        QSizeGrip,
        QSlider,
        QSystemTrayIcon,
        QVBoxLayout,
        QWidget,
    )

    icon_cache_dir = config.data_dir / "icons" / "augments"
    item_icon_dir = config.data_dir / "icons" / "items"
    champ_icon_dir = config.data_dir / "icons" / "champions"
    icon_cache_dir.mkdir(parents=True, exist_ok=True)
    item_icon_dir.mkdir(parents=True, exist_ok=True)
    champ_icon_dir.mkdir(parents=True, exist_ok=True)

    def make_tray_icon() -> QIcon:
        pm = QPixmap(64, 64)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#0d9488"))
        painter.setPen(QColor("#e6c77c"))
        painter.drawRoundedRect(4, 4, 56, 56, 14, 14)
        painter.setPen(QColor("#ffffff"))
        f = painter.font()
        f.setBold(True)
        f.setPointSize(28)
        painter.setFont(f)
        painter.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "H")
        painter.end()
        return QIcon(pm)

    class AsyncBridge(QObject):
        live_updated = Signal(dict)
        scan_finished = Signal(dict)
        status_message = Signal(str)
        auto_picked = Signal(str, int)
        auto_reroll_rescan = Signal()
        icon_ready = Signal()

    class CombatOverlayWindow(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.bridge = AsyncBridge()
            self.bridge.live_updated.connect(self._on_live_payload)
            self.bridge.scan_finished.connect(self._on_scan_result)
            self.bridge.status_message.connect(self._set_status_hint)
            self.bridge.auto_picked.connect(self._on_auto_picked)
            self.bridge.auto_reroll_rescan.connect(
                lambda: self.trigger_screen_scan(manual=True)
            )
            self.bridge.icon_ready.connect(self._on_icon_downloaded)

            self.collapsed = False
            # 默认开启超轻量 40KB 自动识卡：只有识出当前 3 张卡，才能在玩家点击游戏内卡片时自动录入已选海克斯
            self.auto_scan_enabled = True
            self.active_wish_rarity = "prismatic"
            self._drag_pos: QPoint | None = None
            self._resize_edge: str | None = None
            self._resize_start_pos: QPoint | None = None
            self._resize_start_size: QSize | None = None
            self._expanded_size = QSize(430, 650)
            self._polling = False
            self._scanning = False
            self._verifying_pick = False
            self._was_lbutton_down = False
            self._last_auto_offer_sig = ""
            self._last_rendered_plan_version = -1
            self._last_rendered_idle_msg = ""
            self._last_rendered_offer_sig = ""
            self._active_offer_cards: list[dict[str, Any]] = []
            self._last_plan: dict[str, Any] | None = None
            self._pixmap_cache: dict[str, QPixmap] = {}
            self._downloading_icons: set[str] = set()

            self.setWindowTitle("LOL 海克斯大乱斗实时助手")
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setMouseTracking(True)
            self.setMinimumSize(340, 300)
            self.setMaximumSize(960, 1080)
            self.resize(self._expanded_size)

            self._build_ui()
            self._setup_tray()
            _register_win_hotkeys(int(self.winId()))

            # 性能优化：3.5 秒异步轮询 + 状态版本脏检查（无变化时 0 重绘，局内零卡顿）
            self.poll_timer = QTimer(self)
            self.poll_timer.timeout.connect(self.request_live_poll)
            self.poll_timer.start(3500)

            # 1.4 秒超轻量 40KB 门控检测（仅在开启「自动识卡」且处于局内时运行）
            self.auto_scan_timer = QTimer(self)
            self.auto_scan_timer.timeout.connect(self._tick_auto_scan)
            self.auto_scan_timer.start(1400)

            # 35ms 选卡落点监听（平时完全关闭 0% CPU，仅在三选一弹窗出现这几秒启动！）
            self.pick_watch_timer = QTimer(self)
            self.pick_watch_timer.setInterval(35)
            self.pick_watch_timer.timeout.connect(self._tick_pick_watch)

            self.request_live_poll()

        def _build_ui(self) -> None:
            root = QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)

            self.card = QFrame()
            self.card.setObjectName("mainCard")
            self.card.setStyleSheet(
                """
                #mainCard {
                    background-color: rgba(10, 16, 29, 240);
                    border: 1.5px solid rgba(214, 182, 114, 185);
                    border-radius: 14px;
                }
                QLabel {
                    color: #eef3fb;
                    font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
                    font-size: 12px;
                    background: transparent;
                    border: none;
                }
                QPushButton {
                    background-color: rgba(24, 38, 64, 220);
                    border: 1px solid rgba(148, 174, 214, 95);
                    border-radius: 7px;
                    padding: 4px 9px;
                    color: #e6edf7;
                    font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
                    font-size: 11.5px;
                    font-weight: bold;
                }
                QPushButton:hover {
                    border-color: #14d8c8;
                    background-color: rgba(20, 216, 200, 55);
                }
                QPushButton#primaryBtn {
                    background-color: rgba(13, 148, 136, 235);
                    border: 1px solid #14d8c8;
                    color: #031517;
                }
                QPushButton#primaryBtn:hover {
                    background-color: #14d8c8;
                }
                QPushButton#winCtrlBtn {
                    background-color: rgba(30, 41, 59, 200);
                    border: 1px solid rgba(148, 174, 214, 80);
                    border-radius: 6px;
                    padding: 2px 6px;
                    font-size: 12px;
                    color: #cbd5e1;
                }
                QPushButton#winCtrlBtn:hover {
                    border-color: #14d8c8;
                    color: #ffffff;
                }
                QPushButton#quitBtn {
                    background-color: rgba(127, 29, 29, 170);
                    border: 1px solid rgba(248, 113, 113, 140);
                    border-radius: 6px;
                    padding: 2px 6px;
                    font-size: 12px;
                    color: #fee2e2;
                }
                QPushButton#quitBtn:hover {
                    background-color: #dc2626;
                    color: #ffffff;
                }
                QFrame.sectionBox {
                    background-color: rgba(17, 27, 46, 215);
                    border: 1px solid rgba(148, 174, 214, 48);
                    border-radius: 10px;
                }
                QFrame#offerStage {
                    background-color: rgba(15, 32, 54, 235);
                    border: 1.5px solid rgba(20, 216, 200, 170);
                    border-radius: 11px;
                }
                QScrollArea { border: none; background: transparent; }
                """
            )
            main_lay = QVBoxLayout(self.card)
            main_lay.setContentsMargins(12, 10, 12, 10)
            main_lay.setSpacing(8)

            # 顶部拖拽栏 + 识卡 + 收起 + 最小化 + 彻底退出
            header = QHBoxLayout()
            header.setSpacing(5)
            self.champ_icon_lbl = QLabel()
            self.champ_icon_lbl.setFixedSize(26, 26)
            self.title_lbl = QLabel("⚡ 海克斯助手 · 等待进入对局")
            self.title_lbl.setStyleSheet("color: #f0d799; font-size: 13px; font-weight: bold;")
            self.scan_btn = QPushButton("📷 识卡 Alt+F9")
            self.scan_btn.setObjectName("primaryBtn")
            self.scan_btn.setToolTip("截取海克斯三选一标题极速识别（快捷键 Alt+F9）")
            self.scan_btn.clicked.connect(lambda: self.trigger_screen_scan(manual=True))
            self.toggle_btn = QPushButton("收起")
            self.toggle_btn.setToolTip("折叠成极简胶囊 / 展开（快捷键 Alt+F8）")
            self.toggle_btn.clicked.connect(self.toggle_collapse)
            self.min_btn = QPushButton("—")
            self.min_btn.setObjectName("winCtrlBtn")
            self.min_btn.setFixedSize(26, 24)
            self.min_btn.setToolTip("最小化到右下角托盘（按 Alt+F8 或点托盘图标可恢复）")
            self.min_btn.clicked.connect(self.minimize_to_tray)
            self.quit_btn = QPushButton("✕")
            self.quit_btn.setObjectName("quitBtn")
            self.quit_btn.setFixedSize(26, 24)
            self.quit_btn.setToolTip("彻底退出海克斯助手并关闭后台服务")
            self.quit_btn.clicked.connect(self._quit_app)

            header.addWidget(self.champ_icon_lbl)
            header.addWidget(self.title_lbl, 1)
            header.addWidget(self.scan_btn)
            header.addWidget(self.toggle_btn)
            header.addWidget(self.min_btn)
            header.addWidget(self.quit_btn)
            main_lay.addLayout(header)

            # 可折叠主体区（包一层 ScrollArea 防止 1080p 小屏溢出）
            self.body_wrap = QWidget()
            body_lay = QVBoxLayout(self.body_wrap)
            body_lay.setContentsMargins(0, 0, 0, 0)
            body_lay.setSpacing(8)

            # 快捷工具条（自动识卡 + 网页端 + 透明度）
            tools = QHBoxLayout()
            tools.setSpacing(6)
            self.auto_btn = QPushButton("自动识卡: 开")
            self.auto_btn.setObjectName("primaryBtn")
            self.auto_btn.setToolTip("默认开启：弹出三选一时自动后台识卡，并在游戏内点卡后自动录入已选海克斯")
            self.auto_btn.clicked.connect(self.toggle_auto_scan)
            web_btn = QPushButton("🌐 网页版")
            web_btn.clicked.connect(lambda: webbrowser.open(web_url))
            reset_btn = QPushButton("↺ 清空已选")
            reset_btn.clicked.connect(self.clear_selected_augments)
            tools.addWidget(self.auto_btn)
            tools.addWidget(web_btn)
            tools.addWidget(reset_btn)
            tools.addStretch()
            body_lay.addLayout(tools)

            self.status_lbl = QLabel("热键：Alt+F8 收起/展开 · Alt+F9 识卡 · 游戏内点卡自动录入无需手动确认")
            self.status_lbl.setStyleSheet("color: #8ea0bd; font-size: 11px;")
            self.status_lbl.setWordWrap(True)
            body_lay.addWidget(self.status_lbl)

            # 1) 三选一实时决策舞台（识别到三张卡时自动弹出置顶！）
            self.offer_stage = QFrame()
            self.offer_stage.setObjectName("offerStage")
            self.offer_stage.setVisible(False)
            self.offer_lay = QVBoxLayout(self.offer_stage)
            self.offer_lay.setContentsMargins(9, 9, 9, 9)
            self.offer_lay.setSpacing(6)
            body_lay.addWidget(self.offer_stage)

            # 2) 当前锁定流派 + 这把怎么玩 + 已选 4 槽位
            self.strategy_box = QFrame()
            self.strategy_box.setProperty("class", "sectionBox")
            st_lay = QVBoxLayout(self.strategy_box)
            st_lay.setContentsMargins(10, 8, 10, 8)
            st_lay.setSpacing(6)

            self.arch_lbl = QLabel("⚡ 当前流派：等待识别英雄")
            self.arch_lbl.setStyleSheet("color: #5ef3e6; font-size: 13px; font-weight: bold;")
            self.arch_lbl.setWordWrap(True)
            st_lay.addWidget(self.arch_lbl)

            # 一键切换本局玩法流派（上分常规 / 各种英雄专属快乐整活套路）
            style_hint = QLabel("切换本局玩法方向（选中整活套路后，出装与下轮追卡自动围绕它加权）：")
            style_hint.setStyleSheet("color: #8ea0bd; font-size: 10.5px;")
            st_lay.addWidget(style_hint)

            self.style_row = QHBoxLayout()
            self.style_row.setSpacing(5)
            st_lay.addLayout(self.style_row)

            self.playstyle_lbl = QLabel("进入选人或海克斯大乱斗对局后，这里会清晰显示这把怎么玩。")
            self.playstyle_lbl.setStyleSheet("color: #dbeafe; font-size: 11.5px; line-height: 1.4;")
            self.playstyle_lbl.setWordWrap(True)
            st_lay.addWidget(self.playstyle_lbl)

            self.bench_lbl = QLabel("")
            self.bench_lbl.setStyleSheet("color: #fde68a; font-size: 11.5px;")
            self.bench_lbl.setWordWrap(True)
            self.bench_lbl.setVisible(False)
            st_lay.addWidget(self.bench_lbl)

            sel_title = QLabel("已选海克斯（点击图标可撤销）：")
            sel_title.setStyleSheet("color: #8ea0bd; font-size: 10.5px;")
            st_lay.addWidget(sel_title)

            self.selected_row = QHBoxLayout()
            self.selected_row.setSpacing(6)
            st_lay.addLayout(self.selected_row)
            body_lay.addWidget(self.strategy_box)

            # 3) 接下来买什么装备（带图标）
            self.items_box = QFrame()
            self.items_box.setProperty("class", "sectionBox")
            it_lay = QVBoxLayout(self.items_box)
            it_lay.setContentsMargins(10, 8, 10, 8)
            it_lay.setSpacing(6)
            it_head = QLabel("🛡️ 后续优先出装（结合已选海克斯实时调整）")
            it_head.setStyleSheet("color: #f0d799; font-weight: bold; font-size: 12px;")
            it_lay.addWidget(it_head)
            self.items_row = QHBoxLayout()
            self.items_row.setSpacing(6)
            it_lay.addLayout(self.items_row)
            self.counter_lbl = QLabel("")
            self.counter_lbl.setStyleSheet("color: #fcd34d; font-size: 11px;")
            self.counter_lbl.setWordWrap(True)
            it_lay.addWidget(self.counter_lbl)
            body_lay.addWidget(self.items_box)

            # 4) 下一轮最该追哪张海克斯（棱彩 / 黄金 / 白银切换 + 真实图标 + 协同加分）
            self.wish_box = QFrame()
            self.wish_box.setProperty("class", "sectionBox")
            w_lay = QVBoxLayout(self.wish_box)
            w_lay.setContentsMargins(10, 8, 10, 8)
            w_lay.setSpacing(6)

            w_head = QHBoxLayout()
            w_title = QLabel("🧭 下轮最优追梦（点可手动录入）")
            w_title.setStyleSheet("color: #f0d799; font-weight: bold; font-size: 12px;")
            w_head.addWidget(w_title)
            w_head.addStretch()

            self.tab_btns: dict[str, QPushButton] = {}
            for key, label in [("prismatic", "棱彩"), ("gold", "黄金"), ("silver", "白银")]:
                btn = QPushButton(label)
                btn.setFixedHeight(22)
                btn.clicked.connect(lambda _=False, k=key: self.switch_wish_tab(k))
                self.tab_btns[key] = btn
                w_head.addWidget(btn)
            w_lay.addLayout(w_head)

            self.wish_list_lay = QVBoxLayout()
            self.wish_list_lay.setSpacing(4)
            w_lay.addLayout(self.wish_list_lay)
            body_lay.addWidget(self.wish_box)

            # 5) 快乐整活套路速览
            self.fun_lbl = QLabel("")
            self.fun_lbl.setStyleSheet(
                "background-color: rgba(147, 51, 234, 38); border: 1px solid rgba(217, 107, 255, 95);"
                "border-radius: 9px; padding: 7px 9px; color: #f5d0fe; font-size: 11.5px;"
            )
            self.fun_lbl.setWordWrap(True)
            self.fun_lbl.setVisible(False)
            body_lay.addWidget(self.fun_lbl)

            # 透明度滑块
            op_row = QHBoxLayout()
            op_lbl = QLabel("透明度")
            op_lbl.setStyleSheet("color: #7d90ad; font-size: 10.5px;")
            self.opacity_slider = QSlider(Qt.Orientation.Horizontal)
            self.opacity_slider.setRange(45, 100)
            self.opacity_slider.setValue(94)
            self.opacity_slider.valueChanged.connect(
                lambda v: self.setWindowOpacity(v / 100.0)
            )
            op_row.addWidget(op_lbl)
            op_row.addWidget(self.opacity_slider)
            body_lay.addLayout(op_row)

            self.scroll = QScrollArea()
            self.scroll.setWidgetResizable(True)
            self.scroll.setWidget(self.body_wrap)
            main_lay.addWidget(self.scroll, 1)

            # 底部状态与右下角拖拽缩放手柄（自由拉宽拉高）
            self.footer_bar = QWidget()
            foot_lay = QHBoxLayout(self.footer_bar)
            foot_lay.setContentsMargins(2, 0, 0, 0)
            foot_lay.setSpacing(4)
            resize_tip = QLabel("拖拽边缘或右下角可自由调整窗口大小")
            resize_tip.setStyleSheet("color: #5b6d8a; font-size: 10px;")
            self.size_grip = QSizeGrip(self)
            self.size_grip.setFixedSize(16, 16)
            self.size_grip.setToolTip("按住拖拽调整窗口大小")
            foot_lay.addWidget(resize_tip)
            foot_lay.addStretch()
            foot_lay.addWidget(self.size_grip)
            main_lay.addWidget(self.footer_bar)

            root.addWidget(self.card)
            self._update_wish_tab_styles()

        def _setup_tray(self) -> None:
            self.tray = QSystemTrayIcon(make_tray_icon(), self)
            self.tray.setToolTip("LOL 海克斯大乱斗实时助手（点击显示/隐藏悬浮窗）")
            menu = QMenu()
            act_show = QAction("显示 / 置顶悬浮窗 (Alt+F8)", self)
            act_show.triggered.connect(self.restore_and_raise)
            act_scan = QAction("立即识别三选一 (Alt+F9)", self)
            act_scan.triggered.connect(lambda: self.trigger_screen_scan(manual=True))
            act_web = QAction("打开完整网页界面", self)
            act_web.triggered.connect(lambda: webbrowser.open(web_url))
            act_quit = QAction("彻底退出助手", self)
            act_quit.triggered.connect(self._quit_app)
            menu.addAction(act_show)
            menu.addAction(act_scan)
            menu.addAction(act_web)
            menu.addSeparator()
            menu.addAction(act_quit)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(self._on_tray_activated)
            self.tray.show()

        def _on_tray_activated(self, reason: Any) -> None:
            if reason in (
                QSystemTrayIcon.ActivationReason.Trigger,
                QSystemTrayIcon.ActivationReason.DoubleClick,
            ):
                self.restore_and_raise()

        def restore_and_raise(self) -> None:
            if self.collapsed:
                self.toggle_collapse()
            self.show()
            self.raise_()
            self.activateWindow()

        def _quit_app(self) -> None:
            self.poll_timer.stop()
            self.auto_scan_timer.stop()
            self.pick_watch_timer.stop()
            _unregister_win_hotkeys(int(self.winId()))
            self.tray.hide()
            if on_quit is not None:
                try:
                    on_quit()
                except Exception:
                    pass
            QApplication.quit()

        def minimize_to_tray(self) -> None:
            self.hide()
            self.tray.showMessage(
                "海克斯助手已最小化到托盘",
                "点击右下角青色「H」托盘图标或按 Alt+F8 可随时恢复悬浮窗。",
                QSystemTrayIcon.MessageIcon.Information,
                2000,
            )

        def closeEvent(self, event: Any) -> None:
            event.accept()
            self._quit_app()

        def nativeEvent(self, event_type: Any, message: Any) -> tuple[bool, int]:
            hk_id = _extract_win_hotkey_id(message)
            if hk_id == HOTKEY_TOGGLE_ID:
                QTimer.singleShot(0, self.toggle_collapse_or_show)
                return True, 0
            if hk_id == HOTKEY_SCAN_ID:
                QTimer.singleShot(0, lambda: self.trigger_screen_scan(manual=True))
                return True, 0
            return super().nativeEvent(event_type, message)

        def toggle_collapse_or_show(self) -> None:
            if not self.isVisible():
                self.restore_and_raise()
                return
            self.toggle_collapse()

        def toggle_collapse(self) -> None:
            if not self.collapsed:
                self._expanded_size = self.size()
                self.collapsed = True
                self.scroll.setVisible(False)
                self.footer_bar.setVisible(False)
                # 收起为极简防误触胶囊，隐藏识卡按钮防止打团顺手点到
                self.scan_btn.setVisible(False)
                self.toggle_btn.setText("展开")
                self.setMinimumSize(210, 42)
                self.setMaximumSize(320, 46)
                self.resize(235, 44)
            else:
                self.collapsed = False
                self.scan_btn.setVisible(True)
                self.scroll.setVisible(True)
                self.footer_bar.setVisible(True)
                self.toggle_btn.setText("收起")
                self.setMinimumSize(340, 300)
                self.setMaximumSize(960, 1080)
                self.resize(self._expanded_size)

        def toggle_auto_scan(self) -> None:
            self.auto_scan_enabled = not self.auto_scan_enabled
            self.auto_btn.setText(
                "自动识卡: 开" if self.auto_scan_enabled else "自动识卡: 关"
            )
            self.auto_btn.setObjectName("primaryBtn" if self.auto_scan_enabled else "")
            self.auto_btn.style().unpolish(self.auto_btn)
            self.auto_btn.style().polish(self.auto_btn)
            self._set_status_hint(
                "已开启局内自动感应：弹出海克斯三选一时自动识别！"
                if self.auto_scan_enabled
                else "已关闭自动感应，可随时按 Alt+F9 手动识卡。"
            )

        def switch_wish_tab(self, rarity: str) -> None:
            self.active_wish_rarity = rarity
            self._update_wish_tab_styles()
            if self._last_plan:
                self._render_wishlist(self._last_plan)

        def _update_wish_tab_styles(self) -> None:
            for k, btn in self.tab_btns.items():
                btn.setObjectName("primaryBtn" if k == self.active_wish_rarity else "")
                btn.style().unpolish(btn)
                btn.style().polish(btn)

        def _detect_resize_edge(self, pos: QPoint) -> str | None:
            if self.collapsed:
                return None
            margin = 10
            on_right = pos.x() >= self.width() - margin
            on_bottom = pos.y() >= self.height() - margin
            if on_right and on_bottom:
                return "br"
            if on_right:
                return "r"
            if on_bottom:
                return "b"
            return None

        def mousePressEvent(self, event: Any) -> None:
            if event.button() == Qt.MouseButton.LeftButton:
                local_pos = event.position().toPoint()
                edge = self._detect_resize_edge(local_pos)
                if edge:
                    self._resize_edge = edge
                    self._resize_start_pos = event.globalPosition().toPoint()
                    self._resize_start_size = self.size()
                    self._drag_pos = None
                else:
                    self._resize_edge = None
                    self._drag_pos = (
                        event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                    )

        def mouseMoveEvent(self, event: Any) -> None:
            if (
                self._resize_edge is not None
                and self._resize_start_pos is not None
                and self._resize_start_size is not None
                and event.buttons() == Qt.MouseButton.LeftButton
            ):
                delta = event.globalPosition().toPoint() - self._resize_start_pos
                new_w = self._resize_start_size.width()
                new_h = self._resize_start_size.height()
                if "r" in self._resize_edge:
                    new_w = max(self.minimumWidth(), min(self.maximumWidth(), new_w + delta.x()))
                if "b" in self._resize_edge:
                    new_h = max(self.minimumHeight(), min(self.maximumHeight(), new_h + delta.y()))
                self.resize(new_w, new_h)
                return

            if (
                self._drag_pos is not None
                and event.buttons() == Qt.MouseButton.LeftButton
            ):
                self.move(event.globalPosition().toPoint() - self._drag_pos)
                return

            edge = self._detect_resize_edge(event.position().toPoint())
            if edge == "br":
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif edge == "r":
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif edge == "b":
                self.setCursor(Qt.CursorShape.SizeVerCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)

        def mouseReleaseEvent(self, event: Any) -> None:
            self._drag_pos = None
            self._resize_edge = None
            self._resize_start_pos = None
            self._resize_start_size = None

        @staticmethod
        def _clear_layout(lay: Any) -> None:
            while lay.count():
                item = lay.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.deleteLater()
                elif item.layout() is not None:
                    CombatOverlayWindow._clear_layout(item.layout())

        def _on_icon_downloaded(self) -> None:
            # 新图标后台下载落盘后，仅在有当前策略时触发一次轻量重绘
            if self._last_plan is not None:
                self._last_rendered_plan_version = -1
                payload = router.dispatch(router.last_snapshot)
                self._on_live_payload(payload)

        def _load_local_or_remote_pixmap(
            self, cache_path: Path, url: str, size: int
        ) -> QPixmap | None:
            key = f"{cache_path.name}:{size}"
            if key in self._pixmap_cache:
                return self._pixmap_cache[key]
            if cache_path.exists():
                pm = QPixmap(str(cache_path))
                if not pm.isNull():
                    scaled = pm.scaled(
                        size,
                        size,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    self._pixmap_cache[key] = scaled
                    return scaled

            # 严禁在 Qt UI 主线程同步发 HTTP！未缓存图标放后台线程拉取，0ms 不阻塞游戏画面
            if url and str(cache_path) not in self._downloading_icons:
                self._downloading_icons.add(str(cache_path))

                def _dl() -> None:
                    try:
                        import httpx

                        r = httpx.get(url, timeout=4.0)
                        if r.status_code == 200 and len(r.content) > 100:
                            cache_path.write_bytes(r.content)
                            self.bridge.icon_ready.emit()
                    except Exception:
                        pass
                    finally:
                        self._downloading_icons.discard(str(cache_path))

                threading.Thread(target=_dl, daemon=True).start()
            return None

        def _aug_pixmap(self, augment_id: str, size: int = 34) -> QPixmap | None:
            aug = repo.augments.get(str(augment_id))
            url = aug.icon_url if aug else ""
            return self._load_local_or_remote_pixmap(
                icon_cache_dir / f"{augment_id}.png", url, size
            )

        def _set_status_hint(self, text: str) -> None:
            self.status_lbl.setText(text)

        def request_live_poll(self) -> None:
            if self._polling:
                return
            self._polling = True

            def _job() -> None:
                try:
                    snap = router.poll_once()
                    payload = router.dispatch(snap)
                    self.bridge.live_updated.emit(payload)
                except Exception as exc:
                    logger.warning("轮询状态异常: %s", exc)
                finally:
                    self._polling = False

            threading.Thread(target=_job, daemon=True).start()

        def _tick_auto_scan(self) -> None:
            if not self.auto_scan_enabled or self._scanning:
                return
            if router.last_snapshot.phase.value != "InProgress":
                return
            self.trigger_screen_scan(manual=False)

        def trigger_screen_scan(self, manual: bool = True) -> None:
            if self._scanning:
                return
            if manual:
                if not self.isVisible():
                    self.show()
                if self.collapsed:
                    self.toggle_collapse()
                self._set_status_hint("📷 正在极速截屏并 OCR 识别三选一...")

            self._scanning = True

            def _job() -> None:
                try:
                    caps = vision_pipeline.get_capabilities()
                    if not caps["full_vision_ready"]:
                        if manual:
                            self.bridge.scan_finished.emit(
                                {
                                    "manual": manual,
                                    "error": "视觉组件未就绪，请检查依赖安装。",
                                }
                            )
                        return

                    detected = vision_pipeline.capture_primary_screen_and_detect(
                        check_gate=(not manual)
                    )
                    if detected.profile_used == "gate_closed":
                        return

                    if not detected.matched_augments:
                        if manual:
                            self.bridge.scan_finished.emit(
                                {
                                    "manual": manual,
                                    "error": f"未匹配到海克斯标题（原始识别: {detected.raw_texts}），请确认处于无边框三选一画面。",
                                }
                            )
                        return

                    sig = "|".join(a.id for a in detected.matched_augments)
                    if not manual and sig == self._last_auto_offer_sig:
                        return
                    self._last_auto_offer_sig = sig

                    cid = router.last_snapshot.champion_id
                    if not cid and self._last_plan:
                        cid = self._last_plan.get("champion_id")
                    if not cid:
                        self.bridge.scan_finished.emit(
                            {
                                "manual": manual,
                                "error": f"已识出 {[a.name for a in detected.matched_augments]}，但尚未检测到你的英雄（请右键管理员运行）。",
                            }
                        )
                        return

                    evaluation = hextech_plugin.engine.evaluate_offer(
                        champion_id=cid,
                        candidate_ids=[a.id for a in detected.matched_augments],
                        selected_augment_ids=router.last_snapshot.selected_augment_ids,
                        enemy_champion_ids=router.last_snapshot.enemy_champion_ids,
                        owned_item_ids=router.last_snapshot.owned_item_ids,
                        slot_indices=detected.slot_indices,
                        target_fun_build_id=router.last_snapshot.target_fun_build_id,
                    )
                    hextech_plugin.set_last_offer(evaluation)
                    self.bridge.scan_finished.emit(
                        {
                            "manual": manual,
                            "elapsed_ms": detected.elapsed_ms,
                            "evaluation": evaluation.model_dump(),
                        }
                    )
                except Exception as exc:
                    logger.exception("截屏识卡失败")
                    if manual:
                        self.bridge.scan_finished.emit(
                            {"manual": manual, "error": f"识别出错：{exc}"}
                        )
                finally:
                    self._scanning = False

            threading.Thread(target=_job, daemon=True).start()

        def _on_scan_result(self, result: dict[str, Any]) -> None:
            if result.get("error"):
                self._set_status_hint(f"⚠️ {result['error']}")
                return
            ev = result.get("evaluation")
            if not ev:
                return
            is_manual = bool(result.get("manual", True))
            # 只有手动按 Alt+F9 时才强制展开；后台自动识卡在用户主动收起时保持静默不打扰，
            # 同时依然激活 _render_offer 和 pick_watch_timer 以便自动识别玩家点了哪张卡！
            if is_manual:
                if not self.isVisible():
                    self.show()
                if self.collapsed:
                    self.toggle_collapse()
            ms = result.get("elapsed_ms", 0)
            self._set_status_hint(f"✅ 识别成功（{ms}ms）· 在游戏里直接点卡即可自动录入")
            self._render_offer(ev)

        def _tick_pick_watch(self) -> None:
            """自动检测玩家在游戏画面中点击了哪张海克斯卡片（或刷新按钮），无需手动点程序确认！"""
            if not self._active_offer_cards or self._verifying_pick:
                if not self._active_offer_cards:
                    self.pick_watch_timer.stop()
                return

            state = _get_win_cursor_and_lbutton()
            if state is None:
                return
            px, py, sw, sh, down = state
            just_pressed = down and not self._was_lbutton_down
            just_released = (not down) and self._was_lbutton_down
            self._was_lbutton_down = down
            if not (just_pressed or just_released):
                return

            # DPI 安全：使用 Qt 逻辑坐标 QCursor.pos() 对照 frameGeometry() 排除点在悬浮窗内的点击
            if self.isVisible() and self.frameGeometry().contains(QCursor.pos()):
                return

            hit = vision_pipeline.classify_screen_click(px, py, sw, sh)
            if hit is None:
                return

            action, slot_idx = hit
            if action == "reroll":
                self._verifying_pick = True

                def _after_reroll() -> None:
                    try:
                        time.sleep(0.65)
                        self.bridge.auto_reroll_rescan.emit()
                    finally:
                        self._verifying_pick = False

                threading.Thread(target=_after_reroll, daemon=True).start()
                return

            if action == "pick":
                card = next(
                    (c for c in self._active_offer_cards if c.get("slot_index") == slot_idx),
                    None,
                )
                if not card and slot_idx < len(self._active_offer_cards):
                    card = self._active_offer_cards[slot_idx]
                if not card:
                    return
                aid = str(card["augment_id"])
                self._verifying_pick = True

                def _verify_disappeared() -> None:
                    try:
                        # 连续 6 次（共 1.8 秒）监测弹窗淡出完成，彻底修复单次 0.38s 校验容易漏判的问题！
                        for _ in range(6):
                            time.sleep(0.30)
                            if not vision_pipeline.is_gate_open_on_screen():
                                self.bridge.auto_picked.emit(aid, slot_idx)
                                return
                    except Exception:
                        pass
                    finally:
                        self._verifying_pick = False

                threading.Thread(target=_verify_disappeared, daemon=True).start()

        def _on_auto_picked(self, augment_id: str, slot_idx: int) -> None:
            slot_names = ["左卡", "中卡", "右卡"]
            sname = slot_names[slot_idx] if 0 <= slot_idx < 3 else "海克斯"
            aug = repo.augments.get(str(augment_id))
            self.confirm_pick(
                augment_id,
                custom_msg=f"🎯 已自动识别你选了【{sname}·{aug.name if aug else augment_id}】，策略与愿望单已更新！",
            )

        def confirm_pick(
            self, augment_id: str, custom_msg: str | None = None
        ) -> None:
            aid = str(augment_id)
            if aid not in router.last_snapshot.selected_augment_ids:
                router.last_snapshot.selected_augment_ids.append(aid)
            hextech_plugin.set_last_offer(None)
            self._active_offer_cards = []
            self.pick_watch_timer.stop()
            self.offer_stage.setVisible(False)
            self._last_auto_offer_sig = ""
            self._last_rendered_offer_sig = ""
            aug = repo.augments.get(aid)
            self._set_status_hint(
                custom_msg
                or f"🎯 已录入「{aug.name if aug else aid}」，流派、出装与下轮愿望单已实时重算！"
            )
            payload = router.dispatch(router.last_snapshot)
            self._on_live_payload(payload)

        def remove_selected_augment(self, augment_id: str) -> None:
            router.last_snapshot.selected_augment_ids = [
                x for x in router.last_snapshot.selected_augment_ids if x != str(augment_id)
            ]
            payload = router.dispatch(router.last_snapshot)
            self._on_live_payload(payload)

        def set_target_fun_build(self, fun_build_id: str | None) -> None:
            router.last_snapshot.target_fun_build_id = fun_build_id
            # 若当前正开着三选一面板，按新选定的娱乐流派立刻重算三卡得分！
            if self._active_offer_cards and router.last_snapshot.champion_id:
                ev = hextech_plugin.engine.evaluate_offer(
                    champion_id=router.last_snapshot.champion_id,
                    candidate_ids=[str(c["augment_id"]) for c in self._active_offer_cards],
                    selected_augment_ids=router.last_snapshot.selected_augment_ids,
                    enemy_champion_ids=router.last_snapshot.enemy_champion_ids,
                    owned_item_ids=router.last_snapshot.owned_item_ids,
                    slot_indices=[int(c.get("slot_index", i)) for i, c in enumerate(self._active_offer_cards)],
                    target_fun_build_id=fun_build_id,
                )
                hextech_plugin.set_last_offer(ev)
                self._last_rendered_offer_sig = ""
                self._render_offer(ev.model_dump())

            payload = router.dispatch(router.last_snapshot)
            self._on_live_payload(payload)

        def clear_selected_augments(self) -> None:
            router.last_snapshot.selected_augment_ids = []
            hextech_plugin.set_last_offer(None)
            self._active_offer_cards = []
            self.pick_watch_timer.stop()
            self.offer_stage.setVisible(False)
            self._last_auto_offer_sig = ""
            self._last_rendered_offer_sig = ""
            payload = router.dispatch(router.last_snapshot)
            self._on_live_payload(payload)

        def _render_offer(self, evaluation: dict[str, Any]) -> None:
            cands = evaluation.get("candidates") or []
            if not cands:
                self._active_offer_cards = []
                self.pick_watch_timer.stop()
                self.offer_stage.setVisible(False)
                return

            offer_sig = "|".join(str(c.get("augment_id")) for c in cands)
            if offer_sig == self._last_rendered_offer_sig and self.offer_stage.isVisible():
                return
            self._last_rendered_offer_sig = offer_sig
            self._active_offer_cards = list(cands)
            self._was_lbutton_down = False
            if not self.pick_watch_timer.isActive():
                self.pick_watch_timer.start()

            self._clear_layout(self.offer_lay)

            reroll = evaluation.get("should_reroll", False)
            verdict = QLabel(
                ("🔄 建议先刷新：" if reroll else "🏆 本轮结论：")
                + str(evaluation.get("reroll_reason", ""))
            )
            verdict.setWordWrap(True)
            verdict.setStyleSheet(
                f"background-color: {'rgba(220,38,38,75)' if reroll else 'rgba(16,185,129,55)'};"
                f"border: 1px solid {'#f87171' if reroll else '#34d399'};"
                f"border-radius: 7px; padding: 6px 8px; color: #ffffff; font-weight: bold; font-size: 12px;"
            )
            self.offer_lay.addWidget(verdict)

            slot_names = ["左卡", "中卡", "右卡"]
            for idx, c in enumerate(cands):
                is_best = bool(c.get("is_best") or c.get("augment_id") == evaluation.get("best_pick_id"))
                card = QFrame()
                card.setStyleSheet(
                    f"background-color: {'rgba(20, 216, 200, 32)' if is_best else 'rgba(11, 18, 32, 205)'};"
                    f"border: {'1.5px solid #14d8c8' if is_best else '1px solid rgba(148,174,214,60)'};"
                    "border-radius: 9px;"
                )
                row = QHBoxLayout(card)
                row.setContentsMargins(8, 6, 8, 6)
                row.setSpacing(8)

                icon_lbl = QLabel()
                icon_lbl.setFixedSize(38, 38)
                pm = self._aug_pixmap(str(c["augment_id"]), 38)
                if pm:
                    icon_lbl.setPixmap(pm)
                row.addWidget(icon_lbl)

                bg_c, fg_c = _tier_colors(str(c.get("tier", "B")))
                slot_idx = c.get("slot_index")
                if slot_idx is None:
                    slot_idx = idx
                slot_tag = slot_names[slot_idx] if 0 <= slot_idx < 3 else f"#{idx+1}"
                wr = float(c.get("smoothed_win_rate", 0.5)) * 100
                reason = (c.get("reasons") or [""])[0]
                badges = " ".join((c.get("badges") or [])[:2])

                info_lbl = QLabel(
                    f"<span style='color:#94a3b8;font-size:10.5px;'>[{slot_tag}]</span> "
                    f"<b style='font-size:13px;color:#fff;'>{c['name']}</b> "
                    f"<span style='background:{bg_c};color:{fg_c};padding:1px 5px;border-radius:4px;font-weight:bold;'>"
                    f"{c['tier']} · {c['total_score']}</span><br>"
                    f"<span style='color:#5ef3e6;font-size:10.5px;'>{badges}</span> "
                    f"<span style='color:#cbd5e1;font-size:10.5px;'>胜率 {wr:.1f}%</span><br>"
                    f"<span style='color:#94a3b8;font-size:10.5px;'>{reason}</span>"
                )
                info_lbl.setWordWrap(True)
                row.addWidget(info_lbl, 1)

                pick_btn = QPushButton("✓ 选这张" if is_best else "选它")
                if is_best:
                    pick_btn.setObjectName("primaryBtn")
                pick_btn.setFixedWidth(64)
                aid = str(c["augment_id"])
                pick_btn.clicked.connect(lambda _=False, a=aid: self.confirm_pick(a))
                row.addWidget(pick_btn)
                self.offer_lay.addWidget(card)

            # 底部快捷刷新重扫按钮
            foot = QHBoxLayout()
            rescan_btn = QPushButton("🔄 我刷新了，重扫(Alt+F9)")
            rescan_btn.clicked.connect(lambda: self.trigger_screen_scan(manual=True))
            hide_btn = QPushButton("收起三选一")
            hide_btn.clicked.connect(self._hide_offer_stage)
            foot.addWidget(rescan_btn, 1)
            foot.addWidget(hide_btn)
            self.offer_lay.addLayout(foot)

            self.offer_stage.setVisible(True)

        def _hide_offer_stage(self) -> None:
            self.offer_stage.setVisible(False)
            self._active_offer_cards = []
            self.pick_watch_timer.stop()

        def _render_wishlist(self, plan: dict[str, Any]) -> None:
            self._clear_layout(self.wish_list_lay)
            wish = (plan.get("wishlist_by_rarity") or {}).get(self.active_wish_rarity) or []
            for r in wish[:4]:
                row_w = QFrame()
                row_w.setStyleSheet(
                    "background-color: rgba(11, 18, 32, 180); border-radius: 7px;"
                )
                row = QHBoxLayout(row_w)
                row.setContentsMargins(6, 4, 6, 4)
                row.setSpacing(7)

                ic = QLabel()
                ic.setFixedSize(26, 26)
                pm = self._aug_pixmap(str(r["augment_id"]), 26)
                if pm:
                    ic.setPixmap(pm)
                row.addWidget(ic)

                syn = float(r.get("synergy_bonus", 0))
                syn_html = (
                    f" <span style='color:#14d8c8;font-weight:bold;'>+{syn:.0f}协同</span>"
                    if syn > 0
                    else ""
                )
                wr = float(r.get("smoothed_win_rate", 0.5)) * 100
                bg_c, fg_c = _tier_colors(str(r.get("tier", "B")))
                txt = QLabel(
                    f"<b>{r['name']}</b>{syn_html}<br>"
                    f"<span style='color:#94a3b8;font-size:10px;'>胜率 {wr:.1f}% · {r.get('games', 0):,}场</span>"
                )
                row.addWidget(txt, 1)

                tier_lbl = QLabel(f"{r['tier']} {r['total_score']}")
                tier_lbl.setStyleSheet(
                    f"background:{bg_c};color:{fg_c};padding:2px 6px;border-radius:5px;font-weight:bold;font-size:10.5px;"
                )
                row.addWidget(tier_lbl)

                add_btn = QPushButton("+")
                add_btn.setFixedSize(24, 24)
                add_btn.setToolTip(f"手动录入「{r['name']}」")
                aid = str(r["augment_id"])
                add_btn.clicked.connect(lambda _=False, a=aid: self.confirm_pick(a))
                row.addWidget(add_btn)
                self.wish_list_lay.addWidget(row_w)

        def _on_live_payload(self, payload: dict[str, Any]) -> None:
            mode = payload.get("mode", "UNKNOWN")
            data = payload.get("data") or {}
            diag = payload.get("diagnostics") or {}
            plan = data.get("plan")

            if not plan:
                msg = data.get("message") or diag.get("lcu_status") or "请进入选人或海克斯大乱斗对局。"
                idle_sig = f"{mode}|{msg}"
                if idle_sig == self._last_rendered_idle_msg and self._last_plan is None:
                    return
                self._last_rendered_idle_msg = idle_sig
                self._last_rendered_plan_version = -1
                self._last_plan = None
                self._hide_offer_stage()
                self._last_rendered_offer_sig = ""
                self._last_auto_offer_sig = ""
                self.title_lbl.setText(f"⚡ 海克斯助手 ({mode})")
                self.champ_icon_lbl.clear()
                self.arch_lbl.setText("等待识别英雄...")
                self.playstyle_lbl.setText(msg)
                self.bench_lbl.setVisible(False)
                self.fun_lbl.setVisible(False)
                return

            # 关键性能优化：plan_version 未变化时直接跳过全部 Qt 控件销毁与重绘，杜绝游戏掉帧微卡！
            plan_version = int(data.get("plan_version", 0))
            if data.get("last_offer"):
                self._render_offer(data["last_offer"])
            if plan_version == self._last_rendered_plan_version and self._last_plan is not None:
                return
            self._last_rendered_plan_version = plan_version
            self._last_rendered_idle_msg = ""

            self._last_plan = plan
            cid = str(plan.get("champion_id", ""))
            cname = str(plan.get("champion_name", ""))
            self.title_lbl.setText(f"{cname} · 海克斯助手")

            cpm = self._load_local_or_remote_pixmap(
                champ_icon_dir / f"{cid}.png", str(plan.get("champion_icon_url", "")), 28
            )
            if cpm:
                self.champ_icon_lbl.setPixmap(cpm)

            self.arch_lbl.setText(f"⚡ 当前流派：{plan.get('locked_archetype', '常规强势流')}")

            # 渲染本局可选玩法流派按钮（默认上分常规 + 最多 2 个该英雄最契合的快乐整活流派）
            self._clear_layout(self.style_row)
            active_fb_id = plan.get("target_fun_build_id")
            default_btn = QPushButton("🏆 上分最优")
            if not active_fb_id:
                default_btn.setObjectName("primaryBtn")
            default_btn.clicked.connect(lambda: self.set_target_fun_build(None))
            self.style_row.addWidget(default_btn)

            for fb in (plan.get("fun_builds") or [])[:2]:
                fb_id = str(fb["id"])
                short_title = str(fb["title"]).split("·")[0][:8]
                btn = QPushButton(f"🎉 {short_title}")
                btn.setToolTip(f"{fb['title']}：{fb.get('subtitle', '')}\n点击锁定为本局目标流派")
                if active_fb_id == fb_id:
                    btn.setObjectName("primaryBtn")
                btn.clicked.connect(lambda _=False, fid=fb_id: self.set_target_fun_build(fid))
                self.style_row.addWidget(btn)
            self.style_row.addStretch()

            summary_lines = plan.get("playstyle_summary") or []
            self.playstyle_lbl.setText("\n".join(f"• {s}" for s in summary_lines[:2]))

            # 备选池排行
            bench = plan.get("bench_ranking") or []
            if bench:
                top_b = "  |  ".join(
                    f"{'★' if b['is_current'] else ''}{b['name']}({b['tier']})"
                    for b in bench[:4]
                )
                self.bench_lbl.setText(f"备选池强度：{top_b}")
                self.bench_lbl.setVisible(True)
            else:
                self.bench_lbl.setVisible(False)

            # 已选 4 槽位带图标（可点击撤销）
            self._clear_layout(self.selected_row)
            sel_augs = plan.get("selected_augments") or []
            for idx in range(4):
                if idx < len(sel_augs):
                    a = sel_augs[idx]
                    btn = QPushButton(f" {a['name'][:5]}")
                    pm = self._aug_pixmap(str(a["id"]), 20)
                    if pm:
                        btn.setIcon(QIcon(pm))
                    btn.setToolTip(f"已选「{a['name']}」· 点击可撤销")
                    aid = str(a["id"])
                    btn.clicked.connect(
                        lambda _=False, x=aid: self.remove_selected_augment(x)
                    )
                    self.selected_row.addWidget(btn)
                else:
                    slot = QLabel(f"#{idx+1} 空")
                    slot.setStyleSheet(
                        "color:#64748b; border:1px dashed #334155; border-radius:6px; padding:3px 7px; font-size:10.5px;"
                    )
                    self.selected_row.addWidget(slot)
            self.selected_row.addStretch()

            # 后续出装图标行
            self._clear_layout(self.items_row)
            for it in (plan.get("next_items") or [])[:4]:
                box = QVBoxLayout()
                box.setSpacing(2)
                ic = QLabel()
                ic.setFixedSize(34, 34)
                ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
                pm = self._load_local_or_remote_pixmap(
                    item_icon_dir / f"{it['item_id']}.png", str(it.get("icon_url", "")), 32
                )
                if pm:
                    ic.setPixmap(pm)
                nm = QLabel(str(it.get("name", ""))[:5])
                nm.setAlignment(Qt.AlignmentFlag.AlignCenter)
                nm.setStyleSheet(
                    f"font-size:10px; color:{'#34d399' if it.get('already_owned') else '#e2e8f0'};"
                )
                ic.setToolTip(f"{it.get('name', '')}\n{it.get('reason', '')}")
                box.addWidget(ic, 0, Qt.AlignmentFlag.AlignCenter)
                box.addWidget(nm, 0, Qt.AlignmentFlag.AlignCenter)
                self.items_row.addLayout(box)
            self.items_row.addStretch()

            tips = plan.get("counter_tips") or []
            self.counter_lbl.setText(f"对策：{tips[0]}" if tips else "")

            # 下一轮愿望单
            self._render_wishlist(plan)

            # 快乐整活套路
            funs = plan.get("fun_builds") or []
            if funs:
                fb = funs[0]
                miss = " / ".join((fb.get("missing_augments") or [])[:3])
                self.fun_lbl.setText(
                    f"🎉 整活推荐【{fb['title']}】· 追卡：{miss}\n{fb.get('playstyle_tip', '')}"
                )
                self.fun_lbl.setVisible(True)
            else:
                self.fun_lbl.setVisible(False)

            if data.get("last_offer"):
                self._render_offer(data["last_offer"])

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    win = CombatOverlayWindow()
    win.move(24, 64)
    win.show()
    return app.exec()


def cli_overlay() -> None:
    """独立命令入口（默认直接启动单进程一体化桌面助手）。"""
    from lol_helper.desktop_app import cli_desktop

    cli_desktop()
