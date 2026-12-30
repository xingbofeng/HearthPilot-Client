# -*- coding: utf-8 -*-
"""Opponent hand slot metadata tracker and exposed opponent card list.

Pure-log, zero-memory-injection tracking of every card in the opponent's hand:
- Turn entered hand (`T1`, `T3`...)
- Mulligan kept (`M` / `留`)
- The Coin (`C` / `币`)
- Generated / created source (`G` / `衍` + creator card name)
- Returned from board to hand (`R` / `回`)
- Known revealed identity (`明` + card name & cost)
- Forged (`锻`), Traded (`交`), Dredged (`探`)

All state is bounded strictly to the current match and flushed on `CREATE_GAME`.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable, Optional


_COIN_CARD_IDS = frozenset({
    "GAME_005",
    "COIN_01",
    "CORE_GAME_005",
    "SW_059t",
    "VAC_955t",
})

_NON_PLAYABLE_CARD_TYPES = frozenset({
    "HERO",
    "HERO_POWER",
    "ENCHANTMENT",
    "PLAYER",
    "GAME",
    "MOVE_MINION_HOVER_TARGET",
})

_RE_COSMETIC_COIN_ID = re.compile(r"^[A-Z0-9]+_COIN\d*[A-Z]?$")
_RE_HTML_STRIP = re.compile(r"<[^>]+>|\[x\]|\s+")
_RE_COST_REDUCE = re.compile(r"法力值消耗减少[（(]?(\d+)[）)]?点|cost[s]?\s*\((\d+)\)\s*less", re.IGNORECASE)
_RE_COST_INCREASE = re.compile(r"法力值消耗增加[（(]?(\d+)[）)]?点|cost[s]?\s*\((\d+)\)\s*more", re.IGNORECASE)
_RE_COST_SET = re.compile(r"法力值消耗(?:变为|为)[（(]?(\d+)[）)]?点|cost[s]?\s*\((\d+)\)", re.IGNORECASE)
_RE_BUFF_BOTH = re.compile(r"\+(\d+)/\+(\d+)")
_RE_BUFF_ATK_ONLY = re.compile(r"获得\+(\d+)攻击力|\+(\d+)\s*attack", re.IGNORECASE)
_RE_BUFF_HP_ONLY = re.compile(r"\+(\d+)生命值|\+(\d+)\s*health", re.IGNORECASE)


def is_coin_entity(
    card_id: str = "",
    entity: Any = None,
    card_lookup: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
) -> bool:
    """Return True for The Coin including cosmetic skins (e.g. `TTN_COIN2` with `COIN_CARD=1`)."""
    if entity is not None:
        try:
            if str(entity.query_tag("COIN_CARD", "0") or "0") == "1":
                return True
        except Exception:
            pass
        if not card_id:
            card_id = str(getattr(entity, "card_id", "") or "")
    cid = str(card_id or "").strip()
    if not cid:
        return False
    cid_u = cid.upper()
    if cid in _COIN_CARD_IDS or cid_u.startswith("GAME_005") or cid_u.startswith("COIN_") or bool(_RE_COSMETIC_COIN_ID.match(cid_u)):
        return True
    if card_lookup is not None:
        meta = card_lookup(cid) or {}
        name = str(meta.get("name") or "")
        if name in ("幸运币", "The Coin"):
            return True
    return False


@dataclass
class OpponentHandMeta:
    """Tracked metadata for a single entity that entered or occupies opponent's hand."""

    entity_id: str
    turn_entered: int = 0
    mulligan_kept: bool = False
    is_coin: bool = False
    created: bool = False
    created_by_card_id: str = ""
    returned_to_hand: bool = False
    forged: bool = False
    traded: bool = False
    dredged: bool = False
    known_card_id: str = ""
    last_zone: str = ""
    cost_override: Optional[int] = None
    inferred_cost_delta: int = 0
    inferred_cost_set: Optional[int] = None
    tag_atk_override: Optional[int] = None
    tag_hp_override: Optional[int] = None


