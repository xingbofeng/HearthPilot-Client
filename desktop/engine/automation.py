"""Automation FSM lifecycle, read-only advisor, emergency cancel, battle entry, HS restart, and hotkeys."""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from hpc_operator.perception import config as cfg_mod
from hpc_operator.perception import hs_logging
from hpc_operator.telemetry import battle_record

from . import arena, resident, settings, state

AUTOMATION_STOP_TIMEOUT = 15.0
RESTART_MAIN_MENU_TIMEOUT_SECONDS = 180.0

_HOTKEY_HANDLES: list[Any] = []
_MANUAL_CONCEDE_LOCK = threading.Lock()
_MODE_CLICK_LOCK = threading.Lock()
_current_stage: Optional[str] = None


# ---------------------------------------------------------------- Read-Only Advisor
def _advisor_worker(advisor) -> None:
    try:
        while not advisor.stopped.is_set():
            try:
                advisor.poll()
            except OSError:
                advisor.close()
            advisor.stopped.wait(0.25)
    except Exception as exc:
        with state.CTRL.lock:
            if state.CTRL.advisor is advisor:
                state.CTRL.last_error = f"只读推荐已停止：{exc}"
                state.log("ERROR", state.CTRL.last_error)
    finally:
        advisor.close()
        with state.CTRL.lock:
            if state.CTRL.advisor is advisor:
                state.CTRL.advisor = None


