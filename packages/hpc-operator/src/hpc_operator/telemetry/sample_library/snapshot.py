# -*- coding: utf-8 -*-
"""Zero-retention pure-JSON board/hand/choice snapshot builder and opponent deck matcher.

CRITICAL MEMORY INVARIANT:
Every function in this module returns ONLY pure Python primitives (`dict`, `list`, `str`,
`int`, `float`, `bool`, `None`) with strict element and string-length caps. It NEVER
retains or passes through `StrategyState`, `LogState`, `GameObservation`, or
`obs.metadata["legacy_strategy_state"]`.
"""

from __future__ import annotations

import json
import threading
from typing import Any, Optional

from hpc_operator.core.adapters.legacy.card_queries import card_name
from hpc_operator.core.adapters.legacy.recommendation import ordered_board

MAX_COLLECTION_ITEMS = 32
MAX_STRING_CHARS = 360
MAX_METADATA_DEPTH = 5

CLASS_LABELS_ZH: dict[str, str] = {
    "DEATHKNIGHT": "死亡骑士",
    "DEMONHUNTER": "恶魔猎手",
    "DRUID": "德鲁伊",
    "HUNTER": "猎人",
    "MAGE": "法师",
    "PALADIN": "圣骑士",
    "PRIEST": "牧师",
    "ROGUE": "潜行者",
    "SHAMAN": "萨满祭司",
    "WARLOCK": "术士",
    "WARRIOR": "战士",
    "NEUTRAL": "中立",
    "UNKNOWN": "未知",
}

_HERO_PREFIX_TO_CLASS: dict[str, str] = {
    "HERO_01": "WARRIOR",
    "HERO_02": "SHAMAN",
    "HERO_03": "ROGUE",
    "HERO_04": "PALADIN",
    "HERO_05": "HUNTER",
    "HERO_06": "DRUID",
    "HERO_07": "WARLOCK",
    "HERO_08": "MAGE",
    "HERO_09": "PRIEST",
    "HERO_10": "DEMONHUNTER",
    "HERO_11": "DEATHKNIGHT",
}

_CATALOG_LOCK = threading.Lock()
_HERO_CARD_CLASS_CACHE: Optional[dict[str, str]] = None
_ARCHETYPE_CATALOG_CACHE: Optional[list[dict[str, Any]]] = None


def _safe_name(card_id: Any, fallback: str = "") -> str:
    if fallback:
        return str(fallback)[:80]
    cid = str(card_id or "").strip()
    if not cid:
        return ""
    try:
        return str(card_name(cid) or cid)[:80]
    except Exception:
        return cid[:80]


