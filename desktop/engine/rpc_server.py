"""Portless UTF-8 NDJSON JSON-RPC stdio server for the Electron desktop host.

Design invariants:
1. ZERO localhost ports bound: Electron communicates strictly over stdin/stdout NDJSON.
2. Bulletproof stdout isolation: on startup in stdio mode, fd 1 is duplicated to a private
   protocol stream (`_proto_out`) and fd 1 is redirected to fd 2 (stderr), so stray `print()`
   calls from PyTorch / FasterStone / FSM can NEVER corrupt the JSON-RPC frame stream.
3. Concurrent request dispatch: requests run on a `ThreadPoolExecutor` so slow calls
   (e.g. `/api/regions`, `/api/training/deck/validate`, `/api/box/launch`) never block
   `/api/status`, `/api/logs`, or `/api/cancel`.
"""

from __future__ import annotations

import ctypes
import json
import os
import signal
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

# CRITICAL (Windows high-DPI / 125%-200% scaling): enable Per-Monitor DPI Awareness v2
# BEFORE any win32gui / cv2 / pynput / keyboard / mss imports initialize DPI virtualization,
# otherwise GetClientRect/ClientToScreen return shrunk logical coords while capture/click use physical pixels!
if sys.platform == "win32":
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

# Ensure repo packages & desktop directory are importable even in standalone runtime-workspace
_THIS_FILE = Path(__file__).resolve()
_DESKTOP_DIR = _THIS_FILE.parents[1]
_REPO_ROOT = _THIS_FILE.parents[2]
for _cand in (
    _DESKTOP_DIR,
    _REPO_ROOT / "packages" / "hpc-protocol" / "src",
    _REPO_ROOT / "packages" / "hpc-operator" / "src",
    _REPO_ROOT / "packages" / "hpc-strategies" / "src",
    _REPO_ROOT / "packages" / "hpc-sim-pilot" / "src",
):
    _s = str(_cand)
    if _cand.is_dir() and _s not in sys.path:
        sys.path.insert(0, _s)

if os.name == "nt" and os.getenv("HPC_RUNTIME"):
    try:
        from cuda_runtime import activate

        _cuda_root = Path(os.environ.get("HPC_HOME") or os.environ.get("HPC_PROJECT_ROOT") or _REPO_ROOT)
        activate(_cuda_root)
    except Exception as _cuda_exc:
        sys.stderr.write(f"[WARN] CUDA overlay activation failed, falling back to CPU: {_cuda_exc}\n")

from hpc_operator.perception import hs_logging, version
from hpc_operator.runtime.local_ipc import LocalEngineIpcServer

from engine import agent, arena, automation, plugins, resident, samples, schedule, settings, state, system, tracker, training

_LOCAL_IPC_SERVER: Optional[LocalEngineIpcServer] = None


def _q_first(query: dict[str, Any], key: str, default: str = "") -> str:
    val = query.get(key)
    if val is None:
        return default
    if isinstance(val, list):
        return str(val[0]) if val else default
    return str(val)


def _log_cursor(query: dict[str, Any]) -> tuple[int, str]:
    try:
        seq = int(_q_first(query, "seq", "0") or 0)
    except (TypeError, ValueError):
        seq = 0
    return seq, _q_first(query, "stream_id", "")


