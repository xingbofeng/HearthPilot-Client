"""Canonical adapter between real `LogState`/`StrategyState` and `hpc-protocol` models.

Provides:
1. `observation_from_strategy_state(...) -> GameObservation` (with real card texts & legal actions)
2. `game_action_to_proposed_action(action, state) -> ProposedAction` (with `entity_id` drift-proof relocation)
"""

from __future__ import annotations

import itertools
from typing import Any, Optional

from hpc_protocol import (
    CardEntityView,
    CardType,
    ChoiceKind,
    ChoiceOptionView,
    DecisionPhase,
    DecisionSubmission,
    EntityRef,
    GameAction,
    GameFormat,
    GameObservation,
    LegalActionsSource,
    PlayerSideView,
    ProtocolActionError,
)

from hpc_operator.core.adapters.legacy.card_queries import (
    card_name,
    card_text,
    is_old_god_card,
    is_starship_card,
)
from hpc_operator.core.adapters.legacy.recommendation import ordered_board
from hpc_operator.core.application.recommendation_flow import _is_assemble_choice_state
from hpc_operator.core.domain.recommendation import ActionKind, ProposedAction, SlotRef


def _safe_card_name(card_id: str, fallback: str = "") -> str:
    if fallback:
        return str(fallback)
    if not card_id:
        return ""
    try:
        return str(card_name(card_id) or card_id)
    except Exception:
        return card_id


def _safe_card_text(card_id: str) -> str:
    if not card_id:
        return ""
    try:
        return str(card_text(card_id) or "")
    except Exception:
        return ""


def _unwrap_entity(obj: Any) -> Any:
    """Unwrap `BoardEntry` (returned by `ordered_board`) to its underlying `StrategyEntity`."""
    return getattr(obj, "entity", obj)


