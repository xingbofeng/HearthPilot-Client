"""`StrategyProvider` wrapping `HearthPilot` checkpoints for `GameObservation` snapshots & `SimEnv`."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from hpc_protocol import (
    CandidateScore,
    CardEntityView,
    DecisionTrace,
    EntityRef,
    GameAction,
    GameObservation,
    StrategyProvider,
)

from .official_bundle import OFFICIAL_BUNDLE_SENTINEL, is_official_bundle_spec
from .planner import HearthPilotPlanner, _extract_win_prob_percent, resolve_hearthpilot_paths


def _resolve_checkpoint_spec(model_spec: str) -> tuple[Optional[str], str]:
    """Resolve `model_spec` (`active`, `official:ensemble`, `<model_id>`, or file path) -> `(ckpt_arg, provider_id)`."""
    spec = str(model_spec or "active").strip()
    if spec in ("", "active", "auto"):
        return None, "hearthpilot:active"
    if is_official_bundle_spec(spec):
        return OFFICIAL_BUNDLE_SENTINEL, "hearthpilot:official:ensemble"

    cand = Path(spec).expanduser()
    if cand.is_file() and cand.suffix.lower() in (".pt", ".pt2"):
        resolved = str(cand.resolve())
        return resolved, f"hearthpilot:{cand.name}"

    from .training_service import get_training_service

    svc = get_training_service()
    rec = svc.get_model(spec) or svc._evaluation_model(spec)
    if rec is not None:
        if rec.get("is_official_ensemble"):
            return OFFICIAL_BUNDLE_SENTINEL, "hearthpilot:official:ensemble"
        ckpt = str(rec.get("checkpoint_path") or "").strip()
        if ckpt:
            return ckpt, f"hearthpilot:{rec.get('id') or spec}"
    raise ValueError(f"未找到 HearthPilot 模型或权重文件: {model_spec!r}")


def _hero_dto_from_side(side: Any, default_eid: int) -> dict[str, Any]:
    if side is None:
        return {
            "entityId": default_eid,
            "class": "WARRIOR",
            "cardId": "HERO_01",
            "baseHealth": 30,
            "damage": 0,
            "armor": 0,
            "attack": 0,
            "frozen": False,
            "cantAttack": True,
            "immune": False,
            "windfury": False,
            "exhausted": True,
            "attacksThisTurn": 0,
            "baseMana": 1,
            "usedMana": 0,
            "tempMana": 0,
            "maxMana": 10,
            "overloadOwed": 0,
            "overloadLocked": 0,
            "fatigue": 0,
            "corpses": 0,
            "spellsPlayedThisGame": 0,
            "heroPowerId": None,
            "heroPowerEntityId": 0,
            "heroPowerCost": 2,
            "heroPowerExhausted": False,
            "weapon": None,
        }
    hero = side.hero
    hp = side.hero_power
    wp = side.weapon
    max_hp = max(1, int(hero.max_health or hero.health or 30))
    cur_hp = max(0, int(hero.health or max_hp))
    dmg = max(0, max_hp - cur_hp)
    weapon_dto = None
    if wp is not None and wp.card_id:
        max_dur = max(1, int(wp.max_health or wp.health or 1))
        cur_dur = max(0, int(wp.health or max_dur))
        weapon_dto = {
            "cardId": wp.card_id,
            "attack": int(wp.atk or 0),
            "durability": max_dur,
            "damage": max(0, max_dur - cur_dur),
            "storedSpellCardId": None,
        }
    cls_code = str(side.hero_class or "WARRIOR").upper()
    if cls_code in ("", "UNKNOWN", "NEUTRAL"):
        cls_code = "WARRIOR"
    base_mana = max(int(side.max_mana or 0), int(side.mana or 0), 1)
    used_mana = max(0, base_mana - int(side.mana or 0))
    return {
        "entityId": int(hero.entity_id or default_eid),
        "class": cls_code,
        "cardId": hero.card_id or None,
        "baseHealth": max_hp,
        "damage": dmg,
        "armor": int(hero.armor or 0),
        "attack": int(hero.atk or 0),
        "frozen": bool(hero.frozen),
        "cantAttack": not bool(hero.can_attack),
        "immune": bool(hero.immune),
        "windfury": bool(hero.windfury),
        "exhausted": not bool(hero.can_attack),
        "attacksThisTurn": 0,
        "baseMana": base_mana,
        "usedMana": used_mana,
        "tempMana": 0,
        "maxMana": max(10, base_mana),
        "overloadOwed": int(side.overload_next or 0),
        "overloadLocked": int(side.overload_locked or 0),
        "fatigue": int(side.fatigue or 0),
        "corpses": int(side.corpses or 0),
        "spellsPlayedThisGame": 0,
        "heroPowerId": hp.card_id if hp and hp.card_id else None,
        "heroPowerEntityId": int(hp.entity_id or 0) if hp else 0,
        "heroPowerCost": int(hp.cost if hp else 2),
        "heroPowerExhausted": (not bool(hp.can_use)) if hp else True,
        "weapon": weapon_dto,
    }


def _board_dtos_from_views(board: tuple[CardEntityView, ...], base_eid: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, m in enumerate(board):
        max_hp = max(1, int(m.max_health or m.health or 1))
        cur_hp = max(0, int(m.health or max_hp))
        out.append({
            "entityId": int(m.entity_id or (base_eid + idx)),
            "zonePosition": idx + 1,
            "cardId": m.card_id,
            "cost": int(m.cost or 0),
            "attack": int(m.atk or 0),
            "health": max_hp,
            "damage": max(0, max_hp - cur_hp),
            "taunt": bool(m.taunt),
            "divineShield": bool(m.divine_shield),
            "frozen": bool(m.frozen),
            "cantAttack": not bool(m.can_attack) and not bool(m.is_location),
            "exhausted": not bool(m.can_attack) and not bool(m.can_use),
            "attacksThisTurn": 0,
            "numTurnsInPlay": 1 if m.rush_only else 2,
            "playedByOpponentLastTurn": False,
            "stealth": bool(m.stealth),
            "immune": bool(m.immune),
            "elusive": False,
            "silenced": False,
            "dormant": int(m.dormant or 0),
            "dormantTurns": int(m.dormant or 0),
            "reborn": bool(m.reborn),
            "rush": bool(m.rush_only),
            "charge": False,
            "windfury": bool(m.windfury),
            "spellPower": int(m.spell_power or 0),
            "lifesteal": bool(m.lifesteal),
            "poisonous": bool(m.poisonous),
            "isLocation": bool(m.is_location),
            "cooldown": int(m.cooldown or 0),
            "modularPart1": 0,
            "modularPart2": 0,
            "assembleFirstHalfDbfId": 0,
            "assembleSecondHalfDbfId": 0,
            "scriptData1": 0,
            "scriptData2": 0,
            "enchantments": list(m.attached_ids),
        })
    return out


def build_advisor_payload_from_observation(obs: GameObservation) -> dict[str, Any]:
    """Build an `AutoStoneAdvisor` request payload (`mulligan` / `choose` / `advise`) from `GameObservation`."""
    me = obs.me
    opp = obs.opponent
    if obs.phase == "MULLIGAN":
        hand = me.hand if me else ()
        has_coin = any(c.is_coin for c in hand)
        offered = [
            {"entityId": int(c.entity_id or (10 + c.slot)), "cardId": c.card_id, "slot": c.slot + 1}
            for c in hand
            if not c.is_coin
        ]
        req: dict[str, Any] = {
            "type": "mulligan",
            "deckName": obs.deck_name or "标准卡组",
            "opponentClass": (opp.hero_class if opp and opp.hero_class != "UNKNOWN" else "WARRIOR"),
            "hasCoin": has_coin,
            "offered": offered,
        }
        if obs.deck_code:
            req["deckCode"] = obs.deck_code
        return req

    own_hand = []
    for idx, c in enumerate(me.hand if me else ()):
        own_hand.append({
            "entityId": int(c.entity_id or (100 + idx)),
            "cardId": c.card_id,
            "cardType": c.card_type if c.card_type != "UNKNOWN" else "SPELL",
            "zonePosition": idx + 1,
            "cost": int(c.cost or 0),
            "attack": int(c.atk or 0),
            "health": max(1, int(c.max_health or c.health or 1)),
            "modularPart1": 0,
            "modularPart2": 0,
            "assembleFirstHalfDbfId": 0,
            "assembleSecondHalfDbfId": 0,
            "scriptData1": 0,
            "scriptData2": 0,
            "poweredUp": False,
            "darkGiftCardId": None,
            "storedSpellCardId": None,
            "capturedCardIds": [],
            "tradeable": bool(c.tradeable),
            "prepare": bool(c.prepareable),
            "cantPlay": False,
            "taunt": bool(c.taunt),
            "divineShield": bool(c.divine_shield),
            "rush": bool(c.rush_only),
            "charge": False,
            "lifesteal": bool(c.lifesteal),
            "reborn": bool(c.reborn),
            "windfury": bool(c.windfury),
            "stealth": bool(c.stealth),
            "poisonous": bool(c.poisonous),
            "elusive": False,
        })

    own_deck_count = int(me.deck_count if me else 15)
    base_req: dict[str, Any] = {
        "type": "advise",
        "deckName": obs.deck_name or "标准卡组",
        "turn": max(1, int(obs.turn or 1)),
        "matchId": 1,
        "ownCardsPlayedThisTurn": 0,
        "ownPlayedCards": [],
        "ownLastTurnPlayedCards": [],
        "opponentLastTurnOtherPlayedCards": [],
        "historyEvents": [],
        "pendingChoice": obs.phase == "CHOICE",
        "weWentFirst": bool(obs.is_first_player),
        "ownGainedArmorThisTurn": 0,
        "ownSeteshTurns": 0,
        "ownHero": _hero_dto_from_side(me, 64),
        "enemyHero": _hero_dto_from_side(opp, 66),
        "ownHand": own_hand,
        "ownBoard": _board_dtos_from_views(me.board if me else (), 200),
        "enemyBoard": _board_dtos_from_views(opp.board if opp else (), 300),
        "ownSecrets": [],
        "enemyQuests": [],
        "enemySecretCount": int(opp.secret_count if opp else 0),
        "ownDeckRemaining": ["CS2_182"] * max(0, own_deck_count),
        "ownActiveEnchantments": [],
        "enemyHandCount": int(opp.hand_count if opp else 4),
        "enemyDeckCount": int(opp.deck_count if opp else 15),
        "oppPlayed": [],
        "isOwnTurn": True,
    }
    for prefix in ("own", "enemy"):
        base_req.update({
            f"{prefix}CthunUsedAbilities": [],
            f"{prefix}CthunDiscount": 0,
            f"{prefix}HeraldProgress": 0,
            f"{prefix}HeraldProfile": 0,
            f"{prefix}Imbue": 0,
            f"{prefix}CorpsesSpent": 0,
            f"{prefix}HeroPortal": 0,
            f"{prefix}SpellSchools": [],
            f"{prefix}DrSummons": 0,
            f"{prefix}DeadMinions": [],
        })
    if obs.deck_code:
        base_req["deckCode"] = obs.deck_code

    if obs.phase == "CHOICE" and obs.choice_options:
        return {
            **base_req,
            "type": "choose",
            "choiceType": "GENERAL",
            "choiceLayout": "assemble" if obs.choice_kind == "ASSEMBLE" else "discover",
            "options": [
                {
                    "entityId": int(opt.entity_id or (900 + opt.slot)),
                    "cardId": opt.card_id,
                    "slot": opt.slot + 1,
                }
                for opt in obs.choice_options
            ],
        }
    return base_req


def _match_step_to_observation_action(
    step: dict[str, Any],
    obs: GameObservation,
    payload: dict[str, Any],
) -> GameAction:
    """Map one `AutoStoneAdvisor` step dict back to an authoritative `GameAction` on `obs`."""
    kind = str(step.get("type") or "").upper()
    if kind == "END_TURN":
        return GameAction.end_turn()

    src_eid = int(step.get("sourceEntityId") or 0)
    tgt_eid = int(step.get("targetEntityId") or 0)
    src_cid = str(step.get("source") or "")

    legal = list(obs.legal_actions or ())

    def _find_target_ref(eid: int) -> Optional[EntityRef]:
        if eid <= 0:
            return None
        oh_eid = int((payload.get("ownHero") or {}).get("entityId") or 64)
        eh_eid = int((payload.get("enemyHero") or {}).get("entityId") or 66)
        if eid == eh_eid:
            return EntityRef(zone="ENEMY_HERO", slot=0, entity_id=obs.opponent.hero.entity_id if obs.opponent else None, name="敌方英雄")
        if eid == oh_eid:
            return EntityRef(zone="OWN_HERO", slot=0, entity_id=obs.me.hero.entity_id if obs.me else None, name="己方英雄")
        for idx, b in enumerate(payload.get("enemyBoard") or ()):
            if int(b.get("entityId") or 0) == eid and obs.opponent and idx < len(obs.opponent.board):
                em = obs.opponent.board[idx]
                return EntityRef(zone="ENEMY_BOARD", slot=em.slot, entity_id=em.entity_id, card_id=em.card_id, name=em.name_zh)
        for idx, b in enumerate(payload.get("ownBoard") or ()):
            if int(b.get("entityId") or 0) == eid and obs.me and idx < len(obs.me.board):
                om = obs.me.board[idx]
                return EntityRef(zone="OWN_BOARD", slot=om.slot, entity_id=om.entity_id, card_id=om.card_id, name=om.name_zh)
        return None

    tgt_ref = _find_target_ref(tgt_eid)

    if kind in ("PLAY_CARD", "TRADE_CARD", "PREPARE_CARD"):
        hand_slot = 0
        hand_card: Optional[CardEntityView] = None
        for idx, h in enumerate(payload.get("ownHand") or ()):
            if int(h.get("entityId") or 0) == src_eid and obs.me and idx < len(obs.me.hand):
                hand_slot = idx
                hand_card = obs.me.hand[idx]
                break
        if hand_card is None and obs.me:
            for c in obs.me.hand:
                if c.card_id == src_cid:
                    hand_slot = c.slot
                    hand_card = c
                    break
        if hand_card is not None:
            src_ref = EntityRef(
                zone="HAND",
                slot=hand_card.slot,
                entity_id=hand_card.entity_id,
                card_id=hand_card.card_id,
                name=hand_card.name_zh,
            )
            if kind == "TRADE_CARD":
                return GameAction(type="TRADE_CARD", source=src_ref)
            if kind == "PREPARE_CARD":
                return GameAction(type="PREPARE_CARD", source=src_ref)
            choose_idx = int(step.get("chooseOne") or 0)
            return GameAction.play_card(
                hand_slot,
                entity_id=hand_card.entity_id,
                card_id=hand_card.card_id,
                name=hand_card.name_zh,
                target=tgt_ref,
                choose_one_index=(choose_idx - 1) if choose_idx > 0 else None,
            )

    if kind in ("MINION_ATTACK", "HERO_ATTACK"):
        if kind == "HERO_ATTACK":
            src_ref = EntityRef(zone="OWN_HERO", slot=0, entity_id=obs.me.hero.entity_id if obs.me else None)
        else:
            src_ref = EntityRef(zone="OWN_BOARD", slot=0)
            for idx, b in enumerate(payload.get("ownBoard") or ()):
                if int(b.get("entityId") or 0) == src_eid and obs.me and idx < len(obs.me.board):
                    om = obs.me.board[idx]
                    src_ref = EntityRef(zone="OWN_BOARD", slot=om.slot, entity_id=om.entity_id, card_id=om.card_id, name=om.name_zh)
                    break
        return GameAction.attack(src_ref, tgt_ref or EntityRef(zone="ENEMY_HERO", slot=0))

    if kind == "HERO_POWER":
        return GameAction.use_hero_power(target=tgt_ref)

    if kind in ("USE_LOCATION", "ACTIVATE_OLD_GOD", "LAUNCH_STARSHIP"):
        src_ref = EntityRef(zone="OWN_BOARD", slot=0)
        for idx, b in enumerate(payload.get("ownBoard") or ()):
            if int(b.get("entityId") or 0) == src_eid and obs.me and idx < len(obs.me.board):
                om = obs.me.board[idx]
                src_ref = EntityRef(zone="OWN_BOARD", slot=om.slot, entity_id=om.entity_id, card_id=om.card_id, name=om.name_zh)
                break
        if kind == "LAUNCH_STARSHIP":
            return GameAction.launch_starship(src_ref)
        return GameAction.activate_object(
            src_ref,
            choice_card_id=str(step.get("ability") or ""),
            target=tgt_ref,
        )

    return legal[-1] if legal else GameAction.end_turn()


class HearthPilotSnapshotProvider(StrategyProvider):
    """`StrategyProvider` evaluating arbitrary `GameObservation` frames with a `HearthPilot` checkpoint."""

    def __init__(
        self,
        *,
        model_spec: str = "active",
        device: Optional[str] = None,
    ) -> None:
        ckpt_arg, canonical_id = _resolve_checkpoint_spec(model_spec)
        self._ckpt_arg = ckpt_arg
        self._device = device
        self.provider_id = canonical_id
        self._client: Any = None

    def on_load(self) -> None:
        if self._client is not None:
            return
        paths = resolve_hearthpilot_paths(checkpoint=self._ckpt_arg)
        self._client = HearthPilotPlanner.start_client(paths, self._device)

    def decide(self, obs: GameObservation) -> DecisionTrace:
        self.on_load()
        if obs.phase == "TIMELINE":
            return DecisionTrace(
                action=GameAction(type="TIMELINE_DECISION", keep_timeline=True),
                winrate=0.5,
                reason="维持当前时间线",
                provider_id=self.provider_id,
            )

        payload = build_advisor_payload_from_observation(obs)
        if obs.phase == "MULLIGAN":
            mull_fn = getattr(self._client, "mulligan", None) or getattr(self._client, "advise", None)
            resp = mull_fn(payload) if callable(mull_fn) else {}
            hand = obs.me.hand if obs.me else ()
            kept_eids = set()
            if isinstance(resp, dict):
                for item in (resp.get("keep") or resp.get("keptEntityIds") or ()):
                    try:
                        kept_eids.add(int(item if not isinstance(item, dict) else item.get("entityId")))
                    except (TypeError, ValueError):
                        pass
            if kept_eids:
                keep = tuple(
                    c.slot
                    for c in hand
                    if c.is_coin or int(c.entity_id or (10 + c.slot)) in kept_eids
                )
            else:
                keep = tuple(c.slot for c in hand if c.is_coin or c.cost <= 2)
            rep = tuple(c.slot for c in hand if c.slot not in keep)
            wp = _extract_win_prob_percent(resp) if isinstance(resp, dict) else None
            return DecisionTrace(
                action=GameAction.keep_mulligan(keep, replace_slots=rep),
                winrate=(wp / 100.0) if wp is not None else None,
                reason="HearthPilot 起手留牌估值",
                provider_id=self.provider_id,
            )

        if payload.get("type") == "choose":
            resp = self._client.choose(payload)
            wp = _extract_win_prob_percent(resp) if isinstance(resp, dict) else None
            opts = list((resp or {}).get("options") or ()) if isinstance(resp, dict) else []
            best = next((o for o in opts if isinstance(o, dict) and o.get("recommended")), opts[0] if opts else None)
            slot = 0
            cid = ""
            if isinstance(best, dict):
                slot = max(0, int(best.get("slot") or 1) - 1)
                cid = str(best.get("cardId") or "")
            if obs.choice_options and slot < len(obs.choice_options) and not cid:
                cid = obs.choice_options[slot].card_id
            return DecisionTrace(
                action=GameAction.choose_option(slot, choice_card_id=cid),
                winrate=(wp / 100.0) if wp is not None else None,
                reason=f"HearthPilot 选择 #{slot + 1} ({cid})",
                provider_id=self.provider_id,
            )

        resp = self._client.advise(payload)
        if not isinstance(resp, dict) or not resp.get("ok"):
            err = str((resp or {}).get("error") or "推理未返回有效动作")
            return DecisionTrace(
                action=GameAction.end_turn(),
                reason=f"HearthPilot 回退结束回合 ({err})",
                provider_id=self.provider_id,
            )

        wp = _extract_win_prob_percent(resp)
        raw_steps = list(resp.get("line") or resp.get("steps") or ())
        first_step = raw_steps[0] if (raw_steps and isinstance(raw_steps[0], dict)) else {"type": "END_TURN"}
        act = _match_step_to_observation_action(first_step, obs, payload)
        cands: list[CandidateScore] = []
        for c in (resp.get("candidates") or ())[:5]:
            if isinstance(c, dict) and isinstance(c.get("step"), dict):
                c_wp = _extract_win_prob_percent(c)
                c_act = _match_step_to_observation_action(c["step"], obs, payload)
                cands.append(
                    CandidateScore(
                        label=c_act.summary(),
                        action=c_act,
                        winrate=(c_wp / 100.0) if c_wp is not None else None,
                    )
                )
        return DecisionTrace(
            action=act,
            winrate=(wp / 100.0) if wp is not None else None,
            reason=act.summary(),
            candidates=tuple(cands),
            provider_id=self.provider_id,
        )

    def close(self) -> None:
        HearthPilotPlanner._stop_client(self._client)
        self._client = None
