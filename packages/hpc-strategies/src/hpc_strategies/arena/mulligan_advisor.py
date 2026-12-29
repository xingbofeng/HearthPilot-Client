# -*- coding: utf-8 -*-
"""Clean-room Deck-Aware Mulligan Advisor & Hero Power Threat Classifier.

Inspired by MIT-licensed `HdtArenaHelper` (`DeckMulliganAdvisor` + `HeroPowerThreat`):
1. Classifies the opponent's ACTUAL hero power card (not hardcoded class assumptions)
   into `DIRECT_DAMAGE`, `CHARGE_TOKEN`, `HERO_ATTACK`, or `NONE` so dual-class Arena
   heroes and upgraded/replaced hero powers are judged accurately.
2. Evaluates each opening card IN THE CONTEXT of the known 30-card deck's early-drop
   density and the other cards in the opening hand — outputting ordinal verdicts
   (`KEEP` = 必留, `LEAN_KEEP` = 可留, `LEAN_TOSS` = 建议换, `TOSS` = 换掉) with
   clear, human-readable Chinese explanations rather than invented percentages.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from .firestone_feed import default_firestone_arena_feed
from .hsreplay_feed import ArenaStatsSnapshot, default_arena_stats_feed, _load_default_cards_by_id

_RE_HTML = re.compile(r"<[^>]+>|\[x\]")
_RE_DIRECT_DMG = re.compile(r"造成\s*(\d+)\s*点伤害|deal\s+(\d+)\s+damage", re.IGNORECASE)
_RE_HERO_ATK = re.compile(r"本回合中.{0,6}\+(\d+)\s*攻击力|装备一把\s*(\d+)/|give your hero \+(\d+) attack|equip a (\d+)/", re.IGNORECASE)
_RE_CHARGE_TOKEN = re.compile(r"冲锋|突袭|食尸鬼|charge|rush|ghoul", re.IGNORECASE)
_RE_REMOVAL_SPELL = re.compile(r"造成\s*\d+\s*点伤害|消灭|deal\s+\d+\s+damage|destroy", re.IGNORECASE)
_RE_RAMP_OR_TUTOR = re.compile(r"法力水晶|抽.{0,3}张牌|发现|mana crystal|draw\s+a|discover", re.IGNORECASE)
_RE_MANA_RAMP = re.compile(r"空的法力水晶|法力水晶|法力值上限|empty mana crystal|gain a mana crystal", re.IGNORECASE)
_RE_HIGHLANDER_TEXT = re.compile(r"没有相同的牌|no duplicates", re.IGNORECASE)


def _canon_mull_id(cid: str) -> str:
    s = str(cid or "").strip()
    if s.startswith("CORE_"):
        return s[5:]
    if s.startswith("VAN_"):
        return s[4:]
    return s


def classify_hero_power_threat(
    hero_power_card_id: str,
    cards_by_id: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Classify how cheaply an opponent's hero power card can kill a 1-health minion."""
    cid = str(hero_power_card_id or "").strip()
    db = cards_by_id if cards_by_id is not None else _load_default_cards_by_id()
    meta = db.get(cid) or {}
    text = _RE_HTML.sub("", str(meta.get("text") or "")).strip()
    name = str(meta.get("name") or "")

    # Known ping / token / weapon hero power fallbacks
    if cid in ("HERO_08bp", "HERO_08bp2", "CS2_034", "CS2_034_H1"):
        return {"kind": "DIRECT_DAMAGE", "damage": 1, "label": "火冲点杀"}
    if cid in ("HERO_11bp", "HERO_11bp2"):
        return {"kind": "CHARGE_TOKEN", "damage": 1, "label": "食尸鬼技能"}
    if cid in ("HERO_03bp", "CS2_083b", "HERO_10bp", "HERO_06bp", "CS2_017"):
        return {"kind": "HERO_ATTACK", "damage": 1, "label": "英雄直攻技能"}

    if _RE_CHARGE_TOKEN.search(text):
        return {"kind": "CHARGE_TOKEN", "damage": 1, "label": name or "冲锋衍生物技能"}
    m_dmg = _RE_DIRECT_DMG.search(text)
    if m_dmg and ("敌方英雄" not in text and "enemy hero" not in text.lower()):
        dmg = int(m_dmg.group(1) or m_dmg.group(2) or 1)
        return {"kind": "DIRECT_DAMAGE", "damage": dmg, "label": name or "直伤技能"}
    m_atk = _RE_HERO_ATK.search(text)
    if m_atk:
        dmg = int(next((g for g in m_atk.groups() if g), 1))
        return {"kind": "HERO_ATTACK", "damage": dmg, "label": name or "攻击技能"}
    return {"kind": "NONE", "damage": 0, "label": name}