def api_advisor(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Read-only inference advisor session (never starts the FSM or input hooks)."""
    from hpc_operator.runtime import sdk_host
    from hpc_sim_pilot.advisor import ReadOnlyAdvisor

    body = body or {}
    with state.CTRL.lock:
        if body.get("enabled") is False:
            try:
                from . import agent as agent_mod

                agent_mod.stop_managed_mcp_agent()
            except Exception:
                pass
            if state.CTRL.advisor is not None:
                state.CTRL.advisor.stop()
                state.CTRL.advisor = None
                state.log("SYS", "只读推荐已关闭")
            return {"ok": True, "message": "已关闭推荐"}
        if body.get("enabled") is not True:
            return {"ok": False, "error": "缺少推荐开关"}
        if state.CTRL.advisor is not None:
            return {"ok": True, "message": "只读推荐已开启"}
        if arena.is_arena_busy():
            return {"ok": False, "error": "请先停止竞技场实测或选牌助手，再打开天梯只读推理参考。"}
        if state.CTRL.automation_thread is not None or state.CTRL.starting:
            return {"ok": False, "error": "请先停止 AI 实测，再打开只读推理参考。"}
        if (
            state.CTRL.schedule.get("start")
            or state.ENTER_STATE["running"]
            or state.RESTART_STATE["running"]
            or resident.busy_reason()
            or resident.will_act()
        ):
            return {"ok": False, "error": "请先停止运行中任务或取消定时评测计划，再打开只读推理参考。"}
        cfg = state.load_config()
        root = str(cfg.get("log_root") or "").strip()
        if not root or not Path(root).is_dir():
            return {"ok": False, "error": "请先设置有效的炉石日志目录。"}
        strategy = str(body.get("strategy") or cfg_mod.strategy_setting() or "")
        is_sdk = sdk_host.is_sdk_strategy_key(strategy)
        if not strategy.startswith("hearthpilot:") and not is_sdk:
            return {"ok": False, "error": "请选择 HearthPilot 训练套牌或已挂载的 MCP / SDK 策略。"}
        try:
            if strategy == sdk_host.LIVE_AGENT_STRATEGY_KEY or strategy.startswith("agent:"):
                sdk_host.set_live_agent_enabled(True)
            cfg_mod.save_strategy_setting(strategy)
        except KeyError:
            return {"ok": False, "error": "未知的策略或训练卡组。"}
        if not is_sdk:
            from . import training as training_api

            pf_ok, pf_err, strategy = training_api.apply_live_deck_preflight_before_start(strategy)
            if not pf_ok:
                return {"ok": False, "error": pf_err}
        state.apply_constants(cfg.get("name") or "", root)

        def emit(text: str) -> None:
            if state.CTRL.advisor is advisor:
                state.log("INFO", text)

        if is_sdk:
            try:
                from hpc_operator.runtime.agent_broker import get_agent_turn_broker

                get_agent_turn_broker().reset()
            except Exception:
                pass
            advisor = sdk_host.SdkReadOnlyAdvisor(Path(root), strategy, emit)
        else:
            advisor = ReadOnlyAdvisor(Path(root), strategy, emit)
        state.CTRL.advisor = advisor
        state.CTRL.last_error = None
        try:
            threading.Thread(target=_advisor_worker, args=(advisor,), name="hs-advisor", daemon=True).start()
            if is_sdk:
                from . import agent as agent_mod

                agent_mod.start_managed_mcp_agent()
        except Exception:
            state.CTRL.advisor = None
            raise
    return {"ok": True, "message": "已打开只读推荐，请在炉石中自行对战。"}


def api_control_status() -> dict[str, Any]:
    """Lightweight poll endpoint for the desktop floating control pill & HUD bar."""
    try:
        from hpc_operator.actuator.user_priority import get_user_priority_controller

        snap = get_user_priority_controller().snapshot()
    except Exception:
        snap = {"enabled": False, "active": False, "state": "disabled"}
    return {
        "ok": True,
        "user_priority": settings.current_user_priority(),
        "control_handoff": snap,
    }


def _refocus_hearthstone_async(ctrl) -> None:
    """Bring Hearthstone back to front right after a pill/HUD click or hotkey handoff.

    On macOS, clicking a button inside Electron's floating control pill can cause
    WindowServer to activate the Electron host app (sliding out of Hearthstone's
    Fullscreen Space back to HearthPilot-Client's main window). Re-focusing
    Hearthstone immediately keeps the player right inside the match!
    """
    def _worker() -> None:
        try:
            from hpc_operator.viewport.get_screen import focus_hearthstone_if_present

            ctrl.mark_hearthstone_focused()
            focus_hearthstone_if_present()
            ctrl.mark_hearthstone_focused()
        except Exception:
            pass

    threading.Thread(target=_worker, name="hs-handoff-focus", daemon=True).start()


def api_control_handoff(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Handle explicit user handoff actions: return_to_ai | yield | lock | unlock | toggle_lock | toggle | ignore_rope."""
    body = body or {}
    action = str(body.get("action") or "return_to_ai").strip().lower()
    source = str(body.get("source") or "ui").strip() or "ui"
    from hpc_operator.actuator.user_priority import get_user_priority_controller

    ctrl = get_user_priority_controller()
    if action in ("return_to_ai", "unlock"):
        res = ctrl.request_return_to_ai(source=source)
    elif action == "yield":
        reason = str(body.get("reason") or "").strip()
        res = ctrl.request_manual_yield(reason=reason)
    elif action in ("lock", "lock_turn"):
        reason = str(body.get("reason") or "").strip()
        res = ctrl.request_lock(reason=reason, source=source)
    elif action == "toggle_lock":
        res = ctrl.request_toggle_lock(source=source)
    elif action == "ignore_rope":
        res = ctrl.request_ignore_rope()
    elif action == "toggle":
        res = ctrl.request_toggle(source=source)
    else:
        return {"ok": False, "error": f"不支持的控制权指令：{action}"}

    resolved = str(res.get("resolved_action") or action)
    if res.get("ok"):
        if resolved == "return_to_ai" and ctrl.is_our_turn():
            _refocus_hearthstone_async(ctrl)
        elif sys.platform == "darwin" and source in ("pill", "match_hud") and ctrl.is_self_app_frontmost():
            _refocus_hearthstone_async(ctrl)
    return res


# ---------------------------------------------------------------- FSM Automation Thread
def _reset_score(fsm) -> None:
    fsm.game_count = 0
    fsm.win_count = 0
    fsm.concede_count = 0


def start_automation(reset_stats: bool = True) -> tuple[bool, str]:
    """Reserve the ladder for direct callers, including the legacy scheduler."""
    with state.CTRL.lock:
        if arena.is_arena_busy():
            return False, "竞技场任务正在运行中。"
        if state.CTRL.starting or state.CTRL.automation_thread is not None:
            return False, "天梯 AI 实测已启动。"
        state.CTRL.starting = True
    try:
        return _start_reserved_automation(reset_stats)
    finally:
        with state.CTRL.lock:
            state.CTRL.starting = False


def _start_reserved_automation(reset_stats: bool) -> tuple[bool, str]:
    if state.CTRL.advisor is not None:
        return False, state.CLOSE_ADVISOR_ERROR
    if cfg_mod.uses_box_ai():
        from hpc_strategies.hsbox.box_api.health import box_queue_gate_error

        error = box_queue_gate_error(
            force=True,
            missing_grace_sec=0.0,
            hung_grace_sec=0.0,
            cdp_grace_sec=3.0,
        )
        if error:
            return False, error
    elif sys.platform == "win32" and str(cfg_mod.strategy_setting() or "").startswith("hearthpilot:"):
        from hpc_sim_pilot.planner import probe_hearthpilot_environment

        if not probe_hearthpilot_environment().get("ready"):
            return False, "HearthPilot 推理引擎未就绪，请检查所选模型和引擎目录。"
    if not cfg_mod.uses_box_ai():
        cur_sk = cfg_mod.strategy_setting()
        if cur_sk.startswith("hearthpilot:"):
            from . import training as training_api

            pf_ok, pf_err, _resolved_sk = training_api.apply_live_deck_preflight_before_start(cur_sk)
            if not pf_ok:
                return False, pf_err
        else:
            try:
                from hpc_operator.runtime.agent_broker import get_agent_turn_broker

                get_agent_turn_broker().reset()
            except Exception:
                pass
    resident.note_automation_started()
    try:
        settings.stop_calibration()
    except Exception:
        pass
    cfg = state.load_config()
    name = (cfg.get("name") or "").strip()
    log_root = (cfg.get("log_root") or "").strip()
    try:
        state.apply_constants(name, log_root)
        from hpc_operator.actuator import fsm_action as fsm

        state.CTRL.fsm = fsm
    except Exception as exc:
        hs_logging.log_exception("控制台未捕获异常", emit_fn=state.log)
        return False, f"AI 实测组件加载失败：{exc}"
    fsm.quitting_flag = False
    fsm.stop_after_current_game = False
    fsm.FSM_state = ""
    fsm.time_begin = 0.0
    if reset_stats:
        _reset_score(fsm)
    try:
        fsm.print_info_init()
        fsm.init()
    except Exception as exc:
        hs_logging.log_exception("控制台未捕获异常", emit_fn=state.log)
        return False, f"AI 实测初始化失败：{exc}"
    state.CTRL.last_error = None
    state.CTRL.last_summary = None
    state.CTRL.stopped_by = None
    state.CTRL.phase = "playing"
    state.CTRL.prepared = True
    if reset_stats:
        state.begin_battle_session()
        state.log("SYS", f"AI 实测启动：用户 {name}，日志目录 {log_root}（统计从 0 开始）")
    else:
        if not battle_record.session_stamp():
            state.begin_battle_session()
        state.log(
            "SYS",
            f"AI 实测恢复：用户 {name}，日志目录 {log_root}（统计继续累计：已完成 {int(getattr(fsm, 'game_count', 0) or 0)} 场）",
        )
    if name and "#" not in name:
        state.log("WARN", "用户 ID 未包含 #编号，可能无法识别己方玩家，建议填写完整战网昵称。")
    state.stdout_capture_start()
    register_hotkey()
    t = threading.Thread(target=_automation_worker, args=(fsm,), name="hs-automation", daemon=True)
    state.CTRL.run_id += 1
    state.CTRL.automation_thread = t
    t.start()
    try:
        from . import agent as agent_mod

        agent_mod.start_managed_mcp_agent()
    except Exception:
        pass
    return True, "AI 实测已启动"


def _automation_worker(fsm) -> None:
    summary = {"games": 0, "wins": 0, "concedes": 0}
    com_ready = False
    if sys.platform == "win32":
        try:
            import pythoncom

            pythoncom.CoInitialize()
            com_ready = True
        except Exception:
            state.log("WARN", "COM 初始化失败（若崩溃请检查 pywin32）。")
    action_cancelled = getattr(fsm, "ActionCancelled", SystemExit)
    try:
        try:
            from hpc_operator.actuator.user_priority import get_user_priority_controller

            get_user_priority_controller().on_automation_started()
        except Exception:
            pass
        fsm.AutoHS_automata()
    except (SystemExit, action_cancelled):
        pass
    except Exception:
        tb = traceback.format_exc()
        hs_logging.log_exception("控制台未捕获异常", emit_fn=state.log)
        state.log("ERROR", "AI 实测线程异常退出，堆栈如下：")
        for line in tb.rstrip().splitlines():
            state.log("ERROR", "  " + line)
        with state.CTRL.lock:
            state.CTRL.last_error = "AI 实测运行异常：请查看页面「实时日志」中的 ERROR 详情。"
    finally:
        try:
            from hpc_operator.actuator.user_priority import get_user_priority_controller

            get_user_priority_controller().on_automation_stopped()
        except Exception:
            pass
        try:
            from . import agent as agent_mod

            agent_mod.stop_managed_mcp_agent()
        except Exception:
            pass
        box_reason = getattr(fsm, "box_stop_reason", "")
        box_recover_scheduled = False
        if box_reason:
            if sys.platform == "win32" and resident.resident_enabled() and not resident.stop_reason():
                box_recover_scheduled = True
            else:
                resident.request_pause("box_unavailable")
        state.stdout_capture_stop()
        try:
            fsm.print_info_close()
        except Exception:
            pass
        with state.CTRL.lock:
            if box_reason and not box_recover_scheduled:
                state.CTRL.stopped_by = "box_unavailable"
                state.CTRL.last_error = box_reason
            elif box_reason:
                state.CTRL.last_error = box_reason
            summary = {
                "games": int(fsm.game_count),
                "wins": int(fsm.win_count),
                "concedes": int(getattr(fsm, "concede_count", 0) or 0),
            }
            rank_reason = getattr(fsm, "_rank_stop_stop_reason", None)
            rank_reached = bool(getattr(fsm, "_rank_stop_triggered", False) and rank_reason)
            if rank_reached:
                state.CTRL.stopped_by = "rank_reached"
                state.CTRL.phase = "finished"
            state.CTRL.last_summary = {**summary, "stopped_by": state.CTRL.stopped_by}
            state.CTRL.automation_thread = None
            try:
                fsm.time_begin = 0.0
                fsm.FSM_state = ""
            except Exception:
                pass
            if state.CTRL.phase == "stopping" and state.CTRL.stopped_by == "schedule":
                state.CTRL.phase = "finished"
                state.CTRL.schedule = {"start": None, "end": None}
                state.persist_schedule(None, None)
            elif not rank_reached:
                state.CTRL.phase = "idle"
        if summary["games"]:
            state.log(
                "SYS",
                f"AI 实测结束：共完成 {summary['games']} 场对局，胜 {summary['wins']} 场"
                f"{'，早停结束 ' + str(summary['concedes']) + ' 场' if summary['concedes'] else ''}。",
            )
        else:
            state.log("SYS", "AI 实测结束。")
        if box_recover_scheduled:
            resident.recover_box_async(box_reason)
        try:
            from hpc_operator.telemetry.sample_library import finalize_live_match

            finalize_live_match(result="INCOMPLETE", source_mode="auto")
        except Exception:
            pass
        state.flush_battle_blocks()
        try:
            from hpc_operator.core.bootstrap.logging_setup import get_runtime

            get_runtime(state.ROOT).end_session(reason="stopped", summary=summary)
        except Exception:
            pass
        if com_ready:
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception:
                pass


# ---------------------------------------------------------------- Start / Stop / Cancel
def api_start(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    resident.set_arm_pending(False)
    keep_score = bool(body.get("keep_score"))
    keep_schedule = bool(body.get("keep_schedule"))
    with state.CTRL.lock:
        if arena.is_arena_busy():
            return {"ok": False, "error": "请先停止竞技场实测或选牌助手，再启动天梯 AI 实测。"}
        if state.CTRL.advisor is not None:
            return {"ok": False, "error": state.CLOSE_ADVISOR_ERROR}
        if state.CTRL.automation_thread is not None:
            return {"ok": False, "error": "AI 实测已经在运行中。"}
        if state.CTRL.starting:
            return {"ok": False, "error": "AI 实测正在启动中，请稍候……"}
        cfg = state.load_config()
        name = (cfg.get("name") or "").strip()
        log_root = (cfg.get("log_root") or "").strip()
        if not name:
            return {"ok": False, "error": "请先在 AI 实测台填写并保存战网昵称。"}
        if not log_root:
            return {"ok": False, "error": "请先填写炉石日志目录。"}
        if not os.path.isdir(log_root):
            return {"ok": False, "error": f"日志目录不存在：{log_root}"}
        req_strat = str(body.get("strategy") or "").strip()
        if req_strat:
            try:
                from hpc_operator.runtime import sdk_host

                if req_strat == sdk_host.LIVE_AGENT_STRATEGY_KEY or req_strat.startswith("agent:"):
                    sdk_host.set_live_agent_enabled(True)
                cfg_mod.save_strategy_setting(req_strat)
            except KeyError:
                return {"ok": False, "error": f"未知的推荐来源或训练套牌：{req_strat}"}
        if not cfg_mod.strategy_setting():
            return {"ok": False, "error": "请先在界面上方下拉列表中选择当前使用的训练套牌！"}
        if sys.platform == "win32" and not state.IS_ADMIN:
            hs_elev = state.is_process_elevated("Hearthstone.exe")
            box_elev = state.is_process_elevated("HSAng.exe")
            if hs_elev is True:
                return {
                    "ok": False,
                    "need_elevation": True,
                    "error": "检测到《炉石传说》正以管理员身份运行，标准权限无法向其传递交互事件（Windows UIPI 限制）。请点击「以管理员身份授权并重启」后再启动 AI 实测。",
                }
            if cfg_mod.uses_box_ai() or box_elev is True:
                return {
                    "ok": False,
                    "need_elevation": True,
                    "error": "网易炉石盒子（HSAng.exe）以管理员权限运行，其悬浮层可能触发 Windows UIPI 拦截标准权限交互事件。请点击「以管理员身份授权并重启」后再使用盒子模式实测。",
                }
        if not keep_schedule:
            state.CTRL.schedule = {"start": None, "end": None}
        state.CTRL.starting = True

    resident.note_automation_started()
    try:
        settings.stop_calibration()
    except Exception:
        pass
    try:
        if not keep_schedule:
            state.persist_schedule(None, None)
    except Exception:
        with state.CTRL.lock:
            state.CTRL.starting = False
        raise
    state.ensure_macos_awake()
    if keep_score:
        state.log("SYS", "收到恢复请求，正在续跑 AI 实测（统计继续累计，不清零）……")
    else:
        state.log("SYS", "收到启动请求，正在初始化 AI 实测组件（首次启动可能较慢，请稍候）……")

    def _boot() -> None:
        try:
            ok, msg = _start_reserved_automation(reset_stats=not keep_score)
            if not ok:
                with state.CTRL.lock:
                    state.CTRL.last_error = msg
                state.log("ERROR", msg)
            else:
                resident.after_manual_start()
        finally:
            with state.CTRL.lock:
                state.CTRL.starting = False

    try:
        threading.Thread(target=_boot, name="hs-boot", daemon=True).start()
    except Exception:
        with state.CTRL.lock:
            state.CTRL.starting = False
        raise
    if keep_score:
        return {"ok": True, "message": "正在恢复 AI 实测（统计继续累计），请稍候……"}
    return {"ok": True, "message": "正在启动 AI 实测，请稍候……"}


def api_stop(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    internal = bool(body.get("_resident_internal"))
    keep_schedule = bool(body.get("keep_schedule")) or internal
    mode = str(body.get("mode") or "now")
    if mode == "cancel_after_game":
        with state.CTRL.lock:
            if state.CTRL.automation_thread is None:
                return {"ok": False, "error": "当前没有正在运行的 AI 实测。"}
            fsm = state.CTRL.fsm
            if state.CTRL.phase == "stopping":
                state.CTRL.phase = "playing"
            if state.CTRL.stopped_by == "user_after_game":
                state.CTRL.stopped_by = None
        try:
            fsm.request_cancel_stop_after_game()
        except Exception as exc:
            return {"ok": False, "error": f"取消本局后停止失败：{exc}"}
        if not internal:
            resident.clear_manual_stop("用户取消本局后停止")
        state.log("SYS", "已取消：本局对局结束后停止，AI 实测将继续运行。")
        return {"ok": True, "message": "已取消本局后停止，AI 实测将继续运行"}

    if not internal:
        resident.request_pause("user_stop")
        resident.record_manual_stop("用户停止（本局结束后）" if mode == "after_game" else "用户停止 AI 实测")
        if resident.is_arm_running():
            try:
                _be = sys.modules.get("hpc_operator.actuator.battle_entry")
                if _be is not None:
                    _be.request_cancel()
            except Exception:
                pass
    if mode == "after_game":
        with state.CTRL.lock:
            if state.CTRL.automation_thread is None:
                return {"ok": False, "error": "当前没有正在运行的 AI 实测。"}
            fsm = state.CTRL.fsm
            state.CTRL.phase = "stopping"
            if not internal:
                state.CTRL.stopped_by = "user_after_game"
            if state.CTRL.schedule.get("end") and not keep_schedule:
                state.CTRL.schedule = {"start": None, "end": None}
                state.persist_schedule(None, None)
        try:
            fsm.request_stop_after_game()
        except Exception as exc:
            return {"ok": False, "error": f"发送停止请求失败：{exc}"}
        state.log("WARN", "已请求：本局对局结束后停止。")
        return {"ok": True, "message": "本局对局结束后将停止"}

    with state.CTRL.lock:
        if state.CTRL.automation_thread is None:
            return {"ok": False, "error": "当前没有正在运行的 AI 实测。"}
        fsm = state.CTRL.fsm
        state.CTRL.phase = "idle"
        if not internal:
            state.CTRL.stopped_by = "user_immediate"
        if not keep_schedule:
            state.CTRL.schedule = {"start": None, "end": None}
    if not keep_schedule:
        state.persist_schedule(None, None)
    # 使用 sys.modules.get 避免在后台线程导入 torch / paddleocr 持有 Python 全局
    # import lock 时阻塞「立即停止」指令（实测曾卡死 7s+ 导致前端超时强制重启后端）。
    try:
        _ab = sys.modules.get("hpc_operator.runtime.agent_broker")
        if _ab is not None and getattr(_ab, "_GLOBAL_BROKER", None) is not None:
            _ab._GLOBAL_BROKER.notify_abort()
    except Exception:
        pass
    try:
        _ag = sys.modules.get("engine.agent") or sys.modules.get("desktop.engine.agent")
        if _ag is not None:
            _ag.stop_managed_mcp_agent()
    except Exception:
        pass
    try:
        _cd = sys.modules.get("hpc_operator.actuator.click_driver")
        if _cd is not None:
            _cd.request_cancel()
    except Exception:
        pass
    try:
        _be = sys.modules.get("hpc_operator.actuator.battle_entry")
        if _be is not None:
            _be.request_cancel()
    except Exception:
        pass
    try:
        fsm.request_immediate_stop()
    except Exception as exc:
        return {"ok": False, "error": f"发送停止指令失败：{exc}"}
    state.log("WARN", "已发送立即停止指令。")
    return {"ok": True, "message": "正在停止……"}


def api_cancel(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    _be = sys.modules.get("hpc_operator.actuator.battle_entry")
    try:
        _ab = sys.modules.get("hpc_operator.runtime.agent_broker")
        if _ab is not None and getattr(_ab, "_GLOBAL_BROKER", None) is not None:
            _ab._GLOBAL_BROKER.notify_abort()
    except Exception:
        pass
    try:
        _ag = sys.modules.get("engine.agent") or sys.modules.get("desktop.engine.agent")
        if _ag is not None:
            _ag.stop_managed_mcp_agent()
    except Exception:
        pass

    cancelled: list[str] = []
    notes: list[str] = []
    arena_cancelled = arena.cancel_arena_if_running(reason="user_cancel")
    if arena_cancelled:
        cancelled.append(arena_cancelled)
    source = str((body or {}).get("source") or "")
    if source == "hotkey":
        with state.CTRL.lock:
            state.CTRL.schedule = {"start": None, "end": None}
    if state.CTRL.advisor is not None:
        api_advisor({"enabled": False})
        cancelled.append("只读推荐")
    resident.request_pause(str(state.CTRL.stopped_by or "user_cancel"))
    resident.record_manual_stop(f"{state.STOP_HOTKEY_DISPLAY} 急停" if source == "hotkey" else "用户急停/取消")
    with state.ENTER_LOCK:
        entering = bool(state.ENTER_STATE.get("running"))
    with state.RESTART_LOCK:
        restarting = bool(state.RESTART_STATE.get("running"))
    arming = resident.is_arm_running()
    with state.CTRL.lock:
        fsm = state.CTRL.fsm
        automating = state.CTRL.automation_thread is not None

    if entering or restarting or arming:
        if _be is not None:
            try:
                _be.request_cancel()
            except Exception:
                pass
        if entering:
            cancelled.append("进入对战（等待/点击循环）")
        if restarting:
            cancelled.append("重启炉石后的等待")
        if arming:
            cancelled.append("常驻开启装配")
    if automating and fsm is not None:
        try:
            state.CTRL.phase = "idle"
            state.CTRL.stopped_by = "user_cancel"
            try:
                _cd = sys.modules.get("hpc_operator.actuator.click_driver")
                if _cd is not None:
                    _cd.request_cancel()
            except Exception:
                pass
            fsm.request_immediate_stop()
            cancelled.append("AI 实测（立即停）")
        except Exception as exc:
            notes.append(f"停止 AI 实测失败：{exc}")

    if not cancelled:
        message = "当前没有正在跑的动作，无需取消。"
    else:
        message = "已发送停止指令：" + "、".join(cancelled)
        if notes:
            message += "（" + "；".join(notes) + "）"
    if source == "hotkey":
        message = f"{state.STOP_HOTKEY_DISPLAY} —— " + message
    state.log("WARN", message)
    return {"ok": True, "cancelled": cancelled, "message": message}


# ---------------------------------------------------------------- Hotkeys
def register_hotkey() -> None:
    try:
        remove_hotkey()
        if sys.platform == "darwin":
            from hpc_operator.core.adapters.platform.macos import register_global_hotkey

            _HOTKEY_HANDLES.append(register_global_hotkey("ctrl+q", on_ctrl_q))
            state.CTRL.hotkey_registered = True
            state.log("SYS", f"热键 {state.STOP_HOTKEY_DISPLAY}（急停）已注册（macOS CoreGraphics 轮询）。")
            return
        import keyboard

        try:
            keyboard.remove_hotkey("ctrl+q")
        except Exception:
            pass
        _HOTKEY_HANDLES.append(keyboard.add_hotkey("ctrl+q", on_ctrl_q))
        state.CTRL.hotkey_registered = True
        state.log("SYS", "热键 Ctrl+Q（急停）已注册。")
    except Exception as exc:
        state.CTRL.hotkey_registered = False
        state.log("WARN", f"注册 {state.STOP_HOTKEY_DISPLAY} 热键失败：{exc}（仍可用界面急停按钮取消）")


def remove_hotkey() -> None:
    try:
        if sys.platform == "darwin":
            from hpc_operator.core.adapters.platform.macos import unregister_global_hotkey

            while _HOTKEY_HANDLES:
                unregister_global_hotkey(_HOTKEY_HANDLES.pop())
        else:
            import keyboard

            while _HOTKEY_HANDLES:
                try:
                    keyboard.remove_hotkey(_HOTKEY_HANDLES.pop())
                except Exception:
                    pass
    except Exception:
        pass
    state.CTRL.hotkey_registered = False


def on_ctrl_q() -> None:
    try:
        api_cancel({"source": "hotkey"})
    except Exception as exc:
        state.log("ERROR", f"{state.STOP_HOTKEY_DISPLAY} 取消失败：{exc}")
    try:
        state.persist_schedule(None, None)
    except Exception:
        pass


# ---------------------------------------------------------------- Manual Actions & Hearthstone Restart
def launch_hearthstone_via_battlenet():
    from hpc_operator.actuator import click_driver

    return click_driver.enter_HS()


def hearthstone_window_ready() -> bool:
    try:
        from hpc_operator.viewport import get_screen

        return bool(get_screen.test_hs_available())
    except Exception:
        return False


def battlenet_window_ready() -> bool:
    try:
        from hpc_operator.viewport import get_screen

        return bool(get_screen.get_battlenet_hwnd())
    except Exception:
        return False


def focus_hearthstone_if_present() -> bool:
    try:
        from hpc_operator.viewport import get_screen

        return bool(get_screen.focus_hearthstone_if_present())
    except Exception:
        return False


def manual_input_busy() -> bool:
    return _MODE_CLICK_LOCK.locked() or _MANUAL_CONCEDE_LOCK.locked()


def mode_click_inner(mode: str) -> dict[str, Any]:
    from hpc_operator.actuator import click_driver

    if state.CTRL.advisor is not None:
        return {"ok": False, "error": state.CLOSE_ADVISOR_ERROR}
    if state.CTRL.automation_thread is not None or state.CTRL.starting:
        return {"ok": False, "error": "AI 实测已经在运行中；请先停止再切换模式。"}
    with state.ENTER_LOCK:
        if state.ENTER_STATE["running"]:
            return {"ok": False, "error": "「进入对战」正在跑，等它结束再切模式。"}
    with state.CTRL.lock:
        if arena.is_arena_busy() or not _MODE_CLICK_LOCK.acquire(blocking=False):
            return {"ok": False, "error": "竞技场或模式切换任务正在运行中。"}
    try:
        click_driver.click_mode_option(mode, points=cfg_mod.load_mode_click_points())
    except Exception as exc:
        return {"ok": False, "error": f"切换模式失败：{exc}"}
    finally:
        _MODE_CLICK_LOCK.release()
    message = f"已点击切换到 {mode}"
    state.log("SYS", message)
    return {"ok": True, "mode": mode, "message": message}


def api_concede_now(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    del body
    if state.CTRL.advisor is not None:
        return {"ok": False, "error": state.CLOSE_ADVISOR_ERROR}
    with state.ENTER_LOCK:
        if state.ENTER_STATE["running"]:
            return {"ok": False, "error": "「进入对战」正在执行，请等结束后再操作。"}
    from hpc_operator.actuator import click_driver

    with state.CTRL.lock:
        if arena.is_arena_busy():
            return {"ok": False, "error": "请先停止竞技场任务。"}
        if not _MANUAL_CONCEDE_LOCK.acquire(blocking=False):
            return {"ok": False, "error": "上一次结束当局动作尚未完成，请稍候。"}
    try:
        with click_driver.hearthstone_action_session():
            click_driver.click_setting()
            time.sleep(1.0)
            click_driver.click_concede()
        time.sleep(1.0)
    except Exception as exc:
        return {"ok": False, "error": f"结束当局执行失败：{exc}"}
    finally:
        _MANUAL_CONCEDE_LOCK.release()
    message = "已发送提前结束当局指令；请目视确认对局是否结束"
    state.log("SYS", message)
    return {"ok": True, "message": message}


def api_enter_battle_status() -> dict[str, Any]:
    with state.ENTER_LOCK:
        return {"ok": True, "enter_battle": dict(state.ENTER_STATE)}


def api_enter_battle(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    from hpc_operator.actuator import battle_entry

    body = body or {}
    guard = resident.busy_reason()
    if guard:
        return {"ok": False, "error": guard}
    if state.CTRL.automation_thread is not None or state.CTRL.starting:
        return {"ok": False, "error": "AI 实测已经在运行中，无需手动引导进入对战。"}
    raw_index = body.get("deck_index")
    deck_index = None
    if raw_index not in ("", None):
        try:
            deck_index = int(raw_index)
        except (TypeError, ValueError):
            return {"ok": False, "error": "deck_index 必须是 1-9 的整数（或省略）"}
        if not 1 <= deck_index <= 9:
            return {"ok": False, "error": "deck_index 必须是 1-9"}
    try:
        interval = float(body.get("interval") or battle_entry.CHECK_INTERVAL_SECONDS)
        timeout = float(body.get("timeout") or battle_entry.MAIN_MENU_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        return {"ok": False, "error": "interval / timeout 必须是数字（秒）"}
    if interval <= 0 or timeout <= 0:
        return {"ok": False, "error": "interval / timeout 必须大于 0"}
    click_start = bool(body.get("click_start"))
    with state.CTRL.lock, state.ENTER_LOCK:
        if arena.is_arena_busy():
            return {"ok": False, "error": "请先停止竞技场任务。"}
        if state.ENTER_STATE["running"]:
            return {"ok": False, "error": "上一次「进入对战」还没结束，请稍候。"}
        battle_entry.clear_cancel()
        state.ENTER_STATE.update(
            {
                "running": True,
                "stage": "launch",
                "ok": None,
                "message": "正在进入对战……",
                "steps": [],
                "started_at": datetime.now().isoformat(timespec="seconds"),
                "finished_at": None,
            }
        )

    def _worker() -> None:
        try:
            result = battle_entry.enter_battle(
                deck_index=deck_index,
                click_start=click_start,
                interval=interval,
                main_menu_timeout=timeout,
                foreground=focus_hearthstone_if_present,
                logger=lambda text: state.log("SYS", text),
            )
            for step in result.get("steps") or []:
                at = f" @{step['at']}" if step.get("at") else ""
                state.log("SYS", f"进入对战·{step['stage']}：{step.get('detail') or ''}{at}")
            with state.ENTER_LOCK:
                state.ENTER_STATE.update(
                    {
                        "running": False,
                        "stage": result.get("stage", ""),
                        "ok": bool(result.get("ok")),
                        "message": result.get("message", ""),
                        "steps": result.get("steps") or [],
                        "finished_at": datetime.now().isoformat(timespec="seconds"),
                    }
                )
            state.log("SYS" if result.get("ok") else "WARN", f"进入对战{'完成' if result.get('ok') else '未完成'}：{result.get('message')}")
        except Exception as exc:
            hs_logging.log_exception("控制台未捕获异常", emit_fn=state.log)
            with state.ENTER_LOCK:
                state.ENTER_STATE.update(
                    {
                        "running": False,
                        "stage": "error",
                        "ok": False,
                        "message": str(exc),
                        "finished_at": datetime.now().isoformat(timespec="seconds"),
                    }
                )
            state.log("ERROR", f"进入对战失败：{exc}")

    threading.Thread(target=_worker, name="hs-enter-battle", daemon=True).start()
    return {
        "ok": True,
        "message": "正在引导进入传统对战（到达选择套牌页后停住，不会启动 AI 实测）。",
        "enter_battle": dict(state.ENTER_STATE),
    }


def restart_hearthstone_steps(should_abort=None) -> bool:
    from hpc_operator.guardian import hs_restart

    if should_abort is None:
        def should_abort():
            try:
                from hpc_operator.actuator import battle_entry

                return bool(battle_entry.is_cancelled())
            except Exception:
                return False

    cfg = state.load_config()
    info = hs_restart.resolve_paths((cfg.get("log_root") or "").strip())
    if not info["ok"]:
        state.log("ERROR", f"重启炉石已取消：{info['error']}")
        return False

    state.log("SYS", "开始重启炉石：停止 AI 实测 → 中止进程 → 清空日志目录 → 重新启动……")
    with state.CTRL.lock:
        running = state.CTRL.automation_thread is not None
    if running:
        api_stop({"mode": "now", "_resident_internal": True, "keep_schedule": True})
        deadline = time.monotonic() + AUTOMATION_STOP_TIMEOUT
        stopped = False
        while time.monotonic() < deadline:
            with state.CTRL.lock:
                if state.CTRL.automation_thread is None:
                    stopped = True
                    break
            time.sleep(0.3)
        if not stopped:
            state.log("ERROR", f"重启炉石已取消：AI 实测没有在 {AUTOMATION_STOP_TIMEOUT:.0f}s 内停下来。")
            return False
        state.log("SYS", "AI 实测已停止。")

    try:
        if state.CTRL.fsm is not None:
            state.CTRL.fsm.init()
            state.log("SYS", "已重置日志读取器。")
    except Exception as exc:
        state.log("WARN", f"重置日志读取器失败（继续执行）：{exc}")

    killed = hs_restart.kill_hearthstone()
    if not killed.get("ok"):
        state.log("ERROR", f"中止炉石未确认：{killed.get('error')}")
        if killed.get("running") is True:
            state.log("ERROR", "炉石进程还在，已取消后续操作。")
            return False
    else:
        state.log("SYS", killed.get("message") or "炉石进程已退出。")

    cleared = hs_restart.clear_logs(info["log_root"], logger=lambda t: state.log("SYS", t))
    if not cleared.get("ok"):
        state.log("WARN", "有日志条目删不掉：" + "；".join(cleared.get("errors") or []))
    kept = f"，保留 {', '.join(cleared['skipped'])}" if cleared["skipped"] else ""
    state.log("SYS", f"日志目录已清空：删除 {cleared['removed']} 项{kept}。")

    launched = hs_restart.launch_hearthstone(
        info["exe"],
        battlenet_exe=info.get("battlenet_exe"),
        launcher=launch_hearthstone_via_battlenet,
        battlenet_ready=battlenet_window_ready,
        window_ready=hearthstone_window_ready,
        foreground=focus_hearthstone_if_present,
        should_abort=should_abort,
        logger=lambda text: state.log("SYS", text),
    )
    if not launched.get("ok"):
        state.log("ERROR", f"炉石客户端未能拉起：{launched.get('error')}")
        return False
    if focus_hearthstone_if_present():
        state.log("SYS", "已把炉石窗口切回前台。")
    state.log("SYS", f"炉石已重新启动：{launched.get('message')}")
    return True


def _restart_wait_main_menu() -> bool:
    from hpc_operator.actuator import battle_entry

    state.restart_stage("wait_main_menu")
    state.log("SYS", "炉石进程已拉起，等待回到主界面（「传统对战」可点）……")
    try:
        result = battle_entry.wait_for_main_menu(
            timeout=RESTART_MAIN_MENU_TIMEOUT_SECONDS,
            logger=lambda text: state.log("SYS", text),
            foreground=focus_hearthstone_if_present,
        )
    except Exception as exc:
        state.log("ERROR", f"等待主界面出错：{exc}")
        state.restart_finish("main_menu_error", False, f"等待主界面出错：{exc}")
        return False
    if result.get("ok"):
        state.log("SYS", "已到达主界面（「传统对战」可点）。")
        state.restart_finish("main_menu", True, "已重启并到达主界面（「传统对战」可点）")
        return True
    if result.get("reason") == "aborted":
        state.log("WARN", "收到取消请求，已停止等待主界面。")
        state.restart_finish("cancelled", False, "已取消等待主界面")
        return False
    detail = result.get("message") or result.get("state") or "没认出「传统对战」"
    text = f"炉石已重启，但 {RESTART_MAIN_MENU_TIMEOUT_SECONDS:.0f}s 内没到主界面（{detail}）"
    state.log("WARN", text)
    state.restart_finish("main_menu_timeout", False, text)
    return False


def _restart_hearthstone_worker() -> bool:
    was_resident = resident.will_act()
    if was_resident:
        resident.pause_supervisor("手动重启炉石")
        resident.record_manual_stop("手动重启炉石")
    try:
        state.restart_stage("restarting")
        if not restart_hearthstone_steps():
            state.restart_finish("restart_failed", False, "重启炉石失败（见日志）")
            return False
        ok = _restart_wait_main_menu()
        if ok and was_resident:
            state.log("SYS", "手动重启炉石完成，已停在主界面待机（不会启动 AI 实测，如需实测请手动点击「开始 AI 实测」）。")
        return ok
    finally:
        with state.RESTART_LOCK:
            state.RESTART_STATE["running"] = False


def api_restart_hearthstone(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    if state.CTRL.advisor is not None:
        return {"ok": False, "error": state.CLOSE_ADVISOR_ERROR}
    body = body or {}
    if not body.get("confirm"):
        return {"ok": False, "error": '重启炉石会结束炉石进程并清空其日志目录，请显式确认：{"confirm": true}'}
    cfg = state.load_config()
    try:
        from hpc_operator.guardian import hs_restart

        info = hs_restart.resolve_paths((cfg.get("log_root") or "").strip())
    except Exception as exc:
        return {"ok": False, "error": f"重启炉石不可用：{exc}"}
    if not info.get("ok"):
        return {"ok": False, "error": info.get("error")}
    with state.CTRL.lock, state.RESTART_LOCK:
        if arena.is_arena_busy():
            return {"ok": False, "error": "请先停止竞技场任务。"}
        if state.RESTART_STATE["running"]:
            return {"ok": False, "error": "上一次重启炉石还没结束，请稍候。"}
        state.restart_begin("manual")
    from hpc_operator.actuator import battle_entry

    battle_entry.clear_cancel()

    def _worker() -> None:
        try:
            _restart_hearthstone_worker()
        except Exception as exc:
            hs_logging.log_exception("控制台未捕获异常", emit_fn=state.log)
            state.log("ERROR", f"重启炉石异常：{exc}")
            state.restart_finish("exception", False, f"重启炉石异常：{exc}")
        finally:
            with state.RESTART_LOCK:
                state.RESTART_STATE["running"] = False

    threading.Thread(target=_worker, name="hs-restart-api", daemon=True).start()
    return {
        "ok": True,
        "message": "已开始重启炉石（重启到达主界面后停住待机，不会启动 AI 实测）。",
    }


# ---------------------------------------------------------------- Background Monitors
def _stage_label(ls) -> str:
    if getattr(ls, "game_entity_id", 0) == 0:
        return "未对局"
    if getattr(ls, "is_end", False):
        return "对局结束"
    try:
        turns = ls.game_num_turns_in_play
    except Exception:
        turns = 0
    if turns == 0:
        return "换牌"
    if ls.is_my_turn:
        return "我方出牌"
    return "对手回合"


def stage_monitor_loop() -> None:
    global _current_stage
    try:
        from hpc_operator.perception.log_state import LogState, log_iter_func, update_state
    except Exception as exc:
        state.log("WARN", f"阶段监测初始化失败：{exc}")
        return
    cfg = state.load_config()
    log_root = (cfg.get("log_root") or "").strip()
    if not log_root:
        return
    ls = LogState()
    try:
        li = log_iter_func(log_root)
    except Exception as exc:
        state.log("WARN", f"阶段监测日志读取失败：{exc}")
        return
    last = None
    while True:
        try:
            c = next(li)
            if getattr(c, "log_type", "ERROR") == "ERROR":
                continue
            for line in c.message_list:
                try:
                    update_state(ls, line)
                except Exception:
                    pass
        except Exception:
            pass
        stage = _stage_label(ls)
        _current_stage = stage
        if stage != last:
            last = stage
            state.log("SYS", f"-----{stage}阶段-----")
        time.sleep(0.3)


def hearthstone_foreground_guard() -> None:
    interval = 30 * 60
    try:
        import pythoncom

        pythoncom.CoInitialize()
    except Exception:
        pass
    try:
        from hpc_operator.viewport import get_screen
    except Exception as exc:
        state.log("WARN", f"炉石前台守护不可用：{exc}")
        return
    while True:
        time.sleep(interval)
        try:
            with state.CTRL.lock:
                active = state.CTRL.automation_thread is not None
            if not active and not resident.will_act():
                continue
            hwnd = get_screen.get_HS_hwnd()
            if not hwnd or get_screen.is_allowed_hearthstone_foreground(hwnd):
                continue
            get_screen.move_window_foreground(hwnd)
            state.log("SYS", "检测到炉石不在前台，已自动切换到前台。")
        except Exception:
            pass