def dispatch_request(
    method: str,
    raw_path: str,
    query: Optional[dict[str, Any]] = None,
    body: Optional[dict[str, Any]] = None,
) -> tuple[dict[str, Any], int]:
    """Pure in-process router mapping `(method, path, query, body)` -> `(json_payload, status_code)`."""
    verb = str(method or "GET").strip().upper()
    parsed = urlparse(str(raw_path or ""))
    path = parsed.path
    q: dict[str, Any] = {}
    if parsed.query:
        q.update(parse_qs(parsed.query))
    if isinstance(query, dict):
        q.update(query)
    payload = body if isinstance(body, dict) else {}

    try:
        if verb == "GET":
            if path == "/api/status":
                return system.status_snapshot(), 200
            if path == "/api/version":
                return version.version_info(), 200
            if path == "/api/logs":
                seq, stream_id = _log_cursor(q)
                if _q_first(q, "batch") == "1":
                    return state.get_logs_page(seq, stream_id), 200
                lines, max_seq = state.take_logs_after(seq)
                return {"seq": max_seq, "lines": lines}, 200
            if path == "/api/check_log":
                return settings.check_log_dir(_q_first(q, "path")), 200
            if path == "/api/card_search":
                return settings.api_card_search(_q_first(q, "q"), _q_first(q, "limit", "8")), 200
            if path == "/api/selfcheck":
                return system.api_selfcheck(force=False), 200
            if path == "/api/regions":
                return settings.api_regions(), 200
            if path == "/api/enter_battle":
                return automation.api_enter_battle_status(), 200
            if path == "/api/restart_hearthstone":
                return {"ok": True, "restart": state.restart_snapshot()}, 200
            if path == "/api/hearthpilot":
                return settings.api_hearthpilot_status(), 200
            if path == "/api/hearthpilot/engines":
                return settings.api_custom_pilots_list(), 200
            if path == "/api/env/status":
                return system.api_env_status(), 200
            if path == "/api/macos/permissions":
                return system.api_macos_permissions(), 200
            if path == "/api/plugins":
                return plugins.api_plugins_overview(), 200
            if path == "/api/agent/status":
                return agent.api_agent_status(), 200
            if path == "/api/agent/llm_config":
                return agent.api_agent_get_llm_config(), 200
            if path == "/api/arena/status":
                return arena.api_arena_status(warm_ocr=_q_first(q, "warm_ocr") == "1"), 200
            if path == "/api/training/overview":
                return training.api_training_overview(), 200
            if path == "/api/training/cuda/status":
                return training.api_training_cuda_status(), 200
            if path == "/api/training/status":
                return training.api_training_status(include_logs=_q_first(q, "logs", "1") != "0"), 200
            if path == "/api/training/logs":
                seq, stream_id = _log_cursor(q)
                return training.api_training_logs(seq, stream_id), 200
            if path == "/api/training/jobs":
                return training.api_training_jobs(), 200
            if path == "/api/training/job-logs":
                try:
                    lim = int(_q_first(q, "limit", "300") or 300)
                except ValueError:
                    lim = 300
                return training.api_training_job_logs(_q_first(q, "run_id"), limit=lim)
            if path == "/api/training/learning-curve":
                return training.api_training_learning_curve(_q_first(q, "id"))
            if path == "/api/evaluation/status":
                return training.api_evaluation_status(), 200
            if path == "/api/evaluation/jobs":
                return training.api_evaluation_jobs(), 200
            if path == "/api/evaluation/report":
                return training.api_evaluation_report(_q_first(q, "id"))
            if path == "/api/models":
                return training.api_models_list(), 200
            if path == "/api/models/official/status":
                return training.api_models_official_status(), 200
            if path == "/api/decks/preflight":
                return training.api_deck_preflight(
                    {
                        "mode": _q_first(q, "mode"),
                        "deck_code": _q_first(q, "deck_code"),
                        "deck_name": _q_first(q, "deck_name"),
                        "strategy": _q_first(q, "strategy"),
                    }
                ), 200
            if path == "/api/samples":
                return samples.api_samples_list(q)
            if path == "/api/samples/stats":
                return samples.api_samples_stats()
            if path == "/api/samples/detail":
                try:
                    max_st = int(_q_first(q, "max_steps", "400") or 400)
                except ValueError:
                    max_st = 400
                return samples.api_sample_detail(_q_first(q, "id"), max_steps=max_st)
            if path == "/api/samples/handoff":
                return samples.api_sample_training_handoff(_q_first(q, "id"))
            if path == "/api/tracker/state":
                return tracker.api_tracker_state(), 200
            if path == "/api/tracker/dashboard":
                return tracker.api_tracker_dashboard(q), 200
            if path == "/api/tracker/arena-high-wins":
                return tracker.api_tracker_arena_high_wins(q), 200
            if path == "/api/tracker/standard-meta-decks":
                return tracker.api_tracker_standard_meta_decks(q), 200
            if path == "/api/control/status":
                return automation.api_control_status(), 200
            if path == "/api/release/latest":
                return system.api_check_release_update()
            return {"ok": False, "error": f"未知接口: GET {path}"}, 404

        if verb == "DELETE":
            if path in ("/api/training/jobs", "/api/evaluation/jobs"):
                kind = "training" if path == "/api/training/jobs" else "evaluation"
                return training.api_update_job_list_record(kind, _q_first(q, "id"))
            if path == "/api/models":
                return training.api_models_delete(_q_first(q, "id") or str(payload.get("id") or ""))
            if path == "/api/hearthpilot/engines":
                return settings.api_custom_pilots_delete(_q_first(q, "id") or str(payload.get("id") or ""))
            if path == "/api/samples":
                return samples.api_samples_delete(payload, q)
            if path == "/api/tracker/history":
                return tracker.api_tracker_clear_history(), 200
            return {"ok": False, "error": f"未知接口: DELETE {path}"}, 404

        if verb == "POST":
            if path in ("/api/training/jobs/rename", "/api/evaluation/jobs/rename"):
                kind = "training" if path == "/api/training/jobs/rename" else "evaluation"
                return training.api_update_job_list_record(
                    kind, str(payload.get("id") or ""), name=str(payload.get("name") or "")
                )
            if path == "/api/config":
                return settings.api_save_config(payload), 200
            if path == "/api/start":
                return automation.api_start(payload), 200
            if path == "/api/advisor":
                return automation.api_advisor(payload), 200
            if path == "/api/stop":
                return automation.api_stop(payload), 200
            if path == "/api/cancel":
                return automation.api_cancel(payload), 200
            if path == "/api/schedule":
                return schedule.api_schedule(payload), 200
            if path == "/api/schedule/cancel":
                return schedule.api_cancel_schedule(), 200
            if path == "/api/calibrate":
                return settings.api_calibrate(payload), 200
            if path == "/api/enter_battle":
                return automation.api_enter_battle(payload), 200
            if path == "/api/restart_hearthstone":
                return automation.api_restart_hearthstone(payload), 200
            if path == "/api/concede":
                return settings.api_save_concede(payload), 200
            if path == "/api/surrender_rules":
                return settings.api_save_surrender_rules(payload), 200
            if path == "/api/concede_now":
                return automation.api_concede_now(payload), 200
            if path == "/api/rank_stop":
                return settings.api_save_rank_stop(payload), 200
            if path == "/api/human_like":
                return settings.api_save_human_like(payload), 200
            if path == "/api/user_priority":
                return settings.api_save_user_priority(payload), 200
            if path == "/api/control/handoff":
                return automation.api_control_handoff(payload), 200
            if path == "/api/resident":
                return resident.api_resident(payload), 200
            if path == "/api/delays":
                return settings.api_save_delays(payload), 200
            if path == "/api/hearthpilot":
                return settings.api_save_hearthpilot(payload), 200
            if path == "/api/hearthpilot/engines/import_zip":
                return settings.api_custom_pilots_import_zip(payload)
            if path == "/api/hearthpilot/engines/clone_git":
                return settings.api_custom_pilots_clone_git(payload)
            if path == "/api/hearthpilot/engines/build":
                return settings.api_custom_pilots_build(payload)
            if path == "/api/hearthpilot/engines/activate":
                return settings.api_custom_pilots_activate(payload)
            if path == "/api/strategy":
                return settings.api_save_strategy(payload), 200
            if path == "/api/theme":
                return settings.api_save_theme(payload), 200
            if path == "/api/box_dom":
                return settings.api_save_box_dom(payload), 200
            if path == "/api/box/launch":
                return settings.api_launch_box(payload), 200
            if path == "/api/box/quit":
                return settings.api_quit_box(), 200
            if path == "/api/battlenet/launch":
                return settings.api_launch_battlenet(), 200
            if path == "/api/hearthstone/launch":
                return settings.api_launch_hearthstone(), 200
            if path == "/api/hs_window/align":
                return settings.api_align_hs_window(payload), 200
            if path == "/api/selfcheck":
                return system.api_selfcheck(force=True), 200
            if path == "/api/env/install":
                return system.api_env_install(payload)
            if path == "/api/macos/request_permissions":
                return system.api_macos_request_permissions(payload), 200
            if path == "/api/stats/reset":
                return settings.api_stats_reset(payload), 200
            if path == "/api/serve/stop":
                return system.api_serve_stop(payload)
            if path == "/api/training/plan":
                return training.api_training_plan(payload), 200
            if path == "/api/training/deck/validate":
                return training.api_training_deck_validate(payload), 200
            if path == "/api/training/deck/preview":
                return training.api_training_deck_preview(payload), 200
            if path == "/api/training/start":
                return training.api_training_start(payload)
            if path == "/api/training/pause":
                return training.api_training_pause(payload), 200
            if path == "/api/training/resume":
                return training.api_training_resume(payload)
            if path == "/api/training/stop":
                return training.api_training_stop(payload), 200
            if path == "/api/training/cuda/install":
                return training.api_training_cuda_install(payload)
            if path == "/api/evaluation/start":
                return training.api_evaluation_start(payload)
            if path == "/api/evaluation/curve_batch":
                return training.api_evaluation_curve_batch(payload)
            if path == "/api/evaluation/stop":
                return training.api_evaluation_stop(payload), 200
            if path == "/api/models/rename":
                return training.api_models_rename(payload)
            if path == "/api/models/activate":
                return training.api_models_activate(payload)
            if path == "/api/models/revert_official":
                return training.api_models_revert_official(payload)
            if path == "/api/models/official/download":
                return training.api_models_official_download(payload)
            if path == "/api/models/official/cancel":
                return training.api_models_official_cancel(), 200
            if path == "/api/models/reveal":
                return training.api_models_reveal(payload), 200
            if path == "/api/models/import":
                return training.api_models_import(
                    filename=str(payload.get("filename") or _q_first(q, "filename")),
                    custom_name=str(payload.get("name") or _q_first(q, "name")),
                    file_path=str(payload.get("file_path") or ""),
                    content_base64=str(payload.get("content_base64") or ""),
                )
            if path == "/api/models/prepare_export":
                return training.api_models_prepare_export(payload)
            if path == "/api/models/bind_deck":
                return training.api_models_bind_deck(payload)
            if path == "/api/models/unbind_deck":
                return training.api_models_unbind_deck(payload)
            if path == "/api/decks/preflight":
                return training.api_deck_preflight(payload), 200
            if path == "/api/decks/live_mode":
                return training.api_deck_save_live_mode(payload)
            if path == "/api/diagnostics/export":
                return system.api_export_diagnostics()
            if path == "/api/plugins/mount_dir":
                return plugins.api_plugins_mount_dir(payload)
            if path == "/api/plugins/import_zip":
                return plugins.api_plugins_import_zip(payload)
            if path == "/api/plugins/mount_http":
                return plugins.api_plugins_mount_http(payload)
            if path == "/api/plugins/reload":
                return plugins.api_plugins_reload(payload)
            if path == "/api/plugins/remove":
                return plugins.api_plugins_remove(payload)
            if path == "/api/plugins/dry_run":
                return agent.api_plugins_dry_run(payload)
            if path == "/api/plugins/scaffold":
                return agent.api_plugins_scaffold(payload)
            if path == "/api/plugins/sim_eval":
                return agent.api_plugins_sim_eval(payload)
            if path == "/api/agent/config":
                return agent.api_agent_save_config(payload)
            if path == "/api/agent/install_mcp":
                return agent.api_agent_install_mcp(payload)
            if path == "/api/agent/llm_config":
                return agent.api_agent_save_llm_config(payload)
            if path == "/api/agent/llm_models":
                return agent.api_agent_fetch_llm_models(payload)
            if path == "/api/agent/llm_test":
                return agent.api_agent_test_llm_config(payload)
            if path == "/api/agent/wait_turn":
                return agent.api_agent_wait_turn(payload)
            if path == "/api/agent/submit_action":
                return agent.api_agent_submit_action(payload)
            if path == "/api/agent/sync_plugin":
                return agent.api_agent_sync_plugin(payload)
            if path == "/api/arena/config":
                return arena.api_arena_save_config(payload), 200
            if path == "/api/arena/stats/refresh":
                return arena.api_arena_refresh_stats(payload), 200
            if path == "/api/arena/start":
                return arena.api_arena_start(payload), 200
            if path == "/api/arena/stop":
                return arena.api_arena_stop(payload), 200
            if path == "/api/samples/annotate":
                return samples.api_sample_annotate(payload)
            if path == "/api/samples/delete":
                return samples.api_samples_delete(payload, q)
            if path == "/api/samples/clear":
                return samples.api_samples_clear_all(payload)
            if path == "/api/samples/quota":
                return samples.api_samples_quota(payload)
            if path == "/api/samples/ai_prompt":
                return samples.api_sample_ai_prompt(payload)
            if path == "/api/samples/import_analysis":
                return samples.api_samples_import_analysis(payload)
            if path == "/api/samples/export":
                return samples.api_samples_export(payload)
            if path == "/api/samples/import_power_log":
                return samples.api_samples_import_power_log(payload)
            if path == "/api/samples/benchmark":
                return samples.api_samples_benchmark_run(payload)
            if path == "/api/tracker/config":
                return tracker.api_tracker_config(payload), 200
            if path == "/api/tracker/reset-positions":
                return tracker.api_tracker_reset_positions(), 200
            if path == "/api/tracker/secret-exclude":
                return tracker.api_tracker_secret_exclude(payload), 200
            if path == "/api/tracker/resolve-replay":
                return tracker.api_tracker_resolve_replay(payload), 200
            return {"ok": False, "error": f"未知接口: POST {path}"}, 404

        return {"ok": False, "error": f"不支持的方法: {verb}"}, 405
    except Exception as exc:
        hs_logging.log_exception("桌面引擎未捕获异常", emit_fn=state.log)
        return {"ok": False, "error": str(exc)}, 500


