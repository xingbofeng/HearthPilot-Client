# -*- coding: utf-8 -*-
"""Auto-concede & surrender-rules helpers extracted from FSM_action."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path


def ai_win_rate_regions(fsm) -> tuple:
    config = fsm.recommendation_config
    if config is None:
        return fsm._AI_WIN_RATE_REGIONS
    main = getattr(config, "ai_win_rate_roi", None)
    wide = getattr(config, "ai_win_rate_wide_roi", None)
    if main is None and wide is None:
        return fsm._AI_WIN_RATE_REGIONS
    try:
        regions = list(fsm._AI_WIN_RATE_REGIONS)
        if main is not None:
            regions[0] = tuple(int(v) for v in main)
        if wide is not None:
            regions[1] = tuple(int(v) for v in wide)
        return tuple(regions)
    except (TypeError, ValueError):
        return fsm._AI_WIN_RATE_REGIONS


def concede_detection_state(fsm) -> dict:
    cfg = fsm._load_concede_config()
    rate = fsm._concede_last_rate
    uses_box = True
    uses_box_fn = getattr(fsm, "effective_uses_box_ai", None) or getattr(fsm, "uses_box_ai", None)
    if callable(uses_box_fn):
        try:
            uses_box = bool(uses_box_fn())
        except Exception:
            uses_box = True
    if not uses_box:
        engine_reader = getattr(fsm, "decision_engine_win_rate", None)
        if callable(engine_reader):
            try:
                pilot_rate = engine_reader()
                if pilot_rate is not None:
                    rate = float(pilot_rate)
            except Exception:
                pass
    return {
        "enabled": bool(cfg["enabled"]),
        "threshold": float(cfg["threshold"]),
        "rounds": int(cfg["rounds"]),
        "rate": rate,
        "streak": int(fsm._concede_streak),
        "checked_turn": fsm._concede_last_check,
        "triggered": bool(fsm._concede_triggered),
    }


def load_concede_config(fsm) -> dict:
    try:
        from hpc_operator.perception import config as _cfg
        p = Path(_cfg.CONFIG_PATH)
        ac = json.loads(p.read_text(encoding="utf-8")).get("auto_concede") or {}
        return {
            "enabled": bool(ac.get("enabled", fsm.DEFAULT_AUTO_CONCEDE["enabled"])),
            "threshold": float(ac.get("threshold", fsm.DEFAULT_AUTO_CONCEDE["threshold"])),
            "rounds": max(1, int(ac.get("rounds", fsm.DEFAULT_AUTO_CONCEDE["rounds"]))),
        }
    except Exception:
        return dict(fsm.DEFAULT_AUTO_CONCEDE)


def load_surrender_config(fsm) -> dict:
    try:
        from hpc_operator.perception import config as _cfg
        path = Path(_cfg.CONFIG_PATH)
        raw = json.loads(path.read_text(encoding="utf-8")).get("auto_surrender")
        if not isinstance(raw, dict):
            return dict(fsm.DEFAULT_AUTO_SURRENDER)
        return raw
    except Exception:
        return dict(fsm.DEFAULT_AUTO_SURRENDER)


def maybe_surrender_by_rules(fsm):
    if fsm.quitting_flag or fsm._concede_triggered:
        return None
    cfg = fsm._load_surrender_config()
    if not cfg.get("enabled"):
        return None

    info = fsm._name_match_result
    if isinstance(info, dict) and info.get("matched") is False:
        key = (fsm.log_state.game_generation, "name_mismatch")
        if fsm._NAME_MISMATCH_SURRENDER_WARNED != key:
            fsm._NAME_MISMATCH_SURRENDER_WARNED = key
            fsm.manual_controller.output(
                "[SYS] 卡组识别投降：用户 ID 与日志玩家名不匹配，无法可靠区分敌我，本局暂停判定（胜率投降不受影响）。"
            )
        return None

    hit = fsm.surrender_rules.engine.check(cfg, fsm.log_state)
    if hit is None:
        return None
    details = "；".join(hit.get("evidence") or [])
    fsm.manual_controller.output(
        f"[SYS] 识别为对方卡组「{hit['name']}」→ 投降" + (f"（{details}）" if details else "")
    )
    return hit


def surrender_rule_state(fsm) -> dict:
    cfg = fsm._load_surrender_config()
    try:
        state = fsm.surrender_rules.engine.status(fsm.log_state)
    except Exception as exc:
        state = {"error": str(exc), "decks": []}
    return {"config": cfg, "state": state}


def read_box_dom_ai_win_rate(fsm):
    reader = fsm._box_dom_dom_reader
    if reader is None:
        return None
    getter = getattr(reader, "read_ai_win_rate", None)
    if not callable(getter):
        return None
    try:
        value = getter()
    except Exception:
        return None
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or not 0.0 <= number <= 100.0:
        return None
    return number


def read_ai_win_rate(fsm):
    # 优先读取解耦推理引擎（HearthPilot）实时预测的神经网络胜率 [0, 100]
    engine_reader = getattr(fsm, "decision_engine_win_rate", None)
    if callable(engine_reader):
        try:
            pilot_rate = engine_reader()
            if pilot_rate is not None:
                return float(pilot_rate)
        except Exception:
            pass
    rate = fsm._read_box_dom_ai_win_rate()
    if rate is not None:
        return rate
    if not fsm._box_dom_ocr_fallback:
        return None
    # Windows 盒子 DOM 模式下若 PaddleOCR 尚未冷启动加载，跳过胜率 OCR 兜底，
    # 避免因为某帧 DOM 未返回胜率而同步卡死当前出牌回合 35-45s 导致烧绳。
    if (
        getattr(fsm, "_box_dom_dom_only", False)
        and getattr(fsm, "_box_dom_dom_reader", None) is not None
    ):
        try:
            from hpc_operator.actuator.fsm_runtime import ocr_probes
            if ocr_probes.ocr_backend_is_cold_paddle(fsm):
                return None
        except Exception:
            pass
    for index, box in enumerate(fsm._ai_win_rate_regions()):
        img = fsm._grab_region(box, fsm._AI_WIN_RATE_SCALE)
        if img is None:
            continue
        try:
            evidence = fsm.mulligan_reader.backend.recognize(
                img, f"winrate-{index}-{time.time():.3f}", "winrate"
            )
        except Exception:
            continue
        joined = " ".join(line.text for line in evidence.lines).lower()
        if "计算异常" in joined or "error:" in joined:
            return None
        for line in evidence.lines:
            cleaned = "".join(line.text.split())
            if cleaned in {"0%", "25%", "50%", "75%", "100%"}:
                continue
            m = re.search(r"(\d+(?:\.\d+)?)\s*%", line.text)
            if m:
                value = float(m.group(1))
                if 0.0 <= value <= 100.0:
                    return value
    return None


def strategy_concede_reason(fsm, snapshot):
    try:
        strategy = fsm.deck_strategy()
    except Exception:
        strategy = None
    hook = getattr(strategy, "should_concede", None) if strategy is not None else None
    if callable(hook):
        try:
            reason = hook(snapshot)
            if reason:
                return str(reason)
        except Exception:
            pass
    return None


def concede_guard_reason(fsm, snapshot):
    try:
        strategy = fsm.deck_strategy()
    except Exception:
        strategy = None
    hook = getattr(strategy, "concede_guard_reason", None) if strategy is not None else None
    if callable(hook):
        try:
            reason = hook(snapshot)
            if reason:
                return str(reason)
        except Exception:
            pass
    if getattr(snapshot, "cthun_quadruple", False):
        return "克苏恩已解锁四倍，暂停盒子胜率投降"
    return None


def _sample_box_win_rate_passive(fsm, turn: int) -> None:
    """Populate `fsm._concede_last_rate` for overlay/dashboard display even when auto-concede is OFF."""
    if turn <= 0:
        return
    now = time.monotonic()
    last_turn = getattr(fsm, "_passive_winrate_turn", None)
    last_at = float(getattr(fsm, "_passive_winrate_at", 0.0) or 0.0)
    if last_turn == turn and fsm._concede_last_rate is not None and (now - last_at) < 4.0:
        return
    if (now - last_at) < 2.5:
        return
    fsm._passive_winrate_at = now
    try:
        rate = fsm.read_ai_win_rate()
    except Exception:
        rate = None
    if rate is not None:
        fsm._concede_last_rate = rate
        fsm._concede_last_check = turn
        fsm._passive_winrate_turn = turn


def maybe_concede(fsm, snapshot) -> bool:
    if fsm._concede_triggered:
        return False
    turn = getattr(snapshot, "game_num_turns_in_play", 0)
    uses_box = True
    uses_box_fn = getattr(fsm, "effective_uses_box_ai", None) or getattr(fsm, "uses_box_ai", None)
    if callable(uses_box_fn):
        try:
            uses_box = bool(uses_box_fn())
        except Exception:
            uses_box = True
    cfg = fsm._load_concede_config()
    if not cfg["enabled"]:
        if uses_box:
            _sample_box_win_rate_passive(fsm, turn)
        else:
            engine_reader = getattr(fsm, "decision_engine_win_rate", None)
            if callable(engine_reader):
                try:
                    pilot_rate = engine_reader()
                    if pilot_rate is not None:
                        fsm._concede_last_rate = float(pilot_rate)
                        if turn > 0:
                            fsm._concede_last_check = turn
                except Exception:
                    pass
        return False
    if turn == fsm._concede_last_turn:
        return False
    guard = fsm._concede_guard_reason(snapshot)
    if guard:
        fsm._concede_last_turn = turn
        fsm._concede_streak = 0
        fsm.manual_controller.output(f"[SYS] 早停阈值检测：{guard}。")
        return False
    if not uses_box:
        turn_reader = getattr(fsm, "decision_engine_win_rate_for_turn", None)
        rate = turn_reader(turn) if callable(turn_reader) else fsm.read_ai_win_rate()
        if rate is None:
            # Local decision engine computes winrate inside RecommendationFlow.run_player_turn_step();
            # wait transparently without sleeping or marking `turn` checked yet.
            return False
    else:
        rate = None
        for attempt in range(1, fsm._CONCEDE_MAX_ATTEMPTS + 1):
            rate = fsm.read_ai_win_rate()
            if rate is not None:
                break
            if attempt < fsm._CONCEDE_MAX_ATTEMPTS:
                fsm.manual_controller.output(
                    f"[SYS] 早停阈值检测：AI胜率未读到（第 {attempt}/{fsm._CONCEDE_MAX_ATTEMPTS} 次），"
                    f"{fsm._CONCEDE_RETRY_WAIT:.1f}s 后重试……"
                )
                time.sleep(fsm._CONCEDE_RETRY_WAIT)
    fsm._concede_last_turn = turn
    fsm._concede_last_rate = rate
    fsm._concede_last_check = turn
    if rate is None:
        fsm.manual_controller.output(
            f"[SYS] 早停阈值检测：本回合（第 {turn} 回合）AI胜率读取失败，"
            f"已重试 {fsm._CONCEDE_MAX_ATTEMPTS} 次，跳过本次检测。"
        )
        if fsm._concede_streak:
            fsm.manual_controller.output("[SYS] 早停阈值检测：连续计数清零。")
        fsm._concede_streak = 0
        return False
    if rate < cfg["threshold"]:
        fsm._concede_streak += 1
        fsm.manual_controller.output(
            f"[SYS] 早停阈值检测：AI胜率 {rate:.1f}%（阈值 {cfg['threshold']:.0f}%，连续低于 {fsm._concede_streak} 回合）"
        )
        if fsm._concede_streak >= cfg["rounds"]:
            fsm._concede_triggered = True
            return True
    else:
        fsm._concede_streak = 0
        fsm.manual_controller.output(
            f"[SYS] 早停阈值检测：AI胜率 {rate:.1f}%（阈值 {cfg['threshold']:.0f}%，未低于阈值，连续计数清零）"
        )
    return False


def do_concede(fsm, reason=None) -> None:
    fsm.concede_count += 1
    try:
        from hpc_operator.telemetry import cumulative_stats
        cumulative_stats.record_concede()
    except Exception:
        pass
    try:
        from hpc_operator.telemetry.sample_library import note_live_concede
        note_live_concede(str(reason or "持续低胜率"))
    except Exception:
        pass
    fsm.manual_controller.output(f"[SYS] {reason or '持续低胜率'}，开始自动认输……")
    try:
        with fsm.click.hearthstone_action_session():
            fsm.click.click_setting()
            time.sleep(1.0)
            fsm.click.click_concede()
        time.sleep(1.0)
    except Exception as exc:
        fsm.manual_controller.output(f"[SYS] 自动认输点击失败：{exc}")