def _parse_entity_id(val: Any) -> Optional[int]:
    """Normalize `StrategyEntity.entity_id` (`str` like `'16'` or `int` `16`) to `Optional[int]`."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if val > 0 else None
    text = str(val).strip()
    if not text:
        return None
    try:
        parsed = int(text)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _entity_id_of(obj: Any) -> Optional[int]:
    ent = _unwrap_entity(obj)
    return _parse_entity_id(getattr(ent, "entity_id", None))


def _norm_card_type(raw: Any, *, is_location: bool = False) -> CardType:
    if is_location:
        return "LOCATION"
    val = str(raw or "").upper()
    if val in ("MINION", "SPELL", "WEAPON", "LOCATION", "HERO", "HERO_POWER"):
        return val  # type: ignore[return-value]
    return "UNKNOWN"


def _hand_card_view(card: Any, slot: int, *, mana: int, include_card_text: bool) -> CardEntityView:
    card = _unwrap_entity(card)
    cid = str(getattr(card, "card_id", "") or "")
    name = _safe_card_name(cid, str(getattr(card, "name", "") or ""))
    cost = int(getattr(card, "current_cost", getattr(card, "cost", 0)) or 0)
    ctype = _norm_card_type(getattr(card, "cardtype", getattr(card, "card_type", "")))
    text = _safe_card_text(cid) if include_card_text else ""
    return CardEntityView(
        slot=slot,
        entity_id=_entity_id_of(card),
        card_id=cid,
        name_zh=name,
        card_type=ctype,
        cost=cost,
        atk=int(getattr(card, "attack", getattr(card, "atk", 0)) or 0),
        health=int(getattr(card, "health", 0) or 0),
        max_health=int(getattr(card, "max_health", getattr(card, "health", 0)) or 0),
        can_use=(cost <= mana),
        tradeable=bool(getattr(card, "tradeable", False) or ("可交易" in text)),
        forgeable=bool(getattr(card, "forgeable", False) or ("锻造" in text)),
        prepareable=bool(getattr(card, "prepareable", False) or ("预备" in text)),
        is_coin=bool(getattr(card, "is_coin", False) or cid in ("GAME_005", "COIN")),
        is_location=(ctype == "LOCATION"),
        card_text_zh=text,
    )


def _board_entity_view(ent: Any, slot: int, *, include_card_text: bool) -> CardEntityView:
    entry_kind = str(getattr(ent, "kind", "") or "").lower()
    ent = _unwrap_entity(ent)
    cid = str(getattr(ent, "card_id", "") or "")
    name = _safe_card_name(cid, str(getattr(ent, "name", "") or ""))
    is_loc = bool(
        entry_kind == "location"
        or getattr(ent, "is_location", False)
        or str(getattr(ent, "cardtype", "")).upper() == "LOCATION"
    )
    ctype = _norm_card_type(getattr(ent, "cardtype", "MINION"), is_location=is_loc)
    max_hp = int(getattr(ent, "max_health", getattr(ent, "health", 0)) or 0)
    dmg = int(getattr(ent, "damage", 0) or 0)
    durability = getattr(ent, "durability", None) if is_loc else None
    if durability is not None:
        hp = int(durability or 0)
    else:
        hp = int(getattr(ent, "health", max(0, max_hp - dmg)) or 0)
    atk = int(getattr(ent, "attack", getattr(ent, "atk", 0)) or 0)
    dormant = int(getattr(ent, "dormant", 0) or 0)
    frozen = bool(getattr(ent, "frozen", False))
    cant_atk = bool(getattr(ent, "cant_attack", False))
    can_minion = bool(getattr(ent, "can_attack_minion", not getattr(ent, "exhausted", False)))
    can_face = bool(getattr(ent, "can_beat_face", can_minion))
    can_attack = (not is_loc) and atk > 0 and not frozen and not dormant and not cant_atk and (can_minion or can_face)
    rush_only = can_attack and can_minion and not can_face
    cooldown = int(
        getattr(
            ent,
            "action_cooldown",
            getattr(ent, "location_cooldown", getattr(ent, "cooldown", 0)),
        )
        or 0
    )
    can_activate = getattr(ent, "can_activate", None)
    if is_loc and can_activate is not None:
        can_use = bool(can_activate) and not dormant
    else:
        can_use = is_loc and cooldown <= 0 and not bool(getattr(ent, "exhausted", False)) and not dormant
    return CardEntityView(
        slot=slot,
        entity_id=_entity_id_of(ent),
        card_id=cid,
        name_zh=name,
        card_type=ctype,
        cost=int(getattr(ent, "current_cost", getattr(ent, "cost", 0)) or 0),
        atk=atk,
        health=hp,
        max_health=max_hp or hp,
        can_attack=can_attack,
        can_use=can_use,
        rush_only=rush_only,
        taunt=bool(getattr(ent, "taunt", False)),
        divine_shield=bool(getattr(ent, "divine_shield", False)),
        stealth=bool(getattr(ent, "stealth", False)),
        immune=bool(getattr(ent, "immune", False)),
        frozen=frozen,
        poisonous=bool(getattr(ent, "poisonous", False)),
        lifesteal=bool(getattr(ent, "lifesteal", False) or getattr(ent, "life_steal", False)),
        windfury=bool(getattr(ent, "windfury", False)),
        reborn=bool(getattr(ent, "reborn", False)),
        deathrattle=bool(getattr(ent, "deathrattle", False)),
        spell_power=int(getattr(ent, "spell_power", 0) or 0),
        dormant=dormant,
        cooldown=cooldown,
        is_location=is_loc,
        is_titan=bool(getattr(ent, "is_titan", False)),
        card_text_zh=_safe_card_text(cid) if include_card_text else "",
    )


def _hero_view(hero: Any, *, is_own: bool) -> CardEntityView:
    hero = _unwrap_entity(hero)
    if hero is None:
        return CardEntityView(card_type="HERO", health=30, max_health=30)
    cid = str(getattr(hero, "card_id", "") or "")
    max_hp = int(getattr(hero, "max_health", 30) or 30)
    armor = int(getattr(hero, "armor", 0) or 0)
    has_dmg = hasattr(hero, "damage")
    dmg = int(getattr(hero, "damage", 0) or 0) if has_dmg else 0
    if has_dmg and dmg > 0:
        hp = max(0, max_hp - dmg)
    elif hasattr(hero, "health"):
        raw_hp = int(getattr(hero, "health", max_hp) or 0)
        # StrategyHero.health returns max_health + armor - damage; strip armor so CardEntityView.health is HP only.
        hp = max(0, raw_hp - armor) if (armor > 0 and has_dmg and raw_hp > max_hp) else raw_hp
    else:
        hp = max_hp
    atk = int(getattr(hero, "attack", getattr(hero, "atk", 0)) or 0)
    frozen = bool(getattr(hero, "frozen", False))
    exhausted = bool(getattr(hero, "exhausted", True))
    cant_attack = bool(getattr(hero, "cant_attack", False))
    hero_can_attack = getattr(hero, "can_attack", None)
    if is_own and hero_can_attack is not None and not callable(hero_can_attack):
        can_attack = bool(hero_can_attack)
    else:
        can_attack = is_own and atk > 0 and not frozen and not exhausted and not cant_attack
    return CardEntityView(
        slot=0,
        entity_id=_entity_id_of(hero),
        card_id=cid,
        name_zh=_safe_card_name(cid, str(getattr(hero, "name", "") or "")),
        card_type="HERO",
        atk=atk,
        health=hp,
        max_health=max_hp,
        armor=armor,
        can_attack=can_attack,
        frozen=frozen,
        immune=bool(getattr(hero, "immune", False)),
        stealth=bool(getattr(hero, "stealth", False)),
    )


def _weapon_view(weapon: Any, *, include_card_text: bool) -> Optional[CardEntityView]:
    weapon = _unwrap_entity(weapon)
    if weapon is None:
        return None
    cid = str(getattr(weapon, "card_id", "") or "")
    durability = int(getattr(weapon, "durability", getattr(weapon, "max_health", 0)) or 0)
    dmg = int(getattr(weapon, "damage", 0) or 0)
    hp = int(getattr(weapon, "health", max(0, durability - dmg)) or 0)
    return CardEntityView(
        slot=0,
        entity_id=_entity_id_of(weapon),
        card_id=cid,
        name_zh=_safe_card_name(cid, str(getattr(weapon, "name", "") or "")),
        card_type="WEAPON",
        cost=int(getattr(weapon, "current_cost", getattr(weapon, "cost", 0)) or 0),
        atk=int(getattr(weapon, "attack", getattr(weapon, "atk", 0)) or 0),
        health=hp,
        max_health=durability or hp,
        windfury=bool(getattr(weapon, "windfury", False)),
        card_text_zh=_safe_card_text(cid) if include_card_text else "",
    )


def _hero_power_view(
    hp_raw: Any,
    *,
    avail_mana: int,
    is_own: bool,
    include_card_text: bool,
) -> Optional[CardEntityView]:
    hp_raw = _unwrap_entity(hp_raw)
    if hp_raw is None:
        return None
    hp_cid = str(getattr(hp_raw, "card_id", "") or "")
    hp_cost = int(getattr(hp_raw, "current_cost", getattr(hp_raw, "cost", 2)) or 2)
    return CardEntityView(
        slot=0,
        entity_id=_entity_id_of(hp_raw),
        card_id=hp_cid,
        name_zh=_safe_card_name(hp_cid, str(getattr(hp_raw, "name", "") or "英雄技能")),
        card_type="HERO_POWER",
        cost=hp_cost,
        can_use=(is_own and not bool(getattr(hp_raw, "exhausted", False)) and hp_cost <= avail_mana),
        card_text_zh=_safe_card_text(hp_cid) if include_card_text else "",
    )


def _resolve_game_format(state: Any) -> GameFormat:
    gtype = str(getattr(state, "game_type", "") or "").upper()
    ftype = str(getattr(state, "format_type", "") or "").upper()
    if "ARENA" in gtype:
        return "ARENA"
    if "WILD" in ftype:
        return "WILD"
    if "TWIST" in ftype or "CLASSIC" in ftype:
        return "TWIST"
    if "STANDARD" in ftype:
        return "STANDARD"
    return "STANDARD"


def _is_old_god_skill_choices(
    source_card_id: str,
    choice_options: list[ChoiceOptionView],
) -> bool:
    if source_card_id and is_old_god_card(source_card_id):
        return True
    if not choice_options:
        return False
    cids = [str(c.card_id or "") for c in choice_options if c.card_id]
    if not cids:
        return False
    old_god_prefixes = ("BE_013t", "BE_009t", "BE_015t", "BE_017t")
    return all(cid.startswith(old_god_prefixes) for cid in cids)


def _enumerate_mulligan_actions(obs: GameObservation) -> tuple[GameAction, ...]:
    hand = obs.me.hand if obs.me else ()
    all_slots = tuple(c.slot for c in hand)
    by_slot = {c.slot: c for c in hand}
    replaceable = [c.slot for c in hand if not c.is_coin][:5]
    out: list[GameAction] = []
    for r in range(len(replaceable) + 1):
        for comb in itertools.combinations(replaceable, r):
            rep_tuple = tuple(comb)
            rep_set = set(rep_tuple)
            keep_tuple = tuple(s for s in all_slots if s not in rep_set)
            if not rep_tuple:
                lbl = "换牌: 全部保留"
            else:
                names = [
                    by_slot[s].name_zh or by_slot[s].card_id or f"#{s + 1}"
                    for s in rep_tuple
                ]
                lbl = f"换牌: 替换 [{', '.join(names)}]"
            out.append(
                GameAction.keep_mulligan(
                    keep_tuple,
                    replace_slots=rep_tuple,
                    label=lbl,
                )
            )
    return tuple(out)


def _has_authoritative_power_options(power_options: Any) -> bool:
    if not isinstance(power_options, dict) or not power_options:
        return False
    return any(
        isinstance(v, dict) and bool(v.get("option_type"))
        for v in power_options.values()
    )


def _build_entity_lookup(
    obs: GameObservation,
) -> dict[int, tuple[EntityRef, CardEntityView]]:
    lookup: dict[int, tuple[EntityRef, CardEntityView]] = {}
    me = obs.me
    opp = obs.opponent
    if me is not None:
        if me.hero.entity_id is not None:
            lookup[int(me.hero.entity_id)] = (
                EntityRef(
                    zone="OWN_HERO",
                    slot=0,
                    entity_id=me.hero.entity_id,
                    card_id=me.hero.card_id,
                    name=me.hero.name_zh or "己方英雄",
                ),
                me.hero,
            )
        if me.hero_power is not None and me.hero_power.entity_id is not None:
            lookup[int(me.hero_power.entity_id)] = (
                EntityRef(
                    zone="OWN_HERO_POWER",
                    slot=0,
                    entity_id=me.hero_power.entity_id,
                    card_id=me.hero_power.card_id,
                    name=me.hero_power.name_zh or "英雄技能",
                ),
                me.hero_power,
            )
        for c in me.hand:
            if c.entity_id is not None:
                lookup[int(c.entity_id)] = (
                    EntityRef(
                        zone="HAND",
                        slot=c.slot,
                        entity_id=c.entity_id,
                        card_id=c.card_id,
                        name=c.name_zh,
                    ),
                    c,
                )
        for m in me.board:
            if m.entity_id is not None:
                lookup[int(m.entity_id)] = (
                    EntityRef(
                        zone="OWN_BOARD",
                        slot=m.slot,
                        entity_id=m.entity_id,
                        card_id=m.card_id,
                        name=m.name_zh,
                    ),
                    m,
                )
    if opp is not None:
        if opp.hero.entity_id is not None:
            lookup[int(opp.hero.entity_id)] = (
                EntityRef(
                    zone="ENEMY_HERO",
                    slot=0,
                    entity_id=opp.hero.entity_id,
                    card_id=opp.hero.card_id,
                    name=opp.hero.name_zh or "敌方英雄",
                ),
                opp.hero,
            )
        for em in opp.board:
            if em.entity_id is not None:
                lookup[int(em.entity_id)] = (
                    EntityRef(
                        zone="ENEMY_BOARD",
                        slot=em.slot,
                        entity_id=em.entity_id,
                        card_id=em.card_id,
                        name=em.name_zh,
                    ),
                    em,
                )
    return lookup


def _playable_target_refs(
    targets_map: Any,
    lookup: dict[int, tuple[EntityRef, CardEntityView]],
) -> list[EntityRef]:
    if not isinstance(targets_map, dict) or not targets_map:
        return []
    refs: list[EntityRef] = []
    for idx in sorted(targets_map.keys()):
        t_info = targets_map[idx]
        if not isinstance(t_info, dict):
            continue
        err = str(t_info.get("error") or "").strip().upper()
        if err not in ("", "NONE"):
            continue
        t_eid = _parse_entity_id(t_info.get("entity_id"))
        if t_eid is None:
            continue
        hit = lookup.get(t_eid)
        if hit is not None:
            refs.append(hit[0])
    return refs


def _enumerate_from_power_options(
    obs: GameObservation,
    power_options: dict[str, Any],
) -> tuple[GameAction, ...]:
    me = obs.me
    opp = obs.opponent
    if me is None or opp is None:
        return (GameAction.end_turn(),)

    lookup = _build_entity_lookup(obs)
    board_full = len(me.board) >= 7
    actions: list[GameAction] = []
    seen_dicts: set[str] = set()

    def _emit(act: GameAction) -> None:
        sig = repr((
            act.type,
            act.source,
            act.target,
            act.board_position,
            act.choose_one_index,
            act.choice_slot,
            act.choice_card_id,
        ))
        if sig not in seen_dicts:
            seen_dicts.add(sig)
            actions.append(act)

    def _deck_action_for_hand(src_ref: EntityRef, card: CardEntityView) -> Optional[GameAction]:
        if card.prepareable and me.mana >= card.cost:
            return GameAction(
                type="PREPARE_CARD",
                source=src_ref,
                label=f"预备 {card.name_zh or card.card_id}",
            )
        if card.forgeable and me.mana >= 2:
            return GameAction(
                type="FORGE_CARD",
                source=src_ref,
                label=f"锻造 {card.name_zh or card.card_id}",
            )
        if card.tradeable and me.mana >= 1 and me.deck_count > 0:
            return GameAction(
                type="TRADE_CARD",
                source=src_ref,
                label=f"交易 {card.name_zh or card.card_id}",
            )
        return None

    for raw_eid, opt_root in power_options.items():
        if not isinstance(opt_root, dict):
            continue
        eid = _parse_entity_id(raw_eid)
        if eid is None or eid not in lookup:
            continue
        src_ref, src_view = lookup[eid]
        raw_records = opt_root.get("option_records") or [opt_root]
        playable_records = [
            rec
            for rec in raw_records
            if isinstance(rec, dict)
            and str(rec.get("error") or "").strip().upper() in ("", "NONE")
        ]
        if not playable_records:
            continue

        if src_ref.zone == "HAND":
            can_play_normally = not (
                src_view.cost > me.mana
                or (src_view.card_type in ("MINION", "LOCATION") and board_full)
            )
            deck_act = _deck_action_for_hand(src_ref, src_view)
            if len(playable_records) >= 2 and deck_act is not None:
                _emit(deck_act)
            elif len(playable_records) == 1 and not can_play_normally and deck_act is not None:
                # Only the Trade / Forge secondary option was playable (e.g. 6-cost Tradeable at 2 mana)
                _emit(deck_act)
                continue

            play_rec = playable_records[0]
            pos = len(me.board) if src_view.card_type in ("MINION", "LOCATION") else None
            choices_map = play_rec.get("choices") or {}
            if isinstance(choices_map, dict) and choices_map:
                for sub_idx in sorted(choices_map.keys()):
                    sub_info = choices_map[sub_idx]
                    if not isinstance(sub_info, dict):
                        continue
                    sub_err = str(sub_info.get("error") or "").strip().upper()
                    if sub_err not in ("", "NONE"):
                        continue
                    sub_cid = str(sub_info.get("card_id") or "")
                    sub_name = _safe_card_name(sub_cid, str(sub_info.get("name") or ""))
                    sub_targets = _playable_target_refs(sub_info.get("targets"), lookup)
                    sub_tag = f"[{sub_name or sub_cid}]" if (sub_name or sub_cid) else f"[#{int(sub_idx) + 1}]"
                    if sub_targets:
                        for tgt_ref in sub_targets:
                            _emit(
                                GameAction.play_card(
                                    src_view.slot,
                                    entity_id=src_view.entity_id,
                                    card_id=src_view.card_id,
                                    name=src_view.name_zh,
                                    target=tgt_ref,
                                    board_position=pos,
                                    choose_one_index=int(sub_idx),
                                    choice_card_id=sub_cid,
                                    label=f"打出 {src_view.name_zh or src_view.card_id}{sub_tag} -> {tgt_ref.name or tgt_ref.card_id}",
                                )
                            )
                    elif not isinstance(sub_info.get("targets"), dict) or not sub_info.get("targets"):
                        _emit(
                            GameAction.play_card(
                                src_view.slot,
                                entity_id=src_view.entity_id,
                                card_id=src_view.card_id,
                                name=src_view.name_zh,
                                board_position=pos,
                                choose_one_index=int(sub_idx),
                                choice_card_id=sub_cid,
                                label=f"打出 {src_view.name_zh or src_view.card_id}{sub_tag}",
                            )
                        )
            else:
                raw_targets = play_rec.get("targets")
                opt_targets = _playable_target_refs(raw_targets, lookup)
                if opt_targets:
                    for tgt_ref in opt_targets:
                        _emit(
                            GameAction.play_card(
                                src_view.slot,
                                entity_id=src_view.entity_id,
                                card_id=src_view.card_id,
                                name=src_view.name_zh,
                                target=tgt_ref,
                                board_position=pos,
                                label=f"打出 {src_view.name_zh or src_view.card_id} -> {tgt_ref.name or tgt_ref.card_id}",
                            )
                        )
                elif not isinstance(raw_targets, dict) or not raw_targets:
                    _emit(
                        GameAction.play_card(
                            src_view.slot,
                            entity_id=src_view.entity_id,
                            card_id=src_view.card_id,
                            name=src_view.name_zh,
                            board_position=pos,
                            label=f"打出 {src_view.name_zh or src_view.card_id}",
                        )
                    )

        elif src_ref.zone == "OWN_BOARD":
            for rec in playable_records:
                choices_map = rec.get("choices") or {}
                raw_targets = rec.get("targets")
                opt_targets = _playable_target_refs(raw_targets, lookup)
                if isinstance(choices_map, dict) and choices_map:
                    # Old God / Titan / Choose-skill minion abilities: MUST identify by sub-ability `card_id`!
                    for sub_idx in sorted(choices_map.keys()):
                        sub_info = choices_map[sub_idx]
                        if not isinstance(sub_info, dict):
                            continue
                        sub_err = str(sub_info.get("error") or "").strip().upper()
                        if sub_err not in ("", "NONE"):
                            continue
                        sub_cid = str(sub_info.get("card_id") or "")
                        sub_name = _safe_card_name(sub_cid, str(sub_info.get("name") or ""))
                        raw_sub_targets = sub_info.get("targets")
                        sub_targets = _playable_target_refs(raw_sub_targets, lookup)
                        if sub_targets:
                            for tgt_ref in sub_targets:
                                _emit(
                                    GameAction.activate_object(
                                        src_ref,
                                        choice_card_id=sub_cid,
                                        choose_one_index=int(sub_idx),
                                        target=tgt_ref,
                                        label=f"激活 {src_view.name_zh or src_view.card_id}[{sub_name or sub_cid}] -> {tgt_ref.name or tgt_ref.card_id}",
                                    )
                                )
                        elif not isinstance(raw_sub_targets, dict) or not raw_sub_targets:
                            _emit(
                                GameAction.activate_object(
                                    src_ref,
                                    choice_card_id=sub_cid,
                                    choose_one_index=int(sub_idx),
                                    label=f"激活 {src_view.name_zh or src_view.card_id}[{sub_name or sub_cid}]",
                                )
                            )
                elif src_view.is_location:
                    if opt_targets:
                        for tgt_ref in opt_targets:
                            _emit(
                                GameAction.activate_object(
                                    src_ref,
                                    target=tgt_ref,
                                    label=f"激活地标 {src_view.name_zh or src_view.card_id} -> {tgt_ref.name or tgt_ref.card_id}",
                                )
                            )
                    elif not isinstance(raw_targets, dict) or not raw_targets:
                        _emit(
                            GameAction.activate_object(
                                src_ref,
                                label=f"激活地标 {src_view.name_zh or src_view.card_id}",
                            )
                        )
                elif is_starship_card(src_view.card_id) and (not isinstance(raw_targets, dict) or not raw_targets):
                    _emit(
                        GameAction.launch_starship(
                            src_ref,
                            label=f"发射星舰 {src_view.name_zh or src_view.card_id}",
                        )
                    )
                else:
                    for tgt_ref in opt_targets:
                        if tgt_ref.zone in ("ENEMY_BOARD", "ENEMY_HERO"):
                            _emit(
                                GameAction.attack(
                                    src_ref,
                                    tgt_ref,
                                    label=f"{src_view.name_zh or src_view.card_id} -> {tgt_ref.name or tgt_ref.card_id}",
                                )
                            )

        elif src_ref.zone == "OWN_HERO":
            for rec in playable_records:
                for tgt_ref in _playable_target_refs(rec.get("targets"), lookup):
                    if tgt_ref.zone in ("ENEMY_BOARD", "ENEMY_HERO"):
                        _emit(
                            GameAction.attack(
                                src_ref,
                                tgt_ref,
                                label=f"己方英雄 -> {tgt_ref.name or tgt_ref.card_id}",
                            )
                        )

        elif src_ref.zone == "OWN_HERO_POWER":
            for rec in playable_records:
                choices_map = rec.get("choices") or {}
                raw_targets = rec.get("targets")
                opt_targets = _playable_target_refs(raw_targets, lookup)
                if isinstance(choices_map, dict) and choices_map:
                    for sub_idx in sorted(choices_map.keys()):
                        sub_info = choices_map[sub_idx]
                        if not isinstance(sub_info, dict):
                            continue
                        if str(sub_info.get("error") or "").strip().upper() not in ("", "NONE"):
                            continue
                        sub_cid = str(sub_info.get("card_id") or "")
                        sub_name = _safe_card_name(sub_cid, str(sub_info.get("name") or ""))
                        sub_targets = _playable_target_refs(sub_info.get("targets"), lookup)
                        if sub_targets:
                            for tgt_ref in sub_targets:
                                _emit(
                                    GameAction.use_hero_power(
                                        source=src_ref,
                                        target=tgt_ref,
                                        choose_one_index=int(sub_idx),
                                        choice_card_id=sub_cid,
                                        label=f"英雄技能[{sub_name or sub_cid}] -> {tgt_ref.name or tgt_ref.card_id}",
                                    )
                                )
                        else:
                            _emit(
                                GameAction.use_hero_power(
                                    source=src_ref,
                                    choose_one_index=int(sub_idx),
                                    choice_card_id=sub_cid,
                                    label=f"英雄技能[{sub_name or sub_cid}]",
                                )
                            )
                elif opt_targets:
                    for tgt_ref in opt_targets:
                        _emit(
                            GameAction.use_hero_power(
                                source=src_ref,
                                target=tgt_ref,
                                label=f"英雄技能 -> {tgt_ref.name or tgt_ref.card_id}",
                            )
                        )
                elif not isinstance(raw_targets, dict) or not raw_targets:
                    _emit(
                        GameAction.use_hero_power(
                            source=src_ref,
                            label=f"英雄技能 {src_view.name_zh or ''}".strip(),
                        )
                    )

    _emit(GameAction.end_turn())
    return tuple(actions)


def enumerate_legal_actions(obs: GameObservation) -> tuple[GameAction, ...]:
    """Enumerate standard pixel-free legal actions for `obs`."""
    if obs.phase == "GAME_OVER" or not obs.is_my_turn:
        return ()

    if obs.phase == "MULLIGAN":
        return _enumerate_mulligan_actions(obs)

    if obs.phase == "TIMELINE":
        return (
            GameAction(type="TIMELINE_DECISION", keep_timeline=True, label="时光回溯: 保留"),
            GameAction(type="TIMELINE_DECISION", keep_timeline=False, label="时光回溯: 重来"),
        )

    if obs.phase == "CHOICE" and obs.choice_options:
        return tuple(
            GameAction.choose_option(
                opt.slot,
                choice_card_id=opt.card_id,
                target=opt.target_ref,
                label=f"选择 {opt.name_zh or opt.card_id or ('#' + str(opt.slot + 1))}",
            )
            for opt in obs.choice_options
        )

    me = obs.me
    opp = obs.opponent
    if me is None or opp is None:
        return (GameAction.end_turn(),)

    actions: list[GameAction] = []
    board_full = len(me.board) >= 7
    taunts = [m for m in opp.board if m.taunt and not m.stealth and not m.dormant and not m.immune]
    atk_minions = taunts if taunts else [m for m in opp.board if not m.stealth and not m.dormant and not m.immune]

    # 1. Hand cards
    for card in me.hand:
        src = EntityRef(zone="HAND", slot=card.slot, entity_id=card.entity_id, card_id=card.card_id, name=card.name_zh)
        if card.tradeable and me.mana >= 1 and me.deck_count > 0:
            actions.append(GameAction(type="TRADE_CARD", source=src, label=f"交易 {card.name_zh or card.card_id}"))
        if card.forgeable and me.mana >= 2:
            actions.append(GameAction(type="FORGE_CARD", source=src, label=f"锻造 {card.name_zh or card.card_id}"))
        if card.prepareable and me.mana >= card.cost:
            actions.append(GameAction(type="PREPARE_CARD", source=src, label=f"预备 {card.name_zh or card.card_id}"))
        if card.cost > me.mana:
            continue
        if card.card_type in ("MINION", "LOCATION") and board_full:
            continue
        if card.card_type == "SPELL":
            actions.append(
                GameAction.play_card(
                    card.slot,
                    entity_id=card.entity_id,
                    card_id=card.card_id,
                    name=card.name_zh,
                    label=f"打出 {card.name_zh or card.card_id}",
                )
            )
            if not opp.hero.immune:
                actions.append(
                    GameAction.play_card(
                        card.slot,
                        entity_id=card.entity_id,
                        card_id=card.card_id,
                        name=card.name_zh,
                        target=EntityRef(zone="ENEMY_HERO", slot=0, entity_id=opp.hero.entity_id, name="敌方英雄"),
                        label=f"打出 {card.name_zh or card.card_id} -> 敌方英雄",
                    )
                )
            for em in opp.board:
                if em.stealth or em.dormant or em.immune:
                    continue
                actions.append(
                    GameAction.play_card(
                        card.slot,
                        entity_id=card.entity_id,
                        card_id=card.card_id,
                        name=card.name_zh,
                        target=EntityRef(zone="ENEMY_BOARD", slot=em.slot, entity_id=em.entity_id, card_id=em.card_id, name=em.name_zh),
                        label=f"打出 {card.name_zh or card.card_id} -> {em.name_zh or em.card_id}",
                    )
                )
        else:
            pos = len(me.board) if card.card_type in ("MINION", "LOCATION") else None
            actions.append(
                GameAction.play_card(
                    card.slot,
                    entity_id=card.entity_id,
                    card_id=card.card_id,
                    name=card.name_zh,
                    board_position=pos,
                    label=f"打出 {card.name_zh or card.card_id}",
                )
            )

    # 2. Board locations / attacks
    for m in me.board:
        src = EntityRef(zone="OWN_BOARD", slot=m.slot, entity_id=m.entity_id, card_id=m.card_id, name=m.name_zh)
        if m.is_location and m.can_use:
            actions.append(GameAction(type="ACTIVATE_OBJECT", source=src, label=f"激活地标 {m.name_zh or m.card_id}"))
        if not m.can_attack:
            continue
        if not taunts and not m.rush_only and not opp.hero.immune:
            actions.append(
                GameAction.attack(
                    src,
                    EntityRef(zone="ENEMY_HERO", slot=0, entity_id=opp.hero.entity_id, name="敌方英雄"),
                    label=f"{m.name_zh or m.card_id} -> 敌方英雄",
                )
            )
        for em in atk_minions:
            actions.append(
                GameAction.attack(
                    src,
                    EntityRef(zone="ENEMY_BOARD", slot=em.slot, entity_id=em.entity_id, card_id=em.card_id, name=em.name_zh),
                    label=f"{m.name_zh or m.card_id} -> {em.name_zh or em.card_id}",
                )
            )

    # 3. Hero attack
    if me.hero.can_attack:
        hsrc = EntityRef(zone="OWN_HERO", slot=0, entity_id=me.hero.entity_id, name=me.hero.name_zh or "己方英雄")
        if not taunts and not opp.hero.immune:
            actions.append(
                GameAction.attack(
                    hsrc,
                    EntityRef(zone="ENEMY_HERO", slot=0, entity_id=opp.hero.entity_id, name="敌方英雄"),
                    label="己方英雄 -> 敌方英雄",
                )
            )
        for em in atk_minions:
            actions.append(
                GameAction.attack(
                    hsrc,
                    EntityRef(zone="ENEMY_BOARD", slot=em.slot, entity_id=em.entity_id, card_id=em.card_id, name=em.name_zh),
                    label=f"己方英雄 -> {em.name_zh or em.card_id}",
                )
            )

    # 4. Hero power
    if me.hero_power is not None and me.hero_power.can_use and me.hero_power.cost <= me.mana:
        hp_ref = EntityRef(
            zone="OWN_HERO_POWER",
            slot=0,
            entity_id=me.hero_power.entity_id,
            card_id=me.hero_power.card_id,
            name=me.hero_power.name_zh or "英雄技能",
        )
        actions.append(GameAction.use_hero_power(source=hp_ref, label=f"英雄技能 {me.hero_power.name_zh or ''}"))
        if not opp.hero.immune:
            actions.append(
                GameAction.use_hero_power(
                    source=hp_ref,
                    target=EntityRef(zone="ENEMY_HERO", slot=0, entity_id=opp.hero.entity_id, name="敌方英雄"),
                    label="英雄技能 -> 敌方英雄",
                )
            )

    actions.append(GameAction.end_turn())
    return tuple(actions)


def observation_from_strategy_state(
    state: Any,
    *,
    match_id: str = "",
    deck_name: str = "",
    deck_code: str = "",
    rope_remaining_sec: Optional[float] = None,
    rope_burning: bool = False,
    include_card_text: bool = True,
) -> GameObservation:
    """Convert live `StrategyState` into a canonical `GameObservation`."""
    step = str(getattr(state, "game_step", "MAIN_ACTION") or "MAIN_ACTION").upper()
    is_end = bool(getattr(state, "is_end", False))
    is_my_turn = bool(getattr(state, "is_my_turn", True))

    phase: DecisionPhase = "MAIN_ACTION"
    choice_kind: Optional[ChoiceKind] = None
    choice_options: list[ChoiceOptionView] = []

    if is_end:
        phase = "GAME_OVER"
    elif step == "BEGIN_MULLIGAN":
        phase = "MULLIGAN"
        choice_kind = "MULLIGAN"
    else:
        raw_choices = getattr(state, "general_choice_entities", None) or getattr(state, "discover_choices", None) or ()
        choice_cards_map = getattr(state, "general_choice_cards", None) or {}
        choice_eids_map = getattr(state, "general_choice_entity_ids", None) or {}
        disc_count = getattr(state, "discover_choice_count", None)
        if raw_choices or choice_cards_map or (disc_count and int(disc_count) > 0):
            phase = "CHOICE"
            choice_kind = "DISCOVER"
            if isinstance(choice_cards_map, dict) and set(choice_cards_map.values()) == {"TIME_000ta", "TIME_000tb"}:
                choice_kind = "REWIND"
            elif _is_assemble_choice_state(state):
                choice_kind = "ASSEMBLE"
            if raw_choices:
                for idx, ch in enumerate(raw_choices):
                    cid = str(getattr(ch, "card_id", "") or "")
                    choice_options.append(
                        ChoiceOptionView(
                            slot=idx,
                            entity_id=_entity_id_of(ch),
                            card_id=cid,
                            name_zh=_safe_card_name(cid, str(getattr(ch, "name", "") or "")),
                            card_text_zh=_safe_card_text(cid) if include_card_text else "",
                        )
                    )
            elif isinstance(choice_cards_map, dict) and choice_cards_map:
                norm_cards: dict[int, str] = {}
                for k, v in choice_cards_map.items():
                    try:
                        norm_cards[int(k)] = str(v or "")
                    except (TypeError, ValueError):
                        continue
                norm_eids: dict[int, Optional[int]] = {}
                if isinstance(choice_eids_map, dict):
                    for k, v in choice_eids_map.items():
                        try:
                            norm_eids[int(k)] = _parse_entity_id(v)
                        except (TypeError, ValueError):
                            continue
                count = max(int(disc_count or 0), len(norm_cards))
                for idx in range(count):
                    cid = norm_cards.get(idx, "")
                    choice_options.append(
                        ChoiceOptionView(
                            slot=idx,
                            entity_id=norm_eids.get(idx),
                            card_id=cid,
                            name_zh=_safe_card_name(cid),
                            card_text_zh=_safe_card_text(cid) if include_card_text else "",
                        )
                    )
            elif disc_count:
                for idx in range(int(disc_count)):
                    choice_options.append(ChoiceOptionView(slot=idx))
            if choice_kind == "DISCOVER":
                source_cid = str(getattr(state, "general_choice_source_card_id", "") or "")
                if _is_old_god_skill_choices(source_cid, choice_options):
                    choice_kind = "OLD_GOD"

    total_mana = int(getattr(state, "my_total_mana", 0) or 0)
    used_mana = int(getattr(state, "my_used_mana", 0) or 0)
    temp_mana = int(getattr(state, "my_temp_mana", 0) or 0)
    avail_mana = int(getattr(state, "my_last_mana", max(0, total_mana - used_mana + temp_mana)) or 0)

    my_hand_raw = list(getattr(state, "my_hand_cards", ()) or ())
    my_hand = tuple(
        _hand_card_view(c, idx, mana=avail_mana, include_card_text=include_card_text)
        for idx, c in enumerate(my_hand_raw)
    )

    my_board_raw = ordered_board(state, "friendly")
    my_board = tuple(
        _board_entity_view(ent, idx, include_card_text=include_card_text)
        for idx, ent in enumerate(my_board_raw)
    )

    opp_board_raw = ordered_board(state, "enemy")
    opp_board = tuple(
        _board_entity_view(ent, idx, include_card_text=include_card_text)
        for idx, ent in enumerate(opp_board_raw)
    )

    my_hp_view = _hero_power_view(
        getattr(state, "my_hero_power", None),
        avail_mana=avail_mana,
        is_own=True,
        include_card_text=include_card_text,
    )
    opp_hp_view = _hero_power_view(
        getattr(state, "oppo_hero_power", None),
        avail_mana=0,
        is_own=False,
        include_card_text=include_card_text,
    )
    my_weapon_view = _weapon_view(
        getattr(state, "my_weapon", None),
        include_card_text=include_card_text,
    )
    opp_weapon_view = _weapon_view(
        getattr(state, "oppo_weapon", None),
        include_card_text=include_card_text,
    )

    my_secrets_raw = list(getattr(state, "my_secrets", ()) or ())
    my_secret_ids = tuple(
        str(getattr(s, "card_id", s) or "") for s in my_secrets_raw if getattr(s, "card_id", s)
    )
    oppo_secrets_raw = list(getattr(state, "oppo_secrets", ()) or ())
    oppo_secret_count = int(getattr(state, "oppo_secret_num", len(oppo_secrets_raw)) or 0)

    my_hero = getattr(state, "my_hero", None)
    opp_hero = getattr(state, "oppo_hero", None)
    me_side = PlayerSideView(
        player_id=int(getattr(state, "my_player_id", 1) or 1),
        hero_class=str(getattr(my_hero, "hero_class", "UNKNOWN") or "UNKNOWN"),
        hero=_hero_view(my_hero, is_own=True),
        hero_power=my_hp_view,
        weapon=my_weapon_view,
        mana=avail_mana,
        max_mana=total_mana,
        hand=my_hand,
        hand_count=len(my_hand),
        board=my_board,
        deck_count=int(getattr(state, "my_deck_card_num", 20) or 0),
        secret_count=len(my_secret_ids),
        secrets=my_secret_ids,
    )
    opp_side = PlayerSideView(
        player_id=int(getattr(state, "oppo_player_id", 2) or 2),
        hero_class=str(getattr(opp_hero, "hero_class", "UNKNOWN") or "UNKNOWN"),
        hero=_hero_view(opp_hero, is_own=False),
        hero_power=opp_hp_view,
        weapon=opp_weapon_view,
        hand=(),
        hand_count=int(getattr(state, "oppo_hand_card_num", 0) or 0),
        board=opp_board,
        deck_count=int(getattr(state, "oppo_deck_card_num", 20) or 0),
        secret_count=oppo_secret_count,
    )

    blocked_raw = set(getattr(state, "blocked_action_keys", ()) or ())
    blocked_tuples = tuple(
        tuple(str(part) for part in key)
        for key in sorted(blocked_raw, key=lambda item: tuple(str(x) for x in item))
    )
    obs_meta: dict[str, Any] = {"legacy_strategy_state": state}
    if blocked_tuples:
        obs_meta["blocked_action_keys"] = [list(k) for k in blocked_tuples]

    gen = int(getattr(state, "game_generation", 0) or 0)
    rev = int(getattr(state, "log_revision", 0) or 0)
    turn_val = int(getattr(state, "game_num_turns_in_play", 1) or 1)
    choice_seq = int(getattr(state, "general_choice_seq", 0) or 0)
    eff_match_id = match_id or f"gen-{gen}"
    if phase == "MULLIGAN":
        hand_sig = ",".join(
            f"{c.entity_id if c.entity_id is not None else c.slot}:{c.card_id}"
            for c in my_hand
        )
        fingerprint = f"g{gen}:MULLIGAN:{hand_sig}"
    else:
        fingerprint = f"g{gen}:t{turn_val}:r{rev}:c{choice_seq}:{phase}"

    power_opts = getattr(state, "power_options", None)
    use_power_opts = (
        phase == "MAIN_ACTION"
        and is_my_turn
        and _has_authoritative_power_options(power_opts)
    )
    legal_source: LegalActionsSource = "power_options" if use_power_opts else "heuristic"

    obs = GameObservation(
        state_fingerprint=fingerprint,
        match_id=eff_match_id,
        log_revision=rev,
        choice_seq=choice_seq,
        game_format=_resolve_game_format(state),
        phase=phase,
        turn=turn_val,
        is_my_turn=is_my_turn,
        rope_remaining_sec=rope_remaining_sec,
        rope_burning=rope_burning,
        deck_name=deck_name,
        deck_code=deck_code,
        me=me_side,
        opponent=opp_side,
        choice_kind=choice_kind,
        choice_options=tuple(choice_options),
        legal_actions_source=legal_source,
        blocked_action_keys=blocked_tuples,
        metadata=obs_meta,
    )
    if use_power_opts and isinstance(power_opts, dict):
        legal = _enumerate_from_power_options(obs, power_opts)
    else:
        legal = enumerate_legal_actions(obs)
        # Even in heuristic mode, filter out specific entities explicitly marked unplayable in partial mocks
        if isinstance(power_opts, dict) and power_opts and legal:
            unplayable_eids = {
                _parse_entity_id(k)
                for k, v in power_opts.items()
                if isinstance(v, dict)
                and str(v.get("error") or "").strip().upper() not in ("", "NONE")
            } - {None}
            if unplayable_eids:
                legal = tuple(
                    act
                    for act in legal
                    if act.type in ("END_TURN", "CONCEDE", "KEEP_MULLIGAN")
                    or act.source is None
                    or act.source.entity_id not in unplayable_eids
                )

    if blocked_raw and legal:
        filtered_legal: list[GameAction] = []
        for act in legal:
            if act.type in ("END_TURN", "CONCEDE", "KEEP_MULLIGAN"):
                filtered_legal.append(act)
                continue
            pa = game_action_to_proposed_action(act, state)
            if pa is not None and proposed_action_identity_key(pa) in blocked_raw:
                continue
            filtered_legal.append(act)
        legal = tuple(filtered_legal)
    return GameObservation(
        **{
            **obs.__dict__,
            "legal_actions": legal,
        }
    )


def proposed_action_identity_key(action: Any) -> tuple[Any, ...]:
    """Canonical identity tuple matching `RecommendationFlow._action_identity`."""
    if action is None:
        return ()
    act_kind = getattr(action, "action", None)
    kind_val = getattr(act_kind, "value", act_kind)
    entity_id = getattr(action, "entity_id", None)
    target_entity_id = getattr(action, "target_entity_id", None)

    def _slot_id(slot: Any) -> str:
        if slot is None:
            return ""
        return f"{getattr(slot, 'kind', '')}:{getattr(slot, 'owner', '') or ''}:{getattr(slot, 'index', '') or ''}"

    source_key = str(entity_id) if entity_id else _slot_id(getattr(action, "source", None))
    target_key = str(target_entity_id) if target_entity_id else _slot_id(getattr(action, "target", None))
    return (
        kind_val,
        source_key,
        target_key,
        getattr(action, "choice_card_id", None) or "",
    )


def _relocate_slot_1based(
    ref: EntityRef,
    entities: Any,
) -> Optional[int]:
    """Resolve 1-based live slot with type-safe `entity_id` drift-proof relocation."""
    wanted_eid = _parse_entity_id(ref.entity_id)
    if wanted_eid is not None:
        for idx, item in enumerate(entities):
            if _entity_id_of(item) == wanted_eid:
                return idx + 1
        # Entity vanished from zone! Safe abort rather than misclicking a shifted card.
        return None
    if 0 <= ref.slot < len(entities):
        return ref.slot + 1
    return None


def _entity_ref_to_slot_ref(ref: Optional[EntityRef], state: Any) -> Optional[SlotRef]:
    if ref is None:
        return None
    if ref.zone == "OWN_HERO":
        return SlotRef("hero", owner="friendly")
    if ref.zone == "ENEMY_HERO":
        return SlotRef("hero", owner="enemy")
    if ref.zone == "OWN_HERO_POWER":
        return SlotRef("hero_power", owner="friendly", index=1)
    if ref.zone == "HAND":
        hand = list(getattr(state, "my_hand_cards", ()) or ())
        idx1 = _relocate_slot_1based(ref, hand)
        return SlotRef("hand_slot", owner="friendly", index=idx1) if idx1 is not None else None
    if ref.zone == "OWN_BOARD":
        board = ordered_board(state, "friendly")
        idx1 = _relocate_slot_1based(ref, board)
        return SlotRef("board_slot", owner="friendly", index=idx1) if idx1 is not None else None
    if ref.zone == "ENEMY_BOARD":
        board = ordered_board(state, "enemy")
        idx1 = _relocate_slot_1based(ref, board)
        return SlotRef("board_slot", owner="enemy", index=idx1) if idx1 is not None else None
    return None


def _make_proposed(
    state: Any,
    kind: ActionKind,
    raw: str,
    *,
    source: Optional[SlotRef] = None,
    destination: Optional[SlotRef] = None,
    target: Optional[SlotRef] = None,
    choice_card_id: Optional[str] = None,
    source_name: Optional[str] = None,
    target_name: Optional[str] = None,
    entity_id: Optional[int] = None,
    target_entity_id: Optional[int] = None,
) -> ProposedAction:
    import time as _time
    import uuid as _uuid

    turn = int(getattr(state, "game_num_turns_in_play", 1) or 1)
    rev = int(getattr(state, "log_revision", 0) or 0)
    return ProposedAction(
        action_id=f"sdk-{_uuid.uuid4().hex[:10]}",
        frame_id=f"sdk-r{rev}",
        created_at=_time.time(),
        turn_number=turn,
        log_revision=rev,
        raw_instruction=raw,
        normalized_instruction=raw,
        action=kind,
        source=source,
        destination=destination,
        target=target,
        semantic_confidence=1.0,
        source_name=source_name,
        target_name=target_name,
        choice_card_id=choice_card_id,
        entity_id=str(entity_id) if entity_id is not None else None,
        target_entity_id=str(target_entity_id) if target_entity_id is not None else None,
    )


def _choice_card_id_of(action: GameAction) -> Optional[str]:
    if action.choice_card_id:
        return str(action.choice_card_id)
    if action.choose_one_index is not None:
        return f"#{int(action.choose_one_index) + 1}"
    return None


def game_action_to_proposed_action(action: GameAction, state: Any) -> Optional[ProposedAction]:
    """Translate canonical `GameAction` into `ProposedAction` with `entity_id` safety verification."""
    raw = action.summary()
    if action.type == "END_TURN":
        return _make_proposed(state, ActionKind.END_TURN, raw)

    if action.type == "TIMELINE_DECISION":
        is_keep = action.keep_timeline is not False
        kind = ActionKind.TIMELINE_KEEP if is_keep else ActionKind.TIMELINE_UNDO
        tl_raw = "时间线：维持（点右侧「维持」）" if is_keep else "时间线：回溯（点左侧「回溯」）"
        return _make_proposed(state, kind, tl_raw)

    if action.type == "PLAY_CARD":
        src = _entity_ref_to_slot_ref(action.source, state)
        if src is None:
            return None
        tgt = _entity_ref_to_slot_ref(action.target, state) if action.target is not None else None
        if action.target is not None and tgt is None:
            return None
        dest: Optional[SlotRef] = None
        if action.board_position is not None:
            board_count = len(ordered_board(state, "friendly"))
            clamped_pos = max(0, min(int(action.board_position), board_count))
            dest = SlotRef("board_gap", owner="friendly", index=clamped_pos + 1)
        return _make_proposed(
            state,
            ActionKind.PLAY_CARD,
            raw,
            source=src,
            destination=dest,
            target=tgt,
            choice_card_id=_choice_card_id_of(action),
            source_name=action.source.name if action.source else None,
            target_name=action.target.name if action.target else None,
            entity_id=_parse_entity_id(action.source.entity_id) if action.source else None,
            target_entity_id=_parse_entity_id(action.target.entity_id) if action.target else None,
        )

    if action.type == "ATTACK":
        src = _entity_ref_to_slot_ref(action.source, state)
        tgt = _entity_ref_to_slot_ref(action.target, state)
        if src is None or tgt is None:
            return None
        return _make_proposed(
            state,
            ActionKind.ATTACK,
            raw,
            source=src,
            target=tgt,
            source_name=action.source.name if action.source else None,
            target_name=action.target.name if action.target else None,
            entity_id=_parse_entity_id(action.source.entity_id) if action.source else None,
            target_entity_id=_parse_entity_id(action.target.entity_id) if action.target else None,
        )

    if action.type == "USE_HERO_POWER":
        tgt = _entity_ref_to_slot_ref(action.target, state) if action.target is not None else None
        if action.target is not None and tgt is None:
            return None
        return _make_proposed(
            state,
            ActionKind.USE_HERO_POWER,
            raw,
            source=SlotRef("hero_power", owner="friendly", index=1),
            target=tgt,
            choice_card_id=_choice_card_id_of(action),
            source_name=action.source.name if action.source else None,
            target_name=action.target.name if action.target else None,
            entity_id=_parse_entity_id(action.source.entity_id) if action.source else None,
            target_entity_id=_parse_entity_id(action.target.entity_id) if action.target else None,
        )

    if action.type == "LAUNCH_STARSHIP":
        src = _entity_ref_to_slot_ref(action.source, state)
        if src is None:
            return None
        return _make_proposed(
            state,
            ActionKind.LAUNCH_STARSHIP,
            raw,
            source=src,
            source_name=action.source.name if action.source else None,
            entity_id=_parse_entity_id(action.source.entity_id) if action.source else None,
        )

    if action.type == "ACTIVATE_OBJECT":
        src = _entity_ref_to_slot_ref(action.source, state)
        if src is None:
            return None
        tgt = _entity_ref_to_slot_ref(action.target, state) if action.target is not None else None
        if action.target is not None and tgt is None:
            return None
        choice_cid = _choice_card_id_of(action)
        kind = ActionKind.USE_LOCATION
        if src.index is not None:
            board = ordered_board(state, "friendly")
            if 1 <= src.index <= len(board):
                b_entry = board[src.index - 1]
                b_kind = getattr(b_entry, "kind", "")
                b_cid = str(getattr(getattr(b_entry, "entity", b_entry), "card_id", "") or "")
                if choice_cid and b_kind == "minion":
                    kind = ActionKind.USE_MINION_ABILITY
                elif not choice_cid and action.target is None and b_kind == "minion" and is_starship_card(b_cid):
                    kind = ActionKind.LAUNCH_STARSHIP
        return _make_proposed(
            state,
            kind,
            raw,
            source=src,
            target=tgt,
            choice_card_id=choice_cid,
            source_name=action.source.name if action.source else None,
            target_name=action.target.name if action.target else None,
            entity_id=_parse_entity_id(action.source.entity_id) if action.source else None,
            target_entity_id=_parse_entity_id(action.target.entity_id) if action.target else None,
        )

    if action.type in ("TRADE_CARD", "PREPARE_CARD", "FORGE_CARD"):
        src = _entity_ref_to_slot_ref(action.source, state)
        if src is None:
            return None
        deck_raw = raw
        if action.type == "FORGE_CARD" and not str(deck_raw or "").strip().startswith("锻造"):
            deck_raw = f"锻造 {action.source.name or ''}".strip() if action.source else "锻造"
        elif action.type == "PREPARE_CARD" and not str(deck_raw or "").strip().startswith("预备"):
            deck_raw = f"预备 {action.source.name or ''}".strip() if action.source else "预备"
        return _make_proposed(
            state,
            ActionKind.TRADE_CARD,
            deck_raw,
            source=src,
            source_name=action.source.name if action.source else None,
            entity_id=_parse_entity_id(action.source.entity_id) if action.source else None,
        )

    if action.type == "CHOOSE_OPTION":
        idx = int(action.choice_slot or 0)
        tgt = _entity_ref_to_slot_ref(action.target, state) if action.target is not None else None
        if action.target is not None and tgt is None:
            return None
        choice_cards_map = getattr(state, "general_choice_cards", None) or {}
        resolved_cid = str(action.choice_card_id or "")
        if not resolved_cid and isinstance(choice_cards_map, dict):
            resolved_cid = str(choice_cards_map.get(idx) or choice_cards_map.get(str(idx)) or "")
        if _is_assemble_choice_state(state):
            asm_name = _safe_card_name(resolved_cid) if resolved_cid else ""
            asm_raw = f"拼装选 {idx + 1}号位「{asm_name}」" if asm_name else (raw or f"拼装选 {idx + 1}号位")
            return _make_proposed(
                state,
                ActionKind.ASSEMBLE_CHOICE,
                asm_raw,
                source=SlotRef("assemble_slot", owner="friendly", index=idx + 1),
                target=tgt,
                choice_card_id=resolved_cid or None,
                target_name=action.target.name if action.target else None,
                target_entity_id=_parse_entity_id(action.target.entity_id) if action.target else None,
            )
        display_raw = raw
        if resolved_cid == "TIME_000tb":
            display_raw = "时间线：回溯（点左侧「回溯」）"
        elif resolved_cid == "TIME_000ta":
            display_raw = "时间线：维持（点右侧「维持」）"
        elif resolved_cid:
            cname = _safe_card_name(resolved_cid)
            if cname and cname not in display_raw:
                display_raw = f"选 {idx + 1}号位「{cname}」"
        return _make_proposed(
            state,
            ActionKind.CHOOSE_DISCOVER,
            display_raw,
            source=SlotRef("discover_slot", owner="friendly", index=idx + 1),
            target=tgt,
            choice_card_id=resolved_cid or None,
            target_name=action.target.name if action.target else None,
            target_entity_id=_parse_entity_id(action.target.entity_id) if action.target else None,
        )

    return None


def validate_and_adapt_game_action(
    action: GameAction,
    obs: GameObservation,
    state: Any,
) -> ProposedAction:
    """Validate `action` against `obs` and live `state`, raising `ProtocolActionError` on drift or illegality."""
    for role_label, ref in (("源实体", action.source), ("目标实体", action.target)):
        if ref is None:
            continue
        if ref.entity_id is not None and ref.zone in ("HAND", "OWN_BOARD", "ENEMY_BOARD"):
            if _entity_ref_to_slot_ref(ref, state) is None:
                raise ProtocolActionError(
                    "ENTITY_DRIFTED",
                    f"{role_label} id={ref.entity_id} 已不在 {ref.zone} 区域，拒绝盲点旧槽位",
                )

    DecisionSubmission(action=action).resolve_trace(obs)

    if action.type in ("CONCEDE", "KEEP_MULLIGAN"):
        # Handled outside `RecommendationFlow` (`ClickConcede` / `MulliganFlow`)
        return _make_proposed(state, ActionKind.END_TURN, action.summary())

    proposed = game_action_to_proposed_action(action, state)
    if proposed is None:
        raise ProtocolActionError(
            "ENTITY_DRIFTED",
            f"动作实体槽位无法映射到实时盘面: {action.summary()}",
        )

    blocked = set(getattr(state, "blocked_action_keys", ()) or ())
    if blocked and proposed.action != ActionKind.END_TURN and proposed_action_identity_key(proposed) in blocked:
        raise ProtocolActionError(
            "ILLEGAL_ACTION",
            f"该动作在本回合已被操作层失败拉黑，禁止重复提交: {action.summary()}",
        )
    return proposed