def _start_background_services() -> None:
    global _LOCAL_IPC_SERVER
    os.chdir(state.ROOT)
    state.SERVER_STARTED_AT = time.time()
    try:
        _LOCAL_IPC_SERVER = LocalEngineIpcServer(dispatch_request)
        _LOCAL_IPC_SERVER.start()
    except Exception as _ipc_exc:
        state.log("WARN", f"启动本地私有 Agent IPC 通道失败（不影响桌面主功能）：{_ipc_exc}")
    if sys.platform == "win32":
        try:
            from hpc_operator.viewport import display_mapping

            display_mapping.dpi_aware()
        except Exception:
            pass
        for _mod in (
            "pywintypes",
            "pythoncom",
            "win32api",
            "win32gui",
            "win32con",
            "win32process",
            "win32com.client",
            "numpy",
            "cv2",
        ):
            try:
                __import__(_mod)
            except Exception:
                pass

    def _on_posix_term(_signum, _frame):
        threading.Thread(target=system.self_shutdown, args=(False,), name="hs-sigterm", daemon=True).start()

    for sig_name in ("SIGTERM", "SIGHUP"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_posix_term)
            except Exception:
                pass

    parent_pid_raw = (os.environ.get("HEARTHPILOT_CLIENT_PARENT_PID") or "").strip()
    if parent_pid_raw.isdigit() and int(parent_pid_raw) > 1:
        watch_ppid = int(parent_pid_raw)

        def _parent_watchdog() -> None:
            try:
                import psutil
            except Exception:
                return
            while True:
                time.sleep(2.5)
                try:
                    if not psutil.pid_exists(watch_ppid):
                        system.self_shutdown(keep_intent=False)
                        return
                except Exception:
                    pass

        threading.Thread(target=_parent_watchdog, name="hs-parent-watchdog", daemon=True).start()

    cfg = state.load_config()
    state.apply_constants(cfg.get("name") or "", cfg.get("log_root") or "")
    threading.Thread(target=automation.stage_monitor_loop, name="hs-stage", daemon=True).start()
    resident.bind_resident()
    automation.register_hotkey()
    threading.Thread(target=automation.hearthstone_foreground_guard, name="hs-fg-guard", daemon=True).start()
    system.start_selfcheck_async(delay_sec=1.5)

    def _deferred_startup() -> None:
        try:
            from hpc_sim_pilot.planner import ensure_hearthstone_logging
            from hpc_operator.perception.arena_log import ensure_arena_log_config

            hs_log_status = ensure_hearthstone_logging()
            arena_log_status = ensure_arena_log_config()
            if (
                hs_log_status.get("log_config_changed")
                or hs_log_status.get("client_config_changed")
                or arena_log_status.get("arena_log_config_changed")
            ):
                state.log("SYS", "已自动写入炉石日志配置（Power/LoadingScreen/Decks/Arena）；若炉石正在运行，重启后生效。")
        except Exception as exc:
            state.log("WARN", f"自动配置炉石日志失败（不影响已配置环境）：{exc}")
        try:
            time.sleep(2.5)
            state.run_log_cleanup(log_root=str(cfg.get("log_root") or ""), force=True)
        except Exception as exc:
            state.log("WARN", f"自动清理历史日志失败（不影响运行）：{exc}")
        try:
            schedule.boot_resume_schedule()
        except Exception as exc:
            state.log("WARN", f"恢复定时任务失败：{exc}")

    threading.Thread(target=_deferred_startup, name="hs-deferred-boot", daemon=True).start()
    hs_logging.write_runtime_log(state.RUNTIME_LOG, "SYS", "桌面引擎已启动（无端口 JSON-RPC stdio 模式）")


