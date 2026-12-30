# -*- coding: utf-8 -*-
"""Stateful `Power.log` observer capturing opponent turn actions (`OPP_ACTION`) for replay.

Captures top-level opponent actions (`PLAY`, `ATTACK`, `POWER` for Hero Power / Location,
and `STEP=MAIN_END`) while preserving the **pre-action** board snapshot:
- When the opponent plays a hidden card from hand, `Power.log` logs `BLOCK_START BlockType=PLAY`
  with an empty `cardId=` BEFORE revealing the card via `SHOW_ENTITY` inside the block.
  `OpponentActionObserver` snapshots the pre-action board at `BLOCK_START`, waits for the
  matching `SHOW_ENTITY` (or `BLOCK_END` for unrevealed Secrets / already-known cards) to
  resolve the real `card_id` & Chinese name, and emits a single complete `OPP_ACTION` event.
- Shared cleanly by both live log loops (`fsm_action`, `ReadOnlyAdvisor`, `SdkReadOnlyAdvisor`)
  and the streaming offline `Power.log` importer (`importer.py`).
"""

from __future__ import annotations

import re
from typing import Any, Callable, Optional

from hpc_operator.actuator.constants.constants import (
    LOG_LINE_BLOCK_END,
    LOG_LINE_BLOCK_START,
    LOG_LINE_BLOCK_START_TRIGGER,
    LOG_LINE_SHOW_ENTITY,
    LOG_LINE_TAG_CHANGE,
)
from hpc_operator.core.adapters.legacy.card_queries import card_name
from hpc_operator.perception.card_catalog import default_catalog
from hpc_operator.perception.strategy import StrategyState

from .snapshot import build_snapshot_from_state

_RE_CARD_ID_INLINE = re.compile(r"\bcardId=([^\s\]]+)")
_RE_ENTITY_NAME_INLINE = re.compile(r"\bentityName=(.+?)\s+id=\d+")


def _safe_zh(cid: str, fallback: str = "") -> str:
    s = str(cid or "").strip()
    if s:
        try:
            zh = str(card_name(s) or "").strip()
            if zh:
                return zh[:80]
        except Exception:
            pass
    fb = str(fallback or "").strip()
    if fb and not fb.startswith("UNKNOWN ENTITY"):
        return fb[:80]
    return s[:80]


def _lookup_card_type(cid: str, ent: Any = None) -> str:
    if ent is not None:
        ct = str(getattr(ent, "cardtype", "") or ent.query_tag("CARDTYPE") or "").strip().upper()
        if ct and ct not in ("0", "INVALID", "NONE"):
            return ct
    if cid:
        try:
            cat = default_catalog()
            raw_map = cat.raw_cards_dict() if cat is not None else None
            meta = raw_map.get(cid) if isinstance(raw_map, dict) else None
            if isinstance(meta, dict):
                ct = str(meta.get("type") or "").strip().upper()
                if ct and ct not in ("0", "INVALID", "NONE"):
                    return ct
        except Exception:
            pass
    return ""


def _entity_label(state: Any, eid: str) -> tuple[str, str]:
    if not eid or eid == "0":
        return "", ""
    ent = (getattr(state, "entity_dict", None) or {}).get(str(eid))
    if ent is None:
        return "", ""
    cid = str(getattr(ent, "card_id", "") or "").strip()
    if cid:
        return cid, _safe_zh(cid)
    return "", ""


