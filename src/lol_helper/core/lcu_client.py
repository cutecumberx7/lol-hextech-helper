from __future__ import annotations

import base64
import logging
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from lol_helper.config import AppConfig
from lol_helper.core.models import GameModeType, GamePhase

logger = logging.getLogger(__name__)

APP_PORT_RE = re.compile(r"--app-port=(\d+)")
AUTH_TOKEN_RE = re.compile(r"--remoting-auth-token=([\w-]+)")


@dataclass(slots=True)
class LcuCredentials:
    port: int
    password: str
    protocol: str = "https"
    source: str = "lockfile"

    @property
    def base_url(self) -> str:
        return f"{self.protocol}://127.0.0.1:{self.port}"

    @property
    def auth_header(self) -> str:
        token = base64.b64encode(f"riot:{self.password}".encode("utf-8")).decode("ascii")
        return f"Basic {token}"


def parse_lockfile(path: Path) -> LcuCredentials | None:
    try:
        raw = path.read_text(encoding="utf-8", errors="ignore").strip()
        parts = raw.split(":")
        if len(parts) < 5:
            return None
        return LcuCredentials(
            port=int(parts[2]),
            password=parts[3],
            protocol=parts[4],
            source=f"lockfile:{path}",
        )
    except Exception:
        return None


def _registry_lol_dirs() -> list[Path]:
    """从 Windows 注册表读取国服英雄联盟安装目录（免管理员权限）。"""
    if sys.platform != "win32":
        return []
    dirs: list[Path] = []
    try:
        import winreg  # type: ignore[import-not-found]

        reg_targets = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Tencent\LOL", "InstallPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Tencent\LOL", "InstallPath"),
            (winreg.HKEY_CURRENT_USER, r"Software\Tencent\LOL", "InstallPath"),
            (winreg.HKEY_CURRENT_USER, r"Software\Tencent\WeGame", "GameInstallPath"),
        ]
        for hive, subkey, value_name in reg_targets:
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, value_name)
                    if isinstance(val, str) and val.strip():
                        p = Path(val.strip())
                        dirs.append(p)
                        dirs.append(p / "英雄联盟")
            except OSError:
                continue
    except Exception:
        pass
    return dirs


def _scan_all_drives_lockfiles() -> list[Path]:
    """扫描 Windows 所有盘符下常见的国服 WeGame / 腾讯游戏 / Riot 安装路径。"""
    if sys.platform != "win32":
        return []
    rel_patterns = (
        r"WeGameApps\英雄联盟\LeagueClient\lockfile",
        r"WeGameApps\英雄联盟\lockfile",
        r"腾讯游戏\英雄联盟\LeagueClient\lockfile",
        r"Tencent Games\英雄联盟\LeagueClient\lockfile",
        r"英雄联盟\LeagueClient\lockfile",
        r"Games\英雄联盟\LeagueClient\lockfile",
        r"Games\WeGameApps\英雄联盟\LeagueClient\lockfile",
        r"Program Files\腾讯游戏\英雄联盟\LeagueClient\lockfile",
        r"Program Files (x86)\腾讯游戏\英雄联盟\LeagueClient\lockfile",
        r"Program Files\WeGameApps\英雄联盟\LeagueClient\lockfile",
        r"Riot Games\League of Legends\lockfile",
    )
    found: list[Path] = []
    for code in range(ord("C"), ord("Z") + 1):
        drive = Path(f"{chr(code)}:\\")
        if not drive.exists():
            continue
        for rel in rel_patterns:
            candidate = drive / rel
            if candidate.exists():
                found.append(candidate)
    return found


def discover_lockfile(config: AppConfig) -> Path | None:
    """国服多策略 lockfile 探测：显式配置 -> 注册表 -> 进程目录 -> 全盘常见路径。"""
    if config.lockfile_path:
        p = Path(config.lockfile_path)
        if p.exists():
            return p

    for reg_dir in _registry_lol_dirs():
        for sub in ("LeagueClient/lockfile", "lockfile"):
            p = reg_dir / sub
            if p.exists():
                return p

    for candidate in config.cn_lockfile_candidates:
        p = Path(candidate)
        if p.exists():
            return p

    try:
        import psutil  # type: ignore[import-untyped]

        for proc in psutil.process_iter(["name", "exe"]):
            name = (proc.info.get("name") or "").lower()
            if name in {"leagueclientux.exe", "leagueclient.exe", "leagueclient"}:
                exe = proc.info.get("exe")
                if exe:
                    lf = Path(exe).parent / "lockfile"
                    if lf.exists():
                        return lf
    except Exception:
        pass

    for lf in _scan_all_drives_lockfiles():
        return lf

    return None


_LAST_PS_PROBE_TS: float = 0.0