class OpponentHandTracker:
    """Tracks opponent hand slot tags and exposed opponent cards for the active match."""

    def __init__(self, card_lookup: Optional[Callable[[str], Optional[dict[str, Any]]]] = None) -> None:
        self._card_lookup = card_lookup
        self.reset()

    def reset(self) -> None:
        self._meta: dict[str, OpponentHandMeta] = {}
        self._mulligan_hand_ids: set[str] = set()
        self._mulligan_finished: bool = False
        # Exposed opponent cards: entity_id -> (card_id, is_created, zone_seen)
        self._exposed: dict[str, tuple[str, bool, str]] = {}
        # Original entity IDs created during initial game setup (starting deck / hand)
        self._initial_deck_eids: set[str] = set()
        self._mulligan_initial_captured: bool = False
        self._setup_complete: bool = False

    def _is_coin(self, card_id: str, entity: Any = None) -> bool:
        return is_coin_entity(card_id, entity, self._card_lookup)

    def _is_non_playable(self, card_id: str = "", entity: Any = None) -> bool:
        if entity is not None and str(getattr(entity, "cardtype", "") or "").upper() in _NON_PLAYABLE_CARD_TYPES:
            return True
        cid = str(card_id or (getattr(entity, "card_id", "") if entity is not None else "") or "").strip()
        if cid and self._card_lookup is not None:
            info = self._card_lookup(cid)
            if isinstance(info, dict) and str(info.get("type") or "").upper() in _NON_PLAYABLE_CARD_TYPES:
                return True
        return False

    def _creator_grants_coin(self, creator_cid: str) -> bool:
        """Return True if `creator_cid` deterministically creates or transforms a card into The Coin."""
        cid = str(creator_cid or "").strip()
        if not cid or self._card_lookup is None:
            return False
        info = self._card_lookup(cid)
        if not isinstance(info, dict):
            return False
        raw_txt = str(info.get("text") or "")
        if "幸运币" not in raw_txt and "The Coin" not in raw_txt:
            return False
        clean = re.sub(r"<[^>]+>|\[x\]|\s+", "", raw_txt)
        if "幸运币" in clean:
            if any(excl in clean for excl in ("或", "复制", "随机获取", "使用一张幸运币", "每有一张幸运币")):
                return False
            return any(
                kw in clean
                for kw in ("变形成为幸运币", "获取一张幸运币", "获取两张幸运币", "获取三张幸运币", "获取3张", "幸运币置入", "获得一张幸运币", "获得两张幸运币")
            )
        return False

    def _resolve_creator_card_id(self, entity: Any, log_state: Any) -> str:
        for tag_name in ("DISPLAYED_CREATOR", "CREATOR", "LAST_AFFECTED_BY"):
            raw = str(entity.query_tag(tag_name, "0") or "0")
            if raw and raw != "0":
                creator = log_state.entity_dict.get(raw)
                cid = str(getattr(creator, "card_id", "") or "")
                if cid:
                    return cid
        return ""

    def _card_info(self, card_id: str) -> tuple[str, int, str, str]:
        if not card_id:
            return "", 0, "COMMON", "NEUTRAL"
        if self._card_lookup is not None:
            info = self._card_lookup(card_id)
            if isinstance(info, dict):
                return (
                    str(info.get("name") or ("幸运币" if self._is_coin(card_id) else card_id)),
                    int(info.get("cost") or 0),
                    str(info.get("rarity") or "COMMON").upper(),
                    str(info.get("cardClass") or "NEUTRAL").upper(),
                )
        if self._is_coin(card_id):
            return "幸运币", 0, "COMMON", "NEUTRAL"
        return card_id, 0, "COMMON", "NEUTRAL"

    def _infer_bounce_cost_modifier(self, source_card_id: str) -> tuple[int, Optional[int]]:
        """Infer `(cost_delta, cost_set)` from a bounce/return-to-hand source card's text."""
        cid = str(source_card_id or "").strip()
        if not cid or self._card_lookup is None:
            return 0, None
        info = self._card_lookup(cid)
        if not isinstance(info, dict):
            return 0, None
        clean = _RE_HTML_STRIP.sub("", str(info.get("text") or ""))
        if not clean:
            return 0, None
        m_red = _RE_COST_REDUCE.search(clean)
        if m_red:
            return -int(m_red.group(1) or m_red.group(2) or 0), None
        m_inc = _RE_COST_INCREASE.search(clean)
        if m_inc:
            return int(m_inc.group(1) or m_inc.group(2) or 0), None
        if "手牌" in clean or "hand" in clean.lower():
            m_set = _RE_COST_SET.search(clean)
            if m_set:
                return 0, int(m_set.group(1) or m_set.group(2) or 0)
        return 0, None

    def _inspect_attached_modifiers(self, eid: str, log_state: Any) -> tuple[int, Optional[int], int, int]:
        """Scan active `ATTACHED` enchantments on hand entity `eid` for cost delta/set and +ATK/+HP buffs."""
        cost_delta = 0
        cost_set: Optional[int] = None
        atk_buff = 0
        hp_buff = 0
        if self._card_lookup is None:
            return 0, None, 0, 0
        for ent in log_state.entity_dict.values():
            if str(ent.cardtype or "") != "ENCHANTMENT":
                continue
            if str(ent.query_tag("ATTACHED", "0") or "0") != eid:
                continue
            ezone = str(ent.query_tag("ZONE") or "PLAY")
            if ezone in ("GRAVEYARD", "REMOVEDFROMGAME"):
                continue
            ecid = str(getattr(ent, "card_id", "") or "")
            if not ecid:
                continue
            info = self._card_lookup(ecid)
            if not isinstance(info, dict):
                continue
            clean = _RE_HTML_STRIP.sub("", f"{info.get('name') or ''} {info.get('text') or ''}")
            if not clean:
                continue
            m_red = _RE_COST_REDUCE.search(clean)
            if m_red:
                cost_delta -= int(m_red.group(1) or m_red.group(2) or 0)
            m_inc = _RE_COST_INCREASE.search(clean)
            if m_inc:
                cost_delta += int(m_inc.group(1) or m_inc.group(2) or 0)
            m_set = _RE_COST_SET.search(clean)
            if m_set:
                cost_set = int(m_set.group(1) or m_set.group(2) or 0)
            m_both = _RE_BUFF_BOTH.search(clean)
            if m_both:
                atk_buff += int(m_both.group(1) or 0)
                hp_buff += int(m_both.group(2) or 0)
            else:
                m_a = _RE_BUFF_ATK_ONLY.search(clean)
                if m_a:
                    atk_buff += int(m_a.group(1) or m_a.group(2) or 0)
                m_h = _RE_BUFF_HP_ONLY.search(clean)
                if m_h:
                    hp_buff += int(m_h.group(1) or m_h.group(2) or 0)
        return cost_delta, cost_set, atk_buff, hp_buff

    def on_step(self, step: str, log_state: Any) -> None:
        step_u = str(step or "").upper()
        if step_u == "BEGIN_MULLIGAN":
            # Snapshot initial opponent deck/hand entities created before mulligan
            self._mulligan_initial_captured = True
            self._mulligan_hand_ids.clear()
            oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
            if oppo_pid != "0":
                for eid, ent in log_state.entity_dict.items():
                    if ent.query_tag("CONTROLLER") != oppo_pid:
                        continue
                    zone = str(ent.query_tag("ZONE") or "")
                    if zone == "DECK":
                        self._initial_deck_eids.add(str(eid))
                    elif zone == "HAND":
                        pos = int(ent.query_tag("ZONE_POSITION") or 0)
                        cid = str(getattr(ent, "card_id", "") or "")
                        if pos >= 5 or self._is_coin(cid, ent):
                            # Going-second player's 5th initial hand card is always The Coin
                            meta = self._ensure_meta(str(eid))
                            meta.is_coin = True
                            meta.created = True
                            meta.mulligan_kept = False
                            meta.turn_entered = 0
                            meta.last_zone = "HAND"
                            self._initial_deck_eids.discard(str(eid))
                        else:
                            self._initial_deck_eids.add(str(eid))
                            self._mulligan_hand_ids.add(str(eid))
        elif step_u in ("MAIN_READY", "MAIN_START", "MAIN_ACTION"):
            if not self._setup_complete:
                self._setup_complete = True
            if not self._mulligan_finished:
                self._mulligan_finished = True
                # Any opponent card still in HAND from BEGIN_MULLIGAN was kept!
                oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
                for eid in list(self._mulligan_hand_ids):
                    ent = log_state.entity_dict.get(eid)
                    if ent is not None and ent.query_tag("CONTROLLER") == oppo_pid and ent.query_tag("ZONE") == "HAND":
                        meta = self._ensure_meta(eid)
                        if not meta.is_coin and not meta.created:
                            meta.mulligan_kept = True

    def _ensure_meta(self, entity_id: str) -> OpponentHandMeta:
        eid = str(entity_id)
        m = self._meta.get(eid)
        if m is None:
            m = OpponentHandMeta(entity_id=eid)
            self._meta[eid] = m
        return m

    def on_entity_zone_change(
        self,
        entity_id: str,
        old_zone: str,
        new_zone: str,
        log_state: Any,
        *,
        in_dredge_block: bool = False,
        in_trade_block: bool = False,
        active_source_card_id: str = "",
    ) -> None:
        eid = str(entity_id)
        ent = log_state.entity_dict.get(eid)
        if ent is None:
            return
        oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
        if oppo_pid == "0" or str(ent.query_tag("CONTROLLER") or "") != oppo_pid:
            return
        card_id = str(getattr(ent, "card_id", "") or "")
        if self._is_non_playable(card_id, ent):
            return

        turn = max(0, int(getattr(log_state, "game_num_turns_in_play", 0) or 0))
        # Turn display in HS player-turn units: ceil(num_turns / 2)
        round_num = max(1, (turn + 1) // 2) if turn > 0 else 0

        if new_zone == "HAND":
            meta = self._ensure_meta(eid)
            pos = int(ent.query_tag("ZONE_POSITION") or 0)
            if old_zone != "HAND":
                meta.turn_entered = round_num if round_num > 0 else (1 if old_zone == "DECK" else 0)
            if old_zone == "PLAY":
                meta.returned_to_hand = True
                # Returning from PLAY resets board stats/overrides, then applies any bounce cost rule
                meta.cost_override = None
                meta.tag_atk_override = None
                meta.tag_hp_override = None
                b_delta, b_set = self._infer_bounce_cost_modifier(active_source_card_id)
                meta.inferred_cost_delta = b_delta
                meta.inferred_cost_set = b_set
                if card_id and not self._is_coin(card_id, ent):
                    meta.known_card_id = card_id
            creator_cid = self._resolve_creator_card_id(ent, log_state)
            if creator_cid:
                meta.created = True
                meta.created_by_card_id = creator_cid
                if self._creator_grants_coin(creator_cid):
                    meta.is_coin = True
                    meta.known_card_id = ""
            elif self._setup_complete and eid not in self._initial_deck_eids and old_zone in ("", "0", "SETASIDE", "INVALID"):
                meta.created = True
            if self._is_coin(card_id, ent) or (
                not self._mulligan_finished
                and pos >= 5
                and old_zone in ("", "0", "SETASIDE", "INVALID")
            ):
                meta.is_coin = True
                meta.created = True
                meta.mulligan_kept = False
                self._mulligan_hand_ids.discard(eid)
            if in_dredge_block:
                meta.dredged = True
            if card_id and not meta.is_coin and not self._is_coin(card_id, ent):
                meta.known_card_id = card_id
            if (
                not self._mulligan_initial_captured
                and not self._mulligan_finished
                and not meta.is_coin
                and old_zone in ("", "0")
                and (pos == 0 or pos < 5)
            ):
                self._mulligan_hand_ids.add(eid)
            meta.last_zone = "HAND"

        elif old_zone == "HAND" and new_zone == "DECK":
            # Mulliganed away or traded/shuffled back into opponent deck
            self._mulligan_hand_ids.discard(eid)
            meta = self._ensure_meta(eid)
            if in_trade_block:
                meta.traded = True
            meta.mulligan_kept = False
            meta.returned_to_hand = False
            meta.dredged = False
            meta.cost_override = None
            meta.inferred_cost_delta = 0
            meta.inferred_cost_set = None
            meta.tag_atk_override = None
            meta.tag_hp_override = None
            # Shuffling back into multiple cards hides which future draw will retrieve it
            oppo_deck_cnt = sum(
                1
                for e in log_state.entity_dict.values()
                if str(e.query_tag("CONTROLLER") or "") == oppo_pid and str(e.query_tag("ZONE") or "") == "DECK"
            )
            if oppo_deck_cnt > 1:
                meta.known_card_id = ""
            meta.last_zone = "DECK"

        elif new_zone in ("PLAY", "GRAVEYARD", "SECRET", "REMOVEDFROMGAME"):
            meta = self._ensure_meta(eid) if new_zone == "PLAY" else self._meta.get(eid)
            if meta is not None:
                meta.last_zone = new_zone
            if self._is_coin(card_id, ent) or (meta is not None and meta.is_coin):
                if new_zone in ("PLAY", "GRAVEYARD", "REMOVEDFROMGAME"):
                    self._exposed[eid] = ("GAME_005", True, new_zone)
            elif card_id:
                is_created = bool(
                    (meta and meta.created)
                    or (self._setup_complete and eid not in self._initial_deck_eids)
                    or bool(self._resolve_creator_card_id(ent, log_state))
                )
                self._exposed[eid] = (card_id, is_created, new_zone)

    def on_entity_revealed(self, entity_id: str, card_id: str, log_state: Any) -> None:
        eid = str(entity_id)
        cid = str(card_id or "").strip()
        if not cid:
            return
        ent = log_state.entity_dict.get(eid)
        if ent is None:
            return
        oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
        if oppo_pid == "0" or str(ent.query_tag("CONTROLLER") or "") != oppo_pid:
            return
        if self._is_non_playable(cid, ent):
            return

        meta = self._ensure_meta(eid)
        zone = str(ent.query_tag("ZONE") or "")
        if self._is_coin(cid, ent):
            meta.is_coin = True
            meta.created = True
            meta.mulligan_kept = False
            meta.known_card_id = ""
            if zone in ("PLAY", "GRAVEYARD", "REMOVEDFROMGAME") or meta.last_zone in ("PLAY", "GRAVEYARD", "REMOVEDFROMGAME"):
                self._exposed[eid] = ("GAME_005", True, zone or meta.last_zone or "PLAY")
            return

        meta.known_card_id = cid
        if zone in ("PLAY", "GRAVEYARD", "SECRET", "HAND", "REMOVEDFROMGAME"):
            creator_cid = self._resolve_creator_card_id(ent, log_state)
            if creator_cid:
                meta.created = True
                meta.created_by_card_id = creator_cid
            is_created = bool(
                meta.created
                or (self._setup_complete and eid not in self._initial_deck_eids)
            )
            self._exposed[eid] = (cid, is_created, zone)

    def on_controller_change(
        self,
        entity_id: str,
        old_ctrl: str,
        new_ctrl: str,
        log_state: Any,
    ) -> None:
        """Handle `TAG_CHANGE tag=CONTROLLER` (Theotar hand swap, Mind Control, Plagues/Bombs)."""
        eid = str(entity_id)
        ent = log_state.entity_dict.get(eid)
        if ent is None:
            return
        if ent.cardtype in ("HERO", "HERO_POWER", "ENCHANTMENT", "PLAYER", "GAME"):
            return
        oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
        if oppo_pid == "0":
            return
        zone = str(ent.query_tag("ZONE") or "")
        turn = max(0, int(getattr(log_state, "game_num_turns_in_play", 0) or 0))
        round_num = max(1, (turn + 1) // 2) if turn > 0 else 0
        cid = str(getattr(ent, "card_id", "") or "")

        if str(new_ctrl) == oppo_pid and str(old_ctrl) != oppo_pid:
            meta = self._ensure_meta(eid)
            meta.created = True
            meta.mulligan_kept = False
            meta.last_zone = zone
            if zone == "HAND":
                meta.turn_entered = round_num
                if cid and not self._is_coin(cid, ent):
                    meta.known_card_id = cid
                    self._exposed[eid] = (cid, True, "HAND")
            elif zone in ("PLAY", "SECRET") and cid and not self._is_coin(cid, ent):
                self._exposed[eid] = (cid, True, zone)
        elif str(old_ctrl) == oppo_pid and str(new_ctrl) != oppo_pid:
            self._mulligan_hand_ids.discard(eid)
            if eid in self._meta:
                self._meta[eid].last_zone = ""
                self._meta[eid].mulligan_kept = False

    def on_tag_change(self, entity_id: str, tag: str, value: str, log_state: Any) -> None:
        eid = str(entity_id)
        oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
        if oppo_pid == "0":
            return
        ent = log_state.entity_dict.get(eid)
        if ent is None or str(ent.query_tag("CONTROLLER") or "") != oppo_pid:
            return
        if ent.cardtype in ("HERO", "HERO_POWER", "ENCHANTMENT", "PLAYER", "GAME"):
            return

        if tag == "FORGED" and str(value) == "1":
            self._ensure_meta(eid).forged = True
        elif tag in ("COST", "TAG_LAST_KNOWN_COST_IN_HAND") and str(ent.query_tag("ZONE") or "") == "HAND":
            try:
                self._ensure_meta(eid).cost_override = max(0, int(value))
            except (TypeError, ValueError):
                pass
        elif tag == "ATK" and str(ent.query_tag("ZONE") or "") == "HAND":
            try:
                self._ensure_meta(eid).tag_atk_override = max(0, int(value))
            except (TypeError, ValueError):
                pass
        elif tag == "HEALTH" and str(ent.query_tag("ZONE") or "") == "HAND":
            try:
                self._ensure_meta(eid).tag_hp_override = max(0, int(value))
            except (TypeError, ValueError):
                pass
        elif tag == "COIN_CARD" and str(value) == "1":
            meta = self._ensure_meta(eid)
            meta.is_coin = True
            meta.created = True
            meta.mulligan_kept = False
            meta.known_card_id = ""
            self._mulligan_hand_ids.discard(eid)
            if str(ent.query_tag("ZONE") or "") in ("PLAY", "GRAVEYARD", "REMOVEDFROMGAME"):
                self._exposed[eid] = ("GAME_005", True, str(ent.query_tag("ZONE") or "PLAY"))
        elif tag == "ZONE_POSITION" and not self._mulligan_finished:
            try:
                pos = int(value or 0)
            except (TypeError, ValueError):
                pos = 0
            if pos >= 5 and str(ent.query_tag("ZONE") or "") == "HAND":
                meta = self._ensure_meta(eid)
                meta.is_coin = True
                meta.created = True
                meta.mulligan_kept = False
                self._mulligan_hand_ids.discard(eid)
                self._initial_deck_eids.discard(eid)
        elif tag in ("DISPLAYED_CREATOR", "CREATOR") and str(value or "0") not in ("", "0"):
            meta = self._ensure_meta(eid)
            meta.created = True
            meta.mulligan_kept = False
            self._mulligan_hand_ids.discard(eid)
            turn = max(0, int(getattr(log_state, "game_num_turns_in_play", 0) or 0))
            round_num = max(1, (turn + 1) // 2) if turn > 0 else 0
            if str(ent.query_tag("ZONE") or "") == "HAND" and round_num > 0:
                meta.turn_entered = round_num
            creator = log_state.entity_dict.get(str(value))
            creator_cid = str(getattr(creator, "card_id", "") or "") if creator is not None else ""
            if creator_cid:
                meta.created_by_card_id = creator_cid
                if self._creator_grants_coin(creator_cid):
                    meta.is_coin = True
                    meta.known_card_id = ""

    def sync_from_state(self, log_state: Any) -> None:
        """Reconcile any opponent entities created with tags already set (e.g. fast-seek replay)."""
        oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
        if oppo_pid == "0":
            return
        for eid, ent in log_state.entity_dict.items():
            if str(ent.query_tag("CONTROLLER") or "") != oppo_pid:
                continue
            zone = str(ent.query_tag("ZONE") or "")
            cid = str(getattr(ent, "card_id", "") or "")
            if self._is_non_playable(cid, ent):
                continue
            if zone == "HAND":
                meta = self._ensure_meta(str(eid))
                if cid:
                    if self._is_coin(cid, ent):
                        meta.is_coin = True
                        meta.created = True
                        meta.mulligan_kept = False
                    elif not meta.is_coin:
                        meta.known_card_id = cid
                elif self._is_coin("", ent) or (
                    not self._mulligan_finished and int(ent.query_tag("ZONE_POSITION") or 0) >= 5
                ):
                    meta.is_coin = True
                    meta.created = True
                    meta.mulligan_kept = False
                creator_cid = self._resolve_creator_card_id(ent, log_state)
                if creator_cid and not meta.created_by_card_id:
                    meta.created = True
                    meta.created_by_card_id = creator_cid
                    if self._creator_grants_coin(creator_cid):
                        meta.is_coin = True
                        meta.mulligan_kept = False
                        meta.known_card_id = ""
            elif zone in ("PLAY", "GRAVEYARD", "SECRET") and cid:
                if self._is_coin(cid, ent):
                    if str(eid) not in self._exposed:
                        self._exposed[str(eid)] = ("GAME_005", True, zone)
                elif str(eid) not in self._exposed:
                    creator_cid = self._resolve_creator_card_id(ent, log_state)
                    is_created = bool(
                        creator_cid
                        or (str(eid) in self._meta and self._meta[str(eid)].created)
                        or (self._setup_complete and str(eid) not in self._initial_deck_eids)
                    )
                    self._exposed[str(eid)] = (cid, is_created, zone)

    def hand_slots_snapshot(self, log_state: Any) -> list[dict[str, Any]]:
        """Return ordered opponent hand slots with compact HUD tags."""
        oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
        if oppo_pid == "0":
            return []
        hand_entities: list[tuple[int, str, Any]] = []
        for eid, ent in log_state.entity_dict.items():
            if str(ent.query_tag("CONTROLLER") or "") != oppo_pid:
                continue
            if str(ent.query_tag("ZONE") or "") != "HAND":
                continue
            if ent.cardtype in ("HERO", "HERO_POWER", "ENCHANTMENT", "PLAYER", "GAME"):
                continue
            pos = int(ent.query_tag("ZONE_POSITION") or 0)
            hand_entities.append((pos, str(eid), ent))
        hand_entities.sort(key=lambda x: (x[0], int(x[1]) if x[1].isdigit() else 0))

        slots: list[dict[str, Any]] = []
        for idx, (pos, eid, ent) in enumerate(hand_entities, 1):
            meta = self._meta.get(eid) or OpponentHandMeta(entity_id=eid)
            live_cid = str(getattr(ent, "card_id", "") or "") or meta.known_card_id
            is_coin = meta.is_coin or self._is_coin(live_cid, ent)
            known_cid = "" if is_coin else live_cid
            known_name, known_cost, _rarity, _cls = self._card_info(known_cid)
            creator_name = self._card_info(meta.created_by_card_id)[0] if meta.created_by_card_id else ""

            att_cost_delta, att_cost_set, att_atk, att_hp = self._inspect_attached_modifiers(eid, log_state)
            base_cost: Optional[int] = 0 if is_coin else (known_cost if known_cid else None)
            eff_cost: Optional[int] = base_cost
            cost_delta = 0

            if not is_coin:
                eff_inferred_set = att_cost_set if att_cost_set is not None else meta.inferred_cost_set
                eff_inferred_delta = att_cost_delta if att_cost_delta != 0 else meta.inferred_cost_delta
                if known_cid and base_cost is not None:
                    if meta.cost_override is not None and meta.cost_override != base_cost:
                        eff_cost = max(0, meta.cost_override)
                        cost_delta = eff_cost - base_cost
                    elif eff_inferred_set is not None:
                        eff_cost = max(0, eff_inferred_set)
                        cost_delta = eff_cost - base_cost
                    elif eff_inferred_delta != 0:
                        eff_cost = max(0, base_cost + eff_inferred_delta)
                        cost_delta = eff_cost - base_cost
                else:
                    if meta.cost_override is not None:
                        eff_cost = max(0, meta.cost_override)
                    elif eff_inferred_set is not None:
                        eff_cost = max(0, eff_inferred_set)
                    cost_delta = eff_inferred_delta

            atk_buff = att_atk
            hp_buff = att_hp
            if known_cid and self._card_lookup is not None:
                cmeta = self._card_lookup(known_cid) or {}
                if str(cmeta.get("type") or "").upper() == "MINION":
                    b_atk = int(cmeta.get("attack") or 0)
                    b_hp = int(cmeta.get("health") or 0)
                    if meta.tag_atk_override is not None and meta.tag_atk_override > b_atk:
                        atk_buff = max(atk_buff, meta.tag_atk_override - b_atk)
                    if meta.tag_hp_override is not None and meta.tag_hp_override > b_hp:
                        hp_buff = max(hp_buff, meta.tag_hp_override - b_hp)
            else:
                if meta.tag_atk_override is not None and meta.tag_atk_override > 0 and atk_buff == 0:
                    atk_buff = meta.tag_atk_override
                if meta.tag_hp_override is not None and meta.tag_hp_override > 0 and hp_buff == 0:
                    hp_buff = meta.tag_hp_override

            mod_parts: list[str] = []
            if cost_delta < 0:
                mod_parts.append(f"减{abs(cost_delta)}费")
            elif cost_delta > 0:
                mod_parts.append(f"加{cost_delta}费")
            if atk_buff > 0 or hp_buff > 0:
                mod_parts.append(f"+{atk_buff}/+{hp_buff}")
            buff_summary = " · ".join(mod_parts)

            tags: list[str] = []
            if is_coin:
                short_label = "币"
                tags.append("coin")
            elif known_cid:
                short_label = f"T{meta.turn_entered}·明" if meta.turn_entered > 0 else "明"
                tags.append("known")
            elif meta.returned_to_hand:
                short_label = f"T{meta.turn_entered}·回" if meta.turn_entered > 0 else "回"
                tags.append("returned")
            elif meta.created:
                short_label = f"T{meta.turn_entered}·衍" if meta.turn_entered > 0 else "衍"
                tags.append("created")
            elif meta.mulligan_kept:
                short_label = "T1·留"
                tags.append("mulligan")
            elif meta.forged:
                short_label = f"T{meta.turn_entered}·锻" if meta.turn_entered > 0 else "锻"
                tags.append("forged")
            elif meta.dredged:
                short_label = f"T{meta.turn_entered}·探" if meta.turn_entered > 0 else "探"
                tags.append("dredged")
            else:
                short_label = f"T{meta.turn_entered}" if meta.turn_entered > 0 else f"#{idx}"

            if not is_coin:
                if cost_delta < 0:
                    short_label += "↓"
                    tags.append("discounted")
                elif cost_delta > 0:
                    short_label += "↑"
                    tags.append("taxed")
                if atk_buff > 0 or hp_buff > 0:
                    short_label += "+"
                    tags.append("handbuff")

            slots.append({
                "slot": idx,
                "zone_pos": pos or idx,
                "entity_id": eid,
                "short_label": short_label,
                "turn_entered": meta.turn_entered,
                "mulligan_kept": meta.mulligan_kept,
                "is_coin": is_coin,
                "created": meta.created,
                "created_by_card_id": meta.created_by_card_id,
                "created_by_name": creator_name,
                "returned_to_hand": meta.returned_to_hand,
                "forged": meta.forged,
                "traded": meta.traded,
                "dredged": meta.dredged,
                "card_id": known_cid,
                "name_zh": known_name,
                "base_cost": base_cost,
                "cost": eff_cost,
                "cost_delta": cost_delta,
                "atk_buff": atk_buff,
                "hp_buff": hp_buff,
                "buff_summary": buff_summary,
                "tags": tags,
            })
        return slots

    def exposed_cards_snapshot(self) -> list[dict[str, Any]]:
        """Return grouped opponent seen/played cards sorted by mana cost (original + generated)."""
        grouped: dict[tuple[str, bool], int] = {}
        for cid, is_created, _zone in self._exposed.values():
            if not cid or self._is_non_playable(cid):
                continue
            key = (cid, bool(is_created))
            grouped[key] = grouped.get(key, 0) + 1

        rows: list[dict[str, Any]] = []
        for (cid, is_created), count in grouped.items():
            name_zh, cost, rarity, card_class = self._card_info(cid)
            rows.append({
                "card_id": cid,
                "name_zh": name_zh,
                "cost": cost,
                "count": count,
                "rarity": rarity,
                "card_class": card_class,
                "created": is_created,
            })
        rows.sort(key=lambda r: (r["cost"], 1 if r["created"] else 0, r["name_zh"]))
        return rows

    def original_seen_card_ids(self) -> list[str]:
        """Non-generated opponent card IDs for archetype matching."""
        return [cid for cid, is_created, _zone in self._exposed.values() if cid and not is_created and not self._is_coin(cid)]

    def original_seen_card_counts(self) -> dict[str, int]:
        """Exact copy counts of non-generated opponent cards seen so far (for Highlander detection)."""
        counts: dict[str, int] = {}
        for cid, is_created, _zone in self._exposed.values():
            if cid and not is_created and not self._is_coin(cid):
                counts[cid] = counts.get(cid, 0) + 1
        return counts
