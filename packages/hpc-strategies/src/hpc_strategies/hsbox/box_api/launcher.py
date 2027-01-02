"""以 CEF 调试端口或普通方式拉起炉石盒子（HSAng.exe），供 Windows 盒子模式使用。

移植自 HSLegendArriver `src/box_api/launcher.py`，并扩展支持：
- `盒子 DOM` 模式：通过 `--remote-debugging-port=9222` 启动或重启 HSAng.exe 并等待端口就绪。
- `盒子 OCR` 模式：若未运行则直接拉起 HSAng.exe（等待盒子窗口响应）。
- `box_runtime_status()`：供 Web 控制台展示实时运行状态与 9222 CDP 端口状态。
"""

from __future__ import annotations

import ntpath
import os
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import psutil

from .box_processes import PROCESS_NAME, BoxProcesses
from .health import window_state

DEFAULT_PORT = 9222
STARTUP_TIMEOUT_SECONDS = 30.0
KILL_TIMEOUT_SECONDS = 12.0
PORT_GRACE_SECONDS = 25.0
HANG_GRACE_SECONDS = 15.0
HANG_CONFIRM_SECONDS = 3.0
_ENSURE_LOCK = threading.Lock()
RETRYABLE_ACTIONS = ("error", "spawn_failed", "port_timeout")

_EXE_CANDIDATES = (
    r"C:\炉石传说盒子\HSAng.exe",
    r"D:\炉石传说盒子\HSAng.exe",
    r"C:\Program Files\炉石传说盒子\HSAng.exe",
    r"C:\Program Files (x86)\炉石传说盒子\HSAng.exe",
)
_UNINSTALL_KEYS = (
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
)
_UNINSTALL_HINTS = ("炉石传说盒子", "Hearthstone Tracker Box", "HearthstoneLegendBox")


