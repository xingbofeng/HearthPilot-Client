# -*- coding: utf-8 -*-
"""Bounded-memory streaming offline `Power.log` (+ `Decks.log`) match importer.

Memory Safety Design:
1. Binary chunk scan (`256 KB` buffer) locates `CREATE_GAME` byte offsets in $O(1)$ RAM
   even on multi-hundred-MB `Power.log` files, selecting only the latest `max_games`.
2. Each selected game slice is streamed line-by-line through a fresh `LogState`, writing
   each pre-action board snapshot directly to disk staging (`ActiveMatchBuffer`) and
   discarding `LogState` immediately when the game ends.
3.Deterministic SHA-1 `content_hash` prevents duplicate archives when re-importing the
   same `Power.log`.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import stat as _stat
import time
from typing import Any, Optional

from hpc_operator.actuator.constants.constants import (
    LOG_LINE_BLOCK_START,
    LOG_LINE_BLOCK_START_TRIGGER,
)
from hpc_operator.core.adapters.legacy.card_queries import card_name
from hpc_operator.perception import log_op
from hpc_operator.perception.log_state import CardEntity, LogState, update_state
from hpc_operator.perception.power_log import CREATE_GAME_MARKER, find_latest_power_log
from hpc_operator.perception.strategy import StrategyState

from .opponent_observer import OpponentActionObserver
from .snapshot import build_snapshot_from_state
from .store import (
    MAX_STEPS_PER_MATCH,
    MAX_TRACKED_CARDS_PER_SIDE,
    ActiveMatchBuffer,
    SampleLibraryStore,
    _make_match_id,
    get_sample_library,
)

_RE_TARGET_ID = re.compile(r"\bTarget=\[.*?\bid=(\d+)\b|\bTarget=(\d+)\b")
_RE_SEND_CHOSEN_ENTITY = re.compile(
    r"GameState\.SendChoices\(\)\s*-\s*m_chosenEntities\[\d+\]=\[.*?\bcardId=([^\s\]]*)"
)
_RE_LOG_WALL_TIME_BYTES = re.compile(rb"^[DWI]\s+(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?")
_MAX_IMPORT_LOG_BYTES = 1024 * 1024 * 1024  # 1 GiB safety ceiling


def _parse_tod_bytes(raw_line: bytes) -> Optional[float]:
    m = _RE_LOG_WALL_TIME_BYTES.match(raw_line)
    if not m:
        return None
    hh = int(m.group(1))
    mm = int(m.group(2))
    ss = int(m.group(3))
    frac_b = m.group(4)
    frac = float(f"0.{frac_b.decode('ascii', errors='ignore')[:6]}") if frac_b else 0.0
    if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
        return None
    return hh * 3600.0 + mm * 60.0 + ss + frac


def _probe_game_slices_metadata(
    log_path: Path,
    ranges: list[tuple[int, int]],
    file_mtime: float,
) -> list[tuple[str, float, float, bool]]:
    """Fast binary scan computing `(content_hash, start_ts, end_ts, has_wall_clock)` per slice."""
    raw_probes: list[tuple[str, Optional[float], Optional[float]]] = []
    with log_path.open("rb") as fh:
        for start_off, end_off in ranges:
            fh.seek(start_off)
            remaining = max(0, end_off - start_off)
            hasher = hashlib.sha1()
            first_tod: Optional[float] = None
            last_tod: Optional[float] = None
            while remaining > 0:
                raw_line = fh.readline(min(65536, remaining))
                if not raw_line:
                    break
                remaining -= len(raw_line)
                hasher.update(raw_line[:256])
                tod = _parse_tod_bytes(raw_line)
                if tod is not None:
                    if first_tod is None:
                        first_tod = tod
                    last_tod = tod
            raw_probes.append((hasher.hexdigest(), first_tod, last_tod))

    total = len(raw_probes)
    resolved_rev: list[tuple[str, float, float, bool]] = []
    anchor_ts = float(file_mtime)
    for rev_idx, (chash, first_tod, last_tod) in enumerate(reversed(raw_probes)):
        idx = total - 1 - rev_idx
        if first_tod is not None and last_tod is not None:
            dt_anchor = datetime.fromtimestamp(anchor_ts)
            midnight_ts = datetime(dt_anchor.year, dt_anchor.month, dt_anchor.day).timestamp()
            end_ts = midnight_ts + last_tod
            while end_ts > anchor_ts + 120.0:
                end_ts -= 86400.0
            dur = (last_tod - first_tod) if last_tod >= first_tod else (last_tod + 86400.0 - first_tod)
            dur = max(1.0, min(7200.0, dur))
            start_ts = end_ts - dur
            anchor_ts = start_ts
            resolved_rev.append((chash, start_ts, end_ts, True))
        else:
            fallback_start = file_mtime - max(0, (total - 1 - idx) * 420)
            anchor_ts = fallback_start
            resolved_rev.append((chash, fallback_start, fallback_start, False))
    resolved_rev.reverse()
    return resolved_rev


def _safe_zh(cid: str) -> str:
    s = str(cid or "").strip()
    if not s:
        return ""
    try:
        return str(card_name(s) or s)[:80]
    except Exception:
        return s[:80]


def find_create_game_offsets(log_path: Path, *, max_games: int = 20) -> list[tuple[int, int]]:
    """Scan `log_path` in 256 KB binary chunks and return `(start_offset, end_offset)` of the latest `max_games`."""
    size = log_path.stat().st_size
    if size <= 0:
        return []
    marker = CREATE_GAME_MARKER
    chunk_size = 262_144
    overlap = len(marker) + 128
    offsets: list[int] = []

    with log_path.open("rb") as fh:
        pos = 0
        while pos < size:
            fh.seek(pos)
            buf = fh.read(chunk_size + overlap)
            if not buf:
                break
            search_from = 0
            while True:
                idx = buf.find(marker, search_from)
                if idx < 0 or (pos + idx) >= size:
                    break
                # Align back to start of line
                line_start_in_buf = buf.rfind(b"\n", 0, idx)
                abs_line_start = pos + (line_start_in_buf + 1 if line_start_in_buf >= 0 else 0)
                if not offsets or abs_line_start > offsets[-1]:
                    offsets.append(abs_line_start)
                search_from = idx + len(marker)
            pos += chunk_size

    if not offsets:
        return []

    ranges: list[tuple[int, int]] = []
    for i, start_off in enumerate(offsets):
        end_off = offsets[i + 1] if (i + 1) < len(offsets) else size
        ranges.append((start_off, end_off))

    cap = max(1, min(100, int(max_games or 20)))
    return ranges[-cap:]


def _resolve_active_power_log_path(log_path: str | Path | None = None) -> tuple[Optional[Path], bool]:
    """Resolve explicit or live active `Power.log` path; returns `(resolved_path, is_explicit)`."""
    if log_path is not None and str(log_path).strip():
        cand = Path(str(log_path)).expanduser()
        if cand.is_dir():
            return find_latest_power_log(cand), True
        if cand.is_file():
            return cand.resolve(), True
        return None, True

    # Keep unit tests strictly isolated from host `/Applications/Hearthstone/Logs` unless explicit path given
    if "PYTEST_CURRENT_TEST" in os.environ:
        return None, False

    try:
        from hpc_operator.perception import config as cfg_mod

        raw_root = str(getattr(cfg_mod, "HEARTHSTONE_LOG_ROOT", "") or "").strip()
        if not raw_root:
            raw_root = str((cfg_mod.load_config() or {}).get("log_root") or "").strip()
        if raw_root:
            return find_latest_power_log(raw_root), False
    except Exception:
        pass
    return None, False


def find_last_create_game_offset(
    log_path: Path,
    *,
    max_scan_bytes: int = 16 * 1024 * 1024,
) -> Optional[tuple[int, int, str]]:
    """Scan backward from EOF in 256 KB chunks to locate the latest `CREATE_GAME` in O(1) I/O."""
    try:
        st_info = log_path.stat()
        if not _stat.S_ISREG(st_info.st_mode) or st_info.st_size <= 0:
            return None
        size = st_info.st_size
    except OSError:
        return None

    marker = CREATE_GAME_MARKER
    chunk_size = 262_144
    overlap = len(marker) + 256
    min_pos = max(0, size - max(chunk_size, int(max_scan_bytes)))

    with log_path.open("rb") as fh:
        cursor_end = size
        while cursor_end > min_pos:
            read_start = max(min_pos, cursor_end - chunk_size)
            read_len = min(size - read_start, (cursor_end - read_start) + overlap)
            fh.seek(read_start)
            buf = fh.read(read_len)
            if not buf:
                break
            idx = buf.rfind(marker)
            if idx >= 0 and (read_start + idx) < size:
                line_start_in_buf = buf.rfind(b"\n", 0, idx)
                if line_start_in_buf >= 0:
                    abs_start = read_start + line_start_in_buf + 1
                elif read_start > 0:
                    # Step back slightly to align cleanly to line boundary
                    back_pos = max(0, read_start + idx - 256)
                    fh.seek(back_pos)
                    pre = fh.read((read_start + idx) - back_pos)
                    nl = pre.rfind(b"\n")
                    abs_start = (back_pos + nl + 1) if nl >= 0 else back_pos
                else:
                    abs_start = 0
                fh.seek(abs_start)
                header_line = fh.readline(256).rstrip(b"\r\n")
                sig = hashlib.sha1(
                    f"{log_path.name}:{abs_start}:".encode("utf-8") + header_line
                ).hexdigest()[:20]
                return abs_start, size, sig
            if read_start <= min_pos:
                break
            cursor_end = read_start
    return None


def probe_ongoing_game_sig(log_path: str | Path | None = None) -> str:
    """Fast `<1ms` probe returning deterministic `game_sig` of the latest active `CREATE_GAME`."""
    resolved, is_explicit = _resolve_active_power_log_path(log_path)
    if resolved is None or not resolved.is_file():
        return ""
    try:
        if not is_explicit and (time.time() - resolved.stat().st_mtime) > 3600.0:
            return ""
        found = find_last_create_game_offset(resolved)
        return found[2] if found is not None else ""
    except Exception:
        return ""


def parse_power_log_game_slice(
    resolved_path: Path,
    start_off: int,
    end_off: int,
    *,
    max_turn: int = 9999,
    max_steps: int = MAX_STEPS_PER_MATCH,
    step_channel: str = "offline_import",
    plan_hint_default: str = "",
    base_ts: Optional[float] = None,
) -> dict[str, Any]:
    """Parse a single `(start_off, end_off)` `CREATE_GAME` slice into bounded step dicts & metadata."""
    state = LogState()
    hasher = hashlib.sha1()
    pending_send_choice: Optional[dict[str, Any]] = None
    last_end_turn_logged = -1
    block_depth = 0

    steps_out: list[dict[str, Any]] = []
    own_seen: set[str] = set()
    opp_seen: set[str] = set()
    played_cards: set[str] = set()
    observed_names: set[str] = set()
    my_class = "UNKNOWN"
    my_class_zh = "未知"
    opp_class = "UNKNOWN"
    opp_class_zh = "未知"
    going_first: Optional[bool] = None
    max_seen_turn = 0
    ts0 = base_ts if base_ts is not None else time.time()

    def _emit_step(
        *,
        phase: str,
        action_type: str,
        action_text: str,
        played_cid: str = "",
        precomputed: Optional[tuple[Any, dict[str, Any], set[str], set[str], int]] = None,
        extra: Optional[dict[str, Any]] = None,
        channel_override: Optional[str] = None,
        plan_override: Optional[str] = None,
    ) -> None:
        nonlocal my_class, my_class_zh, opp_class, opp_class_zh, going_first, max_seen_turn
        if len(steps_out) >= max_steps:
            return
        if precomputed is not None:
            _, board_snap, own_c, opp_c, turn_no = precomputed
        else:
            if not state.available or not state.my_entity_id:
                return
            try:
                snap_state = StrategyState(state)
                snap_state.log_revision = state.revision
                snap_state.game_generation = state.game_generation
                board_snap, own_c, opp_c = build_snapshot_from_state(snap_state)
            except Exception:
                return
            turn_no = max(0, int(state.game_num_turns_in_play or 0))
        if turn_no > max_turn:
            return
        if turn_no > max_seen_turn:
            max_seen_turn = turn_no

        me_s = board_snap.get("me") or {}
        opp_s = board_snap.get("opponent") or {}
        if me_s.get("hero_class") and me_s.get("hero_class") != "UNKNOWN":
            my_class = str(me_s["hero_class"])
            my_class_zh = str(me_s.get("hero_class_zh") or "未知")
        if opp_s.get("hero_class") and opp_s.get("hero_class") != "UNKNOWN":
            opp_class = str(opp_s["hero_class"])
            opp_class_zh = str(opp_s.get("hero_class_zh") or "未知")

        if going_first is None and me_s.get("hand"):
            has_coin = any(
                c.get("is_coin") or c.get("card_id") in ("GAME_005", "COIN")
                for c in (me_s.get("hand") or ())
            )
            if phase == "MULLIGAN":
                going_first = not has_coin and len(me_s.get("hand") or ()) <= 3
            elif turn_no in (1, 2):
                going_first = not has_coin

        for cid in own_c:
            if len(own_seen) < MAX_TRACKED_CARDS_PER_SIDE:
                own_seen.add(cid)
        for cid in opp_c:
            if len(opp_seen) < MAX_TRACKED_CARDS_PER_SIDE:
                opp_seen.add(cid)
        if played_cid:
            if phase == "OPP_ACTION":
                if len(opp_seen) < MAX_TRACKED_CARDS_PER_SIDE:
                    opp_seen.add(played_cid)
            elif len(played_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                played_cards.add(played_cid)
                if len(own_seen) < MAX_TRACKED_CARDS_PER_SIDE:
                    own_seen.add(played_cid)

        step_idx = len(steps_out) + 1
        step_dict: dict[str, Any] = {
            "step_index": step_idx,
            "ts": round(ts0 + step_idx * 2.0, 3),
            "turn": turn_no,
            "phase": phase,
            "channel": channel_override or step_channel,
            "action_type": action_type,
            "action_text": action_text[:260],
            "raw_instruction": action_text[:260],
            "plan_line": (plan_override if plan_override is not None else plan_hint_default)[:300],
            "winrate": None,
            "winrate_delta": None,
            "lethal": False,
            "latency_ms": None,
            "candidates": [],
            "board": board_snap,
        }
        if extra:
            step_dict["extra"] = extra
        steps_out.append(step_dict)

    opp_observer = OpponentActionObserver(
        on_action=lambda ev: _emit_step(
            phase="OPP_ACTION",
            action_type=str(ev.get("action_type") or "OPP_PLAY_CARD"),
            action_text=str(ev.get("action_text") or ""),
            played_cid=str(ev.get("played_cid") or ""),
            precomputed=(
                None,
                ev.get("board_snap") or {},
                set(ev.get("own_seen") or ()),
                set(ev.get("opp_seen") or ()),
                int(ev.get("turn") or 0),
            ),
            extra=ev.get("extra") if isinstance(ev.get("extra"), dict) else {"actor": "opponent"},
            channel_override="opponent",
            plan_override="对手回合动作（Power.log 自动记录）",
        )
    )

    def _flush_pending_choice() -> None:
        nonlocal pending_send_choice
        if pending_send_choice is None:
            return
        psc = pending_send_choice
        pending_send_choice = None
        cards = psc.get("cards") or []
        if psc["phase"] == "MULLIGAN":
            kept_txt = "、".join(cards) if cards else "全部替换"
            _emit_step(
                phase="MULLIGAN",
                action_type="MULLIGAN",
                action_text=f"起手留牌确认：保留 [{kept_txt}]",
                precomputed=psc["precomputed"],
            )
        else:
            pick_txt = "、".join(cards) if cards else "提交选择"
            _emit_step(
                phase="CHOICE",
                action_type="CHOOSE",
                action_text=f"选择面板：选定 [{pick_txt}]",
                precomputed=psc["precomputed"],
            )

    header_line = b""
    with resolved_path.open("rb") as fh:
        fh.seek(start_off)
        remaining = max(0, end_off - start_off)
        first_line = True
        while remaining > 0:
            raw_line = fh.readline(min(65536, remaining))
            if not raw_line:
                break
            if first_line:
                header_line = raw_line[:256].rstrip(b"\r\n")
                first_line = False
            remaining -= len(raw_line)
            hasher.update(raw_line[:256])
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")

            if pending_send_choice is not None:
                m_send_ent = _RE_SEND_CHOSEN_ENTITY.search(line)
                if m_send_ent:
                    cid = m_send_ent.group(1).strip()
                    if cid:
                        pending_send_choice["cards"].append(_safe_zh(cid))
                    continue
                _flush_pending_choice()

            rec = log_op.parse_line(line)
            if rec is None:
                continue

            if "GameState.DebugPrintPower()" in line:
                if rec.line_type == LOG_LINE_BLOCK_START:
                    if (
                        block_depth == 0
                        and state.available
                        and state.my_player_id != "0"
                        and str(rec.info_dict.get("player") or "") == str(state.my_player_id)
                    ):
                        btype = str(rec.info_dict.get("block_type") or "")
                        src_eid = str(rec.info_dict.get("entity_id") or "")
                        m_tgt = _RE_TARGET_ID.search(line)
                        tgt_eid = (m_tgt.group(1) or m_tgt.group(2)) if m_tgt else ""
                        src_cid, src_lbl = _entity_label(state, src_eid)
                        _, tgt_lbl = _entity_label(state, tgt_eid)
                        tgt_suffix = f" → {tgt_lbl}" if tgt_lbl else ""
                        if btype == "PLAY":
                            _emit_step(
                                phase="MAIN_ACTION",
                                action_type="PLAY_CARD",
                                action_text=f"打出「{src_lbl}」{tgt_suffix}",
                                played_cid=src_cid,
                            )
                        elif btype == "ATTACK":
                            _emit_step(
                                phase="MAIN_ACTION",
                                action_type="ATTACK",
                                action_text=f"「{src_lbl}」攻击{tgt_suffix}",
                            )
                        elif btype == "POWER" and state.is_my_turn:
                            ent_obj = state.entity_dict.get(src_eid)
                            if ent_obj is not None and ent_obj.query_tag("CARDTYPE") == "HERO_POWER":
                                _emit_step(
                                    phase="MAIN_ACTION",
                                    action_type="HERO_POWER",
                                    action_text=f"使用英雄技能「{src_lbl}」{tgt_suffix}",
                                )
                            elif ent_obj is not None and ent_obj.query_tag("CARDTYPE") == "LOCATION":
                                _emit_step(
                                    phase="MAIN_ACTION",
                                    action_type="USE_LOCATION",
                                    action_text=f"激活地标「{src_lbl}」{tgt_suffix}",
                                )
                    block_depth += 1
                elif rec.line_type == LOG_LINE_BLOCK_START_TRIGGER:
                    block_depth += 1
                elif "BLOCK_END" in line and block_depth > 0:
                    block_depth -= 1

            if (
                "GameState.SendChoices()" in line
                and "ChoiceType=" in line
                and state.available
                and state.my_entity_id
            ):
                c_phase = (
                    "MULLIGAN"
                    if "ChoiceType=MULLIGAN" in line
                    else ("CHOICE" if state.general_choice_id is not None else "")
                )
                if c_phase:
                    try:
                        pre_snap = StrategyState(state)
                        pre_snap.log_revision = state.revision
                        pre_snap.game_generation = state.game_generation
                        pre_b, pre_own, pre_opp = build_snapshot_from_state(pre_snap)
                        pending_send_choice = {
                            "phase": c_phase,
                            "cards": [],
                            "precomputed": (
                                None,
                                pre_b,
                                pre_own,
                                pre_opp,
                                max(0, int(state.game_num_turns_in_play or 0)),
                            ),
                        }
                    except Exception:
                        pending_send_choice = None

            if (
                rec.line_type == "TagChange"
                and rec.info_dict.get("entity") == "GameEntity"
                and rec.info_dict.get("tag") == "STEP"
                and rec.info_dict.get("value") == "MAIN_END"
                and state.available
                and state.my_entity_id
                and state.is_my_turn
            ):
                cur_t = int(state.game_num_turns_in_play or 0)
                if cur_t > 0 and cur_t != last_end_turn_logged:
                    last_end_turn_logged = cur_t
                    _emit_step(
                        phase="MAIN_ACTION",
                        action_type="END_TURN",
                        action_text="结束回合",
                    )

            opp_observer.observe_before_update(state, rec)
            update_state(state, rec)
        opp_observer.flush(state)
        _flush_pending_choice()

    for p_name in state.player_names.values():
        if p_name and len(observed_names) < 8:
            observed_names.add(str(p_name).strip()[:80])
    for extra_n in (state.my_name, state.oppo_name):
        if extra_n and len(observed_names) < 8:
            observed_names.add(str(extra_n).strip()[:80])

    for ent in state.entity_dict.values():
        if not isinstance(ent, CardEntity):
            continue
        cid = str(getattr(ent, "card_id", "") or "").strip()
        if not cid or cid in ("GAME_005", "COIN") or ent.cardtype in ("HERO", "HERO_POWER", "ENCHANTMENT"):
            continue
        if state.is_my_entity(ent):
            if len(own_seen) < MAX_TRACKED_CARDS_PER_SIDE:
                own_seen.add(cid)
        elif ent.query_tag("CONTROLLER") == state.oppo_player_id:
            if len(opp_seen) < MAX_TRACKED_CARDS_PER_SIDE:
                opp_seen.add(cid)

    is_end = bool(state.is_end)
    cur_turn = max(max_seen_turn, int(state.game_num_turns_in_play or 0))
    result_str = "INCOMPLETE"
    if state.available and state.my_entity_id in state.entity_dict:
        play_st = str(state.my_entity.query_tag("PLAYSTATE") or "").upper()
        if play_st == "WON":
            result_str = "WON"
        elif play_st == "CONCEDED":
            result_str = "CONCEDED"
        elif play_st in ("LOST", "TIED"):
            result_str = "LOST"
        elif is_end:
            result_str = "LOST"

    game_sig = hashlib.sha1(
        f"{resolved_path.name}:{start_off}:".encode("utf-8") + header_line
    ).hexdigest()[:20]
    content_hash = hasher.hexdigest()
    del state

    return {
        "game_sig": game_sig,
        "content_hash": content_hash,
        "is_end": is_end,
        "result": result_str,
        "cur_turn": cur_turn,
        "my_class": my_class,
        "my_class_zh": my_class_zh,
        "opp_class": opp_class,
        "opp_class_zh": opp_class_zh,
        "going_first": going_first,
        "steps": steps_out,
        "own_seen_cards": own_seen,
        "opp_seen_cards": opp_seen,
        "played_cards": played_cards,
        "observed_names": observed_names,
    }


def extract_ongoing_game_backfill(
    log_path: str | Path | None = None,
    *,
    max_turn: int = 999,
    expected_my_class: str = "",
    expected_opp_class: str = "",
    max_steps: int = MAX_STEPS_PER_MATCH,
) -> Optional[dict[str, Any]]:
    """Extract prior steps of the currently ongoing match from `Power.log` for mid-game live join."""
    resolved, is_explicit = _resolve_active_power_log_path(log_path)
    if resolved is None or not resolved.is_file():
        return None
    try:
        if not is_explicit and (time.time() - resolved.stat().st_mtime) > 3600.0:
            return None
        found = find_last_create_game_offset(resolved)
        if found is None:
            return None
        start_off, end_off, _ = found
        parsed = parse_power_log_game_slice(
            resolved,
            start_off,
            end_off,
            max_turn=max_turn,
            max_steps=max_steps,
            step_channel="offline_import",
            plan_hint_default="策略接管前动作（已从本局 Power.log 自动补全）",
        )
        # Reject stale finished games unless explicitly parsing an exact ongoing match
        if parsed["is_end"]:
            return None
        log_turn = int(parsed["cur_turn"] or 0)
        if max_turn >= 1 and (log_turn > max_turn + 1 or (max_turn >= 4 and log_turn < max_turn - 3)):
            return None
        exp_my = str(expected_my_class or "").upper()
        exp_opp = str(expected_opp_class or "").upper()
        if exp_my and exp_my != "UNKNOWN" and parsed["my_class"] != "UNKNOWN" and parsed["my_class"] != exp_my:
            return None
        if exp_opp and exp_opp != "UNKNOWN" and parsed["opp_class"] != "UNKNOWN" and parsed["opp_class"] != exp_opp:
            return None
        return parsed
    except Exception:
        return None


def _resolve_decks_log_info(power_log_path: Path) -> tuple[str, str]:
    """Best-effort extract `(last_queued_deck_name, deck_code)` from sibling `Decks.log`."""
    decks_log = power_log_path.parent / "Decks.log"
    if not decks_log.is_file():
        return "", ""
    try:
        from hpc_sim_pilot.planner import parse_decks_log_file

        codes, last_queued = parse_decks_log_file(decks_log)
        if last_queued and last_queued in codes:
            return last_queued, codes[last_queued]
        if codes:
            last_name = list(codes.keys())[-1]
            return last_name, codes[last_name]
    except Exception:
        pass
    return "", ""


def _entity_label(state: LogState, eid: Optional[str]) -> tuple[str, str]:
    if not eid or eid == "0":
        return "", ""
    ent = state.entity_dict.get(str(eid))
    if ent is None:
        return "", str(eid)
    cid = str(getattr(ent, "card_id", "") or "").strip()
    if str(eid) == str(state.oppo_entity_id) or (
        ent.query_tag("CARDTYPE") == "HERO" and not state.is_my_entity(ent)
    ):
        return cid, "对方英雄"
    if str(eid) == str(state.my_entity_id) or (
        ent.query_tag("CARDTYPE") == "HERO" and state.is_my_entity(ent)
    ):
        return cid, "我方英雄"
    return cid, (_safe_zh(cid) or f"实体#{eid}")


def import_power_log_file(
    log_path: str | Path | None = None,
    *,
    store: Optional[SampleLibraryStore] = None,
    max_games: int = 20,
    evaluate_strategy: str = "",
) -> dict[str, Any]:
    """Stream-import up to `max_games` matches from `Power.log` into `SampleLibraryStore`."""
    lib = store or get_sample_library()
    lib._ensure_initialized()

    resolved_path: Optional[Path] = None
    if log_path:
        cand = Path(str(log_path)).expanduser()
        if cand.is_dir():
            resolved_path = find_latest_power_log(cand)
        elif cand.is_file():
            resolved_path = cand.resolve()
    else:
        from hpc_operator.perception import config as cfg_mod

        raw_root = str(getattr(cfg_mod, "HEARTHSTONE_LOG_ROOT", "") or "").strip()
        if not raw_root:
            raw_root = str((cfg_mod.load_config() or {}).get("log_root") or "").strip()
        if raw_root:
            resolved_path = find_latest_power_log(raw_root)

    if resolved_path is None or not resolved_path.is_file():
        return {"ok": False, "error": "未找到有效的 Power.log 文件，请手动选择文件或检查炉石日志目录。"}

    try:
        st_info = resolved_path.stat()
        import stat as _stat

        if not _stat.S_ISREG(st_info.st_mode):
            return {"ok": False, "error": "所选路径不是常规文件，已拒绝导入。"}
        if st_info.st_size > _MAX_IMPORT_LOG_BYTES:
            return {"ok": False, "error": "日志文件超过 1 GB 上限，请截取近期对局后再导入。"}
    except OSError as exc:
        return {"ok": False, "error": f"读取日志文件属性失败：{exc}"}

    ranges = find_create_game_offsets(resolved_path, max_games=max_games)
    if not ranges:
        return {"ok": False, "error": f"所选日志文件中未检测到任何对局（CREATE_GAME）：{resolved_path.name}"}

    deck_name_hint, deck_code_hint = _resolve_decks_log_info(resolved_path)

    eval_bridge = None
    if evaluate_strategy:
        try:
            from hpc_operator.runtime import sdk_host

            if sdk_host.is_sdk_strategy_key(evaluate_strategy):
                eval_bridge = sdk_host.build_sdk_decision_engine(
                    evaluate_strategy, record_matches=False, report=lambda _: None
                )
        except Exception:
            eval_bridge = None

    imported_ids: list[str] = []
    matched_ids: list[str] = []
    dedup_count = 0
    skipped_empty = 0

    try:
        file_mtime = resolved_path.stat().st_mtime
        slice_metas = _probe_game_slices_metadata(resolved_path, ranges, file_mtime)

        for idx, (start_off, end_off) in enumerate(ranges):
            content_hash, base_ts, slice_end_ts, has_wall_clock = slice_metas[idx]
            if not evaluate_strategy:
                existing_mid = lib.find_match_id_by_content_hash(content_hash)
                if existing_mid:
                    dedup_count += 1
                    matched_ids.append(existing_mid)
                    continue

            mid = _make_match_id(slice_end_ts if has_wall_clock else base_ts)
            buf = ActiveMatchBuffer(
                match_id=mid,
                session_key=f"import:{mid}",
                staging_path=lib.staging_dir / f"{mid}.steps.jsonl",
                meta_staging_path=lib.staging_dir / f"{mid}.meta.json",
                started_at=base_ts,
                updated_at=base_ts,
                channel="offline_import",
                source_mode="import",
                strategy_key=evaluate_strategy or "power_log_replay",
                strategy_label=(
                    f"离线回放 + {evaluate_strategy}" if evaluate_strategy else "Power.log 离线回放"
                ),
                my_deck_name=deck_name_hint,
                my_deck_code=deck_code_hint,
            )

            state = LogState()
            pending_send_choice: Optional[dict[str, Any]] = None
            last_end_turn_logged = -1
            block_depth = 0
            staging_fh = None
            first_slice_tod: Optional[float] = None
            current_line_ts: float = base_ts

            def _write_offline_step(
                *,
                phase: str,
                action_type: str,
                action_text: str,
                played_cid: str = "",
                precomputed: Optional[tuple[Any, dict[str, Any], set[str], set[str], int]] = None,
                extra: Optional[dict[str, Any]] = None,
                channel_override: Optional[str] = None,
                plan_override: Optional[str] = None,
            ) -> None:
                nonlocal staging_fh
                if buf.steps_count >= lib.max_steps_per_match:
                    return
                if precomputed is not None:
                    snap_state, board_snap, own_c, opp_c, turn_no = precomputed
                else:
                    if not state.available or not state.my_entity_id:
                        return
                    try:
                        snap_state = StrategyState(state)
                        snap_state.log_revision = state.revision
                        snap_state.game_generation = state.game_generation
                        board_snap, own_c, opp_c = build_snapshot_from_state(snap_state)
                    except Exception:
                        return
                    turn_no = max(0, int(state.game_num_turns_in_play or 0))
                if turn_no > buf.turns:
                    buf.turns = turn_no

                me_s = board_snap.get("me") or {}
                opp_s = board_snap.get("opponent") or {}
                if me_s.get("hero_class") and me_s.get("hero_class") != "UNKNOWN":
                    buf.my_class = str(me_s["hero_class"])
                    buf.my_class_zh = str(me_s.get("hero_class_zh") or "未知")
                if opp_s.get("hero_class") and opp_s.get("hero_class") != "UNKNOWN":
                    buf.opp_class = str(opp_s["hero_class"])
                    buf.opp_class_zh = str(opp_s.get("hero_class_zh") or "未知")

                if buf.going_first is None and me_s.get("hand"):
                    has_coin = any(
                        c.get("is_coin") or c.get("card_id") in ("GAME_005", "COIN")
                        for c in (me_s.get("hand") or ())
                    )
                    if phase == "MULLIGAN":
                        buf.going_first = not has_coin and len(me_s.get("hand") or ()) <= 3
                    elif turn_no in (1, 2):
                        buf.going_first = not has_coin

                for cid in own_c:
                    if len(buf.own_seen_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                        buf.own_seen_cards.add(cid)
                for cid in opp_c:
                    if len(buf.opp_seen_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                        buf.opp_seen_cards.add(cid)
                if played_cid:
                    if phase == "OPP_ACTION":
                        if len(buf.opp_seen_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                            buf.opp_seen_cards.add(played_cid)
                    elif len(buf.played_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                        buf.played_cards.add(played_cid)
                        if len(buf.own_seen_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                            buf.own_seen_cards.add(played_cid)

                wr_pct: Optional[float] = None
                cands_list: list[dict[str, Any]] = []
                plan_hint = plan_override or ""
                if eval_bridge is not None and phase in ("MAIN_ACTION", "MULLIGAN", "CHOICE"):
                    try:
                        from hpc_operator.perception.observation_adapter import observation_from_strategy_state

                        obs = observation_from_strategy_state(
                            snap_state,
                            match_id=mid,
                            deck_name=buf.my_deck_name,
                            deck_code=buf.my_deck_code,
                            include_card_text=False,
                        )
                        tr = eval_bridge.provider.decide(obs)
                        if tr.winrate is not None:
                            raw_wr = float(tr.winrate)
                            if raw_wr == raw_wr and raw_wr not in (float("inf"), float("-inf")):
                                wr_pct = (
                                    round(max(0.0, min(100.0, raw_wr * 100.0)), 2)
                                    if 0.0 <= raw_wr <= 1.0
                                    else round(max(0.0, min(100.0, raw_wr)), 2)
                                )
                        plan_hint = f"参考策略建议：{tr.action.summary()}"
                        for cand in (tr.candidates or ())[:4]:
                            sc_f = float(cand.score)
                            cands_list.append({
                                "action": cand.action.summary(),
                                "winrate": (
                                    round(max(0.0, min(100.0, sc_f * 100.0)), 2)
                                    if 0.0 <= sc_f <= 1.0
                                    else round(max(0.0, min(100.0, sc_f)), 2)
                                ),
                            })
                    except Exception:
                        pass

                step_idx = buf.steps_count + 1
                wr_delta: Optional[float] = None
                if wr_pct is not None:
                    buf.min_winrate = wr_pct if buf.min_winrate is None else min(buf.min_winrate, wr_pct)
                    buf.max_winrate = wr_pct if buf.max_winrate is None else max(buf.max_winrate, wr_pct)
                    buf.final_winrate = wr_pct
                    if buf.prev_winrate is not None:
                        wr_delta = round(wr_pct - buf.prev_winrate, 2)
                        drop = round(buf.prev_winrate - wr_pct, 2)
                        if drop > buf.max_winrate_drop:
                            buf.max_winrate_drop = drop
                            buf.max_drop_turn = turn_no
                            buf.max_drop_step = step_idx
                    buf.prev_winrate = wr_pct

                step_ts = (
                    max(buf.updated_at, current_line_ts)
                    if has_wall_clock
                    else (base_ts + step_idx * 3.0)
                )
                step_obj: dict[str, Any] = {
                    "step_index": step_idx,
                    "ts": round(step_ts, 3),
                    "turn": turn_no,
                    "phase": phase,
                    "channel": channel_override or "offline_import",
                    "action_type": action_type,
                    "action_text": action_text[:260],
                    "raw_instruction": action_text[:260],
                    "plan_line": plan_hint[:300],
                    "winrate": wr_pct,
                    "winrate_delta": wr_delta,
                    "lethal": False,
                    "latency_ms": None,
                    "candidates": cands_list,
                    "board": board_snap,
                }
                if extra:
                    step_obj["extra"] = extra
                encoded = lib._serialize_step_bounded(step_obj)
                if staging_fh is None:
                    lib.staging_dir.mkdir(parents=True, exist_ok=True)
                    staging_fh = buf.staging_path.open("wb")
                staging_fh.write(encoded + b"\n")
                buf.steps_count = step_idx
                buf.updated_at = step_ts

            opp_observer = OpponentActionObserver(
                on_action=lambda ev: _write_offline_step(
                    phase="OPP_ACTION",
                    action_type=str(ev.get("action_type") or "OPP_PLAY_CARD"),
                    action_text=str(ev.get("action_text") or ""),
                    played_cid=str(ev.get("played_cid") or ""),
                    precomputed=(
                        None,
                        ev.get("board_snap") or {},
                        set(ev.get("own_seen") or ()),
                        set(ev.get("opp_seen") or ()),
                        int(ev.get("turn") or 0),
                    ),
                    extra=ev.get("extra") if isinstance(ev.get("extra"), dict) else {"actor": "opponent"},
                    channel_override="opponent",
                    plan_override="对手回合动作（Power.log 自动记录）",
                )
            )

            def _flush_pending_send_choice() -> None:
                nonlocal pending_send_choice
                if pending_send_choice is None:
                    return
                psc = pending_send_choice
                pending_send_choice = None
                cards = psc.get("cards") or []
                if psc["phase"] == "MULLIGAN":
                    kept_txt = "、".join(cards) if cards else "全部替换"
                    _write_offline_step(
                        phase="MULLIGAN",
                        action_type="MULLIGAN",
                        action_text=f"起手留牌确认：保留 [{kept_txt}]",
                        precomputed=psc["precomputed"],
                    )
                else:
                    pick_txt = "、".join(cards) if cards else "提交选择"
                    _write_offline_step(
                        phase="CHOICE",
                        action_type="CHOOSE",
                        action_text=f"选择面板：选定 [{pick_txt}]",
                        precomputed=psc["precomputed"],
                    )

            try:
                with resolved_path.open("rb") as fh:
                    fh.seek(start_off)
                    remaining = max(0, end_off - start_off)
                    while remaining > 0:
                        raw_line = fh.readline(min(65536, remaining))
                        if not raw_line:
                            break
                        remaining -= len(raw_line)
                        if has_wall_clock:
                            ltod = _parse_tod_bytes(raw_line)
                            if ltod is not None:
                                if first_slice_tod is None:
                                    first_slice_tod = ltod
                                delta_s = (
                                    (ltod - first_slice_tod)
                                    if ltod >= first_slice_tod
                                    else (ltod + 86400.0 - first_slice_tod)
                                )
                                current_line_ts = min(slice_end_ts, base_ts + max(0.0, delta_s))
                        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")

                        # Accumulate local player's chosen cards right after `GameState.SendChoices()`
                        if pending_send_choice is not None:
                            m_send_ent = _RE_SEND_CHOSEN_ENTITY.search(line)
                            if m_send_ent:
                                cid = m_send_ent.group(1).strip()
                                if cid:
                                    pending_send_choice["cards"].append(_safe_zh(cid))
                                continue
                            _flush_pending_send_choice()

                        rec = log_op.parse_line(line)
                        if rec is None:
                            continue

                        # Track GameState block nesting so only top-level player actions record steps
                        if "GameState.DebugPrintPower()" in line:
                            if rec.line_type == LOG_LINE_BLOCK_START:
                                if (
                                    block_depth == 0
                                    and state.available
                                    and state.my_player_id != "0"
                                    and str(rec.info_dict.get("player") or "") == str(state.my_player_id)
                                ):
                                    btype = str(rec.info_dict.get("block_type") or "")
                                    src_eid = str(rec.info_dict.get("entity_id") or "")
                                    m_tgt = _RE_TARGET_ID.search(line)
                                    tgt_eid = (m_tgt.group(1) or m_tgt.group(2)) if m_tgt else ""
                                    src_cid, src_lbl = _entity_label(state, src_eid)
                                    _, tgt_lbl = _entity_label(state, tgt_eid)
                                    tgt_suffix = f" → {tgt_lbl}" if tgt_lbl else ""
                                    if btype == "PLAY":
                                        _write_offline_step(
                                            phase="MAIN_ACTION",
                                            action_type="PLAY_CARD",
                                            action_text=f"打出「{src_lbl}」{tgt_suffix}",
                                            played_cid=src_cid,
                                        )
                                    elif btype == "ATTACK":
                                        _write_offline_step(
                                            phase="MAIN_ACTION",
                                            action_type="ATTACK",
                                            action_text=f"「{src_lbl}」攻击{tgt_suffix}",
                                        )
                                    elif btype == "POWER" and state.is_my_turn:
                                        ent_obj = state.entity_dict.get(src_eid)
                                        if ent_obj is not None and ent_obj.query_tag("CARDTYPE") == "HERO_POWER":
                                            _write_offline_step(
                                                phase="MAIN_ACTION",
                                                action_type="HERO_POWER",
                                                action_text=f"使用英雄技能「{src_lbl}」{tgt_suffix}",
                                            )
                                        elif ent_obj is not None and ent_obj.query_tag("CARDTYPE") == "LOCATION":
                                            _write_offline_step(
                                                phase="MAIN_ACTION",
                                                action_type="USE_LOCATION",
                                                action_text=f"激活地标「{src_lbl}」{tgt_suffix}",
                                            )
                                block_depth += 1
                            elif rec.line_type == LOG_LINE_BLOCK_START_TRIGGER:
                                block_depth += 1
                            elif "BLOCK_END" in line and block_depth > 0:
                                block_depth -= 1

                        # Begin capturing local player's Mulligan / Discover submission right before `update_state` clears choice state
                        if (
                            "GameState.SendChoices()" in line
                            and "ChoiceType=" in line
                            and state.available
                            and state.my_entity_id
                        ):
                            c_phase = (
                                "MULLIGAN"
                                if "ChoiceType=MULLIGAN" in line
                                else ("CHOICE" if state.general_choice_id is not None else "")
                            )
                            if c_phase:
                                try:
                                    pre_snap = StrategyState(state)
                                    pre_snap.log_revision = state.revision
                                    pre_snap.game_generation = state.game_generation
                                    pre_b, pre_own, pre_opp = build_snapshot_from_state(pre_snap)
                                    pending_send_choice = {
                                        "phase": c_phase,
                                        "cards": [],
                                        "precomputed": (
                                            pre_snap,
                                            pre_b,
                                            pre_own,
                                            pre_opp,
                                            max(0, int(state.game_num_turns_in_play or 0)),
                                        ),
                                    }
                                except Exception:
                                    pending_send_choice = None

                        # Capture End Turn transition on our turn
                        if (
                            rec.line_type == "TagChange"
                            and rec.info_dict.get("entity") == "GameEntity"
                            and rec.info_dict.get("tag") == "STEP"
                            and rec.info_dict.get("value") == "MAIN_END"
                            and state.available
                            and state.my_entity_id
                            and state.is_my_turn
                        ):
                            cur_t = int(state.game_num_turns_in_play or 0)
                            if cur_t > 0 and cur_t != last_end_turn_logged:
                                last_end_turn_logged = cur_t
                                _write_offline_step(
                                    phase="MAIN_ACTION",
                                    action_type="END_TURN",
                                    action_text="结束回合",
                                )

                        opp_observer.observe_before_update(state, rec)
                        update_state(state, rec)
                    opp_observer.flush(state)
                    _flush_pending_send_choice()

                if staging_fh is not None:
                    staging_fh.flush()
                    staging_fh.close()
                    staging_fh = None

                if buf.steps_count <= 0:
                    skipped_empty += 1
                    buf.staging_path.unlink(missing_ok=True)
                    continue

                if has_wall_clock and slice_end_ts > buf.updated_at:
                    buf.updated_at = slice_end_ts

                # Harvest all revealed cards & observed player names before freeing `state`
                for p_name in state.player_names.values():
                    if p_name and len(buf.observed_player_names) < 8:
                        buf.observed_player_names.add(str(p_name).strip()[:80])
                for extra_n in (state.my_name, state.oppo_name):
                    if extra_n and len(buf.observed_player_names) < 8:
                        buf.observed_player_names.add(str(extra_n).strip()[:80])

                for ent in state.entity_dict.values():
                    if not isinstance(ent, CardEntity):
                        continue
                    cid = str(getattr(ent, "card_id", "") or "").strip()
                    if not cid or cid in ("GAME_005", "COIN") or ent.cardtype in ("HERO", "HERO_POWER", "ENCHANTMENT"):
                        continue
                    if state.is_my_entity(ent):
                        if len(buf.own_seen_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                            buf.own_seen_cards.add(cid)
                    elif ent.query_tag("CONTROLLER") == state.oppo_player_id:
                        if len(buf.opp_seen_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                            buf.opp_seen_cards.add(cid)

                result_str = "INCOMPLETE"
                if state.available and state.my_entity_id in state.entity_dict:
                    play_st = str(state.my_entity.query_tag("PLAYSTATE") or "").upper()
                    if play_st == "WON":
                        result_str = "WON"
                    elif play_st == "CONCEDED":
                        result_str = "CONCEDED"
                    elif play_st in ("LOST", "TIED"):
                        result_str = "LOST"
                    elif state.is_end:
                        result_str = "LOST"

                # Explicitly release `state` before archiving (lock-safe public entry point)
                del state
                archived = lib.archive_external_buffer(buf, result=result_str, content_hash=content_hash)
                if archived is not None:
                    arch_mid = str(archived["match_id"])
                    matched_ids.append(arch_mid)
                    if archived.get("deduplicated"):
                        dedup_count += 1
                    else:
                        imported_ids.append(arch_mid)
            finally:
                if staging_fh is not None:
                    try:
                        staging_fh.close()
                    except OSError:
                        pass
                buf.staging_path.unlink(missing_ok=True)
                buf.meta_staging_path.unlink(missing_ok=True)
    finally:
        if eval_bridge is not None:
            eval_bridge.close()

    return {
        "ok": True,
        "source_path": str(resolved_path),
        "imported_count": len(imported_ids),
        "deduplicated_count": dedup_count,
        "skipped_empty_count": skipped_empty,
        "imported_match_ids": imported_ids,
        "matched_match_ids": matched_ids,
        "stats": lib.storage_stats(),
        "message": (
            f"已从 {resolved_path.name} 导入 {len(imported_ids)} 局样本"
            + (f"（跳过重复 {dedup_count} 局）" if dedup_count else "")
        ),
    }
