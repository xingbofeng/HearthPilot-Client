# -*- coding: utf-8 -*-
"""Modular dynamic match counters, graveyard/resurrect pool, burned/discarded tracker, & turn timer.

Inspired by modern open-source Hearthstone trackers (`RedHatter/Graveyard`, `Firestone`, `Topstone`):
- Counters are strictly contextual and only appear when relevant to the player's class/deck/board.
- Graveyard separates 4 distinct pure-log trajectories:
  1. Resurrect Pool (`PLAY -> GRAVEYARD` minions with exact per-minion resurrect `%`, Deathrattle, Reborn, Races)
  2. Cast Spells Pool (grouped by spell with school tags for Rewind / Rommath / Dawngrasp / Zul'jin)
  3. Burned Cards (`DECK -> GRAVEYARD` overdraw / mill with turn number)
  4. Discarded Cards (`HAND -> GRAVEYARD` without being played, with turn number)
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable, Optional

from .related_cards import (
    CTHUN_BE_SHORT_LABELS,
    CTHUN_BE_SKILL_ALIASES,
    CTHUN_BE_SKILLS,
    CTHUN_DMF_PIECES,
    canonical_base_id,
)


SPELL_SCHOOL_ZH: dict[str, str] = {
    "ARCANE": "奥术",
    "FIRE": "火焰",
    "FROST": "冰霜",
    "NATURE": "自然",
    "HOLY": "神圣",
    "SHADOW": "暗影",
    "FEL": "邪能",
}

RACE_ZH: dict[str, str] = {
    "BEAST": "野兽",
    "DEMON": "恶魔",
    "DRAGON": "龙",
    "ELEMENTAL": "元素",
    "MECHANICAL": "机械",
    "MECH": "机械",
    "MURLOC": "鱼人",
    "NAGA": "纳迦",
    "PIRATE": "海盗",
    "QUILBOAR": "野猪人",
    "TOTEM": "图腾",
    "UNDEAD": "亡灵",
    "DRAENEI": "德莱尼",
    "ALL": "全部",
}

_NOZDORMU_IDS = frozenset({"EX1_560", "CORE_EX1_560", "CS3_035", "VAN_EX1_560"})
_RE_HTML_TAGS = re.compile(r"<[^>]+>")

# Card mechanics / text markers that opt a deck into specific modular counters
_EXCAVATE_KW = ("EXCAVATE", "发掘")
_IMBUE_KW = ("IMBUE", "灌注")
_DARK_GIFT_KW = ("DARK_GIFT", "黑暗之赐")
_STARSHIP_KW = ("STARSHIP", "STARSHIP_PIECE", "星舰")

_LIBRAM_BATTLECRY_DISCOUNT: dict[str, int] = {
    "BT_020": 1,   # 奥尔多侍从 (-1)
    "BT_026": 2,   # 奥尔多真理追寻者 (-2)
    "GDB_721": 1,  # 星际旅行者 (战吼 -1)
    "GDB_726": 1,  # 斩星巨刃 (战吼 -1)
}
_LIBRAM_DEATHRATTLE_DISCOUNT: dict[str, int] = {
    "GDB_721": 1,  # 星际旅行者 (亡语 -1)
    "GDB_726": 1,  # 斩星巨刃 (亡语 -1)
}


def _card_races(meta: dict[str, Any]) -> set[str]:
    races: set[str] = set()
    raw_races = meta.get("races")
    if isinstance(raw_races, list):
        for r in raw_races:
            if r:
                races.add(str(r).upper())
    single = meta.get("race")
    if single:
        races.add(str(single).upper())
    return races


def _card_mechanics(meta: dict[str, Any]) -> set[str]:
    mechs = {str(m).upper() for m in (meta.get("mechanics") or ()) if m}
    for ref in (meta.get("referencedTags") or ()):
        if ref:
            mechs.add(f"REF_{str(ref).upper()}")
    return mechs


def _card_has_hint(meta: dict[str, Any], keywords: tuple[str, ...]) -> bool:
    raw_mechs = {str(m).upper() for m in (meta.get("mechanics") or ()) if m}
    text = str(meta.get("text") or "")
    for kw in keywords:
        if kw in raw_mechs or kw in text:
            return True
    return False


class MatchCountersTracker:
    """Tracks contextual counters, graveyard resurrect pools, cast spells, burned/discarded cards, & turn timer."""

    def __init__(self, card_lookup: Optional[Callable[[str], Optional[dict[str, Any]]]] = None) -> None:
        self._card_lookup = card_lookup
        self.reset()

    def reset(self) -> None:
        # Graveyard deaths: list of (entity_id, card_id)
        self._my_dead_minions: list[tuple[str, str]] = []
        self._oppo_dead_minions: list[tuple[str, str]] = []
        self._dead_seen_eids: set[str] = set()

        # Cast spells: list of (turn, card_id, spell_school, entity_id)
        self._my_spells: list[tuple[int, str, str]] = []
        self._oppo_spells: list[tuple[int, str, str]] = []
        self._played_card_records: dict[str, dict[str, Any]] = {}
        self._countered_eids: set[str] = set()

        # Burned & Discarded cards: list of {"entity_id", "card_id", "kind", "turn"}
        self._my_losses: list[dict[str, Any]] = []
        self._oppo_losses: list[dict[str, Any]] = []
        self._loss_seen_keys: set[tuple[str, str]] = set()
        # Pending unrevealed burned/discarded entities waiting for SHOW_ENTITY: eid -> (is_mine, kind, round_num)
        self._pending_losses: dict[str, tuple[bool, str, int]] = {}

        # Elemental streak per side: set of player-turn numbers where an Elemental was played
        self._my_elem_turns: set[int] = set()
        self._oppo_elem_turns: set[int] = set()

        # Contextual counts
        self._my_secrets_played: int = 0
        self._my_other_class_played: int = 0
        self._my_excavates: int = 0
        self._my_imbues: int = 0
        self._my_dark_gifts: int = 0
        self._my_overload_cards: int = 0
        self._my_starships_launched: int = 0
        self._my_starship_pieces: list[tuple[int, int]] = []
        self._my_cards_played_this_turn: int = 0
        self._my_cards_played_turn_num: int = -1

        # 2026 C'Thun (Black Empire 4 skills) & Darkmoon C'Thun (4 pieces), Cataclysm Herald (`兆示`), & Libram discount
        self._my_cthun_be_skills: set[str] = set()
        self._oppo_cthun_be_skills: set[str] = set()
        self._my_cthun_dmf_pieces: set[str] = set()
        self._oppo_cthun_dmf_pieces: set[str] = set()
        self._my_heralds: int = 0
        self._oppo_heralds: int = 0
        self._my_libram_discount: int = 0

        # Turn timer
        self._turn_start_mono: float = 0.0
        self._turn_is_mine: Optional[bool] = None
        self._my_total_think_sec: float = 0.0
        self._oppo_total_think_sec: float = 0.0
        self._active_turn_num: int = 0

    @property
    def my_cthun_be_skills(self) -> set[str]:
        return set(self._my_cthun_be_skills)

    @property
    def oppo_cthun_be_skills(self) -> set[str]:
        return set(self._oppo_cthun_be_skills)

    @property
    def my_cthun_dmf_pieces(self) -> set[str]:
        return set(self._my_cthun_dmf_pieces)

    @property
    def oppo_cthun_dmf_pieces(self) -> set[str]:
        return set(self._oppo_cthun_dmf_pieces)

    def on_subcard_triggered(self, card_id: str, is_mine: bool) -> None:
        """Record triggered sub-skill tokens such as 2026 Black Empire C'Thun's 4 skills (`BE_013t1..t4`)."""
        b_cid = canonical_base_id(card_id)
        mapped = CTHUN_BE_SKILL_ALIASES.get(b_cid)
        if mapped:
            (self._my_cthun_be_skills if is_mine else self._oppo_cthun_be_skills).add(mapped)

    def _meta(self, card_id: str) -> dict[str, Any]:
        if not card_id or self._card_lookup is None:
            return {}
        return self._card_lookup(card_id) or {}

    def on_turn_start(self, is_my_turn: bool, turn_num: int, now_mono: Optional[float] = None) -> None:
        now = time.monotonic() if now_mono is None else float(now_mono)
        if self._turn_start_mono > 0.0 and self._turn_is_mine is not None:
            elapsed = max(0.0, min(180.0, now - self._turn_start_mono))
            if self._turn_is_mine:
                self._my_total_think_sec += elapsed
            else:
                self._oppo_total_think_sec += elapsed
        self._turn_start_mono = now
        self._turn_is_mine = bool(is_my_turn)
        self._active_turn_num = int(turn_num or 0)
        if is_my_turn:
            self._my_cards_played_this_turn = 0
            self._my_cards_played_turn_num = self._active_turn_num

    def on_card_played(
        self,
        entity_id: str,
        is_mine: bool,
        log_state: Any,
        *,
        my_hero_class: str = "",
    ) -> None:
        eid = str(entity_id)
        if eid in self._countered_eids or eid in self._played_card_records:
            return
        ent = log_state.entity_dict.get(eid)
        if ent is None:
            return
        if (
            int(ent.query_tag("CANT_PLAY") or 0) > 0
            or int(ent.query_tag("231") or 0) > 0
            or int(ent.query_tag("COUNTERED") or 0) > 0
        ):
            self._countered_eids.add(eid)
            return
        card_id = str(getattr(ent, "card_id", "") or "")
        if not card_id:
            return
        meta = self._meta(card_id)
        turn = max(1, int(getattr(log_state, "game_num_turns_in_play", 1) or 1))
        round_num = max(1, (turn + 1) // 2)
        raw_ctype = str(ent.cardtype or "").upper()
        if raw_ctype not in ("MINION", "SPELL", "WEAPON", "LOCATION", "HERO", "HERO_POWER"):
            raw_ctype = str(meta.get("type") or "").upper()
        ctype = raw_ctype
        raw_mechs = {str(m).upper() for m in (meta.get("mechanics") or ()) if m}

        if is_mine:
            if self._my_cards_played_turn_num != turn:
                self._my_cards_played_turn_num = turn
                self._my_cards_played_this_turn = 0
            self._my_cards_played_this_turn += 1

        spell_entry: Optional[tuple[int, str, str]] = None
        secret_inc = False
        if ctype == "SPELL":
            school = str(meta.get("spellSchool") or "").upper()
            spell_entry = (round_num, card_id, school)
            (self._my_spells if is_mine else self._oppo_spells).append(spell_entry)
            if is_mine and "SECRET" in raw_mechs:
                self._my_secrets_played += 1
                secret_inc = True

        races = _card_races(meta)
        elem_added = False
        if "ELEMENTAL" in races or "ALL" in races:
            target_elem = self._my_elem_turns if is_mine else self._oppo_elem_turns
            if round_num not in target_elem:
                target_elem.add(round_num)
                elem_added = True

        other_cls_inc = False
        exc_inc = False
        imb_inc = False
        dg_inc = False
        ovl_inc = False
        herald_inc = False
        libram_inc = 0
        dmf_piece_added = ""

        b_cid = canonical_base_id(card_id)
        clean_txt = _RE_HTML_TAGS.sub("", str(meta.get("text") or ""))
        if b_cid in CTHUN_BE_SKILL_ALIASES:
            (self._my_cthun_be_skills if is_mine else self._oppo_cthun_be_skills).add(
                CTHUN_BE_SKILL_ALIASES[b_cid]
            )
        if b_cid in CTHUN_DMF_PIECES:
            target_dmf = self._my_cthun_dmf_pieces if is_mine else self._oppo_cthun_dmf_pieces
            if b_cid not in target_dmf:
                target_dmf.add(b_cid)
                dmf_piece_added = b_cid

        has_dr_only_herald = ("亡语：兆示" in clean_txt or "亡语:兆示" in clean_txt) and "战吼：兆示" not in clean_txt
        if not has_dr_only_herald and ("兆示{0}" in clean_txt or int(ent.query_tag("HERALD") or 0) > 0):
            if is_mine:
                self._my_heralds += 1
            else:
                self._oppo_heralds += 1
            herald_inc = True

        if is_mine:
            card_cls = str(meta.get("cardClass") or "").upper()
            if my_hero_class and card_cls and card_cls not in ("NEUTRAL", my_hero_class.upper()):
                self._my_other_class_played += 1
                other_cls_inc = True
            if _card_has_hint(meta, _EXCAVATE_KW):
                self._my_excavates += 1
                exc_inc = True
            if _card_has_hint(meta, _IMBUE_KW):
                self._my_imbues += 1
                imb_inc = True
            if _card_has_hint(meta, _DARK_GIFT_KW):
                self._my_dark_gifts += 1
                dg_inc = True
            if "OVERLOAD" in raw_mechs or int(ent.query_tag("OVERLOAD") or 0) > 0:
                self._my_overload_cards += 1
                ovl_inc = True
            if "STARSHIP" in raw_mechs and "STARSHIP_PIECE" not in raw_mechs:
                self._my_starships_launched += 1
                self._my_starship_pieces.clear()
            lib_d = _LIBRAM_BATTLECRY_DISCOUNT.get(b_cid, 0)
            if lib_d > 0:
                self._my_libram_discount += lib_d
                libram_inc = lib_d

        self._played_card_records[eid] = {
            "is_mine": bool(is_mine),
            "turn": turn,
            "round_num": round_num,
            "spell_entry": spell_entry,
            "secret_inc": secret_inc,
            "elem_added": elem_added,
            "other_cls_inc": other_cls_inc,
            "exc_inc": exc_inc,
            "imb_inc": imb_inc,
            "dg_inc": dg_inc,
            "ovl_inc": ovl_inc,
            "herald_inc": herald_inc,
            "libram_inc": libram_inc,
            "dmf_piece_added": dmf_piece_added,
        }

    def on_card_countered(self, entity_id: str) -> None:
        """Roll back any spell-pool / counter side effects if a played card was countered (Okani / Counterspell)."""
        eid = str(entity_id)
        self._countered_eids.add(eid)
        rec = self._played_card_records.pop(eid, None)
        if rec is None:
            return
        is_mine = bool(rec["is_mine"])
        spell_entry = rec.get("spell_entry")
        if spell_entry is not None:
            pool = self._my_spells if is_mine else self._oppo_spells
            for idx in range(len(pool) - 1, -1, -1):
                if pool[idx] == spell_entry:
                    pool.pop(idx)
                    break
        if rec.get("elem_added"):
            (self._my_elem_turns if is_mine else self._oppo_elem_turns).discard(int(rec["round_num"]))
        if rec.get("dmf_piece_added"):
            (self._my_cthun_dmf_pieces if is_mine else self._oppo_cthun_dmf_pieces).discard(
                str(rec["dmf_piece_added"])
            )
        if rec.get("herald_inc"):
            if is_mine and self._my_heralds > 0:
                self._my_heralds -= 1
            elif not is_mine and self._oppo_heralds > 0:
                self._oppo_heralds -= 1
        if is_mine:
            if rec.get("secret_inc") and self._my_secrets_played > 0:
                self._my_secrets_played -= 1
            if rec.get("other_cls_inc") and self._my_other_class_played > 0:
                self._my_other_class_played -= 1
            if rec.get("exc_inc") and self._my_excavates > 0:
                self._my_excavates -= 1
            if rec.get("imb_inc") and self._my_imbues > 0:
                self._my_imbues -= 1
            if rec.get("dg_inc") and self._my_dark_gifts > 0:
                self._my_dark_gifts -= 1
            if rec.get("ovl_inc") and self._my_overload_cards > 0:
                self._my_overload_cards -= 1
            lib_rollback = int(rec.get("libram_inc") or 0)
            if lib_rollback > 0:
                self._my_libram_discount = max(0, self._my_libram_discount - lib_rollback)

    def on_minion_died(self, entity_id: str, is_mine: bool, card_id: str, log_state: Any) -> None:
        eid = str(entity_id)
        cid = str(card_id or "").strip()
        if not cid or eid in self._dead_seen_eids:
            return
        self._dead_seen_eids.add(eid)
        (self._my_dead_minions if is_mine else self._oppo_dead_minions).append((eid, cid))
        ent = log_state.entity_dict.get(eid)
        silenced = int(ent.query_tag("SILENCED") or 0) > 0 if ent is not None else False
        meta = self._meta(cid)
        clean_txt = _RE_HTML_TAGS.sub("", str(meta.get("text") or ""))
        b_cid = canonical_base_id(cid)
        if not silenced and ("亡语：兆示" in clean_txt or "亡语:兆示" in clean_txt):
            if is_mine:
                self._my_heralds += 1
            else:
                self._oppo_heralds += 1
        if is_mine:
            raw_mechs = {str(m).upper() for m in (meta.get("mechanics") or ()) if m}
            if "STARSHIP_PIECE" in raw_mechs and not silenced:
                atk = int(ent.query_tag("ATK") or meta.get("attack") or 0) if ent is not None else int(meta.get("attack") or 0)
                hp = int(ent.query_tag("HEALTH") or meta.get("health") or 0) if ent is not None else int(meta.get("health") or 0)
                self._my_starship_pieces.append((max(0, atk), max(0, hp)))
            if not silenced and b_cid in _LIBRAM_DEATHRATTLE_DISCOUNT:
                self._my_libram_discount += _LIBRAM_DEATHRATTLE_DISCOUNT[b_cid]

    def on_weapon_destroyed(self, entity_id: str, is_mine: bool, card_id: str, log_state: Any) -> None:
        """Handle weapon destruction Deathrattles (e.g. `GDB_726` 斩星巨刃 Libram `-1`)."""
        eid = str(entity_id)
        cid = str(card_id or "").strip()
        if not cid or eid in self._dead_seen_eids:
            return
        self._dead_seen_eids.add(eid)
        if is_mine:
            b_cid = canonical_base_id(cid)
            if b_cid in _LIBRAM_DEATHRATTLE_DISCOUNT:
                self._my_libram_discount += _LIBRAM_DEATHRATTLE_DISCOUNT[b_cid]

    def on_card_lost(
        self,
        entity_id: str,
        is_mine: bool,
        card_id: str,
        kind: str,
        log_state: Any,
    ) -> None:
        """Record a burned (`DECK -> GRAVEYARD`) or discarded (`HAND -> GRAVEYARD`) card."""
        if kind not in ("burned", "discarded"):
            return
        eid = str(entity_id)
        turn = max(1, int(getattr(log_state, "game_num_turns_in_play", 1) or 1))
        round_num = max(1, (turn + 1) // 2)
        cid = str(card_id or "").strip()
        if not cid:
            self._pending_losses[eid] = (bool(is_mine), kind, round_num)
            return
        self._commit_card_loss(eid, bool(is_mine), cid, kind, round_num)

    def on_entity_revealed(self, entity_id: str, card_id: str) -> None:
        """Resolve any pending burned/discarded entity whose `SHOW_ENTITY` arrived after `ZONE=GRAVEYARD`."""
        eid = str(entity_id)
        cid = str(card_id or "").strip()
        if eid in self._pending_losses and cid:
            is_mine, kind, round_num = self._pending_losses.pop(eid)
            self._commit_card_loss(eid, is_mine, cid, kind, round_num)

    def _commit_card_loss(
        self,
        eid: str,
        is_mine: bool,
        cid: str,
        kind: str,
        round_num: int,
    ) -> None:
        dedup_key = (eid, kind)
        if dedup_key in self._loss_seen_keys:
            return
        meta = self._meta(cid)
        ctype = str(meta.get("type") or "").upper()
        if ctype in ("ENCHANTMENT", "HERO_POWER", "PLAYER", "GAME"):
            return
        self._loss_seen_keys.add(dedup_key)
        entry = {
            "entity_id": eid,
            "card_id": cid,
            "name_zh": str(meta.get("name") or cid),
            "cost": int(meta.get("cost") or 0),
            "rarity": str(meta.get("rarity") or "COMMON").upper(),
            "card_class": str(meta.get("cardClass") or "NEUTRAL").upper(),
            "kind": kind,  # "burned" | "discarded"
            "kind_zh": "爆牌" if kind == "burned" else "弃牌",
            "turn": round_num,
        }
        target = self._my_losses if is_mine else self._oppo_losses
        if len(target) < 60:
            target.append(entry)

    def _group_resurrect_minions(self, pairs: list[tuple[str, str]]) -> list[dict[str, Any]]:
        total_dead = len(pairs)
        counts: dict[str, int] = {}
        for _eid, cid in pairs:
            counts[cid] = counts.get(cid, 0) + 1
        rows: list[dict[str, Any]] = []
        for cid, cnt in counts.items():
            meta = self._meta(cid)
            raw_mechs = {str(m).upper() for m in (meta.get("mechanics") or ()) if m}
            text = str(meta.get("text") or "")
            races = sorted(_card_races(meta))
            races_zh = [RACE_ZH.get(r, r) for r in races if r in RACE_ZH]
            rows.append({
                "card_id": cid,
                "name_zh": str(meta.get("name") or cid),
                "cost": int(meta.get("cost") or 0),
                "atk": int(meta.get("attack") or 0),
                "hp": int(meta.get("health") or 0),
                "rarity": str(meta.get("rarity") or "COMMON").upper(),
                "card_class": str(meta.get("cardClass") or "NEUTRAL").upper(),
                "count": cnt,
                "resurrect_pct": round(100.0 * cnt / total_dead, 1) if total_dead > 0 else 0.0,
                "has_deathrattle": ("DEATHRATTLE" in raw_mechs or "亡语：" in text or "亡语:" in text),
                "has_reborn": ("REBORN" in raw_mechs or "复生" in text),
                "races": races,
                "races_zh": races_zh,
            })
        rows.sort(key=lambda r: (-r["cost"], -r["count"], r["name_zh"]))
        return rows

    def _group_spells(self, spells: list[tuple[int, str, str]]) -> list[dict[str, Any]]:
        total = len(spells)
        counts: dict[str, int] = {}
        schools: dict[str, str] = {}
        for _turn, cid, school in spells:
            counts[cid] = counts.get(cid, 0) + 1
            if school and cid not in schools:
                schools[cid] = school
        rows: list[dict[str, Any]] = []
        for cid, cnt in counts.items():
            meta = self._meta(cid)
            sc = schools.get(cid) or str(meta.get("spellSchool") or "").upper()
            rows.append({
                "card_id": cid,
                "name_zh": str(meta.get("name") or cid),
                "cost": int(meta.get("cost") or 0),
                "rarity": str(meta.get("rarity") or "COMMON").upper(),
                "card_class": str(meta.get("cardClass") or "NEUTRAL").upper(),
                "spell_school": sc,
                "spell_school_zh": SPELL_SCHOOL_ZH.get(sc, ""),
                "count": cnt,
                "pool_pct": round(100.0 * cnt / total, 1) if total > 0 else 0.0,
            })
        rows.sort(key=lambda r: (r["cost"], -r["count"], r["name_zh"]))
        return rows

    def _elemental_streak(self, elem_turns: set[int], current_round: int) -> tuple[int, bool]:
        played_this = current_round in elem_turns
        cursor = current_round if played_this else (current_round - 1)
        streak = 0
        while cursor >= 1 and cursor in elem_turns:
            streak += 1
            cursor -= 1
        return streak, played_this

    def _has_nozdormu_in_play(self, log_state: Any) -> bool:
        for ent in log_state.entity_dict.values():
            if ent.query_tag("ZONE") == "PLAY" and getattr(ent, "card_id", "") in _NOZDORMU_IDS:
                return True
        return False

    def turn_timer_snapshot(self, log_state: Any, now_mono: Optional[float] = None) -> dict[str, Any]:
        now = time.monotonic() if now_mono is None else float(now_mono)
        turn = max(0, int(getattr(log_state, "game_num_turns_in_play", 0) or 0))
        is_my_turn = False
        try:
            is_my_turn = bool(log_state.available and log_state.is_my_turn)
        except Exception:
            pass
        if self._has_nozdormu_in_play(log_state):
            limit = 15
        elif turn <= 2:
            limit = 45
        else:
            limit = 75
        elapsed = max(0.0, now - self._turn_start_mono) if self._turn_start_mono > 0.0 else 0.0
        remaining = max(0, int(round(limit - elapsed)))
        return {
            "active": self._turn_start_mono > 0.0 and not bool(getattr(log_state, "is_end", False)),
            "is_my_turn": is_my_turn,
            "turn": turn,
            "limit_sec": limit,
            "elapsed_sec": int(elapsed),
            "remaining_sec": remaining,
            "rope_warning": self._turn_start_mono > 0.0 and remaining <= 15,
            "my_total_sec": int(self._my_total_think_sec + (elapsed if self._turn_is_mine else 0.0)),
            "oppo_total_sec": int(self._oppo_total_think_sec + (elapsed if self._turn_is_mine is False else 0.0)),
        }

    def counters_snapshot(
        self,
        log_state: Any,
        *,
        my_hero_class: str = "",
        deck_card_ids: list[str] | tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        """Return ONLY contextually relevant counters for this match."""
        items: list[dict[str, Any]] = []
        cls_u = str(my_hero_class or "").upper()
        turn = max(1, int(getattr(log_state, "game_num_turns_in_play", 1) or 1))
        round_num = max(1, (turn + 1) // 2)

        deck_metas = [self._meta(cid) for cid in deck_card_ids if cid]

        # 1. Death Knight Corpses (`CORPSES`=2186 cumulative gained, `CORPSES_SPENT_THIS_GAME`=2639 cumulative spent)
        my_ent = log_state.entity_dict.get(log_state.my_entity_id) if getattr(log_state, "available", False) else None
        corpses_total = (
            int(my_ent.query_tag("CORPSES") or my_ent.query_tag("2186") or 0)
            if my_ent is not None
            else 0
        )
        corpses_spent = (
            max(
                int(my_ent.query_tag("CORPSES_SPENT_THIS_GAME") or my_ent.query_tag("2639") or 0),
                int(my_ent.query_tag("CORPSES_SPENT_ABOVE_CORPSE_COUNTER") or 0),
            )
            if my_ent is not None
            else 0
        )
        has_corpse_card = any("尸体" in str(m.get("text") or "") for m in deck_metas)
        if cls_u == "DEATHKNIGHT" or corpses_spent > 0 or has_corpse_card:
            avail = max(0, corpses_total - corpses_spent)
            items.append({
                "key": "corpses",
                "label": "尸体",
                "value": f"{avail}/{corpses_total}",
                "detail": f"可用 {avail} · 本局累计 {corpses_total} · 已消耗 {corpses_spent}",
                "tone": "blue",
            })

        # 2. Starship pieces / launches
        has_starship = bool(self._my_starship_pieces or self._my_starships_launched) or any(
            _card_has_hint(m, _STARSHIP_KW) for m in deck_metas
        )
        if has_starship:
            s_atk = sum(a for a, _ in self._my_starship_pieces)
            s_hp = sum(h for _, h in self._my_starship_pieces)
            pieces = len(self._my_starship_pieces)
            val = f"{s_atk}/{s_hp}" if pieces > 0 else f"已发射 {self._my_starships_launched}"
            items.append({
                "key": "starship",
                "label": "星舰",
                "value": val,
                "detail": f"已累计组件 {pieces} 件（预览 {s_atk}/{s_hp}）· 已发射 {self._my_starships_launched} 次",
                "tone": "purple",
            })

        # 3. Elemental streak
        elem_in_deck = sum(1 for m in deck_metas if "ELEMENTAL" in _card_races(m))
        streak, played_this = self._elemental_streak(self._my_elem_turns, round_num)
        if elem_in_deck >= 4 or streak > 0:
            items.append({
                "key": "elemental",
                "label": "元素连击",
                "value": f"{streak}回合" + (" ✓" if played_this else ""),
                "detail": "本回合已延续元素链" if played_this else "本回合尚未打出元素",
                "tone": "emerald" if played_this else "amber",
            })

        # 4. Spell schools & spells played
        my_schools = sorted({sc for _t, _cid, sc in self._my_spells if sc})
        if len(my_schools) >= 2 or len(self._my_spells) >= 3:
            zh_schools = [SPELL_SCHOOL_ZH.get(s, s) for s in my_schools]
            items.append({
                "key": "spell_schools",
                "label": "派系/法术",
                "value": f"{len(my_schools)}派系·{len(self._my_spells)}法",
                "detail": f"已施放法术 {len(self._my_spells)} 次（派系：{'、'.join(zh_schools) if zh_schools else '无派系'}）",
                "tone": "cyan",
            })

        # 5. Excavate
        excavate_tag = int(my_ent.query_tag("EXCAVATE_TIER") or 0) if my_ent is not None else 0
        excavate_cnt = max(self._my_excavates, excavate_tag)
        if excavate_cnt > 0 or any(_card_has_hint(m, _EXCAVATE_KW) for m in deck_metas):
            tier = ((excavate_cnt - 1) % 4) + 1 if excavate_cnt > 0 else 0
            items.append({
                "key": "excavate",
                "label": "发掘",
                "value": f"{excavate_cnt}次 (T{tier})",
                "detail": f"本局已发掘 {excavate_cnt} 次",
                "tone": "amber",
            })

        # 6. 2026 Black Empire C'Thun (`BE_013` 4 skills), Darkmoon C'Thun (`DMF_254` 4 pieces), Classic C'Thun (`OG_280`)
        deck_bases = {canonical_base_id(cid) for cid in deck_card_ids if cid}
        has_be_cthun = (
            bool(self._my_cthun_be_skills)
            or "BE_013" in deck_bases
            or any("克苏恩" in str(m.get("text") or "") and str(m.get("id") or "").startswith("BE_") for m in deck_metas)
        )
        if has_be_cthun:
            done_n = len(self._my_cthun_be_skills)
            missing_lbls = [
                CTHUN_BE_SHORT_LABELS[s] for s in CTHUN_BE_SKILLS if s not in self._my_cthun_be_skills
            ]
            items.append({
                "key": "cthun_skills",
                "label": "克苏恩",
                "value": "4/4 四倍✓" if done_n >= 4 else f"{done_n}/4 技能",
                "detail": (
                    "已触发全部 4 项克苏恩技能，四倍战吼已就绪！"
                    if done_n >= 4
                    else f"已触发 {done_n}/4 项技能（缺：{'、'.join(missing_lbls)}）"
                ),
                "tone": "emerald" if done_n >= 4 else "purple",
            })

        if self._my_cthun_dmf_pieces or "DMF_254" in deck_bases:
            p_n = len(self._my_cthun_dmf_pieces)
            items.append({
                "key": "cthun_pieces",
                "label": "古神碎片",
                "value": "4/4 已拼合" if p_n >= 4 else f"{p_n}/4",
                "detail": f"暗月克苏恩碎片已打出 {p_n}/4 张",
                "tone": "emerald" if p_n >= 4 else "purple",
            })

        cthun_atk_b = int(my_ent.query_tag("CTHUN_ATTACK_BUFF") or 0) if my_ent is not None else 0
        cthun_hp_b = int(my_ent.query_tag("CTHUN_HEALTH_BUFF") or 0) if my_ent is not None else 0
        if cthun_atk_b > 0 or cthun_hp_b > 0 or "OG_280" in deck_bases:
            items.append({
                "key": "cthun_classic",
                "label": "克苏恩身材",
                "value": f"{6 + cthun_atk_b}/{6 + cthun_hp_b}",
                "detail": f"克苏恩当前属性 {6 + cthun_atk_b}/{6 + cthun_hp_b}",
                "tone": "purple",
            })

        # 7. 2026 Cataclysm Herald (`兆示` -> Deathwing upgrade tier)
        if self._my_heralds > 0 or any("兆示" in str(m.get("text") or "") for m in deck_metas):
            htier = min(3, 1 + self._my_heralds // 2)
            items.append({
                "key": "herald",
                "label": "兆示",
                "value": f"{self._my_heralds}次 ({htier}阶)",
                "detail": f"本局已兆示 {self._my_heralds} 次（灭世者死亡之翼当前 {htier} 阶）",
                "tone": "emerald" if self._my_heralds >= 4 else "amber",
            })

        # 8. Libram (`圣契`) cumulative cost reduction
        has_librams = self._my_libram_discount > 0 or any(
            "圣契" in str(m.get("name") or "") or "圣契" in str(m.get("text") or "")
            for m in deck_metas
        )
        if has_librams:
            items.append({
                "key": "libram",
                "label": "圣契减费",
                "value": f"-{self._my_libram_discount}费",
                "detail": f"本局圣契法力值消耗已累计减少 {self._my_libram_discount} 点",
                "tone": "emerald" if self._my_libram_discount >= 3 else "amber",
            })

        # 9. Imbue / Dark Gift / Other Class / Secrets
        if self._my_imbues > 0 or any(_card_has_hint(m, _IMBUE_KW) for m in deck_metas):
            items.append({
                "key": "imbue",
                "label": "灌注",
                "value": f"{self._my_imbues}次",
                "detail": f"本局已触发灌注 {self._my_imbues} 次",
                "tone": "emerald",
            })
        if self._my_dark_gifts > 0 or any(_card_has_hint(m, _DARK_GIFT_KW) for m in deck_metas):
            items.append({
                "key": "dark_gift",
                "label": "黑暗之赐",
                "value": f"{self._my_dark_gifts}次",
                "detail": f"本局已使用黑暗之赐 {self._my_dark_gifts} 次",
                "tone": "purple",
            })
        if self._my_other_class_played > 0:
            items.append({
                "key": "other_class",
                "label": "异职业牌",
                "value": str(self._my_other_class_played),
                "detail": f"本局已打出 {self._my_other_class_played} 张非本职业卡牌",
                "tone": "slate",
            })
        if self._my_secrets_played > 0:
            items.append({
                "key": "secrets_played",
                "label": "已挂奥秘",
                "value": str(self._my_secrets_played),
                "detail": f"本局我方已打出 {self._my_secrets_played} 张奥秘",
                "tone": "pink",
            })
        return items[:8]

    def graveyard_snapshot(self) -> dict[str, Any]:
        return {
            "my_minions": self._group_resurrect_minions(self._my_dead_minions),
            "my_minion_total": len(self._my_dead_minions),
            "oppo_minions": self._group_resurrect_minions(self._oppo_dead_minions),
            "oppo_minion_total": len(self._oppo_dead_minions),
            "my_spells": self._group_spells(self._my_spells),
            "oppo_spells": self._group_spells(self._oppo_spells),
            "my_spells_total": len(self._my_spells),
            "oppo_spells_total": len(self._oppo_spells),
            "my_spell_schools": [
                SPELL_SCHOOL_ZH.get(s, s) for s in sorted({sc for _, _, sc in self._my_spells if sc})
            ],
            "oppo_spell_schools": [
                SPELL_SCHOOL_ZH.get(s, s) for s in sorted({sc for _, _, sc in self._oppo_spells if sc})
            ],
            "my_burned_discarded": list(reversed(self._my_losses)),
            "oppo_burned_discarded": list(reversed(self._oppo_losses)),
            "my_loss_total": len(self._my_losses),
            "oppo_loss_total": len(self._oppo_losses),
        }