def _load_hero_card_classes() -> dict[str, str]:
    global _HERO_CARD_CLASS_CACHE
    with _CATALOG_LOCK:
        if _HERO_CARD_CLASS_CACHE is not None:
            return _HERO_CARD_CLASS_CACHE
        mapping: dict[str, str] = {}
        loaded_ok = False
        try:
            from hpc_operator.paths import resolve_cards_json_path

            cpath = resolve_cards_json_path()
            if cpath.is_file():
                raw = json.loads(cpath.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    for item in raw:
                        if not isinstance(item, dict):
                            continue
                        if str(item.get("type") or "").upper() != "HERO":
                            continue
                        cid = str(item.get("id") or "").strip()
                        cls = str(item.get("cardClass") or "").strip().upper()
                        if cid and cls and cls != "NEUTRAL":
                            mapping[cid] = cls
                    loaded_ok = True
        except Exception:
            loaded_ok = False
        if loaded_ok and mapping:
            _HERO_CARD_CLASS_CACHE = mapping
        return mapping


def resolve_hero_class(card_id: Any, explicit_class: Any = "") -> tuple[str, str]:
    """Resolve `(HERO_CLASS_CODE, 中文职业名)` from hero `card_id` or explicit class code."""
    exp = str(explicit_class or "").strip().upper()
    if exp in CLASS_LABELS_ZH and exp not in ("UNKNOWN", "NEUTRAL", ""):
        return exp, CLASS_LABELS_ZH[exp]
    cid = str(card_id or "").strip()
    if cid:
        for prefix, cls_code in _HERO_PREFIX_TO_CLASS.items():
            if cid.startswith(prefix):
                return cls_code, CLASS_LABELS_ZH[cls_code]
        mapped = _load_hero_card_classes().get(cid, "")
        if mapped in CLASS_LABELS_ZH:
            return mapped, CLASS_LABELS_ZH[mapped]
    return "UNKNOWN", "未知"


def sanitize_json_primitives(
    val: Any,
    *,
    depth: int = 0,
    max_items: int = MAX_COLLECTION_ITEMS,
    max_str: int = MAX_STRING_CHARS,
) -> Any:
    """Recursively strip non-JSON references (including `legacy_strategy_state`) and bound size."""
    if val is None or isinstance(val, (bool, int)):
        return val
    if isinstance(val, float):
        if val != val or val in (float("inf"), float("-inf")):
            return None
        return round(val, 6)
    if isinstance(val, str):
        return val[:max_str]
    if depth >= MAX_METADATA_DEPTH:
        return None
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        count = 0
        for k, v in val.items():
            sk = str(k)[:80]
            if sk == "legacy_strategy_state":
                continue
            if count >= max_items:
                break
            out[sk] = sanitize_json_primitives(
                v, depth=depth + 1, max_items=max_items, max_str=max_str
            )
            count += 1
        return out
    if isinstance(val, (list, tuple, set, frozenset)):
        out_list = []
        for idx, item in enumerate(val):
            if idx >= max_items:
                break
            out_list.append(
                sanitize_json_primitives(
                    item, depth=depth + 1, max_items=max_items, max_str=max_str
                )
            )
        return out_list
    # Never hold references to arbitrary Python objects!
    return None


def _safe_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool):
        return int(val)
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def build_snapshot_from_state(state: Any) -> tuple[dict[str, Any], set[str], set[str]]:
    """Extract a zero-reference JSON board snapshot + `(own_card_ids, opp_card_ids)` from `StrategyState`."""
    if state is None:
        return {}, set(), set()

    own_seen: set[str] = set()
    opp_seen: set[str] = set()

    turn = _safe_int(getattr(state, "game_num_turns_in_play", 0), 0)
    step_raw = str(getattr(state, "game_step", "") or "").upper()
    is_end = bool(getattr(state, "is_end", False))
    is_my_turn = bool(getattr(state, "is_my_turn", True))

    choice_cards_map = getattr(state, "general_choice_cards", None) or {}
    choice_eids_map = getattr(state, "general_choice_entity_ids", None) or {}
    disc_count = getattr(state, "discover_choice_count", None)

    if is_end:
        phase = "GAME_OVER"
    elif step_raw == "BEGIN_MULLIGAN" or (turn == 0 and not disc_count):
        phase = "MULLIGAN"
    elif choice_cards_map or (disc_count and _safe_int(disc_count) > 0):
        phase = "CHOICE"
    else:
        phase = "MAIN_ACTION"

    def _hero_dict(hero: Any) -> tuple[dict[str, Any], str, str]:
        if hero is None:
            return {"card_id": "", "name_zh": "", "hp": 30, "max_hp": 30, "armor": 0, "atk": 0}, "UNKNOWN", "未知"
        cid = str(getattr(hero, "card_id", "") or "").strip()
        cls_code, cls_zh = resolve_hero_class(cid, getattr(hero, "hero_class", ""))
        max_hp = _safe_int(getattr(hero, "max_health", 30), 30)
        raw_dmg = getattr(hero, "damage", None)
        armor = _safe_int(getattr(hero, "armor", 0), 0)
        if raw_dmg is None and getattr(hero, "health", None) is not None:
            hp = max(0, _safe_int(getattr(hero, "health", max_hp), max_hp))
        else:
            hp = max(0, max_hp - _safe_int(raw_dmg, 0))
        atk = _safe_int(getattr(hero, "attack", 0), 0)
        return {
            "card_id": cid[:48],
            "name_zh": _safe_name(cid, str(getattr(hero, "name", "") or "")),
            "hp": hp,
            "max_hp": max_hp,
            "armor": armor,
            "atk": atk,
        }, cls_code, cls_zh

    def _weapon_dict(w: Any, sink: set[str]) -> Optional[dict[str, Any]]:
        if w is None:
            return None
        cid = str(getattr(w, "card_id", "") or "").strip()
        if cid:
            sink.add(cid)
        dur = _safe_int(getattr(w, "durability", getattr(w, "max_health", 0)), 0)
        dmg = _safe_int(getattr(w, "damage", 0), 0)
        rem_dur = max(0, dur - dmg)
        return {
            "card_id": cid[:48],
            "name_zh": _safe_name(cid),
            "atk": _safe_int(getattr(w, "attack", 0), 0),
            "hp": rem_dur,
            "durability": rem_dur,
            "max_hp": dur,
        }

    def _board_list(side: str, sink: set[str]) -> list[dict[str, Any]]:
        out_b: list[dict[str, Any]] = []
        try:
            entries = ordered_board(state, side)
        except Exception:
            attrs = ("my_minions", "my_locations") if side == "friendly" else ("oppo_minions", "oppo_locations")
            entries = []
            for a in attrs:
                entries.extend(getattr(state, a, None) or ())
        for idx, raw_ent in enumerate(entries[:10], start=1):
            ent = getattr(raw_ent, "entity", raw_ent)
            kind = str(getattr(raw_ent, "kind", "") or getattr(ent, "cardtype", "MINION")).upper()
            is_loc = kind == "LOCATION" or str(getattr(ent, "cardtype", "")).upper() == "LOCATION"
            cid = str(getattr(ent, "card_id", "") or "").strip()
            if cid:
                sink.add(cid)
            max_hp = _safe_int(getattr(ent, "max_health", getattr(ent, "health", 0)), 0)
            dmg = _safe_int(getattr(ent, "damage", 0), 0)
            hp = _safe_int(getattr(ent, "durability", max(0, max_hp - dmg)), 0) if is_loc else max(0, max_hp - dmg)
            out_b.append({
                "slot": idx,
                "entity_id": _safe_int(getattr(ent, "entity_id", 0), 0),
                "card_id": cid[:48],
                "name_zh": _safe_name(cid, str(getattr(ent, "name", "") or "")),
                "atk": 0 if is_loc else _safe_int(getattr(ent, "attack", 0), 0),
                "hp": hp,
                "max_hp": max_hp or hp,
                "taunt": bool(getattr(ent, "taunt", False)),
                "divine_shield": bool(getattr(ent, "divine_shield", False)),
                "stealth": bool(getattr(ent, "stealth", False)),
                "frozen": bool(getattr(ent, "frozen", False)),
                "reborn": bool(getattr(ent, "reborn", False)),
                "poisonous": bool(getattr(ent, "poisonous", False)),
                "dormant": _safe_int(getattr(ent, "dormant", 0), 0),
                "can_attack": bool(getattr(ent, "can_attack", not getattr(ent, "exhausted", True))) and not is_loc,
                "is_location": is_loc,
            })
        return out_b

    my_hero_d, my_cls, my_cls_zh = _hero_dict(getattr(state, "my_hero", None))
    opp_hero_d, opp_cls, opp_cls_zh = _hero_dict(getattr(state, "oppo_hero", None))

    raw_total_mana = getattr(state, "my_total_mana", None)
    if raw_total_mana is None:
        raw_total_mana = getattr(state, "my_max_mana", 0)
    total_mana = _safe_int(raw_total_mana, 0)
    avail_mana = _safe_int(getattr(state, "my_last_mana", total_mana), 0)

    hand_list: list[dict[str, Any]] = []
    for idx, c in enumerate((getattr(state, "my_hand_cards", None) or ())[:12], start=1):
        cid = str(getattr(c, "card_id", "") or "").strip()
        if cid and cid not in ("GAME_005", "COIN"):
            own_seen.add(cid)
        cost = _safe_int(getattr(c, "current_cost", getattr(c, "cost", 0)), 0)
        hand_list.append({
            "slot": idx,
            "entity_id": _safe_int(getattr(c, "entity_id", 0), 0),
            "card_id": cid[:48],
            "name_zh": _safe_name(cid, str(getattr(c, "name", "") or "")),
            "cost": cost,
            "card_type": str(getattr(c, "cardtype", "") or "UNKNOWN")[:20],
            "can_use": cost <= avail_mana,
            "is_coin": bool(getattr(c, "is_coin", False) or cid in ("GAME_005", "COIN")),
        })

    my_board = _board_list("friendly", own_seen)
    opp_board = _board_list("enemy", opp_seen)
    my_weapon = _weapon_dict(getattr(state, "my_weapon", None), own_seen)
    opp_weapon = _weapon_dict(getattr(state, "oppo_weapon", None), opp_seen)

    # Harvest graveyard & secrets for high-recall archetype matching without storing full graveyard in every step
    for ent in (getattr(state, "my_graveyard", None) or ())[:80]:
        cid = str(getattr(ent, "card_id", "") or "").strip()
        if cid and cid not in ("GAME_005", "COIN"):
            own_seen.add(cid)
    for ent in (getattr(state, "oppo_graveyard", None) or ())[:80]:
        cid = str(getattr(ent, "card_id", "") or "").strip()
        if cid and cid not in ("GAME_005", "COIN"):
            opp_seen.add(cid)
    for ent in (getattr(state, "my_secrets", None) or ())[:8]:
        cid = str(getattr(ent, "card_id", "") or "").strip()
        if cid:
            own_seen.add(cid)
    for ent in (getattr(state, "oppo_secrets", None) or ())[:8]:
        cid = str(getattr(ent, "card_id", "") or "").strip()
        if cid:
            opp_seen.add(cid)

    # Also harvest HSBox tracker cards if connected
    box_deck = getattr(state, "box_deck_cards", None)
    if isinstance(box_deck, dict):
        for cid in list(box_deck.keys())[:40]:
            s = str(cid or "").strip()
            if s:
                own_seen.add(s)
    box_tracker = getattr(state, "box_tracker_state", None)
    if isinstance(box_tracker, dict):
        oppo_tr = box_tracker.get("oppo")
        if isinstance(oppo_tr, dict):
            for sub_key in ("graveyard", "played", "hand", "secrets"):
                sub = oppo_tr.get(sub_key)
                if isinstance(sub, dict):
                    for cid in list(sub.keys())[:40]:
                        s = str(cid or "").strip()
                        if s:
                            opp_seen.add(s)

    hp_obj = getattr(state, "my_hero_power", None)
    my_hp = None
    if hp_obj is not None:
        hp_cid = str(getattr(hp_obj, "card_id", "") or "").strip()
        hp_cost = _safe_int(getattr(hp_obj, "current_cost", 2), 2)
        my_hp = {
            "card_id": hp_cid[:48],
            "name_zh": _safe_name(hp_cid, "英雄技能"),
            "cost": hp_cost,
            "can_use": not bool(getattr(hp_obj, "exhausted", False)) and hp_cost <= avail_mana,
        }

    choices_out: list[dict[str, Any]] = []
    if isinstance(choice_cards_map, dict) and choice_cards_map:
        for raw_idx, raw_cid in sorted(choice_cards_map.items(), key=lambda kv: _safe_int(kv[0], 0))[:6]:
            idx0 = _safe_int(raw_idx, 0)
            cid = str(raw_cid or "").strip()
            eid = 0
            if isinstance(choice_eids_map, dict):
                eid = _safe_int(choice_eids_map.get(raw_idx, choice_eids_map.get(idx0, 0)), 0)
            choices_out.append({
                "slot": idx0 + 1,
                "entity_id": eid,
                "card_id": cid[:48],
                "name_zh": _safe_name(cid),
            })

    snap = {
        "turn": turn,
        "phase": phase,
        "is_my_turn": is_my_turn,
        "me": {
            "hero_class": my_cls,
            "hero_class_zh": my_cls_zh,
            **my_hero_d,
            "mana": avail_mana,
            "max_mana": total_mana,
            "deck_count": _safe_int(getattr(state, "my_deck_card_num", 0), 0),
            "hand_count": len(hand_list),
            "weapon": my_weapon,
            "hero_power": my_hp,
            "secrets_count": len(getattr(state, "my_secrets", None) or ()),
            "hand": hand_list,
            "board": my_board,
        },
        "opponent": {
            "hero_class": opp_cls,
            "hero_class_zh": opp_cls_zh,
            **opp_hero_d,
            "deck_count": _safe_int(getattr(state, "oppo_deck_card_num", 0), 0),
            "hand_count": _safe_int(getattr(state, "oppo_hand_card_num", 0), 0),
            "weapon": opp_weapon,
            "secrets_count": len(getattr(state, "oppo_secrets", None) or ()),
            "board": opp_board,
        },
        "choices": choices_out,
    }
    return snap, own_seen, opp_seen


