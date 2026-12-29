# -*- coding: utf-8 -*-
"""Zero-memory in-game Discover (发现) scorer, Constructed+Arena unifier, & tutor-pool preview.

Scores 2-4 offered Discover choices read purely from `Power.log` (`DebugPrintEntityChoices`):
- **Arena mode**: blends HSReplay + Firestone Arena drawn/deck winrates + deck synergy.
- **Constructed mode (Standard / Wild / Casual)**: combines Firestone public meta deck
  winrate & inclusion-rate priors with `PublicArenaDraftStrategy` card-quality & deck synergy.
- **Tactical GameStateFacts**: overlays deterministic board-state context (`🔥 可补齐斩杀`,
  `🛡 控场保命`, `本回合刚好满费`, `本回合可用`, `⚠ 满场提示`, `⚠ 爆牌预警`, `AOE清场`, `嘲讽`, `回复`).
- **Deck Tutor Pool Preview**: inspired by `Topstone`, inspects tutor clauses on each choice
  and computes exact draw hit probabilities across the player's remaining deck!
"""

from __future__ import annotations

import math
import re
from typing import Any, Mapping, Optional

from .firestone_feed import default_firestone_arena_feed
from .hsreplay_feed import ArenaStatsSnapshot, default_arena_stats_feed
from .scorer import PublicArenaDraftStrategy

_RE_HTML = re.compile(r"<[^>]+>|\[x\]")
_RE_DRAW = re.compile(r"抽.{0,6}张.{0,6}牌|抽一张|从你的牌库中(?:抽|发现|召唤)|draw\s+(?:a|\d+)\s+", re.IGNORECASE)
_RE_AOE = re.compile(r"对所有.{0,4}随从|对所有敌人|消灭所有|冻结所有|deal\s+\d+\s+damage\s+to\s+all|freeze\s+all", re.IGNORECASE)
_RE_FREEZE = re.compile(r"冻结|freeze", re.IGNORECASE)
_RE_REMOVAL = re.compile(r"消灭一个|造成\$?\d+点伤害|destroy\s+a\s+minion|deal\s+\$?\d+\s+damage", re.IGNORECASE)
_RE_HEAL = re.compile(r"恢复.{0,4}点生命|获得.{0,4}点护甲|吸血|restore\s+#?\d+\s+health|gain\s+\d+\s+armor|lifesteal", re.IGNORECASE)
_RE_SUMMON = re.compile(r"召唤|summon", re.IGNORECASE)
_RE_FACE_DMG = re.compile(r"对敌方英雄造成\$?(\d+)点伤害|对所有敌人造成\$?(\d+)点伤害|造成\$?(\d+)点伤害", re.IGNORECASE)
_RE_MINION_ONLY = re.compile(r"对(?:一个|所有|两个|相邻)?(?:敌方|友方|未受伤的|受伤的)?随从造成")

_TRIBE_MAP_ZH: dict[str, str] = {
    "BEAST": "野兽",
    "DEMON": "恶魔",
    "DRAGON": "龙",
    "ELEMENTAL": "元素",
    "MECHANICAL": "机械",
    "MURLOC": "鱼人",
    "NAGA": "纳迦",
    "PIRATE": "海盗",
    "QUILBOAR": "野猪人",
    "TOTEM": "图腾",
    "UNDEAD": "亡灵",
    "DRAENEI": "德莱尼",
}

_SCHOOL_MAP_ZH: dict[str, str] = {
    "ARCANE": "奥术",
    "FIRE": "火焰",
    "FROST": "冰霜",
    "NATURE": "自然",
    "HOLY": "神圣",
    "SHADOW": "暗影",
    "FEL": "邪能",
}


def _clean_text(raw: Any) -> str:
    return _RE_HTML.sub("", str(raw or "")).replace("\n", " ").strip()


def _canonical_id(cid: str) -> str:
    s = str(cid or "").strip()
    if s.startswith("CORE_"):
        return s[5:]
    if s.startswith("VAN_"):
        return s[4:]
    return s