def _port_alive(port: int, host: str = "127.0.0.1", timeout: float = 0.3) -> bool:
    """探测 CDP HTTP 端点（显式绕过系统代理，否则 Clash 之类会吞掉 127.0.0.1）。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{host}:{int(port)}/json/version", timeout=timeout) as response:
            return int(getattr(response, "status", 200)) == 200
    except Exception:
        return False


def _registry_candidates() -> list[str]:
    """从卸载注册表里找盒子安装目录。"""
    try:
        import winreg
    except ImportError:
        return []

    found: list[str] = []
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for sub in _UNINSTALL_KEYS:
            try:
                with winreg.OpenKey(root, sub) as parent:
                    for index in range(winreg.QueryInfoKey(parent)[0]):
                        try:
                            name = winreg.EnumKey(parent, index)
                            with winreg.OpenKey(parent, name) as entry:
                                label = str(winreg.QueryValueEx(entry, "DisplayName")[0])
                                if not any(hint in label for hint in _UNINSTALL_HINTS):
                                    continue
                                install = str(winreg.QueryValueEx(entry, "InstallLocation")[0]).strip()
                                if install:
                                    found.append(os.path.join(install, "HSAng.exe"))
                        except OSError:
                            continue
            except OSError:
                continue
    return found


def find_box_executable(explicit: str = "") -> str:
    """按 显式路径 -> HS_BOX_EXE -> 常见路径 -> 注册表 的顺序找 HSAng.exe。"""
    candidates: list[str] = []
    for value in (explicit, os.environ.get("HS_BOX_EXE", "")):
        value = (value or "").strip()
        if value:
            candidates.append(value)
    candidates.extend(_EXE_CANDIDATES)
    candidates.extend(_registry_candidates())
    for candidate in candidates:
        try:
            if ntpath.basename(candidate).lower() == PROCESS_NAME.lower() and Path(candidate).is_file():
                return str(Path(candidate).absolute())
        except OSError:
            continue
    return ""


def _spawn_elevated(exe_path: str, port: int | None = None) -> None:
    """Windows 按需 UAC 提权启动盒子（使用 UTF-16LE EncodedCommand 保证中文路径与 --remote-debugging-port 参数可靠透传）。"""
    import base64
    import ctypes

    cwd = str(Path(exe_path).parent)
    exe_ps = exe_path.replace("'", "''")
    cwd_ps = cwd.replace("'", "''")
    if port is not None:
        ps_script = (
            f"Start-Process -FilePath '{exe_ps}' -WorkingDirectory '{cwd_ps}' "
            f"-ArgumentList '--remote-debugging-port={int(port)}'"
        )
    else:
        ps_script = f"Start-Process -FilePath '{exe_ps}' -WorkingDirectory '{cwd_ps}'"
    encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    ret = ctypes.windll.shell32.ShellExecuteW(
        None,
        "runas",
        "powershell.exe",
        f"-NoProfile -WindowStyle Hidden -EncodedCommand {encoded}",
        cwd,
        0,
    )
    if int(ret) <= 32:
        raise PermissionError(f"USER_CANCELLED_UAC (ShellExecuteW={ret})")


def _spawn(exe_path: str, port: int | None = None) -> None:
    """启动盒子；DETACHED_PROCESS 让它脱离自动化进程，脚本退出后盒子继续留着。
    Windows 标准权限遇到 WinError 740（目标要求提权）时自动走按需 UAC（ShellExecuteW runas）。
    """
    flags = int(getattr(subprocess, "DETACHED_PROCESS", 0))
    flags |= int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    cmd = [exe_path]
    if port is not None:
        cmd.append(f"--remote-debugging-port={int(port)}")
    try:
        subprocess.Popen(
            cmd,
            cwd=str(Path(exe_path).parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
        )
    except OSError as exc:
        if os.name == "nt" and getattr(exc, "winerror", None) == 740:
            _spawn_elevated(exe_path, port)
            return
        raise


def _result(ok: bool, action: str, message: str, **extra) -> dict:
    out = {"ok": bool(ok), "action": action, "message": message}
    out.update(extra)
    return out


def _procs_have_debug_port(procs, port: int):
    target_flag = f"--remote-debugging-port={int(port)}"
    port_text = str(int(port))
    saw_unknown = False
    for proc in procs:
        cmdline_fn = getattr(proc, "cmdline", None)
        if not callable(cmdline_fn):
            saw_unknown = True
            continue
        try:
            args = list(cmdline_fn() or ())
        except Exception:
            saw_unknown = True
            continue
        for idx, arg in enumerate(args):
            text = str(arg or "").strip()
            if text == target_flag:
                return True
            if text == "--remote-debugging-port" and idx + 1 < len(args):
                if str(args[idx + 1] or "").strip() == port_text:
                    return True
    return None if saw_unknown else False


def box_runtime_status(*, port: int = DEFAULT_PORT, exe: str = "") -> dict:
    """轻量查询炉石盒子运行状态、窗口是否无响应、CDP 端口连通性与可执行文件路径。"""
    exe_path = find_box_executable(exe)
    pids: set[int] = set()
    if exe_path:
        pids = {p.pid for p in BoxProcesses(exe_path).main()}
    else:
        pids = {
            p.info["pid"]
            for p in psutil.process_iter(["pid", "name"])
            if (p.info["name"] or "").lower() == PROCESS_NAME.lower()
        }
    running = bool(pids)
    hung = False
    if running:
        try:
            hung = window_state(pids) == "hung"
        except Exception:
            hung = False
    cdp_ready = _port_alive(port, timeout=0.25) if running else False
    return {
        "running": running,
        "hung": hung,
        "cdp_ready": cdp_ready,
        "port": int(port),
        "exe_path": exe_path,
    }


def launch_box_for_mode(
    mode: str = "dom",
    *,
    port: int = DEFAULT_PORT,
    exe: str = "",
    auto_start: bool = True,
    restart_if_running: bool = True,
    force_restart: bool = False,
    startup_timeout: float = 25.0,
    grace_timeout: float = 6.0,
    clock=time.monotonic,
    sleep=time.sleep,
    port_alive=None,
    find_exe=None,
    running_processes=None,
    spawn=None,
    terminate=None,
) -> dict:
    """按选定盒子模式（`dom` 或 `ocr`）启动炉石盒子，永不抛异常。"""
    if not _ENSURE_LOCK.acquire(blocking=False):
        return _result(False, "busy", "另一次盒子启动操作尚未结束，请稍后再试。")
    try:
        exe_path = (find_exe or find_box_executable)(exe)
        port = None if str(mode).strip().lower() == "ocr" else port
        alive = port_alive or _port_alive
        if port is not None and not force_restart and alive(port):
            is_hung_now = False
            if restart_if_running and running_processes is None and exe_path:
                try:
                    live_pids = {p.pid for p in BoxProcesses(exe_path).main()}
                    is_hung_now = bool(live_pids) and window_state(live_pids) == "hung"
                except Exception:
                    is_hung_now = False
            if not is_hung_now:
                return _result(True, "already", f"炉石盒子调试端口 {port} 已就绪，无需重复启动。", exe_path=exe_path)
        if not auto_start:
            return _result(False, "skipped", "未开启自动启动盒子。", exe_path=exe_path)
        if not exe_path:
            return _result(
                False, "missing_exe", "未找到炉石盒子（HSAng.exe），请安装盒子或设置 HS_BOX_EXE。", exe_path=""
            )

        # Never mix a caller-supplied process list with native Windows cleanup.
        processes = BoxProcesses(exe_path) if running_processes is None else None
        scan = processes.main if processes else running_processes
        procs = list(scan())
        if procs and not force_restart:
            if port is None:
                if not restart_if_running or not processes or window_state({p.pid for p in procs}) != "hung":
                    return _result(True, "already", "炉石盒子已在运行中。", exe_path=exe_path)
            elif not restart_if_running:
                return _result(
                    False, "needs_restart",
                    f"盒子已在运行但调试端口 {port} 未就绪，请先完全退出盒子后再启动。", exe_path=exe_path,
                )
            elif _procs_have_debug_port(procs, port) is not False and grace_timeout > 0:
                deadline = clock() + grace_timeout
                while True:
                    if alive(port):
                        return _result(True, "already", f"调试端口 {port} 已恢复监听，无需重启盒子。", exe_path=exe_path)
                    if clock() >= deadline:
                        break
                    sleep(0.5)

        if not _stop_box_processes(processes, procs, scan, terminate, clock, sleep):
            return _result(
                False, "stop_timeout", "旧盒子进程尚未完全退出，已暂停启动。请稍后再试。", exe_path=exe_path,
            )
        try:
            (spawn or _spawn)(exe_path, port)
        except PermissionError:
            raise
        except Exception as exc:
            return _result(False, "spawn_failed", f"启动炉石盒子失败：{exc}", exe_path=exe_path)

        return _wait_for_start(
            exe_path, port, bool(procs), processes, alive, startup_timeout, clock, sleep,
        )
    except (PermissionError, psutil.AccessDenied):
        return _result(
            False, "need_elevation", "权限不足或已取消授权，请以管理员身份重启 HearthPilot-Client 后再试。",
            need_elevation=True,
        )
    except Exception as exc:
        return _result(False, "error", f"启动炉石盒子异常：{type(exc).__name__}: {exc}")
    finally:
        _ENSURE_LOCK.release()


def quit_box(*, exe: str = "") -> dict:
    """Exit the selected box and clean up its verified orphaned CEF processes."""
    if not _ENSURE_LOCK.acquire(blocking=False):
        return _result(False, "busy", "盒子正在启动或退出，请稍后再试。")
    try:
        exe_path = find_box_executable(exe)
        if not exe_path:
            return _result(False, "missing_exe", "未找到炉石盒子（HSAng.exe），无法安全识别要退出的进程。")
        processes = BoxProcesses(exe_path)
        mains = processes.main()
        if not _stop_box_processes(processes, mains, processes.main, None, time.monotonic, time.sleep):
            return _result(False, "stop_timeout", "炉石盒子尚未完全退出，请稍后重试。")
        return _result(True, "stopped", "炉石盒子已退出，已检查关联的残留进程。")
    except (PermissionError, psutil.AccessDenied):
        return _result(False, "need_elevation", "权限不足，请以管理员身份重启 HearthPilot-Client 后再退出盒子。", need_elevation=True)
    except Exception as exc:
        return _result(False, "error", f"退出炉石盒子失败：{exc}")
    finally:
        _ENSURE_LOCK.release()


def _stop_box_processes(processes, procs, scan, terminate, clock, sleep) -> bool:
    """Stop the original box, then reap verified orphans without stopping a replacement."""
    deadline = clock() + KILL_TIMEOUT_SECONDS

    def stop(proc, *, orphan):
        remaining = deadline - clock()
        if remaining <= 0:
            return False
        if terminate:
            terminate(proc)
            return True
        return processes is not None and processes.stop(proc, orphan=orphan, timeout=remaining)

    attempted_main_pids: set[int] = set()
    for proc in procs:
        attempted_main_pids.add(proc.pid)
        if not stop(proc, orphan=False):
            return False

    while True:
        remaining_mains = list(scan())
        if remaining_mains:
            for extra in remaining_mains:
                if extra.pid in attempted_main_pids:
                    continue
                attempted_main_pids.add(extra.pid)
                if not stop(extra, orphan=False):
                    return False
        else:
            if not processes:
                return True
            orphans = processes.orphans()
            if not orphans:
                return not scan()
            for child in orphans:
                if not stop(child, orphan=True):
                    return False
        if clock() >= deadline:
            return False
        sleep(0.25)


def _wait_for_start(exe_path, port, restarted, processes, alive, timeout, clock, sleep):
    """Allow transient startup stalls. A hung window is distinct from a slow CDP port."""
    start = clock()
    deadline = start + max(0.5, float(timeout))
    hung_since = None
    last_pids = set()
    seen = False
    while True:
        now = clock()
        state = "running"
        if processes:
            pids = {p.pid for p in processes.main()}
            state = window_state(pids)
            seen |= bool(pids)
            if pids != last_pids or state != "hung":
                hung_since = None
            last_pids = pids
        if state == "hung" and hung_since is None:
            hung_since = now

        if port is None:
            ready = state == "running"
        else:
            ready = state not in ("missing", "hung") and alive(port)
        if ready:
            verb = "重启" if restarted else "启动"
            detail = "（OCR 模式）" if port is None else f"并开启 DOM 调试端口 {port}"
            return _result(True, "restarted" if restarted else "launched",
                           f"已{verb}炉石盒子{detail}。", exe_path=exe_path)

        if (hung_since is not None and now - hung_since >= HANG_CONFIRM_SECONDS
                and (now - start >= HANG_GRACE_SECONDS or now >= deadline)):
            return _result(
                False, "box_hung", "炉石盒子启动时窗口持续无响应，请退出盒子后重新启动。", exe_path=exe_path,
            )
        if now >= deadline:
            break
        sleep(0.5)

    if state == "missing":
        message = "炉石盒子在启动过程中已退出。" if seen else "未检测到炉石盒子启动，请确认已允许启动。"
        return _result(False, "startup_exited" if seen else "startup_timeout", message, exe_path=exe_path)
    if port is None:
        return _result(False, "window_timeout", "炉石盒子进程已启动，窗口仍未就绪。", exe_path=exe_path)
    return _result(
        False, "port_timeout", f"炉石盒子已启动，但 {timeout:g} 秒内调试端口 {port} 未就绪。", exe_path=exe_path,
    )


def ensure_box_debug(
    *,
    port: int = DEFAULT_PORT,
    exe: str = "",
    auto_start: bool = True,
    restart_if_running: bool = True,
    startup_timeout: float = STARTUP_TIMEOUT_SECONDS,
    grace_timeout: float = PORT_GRACE_SECONDS,
    clock=time.monotonic,
    sleep=time.sleep,
    port_alive=None,
    find_exe=None,
    running_processes=None,
    spawn=None,
    terminate=None,
) -> dict:
    """确保盒子的 CDP 调试端口可用；返回 {ok, action, message}，永不抛异常。"""
    return launch_box_for_mode(
        "dom",
        port=port,
        exe=exe,
        auto_start=auto_start,
        restart_if_running=restart_if_running,
        startup_timeout=startup_timeout,
        grace_timeout=grace_timeout,
        clock=clock,
        sleep=sleep,
        port_alive=port_alive,
        find_exe=find_exe,
        running_processes=running_processes,
        spawn=spawn,
        terminate=terminate,
    )
