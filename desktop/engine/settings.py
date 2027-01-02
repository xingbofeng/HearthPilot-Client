"""Live settings, calibration, regions preview, Box DOM/OCR controls, and log directory checks."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from hpc_operator.guardian import selfcheck, surrender_rules
from hpc_operator.perception import card_catalog, hs_logging
from hpc_operator.perception import config as cfg_mod
from hpc_operator.telemetry import cumulative_stats
from hpc_operator.viewport import screen_regions

from . import state

# ---------------------------------------------------------------- Delays
_DELAY_LIVE_KEYS = frozenset({"mulligan_ready_delay_seconds", "mulligan_retry_delay_seconds"})
_DELAY_FILE_KEYS = frozenset({"discover_target_delay_seconds"})
_DELAY_NEXT_START_KEYS = frozenset(
    {
        "mulligan_post_ocr_delay_seconds",
        "post_action_delay_seconds",
        "draw_extra_delay_per_card_seconds",
    }
)
_DELAY_BOUNDS = {
    "mulligan_ready_delay_seconds": (0.0, 120.0),
    "mulligan_post_ocr_delay_seconds": (0.0, 30.0),
    "mulligan_retry_delay_seconds": (0.0, 60.0),
    "post_action_delay_seconds": (0.0, 10.0),
    "draw_extra_delay_per_card_seconds": (0.0, 20.0),
    "discover_target_delay_seconds": (0.0, 5.0),
    "ocr_preprocess_scale": (0.5, 4.0),
}


def _delay_effect_scope(key: str) -> str:
    if key in _DELAY_LIVE_KEYS or key in _DELAY_FILE_KEYS:
        return "live"
    if key in _DELAY_NEXT_START_KEYS:
        return "next_start"
    return "restart"


def _apply_delays_live(changes: dict[str, float]) -> dict[str, str]:
    if not changes:
        return {}
    try:
        from hpc_operator.actuator import fsm_action
    except Exception:
        return {}
    cfg = getattr(fsm_action, "recommendation_config", None)
    if cfg is None:
        return {}
    applied: dict[str, str] = {}
    for key, value in changes.items():
        try:
            object.__setattr__(cfg, key, value)
        except Exception as exc:
            state.log("WARN", f"热更新 {key} 失败（重启后生效）：{exc}")
            continue
        applied[key] = _delay_effect_scope(key)
    return applied


def current_delays() -> dict[str, Any]:
    return {key: getattr(cfg_mod.RecommendationConfig(), key) for key in cfg_mod._USER_DELAY_KEYS}


def api_save_delays(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    hot = state.hot_requested(body)
    with state.CTRL.lock:
        if state.CTRL.automation_thread is not None and not hot:
            return {"ok": False, "error": "AI 实测运行中，请先停止后再修改延时配置。"}
        with cfg_mod._UI_CONFIG_LOCK:
            cfg = state.load_config()
            delays = {
                k: v
                for k, v in (cfg.get("delays") or {}).items()
                if k not in cfg_mod._DEPRECATED_DELAY_KEYS
            }
            changes: dict[str, float] = {}
            for key in cfg_mod._USER_DELAY_KEYS:
                if key not in body:
                    continue
                try:
                    value = float(body[key])
                except (TypeError, ValueError):
                    return {"ok": False, "error": f"{key} 必须为数字。"}
                lo, hi = _DELAY_BOUNDS[key]
                if not (lo <= value <= hi):
                    return {"ok": False, "error": f"{key} 必须介于 {lo}–{hi}。"}
                delays[key] = value
                changes[key] = value
            cfg["delays"] = delays
            state.save_config(cfg)
        running = state.CTRL.automation_thread is not None
    live_applied = _apply_delays_live(changes) if (hot and running) else {}
    effects = {k: live_applied.get(k, _delay_effect_scope(k)) for k in changes}
    if changes:
        state.log(
            "SYS",
            "延时配置已保存："
            + "、".join(f"{k}={v:g}（{effects[k]}）" for k, v in changes.items())
            + "。",
        )
    else:
        state.log("SYS", "延时配置已保存。")
    result: dict[str, Any] = {"ok": True, "message": "延时配置已保存", "delays": current_delays()}
    if effects:
        result["effects"] = effects
        if any(scope != "live" for scope in effects.values()):
            result["note"] = "标 next_start 的字段要等下一次「启动实测」才生效；标 restart 的字段需重启生效。"
    return result


# ---------------------------------------------------------------- Basic Config & Log Check
def api_save_config(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    name = str(body.get("name") or "").strip()
    log_root = str(body.get("log_root") or "").strip()
    warnings: list[str] = []
    if name and "#" not in name:
        warnings.append("建议填写完整战网昵称（含 #编号），否则可能无法识别己方玩家。")
    if log_root and not os.path.isdir(log_root):
        warnings.append("日志目录不存在，请确认路径正确（通常为炉石安装目录下的 Logs 文件夹）。")
    with state.CTRL.lock:
        if state.CTRL.automation_thread is not None and not state.hot_requested(body):
            return {"ok": False, "error": "AI 实测运行中，请先停止后再修改配置。"}
        with cfg_mod._UI_CONFIG_LOCK:
            cfg = state.load_config()
            cfg["name"] = name
            cfg["log_root"] = log_root
            state.save_config(cfg)
        state.apply_constants(name, log_root)
    state.log("SYS", f"配置已保存：用户 {name or '（未填写）'}，日志目录 {log_root or '（未填写）'}")
    return {"ok": True, "message": "配置已保存", "warnings": warnings}


def check_log_dir(path: str) -> dict[str, Any]:
    path = str(path or "").strip()
    if not path:
        return {"ok": False, "exists": False, "checked": False, "message": "请先输入日志目录。"}
    p = Path(path)
    if not p.is_dir():
        return {"ok": False, "exists": False, "checked": True, "message": "目录不存在，请检查路径。"}
    from hpc_operator.perception.power_log import find_latest_power_log, find_latest_session_dir

    session = find_latest_session_dir(p)
    plog = find_latest_power_log(p)
    result: dict[str, Any] = {
        "ok": True,
        "exists": True,
        "checked": True,
        "session": session.name if session else None,
        "power_log": str(plog) if plog else None,
        "power_log_found": plog is not None,
    }
    if plog:
        result["message"] = "✅ 找到最新对局日志 Power.log"
    elif session:
        result["message"] = "找到会话目录，暂无 Power.log（进行一局对战后自动生成）"
    else:
        result["ok"] = False
        result["message"] = "目录存在，但未发现炉石会话子目录（Hearthstone_时间戳 形式）"
    return result


# ---------------------------------------------------------------- Concede & Surrender Rules
def api_save_concede(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    with state.CTRL.lock:
        if state.CTRL.automation_thread is not None and not state.hot_requested(body):
            return {"ok": False, "error": "AI 实测运行中，请先停止后再修改低胜率早停配置。"}
        with cfg_mod._UI_CONFIG_LOCK:
            cfg = state.load_config()
            ac = dict(cfg.get("auto_concede") or cfg_mod.DEFAULT_AUTO_CONCEDE)
            ac["enabled"] = bool(body.get("enabled", ac.get("enabled", cfg_mod.DEFAULT_AUTO_CONCEDE["enabled"])))
            try:
                threshold = float(body.get("threshold", ac.get("threshold", cfg_mod.DEFAULT_AUTO_CONCEDE["threshold"])))
            except (TypeError, ValueError):
                return {"ok": False, "error": "阈值必须为数字（0-100）。"}
            threshold = max(0.0, min(100.0, threshold))
            try:
                rounds = int(body.get("rounds", ac.get("rounds", cfg_mod.DEFAULT_AUTO_CONCEDE["rounds"])))
            except (TypeError, ValueError):
                return {"ok": False, "error": "连续回合数必须为整数（1-50）。"}
            rounds = max(1, min(50, rounds))
            ac["threshold"] = threshold
            ac["rounds"] = rounds
            cfg["auto_concede"] = ac
            state.save_config(cfg)
    state.log("SYS", f"低胜率早停配置已保存：{'开启' if ac['enabled'] else '关闭'}，阈值 {threshold:.0f}%，连续 {rounds} 回合。")
    return {
        "ok": True,
        "message": "低胜率早停配置已保存",
        "concede": {"enabled": ac["enabled"], "threshold": threshold, "rounds": rounds},
    }


def api_card_search(query: str, limit: Any = 8) -> dict[str, Any]:
    text = (query or "").strip()
    try:
        lim = max(1, min(20, int(limit)))
    except (TypeError, ValueError):
        lim = 8
    catalog = card_catalog.default_catalog()
    if catalog is None:
        return {"ok": False, "error": f"卡牌库不可用：{card_catalog.catalog_error()}"}
    if not text:
        return {"ok": True, "query": text, "cards": []}
    hits = catalog.search(text, limit=lim)
    return {"ok": True, "query": text, "cards": [hit.to_dict() for hit in hits]}


def _current_log_state():
    fsm = state.CTRL.fsm
    return getattr(fsm, "log_state", None) if fsm is not None else None


def api_save_surrender_rules(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    raw = body.get("config")
    if not isinstance(raw, dict):
        raw = {key: body[key] for key in ("enabled", "aliases", "decks") if key in body}
    if "decks" not in raw:
        saved = state.load_config().get("auto_surrender") or {}
        merged = dict(saved)
        merged.update(raw)
        raw = merged

    normalized = surrender_rules.normalize_config(raw)
    if not normalized["ok"]:
        return {"ok": False, "error": "配置有问题，未保存", "errors": normalized["errors"]}

    decks, compile_errors, corrected = surrender_rules.compile_config(normalized["config"])
    if compile_errors:
        return {"ok": False, "error": "卡名有误，未保存", "errors": compile_errors}

    preview = surrender_rules.engine.preview(normalized["config"], _current_log_state())
    if preview.get("would_fire_now") and not body.get("confirm"):
        return {
            "ok": False,
            "needs_confirm": True,
            "error": "按这份配置，当前这一局将立即触发早停规则。确认要保存吗？",
            "hit": preview.get("hit"),
            "config": normalized["config"],
            "warnings": normalized["warnings"],
            "corrected": corrected,
        }

    with cfg_mod._UI_CONFIG_LOCK:
        cfg = state.load_config()
        cfg["auto_surrender"] = normalized["config"]
        state.save_config(cfg)

    enabled = bool(normalized["config"].get("enabled"))
    state.log("SYS", f"对手卡组识别早停规则已保存：{'开启' if enabled else '关闭'}，{len(decks)} 套卡组。")
    for item in corrected:
        state.log("WARN", f"卡名已纠正：{item['from']} → {item['to']}")
    for warning in normalized["warnings"]:
        state.log("WARN", f"对手卡组识别早停规则：{warning}")
    return {
        "ok": True,
        "message": "对手卡组识别早停规则已保存" + ("（已生效）" if enabled else ""),
        "config": normalized["config"],
        "warnings": normalized["warnings"],
        "corrected": corrected,
        "would_fire_now": bool(preview.get("would_fire_now")),
    }


def surrender_state() -> dict[str, Any]:
    fsm = state.CTRL.fsm
    if fsm is None:
        return {"decks": [], "message": "AI 实测未启动"}
    try:
        return fsm.surrender_rule_state().get("state", {})
    except Exception as exc:
        return {"decks": [], "error": str(exc)}


# ---------------------------------------------------------------- Rank Stop & Human-Like
def current_rank_stop() -> dict[str, Any]:
    cfg = dict(cfg_mod.DEFAULT_RANK_STOP)
    saved = state.load_config().get("rank_stop")
    if isinstance(saved, dict):
        for key in cfg:
            if saved.get(key) is not None:
                cfg[key] = saved[key]
    cfg["enabled"] = bool(cfg["enabled"])
    if cfg["mode"] not in ("legend", "legend_number"):
        cfg["mode"] = cfg_mod.DEFAULT_RANK_STOP["mode"]
    if cfg["action"] not in cfg_mod.RANK_STOP_ACTIONS:
        cfg["action"] = cfg_mod.DEFAULT_RANK_STOP["action"]
    try:
        cfg["legend_number"] = int(cfg["legend_number"])
    except (TypeError, ValueError):
        cfg["legend_number"] = cfg_mod.DEFAULT_RANK_STOP["legend_number"]
    cfg["legend_number"] = max(1, min(100000, cfg["legend_number"]))
    return cfg


def api_save_rank_stop(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    with state.CTRL.lock:
        if state.CTRL.automation_thread is not None and not state.hot_requested(body):
            return {"ok": False, "error": "AI 实测运行中，请先停止后再修改分段目标。"}
        with cfg_mod._UI_CONFIG_LOCK:
            cfg = state.load_config()
            rank = current_rank_stop()
            rank["enabled"] = bool(body.get("enabled", rank["enabled"]))
            action = str(body.get("action") or rank["action"]).strip()
            if action not in cfg_mod.RANK_STOP_ACTIONS:
                return {"ok": False, "error": "处理方式只能选「达到后停止」或「区间维持」。"}
            rank["action"] = action
            mode = str(body.get("mode") or rank["mode"]).strip()
            if mode not in ("legend", "legend_number"):
                return {"ok": False, "error": "停止方式只能选「传说分段」或「指定传说名次」。"}
            rank["mode"] = mode
            try:
                number = int(body.get("legend_number", rank["legend_number"]))
            except (TypeError, ValueError):
                return {"ok": False, "error": "传说名次必须为整数（1-100000）。"}
            rank["legend_number"] = max(1, min(100000, number))
            cfg["rank_stop"] = rank
            state.save_config(cfg)
    if not rank["enabled"]:
        detail = "已关闭"
    elif rank["action"] == "keep":
        detail = f"区间维持：名次优于第 {rank['legend_number']} 名时早停"
    elif rank["mode"] == "legend":
        detail = "达到传说分段即停"
    else:
        detail = f"达到传说第 {rank['legend_number']} 名或更好时停"
    state.log("SYS", f"目标分段配置已保存：{detail}。")
    return {"ok": True, "message": "目标分段配置已保存", "rank_stop": rank}


def rank_stop_state() -> dict[str, Any]:
    with state.CTRL.lock:
        fsm = state.CTRL.fsm
    if fsm is not None and hasattr(fsm, "rank_stop_detection_state"):
        try:
            return fsm.rank_stop_detection_state()
        except Exception:
            pass
    cfg = current_rank_stop()
    return {
        "enabled": cfg["enabled"],
        "mode": cfg["mode"],
        "action": cfg.get("action", "stop"),
        "legend_number": cfg["legend_number"],
        "last_number": None,
        "last_legend": None,
        "last_raw": None,
        "last_empty": False,
        "triggered": False,
        "stop_reason": None,
        "keep_count": 0,
    }


def current_human_like() -> dict[str, Any]:
    cfg = {**cfg_mod.DEFAULT_HUMAN_LIKE, **cfg_mod.DEFAULT_HUMAN_LIKE_EXTRAS}
    saved = state.load_config().get("human_like")
    if isinstance(saved, dict):
        for key in cfg:
            if saved.get(key) is not None:
                cfg[key] = saved[key]
        if cfg.get("preset") not in ("fast", "balanced", "casual"):
            cfg["preset"] = cfg_mod.DEFAULT_HUMAN_LIKE_EXTRAS["preset"]
        if saved.get("seed") is not None:
            cfg["seed"] = saved["seed"]
    return cfg


def api_save_human_like(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    with state.CTRL.lock:
        if state.CTRL.automation_thread is not None and not state.hot_requested(body):
            return {"ok": False, "error": "AI 实测运行中，请先停止后再修改交互节拍配置。"}
        with cfg_mod._UI_CONFIG_LOCK:
            cfg = state.load_config()
            hl = current_human_like()
            hl["enabled"] = bool(body.get("enabled", hl["enabled"]))
            hl["hand_hover_enabled"] = bool(body.get("hand_hover_enabled", hl["hand_hover_enabled"]))
            hl["minion_hover_enabled"] = bool(body.get("minion_hover_enabled", hl["minion_hover_enabled"]))
            hl["board_click_enabled"] = bool(body.get("board_click_enabled", hl.get("board_click_enabled", True)))
            hl["start_emote_enabled"] = bool(body.get("start_emote_enabled", hl.get("start_emote_enabled", True)))
            hl["lethal_emote_enabled"] = bool(
                body.get("lethal_emote_enabled", hl.get("lethal_emote_enabled", False))
            )
            hl["think_hand_hover_enabled"] = bool(
                body.get("think_hand_hover_enabled", hl.get("think_hand_hover_enabled", True))
            )
            hl["fakeout_enabled"] = bool(
                body.get("fakeout_enabled", hl.get("fakeout_enabled", False))
            )
            hl["reset_mouse_to_corner"] = bool(
                body.get("reset_mouse_to_corner", hl.get("reset_mouse_to_corner", False))
            )
            try:
                lo = float(body.get("post_delay_min", hl["post_delay_min"]))
                hi = float(body.get("post_delay_max", hl["post_delay_max"]))
                h_lo = float(body.get("hover_min", hl["hover_min"]))
                h_hi = float(body.get("hover_max", hl["hover_max"]))
                m_lo = float(body.get("minion_hover_min", hl["minion_hover_min"]))
                m_hi = float(body.get("minion_hover_max", hl["minion_hover_max"]))
                drag_ratio = float(body.get("drag_ratio", hl.get("drag_ratio", 0.5)))
            except (TypeError, ValueError):
                return {"ok": False, "error": "延时时长/悬停时长/拖拽比例必须为数字。"}
            lo = max(0.0, min(60.0, lo))
            hi = max(lo, min(60.0, hi))
            h_lo = max(0.05, min(30.0, h_lo))
            h_hi = max(h_lo, min(30.0, h_hi))
            m_lo = max(0.05, min(30.0, m_lo))
            m_hi = max(m_lo, min(30.0, m_hi))
            if drag_ratio > 1.0:
                drag_ratio /= 100.0
            drag_ratio = max(0.0, min(1.0, drag_ratio))
            hl.update(
                {
                    "post_delay_min": lo,
                    "post_delay_max": hi,
                    "hover_min": h_lo,
                    "hover_max": h_hi,
                    "minion_hover_min": m_lo,
                    "minion_hover_max": m_hi,
                    "drag_ratio": round(drag_ratio, 3),
                }
            )
            if "preset" in body:
                preset = str(body.get("preset") or "").strip().lower()
                if preset in ("fast", "balanced", "casual"):
                    hl["preset"] = preset
            if "seed" in body:
                raw_seed = body.get("seed")
                if raw_seed is None or str(raw_seed).strip() == "":
                    hl.pop("seed", None)
                else:
                    try:
                        hl["seed"] = int(raw_seed)
                    except (TypeError, ValueError):
                        return {"ok": False, "error": "seed 必须为整数。"}
            hl.pop("hover_seconds", None)
            cfg["human_like"] = hl
            state.save_config(cfg)
    state.log("SYS", f"交互节拍配置已保存：{'开启' if hl['enabled'] else '关闭'}（档位 {hl.get('preset', 'balanced')}）。")
    return {"ok": True, "message": "交互节拍配置已保存", "human_like": hl}


def current_user_priority() -> dict[str, Any]:
    return cfg_mod.normalize_user_priority_settings(state.load_config().get("user_priority"))


def api_save_user_priority(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    with state.CTRL.lock:
        with cfg_mod._UI_CONFIG_LOCK:
            cfg = state.load_config()
            merged = current_user_priority()
            for key in cfg_mod.DEFAULT_USER_PRIORITY:
                if key in body and body[key] is not None:
                    merged[key] = body[key]
            normalized = cfg_mod.normalize_user_priority_settings(merged)
            cfg["user_priority"] = normalized
            state.save_config(cfg)
    control_snap: dict[str, Any] = {}
    try:
        from hpc_operator.actuator.user_priority import get_user_priority_controller

        ctrl = get_user_priority_controller()
        ctrl.configure(normalized)
        control_snap = ctrl.snapshot()
    except Exception:
        pass
    state.log(
        "SYS",
        f"用户优先礼让配置已保存：{'开启' if normalized['enabled'] else '关闭'}"
        f"（空闲等待 {normalized['idle_return_seconds']:.1f}s，快捷键 {normalized['hotkey']}）。",
    )
    return {
        "ok": True,
        "message": "用户优先礼让配置已保存",
        "user_priority": normalized,
        "control_handoff": control_snap,
    }


# ---------------------------------------------------------------- Strategy, Theme, Stats, HearthPilot
def api_save_strategy(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    key = body.get("strategy")
    if not isinstance(key, str) or not key:
        return {"ok": False, "error": "请选择策略。"}
    with state.CTRL.lock:
        if state.CTRL.advisor is not None:
            return {"ok": False, "error": state.CLOSE_ADVISOR_ERROR}
        if state.CTRL.starting or (
            state.CTRL.automation_thread is not None
            and (cfg_mod.uses_box_ai(key) != cfg_mod.uses_box_ai() or not state.hot_requested(body))
        ):
            return {"ok": False, "error": "请先停止 AI 实测后再切换策略来源。"}
        try:
            from hpc_operator.runtime import sdk_host

            if key == sdk_host.LIVE_AGENT_STRATEGY_KEY or key.startswith("agent:"):
                sdk_host.set_live_agent_enabled(True)
            saved = cfg_mod.save_strategy_setting(key)
        except KeyError:
            return {"ok": False, "error": f"未知策略：{key}"}
        label = cfg_mod.strategy_label(saved)
    state.log("SYS", f"策略选择已保存：{label}（下一局生效）。")
    return {
        "ok": True,
        "message": f"策略已保存：{label}（下一局生效）",
        "strategy": {"key": saved, "label": label},
    }


def api_save_theme(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    try:
        saved = cfg_mod.save_theme_mode_setting(str(body.get("theme_mode") or ""))
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "theme_mode": saved}


def api_stats_reset(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    del body
    stats = cumulative_stats.reset_stats()
    state.log("SYS", "已手动清零累计战绩与胜率统计。")
    return {"ok": True, "stats": stats}


def _custom_pilot_mgr():
    from hpc_sim_pilot.custom_pilot import CustomPilotManager

    return CustomPilotManager(project_root=state.ROOT)


def _invalidate_pilot_cache() -> None:
    state.LIVE_SERVICES_CACHE["pilot_ts"] = 0.0
    state.LIVE_SERVICES_CACHE["ts"] = 0.0


def api_hearthpilot_status() -> dict[str, Any]:
    from hpc_sim_pilot.planner import probe_hearthpilot_environment

    cfg = cfg_mod.hearthpilot_settings()
    return {
        "ok": True,
        "environment": probe_hearthpilot_environment(),
        "config": cfg,
        "custom_engines": _custom_pilot_mgr().list_engines(active_pilot_root=cfg.get("pilot_root")),
    }


def _sync_strategy_for_pilot_root(
    pilot_root: str,
    *,
    engine_name: str = "",
) -> tuple[Optional[str], Optional[str]]:
    """Auto-sync HearthPilot strategy deck when switching to a single-deck custom engine fork."""
    raw_root = str(pilot_root or "").strip()
    if not raw_root:
        return None, None
    try:
        from hpc_sim_pilot.custom_pilot import infer_pilot_root_target_deck
        from hpc_sim_pilot.planner import resolve_hearthpilot_paths

        resolved = resolve_hearthpilot_paths(pilot_root=raw_root)
        ckpt_name = Path(resolved["checkpoint"]).name if resolved.get("checkpoint") else ""
        inferred_deck = infer_pilot_root_target_deck(
            raw_root,
            display_name=engine_name,
            checkpoint_name=ckpt_name,
        )
    except Exception:
        return None, None
    if not inferred_deck:
        return None, None

    target_strategy = f"hearthpilot:{inferred_deck}"
    cur_strategy = cfg_mod.strategy_setting()
    if cur_strategy and not cur_strategy.startswith("hearthpilot:"):
        return None, None
    try:
        if cur_strategy != target_strategy:
            cfg_mod.save_strategy_setting(target_strategy)
    except KeyError:
        return None, None

    fsm_action = sys.modules.get("hpc_operator.actuator.fsm_action")
    engine = getattr(fsm_action, "_decision_engine", None) if fsm_action is not None else None
    if engine is not None and hasattr(engine, "set_strategy_key"):
        try:
            engine.set_strategy_key(target_strategy)
            fsm_action._decision_engine_strategy = target_strategy
        except Exception:
            pass
    return inferred_deck, target_strategy


def api_save_hearthpilot(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    from hpc_sim_pilot.planner import (
        evict_pilot_module_cache,
        probe_hearthpilot_environment,
        resolve_hearthpilot_paths,
    )

    body = body or {}
    allowed = {k: v for k, v in body.items() if k in cfg_mod.DEFAULT_HEARTHPILOT}
    prev_cfg = cfg_mod.hearthpilot_settings()
    prev_root = str(prev_cfg.get("pilot_root") or "").strip()

    pilot_root_changed = False
    if "pilot_root" in allowed:
        raw_root = str(allowed.get("pilot_root") or "").strip()
        if raw_root:
            p_raw = Path(raw_root).expanduser()
            cand_root = p_raw.resolve() if p_raw.is_absolute() else (state.ROOT / p_raw).resolve()
            if not cand_root.is_dir():
                return {"ok": False, "error": f"自定义引擎目录不存在：{cand_root}"}
            if not (cand_root / "exp" / "autostone_advisor_bridge.py").is_file():
                return {
                    "ok": False,
                    "error": f"目录无效：未找到 exp/autostone_advisor_bridge.py（请选择 HearthPilot 或其实验分支目录）",
                }
            normalized_root = str(cand_root)
        else:
            normalized_root = ""
        allowed["pilot_root"] = normalized_root
        pilot_root_changed = normalized_root != prev_root

        if pilot_root_changed:
            # Avoid carrying an incompatible checkpoint path across different Pilot forks.
            requested_ckpt = str(allowed.get("checkpoint", prev_cfg.get("checkpoint") or "")).strip()
            if requested_ckpt:
                from hpc_sim_pilot.planner import DEFAULT_PILOT_ROOT

                target_paths = resolve_hearthpilot_paths(
                    pilot_root=normalized_root or DEFAULT_PILOT_ROOT,
                    checkpoint=requested_ckpt,
                )
                ckpt_p = Path(target_paths["checkpoint"]) if target_paths.get("checkpoint") else None
                new_root_dir = Path(target_paths["pilot_root"]).resolve()
                inside_new_root = False
                if ckpt_p is not None and ckpt_p.is_file():
                    try:
                        ckpt_p.resolve().relative_to(new_root_dir)
                        inside_new_root = True
                    except ValueError:
                        inside_new_root = False
                if not inside_new_root:
                    allowed["checkpoint"] = ""

    if str(allowed.get("device") or "").strip().lower() == "cuda":
        # Issue #15: Pre-flight real GPU matmul check before allowing forced CUDA reload.
        try:
            scripts_dir = str(state.REPO_ROOT / "scripts")
            if scripts_dir not in sys.path:
                sys.path.insert(0, scripts_dir)
            import cuda_runtime

            cuda_ok, cuda_msg = cuda_runtime.preflight_check_cuda()
            if not cuda_ok:
                return {"ok": False, "error": cuda_msg}
        except Exception as exc:
            return {"ok": False, "error": f"CUDA 环境预检异常：{exc}"}

    saved = cfg_mod.save_hearthpilot_settings(allowed)
    if pilot_root_changed:
        evict_pilot_module_cache(saved.get("pilot_root") or None)
    _invalidate_pilot_cache()

    reloaded = None
    if body.get("reload") or pilot_root_changed:
        try:
            fsm_action = sys.modules.get("hpc_operator.actuator.fsm_action")
            engine = getattr(fsm_action, "_decision_engine", None) if fsm_action is not None else None
            if engine is not None:
                if pilot_root_changed and hasattr(engine, "close"):
                    engine.close()
                    fsm_action._decision_engine = None
                    reloaded = "engine_reset_for_new_pilot_root"
                elif hasattr(engine, "reload_checkpoint"):
                    reloaded = engine.reload_checkpoint(saved.get("checkpoint") or None)
        except Exception as exc:
            return {"ok": False, "error": f"热重载模型失败：{exc}", "config": saved}

    env = probe_hearthpilot_environment()
    synced_deck_name: Optional[str] = None
    synced_strategy: Optional[str] = None
    if pilot_root_changed and saved.get("pilot_root"):
        engine_name = str(body.get("engine_name") or "").strip()
        if not engine_name:
            try:
                for item in _custom_pilot_mgr().list_engines(active_pilot_root=saved.get("pilot_root")):
                    if item.get("is_active"):
                        engine_name = str(item.get("name") or "").strip()
                        break
            except Exception:
                pass
        synced_deck_name, synced_strategy = _sync_strategy_for_pilot_root(
            saved["pilot_root"],
            engine_name=engine_name,
        )

    if pilot_root_changed:
        label = Path(saved["pilot_root"]).name if saved.get("pilot_root") else "内置官方 HearthPilot"
        sync_note = f"（已自动联动套牌「{synced_deck_name}」）" if synced_deck_name else ""
        msg = f"已切换引擎目录至「{label}」，并自动匹配该目录权重{sync_note}"
        state.log("SYS", msg)
    else:
        msg = "HearthPilot 推理配置已保存并热重载"
    return {
        "ok": True,
        "message": msg,
        "config": saved,
        "environment": env,
        "custom_engines": _custom_pilot_mgr().list_engines(active_pilot_root=saved.get("pilot_root")),
        "reloaded": reloaded,
        "synced_strategy": synced_strategy,
        "synced_deck_name": synced_deck_name,
    }


def api_custom_pilots_list() -> dict[str, Any]:
    cfg = cfg_mod.hearthpilot_settings()
    return {
        "ok": True,
        "engines": _custom_pilot_mgr().list_engines(active_pilot_root=cfg.get("pilot_root")),
        "active_pilot_root": str(cfg.get("pilot_root") or ""),
    }


def api_custom_pilots_import_zip(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    import base64

    body = body or {}
    filename = str(body.get("filename") or "").strip()
    file_path = str(body.get("file_path") or "").strip()
    content_b64 = str(body.get("content_base64") or "").strip()
    custom_name = str(body.get("name") or "").strip()
    auto_build = bool(body.get("auto_build", True))
    force_build = bool(body.get("force_build", False))
    activate = bool(body.get("activate", True))

    raw_bytes: Optional[bytes] = None
    if not file_path and content_b64:
        try:
            raw_bytes = base64.b64decode(content_b64)
        except Exception:
            return {"ok": False, "error": "压缩包数据解码失败"}, 400

    try:
        res = _custom_pilot_mgr().import_zip(
            filename=filename,
            file_path=file_path,
            raw_bytes=raw_bytes,
            custom_name=custom_name,
            auto_build=auto_build,
            force_build=force_build,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except Exception as exc:
        return {"ok": False, "error": f"导入实验引擎失败：{exc}"}, 500

    engine = res["engine"]
    build_warning = str(res.get("build_warning") or "")
    activation_result = None
    if activate:
        activation_result = api_save_hearthpilot(
            {"pilot_root": engine["root_path"], "engine_name": engine["name"], "reload": True}
        )

    cfg = cfg_mod.hearthpilot_settings()
    engines = _custom_pilot_mgr().list_engines(active_pilot_root=cfg.get("pilot_root"))
    from hpc_sim_pilot.planner import probe_hearthpilot_environment

    synced_deck_name = (activation_result or {}).get("synced_deck_name")
    synced_strategy = (activation_result or {}).get("synced_strategy")
    msg = f"已导入实验引擎「{engine['name']}」"
    if res.get("built"):
        msg += "并完成 Experiment.dll 编译"
    if activate and activation_result and activation_result.get("ok"):
        msg += "，已切换为当前引擎"
        if synced_deck_name:
            msg += f"并自动联动套牌「{synced_deck_name}」"
    if build_warning:
        msg += f"（自动编译未通过，可点击重新编译：{build_warning}）"
    state.log("SYS", msg)
    return {
        "ok": True,
        "message": msg,
        "engine": engine,
        "custom_engines": engines,
        "built": bool(res.get("built")),
        "build_warning": build_warning,
        "config": cfg,
        "environment": probe_hearthpilot_environment(),
        "synced_strategy": synced_strategy,
        "synced_deck_name": synced_deck_name,
    }, 200


def api_custom_pilots_clone_git(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    body = body or {}
    url = str(body.get("url") or "").strip()
    branch = str(body.get("branch") or "").strip()
    custom_name = str(body.get("name") or "").strip()
    auto_build = bool(body.get("auto_build", True))
    activate = bool(body.get("activate", True))

    try:
        res = _custom_pilot_mgr().clone_git(
            url=url,
            branch=branch,
            custom_name=custom_name,
            auto_build=auto_build,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except Exception as exc:
        return {"ok": False, "error": f"拉取实验引擎失败：{exc}"}, 500

    engine = res["engine"]
    build_warning = str(res.get("build_warning") or "")
    activation_result = None
    if activate:
        activation_result = api_save_hearthpilot(
            {"pilot_root": engine["root_path"], "engine_name": engine["name"], "reload": True}
        )

    cfg = cfg_mod.hearthpilot_settings()
    engines = _custom_pilot_mgr().list_engines(active_pilot_root=cfg.get("pilot_root"))
    from hpc_sim_pilot.planner import probe_hearthpilot_environment

    synced_deck_name = (activation_result or {}).get("synced_deck_name")
    synced_strategy = (activation_result or {}).get("synced_strategy")
    msg = f"已从 Git 拉取实验引擎「{engine['name']}」"
    if res.get("built"):
        msg += "并完成 Experiment.dll 编译"
    if activate and activation_result and activation_result.get("ok"):
        msg += "，已切换为当前引擎"
        if synced_deck_name:
            msg += f"并自动联动套牌「{synced_deck_name}」"
    if build_warning:
        msg += f"（自动编译未通过，可点击重新编译：{build_warning}）"
    state.log("SYS", msg)
    return {
        "ok": True,
        "message": msg,
        "engine": engine,
        "custom_engines": engines,
        "built": bool(res.get("built")),
        "build_warning": build_warning,
        "config": cfg,
        "environment": probe_hearthpilot_environment(),
        "synced_strategy": synced_strategy,
        "synced_deck_name": synced_deck_name,
    }, 200


def api_custom_pilots_build(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    body = body or {}
    pilot_id = str(body.get("id") or "").strip()
    if not pilot_id:
        return {"ok": False, "error": "缺少引擎 id"}, 400
    try:
        res = _custom_pilot_mgr().rebuild_engine(pilot_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 500

    _invalidate_pilot_cache()
    cfg = cfg_mod.hearthpilot_settings()
    engines = _custom_pilot_mgr().list_engines(active_pilot_root=cfg.get("pilot_root"))
    from hpc_sim_pilot.planner import probe_hearthpilot_environment

    eng_name = (res.get("engine") or {}).get("name") or pilot_id
    elapsed = (res.get("build_info") or {}).get("elapsed_sec", 0)
    msg = f"已完成「{eng_name}」的 Experiment.dll 编译（耗时 {elapsed}s）"
    state.log("SYS", msg)
    return {
        "ok": True,
        "message": msg,
        "engine": res.get("engine"),
        "build_info": res.get("build_info"),
        "custom_engines": engines,
        "config": cfg,
        "environment": probe_hearthpilot_environment(),
    }, 200


def api_custom_pilots_activate(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    body = body or {}
    pilot_id = str(body.get("id") or "").strip()
    if not pilot_id:
        res = api_save_hearthpilot({"pilot_root": "", "reload": True})
        return res, 200 if res.get("ok") else 400

    eng = _custom_pilot_mgr().get_engine(pilot_id)
    if eng is None:
        return {"ok": False, "error": f"未找到自定义引擎：{pilot_id}"}, 404
    res = api_save_hearthpilot({"pilot_root": eng["root_path"], "engine_name": eng["name"], "reload": True})
    return res, 200 if res.get("ok") else 400


def api_custom_pilots_delete(pilot_id: str) -> tuple[dict[str, Any], int]:
    pid = str(pilot_id or "").strip()
    if not pid:
        return {"ok": False, "error": "缺少引擎 id"}, 400
    cfg = cfg_mod.hearthpilot_settings()
    mgr = _custom_pilot_mgr()
    target = mgr.get_engine(pid, active_pilot_root=cfg.get("pilot_root"))
    if target is None:
        return {"ok": False, "error": f"未找到自定义引擎：{pid}"}, 404

    reverted = False
    if target.get("is_active"):
        api_save_hearthpilot({"pilot_root": "", "reload": True})
        reverted = True

    try:
        mgr.delete_engine(pid)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except Exception as exc:
        return {"ok": False, "error": f"删除自定义引擎失败：{exc}"}, 500

    _invalidate_pilot_cache()
    new_cfg = cfg_mod.hearthpilot_settings()
    engines = mgr.list_engines(active_pilot_root=new_cfg.get("pilot_root"))
    from hpc_sim_pilot.planner import probe_hearthpilot_environment

    msg = f"已移除自定义引擎「{target['name']}」" + ("，并已自动切回内置官方 HearthPilot" if reverted else "")
    state.log("SYS", msg)
    return {
        "ok": True,
        "message": msg,
        "reverted_to_builtin": reverted,
        "custom_engines": engines,
        "config": new_cfg,
        "environment": probe_hearthpilot_environment(),
    }, 200


# ---------------------------------------------------------------- Windows Box DOM / Launch / Align / Calibrate / Regions
_BOX_STATUS_CACHE: dict[str, Any] = {"ts": 0.0, "value": None}
_CALIBRATION_PROC: Optional[subprocess.Popen] = None

CALIBRATION_HINT = (
    "拖框对齐后按 S 保存：1 推荐面板 · 2 换牌确认按钮 · "
    "3 AI胜率浮动条 · 4 结算开始按钮 · 5 段位数字 · "
    "6 主界面「传统对战」 · 7 选择套牌 9 个卡组（Tab 切换，Esc 退出）"
)


def _is_arena_box_active() -> bool:
    fsm = sys.modules.get("hpc_operator.actuator.fsm_action")
    if fsm is None:
        return False
    fn = getattr(fsm, "effective_uses_box_ai", None)
    if not callable(fn):
        return False
    try:
        return bool(fn())
    except Exception:
        return False


def cached_box_context_summary() -> dict[str, Any]:
    if not (cfg_mod.uses_box_ai() or _is_arena_box_active()) or not cfg_mod.box_dom_settings()["enabled"]:
        return {"connected": False}
    try:
        from hpc_strategies.hsbox.box_api.global_context import summarize_global_box_context

        return summarize_global_box_context()
    except Exception:
        return {"connected": False}


def cached_box_status(force: bool = False) -> dict[str, Any]:
    if sys.platform != "win32":
        return {"running": False, "cdp_ready": False, "port": 9222, "exe_path": ""}
    now = time.monotonic()
    dom_cfg = cfg_mod.box_dom_settings()
    port = int(dom_cfg.get("port") or 9222)
    exe = str(dom_cfg.get("exe_path") or "")
    cached = _BOX_STATUS_CACHE.get("value")
    if (
        not force
        and cached is not None
        and cached.get("port") == port
        and (now - float(_BOX_STATUS_CACHE.get("ts") or 0.0)) < 2.0
    ):
        return dict(cached)
    try:
        from hpc_strategies.hsbox.box_api.launcher import box_runtime_status

        info = box_runtime_status(port=port, exe=exe)
    except Exception:
        info = {"running": False, "hung": False, "cdp_ready": False, "port": port, "exe_path": exe}
    _BOX_STATUS_CACHE["ts"] = now
    _BOX_STATUS_CACHE["value"] = dict(info)
    return info


def api_launch_box(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    if sys.platform != "win32":
        return {"ok": False, "error": "炉石盒子启动仅支持 Windows。"}
    dom_cfg = cfg_mod.box_dom_settings()
    mode = str(body.get("mode") or ("dom" if dom_cfg.get("enabled") else "ocr")).strip().lower()
    if mode not in ("dom", "ocr"):
        mode = "dom" if dom_cfg.get("enabled") else "ocr"
    port = int(body.get("port") or dom_cfg.get("port") or 9222)
    exe = str(body.get("exe_path") or dom_cfg.get("exe_path") or "").strip()
    restart_if_running = bool(body.get("restart_if_running", True))
    force_restart = bool(body.get("force_restart", False))
    from hpc_strategies.hsbox.box_api.launcher import launch_box_for_mode

    state.log("SYS", f"正在启动炉石盒子（模式：{'盒子 DOM' if mode == 'dom' else '盒子 OCR'}，端口 {port}）…")
    result = launch_box_for_mode(
        mode=mode,
        port=port,
        exe=exe,
        restart_if_running=restart_if_running,
        force_restart=force_restart,
    )
    state.LIVE_SERVICES_CACHE["ts"] = 0.0
    box_status = cached_box_status(force=True)
    msg = str(result.get("message") or "")
    if result.get("ok"):
        state.log("SYS", msg)
        return {"ok": True, "action": result.get("action"), "message": msg, "box_status": box_status}
    state.log("WARN", msg or "启动炉石盒子失败")
    return {
        "ok": False,
        "action": result.get("action"),
        "need_elevation": bool(result.get("need_elevation")),
        "error": msg or "启动炉石盒子失败",
        "box_status": box_status,
    }


def api_quit_box() -> dict[str, Any]:
    if sys.platform != "win32":
        return {"ok": False, "error": "退出炉石盒子仅支持 Windows。"}
    from . import arena

    with state.CTRL.lock:
        if (
            arena.is_arena_busy()
            or state.CTRL.automation_thread is not None
            or state.CTRL.starting
            or state.CTRL.advisor is not None
        ):
            return {"ok": False, "error": "请先停止当前运行任务，再退出炉石盒子。"}
    from hpc_strategies.hsbox.box_api.launcher import quit_box

    result = quit_box(exe=str(cfg_mod.box_dom_settings().get("exe_path") or ""))
    state.LIVE_SERVICES_CACHE["ts"] = 0.0
    cached_box_status(force=True)
    message = str(result["message"])
    state.log("SYS" if result["ok"] else "WARN", message)
    return {"ok": True, "message": message} if result["ok"] else {"ok": False, "error": message}


def api_launch_battlenet() -> dict[str, Any]:
    from hpc_operator.guardian import hs_restart

    cfg = state.load_config()
    log_root = str(cfg.get("log_root") or "").strip()
    result = hs_restart.launch_battlenet(log_root=log_root)
    state.LIVE_SERVICES_CACHE["ts"] = 0.0
    if result.get("ok"):
        msg = str(result.get("message") or "已拉起战网客户端。")
        state.log("SYS", msg)
        return {"ok": True, "message": msg, "exe_path": result.get("exe_path") or ""}
    err = str(result.get("error") or "启动战网客户端失败")
    state.log("WARN", err)
    return {"ok": False, "error": err}


_HS_LAUNCH_FOLLOWUP_LOCK = threading.Lock()
_HS_LAUNCH_FOLLOWUP_ACTIVE = False


def _spawn_hearthstone_launch_followup(log_root: str) -> None:
    """Start a deduplicated background follow-up thread to re-send `--exec=launch WTCG` once Battle.net is ready."""
    global _HS_LAUNCH_FOLLOWUP_ACTIVE
    with _HS_LAUNCH_FOLLOWUP_LOCK:
        if _HS_LAUNCH_FOLLOWUP_ACTIVE:
            return
        _HS_LAUNCH_FOLLOWUP_ACTIVE = True

    def _worker() -> None:
        global _HS_LAUNCH_FOLLOWUP_ACTIVE
        try:
            from hpc_operator.guardian import hs_restart
            from . import automation

            res = hs_restart.followup_launch_hearthstone_when_battlenet_ready(
                log_root=log_root,
                hs_window_ready=automation.hearthstone_window_ready,
                bnet_window_ready=automation.battlenet_window_ready,
                focus_hs=automation.focus_hearthstone_if_present,
                logger=lambda text: state.log("SYS", text),
            )
            state.LIVE_SERVICES_CACHE["ts"] = 0.0
            if res.get("ok") and int(res.get("retries") or 0) > 0:
                state.log("SYS", "已自动补发战网指令并拉起《炉石传说》。")
        except Exception:
            pass
        finally:
            with _HS_LAUNCH_FOLLOWUP_LOCK:
                _HS_LAUNCH_FOLLOWUP_ACTIVE = False

    threading.Thread(target=_worker, name="hs-launch-followup", daemon=True).start()


def api_launch_hearthstone() -> dict[str, Any]:
    from hpc_operator.guardian import hs_restart
    from . import automation

    if automation.hearthstone_window_ready():
        automation.focus_hearthstone_if_present()
        return {"ok": True, "message": "《炉石传说》已在运行，已切回前台。"}
    cfg = state.load_config()
    log_root = str(cfg.get("log_root") or "").strip()
    bnet_already_up = bool(automation.battlenet_window_ready())
    result = hs_restart.launch_hearthstone_direct(
        log_root=log_root,
        prefer_client_exe=bnet_already_up,
    )
    state.LIVE_SERVICES_CACHE["ts"] = 0.0
    if result.get("ok"):
        _spawn_hearthstone_launch_followup(log_root)
        msg = (
            str(result.get("message") or "已通过战网拉起《炉石传说》。")
            if bnet_already_up
            else "已拉起战网，待战网就绪后将自动补发指令启动《炉石传说》（无需二次点击）。"
        )
        state.log("SYS", msg)
        return {"ok": True, "message": msg, "exe_path": result.get("exe_path") or ""}
    err = str(result.get("error") or "拉起《炉石传说》失败")
    state.log("WARN", err)
    return {"ok": False, "error": err}


def api_align_hs_window(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    if sys.platform != "win32":
        return {"ok": False, "error": "调整炉石窗口尺寸仅支持 Windows。"}
    try:
        width = int(body.get("width") or 1920)
        height = int(body.get("height") or 1080)
    except (TypeError, ValueError):
        width, height = 1920, 1080
    from hpc_operator.viewport import hs_window

    hwnd = hs_window.hearthstone_hwnd()
    if not hwnd:
        return {"ok": False, "error": "未检测到正在运行的《炉石传说》窗口，请先启动游戏。"}
    current = hs_window.current_client_size(hwnd)
    if current == (width, height):
        return {"ok": True, "width": width, "height": height, "message": f"炉石窗口已是 {width}×{height}。"}
    if not hs_window.has_thickframe(hwnd):
        size_txt = f"{current[0]}×{current[1]}" if current else "未知"
        return {
            "ok": False,
            "error": f"当前炉石为全屏或无边框模式（{size_txt}），请在游戏「选项 → 图形」中切换至窗口化，再选择 {width}×{height}。",
        }
    actual = hs_window.set_client_size(width, height, hwnd=hwnd)
    if not actual:
        return {"ok": False, "error": "调整炉石窗口尺寸失败（请确认以管理员身份运行）。"}
    if actual != (width, height):
        return {
            "ok": False,
            "width": actual[0],
            "height": actual[1],
            "error": f"当前窗口为 {actual[0]}×{actual[1]}，请在炉石「选项 → 图形」中选择 {width}×{height}。",
        }
    state.log("SYS", f"已将炉石窗口客户区调整为 {actual[0]}×{actual[1]}。")
    return {
        "ok": True,
        "width": actual[0],
        "height": actual[1],
        "message": f"炉石窗口已调整为 {actual[0]}×{actual[1]}。",
    }


def api_save_box_dom(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    if sys.platform != "win32":
        return {"ok": False, "error": "盒子读取设置仅支持 Windows。"}
    with state.CTRL.lock:
        if state.CTRL.starting or state.CTRL.automation_thread is not None:
            return {"ok": False, "error": "AI 实测运行中，请先停止后再修改读取模式（改完下一局生效）。"}
        current = cfg_mod.box_dom_settings()
        try:
            saved = cfg_mod.save_box_dom_setting(
                enabled=body.get("enabled", current["enabled"]),
                port=body.get("port", current["port"]),
                auto_start=False,
                restart_if_running=False,
                dom_only=body.get("dom_only", current["dom_only"]),
                ocr_fallback=body.get("ocr_fallback", current.get("ocr_fallback")),
            )
        except (TypeError, ValueError) as exc:
            return {"ok": False, "error": str(exc) or "非 OCR 直读配置不合法。"}
    state_text = "开启" if saved["enabled"] else "关闭"
    state.log("SYS", f"非 OCR 直读通道已{state_text}。")
    return {"ok": True, "message": f"非 OCR 直读通道已{state_text}（下一局生效）", "box_dom": saved}


def api_regions() -> dict[str, Any]:
    try:
        result = screen_regions.build_region_preview()
    except Exception as exc:
        hs_logging.log_exception("控制台未捕获异常", emit_fn=state.log)
        return {"ok": False, "error": f"截图失败：{type(exc).__name__}: {exc}"}
    failed = [c for c in result.get("checks", []) if c.get("status") == selfcheck.STATUS_FAIL]
    if failed:
        state.log("WARN", f"区域框预览存在 {len(failed)} 项异常：{failed[0].get('detail', '')}")
    return {"ok": True, "result": result}


def _iter_calibration_procs() -> list[Any]:
    found = []
    try:
        import psutil

        for p in psutil.process_iter(["pid", "cmdline"]):
            try:
                cmdline = " ".join(p.info.get("cmdline") or ()).lower()
            except Exception:
                continue
            if "calibrate_roi" in cmdline:
                found.append(p)
    except Exception:
        pass
    return found


def calibration_running() -> bool:
    proc = _CALIBRATION_PROC
    try:
        if proc is not None and proc.poll() is None:
            return True
    except Exception:
        pass
    return bool(_iter_calibration_procs())


def start_calibration(target: str = "") -> dict[str, Any]:
    global _CALIBRATION_PROC
    if calibration_running():
        return {"ok": True, "running": True, "message": f"校准窗口已在屏幕上：{CALIBRATION_HINT}"}
    command = [sys.executable, "-m", "hpc_operator.viewport.calibrate_roi"]
    if target:
        command += ["--target", str(target)]
    popen_kwargs: dict[str, Any] = {"cwd": str(state.ROOT)}
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            log_dir = state.ROOT / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            popen_kwargs["stdout"] = open(str(log_dir / "calibrate_roi.log"), "ab", buffering=0)
            popen_kwargs["stderr"] = subprocess.STDOUT
        except Exception:
            popen_kwargs["stdout"] = subprocess.DEVNULL
            popen_kwargs["stderr"] = subprocess.DEVNULL
    try:
        _CALIBRATION_PROC = subprocess.Popen(command, **popen_kwargs)
    except Exception as exc:
        state.log("WARN", f"启动校准窗口失败：{exc}")
        return {"ok": False, "error": f"启动校准工具失败：{exc}"}
    state.log("SYS", f"已启动校准窗口：{CALIBRATION_HINT}")
    return {"ok": True, "running": True, "message": f"校准窗口已启动：{CALIBRATION_HINT}"}


def stop_calibration() -> dict[str, Any]:
    global _CALIBRATION_PROC
    proc, _CALIBRATION_PROC = _CALIBRATION_PROC, None
    targets = []
    seen_pids: set[int] = set()
    try:
        import psutil
    except Exception:
        psutil = None

    if proc is not None:
        try:
            if proc.poll() is None:
                if psutil is not None:
                    try:
                        parent = psutil.Process(proc.pid)
                        for ch in parent.children(recursive=True):
                            if ch.pid not in seen_pids:
                                seen_pids.add(ch.pid)
                                targets.append(ch)
                        if parent.pid not in seen_pids:
                            seen_pids.add(parent.pid)
                            targets.append(parent)
                    except Exception:
                        proc.terminate()
                else:
                    proc.terminate()
        except Exception as exc:
            return {"ok": False, "error": f"关闭校准工具失败：{exc}"}

    for p in _iter_calibration_procs():
        if p.pid not in seen_pids:
            seen_pids.add(p.pid)
            targets.append(p)

    if not targets:
        return {"ok": True, "running": False, "message": "校准窗口未在运行"}
    for p in targets:
        try:
            p.terminate()
        except Exception:
            pass
    if psutil is not None:
        try:
            _, alive = psutil.wait_procs(targets, timeout=1.5)
            for p in alive:
                try:
                    p.kill()
                except Exception:
                    pass
        except Exception:
            pass
    return {"ok": True, "running": False, "message": "已关闭校准窗口"}


def api_calibrate(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    if sys.platform != "win32":
        return {"ok": False, "error": "盒子区域校准仅支持 Windows。"}
    body = body or {}
    if str(body.get("action") or "").strip().lower() in ("close", "stop"):
        return stop_calibration()
    from . import arena

    with state.CTRL.lock:
        if (arena.is_arena_busy() or state.CTRL.starting
                or state.CTRL.automation_thread is not None or state.CTRL.advisor is not None):
            return {"ok": False, "error": "请停止当前运行再校准。"}
        result = start_calibration(str(body.get("target") or ""))
    if not result.get("ok"):
        return result
    return {"ok": True, "message": result.get("message", "")}