def build_snapshot_from_observation(obs: Any) -> tuple[dict[str, Any], set[str], set[str]]:
    """Extract a zero-reference JSON board snapshot + `(own_card_ids, opp_card_ids)` from `GameObservation`."""
    if obs is None:
        return {}, set(), set()
    # If `legacy_strategy_state` is present in `obs.metadata`, extract rich graveyard/secrets from it
    # WITHOUT retaining any reference to it!
    meta = getattr(obs, "metadata", None)
    legacy_state = meta.get("legacy_strategy_state") if isinstance(meta, dict) else None
    if legacy_state is not None:
        return build_snapshot_from_state(legacy_state)

    own_seen: set[str] = set()
    opp_seen: set[str] = set()
    me = getattr(obs, "me", None)
    opp = getattr(obs, "opponent", None)

    my_hero = getattr(me, "hero", None)
    opp_hero = getattr(opp, "hero", None)
    my_cls, my_cls_zh = resolve_hero_class(
        getattr(my_hero, "card_id", ""), getattr(me, "hero_class", "")
    )
    opp_cls, opp_cls_zh = resolve_hero_class(
        getattr(opp_hero, "card_id", ""), getattr(opp, "hero_class", "")
    )

    hand_list = []
    for idx, c in enumerate((getattr(me, "hand", None) or ())[:12], start=1):
        cid = str(getattr(c, "card_id", "") or "").strip()
        if cid and cid not in ("GAME_005", "COIN"):
            own_seen.add(cid)
        hand_list.append({
            "slot": idx,
            "entity_id": _safe_int(getattr(c, "entity_id", 0), 0),
            "card_id": cid[:48],
            "name_zh": _safe_name(cid, str(getattr(c, "name_zh", "") or "")),
            "cost": _safe_int(getattr(c, "cost", 0), 0),
            "card_type": str(getattr(c, "card_type", "UNKNOWN") or "UNKNOWN")[:20],
            "can_use": bool(getattr(c, "can_use", False)),
            "is_coin": bool(getattr(c, "is_coin", False)),
        })

    def _obs_board(items: Any, sink: set[str]) -> list[dict[str, Any]]:
        res = []
        for idx, m in enumerate((items or ())[:10], start=1):
            cid = str(getattr(m, "card_id", "") or "").strip()
            if cid:
                sink.add(cid)
            res.append({
                "slot": idx,
                "entity_id": _safe_int(getattr(m, "entity_id", 0), 0),
                "card_id": cid[:48],
                "name_zh": _safe_name(cid, str(getattr(m, "name_zh", "") or "")),
                "atk": _safe_int(getattr(m, "atk", 0), 0),
                "hp": _safe_int(getattr(m, "health", 0), 0),
                "max_hp": _safe_int(getattr(m, "max_health", 0), 0),
                "taunt": bool(getattr(m, "taunt", False)),
                "divine_shield": bool(getattr(m, "divine_shield", False)),
                "stealth": bool(getattr(m, "stealth", False)),
                "frozen": bool(getattr(m, "frozen", False)),
                "reborn": bool(getattr(m, "reborn", False)),
                "poisonous": bool(getattr(m, "poisonous", False)),
                "dormant": _safe_int(getattr(m, "dormant", 0), 0),
                "can_attack": bool(getattr(m, "can_attack", False)),
                "is_location": bool(getattr(m, "is_location", False)),
            })
        return res

    choices_out = []
    for idx, ch in enumerate((getattr(obs, "choice_options", None) or ())[:6], start=1):
        cid = str(getattr(ch, "card_id", "") or "").strip()
        choices_out.append({
            "slot": idx,
            "entity_id": _safe_int(getattr(ch, "entity_id", 0), 0),
            "card_id": cid[:48],
            "name_zh": _safe_name(cid, str(getattr(ch, "name_zh", "") or "")),
        })

    snap = {
        "turn": _safe_int(getattr(obs, "turn", 0), 0),
        "phase": str(getattr(obs, "phase", "MAIN_ACTION") or "MAIN_ACTION")[:24],
        "is_my_turn": bool(getattr(obs, "is_my_turn", True)),
        "me": {
            "hero_class": my_cls,
            "hero_class_zh": my_cls_zh,
            "card_id": str(getattr(my_hero, "card_id", "") or "")[:48],
            "name_zh": _safe_name(getattr(my_hero, "card_id", ""), str(getattr(my_hero, "name_zh", "") or "")),
            "hp": _safe_int(getattr(my_hero, "health", 30), 30),
            "max_hp": _safe_int(getattr(my_hero, "max_health", 30), 30),
            "armor": _safe_int(getattr(my_hero, "armor", 0), 0),
            "atk": _safe_int(getattr(my_hero, "atk", 0), 0),
            "mana": _safe_int(getattr(me, "mana", 0), 0),
            "max_mana": _safe_int(getattr(me, "max_mana", 0), 0),
            "deck_count": _safe_int(getattr(me, "deck_count", 0), 0),
            "hand_count": len(hand_list),
            "weapon": None,
            "hero_power": None,
            "secrets_count": _safe_int(getattr(me, "secret_count", 0), 0),
            "hand": hand_list,
            "board": _obs_board(getattr(me, "board", None), own_seen),
        },
        "opponent": {
            "hero_class": opp_cls,
            "hero_class_zh": opp_cls_zh,
            "card_id": str(getattr(opp_hero, "card_id", "") or "")[:48],
            "name_zh": _safe_name(getattr(opp_hero, "card_id", ""), str(getattr(opp_hero, "name_zh", "") or "")),
            "hp": _safe_int(getattr(opp_hero, "health", 30), 30),
            "max_hp": _safe_int(getattr(opp_hero, "max_health", 30), 30),
            "armor": _safe_int(getattr(opp_hero, "armor", 0), 0),
            "atk": _safe_int(getattr(opp_hero, "atk", 0), 0),
            "deck_count": _safe_int(getattr(opp, "deck_count", 0), 0),
            "hand_count": _safe_int(getattr(opp, "hand_count", 0), 0),
            "weapon": None,
            "secrets_count": _safe_int(getattr(opp, "secret_count", 0), 0),
            "board": _obs_board(getattr(opp, "board", None), opp_seen),
        },
        "choices": choices_out,
    }
    return snap, own_seen, opp_seen


