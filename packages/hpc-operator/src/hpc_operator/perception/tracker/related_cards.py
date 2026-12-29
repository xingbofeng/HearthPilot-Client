# -*- coding: utf-8 -*-
"""Related cards, Sideboard status, Titan ability status, and Old God sub-card resolver.

Provides compact side-by-side hover preview metadata (`related_cards`) for:
- E.T.C., Band Manager (`ETC_080`) & Zilliax Deluxe 3000 (`TOY_330`) sideboards (with `已取出` tracking)
- Titans (`TITAN` mechanic) 3 spell abilities (with live `已用` / `可用` status)
- 2026 Black Empire C'Thun (`BE_013`) 4 skills (`已触发` / `待触发`)
- Darkmoon C'Thun, the Shattered (`DMF_254`) 4 pieces (`已打出` / `待拼合`)
- Deterministic sub-tokens (`MINIATURIZE` 微缩, `TWINSPELL` 双生法术, `COLOSSAL` 巨型, & `<id>t` tokens)
"""

from __future__ import annotations

from typing import Any, Optional


CTHUN_BE_SKILLS: tuple[str, ...] = ("BE_013t1", "BE_013t2", "BE_013t3", "BE_013t4")
CTHUN_BE_SKILL_ALIASES: dict[str, str] = {
    "BE_013t1": "BE_013t1",
    "BE_013t2": "BE_013t2",
    "BE_013t3": "BE_013t3",
    "BE_013t4": "BE_013t4",
    "BE_013t6": "BE_013t3",
}
CTHUN_BE_SHORT_LABELS: dict[str, str] = {
    "BE_013t1": "愤怒",
    "BE_013t2": "领域",
    "BE_013t3": "凝视",
    "BE_013t4": "仆从",
}

CTHUN_DMF_PIECES: tuple[str, ...] = ("DMF_254t3", "DMF_254t4", "DMF_254t5", "DMF_254t7")


def canonical_base_id(card_id: str) -> str:
    cid = str(card_id or "").strip()
    if cid.startswith("CORE_"):
        return cid[5:]
    if cid.startswith("VAN_"):
        return cid[4:]
    if cid.startswith("LEGACY_"):
        return cid[7:]
    return cid


def titan_ability_ids(card_id: str, cards_by_id: dict[str, dict[str, Any]]) -> list[str]:
    """Return the 3 spell ability CardIDs of a Titan (`TITAN` mechanic)."""
    base = canonical_base_id(card_id)
    meta = cards_by_id.get(card_id) or cards_by_id.get(base) or {}
    mechs = {str(m).upper() for m in (meta.get("mechanics") or ()) if m}
    if "TITAN" not in mechs:
        return []
    out: list[str] = []
    for suffix in ("t", "t1", "t2", "t3", "t4"):
        cand = f"{base}{suffix}"
        cmeta = cards_by_id.get(cand)
        if isinstance(cmeta, dict) and str(cmeta.get("type") or "").upper() == "SPELL":
            out.append(cand)
    return out[:3]


def is_titan_ability_id(card_id: str, cards_by_id: dict[str, dict[str, Any]]) -> bool:
    """Return True if `card_id` is a sub-ability spell of a collectible Titan."""
    cid = str(card_id or "").strip()
    if not cid or "t" not in cid:
        return False
    cmeta = cards_by_id.get(cid)
    if not isinstance(cmeta, dict) or str(cmeta.get("type") or "").upper() != "SPELL":
        return False
    stem = cid.rsplit("t", 1)[0]
    parent = cards_by_id.get(stem)
    if not isinstance(parent, dict):
        return False
    pmechs = {str(m).upper() for m in (parent.get("mechanics") or ()) if m}
    return "TITAN" in pmechs


