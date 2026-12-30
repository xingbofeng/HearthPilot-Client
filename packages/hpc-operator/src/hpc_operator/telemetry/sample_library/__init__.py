# -*- coding: utf-8 -*-
"""Non-blocking, zero-leak passive capture facade for all 3 decision channels:
1. HearthPilot (`hearthpilot` / `hearthpilot:*` — both automated evaluation & `ReadOnlyAdvisor`)
2. NetEase HSBox (`hsbox` — both DOM 9222 and pure Vision/Paddle OCR)
3. Open SDK & Built-in Rule Strategies (`rule:*`, `ext:*`, `http:*` — both `FSM_action` & `SdkReadOnlyAdvisor`)

Every capture hook is wrapped in `try/except` isolation so telemetry NEVER interferes with
live game decision-making or raises into the actuator loop.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Optional

from .importer import find_create_game_offsets, import_power_log_file
from .opponent_observer import OpponentActionObserver
from .redaction import SampleRedactor, verify_text_redacted
from .snapshot import (
    CLASS_LABELS_ZH,
    build_snapshot_from_observation,
    build_snapshot_from_state,
    infer_archetype_from_seen_cards,
    resolve_hero_class,
    sanitize_json_primitives,
)
from .store import (
    ATTRIBUTION_LABELS,
    CHANNEL_LABELS,
    MAX_STEP_BYTES,
    MAX_STEPS_PER_MATCH,
    SampleLibraryStore,
    get_sample_library,
    iter_archived_steps,
)


def _extract_observed_names(state: Any) -> list[str]:
    names: list[str] = []
    if state is None:
        return names
    box_ctx = getattr(state, "box_context", None)
    if isinstance(box_ctx, dict):
        for k in ("my_btag", "oppo_btag", "btag"):
            v = box_ctx.get(k)
            if v:
                names.append(str(v))
    return names


def record_pilot_step(
    *,
    state: Any,
    strategy_key: str,
    deck_name: str = "",
    deck_code: str = "",
    model_name: str = "",
    source_mode: str = "auto",
    phase: str = "MAIN_ACTION",
    action_type: str = "",
    action_text: str = "",
    plan_line: str = "",
    winrate: Optional[float] = None,
    lethal: bool = False,
    latency_ms: Optional[float] = None,
    candidates: Optional[list[dict[str, Any]]] = None,
    played_card_id: str = "",
    dedup_token: Any = None,
    session_key: str = "",
    store: Optional[SampleLibraryStore] = None,
) -> Optional[str]:
    """Fail-safe passive capture hook for `HearthPilotPlanner` (mulligan, choose, advise, rewind)."""
    try:
        lib = store or get_sample_library()
        board_snap, own_c, opp_c = build_snapshot_from_state(state)
        gen = int(getattr(state, "game_generation", 0) or 0)
        turn = int(getattr(state, "game_num_turns_in_play", 0) or 0)
        eff_session = session_key or f"{source_mode}:gen-{gen}"
        label = f"HearthPilot · {deck_name}" if deck_name else (strategy_key or "HearthPilot")
        return lib.append_step(
            session_key=eff_session,
            channel="hearthpilot",
            source_mode=source_mode,
            strategy_key=strategy_key,
            strategy_label=label,
            model_name=model_name,
            my_deck_name=deck_name,
            my_deck_code=deck_code,
            turn=turn,
            phase=phase,
            action_type=action_type,
            action_text=action_text,
            raw_instruction=action_text,
            plan_line=plan_line,
            winrate=winrate,
            winrate_scale="pct",
            lethal=lethal,
            latency_ms=latency_ms,
            candidates=candidates,
            board_snapshot=board_snap,
            own_seen_cards=own_c,
            opp_seen_cards=opp_c,
            played_card_id=played_card_id,
            dedup_token=dedup_token,
            observed_names=_extract_observed_names(state),
        )
    except Exception:
        return None


def record_sdk_step(
    *,
    obs: Any,
    trace: Any,
    strategy_key: str,
    deck_name: str = "",
    deck_code: str = "",
    source_mode: str = "auto",
    session_key: str = "",
    store: Optional[SampleLibraryStore] = None,
) -> Optional[str]:
    """Fail-safe passive capture hook for `ProtocolEngineBridge` (`rule:*`, `ext:*`, `http:*`)."""
    try:
        lib = store or get_sample_library()
        board_snap, own_c, opp_c = build_snapshot_from_observation(obs)
        match_id_hint = str(getattr(obs, "match_id", "") or "gen-0")
        eff_session = session_key or f"{source_mode}:{match_id_hint}"
        act = getattr(trace, "action", None)
        act_type = str(getattr(act, "type", "") or "")
        act_summary = act.summary() if hasattr(act, "summary") else str(act or "")
        reason = str(getattr(trace, "reason", "") or "").strip()
        cands_out: list[dict[str, Any]] = []
        for c in (getattr(trace, "candidates", None) or ())[:5]:
            c_act = getattr(c, "action", None)
            c_sum = c_act.summary() if hasattr(c_act, "summary") else str(c_act or "")
            raw_sc = getattr(c, "score", None)
            sc_pct = None
            if raw_sc is not None:
                try:
                    sv = float(raw_sc)
                    sc_pct = round(max(0.0, min(100.0, sv * 100.0)), 2) if 0.0 <= sv <= 1.0 else round(sv, 2)
                except (TypeError, ValueError):
                    sc_pct = None
            cands_out.append({
                "action": c_sum[:160],
                "winrate": sc_pct,
                "note": str(getattr(c, "note", "") or "")[:120],
            })
        played_cid = ""
        if act_type == "PLAY_CARD":
            src_ref = getattr(act, "source", None)
            played_cid = str(getattr(src_ref, "card_id", "") or "")
        rev = getattr(obs, "log_revision", None)
        raw_wr = getattr(trace, "winrate", None)
        wr_scale = "ratio"
        if raw_wr is not None:
            try:
                if float(raw_wr) > 1.0:
                    wr_scale = "pct"
            except (TypeError, ValueError):
                pass
        return lib.append_step(
            session_key=eff_session,
            channel="sdk",
            source_mode=source_mode,
            strategy_key=strategy_key,
            strategy_label=deck_name or strategy_key,
            model_name=str(getattr(trace, "provider_id", "") or strategy_key),
            my_deck_name=deck_name,
            my_deck_code=deck_code,
            turn=int(getattr(obs, "turn", 0) or 0),
            phase=str(getattr(obs, "phase", "MAIN_ACTION") or "MAIN_ACTION"),
            action_type=act_type,
            action_text=act_summary,
            raw_instruction=act_summary,
            plan_line=reason,
            winrate=raw_wr,
            winrate_scale=wr_scale,
            latency_ms=getattr(trace, "latency_ms", None),
            candidates=cands_out,
            board_snapshot=board_snap,
            own_seen_cards=own_c,
            opp_seen_cards=opp_c,
            played_card_id=played_cid,
            dedup_token=(rev, act_summary),
        )
    except Exception:
        return None


def record_box_step(
    *,
    state: Any,
    proposed: Any = None,
    adapted: Any = None,
    phase: str = "MAIN_ACTION",
    action_text_override: str = "",
    raw_text_override: str = "",
    box_mode: str = "dom",
    quality_tag: str = "",
    session_key: str = "",
    store: Optional[SampleLibraryStore] = None,
) -> Optional[str]:
    """Fail-safe passive capture hook for NetEase HSBox (DOM 9222 & Vision/Paddle OCR)."""
    try:
        lib = store or get_sample_library()
        board_snap, own_c, opp_c = build_snapshot_from_state(state)
        gen = int(getattr(state, "game_generation", 0) or 0)
        turn = int(getattr(state, "game_num_turns_in_play", 0) or 0)
        rev = int(getattr(state, "log_revision", 0) or 0)
        eff_session = session_key or f"auto:gen-{gen}"

        box_ctx = getattr(state, "box_context", None)
        win_rate = None
        deck_name = ""
        if isinstance(box_ctx, dict):
            if box_ctx.get("win_rate") is not None:
                win_rate = box_ctx.get("win_rate")
            deck_name = str(box_ctx.get("deck_name") or "").strip()

        act_kind = getattr(proposed, "action", None)
        act_type = str(getattr(act_kind, "value", act_kind) or phase)
        norm_inst = action_text_override or str(
            getattr(adapted, "description", "")
            or getattr(proposed, "normalized_instruction", "")
            or ""
        )
        raw_inst = raw_text_override or str(getattr(proposed, "raw_instruction", "") or norm_inst)

        played_cid = ""
        src_eid = getattr(adapted, "source_entity_id", None)
        if src_eid is not None and act_type.lower() == "play_card":
            for c in getattr(state, "my_hand_cards", None) or ():
                if str(getattr(c, "entity_id", "")) == str(src_eid):
                    played_cid = str(getattr(c, "card_id", "") or "")
                    break

        mode_badge = "DOM 直读" if box_mode == "dom" else "OCR 视觉"
        return lib.append_step(
            session_key=eff_session,
            channel="hsbox",
            source_mode="auto",
            strategy_key="hsbox",
            strategy_label=f"炉石盒子 ({mode_badge})",
            model_name=f"HSBox-{box_mode.upper()}",
            my_deck_name=deck_name,
            turn=turn,
            phase=phase,
            action_type=act_type,
            action_text=norm_inst,
            raw_instruction=raw_inst,
            winrate=win_rate,
            winrate_scale="pct",
            board_snapshot=board_snap,
            own_seen_cards=own_c,
            opp_seen_cards=opp_c,
            played_card_id=played_cid,
            quality_tag=quality_tag,
            dedup_token=(rev, norm_inst),
            observed_names=_extract_observed_names(state),
        )
    except Exception:
        return None


def record_opponent_step(
    *,
    event: dict[str, Any],
    source_mode: str = "auto",
    store: Optional[SampleLibraryStore] = None,
) -> Optional[str]:
    """Fail-safe passive capture hook appending an opponent-turn replay step into the active match."""
    try:
        lib = store or get_sample_library()
        return lib.append_step(
            session_key="",
            channel="opponent",
            source_mode=source_mode,
            turn=int(event.get("turn") or 0),
            phase="OPP_ACTION",
            action_type=str(event.get("action_type") or "OPP_PLAY_CARD"),
            action_text=str(event.get("action_text") or ""),
            raw_instruction=str(event.get("action_text") or ""),
            plan_line="对手回合动作（Power.log 自动记录）",
            winrate=None,
            board_snapshot=event.get("board_snap") or {},
            own_seen_cards=event.get("own_seen") or (),
            opp_seen_cards=event.get("opp_seen") or (),
            played_card_id=str(event.get("played_cid") or ""),
            extra=event.get("extra") if isinstance(event.get("extra"), dict) else {"actor": "opponent"},
            require_active=True,
        )
    except Exception:
        return None


def record_live_anomaly(
    kind: str,
    detail: str,
    *,
    turn: int = 0,
    quality_tag: str = "",
    source_mode: str = "",
    store: Optional[SampleLibraryStore] = None,
) -> None:
    try:
        (store or get_sample_library()).record_anomaly(
            kind=kind,
            detail=detail,
            turn=turn,
            quality_tag=quality_tag,
            source_mode=source_mode,
        )
    except Exception:
        pass


def note_live_concede(
    reason: str = "",
    *,
    source_mode: str = "",
    store: Optional[SampleLibraryStore] = None,
) -> None:
    try:
        (store or get_sample_library()).note_concede(reason, source_mode=source_mode)
    except Exception:
        pass


def finalize_live_match(
    *,
    won: Optional[bool] = None,
    result: str = "UNKNOWN",
    conceded: bool = False,
    game_mode: str = "",
    source_mode: str = "",
    session_key: str = "",
    log_state: Any = None,
    store: Optional[SampleLibraryStore] = None,
) -> Optional[dict[str, Any]]:
    """Fail-safe finalize hook extracting final graveyard/revealed cards & player names from `LogState`."""
    try:
        own_extra: list[str] = []
        opp_extra: list[str] = []
        obs_names: list[str] = []
        if log_state is not None:
            for p_name in (getattr(log_state, "player_names", None) or {}).values():
                if p_name:
                    obs_names.append(str(p_name))
            for n in (getattr(log_state, "my_name", ""), getattr(log_state, "oppo_name", "")):
                if n:
                    obs_names.append(str(n))
            my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
            opp_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
            for ent in (getattr(log_state, "entity_dict", None) or {}).values():
                cid = str(getattr(ent, "card_id", "") or "").strip()
                if not cid or cid in ("GAME_005", "COIN"):
                    continue
                ctype = str(ent.query_tag("CARDTYPE") if hasattr(ent, "query_tag") else "").upper()
                if ctype in ("HERO", "HERO_POWER", "ENCHANTMENT", "GAME", "PLAYER"):
                    continue
                ctrl = str(ent.query_tag("CONTROLLER") if hasattr(ent, "query_tag") else "")
                if ctrl and ctrl == my_pid:
                    own_extra.append(cid)
                elif ctrl and ctrl == opp_pid:
                    opp_extra.append(cid)
        return (store or get_sample_library()).finalize_active_match(
            result=result,
            won=won,
            conceded=conceded,
            game_mode=game_mode,
            source_mode=source_mode,
            session_key=session_key,
            extra_own_cards=own_extra,
            extra_opp_cards=opp_extra,
            observed_names=obs_names,
        )
    except Exception:
        return None


__all__ = [
    "ATTRIBUTION_LABELS",
    "CHANNEL_LABELS",
    "CLASS_LABELS_ZH",
    "MAX_STEPS_PER_MATCH",
    "MAX_STEP_BYTES",
    "OpponentActionObserver",
    "SampleLibraryStore",
    "SampleRedactor",
    "build_snapshot_from_observation",
    "build_snapshot_from_state",
    "finalize_live_match",
    "find_create_game_offsets",
    "get_sample_library",
    "import_power_log_file",
    "infer_archetype_from_seen_cards",
    "iter_archived_steps",
    "note_live_concede",
    "record_box_step",
    "record_live_anomaly",
    "record_opponent_step",
    "record_pilot_step",
    "record_sdk_step",
    "resolve_hero_class",
    "sanitize_json_primitives",
    "verify_text_redacted",
]