def _load_archetype_catalog() -> list[dict[str, Any]]:
    global _ARCHETYPE_CATALOG_CACHE
    with _CATALOG_LOCK:
        if _ARCHETYPE_CATALOG_CACHE is not None:
            return _ARCHETYPE_CATALOG_CACHE
        entries: list[dict[str, Any]] = []
        loaded_ok = False
        try:
            from hpc_sim_pilot.deck_utils import decode_deckstring, list_builtin_decks

            for item in list_builtin_decks():
                code = str(item.get("code") or "").strip()
                name = str(item.get("name") or "").strip()
                if not code or not name:
                    continue
                dec = decode_deckstring(code, name=name)
                card_counts: dict[str, int] = {}
                class_cards: set[str] = set()
                for c in dec.get("cards") or ():
                    cid = str(c.get("id") or "").strip()
                    if not cid:
                        continue
                    card_counts[cid] = int(c.get("count") or 1)
                    if str(c.get("card_class") or "").upper() not in ("", "NEUTRAL"):
                        class_cards.add(cid)
                entries.append({
                    "name": name,
                    "code": dec["code"],
                    "hero_class": str(dec.get("hero_class") or "").upper(),
                    "hero_class_zh": str(dec.get("hero_class_zh") or ""),
                    "card_counts": card_counts,
                    "class_cards": class_cards,
                })
            loaded_ok = True
        except Exception:
            entries = []
            loaded_ok = False
        if loaded_ok and entries:
            _ARCHETYPE_CATALOG_CACHE = entries
        return entries


