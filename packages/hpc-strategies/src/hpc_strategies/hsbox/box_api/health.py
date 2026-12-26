"""Report the Windows box's process and window status."""

import time

import psutil

_sample = (float("-inf"), "missing")
_fault_state = ""
_fault_since: float | None = None

DEFAULT_MID_MISSING_GRACE_SEC = 10.0
DEFAULT_MID_HUNG_GRACE_SEC = 30.0
DEFAULT_QUEUE_MISSING_GRACE_SEC = 10.0
DEFAULT_QUEUE_HUNG_GRACE_SEC = 30.0
DEFAULT_QUEUE_CDP_GRACE_SEC = 45.0
DEFAULT_AUTO_RECOVERY_WINDOW_SEC = 600.0
DEFAULT_AUTO_RECOVERY_MAX_ATTEMPTS = 3

_auto_recovery_times: list[float] = []


def reset_box_fault_tracker() -> None:
    """Clear any accumulated mid-match box-fault debounce timer."""
    global _fault_state, _fault_since
    _fault_state = ""
    _fault_since = None


def reset_box_recovery_budget() -> None:
    """Clear rate-limit history for automatic HSBox crash recovery (tests / new runs)."""
    _auto_recovery_times.clear()


def box_health(*, force=False):
    global _sample
    now = time.monotonic()
    if not force and now - _sample[0] < 1.0:
        return _sample[1]
    pids = {
        p.info["pid"] for p in psutil.process_iter(["pid", "name"])
        if (p.info["name"] or "").lower() == "hsang.exe"
    }
    state = window_state(pids)
    if state == "starting":
        state = "running"  # A running box can be minimized to the tray.
    _sample = (now, state)
    return state


def window_state(pids):
    """Uncached startup probe scoped to the selected installation's processes."""
    if not pids:
        return "missing"
    import ctypes
    from ctypes import wintypes

    import win32gui
    import win32process

    is_hung = ctypes.windll.user32.IsHungAppWindow
    is_hung.argtypes = [wintypes.HWND]
    is_hung.restype = wintypes.BOOL
    windows = []

    def collect(hwnd, _):
        try:
            if (win32gui.IsWindowVisible(hwnd)
                    and win32process.GetWindowThreadProcessId(hwnd)[1] in pids):
                windows.append(bool(is_hung(hwnd)))
        except win32gui.error:
            pass
        return True

    win32gui.EnumWindows(collect, None)
    if not windows:
        return "starting"
    return "hung" if all(windows) else "running"


def box_health_error(state):
    return {
        "missing": "炉石盒子未运行，请手动打开盒子后再开始。",
        "hung": "炉石盒子无响应，请手动重开盒子后再开始。",
    }.get(state, "")


def _probe_cdp_ready(port: int, timeout: float = 1.5) -> bool:
    import json
    import urllib.request

    url = f"http://127.0.0.1:{int(port)}/json/list"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as resp:
            if int(getattr(resp, "status", 200) or 200) != 200:
                return False
            data = json.loads(resp.read(1024 * 1024).decode("utf-8", "replace"))
            return isinstance(data, list)
    except Exception:
        return False


def _sleep_interruptible(seconds: float, stop_event=None) -> bool:
    """Sleep up to `seconds`; return False if `stop_event` was signaled."""
    if seconds <= 0:
        return not (stop_event is not None and stop_event.is_set())
    if stop_event is not None:
        return not stop_event.wait(seconds)
    time.sleep(seconds)
    return True


def box_runtime_fault_error(
    *,
    missing_grace_sec: float = DEFAULT_MID_MISSING_GRACE_SEC,
    hung_grace_sec: float = DEFAULT_MID_HUNG_GRACE_SEC,
) -> str:
    """Debounced mid-match HSBox health check (Windows only).

    Avoids false trips on transient packet/UI hiccups: requires `missing` to persist
    for `missing_grace_sec` (default 5s) or `hung` to persist continuously for
    `hung_grace_sec` (default 15s, on top of Windows' ~5s IsHungAppWindow threshold).
    """
    global _fault_state, _fault_since
    import sys

    if sys.platform != "win32":
        return ""
    state = box_health(force=False)
    err = box_health_error(state)
    if not err:
        _fault_state = ""
        _fault_since = None
        return ""
    now = time.monotonic()
    if _fault_state != state or _fault_since is None:
        _fault_state = state
        _fault_since = now
    grace = float(missing_grace_sec if state == "missing" else hung_grace_sec)
    if now - _fault_since < max(0.0, grace):
        return ""
    return err