def resolve_related_cards(
    card_id: str,
    cards_by_id: dict[str, dict[str, Any]],
    *,
    sideboards: Optional[list[dict[str, Any]]] = None,
    taken_sideboard_canons: Optional[set[str]] = None,
    used_titan_abilities: Optional[set[str]] = None,
    triggered_cthun_be_skills: Optional[set[str]] = None,
    played_cthun_dmf_pieces: Optional[set[str]] = None,
    static_cache: Optional[dict[str, list[tuple[str, str]]]] = None,
) -> list[dict[str, Any]]:
    """Build up to 4 related/sub-card preview entries for `card_id`."""
    cid = str(card_id or "").strip()
    if not cid:
        return []
    base = canonical_base_id(cid)
    meta = cards_by_id.get(cid) or cards_by_id.get(base) or {}

    def _entry(sub_id: str, status: str, status_label: str) -> dict[str, Any]:
        smeta = cards_by_id.get(sub_id) or {}
        return {
            "card_id": sub_id,
            "name_zh": str(smeta.get("name") or sub_id),
            "cost": int(smeta.get("cost") or 0),
            "status": status,
            "status_label": status_label,
        }

    # 1. Sideboard owners (E.T.C. `ETC_080`, Zilliax `TOY_330`, etc.)
    if sideboards:
        owner_sbs = [
            sb for sb in sideboards
            if canonical_base_id(str(sb.get("owner_card_id") or "")) == base and sb.get("card_id")
        ]
        if owner_sbs:
            taken_set = taken_sideboard_canons or set()
            is_zilliax = base == "TOY_330"
            out_sb: list[dict[str, Any]] = []
            for sb in owner_sbs[:4]:
                scid = str(sb["card_id"])
                is_taken = not is_zilliax and canonical_base_id(scid) in taken_set
                out_sb.append(
                    _entry(
                        scid,
                        "taken" if is_taken else ("info" if is_zilliax else "ready"),
                        "已取出" if is_taken else ("组装模块" if is_zilliax else "牛牛副牌"),
                    )
                )
            return out_sb

    # 2. Titans (`TITAN` 3 abilities with live used/ready status)
    t_abilities = titan_ability_ids(cid, cards_by_id)
    if t_abilities:
        used_t = used_titan_abilities or set()
        return [
            _entry(aid, "used" if aid in used_t else "ready", "已用" if aid in used_t else "可用")
            for aid in t_abilities
        ]

    # 3. 2026 Black Empire C'Thun (`BE_013`) 4 skills
    if base == "BE_013":
        trig = triggered_cthun_be_skills or set()
        return [
            _entry(sid, "used" if sid in trig else "ready", "已触发" if sid in trig else "待触发")
            for sid in CTHUN_BE_SKILLS
            if sid in cards_by_id
        ]

    # 4. Darkmoon C'Thun, the Shattered (`DMF_254`) 4 pieces
    if base == "DMF_254":
        played_p = played_cthun_dmf_pieces or set()
        return [
            _entry(pid, "used" if pid in played_p else "ready", "已打出" if pid in played_p else "待拼合")
            for pid in CTHUN_DMF_PIECES
            if pid in cards_by_id
        ]

    # 5. Static deterministic tokens (Miniaturize, Gigantify, Twinspell, Colossal, Fabled/Quest `<id>t`)
    if static_cache is not None and base in static_cache:
        cached = static_cache[base]
        return [_entry(sub_id, "info", lbl) for sub_id, lbl in cached]

    mechs = {str(m).upper() for m in (meta.get("mechanics") or ()) if m}
    if "MINIATURIZE" in mechs:
        label = "微缩衍生"
    elif "GIGANTIFY" in mechs:
        label = "扩大衍生"
    elif "TWINSPELL" in mechs:
        label = "双生衍生"
    elif "COLOSSAL" in mechs:
        label = "巨型附属"
    else:
        label = "关联衍生"

    static_pairs: list[tuple[str, str]] = []
    seen_names_costs: set[tuple[str, int, str]] = set()
    for suffix in ("t", "t1", "t2", "t3"):
        cand = f"{base}{suffix}"
        cmeta = cards_by_id.get(cand)
        if not isinstance(cmeta, dict):
            continue
        ctype = str(cmeta.get("type") or "").upper()
        if ctype not in ("MINION", "SPELL", "WEAPON", "LOCATION", "HERO"):
            continue
        cname = str(cmeta.get("name") or "")
        ccost = int(cmeta.get("cost") or 0)
        dedup_sig = (cname, ccost, ctype)
        if dedup_sig in seen_names_costs:
            continue
        seen_names_costs.add(dedup_sig)
        static_pairs.append((cand, label))
        if len(static_pairs) >= 3:
            break

    if static_cache is not None:
        static_cache[base] = static_pairs
    return [_entry(sub_id, "info", lbl) for sub_id, lbl in static_pairs]
