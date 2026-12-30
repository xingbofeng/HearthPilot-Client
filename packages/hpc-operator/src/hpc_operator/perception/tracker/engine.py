# -*- coding: utf-8 -*-
"""Master pure-log Hearthstone Deck Tracker Engine (`DeckTrackerEngine`).

Consumes parsed `LineInfoContainer` events alongside `LogState` (zero interference with
HearthPilot AI or FSM!) and emits compact, strictly JSON-primitive HUD snapshots covering:
- Constructed & Arena player remaining deck list + hypergeometric draw odds + Highlander status
- Opponent exposed cards + hand slot metadata + secret elimination + archetype prediction
- Modular contextual counters + graveyard + turn timer
- In-game Discover 3-slot live scoring + Deck-Aware Mulligan + Arena next-turn high-threat warnings
"""

from __future__ import annotations

from collections import Counter
import math
from pathlib import Path
import time
from typing import Any, Callable, Optional

from hpc_operator.actuator.constants.constants import (
    LOG_LINE_BLOCK_END,
    LOG_LINE_BLOCK_START,
    LOG_LINE_CHANGE_ENTITY,
    LOG_LINE_CHOICE_ENTITY_CHOSEN,
    LOG_LINE_CREATE_GAME,
    LOG_LINE_FULL_ENTITY,
    LOG_LINE_GAME_INFO,
    LOG_LINE_GENERAL_CHOICE_ENTITY,
    LOG_LINE_GENERAL_CHOICE_SOURCE,
    LOG_LINE_GENERAL_CHOICE_START,
    LOG_LINE_HIDE_ENTITY,
    LOG_LINE_MULLIGAN_CHOICE_SENT,
    LOG_LINE_NON_GENERAL_CHOICE_START,
    LOG_LINE_PLAYER_ID,
    LOG_LINE_RESET_GAME,
    LOG_LINE_SHOW_ENTITY,
    LOG_LINE_TAG,
    LOG_LINE_TAG_CHANGE,
)
from hpc_operator.perception.arena_log import (
    ArenaLogTracker,
    decode_hearthstone_deckstring,
    decode_hearthstone_deckstring_full,
    read_arena_deck_from_decks_log,
)
from hpc_operator.perception.card_catalog import default_catalog

from .archetype import CLASS_ZH_MAP, OpponentArchetypePredictor
from .counters import MatchCountersTracker
from .lethal import evaluate_board_and_lethal, evaluate_opponent_lethal_threat
from .opponent_hand import OpponentHandTracker, is_coin_entity
from .related_cards import canonical_base_id, is_titan_ability_id, resolve_related_cards
from .secrets import EVT_TURN_END, EVT_TURN_START, SecretWatcher


_HIDDEN_CARD_TYPES = frozenset({
    "ENCHANTMENT",
    "HERO_POWER",
    "HERO",
    "PLAYER",
    "GAME",
    "MOVE_MINION_HOVER_TARGET",
})

_GAME_MODE_LABELS: dict[str, str] = {
    "GT_RANKED": "天梯对战",
    "GT_CASUAL": "休闲模式",
    "GT_ARENA": "普通竞技场",
    "GT_UNDERGROUND_ARENA": "地下竞技场",
    "GT_VS_AI": "练习模式",
    "GT_VS_FRIEND": "好友切磋",
    "GT_TAVERNBRAWL": "乱斗模式",
}

_TAG_CLASS_MAP: dict[str, str] = {
    "1": "DEATHKNIGHT",
    "2": "DRUID",
    "3": "HUNTER",
    "4": "MAGE",
    "5": "PALADIN",
    "6": "PRIEST",
    "7": "ROGUE",
    "8": "SHAMAN",
    "9": "WARLOCK",
    "10": "WARRIOR",
    "14": "DEMONHUNTER",
    "DEATHKNIGHT": "DEATHKNIGHT",
    "DRUID": "DRUID",
    "HUNTER": "HUNTER",
    "MAGE": "MAGE",
    "PALADIN": "PALADIN",
    "PRIEST": "PRIEST",
    "ROGUE": "ROGUE",
    "SHAMAN": "SHAMAN",
    "WARLOCK": "WARLOCK",
    "WARRIOR": "WARRIOR",
    "DEMONHUNTER": "DEMONHUNTER",
}

_HAZARD_NAME_KEYWORDS: tuple[str, ...] = (
    "炸弹",
    "疫病",
    "堕落之血",
    "苦痛",
    "爆发",
    "小行星",
    "惊骇",
    "诅咒",
)


def _canonical_card_id(card_id: str) -> str:
    cid = str(card_id or "").strip()
    if cid.startswith("CORE_"):
        return cid[5:]
    if cid.startswith("VAN_"):
        return cid[4:]
    if cid.startswith("LEGACY_"):
        return cid[7:]
    return cid


def _classify_game_mode(game_type: str) -> str:
    gt = str(game_type or "").strip().upper()
    if gt in ("GT_ARENA", "GT_UNDERGROUND_ARENA"):
        return "arena"
    if gt == "GT_VS_AI":
        return "practice"
    if gt == "GT_VS_FRIEND":
        return "friendly"
    if gt == "GT_TAVERNBRAWL" or gt.startswith("GT_TB_"):
        return "brawl"
    return "constructed"


def _is_deck_hazard_card(card_id: str, meta: dict[str, Any]) -> bool:
    name = str(meta.get("name") or "")
    txt = str(meta.get("text") or "")
    mechs = {str(m).upper() for m in (meta.get("mechanics") or ())}
    is_cwd = "CASTS_WHEN_DRAWN" in mechs or "TOPDECK" in mechs or "抽到时施放" in txt or "抽到时召唤" in txt
    if any(k in name for k in _HAZARD_NAME_KEYWORDS):
        return True
    if is_cwd and ("伤害" in txt or "疫病" in txt or "炸弹" in name):
        return True
    return False


def _hypergeom_at_least_one(deck_size: int, copies: int, draws: int) -> float:
    """Exact probability (%) of drawing at least 1 copy in `draws` draws without replacement."""
    n = int(deck_size)
    k = int(copies)
    d = int(draws)
    if n <= 0 or k <= 0 or d <= 0:
        return 0.0
    if k >= n or d >= n - k + 1:
        return 100.0
    p_none = math.comb(n - k, d) / math.comb(n, d)
    return round(max(0.0, min(100.0, (1.0 - p_none) * 100.0)), 1)


def _read_latest_constructed_deck_from_decks_log(
    log_root: str,
    *,
    preferred_hero_class: str = "",
) -> Optional[dict[str, Any]]:
    """Read the most recently queued Constructed deck from Hearthstone's `Decks.log`."""
    if not log_root:
        return None
    root = Path(log_root)
    if not root.is_dir():
        return None
    candidates: list[Path] = []
    try:
        sessions = sorted(
            (p for p in root.iterdir() if p.is_dir() and p.name.startswith("Hearthstone_")),
            key=lambda p: p.name,
            reverse=True,
        )
        for sess in sessions[:3]:
            p = sess / "Decks.log"
            if p.is_file():
                candidates.append(p)
        direct = root / "Decks.log"
        if direct.is_file():
            candidates.append(direct)
    except OSError:
        return None

    import re

    re_title = re.compile(r"###\s*(.+?)\s*$")
    re_code = re.compile(r"(?:^|\s)(AA[A-Za-z0-9+/]{10,}={0,2})(?:\s|$)")
    pref_cls = str(preferred_hero_class or "").strip().upper()
    cat = default_catalog()

    def _decode_entry(title: str, code: str) -> Optional[dict[str, Any]]:
        decoded = decode_hearthstone_deckstring_full(code)
        if decoded is None:
            return None
        hero_cid = str(decoded.get("hero_card_id") or "")
        card_ids = list(decoded.get("cards") or ())
        hcls = cat.resolve_hero_class(hero_cid) if (cat is not None and hero_cid) else ""
        return {
            "name": title,
            "deck_code": code,
            "hero_card_id": hero_cid,
            "hero_class": str(hcls or "").upper(),
            "cards": card_ids,
            "sideboards": list(decoded.get("sideboards") or ()),
        }

    for dpath in candidates:
        try:
            text = dpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        decks_by_name: dict[str, str] = {}
        ordered_entries: list[tuple[str, str]] = []
        queued_entries: list[tuple[str, str]] = []
        last_title = ""
        last_queued_name = ""
        awaiting_queued_block = False
        skip_arena_block = False

        for ln in text.splitlines():
            if "Starting Arena Game With Deck:" in ln or "Finding Arena Game With Deck:" in ln:
                skip_arena_block = True
                awaiting_queued_block = False
                last_title = ""
                continue
            if "Finding Game With Deck:" in ln or "Using Deck:" in ln:
                skip_arena_block = False
                after = ln.split("Deck:", 1)[1].strip()
                if after:
                    last_queued_name = after
                    awaiting_queued_block = False
                else:
                    awaiting_queued_block = True
                continue
            if "###" in ln:
                mt = re_title.search(ln)
                last_title = mt.group(1).strip() if mt else ""
                continue
            mc = re_code.search(ln)
            if mc:
                if skip_arena_block:
                    skip_arena_block = False
                    last_title = ""
                    continue
                code = mc.group(1).strip()
                title = last_title or "当前套牌"
                decks_by_name[title] = code
                ordered_entries.append((title, code))
                if awaiting_queued_block:
                    queued_entries.append((title, code))
                    awaiting_queued_block = False
                last_title = ""

        prioritized: list[tuple[str, str]] = []
        if queued_entries:
            prioritized.extend(reversed(queued_entries))
        if last_queued_name and last_queued_name in decks_by_name:
            prioritized.append((last_queued_name, decks_by_name[last_queued_name]))
        prioritized.extend(reversed(ordered_entries))

        first_decoded: Optional[dict[str, Any]] = None
        for title, code in prioritized:
            info = _decode_entry(title, code)
            if info is None or not info.get("cards"):
                continue
            if first_decoded is None:
                first_decoded = info
            if not pref_cls or not info["hero_class"] or info["hero_class"] == pref_cls:
                return info
        if first_decoded is not None and not pref_cls:
            return first_decoded
    return None


