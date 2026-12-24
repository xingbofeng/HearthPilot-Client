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

import hashlib
from pathlib import Path
import re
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
_MAX_IMPORT_LOG_BYTES = 1024 * 1024 * 1024  # 1 GiB safety ceiling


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
    dedup_count = 0
    skipped_empty = 0

    try:
        file_mtime = resolved_path.stat().st_mtime
        total_ranges = len(ranges)

        for idx, (start_off, end_off) in enumerate(ranges):
            base_ts = file_mtime - max(0, (total_ranges - 1 - idx) * 420)
            mid = _make_match_id(base_ts)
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
            hasher = hashlib.sha1()
            pending_send_choice: Optional[dict[str, Any]] = None
            last_end_turn_logged = -1
            block_depth = 0

            def _write_offline_step(
                *,
                phase: str,
                action_type: str,
                action_text: str,
                played_cid: str = "",
                precomputed: Optional[tuple[Any, dict[str, Any], set[str], set[str], int]] = None,
            ) -> None:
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
                if played_cid and len(buf.played_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                    buf.played_cards.add(played_cid)
                    if len(buf.own_seen_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                        buf.own_seen_cards.add(played_cid)

                wr_pct: Optional[float] = None
                cands_list: list[dict[str, Any]] = []
                plan_hint = ""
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

                step_obj = {
                    "step_index": step_idx,
                    "ts": round(base_ts + step_idx * 3.0, 3),
                    "turn": turn_no,
                    "phase": phase,
                    "channel": "offline_import",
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
                encoded = lib._serialize_step_bounded(step_obj)
                lib.staging_dir.mkdir(parents=True, exist_ok=True)
                with buf.staging_path.open("ab") as sfh:
                    sfh.write(encoded + b"\n")
                buf.steps_count = step_idx
                buf.updated_at = base_ts + step_idx * 3.0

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
                        hasher.update(raw_line[:256])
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

                        update_state(state, rec)
                    _flush_pending_send_choice()

                if buf.steps_count <= 0:
                    skipped_empty += 1
                    buf.staging_path.unlink(missing_ok=True)
                    continue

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

                content_hash = hasher.hexdigest()
                # Explicitly release `state` before archiving (lock-safe public entry point)
                del state
                archived = lib.archive_external_buffer(buf, result=result_str, content_hash=content_hash)
                if archived is not None:
                    if archived.get("deduplicated"):
                        dedup_count += 1
                    else:
                        imported_ids.append(str(archived["match_id"]))
            finally:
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
        "stats": lib.storage_stats(),
        "message": (
            f"已从 {resolved_path.name} 导入 {len(imported_ids)} 局样本"
            + (f"（跳过重复 {dedup_count} 局）" if dedup_count else "")
        ),
    }
