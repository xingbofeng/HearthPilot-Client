"""Shared runtime state, config persistence, logging buffer, and stdout capture for the desktop engine."""

from __future__ import annotations

import ctypes
import json
import ntpath
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from hpc_operator.core.log_tail import bounded_log_text, log_page
from hpc_operator.paths import resolve_project_root, resolve_runtime_dir
from hpc_operator.perception import config as cfg_mod
from hpc_operator.perception import hs_logging, version
from hpc_operator.telemetry import action_feed, battle_record
from hpc_operator.telemetry.log_classifier import classify_log_entry

REPO_ROOT = resolve_project_root()
ROOT = resolve_runtime_dir()
LOG_DIR = ROOT / "logs"
RUNTIME_LOG = ROOT / "ui_log_last.txt"
CONFIG_PATH = ROOT / "ui_config.json"

BATTLE_LOG_PREFIX = "对战日志_"
BATTLE_RECORD_SUFFIX = ".jsonl"
STOP_HOTKEY_DISPLAY = "Ctrl+Q"
CLOSE_ADVISOR_ERROR = "请先关闭只读推荐。"
SERVER_STARTED_AT = time.time()

STATE_LABELS = {
    "": "待机",
    "Leave Hearth Stone": "炉石未运行",
    "Wait main menu": "等待主菜单",
    "Main Menu": "主菜单",
    "Choosing Hero": "选择职业",
    "Match Opponent": "匹配对手",
    "Choosing Card": "换牌阶段",
    "Battling": "对战中",
    "Quitting Battle": "对局结算",
    "ERROR": "状态异常",
}

DEFAULT_CONFIG = {
    "name": "",
    "log_root": "",
    "schedule_start": None,
    "schedule_end": None,
    "human_like": {**cfg_mod.DEFAULT_HUMAN_LIKE, **cfg_mod.DEFAULT_HUMAN_LIKE_EXTRAS},
    "user_priority": dict(cfg_mod.DEFAULT_USER_PRIORITY),
    "auto_concede": dict(cfg_mod.DEFAULT_AUTO_CONCEDE),
    "auto_surrender": dict(cfg_mod.DEFAULT_AUTO_SURRENDER),
    "rank_stop": dict(cfg_mod.DEFAULT_RANK_STOP),
    "resident": dict(cfg_mod.DEFAULT_RESIDENT),
}


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value or "").strip().lower()
    return text in ("1", "on", "true", "yes", "y", "开", "开启", "启用")


def hot_requested(body: Any) -> bool:
    try:
        return bool((body or {}).get("hot"))
    except Exception:
        return False


def is_admin() -> bool:
    if sys.platform == "darwin":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


IS_ADMIN = is_admin()


_ELEVATED_CACHE: dict[str, tuple[float, Optional[bool]]] = {}


def is_process_elevated(process_name: str = "Hearthstone.exe") -> Optional[bool]:
    """Check on Windows whether a running process (e.g. Hearthstone.exe) is elevated (UIPI check).

    Returns True if elevated, False if running as standard user, or None if not running / non-Windows.
    """
    if sys.platform != "win32":
        return None
    low = process_name.lower()
    now = time.monotonic()
    cached = _ELEVATED_CACHE.get(low)
    if cached is not None and (now - cached[0]) < 2.0:
        return cached[1]

    target_pid: Optional[int] = None
    # Fast path for Hearthstone: FindWindow + GetWindowThreadProcessId (< 0.1ms vs ~380ms process_iter).
    if low == "hearthstone.exe":
        try:
            import win32gui
            import win32process

            for title in ("炉石传说", "《爐石戰記》", "Hearthstone"):
                hwnd = win32gui.FindWindow(None, title)
                if hwnd:
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    if pid and pid > 0:
                        target_pid = int(pid)
                        break
        except Exception:
            pass

    if target_pid is None:
        try:
            import psutil
        except ImportError:
            return None
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                if str(proc.info.get("name") or "").lower() == low:
                    target_pid = int(proc.info["pid"])
                    break
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

    if target_pid is None:
        _ELEVATED_CACHE[low] = (now, None)
        return None

    result: Optional[bool] = None
    try:
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        TOKEN_QUERY = 0x0008
        TokenElevation = 20
        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, target_pid)
        if not hproc:
            # Access denied opening a higher-integrity process from a non-admin token -> elevated
            err = ctypes.get_last_error()
            result = True if err == 5 else None
        else:
            try:
                htoken = ctypes.c_void_p()
                if not advapi32.OpenProcessToken(hproc, TOKEN_QUERY, ctypes.byref(htoken)):
                    result = True if not IS_ADMIN else None
                else:
                    try:
                        elevation = ctypes.c_uint32(0)
                        ret_len = ctypes.c_uint32(0)
                        ok = advapi32.GetTokenInformation(
                            htoken,
                            TokenElevation,
                            ctypes.byref(elevation),
                            ctypes.sizeof(elevation),
                            ctypes.byref(ret_len),
                        )
                        if ok:
                            result = bool(elevation.value)
                    finally:
                        kernel32.CloseHandle(htoken)
            finally:
                kernel32.CloseHandle(hproc)
    except Exception:
        result = None
    _ELEVATED_CACHE[low] = (now, result)
    return result