def _estimate_immediate_face_damage(
    card: dict[str, Any],
    facts: dict[str, Any],
) -> int:
    """Estimate deterministic face damage this card can deal THIS turn if picked right now."""
    cost = max(0, int(card.get("cost") or 0))
    avail_mana = int(facts.get("available_mana") or 0)
    if cost > avail_mana:
        return 0
    ctype = str(card.get("type") or "").upper()
    mechs = {str(m).upper() for m in (card.get("mechanics") or ())}
    text = _clean_text(card.get("text"))
    friendly_minions = int(facts.get("friendly_minions") or 0)
    max_board = int(facts.get("max_board_size") or 7)
    taunts = int(facts.get("enemy_taunt_count") or 0)
    spell_power = int(facts.get("spell_power") or 0)

    if ctype == "MINION" and "CHARGE" in mechs and "无法攻击英雄" not in text:
        if friendly_minions < max_board and taunts == 0:
            atk = max(0, int(card.get("attack") or 0))
            return atk * (2 if "WINDFURY" in mechs else 1)

    if ctype == "WEAPON" and "无法攻击英雄" not in text and taunts == 0:
        return max(0, int(card.get("attack") or 0))

    if ctype == "SPELL" and text and "随机" not in text and not _RE_MINION_ONLY.search(text) and "对你的英雄" not in text:
        m = _RE_FACE_DMG.search(text)
        if m:
            base = int(m.group(1) or m.group(2) or m.group(3) or 0)
            return max(0, base + spell_power) if base > 0 else 0

    if ctype == "MINION" and "战吼" in text and "随机" not in text and "如果" not in text and not _RE_MINION_ONLY.search(text):
        if friendly_minions < max_board and "对你的英雄" not in text:
            m = _RE_FACE_DMG.search(text)
            if m:
                return max(0, int(m.group(1) or m.group(2) or m.group(3) or 0))
    return 0


def _is_defensive_stabilizer(card: dict[str, Any], facts: dict[str, Any]) -> bool:
    cost = max(0, int(card.get("cost") or 0))
    if cost > int(facts.get("available_mana") or 0):
        return False
    ctype = str(card.get("type") or "").upper()
    mechs = {str(m).upper() for m in (card.get("mechanics") or ())}
    text = _clean_text(card.get("text"))
    board_ok = ctype != "MINION" or int(facts.get("friendly_minions") or 0) < int(facts.get("max_board_size") or 7)
    if not board_ok:
        return False
    if "TAUNT" in mechs or "LIFESTEAL" in mechs:
        return True
    if _RE_AOE.search(text) or _RE_HEAL.search(text) or (ctype == "SPELL" and _RE_FREEZE.search(text)):
        return True
    return False