def box_queue_gate_error(
    *,
    force: bool = True,
    missing_grace_sec: float = DEFAULT_QUEUE_MISSING_GRACE_SEC,
    hung_grace_sec: float = DEFAULT_QUEUE_HUNG_GRACE_SEC,
    cdp_grace_sec: float = DEFAULT_QUEUE_CDP_GRACE_SEC,
    stop_event=None,
) -> str:
    """Pre-queue HSBox health gate for both Ladder and Arena (Windows only).

    Tolerates brief network/UI hiccups by retrying across configurable grace windows
    (default: missing 5s, hung 12s, CDP 9222 15s; healthy checks return immediately in ~5ms).
    Blocks starting a new match if HSAng.exe stays missing/hung or CDP stays unreachable.
    """
    import sys

    state = box_health(force=force)
    err = box_health_error(state)
    if err:
        grace = float(missing_grace_sec if state == "missing" else hung_grace_sec)
        if grace > 0.0:
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline:
                if not _sleep_interruptible(min(1.0, max(0.0, deadline - time.monotonic())), stop_event):
                    return ""
                state = box_health(force=True)
                err = box_health_error(state)
                if not err:
                    break
        if err:
            return err

    if sys.platform != "win32":
        return ""
    try:
        from hpc_operator.perception import config as cfg_mod

        dom_cfg = cfg_mod.box_dom_settings()
    except Exception:
        dom_cfg = {}
    if dom_cfg.get("enabled") and dom_cfg.get("dom_only", True):
        port = int(dom_cfg.get("port") or 9222)
        if not _probe_cdp_ready(port, timeout=2.0):
            deadline = time.monotonic() + max(0.0, float(cdp_grace_sec))
            recovered = False
            while time.monotonic() < deadline:
                if not _sleep_interruptible(min(1.5, max(0.0, deadline - time.monotonic())), stop_event):
                    return ""
                if _probe_cdp_ready(port, timeout=2.0):
                    recovered = True
                    break
            if not recovered:
                return (
                    f"炉石盒子 DOM 端口 {port} 连续 {int(round(max(1.0, float(cdp_grace_sec))))}s 无响应（疑似盒子闪退/卡死），"
                    "已禁止开启下一局，请先点击「退出盒子 → 启动盒子」恢复后再继续。"
                )
    return ""


def try_recover_box_runtime(
    err: str,
    *,
    stop_event=None,
    log_warn=None,
    log_info=None,
    max_attempts: int = DEFAULT_AUTO_RECOVERY_MAX_ATTEMPTS,
    window_sec: float = DEFAULT_AUTO_RECOVERY_WINDOW_SEC,
    clock=time.monotonic,
    launch_fn=None,
) -> tuple[bool, str]:
    """Attempt rate-limited self-healing restart of HSBox on Windows before tripping circuit breaker.

    Returns ``(recovered: bool, detail: str)``.
    """
    import sys

    if sys.platform != "win32":
        return False, "not_windows"
    if stop_event is not None and stop_event.is_set():
        return False, "stopped"

    now = float(clock())
    cutoff = now - max(1.0, float(window_sec))
    _auto_recovery_times[:] = [t for t in _auto_recovery_times if t >= cutoff]
    limit = max(0, int(max_attempts))
    if len(_auto_recovery_times) >= limit:
        return False, f"10分钟内已尝试恢复 {len(_auto_recovery_times)}/{limit} 次，达到熔断上限"

    _auto_recovery_times.append(now)
    attempt_no = len(_auto_recovery_times)

    try:
        from hpc_operator.perception import config as cfg_mod

        dom_cfg = cfg_mod.box_dom_settings()
    except Exception:
        dom_cfg = {}

    mode = "dom" if dom_cfg.get("enabled", True) else "ocr"
    port = int(dom_cfg.get("port") or 9222)
    exe = str(dom_cfg.get("exe_path") or "")

    if callable(log_warn):
        log_warn(
            f"[盒子自愈] 检测到炉石盒子异常（{err}），正在尝试重启盒子恢复（10分钟内第 {attempt_no}/{limit} 次）……"
        )

    try:
        if launch_fn is None:
            from . import launcher as _launcher

            launch_fn = _launcher.launch_box_for_mode
        res = launch_fn(
            mode,
            port=port,
            exe=exe,
            auto_start=True,
            restart_if_running=True,
            force_restart=True,
            startup_timeout=25.0,
        )
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        if callable(log_warn):
            log_warn(f"[盒子自愈] 重启炉石盒子异常：{detail}")
        return False, detail

    if isinstance(res, dict) and res.get("ok"):
        reset_box_fault_tracker()
        global _sample
        _sample = (float("-inf"), "running")
        detail = str(res.get("message") or "炉石盒子已重启就绪").rstrip("。")
        if callable(log_info):
            log_info(f"[盒子自愈] {detail}，继续当前实测。")
        return True, detail

    detail = str(
        (res.get("message") or res.get("action") or "重启失败")
        if isinstance(res, dict)
        else "重启失败"
    )
    if callable(log_warn):
        log_warn(f"[盒子自愈] 重启炉石盒子失败：{detail}")
    return False, detail
