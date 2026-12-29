# -*- coding: utf-8 -*-
"""Arena next-turn opponent high-threat card watch (`PopularCards` inspired).

Given the opponent's class and next-turn available mana, ranks the top 3-4 most dangerous
high-pick-rate AoE / removal / tempo-swing cards currently legal in the active Arena pool.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from .firestone_feed import default_firestone_arena_feed
from .hsreplay_feed import ArenaStatsSnapshot, default_arena_stats_feed, _load_default_cards_by_id

_RE_HTML = re.compile(r"<[^>]+>|\[x\]")
_RE_AOE = re.compile(r"对所有.{0,4}随从|对所有敌人|消灭所有|deal\s+\d+\s+damage\s+to\s+all", re.IGNORECASE)
_RE_HARD_REMOVAL = re.compile(r"消灭一个|消灭所有|变形|沉默|destroy\s+a|transform", re.IGNORECASE)
_RE_DIRECT_DMG = re.compile(r"造成\s*([3-9]|\d{2,})\s*点伤害|deal\s+([3-9]|\d{2,})\s+damage", re.IGNORECASE)


def _threat_category(card: dict[str, Any]) -> tuple[str, float]:
    """Return `(chinese_threat_tag, priority_multiplier)`."""
    ctype = str(card.get("type") or "").upper()
    text = _RE_HTML.sub("", str(card.get("text") or ""))
    mechs = {str(m).upper() for m in (card.get("mechanics") or ())}
    if _RE_AOE.search(text):
        return "AOE清场", 1.45
    if ctype == "SPELL" and _RE_HARD_REMOVAL.search(text):
        return "硬解", 1.32
    if ctype == "SPELL" and _RE_DIRECT_DMG.search(text):
        return "高伤解牌", 1.20
    if "SECRET" in mechs:
        return "奥秘", 1.10
    if ctype == "WEAPON":
        return "武器解场", 1.15
    if str(card.get("rarity") or "").upper() == "LEGENDARY":
        return "高危传说", 1.18
    return "高选率单卡", 0.92


def _canon_threat_id(cid: str) -> str:
    s = str(cid or "").strip()
    if s.startswith("CORE_"):
        return s[5:]
    if s.startswith("VAN_"):
        return s[4:]
    return s


def predict_arena_next_turn_threats(
    *,
    oppo_class: str,
    oppo_next_mana: int,
    arena_mode: str = "normal",
    limit: int = 4,
    oppo_seen_card_counts: Optional[Mapping[str, int]] = None,
    board_context: Optional[Mapping[str, Any]] = None,
    firestone_snapshot: Optional[ArenaStatsSnapshot] = None,
    hsreplay_snapshot: Optional[ArenaStatsSnapshot] = None,
    cards_by_id: Optional[dict[str, dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    """Return top high-pick-rate dangerous Arena cards playable by opponent next turn."""
    cls = str(oppo_class or "").strip().upper()
    mana = max(1, min(10, int(oppo_next_mana or 1)))
    if not cls:
        return []

    snap = firestone_snapshot
    if snap is None:
        try:
            snap = default_firestone_arena_feed().snapshot(arena_mode=arena_mode, allow_network=False)
        except Exception:
            snap = None
    if snap is None or not getattr(snap, "pool_card_ids", None):
        snap = hsreplay_snapshot
        if snap is None:
            try:
                snap = default_arena_stats_feed().snapshot(allow_network=False)
            except Exception:
                snap = None
    if snap is None or not getattr(snap, "pool_card_ids", None):
        return []

    bucket = snap.per_class.get(cls) or {}
    if not bucket:
        return []

    db = cards_by_id if cards_by_id is not None else _load_default_cards_by_id()
    min_cost = max(1, mana - 3) if mana >= 5 else 1

    seen_canons: dict[str, int] = {}
    if oppo_seen_card_counts:
        for scid, scnt in oppo_seen_card_counts.items():
            if scid and int(scnt or 0) > 0:
                ck = _canon_threat_id(str(scid))
                seen_canons[ck] = seen_canons.get(ck, 0) + int(scnt)

    bctx = dict(board_context or {})
    has_bctx = bool(board_context)
    my_minions = int(bctx.get("my_minion_count") or 0)
    my_low_hp = int(bctx.get("my_low_hp_minions") or 0)
    my_max_hp = int(bctx.get("my_max_minion_hp") or 0)
    my_ehp = int(bctx.get("my_effective_hp") or 30)

    candidates: list[tuple[float, dict[str, Any]]] = []
    seen_names: set[str] = set()
    for cid, st in bucket.items():
        meta = db.get(cid)
        if not meta:
            continue
        card_cls = str(meta.get("cardClass") or "NEUTRAL").upper()
        rarity_u = str(meta.get("rarity") or "COMMON").upper()
        # Focus primarily on opponent class cards (and elite neutral threats)
        if card_cls != cls and rarity_u != "LEGENDARY":
            continue
        cost = int(meta.get("cost") or 0)
        if cost > mana or cost < min_cost:
            continue
        if st.num_games < 40:
            continue

        tag, mult = _threat_category(meta)
        # Dynamic board-context weighting (only when live board_context is supplied)
        if has_bctx:
            if tag == "AOE清场":
                if my_minions == 0:
                    mult *= 0.62
                elif my_minions >= 3 or my_low_hp >= 2:
                    mult *= 1.32
            elif tag == "硬解":
                if my_minions == 0:
                    mult *= 0.68
                elif my_max_hp >= 6:
                    mult *= 1.28
            elif tag in ("高伤解牌", "武器解场") and my_ehp <= 12:
                mult *= 1.35

        # Posterior deduction for copies opponent has already played
        already_played = seen_canons.get(_canon_threat_id(cid), 0)
        played_factor = 1.0
        if already_played >= 1:
            if rarity_u == "LEGENDARY":
                played_factor = 0.28
            elif already_played >= 2:
                played_factor = 0.30
            else:
                played_factor = 0.58

        # Prefer Firestone draft pick_rate; fall back to popularity%
        rate = st.high_win_pick_rate if st.high_win_pick_rate is not None else (
            st.pick_rate if st.pick_rate is not None else min(95.0, float(st.popularity or 0.0))
        )
        if rate < 12.0 and tag == "高选率单卡":
            continue

        wr_boost = max(0.75, min(1.35, 1.0 + (float(st.drawn_win_rate) - float(snap.pool_median_drawn_wr)) * 0.03))
        cost_closeness = 1.15 if cost == mana else (1.05 if cost == mana - 1 else 0.92)
        rank_score = float(rate) * mult * wr_boost * cost_closeness * played_factor

        name_zh = str(meta.get("name") or cid)
        if name_zh in seen_names:
            continue
        seen_names.add(name_zh)
        candidates.append((
            rank_score,
            {
                "card_id": cid,
                "name_zh": name_zh,
                "cost": cost,
                "rarity": rarity_u,
                "threat_tag": tag,
                "pick_rate": round(float(rate), 1),
                "drawn_win_rate": round(float(st.drawn_win_rate), 1),
                "oppo_next_mana": mana,
                "seen_count": already_played,
            },
        ))

    candidates.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in candidates[: max(1, int(limit or 4))]]
