# -*- coding: utf-8 -*-
"""炉石「重置」四件小事：定位路径 / 清空日志目录 / 中止进程 / 重新拉起。

用途：日志浮窗的「重启炉石」按钮。触发场景是**日志状态和游戏实际对不上**——
例如上一局残留的 Power.log 被 find_latest_power_log() 当成“最新”，脚本明明
没在游戏却一直显示在换牌。这时把炉石彻底重启、日志目录清空，状态就回到干净
起点。

设计要点：
  * 本模块只做四个纯函数，**编排交给调用方**
    （web_ui._restart_hearthstone_worker），这样每一步都能单独测；
  * 删除范围**只有 log_root 的直接子项**，并且永远保留 Log.config；resolve_paths
    会拒绝盘符根这类危险路径，绝不递归到上级目录；
  * 进程检测复用 src.safety.hearthstone_liveness（纯 ctypes，不引新依赖）；
    kill 之后必须**等到进程真的消失**才算成功；
  * 重新拉起时**优先走战网**：战网没开就先启动 Battle.net Launcher.exe，等战网
    窗口出来再点「开始游戏」；只有连战网都用不上才直接启动 Hearthstone.exe。
    启动成功的判据是**游戏窗口出现**（不是“进程存在”）——直启 exe 时进程会
    秒起秒退，只看进程就会误报成功，用户看到的是“重启一半又关了”；
  * taskkill / startfile / 进程检测 / 窗口检测 / sleep 全部可注入，方便单测。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

_IS_MACOS = sys.platform == "darwin"

# 炉石可执行文件名（与 src/safety/hearthstone_liveness 的进程名口径一致）。
EXE_NAME = "Hearthstone.app" if _IS_MACOS else "Hearthstone.exe"
# 战网启动器：战网没开时得先把它拉起来，炉石只有被战网点起来才有登录态
# （直启 Hearthstone 会秒起秒退，表现就是“重启一半又关了”）。
BATTLENET_EXE_NAME = "Battle.net.app" if _IS_MACOS else "Battle.net Launcher.exe"
# 清空日志目录时**永远保留**的名字。
KEEP_NAMES = frozenset({"Log.config"})
# 中止后等进程消失、启动后等游戏窗口的超时（秒）与轮询间隔。
KILL_TIMEOUT = 20.0
# 等"游戏窗口出现"的总超时：炉石从点到出窗口（含战网热更小补丁）常常要 15~90s。
LAUNCH_TIMEOUT = 120.0
# 等"战网窗口出现"的超时；战网起来后还要给它一点时间把「开始游戏」按钮画出来。
BATTLENET_TIMEOUT = 60.0
BATTLENET_WARMUP = 6.0
# 点「开始游戏」之前先等这么久：战网刚起来（或刚切到前台）时按钮还没画好，
# 点太快会点空，表现为“点了没反应/炉石没起来”。
BEFORE_CLICK_DELAY = 5.0
# 等游戏窗口期间重试点「开始游戏」的间隔（战网的按钮偶尔第一下没反应）。
LAUNCH_RETRY_AFTER = 15.0
# 拿不到窗口检测时的兜底判据：进程要稳定存活这么久才算真的起来了。
LAUNCH_SETTLE = 6.0
POLL_INTERVAL = 0.5


def _process_running() -> Optional[bool]:
    """Hearthstone.exe 是否在运行；枚举失败返回 None（未知）。"""
    try:
        from hpc_operator.guardian.safety.hearthstone_liveness import hearthstone_process_running
        return hearthstone_process_running()
    except Exception:
        return None


def _probe(process_running: Optional[Callable[[], Optional[bool]]]):
    """跑一次进程检测，异常统一当成“未知”。"""
    try:
        return process_running()
    except Exception:
        return None


def _default_opener(path: str) -> None:
    if _IS_MACOS:
        subprocess.run(["open", str(path)], check=True)
        return
    os.startfile(path)          # noqa: S606 - Windows 专用，故意用系统默认方式


def _battlenet_candidates(log_root: Path) -> list[Path]:
    """战网启动器可能的位置：先按“炉石安装目录的上一级”推，再看系统默认安装位置。"""
    if _IS_MACOS:
        return [
            Path("/Applications/Battle.net.app"),
            log_root.parent.parent / "Battle.net.app",
            Path.home() / "Applications" / "Battle.net.app",
        ]
    candidates = [log_root.parent.parent / BATTLENET_EXE_NAME]
    for env_name in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env_name)
        if base:
            candidates.append(Path(base) / "Battle.net" / BATTLENET_EXE_NAME)
    return candidates


def _registry_battlenet_candidates() -> list[Path]:
    """从 Windows 卸载注册表查找战网安装目录。"""
    if _IS_MACOS or os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    found: list[Path] = []
    subkeys = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for root, sub in subkeys:
        try:
            with winreg.OpenKey(root, sub) as parent:
                count = winreg.QueryInfoKey(parent)[0]
                for idx in range(count):
                    try:
                        name = winreg.EnumKey(parent, idx)
                        with winreg.OpenKey(parent, name) as entry:
                            display = str(winreg.QueryValueEx(entry, "DisplayName")[0] or "")
                            if "battle.net" not in display.lower() and "战网" not in display:
                                continue
                            install = str(winreg.QueryValueEx(entry, "InstallLocation")[0] or "").strip()
                            if install:
                                base = Path(install)
                                found.append(base / BATTLENET_EXE_NAME)
                                found.append(base / "Battle.net.exe")
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def find_battlenet_executable(log_root: str = "") -> Optional[Path]:
    """查找战网启动器（Battle.net Launcher.exe / Battle.net.app），不依赖 log_root 必填。"""
    candidates: list[Path] = []
    raw_log = str(log_root or "").strip()
    if raw_log:
        try:
            candidates.extend(_battlenet_candidates(Path(raw_log).resolve()))
        except Exception:
            pass
    if _IS_MACOS:
        candidates.extend([
            Path("/Applications/Battle.net.app"),
            Path.home() / "Applications" / "Battle.net.app",
        ])
    else:
        for env_name in ("ProgramFiles(x86)", "ProgramFiles"):
            base = os.environ.get(env_name)
            if base:
                candidates.append(Path(base) / "Battle.net" / BATTLENET_EXE_NAME)
                candidates.append(Path(base) / "Battle.net" / "Battle.net.exe")
        candidates.extend([
            Path(r"C:\Battle.net") / BATTLENET_EXE_NAME,
            Path(r"D:\Battle.net") / BATTLENET_EXE_NAME,
        ])
        candidates.extend(_registry_battlenet_candidates())
    seen: set[str] = set()
    for cand in candidates:
        key = str(cand).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            if _bundle_or_file_exists(cand):
                return cand
        except OSError:
            continue
    return None


def launch_battlenet(
    log_root: str = "",
    *,
    find_exe: Optional[Callable[[str], Optional[Path]]] = None,
    opener: Optional[Callable[[str], None]] = None,
) -> dict:
    """拉起战网客户端（Battle.net Launcher.exe / Battle.net.app）。"""
    exe = (find_exe or find_battlenet_executable)(log_root)
    if exe is None:
        return {
            "ok": False,
            "exe_path": "",
            "error": f"未找到战网客户端（{BATTLENET_EXE_NAME}），请确认已安装暴雪战网。",
        }
    try:
        (opener or _default_opener)(str(exe))
    except Exception as exc:
        return {"ok": False, "exe_path": str(exe), "error": f"启动战网客户端失败：{exc}"}
    return {"ok": True, "exe_path": str(exe), "message": "已拉起战网客户端。"}


def launch_hearthstone_direct(
    log_root: str = "",
    *,
    find_exe: Optional[Callable[[str], Optional[Path]]] = None,
    opener: Optional[Callable[[str], None]] = None,
    spawner: Optional[Callable[[list[str]], Any]] = None,
    prefer_client_exe: bool = False,
) -> dict:
    """通过战网直接拉起《炉石传说》（若战网未开则由战网同步启动）。"""
    if _IS_MACOS:
        bnet_app = (find_exe or find_battlenet_executable)(log_root)
        bnet_bin: Optional[Path] = None
        if bnet_app is not None:
            cand = (
                bnet_app / "Contents" / "MacOS" / "Battle.net"
                if str(bnet_app).endswith(".app")
                else bnet_app
            )
            if cand.is_file() or spawner is not None:
                bnet_bin = cand
        if bnet_bin is not None:
            cmd = [str(bnet_bin), "--exec=launch WTCG"]
            try:
                if spawner is not None:
                    spawner(cmd)
                else:
                    subprocess.Popen(
                        cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                        close_fds=True,
                    )
                return {
                    "ok": True,
                    "exe_path": str(bnet_bin),
                    "message": "已通过战网拉起《炉石传说》，请稍候游戏窗口启动。",
                }
            except Exception as exc:
                return {"ok": False, "exe_path": str(bnet_bin), "error": f"通过战网拉起炉石失败：{exc}"}
        try:
            if spawner is not None:
                spawner(["open", "battlenet://WTCG"])
            else:
                subprocess.Popen(
                    ["open", "battlenet://WTCG"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        except Exception as exc:
            return {"ok": False, "exe_path": "", "error": f"通过战网拉起炉石失败：{exc}"}
        return {"ok": True, "exe_path": "battlenet://WTCG", "message": "已通过战网协议拉起《炉石传说》，请稍候游戏窗口启动。"}

    exe = (find_exe or find_battlenet_executable)(log_root)
    if exe is not None:
        target_exe = exe
        # When Battle.net is already warm on Windows, invoking `Battle.net.exe` directly
        # delivers `--exec=launch WTCG` straight to the running client IPC instead of going
        # through `Battle.net Launcher.exe` (which frequently drops the arg during cold boot).
        if prefer_client_exe and target_exe.name.lower() == "battle.net launcher.exe":
            sibling = target_exe.parent / "Battle.net.exe"
            if sibling.is_file():
                target_exe = sibling
        cmd = [str(target_exe), "--exec=launch WTCG"]
        try:
            if spawner is not None:
                spawner(cmd)
            else:
                flags = int(getattr(subprocess, "DETACHED_PROCESS", 0)) | int(
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                )
                subprocess.Popen(
                    cmd,
                    cwd=str(target_exe.parent),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    creationflags=flags,
                )
            return {
                "ok": True,
                "exe_path": str(target_exe),
                "message": "已通过战网拉起《炉石传说》，请稍候游戏窗口启动。",
            }
        except Exception as exc:
            return {"ok": False, "exe_path": str(target_exe), "error": f"通过战网拉起炉石失败：{exc}"}
    try:
        (opener or _default_opener)("battlenet://WTCG")
        return {
            "ok": True,
            "exe_path": "battlenet://WTCG",
            "message": "已调用战网协议拉起《炉石传说》，请稍候游戏窗口启动。",
        }
    except Exception as exc:
        return {
            "ok": False,
            "exe_path": "",
            "error": f"未找到战网启动器且协议拉起失败：{exc}",
        }


def followup_launch_hearthstone_when_battlenet_ready(
    log_root: str = "",
    *,
    is_hs_running: Optional[Callable[[], Optional[bool]]] = None,
    hs_window_ready: Optional[Callable[[], bool]] = None,
    bnet_window_ready: Optional[Callable[[], bool]] = None,
    launch_direct: Optional[Callable[..., dict]] = None,
    focus_hs: Optional[Callable[[], Any]] = None,
    logger: Optional[Callable[[str], None]] = None,
    timeout: float = 75.0,
    settle_after_bnet: float = 3.0,
    warm_grace: float = 6.0,
    bnet_ready_fallback: float = 15.0,
    retry_interval: float = 7.0,
    max_retries: int = 4,
    poll_interval: float = 1.0,
    sleeper: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> dict:
    """Wait for cold-starting Battle.net to become ready, then re-dispatch `--exec=launch WTCG`.

    On Windows, invoking `Battle.net Launcher.exe --exec=launch WTCG` when Battle.net is not
    yet running boots Battle.net but frequently drops the `--exec=launch WTCG` command before
    the Battle.net IPC listener is ready, forcing users to click launch a second time.
    This follow-up loop eliminates the second click while immediately exiting with 0 retries
    if Hearthstone already started from the initial command.
    """
    hs_probe = is_hs_running or _process_running
    direct_fn = launch_direct or launch_hearthstone_direct

    def _log(msg: str) -> None:
        if logger is not None:
            try:
                logger(msg)
            except Exception:
                pass

    def _hs_up() -> bool:
        try:
            if hs_window_ready is not None and hs_window_ready():
                return True
        except Exception:
            pass
        try:
            if hs_probe() is True:
                return True
        except Exception:
            pass
        return False

    def _bnet_up() -> bool:
        if bnet_window_ready is None:
            return True
        try:
            return bool(bnet_window_ready())
        except Exception:
            return False

    start_ts = monotonic()
    deadline = start_ts + max(1.0, float(timeout))
    initially_warm = _bnet_up()
    bnet_ready_at: Optional[float] = start_ts if initially_warm else None
    retries = 0
    next_retry_at: Optional[float] = (
        start_ts + max(0.0, float(warm_grace)) if initially_warm else None
    )

    while monotonic() < deadline:
        if _hs_up():
            if focus_hs is not None:
                try:
                    focus_hs()
                except Exception:
                    pass
            return {"ok": True, "retries": retries, "message": "《炉石传说》已启动。"}

        now = monotonic()
        if bnet_ready_at is None:
            if _bnet_up():
                bnet_ready_at = now
                next_retry_at = now + max(0.0, float(settle_after_bnet))
                _log("检测到战网客户端已就绪，稍候自动补发《炉石传说》启动指令……")
            elif float(bnet_ready_fallback) > 0 and (now - start_ts) >= float(bnet_ready_fallback):
                # Fallback if Battle.net launched minimized to tray or with an unrecognized window title.
                bnet_ready_at = now
                next_retry_at = now
                _log("等待战网窗口超时（可能已最小化到托盘），尝试自动补发《炉石传说》启动指令……")
        if bnet_ready_at is not None:
            if next_retry_at is None:
                next_retry_at = bnet_ready_at + max(0.0, float(settle_after_bnet))
            if now >= next_retry_at and retries < max(0, int(max_retries)):
                retries += 1
                next_retry_at = now + max(1.0, float(retry_interval))
                prefer_client = (retries % 2 == 1)
                _log(f"战网已就绪但炉石尚未拉起，正在自动补发启动指令（第 {retries}/{max_retries} 次）……")
                try:
                    direct_fn(log_root, prefer_client_exe=prefer_client)
                except TypeError:
                    try:
                        direct_fn(log_root)
                    except Exception:
                        pass
                except Exception:
                    pass

        sleeper(max(0.05, float(poll_interval)))

    if _hs_up():
        return {"ok": True, "retries": retries, "message": "《炉石传说》已启动。"}
    return {
        "ok": False,
        "retries": retries,
        "error": f"等待 {float(timeout):.0f}s 后仍未检测到《炉石传说》启动（已自动补发 {retries} 次）。",
    }


def _bundle_or_file_exists(path: Path) -> bool:
    return path.is_dir() if str(path).endswith(".app") else path.is_file()


def resolve_paths(log_root) -> dict:
    """从日志目录推出炉石与战网的安装路径。

    返回 ``{ok, log_root, exe, exe_found, battlenet_exe, battlenet_found, error}``：
      * log_root 为空 / 不存在 / 是盘符根 → ok=False（绝不对危险路径动手）；
      * exe = log_root 的上级目录下的 Hearthstone.exe（存在与否另报 exe_found）；
      * battlenet_exe = 战网启动器（有就用它把战网拉起来再点「开始游戏」）。
    """
    result = {"ok": False, "log_root": None, "exe": None, "exe_found": False,
              "battlenet_exe": None, "battlenet_found": False, "error": ""}
    raw = str(log_root or "").strip()
    if not raw:
        result["error"] = "没有配置炉石日志目录"
        return result
    try:
        root = Path(raw).resolve()
    except Exception as exc:
        result["error"] = f"日志目录无法解析：{exc}"
        return result
    if not root.is_dir():
        result["error"] = f"日志目录不存在：{root}"
        return result
    if root.parent == root:                     # 盘符根，例如 D:\
        result["error"] = f"拒绝操作盘符根目录：{root}"
        return result
    exe = root.parent / EXE_NAME
    if _IS_MACOS and not _bundle_or_file_exists(exe):
        alt = Path("/Applications/Hearthstone/Hearthstone.app")
        if _bundle_or_file_exists(alt):
            exe = alt
    battlenet = None
    for candidate in _battlenet_candidates(root):
        try:
            if _bundle_or_file_exists(candidate):
                battlenet = candidate
                break
        except OSError:
            continue
    result.update({"ok": True, "log_root": root, "exe": exe,
                   "exe_found": _bundle_or_file_exists(exe),
                   "battlenet_exe": battlenet,
                   "battlenet_found": battlenet is not None})
    return result


def list_entries(log_root) -> list[Path]:
    """列出日志目录的直接子项（只列一层，用于汇报“清掉了什么”）。"""
    try:
        return sorted(Path(log_root).iterdir())
    except Exception:
        return []


def clear_logs(log_root, keep=KEEP_NAMES,
               logger: Optional[Callable[[str], None]] = None) -> dict:
    """清空日志目录内容（保留 keep 名单里的文件）。

    只删 log_root 的**直接子项**：目录用 rmtree，文件用 unlink；单个条目失败
    只记录不中断，最后用 ok 汇总。返回
    ``{ok, removed, skipped, failed, errors}``。
    """
    info = resolve_paths(log_root)
    if not info["ok"]:
        return {"ok": False, "removed": 0, "skipped": [], "failed": [],
                "errors": [info["error"]]}
    root = info["log_root"]
    keep_lower = {str(name).lower() for name in keep}
    removed = 0
    skipped: list[str] = []
    failed: list[str] = []
    errors: list[str] = []
    for entry in list_entries(root):
        if entry.name.lower() in keep_lower:
            skipped.append(entry.name)
            continue
        try:
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        except OSError as exc:
            failed.append(entry.name)
            errors.append(f"{entry.name}: {exc}")
            continue
        removed += 1
        if logger is not None:
            try:
                logger(f"已删除 {entry.name}")
            except Exception:
                pass
    return {"ok": not failed, "removed": removed, "skipped": skipped,
            "failed": failed, "errors": errors}


def kill_hearthstone(runner: Optional[Callable] = None,
                     process_running: Optional[Callable] = None,
                     sleeper: Callable[[float], None] = time.sleep,
                     timeout: float = KILL_TIMEOUT,
                     exe_name: str = EXE_NAME) -> dict:
    """强制结束炉石进程，并等它真的消失。

    ``process_running()`` 返回 True/False/None（None = 读不到进程列表）。
    已经没在运行 → ok=True/killed=False；taskkill 之后超时仍在 → ok=False。
    """
    run = runner or subprocess.run
    probe = process_running or _process_running
    state = _probe(probe)
    if state is False:
        return {"ok": True, "killed": False, "running": False,
                "message": "炉石没有在运行，跳过中止"}
    try:
        if _IS_MACOS and runner is None:
            import psutil
            for proc in psutil.process_iter(["name"]):
                pname = str(proc.info.get("name") or "").strip().lower()
                if not pname or "hearthpilot-client" in pname:
                    continue
                if pname.removesuffix(".exe").removesuffix(".app") in ("hearthstone", "炉石传说"):
                    try:
                        proc.terminate()
                    except Exception:
                        pass
        else:
            # stdout/stderr 一律丢弃：这里是后台线程，不要占管道、也不要刷屏。
            run(["taskkill", "/F", "/T", "/IM", exe_name],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except Exception as exc:
        return {"ok": False, "killed": False, "running": True,
                "error": f"中止炉石进程失败：{exc}"}

    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        if _probe(probe) is False:
            return {"ok": True, "killed": True, "running": False,
                    "message": f"{exe_name} 已退出"}
        if time.monotonic() >= deadline:
            return {"ok": False, "killed": True, "running": True,
                    "error": f"{exe_name} 在 {float(timeout):.0f}s 内没有退出"
                             "（可能权限不足或被其它程序占用）"}
        sleeper(POLL_INTERVAL)


def _start_with_launcher(launcher) -> Optional[str]:
    """走战网入口（脚本平时就是这么拉炉石）。返回 None 成功，否则错误文字。"""
    try:
        result = launcher()
    except Exception as exc:
        return f"调用战网入口失败：{exc}"
    if result is False:
        return "没找到战网窗口，无法从战网启动"
    return None


def _start_with_exe(exe, opener) -> Optional[str]:
    try:
        opener(str(exe))
    except Exception as exc:
        return f"启动 {EXE_NAME} 失败：{exc}"
    return None


def _alive_for(probe, sleeper, seconds) -> bool:
    """进程是否稳定存活这么多秒。"""
    deadline = time.monotonic() + max(0.0, float(seconds))
    while time.monotonic() < deadline:
        if _probe(probe) is False:
            return False
        sleeper(POLL_INTERVAL)
    return True


def _aborted(should_abort: Optional[Callable[[], bool]]) -> bool:
    """安全检查取消回调；未传或异常一律视为未取消。"""
    if should_abort is None:
        return False
    try:
        return bool(should_abort())
    except Exception:
        return False


def _wait_until_ready(probe, window_ready, sleeper, timeout, settle,
                      retry: Optional[Callable] = None,
                      retry_after: float = LAUNCH_RETRY_AFTER,
                      announce_retry: Optional[Callable[[int, float], None]] = None,
                      foreground: Optional[Callable] = None,
                      should_abort: Optional[Callable[[], bool]] = None,
                      ) -> tuple[bool, str]:
    """等炉石真的起来，返回 (是否成功, 失败原因)。

    判据优先级：**游戏窗口出现** > 进程稳定存活 settle 秒。
    只看“进程存在”是不够的：Hearthstone.exe 直启时进程会瞬间出现又退出，
    那时候报“已启动”，用户看到的就是“重启一半又关了”。所以进程起来过又
    马上消失会**立刻**判失败，不再干等到超时。

    ``retry`` 是等待期间定期重试的动作（例如再点一次战网的「开始游戏」）；
    ``announce_retry`` 用来在浮窗里播报“还差多久重试”（进度条 + 文字）。
    ``foreground`` 是等待期间反复执行的置前动作：游戏窗口一出现就把它切回
    前台，避免它停在战网/其它窗口底层导致后续点击点不着。
    """
    deadline = time.monotonic() + max(0.0, float(timeout))
    appeared = False
    interval = max(1.0, float(retry_after))
    retry_count = 0
    next_retry = time.monotonic() + interval
    poll_count = 0
    if retry is not None and announce_retry is not None:
        # 点完第一下就先说清楚“多久没反应会再点一次”。
        announce_retry(retry_count + 1, interval)
    while time.monotonic() < deadline:
        if _aborted(should_abort):
            return False, "aborted"
        # 约每 2 秒（4 × 0.5s）把已出现的炉石切前台；窗口没出现时是空操作。
        if foreground is not None and poll_count % 4 == 0:
            try:
                foreground()
            except Exception:
                pass
        if window_ready is not None:
            try:
                if window_ready():
                    if foreground is not None:
                        try:
                            foreground()
                        except Exception:
                            pass
                    return True, ""
            except Exception:
                pass
        state = _probe(probe)
        if state is True:
            appeared = True
            if window_ready is None and _alive_for(probe, sleeper, settle):
                if foreground is not None:
                    try:
                        foreground()
                    except Exception:
                        pass
                return True, ""
        elif state is False and appeared:
            return False, "进程起来后马上又退出了（炉石没能被正常拉起）"
        if window_ready is None and appeared:
            return False, f"进程存活不到 {float(settle):.0f}s 就退出了"
        if (retry is not None and not appeared
                and time.monotonic() >= next_retry):
            retry_count += 1
            next_retry = time.monotonic() + interval
            try:
                retry()
            except Exception:
                pass
            # 播报下一轮倒计时（时间不够就不再播了，免得进度条空转）。
            if (announce_retry is not None
                    and time.monotonic() + interval < deadline):
                announce_retry(retry_count + 1, interval)
        poll_count += 1
        sleeper(POLL_INTERVAL)
    if appeared:
        return False, f"{float(timeout):.0f}s 内没等到炉石游戏窗口"
    return False, f"{float(timeout):.0f}s 内没看到 {EXE_NAME} 进程"


def _wait_true(predicate, sleeper, timeout,
               should_abort: Optional[Callable[[], bool]] = None) -> bool:
    """等某个判断变真（例如“战网窗口出现了”）。"""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while time.monotonic() < deadline:
        if _aborted(should_abort):
            return False
        try:
            if predicate():
                return True
        except Exception:
            pass
        sleeper(POLL_INTERVAL)
    return False


def launch_hearthstone(exe=None, battlenet_exe=None,
                       launcher: Optional[Callable] = None,
                       battlenet_ready: Optional[Callable] = None,
                       opener: Optional[Callable] = None,
                       process_running: Optional[Callable] = None,
                       window_ready: Optional[Callable] = None,
                       foreground: Optional[Callable] = None,
                       sleeper: Callable[[float], None] = time.sleep,
                       timeout: float = LAUNCH_TIMEOUT,
                       battlenet_timeout: float = BATTLENET_TIMEOUT,
                       before_click_delay: float = BEFORE_CLICK_DELAY,
                       retry_after: float = LAUNCH_RETRY_AFTER,
                       settle: float = LAUNCH_SETTLE,
                       logger: Optional[Callable[[str], None]] = None,
                       should_abort: Optional[Callable[[], bool]] = None,
                       wait: bool = True) -> dict:
    """重新拉起炉石：**优先走战网「开始游戏」**（与脚本平时拉起炉石的方式一致），
    只有在连战网都用不上时才直接启动 Hearthstone.exe。

    链路：战网没开 → 先启动 ``Battle.net Launcher.exe`` → 等 ``battlenet_ready``
    为真 → **延时 ``before_click_delay`` 秒**（战网按钮画好之前点会点空）→
    调 ``launcher``（click.enter_HS，点「开始游戏」）→ 等 ``window_ready``
    （游戏窗口出现），等窗口期间每 ``LAUNCH_RETRY_AFTER`` 秒重试点一次，
    每次重试前也会播报倒计时。

    ``foreground``：按下战网「开始游戏」后，等窗口期间反复调用的置前回调
    （约每 2 秒一次），把已经出现的炉石窗口切回前台——否则游戏可能在战网
    底层，后续点击点不着。成功返回前还会再置前一次。

    ``window_ready`` 才是启动成功的判据，光有进程不算：直启 Hearthstone.exe 时
    进程会瞬间出现又退出，只看进程就会报“已启动”，用户看到的是“重启一半又关了”。
    两种方式都失败时返回 ``ok=False`` 并带明确原因。

    进度用 ``logger`` 播报；其中“延时 X s 后……”这种行会驱动浮窗底部的延时
    进度条（log_overlay 解析「延时 X s 后」），所以延时与重试时间在浮窗里看得见。
    """
    open_path = opener or _default_opener
    probe = process_running or _process_running

    attempts: list[tuple[str, object]] = []
    if launcher is not None:
        attempts.append(("launcher", launcher))
    if exe is not None and _bundle_or_file_exists(Path(exe)):
        attempts.append(("exe", exe))
    if not attempts:
        return {"ok": False, "started": None, "running": None,
                "error": f"找不到 {EXE_NAME}，也没有可用的战网入口"}

    def note(text):
        if logger is not None:
            try:
                logger(text)
            except Exception:
                pass

    def delay(seconds, what) -> bool:
        """播报并等待一段延时：这行会驱动浮窗底部的进度条。返回 False 表示被中止。"""
        seconds = max(0.0, float(seconds))
        if seconds <= 0:
            return not _aborted(should_abort)
        note(f"延时 {seconds:.1f}s 后{what}")
        if should_abort is None:
            sleeper(seconds)
            note("延时结束")
            return True
        deadline = time.monotonic() + seconds
        while True:
            if _aborted(should_abort):
                note("延时结束")
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                note("延时结束")
                return True
            sleeper(min(remaining, POLL_INTERVAL))

    def _aborted_result():
        return {"ok": False, "aborted": True, "started": None, "running": None,
                "error": "收到停止/取消请求，已中止启动炉石"}

    def _ensure_battlenet() -> Optional[str]:
        """战网没开就先把它拉起来；返回 None 表示“战网可用”。"""
        if _aborted(should_abort):
            return "aborted"
        if battlenet_ready is not None:
            try:
                if battlenet_ready():
                    return None
            except Exception:
                pass
        if battlenet_exe is None or not _bundle_or_file_exists(Path(battlenet_exe)):
            return f"战网没有运行，也找不到 {BATTLENET_EXE_NAME}"
        note("战网没有运行，先启动战网（炉石要靠它才有登录态）……")
        problem = _start_with_exe(battlenet_exe, open_path)
        if problem is not None:
            return problem
        if battlenet_ready is None:
            if not delay(BATTLENET_WARMUP, "等战网把「开始游戏」按钮画出来"):
                return "aborted"
            return None
        if not _wait_true(battlenet_ready, sleeper, battlenet_timeout,
                          should_abort=should_abort):
            if _aborted(should_abort):
                return "aborted"
            return f"{float(battlenet_timeout):.0f}s 内等待战网窗口出现超时"
        if not delay(BATTLENET_WARMUP, "等战网把「开始游戏」按钮画出来"):
            return "aborted"
        return None

    errors = []
    for kind, target in attempts:
        if _aborted(should_abort):
            return _aborted_result()
        label = "战网「开始游戏」" if kind == "launcher" else f"直接启动 {EXE_NAME}"
        if kind == "launcher":
            problem = _ensure_battlenet()
            if problem == "aborted":
                return _aborted_result()
            if problem is not None:
                errors.append(f"{label}：{problem}")
                note(f"{label}不可用：{problem}")
                continue
            # 战网刚起来/刚切到前台时按钮还没画好，点太快会点空。
            if not delay(before_click_delay, "点战网「开始游戏」"):
                return _aborted_result()
        if _aborted(should_abort):
            return _aborted_result()
        note(f"正在通过{label}拉起炉石……")
        if kind == "launcher":
            problem = _start_with_launcher(target)
        else:
            problem = _start_with_exe(target, open_path)
        if problem is not None:
            errors.append(f"{label}：{problem}")
            note(f"{label}失败：{problem}")
            continue
        if not wait:
            return {"ok": True, "started": kind, "running": None,
                    "message": f"已通过{label}发出启动命令"}

        # 刚点完「开始游戏」：游戏窗口可能已经在底层，先尝试置前一次。
        if foreground is not None:
            try:
                foreground()
            except Exception:
                pass

        if kind == "launcher":
            note(f"等待炉石游戏窗口出现：最多 {float(timeout):.0f}s，"
                 f"每 {float(retry_after):.0f}s 重试点一次「开始游戏」")
            retry = (lambda: _start_with_launcher(target))

            def announce_retry(count, seconds):
                note(f"延时 {float(seconds):.1f}s 后重试点「开始游戏」"
                     f"（第 {count} 次）")

            ok, reason = _wait_until_ready(probe, window_ready, sleeper, timeout,
                                           settle, retry=retry,
                                           retry_after=retry_after,
                                           announce_retry=announce_retry,
                                           foreground=foreground,
                                           should_abort=should_abort)
            note("延时结束")        # 收掉可能还在跑的倒计时进度条
        else:
            ok, reason = _wait_until_ready(probe, window_ready, sleeper, timeout,
                                           settle, foreground=foreground,
                                           should_abort=should_abort)
        if reason == "aborted" or _aborted(should_abort):
            return _aborted_result()
        if ok:
            return {"ok": True, "started": kind, "running": True,
                    "message": f"炉石已启动（{label}）"}
        errors.append(f"{label}：{reason}")
        note(f"{label}没起来：{reason}")

    return {"ok": False, "started": None, "running": False,
            "error": "；".join(errors)}