class OpponentActionObserver:
    """Zero-allocation observer turning opponent `Power.log` lines into replayable `OPP_ACTION` steps."""

    def __init__(self, on_action: Callable[[dict[str, Any]], None]) -> None:
        self._on_action = on_action
        self._game_gen: int = -1
        self._block_depth: int = 0
        self._last_opp_end_turn: int = -1
        self._pending_play: Optional[dict[str, Any]] = None

    def reset(self) -> None:
        self._block_depth = 0
        self._last_opp_end_turn = -1
        self._pending_play = None

    def flush(self, state: Any = None) -> None:
        """Emit any pending opponent play (e.g. Secret or end-of-slice)."""
        pending = self._pending_play
        if pending is None:
            return
        self._pending_play = None
        self._emit_pending_play(pending, state)

    def _snapshot(self, state: Any) -> Optional[tuple[dict[str, Any], set[str], set[str], int]]:
        if not getattr(state, "available", False) or not getattr(state, "my_entity_id", None):
            return None
        try:
            snap_state = StrategyState(state)
            snap_state.log_revision = getattr(state, "revision", 0)
            snap_state.game_generation = getattr(state, "game_generation", 0)
            board_snap, own_c, opp_c = build_snapshot_from_state(snap_state)
            # Ensure snapshot explicitly reflects opponent turn for replay direction
            board_snap["is_my_turn"] = False
            turn_no = max(0, int(getattr(state, "game_num_turns_in_play", 0) or 0))
            return board_snap, own_c, opp_c, turn_no
        except Exception:
            return None

    def _emit_pending_play(self, pending: dict[str, Any], state: Any = None) -> None:
        src_eid = str(pending.get("src_eid") or "")
        ent = (getattr(state, "entity_dict", None) or {}).get(src_eid) if state is not None else None
        cid = str(pending.get("card_id") or "").strip()
        if not cid and ent is not None:
            cid = str(getattr(ent, "card_id", "") or "").strip()

        ctype = str(pending.get("card_type") or "").strip().upper() or _lookup_card_type(cid, ent)
        is_secret = bool(ent is not None and str(ent.query_tag("SECRET", "0")) == "1")
        if is_secret and not cid:
            lbl = "未知奥秘"
            ctype = "SECRET"
        else:
            lbl = _safe_zh(cid, str(pending.get("fallback_name") or "")) or "未知卡牌"

        tgt_lbl = str(pending.get("tgt_lbl") or "")
        tgt_suffix = f" → {tgt_lbl}" if tgt_lbl else ""
        if ctype == "HERO_POWER":
            action_type = "OPP_HERO_POWER"
            action_text = f"对手使用英雄技能「{lbl}」{tgt_suffix}"
        else:
            action_type = "OPP_PLAY_CARD"
            action_text = f"对手打出「{lbl}」{tgt_suffix}"

        pre = pending["precomputed"]
        board_snap, own_c, opp_c, turn_no = pre
        if cid:
            opp_c = set(opp_c)
            opp_c.add(cid)

        try:
            self._on_action(
                {
                    "phase": "OPP_ACTION",
                    "action_type": action_type,
                    "action_text": action_text,
                    "played_cid": cid,
                    "card_type": ctype,
                    "turn": turn_no,
                    "board_snap": board_snap,
                    "own_seen": own_c,
                    "opp_seen": opp_c,
                    "extra": {
                        "actor": "opponent",
                        "card_id": cid,
                        "card_type": ctype,
                        "source_entity_id": src_eid,
                        "target_entity_id": str(pending.get("tgt_eid") or ""),
                    },
                }
            )
        except Exception:
            pass

    def observe_before_update(self, state: Any, rec: Any) -> None:
        """Inspect one parsed `GameState` record RIGHT BEFORE `update_state(state, rec)`."""
        if rec is None or state is None:
            return
        gen = int(getattr(state, "game_generation", 0) or 0)
        if gen != self._game_gen:
            self._game_gen = gen
            self.reset()

        ltype = getattr(rec, "line_type", None)
        info = getattr(rec, "info_dict", None) or {}

        if ltype == LOG_LINE_BLOCK_START:
            if (
                self._block_depth == 0
                and getattr(state, "available", False)
                and str(getattr(state, "my_player_id", "0") or "0") != "0"
                and str(getattr(state, "oppo_player_id", "0") or "0") != "0"
                and str(info.get("player") or "") == str(state.oppo_player_id)
            ):
                btype = str(info.get("block_type") or "").upper()
                src_eid = str(info.get("entity_id") or "")
                tgt_eid = str(info.get("target_id") or "")
                ent_obj = (getattr(state, "entity_dict", None) or {}).get(src_eid)
                src_cid, src_lbl = _entity_label(state, src_eid)

                raw_card = str(info.get("card") or "")
                if not src_cid and raw_card:
                    m_cid = _RE_CARD_ID_INLINE.search(raw_card)
                    if m_cid:
                        src_cid = m_cid.group(1).strip()
                        src_lbl = _safe_zh(src_cid)
                fallback_name = ""
                if raw_card:
                    m_nm = _RE_ENTITY_NAME_INLINE.search(raw_card)
                    if m_nm:
                        cand_nm = m_nm.group(1).strip()
                        if cand_nm and not cand_nm.startswith("UNKNOWN ENTITY"):
                            fallback_name = cand_nm

                _, tgt_lbl = _entity_label(state, tgt_eid)
                tgt_suffix = f" → {tgt_lbl}" if tgt_lbl else ""
                ctype = _lookup_card_type(src_cid, ent_obj)

                if btype == "PLAY":
                    self.flush(state)
                    pre = self._snapshot(state)
                    if pre is not None:
                        if ctype == "HERO_POWER":
                            lbl = src_lbl or _safe_zh(src_cid, fallback_name) or "英雄技能"
                            board_snap, own_c, opp_c, turn_no = pre
                            try:
                                self._on_action(
                                    {
                                        "phase": "OPP_ACTION",
                                        "action_type": "OPP_HERO_POWER",
                                        "action_text": f"对手使用英雄技能「{lbl}」{tgt_suffix}",
                                        "played_cid": src_cid,
                                        "card_type": "HERO_POWER",
                                        "turn": turn_no,
                                        "board_snap": board_snap,
                                        "own_seen": own_c,
                                        "opp_seen": opp_c,
                                        "extra": {
                                            "actor": "opponent",
                                            "card_id": src_cid,
                                            "card_type": "HERO_POWER",
                                            "source_entity_id": src_eid,
                                            "target_entity_id": tgt_eid,
                                        },
                                    }
                                )
                            except Exception:
                                pass
                        else:
                            # Defer until SHOW_ENTITY reveals the hidden opponent hand card (or BLOCK_END)
                            self._pending_play = {
                                "src_eid": src_eid,
                                "tgt_eid": tgt_eid,
                                "tgt_lbl": tgt_lbl,
                                "card_id": src_cid,
                                "card_type": ctype,
                                "fallback_name": fallback_name,
                                "precomputed": pre,
                            }
                elif btype == "ATTACK":
                    self.flush(state)
                    pre = self._snapshot(state)
                    if pre is not None:
                        lbl = src_lbl or _safe_zh(src_cid, fallback_name) or "敌方随从"
                        board_snap, own_c, opp_c, turn_no = pre
                        try:
                            self._on_action(
                                {
                                    "phase": "OPP_ACTION",
                                    "action_type": "OPP_ATTACK",
                                    "action_text": f"对手「{lbl}」攻击{tgt_suffix}",
                                    "played_cid": src_cid,
                                    "card_type": ctype,
                                    "turn": turn_no,
                                    "board_snap": board_snap,
                                    "own_seen": own_c,
                                    "opp_seen": opp_c,
                                    "extra": {
                                        "actor": "opponent",
                                        "card_id": src_cid,
                                        "card_type": ctype,
                                        "source_entity_id": src_eid,
                                        "target_entity_id": tgt_eid,
                                    },
                                }
                            )
                        except Exception:
                            pass
                elif btype == "POWER" and not getattr(state, "is_my_turn", True):
                    if ctype in ("HERO_POWER", "LOCATION"):
                        self.flush(state)
                        pre = self._snapshot(state)
                        if pre is not None:
                            lbl = src_lbl or _safe_zh(src_cid, fallback_name) or ("英雄技能" if ctype == "HERO_POWER" else "地标")
                            action_type = "OPP_HERO_POWER" if ctype == "HERO_POWER" else "OPP_USE_LOCATION"
                            prefix = "对手使用英雄技能" if ctype == "HERO_POWER" else "对手激活地标"
                            board_snap, own_c, opp_c, turn_no = pre
                            try:
                                self._on_action(
                                    {
                                        "phase": "OPP_ACTION",
                                        "action_type": action_type,
                                        "action_text": f"{prefix}「{lbl}」{tgt_suffix}",
                                        "played_cid": src_cid,
                                        "card_type": ctype,
                                        "turn": turn_no,
                                        "board_snap": board_snap,
                                        "own_seen": own_c,
                                        "opp_seen": opp_c,
                                        "extra": {
                                            "actor": "opponent",
                                            "card_id": src_cid,
                                            "card_type": ctype,
                                            "source_entity_id": src_eid,
                                            "target_entity_id": tgt_eid,
                                        },
                                    }
                                )
                            except Exception:
                                pass
            self._block_depth += 1
            return

        if ltype == LOG_LINE_BLOCK_START_TRIGGER:
            self._block_depth += 1
            return

        if ltype == LOG_LINE_SHOW_ENTITY:
            if (
                self._pending_play is not None
                and str(info.get("entity") or "") == str(self._pending_play.get("src_eid") or "")
            ):
                cid = str(info.get("card") or "").strip()
                if cid:
                    self._pending_play["card_id"] = cid
                    self._pending_play["card_type"] = _lookup_card_type(cid)
                    self.flush(state)
            return

        if ltype == LOG_LINE_BLOCK_END:
            if self._block_depth > 0:
                self._block_depth -= 1
            if self._block_depth == 0 and self._pending_play is not None:
                self.flush(state)
            return

        if (
            ltype == LOG_LINE_TAG_CHANGE
            and info.get("entity") == "GameEntity"
            and info.get("tag") == "STEP"
            and info.get("value") == "MAIN_END"
            and getattr(state, "available", False)
            and getattr(state, "my_entity_id", None)
            and not getattr(state, "is_my_turn", True)
        ):
            cur_t = int(getattr(state, "game_num_turns_in_play", 0) or 0)
            if cur_t > 0 and cur_t != self._last_opp_end_turn:
                self._last_opp_end_turn = cur_t
                self.flush(state)
                pre = self._snapshot(state)
                if pre is not None:
                    board_snap, own_c, opp_c, turn_no = pre
                    try:
                        self._on_action(
                            {
                                "phase": "OPP_ACTION",
                                "action_type": "OPP_END_TURN",
                                "action_text": "对手结束回合",
                                "played_cid": "",
                                "card_type": "",
                                "turn": turn_no,
                                "board_snap": board_snap,
                                "own_seen": own_c,
                                "opp_seen": opp_c,
                                "extra": {"actor": "opponent"},
                            }
                        )
                    except Exception:
                        pass