def _card_power_delta(
    card_id: str,
    hero_class: str,
    snap: Optional[ArenaStatsSnapshot],
) -> Optional[float]:
    if snap is None or not getattr(snap, "pool_card_ids", None):
        return None
    cls_key = str(hero_class or "").strip().upper()
    stat = (snap.per_class.get(cls_key) or {}).get(card_id) or snap.all_cards.get(card_id)
    if stat is None or stat.num_games < 30:
        return None
    return float(stat.drawn_win_rate) - float(snap.pool_median_drawn_wr)


def advise_deck_mulligan(
    *,
    opening_card_ids: list[str],
    going_first: bool,
    deck_card_ids: list[str] | tuple[str, ...] = (),
    hero_class: str = "",
    oppo_hero_power_card_id: str = "",
    is_arena: bool = True,
    game_type: str = "",
    stats_snapshot: Optional[ArenaStatsSnapshot] = None,
    constructed_card_stats: Optional[Mapping[str, Mapping[str, float]]] = None,
    cards_by_id: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Produce per-card ordinal mulligan advice grounded in deck curve density & opponent hero power."""
    db = cards_by_id if cards_by_id is not None else _load_default_cards_by_id()
    snap = stats_snapshot
    if snap is None and is_arena:
        arena_mode = "underground" if str(game_type or "").upper() == "GT_UNDERGROUND_ARENA" else "normal"
        try:
            snap = default_firestone_arena_feed().snapshot(arena_mode=arena_mode, allow_network=False)
        except Exception:
            snap = None
        if snap is None or not getattr(snap, "pool_card_ids", None):
            try:
                snap = default_arena_stats_feed().snapshot(allow_network=False)
            except Exception:
                snap = None

    threat = classify_hero_power_threat(oppo_hero_power_card_id, db)

    # Analyze known deck early-drop density & Constructed shell traits (Highlander / Ramp / Control)
    deck_1_drops = 0
    deck_2_drops = 0
    deck_3_drops = 0
    deck_heavy_cards = 0
    deck_has_ramp = False
    deck_canons: list[str] = []
    for d_cid in deck_card_ids:
        deck_canons.append(_canon_mull_id(str(d_cid)))
        dm = db.get(str(d_cid))
        if not dm:
            continue
        dcost = int(dm.get("cost") or 0)
        dtype = str(dm.get("type") or "").upper()
        dtxt = _RE_HTML.sub("", str(dm.get("text") or ""))
        if dcost >= 6:
            deck_heavy_cards += 1
        if _RE_MANA_RAMP.search(dtxt):
            deck_has_ramp = True
        if dtype in ("MINION", "WEAPON", "LOCATION"):
            if dcost <= 1:
                deck_1_drops += 1
            elif dcost == 2:
                deck_2_drops += 1
            elif dcost == 3:
                deck_3_drops += 1
    is_highlander_deck = len(deck_canons) >= 26 and len(set(deck_canons)) == len(deck_canons)
    is_slow_constructed = (not is_arena) and (deck_has_ramp or deck_heavy_cards >= 6 or is_highlander_deck)

    # Opening hand context
    hand_metas = [db.get(str(cid)) or {} for cid in opening_card_ids]
    hand_costs = [int(m.get("cost") or 0) for m in hand_metas]
    has_1_or_2_minion = any(
        int(m.get("cost") or 0) <= 2 and str(m.get("type") or "").upper() in ("MINION", "WEAPON")
        for m in hand_metas
    )
    has_2_drop = any(
        int(m.get("cost") or 0) == 2 and str(m.get("type") or "").upper() in ("MINION", "WEAPON")
        for m in hand_metas
    )
    kept_slots_by_cost: dict[int, int] = {}

    cards_out: list[dict[str, Any]] = []
    for slot, (cid, meta) in enumerate(zip(opening_card_ids, hand_metas)):
        cost = int(meta.get("cost") or 0)
        ctype = str(meta.get("type") or "MINION").upper()
        atk = int(meta.get("attack") or 0)
        hp = int(meta.get("health") or 0)
        mechs = {str(m).upper() for m in (meta.get("mechanics") or ())}
        text = _RE_HTML.sub("", str(meta.get("text") or "")).strip()
        name_zh = str(meta.get("name") or cid)
        pwr_delta = _card_power_delta(cid, hero_class, snap)

        verdict = "LEAN_KEEP"
        verdict_zh = "可留"
        tone = "blue"
        reason = "曲线适配"

        is_quest = "QUEST" in mechs or "SIDEQUEST" in mechs or "QUESTLINE" in mechs or "任务：" in text or "支线任务：" in text
        is_proactive = ctype in ("MINION", "WEAPON", "LOCATION")
        has_shield_or_reborn = "DIVINE_SHIELD" in mechs or "REBORN" in mechs or "STEALTH" in mechs
        is_ramp_card = (not is_arena) and cost <= 5 and bool(_RE_MANA_RAMP.search(text))
        is_highlander_payoff = (not is_arena) and is_highlander_deck and cost <= 6 and bool(_RE_HIGHLANDER_TEXT.search(text))

        cstat = None
        if not is_arena and constructed_card_stats:
            canon_k = _canon_mull_id(cid)
            cstat = (
                constructed_card_stats.get(cid)
                or constructed_card_stats.get(canon_k)
                or constructed_card_stats.get(f"CORE_{canon_k}")
            )
        c_wr = float(cstat.get("winrate") or 0.0) if cstat else 0.0
        c_inc = float(cstat.get("inclusion_rate") or 0.0) if cstat else 0.0

        if is_quest:
            verdict, verdict_zh, tone, reason = "KEEP", "必留", "emerald", "任务核心起手必留"
        elif is_ramp_card:
            verdict, verdict_zh, tone, reason = "KEEP", "必留", "emerald", "构筑跳费核心起手必留"
        elif is_highlander_payoff:
            verdict, verdict_zh, tone, reason = (
                ("KEEP", "必留", "emerald", "宇宙核心收益牌必留")
                if cost <= 5
                else ("LEAN_KEEP", "可留", "blue", "宇宙中期核心可留")
            )
        elif cost >= 5:
            if not is_arena and cost == 5 and (c_wr >= 55.0 or (is_slow_constructed and _RE_RAMP_OR_TUTOR.search(text))) and (not going_first or has_1_or_2_minion):
                verdict, verdict_zh, tone, reason = "LEAN_KEEP", "可留", "blue", "构筑高胜中期核心可留"
            elif pwr_delta is not None and pwr_delta >= 7.0 and not going_first and has_1_or_2_minion and cost == 5:
                verdict, verdict_zh, tone, reason = "LEAN_KEEP", "可留", "blue", "高胜核心且已有前期"
            else:
                verdict, verdict_zh, tone, reason = "TOSS", "换掉", "red", "费用过高·优先找低费"
        elif cost == 4:
            if not is_arena and (
                (c_wr >= 53.5 and c_inc >= 25.0)
                or (is_slow_constructed and (_RE_RAMP_OR_TUTOR.search(text) or is_proactive))
                or (not going_first and is_proactive)
            ):
                verdict, verdict_zh, tone, reason = (
                    ("KEEP", "必留", "emerald", f"构筑核心4费(胜率{c_wr:.1f}%)")
                    if c_wr >= 55.5
                    else ("LEAN_KEEP", "可留", "blue", "构筑4费节奏/过牌衔接")
                )
            elif not going_first and has_1_or_2_minion and is_proactive and (pwr_delta is None or pwr_delta >= 1.5):
                verdict, verdict_zh, tone, reason = "LEAN_KEEP", "可留", "blue", "后手带币·衔接前期"
            elif pwr_delta is not None and pwr_delta >= 5.5 and has_2_drop:
                verdict, verdict_zh, tone, reason = "LEAN_KEEP", "可留", "blue", "高胜4费曲线衔接"
            else:
                verdict, verdict_zh, tone, reason = "TOSS", "换掉", "red", "4费偏重·先找1-2费"
        elif cost == 3:
            dup_3 = kept_slots_by_cost.get(3, 0) > 0
            if dup_3 and not has_1_or_2_minion:
                verdict, verdict_zh, tone, reason = "LEAN_TOSS", "建议换", "amber", "3费卡手·避免断低费"
            elif is_proactive and (has_1_or_2_minion or not going_first):
                if pwr_delta is not None and pwr_delta >= 2.5:
                    verdict, verdict_zh, tone, reason = "KEEP", "必留", "emerald", "强力3费·曲线顺滑"
                else:
                    verdict, verdict_zh, tone, reason = "LEAN_KEEP", "可留", "blue", "曲线衔接良好"
            elif is_proactive and deck_3_drops <= 3 and len(deck_card_ids) >= 20:
                verdict, verdict_zh, tone, reason = "LEAN_KEEP", "可留", "blue", "套牌3费偏少可保留"
            elif ctype == "SPELL" and not _RE_RAMP_OR_TUTOR.search(text):
                verdict, verdict_zh, tone, reason = "LEAN_TOSS", "建议换", "amber", "反应型法术先找站场"
            else:
                verdict, verdict_zh, tone, reason = "LEAN_TOSS", "建议换", "amber", "缺少1-2费建议先换"
        elif cost == 2:
            fragile_1hp = (
                ctype == "MINION"
                and hp == 1
                and not has_shield_or_reborn
                and threat["kind"] in ("DIRECT_DAMAGE", "CHARGE_TOKEN")
            )
            fragile_hero_atk = (
                ctype == "MINION"
                and hp == 1
                and atk <= 2
                and not has_shield_or_reborn
                and threat["kind"] == "HERO_ATTACK"
            )
            if fragile_1hp:
                verdict, verdict_zh, tone = "LEAN_TOSS", "建议换", "amber"
                reason = f"1血惧对手{threat['label']}"
            elif fragile_hero_atk and deck_2_drops >= 5:
                verdict, verdict_zh, tone = "LEAN_TOSS", "建议换", "amber"
                reason = f"易被{threat['label']}白吃"
            elif is_proactive:
                if len(deck_card_ids) >= 20 and deck_2_drops <= 4:
                    verdict, verdict_zh, tone, reason = "KEEP", "必留", "emerald", f"套牌2费仅{deck_2_drops}张·必留"
                elif kept_slots_by_cost.get(2, 0) >= 2 and going_first:
                    verdict, verdict_zh, tone, reason = "LEAN_TOSS", "建议换", "amber", "2费过多可换找3费"
                else:
                    verdict, verdict_zh, tone, reason = "KEEP", "必留", "emerald", "稳定2费站场"
            elif ctype == "SPELL" and _RE_REMOVAL_SPELL.search(text) and not going_first:
                verdict, verdict_zh, tone, reason = "LEAN_KEEP", "可留", "blue", "后手低费解牌保节奏"
            elif ctype == "SPELL" and _RE_RAMP_OR_TUTOR.search(text):
                verdict, verdict_zh, tone, reason = "KEEP", "必留", "emerald", "低费过牌/发现润滑"
            else:
                verdict, verdict_zh, tone, reason = "LEAN_TOSS", "建议换", "amber", "前期站场优先"
        else:
            # 0-1 mana cards
            if ctype == "MINION":
                if hp == 1 and atk <= 1 and not has_shield_or_reborn and threat["kind"] in ("DIRECT_DAMAGE", "CHARGE_TOKEN"):
                    verdict, verdict_zh, tone = "LEAN_TOSS", "建议换", "amber"
                    reason = f"1/1惧对手{threat['label']}"
                elif len(deck_card_ids) >= 20 and deck_1_drops <= 3:
                    verdict, verdict_zh, tone, reason = "KEEP", "必留", "emerald", "1费稀缺·抢先手节奏"
                else:
                    verdict, verdict_zh, tone, reason = "KEEP", "必留", "emerald", "1费优质站场"
            elif ctype == "WEAPON":
                verdict, verdict_zh, tone, reason = "KEEP", "必留", "emerald", "1费武器前期控场"
            elif _RE_RAMP_OR_TUTOR.search(text):
                verdict, verdict_zh, tone, reason = "KEEP", "必留", "emerald", "低费发现/过牌必留"
            else:
                verdict, verdict_zh, tone, reason = "LEAN_TOSS", "建议换", "amber", "低费解牌非刚需可换"

        if verdict in ("KEEP", "LEAN_KEEP"):
            kept_slots_by_cost[cost] = kept_slots_by_cost.get(cost, 0) + 1

        cards_out.append({
            "slot": slot,
            "card_id": cid,
            "name_zh": name_zh,
            "cost": cost,
            "verdict": verdict,
            "verdict_zh": verdict_zh,
            "tone": tone,
            "reason": reason,
        })

    return {
        "active": True,
        "going_first": bool(going_first),
        "oppo_hero_power_threat": threat,
        "deck_early_counts": {
            "one": deck_1_drops,
            "two": deck_2_drops,
            "three": deck_3_drops,
        },
        "cards": cards_out,
    }