def _is_league_ux_running() -> bool:
    """用 psutil 轻量判断 LeagueClientUx.exe 是否存在（避免未开游戏时白调 PowerShell）。"""
    try:
        import psutil  # type: ignore[import-untyped]

        for proc in psutil.process_iter(["name"]):
            name = (proc.info.get("name") or "").lower()
            if name in {"leagueclientux.exe", "leagueclientux"}:
                return True
        return False
    except Exception:
        # psutil 未安装时允许继续走兜底
        return True


def discover_from_process_cmdline() -> LcuCredentials | None:
    """备用方案：从 LeagueClientUx.exe 命令行参数提取 --app-port 与 --remoting-auth-token。"""
    global _LAST_PS_PROBE_TS

    # 1. 先试 psutil（纯内存 API，绝不弹任何窗口）
    try:
        import psutil  # type: ignore[import-untyped]

        for proc in psutil.process_iter(["name", "cmdline"]):
            name = (proc.info.get("name") or "").lower()
            if name in {"leagueclientux.exe", "leagueclientux"}:
                cmdline = " ".join(proc.info.get("cmdline") or [])
                pm = APP_PORT_RE.search(cmdline)
                tm = AUTH_TOKEN_RE.search(cmdline)
                if pm and tm:
                    return LcuCredentials(
                        port=int(pm.group(1)),
                        password=tm.group(1),
                        source="cmdline:psutil",
                    )
    except Exception:
        pass

    # 2. Windows 兜底：仅在 LeagueClientUx.exe 确实存在且距离上次超过 8 秒时，静默无窗口调用 PowerShell
    if sys.platform == "win32" and _is_league_ux_running():
        now = time.monotonic()
        if now - _LAST_PS_PROBE_TS < 8.0:
            return None
        _LAST_PS_PROBE_TS = now
        try:
            cmd = [
                "powershell",
                "-NoProfile",
                "-WindowStyle",
                "Hidden",
                "-Command",
                "(Get-CimInstance Win32_Process -Filter \"name='LeagueClientUx.exe'\").CommandLine",
            ]
            startupinfo = subprocess.STARTUPINFO()  # type: ignore[attr-defined]
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW  # type: ignore[attr-defined]
            startupinfo.wShowWindow = 0
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            out = subprocess.check_output(
                cmd,
                text=True,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                timeout=3.0,
                startupinfo=startupinfo,
                creationflags=creationflags,
            )
            pm = APP_PORT_RE.search(out)
            tm = AUTH_TOKEN_RE.search(out)
            if pm and tm:
                return LcuCredentials(
                    port=int(pm.group(1)),
                    password=tm.group(1),
                    source="cmdline:powershell",
                )
        except Exception:
            pass

    return None


def classify_game_mode(raw_mode: str, queue_id: int | None = None) -> GameModeType:
    mode_upper = (raw_mode or "").upper()
    # 海克斯大乱斗：官方 queueId=2400，gameMode 常为 KIWI；
    # 局内 2999 端口有时也上报 ARAM，因此把 ARAM/KIWI/MAYHEM 统一归入海克斯大乱斗模块
    if queue_id in {2400, 450}:
        return GameModeType.HEXTECH_ARAM
    if any(k in mode_upper for k in ("KIWI", "MAYHEM", "HEXTECH", "ARAM")):
        return GameModeType.HEXTECH_ARAM
    if mode_upper in {"CLASSIC", "SWIFTPLAY"}:
        return GameModeType.CLASSIC
    if queue_id in {400, 420, 430, 440, 490}:
        return GameModeType.CLASSIC
    return GameModeType.UNKNOWN