def compute_discover_tutor_pool(
    card: dict[str, Any],
    remaining_deck_counts: Optional[Mapping[str, int]],
    cards_by_id: Mapping[str, dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """If `card` tutors specific cards from the player's deck, compute real hit probabilities."""
    if not remaining_deck_counts or not card:
        return None
    text = _clean_text(card.get("text"))
    if not text or not ("抽" in text or "牌库" in text or "检索" in text):
        return None

    filter_label = ""
    predicate = None

    # 1. Spell school tutor (e.g. 抽一张冰霜法术牌)
    for sc_code, sc_zh in _SCHOOL_MAP_ZH.items():
        if f"{sc_zh}法术" in text:
            filter_label = f"可抽{sc_zh}法术池"
            predicate = lambda m, _sc=sc_code: str(m.get("type") or "").upper() == "SPELL" and str(m.get("spellSchool") or "").upper() == _sc
            break

    # 2. Tribe tutor (e.g. 抽一张亡灵牌 / 抽一张野兽)
    if predicate is None:
        for tr_code, tr_zh in _TRIBE_MAP_ZH.items():
            if tr_zh in text and ("抽" in text or "牌库" in text):
                filter_label = f"可抽{tr_zh}池"
                predicate = lambda m, _tr=tr_code: (
                    _tr in {str(r).upper() for r in (m.get("races") or ([m["race"]] if m.get("race") else [])) if r}
                    or "ALL" in {str(r).upper() for r in (m.get("races") or ([m["race"]] if m.get("race") else [])) if r}
                )
                break

    # 3. Deathrattle / Weapon / Spell / Minion tutor
    if predicate is None:
        if "亡语" in text and ("抽" in text or "牌库" in text):
            filter_label = "可抽亡语池"
            predicate = lambda m: "DEATHRATTLE" in {str(x).upper() for x in (m.get("mechanics") or ())}
        elif "武器" in text and ("抽" in text or "牌库" in text):
            filter_label = "可抽武器池"
            predicate = lambda m: str(m.get("type") or "").upper() == "WEAPON"
        elif "法术" in text and ("抽" in text or "牌库中" in text):
            filter_label = "牌库剩余法术池"
            predicate = lambda m: str(m.get("type") or "").upper() == "SPELL"
        elif "随从" in text and ("抽一张随从" in text or "抽两张随从" in text or "牌库中的随从" in text or "牌库中召唤" in text):
            filter_label = "牌库剩余随从池"
            predicate = lambda m: str(m.get("type") or "").upper() == "MINION"

    if predicate is None:
        return None

    matched: list[tuple[str, dict[str, Any], int]] = []
    total_copies = 0
    for cid, cnt in remaining_deck_counts.items():
        c = int(cnt or 0)
        if c <= 0:
            continue
        meta = cards_by_id.get(cid)
        if not isinstance(meta, dict):
            continue
        if predicate(meta):
            matched.append((cid, meta, c))
            total_copies += c

    if total_copies <= 0:
        return {"label": filter_label, "total_matches": 0, "items": []}

    items = []
    for cid, meta, cnt in matched:
        items.append({
            "card_id": cid,
            "name_zh": str(meta.get("name") or cid),
            "cost": int(meta.get("cost") or 0),
            "count": cnt,
            "prob_pct": round(100.0 * cnt / total_copies, 1),
        })
    items.sort(key=lambda x: (-x["prob_pct"], x["cost"], x["name_zh"]))
    return {
        "label": filter_label,
        "total_matches": total_copies,
        "items": items[:5],
    }


def _card_fact_tags(
    card: dict[str, Any],
    facts: dict[str, Any],
    *,
    completes_lethal: bool = False,
    stabilizes_danger: bool = False,
) -> list[dict[str, str]]:
    """Derive deterministic board-state & tactical tags."""
    tags: list[dict[str, str]] = []
    cost = max(0, int(card.get("cost") or 0))
    ctype = str(card.get("type") or "").upper()
    mechs = {str(m).upper() for m in (card.get("mechanics") or ())}
    text = _clean_text(card.get("text"))

    avail_mana = int(facts.get("available_mana") or 0)
    hand_count = int(facts.get("hand_count") or 0)
    max_hand = int(facts.get("max_hand_size") or 10)
    friendly_minions = int(facts.get("friendly_minions") or 0)
    max_board = int(facts.get("max_board_size") or 7)

    # 0. Highest-priority tactical alerts
    if completes_lethal:
        tags.append({"label": "可补齐斩杀", "tone": "red"})
    elif stabilizes_danger:
        tags.append({"label": "控场保命", "tone": "cyan"})

    # 1. Playability right now
    if cost <= avail_mana:
        if avail_mana >= 2 and cost == avail_mana:
            tags.append({"label": "本回合刚好满费", "tone": "emerald"})
        else:
            tags.append({"label": "本回合可用", "tone": "emerald"})
    elif cost <= avail_mana + 1 and cost <= 10:
        tags.append({"label": f"{cost}费·下回合可用", "tone": "blue"})

    # 2. Board/hand capacity warnings
    if friendly_minions >= max_board and (ctype in ("MINION", "LOCATION") or _RE_SUMMON.search(text)):
        tags.append({"label": "⚠ 满场提示", "tone": "amber"})
    if hand_count >= max_hand - 1 and _RE_DRAW.search(text):
        tags.append({"label": "⚠ 爆牌预警", "tone": "red"})

    # 3. Functional roles (fill up to 3 concise tags)
    roles: list[tuple[str, str]] = []
    if _RE_AOE.search(text):
        roles.append(("AOE清场", "cyan"))
    elif ctype == "SPELL" and _RE_REMOVAL.search(text):
        roles.append(("解牌", "cyan"))
    if "TAUNT" in mechs:
        roles.append(("嘲讽", "slate"))
    if "LIFESTEAL" in mechs or _RE_HEAL.search(text):
        roles.append(("回复", "emerald"))
    if _RE_DRAW.search(text) and hand_count < max_hand - 1:
        roles.append(("补手牌", "blue"))
    if "DISCOVER" in mechs or "发现" in text:
        roles.append(("衍生资源", "purple"))

    for label, tone in roles:
        if len(tags) >= 3:
            break
        if all(t["label"] != label for t in tags):
            tags.append({"label": label, "tone": tone})
    return tags[:3]


def _lookup_constructed_stat(
    cid: str,
    stats: Optional[Mapping[str, Mapping[str, float]]],
) -> Optional[Mapping[str, float]]:
    if not stats:
        return None
    if cid in stats:
        return stats[cid]
    canon = _canonical_id(cid)
    return stats.get(canon) or stats.get(f"CORE_{canon}")


def score_ingame_discover(
    *,
    offered_card_ids: list[str],
    hero_class: str = "",
    deck_card_ids: list[str] | tuple[str, ...] = (),
    remaining_deck_counts: Optional[Mapping[str, int]] = None,
    constructed_card_stats: Optional[Mapping[str, Mapping[str, float]]] = None,
    game_facts: Optional[dict[str, Any]] = None,
    is_arena: bool = True,
    game_type: str = "",
    hsreplay_snapshot: Optional[ArenaStatsSnapshot] = None,
    firestone_snapshot: Optional[ArenaStatsSnapshot] = None,
    cards_by_id: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Score 2-4 in-game Discover options across BOTH Arena and Constructed modes."""
    facts = dict(game_facts or {})
    arena_mode = "underground" if str(game_type or "").upper() == "GT_UNDERGROUND_ARENA" else "normal"

    hs_snap = hsreplay_snapshot
    fs_snap = firestone_snapshot
    if hs_snap is None and is_arena:
        try:
            hs_snap = default_arena_stats_feed().snapshot(allow_network=False)
        except Exception:
            hs_snap = None
    if fs_snap is None and is_arena:
        try:
            fs_snap = default_firestone_arena_feed().snapshot(arena_mode=arena_mode, allow_network=False)
        except Exception:
            fs_snap = None

    scorer = PublicArenaDraftStrategy(
        cards_by_id=cards_by_id,
        allow_network=False,
    )
    cls_key = str(hero_class or "").strip().upper()
    deck_tuple = tuple(str(c) for c in deck_card_ids if c)

    hs_usable = is_arena and hs_snap is not None and bool(getattr(hs_snap, "pool_card_ids", None))
    fs_usable = is_arena and fs_snap is not None and bool(getattr(fs_snap, "pool_card_ids", None))

    missing_lethal = int(facts.get("missing_lethal_damage") or 0)
    oppo_atk = int(facts.get("oppo_board_attack") or 0)
    my_eff_hp = max(1, int(facts.get("my_effective_hp") or 30))
    under_heavy_pressure = oppo_atk >= max(8, int(round(my_eff_hp * 0.55)))

    scored_rows: list[dict[str, Any]] = []
    for slot, raw_cid in enumerate(offered_card_ids):
        cid = str(raw_cid or "").strip()
        meta = scorer.cards_by_id.get(cid) or {}
        name_zh = str(meta.get("name") or cid)
        cost = max(0, int(meta.get("cost") or 0))
        inclusion_rate: Optional[float] = None

        if is_arena:
            hs_base = hs_wr = None
            hs_games = 0
            fs_base = fs_wr = None
            fs_games = 0
            if hs_usable:
                b_sc, disp_drawn, disp_deck, games, _from_pub, _res_id = scorer.score_single_card_base(cid, cls_key, hs_snap)
                hs_base = float(b_sc)
                hs_wr = disp_drawn if disp_drawn is not None else disp_deck
                hs_games = int(games)
            if fs_usable:
                b_sc, disp_drawn, disp_deck, games, _from_pub, _res_id = scorer.score_single_card_base(cid, cls_key, fs_snap)
                fs_base = float(b_sc)
                fs_wr = disp_drawn if disp_drawn is not None else disp_deck
                fs_games = int(games)

            if hs_base is not None and fs_base is not None:
                base_score = 0.55 * fs_base + 0.45 * hs_base
                base_wr = fs_wr if fs_wr is not None else hs_wr
                sample_games = fs_games + hs_games
            elif fs_base is not None:
                base_score, base_wr, sample_games = fs_base, fs_wr, fs_games
            elif hs_base is not None:
                base_score, base_wr, sample_games = hs_base, hs_wr, hs_games
            else:
                b_sc, disp_drawn, disp_deck, games, _from_pub, _res_id = scorer.score_single_card_base(cid, cls_key, None)
                base_score = float(b_sc)
                base_wr = disp_drawn if disp_drawn is not None else disp_deck
                sample_games = int(games)
        else:
            # Constructed Discover: combine Firestone meta deck winrate & inclusion rate with offline card quality
            offline_sc, _d_wr, _dk_wr, _g, _fp, _rid = scorer.score_single_card_base(cid, cls_key, None)
            cstat = _lookup_constructed_stat(cid, constructed_card_stats)
            if cstat is not None and float(cstat.get("games") or 0) > 0:
                c_wr = float(cstat.get("winrate") or 50.0)
                inc = max(0.0, float(cstat.get("inclusion_rate") or 0.0))
                inclusion_rate = round(inc, 1)
                meta_s = 50.0 + 36.0 * math.tanh((c_wr - 50.8) / 5.2) + min(8.5, 2.2 * math.log1p(inc))
                base_score = 0.78 * meta_s + 0.22 * float(offline_sc)
                base_wr = c_wr
                sample_games = int(cstat.get("games") or 0)
            else:
                base_score = float(offline_sc)
                base_wr = None
                sample_games = 0

        # Deck synergy fit (lightly damped for mid-game Discover)
        _curve_d, syn_d, fit_notes = scorer.compute_deck_fit_breakdown(
            cid,
            deck_tuple,
            hero_class=cls_key,
            pick_index=max(1, len(deck_tuple)),
            total_picks=max(30, len(deck_tuple)),
            stats_snapshot=(fs_snap or hs_snap) if is_arena else None,
            arena_mode=arena_mode,
        )
        eff_syn = round(max(-3.0, min(4.2, float(syn_d) * 0.65)), 1)

        # Tactical context deltas (bounded, transparent)
        imm_face = _estimate_immediate_face_damage(meta, facts)
        completes_lethal = bool(missing_lethal > 0 and imm_face >= missing_lethal)
        stabilizes_danger = bool(not completes_lethal and under_heavy_pressure and _is_defensive_stabilizer(meta, facts))
        tactical_delta = 6.0 if completes_lethal else (3.2 if stabilizes_danger else 0.0)

        # Capacity penalties so overdraw/full-board choices don't blindly win ties
        hand_count = int(facts.get("hand_count") or 0)
        max_hand = int(facts.get("max_hand_size") or 10)
        friendly_minions = int(facts.get("friendly_minions") or 0)
        max_board = int(facts.get("max_board_size") or 7)
        text = _clean_text(meta.get("text"))
        ctype = str(meta.get("type") or "").upper()
        if friendly_minions >= max_board and ctype in ("MINION", "LOCATION") and cost <= int(facts.get("available_mana") or 0):
            tactical_delta -= 2.5
        if hand_count >= max_hand - 1 and _RE_DRAW.search(text):
            tactical_delta -= 2.0

        # Highlander inactivity penalty: discovering a no-duplicates payoff while remaining deck still has duplicates
        highlander_inactive = False
        if ("没有相同的牌" in text or "no duplicates" in text.lower()) and remaining_deck_counts:
            if any(int(cnt or 0) >= 2 for cnt in remaining_deck_counts.values()):
                highlander_inactive = True
                tactical_delta -= 6.5

        final_score = round(max(1.0, min(99.5, base_score + eff_syn + tactical_delta)), 1)
        fact_tags = _card_fact_tags(
            meta,
            facts,
            completes_lethal=completes_lethal,
            stabilizes_danger=stabilizes_danger,
        )
        if highlander_inactive:
            fact_tags = [{"label": "⚠ 宇宙未激活", "tone": "red"}] + list(fact_tags)[:2]
        tutor_pool = compute_discover_tutor_pool(meta, remaining_deck_counts, scorer.cards_by_id)

        scored_rows.append({
            "slot": slot,
            "card_id": cid,
            "name_zh": name_zh,
            "cost": cost,
            "rarity": str(meta.get("rarity") or "COMMON").upper(),
            "base_score": round(base_score, 1),
            "final_score": final_score,
            "base_winrate": round(float(base_wr), 1) if base_wr is not None else None,
            "inclusion_rate": inclusion_rate,
            "sample_games": sample_games,
            "curve_delta": 0.0,
            "synergy_delta": eff_syn,
            "tactical_delta": round(tactical_delta, 1),
            "fit_notes": [str(n) for n in (fit_notes or ())[:2]],
            "fact_tags": fact_tags,
            "tutor_pool": tutor_pool,
            "chosen": False,
        })

    best_tutor_pool = None
    if scored_rows:
        best_idx = max(range(len(scored_rows)), key=lambda i: scored_rows[i]["final_score"])
        scored_rows[best_idx]["chosen"] = True
        best_tutor_pool = scored_rows[best_idx].get("tutor_pool") or next(
            (r.get("tutor_pool") for r in scored_rows if r.get("tutor_pool") and r["tutor_pool"].get("items")),
            None,
        )

    tactical_note = ""
    if any(t["label"] == "可补齐斩杀" for r in scored_rows for t in r["fact_tags"]):
        tactical_note = f"检测到本回合差 {missing_lethal} 点斩杀，已高亮可直伤补齐斩杀选项"
    elif under_heavy_pressure:
        tactical_note = f"当前敌方场攻 {oppo_atk} 威胁较高，优先考虑冻结/AOE/嘲讽/回复保命"

    return {
        "active": True,
        "is_arena": bool(is_arena),
        "mode_badge": "竞技场 · 双源发现评分" if is_arena else "天梯对战 · 构筑热度+局面评估",
        "available_mana": int(facts.get("available_mana") or 0),
        "source_card_id": str(facts.get("source_card_id") or ""),
        "tactical_note": tactical_note,
        "tutor_pool": best_tutor_pool,
        "cards": scored_rows,
    }


def explain_draft_synergies(
    card_id: str,
    drafted_card_ids: list[str] | tuple[str, ...],
    cards_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return concrete already-drafted cards that share tribes, spell schools, or secret/weapon synergies."""
    cand = cards_by_id.get(str(card_id or ""))
    if not cand or not drafted_card_ids:
        return []

    cand_text = _clean_text(cand.get("text"))
    cand_races = {str(r).upper() for r in (cand.get("races") or ([cand["race"]] if cand.get("race") else [])) if r}
    cand_school = str(cand.get("spellSchool") or "").upper()
    cand_mechs = {str(m).upper() for m in (cand.get("mechanics") or ())}

    matches: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for d_cid in drafted_card_ids:
        if not d_cid or d_cid in seen_ids:
            continue
        dc = cards_by_id.get(d_cid)
        if not dc:
            continue
        d_text = _clean_text(dc.get("text"))
        d_races = {str(r).upper() for r in (dc.get("races") or ([dc["race"]] if dc.get("race") else [])) if r}
        d_school = str(dc.get("spellSchool") or "").upper()
        d_mechs = {str(m).upper() for m in (dc.get("mechanics") or ())}

        reason = ""
        for tr, zh in _TRIBE_MAP_ZH.items():
            if (tr in cand_races or "ALL" in cand_races) and zh in d_text:
                reason = f"触发「{zh}」协同"
                break
            if (tr in d_races or "ALL" in d_races) and zh in cand_text:
                reason = f"与已选「{zh}」配合"
                break
        if not reason and cand_school and cand_school in _SCHOOL_MAP_ZH:
            if _SCHOOL_MAP_ZH[cand_school] in d_text or (d_school == cand_school and "派系" in (cand_text + d_text)):
                reason = f"「{_SCHOOL_MAP_ZH[cand_school]}」派系配合"
        if not reason and "SECRET" in cand_mechs and "奥秘" in d_text:
            reason = "奥秘体系配合"
        if not reason and "SECRET" in d_mechs and "奥秘" in cand_text:
            reason = "触发奥秘配合"
        if not reason and "SPELLPOWER" in cand_mechs and str(dc.get("type") or "").upper() == "SPELL" and "伤害" in d_text:
            reason = "法强增益"

        if reason:
            seen_ids.add(d_cid)
            matches.append({
                "card_id": d_cid,
                "name_zh": str(dc.get("name") or d_cid),
                "cost": int(dc.get("cost") or 0),
                "reason": reason,
            })
            if len(matches) >= 6:
                break
    return matches
