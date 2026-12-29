"""Real HsBox (`box_api` 9222 CDP DOM + `ocr` reader) `StrategyProvider` adapter."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Callable, Optional

from hpc_protocol import (
    DecisionTrace,
    EntityRef,
    GameAction,
    GameObservation,
    StrategyProvider,
)

from .box_api.dom_text import clean_dom_text
from .box_api.fields import parse_ai_win_rate

if TYPE_CHECKING:
    from .box_api.reader import BoxApiRecommendationReader

_RE_END_TURN = re.compile(r"(结束回合|回合结束|跳过回合|end\s*turn)", re.IGNORECASE)
_RE_HERO_POWER = re.compile(r"(英雄技能|技能)")
_RE_ATTACK = re.compile(r"(攻击|打脸|撞|进攻)")
_RE_PLAY = re.compile(r"(打出|使用|施放|释放|召唤|装备)")
_RE_TRADE = re.compile(r"(交易|可交易)")
_RE_CHOOSE = re.compile(r"(选择|发现|挑选).*?(?:第?\s*([1-9])\s*(?:张|个|项))")
_RE_SLOT = re.compile(r"(?:第?\s*([1-9][0-9]?)\s*(?:张|号位|个))")
_RE_ENEMY_FACE = re.compile(r"(敌方英雄|对面英雄|对手英雄|打脸|对方英雄)")
_RE_ENEMY_MINION = re.compile(r"(?:敌方|对面|对手)(?:随从|怪)?\s*(?:第?\s*([1-9])\s*(?:个|号位|只)?)")


def parse_box_instruction_to_action(
    text: str,
    obs: GameObservation,
) -> Optional[GameAction]:
    """Translate one Chinese HsBox instruction line into a canonical `GameAction`."""
    line = clean_dom_text(text or "").strip()
    if not line:
        return None

    if obs.phase == "MULLIGAN":
        nums = [int(m) - 1 for m in re.findall(r"[1-4]", line)]
        hand_len = len(obs.me.hand) if obs.me else 0
        if "替换" in line or "换掉" in line or "不留" in line:
            replace = tuple(sorted(set(i for i in nums if 0 <= i < hand_len)))
            keep = tuple(i for i in range(hand_len) if i not in replace)
            return GameAction.keep_mulligan(keep, replace_slots=replace)
        if "保留" in line:
            keep = tuple(sorted(set(i for i in nums if 0 <= i < hand_len)))
            replace = tuple(i for i in range(hand_len) if i not in keep)
            return GameAction.keep_mulligan(keep, replace_slots=replace)

    if obs.phase == "CHOICE":
        m_ch = _RE_CHOOSE.search(line)
        if m_ch:
            idx = max(0, int(m_ch.group(1)) - 1)
            opt = obs.choice_options[idx] if idx < len(obs.choice_options) else None
            return GameAction.choose_option(
                idx,
                choice_card_id=opt.card_id if opt else "",
                label=line,
            )
        for opt in obs.choice_options:
            if opt.name_zh and opt.name_zh in line:
                return GameAction.choose_option(opt.slot, choice_card_id=opt.card_id, label=line)

    if _RE_END_TURN.search(line):
        return GameAction.end_turn()

    target_ref: Optional[EntityRef] = None
    if _RE_ENEMY_FACE.search(line):
        opp_hero_id = obs.opponent.hero.entity_id if obs.opponent else None
        target_ref = EntityRef(zone="ENEMY_HERO", slot=0, entity_id=opp_hero_id, name="敌方英雄")
    else:
        m_em = _RE_ENEMY_MINION.search(line)
        if m_em and m_em.group(1):
            eslot = int(m_em.group(1)) - 1
            eb = obs.opponent.board if obs.opponent else ()
            eid = eb[eslot].entity_id if 0 <= eslot < len(eb) else None
            target_ref = EntityRef(zone="ENEMY_BOARD", slot=eslot, entity_id=eid)
        elif obs.opponent:
            for em in obs.opponent.board:
                if em.name_zh and em.name_zh in line and _RE_ATTACK.search(line):
                    target_ref = EntityRef(
                        zone="ENEMY_BOARD", slot=em.slot, entity_id=em.entity_id, card_id=em.card_id, name=em.name_zh
                    )
                    break

    if _RE_HERO_POWER.search(line):
        hp = obs.me.hero_power if obs.me else None
        return GameAction.use_hero_power(
            source=EntityRef(
                zone="OWN_HERO_POWER",
                slot=0,
                entity_id=hp.entity_id if hp else None,
                card_id=hp.card_id if hp else "",
                name=hp.name_zh if hp else "英雄技能",
            ),
            target=target_ref,
            label=line,
        )

    if _RE_TRADE.search(line) and obs.me:
        for c in obs.me.hand:
            if c.name_zh and c.name_zh in line:
                return GameAction(
                    type="TRADE_CARD",
                    source=EntityRef(zone="HAND", slot=c.slot, entity_id=c.entity_id, card_id=c.card_id, name=c.name_zh),
                    label=line,
                )

    if _RE_ATTACK.search(line) and obs.me:
        for m in obs.me.board:
            if m.name_zh and m.name_zh in line:
                dst = target_ref or EntityRef(
                    zone="ENEMY_HERO",
                    slot=0,
                    entity_id=obs.opponent.hero.entity_id if obs.opponent else None,
                )
                return GameAction.attack(
                    EntityRef(zone="OWN_BOARD", slot=m.slot, entity_id=m.entity_id, card_id=m.card_id, name=m.name_zh),
                    dst,
                    label=line,
                )
        if "英雄" in line or "脸" in line:
            dst = target_ref or EntityRef(
                zone="ENEMY_HERO",
                slot=0,
                entity_id=obs.opponent.hero.entity_id if obs.opponent else None,
            )
            return GameAction.attack(
                EntityRef(zone="OWN_HERO", slot=0, entity_id=obs.me.hero.entity_id, name=obs.me.hero.name_zh),
                dst,
                label=line,
            )

    if obs.me:
        for c in obs.me.hand:
            if c.name_zh and c.name_zh in line:
                return GameAction.play_card(
                    c.slot,
                    entity_id=c.entity_id,
                    card_id=c.card_id,
                    name=c.name_zh,
                    target=target_ref,
                    label=line,
                )
        m_slot = _RE_SLOT.search(line)
        if m_slot and _RE_PLAY.search(line):
            slot = int(m_slot.group(1)) - 1
            if 0 <= slot < len(obs.me.hand):
                c = obs.me.hand[slot]
                return GameAction.play_card(
                    c.slot,
                    entity_id=c.entity_id,
                    card_id=c.card_id,
                    name=c.name_zh,
                    target=target_ref,
                    label=line,
                )
    return None


class HsBoxStrategy(StrategyProvider):
    """StrategyProvider powered by the migrated real `box_api` 9222 DOM / OCR readers."""

    provider_id = "hsbox"

    def __init__(
        self,
        *,
        dom_reader: Optional[BoxApiRecommendationReader] = None,
        text_reader: Optional[Callable[[GameObservation], str]] = None,
    ) -> None:
        self._dom_reader = dom_reader
        self._text_reader = text_reader

    def _read_raw_text(self, obs: GameObservation) -> str:
        if self._text_reader is not None:
            return str(self._text_reader(obs) or "")
        if self._dom_reader is None:
            from .box_api.reader import BoxApiRecommendationReader

            self._dom_reader = BoxApiRecommendationReader()
        try:
            ev = self._dom_reader.read()
            return "\n".join(line.text for line in getattr(ev, "lines", ()) if getattr(line, "text", ""))
        except Exception:
            return ""

    def decide(self, obs: GameObservation) -> DecisionTrace:
        raw = self._read_raw_text(obs)
        win_rate_pct = parse_ai_win_rate(raw) if raw else None
        winrate = (float(win_rate_pct) / 100.0) if win_rate_pct is not None else None
        cleaned = clean_dom_text(raw) if raw else ""
        lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
        candidates = [re.sub(r"^\d+[\.\)、]\s*", "", ln) for ln in lines if not re.match(r"^(AI胜率|推荐步骤|当前胜率)", ln)]
        if not candidates and cleaned.strip():
            candidates = [cleaned.strip()]

        for step_text in candidates:
            act = parse_box_instruction_to_action(step_text, obs)
            if act is not None:
                return DecisionTrace(
                    action=act,
                    winrate=winrate,
                    reason=step_text,
                    plan_preview=tuple(candidates[:5]),
                    provider_id=self.provider_id,
                )

        return DecisionTrace(
            action=GameAction.end_turn(),
            winrate=winrate,
            reason="炉石盒子未返回可执行指令，结束回合",
            plan_preview=tuple(candidates[:5]),
            provider_id=self.provider_id,
        )
