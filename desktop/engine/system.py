"""System diagnostics, live permissions/services, env bootstrap, status snapshot, and graceful shutdown."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from hpc_operator.guardian import selfcheck
from hpc_operator.perception import config as cfg_mod
from hpc_operator.perception import hs_logging, version
from hpc_operator.telemetry import cumulative_stats

from . import arena, automation, resident, settings, state, training

# ---------------------------------------------------------------- Selfcheck
_selfcheck_state: dict[str, Any] = {"result": None, "lock": threading.Lock()}
_pilot_probe_lock = threading.Lock()
_pilot_probe_inflight = False
_ENV_INSTALL_MGR: Any = None


def run_selfcheck(force: bool = False) -> dict[str, Any]:
    with _selfcheck_state["lock"]:
        cached = _selfcheck_state["result"]
    if cached is not None and not force:
        return cached
    try:
        result = selfcheck.run_checks()
    except Exception as exc:
        hs_logging.log_exception("控制台未捕获异常", emit_fn=state.log)
        result = {
            "ok": False,
            "failed": 1,
            "warned": 0,
            "passed": 0,
            "total": 0,
            "summary": f"自检执行失败：{type(exc).__name__}: {exc}",
            "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "checked_at": datetime.now().isoformat(timespec="seconds"),
            "items": [],
        }
    with _selfcheck_state["lock"]:
        _selfcheck_state["result"] = result
    return result


def start_selfcheck_async(delay_sec: float = 0.0) -> threading.Thread:
    def _run() -> None:
        try:
            if delay_sec > 0:
                time.sleep(delay_sec)
            run_selfcheck(force=delay_sec <= 0)
        except Exception:
            pass

    t = threading.Thread(target=_run, name="hs-selfcheck", daemon=True)
    t.start()
    return t


def selfcheck_summary() -> dict[str, Any]:
    with _selfcheck_state["lock"]:
        result = _selfcheck_state["result"]
    if not result:
        return {"checked": False}
    return {
        "checked": True,
        "ok": bool(result.get("ok")),
        "failed": int(result.get("failed", 0)),
        "warned": int(result.get("warned", 0)),
        "summary": result.get("summary", ""),
        "checked_at": result.get("checked_at"),
        "python": result.get("python"),
    }


def api_selfcheck(force: bool = True) -> dict[str, Any]:
    return {"ok": True, "result": run_selfcheck(force=force)}


# ---------------------------------------------------------------- Live Permissions & Services
def live_permissions_snapshot() -> dict[str, Any]:
    if sys.platform != "darwin":
        return {"platform": sys.platform, "accessibility": True, "screen": True}
    try:
        from hpc_operator.core.adapters.platform.macos import check_permissions

        perms = check_permissions()
        return {
            "platform": "darwin",
            "accessibility": bool(perms.get("input")),
            "screen": bool(perms.get("screen")),
        }
    except Exception:
        return {"platform": "darwin", "accessibility": False, "screen": False}


def is_process_running_by_names(names: tuple[str, ...]) -> bool:
    try:
        import psutil

        exact = {n.strip().lower().removesuffix(".exe").removesuffix(".app") for n in names if n}
        for p in psutil.process_iter(["name"]):
            raw = str((p.info or {}).get("name") or "").strip().lower()
            if not raw or "hearthpilot-client" in raw:
                continue
            norm = raw.removesuffix(".exe").removesuffix(".app")
            if norm in exact:
                return True
    except Exception:
        pass
    return False


def _win_find_hs_hwnd() -> int:
    if sys.platform != "win32":
        return 0
    try:
        import win32gui

        for title in ("炉石传说", "《爐石戰記》", "Hearthstone"):
            hwnd = win32gui.FindWindow(None, title)
            if hwnd:
                return int(hwnd)
    except Exception:
        pass
    return 0


def _win_find_bnet_hwnd() -> int:
    if sys.platform != "win32":
        return 0
    try:
        import win32gui

        for title in ("战网", "Battle.net"):
            hwnd = win32gui.FindWindow(None, title)
            if hwnd:
                return int(hwnd)
    except Exception:
        pass
    return 0


def _trigger_pilot_probe_async() -> None:
    """Probe HearthPilot readiness in a background thread so `/api/status` NEVER stalls on `import torch`."""
    global _pilot_probe_inflight
    with _pilot_probe_lock:
        if _pilot_probe_inflight:
            return
        _pilot_probe_inflight = True

    def _run() -> None:
        global _pilot_probe_inflight
        cache = state.LIVE_SERVICES_CACHE
        try:
            from hpc_sim_pilot.planner import probe_hearthpilot_environment

            pinfo = probe_hearthpilot_environment()
            cache["pilot_ready"] = bool(pinfo.get("ready"))
            cache["pilot_detail"] = str(pinfo.get("summary") or "HearthPilot 推理服务未就绪")
        except Exception as exc:
            cache["pilot_ready"] = False
            cache["pilot_detail"] = f"HearthPilot 探测异常：{exc}"
        finally:
            cache["pilot_ts"] = time.monotonic()
            cache["ts"] = 0.0
            with _pilot_probe_lock:
                _pilot_probe_inflight = False

    threading.Thread(target=_run, name="hs-pilot-probe", daemon=True).start()


def live_services_snapshot(cfg: dict[str, Any], hotkey_ok: bool) -> list[dict[str, Any]]:
    now = time.monotonic()
    box_mode = cfg_mod.uses_box_ai()
    cache = state.LIVE_SERVICES_CACHE
    if box_mode == cache.get("box_mode") and (now - float(cache["ts"])) < 1.2 and cache["items"]:
        return list(cache["items"])

    bnet_up = False
    if sys.platform == "win32":
        bnet_up = bool(_win_find_bnet_hwnd())
    else:
        try:
            from hpc_operator.viewport import get_screen as _gs

            bnet_up = bool(_gs.get_battlenet_hwnd())
        except Exception:
            pass
    if not bnet_up:
        bnet_up = is_process_running_by_names(("battle.net", "战网"))

    hs_up = False
    if sys.platform == "win32":
        hs_up = bool(_win_find_hs_hwnd())
    else:
        try:
            from hpc_operator.viewport import get_screen as _gs

            hs_up = bool(_gs.test_hs_available())
        except Exception:
            pass
    if not hs_up:
        hs_up = is_process_running_by_names(("hearthstone", "炉石传说"))

    if not box_mode:
        pilot_ts = float(cache.get("pilot_ts") or 0.0)
        refresh_ttl = 15.0 if cache.get("pilot_ready") else 6.0
        if pilot_ts <= 0.0 or (now - pilot_ts) >= refresh_ttl:
            _trigger_pilot_probe_async()
    pilot_up = bool(cache["pilot_ready"])
    pilot_detail = str(cache.get("pilot_detail") or "")
    if not pilot_detail:
        pilot_detail = (
            "正在检测 HearthPilot 推理引擎…"
            if float(cache.get("pilot_ts") or 0.0) <= 0.0
            else "HearthPilot 推理引擎未启动"
        )

    raw_log_root = str((cfg or {}).get("log_root") or "").strip()
    try:
        logs_up = bool(raw_log_root and Path(raw_log_root).expanduser().is_dir())
    except OSError:
        logs_up = False

    items: list[dict[str, Any]] = [
        {
            "key": "hearthstone",
            "label": "《炉石传说》客户端",
            "running": hs_up,
            "detail": "《炉石传说》运行中" if hs_up else "《炉石传说》未启动",
        },
        {
            "key": "battlenet",
            "label": "战网客户端 (Battle.net)",
            "running": bnet_up,
            "detail": "战网客户端运行中" if bnet_up else "战网客户端未启动",
        },
        {
            "key": "hearthpilot",
            "label": "HearthPilot 推理引擎",
            "running": pilot_up,
            "detail": pilot_detail,
        },
        {
            "key": "hs_logs",
            "label": "炉石对局日志服务",
            "running": logs_up,
            "detail": f"日志目录就绪 ({raw_log_root})" if logs_up else f"日志目录未就绪 ({raw_log_root})",
        },
        {
            "key": "hotkey",
            "label": f"全局急停服务 ({state.STOP_HOTKEY_DISPLAY})",
            "running": bool(hotkey_ok),
            "detail": (
                f"全局急停监听 ({state.STOP_HOTKEY_DISPLAY}) 已就绪"
                if hotkey_ok
                else f"全局急停监听 ({state.STOP_HOTKEY_DISPLAY}) 未就绪"
            ),
        },
    ]
    if box_mode:
        from hpc_strategies.hsbox.box_api.health import box_health, box_health_error

        st = box_health()
        box_st = settings.cached_box_status()
        dom_enabled = bool(cfg_mod.box_dom_settings().get("enabled"))
        items = [item for item in items if item["key"] != "hearthpilot"]
        if st == "running":
            if dom_enabled:
                detail = (
                    "炉石盒子运行中（DOM 通道已就绪）"
                    if box_st.get("cdp_ready")
                    else "炉石盒子运行中，但 DOM 通道未就绪（点击启动时将检测并引导开启）"
                )
            else:
                detail = "炉石盒子运行中（OCR 模式）"
        else:
            detail = box_health_error(st) or "炉石盒子未启动（点击启动时将检测并引导拉起）"
        items.append(
            {
                "key": "hsbox",
                "label": "炉石盒子",
                "running": st == "running" and (not dom_enabled or bool(box_st.get("cdp_ready"))),
                "detail": detail,
            }
        )
    cache["box_mode"] = box_mode
    cache["ts"] = now
    cache["items"] = items
    return list(items)


def _macos_major_version() -> int:
    try:
        import platform as _platform

        return int((_platform.mac_ver()[0] or "0").split(".")[0])
    except Exception:
        return 0


def api_macos_permissions() -> dict[str, Any]:
    """轻量查询：返回引擎侧（CGPreflight）实时权限判定，供桌面端与 Electron 判定取并集。"""
    return {"ok": True, "permissions": live_permissions_snapshot()}


def api_macos_request_permissions(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    if sys.platform != "darwin":
        return {"ok": False, "error": "仅适用于 macOS"}
    body = body or {}
    kind = str(body.get("kind") or "all").strip().lower()
    try:
        import Quartz
        from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt

        if kind in ("accessibility", "all"):
            AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
        if kind in ("screen", "all") and hasattr(Quartz, "CGRequestScreenCaptureAccess"):
            Quartz.CGRequestScreenCaptureAccess()
    except Exception:
        pass
    if _macos_major_version() >= 27:
        # macOS 27 起「辅助功能」拆出「系统与应用保护覆盖」，旧 Privacy_Accessibility 页没有 +/-
        pane_url = (
            "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
            if kind == "screen"
            else "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension"
        )
        msg = (
            "已打开「系统设置 → 隐私与安全性 → 屏幕与系统音频录制」，请开启 HearthPilot-Client。"
            if kind == "screen"
            else "已打开「系统设置 → 隐私与安全性」，请进入「系统与应用保护覆盖（System & App Protection Override）」添加 HearthPilot-Client 并选择 Override System Protections。"
        )
    else:
        pane_url = (
            "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
            if kind == "screen"
            else "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
        )
        msg = (
            "已打开「系统设置 → 隐私与安全性 → 录屏与系统录音」，请勾选开启权限。"
            if kind == "screen"
            else "已打开「系统设置 → 隐私与安全性 → 辅助功能」，请勾选开启权限。"
            if kind == "accessibility"
            else "已唤起 macOS 隐私与安全性权限面板，请勾选开启「辅助功能」与「录屏」权限。"
        )
    try:
        subprocess.Popen(["open", pane_url], close_fds=True)
    except Exception:
        pass
    return {"ok": True, "message": msg, "permissions": live_permissions_snapshot()}


# ---------------------------------------------------------------- Env Bootstrap Manager
def _get_env_install_mgr():
    global _ENV_INSTALL_MGR
    if _ENV_INSTALL_MGR is None:
        scripts_dir = str(state.REPO_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import env_bootstrap

        _ENV_INSTALL_MGR = env_bootstrap.EnvInstallManager(state.REPO_ROOT)
    return _ENV_INSTALL_MGR


def api_env_status() -> dict[str, Any]:
    snap = _get_env_install_mgr().snapshot()
    snap["permissions"] = live_permissions_snapshot()
    return snap


def api_env_install(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    if os.getenv("HPC_RUNTIME"):
        return {"ok": False, "error": "内置运行环境由安装包提供"}, 409
    body = body or {}
    if getattr(state.CTRL, "automation_thread", None) is not None:
        return {"ok": False, "error": "AI 实测正在运行中，请先停止后再执行环境安装"}, 409
    mirror = str(body.get("mirror") or "tuna").strip().lower()
    force_sync = bool(body.get("force_sync", True))
    force_rebuild = bool(body.get("force_rebuild", False))
    mgr = _get_env_install_mgr()
    started, msg = mgr.start(
        mirror=mirror,
        force_sync=force_sync,
        force_rebuild_dotnet=force_rebuild,
        include_pilot=not bool(body.get("box_only")),
        log_callback=lambda line: state.log("SYS", f"[环境准备] {line}"),
    )
    if not started:
        return {"ok": False, "error": msg, "env": mgr.snapshot()}, 409
    return {"ok": True, "message": msg, "env": mgr.snapshot()}, 200


# ---------------------------------------------------------------- Live Match & Status Snapshot
def _concede_detect_state(arena_battling: bool = False) -> dict[str, Any]:
    with state.CTRL.lock:
        fsm = state.CTRL.fsm
        running = state.CTRL.automation_thread is not None
        active_in_match = bool(
            running and fsm is not None and getattr(fsm, "FSM_state", "") in ("Choosing Card", "Battling")
        )
    if not active_in_match and arena_battling:
        arena_fsm = sys.modules.get("hpc_operator.actuator.fsm_action")
        if arena_fsm is not None and getattr(arena_fsm, "FSM_state", "") in ("Choosing Card", "Battling"):
            fsm = arena_fsm
            active_in_match = True
    if active_in_match and fsm is not None and hasattr(fsm, "concede_detection_state"):
        try:
            return fsm.concede_detection_state()
        except Exception:
            pass
    cfg = dict(cfg_mod.DEFAULT_AUTO_CONCEDE)
    saved = state.load_config().get("auto_concede")
    if isinstance(saved, dict):
        cfg.update({k: v for k, v in saved.items() if v is not None})
    return {
        "enabled": bool(cfg["enabled"]),
        "threshold": float(cfg["threshold"]),
        "rounds": int(cfg["rounds"]),
        "rate": None,
        "streak": 0,
        "checked_turn": None,
        "triggered": False,
    }


def _control_handoff_state() -> dict[str, Any]:
    try:
        from hpc_operator.actuator.user_priority import get_user_priority_controller

        return get_user_priority_controller().snapshot()
    except Exception:
        return {
            "enabled": False,
            "active": False,
            "state": "disabled",
            "our_turn": False,
            "reason": "",
            "idle_return_seconds": 3.0,
            "idle_remaining_seconds": 0.0,
            "imminent_return": False,
            "rope_remaining_seconds": None,
            "estimated_return_seconds": 0.8,
            "turn_locked": False,
            "hotkey": "Alt+R",
            "pill_enabled": True,
            "rope_policy": "warn_only",
            "restore_window_and_cursor": True,
            "manual_interventions": 0,
            "last_event": "",
        }


def _liveness_state() -> dict[str, Any]:
    with state.CTRL.lock:
        fsm = state.CTRL.fsm
    if fsm is not None and hasattr(fsm, "hearthstone_liveness_state"):
        try:
            return fsm.hearthstone_liveness_state()
        except Exception:
            pass
    try:
        from hpc_operator.guardian.safety.hearthstone_liveness import default_monitor

        st = dict(default_monitor().sample(in_game=False))
    except Exception:
        st = {"enabled": True, "status": "unknown", "process": "unknown", "log_age": None, "alert": None}
    st.setdefault("alert", None)
    return st


def _name_match_state() -> dict[str, Any]:
    with state.CTRL.lock:
        fsm = state.CTRL.fsm
    if fsm is not None and hasattr(fsm, "player_name_state"):
        try:
            return fsm.player_name_state()
        except Exception:
            pass
    return {"config": (state.load_config().get("name") or "").strip(), "players": {}, "matched": None}


def _win_window_process_name(hwnd: int) -> str:
    try:
        import psutil
        import win32process

        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid and pid > 0:
            return str(psutil.Process(pid).name() or "").lower()
    except Exception:
        pass
    return ""


def game_window_bounds() -> Optional[dict[str, Any]]:
    try:
        if sys.platform == "darwin":
            from hpc_operator.core.adapters.platform import macos

            win = macos.find_hearthstone_window()
            if win and macos.is_window_visible_for_overlay(win.window_id):
                bar = macos._estimate_titlebar_height(win.left, win.top, win.width, win.height)
                return dict(x=win.left, y=win.top + bar, width=win.width, height=win.height - bar)
        elif sys.platform == "win32":
            import win32gui
            from hpc_operator.viewport import display_mapping

            display_mapping.dpi_aware()
            hwnd = _win_find_hs_hwnd()
            if not hwnd or not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                return None
            fg = win32gui.GetForegroundWindow()
            allow = fg == hwnd
            if not allow and fg:
                try:
                    fg_title = str(win32gui.GetWindowText(fg) or "")
                except Exception:
                    fg_title = ""
                if fg_title in ("HPC · 对局", "HearthPilot-Client · 对局", "HPC · 记牌器", "HPC · 控制胶囊"):
                    allow = True
                elif _win_window_process_name(fg) in ("hsang.exe", "hearthstone.exe"):
                    allow = True
            if allow:
                x, y = win32gui.ClientToScreen(hwnd, (0, 0))
                _, _, w, h = win32gui.GetClientRect(hwnd)
                if w > 0 and h > 0:
                    bounds: dict[str, Any] = dict(x=int(x), y=int(y), width=int(w), height=int(h))
                    try:
                        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                        if right > left and bottom > top:
                            bounds["frame"] = dict(x=left, y=top, width=right - left, height=bottom - top)
                    except Exception:
                        pass
                    return bounds
    except Exception:
        return None
    return None


def hearthstone_client_size() -> dict[str, int] | None:
    if sys.platform != "win32":
        return None
    from hpc_operator.viewport import hs_window

    size = hs_window.current_client_size()
    if size is None or min(size) <= 0:
        return None
    return {"width": size[0], "height": size[1]}


def _tracker_brief_safe() -> dict[str, Any]:
    try:
        from . import tracker as _tracker_mod

        return _tracker_mod.brief_status()
    except Exception:
        return {"enabled": False, "running": False, "in_game": False, "is_arena": False, "mode_label": ""}


def status_snapshot() -> dict[str, Any]:
    with state.CTRL.lock:
        cfg = state.load_config()
        fsm = state.CTRL.fsm
        running = state.CTRL.automation_thread is not None
        phase = state.CTRL.phase
        if running and fsm is not None and fsm.stop_after_current_game and phase == "playing":
            phase = "stopping"
        fsm_state = (fsm.FSM_state if (running and fsm is not None) else "") or ""
        games = int(fsm.game_count) if fsm is not None else 0
        wins = int(fsm.win_count) if fsm is not None else 0
        concedes = int(getattr(fsm, "concede_count", 0) or 0) if fsm is not None else 0
        time_begin = float(getattr(fsm, "time_begin", 0.0) or 0.0) if (running and fsm is not None) else 0.0
        stop_after = bool(fsm.stop_after_current_game) if (running and fsm is not None) else False
        sched = state.CTRL.schedule
        start_iso = sched["start"].isoformat(timespec="minutes") if sched.get("start") else None
        end_iso = sched["end"].isoformat(timespec="minutes") if sched.get("end") else None
        err = state.CTRL.last_error
        summary = state.CTRL.last_summary
        stopped_by = state.CTRL.stopped_by
        hotkey_ok = state.CTRL.hotkey_registered
        starting = state.CTRL.starting
        prepared = state.CTRL.prepared
        advisor = state.CTRL.advisor
        match = advisor.match if advisor is not None else None
        if running and fsm_state in ("Choosing Card", "Battling"):
            live = getattr(fsm, "log_state", None)
            match = {"id": state.current_match_id(), "mulligan": fsm_state == "Choosing Card"}
            try:
                if live and live.available:
                    match.update(turn=live.game_num_turns_in_play, our_turn=live.is_my_turn)
            except (KeyError, ValueError, TypeError):
                pass

    active_match = bool(running and fsm_state in ("Choosing Card", "Battling"))
    if advisor is not None:
        active_match = match is not None
        time_begin = match["started"] if match else 0
    state_label = (
        state.STATE_LABELS.get(fsm_state, fsm_state or "运行中")
        if running
        else ("启动中…" if starting else ("定时待命" if phase == "waiting" else "待机"))
    )
    if match is None and (running or starting or advisor is not None):
        match = {
            "id": f"standby:{fsm_state or ('starting' if starting else 'advising' if advisor is not None else 'idle')}",
            "standby": True,
            "fsm_state": fsm_state,
            "state_label": state_label,
        }
    elapsed = max(0, int(time.time() - time_begin)) if (active_match and time_begin > 0) else 0
    win_rate = round(wins * 100.0 / games, 1) if games else 0.0
    strategy_key = cfg_mod.strategy_setting()
    strategy_info = {"key": strategy_key, "label": cfg_mod.strategy_label(strategy_key)}
    box_fallback_info = cfg_mod.box_fallback_settings()
    box_fallback_info["strategy_label"] = cfg_mod.strategy_label(box_fallback_info.get("strategy", ""))
    try:
        cum_stats = cumulative_stats.load_stats()
    except Exception:
        cum_stats = {
            "total_games": games,
            "total_wins": wins,
            "total_concede_count": concedes,
            "total_win_rate": win_rate,
        }
    arena_status = arena.arena_brief_snapshot()
    draft_overlay = arena_status.get("draft_overlay")
    # 竞技场对局实测进行中：把活跃中的 fsm_action 实时局面透出到 status.match，
    # 让对局浮窗无缝展示回合、推荐路线、实时胜率与操作日志，且停止按钮路由到竞技场。
    if match is None and arena_status.get("running") and arena_status.get("stage") == "battling":
        arena_fsm = sys.modules.get("hpc_operator.actuator.fsm_action")
        if arena_fsm is not None:
            arena_fsm_state = str(getattr(arena_fsm, "FSM_state", "") or "")
            live = getattr(arena_fsm, "log_state", None)
            combat_key = str(arena_status.get("combat_strategy") or "")
            match = {
                "id": f"arena:{int(getattr(live, 'game_generation', 0) or 0)}",
                "arena": True,
                "mulligan": arena_fsm_state == "Choosing Card",
                "combat_strategy": combat_key,
                "stop_after_game": bool(arena_status.get("stop_after_game")),
            }
            try:
                if live and getattr(live, "available", False):
                    match.update(turn=live.game_num_turns_in_play, our_turn=live.is_my_turn)
            except (KeyError, ValueError, TypeError):
                pass
            active_match = True
            t_begin = float(getattr(arena_fsm, "time_begin", 0.0) or 0.0)
            if t_begin > 0:
                elapsed = max(0, int(time.time() - t_begin))
    tracker_brief = _tracker_brief_safe()
    if (
        not (running or starting or advisor or arena_status["running"] or arena_status["starting"])
        and not (state.ENTER_STATE.get("running") or state.RESTART_STATE.get("running") or resident.is_arm_running())
        and not tracker_brief.get("in_game")
    ):
        window = game_window_bounds()
        if phase_hint := arena.idle_draft_preview.poll(window):
            arena_status["draft_overlay"] = {"phase": phase_hint, "window": window, "cards": []}
    else:
        arena.idle_draft_preview.poll(None)
    if draft_overlay:
        draft_overlay["window"] = game_window_bounds()
    return {
        "server_time": datetime.now().isoformat(timespec="seconds"),
        "started_at": state.SERVER_STARTED_AT,
        "uptime_seconds": max(0, int(time.time() - state.SERVER_STARTED_AT)),
        "version": version.version_info(),
        "is_admin": state.IS_ADMIN,
        "hs_elevated": state.is_process_elevated("Hearthstone.exe") if sys.platform == "win32" else None,
        "hs_window_size": hearthstone_client_size(),
        "running": running,
        "starting": starting,
        "prepared": prepared,
        "overlay_running": False,
        "phase": phase,
        "stopped_by": stopped_by,
        "stop_after_game": stop_after,
        "state": fsm_state,
        "state_label": state_label,
        "in_game": active_match,
        "advising": advisor is not None,
        "match": {**match, "window": game_window_bounds()} if match else None,
        "games": games,
        "wins": wins,
        "concede_count": concedes,
        "win_rate": win_rate,
        "total_games": int(cum_stats["total_games"]),
        "total_wins": int(cum_stats["total_wins"]),
        "total_concede_count": int(cum_stats["total_concede_count"]),
        "total_win_rate": float(cum_stats["total_win_rate"]),
        "game_elapsed_sec": elapsed,
        "schedule_start": start_iso,
        "schedule_end": end_iso,
        "concede": cfg.get("auto_concede") or dict(cfg_mod.DEFAULT_AUTO_CONCEDE),
        "concede_detect": _concede_detect_state(
            arena_battling=bool(arena_status.get("running") and arena_status.get("stage") == "battling")
        ),
        "auto_surrender": cfg.get("auto_surrender") or dict(cfg_mod.DEFAULT_AUTO_SURRENDER),
        "surrenders": settings.surrender_state(),
        "rank_stop": settings.rank_stop_state(),
        "human_like": settings.current_human_like(),
        "user_priority": settings.current_user_priority(),
        "control_handoff": _control_handoff_state(),
        "liveness": _liveness_state(),
        "resident": resident.resident_state(),
        "name_match": _name_match_state(),
        "delays": settings.current_delays(),
        "strategy": strategy_info,
        "strategy_options": cfg_mod.strategy_options(),
        "joint": cfg_mod.joint_setting(),
        "max_search": cfg_mod.max_search_setting(),
        "box_fallback": box_fallback_info,
        "box_dom": cfg_mod.box_dom_settings(),
        "box_status": settings.cached_box_status(),
        "auto_evolution": {},
        "box_context": settings.cached_box_context_summary(),
        "selfcheck": selfcheck_summary(),
        "live_services": live_services_snapshot(cfg, hotkey_ok),
        "permissions": live_permissions_snapshot(),
        "config": {"name": cfg.get("name", ""), "log_root": cfg.get("log_root", "")},
        "last_error": err,
        "last_summary": summary,
        "hotkey_ok": hotkey_ok,
        "hotkey_label": state.STOP_HOTKEY_DISPLAY,
        "theme_mode": cfg_mod.theme_mode_setting(),
        "training_running": training.training_is_busy_safe(),
        "training_brief": training.training_brief_safe(),
        "active_inference_model": training.active_inference_model_brief(),
        "enter_battle": dict(state.ENTER_STATE),
        "restart_hs": state.restart_snapshot(),
        "arena": arena_status,
        "tracker": tracker_brief,
    }


# ---------------------------------------------------------------- Graceful Shutdown
def terminate_child_inference_processes() -> None:
    try:
        training.get_training_svc().shutdown()
    except Exception:
        pass
    try:
        fsm = state.CTRL.fsm
        if fsm is not None:
            for obj in (
                getattr(fsm, "_decision_engine", None),
                getattr(fsm, "local_planner", None),
                getattr(getattr(fsm, "recommendation_flow", None), "planner", None),
            ):
                closer = getattr(obj, "close", None)
                if callable(closer):
                    try:
                        closer()
                    except Exception:
                        pass
    except Exception:
        pass
    try:
        import psutil

        me = psutil.Process(os.getpid())
        skip_exes = {"hearthstone.exe", "hearthstone", "battle.net.exe", "battle.net", "hsang.exe", "hsang"}
        children = []
        for ch in me.children(recursive=True):
            try:
                cname = (ch.name() or "").strip().lower()
            except Exception:
                cname = ""
            if cname not in skip_exes:
                children.append(ch)
        for ch in children:
            try:
                ch.terminate()
            except Exception:
                pass
        if children:
            _, alive = psutil.wait_procs(children, timeout=1.2)
            for ch in alive:
                try:
                    ch.kill()
                except Exception:
                    pass
    except Exception:
        pass


def self_shutdown(keep_intent: bool = False) -> None:
    try:
        from . import tracker as _tracker_mod

        _tracker_mod.stop_tracker()
    except Exception:
        pass
    try:
        arena.cancel_arena_if_running(reason="shutdown")
    except Exception:
        pass
    try:
        if state.CTRL.automation_thread is not None:
            try:
                if keep_intent:
                    automation.api_stop({"mode": "now", "_resident_internal": True, "keep_schedule": True})
                else:
                    automation.api_stop({"mode": "now"})
            except Exception:
                pass
            deadline = time.time() + 6.0
            while time.time() < deadline and state.CTRL.automation_thread is not None:
                time.sleep(0.15)
    except Exception:
        pass
    if not keep_intent:
        try:
            resident.record_manual_stop("桌面客户端退出", scope="console")
        except Exception:
            pass
    try:
        settings.stop_calibration()
    except Exception:
        pass
    terminate_child_inference_processes()
    os._exit(0)


def api_check_release_update() -> tuple[dict[str, Any], int]:
    """Resolve the latest stable GitHub Release tag without hitting anonymous API rate limits."""
    import json
    import re
    import urllib.error
    import urllib.request

    repo_candidates = (
        "xingbofeng/HearthPilot-Client",
    )
    headers = {"User-Agent": "HearthPilot-Client"}

    for repo_slug in repo_candidates:
        latest_web = f"https://github.com/{repo_slug}/releases/latest"
        for method in ("HEAD", "GET"):
            try:
                req = urllib.request.Request(latest_web, method=method, headers=headers)
                with urllib.request.urlopen(req, timeout=8) as resp:
                    final_url = str(resp.geturl() or "")
                    m = re.search(r"/releases/tag/([^/?#]+)", final_url)
                    if m:
                        tag = urllib.request.unquote(m.group(1))
                        return {
                            "ok": True,
                            "tag_name": tag,
                            "release_url": final_url,
                            "draft": False,
                            "prerelease": False,
                        }, 200
            except urllib.error.HTTPError as exc:
                if exc.code == 405 and method == "HEAD":
                    continue
                if exc.code == 404:
                    break
            except Exception:
                break

    last_http_error: int | None = None
    for repo_slug in repo_candidates:
        latest_web = f"https://github.com/{repo_slug}/releases/latest"
        latest_api = f"https://api.github.com/repos/{repo_slug}/releases/latest"
        try:
            req = urllib.request.Request(
                latest_api,
                headers={**headers, "Accept": "application/vnd.github+json"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                return {
                    "ok": True,
                    "tag_name": str(data.get("tag_name") or ""),
                    "release_url": str(data.get("html_url") or latest_web),
                    "draft": bool(data.get("draft")),
                    "prerelease": bool(data.get("prerelease")),
                    "assets": list(data.get("assets") or ()),
                }, 200
        except urllib.error.HTTPError as exc:
            last_http_error = exc.code
            if exc.code == 404:
                continue
            return {"ok": False, "error": f"暂时无法查询 GitHub 稳定版（HTTP {exc.code}）。"}, 502
        except Exception:
            continue
    if last_http_error == 404:
        return {"ok": False, "error": "GitHub 暂无可用的稳定版。"}, 404
    return {"ok": False, "error": "无法连接 GitHub，请稍后重试。"}, 502


def api_export_diagnostics() -> tuple[dict[str, Any], int]:
    """Assemble a redacted v3 diagnostic `.zip` bundle under `logs/diagnostics/`."""
    import platform
    from datetime import datetime
    from hpc_operator.core.adapters.diag.bundle import export_v3_bundle
    from hpc_operator.core.adapters.diag import context as diag_context

    ts_label = datetime.now().strftime("%Y%m%d-%H%M%S")
    diag_dir = state.ROOT / "logs" / "diagnostics"
    dst = diag_dir / f"hearthpilot-client-diag-{ts_label}.zip"

    ctx = diag_context.get()
    session_id = str(ctx.get("session") or f"ui-{ts_label}")
    cfg = state.load_config()
    box_dom_cfg = cfg_mod.box_dom_settings()
    env_info = {
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": platform.python_version(),
        "strategy": cfg_mod.strategy_setting(),
        "box_mode": "dom" if box_dom_cfg.get("enabled") else "ocr",
        "root": str(state.ROOT),
    }

    legacy_files: list[tuple[str, str]] = []
    runtime_log = getattr(state, "RUNTIME_LOG", state.ROOT / "ui_log_last.txt")
    if runtime_log.is_file():
        try:
            from hpc_operator.perception.power_log import read_tail_lines

            lines = read_tail_lines(runtime_log, max_lines=2000, max_bytes=1024 * 1024)
            legacy_files.append(("legacy/ui_log_last.txt", "\n".join(lines) + ("\n" if lines else "")))
        except OSError:
            pass

    fallback_events = []
    with state._log_lock:
        for entry in list(state._log_buffer)[-400:]:
            fallback_events.append({
                "ts": entry.get("ts") or entry.get("t") or "",
                "t": float(entry.get("ts_num") or 0.0),
                "lvl": str(entry.get("level") or "INFO"),
                "tag": "UI",
                "msg": str(entry.get("msg") or ""),
            })

    runtime_dir = state.ROOT / "logs" / "diag_runtime"
    incidents_root = state.ROOT / "logs" / "incidents"
    try:
        res = export_v3_bundle(
            dst,
            session_id=session_id,
            meta={"app": "HearthPilot-Client", "session": session_id},
            env_info=env_info,
            incidents=[],
            runtime_dir=runtime_dir if runtime_dir.is_dir() else None,
            incidents_root=incidents_root if incidents_root.is_dir() else None,
            fallback_events=fallback_events,
            config_snapshot=cfg,
            legacy_files=legacy_files,
        )
    except Exception as exc:
        hs_logging.log_exception("导出诊断日志失败", emit_fn=state.log)
        return {"ok": False, "error": f"导出诊断日志失败：{exc}"}, 500

    res["dir"] = str(diag_dir)
    res["message"] = f"已导出脱敏诊断包：{dst.name}"
    state.log("SYS", f"[诊断] 已导出诊断日志包：{dst}")
    return res, 200


def api_serve_stop(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    body = body or {}
    keep_intent = bool(body.get("keep_intent"))
    threading.Thread(target=self_shutdown, args=(keep_intent,), name="hs-self-stop", daemon=True).start()
    return {"ok": True, "message": "已受理：桌面引擎正在优雅退出"}, 200
