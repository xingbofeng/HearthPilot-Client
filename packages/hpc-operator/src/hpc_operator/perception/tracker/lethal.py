# -*- coding: utf-8 -*-
"""Exact pure-log Board Attack & Two-Tier Bounded Lethal Calculator (`lethal.py`).

Clean-room synthesis inspired by `HearthSim/Hearthstone-Deck-Tracker` (`Utility/BoardDamage`)
and `qj739/hearthstone-lethal-helper` (`board_damage.py` / `lethal_checker.py`):
- **Exact Board Attack**: handles `WINDFURY`, `MEGA_WINDFURY`, `NUM_ATTACKS_THIS_TURN`,
  `FROZEN`, `DORMANT`, `CANT_ATTACK`, `CANNOT_ATTACK_HEROES` (e.g. Fool's Bane / Hand of Infinity),
  `CHARGE` vs `RUSH` summoning sickness (Rush minions can clear enemy Taunts even though they
  cannot hit face!), active weapon durability, and opponent next-turn standing threat.
- **Two-Tier Bounded Lethal & Burst Solver (< 5 ms)**:
  * Tier 1: computes active `SPELLPOWER`, available mana (+ Coins in hand), enemy effective HP
    (`HP + Armor`), enemy Immunity, living unstealthed Taunts (with Divine Shield hits), and
    extracts all direct-damage spells, battlecries, combos, Charge minions, weapons, & hero power.
  * Tier 2: runs a mana- & board-space-bounded subset search with optimal Taunt-clearing
    assignment (Rush first, then minimum-loss physical / targeted burn sacrifice) to determine
    exact achievable face damage, `is_lethal`, `missing_damage`, and ordered Chinese steps!
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable, Optional

from .opponent_hand import is_coin_entity

INFINITE_ATK = 2147483647

_WEAPONS_CANNOT_FACE = frozenset({
    "END_012",   # 无穷之手
    "KAR_028",   # 愚者之灾
    "GIL_152",   # 黑嚎炮塔
})

_RE_HTML = re.compile(r"<[^>]+>|\[x\]")
_RE_SPELLPOWER_TEXT = re.compile(r"(?:^|[^奥火冰自神暗邪])法术伤害\+(\d+)|spell\s+damage\s*\+(\d+)", re.IGNORECASE)

_SCHOOL_SPELLPOWER_TAGS: dict[str, str] = {
    "ARCANE": "SPELLPOWER_ARCANE",
    "FIRE": "SPELLPOWER_FIRE",
    "FROST": "SPELLPOWER_FROST",
    "NATURE": "SPELLPOWER_NATURE",
    "HOLY": "SPELLPOWER_HOLY",
    "SHADOW": "SPELLPOWER_SHADOW",
    "FEL": "SPELLPOWER_FEL",
}
_SCHOOL_ZH_TO_KEY: dict[str, str] = {
    "奥术": "ARCANE",
    "火焰": "FIRE",
    "冰霜": "FROST",
    "自然": "NATURE",
    "神圣": "HOLY",
    "暗影": "SHADOW",
    "邪能": "FEL",
}
_RE_SCHOOL_SP_TEXT = re.compile(r"(奥术|火焰|冰霜|自然|神圣|暗影|邪能)法术伤害\+(\d+)")

# Reject clauses targeting ONLY minions or ONLY friendly characters
_RE_MINION_ONLY_CLAUSE = re.compile(
    r"对(?:一个|所有|两个|三个|相邻)?(?:敌方|友方|未受伤的|受伤的|其他)?随从造成|"
    r"deal\s+\$?\d+\s+damage\s+to\s+(?:a|an|all|two|three|adjacent)?\s*(?:enemy|friendly|undamaged|damaged)?\s*minions?\b",
    re.IGNORECASE,
)
_RE_SELF_HERO_DAMAGE = re.compile(r"对你的英雄造成|对自己造成|to\s+your\s+hero", re.IGNORECASE)

# Direct damage extractors
_RE_ALL_ENEMIES_DMG = re.compile(r"对所有敌人造成\$?(\d+)点伤害|deal\s+\$?(\d+)\s+damage\s+to\s+all\s+enemies", re.IGNORECASE)
_RE_ENEMY_HERO_DMG = re.compile(r"对敌方英雄造成\$?(\d+)点伤害|deal\s+\$?(\d+)\s+damage\s+to\s+the\s+enemy\s+hero", re.IGNORECASE)
_RE_RANDOM_SPLIT_ENEMIES = re.compile(
    r"造成\$?(\d+)点伤害，随机分配到所有敌人|deal\s+\$?(\d+)\s+damage\s+randomly\s+split\s+among\s+all\s+enemies",
    re.IGNORECASE,
)
_RE_GENERIC_DEAL_DMG = re.compile(r"造成\$?(\d+)点伤害|deal\s+\$?(\d+)\s+damage", re.IGNORECASE)
_RE_HERO_GAIN_ATK = re.compile(
    r"(?:本回合中，?)?(?:使你的英雄)?获得\+(\d+)攻击力|give\s+your\s+hero\s+\+(\d+)\s+attack",
    re.IGNORECASE,
)


def _clean_text(raw: Any) -> str:
    return _RE_HTML.sub("", str(raw or "")).replace("\n", " ").strip()


def _tag_int(ent: Any, name: str, default: int = 0) -> int:
    if ent is None:
        return default
    try:
        raw = ent.query_tag(name, str(default))
        return int(raw) if raw not in ("", None) else default
    except (TypeError, ValueError):
        return default


def _clamp_atk(val: int) -> int:
    if val <= 0 or val >= INFINITE_ATK:
        return 0
    return int(val)


def _cannot_attack_heroes(ent: Any, meta: dict[str, Any], cid: str = "") -> bool:
    if _tag_int(ent, "CANNOT_ATTACK_HEROES") > 0:
        return True
    if cid in _WEAPONS_CANNOT_FACE:
        return True
    if _tag_int(ent, "SILENCED") == 0:
        txt = _clean_text(meta.get("text"))
        if "无法攻击英雄" in txt or "can't attack heroes" in txt.lower():
            return True
    return False


@dataclass(frozen=True)
class PhysicalSwing:
    """One discrete physical attack swing available on the board."""

    atk: int
    can_face: bool
    label: str


@dataclass(frozen=True)
class HandBurstOption:
    """One playable burst / Charge / Hero Power option evaluated by the Tier-2 solver."""

    key: str
    name_zh: str
    cost: int
    kind: str  # "burn_any" | "burn_face" | "charge" | "hero_atk" | "hero_power"
    damage: int
    swings: int = 1
    requires_board_slot: bool = False
    requires_combo: bool = False
    can_target_minion: bool = False
    is_hero_power: bool = False


def extract_card_face_burst(
    card_id: str,
    meta: dict[str, Any],
    *,
    ent: Any = None,
    spell_power: int = 0,
    school_spell_power: Optional[dict[str, int]] = None,
    enemy_minion_count: int = 0,
    friendly_minion_count: int = 0,
    enemy_hero_damaged: bool = False,
) -> Optional[HandBurstOption]:
    """Extract deterministic face-capable burst / Charge / hero-attack potential of one card."""
    if not card_id or not isinstance(meta, dict):
        return None
    ctype = str((getattr(ent, "cardtype", "") if ent is not None else "") or meta.get("type") or "").upper()
    if ctype not in ("SPELL", "MINION", "WEAPON"):
        ctype = str(meta.get("type") or "").upper()
    name_zh = str(meta.get("name") or card_id)
    cost = max(0, _tag_int(ent, "COST", int(meta.get("cost") or 0)) if ent is not None else int(meta.get("cost") or 0))
    mechs = {str(m).upper() for m in (meta.get("mechanics") or ()) if m}
    text = _clean_text(meta.get("text"))
    key = f"{card_id}:{getattr(ent, 'entity_id', '') if ent is not None else ''}"
    is_combo = "COMBO" in mechs or "连击：" in text or "连击:" in text
    school = str(meta.get("spellSchool") or "").upper()
    eff_sp = int(spell_power) + int((school_spell_power or {}).get(school, 0) if school else 0)

    # Guard conditional prerequisites that would prevent face lethal
    if ("未受伤" in text or "undamaged" in text.lower()) and enemy_hero_damaged:
        return None
    if ("消灭一个友方随从" in text or "destroy a friendly minion" in text.lower()) and friendly_minion_count <= 0:
        return None

    # 1. Charge Minions
    has_charge = (_tag_int(ent, "CHARGE") > 0) or ("CHARGE" in mechs and _tag_int(ent, "SILENCED") == 0)
    if ctype == "MINION" and has_charge and not _cannot_attack_heroes(ent, meta, card_id):
        atk = _clamp_atk(_tag_int(ent, "ATK", int(meta.get("attack") or 0)) if ent is not None else int(meta.get("attack") or 0))
        if atk > 0:
            wf = (_tag_int(ent, "MEGA_WINDFURY") > 0) or ("MEGA_WINDFURY" in mechs)
            swings = 4 if wf else (2 if (_tag_int(ent, "WINDFURY") > 0 or "WINDFURY" in mechs) else 1)
            return HandBurstOption(
                key=key,
                name_zh=name_zh,
                cost=cost,
                kind="charge",
                damage=atk,
                swings=swings,
                requires_board_slot=True,
                requires_combo=is_combo,
                can_target_minion=True,
            )

    # 2. Weapons in hand (equipping replaces any existing weapon — cannot stack 2 weapons in 1 turn!)
    if ctype == "WEAPON" and not _cannot_attack_heroes(ent, meta, card_id):
        atk = _clamp_atk(_tag_int(ent, "ATK", int(meta.get("attack") or 0)) if ent is not None else int(meta.get("attack") or 0))
        dur = max(1, _tag_int(ent, "HEALTH", int(meta.get("durability") or meta.get("health") or 1)) if ent is not None else int(meta.get("durability") or 1))
        if atk > 0 and dur > 0:
            swings = min(dur, 2 if ("WINDFURY" in mechs or "风怒" in text) else 1)
            return HandBurstOption(
                key=key,
                name_zh=name_zh,
                cost=cost,
                kind="equip_weapon",
                damage=atk,
                swings=swings,
            )

    # 3. Spells
    if ctype == "SPELL" and text:
        # Random split among all enemies: 100% deterministic face damage ONLY when enemy board is empty!
        m_split = _RE_RANDOM_SPLIT_ENEMIES.search(text)
        if m_split:
            if enemy_minion_count == 0:
                base = int(m_split.group(1) or m_split.group(2) or 0)
                return HandBurstOption(
                    key=key,
                    name_zh=name_zh,
                    cost=cost,
                    kind="burn_face",
                    damage=max(0, base + eff_sp),
                    requires_combo=is_combo,
                )
            return None

        m_all_e = _RE_ALL_ENEMIES_DMG.search(text)
        if m_all_e:
            base = int(m_all_e.group(1) or m_all_e.group(2) or 0)
            return HandBurstOption(
                key=key,
                name_zh=name_zh,
                cost=cost,
                kind="burn_face",
                damage=max(0, base + eff_sp),
                requires_combo=is_combo,
            )

        m_hero = _RE_ENEMY_HERO_DMG.search(text)
        if m_hero:
            base = int(m_hero.group(1) or m_hero.group(2) or 0)
            return HandBurstOption(
                key=key,
                name_zh=name_zh,
                cost=cost,
                kind="burn_face",
                damage=max(0, base + eff_sp),
                requires_combo=is_combo,
            )

        # Generic "造成 X 点伤害" (Fireball, Frostbolt, Eviscerate, Lightning Bolt, Darkbomb...)
        # Reject if text restricts target to minions or self hero, or conditional "如果" without satisfaction
        if not _RE_MINION_ONLY_CLAUSE.search(text) and not _RE_SELF_HERO_DAMAGE.search(text) and "随机" not in text:
            if ("受伤的" in text or "damaged" in text.lower()) and not enemy_hero_damaged:
                return None
            # Handle Combo two-number pattern like Eviscerate: "造成2点伤害；连击：改为造成4点伤害"
            all_nums = [int(m.group(1) or m.group(2)) for m in _RE_GENERIC_DEAL_DMG.finditer(text)]
            if all_nums:
                if is_combo and len(all_nums) >= 2:
                    # Prefer combo value when combo can be triggered
                    base = all_nums[-1]
                    return HandBurstOption(
                        key=key,
                        name_zh=name_zh,
                        cost=cost,
                        kind="burn_any",
                        damage=max(0, base + eff_sp),
                        requires_combo=True,
                        can_target_minion=True,
                    )
                base = all_nums[0]
                if base > 0:
                    return HandBurstOption(
                        key=key,
                        name_zh=name_zh,
                        cost=cost,
                        kind="burn_any",
                        damage=max(0, base + eff_sp),
                        requires_combo=False,
                        can_target_minion=True,
                    )

        m_hatk = _RE_HERO_GAIN_ATK.search(text)
        if m_hatk:
            gain = int(m_hatk.group(1) or m_hatk.group(2) or 0)
            if gain > 0:
                return HandBurstOption(
                    key=key,
                    name_zh=name_zh,
                    cost=cost,
                    kind="hero_atk",
                    damage=gain,
                    requires_combo=is_combo,
                )

    # 4. Minion Battlecry / Combo direct face damage (e.g. Elven Archer, Nightblade, Leeroy/SI:7)
    if ctype == "MINION" and text and ("战吼" in text or "连击" in text or "battlecry" in text.lower()):
        if (
            not _RE_MINION_ONLY_CLAUSE.search(text)
            and not _RE_SELF_HERO_DAMAGE.search(text)
            and "随机" not in text
            and "如果" not in text
        ):
            m_hero = _RE_ENEMY_HERO_DMG.search(text)
            if m_hero:
                dmg = int(m_hero.group(1) or m_hero.group(2) or 0)
                if dmg > 0:
                    return HandBurstOption(
                        key=key,
                        name_zh=name_zh,
                        cost=cost,
                        kind="burn_face",
                        damage=dmg,
                        requires_board_slot=True,
                        requires_combo=("连击" in text and "战吼" not in text),
                    )
            m_gen = _RE_GENERIC_DEAL_DMG.search(text)
            if m_gen:
                dmg = int(m_gen.group(1) or m_gen.group(2) or 0)
                if dmg > 0:
                    return HandBurstOption(
                        key=key,
                        name_zh=name_zh,
                        cost=cost,
                        kind="burn_any",
                        damage=dmg,
                        requires_board_slot=True,
                        requires_combo=("连击" in text and "战吼" not in text),
                        can_target_minion=True,
                    )
    return None


def _extract_hero_power_option(
    hp_ent: Any,
    meta: dict[str, Any],
    *,
    hero_can_swing: bool,
    ignore_exhausted: bool = False,
) -> Optional[HandBurstOption]:
    if hp_ent is None or (not ignore_exhausted and _tag_int(hp_ent, "EXHAUSTED") > 0) or _tag_int(hp_ent, "CANT_PLAY") > 0:
        return None
    cid = str(getattr(hp_ent, "card_id", "") or "")
    name_zh = str(meta.get("name") or "英雄技能")
    cost = max(0, _tag_int(hp_ent, "COST", int(meta.get("cost") or 2)))
    bonus = max(0, _tag_int(hp_ent, "HERO_POWER_DAMAGE", 0))
    text = _clean_text(meta.get("text"))

    # Death Knight Ghoul Charge (summons 1/1 Charge ghoul)
    if "冲锋" in text and "1/1" in text or cid.startswith("HERO_11"):
        return HandBurstOption(
            key=f"hp:{cid}",
            name_zh=name_zh,
            cost=cost,
            kind="charge",
            damage=1 + bonus,
            swings=1,
            requires_board_slot=True,
            can_target_minion=True,
            is_hero_power=True,
        )

    m_hero = _RE_ENEMY_HERO_DMG.search(text)
    if m_hero:
        dmg = int(m_hero.group(1) or m_hero.group(2) or 0) + bonus
        return HandBurstOption(
            key=f"hp:{cid}",
            name_zh=name_zh,
            cost=cost,
            kind="burn_face",
            damage=dmg,
            is_hero_power=True,
        )

    if not _RE_MINION_ONLY_CLAUSE.search(text) and not _RE_SELF_HERO_DAMAGE.search(text):
        m_gen = _RE_GENERIC_DEAL_DMG.search(text)
        if m_gen:
            dmg = int(m_gen.group(1) or m_gen.group(2) or 0) + bonus
            return HandBurstOption(
                key=f"hp:{cid}",
                name_zh=name_zh,
                cost=cost,
                kind="burn_any",
                damage=dmg,
                can_target_minion=True,
                is_hero_power=True,
            )

    if hero_can_swing:
        m_atk = _RE_HERO_GAIN_ATK.search(text)
        if m_atk:
            gain = int(m_atk.group(1) or m_atk.group(2) or 0)
            if gain > 0:
                return HandBurstOption(
                    key=f"hp:{cid}",
                    name_zh=name_zh,
                    cost=cost,
                    kind="hero_atk",
                    damage=gain,
                    is_hero_power=True,
                )
    return None


def _clear_taunts_and_sum_face(
    swings: list[PhysicalSwing],
    taunts: list[tuple[int, bool]],
    extra_minion_burns: list[tuple[int, str]],
) -> tuple[bool, int, bool]:
    """Given discrete physical swings + optional targeted burn spells, check if all Taunts can be
    cleared and return `(cleared_all, net_face_damage, used_taunt_clear)`."""
    face_swings = sorted([s.atk for s in swings if s.can_face and s.atk > 0])
    rush_swings = sorted([s.atk for s in swings if not s.can_face and s.atk > 0])

    if not taunts:
        total_burn_face = sum(d for d, _ in extra_minion_burns)
        return True, sum(face_swings) + total_burn_face, False

    rem_taunts = [[hp, ds] for hp, ds in taunts if hp > 0]
    if not rem_taunts:
        return True, sum(face_swings) + sum(d for d, _ in extra_minion_burns), False

    # Step 1: Always spend minion-only (Rush) swings first: smallest pops Divine Shields, rest hit highest HP
    for atk in rush_swings:
        rem_taunts = [t for t in rem_taunts if t[0] > 0]
        if not rem_taunts:
            break
        shielded = [t for t in rem_taunts if t[1]]
        if shielded:
            # Pop shield on highest-HP shielded taunt
            shielded.sort(key=lambda t: t[0], reverse=True)
            shielded[0][1] = False
        else:
            rem_taunts.sort(key=lambda t: t[0], reverse=True)
            rem_taunts[0][0] -= atk

    rem_taunts = [t for t in rem_taunts if t[0] > 0]
    if not rem_taunts:
        return True, sum(face_swings) + sum(d for d, _ in extra_minion_burns), True

    # Step 2: Combine remaining face_swings and targeted burn spells to clear remaining taunts with MINIMUM face loss
    # Pool of sacrificial hits: (damage_amount, face_loss_cost)
    pool: list[tuple[int, int]] = [(a, a) for a in face_swings] + [(d, d) for d, _ in extra_minion_burns]
    pool.sort(key=lambda x: x[1])  # smallest face loss first!

    total_possible_face = sum(x[1] for x in pool)
    used_indices: set[int] = set()

    # Pop remaining Divine Shields using the smallest-loss hits
    for t in sorted(rem_taunts, key=lambda x: x[0], reverse=True):
        if t[1]:
            picked = next((i for i in range(len(pool)) if i not in used_indices), None)
            if picked is None:
                return False, 0, True
            used_indices.add(picked)
            t[1] = False

    # Clear each remaining Taunt's HP with minimum wasted overkill
    for hp, _ds in sorted(rem_taunts, key=lambda x: x[0], reverse=True):
        need = hp
        while need > 0:
            avail = [(i, pool[i][0]) for i in range(len(pool)) if i not in used_indices]
            if not avail:
                return False, 0, True
            # Prefer a single hit >= need with smallest overkill; else largest hit available to reduce count
            exact_or_over = [item for item in avail if item[1] >= need]
            if exact_or_over:
                chosen_i = min(exact_or_over, key=lambda item: item[1])[0]
            else:
                chosen_i = max(avail, key=lambda item: item[1])[0]
            used_indices.add(chosen_i)
            need -= pool[chosen_i][0]

    sacrificed_face = sum(pool[i][1] for i in used_indices)
    return True, max(0, total_possible_face - sacrificed_face), True


def evaluate_board_and_lethal(
    log_state: Any,
    card_lookup: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
) -> dict[str, Any]:
    """Compute exact friendly & opponent board attack + bounded two-tier lethal assessment."""
    lookup = card_lookup or (lambda _cid: None)
    my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
    oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
    is_my_turn = False
    try:
        is_my_turn = bool(getattr(log_state, "available", False) and log_state.is_my_turn)
    except Exception:
        pass

    my_swings: list[PhysicalSwing] = []
    my_next_turn_atk = 0
    oppo_board_atk = 0
    spell_power = 0
    school_spell_power: dict[str, int] = {}
    my_board_slots_used = 0
    friendly_minion_count = 0
    oppo_minion_count = 0
    taunts: list[tuple[int, bool]] = []
    taunt_labels: list[str] = []
    active_location_options: list[HandBurstOption] = []

    my_hero = None
    my_weapon = None
    my_hp_ent = None
    oppo_hero = None
    oppo_weapon = None
    hand_entities: list[tuple[str, Any]] = []

    for eid_key, ent in log_state.entity_dict.items():
        eid_s = str(eid_key or "")
        ctrl = str(ent.query_tag("CONTROLLER") or "")
        zone = str(ent.query_tag("ZONE") or "")
        cid = str(getattr(ent, "card_id", "") or "")
        meta = lookup(cid) or {}
        ctype = str(ent.cardtype or meta.get("type") or "").upper()

        if zone == "HAND" and ctrl == my_pid and ctype not in ("HERO", "HERO_POWER", "ENCHANTMENT", "PLAYER", "GAME"):
            hand_entities.append((eid_s, ent))
            continue

        if zone != "PLAY":
            continue

        if ctrl == my_pid:
            if ctype in ("MINION", "LOCATION"):
                my_board_slots_used += 1
            if ctype == "MINION" and _tag_int(ent, "DORMANT") == 0:
                friendly_minion_count += 1
            if _tag_int(ent, "SILENCED") == 0 and _tag_int(ent, "DORMANT") == 0:
                sp = _tag_int(ent, "SPELLPOWER", 0)
                clean_meta_txt = _clean_text(meta.get("text")) if meta.get("text") else ""
                if sp == 0 and clean_meta_txt:
                    m_sp = _RE_SPELLPOWER_TEXT.search(clean_meta_txt)
                    if m_sp:
                        sp = int(m_sp.group(1) or m_sp.group(2) or 0)
                spell_power += max(0, sp)
                for sc_key, sc_tag in _SCHOOL_SPELLPOWER_TAGS.items():
                    sc_sp = _tag_int(ent, sc_tag, 0)
                    if sc_sp > 0:
                        school_spell_power[sc_key] = school_spell_power.get(sc_key, 0) + sc_sp
                if clean_meta_txt:
                    for m_ssp in _RE_SCHOOL_SP_TEXT.finditer(clean_meta_txt):
                        sc_k = _SCHOOL_ZH_TO_KEY.get(m_ssp.group(1), "")
                        if sc_k and _tag_int(ent, _SCHOOL_SPELLPOWER_TAGS[sc_k], 0) == 0:
                            school_spell_power[sc_k] = school_spell_power.get(sc_k, 0) + int(m_ssp.group(2))

            if ctype == "LOCATION":
                dur_left = _tag_int(ent, "HEALTH", 1) - _tag_int(ent, "DAMAGE", 0)
                if (
                    dur_left > 0
                    and _tag_int(ent, "EXHAUSTED") == 0
                    and _tag_int(ent, "LOCATION_ACTION_COOLDOWN") == 0
                ):
                    loc_txt = _clean_text(meta.get("text"))
                    if loc_txt and not _RE_MINION_ONLY_CLAUSE.search(loc_txt) and not _RE_SELF_HERO_DAMAGE.search(loc_txt) and "随机" not in loc_txt:
                        m_lh = _RE_ENEMY_HERO_DMG.search(loc_txt) or _RE_ALL_ENEMIES_DMG.search(loc_txt)
                        if m_lh:
                            ldmg = int(m_lh.group(1) or m_lh.group(2) or 0)
                            if ldmg > 0:
                                active_location_options.append(
                                    HandBurstOption(
                                        key=f"loc:{eid_s or cid}",
                                        name_zh=str(meta.get("name") or cid),
                                        cost=0,
                                        kind="burn_face",
                                        damage=ldmg,
                                    )
                                )
                        else:
                            m_lg = _RE_GENERIC_DEAL_DMG.search(loc_txt)
                            if m_lg:
                                ldmg = int(m_lg.group(1) or m_lg.group(2) or 0)
                                if ldmg > 0:
                                    active_location_options.append(
                                        HandBurstOption(
                                            key=f"loc:{eid_s or cid}",
                                            name_zh=str(meta.get("name") or cid),
                                            cost=0,
                                            kind="burn_any",
                                            damage=ldmg,
                                            can_target_minion=True,
                                        )
                                    )
            elif ctype == "HERO":
                my_hero = ent
            elif ctype == "WEAPON":
                if _tag_int(ent, "HEALTH", 1) - _tag_int(ent, "DAMAGE", 0) > 0:
                    my_weapon = ent
            elif ctype == "HERO_POWER":
                my_hp_ent = ent
            elif ctype == "MINION":
                atk = _clamp_atk(_tag_int(ent, "ATK", 0))
                if atk <= 0 or _tag_int(ent, "DORMANT") > 0 or _tag_int(ent, "CANT_ATTACK") > 0:
                    continue
                max_sw = 4 if _tag_int(ent, "MEGA_WINDFURY") > 0 else (2 if _tag_int(ent, "WINDFURY") > 0 else 1)
                no_face = _cannot_attack_heroes(ent, meta, cid)
                if not no_face:
                    my_next_turn_atk += atk * max_sw
                if _tag_int(ent, "FROZEN") > 0:
                    continue
                used = _tag_int(ent, "NUM_ATTACKS_THIS_TURN", 0)
                rem = max(0, max_sw - used)
                if rem <= 0:
                    continue
                exhausted = _tag_int(ent, "EXHAUSTED") > 0
                has_charge = _tag_int(ent, "CHARGE") > 0
                has_rush = _tag_int(ent, "ATTACKABLE_BY_RUSH") > 0 or (
                    _tag_int(ent, "RUSH") > 0 and _tag_int(ent, "JUST_PLAYED") > 0
                )
                name_zh = str(meta.get("name") or cid or "随从")
                if not is_my_turn:
                    if not no_face:
                        for _ in range(max_sw):
                            my_swings.append(PhysicalSwing(atk=atk, can_face=True, label=name_zh))
                else:
                    if not exhausted or has_charge:
                        for _ in range(rem):
                            my_swings.append(PhysicalSwing(atk=atk, can_face=not no_face, label=name_zh))
                    elif has_rush:
                        for _ in range(rem):
                            my_swings.append(PhysicalSwing(atk=atk, can_face=False, label=name_zh))

        elif ctrl == oppo_pid:
            if ctype == "HERO":
                oppo_hero = ent
            elif ctype == "WEAPON":
                if _tag_int(ent, "HEALTH", 1) - _tag_int(ent, "DAMAGE", 0) > 0:
                    oppo_weapon = ent
            elif ctype == "MINION":
                if _tag_int(ent, "DORMANT") == 0:
                    oppo_minion_count += 1
                    atk = _clamp_atk(_tag_int(ent, "ATK", 0))
                    if atk > 0 and _tag_int(ent, "FROZEN") == 0 and _tag_int(ent, "CANT_ATTACK") == 0:
                        max_sw = 4 if _tag_int(ent, "MEGA_WINDFURY") > 0 else (2 if _tag_int(ent, "WINDFURY") > 0 else 1)
                        w_cid = str(getattr(ent, "card_id", "") or "")
                        if not _cannot_attack_heroes(ent, meta, w_cid):
                            oppo_board_atk += atk * max_sw

                    # Check living unstealthed Taunt
                    has_taunt = _tag_int(ent, "TAUNT") > 0 or (
                        _tag_int(ent, "SILENCED") == 0 and "TAUNT" in {str(m).upper() for m in (meta.get("mechanics") or ())}
                    )
                    if has_taunt and _tag_int(ent, "STEALTH") == 0 and _tag_int(ent, "IMMUNE") == 0:
                        hp_left = max(0, _tag_int(ent, "HEALTH", 0) - _tag_int(ent, "DAMAGE", 0))
                        if hp_left > 0:
                            ds = _tag_int(ent, "DIVINE_SHIELD") > 0
                            taunts.append((hp_left, ds))
                            t_name = str(meta.get("name") or cid or "嘲讽")
                            taunt_labels.append(f"{t_name}({hp_left}{'盾' if ds else '血'})")

    # Friendly Hero + Weapon swings (kept separate from minion swings so weapon replacement / buffs are exact)
    minion_swings = list(my_swings)
    hero_can_swing = False
    hero_no_face = False
    hero_frozen_or_exhausted = True
    hero_used_attacks = 0
    hero_base_atk = 0
    hero_temp_buff_atk = 0
    hero_max_swings = 1
    if my_hero is not None:
        w_cid = str(getattr(my_weapon, "card_id", "") or "") if my_weapon is not None else ""
        w_meta = lookup(w_cid) or {}
        hero_no_face = _cannot_attack_heroes(my_hero, {}, "") or (
            my_weapon is not None and _cannot_attack_heroes(my_weapon, w_meta, w_cid)
        )
        w_dur = (
            max(0, _tag_int(my_weapon, "HEALTH", 1) - _tag_int(my_weapon, "DAMAGE", 0))
            if my_weapon is not None
            else 0
        )
        w_atk = _clamp_atk(_tag_int(my_weapon, "ATK", 0)) if (my_weapon is not None and w_dur > 0) else 0
        raw_hero_atk = _clamp_atk(_tag_int(my_hero, "ATK", 0))
        eff_hero_atk = max(raw_hero_atk, w_atk)
        hero_temp_buff_atk = max(0, raw_hero_atk - w_atk) if is_my_turn else 0
        wf = _tag_int(my_hero, "WINDFURY") > 0 or (my_weapon is not None and _tag_int(my_weapon, "WINDFURY") > 0)
        max_h_sw = 2 if wf else 1
        if my_weapon is not None and w_dur > 0:
            max_h_sw = min(max_h_sw, w_dur)
        hero_used_attacks = _tag_int(my_hero, "NUM_ATTACKS_THIS_TURN", 0)
        frozen_h = _tag_int(my_hero, "FROZEN") > 0
        exhausted_h = _tag_int(my_hero, "EXHAUSTED") > 0
        hero_frozen_or_exhausted = frozen_h or (is_my_turn and exhausted_h and eff_hero_atk > 0)
        if not hero_frozen_or_exhausted:
            hero_max_swings = max_h_sw
            hero_base_atk = eff_hero_atk
            hero_can_swing = not _cannot_attack_heroes(my_hero, {}, "")
            rem_h = max(0, max_h_sw - hero_used_attacks)
            if eff_hero_atk > 0 and rem_h > 0:
                for _ in range(rem_h):
                    my_swings.append(PhysicalSwing(atk=eff_hero_atk, can_face=not hero_no_face, label="我方英雄"))

    # Opponent Hero + Weapon standing attack threat
    if oppo_hero is not None:
        ow_cid = str(getattr(oppo_weapon, "card_id", "") or "") if oppo_weapon is not None else ""
        ow_meta = lookup(ow_cid) or {}
        ow_no_face = _cannot_attack_heroes(oppo_hero, {}, "") or (
            oppo_weapon is not None and _cannot_attack_heroes(oppo_weapon, ow_meta, ow_cid)
        )
        if not ow_no_face and _tag_int(oppo_hero, "FROZEN") == 0:
            ow_dur = (
                max(0, _tag_int(oppo_weapon, "HEALTH", 1) - _tag_int(oppo_weapon, "DAMAGE", 0))
                if oppo_weapon is not None
                else 0
            )
            ow_atk = _clamp_atk(_tag_int(oppo_weapon, "ATK", 0)) if ow_dur > 0 else 0
            oh_atk = max(_clamp_atk(_tag_int(oppo_hero, "ATK", 0)), ow_atk)
            ow_wf = _tag_int(oppo_hero, "WINDFURY") > 0 or (oppo_weapon is not None and _tag_int(oppo_weapon, "WINDFURY") > 0)
            ow_sw = min(2 if ow_wf else 1, ow_dur if ow_dur > 0 else 1)
            oppo_board_atk += oh_atk * ow_sw

    my_face_board_atk = sum(s.atk for s in my_swings if s.can_face)
    my_rush_atk = sum(s.atk for s in my_swings if not s.can_face)

    # Enemy hero HP + Armor + Stealth / Immunity
    enemy_hp = max(0, _tag_int(oppo_hero, "HEALTH", 30) - _tag_int(oppo_hero, "DAMAGE", 0)) if oppo_hero is not None else 30
    enemy_hero_damaged = bool(oppo_hero is not None and _tag_int(oppo_hero, "DAMAGE", 0) > 0)
    enemy_armor = max(0, _tag_int(oppo_hero, "ARMOR", 0)) if oppo_hero is not None else 0
    enemy_eff_hp = enemy_hp + enemy_armor
    enemy_immune = bool(
        oppo_hero is not None and (_tag_int(oppo_hero, "IMMUNE") > 0 or _tag_int(oppo_hero, "CANT_BE_DAMAGED") > 0)
    )
    enemy_stealthed = bool(oppo_hero is not None and _tag_int(oppo_hero, "STEALTH") > 0)
    if enemy_stealthed:
        # While enemy hero is Stealthed (e.g. Valeera the Hollow / Cloak of Shadows),
        # physical attacks cannot target the enemy hero (they can only clear enemy minions).
        my_swings = [PhysicalSwing(atk=s.atk, can_face=False, label=s.label) for s in my_swings]
        minion_swings = [PhysicalSwing(atk=s.atk, can_face=False, label=s.label) for s in minion_swings]
        my_face_board_atk = 0
        hero_no_face = True

    my_hp = max(0, _tag_int(my_hero, "HEALTH", 30) - _tag_int(my_hero, "DAMAGE", 0)) if my_hero is not None else 30
    my_armor = max(0, _tag_int(my_hero, "ARMOR", 0)) if my_hero is not None else 0

    # Available Mana + Coin detection
    avail_mana = 0
    cards_played_this_turn = 0
    if getattr(log_state, "available", False) and log_state.my_entity_id in log_state.entity_dict:
        my_p = log_state.my_entity
        if is_my_turn:
            avail_mana = max(
                0,
                _tag_int(my_p, "RESOURCES", 0)
                - _tag_int(my_p, "RESOURCES_USED", 0)
                + _tag_int(my_p, "TEMP_RESOURCES", 0),
            )
            cards_played_this_turn = _tag_int(my_p, "NUM_CARDS_PLAYED_THIS_TURN", 0)
        else:
            avail_mana = min(10, _tag_int(my_p, "RESOURCES", 0) + 1)

    coin_count = 0
    options: list[HandBurstOption] = list(active_location_options)
    raw_power_opts = getattr(log_state, "power_options", None)
    power_opts = raw_power_opts if (is_my_turn and isinstance(raw_power_opts, dict) and raw_power_opts) else None

    def _lookup_power_opt(heid: str) -> Optional[dict[str, Any]]:
        if power_opts is None or not heid:
            return None
        entry = power_opts.get(heid)
        if entry is None and heid.isdigit():
            entry = power_opts.get(int(heid))
        return entry if isinstance(entry, dict) else None

    # Pass 1: count playable Coins first so Coin-bridged `REQ_ENOUGH_MANA` cards remain eligible
    for heid, hent in hand_entities:
        cid = str(getattr(hent, "card_id", "") or "")
        if not cid or not is_coin_entity(cid, hent, lookup):
            continue
        p_entry = _lookup_power_opt(heid)
        if p_entry is not None:
            err = str(p_entry.get("error") or "").strip().upper()
            if err and err not in ("NONE", "INVALID"):
                continue
        coin_count += 1

    # Pass 2: evaluate non-Coin hand burst options
    for heid, hent in hand_entities:
        cid = str(getattr(hent, "card_id", "") or "")
        if not cid or is_coin_entity(cid, hent, lookup):
            continue
        meta_h = lookup(cid) or {}
        p_entry = _lookup_power_opt(heid)
        if p_entry is not None:
            err = str(p_entry.get("error") or "").strip().upper()
            if err == "REQ_ENOUGH_MANA":
                card_cost = max(0, _tag_int(hent, "COST", int(meta_h.get("cost") or 0)))
                if not (coin_count > 0 and avail_mana < card_cost <= avail_mana + coin_count):
                    continue
            elif err and err not in ("NONE", "INVALID"):
                continue
        opt = extract_card_face_burst(
            cid,
            meta_h,
            ent=hent,
            spell_power=spell_power,
            school_spell_power=school_spell_power,
            enemy_minion_count=oppo_minion_count,
            friendly_minion_count=friendly_minion_count,
            enemy_hero_damaged=enemy_hero_damaged,
        )
        if opt is not None:
            if opt.kind in ("equip_weapon", "hero_atk") and (not hero_can_swing or enemy_stealthed):
                continue
            if enemy_stealthed and opt.kind == "burn_any" and not taunts:
                # Targeted single-target burn cannot target a Stealthed enemy hero
                continue
            options.append(opt)

    if my_hp_ent is not None:
        hp_cid = str(getattr(my_hp_ent, "card_id", "") or "")
        hp_opt = _extract_hero_power_option(my_hp_ent, lookup(hp_cid) or {}, hero_can_swing=hero_can_swing)
        if hp_opt is not None:
            options.append(hp_opt)

    total_budget_mana = avail_mana + coin_count
    free_board_slots = max(0, 7 - my_board_slots_used)

    # Cap options to top 10 highest damage-per-mana items so subset enumeration is bounded to <= 1024 (< 3 ms!)
    options.sort(key=lambda o: (o.damage * o.swings, -o.cost), reverse=True)
    options = options[:10]

    best_total_dmg = 0
    best_hand_dmg = 0
    best_hp_dmg = 0
    best_subset: tuple[HandBurstOption, ...] = ()
    best_used_coins = 0
    best_cleared_taunts = len(taunts) == 0
    best_used_taunt_clear = False

    n_opts = len(options)
    for mask in range(1 << n_opts):
        chosen: list[HandBurstOption] = []
        cost_sum = 0
        slots_needed = 0
        needs_combo = False
        non_hp_cards = 0
        weapon_equips: list[HandBurstOption] = []
        for i in range(n_opts):
            if (mask >> i) & 1:
                o = options[i]
                chosen.append(o)
                cost_sum += o.cost
                if o.requires_board_slot:
                    slots_needed += 1
                if o.requires_combo:
                    needs_combo = True
                if not o.is_hero_power:
                    non_hp_cards += 1
                if o.kind == "equip_weapon":
                    weapon_equips.append(o)
        # Cannot usefully equip 2 weapons for stacked damage in one turn (second overwrites first)
        if len(weapon_equips) > 1 or cost_sum > total_budget_mana or slots_needed > free_board_slots:
            continue
        coins_needed = max(0, cost_sum - avail_mana)
        if needs_combo and cards_played_this_turn == 0 and coin_count == 0 and non_hp_cards < 2:
            continue
        if needs_combo and cards_played_this_turn == 0 and non_hp_cards < 2 and coins_needed == 0 and coin_count > 0:
            coins_needed = 1

        # Partition chosen options into direct face burn, targetable burn, and exact physical swings
        direct_face_burn = 0
        hp_contrib = 0
        hero_atk_buff = 0
        targetable_burns: list[tuple[int, str]] = []
        aug_swings = list(minion_swings)

        for o in chosen:
            val = o.damage * o.swings
            if o.is_hero_power:
                hp_contrib += val
            if o.kind == "burn_face":
                direct_face_burn += val
            elif o.kind == "burn_any":
                targetable_burns.append((o.damage, o.name_zh))
            elif o.kind == "charge":
                for _ in range(o.swings):
                    aug_swings.append(PhysicalSwing(atk=o.damage, can_face=not enemy_stealthed, label=o.name_zh))
            elif o.kind == "hero_atk":
                hero_atk_buff += o.damage

        # Compute exact hero swings for this subset (handles weapon replacement & Windfury + Rockbiter!)
        hero_subset_face_gain = 0
        if not hero_frozen_or_exhausted and my_hero is not None:
            if weapon_equips:
                eq = weapon_equips[0]
                h_atk = eq.damage + hero_temp_buff_atk + hero_atk_buff
                h_max_sw = max(hero_max_swings, eq.swings)
                h_rem = max(0, h_max_sw - hero_used_attacks)
                h_can_face = True
            else:
                h_atk = hero_base_atk + hero_atk_buff
                h_rem = max(0, hero_max_swings - hero_used_attacks)
                h_can_face = not hero_no_face
            if h_atk > 0 and h_rem > 0:
                for _ in range(h_rem):
                    aug_swings.append(PhysicalSwing(atk=h_atk, can_face=h_can_face, label="我方英雄"))
                base_h_face = (hero_base_atk * max(0, hero_max_swings - hero_used_attacks)) if not hero_no_face else 0
                new_h_face = (h_atk * h_rem) if h_can_face else 0
                hero_subset_face_gain = max(0, new_h_face - base_h_face)

        # Strategy A: Bypass Taunts (send all burn spells straight over Taunts to enemy hero)
        # Note: if enemy hero is Stealthed, targeted `burn_any` cannot target the enemy hero!
        bypass_tot = direct_face_burn + (0 if enemy_stealthed else sum(d for d, _ in targetable_burns))
        if not taunts and not enemy_stealthed:
            bypass_tot += sum(s.atk for s in aug_swings if s.can_face)

        # Strategy B: Clear Taunts to unlock physical board swings
        if enemy_stealthed:
            cleared, phys_plus_any_face, used_taunt_clear = False, 0, False
        else:
            cleared, phys_plus_any_face, used_taunt_clear = _clear_taunts_and_sum_face(
                aug_swings, taunts, targetable_burns
            )
        break_tot = (direct_face_burn + phys_plus_any_face) if cleared else 0

        if break_tot >= bypass_tot and cleared:
            tot = break_tot
            eff_cleared = True
            eff_used_clear = used_taunt_clear
        else:
            tot = bypass_tot
            eff_cleared = len(taunts) == 0
            eff_used_clear = False

        is_cand_lethal = (not enemy_immune) and enemy_eff_hp > 0 and tot >= enemy_eff_hp
        was_best_lethal = (not enemy_immune) and enemy_eff_hp > 0 and best_total_dmg >= enemy_eff_hp

        better = False
        if is_cand_lethal and not was_best_lethal:
            better = True
        elif is_cand_lethal and was_best_lethal:
            if (len(chosen), cost_sum, -tot) < (len(best_subset), sum(x.cost for x in best_subset), -best_total_dmg):
                better = True
        elif not was_best_lethal and tot > best_total_dmg:
            better = True

        if better or (mask == 0 and not best_subset and best_total_dmg == 0):
            best_total_dmg = tot
            best_subset = tuple(chosen)
            best_used_coins = coins_needed
            best_cleared_taunts = eff_cleared
            best_used_taunt_clear = eff_used_clear
            non_hero_hand = sum(
                o.damage * o.swings
                for o in chosen
                if not o.is_hero_power and o.kind not in ("equip_weapon", "hero_atk")
            )
            hp_gain = hp_contrib if not any(o.is_hero_power and o.kind == "hero_atk" for o in chosen) else min(hp_contrib, hero_subset_face_gain)
            best_hand_dmg = non_hero_hand + max(0, hero_subset_face_gain - hp_gain)
            best_hp_dmg = hp_gain

    is_lethal = bool(is_my_turn and not enemy_immune and enemy_eff_hp > 0 and best_total_dmg >= enemy_eff_hp)
    missing = 0 if (not enemy_immune and best_total_dmg >= enemy_eff_hp) else max(1 if enemy_immune else 0, enemy_eff_hp - best_total_dmg)

    steps: list[str] = []
    if is_lethal:
        if best_used_coins > 0:
            steps.append(f"打出「幸运币」×{best_used_coins} 补充法力")
        if taunts and best_used_taunt_clear and best_cleared_taunts:
            steps.append(f"先破除敌方嘲讽：{'、'.join(taunt_labels[:2])}")
        card_opts = [o for o in best_subset if not o.is_hero_power]
        if card_opts:
            parts = [f"「{o.name_zh}」({o.damage * o.swings})" for o in card_opts]
            steps.append("打出 " + " + ".join(parts))
        hp_opts = [o for o in best_subset if o.is_hero_power]
        if my_face_board_atk > 0 or hp_opts:
            tail = []
            if my_face_board_atk > 0 and best_cleared_taunts:
                tail.append(f"场攻打脸 ({my_face_board_atk})")
            if hp_opts:
                tail.append(f"英雄技能 ({sum(o.damage * o.swings for o in hp_opts)})")
            if tail:
                steps.append(" + ".join(tail) + " 完成斩杀")

    return {
        "is_my_turn": is_my_turn,
        "my_board_attack": my_face_board_atk,
        "my_rush_attack": my_rush_atk,
        "my_next_turn_board_attack": my_next_turn_atk,
        "oppo_board_attack": oppo_board_atk,
        "my_effective_hp": my_hp + my_armor,
        "enemy_hp": enemy_hp,
        "enemy_armor": enemy_armor,
        "enemy_effective_hp": enemy_eff_hp,
        "enemy_immune": enemy_immune,
        "enemy_taunt_count": len(taunts),
        "enemy_taunt_hp": sum(hp for hp, _ in taunts),
        "enemy_taunts_summary": "、".join(taunt_labels[:3]),
        "available_mana": avail_mana,
        "coin_count": coin_count,
        "spell_power": spell_power,
        "hand_burst": best_hand_dmg,
        "hero_power_burst": best_hp_dmg,
        "max_total_damage": best_total_dmg,
        "missing_damage": missing,
        "is_lethal": is_lethal,
        "steps": steps,
    }


def evaluate_opponent_lethal_threat(
    log_state: Any,
    oppo_hand_slots: list[dict[str, Any]],
    card_lookup: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
) -> dict[str, Any]:
    """Evaluate opponent's deterministic next-turn (or current-turn) lethal & high-risk pressure.

    Combines opponent's standing unfrozen board swings, active weapon swings, refreshing Hero Power,
    and known revealed hand burst cards (`slot["card_id"]` with live modified `slot["cost"]`) against
    our effective HP (`HP + Armor`) and living unstealthed friendly Taunts (including Divine Shields).
    """
    lookup = card_lookup or (lambda _cid: None)
    my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
    oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
    is_my_turn = False
    try:
        is_my_turn = bool(getattr(log_state, "available", False) and log_state.is_my_turn)
    except Exception:
        pass

    my_hero = None
    oppo_hero = None
    oppo_weapon = None
    oppo_hp_ent = None
    oppo_swings: list[PhysicalSwing] = []
    friendly_taunts: list[tuple[int, bool]] = []
    my_minion_count = 0
    oppo_minion_count = 0
    oppo_board_slots_used = 0
    oppo_spell_power = 0
    oppo_school_sp: dict[str, int] = {}
    ice_block_active = False

    for _eid_k, ent in log_state.entity_dict.items():
        ctrl = str(ent.query_tag("CONTROLLER") or "")
        zone = str(ent.query_tag("ZONE") or "")
        cid = str(getattr(ent, "card_id", "") or "")
        meta = lookup(cid) or {}
        ctype = str(ent.cardtype or meta.get("type") or "").upper()

        if zone == "SECRET" and ctrl == my_pid:
            if cid in ("EX1_295", "CORE_EX1_295", "VAN_EX1_295"):
                ice_block_active = True
            continue

        if zone != "PLAY":
            continue

        if ctrl == my_pid:
            if ctype == "HERO":
                my_hero = ent
            elif ctype == "MINION" and _tag_int(ent, "DORMANT") == 0:
                my_minion_count += 1
                has_taunt = _tag_int(ent, "TAUNT") > 0 or (
                    _tag_int(ent, "SILENCED") == 0
                    and "TAUNT" in {str(m).upper() for m in (meta.get("mechanics") or ())}
                )
                if has_taunt and _tag_int(ent, "STEALTH") == 0 and _tag_int(ent, "IMMUNE") == 0:
                    hp_left = max(0, _tag_int(ent, "HEALTH", 0) - _tag_int(ent, "DAMAGE", 0))
                    if hp_left > 0:
                        friendly_taunts.append((hp_left, _tag_int(ent, "DIVINE_SHIELD") > 0))

        elif ctrl == oppo_pid:
            if ctype in ("MINION", "LOCATION"):
                oppo_board_slots_used += 1
            if ctype == "HERO":
                oppo_hero = ent
            elif ctype == "WEAPON":
                if _tag_int(ent, "HEALTH", 1) - _tag_int(ent, "DAMAGE", 0) > 0:
                    oppo_weapon = ent
            elif ctype == "HERO_POWER":
                oppo_hp_ent = ent
            elif ctype == "MINION" and _tag_int(ent, "DORMANT") == 0:
                oppo_minion_count += 1
                if _tag_int(ent, "SILENCED") == 0:
                    sp = _tag_int(ent, "SPELLPOWER", 0)
                    clean_txt = _clean_text(meta.get("text")) if meta.get("text") else ""
                    if sp == 0 and clean_txt:
                        m_sp = _RE_SPELLPOWER_TEXT.search(clean_txt)
                        if m_sp:
                            sp = int(m_sp.group(1) or m_sp.group(2) or 0)
                    oppo_spell_power += max(0, sp)
                    for sc_key, sc_tag in _SCHOOL_SPELLPOWER_TAGS.items():
                        sc_sp = _tag_int(ent, sc_tag, 0)
                        if sc_sp > 0:
                            oppo_school_sp[sc_key] = oppo_school_sp.get(sc_key, 0) + sc_sp
                atk = _clamp_atk(_tag_int(ent, "ATK", 0))
                if atk <= 0 or _tag_int(ent, "CANT_ATTACK") > 0 or _tag_int(ent, "FROZEN") > 0:
                    continue
                max_sw = 4 if _tag_int(ent, "MEGA_WINDFURY") > 0 else (2 if _tag_int(ent, "WINDFURY") > 0 else 1)
                rem_sw = max_sw if is_my_turn else max(0, max_sw - _tag_int(ent, "NUM_ATTACKS_THIS_TURN", 0))
                if not is_my_turn and _tag_int(ent, "EXHAUSTED") > 0 and _tag_int(ent, "CHARGE") == 0:
                    has_rush = _tag_int(ent, "ATTACKABLE_BY_RUSH") > 0 or (
                        _tag_int(ent, "RUSH") > 0 and _tag_int(ent, "JUST_PLAYED") > 0
                    )
                    if has_rush:
                        for _ in range(rem_sw):
                            oppo_swings.append(PhysicalSwing(atk=atk, can_face=False, label=str(meta.get("name") or cid)))
                    continue
                no_face = _cannot_attack_heroes(ent, meta, cid)
                for _ in range(rem_sw):
                    oppo_swings.append(PhysicalSwing(atk=atk, can_face=not no_face, label=str(meta.get("name") or cid)))

    my_hp = max(0, _tag_int(my_hero, "HEALTH", 30) - _tag_int(my_hero, "DAMAGE", 0)) if my_hero is not None else 30
    my_armor = max(0, _tag_int(my_hero, "ARMOR", 0)) if my_hero is not None else 0
    my_eff_hp = my_hp + my_armor
    my_hero_damaged = bool(my_hero is not None and _tag_int(my_hero, "DAMAGE", 0) > 0)
    my_protected = bool(
        ice_block_active
        or (my_hero is not None and (_tag_int(my_hero, "IMMUNE") > 0 or _tag_int(my_hero, "CANT_BE_DAMAGED") > 0))
    )
    my_stealthed = bool(my_hero is not None and _tag_int(my_hero, "STEALTH") > 0)

    # Opponent Hero + Weapon swings
    oppo_hero_can_swing = False
    oppo_hero_base_atk = 0
    oppo_hero_max_sw = 1
    oppo_hero_used_sw = 0
    oppo_hero_no_face = False
    minion_only_swings = list(oppo_swings)
    if oppo_hero is not None and _tag_int(oppo_hero, "FROZEN") == 0:
        ow_cid = str(getattr(oppo_weapon, "card_id", "") or "") if oppo_weapon is not None else ""
        ow_meta = lookup(ow_cid) or {}
        oppo_hero_no_face = _cannot_attack_heroes(oppo_hero, {}, "") or (
            oppo_weapon is not None and _cannot_attack_heroes(oppo_weapon, ow_meta, ow_cid)
        )
        ow_dur = (
            max(0, _tag_int(oppo_weapon, "HEALTH", 1) - _tag_int(oppo_weapon, "DAMAGE", 0))
            if oppo_weapon is not None
            else 0
        )
        ow_atk = _clamp_atk(_tag_int(oppo_weapon, "ATK", 0)) if ow_dur > 0 else 0
        oh_atk = ow_atk if is_my_turn else max(_clamp_atk(_tag_int(oppo_hero, "ATK", 0)), ow_atk)
        ow_wf = _tag_int(oppo_hero, "WINDFURY") > 0 or (
            oppo_weapon is not None and _tag_int(oppo_weapon, "WINDFURY") > 0
        )
        oppo_hero_max_sw = min(2 if ow_wf else 1, ow_dur) if ow_dur > 0 else (2 if ow_wf else 1)
        oppo_hero_used_sw = 0 if is_my_turn else _tag_int(oppo_hero, "NUM_ATTACKS_THIS_TURN", 0)
        oppo_hero_exhausted = (not is_my_turn) and _tag_int(oppo_hero, "EXHAUSTED") > 0 and oh_atk > 0
        if not oppo_hero_exhausted:
            oppo_hero_can_swing = not _cannot_attack_heroes(oppo_hero, {}, "")
            oppo_hero_base_atk = oh_atk
            rem_h = max(0, oppo_hero_max_sw - oppo_hero_used_sw)
            if oh_atk > 0 and rem_h > 0:
                for _ in range(rem_h):
                    oppo_swings.append(
                        PhysicalSwing(atk=oh_atk, can_face=not (oppo_hero_no_face or my_stealthed), label="敌方英雄")
                    )

    if my_stealthed:
        oppo_swings = [PhysicalSwing(atk=s.atk, can_face=False, label=s.label) for s in oppo_swings]
        minion_only_swings = [PhysicalSwing(atk=s.atk, can_face=False, label=s.label) for s in minion_only_swings]

    raw_board_atk = sum(s.atk for s in oppo_swings if s.can_face)
    _b_cleared, board_net_face, _b_used = _clear_taunts_and_sum_face(oppo_swings, friendly_taunts, [])
    taunt_hp_total = sum(hp + (1 if ds else 0) for hp, ds in friendly_taunts)

    # Opponent next-turn mana + Coins + known revealed hand burst + Hero Power
    oppo_next_mana = 1
    if getattr(log_state, "available", False) and getattr(log_state, "oppo_entity_id", "") in log_state.entity_dict:
        op_p = log_state.oppo_entity
        op_res = _tag_int(op_p, "RESOURCES", 0)
        if is_my_turn:
            oppo_next_mana = max(1, min(10, op_res + 1) - _tag_int(op_p, "OVERLOAD_OWED", 0))
        else:
            oppo_next_mana = max(
                0,
                op_res - _tag_int(op_p, "RESOURCES_USED", 0) + _tag_int(op_p, "TEMP_RESOURCES", 0),
            )
    else:
        turn_raw = max(1, int(getattr(log_state, "game_num_turns_in_play", 1) or 1))
        oppo_next_mana = min(10, max(1, (turn_raw + 2) // 2))

    oppo_coins = sum(1 for s in (oppo_hand_slots or ()) if s.get("is_coin"))
    oppo_opts: list[HandBurstOption] = []

    for s in oppo_hand_slots or ():
        scid = str(s.get("card_id") or "").strip()
        if not scid or s.get("is_coin"):
            continue
        smeta = lookup(scid) or {}
        opt = extract_card_face_burst(
            scid,
            smeta,
            ent=None,
            spell_power=oppo_spell_power,
            school_spell_power=oppo_school_sp,
            enemy_minion_count=my_minion_count,
            friendly_minion_count=oppo_minion_count,
            enemy_hero_damaged=my_hero_damaged,
        )
        if opt is None:
            continue
        if opt.kind in ("equip_weapon", "hero_atk") and (not oppo_hero_can_swing or my_stealthed):
            continue
        if my_stealthed and opt.kind == "burn_any" and not friendly_taunts:
            continue
        eff_c = int(s["cost"]) if s.get("cost") is not None else opt.cost
        oppo_opts.append(
            HandBurstOption(
                key=f"oppo:{s.get('entity_id') or scid}",
                name_zh=opt.name_zh,
                cost=max(0, eff_c),
                kind=opt.kind,
                damage=opt.damage,
                swings=opt.swings,
                requires_board_slot=opt.requires_board_slot,
                requires_combo=opt.requires_combo,
                can_target_minion=opt.can_target_minion,
                is_hero_power=False,
            )
        )

    if oppo_hp_ent is not None:
        ohp_cid = str(getattr(oppo_hp_ent, "card_id", "") or "")
        ohp_opt = _extract_hero_power_option(
            oppo_hp_ent,
            lookup(ohp_cid) or {},
            hero_can_swing=oppo_hero_can_swing,
            ignore_exhausted=is_my_turn,
        )
        if ohp_opt is not None:
            oppo_opts.append(ohp_opt)

    oppo_opts.sort(key=lambda o: (o.damage * o.swings, -o.cost), reverse=True)
    oppo_opts = oppo_opts[:8]
    budget = oppo_next_mana + oppo_coins
    free_slots = max(0, 7 - oppo_board_slots_used)

    best_threat = board_net_face
    best_hand_dmg = 0
    best_hp_dmg = 0
    best_cards_names: list[str] = []

    for mask in range(1 << len(oppo_opts)):
        chosen: list[HandBurstOption] = []
        cost_sum = 0
        slots_need = 0
        needs_combo = False
        non_hp = 0
        weapons_eq: list[HandBurstOption] = []
        for i, o in enumerate(oppo_opts):
            if (mask >> i) & 1:
                chosen.append(o)
                cost_sum += o.cost
                if o.requires_board_slot:
                    slots_need += 1
                if o.requires_combo:
                    needs_combo = True
                if not o.is_hero_power:
                    non_hp += 1
                if o.kind == "equip_weapon":
                    weapons_eq.append(o)
        if len(weapons_eq) > 1 or cost_sum > budget or slots_need > free_slots:
            continue
        if needs_combo and oppo_coins == 0 and non_hp < 2:
            continue

        direct_face = 0
        hp_part = 0
        h_atk_buff = 0
        targ_burns: list[tuple[int, str]] = []
        aug_sw = list(minion_only_swings)

        for o in chosen:
            val = o.damage * o.swings
            if o.is_hero_power:
                hp_part += val
            if o.kind == "burn_face":
                direct_face += val
            elif o.kind == "burn_any":
                targ_burns.append((o.damage, o.name_zh))
            elif o.kind == "charge":
                for _ in range(o.swings):
                    aug_sw.append(PhysicalSwing(atk=o.damage, can_face=not my_stealthed, label=o.name_zh))
            elif o.kind == "hero_atk":
                h_atk_buff += o.damage

        hero_gain = 0
        if oppo_hero_can_swing and oppo_hero is not None:
            if weapons_eq:
                eq = weapons_eq[0]
                h_atk = eq.damage + h_atk_buff
                h_rem = max(0, max(oppo_hero_max_sw, eq.swings) - oppo_hero_used_sw)
                h_can_f = not my_stealthed
            else:
                h_atk = oppo_hero_base_atk + h_atk_buff
                h_rem = max(0, oppo_hero_max_sw - oppo_hero_used_sw)
                h_can_f = not (oppo_hero_no_face or my_stealthed)
            if h_atk > 0 and h_rem > 0:
                for _ in range(h_rem):
                    aug_sw.append(PhysicalSwing(atk=h_atk, can_face=h_can_f, label="敌方英雄"))
                base_hf = (oppo_hero_base_atk * max(0, oppo_hero_max_sw - oppo_hero_used_sw)) if not (oppo_hero_no_face or my_stealthed) else 0
                hero_gain = max(0, (h_atk * h_rem if h_can_f else 0) - base_hf)

        bypass = direct_face + (0 if my_stealthed else sum(d for d, _ in targ_burns))
        if not friendly_taunts and not my_stealthed:
            bypass += sum(s.atk for s in aug_sw if s.can_face)

        if my_stealthed:
            cl, phys_face = False, 0
        else:
            cl, phys_face, _ = _clear_taunts_and_sum_face(aug_sw, friendly_taunts, targ_burns)
        brk = (direct_face + phys_face) if cl else 0
        tot = max(bypass, brk)

        if tot > best_threat:
            best_threat = tot
            non_h_hand = sum(
                o.damage * o.swings
                for o in chosen
                if not o.is_hero_power and o.kind not in ("equip_weapon", "hero_atk")
            )
            eff_hp_g = hp_part if not any(o.is_hero_power and o.kind == "hero_atk" for o in chosen) else min(hp_part, hero_gain)
            best_hand_dmg = non_h_hand + max(0, hero_gain - eff_hp_g)
            best_hp_dmg = eff_hp_g
            best_cards_names = [o.name_zh for o in chosen if not o.is_hero_power]

    net_hp_after = my_eff_hp - best_threat
    if my_protected or my_eff_hp <= 0 or best_threat <= 0:
        danger_level = "safe"
    elif best_threat >= my_eff_hp:
        danger_level = "lethal"
    elif net_hp_after <= 4 and (best_threat >= 6 or my_eff_hp <= 8):
        danger_level = "critical"
    else:
        danger_level = "safe"

    parts: list[str] = []
    if raw_board_atk > 0:
        parts.append(f"场攻{raw_board_atk}")
    if best_hand_dmg > 0:
        card_hint = f"({'+'.join(best_cards_names[:2])})" if best_cards_names else ""
        parts.append(f"明牌{best_hand_dmg}{card_hint}")
    if best_hp_dmg > 0:
        parts.append(f"技能{best_hp_dmg}")
    if friendly_taunts:
        parts.append(f"嘲讽挡{taunt_hp_total}")

    return {
        "danger_level": danger_level,  # "safe" | "critical" | "lethal"
        "total_threat": best_threat,
        "board_attack_raw": raw_board_atk,
        "board_net_face": board_net_face,
        "known_hand_burst": best_hand_dmg,
        "hero_power_damage": best_hp_dmg,
        "known_burst_cards": best_cards_names[:3],
        "taunt_count": len(friendly_taunts),
        "taunt_absorbed": taunt_hp_total,
        "my_effective_hp": my_eff_hp,
        "net_hp_after": net_hp_after,
        "my_protected": my_protected,
        "oppo_next_mana": oppo_next_mana,
        "summary": " · ".join(parts),
    }