def serve_stdio() -> int:
    """Run the portless UTF-8 NDJSON JSON-RPC worker on stdin/stdout."""
    # 1. Isolate fd 1 strictly for JSON-RPC frames BEFORE any prints happen!
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    proto_out = os.fdopen(proto_fd, "wb", buffering=0)
    write_lock = threading.Lock()

    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    sys.stdout = sys.stderr
    try:
        import faulthandler

        faulthandler.enable(file=sys.stderr)
    except Exception:
        pass

    def _send_frame(obj: dict[str, Any]) -> None:
        raw = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with write_lock:
            proto_out.write(raw)
            proto_out.flush()

    _start_background_services()
    _send_frame({"type": "ready", "pid": os.getpid(), "version": version.version_info()})

    pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="hs-rpc")

    def _handle_one(req: dict[str, Any]) -> None:
        req_id = req.get("id")
        try:
            data, status = dispatch_request(
                method=str(req.get("method") or "GET"),
                raw_path=str(req.get("path") or ""),
                query=req.get("query") if isinstance(req.get("query"), dict) else None,
                body=req.get("body") if isinstance(req.get("body"), dict) else None,
            )
            _send_frame({"id": req_id, "ok": True, "status": int(status), "data": data})
        except Exception as exc:
            _send_frame(
                {"id": req_id, "ok": False, "status": 500, "data": {"ok": False, "error": str(exc)}}
            )

    stdin_buf = sys.stdin.buffer
    try:
        while True:
            raw_line = stdin_buf.readline()
            if not raw_line:
                break
            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                req = json.loads(text)
            except Exception as exc:
                _send_frame({"id": None, "ok": False, "status": 400, "data": {"ok": False, "error": f"JSON 解析失败: {exc}"}})
                continue
            if not isinstance(req, dict):
                continue
            path = str(req.get("path") or "")
            if path in ("/api/stop", "/api/cancel", "/api/arena/stop", "/api/serve/stop"):
                # Priority lane so stop / emergency stop NEVER queues behind slow calls
                threading.Thread(target=_handle_one, args=(req,), name="hs-rpc-priority", daemon=True).start()
            else:
                pool.submit(_handle_one, req)
    except KeyboardInterrupt:
        pass
    finally:
        if _LOCAL_IPC_SERVER is not None:
            try:
                _LOCAL_IPC_SERVER.close()
            except Exception:
                pass
        pool.shutdown(wait=False, cancel_futures=True)
        system.self_shutdown(keep_intent=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(serve_stdio())