def infer_archetype_from_seen_cards(
    seen_cards: set[str] | dict[str, int] | list[str],
    hero_class: str = "",
) -> dict[str, Any]:
    """Infer closest 30-card archetype deck code from revealed `card_id`s.

    Returns `{"archetype": str, "deck_code": str, "confidence": float, "matched_cards": int, "seen_cards": int}`.
    """
    if isinstance(seen_cards, dict):
        counts = {str(k).strip(): max(1, int(v or 1)) for k, v in seen_cards.items() if str(k).strip()}
    else:
        counts = {str(cid).strip(): 1 for cid in (seen_cards or ()) if str(cid).strip()}
    counts.pop("GAME_005", None)
    counts.pop("COIN", None)

    if not counts:
        return {"archetype": "", "deck_code": "", "confidence": 0.0, "matched_cards": 0, "seen_cards": 0}

    catalog = _load_archetype_catalog()
    if not catalog:
        return {
            "archetype": "",
            "deck_code": "",
            "confidence": 0.0,
            "matched_cards": 0,
            "seen_cards": len(counts),
        }

    norm_cls = str(hero_class or "").strip().upper()
    candidates = [
        e for e in catalog if not norm_cls or norm_cls == "UNKNOWN" or e["hero_class"] == norm_cls
    ]
    if not candidates:
        candidates = catalog

    best_entry: Optional[dict[str, Any]] = None
    best_score = 0.0
    best_matched = 0
    total_seen = len(counts)

    for entry in candidates:
        ref_counts: dict[str, int] = entry["card_counts"]
        cls_set: set[str] = entry["class_cards"]
        score = 0.0
        matched = 0
        for cid, seen_qty in counts.items():
            ref_qty = ref_counts.get(cid, 0)
            if ref_qty > 0:
                matched += 1
                weight = 2.2 if cid in cls_set else 1.0
                score += min(seen_qty, ref_qty) * weight
        if score > best_score or (score == best_score and matched > best_matched):
            best_score = score
            best_matched = matched
            best_entry = entry

    if best_entry is None or best_matched <= 0:
        # Fallback: if hero class is known and 0 cards overlapped (e.g. Wild or instant concede),
        # do not fabricate a high confidence match; return empty archetype.
        return {
            "archetype": "",
            "deck_code": "",
            "confidence": 0.0,
            "matched_cards": 0,
            "seen_cards": total_seen,
        }

    # Confidence combines card hit ratio with evidence volume saturation (6+ unique cards -> up to 1.0)
    hit_ratio = best_matched / max(1, total_seen)
    evidence_factor = min(1.0, best_matched / 5.0)
    confidence = round(min(0.99, hit_ratio * (0.45 + 0.55 * evidence_factor)), 3)
    return {
        "archetype": best_entry["name"],
        "deck_code": best_entry["code"],
        "hero_class": best_entry["hero_class"],
        "hero_class_zh": best_entry["hero_class_zh"],
        "confidence": confidence,
        "matched_cards": best_matched,
        "seen_cards": total_seen,
    }


def lookup_builtin_deck_fallback(
    *,
    strategy_key: str = "",
    deck_name: str = "",
    hero_class: str = "",
    allow_class_fallback: bool = False,
) -> tuple[str, str]:
    """Lookup `(deck_name, deck_code)` from standard catalog by strategy key, deck name, or optional class fallback."""
    catalog = _load_archetype_catalog()
    if not catalog:
        return "", ""
    candidates_names: list[str] = []
    if strategy_key.startswith("hearthpilot:"):
        candidates_names.append(strategy_key.split(":", 1)[1].strip())
    clean_name = str(deck_name or "").replace("推断 ·", "").strip()
    if clean_name:
        candidates_names.append(clean_name)
    for target in candidates_names:
        for entry in catalog:
            if entry["name"] == target:
                return str(entry["name"]), str(entry["code"])
    if allow_class_fallback:
        norm_cls = str(hero_class or "").strip().upper()
        if norm_cls and norm_cls != "UNKNOWN":
            for entry in catalog:
                if entry["hero_class"] == norm_cls:
                    return str(entry["name"]), str(entry["code"])
    return "", ""