# ---------------------------------------------------------------- Controller & Shared Locks
class Controller:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.fsm: Any = None
        self.automation_thread: Optional[threading.Thread] = None
        self.advisor: Any = None
        self.run_id: int = 0
        self.scheduler_thread: Optional[threading.Thread] = None
        self.starting: bool = False
        self.phase: str = "idle"  # idle | waiting | playing | stopping | finished
        self.stopped_by: Optional[str] = None
        self.schedule: dict[str, Any] = {"start": None, "end": None}
        self.last_error: Optional[str] = None
        self.last_summary: Optional[dict[str, Any]] = None
        self.hotkey_registered: bool = False
        self.prepared: bool = False


CTRL = Controller()

ENTER_LOCK = threading.Lock()
ENTER_STATE: dict[str, Any] = {
    "running": False,
    "stage": "",
    "ok": None,
    "message": "",
    "steps": [],
    "started_at": None,
    "finished_at": None,
}

RESTART_LOCK = threading.Lock()
RESTART_STATE: dict[str, Any] = {
    "running": False,
    "source": None,
    "stage": None,
    "ok": None,
    "message": None,
    "started_at": None,
    "finished_at": None,
}

LIVE_SERVICES_CACHE: dict[str, Any] = {
    "ts": 0.0,
    "pilot_ts": 0.0,
    "pilot_ready": True,
    "pilot_detail": "",
    "items": [],
}

_MACOS_CAFFEINATE_PROC: Optional[subprocess.Popen] = None