class LcuClient:
    """只读 LCU 本地客户端连接器（零写入、零注入）。"""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._creds: LcuCredentials | None = None
        self._http: httpx.Client | None = None
        self.last_status: str = "尚未探测到英雄联盟客户端"

    def _reset_http(self) -> None:
        if self._http is not None:
            try:
                self._http.close()
            except Exception:
                pass
            self._http = None

    @property
    def connected(self) -> bool:
        return self._creds is not None

    def connect(self) -> bool:
        lf = discover_lockfile(self.config)
        if lf:
            creds = parse_lockfile(lf)
            if creds:
                self._creds = creds
                self.last_status = f"已通过 lockfile 连接 LCU (端口 {creds.port}, {lf})"
                return True

        creds = discover_from_process_cmdline()
        if creds:
            self._creds = creds
            self.last_status = f"已通过进程参数连接 LCU (端口 {creds.port}, {creds.source})"
            return True

        self._creds = None
        self.last_status = (
            "未检测到英雄联盟客户端 LCU 凭证。"
            "若游戏已开，请尝试：1) 右键“以管理员身份运行”启动脚本；"
            "2) 或设置环境变量 LOL_LOCKFILE_PATH 指向 英雄联盟\\LeagueClient\\lockfile"
        )
        return False

    def _get(self, path: str) -> Any | None:
        if self._creds is None and not self.connect():
            return None
        assert self._creds is not None
        try:
            if self._http is None:
                self._http = httpx.Client(
                    base_url=self._creds.base_url,
                    headers={"Authorization": self._creds.auth_header},
                    verify=False,
                    trust_env=False,
                    timeout=2.0,
                )
            resp = self._http.get(path)
            if resp.status_code == 200:
                return resp.json()
            return None
        except Exception:
            self._creds = None
            self._reset_http()
            return None

    def get_current_summoner(self) -> dict[str, Any] | None:
        data = self._get("/lol-summoner/v1/current-summoner")
        return data if isinstance(data, dict) else None

    def get_gameflow_phase(self) -> GamePhase:
        raw = self._get("/lol-gameflow/v1/gameflow-phase")
        if not isinstance(raw, str):
            return GamePhase.NONE
        mapping = {
            "Lobby": GamePhase.LOBBY,
            "Matchmaking": GamePhase.LOBBY,
            "ReadyCheck": GamePhase.LOBBY,
            "ChampSelect": GamePhase.CHAMP_SELECT,
            "InProgress": GamePhase.IN_PROGRESS,
            "GameStart": GamePhase.IN_PROGRESS,
            "Reconnect": GamePhase.IN_PROGRESS,
            "WaitingForStats": GamePhase.END_OF_GAME,
            "PreEndOfGame": GamePhase.END_OF_GAME,
            "EndOfGame": GamePhase.END_OF_GAME,
        }
        return mapping.get(raw, GamePhase.NONE)

    def get_gameflow_session(self) -> dict[str, Any] | None:
        data = self._get("/lol-gameflow/v1/session")
        return data if isinstance(data, dict) else None

    def get_champ_select_state(self) -> dict[str, Any] | None:
        session = self._get("/lol-champ-select/v1/session")
        if not isinstance(session, dict):
            return None

        local_cell = session.get("localPlayerCellId")
        my_champ_id: str | None = None
        allies: list[str] = []
        for member in session.get("myTeam", []):
            cid = member.get("championId")
            if cid and int(cid) > 0:
                allies.append(str(cid))
                if member.get("cellId") == local_cell:
                    my_champ_id = str(cid)

        # 兼容部分模式中刚点选尚未锁定时放在 actions 里的 championId
        if not my_champ_id and local_cell is not None:
            for action_group in session.get("actions", []):
                if not isinstance(action_group, list):
                    continue
                for act in action_group:
                    if act.get("actorCellId") == local_cell and act.get("championId"):
                        cid = int(act["championId"])
                        if cid > 0:
                            my_champ_id = str(cid)

        bench: list[str] = [
            str(b.get("championId"))
            for b in session.get("benchChampions", [])
            if b.get("championId") and int(b.get("championId")) > 0
        ]
        return {
            "champion_id": my_champ_id,
            "ally_champion_ids": allies,
            "bench_champion_ids": bench,
        }

    def extract_in_progress_from_session(
        self, session: dict[str, Any]
    ) -> dict[str, Any] | None:
        """当 2999 接口处于加载界面返回 404 时，直接从 LCU gameflow session 提取己方英雄与敌我10人阵容！"""
        me = self.get_current_summoner() or {}
        my_puuid = str(me.get("puuid") or "")
        my_sid = me.get("summonerId")

        game_data = session.get("gameData") or {}
        team_one = game_data.get("teamOne") or []
        team_two = game_data.get("teamTwo") or []
        if not team_one and not team_two:
            return None

        def is_me(p: dict[str, Any]) -> bool:
            if my_puuid and str(p.get("puuid") or "") == my_puuid:
                return True
            if my_sid is not None and p.get("summonerId") == my_sid:
                return True
            return False

        my_champ_id: str | None = None
        ally_ids: list[str] = []
        enemy_ids: list[str] = []

        in_one = any(is_me(p) for p in team_one)
        in_two = any(is_me(p) for p in team_two)
        my_team = team_one if in_one else (team_two if in_two else [])
        enemy_team = team_two if in_one else (team_one if in_two else [])

        for p in my_team:
            cid = p.get("championId")
            if cid and int(cid) > 0:
                ally_ids.append(str(cid))
                if is_me(p):
                    my_champ_id = str(cid)

        for p in enemy_team:
            cid = p.get("championId")
            if cid and int(cid) > 0:
                enemy_ids.append(str(cid))

        if not my_champ_id:
            return None
        return {
            "champion_id": my_champ_id,
            "ally_champion_ids": ally_ids,
            "enemy_champion_ids": enemy_ids,
        }
