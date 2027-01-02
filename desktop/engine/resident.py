"""Resident recovery & arming supervisor (unified; replaces legacy web_runtime/resident.py)."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from hpc_operator.perception import config as cfg_mod
from hpc_operator.perception import hs_logging

from . import state

RESIDENT: Any = None
_RESIDENT_LOCK = threading.Lock()
_RESIDENT_ALERT: dict[str, Any] = {"text": None, "at": None}
_RESIDENT_WARN: dict[str, Any] = {"text": None, "at": None}
_RESIDENT_ARM_LOCK = threading.Lock()
_RESIDENT_ARM_PENDING = False
_RESIDENT_ARM_RUNNING = False

_RESIDENT_INTENT_STATE: dict[str, Any] = {
    "kind": "first_run",
    "manual_stop": False,
    "scope": "",
    "reason": "",
    "at": "",
}
_RESIDENT_INTENT_LOCK = threading.Lock()
_RESIDENT_INTENT_PATH: Optional[Path] = None
_RESIDENT_START_CAUSE = "manual"
_RESIDENT_START_CAUSE_LOCK = threading.Lock()

_RESIDENT_IN_GAME_STATES = ("Choosing Card", "Battling", "Quitting Battle")
RESIDENT_RECONNECT_PROBE_SECONDS = 10.0
RESIDENT_RECONNECT_PROBE_INTERVAL = 0.5
RESIDENT_SELECT_RETRY_DELAY_SECONDS = 2.0

_RESIDENT_RECOVERY_COUNT = 0
_RESIDENT_RECOVERY_FAIL_COUNT = 0
_RESIDENT_RECOVERY_COUNT_LOCK = threading.Lock()
RESIDENT_RECOVERY_STATS_PATH = state.ROOT / "log" / "resident_recovery_stats.json"

_RESIDENT_IDLE_STATES = ("paused", "paused_exhausted", "error", "cancelled", "disabled")
_RESIDENT_USER_STOP_REASONS = frozenset(
    {"user_cancel", "user_stop", "user_immediate", "user_after_game", "rank_reached", "ctrlq", "cancelled"}
)

_RESIDENT_BOX_RECOVER_LOCK = threading.Lock()
_RESIDENT_BOX_RECOVER_RUNNING = False


def resident_settings() -> dict[str, Any]:
    try:
        return dict(cfg_mod.resident_settings() or {})
    except Exception:
        return {"enabled": False}


def resident_enabled() -> bool:
    return bool(resident_settings().get("enabled"))


def _running_as_console() -> bool:
    try:
        main = sys.modules.get("__main__")
        main_file = str(getattr(main, "__file__", "") or "")
        return Path(main_file).name == "rpc_server.py"
    except Exception:
        return False


def _intent_module():
    from hpc_operator.guardian.safety import resident_intent

    return resident_intent


def intent_state() -> dict[str, Any]:
    with _RESIDENT_INTENT_LOCK:
        return dict(_RESIDENT_INTENT_STATE)


def _intent_writable() -> bool:
    return _RESIDENT_INTENT_PATH is not None or _running_as_console()


def refresh_intent() -> dict[str, Any]:
    global _RESIDENT_INTENT_STATE
    try:
        raw = _intent_module().summary(_RESIDENT_INTENT_PATH)
    except Exception as exc:
        state.log("WARN", f"常驻：读取手动停止标记失败（按首次启动处理）：{exc}")
        raw = {}
    kind = str((raw or {}).get("kind") or "first_run")
    if kind not in ("manual", "error", "first_run"):
        kind = "first_run"
    scope = str((raw or {}).get("scope") or "")
    if scope not in ("console", "automation"):
        scope = ""
    st = {
        "kind": kind,
        "manual_stop": bool((raw or {}).get("manual_stop")),
        "scope": scope,
        "reason": str((raw or {}).get("reason") or ""),
        "at": str((raw or {}).get("at") or ""),
    }
    with _RESIDENT_INTENT_LOCK:
        _RESIDENT_INTENT_STATE = st
    return dict(st)


def record_manual_stop(reason: str, scope: str = "automation") -> None:
    global _RESIDENT_INTENT_STATE
    if not _intent_writable():
        return
    text = str(reason or "manual")
    scope_text = "console" if scope == "console" else "automation"
    payload: dict[str, Any] = {}
    try:
        payload = _intent_module().record_manual_stop(text, scope=scope_text, path=_RESIDENT_INTENT_PATH)
    except Exception as exc:
        state.log("WARN", f"常驻：写手动停止标记失败（继续执行）：{exc}")
    st = {
        "kind": "manual",
        "manual_stop": True,
        "scope": str(payload.get("scope") or scope_text),
        "reason": str(payload.get("reason") or text),
        "at": str(payload.get("at") or state.now_iso()),
    }
    with _RESIDENT_INTENT_LOCK:
        _RESIDENT_INTENT_STATE = st
    state.log("SYS", f"常驻：记录「手动停止」（{text}）；重启后保持暂停，等你手动开始。")


def clear_manual_stop(reason: str = "手动开始") -> bool:
    global _RESIDENT_INTENT_STATE
    if not intent_state().get("manual_stop"):
        return False
    if _intent_writable():
        try:
            _intent_module().record_running(f"manual_start:{reason}", path=_RESIDENT_INTENT_PATH)
        except Exception as exc:
            state.log("WARN", f"常驻：解除手动停止标记失败（继续执行）：{exc}")
    with _RESIDENT_INTENT_LOCK:
        _RESIDENT_INTENT_STATE = {
            "kind": "first_run",
            "manual_stop": False,
            "scope": "",
            "reason": "",
            "at": "",
        }
    state.log("SYS", f"常驻：已解除「手动停止」标记（{reason}），转入正常监督。")
    return True


def set_start_cause(cause: str) -> None:
    global _RESIDENT_START_CAUSE
    with _RESIDENT_START_CAUSE_LOCK:
        _RESIDENT_START_CAUSE = "autostart" if cause == "autostart" else "manual"


def start_cause() -> str:
    with _RESIDENT_START_CAUSE_LOCK:
        return str(_RESIDENT_START_CAUSE or "manual")


def arm_label() -> str:
    return "守护自启接管" if start_cause() == "autostart" else "守护开启"


def mark_running(reason: str = "console_boot") -> None:
    if not _intent_writable():
        return
    try:
        _intent_module().record_running(reason, path=_RESIDENT_INTENT_PATH)
    except Exception as exc:
        state.log("WARN", f"常驻：写运行标记失败（忽略）：{exc}")


def after_manual_start() -> None:
    set_start_cause("manual")
    if not clear_manual_stop("手动开始实测"):
        return
    if RESIDENT is not None:
        try:
            RESIDENT.resume()
        except Exception as exc:
            state.log("WARN", f"常驻：手动开始后恢复监督失败（忽略）：{exc}")
    state.log("SYS", "常驻：检测到手动开始，转入正常监督（不按错误恢复处理）。")


def manual_hold() -> bool:
    return bool(intent_state().get("manual_stop"))


def is_arm_running() -> bool:
    return bool(_RESIDENT_ARM_RUNNING)


def set_arm_pending(pending: bool) -> None:
    global _RESIDENT_ARM_PENDING
    with _RESIDENT_ARM_LOCK:
        _RESIDENT_ARM_PENDING = bool(pending)


def _monitor():
    from hpc_operator.guardian.safety.hearthstone_liveness import default_monitor

    return default_monitor()


def note_automation_started() -> None:
    if RESIDENT is None:
        return
    note = getattr(RESIDENT, "note_automation_started", None)
    if callable(note):
        try:
            note()
        except Exception as exc:
            state.log("WARN", f"常驻启动宽限登记失败（忽略）：{exc}")


def _automation_running() -> bool:
    try:
        with state.CTRL.lock:
            if state.CTRL.automation_thread is not None or bool(state.CTRL.starting):
                return True
    except Exception:
        pass
    return bool(_RESIDENT_ARM_RUNNING)


def _decision_engine_warming() -> bool:
    try:
        fsm = state.CTRL.fsm
        engine = getattr(fsm, "_decision_engine", None) if fsm is not None else None
        return bool(engine is not None and getattr(engine, "is_warming_up", False))
    except Exception:
        return False


def _log_age():
    if _RESIDENT_ARM_RUNNING or _decision_engine_warming():
        return None
    return _monitor().log_age()


def _process_running():
    if _RESIDENT_ARM_RUNNING:
        return True
    return _monitor().process_running()


def _in_game() -> bool:
    try:
        fsm = state.CTRL.fsm
        return bool(fsm is not None and getattr(fsm, "FSM_state", "") in _RESIDENT_IN_GAME_STATES)
    except Exception:
        return False


def _fsm():
    if state.CTRL.fsm is not None:
        return state.CTRL.fsm
    try:
        from hpc_operator.actuator import fsm_action

        return fsm_action
    except Exception:
        return None


def _log_in_game(fsm=None) -> bool:
    try:
        if fsm is None:
            fsm = _fsm()
        if fsm is None:
            return False
        fsm.update_log_state()
        st = getattr(fsm, "log_state", None)
        if st is None:
            return False
        return int(getattr(st, "game_entity_id", 0) or 0) != 0 and not bool(st.is_end)
    except Exception:
        return False


def _reset_log_reader(fsm) -> None:
    try:
        if fsm is not None:
            fsm.init()
            state.log("SYS", "已重置日志读取器（守护恢复）。")
    except Exception as exc:
        state.log("WARN", f"重置日志读取器失败（继续执行）：{exc}")


def alert(message: str, *extra: Any) -> None:
    text = " ".join(str(part) for part in (message,) + extra if part)
    _RESIDENT_ALERT["text"] = text
    _RESIDENT_ALERT["at"] = state.now_iso()
    try:
        state.log("ERROR", f"守护告警：{text}")
    except Exception:
        pass


def warn(message: str, *extra: Any) -> None:
    text = " ".join(str(part) for part in (message,) + extra if part)
    _RESIDENT_WARN["text"] = text
    _RESIDENT_WARN["at"] = state.now_iso()
    try:
        state.log("WARN", f"守护提前告警：{text}")
    except Exception:
        pass


def request_pause(reason: str) -> None:
    if RESIDENT is None:
        return
    try:
        RESIDENT.request_pause(str(reason or "user_cancel"))
    except Exception as exc:
        state.log("WARN", f"常驻暂停请求未生效（忽略）：{exc}")


def finish_recovery(ok: bool, message: str = "") -> None:
    if RESIDENT is None:
        return
    try:
        if message:
            RESIDENT.note_recovered(bool(ok), message)
        else:
            RESIDENT.note_recovered(bool(ok))
    except TypeError:
        try:
            RESIDENT.note_recovered(bool(ok))
        except Exception as exc:
            state.log("WARN", f"守护恢复收尾失败（忽略）：{exc}")
    except Exception as exc:
        state.log("WARN", f"守护恢复收尾失败（忽略）：{exc}")


# ---------------------------------------------------------------- Recovery History Stats
def read_recovery_history() -> dict[str, Any]:
    default = {"success_total": 0, "failure_total": 0, "events": []}
    try:
        if not RESIDENT_RECOVERY_STATS_PATH.is_file():
            return default
        data = json.loads(RESIDENT_RECOVERY_STATS_PATH.read_text(encoding="utf8"))
        if not isinstance(data, dict):
            return default
        return {
            "success_total": max(0, int(data.get("success_total") or 0)),
            "failure_total": max(0, int(data.get("failure_total") or 0)),
            "events": list(data.get("events") or [])[-50:],
        }
    except Exception:
        return default


def _persist_recovery_event(ok: bool, reason: str = "", detail: str = "") -> dict[str, Any]:
    data = read_recovery_history()
    if ok:
        data["success_total"] = int(data.get("success_total") or 0) + 1
    else:
        data["failure_total"] = int(data.get("failure_total") or 0) + 1
    events = list(data.get("events") or [])
    events.append(
        {
            "at": datetime.now().isoformat(timespec="seconds"),
            "ok": bool(ok),
            "reason": str(reason or ""),
            "detail": str(detail or "")[:200],
        }
    )
    data["events"] = events[-50:]
    try:
        RESIDENT_RECOVERY_STATS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = RESIDENT_RECOVERY_STATS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
        os.replace(tmp, RESIDENT_RECOVERY_STATS_PATH)
    except Exception:
        pass
    return data


def note_recovery_success(reason: str = "", detail: str = "") -> int:
    global _RESIDENT_RECOVERY_COUNT
    with _RESIDENT_RECOVERY_COUNT_LOCK:
        _RESIDENT_RECOVERY_COUNT += 1
        _persist_recovery_event(True, reason, detail)
        return _RESIDENT_RECOVERY_COUNT


def note_recovery_failure(reason: str = "", detail: str = "") -> int:
    global _RESIDENT_RECOVERY_FAIL_COUNT
    with _RESIDENT_RECOVERY_COUNT_LOCK:
        _RESIDENT_RECOVERY_FAIL_COUNT += 1
        _persist_recovery_event(False, reason, detail)
        return _RESIDENT_RECOVERY_FAIL_COUNT


# ---------------------------------------------------------------- Guards & Lifecycle
def user_stop_reason() -> Optional[str]:
    try:
        from hpc_operator.actuator import battle_entry

        if battle_entry.is_cancelled():
            return "cancelled"
    except Exception:
        pass
    if RESIDENT is not None:
        try:
            reason = str((RESIDENT.state() or {}).get("paused_reason") or "")
        except Exception:
            reason = ""
        if reason in _RESIDENT_USER_STOP_REASONS:
            return reason
    return None


def stop_reason() -> Optional[str]:
    try:
        from hpc_operator.actuator import battle_entry

        if battle_entry.is_cancelled():
            return "cancelled"
    except Exception:
        pass
    if RESIDENT is not None:
        try:
            st = str((RESIDENT.state() or {}).get("state") or "")
        except Exception:
            st = ""
        if st in _RESIDENT_IDLE_STATES:
            return st
    with state.CTRL.lock:
        stopped = state.CTRL.stopped_by
    if stopped:
        return "paused"
    return None


def pause_supervisor(reason: str) -> None:
    if RESIDENT is None:
        return
    try:
        RESIDENT.pause(str(reason or "守护已中止"))
        st = str((RESIDENT.state() or {}).get("state") or "")
        if st == "recovering":
            RESIDENT.note_recovered(True)
            RESIDENT.pause(str(reason or "守护已中止"))
    except Exception as exc:
        state.log("WARN", f"常驻暂停失败（忽略）：{exc}")


def _abort_recovery(reason: str, message: str = "") -> bool:
    text = message or f"守护恢复已中止：{reason}"
    if reason == "disabled":
        finish_recovery(False)
        disable()
    else:
        pause_supervisor("守护恢复已取消")
    state.log("WARN", text)
    state.restart_finish("cancelled" if reason in ("cancelled", "disabled") else "paused", False, text)
    return False


def will_act() -> bool:
    if RESIDENT is None:
        return False
    try:
        st = dict(RESIDENT.state() or {})
    except Exception:
        return False
    return bool(
        st.get("enabled")
        and not bool(st.get("dry_run"))
        and str(st.get("state") or "") in ("countdown", "starting", "running", "recovering")
    )


def _schedule_hold() -> Optional[str]:
    from . import arena

    try:
        with state.CTRL.lock:
            if arena.is_arena_busy():
                return "竞技场任务运行中"
            if state.CTRL.advisor is not None:
                return "只读推荐中"
            start_dt = (state.CTRL.schedule or {}).get("start")
    except Exception:
        return None
    if start_dt is None:
        return None
    try:
        if datetime.now() < start_dt:
            return f"等待定时 {start_dt:%H:%M} 开始"
    except Exception:
        return None
    return None


def supervisor():
    global RESIDENT
    if RESIDENT is not None:
        return RESIDENT
    with _RESIDENT_LOCK:
        if RESIDENT is not None:
            return RESIDENT
        try:
            from hpc_operator.guardian.safety.resident_supervisor import ResidentSupervisor
        except Exception as exc:
            state.log("WARN", f"常驻判定模块不可用：{exc}")
            return None
        try:
            RESIDENT = ResidentSupervisor(
                settings=resident_settings,
                log_age=_log_age,
                in_game=_in_game,
                process_running=_process_running,
                automation_running=_automation_running,
                stopped_by=lambda: state.CTRL.stopped_by,
                start_automation=_start_automation_cb,
                recover=_recover_dispatch,
                alert=alert,
                warn=warn,
                hold_reason=_schedule_hold,
            )
        except Exception as exc:
            state.log("WARN", f"常驻监督器初始化失败：{exc}")
            return None
        return RESIDENT


def bind_resident():
    sup = supervisor()
    if sup is None:
        state.log("WARN", "常驻模式不可用（判定模块未就绪）。")
        return None
    intent = refresh_intent()
    kind = str(intent.get("kind") or "first_run")
    hold = kind == "manual"
    set_start_cause("autostart" if kind == "error" else "manual")
    try:
        if resident_enabled() and state.CTRL.automation_thread is None and not hold:
            set_arm_pending(True)
        elif hold:
            set_arm_pending(False)
    except Exception:
        pass
    if hold:
        try:
            sup.pause("手动退出")
        except Exception as exc:
            state.log("WARN", f"常驻：按手动退出保持暂停失败（忽略）：{exc}")
        reason = str(intent.get("reason") or "手动停止")
        at = str(intent.get("at") or "")
        when = f"，{at}" if at else ""
        state.log("SYS", f"常驻：上次为手动停止（{reason}{when}），本次保持暂停；点「启动实测」或「开启守护」后继续监督。")
        return sup
    try:
        sup.start()
    except Exception as exc:
        state.log("WARN", f"常驻监督器启动失败：{exc}")
        return None
    if kind == "error" and bool(resident_enabled()) and state.CTRL.automation_thread is None:
        mark_running("console_boot_after_error")
        state.log("SYS", "守护：上次非正常退出，按异常自愈配置接管会话。")
    else:
        mark_running("console_boot")
    return sup


# ---------------------------------------------------------------- Box Recovery & Arm/Recover Workers
def ensure_box_ready(*, force_restart: bool = False) -> tuple[bool, str]:
    if sys.platform != "win32" or not cfg_mod.uses_box_ai():
        return True, ""
    try:
        from hpc_strategies.hsbox.box_api.health import box_health
        from hpc_strategies.hsbox.box_api.launcher import box_runtime_status, launch_box_for_mode
    except Exception as exc:
        return False, f"无法加载盒子启动模块：{exc}"

    dom_cfg = cfg_mod.box_dom_settings()
    dom_enabled = bool(dom_cfg.get("enabled"))
    port = int(dom_cfg.get("port") or 9222)
    exe_path = str(dom_cfg.get("exe_path") or "").strip()

    st = box_health(force=True)
    status = box_runtime_status(port=port, exe=exe_path)
    cdp_ok = (not dom_enabled) or bool(status.get("cdp_ready"))
    if not force_restart and st == "running" and cdp_ok:
        return True, ""

    mode = "dom" if dom_enabled else "ocr"
    state.log("SYS", f"守护：参考源状态异常（health={st}，mode={mode}），正在拉起/重启炉石盒子……")
    res = launch_box_for_mode(
        mode=mode,
        port=port,
        exe=exe_path,
        restart_if_running=bool(force_restart or st == "hung" or (dom_enabled and not status.get("cdp_ready"))),
        force_restart=bool(force_restart or st == "hung"),
    )
    if not (res or {}).get("ok"):
        return False, str((res or {}).get("error") or (res or {}).get("message") or "启动炉石盒子失败")

    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        if stop_reason():
            return False, "收到停止/急停请求"
        cur_state = box_health(force=True)
        cur_st = box_runtime_status(port=port, exe=exe_path)
        if cur_state == "running" and (not dom_enabled or bool(cur_st.get("cdp_ready"))):
            state.log("SYS", f"常驻：炉石盒子已恢复就绪（mode={mode}，port={port}）。")
            return True, ""
        time.sleep(0.5)
    return False, f"炉石盒子拉起后仍未就绪（mode={mode}，port={port}）"


def recover_box_async(box_reason: str) -> None:
    global _RESIDENT_BOX_RECOVER_RUNNING
    with _RESIDENT_BOX_RECOVER_LOCK:
        if _RESIDENT_BOX_RECOVER_RUNNING:
            return
        _RESIDENT_BOX_RECOVER_RUNNING = True

    def _worker():
        global _RESIDENT_BOX_RECOVER_RUNNING
        from . import automation

        try:
            state.log("WARN", f"守护：检测到炉石盒子掉线/无响应（{box_reason}），尝试重启盒子并恢复 AI 实测……")
            ok, err = ensure_box_ready(force_restart=True)
            if not ok:
                fail_count = note_recovery_failure("box_recover_failed", err)
                alert(f"守护盒子恢复失败（累计失败 {fail_count} 次）：{err}")
                with state.CTRL.lock:
                    state.CTRL.stopped_by = "box_unavailable"
                    state.CTRL.last_error = err or box_reason
                request_pause("box_unavailable")
                return
            if stop_reason() or not resident_enabled():
                state.log("WARN", "守护：盒子恢复期间收到停止或关闭守护请求，不再恢复 AI 实测。")
                return
            started = automation.api_start({"keep_score": True, "keep_schedule": True})
            if not (started or {}).get("ok"):
                msg = str((started or {}).get("error") or "未知原因")
                fail_count = note_recovery_failure("box_restart_start_failed", msg)
                alert(f"守护盒子重启后恢复 AI 实测失败（累计失败 {fail_count} 次）：{msg}")
                with state.CTRL.lock:
                    state.CTRL.stopped_by = "box_unavailable"
                    state.CTRL.last_error = msg
                request_pause("box_unavailable")
                return
            count = note_recovery_success("box_unavailable", "炉石盒子已重启并恢复 AI 实测")
            state.log("SYS", f"✅ 守护第 {count} 次恢复成功：炉石盒子已重启，AI 实测已恢复。")
        except Exception as exc:
            hs_logging.log_exception("常驻盒子恢复异常", emit_fn=state.log)
            alert(f"常驻盒子恢复异常：{exc}")
            request_pause("box_unavailable")
        finally:
            with _RESIDENT_BOX_RECOVER_LOCK:
                _RESIDENT_BOX_RECOVER_RUNNING = False

    threading.Thread(target=_worker, daemon=True, name="resident-box-recover").start()


def _start_after_ready(label: str) -> bool:
    from . import automation

    stop = stop_reason()
    if stop:
        state.log("WARN", f"{label}：收到停止/急停请求（{stop}），不启动 AI 实测。")
        return False
    if not resident_enabled():
        state.log("WARN", f"{label}：守护已被关闭，本次不启动 AI 实测。")
        return False
    box_ok, box_err = ensure_box_ready()
    if not box_ok:
        state.log("ERROR", f"{label}：炉石盒子未就绪：{box_err}")
        alert(f"{label}失败：炉石盒子未就绪（{box_err}）。")
        return False
    started = automation.api_start({"keep_score": True, "keep_schedule": True})
    if not (started or {}).get("ok"):
        message = (started or {}).get("error") or "未知原因"
        with state.CTRL.lock:
            already_running = state.CTRL.automation_thread is not None
        if already_running:
            state.log("SYS", f"{label}：AI 实测已在运行，转入常驻守护。")
            return True
        state.log("ERROR", f"{label}：重新开始 AI 实测失败：{message}")
        alert(f"{label}失败：AI 实测没能启动（{message}）。")
        return False
    state.log("SYS", f"✅ {label}完成：AI 实测已继续运行。")
    return True


def _select_mode_with_retry(mode: str) -> dict[str, Any]:
    from . import automation

    result: dict[str, Any] = {"ok": False, "error": "切换模式失败"}
    for attempt in range(2):
        if attempt:
            time.sleep(max(0.0, float(RESIDENT_SELECT_RETRY_DELAY_SECONDS)))
            state.log("WARN", f"常驻：切换模式「{mode}」未成功，重试一次（{result.get('error')}）。")
        try:
            result = dict(automation.mode_click_inner(mode) or {})
        except Exception as exc:
            result = {"ok": False, "error": f"切换模式异常：{exc}"}
        if result.get("ok"):
            return result
    return result


def _select_deck_with_retry(deck_index: int) -> dict[str, Any]:
    try:
        from hpc_operator.actuator import battle_entry
    except Exception as exc:
        return {"ok": False, "error": f"battle_entry 不可用：{exc}"}
    result: dict[str, Any] = {"ok": False, "error": "选卡组失败"}
    for attempt in range(2):
        if attempt:
            time.sleep(max(0.0, float(RESIDENT_SELECT_RETRY_DELAY_SECONDS)))
            state.log("WARN", f"常驻：选第 {deck_index} 个卡组未成功，重试一次（{result.get('error')}）。")
        try:
            result = dict(battle_entry.select_deck(int(deck_index), logger=lambda t: state.log("SYS", t)) or {})
        except Exception as exc:
            result = {"ok": False, "error": f"选卡组异常：{exc}"}
        if result.get("ok") or result.get("cancelled"):
            return result
    return result


def _launch_hearthstone() -> bool:
    from . import automation

    try:
        from hpc_operator.guardian import hs_restart

        cfg = state.load_config()
        info = hs_restart.resolve_paths((cfg.get("log_root") or "").strip())
        if not info.get("ok"):
            state.log("ERROR", f"常驻拉起炉石失败：{info.get('error')}")
            return False
        launched = hs_restart.launch_hearthstone(
            info["exe"],
            battlenet_exe=info.get("battlenet_exe"),
            launcher=automation.launch_hearthstone_via_battlenet,
            battlenet_ready=automation.battlenet_window_ready,
            window_ready=automation.hearthstone_window_ready,
            foreground=automation.focus_hearthstone_if_present,
            should_abort=lambda: stop_reason() is not None,
            logger=lambda text: state.log("SYS", text),
        )
        if not launched.get("ok"):
            state.log("ERROR", f"常驻拉起炉石失败：{launched.get('error')}")
            return False
        if automation.focus_hearthstone_if_present():
            state.log("SYS", "已把炉石窗口切回前台。")
        state.log("SYS", f"炉石已重新启动：{launched.get('message')}")
        return True
    except Exception as exc:
        state.log("ERROR", f"常驻拉起炉石异常：{exc}")
        return False


def _arm_worker(cfg: dict[str, Any]) -> bool:
    global _RESIDENT_ARM_RUNNING
    from . import automation

    with hs_logging.log_context(comp="RESIDENT"):
        ok = False
        label = arm_label()
        try:
            from hpc_operator.actuator import battle_entry

            battle_entry.clear_cancel()
            if not automation.hearthstone_window_ready():
                state.log("SYS", f"{label}：炉石没在运行，先把它拉起来……")
                if not _launch_hearthstone():
                    alert(f"{label}失败：炉石未能启动；本次不启动 AI 实测。")
                    return False
            fsm = _fsm()
            _reset_log_reader(fsm)
            if _log_in_game(fsm):
                if stop_reason():
                    state.log("WARN", f"{label}已中止：收到停止/急停请求，不会启动 AI 实测。")
                    return False
                state.log("SYS", f"{label}：日志显示已在局内，直接续跑 AI 实测。")
                ok = _start_after_ready(label)
                return ok

            if stop_reason():
                state.log("WARN", f"{label}已中止：收到停止/急停请求，不会进入对战。")
                return False
            state.log("SYS", f"{label}：正在进入对战（主界面 → 选择套牌）……")
            result = battle_entry.enter_battle(
                deck_index=None,
                click_start=False,
                foreground=automation.focus_hearthstone_if_present,
                logger=lambda text: state.log("SYS", text),
                should_abort=lambda: stop_reason() is not None,
            )
            if _log_in_game(fsm):
                if stop_reason():
                    return False
                state.log("SYS", f"{label}：进入对战时日志显示已在局内，跳过模式/卡组。")
                ok = _start_after_ready(label)
                return ok
            if not result.get("ok"):
                message = result.get("message") or "进入对战未完成"
                if result.get("stage") == "aborted" or stop_reason():
                    state.log("WARN", f"{label}已取消：{message}；不会启动 AI 实测。")
                    return False
                alert(f"{label}失败：{message}；本次不启动 AI 实测。")
                return False

            if stop_reason():
                return False
            mode = str(cfg.get("mode") or "standard")
            state.log("SYS", f"{label}：选择对战模式 {mode}……")
            picked = _select_mode_with_retry(mode)
            if not picked.get("ok"):
                if not stop_reason():
                    alert(f"{label}失败：切换模式「{mode}」未成功（{picked.get('error')}）；本次不启动 AI 实测。")
                return False

            deck_index = cfg.get("deck_index")
            if deck_index:
                if stop_reason():
                    return False
                state.log("SYS", f"{label}：选择第 {int(deck_index)} 个卡组……")
                picked_deck = _select_deck_with_retry(int(deck_index))
                if not picked_deck.get("ok"):
                    if not stop_reason():
                        alert(f"{label}失败：选第 {int(deck_index)} 个卡组未成功（{picked_deck.get('error')}）。")
                    return False

            ok = _start_after_ready(label)
            return ok
        except Exception as exc:
            hs_logging.log_exception("控制台未捕获异常", emit_fn=state.log)
            alert(f"{label}异常：{exc}；本次不启动 AI 实测。")
            return False
        finally:
            if not ok:
                request_pause(f"{label}失败")
            with _RESIDENT_ARM_LOCK:
                _RESIDENT_ARM_RUNNING = False


def _arm_dispatch() -> bool:
    global _RESIDENT_ARM_RUNNING
    from . import arena

    with state.CTRL.lock, _RESIDENT_ARM_LOCK:
        if arena.is_arena_busy():
            return False
        if _RESIDENT_ARM_RUNNING:
            return True
        _RESIDENT_ARM_RUNNING = True
    cfg = resident_settings()
    try:
        threading.Thread(target=_arm_worker, args=(dict(cfg),), name="hs-resident-arm", daemon=True).start()
    except Exception as exc:
        with _RESIDENT_ARM_LOCK:
            _RESIDENT_ARM_RUNNING = False
        alert(f"守护开启失败：无法启动装配线程（{exc}）")
        return False
    return True


def _start_automation_cb() -> bool:
    global _RESIDENT_ARM_PENDING
    from . import arena, automation

    if arena.is_arena_busy() or state.CTRL.advisor is not None:
        return False
    if manual_hold():
        state.log("SYS", "常驻：上次手动退出后尚未手动开始，先不接管。")
        return True
    with state.CTRL.lock:
        starting = bool(state.CTRL.starting)
    if starting:
        state.log("SYS", "常驻：检测到启动中，先不接管。")
        return True
    with _RESIDENT_ARM_LOCK:
        if _RESIDENT_ARM_RUNNING:
            return True
        arm_pending = _RESIDENT_ARM_PENDING
        _RESIDENT_ARM_PENDING = False
    if arm_pending:
        return _arm_dispatch()
    # The probe consumes shared FSM events. Keep it atomic with Arena reservation.
    with state.CTRL.lock:
        if arena.is_arena_busy() or state.CTRL.starting or state.CTRL.advisor is not None:
            return False
        in_game = _log_in_game()
    if in_game:
        stop = stop_reason()
        if stop:
            state.log("WARN", f"守护：收到停止/急停请求（{stop}），不在局内续跑 AI 实测。")
            return False
        try:
            return bool((automation.api_start({"keep_score": True, "keep_schedule": True}) or {}).get("ok"))
        except Exception as exc:
            alert(f"重开 AI 实测失败：{exc}")
            return False
    state.log("SYS", "守护：AI 实测未运行且日志不在局内，走「进对战→模式→卡组」装配，不做盲启动。")
    return _arm_dispatch()


def _select_failed(message: str) -> bool:
    fail_count = note_recovery_failure("select_failed", message)
    alert(f"{message}（本次运行累计失败 {fail_count} 次）")
    finish_recovery(False)
    state.restart_finish("select_failed", False, message)
    return False


def _recover_worker(cfg: dict[str, Any], reason: str) -> bool:
    from . import automation

    with hs_logging.log_context(comp="RESIDENT"):
        reason = str(reason or "resident")
        state.log("SYS", f"守护：检测到异常（{reason}），开始执行故障恢复……")
        try:
            from hpc_operator.actuator import battle_entry

            battle_entry.clear_cancel()
            stop = stop_reason()
            if stop:
                return _abort_recovery(stop, "常驻恢复开始前已是停止状态。")

            state.restart_stage("restarting")
            if not automation.restart_hearthstone_steps(should_abort=lambda: stop_reason() is not None):
                fail_count = note_recovery_failure("restart_failed", "重启炉石没成功")
                alert(f"常驻恢复失败（累计失败 {fail_count} 次）：重启炉石没成功；已停在安全状态。")
                finish_recovery(False)
                state.restart_finish("restart_failed", False, "常驻恢复：重启炉石失败（见日志）")
                return False

            stop = stop_reason()
            if stop:
                return _abort_recovery(stop, "重启炉石期间收到停止/取消请求。")

            state.restart_stage("waiting_session")
            fsm = _fsm()
            _reset_log_reader(fsm)

            in_game = False
            cancelled_early = False
            deadline = time.monotonic() + max(0.0, float(RESIDENT_RECONNECT_PROBE_SECONDS))
            while True:
                if _log_in_game(fsm):
                    in_game = True
                    break
                if battle_entry.is_cancelled():
                    cancelled_early = True
                    break
                if time.monotonic() >= deadline:
                    break
                time.sleep(max(0.0, float(RESIDENT_RECONNECT_PROBE_INTERVAL)))

            if cancelled_early:
                return _abort_recovery("cancelled", "常驻恢复已取消：收到手动急停请求。")
            stop = stop_reason()
            if stop:
                return _abort_recovery(stop, "常驻恢复在探测阶段被停止。")

            if not in_game:
                state.restart_stage("entering")
                state.log("SYS", "常驻恢复：日志还没显示在局内，尝试进入对战……")
                result = battle_entry.enter_battle(
                    deck_index=None,
                    click_start=False,
                    foreground=automation.focus_hearthstone_if_present,
                    logger=lambda text: state.log("SYS", text),
                    should_abort=lambda: battle_entry.is_cancelled() or _log_in_game(fsm),
                )
                in_game = _log_in_game(fsm)
                if not result.get("ok") and not in_game:
                    if result.get("stage") == "aborted" or stop_reason():
                        return _abort_recovery("cancelled", "常驻恢复已取消：收到手动急停请求。")
                    message = result.get("message") or "进入对战未完成"
                    fail_count = note_recovery_failure("enter_battle_failed", message)
                    alert(f"守护恢复失败（累计失败 {fail_count} 次）：{message}；不会启动 AI 实测。")
                    finish_recovery(False)
                    state.restart_finish("recover_failed", False, f"守护恢复：进入对战失败（{message}）")
                    return False

            stop = stop_reason()
            if stop:
                return _abort_recovery(stop, "守护恢复在进入对战后被停止。")

            if in_game:
                state.log("SYS", "守护恢复：日志显示已在局内（重连成功），直接续跑 AI 实测。")
            else:
                mode = str(cfg.get("mode") or "standard")
                state.restart_stage("selecting_mode")
                if stop_reason():
                    return _abort_recovery(stop_reason() or "cancelled", "常驻恢复在切模式前被停止。")
                state.log("SYS", f"常驻恢复：选择对战模式 {mode}……")
                picked = _select_mode_with_retry(mode)
                if not picked.get("ok"):
                    if stop_reason():
                        return _abort_recovery("cancelled", "常驻恢复已取消：收到停止/急停请求。")
                    return _select_failed(f"常驻恢复失败：切换模式「{mode}」未成功（{picked.get('error')}）。")
                deck_index = cfg.get("deck_index")
                if deck_index:
                    state.restart_stage("selecting_deck")
                    if stop_reason():
                        return _abort_recovery(stop_reason() or "cancelled", "常驻恢复在选卡组前被停止。")
                    state.log("SYS", f"常驻恢复：选择第 {int(deck_index)} 个卡组……")
                    picked_deck = _select_deck_with_retry(int(deck_index))
                    if not picked_deck.get("ok"):
                        if stop_reason():
                            return _abort_recovery("cancelled", "常驻恢复已取消：收到停止/急停请求。")
                        return _select_failed(
                            f"常驻恢复失败：选第 {int(deck_index)} 个卡组未成功（{picked_deck.get('error')}）。"
                        )

            state.restart_stage("starting")
            stop = stop_reason()
            if stop:
                return _abort_recovery(stop, "守护恢复在启动 AI 实测前被停止。")
            if not resident_enabled():
                state.log("WARN", "守护已被关闭：本次恢复不启动 AI 实测。")
                finish_recovery(False)
                disable()
                state.restart_finish("cancelled", False, "守护已关闭")
                return False
            box_ok, box_err = ensure_box_ready()
            if not box_ok:
                fail_count = note_recovery_failure("box_not_ready", box_err)
                alert(f"守护恢复失败（累计失败 {fail_count} 次）：炉石盒子未就绪：{box_err}")
                finish_recovery(False)
                state.restart_finish("recover_failed", False, f"守护恢复：炉石盒子未就绪（{box_err}）")
                return False
            started = automation.api_start({"keep_score": True, "keep_schedule": True})
            if not (started or {}).get("ok"):
                message = (started or {}).get("error") or "未知原因"
                fail_count = note_recovery_failure("start_failed", message)
                alert(f"守护恢复失败（累计失败 {fail_count} 次）：重新开始 AI 实测失败：{message}")
                finish_recovery(False)
                state.restart_finish("recover_failed", False, f"守护恢复：重新开始 AI 实测失败：{message}")
                return False

            count = note_recovery_success(reason, "AI 实测已重新开始")
            note = (
                f"守护第 {count} 次恢复成功（本次运行累计：成功 {count} / "
                f"失败 {_RESIDENT_RECOVERY_FAIL_COUNT}）：AI 实测已恢复运行。"
            )
            state.log("SYS", f"✅ {note}")
            state.restart_finish("recovered", True, "守护恢复：已重启并恢复 AI 实测")
            finish_recovery(True, note)
            return True
        except Exception as exc:
            hs_logging.log_exception("控制台未捕获异常", emit_fn=state.log)
            fail_count = note_recovery_failure("exception", str(exc))
            alert(f"常驻恢复异常（累计失败 {fail_count} 次）：{exc}")
            finish_recovery(False)
            state.restart_finish("exception", False, f"常驻恢复异常：{exc}")
            return False
        finally:
            with state.RESTART_LOCK:
                state.RESTART_STATE["running"] = False


def _recover_dispatch(cfg=None, reason=None) -> bool:
    if isinstance(cfg, str) and reason is None:
        cfg, reason = None, cfg
    if not isinstance(cfg, dict):
        cfg = resident_settings()
    reason = str(reason or "resident")
    from . import arena

    with state.CTRL.lock, state.RESTART_LOCK:
        if arena.is_arena_busy():
            return False
        if state.RESTART_STATE.get("running"):
            state.log("WARN", "守护准备执行故障恢复，但上一次「重启炉石」尚未结束，本次跳过。")
            return False
        state.restart_begin("resident")
    threading.Thread(
        target=_recover_worker,
        args=(dict(cfg), reason),
        name="hs-resident-recover",
        daemon=True,
    ).start()
    return True


def resident_state() -> dict[str, Any]:
    sup = RESIDENT if RESIDENT is not None else supervisor()
    if sup is not None:
        try:
            st = dict(sup.state() or {})
        except Exception as exc:
            st = {"enabled": False, "state": "error", "message": f"常驻状态读取失败：{exc}"}
    else:
        settings = resident_settings()
        st = {
            "enabled": bool(settings.get("enabled")),
            "state": "disabled",
            "mode": settings.get("mode", "standard"),
            "deck_index": settings.get("deck_index"),
            "message": "常驻判定模块未就绪",
        }
    snap = state.restart_snapshot()
    st["recover_stage"] = snap.get("stage")
    st["recover_running"] = bool(snap.get("running"))
    st["recover_source"] = snap.get("source")
    st["recover_ok"] = snap.get("ok")
    st["recover_message"] = snap.get("message")
    st["alert"] = _RESIDENT_ALERT.get("text")
    st["alert_at"] = _RESIDENT_ALERT.get("at")
    warned = st.get("warned")
    if warned is None or bool(warned):
        st["warning"] = _RESIDENT_WARN.get("text")
        st["warning_at"] = _RESIDENT_WARN.get("at")
    else:
        st["warning"] = None
        st["warning_at"] = None
    st["arm_pending"] = bool(_RESIDENT_ARM_PENDING)
    st["arm_running"] = bool(_RESIDENT_ARM_RUNNING)
    manual = intent_state()
    st["manual_stop"] = bool(manual.get("manual_stop"))
    st["manual_stop_scope"] = manual.get("scope") or None
    st["manual_stop_reason"] = manual.get("reason") or None
    st["manual_stop_at"] = manual.get("at") or None
    st["start_cause"] = start_cause()
    st["recoveries_total"] = int(_RESIDENT_RECOVERY_COUNT)
    st["recoveries_failed"] = int(_RESIDENT_RECOVERY_FAIL_COUNT)
    history = read_recovery_history()
    st["recoveries_history_total"] = int(history.get("success_total") or 0)
    st["recoveries_history_failed"] = int(history.get("failure_total") or 0)
    st["waiting_reason"] = st.get("waiting_reason")
    with state.CTRL.lock:
        sched = dict(state.CTRL.schedule or {})
    st["schedule_start"] = sched["start"].isoformat(timespec="minutes") if sched.get("start") else None
    st["schedule_end"] = sched["end"].isoformat(timespec="minutes") if sched.get("end") else None
    return st


def busy_reason() -> Optional[str]:
    if state.CTRL.advisor is not None:
        return state.CLOSE_ADVISOR_ERROR
    if _RESIDENT_ARM_RUNNING:
        return "守护正在开启装配（进对战/选模式/选卡组）；请等它结束再手动操作。"
    if RESIDENT is None:
        return None
    try:
        st = str((RESIDENT.state() or {}).get("state") or "")
    except Exception:
        return None
    if st == "countdown":
        return "守护正在倒计时；请等它开始后再手动操作。"
    if st == "starting":
        return "守护正在启动 AI 实测；请稍候再手动操作。"
    if st == "recovering":
        return "守护正在执行恢复；请等结束后再手动操作。"
    return None


def resume() -> None:
    sup = supervisor()
    if sup is None:
        return
    try:
        sup.resume()
    except Exception as exc:
        state.log("WARN", f"常驻恢复启动失败：{exc}")


def resume_after_restart() -> bool:
    if not resident_enabled():
        state.log("SYS", "手动重启完成；守护未开启，保持停止状态。")
        return False
    stop = user_stop_reason()
    if stop:
        state.log("WARN", f"手动重启被用户取消/停止（{stop}），常驻保持暂停。")
        return False
    try:
        from hpc_operator.actuator import battle_entry

        battle_entry.clear_cancel()
    except Exception:
        pass
    with state.CTRL.lock:
        state.CTRL.stopped_by = None
    set_arm_pending(True)
    resume()
    state.log("SYS", "手动重启完成，守护已恢复。")
    return True


def disable() -> None:
    sup = supervisor()
    if sup is None:
        return
    try:
        sup.disable()
    except Exception as exc:
        state.log("WARN", f"常驻关闭失败：{exc}")


def window_state() -> tuple[str, Any]:
    if RESIDENT is None:
        return "", None
    try:
        st = dict(RESIDENT.state() or {})
    except Exception:
        return "", None
    return str(st.get("state") or ""), st.get("paused_reason")


def api_resident(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    cfg = state.load_config()
    section = cfg.get("resident")
    section = dict(section) if isinstance(section, dict) else {}
    current = cfg_mod.normalize_resident_settings(section)
    if not body:
        return {"ok": True, "resident": resident_state(), "settings": current, "message": "守护状态与当前配置"}

    updated = dict(current)
    if body.get("enabled") is not None:
        updated["enabled"] = state.as_bool(body.get("enabled"))
    if body.get("mode") not in (None, ""):
        updated["mode"] = str(body.get("mode"))
    if "deck_index" in body:
        raw = body.get("deck_index")
        if raw in (None, ""):
            updated["deck_index"] = None
        else:
            try:
                updated["deck_index"] = int(raw)
            except (TypeError, ValueError):
                return {"ok": False, "error": "deck_index 必须是 1-9 的整数（或留空）"}
    for key in (
        "stale_in_game_seconds",
        "stale_other_seconds",
        "warn_seconds",
        "window_seconds",
        "check_seconds",
        "settle_seconds",
        "start_delay_seconds",
    ):
        if body.get(key) in (None, ""):
            continue
        try:
            updated[key] = float(body[key])
        except (TypeError, ValueError):
            return {"ok": False, "error": f"{key} 必须是数字（秒）"}
    if body.get("max_restarts") not in (None, ""):
        try:
            updated["max_restarts"] = int(body["max_restarts"])
        except (TypeError, ValueError):
            return {"ok": False, "error": "max_restarts 必须是整数"}
    if body.get("dry_run") is not None:
        updated["dry_run"] = state.as_bool(body.get("dry_run"))
    updated = cfg_mod.normalize_resident_settings(updated)

    start_intent = bool(state.as_bool(body.get("start"))) or (
        str(body.get("action") or "").strip().lower() in ("start", "arm")
    )
    if start_intent:
        updated["enabled"] = True
        updated = cfg_mod.normalize_resident_settings(updated)

    turning_on = bool(updated["enabled"]) and not bool(current["enabled"])
    explicit_on = bool(updated["enabled"]) and ("enabled" in body and body.get("enabled") is not None)
    with state.CTRL.lock:
        automation_running = bool(state.CTRL.automation_thread is not None or state.CTRL.starting)
    if turning_on and not start_intent and automation_running:
        return {"ok": False, "error": "先停止 AI 实测再开启守护。"}

    if (turning_on or start_intent) and not automation_running:
        set_arm_pending(True)
    elif start_intent or turning_on:
        set_arm_pending(False)

    with cfg_mod._UI_CONFIG_LOCK:
        fresh_cfg = state.load_config()
        fresh_cfg["resident"] = dict(updated)
        state.save_config(fresh_cfg)

    if updated["enabled"]:
        if turning_on or explicit_on or start_intent:
            with state.CTRL.lock:
                state.CTRL.stopped_by = None
            set_start_cause("manual")
            clear_manual_stop("显式开启常驻")
            resume()
            delay = float(updated.get("start_delay_seconds") or 0.0)
            if start_intent:
                message = (
                    "守护已开启：当前对局由守护监督，本局结束后将衔接重开；点「暂停守护」可随时停手。"
                    if automation_running
                    else f"守护已开启：{delay:.0f}s 后按「{updated['mode']} · 卡组 {updated['deck_index'] or '未指定'}」进入对战并开始 AI 实测。"
                )
            elif turning_on:
                message = f"守护已开启（{updated['mode']}，{delay:.0f}s 后装配）；停止 AI 实测即暂停。"
            else:
                message = "守护已恢复（倒计时后继续监督）。"
        else:
            cur_st = str((resident_state() or {}).get("state") or "")
            message = "设置已保存（常驻仍暂停）。" if cur_st in ("paused", "paused_exhausted", "error") else "守护设置已保存。"
    else:
        set_arm_pending(False)
        disable()
        try:
            with state.RESTART_LOCK:
                recovering = bool(state.RESTART_STATE.get("running"))
            if recovering or _RESIDENT_ARM_RUNNING:
                from hpc_operator.actuator import battle_entry

                battle_entry.request_cancel()
        except Exception:
            pass
        message = "守护已关闭。"
    state.log("SYS", message)
    return {"ok": True, "message": message, "resident": resident_state(), "settings": updated}