class DeckTrackerEngine:
    """Stateful pure-log deck tracker engine synchronized with `LogState`."""

    def __init__(
        self,
        *,
        log_root: str = "",
        cards_by_id: Optional[dict[str, dict[str, Any]]] = None,
        on_match_complete: Optional[Callable[[dict[str, Any]], None]] = None,
        arena_discover_fn: Optional[Callable[..., Optional[dict[str, Any]]]] = None,
        arena_mulligan_fn: Optional[Callable[..., Optional[dict[str, Any]]]] = None,
        arena_threats_fn: Optional[Callable[..., list[dict[str, Any]]]] = None,
        arena_pool_provider: Optional[Callable[[str], frozenset[str]]] = None,
    ) -> None:
        self._log_root = str(log_root or "")
        if cards_by_id is not None:
            self._cards_by_id = cards_by_id
        else:
            cat = default_catalog()
            self._cards_by_id = cat.raw_cards_dict() if cat is not None else {}

        self._on_match_complete = on_match_complete
        self._arena_discover_fn = arena_discover_fn
        self._arena_mulligan_fn = arena_mulligan_fn
        self._arena_threats_fn = arena_threats_fn
        self._arena_pool_provider = arena_pool_provider

        self._arena_tracker = ArenaLogTracker(self._log_root)
        self._opponent = OpponentHandTracker(self._lookup_card)
        self._secrets = SecretWatcher(self._cards_by_id)
        self._counters = MatchCountersTracker(self._lookup_card)
        self._archetype = OpponentArchetypePredictor(self._lookup_card)
        self._static_related_cache: dict[str, list[tuple[str, str]]] = {}
        self._dbf_to_cid: dict[int, str] = {}
        for cid_k, cmeta in self._cards_by_id.items():
            dbf_v = cmeta.get("dbfId")
            if dbf_v is not None:
                try:
                    self._dbf_to_cid[int(dbf_v)] = cid_k
                except (TypeError, ValueError):
                    pass

        self._reset_match_state()

    def set_log_root(self, log_root: str) -> None:
        self._log_root = str(log_root or "")
        self._arena_tracker.log_root = self._log_root

    def toggle_secret_manual_exclude(self, card_id: str) -> bool:
        return self._secrets.toggle_manual_exclude(card_id)

    def clear_secret_manual_excludes(self) -> None:
        self._secrets.clear_manual_excludes()

    def _lookup_card(self, card_id: str) -> Optional[dict[str, Any]]:
        if not card_id:
            return None
        return self._cards_by_id.get(str(card_id))

    def _resolve_hero_class(self, hero_card_id: str) -> str:
        cid = str(hero_card_id or "").strip()
        if not cid:
            return ""
        meta = self._cards_by_id.get(cid)
        if isinstance(meta, dict):
            cls = str(meta.get("cardClass") or "").strip().upper()
            if cls and cls != "NEUTRAL":
                return cls
        cat = default_catalog()
        return cat.resolve_hero_class(cid) if cat is not None else ""

    def _reset_match_state(self) -> None:
        self._match_started_at: float = time.time()
        self._match_recorded: bool = False
        self._deck_resolved: bool = False
        self._manual_deck_pinned: bool = False
        self._synced_my_pid: str = ""
        self._bound_my_pid: str = ""
        self._bound_game_type: str = ""
        self._deck_name: str = ""
        self._deck_code: str = ""
        self._draft_deck_id: str = ""
        self._initial_deck_counts: Counter[str] = Counter()
        self._sideboards: list[dict[str, Any]] = []
        self._initial_my_eids: set[str] = set()
        self._original_my_card_ids: dict[str, str] = {}
        self._setup_complete: bool = False
        self._going_first: Optional[bool] = None
        self._my_hero_class: str = ""
        self._oppo_hero_class: str = ""
        self._last_oppo_archetype: str = ""
        self._my_hero_power_cid: str = ""
        self._oppo_hero_power_cid: str = ""
        self._mulligan_entity_ids: list[str] = []
        self._block_stack: list[dict[str, Any]] = []
        self._pending_play_eids: dict[str, bool] = {}
        self._played_eids: set[str] = set()
        self._entity_zones: dict[str, str] = {}
        self._entity_damages: dict[str, int] = {}
        self._entity_armors: dict[str, int] = {}
        self._entity_controllers: dict[str, str] = {}
        self._known_top_cards: list[str] = []
        self._known_bottom_cards: list[str] = []
        self._active_choice_ctx: Optional[dict[str, Any]] = None
        self._taken_sideboard_canons: set[str] = set()
        self._my_used_titan_abilities: set[str] = set()
        self._oppo_used_titan_abilities: set[str] = set()
        self._deck_inferred: bool = False
        self._inferred_deck_counts: Counter[str] = Counter()
        self._inferred_deck_name: str = ""
        self._inferred_deck_code: str = ""
        self._inferred_cache_sig: Optional[tuple[Any, ...]] = None
        self._last_turn_notified: int = -1
        self._last_step: str = ""
        self._opponent.reset()
        self._secrets.reset()
        self._counters.reset()

    def set_initial_deck(
        self,
        card_ids: list[str],
        *,
        deck_name: str = "",
        deck_code: str = "",
        draft_deck_id: str = "",
        sideboards: Optional[list[dict[str, Any]]] = None,
        _auto: bool = False,
    ) -> None:
        """Explicitly bind the player's starting deck (used by tests or manual override)."""
        self._initial_deck_counts = Counter(str(c) for c in card_ids if c)
        self._sideboards = list(sideboards or ())
        self._deck_name = str(deck_name or "")
        self._deck_code = str(deck_code or "")
        self._draft_deck_id = str(draft_deck_id or "")
        self._deck_resolved = bool(self._initial_deck_counts)
        if not _auto and self._deck_resolved:
            self._manual_deck_pinned = True
        if self._deck_resolved:
            self._deck_inferred = False
            self._inferred_deck_counts.clear()
            self._inferred_cache_sig = None

    def _resolve_shuffled_deck_token(
        self,
        ent: Any,
        log_state: Any,
    ) -> Optional[tuple[str, str, bool]]:
        """Resolve `(card_id, name_zh, is_hazard)` for any card shuffled/created inside `ZONE=DECK`.

        Works both when Blizzard reveals `CardID` openly AND when `CardID` is hidden (`""`) in `DECK`
        with only `DISPLAYED_CREATOR`, `CREATOR`, `CREATOR_DBID`, or `CASTS_WHEN_DRAWN=1` present!
        """
        raw_cid = str(getattr(ent, "card_id", "") or "").strip()
        if raw_cid:
            meta = self._lookup_card(raw_cid) or {}
            if str(meta.get("type") or "").upper() in _HIDDEN_CARD_TYPES:
                return None
            return raw_cid, str(meta.get("name") or raw_cid), _is_deck_hazard_card(raw_cid, meta)

        creator_cid = ""
        for tag_k in ("DISPLAYED_CREATOR", "CREATOR"):
            cr_eid = str(ent.query_tag(tag_k, "0") or "0")
            if cr_eid and cr_eid != "0":
                cr_ent = log_state.entity_dict.get(cr_eid)
                if cr_ent is not None:
                    creator_cid = str(getattr(cr_ent, "card_id", "") or "").strip()
                    if creator_cid:
                        break
        if not creator_cid:
            try:
                cr_dbf = int(ent.query_tag("CREATOR_DBID", "0") or 0)
            except (TypeError, ValueError):
                cr_dbf = 0
            if cr_dbf > 0:
                creator_cid = self._dbf_to_cid.get(cr_dbf, "")

        if creator_cid:
            cmeta = self._lookup_card(creator_cid) or {}
            ctxt = str(cmeta.get("text") or "")
            cname = str(cmeta.get("name") or "")
            base_cr = canonical_base_id(creator_cid)
            if "洗入" in ctxt or "牌库" in ctxt or base_cr in ("SW_311", "TTN_850", "TTN_736", "TTN_450", "TTN_454"):
                if "TNT" in ctxt or "炸药" in ctxt:
                    return "WW_372t", "TNT炸药", True
                if "地雷" in ctxt:
                    return "GVG_056t", "地雷", True
                if "炸弹" in ctxt:
                    return "BOT_511t", "炸弹", True
                if "疫病" in ctxt:
                    return "TTN_450t2", "疫病", True
                if "爆发" in ctxt:
                    return "VAC_321t", "爆发", True
                if "小行星" in ctxt:
                    return "GDB_430", "小行星", True
                if "时空撕裂" in ctxt:
                    return "TIME_025t", "时空撕裂", True
                if "堕落之血" in ctxt:
                    return "TRL_541t", "堕落之血", True
                if "流血" in ctxt or base_cr == "SW_311":
                    return "SW_311t", "流血", True
                if "远古诅咒" in ctxt:
                    return "LOE_110t", "远古诅咒", True
                if "蛛魔" in ctxt:
                    return "AT_035t", "蛛魔伏击", True
                if "魔网蜘蛛" in ctxt or "蜘蛛" in ctxt:
                    return "LOOT_026t", "魔网蜘蛛", False
                if "信天翁" in ctxt:
                    return "DRG_071t", "信天翁", False
                if "照片" in ctxt:
                    return "ETC_113t", "菲兹尔的照片", False
                if "复制孢子" in ctxt:
                    return "GDB_234t", "复制孢子", False
                if "最终清算" in ctxt:
                    return "BE_153t", "最终清算", False
                cand_t = f"{base_cr}t"
                tmeta = self._lookup_card(cand_t)
                if isinstance(tmeta, dict) and str(tmeta.get("type") or "").upper() not in _HIDDEN_CARD_TYPES:
                    return cand_t, str(tmeta.get("name") or cand_t), _is_deck_hazard_card(cand_t, tmeta)
            if int(ent.query_tag("CASTS_WHEN_DRAWN") or 0) > 0:
                return "BOT_511t", f"{cname}埋雷" if cname else "牌库埋雷", True

        if int(ent.query_tag("CASTS_WHEN_DRAWN") or 0) > 0:
            return "BOT_511t", "牌库埋雷", True
        return None

    def _record_subcard_or_titan_ability(
        self,
        cid: str,
        ent: Any,
        log_state: Any,
        *,
        fallback_is_mine: Optional[bool] = None,
    ) -> None:
        """Track triggered C'Thun skills (`BE_013t1..t4`) and Titan sub-abilities per side."""
        cid_s = str(cid or "").strip()
        if not cid_s:
            return
        is_mine: Optional[bool] = fallback_is_mine
        my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
        oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
        if ent is not None and my_pid != "0":
            ctrl = str(ent.query_tag("CONTROLLER") or "")
            if ctrl == my_pid:
                is_mine = True
            elif oppo_pid != "0" and ctrl == oppo_pid:
                is_mine = False
        if is_mine is None:
            return
        self._counters.on_subcard_triggered(cid_s, is_mine)
        if is_titan_ability_id(cid_s, self._cards_by_id):
            (self._my_used_titan_abilities if is_mine else self._oppo_used_titan_abilities).add(
                canonical_base_id(cid_s)
            )

    def _lock_original_my_card_id(self, eid: str, cid: str, ent: Any, log_state: Any) -> None:
        """Lock the initial revealed CardID of an original friendly deck entity (immune to Hex/Polymorph CHANGE_ENTITY)."""
        eid_s = str(eid or "")
        cid_s = str(cid or "").strip()
        if not eid_s or not cid_s or eid_s in self._original_my_card_ids:
            return
        my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
        if my_pid == "0" or ent is None:
            return
        if str(ent.query_tag("CONTROLLER") or "") != my_pid and eid_s not in self._initial_my_eids:
            return
        if str(ent.cardtype or "") in _HIDDEN_CARD_TYPES or is_coin_entity(cid_s, ent, self._lookup_card):
            return
        is_created = (
            (eid_s not in self._initial_my_eids)
            if self._initial_my_eids
            else (
                self._setup_complete
                or str(ent.query_tag("CREATOR", "0")) not in ("", "0")
            )
        )
        if not is_created:
            self._original_my_card_ids[eid_s] = cid_s

    def _auto_bind_deck(self, log_state: Any) -> None:
        if self._manual_deck_pinned:
            return
        gt = str(getattr(log_state, "game_type", "") or "").upper()
        my_pid = str(getattr(log_state, "my_player_id", "0") or "0")

        # Wait until GameType arrives from `GameState.DebugPrintGame()` before auto-binding from disk
        # (prevents `BuildNumber=...` 1 line before `GameType=GT_ARENA` from misbinding a Constructed deck!).
        if not gt and not self._setup_complete:
            return

        # If early pre-mulligan `my_player_id` or `game_type` changed, invalidate premature auto-bind!
        if self._deck_resolved and (
            (gt and self._bound_game_type != gt)
            or (my_pid != "0" and self._bound_my_pid and self._bound_my_pid != my_pid)
        ):
            self._deck_resolved = False
            self._initial_deck_counts.clear()
            self._sideboards.clear()
            self._deck_name = ""
            self._deck_code = ""
            self._draft_deck_id = ""

        if self._deck_resolved:
            return
        is_arena = gt in ("GT_ARENA", "GT_UNDERGROUND_ARENA")

        if is_arena:
            if self._log_root:
                self._arena_tracker.sync(self._log_root, include_recent_sessions=True)
            asnap = self._arena_tracker.snapshot()
            cards = list(asnap.get("drafted_cards") or ())
            did = str(asnap.get("draft_deck_id") or "")
            arena_cls = str(asnap.get("hero_class") or "").upper()
            if self._my_hero_class and arena_cls and arena_cls != self._my_hero_class:
                cards = []
            if not cards and self._log_root:
                rec = read_arena_deck_from_decks_log(self._log_root, draft_deck_id=did)
                if rec and rec.get("drafted_cards"):
                    rec_cls = str(rec.get("hero_class") or "").upper()
                    if not self._my_hero_class or not rec_cls or rec_cls == self._my_hero_class:
                        cards = list(rec["drafted_cards"])
                        did = str(rec.get("draft_deck_id") or did)
            if cards:
                cls_zh = CLASS_ZH_MAP.get(self._my_hero_class, self._my_hero_class or "竞技场")
                self.set_initial_deck(
                    cards,
                    deck_name=f"竞技场 · {cls_zh}",
                    draft_deck_id=did,
                    _auto=True,
                )
                self._bound_my_pid = my_pid
                self._bound_game_type = gt
            # Also sync active Arena secret pool
            if self._arena_pool_provider is not None:
                mode_str = "underground" if gt == "GT_UNDERGROUND_ARENA" else "normal"
                pool = self._arena_pool_provider(mode_str)
                if pool:
                    self._secrets.set_arena_pool(pool)
        else:
            if self._log_root:
                deck_info = _read_latest_constructed_deck_from_decks_log(
                    self._log_root,
                    preferred_hero_class=self._my_hero_class,
                )
                if deck_info and deck_info.get("cards"):
                    deck_cls = str(deck_info.get("hero_class") or "").upper()
                    if not self._my_hero_class or not deck_cls or deck_cls == self._my_hero_class:
                        self.set_initial_deck(
                            list(deck_info["cards"]),
                            deck_name=str(deck_info.get("name") or ""),
                            deck_code=str(deck_info.get("deck_code") or ""),
                            sideboards=list(deck_info.get("sideboards") or ()),
                            _auto=True,
                        )
                        self._bound_my_pid = my_pid
                        self._bound_game_type = gt

    def _sync_heroes(self, log_state: Any) -> None:
        if not getattr(log_state, "available", False):
            return
        my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
        oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
        if my_pid == "0":
            return

        if self._synced_my_pid and self._synced_my_pid != my_pid:
            # Cosmetic pet / early tag caused pre-PlayerID `my_player_id` swap: flush swapped state cleanly!
            self._my_hero_class = ""
            self._oppo_hero_class = ""
            self._going_first = None
            self._initial_my_eids.clear()
            self._original_my_card_ids.clear()
            self._opponent.reset()
            for eid_r, ent_r in log_state.entity_dict.items():
                if str(ent_r.query_tag("CONTROLLER") or "") == my_pid and ent_r.query_tag("ZONE") in ("DECK", "HAND", "SETASIDE"):
                    self._initial_my_eids.add(str(eid_r))
                    cid_r = str(getattr(ent_r, "card_id", "") or "")
                    if cid_r:
                        self._lock_original_my_card_id(str(eid_r), cid_r, ent_r, log_state)
        self._synced_my_pid = my_pid

        # Check player entities' `HERO_ENTITY` first so class resolution works even after a hero dies or swaps
        for pid_s, is_me in ((my_pid, True), (oppo_pid, False)):
            p_eid = log_state.player_id_map_dict.get(pid_s) if hasattr(log_state, "player_id_map_dict") else None
            p_ent = log_state.entity_dict.get(p_eid) if p_eid else None
            hero_eid = str(p_ent.query_tag("HERO_ENTITY", "0") or "0") if p_ent is not None else "0"
            hero_ent = log_state.entity_dict.get(hero_eid) if hero_eid != "0" else None
            hero_cid = str(getattr(hero_ent, "card_id", "") or "") if hero_ent is not None else ""
            if hero_cid:
                cls = self._resolve_hero_class(hero_cid)
                if cls:
                    if is_me and not self._my_hero_class:
                        self._my_hero_class = cls
                    elif not is_me and not self._oppo_hero_class:
                        self._oppo_hero_class = cls

        if self._going_first is None and log_state.my_entity_id in log_state.entity_dict:
            fp = log_state.my_entity.query_tag("FIRST_PLAYER", "")
            if fp == "1":
                self._going_first = True
            elif log_state.oppo_entity_id in log_state.entity_dict and log_state.oppo_entity.query_tag("FIRST_PLAYER", "") == "1":
                self._going_first = False

        for ent in log_state.entity_dict.values():
            zone = str(ent.query_tag("ZONE") or "")
            if zone != "PLAY":
                continue
            cid = str(getattr(ent, "card_id", "") or "")
            if not cid:
                continue
            ctrl = str(ent.query_tag("CONTROLLER") or "")
            if ent.cardtype == "HERO":
                cls = self._resolve_hero_class(cid)
                if ctrl == my_pid and cls and not self._my_hero_class:
                    self._my_hero_class = cls
                elif ctrl == oppo_pid and cls and not self._oppo_hero_class:
                    self._oppo_hero_class = cls
            elif ent.cardtype == "HERO_POWER":
                if ctrl == my_pid:
                    self._my_hero_power_cid = cid
                elif ctrl == oppo_pid:
                    self._oppo_hero_power_cid = cid

    def _in_block_type(self, keyword: str) -> bool:
        kw = keyword.upper()
        for blk in self._block_stack:
            if kw in str(blk.get("block_type") or "").upper() or kw in str(blk.get("trigger_keyword") or "").upper():
                return True
        return False

    def _active_block_source_meta(self, log_state: Any) -> tuple[str, dict[str, Any]]:
        """Resolve `(card_id, card_meta)` of the innermost active block's source entity."""
        for blk in reversed(self._block_stack):
            raw_card = str(blk.get("card") or "").strip()
            eid = str(blk.get("entity_id") or (raw_card if raw_card.isdigit() else ""))
            cid = ""
            if eid and hasattr(log_state, "entity_dict"):
                ent = log_state.entity_dict.get(eid)
                if ent is not None:
                    cid = str(getattr(ent, "card_id", "") or "")
            if not cid:
                idx = raw_card.find("cardId=")
                if idx >= 0:
                    cid = raw_card[idx + 7 :].split(" ", 1)[0].rstrip("]")
            if cid:
                return cid, (self._lookup_card(cid) or {})
        return "", {}

    def _push_top_card(self, card_id: str) -> None:
        cid = str(card_id or "").strip()
        if not cid:
            return
        if cid in self._known_bottom_cards:
            self._known_bottom_cards.remove(cid)
        self._known_top_cards.insert(0, cid)
        if len(self._known_top_cards) > 12:
            del self._known_top_cards[12:]

    def _push_bottom_card(self, card_id: str) -> None:
        cid = str(card_id or "").strip()
        if not cid:
            return
        self._known_bottom_cards.append(cid)
        if len(self._known_bottom_cards) > 12:
            del self._known_bottom_cards[:-12]

    def _apply_choice_deck_order_effect(
        self,
        source_card_id: str,
        offered_card_ids: list[str],
        chosen_card_id: str,
    ) -> None:
        """Update known top/bottom deck order after Dredge / Waveshaping / Sightless Magistrate choices."""
        src_cid = str(source_card_id or "").strip()
        chosen = str(chosen_card_id or "").strip()
        if not src_cid or not chosen:
            return
        meta = self._lookup_card(src_cid) or {}
        txt = str(meta.get("text") or "")
        mechs = {str(m).upper() for m in (meta.get("mechanics") or ())}
        refs = {str(r).upper() for r in (meta.get("referencedTags") or ())}

        unchosen = [str(c) for c in offered_card_ids if c]
        if chosen in unchosen:
            unchosen.remove(chosen)

        is_dredge = "DREDGE" in mechs or "DREDGE" in refs or "探底" in txt
        if is_dredge:
            self._push_top_card(chosen)
            for u in unchosen:
                if u not in self._known_bottom_cards:
                    self._push_bottom_card(u)
            return

        # Cards like 波涛形塑 (TIME_701): "从你的牌库中发现一张牌。将其余选项置于牌库底。"
        if ("其余" in txt or "其他" in txt) and "牌库底" in txt:
            for u in unchosen:
                self._push_bottom_card(u)
            return

        if ("其余" in txt or "其他" in txt) and "牌库顶" in txt:
            for u in reversed(unchosen):
                self._push_top_card(u)
            return

        # Cards like 线圈携载机 (BE_150) / 盲眼监视者 (BT_323): place chosen card on top of friendly deck
        if "牌库顶" in txt and "对手" not in txt and "敌方" not in txt and "移除" not in txt and "摧毁" not in txt:
            if "置于" in txt:
                self._push_top_card(chosen)
                return

        if "牌库底" in txt and "对手" not in txt and "敌方" not in txt and "摧毁" not in txt:
            if "置于" in txt:
                self._push_bottom_card(chosen)

    def feed(self, line_info: Any, log_state: Any) -> None:
        """Consume one parsed event AFTER `update_state(log_state, line_info)` has run."""
        if line_info is None:
            return
        ltype = line_info.line_type
        info = line_info.info_dict

        if ltype == LOG_LINE_CREATE_GAME:
            self._reset_match_state()
            return

        if ltype == LOG_LINE_RESET_GAME:
            self._block_stack.clear()
            self._pending_play_eids.clear()
            self._played_eids.clear()
            self._entity_zones.clear()
            self._entity_damages.clear()
            self._entity_armors.clear()
            self._entity_controllers.clear()
            self._known_top_cards.clear()
            self._known_bottom_cards.clear()
            self._active_choice_ctx = None
            return

        if ltype == LOG_LINE_GENERAL_CHOICE_START:
            self._active_choice_ctx = {
                "choice_id": str(info.get("choice_id") or ""),
                "source_card_id": "",
                "player": "",
                "entities": [],
                "resolved": False,
            }
            return

        if ltype == LOG_LINE_NON_GENERAL_CHOICE_START:
            self._active_choice_ctx = None
            return

        if ltype == LOG_LINE_GENERAL_CHOICE_SOURCE:
            if self._active_choice_ctx is not None:
                self._active_choice_ctx["source_card_id"] = str(info.get("card_id") or "")
                self._active_choice_ctx["player"] = str(info.get("player") or "")
            return

        if ltype == LOG_LINE_GENERAL_CHOICE_ENTITY:
            if self._active_choice_ctx is not None:
                if not self._active_choice_ctx.get("player"):
                    self._active_choice_ctx["player"] = str(info.get("player") or "")
                cid = str(info.get("card_id") or "")
                eid = str(info.get("entity_id") or "")
                if not cid and eid and hasattr(log_state, "entity_dict"):
                    live = log_state.entity_dict.get(eid)
                    if live is not None:
                        cid = str(getattr(live, "card_id", "") or "")
                self._active_choice_ctx["entities"].append((eid, cid))
            return

        if ltype == LOG_LINE_CHOICE_ENTITY_CHOSEN:
            ctx = self._active_choice_ctx
            my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
            oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
            actor_pid = str(info.get("player") or (ctx.get("player") if ctx else "") or "")
            chosen_cid = str(info.get("card_id") or "")
            chosen_eid = str(info.get("entity_id") or "")
            if not chosen_cid and chosen_eid and ctx is not None:
                for oeid, ocid in ctx.get("entities") or ():
                    if oeid == chosen_eid and ocid:
                        chosen_cid = ocid
                        break
            if not chosen_cid and chosen_eid and hasattr(log_state, "entity_dict"):
                ce = log_state.entity_dict.get(chosen_eid)
                if ce is not None:
                    chosen_cid = str(getattr(ce, "card_id", "") or "")

            if chosen_cid and my_pid != "0" and actor_pid in (my_pid, oppo_pid):
                self._record_subcard_or_titan_ability(
                    chosen_cid,
                    None,
                    log_state,
                    fallback_is_mine=(actor_pid == my_pid),
                )

            if (
                ctx is not None
                and not ctx.get("resolved")
                and my_pid != "0"
                and actor_pid == my_pid
            ):
                ctx["resolved"] = True
                src_cid = str(ctx.get("source_card_id") or "")
                if canonical_base_id(src_cid) == "ETC_080" and chosen_cid:
                    self._taken_sideboard_canons.add(canonical_base_id(chosen_cid))
                offered_cids = [ocid for _oeid, ocid in (ctx.get("entities") or ()) if ocid]
                self._apply_choice_deck_order_effect(
                    src_cid,
                    offered_cids,
                    chosen_cid,
                )
            return

        if ltype in (LOG_LINE_GAME_INFO, LOG_LINE_PLAYER_ID):
            if getattr(log_state, "my_player_id", "0") != "0":
                self._sync_heroes(log_state)
                self._auto_bind_deck(log_state)
            return

        if ltype == LOG_LINE_BLOCK_START:
            self._block_stack.append(dict(info))
            self._secrets.on_block_start(info, log_state)
            btype = str(info.get("block_type") or "").upper()
            raw_card_ref = str(info.get("card") or "").strip()
            blk_eid = str(info.get("entity_id") or (raw_card_ref if raw_card_ref.isdigit() else ""))
            blk_ent = log_state.entity_dict.get(blk_eid) if blk_eid else None
            if blk_ent is not None:
                blk_cid = str(getattr(blk_ent, "card_id", "") or "")
                if blk_cid:
                    self._record_subcard_or_titan_ability(blk_cid, blk_ent, log_state)
            if btype == "PLAY" and blk_eid:
                eid = blk_eid
                self._played_eids.add(eid)
                ent = log_state.entity_dict.get(eid)
                if ent is not None:
                    is_mine = log_state.is_my_entity(ent)
                    cid = str(getattr(ent, "card_id", "") or "")
                    if cid:
                        self._pending_play_eids.pop(eid, None)
                        self._counters.on_card_played(
                            eid, is_mine, log_state, my_hero_class=self._my_hero_class
                        )
                        if not is_mine:
                            self._opponent.on_entity_revealed(eid, cid, log_state)
                    else:
                        # Opponent hand cards often arrive with empty cardId on BLOCK_START PLAY
                        # and reveal their real CardID on the subsequent SHOW_ENTITY inside this block.
                        self._pending_play_eids[eid] = is_mine
            return

        if ltype == LOG_LINE_BLOCK_END:
            if self._block_stack:
                popped = self._block_stack.pop()
                if str(popped.get("block_type") or "").upper() == "PLAY" and popped.get("entity_id"):
                    self._pending_play_eids.pop(str(popped["entity_id"]), None)
            self._secrets.on_block_end(log_state)
            return

        if ltype in (LOG_LINE_SHOW_ENTITY, LOG_LINE_CHANGE_ENTITY):
            eid = str(info.get("entity") or "")
            cid = str(info.get("card") or "")
            if eid and cid:
                ent_live = log_state.entity_dict.get(eid) if hasattr(log_state, "entity_dict") else None
                if ltype == LOG_LINE_SHOW_ENTITY:
                    self._lock_original_my_card_id(eid, cid, ent_live, log_state)
                self._record_subcard_or_titan_ability(cid, ent_live, log_state)
                if eid in self._pending_play_eids:
                    is_mine = self._pending_play_eids.pop(eid)
                    self._counters.on_card_played(
                        eid, is_mine, log_state, my_hero_class=self._my_hero_class
                    )
                self._counters.on_entity_revealed(eid, cid)
                self._opponent.on_entity_revealed(eid, cid, log_state)
            return

        if ltype == LOG_LINE_HIDE_ENTITY:
            eid = str(info.get("entity") or "")
            tag = str(info.get("tag") or "")
            val = str(info.get("value") or "")
            if eid and tag == "ZONE":
                prev_z = self._entity_zones.get(eid, "HAND")
                self._entity_zones[eid] = val
                ent_live = log_state.entity_dict.get(eid) if hasattr(log_state, "entity_dict") else None
                if ent_live is not None and val == "DECK" and log_state.is_my_entity(ent_live) and self._in_block_type("TRADE"):
                    self._known_top_cards.clear()
                    self._known_bottom_cards.clear()
                active_src_cid, _ = self._active_block_source_meta(log_state)
                self._opponent.on_entity_zone_change(
                    eid,
                    prev_z or "HAND",
                    val,
                    log_state,
                    in_trade_block=self._in_block_type("TRADE"),
                    active_source_card_id=active_src_cid,
                )
            return

        if ltype == LOG_LINE_FULL_ENTITY:
            eid = str(info.get("entity") or "")
            cid = str(info.get("card") or "")
            if eid and cid:
                ent_live = log_state.entity_dict.get(eid) if hasattr(log_state, "entity_dict") else None
                self._lock_original_my_card_id(eid, cid, ent_live, log_state)
                self._record_subcard_or_titan_ability(cid, ent_live, log_state)
                self._counters.on_entity_revealed(eid, cid)
                self._opponent.on_entity_revealed(eid, cid, log_state)
            return

        if ltype in (LOG_LINE_TAG_CHANGE, LOG_LINE_TAG):
            tag = str(info.get("tag") or "")
            val = str(info.get("value") or "")
            eid = str(info.get("entity") if ltype == LOG_LINE_TAG_CHANGE else getattr(log_state, "current_update_id", ""))

            if ltype == LOG_LINE_TAG_CHANGE and info.get("entity") == "GameEntity":
                if tag == "STEP":
                    self._handle_step_change(val, log_state)
                elif tag == "STATE" and val == "COMPLETE":
                    self._maybe_finalize_match(log_state)
                return

            ent = log_state.entity_dict.get(eid) if eid else None
            # In Blizzard Power.log, player TAG_CHANGE lines often carry BattleTag names
            # (`Entity=Player#1234`) rather than numeric entity IDs (`2` / `3`).
            if ent is None and eid and getattr(log_state, "available", False):
                if eid == getattr(log_state, "my_name", ""):
                    eid = str(log_state.my_entity_id)
                    ent = log_state.entity_dict.get(eid)
                elif eid == getattr(log_state, "oppo_name", ""):
                    eid = str(log_state.oppo_entity_id)
                    ent = log_state.entity_dict.get(eid)
                else:
                    for pid_k, pname in (getattr(log_state, "player_names", None) or {}).items():
                        if pname == eid:
                            mapped = (getattr(log_state, "player_id_map_dict", None) or {}).get(pid_k)
                            if mapped:
                                eid = str(mapped)
                                ent = log_state.entity_dict.get(eid)
                            break

            if ent is None:
                return

            if tag == "PLAYSTATE" and val in ("WON", "LOST", "TIED"):
                self._maybe_finalize_match(log_state)
                return

            if tag == "ZONE":
                prev_zone = self._entity_zones.get(eid, "")
                self._entity_zones[eid] = val
                self._handle_zone_tag(eid, ent, val, log_state, prev_zone=prev_zone)
            elif tag == "CONTROLLER":
                prev_ctrl = self._entity_controllers.get(eid, "")
                self._entity_controllers[eid] = val
                ent_cid = str(getattr(ent, "card_id", "") or "")
                if ent_cid:
                    self._record_subcard_or_titan_ability(ent_cid, ent, log_state)
                # Only treat TAG_CHANGE from an established controller as a mid-game control transfer
                # (initial FULL_ENTITY child `LOG_LINE_TAG` lines have `prev_ctrl == ""`!).
                if ltype == LOG_LINE_TAG_CHANGE and prev_ctrl and prev_ctrl != val:
                    self._opponent.on_controller_change(eid, prev_ctrl, val, log_state)
                    my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
                    if (
                        self._setup_complete
                        and my_pid != "0"
                        and val == my_pid
                        and str(ent.query_tag("ZONE") or "") == "DECK"
                        and str(ent.cardtype or "") not in _HIDDEN_CARD_TYPES
                    ):
                        # Hostile cards (Plagues / Bombs) shuffled into our deck shuffle the whole deck
                        _src_cid, src_meta = self._active_block_source_meta(log_state)
                        src_txt = str(src_meta.get("text") or "")
                        if "牌库顶" not in src_txt and "牌库底" not in src_txt:
                            self._known_top_cards.clear()
                            self._known_bottom_cards.clear()
            elif tag == "DAMAGE":
                old_dmg = self._entity_damages.get(eid, 0)
                try:
                    new_dmg = int(val or 0)
                except (TypeError, ValueError):
                    new_dmg = old_dmg
                self._entity_damages[eid] = new_dmg
                self._secrets.on_damage_tag(eid, new_dmg, old_dmg, log_state)
            elif tag == "ARMOR":
                old_arm = self._entity_armors.get(eid, int(ent.query_tag("ARMOR") or 0))
                try:
                    new_arm = int(val or 0)
                except (TypeError, ValueError):
                    new_arm = old_arm
                self._entity_armors[eid] = new_arm
                if new_arm < old_arm:
                    self._secrets.on_armor_damaged(eid, old_arm - new_arm, log_state)
            elif tag in ("CANT_PLAY", "231", "COUNTERED"):
                try:
                    is_cnt = int(val or 0) > 0
                except (TypeError, ValueError):
                    is_cnt = str(val).upper() == "TRUE"
                if is_cnt:
                    self._counters.on_card_countered(eid)
                    self._secrets.on_card_countered(eid)
            elif tag in ("RESOURCES_USED", "RESOURCES", "TEMP_RESOURCES"):
                self._secrets.on_mana_changed(log_state)
            elif tag == "CARDTYPE" and val in ("HERO", "HERO_POWER"):
                self._sync_heroes(log_state)
            else:
                self._opponent.on_tag_change(eid, tag, val, log_state)

    def _handle_step_change(self, step: str, log_state: Any) -> None:
        step_u = str(step or "").upper()
        if step_u == self._last_step:
            return
        prev_step = self._last_step
        self._last_step = step_u

        self._sync_heroes(log_state)
        self._opponent.on_step(step_u, log_state)

        if step_u == "BEGIN_MULLIGAN":
            my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
            if my_pid != "0":
                for eid, ent in log_state.entity_dict.items():
                    ctrl_e = str(ent.query_tag("CONTROLLER") or "")
                    if ctrl_e:
                        self._entity_controllers[str(eid)] = ctrl_e
                    if ctrl_e == my_pid and ent.query_tag("ZONE") in ("DECK", "HAND", "SETASIDE"):
                        self._initial_my_eids.add(str(eid))
                        cid_e = str(getattr(ent, "card_id", "") or "")
                        if cid_e:
                            self._lock_original_my_card_id(str(eid), cid_e, ent, log_state)
                # Record my initial mulligan hand entities ordered by zone_pos
                mull = [
                    (int(ent.query_tag("ZONE_POSITION") or 0), str(eid))
                    for eid, ent in log_state.entity_dict.items()
                    if str(ent.query_tag("CONTROLLER") or "") == my_pid
                    and ent.query_tag("ZONE") == "HAND"
                    and ent.cardtype not in _HIDDEN_CARD_TYPES
                    and not is_coin_entity(str(getattr(ent, "card_id", "") or ""), ent, self._lookup_card)
                ]
                mull.sort()
                self._mulligan_entity_ids = [eid for _, eid in mull]
            self._auto_bind_deck(log_state)

        elif step_u == "MAIN_ACTION":
            if not self._setup_complete:
                self._setup_complete = True
                self._auto_bind_deck(log_state)
            turn = int(getattr(log_state, "game_num_turns_in_play", 0) or 0)
            if turn != self._last_turn_notified:
                self._last_turn_notified = turn
                is_mine = False
                try:
                    is_mine = bool(log_state.available and log_state.is_my_turn)
                except Exception:
                    pass
                self._counters.on_turn_start(is_mine, turn)
                if not is_mine:
                    self._secrets.on_turn_boundary(EVT_TURN_START, log_state)

        elif step_u == "MAIN_END":
            try:
                if log_state.available and log_state.is_my_turn:
                    self._secrets.on_turn_boundary(EVT_TURN_END, log_state)
            except Exception:
                pass
        elif step_u == "FINAL_GAMEOVER" or prev_step == "FINAL_WRAPUP":
            self._maybe_finalize_match(log_state)

    def _handle_zone_tag(self, eid: str, ent: Any, new_zone: str, log_state: Any, *, prev_zone: str = "") -> None:
        my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
        oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
        ctrl = str(ent.query_tag("CONTROLLER") or "")
        if my_pid == "0" or not ctrl:
            return

        is_mine = ctrl == my_pid
        cid = str(getattr(ent, "card_id", "") or "")
        ctype = str(ent.cardtype or "")

        if new_zone == "PLAY":
            self._played_eids.add(str(eid))
            if is_mine and cid:
                play_meta = self._lookup_card(cid) or {}
                play_txt = str(play_meta.get("text") or "")
                # Explicit whole-deck reorder / shuffle effects invalidate prior top/bottom order
                if "按法力值消耗" in play_txt and "排序" in play_txt:
                    self._known_top_cards.clear()
                    self._known_bottom_cards.clear()
                elif cid == "TSC_908" or ("手牌和牌库底" in play_txt and "交换" in play_txt):
                    # Sir Finley, Sea Guide swaps current hand with bottom of deck
                    self._known_bottom_cards.clear()

        if (
            is_mine
            and self._setup_complete
            and new_zone == "DECK"
            and prev_zone != "DECK"
            and ctype not in _HIDDEN_CARD_TYPES
        ):
            src_cid, src_meta = self._active_block_source_meta(log_state)
            src_txt = str(src_meta.get("text") or "")
            if self._in_block_type("TRADE"):
                # Tradeable cards shuffle the entire friendly deck on Blizzard's server
                self._known_top_cards.clear()
                self._known_bottom_cards.clear()
            elif src_cid == "TSC_908" or ("手牌和牌库底" in src_txt and "交换" in src_txt):
                if cid:
                    self._push_bottom_card(cid)
            elif "牌库底" in src_txt and "对手" not in src_txt and "敌方" not in src_txt:
                if cid:
                    self._push_bottom_card(cid)
            elif (
                "牌库顶" in src_txt
                and "对手" not in src_txt
                and "敌方" not in src_txt
                and "移除" not in src_txt
                and "摧毁" not in src_txt
            ):
                if cid:
                    self._push_top_card(cid)
            else:
                # Any other card shuffled into friendly DECK randomizes deck order and invalidates Dredge top/bottom!
                self._known_top_cards.clear()
                self._known_bottom_cards.clear()

        if (
            is_mine
            and self._setup_complete
            and prev_zone == "DECK"
            and new_zone in ("HAND", "PLAY", "GRAVEYARD", "SECRET", "REMOVEDFROMGAME")
            and ctype not in _HIDDEN_CARD_TYPES
        ):
            _src_cid, src_meta = self._active_block_source_meta(log_state)
            src_txt = str(src_meta.get("text") or "")
            if "牌库底" in src_txt and ("抽" in src_txt or "召唤" in src_txt or "摧毁" in src_txt or "交换" in src_txt):
                if cid and cid in self._known_bottom_cards:
                    self._known_bottom_cards.remove(cid)
                elif self._known_bottom_cards:
                    self._known_bottom_cards.pop()
            elif self._known_top_cards:
                if not cid or self._known_top_cards[0] == cid:
                    self._known_top_cards.pop(0)
                elif cid in self._known_top_cards:
                    self._known_top_cards.remove(cid)

        if new_zone == "HAND" and is_mine:
            if cid:
                self._lock_original_my_card_id(eid, cid, ent, log_state)
            self._secrets.on_friendly_hand_entry(eid, log_state, from_deck=(prev_zone == "DECK"))
        elif new_zone == "GRAVEYARD":
            if ctype == "MINION" and (ent.query_tag("DIED_IN_PLAY") == "1" or prev_zone == "PLAY"):
                self._counters.on_minion_died(eid, is_mine, cid, log_state)
                if not is_mine:
                    self._secrets.on_opponent_minion_died(log_state, minion_eid=str(eid))
            elif ctype == "WEAPON" and (ent.query_tag("DIED_IN_PLAY") == "1" or prev_zone == "PLAY"):
                self._counters.on_weapon_destroyed(eid, is_mine, cid, log_state)
            elif ctype not in _HIDDEN_CARD_TYPES and not is_coin_entity(cid, ent, self._lookup_card):
                if prev_zone == "DECK":
                    self._counters.on_card_lost(eid, is_mine, cid, "burned", log_state)
                elif (
                    prev_zone == "HAND"
                    and str(eid) not in self._played_eids
                    and str(eid) not in self._pending_play_eids
                    and int(ent.query_tag("JUST_PLAYED") or 0) == 0
                ):
                    self._counters.on_card_lost(eid, is_mine, cid, "discarded", log_state)
        elif new_zone == "SECRET" and not is_mine:
            raw_cls_tag = str(ent.query_tag("CLASS") or "").strip().upper()
            tag_cls = _TAG_CLASS_MAP.get(raw_cls_tag, "")
            meta = self._lookup_card(cid) or {}
            sec_cls = tag_cls or str(meta.get("cardClass") or "").upper() or self._oppo_hero_class
            self._secrets.on_secret_entered(eid, sec_cls, log_state)
        elif new_zone != "SECRET" and not is_mine:
            self._secrets.on_secret_left(eid, cid)

        if ctrl == oppo_pid:
            eff_prev = prev_zone or (self._opponent._meta[eid].last_zone if eid in self._opponent._meta else "")
            active_src_cid, _ = self._active_block_source_meta(log_state)
            self._opponent.on_entity_zone_change(
                eid,
                eff_prev,
                new_zone,
                log_state,
                in_dredge_block=self._in_block_type("DREDGE"),
                in_trade_block=self._in_block_type("TRADE"),
                active_source_card_id=active_src_cid,
            )

    def _maybe_finalize_match(self, log_state: Any) -> None:
        if self._match_recorded or not getattr(log_state, "available", False):
            return
        if bool(getattr(log_state, "is_spectator", False)):
            self._match_recorded = True
            return
        if log_state.my_entity_id not in log_state.entity_dict:
            return
        playstate = str(log_state.my_entity.query_tag("PLAYSTATE", "") or "").upper()
        if playstate not in ("WON", "LOST", "TIED"):
            return
        self._match_recorded = True
        self._sync_heroes(log_state)
        self._opponent.sync_from_state(log_state)
        gt = str(getattr(log_state, "game_type", "") or "").upper()
        game_mode = _classify_game_mode(gt)
        is_arena = game_mode == "arena"
        pred = None
        if not is_arena:
            pred = self._archetype.predict(
                self._oppo_hero_class,
                self._opponent.original_seen_card_ids(),
                allow_remote_warm=False,
                seen_card_counts=self._opponent.original_seen_card_counts(),
                format_type=str(getattr(log_state, "format_type", "") or ""),
            )
        cached_arch = str(getattr(self, "_last_oppo_archetype", "") or "")
        record = {
            "match_key": f"{getattr(log_state, 'session_id', 's')}:{getattr(log_state, 'game_generation', 0)}",
            "played_at": time.time(),
            "game_mode": game_mode,
            "game_type": gt,
            "format_type": str(getattr(log_state, "format_type", "") or "").upper(),
            "my_class": self._my_hero_class or "UNKNOWN",
            "oppo_class": self._oppo_hero_class or "UNKNOWN",
            "deck_name": self._deck_name,
            "deck_code": self._deck_code,
            "oppo_archetype": str((pred or {}).get("name") or cached_arch),
            "result": playstate,
            "going_first": self._going_first,
            "turns": max(1, (int(getattr(log_state, "game_num_turns_in_play", 1) or 1) + 1) // 2),
            "duration_sec": max(1, int(time.time() - self._match_started_at)),
            "draft_deck_id": self._draft_deck_id,
            "build_number": int(getattr(log_state, "build_number", 0) or 0),
        }
        if self._on_match_complete is not None:
            try:
                self._on_match_complete(record)
            except Exception:
                pass

    def _compute_player_deck_view(self, log_state: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Compute player's remaining deck rows, draw probabilities, Highlander status, & board attack."""
        my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
        oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")

        deck_eids_count = 0
        my_hand_count = 0
        drawn_original: Counter[str] = Counter()
        extra_in_deck: Counter[tuple[str, str, bool]] = Counter()
        known_in_deck: Counter[str] = Counter()

        my_board_atk = 0
        oppo_board_atk = 0

        for eid, ent in log_state.entity_dict.items():
            ctrl = str(ent.query_tag("CONTROLLER") or "")
            zone = str(ent.query_tag("ZONE") or "")
            ctype = str(ent.cardtype or "")
            cid = str(getattr(ent, "card_id", "") or "")

            if zone == "PLAY" and ctype in ("MINION", "HERO"):
                atk = int(ent.query_tag("ATK") or 0)
                if atk > 0 and int(ent.query_tag("FROZEN") or 0) == 0 and int(ent.query_tag("DORMANT") or 0) == 0 and int(ent.query_tag("CANT_ATTACK") or 0) == 0:
                    mult = 2 if int(ent.query_tag("WINDFURY") or 0) > 0 else 1
                    if ctrl == my_pid:
                        if ctype == "HERO" or int(ent.query_tag("EXHAUSTED") or 0) == 0 or int(ent.query_tag("CHARGE") or 0) > 0:
                            my_board_atk += atk * mult
                    elif ctrl == oppo_pid:
                        oppo_board_atk += atk * mult

            if ctype in _HIDDEN_CARD_TYPES:
                continue
            if ctrl != my_pid:
                stolen_orig = self._original_my_card_ids.get(str(eid), "")
                if not stolen_orig and str(eid) in self._initial_my_eids and cid:
                    self._lock_original_my_card_id(str(eid), cid, ent, log_state)
                    stolen_orig = self._original_my_card_ids.get(str(eid), "")
                if stolen_orig:
                    drawn_original[stolen_orig] += 1
                continue

            if zone == "HAND":
                my_hand_count += 1

            if zone == "DECK":
                deck_eids_count += 1
                is_created = (
                    (str(eid) not in self._initial_my_eids)
                    if self._initial_my_eids
                    else (
                        str(ent.query_tag("CREATOR", "0")) not in ("", "0")
                        or str(ent.query_tag("CREATOR_DBID", "0")) not in ("", "0")
                        or str(ent.query_tag("DISPLAYED_CREATOR", "0")) not in ("", "0")
                        or int(ent.query_tag("CASTS_WHEN_DRAWN") or 0) > 0
                    )
                )
                if is_created:
                    resolved = self._resolve_shuffled_deck_token(ent, log_state)
                    if resolved is not None:
                        extra_in_deck[resolved] += 1
                elif cid:
                    self._lock_original_my_card_id(str(eid), cid, ent, log_state)
                    known_in_deck[self._original_my_card_ids.get(str(eid), cid)] += 1
            elif zone in ("HAND", "PLAY", "GRAVEYARD", "SECRET", "REMOVEDFROMGAME"):
                orig_cid = self._original_my_card_ids.get(str(eid), "")
                eff_cid = orig_cid or cid
                if eff_cid and not is_coin_entity(eff_cid, ent, self._lookup_card):
                    is_created = (
                        not orig_cid
                        and (
                            (str(eid) not in self._initial_my_eids)
                            if self._initial_my_eids
                            else (str(ent.query_tag("CREATOR", "0")) not in ("", "0"))
                        )
                    )
                    if not is_created:
                        if not orig_cid:
                            self._lock_original_my_card_id(str(eid), eff_cid, ent, log_state)
                        drawn_original[eff_cid] += 1

        # Combine initial starting deck - drawn original (with CORE_/VAN_ canonical reprint reconciliation) + extra shuffled-in cards
        rows: list[dict[str, Any]] = []
        remaining_counts: Counter[str] = Counter()

        def _row_synergy_fields(meta: dict[str, Any], is_hazard: bool = False) -> dict[str, Any]:
            raw_races = meta.get("races")
            races = [str(r).upper() for r in raw_races if r] if isinstance(raw_races, list) else []
            if not races and meta.get("race"):
                races = [str(meta["race"]).upper()]
            school = str(meta.get("spellSchool") or "").upper()
            mechs = [str(m).upper() for m in (meta.get("mechanics") or ()) if m]
            refs = [str(r).upper() for r in (meta.get("referencedTags") or ()) if r]
            txt = str(meta.get("text") or "")
            has_dr = "DEATHRATTLE" in mechs or "亡语：" in txt or "亡语:" in txt
            return {
                "races": races,
                "spell_school": school,
                "mechanics": mechs[:6],
                "referenced_tags": refs[:6],
                "has_deathrattle": has_dr,
                "text_hint": txt[:120],
                "is_hazard": is_hazard,
            }

        # Auto-infer 30-card Constructed deck when Decks.log was missing / reconnected mid-match
        gt_u = str(getattr(log_state, "game_type", "") or "").upper()
        ft_u = str(getattr(log_state, "format_type", "") or "").upper()
        is_arena_mode = gt_u in ("GT_ARENA", "GT_UNDERGROUND_ARENA")
        if not self._deck_resolved and not is_arena_mode and self._my_hero_class:
            obs_evidence = Counter(drawn_original) + Counter(known_in_deck)
            distinct_canons = {canonical_base_id(k) for k, v in obs_evidence.items() if k and v > 0}
            if len(distinct_canons) >= 2:
                sig = (self._my_hero_class, ft_u, tuple(sorted(obs_evidence.items())))
                if sig != self._inferred_cache_sig:
                    self._inferred_cache_sig = sig
                    pred_me = self._archetype.predict(
                        self._my_hero_class,
                        list(obs_evidence.keys()),
                        allow_remote_warm=False,
                        seen_card_counts=dict(obs_evidence),
                        format_type=ft_u,
                    )
                    if pred_me and int(pred_me.get("confidence_pct") or 0) >= 50 and pred_me.get("predicted_deck"):
                        inf_cnts: Counter[str] = Counter()
                        canon_to_cid: dict[str, str] = {}
                        for prow in pred_me["predicted_deck"]:
                            pcid = str(prow.get("card_id") or "")
                            exp_c = int(prow.get("expected_count") or 0)
                            if pcid and exp_c > 0:
                                inf_cnts[pcid] = exp_c
                                canon_to_cid[canonical_base_id(pcid)] = pcid
                        for ocid, ocnt in obs_evidence.items():
                            ock = canonical_base_id(ocid)
                            mapped_cid = canon_to_cid.get(ock, ocid)
                            if inf_cnts[mapped_cid] < ocnt:
                                inf_cnts[mapped_cid] = ocnt
                        self._deck_inferred = True
                        self._inferred_deck_counts = inf_cnts
                        self._inferred_deck_name = f"反推 · {pred_me['name']} ({pred_me['confidence_pct']}%)"
                        self._inferred_deck_code = str(pred_me.get("deck_code") or "")

        active_deck_counts = self._initial_deck_counts if self._initial_deck_counts else self._inferred_deck_counts

        if active_deck_counts:
            drawn_pool = Counter(drawn_original)
            # First pass: exact CardID deduction
            exact_deducted: dict[str, int] = {}
            for cid, init_cnt in active_deck_counts.items():
                take = min(init_cnt, drawn_pool.get(cid, 0))
                exact_deducted[cid] = take
                if take > 0:
                    drawn_pool[cid] -= take
            # Second pass: canonical reprint fallback (e.g. Decks.log EX1_287 vs Power.log CORE_EX1_287)
            canon_leftover: Counter[str] = Counter()
            for d_cid, d_cnt in drawn_pool.items():
                if d_cnt > 0:
                    canon_leftover[_canonical_card_id(d_cid)] += d_cnt

            for cid, init_cnt in active_deck_counts.items():
                used = exact_deducted.get(cid, 0)
                need = init_cnt - used
                if need > 0:
                    c_key = _canonical_card_id(cid)
                    extra_take = min(need, canon_leftover.get(c_key, 0))
                    if extra_take > 0:
                        used += extra_take
                        canon_leftover[c_key] -= extra_take
                rem = max(0, init_cnt - used)
                if rem > 0:
                    remaining_counts[cid] += rem
                meta = self._lookup_card(cid) or {}
                rows.append({
                    "card_id": cid,
                    "name_zh": str(meta.get("name") or cid),
                    "cost": int(meta.get("cost") or 0),
                    "rarity": str(meta.get("rarity") or "COMMON").upper(),
                    "card_class": str(meta.get("cardClass") or "NEUTRAL").upper(),
                    "card_type": str(meta.get("type") or "MINION").upper(),
                    "count": rem,
                    "initial_count": init_cnt,
                    "drawn_out": rem == 0,
                    "created_in_deck": False,
                    **_row_synergy_fields(meta, False),
                })
        elif known_in_deck:
            for cid, cnt in known_in_deck.items():
                remaining_counts[cid] += cnt
                meta = self._lookup_card(cid) or {}
                rows.append({
                    "card_id": cid,
                    "name_zh": str(meta.get("name") or cid),
                    "cost": int(meta.get("cost") or 0),
                    "rarity": str(meta.get("rarity") or "COMMON").upper(),
                    "card_class": str(meta.get("cardClass") or "NEUTRAL").upper(),
                    "card_type": str(meta.get("type") or "MINION").upper(),
                    "count": cnt,
                    "initial_count": cnt,
                    "drawn_out": False,
                    "created_in_deck": False,
                    **_row_synergy_fields(meta, False),
                })

        hazard_count = 0
        my_hazard_names: Counter[str] = Counter()
        for (cid, disp_name, is_haz), cnt in extra_in_deck.items():
            remaining_counts[cid] += cnt
            meta = self._lookup_card(cid) or {}
            if is_haz:
                hazard_count += cnt
                my_hazard_names[disp_name] += cnt
            rows.append({
                "card_id": cid,
                "name_zh": disp_name or str(meta.get("name") or cid),
                "cost": int(meta.get("cost") or 0),
                "rarity": str(meta.get("rarity") or "COMMON").upper(),
                "card_class": str(meta.get("cardClass") or "NEUTRAL").upper(),
                "card_type": str(meta.get("type") or "SPELL").upper(),
                "count": cnt,
                "initial_count": cnt,
                "drawn_out": False,
                "created_in_deck": True,
                **_row_synergy_fields(meta, is_haz),
            })

        hazard_summary = " · ".join(
            f"{nm}×{c}" for nm, c in sorted(my_hazard_names.items(), key=lambda x: (-x[1], x[0]))[:3]
        )

        rows.sort(key=lambda r: (1 if r["drawn_out"] else 0, 0 if r.get("is_hazard") else 1, r["cost"], 1 if r["created_in_deck"] else 0, r["name_zh"]))

        # Effective deck size prefers live DECK entity count when available
        eff_deck_size = deck_eids_count if deck_eids_count > 0 else sum(remaining_counts.values())

        # Count remaining types & Highlander (no duplicates) status
        minions_left = 0
        spells_left = 0
        weapons_left = 0
        locations_left = 0
        duplicate_names: list[str] = []
        mana_curve: dict[str, int] = {str(i): 0 for i in range(7)}
        mana_curve["7+"] = 0

        for cid, cnt in remaining_counts.items():
            if cnt <= 0:
                continue
            meta = self._lookup_card(cid) or {}
            ctype = str(meta.get("type") or "").upper()
            if ctype == "MINION":
                minions_left += cnt
            elif ctype == "SPELL":
                spells_left += cnt
            elif ctype == "WEAPON":
                weapons_left += cnt
            elif ctype == "LOCATION":
                locations_left += cnt
            if cnt >= 2:
                duplicate_names.append(str(meta.get("name") or cid))
            cost = int(meta.get("cost") or 0)
            bkey = "7+" if cost >= 7 else str(max(0, cost))
            mana_curve[bkey] += cnt

        fatigue_val = 0
        if getattr(log_state, "available", False) and log_state.my_entity_id in log_state.entity_dict:
            fatigue_val = int(log_state.my_entity.query_tag("FATIGUE") or 0)
        next_fatigue = (fatigue_val + 1) if eff_deck_size == 0 else 0

        # Reconcile known top/bottom deck cards against live remaining deck copies
        avail_pool = Counter(remaining_counts) if remaining_counts else None
        top_cards: list[dict[str, Any]] = []
        pruned_top: list[str] = []
        for cid in self._known_top_cards:
            if eff_deck_size <= 0:
                break
            if avail_pool is not None:
                if avail_pool.get(cid, 0) <= 0:
                    continue
                avail_pool[cid] -= 1
            pruned_top.append(cid)
            meta = self._lookup_card(cid) or {}
            top_cards.append({
                "card_id": cid,
                "name_zh": str(meta.get("name") or cid),
                "cost": int(meta.get("cost") or 0),
                "rarity": str(meta.get("rarity") or "COMMON").upper(),
                "card_class": str(meta.get("cardClass") or "NEUTRAL").upper(),
                "position": len(top_cards) + 1,
            })
        self._known_top_cards = pruned_top[:8]

        bottom_cards: list[dict[str, Any]] = []
        pruned_bottom: list[str] = []
        for cid in self._known_bottom_cards:
            if eff_deck_size <= 0:
                break
            if avail_pool is not None:
                if avail_pool.get(cid, 0) <= 0:
                    continue
                avail_pool[cid] -= 1
            pruned_bottom.append(cid)
            meta = self._lookup_card(cid) or {}
            bottom_cards.append({
                "card_id": cid,
                "name_zh": str(meta.get("name") or cid),
                "cost": int(meta.get("cost") or 0),
                "rarity": str(meta.get("rarity") or "COMMON").upper(),
                "card_class": str(meta.get("cardClass") or "NEUTRAL").upper(),
                "position": len(bottom_cards) + 1,
            })
        self._known_bottom_cards = pruned_bottom[-8:]

        odds = {
            "deck_size": eff_deck_size,
            "hand_count": my_hand_count,
            "overdraw_risk": my_hand_count >= 9,
            "hazard_count": hazard_count,
            "hazard_summary": hazard_summary,
            "hazard_draw_1_pct": _hypergeom_at_least_one(eff_deck_size, hazard_count, 1) if hazard_count > 0 else 0.0,
            "draw_1_pct": _hypergeom_at_least_one(eff_deck_size, 1, 1),
            "draw_2_pct": _hypergeom_at_least_one(eff_deck_size, 2, 1),
            "minions_left": minions_left,
            "spells_left": spells_left,
            "weapons_left": weapons_left,
            "locations_left": locations_left,
            "highlander_active": len(duplicate_names) == 0,
            "duplicate_names": duplicate_names[:4],
            "next_fatigue": next_fatigue,
            "my_board_attack": my_board_atk,
            "oppo_board_attack": oppo_board_atk,
            "mana_curve": mana_curve,
            "top_cards": top_cards[:5],
            "bottom_cards": bottom_cards[-5:],
            "_remaining_counts": dict(remaining_counts),
        }
        return rows, odds

    def _compute_discover_view(
        self,
        log_state: Any,
        is_arena: bool,
        *,
        remaining_deck_counts: Optional[dict[str, int]] = None,
        lethal_view: Optional[dict[str, Any]] = None,
    ) -> Optional[dict[str, Any]]:
        if not getattr(log_state, "general_choice_ready", False):
            return None
        if getattr(log_state, "general_choice_player", None) != getattr(log_state, "my_player_id", None):
            return None
        cards_map = getattr(log_state, "general_choice_cards", None) or {}
        if not cards_map:
            return None
        ordered_indices = sorted(cards_map.keys())
        offered = [str(cards_map[i] or "") for i in ordered_indices if cards_map.get(i)]
        if not (2 <= len(offered) <= 4):
            return None

        # Gather live board facts for `GameStateFacts`
        my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
        avail_mana = 0
        try:
            my_e = log_state.my_entity
            avail_mana = max(
                0,
                int(my_e.query_tag("RESOURCES") or 0)
                - int(my_e.query_tag("RESOURCES_USED") or 0)
                + int(my_e.query_tag("TEMP_RESOURCES") or 0),
            )
        except Exception:
            pass
        hand_count = 0
        friendly_board = 0
        for ent in log_state.entity_dict.values():
            if str(ent.query_tag("CONTROLLER") or "") != my_pid:
                continue
            z = str(ent.query_tag("ZONE") or "")
            if z == "HAND" and ent.cardtype not in _HIDDEN_CARD_TYPES:
                hand_count += 1
            elif z == "PLAY" and ent.cardtype in ("MINION", "LOCATION"):
                friendly_board += 1

        lv = lethal_view or {}
        facts = {
            "available_mana": avail_mana,
            "hand_count": hand_count,
            "max_hand_size": 10,
            "friendly_minions": friendly_board,
            "max_board_size": 7,
            "source_card_id": str(getattr(log_state, "general_choice_source_card_id", "") or ""),
            "missing_lethal_damage": int(lv.get("missing_damage") or 0) if not lv.get("is_lethal") else 0,
            "spell_power": int(lv.get("spell_power") or 0),
            "enemy_taunt_count": int(lv.get("enemy_taunt_count") or 0),
            "oppo_board_attack": int(lv.get("oppo_board_attack") or 0),
            "my_effective_hp": int(lv.get("my_effective_hp") or 30),
        }

        constructed_stats = None
        if not is_arena:
            constructed_stats = self._archetype.constructed_card_stats(self._my_hero_class)

        if self._arena_discover_fn is not None:
            try:
                res = self._arena_discover_fn(
                    offered_card_ids=offered,
                    hero_class=self._my_hero_class,
                    deck_card_ids=list(self._initial_deck_counts.elements()),
                    remaining_deck_counts=remaining_deck_counts,
                    constructed_card_stats=constructed_stats,
                    game_facts=facts,
                    is_arena=is_arena,
                    game_type=str(getattr(log_state, "game_type", "") or ""),
                )
                if isinstance(res, dict) and res.get("cards"):
                    return res
            except Exception:
                pass

        # Clean fallback with factual tags even if Arena scorer is unavailable
        fallback_cards = []
        for slot, cid in enumerate(offered):
            meta = self._lookup_card(cid) or {}
            cost = int(meta.get("cost") or 0)
            tags = [{"label": "本回合可用", "tone": "emerald"}] if cost <= avail_mana else []
            fallback_cards.append({
                "slot": slot,
                "card_id": cid,
                "name_zh": str(meta.get("name") or cid),
                "cost": cost,
                "final_score": 50.0,
                "base_winrate": None,
                "curve_delta": 0.0,
                "synergy_delta": 0.0,
                "chosen": False,
                "fact_tags": tags,
            })
        return {"active": True, "choice_id": str(getattr(log_state, "general_choice_id", "") or ""), "cards": fallback_cards}

    def _compute_mulligan_view(self, log_state: Any, is_arena: bool) -> Optional[dict[str, Any]]:
        if not getattr(log_state, "is_my_mulligan_input", False):
            return None
        my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
        mull_cards: list[tuple[int, str, str]] = []
        for eid, ent in log_state.entity_dict.items():
            if str(ent.query_tag("CONTROLLER") or "") != my_pid:
                continue
            if str(ent.query_tag("ZONE") or "") != "HAND":
                continue
            if ent.cardtype in _HIDDEN_CARD_TYPES:
                continue
            cid = str(getattr(ent, "card_id", "") or "")
            if not cid or is_coin_entity(cid, ent, self._lookup_card):
                continue
            pos = int(ent.query_tag("ZONE_POSITION") or 0)
            mull_cards.append((pos, str(eid), cid))
        mull_cards.sort()
        if not mull_cards:
            return None

        offered_cids = [cid for _, _, cid in mull_cards]
        constructed_stats = (
            self._archetype.constructed_card_stats(self._my_hero_class)
            if not is_arena and self._my_hero_class
            else None
        )
        if self._arena_mulligan_fn is not None:
            try:
                res = self._arena_mulligan_fn(
                    opening_card_ids=offered_cids,
                    going_first=True if self._going_first is None else bool(self._going_first),
                    deck_card_ids=list(self._initial_deck_counts.elements()),
                    hero_class=self._my_hero_class,
                    oppo_hero_power_card_id=self._oppo_hero_power_cid,
                    is_arena=is_arena,
                    game_type=str(getattr(log_state, "game_type", "") or ""),
                    constructed_card_stats=constructed_stats,
                )
                if isinstance(res, dict) and res.get("cards"):
                    return res
            except TypeError:
                try:
                    res = self._arena_mulligan_fn(
                        opening_card_ids=offered_cids,
                        going_first=True if self._going_first is None else bool(self._going_first),
                        deck_card_ids=list(self._initial_deck_counts.elements()),
                        hero_class=self._my_hero_class,
                        oppo_hero_power_card_id=self._oppo_hero_power_cid,
                        is_arena=is_arena,
                        game_type=str(getattr(log_state, "game_type", "") or ""),
                    )
                    if isinstance(res, dict) and res.get("cards"):
                        return res
                except Exception:
                    pass
            except Exception:
                pass
        return None

    def snapshot(self, log_state: Any) -> dict[str, Any]:
        """Build a strictly primitive JSON snapshot (< 25 KB) for live HUD rendering."""
        available = bool(getattr(log_state, "available", False))
        is_end = bool(getattr(log_state, "is_end", False)) if available else False
        in_game = available and not is_end and str(getattr(log_state, "my_player_id", "0") or "0") != "0"

        if not in_game:
            return {
                "in_game": False,
                "game_generation": int(getattr(log_state, "game_generation", 0) or 0),
            }

        self._sync_heroes(log_state)
        self._auto_bind_deck(log_state)
        self._opponent.sync_from_state(log_state)

        gt = str(getattr(log_state, "game_type", "") or "").upper()
        ft = str(getattr(log_state, "format_type", "") or "").upper()
        is_arena = gt in ("GT_ARENA", "GT_UNDERGROUND_ARENA")

        player_rows, odds = self._compute_player_deck_view(log_state)
        remaining_deck_counts = odds.pop("_remaining_counts", {})
        lethal_view = evaluate_board_and_lethal(log_state, self._lookup_card)
        odds["my_board_attack"] = lethal_view["my_board_attack"]
        odds["oppo_board_attack"] = lethal_view["oppo_board_attack"]

        oppo_hand_slots = self._opponent.hand_slots_snapshot(log_state)
        oppo_cards = self._opponent.exposed_cards_snapshot()
        oppo_pid_s = str(getattr(log_state, "oppo_player_id", "0") or "0")
        oppo_deck_size = 0
        oppo_hazard_counts: Counter[str] = Counter()
        oppo_shuffled_in_deck: Counter[tuple[str, str, bool]] = Counter()
        for eid_o, ent in log_state.entity_dict.items():
            if str(ent.query_tag("CONTROLLER") or "") != oppo_pid_s:
                continue
            if str(ent.query_tag("ZONE") or "") != "DECK":
                continue
            if str(ent.cardtype or "") in _HIDDEN_CARD_TYPES:
                continue
            oppo_deck_size += 1
            ecid = str(getattr(ent, "card_id", "") or "").strip()
            is_oppo_created = (
                (self._setup_complete and str(eid_o) not in self._opponent._initial_deck_eids and bool(self._opponent._initial_deck_eids))
                or str(ent.query_tag("CREATOR", "0")) not in ("", "0")
                or str(ent.query_tag("CREATOR_DBID", "0")) not in ("", "0")
                or str(ent.query_tag("DISPLAYED_CREATOR", "0")) not in ("", "0")
                or int(ent.query_tag("CASTS_WHEN_DRAWN") or 0) > 0
                or (bool(ecid) and _is_deck_hazard_card(ecid, self._lookup_card(ecid) or {}))
            )
            if is_oppo_created:
                resolved_o = self._resolve_shuffled_deck_token(ent, log_state)
                if resolved_o is not None:
                    oppo_shuffled_in_deck[resolved_o] += 1
                    if resolved_o[2]:
                        oppo_hazard_counts[resolved_o[1]] += 1

        oppo_deck_injected_rows: list[dict[str, Any]] = []
        for (ocid, oname, o_is_haz), ocnt in sorted(
            oppo_shuffled_in_deck.items(),
            key=lambda item: (0 if item[0][2] else 1, int((self._lookup_card(item[0][0]) or {}).get("cost") or 0), item[0][1]),
        ):
            ometa = self._lookup_card(ocid) or {}
            oppo_deck_injected_rows.append({
                "card_id": ocid,
                "name_zh": oname or str(ometa.get("name") or ocid),
                "cost": int(ometa.get("cost") or 0),
                "count": ocnt,
                "rarity": str(ometa.get("rarity") or "COMMON").upper(),
                "card_class": str(ometa.get("cardClass") or "NEUTRAL").upper(),
                "created": False,
                "created_in_deck": True,
                "in_deck": True,
                "is_hazard": o_is_haz,
            })
        if oppo_deck_injected_rows:
            oppo_cards = oppo_deck_injected_rows + oppo_cards

        oppo_haz_total = sum(oppo_hazard_counts.values())
        oppo_haz_items = [
            {"name_zh": k, "count": v}
            for k, v in sorted(oppo_hazard_counts.items(), key=lambda x: (-x[1], x[0]))
        ]
        oppo_hazards_view = {
            "total": oppo_haz_total,
            "draw_1_pct": _hypergeom_at_least_one(oppo_deck_size, oppo_haz_total, 1) if oppo_haz_total > 0 else 0.0,
            "items": oppo_haz_items,
            "summary": " · ".join(f"{it['name_zh']}×{it['count']}" for it in oppo_haz_items[:3]),
        }
        oppo_lethal_threat = evaluate_opponent_lethal_threat(log_state, oppo_hand_slots, self._lookup_card)

        archetype_pred = None
        if not is_arena:
            archetype_pred = self._archetype.predict(
                self._oppo_hero_class,
                self._opponent.original_seen_card_ids(),
                seen_card_counts=self._opponent.original_seen_card_counts(),
                format_type=ft,
            )
            if isinstance(archetype_pred, dict) and archetype_pred.get("name"):
                self._last_oppo_archetype = str(archetype_pred["name"])
            if isinstance(archetype_pred, dict) and archetype_pred.get("predicted_deck") and oppo_deck_injected_rows:
                injected_pred = [
                    {
                        "card_id": r["card_id"],
                        "name_zh": r["name_zh"],
                        "cost": r["cost"],
                        "rarity": r["rarity"],
                        "card_class": r["card_class"],
                        "expected_count": r["count"],
                        "seen_count": r["count"],
                        "remaining_count": r["count"],
                        "created_in_deck": True,
                        "is_hazard": bool(r.get("is_hazard")),
                    }
                    for r in oppo_deck_injected_rows
                ]
                archetype_pred = {
                    **archetype_pred,
                    "predicted_deck": injected_pred + list(archetype_pred["predicted_deck"]),
                }

        # Attach related cards / sideboard status / Titan ability status / Old God skills to card rows
        my_be_skills = self._counters.my_cthun_be_skills
        my_dmf_pieces = self._counters.my_cthun_dmf_pieces
        oppo_be_skills = self._counters.oppo_cthun_be_skills
        oppo_dmf_pieces = self._counters.oppo_cthun_dmf_pieces

        for prow in player_rows:
            rc = resolve_related_cards(
                prow["card_id"],
                self._cards_by_id,
                sideboards=self._sideboards,
                taken_sideboard_canons=self._taken_sideboard_canons,
                used_titan_abilities=self._my_used_titan_abilities,
                triggered_cthun_be_skills=my_be_skills,
                played_cthun_dmf_pieces=my_dmf_pieces,
                static_cache=self._static_related_cache,
            )
            if rc:
                prow["related_cards"] = rc

        for orow in oppo_cards:
            rc = resolve_related_cards(
                orow["card_id"],
                self._cards_by_id,
                used_titan_abilities=self._oppo_used_titan_abilities,
                triggered_cthun_be_skills=oppo_be_skills,
                played_cthun_dmf_pieces=oppo_dmf_pieces,
                static_cache=self._static_related_cache,
            )
            if rc:
                orow["related_cards"] = rc

        if isinstance(archetype_pred, dict) and archetype_pred.get("predicted_deck"):
            enriched_pred_deck: list[dict[str, Any]] = []
            for prow in archetype_pred["predicted_deck"]:
                rc = resolve_related_cards(
                    prow["card_id"],
                    self._cards_by_id,
                    used_titan_abilities=self._oppo_used_titan_abilities,
                    triggered_cthun_be_skills=oppo_be_skills,
                    played_cthun_dmf_pieces=oppo_dmf_pieces,
                    static_cache=self._static_related_cache,
                )
                if rc:
                    enriched_pred_deck.append({**prow, "related_cards": rc})
                else:
                    enriched_pred_deck.append(prow)
            archetype_pred = {**archetype_pred, "predicted_deck": enriched_pred_deck}

        sec_pop = (
            self._archetype.secret_popularity_weights(self._oppo_hero_class, allow_remote_warm=False)
            if not is_arena and self._oppo_hero_class
            else None
        )
        secrets = self._secrets.snapshot(
            popularity_weights=sec_pop,
            archetype_cards=(archetype_pred or {}).get("deck_cards"),
            archetype_confidence=int((archetype_pred or {}).get("confidence_pct") or 0),
        )
        active_deck_cids = list((self._initial_deck_counts or self._inferred_deck_counts).elements())
        counters = self._counters.counters_snapshot(
            log_state,
            my_hero_class=self._my_hero_class,
            deck_card_ids=active_deck_cids,
        )
        graveyard = self._counters.graveyard_snapshot()
        turn_timer = self._counters.turn_timer_snapshot(log_state)

        arena_threats: list[dict[str, Any]] = []
        if is_arena and self._arena_threats_fn is not None and self._oppo_hero_class:
            oppo_next_mana = 1
            try:
                oppo_e = log_state.oppo_entity
                oppo_res = int(oppo_e.query_tag("RESOURCES") or 0)
                oppo_ovl = int(oppo_e.query_tag("OVERLOAD_OWED") or 0)
                has_coin = any(s.get("is_coin") for s in oppo_hand_slots)
                next_base = min(10, oppo_res + (1 if log_state.is_my_turn else 0))
                oppo_next_mana = max(1, min(10, next_base - oppo_ovl + (1 if has_coin else 0)))
            except Exception:
                oppo_next_mana = min(10, max(1, (int(getattr(log_state, "game_num_turns_in_play", 1) or 1) + 2) // 2))
            try:
                my_pid_s = str(getattr(log_state, "my_player_id", "0") or "0")
                my_minions_hp: list[int] = []
                for ent_b in log_state.entity_dict.values():
                    if (
                        str(ent_b.query_tag("CONTROLLER") or "") == my_pid_s
                        and str(ent_b.query_tag("ZONE") or "") == "PLAY"
                        and str(ent_b.cardtype or "") == "MINION"
                        and int(ent_b.query_tag("DORMANT") or 0) == 0
                    ):
                        hp_b = max(1, int(ent_b.query_tag("HEALTH") or 1) - int(ent_b.query_tag("DAMAGE") or 0))
                        my_minions_hp.append(hp_b)
                board_ctx = {
                    "my_minion_count": len(my_minions_hp),
                    "my_low_hp_minions": sum(1 for h in my_minions_hp if h <= 3),
                    "my_max_minion_hp": max(my_minions_hp, default=0),
                    "my_effective_hp": int(lethal_view.get("my_effective_hp") or 30),
                }
                try:
                    arena_threats = self._arena_threats_fn(
                        oppo_class=self._oppo_hero_class,
                        oppo_next_mana=oppo_next_mana,
                        arena_mode="underground" if gt == "GT_UNDERGROUND_ARENA" else "normal",
                        oppo_seen_card_counts=self._opponent.original_seen_card_counts(),
                        board_context=board_ctx,
                    )
                except TypeError:
                    arena_threats = self._arena_threats_fn(
                        oppo_class=self._oppo_hero_class,
                        oppo_next_mana=oppo_next_mana,
                        arena_mode="underground" if gt == "GT_UNDERGROUND_ARENA" else "normal",
                    )
            except Exception:
                arena_threats = []

        discover_view = self._compute_discover_view(
            log_state,
            is_arena,
            remaining_deck_counts=remaining_deck_counts,
            lethal_view=lethal_view,
        )
        mulligan_view = self._compute_mulligan_view(log_state, is_arena)

        arena_snap = self._arena_tracker.snapshot() if is_arena else {}
        turn_raw = int(getattr(log_state, "game_num_turns_in_play", 0) or 0)
        round_num = max(1, (turn_raw + 1) // 2) if turn_raw > 0 else 0

        return {
            "in_game": True,
            "game_generation": int(getattr(log_state, "game_generation", 0) or 0),
            "game_type": gt,
            "format_type": ft,
            "mode_label": _GAME_MODE_LABELS.get(gt, "对局中"),
            "is_arena": is_arena,
            "turn": round_num,
            "is_my_turn": bool(log_state.is_my_turn) if available else False,
            "going_first": self._going_first,
            "player": {
                "hero_class": self._my_hero_class,
                "hero_class_zh": CLASS_ZH_MAP.get(self._my_hero_class, self._my_hero_class or "己方"),
                "deck_name": (
                    self._deck_name
                    or self._inferred_deck_name
                    or (
                        f"竞技场 · {CLASS_ZH_MAP.get(self._my_hero_class, '未知')}"
                        if is_arena
                        else f"{CLASS_ZH_MAP.get(self._my_hero_class, '己方')}套牌"
                    )
                ),
                "deck_code": self._deck_code or self._inferred_deck_code,
                "deck_resolved": bool(self._deck_resolved or self._deck_inferred),
                "deck_inferred": bool(not self._deck_resolved and self._deck_inferred),
                "deck_size": odds["deck_size"],
                "cards": player_rows,
                "sideboards": [
                    {
                        **sb,
                        "name_zh": str((self._lookup_card(sb["card_id"]) or {}).get("name") or sb["card_id"]),
                        "cost": int((self._lookup_card(sb["card_id"]) or {}).get("cost") or 0),
                        "rarity": str((self._lookup_card(sb["card_id"]) or {}).get("rarity") or "COMMON").upper(),
                        "taken": canonical_base_id(str(sb.get("card_id") or "")) in self._taken_sideboard_canons,
                    }
                    for sb in self._sideboards
                ],
                "odds": odds,
            },
            "opponent": {
                "hero_class": self._oppo_hero_class,
                "hero_class_zh": CLASS_ZH_MAP.get(self._oppo_hero_class, self._oppo_hero_class or "对手"),
                "hand_count": len(oppo_hand_slots),
                "deck_size": oppo_deck_size,
                "has_coin": any(bool(s.get("is_coin")) for s in oppo_hand_slots),
                "coin_count": sum(1 for s in oppo_hand_slots if s.get("is_coin")),
                "hand_slots": oppo_hand_slots,
                "cards": oppo_cards,
                "hazards": oppo_hazards_view,
                "lethal_threat": oppo_lethal_threat,
                "secrets": secrets,
                "archetype": archetype_pred,
                "arena_wins": int(arena_snap.get("wins") or 0) if is_arena else None,
                "arena_losses": int(arena_snap.get("losses") or 0) if is_arena else None,
                "arena_threats": arena_threats,
            },
            "counters": counters,
            "graveyard": graveyard,
            "turn_timer": turn_timer,
            "lethal": lethal_view,
            "discover": discover_view,
            "mulligan": mulligan_view,
        }