def ensure_macos_awake() -> None:
    """Keep macOS awake during active automation, training, or schedules via caffeinate."""
    global _MACOS_CAFFEINATE_PROC
    if sys.platform != "darwin":
        return
    if _MACOS_CAFFEINATE_PROC is not None and _MACOS_CAFFEINATE_PROC.poll() is None:
        return
    try:
        _MACOS_CAFFEINATE_PROC = subprocess.Popen(
            ["/usr/bin/caffeinate", "-di", "-w", str(os.getpid())],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        _MACOS_CAFFEINATE_PROC = None


def current_match_id() -> Optional[str]:
    advisor = CTRL.advisor
    if advisor is not None:
        return (advisor.match or {}).get("id")
    if CTRL.automation_thread is not None:
        st = getattr(CTRL.fsm, "log_state", None)
        return f"{CTRL.run_id}-{getattr(st, 'game_generation', 0)}"
    return None


def restart_begin(source: str) -> None:
    RESTART_STATE.update(
        {
            "running": True,
            "source": source,
            "stage": "restarting",
            "ok": None,
            "message": None,
            "started_at": now_iso(),
            "finished_at": None,
        }
    )


def restart_stage(stage: str) -> None:
    RESTART_STATE["stage"] = stage


def restart_finish(stage: str, ok: bool, message: str) -> None:
    RESTART_STATE.update(
        {
            "running": False,
            "stage": stage,
            "ok": bool(ok),
            "message": message,
            "finished_at": now_iso(),
        }
    )


def restart_snapshot() -> dict[str, Any]:
    with RESTART_LOCK:
        return dict(RESTART_STATE)


# ---------------------------------------------------------------- Structured Battle Logs
_battle_ctx: dict[str, Any] = {}
_battle_appender = battle_record.AutoAppender()
_battle_flush_lock = threading.Lock()
_APP_LABEL = f"{version.NAME} {version.version_label()}"


def _battle_meta() -> dict[str, Any]:
    return battle_record.meta_obj(app=_APP_LABEL)


def _battle_record_path() -> Optional[Path]:
    stamp = battle_record.session_stamp()
    if not stamp:
        return None
    return LOG_DIR / f"{BATTLE_LOG_PREFIX}{stamp}{BATTLE_RECORD_SUFFIX}"


def begin_battle_session() -> str:
    battle_record.start_session()
    stamp = battle_record.session_stamp()
    _battle_ctx.clear()
    try:
        _battle_appender.reset()
    except Exception:
        pass
    try:
        from hpc_operator.core.bootstrap.logging_setup import get_runtime

        rt = get_runtime(ROOT)
        rt.configure(app_label=_APP_LABEL, install_hooks=True)
        rt.start_session(stamp or datetime.now().strftime("%Y%m%d_%H%M%S"))
    except Exception:
        pass
    try:
        threading.Thread(
            target=run_log_cleanup,
            kwargs={"force": False},
            name="hs-log-cleanup",
            daemon=True,
        ).start()
    except Exception:
        pass
    return stamp or ""


def flush_battle_blocks() -> None:
    try:
        path = _battle_record_path()
        if path is None:
            return
        with _battle_flush_lock:
            blocks = battle_record.build_blocks(battle_record.records())
            _battle_appender.flush(path, blocks, meta=_battle_meta())
    except Exception:
        pass


def _record_battle(level: str, msg: str) -> None:
    try:
        info = battle_record.classify(msg, level)
        battle_record.record(level, msg)
        kind = info.get("kind")
        if kind == "turn":
            _battle_ctx["turn"] = info.get("turn")
            flush_battle_blocks()
            try:
                from hpc_operator.core.adapters.diag import context as _diag_ctx

                _diag_ctx.bind_turn(info.get("turn"))
            except Exception:
                pass
        elif kind == "phase":
            _battle_ctx["phase"] = info.get("phase")
            try:
                from hpc_operator.core.adapters.diag import context as _diag_ctx

                _diag_ctx.bind_phase(info.get("phase") or "")
            except Exception:
                pass
        elif kind == "recommendation":
            _battle_ctx["instruction"] = info.get("instruction")
            _battle_ctx["raw"] = []
            try:
                from hpc_operator.core.adapters.diag import context as _diag_ctx

                _diag_ctx.bind_instruction(info.get("instruction") or "", [])
            except Exception:
                pass
        elif kind == "recommendation_raw":
            text = info.get("text") or ""
            raw = _battle_ctx.setdefault("raw", [])
            if text and text not in raw:
                raw.append(text)
            try:
                from hpc_operator.core.adapters.diag import context as _diag_ctx

                _diag_ctx.bind_instruction(_battle_ctx.get("instruction") or "", raw)
            except Exception:
                pass
        try:
            from hpc_operator.core.bootstrap.logging_setup import get_runtime

            get_runtime(ROOT).ingest(level, msg)
        except Exception:
            pass
    except Exception:
        pass


# ---------------------------------------------------------------- Ring-Buffer Log Stream
_log_seq = 0
_log_stream_id = secrets.token_hex(8)
_log_buffer: deque[dict[str, Any]] = deque(maxlen=max(0, min(cfg_mod.LOG_BUFFER_SIZE, 3000)))
_log_lock = threading.Lock()

LOG_TRIM_BYTES = 2 * 1024 * 1024
LOG_TRIM_KEEP_LINES = 800
LOG_TRIM_MIN_INTERVAL = 60.0
LOG_TRIM_KEEP_BYTES = 512 * 1024
_log_trim_lock = threading.Lock()
_log_trim_at = [0.0]

LOG_CLEANUP_MIN_INTERVAL = 6 * 3600.0
_log_cleanup_lock = threading.Lock()
_log_cleanup_at = [0.0]


def run_log_cleanup(log_root: str = "", *, force: bool = False) -> dict[str, Any]:
    """Run safe cross-session retention for app logs & old Hearthstone sessions (throttled every 6h)."""
    now = time.time()
    with _log_cleanup_lock:
        if not force and (now - _log_cleanup_at[0]) < LOG_CLEANUP_MIN_INTERVAL:
            return {"skipped": True, "total_freed_bytes": 0, "total_removed_items": 0}
        _log_cleanup_at[0] = now

    hs_root = str(log_root or "").strip()
    if not hs_root:
        try:
            hs_root = str(load_config().get("log_root") or "").strip()
        except Exception:
            hs_root = ""
    try:
        from hpc_operator.perception.log_cleanup import run_log_retention

        res = run_log_retention(
            LOG_DIR,
            hs_root or None,
            active_session=battle_record.session_stamp(),
            now=now,
        )
    except Exception as exc:
        return {"error": str(exc), "total_freed_bytes": 0, "total_removed_items": 0}

    freed = int(res.get("total_freed_bytes") or 0)
    removed = int(res.get("total_removed_items") or 0)
    if removed > 0 or freed > 0:
        app_cnt = int((res.get("app") or {}).get("removed_files", 0)) + int(
            (res.get("app") or {}).get("removed_dirs", 0)
        )
        hs_cnt = int((res.get("hearthstone") or {}).get("removed_dirs", 0))
        freed_mb = freed / (1024.0 * 1024.0)
        parts = []
        if app_cnt > 0:
            parts.append(f"HPC 历史日志 {app_cnt} 项")
        if hs_cnt > 0:
            parts.append(f"炉石旧会话目录 {hs_cnt} 个")
        detail = "、".join(parts) or f"{removed} 项"
        log("SYS", f"[日志清理] 已自动清理{detail}，释放 {freed_mb:.1f} MB 磁盘空间。")
    return res


def _trim_runtime_log(path: Path, now: float) -> bool:
    _log_trim_at[0] = now
    try:
        if path.stat().st_size <= LOG_TRIM_BYTES:
            return False
    except OSError:
        return False
    with _log_trim_lock:
        hs_logging.close_runtime_log()
        return hs_logging.trim_runtime_log_bytes(
            path,
            max_bytes=LOG_TRIM_BYTES,
            keep_bytes=LOG_TRIM_KEEP_BYTES,
            keep_lines=LOG_TRIM_KEEP_LINES,
        )


def log(level: str, msg: str) -> None:
    global _log_seq
    raw_text = str(msg)
    text = hs_logging.strip_log_prefixes(raw_text) or raw_text
    retained_text = bounded_log_text(text)
    ctx = hs_logging.current_context_tag()
    display_text = bounded_log_text(f"{ctx} {retained_text}") if ctx else retained_text
    try:
        meta = classify_log_entry(level, retained_text)
    except Exception:
        meta = {}
    entry: dict[str, Any] = {
        "seq": 0,
        "t": datetime.now().strftime("%H:%M:%S"),
        "level": level,
        "msg": display_text,
        "match_id": current_match_id(),
    }
    if meta:
        entry.update(meta)
    with _log_lock:
        _log_seq += 1
        entry["seq"] = _log_seq
        _log_buffer.append(entry)
    try:
        action_feed.push(retained_text, level)
    except Exception:
        pass
    _record_battle(level, retained_text)
    path = RUNTIME_LOG
    hs_logging.write_runtime_log(path, level, text)
    now = time.time()
    if now - _log_trim_at[0] >= LOG_TRIM_MIN_INTERVAL:
        _trim_runtime_log(path, now)


def take_logs_after(seq: int) -> tuple[list[dict[str, Any]], int]:
    with _log_lock:
        lines = [e for e in _log_buffer if e["seq"] > seq]
        return lines, _log_seq


def get_logs_page(seq: int, client_stream: str) -> dict[str, Any]:
    with _log_lock:
        return log_page(_log_buffer, _log_seq, _log_stream_id, seq, client_stream)


# ---------------------------------------------------------------- Stdout Tee Capture
_stdout_original: Any = None
_TEE_LEVELS = (("ERROR]", "ERROR"), ("WARN]", "WARN"), ("DEBUG]", "DEBUG"), ("SYS]", "SYS"))


class _TeeStream:
    """Capture automation print() output into the UI log buffer (never touches JSON-RPC fd)."""

    def __init__(self, original: Any) -> None:
        self._original = original
        self._echo_original = os.environ.get("HEARTHPILOT_CLIENT_NO_STDOUT_ECHO") != "1"

    def write(self, text: str) -> int:
        if self._echo_original and self._original is not None:
            try:
                self._original.write(text)
            except Exception:
                pass
        if not text or text == "\n":
            return len(text)
        s = str(text)
        if not s.strip():
            return len(text)
        for line in s.splitlines():
            stripped = line.rstrip()
            if stripped.strip():
                line_level = "INFO"
                for marker, lv in _TEE_LEVELS:
                    if marker in stripped:
                        line_level = lv
                        break
                log(line_level, stripped)
        return len(text)

    def flush(self) -> None:
        try:
            if self._original is not None:
                self._original.flush()
        except Exception:
            pass

    def isatty(self) -> bool:
        return bool(getattr(self._original, "isatty", lambda: False)())

    def fileno(self) -> int:
        return int(getattr(self._original, "fileno", lambda: -1)())


def stdout_capture_start() -> None:
    global _stdout_original
    if _stdout_original is not None:
        return
    _stdout_original = sys.stdout
    sys.stdout = _TeeStream(_stdout_original)  # type: ignore[assignment]


def stdout_capture_stop() -> None:
    global _stdout_original
    if _stdout_original is None:
        return
    try:
        sys.stdout = _stdout_original
    finally:
        _stdout_original = None


# ---------------------------------------------------------------- Config & BattleTag Detection
_BATTLETAG_CHOICE_RE = re.compile(
    r"DebugPrintEntityChoices\(\)\s*-\s*id=(\d+)\s+Player=([^\s\r\n]+#\d+)"
)
_SEND_CHOICES_ID_RE = re.compile(r"SendChoices\(\)\s*-\s*id=(\d+)\b")
_GAME_PLAYER_NAME_RE = re.compile(
    r"DebugPrintGame\(\)\s*-\s*PlayerID=([12]),\s*PlayerName=(.+?)\s*$"
)
_BATTLETAG_EXACT_RE = re.compile(r"^[^\s\r\n]+#\d+$")


def detect_default_log_root() -> str:
    cfg_root = str(getattr(cfg_mod, "HEARTHSTONE_LOG_ROOT", "") or "")
    default_root = ""
    candidates: list[str] = []
    if cfg_root:
        candidates.append(cfg_root)
    if sys.platform == "darwin":
        default_root = "/Applications/Hearthstone/Logs"
        candidates.extend(
            [
                default_root,
                str(Path.home() / "Applications" / "Hearthstone" / "Logs"),
                str(Path.home() / "Library" / "Logs" / "Blizzard Entertainment" / "Hearthstone"),
            ]
        )
    elif sys.platform == "win32":
        program_files = os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
        default_root = ntpath.join(program_files, "Hearthstone", "Logs")
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            candidates.append(str(Path(local_app) / "Blizzard" / "Hearthstone" / "Logs"))
        candidates.extend([default_root, r"D:\Hearthstone\Logs"])
    for cand in candidates:
        if not cand:
            continue
        try:
            if Path(cand).is_dir():
                return cand
        except OSError:
            continue
    return cfg_root or default_root


def extract_local_battletag_from_power_log(chunk: str) -> str:
    """Extract the local player's BattleTag using SendChoices & DebugPrintGame client-local signals."""
    choices_by_id: dict[str, str] = {}
    last_sent_tag = ""
    game_players: dict[str, str] = {}
    last_unique_game_tag = ""

    for line in chunk.splitlines():
        if "CREATE_GAME" in line:
            choices_by_id.clear()
            game_players.clear()
            continue

        m_choice = _BATTLETAG_CHOICE_RE.search(line)
        if m_choice:
            cid, tag = m_choice.group(1), m_choice.group(2).strip()
            if tag and tag != "UNKNOWN HUMAN PLAYER":
                choices_by_id[cid] = tag
            continue

        m_send = _SEND_CHOICES_ID_RE.search(line)
        if m_send:
            tag = choices_by_id.get(m_send.group(1), "")
            if tag:
                last_sent_tag = tag
            continue

        m_gp = _GAME_PLAYER_NAME_RE.search(line)
        if m_gp:
            pid, pname = m_gp.group(1), m_gp.group(2).strip()
            if pid == "1" and "1" in game_players:
                game_players.clear()
            game_players[pid] = pname
            if "1" in game_players and "2" in game_players:
                names = [game_players["1"], game_players["2"]]
                unknowns = [n for n in names if "UNKNOWN HUMAN PLAYER" in n.upper()]
                reals = [n for n in names if _BATTLETAG_EXACT_RE.match(n)]
                if len(unknowns) == 1 and len(reals) == 1:
                    last_unique_game_tag = reals[0]

    return last_sent_tag or last_unique_game_tag


def detect_local_battletag(log_root: str) -> str:
    if not log_root:
        return ""
    root_path = Path(log_root)
    try:
        if not root_path.is_dir():
            return ""
        log_dirs = sorted(
            (p for p in root_path.glob("Hearthstone_*") if p.is_dir()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return ""
    for d in log_dirs[:4]:
        plog = d / "Power.log"
        if not plog.is_file():
            continue
        try:
            size = plog.stat().st_size
            tail_bytes = 4 * 1024 * 1024
            head_bytes = 2 * 1024 * 1024
            with plog.open("rb") as fh:
                if size > tail_bytes:
                    fh.seek(size - tail_bytes)
                chunk = fh.read().decode("utf-8", errors="ignore")
                tag = extract_local_battletag_from_power_log(chunk)
                if tag:
                    return tag
                if size > tail_bytes:
                    fh.seek(0)
                    head_chunk = fh.read(head_bytes).decode("utf-8", errors="ignore")
                    tag = extract_local_battletag_from_power_log(head_chunk)
                    if tag:
                        return tag
        except OSError:
            continue
    return ""


def load_config() -> dict[str, Any]:
    with cfg_mod._UI_CONFIG_LOCK:
        raw_exists = CONFIG_PATH.is_file()
        data, parse_failed = cfg_mod._read_ui_config_file(CONFIG_PATH)
        merged = {**DEFAULT_CONFIG, **data}
        dirty = False
        if not str(merged.get("log_root") or "").strip():
            detected_root = detect_default_log_root()
            if detected_root:
                merged["log_root"] = detected_root
                dirty = True
        if not str(merged.get("name") or "").strip():
            detected_tag = detect_local_battletag(str(merged.get("log_root") or ""))
            if detected_tag:
                merged["name"] = detected_tag
                dirty = True
        if parse_failed:
            log("WARN", "读取 ui_config.json 失败，已保留原文件不覆盖。")
            return merged
        if dirty and (
            not raw_exists
            or not str(data.get("log_root") or "").strip()
            or not str(data.get("name") or "").strip()
        ):
            save_config(merged)
        return merged


def save_config(cfg: dict[str, Any]) -> None:
    try:
        cfg_mod.atomic_write_ui_config(cfg, CONFIG_PATH)
    except Exception as exc:
        log("WARN", f"配置保存失败：{exc}")


def save_config_keys(patch: dict[str, Any]) -> dict[str, Any]:
    """Row-level atomic SQLite update for specific top-level config keys."""
    try:
        return cfg_mod.update_ui_config_keys(patch, CONFIG_PATH)
    except Exception as exc:
        log("WARN", f"配置局部保存失败：{exc}")
        return load_config()


def apply_constants(name: str, log_root: str) -> None:
    """Propagate active BattleTag and Logs dir into operator constants and live LogState."""
    from hpc_operator.actuator.constants import constants as cc

    if name:
        cc.YOUR_NAME = name
    if log_root:
        cc.HEARTHSTONE_LOG_ROOT = log_root
    try:
        from hpc_operator.perception import log_op, log_state

        log_op.HEARTHSTONE_LOG_ROOT = cc.HEARTHSTONE_LOG_ROOT
        log_state.HEARTHSTONE_LOG_ROOT = cc.HEARTHSTONE_LOG_ROOT
        log_state.MY_NAME = cc.YOUR_NAME
    except Exception:
        pass
    if CTRL.fsm is not None:
        CTRL.fsm.HEARTHSTONE_LOG_ROOT = cc.HEARTHSTONE_LOG_ROOT
        CTRL.fsm.log_state.HEARTHSTONE_LOG_ROOT = cc.HEARTHSTONE_LOG_ROOT
        CTRL.fsm.log_state.MY_NAME = cc.YOUR_NAME
    else:
        loaded_fsm = sys.modules.get("hpc_operator.actuator.fsm_action")
        if loaded_fsm is not None:
            loaded_fsm.HEARTHSTONE_LOG_ROOT = cc.HEARTHSTONE_LOG_ROOT
            if getattr(loaded_fsm, "log_state", None) is not None:
                loaded_fsm.log_state.HEARTHSTONE_LOG_ROOT = cc.HEARTHSTONE_LOG_ROOT
                loaded_fsm.log_state.MY_NAME = cc.YOUR_NAME


def persist_schedule(start_dt: Optional[datetime], end_dt: Optional[datetime]) -> None:
    save_config_keys({
        "schedule_start": start_dt.isoformat(timespec="minutes") if start_dt else None,
        "schedule_end": end_dt.isoformat(timespec="minutes") if end_dt else None,
    })
