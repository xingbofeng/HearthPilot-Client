"""Statistical + bounded deck-synergy Arena drafting engine (`PublicArenaDraftStrategy`).

Covers all modern Hearthstone Arena phases across Normal & Underground modes:
1. `HERO_PICK`: 3-hero class tier ranking from live games-weighted public stats
2. `LEGENDARY_PACKAGE_PICK`: 1st-pick Legendary + 3-card package group evaluation (`BestCardTilt`)
3. `CARD_PICK` & `REDRAFT_PICK`: Reprint-summed Leave-One-Out empirical-Bayes `drawn_win_rate`
   mapped via normal-CDF-matched Logistic (0-100) + decaying ridge-calibrated offline backstop
   + class-aware full-deck-room minion curve, bidirectional tribal/school/secret/spell-damage
   synergy, and class-availability-damped dead-card / quest levers
4. `REDRAFT_CUT`: Underground post-loss 35-cut-5 marginal deck evaluation
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Optional

from hpc_protocol import (
    ArenaDraftProvider,
    DraftCandidateEval,
    DraftDecision,
    DraftObservation,
)

from ..paths import resolve_project_root, resolve_runtime_root
from .firestone_feed import FirestoneArenaStatsFeed, default_firestone_arena_feed
from .hsreplay_feed import (
    ARENA_CLASSES,
    CLASS_ZH_LABELS,
    MIN_STAT_GAMES,
    SHRINK_GAMES_ALL,
    SHRINK_GAMES_CLASS,
    ArenaStatsSnapshot,
    CardArenaStat,
    HsReplayArenaStatsFeed,
    _median_and_mad_sigma,
    default_arena_stats_feed,
    is_paladin_aura_card,
    leave_one_out_target,
    logistic_score,
    merge_card_stats,
    shrink_winrate,
)

# 7-bucket (0-1, 2, 3, 4, 5, 6, 7+) target minion distribution over a 30-card Arena deck,
# differentiated by class tempo archetype (aligned with modern 5-drop value & 7+ cap meta).
_TARGET_MINION_CURVE_SHARES: dict[int, float] = {
    1: 0.08,
    2: 0.22,
    3: 0.20,
    4: 0.18,
    5: 0.15,
    6: 0.10,
    7: 0.07,
}
_EXPECTED_TOTAL_MINIONS = 19.0
_TEMPO_CURVE_SHARES: dict[int, float] = {
    1: 0.12,
    2: 0.26,
    3: 0.22,
    4: 0.17,
    5: 0.12,
    6: 0.07,
    7: 0.04,
}
_CONTROL_CURVE_SHARES: dict[int, float] = {
    1: 0.07,
    2: 0.20,
    3: 0.19,
    4: 0.18,
    5: 0.16,
    6: 0.11,
    7: 0.09,
}
# (curve_shares, expected_minions, min_minion_ratio_floor)
_CLASS_CURVE_PROFILES: dict[str, tuple[dict[int, float], float, float]] = {
    "HUNTER": (_TEMPO_CURVE_SHARES, 20.0, 0.50),
    "DEMONHUNTER": (_TEMPO_CURVE_SHARES, 19.5, 0.48),
    "ROGUE": (_TEMPO_CURVE_SHARES, 19.5, 0.48),
    "MAGE": (_CONTROL_CURVE_SHARES, 17.5, 0.42),
    "PRIEST": (_CONTROL_CURVE_SHARES, 17.5, 0.42),
    "WARRIOR": (_CONTROL_CURVE_SHARES, 18.0, 0.44),
    "WARLOCK": (_CONTROL_CURVE_SHARES, 18.0, 0.44),
}
_DEFAULT_CURVE_PROFILE: tuple[dict[int, float], float, float] = (
    _TARGET_MINION_CURVE_SHARES,
    _EXPECTED_TOTAL_MINIONS,
    0.46,
)

# Bounded fuzzy tie-break caps (on Logistic 1sigma ~= 34.6 pts scale, +-4.0 is ~0.115 sigma:
# keeps unattended auto-draft curves healthy without overriding real win-rate bombs).
_MAX_CURVE_BONUS = 2.8
_MAX_CURVE_PENALTY = 3.0
_MAX_FUZZY_SYNERGY = 3.0
_MAX_FUZZY_COMBINED = 4.0

# Multi-source reliability fusion constants (Firestone + HSReplay ONLY; HSBox is strictly excluded).
_FUSION_K_EFF = 250.0
_FUSION_PRIOR_UNDERGROUND = (0.60, 0.40)  # (Firestone full-patch, HSReplay 4-day)
_FUSION_PRIOR_NORMAL = (0.85, 0.15)  # Firestone matches exact Normal pool; HSReplay free is Underground-only
_OUTSIDE_BUCKET_MIN_GAMES = 100
_OUTSIDE_BUCKET_MIN_DIFF = 0.8
_OUTSIDE_BUCKET_FACTOR = 0.6
_OUTSIDE_BUCKET_CAP = 2.0
_HIGH_WIN_PICK_MIN_OFFERED = 50
_HIGH_WIN_PICK_CAP = 1.5
_PKG_MEASURED_BLEND_WEIGHT = 0.55

# Separate structural dead-card & quest levers (allowed past the fuzzy clamp).
_QUEST_PENALTY = 6.0
_SIDEQUEST_FACTOR = 0.5
_MAX_DEAD_CARD_PENALTY = 7.0
_DEAD_BODY_FACTOR = 0.25
_DEAD_BODY_STATLINE_FLOOR = -4
_DEAD_ENOUGH_MEMBERS = 2.0
_DEAD_AVAILABILITY_FLOOR = 0.25

# Offline standardized ridge-calibrated backstop weights reproduced by
# `python -m hpc_strategies.arena.fit_ridge` (alpha=300, min_games=100, min_unique_cards=40,
# authentic non-fallback drawn_win_rate, shared `_extract_ridge_features` with multi-class support;
# rare subclasses <40 unique cards such as Locations/Poisonous/weapon_value excluded).
_MODEL_ONLY_SHRINK = 0.35
_HEURISTIC_POINTS_PER_SD = 15.0
_RIDGE_INTERCEPT = 2.4513
_RIDGE_ANCHOR_MEDIAN = 1.7093
_RIDGE_ANCHOR_SIGMA = 0.6466
_RIDGE_WEIGHTS: dict[str, float] = {
    "attack": -0.024,
    "cost": 0.0374,
    "has_tribe": -0.6735,
    "is_minion": -0.0209,
    "is_neutral": -1.1916,
    "is_spell": -0.5419,
    "is_weapon": -0.1897,
    "kw_battlecry": 0.3924,
    "kw_discover": -0.0253,
    "kw_lifesteal": 0.2638,
    "kw_taunt": -0.8289,
    "stat_per_mana": -0.0763,
    "statline": 0.0632,
    "tx_aoe": 0.0243,
    "tx_damage_amt": -0.0468,
    "tx_destroy": -0.9388,
    "tx_dmg_per_mana": 0.0775,
    "tx_draw": -0.714,
    "tx_gain_card": -0.1808,
    "tx_mana_cheat": 0.13,
    "tx_persistent": -0.1253,
    "tx_random": -0.5376,
    "tx_summon": 0.3123,
}

# Offline fallback class order when completely offline with zero cached stats
_OFFLINE_CLASS_PRIOR_SCORE: dict[str, float] = {
    "DEATHKNIGHT": 64.0,
    "MAGE": 56.0,
    "PALADIN": 55.0,
    "SHAMAN": 54.0,
    "ROGUE": 53.0,
    "WARLOCK": 53.0,
    "HUNTER": 52.0,
    "WARRIOR": 51.0,
    "PRIEST": 49.0,
    "DRUID": 48.0,
    "DEMONHUNTER": 46.0,
}

_TRIBE_ZH_LABELS: dict[str, str] = {
    "DRAGON": "龙",
    "MECHANICAL": "机械",
    "ELEMENTAL": "元素",
    "BEAST": "野兽",
    "DEMON": "恶魔",
    "PIRATE": "海盗",
    "MURLOC": "鱼人",
    "UNDEAD": "亡灵",
    "NAGA": "纳迦",
    "TOTEM": "图腾",
    "QUILBOAR": "野猪人",
    "DRAENEI": "德莱尼",
}

# Raw regex word tokens per tribe; DRAGON guards against Beast dinosaurs/dragonhawks (迅猛龙/暴龙/变色龙/龙鹰...).
_TRIBE_REGEX_WORDS: dict[str, str] = {
    "DRAGON": r"(?<![迅猛暴恐剑色手雷角王甲鱼颈腕蛋鹰])龙(?!鹰|虾)",
    "MECHANICAL": r"机械",
    "ELEMENTAL": r"元素",
    "BEAST": r"野兽",
    "DEMON": r"恶魔",
    "PIRATE": r"海盗",
    "MURLOC": r"鱼人",
    "UNDEAD": r"亡灵",
    "NAGA": r"纳迦",
    "TOTEM": r"图腾",
    "QUILBOAR": r"野猪人",
    "DRAENEI": r"德莱尼",
}

_SPELL_SCHOOL_ZH: dict[str, str] = {
    "FIRE": "火焰",
    "FROST": "冰霜",
    "ARCANE": "奥术",
    "NATURE": "自然",
    "HOLY": "神圣",
    "SHADOW": "暗影",
    "FEL": "邪能",
}

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
# Heal Blizzard tooltip line-wraps (`\n`) & stray spaces inside Chinese phrases without merging English words.
_CJK_BREAK_RE = re.compile(
    r"(?<=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef\d$#])[ \t\r\n]+(?=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef$#])"
    r"|(?<=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])[ \t\r\n]+(?=\d)"
)
_ZH_DMG_RE = re.compile(
    r"造成\s*\$?(\d+)\s*(?:到\s*\$?(\d+)\s*)?点(?:[^。！？]{0,12})?伤害|deals?\s+\$?(\d+)\s+damage",
    re.IGNORECASE,
)
_ZH_DAMAGE_SPELL_RE = re.compile(r"造成(?:\$?\d+|等同于[^。！？]{1,16}的|等量的)[^。！？]{0,10}伤害")
_ZH_HEAL_RE = re.compile(r"恢复\s*#?(\d+)\s*点生命值|restore\s+#?(\d+)\s+health", re.IGNORECASE)
_ZH_ARMOR_RE = re.compile(r"获得\s*(\d+)\s*点护甲值|\d+\s+armor", re.IGNORECASE)

# Split clauses on sentence punctuation only (NEVER on `\n`, which Blizzard uses for mid-sentence tooltip wraps).
_CLAUSE_SPLIT_RE = re.compile(r"[。！？.!]+")
_SUBCLAUSE_SPLIT_RE = re.compile(r"[。！？，,;；.!]+")
_QUOTED_EFFECT_RE = re.compile(r"[“\"][^”\"]*[”\"]")
_ENEMY_SUBJECT_RE = re.compile(r"(?:你的对手|敌方)[^。！？，,;；]{0,16}")
_ZH_QUEST_HEAD_RE = re.compile(r"^(?:任务线|任务)\s*[:：]")
_ZH_SIDEQUEST_HEAD_RE = re.compile(r"^支线任务\s*[:：]")
_ZH_SHORT_BASE_RE = re.compile(r"^抽(?:一|二|两|三|四|五|\d+)张牌$")
_ZH_COND_COMMA_RE = re.compile(r"[，,]\s*(?:如果|若|从你的牌库|使你)")
_ZH_COND_START_RE = re.compile(r"^(?:如果|若|当|每当|除非|在你的|在你|每有一个)")
_ZH_SPELLPOWER_ENABLER_RE = re.compile(r"(?:法术伤害\s*\+\d+|(?:拥有|获得)法术伤害\s*\+)")
_CONTINUATION_CLAUSE_RE = re.compile(
    r"^(?:它|它们|其|该|这些|那些|使其|并使其|并且它|此牌|这张牌|持续\s*\d+|过载|流放\s*[:：]|锻造\s*[:：]|it\b|they\b|them\b|its\b|their\b|this\b)",
    re.IGNORECASE,
)
_CONTINUATION_ANYWHERE_RE = re.compile(
    r"(?:它的|它们的|它们|其法力|其属性|其复制|该随从|该牌|这两张|这两个|重复一次|重复此效果|改为|便获得|再召唤|再次召唤|将其|使其)"
)

# Precompiled per-tribe & per-category deck-dependency whitelists + generation vetoes (zhCN).
_ZH_OWN_ZONE_TEMPLATES: tuple[str, ...] = (
    r"从你的牌库中(?:抽|发现|置入|召唤)[^。！？，,.\n]{0,24}{w}",
    r"手牌中(?:的|每有一张|另一张|法力值消耗)?[^。！？，,.\n]{0,16}{w}",
    r"牌库中(?:的|所有|每张)?[^。！？，,.\n]{0,16}{w}",
    r"(?:手牌|牌库|战场)[，,和与及上的]{1,10}{w}",
    r"(?:使|将)[^。！？，,.\n]{0,12}{w}[^。！？，,.\n]{0,8}从你的牌库",
)
_ZH_DEP_TEMPLATES: tuple[str, ...] = (
    *_ZH_OWN_ZONE_TEMPLATES,
    r"你的(?:其他|其余)?(?:所有)?[^。！？，,.\n]{0,8}{w}",
    r"如果你(?:控制|的手牌中有|在上一回合使用过|在上个回合使用过|在本局对战中使用过|在本牌在你手中时使用过)[^。！？，,.\n]{0,14}{w}",
    r"若你(?:控制|手牌中有)[^。！？，,.\n]{0,14}{w}",
    r"在(?:上个|上一)回合每使用[^。！？，,.\n]{0,10}{w}",
    r"(?:每有一个)?你使用过[^。！？，,.\n]{0,10}{w}",
    r"在你使用[^。！？，,.\n]{0,10}{w}牌?后",
    r"你使用的下一(?:张|个)[^。！？，,.\n]{0,8}{w}",
    r"你每有一个[^。！？，,.\n]{0,8}{w}",
    r"每有一个友方[^。！？，,.\n]{0,8}{w}",
    r"友方[^。！？，,.\n]{0,8}{w}",
    r"抽(?:一张|两张|三张|取)?[^。！？，,.\n]{0,10}{w}",
    r"下一(?:张|个){w}",
    r"每当你(?:使用|召唤)[^。！？，,.\n]{0,10}{w}",
    r"每召唤[^。！？，,.\n]{0,6}{w}",
    r"(?:本局对战中死亡的|死亡的(?:你的|友方))[^。！？，,.\n]{0,12}{w}",
)
_ZH_GEN_TEMPLATES: tuple[str, ...] = (
    r"(?<!每)(?<!每当你)(?<!当你)召唤(?![^。！？.\n]{0,24}(?:本局对战中死亡的|死亡的(?:你的|友方)))[^。！？.\n]{0,32}{w}",
    r"(?<!牌库中)(?:发现|随机获取|置入你的手牌|获取(?:一张|两张|三张|\d+张)?(?:随机)?|填满你的面板|填满你的手牌|洗入你的牌库)[^。！？.\n]{0,24}{w}",
    r"随机(?:获取|召唤|施放|获得|将|一张|两张|三张|\d+张|的)[^。！？，,.\n]{0,14}{w}",
    r"为你的对手[^。！？.\n]{0,16}{w}",
    r"(?:洗入你的牌库|置于你的牌库底|置于你的牌库顶)[^。！？.\n]{0,10}{w}",
)
_ZH_OTHER_OR_EXTERNAL_TEMPLATES: tuple[str, ...] = (
    r"其他[^。！？，,.\n]{0,4}{w}",
    r"另一张[^。！？，,.\n]{0,8}{w}",
    r"手牌中[^。！？，,.\n]{0,12}{w}",
    r"牌库中[^。！？，,.\n]{0,12}{w}",
    r"(?:上个|上一)回合[^。！？，,.\n]{0,12}{w}",
    r"在本局对战中[^。！？，,.\n]{0,14}{w}",
)


_ZH_HIGHLANDER_STARTING_RE = re.compile(
    r"如果你的套牌里没有(?:相同|重复)的牌|if your deck started with no duplicates",
    re.IGNORECASE,
)
_ZH_HIGHLANDER_CURRENT_RE = re.compile(
    r"如果你的牌库里没有(?:相同|重复)的牌|if your deck has no duplicates",
    re.IGNORECASE,
)
_HIGHLANDER_STRICT_BREAK_PENALTY = 70.0
_HIGHLANDER_CLASSIC_BREAK_PENALTY = 48.0
_HIGHLANDER_EXTRA_DUP_PENALTY = 24.0
_HIGHLANDER_REDRAFT_BREAK_PENALTY = 85.0
_HIGHLANDER_REDRAFT_EXTRA_DUP_PENALTY = 75.0
_HIGHLANDER_ALREADY_DUPED_STRICT_PENALTY = 45.0
_HIGHLANDER_ALREADY_DUPED_CLASSIC_STEP = 18.0


def classify_highlander_card(card: Optional[dict[str, Any]]) -> Optional[str]:
    """Return `'starting_deck'` or `'current_deck'` if `card` has a no-duplicates (宇宙) condition, else None."""
    if not card:
        return None
    text = _clean_card_text(card.get("text"))
    if not text:
        return None
    if _ZH_HIGHLANDER_STARTING_RE.search(text):
        return "starting_deck"
    if _ZH_HIGHLANDER_CURRENT_RE.search(text):
        return "current_deck"
    return None


def _compile_word_pattern(
    word_regex: str,
) -> tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str], re.Pattern[str], re.Pattern[str]]:
    word_grp = f"(?:{word_regex})"
    dep = re.compile("|".join(tpl.replace("{w}", word_grp) for tpl in _ZH_DEP_TEMPLATES))
    gen = re.compile("|".join(tpl.replace("{w}", word_grp) for tpl in _ZH_GEN_TEMPLATES))
    own_zone = re.compile("|".join(tpl.replace("{w}", word_grp) for tpl in _ZH_OWN_ZONE_TEMPLATES))
    external = re.compile("|".join(tpl.replace("{w}", word_grp) for tpl in _ZH_OTHER_OR_EXTERNAL_TEMPLATES))
    mention = re.compile(word_grp)
    return dep, gen, mention, own_zone, external


_TRIBE_PATTERNS: dict[
    str, tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str], re.Pattern[str], re.Pattern[str]]
] = {tr: _compile_word_pattern(word_re) for tr, word_re in _TRIBE_REGEX_WORDS.items()}
_SECRET_PATTERNS = _compile_word_pattern(r"奥秘")
_AURA_PATTERNS = _compile_word_pattern(r"光环")

_ALL_SCHOOL_WORDS = "|".join(_SPELL_SCHOOL_ZH.values())
_SCHOOL_PATTERNS: dict[str, tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]] = {
    sch: (
        re.compile(f"{zh}(?:法术|(?:[、，,和与或]|{_ALL_SCHOOL_WORDS}){{1,12}}法术)"),
        re.compile(
            f"(?<!牌库中)(?:发现|随机获取|随机施放|置入你的手牌|获取(?:一张|两张|三张|\\d+张)?随机|用随机)[^。！？.\\n]{{0,18}}{zh}法术"
            f"|用随机[^。！？.\\n]{{0,14}}{zh}法术[^。！？.\\n]{{0,8}}填满你的手牌"
        ),
        re.compile(f"(?:从你的牌库中|牌库中|手牌中)[^。！？，,.\\n]{{0,12}}{zh}法术"),
    )
    for sch, zh in _SPELL_SCHOOL_ZH.items()
}


def _norm_name(text: Any) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text)).lower()
    return "".join(ch for ch in s if ch.isalnum())


def _clean_card_text(raw: Any) -> str:
    if not raw:
        return ""
    no_tags = _HTML_TAG_RE.sub("", str(raw)).replace("[x]", "")
    healed = _CJK_BREAK_RE.sub("", no_tags)
    return _WHITESPACE_RE.sub(" ", healed).strip()


def _normalize_race(raw_race: Any) -> str:
    ru = str(raw_race or "").strip().upper()
    if ru == "MECH":
        return "MECHANICAL"
    if ru == "PET":
        return "BEAST"
    return ru


def _curve_bucket(cost: int) -> int:
    if cost <= 1:
        return 1
    if cost >= 7:
        return 7
    return cost


def _is_deck_dependent(
    text: str,
    dep_re: re.Pattern[str],
    gen_re: re.Pattern[str],
    own_zone_re: Optional[re.Pattern[str]] = None,
    *,
    split_commas: bool = True,
) -> bool:
    if not text:
        return False
    splitter = _SUBCLAUSE_SPLIT_RE if split_commas else _CLAUSE_SPLIT_RE
    for sub in splitter.split(text):
        sc = _ENEMY_SUBJECT_RE.sub("", sub).strip()
        if not sc:
            continue
        # Explicit own-deck / own-hand tutor or copy ALWAYS wins over generic generation verbs (e.g. "从你的牌库中召唤")
        if own_zone_re is not None and own_zone_re.search(sc):
            return True
        if dep_re.search(sc) and not gen_re.search(sc):
            return True
    return False


def _is_spellpower_enabler(mechs: set[str], text: str) -> bool:
    if "SPELLPOWER" in mechs:
        return True
    return bool(text and _ZH_SPELLPOWER_ENABLER_RE.search(text))


def _is_spellpower_beneficiary(ctype: str, mechs: set[str], text: str) -> bool:
    if ctype != "SPELL":
        return False
    if "AFFECTED_BY_SPELL_POWER" in mechs:
        return True
    if not text:
        return False
    if "受法术伤害加成" in text:
        return True
    # Ignore quoted buff/aura effects granted to a minion/character (e.g. 咒怨纪念品 / 天神下凡形态)
    unquoted = _QUOTED_EFFECT_RE.sub("", text)
    return bool(_ZH_DMG_RE.search(unquoted) or _ZH_DAMAGE_SPELL_RE.search(unquoted))


def _has_unconditional_clause(
    raw_text: str,
    mention_re: re.Pattern[str],
    dep_re: Optional[re.Pattern[str]] = None,
    gen_re: Optional[re.Pattern[str]] = None,
) -> bool:
    """True if the card carries an independent base effect sentence that plays even without the missing tribe/category."""
    if not raw_text:
        return False
    cleaned = _clean_card_text(raw_text)

    def _is_standalone_segment(seg: str) -> bool:
        body = re.sub(
            r"^(?:(?:嘲讽|圣盾|突袭|冲锋|吸血|风怒|剧毒|潜行|复生|扰魔|可交易|回溯|奇闻|微缩)\s*)*(?:战吼|亡语|连击|抉择|法术迸发|快枪)\s*[:：]\s*",
            "",
            seg.strip(" ，,;；:："),
        )
        if not body or body.startswith(("(", "（")):
            return False
        if _CONTINUATION_CLAUSE_RE.match(body) or _CONTINUATION_ANYWHERE_RE.search(body):
            return False
        if _ZH_SHORT_BASE_RE.match(body) and not mention_re.search(body):
            return True
        cjk_chars = sum(1 for ch in body if "\u4e00" <= ch <= "\u9fff")
        min_len = 5 if cjk_chars >= 3 else 10
        if len(body) < min_len:
            return False
        if not mention_re.search(body):
            return True
        if gen_re is not None and gen_re.search(body) and (dep_re is None or not dep_re.search(body)):
            return True
        return False

    for part in _CLAUSE_SPLIT_RE.split(cleaned):
        clause = part.strip(" ，,;；:：")
        if not clause or clause.startswith(("(", "（")):
            continue
        if _is_standalone_segment(clause):
            return True
        # Handle base effect followed by a conditional comma rider (e.g. "对一个随从造成2点伤害，如果该随从是友方恶魔，...")
        m_cond = _ZH_COND_COMMA_RE.search(clause)
        if m_cond is not None:
            prefix = clause[: m_cond.start()].strip(" ，,;；:：")
            if prefix and not _ZH_COND_START_RE.match(prefix) and _is_standalone_segment(prefix):
                return True
    return False


def _extract_ridge_features(card: dict[str, Any]) -> dict[str, float]:
    """Extract metadata features matching the offline ridge model."""
    ctype = str(card.get("type") or "MINION").upper()
    cost = max(0, int(card.get("cost") or 0))
    atk = int(card.get("attack") or 0)
    hp = (
        int(card.get("durability") or card.get("health") or 0)
        if ctype == "WEAPON"
        else int(card.get("health") or 0)
    )
    mechs = {str(m).upper() for m in (card.get("mechanics") or ())}
    text = _clean_card_text(card.get("text"))

    f: dict[str, float] = {
        "cost": float(cost),
        "attack": float(atk),
        "health": float(hp),
    }
    if ctype == "MINION":
        f["is_minion"] = 1.0
        f["statline"] = float((atk + hp) - (2 * cost + 1))
        f["stat_per_mana"] = float(atk + hp) / float(cost + 1)
    elif ctype == "SPELL":
        f["is_spell"] = 1.0
    elif ctype == "WEAPON":
        f["is_weapon"] = 1.0
        f["weapon_value"] = float(atk * max(1, hp) - (2 * cost + 1))
    elif ctype == "LOCATION":
        f["is_loc"] = 1.0

    raw_classes = card.get("classes")
    has_multi_class = isinstance(raw_classes, list) and len(raw_classes) > 0
    if not has_multi_class and str(card.get("cardClass") or "NEUTRAL").upper() == "NEUTRAL":
        f["is_neutral"] = 1.0
    if card.get("races") or card.get("race"):
        f["has_tribe"] = 1.0

    for fname, mk, zh in (
        ("kw_taunt", "TAUNT", "嘲讽"),
        ("kw_divine_shield", "DIVINE_SHIELD", "圣盾"),
        ("kw_rush", "RUSH", "突袭"),
        ("kw_charge", "CHARGE", "冲锋"),
        ("kw_lifesteal", "LIFESTEAL", "吸血"),
        ("kw_windfury", "WINDFURY", "风怒"),
        ("kw_poisonous", "POISONOUS", "剧毒"),
        ("kw_battlecry", "BATTLECRY", "战吼"),
        ("kw_deathrattle", "DEATHRATTLE", "亡语"),
        ("kw_discover", "DISCOVER", "发现"),
        ("kw_reborn", "REBORN", "复生"),
        ("kw_stealth", "STEALTH", "潜行"),
        ("kw_spellpower", "SPELLPOWER", "法术伤害"),
        ("kw_combo", "COMBO", "连击"),
        ("kw_secret", "SECRET", "奥秘"),
        ("kw_freeze", "FREEZE", "冻结"),
        ("kw_tradeable", "TRADEABLE", "可交易"),
    ):
        if mk in mechs or (zh in text):
            f[fname] = 1.0

    if "抽" in text and "牌" in text:
        f["tx_draw"] = 1.0
    if "消灭" in text:
        f["tx_destroy"] = 1.0
    if "所有敌方" in text or "所有随从" in text or "所有敌人" in text:
        f["tx_aoe"] = 1.0
    if "召唤" in text:
        f["tx_summon"] = 1.0
    if "置入你的手牌" in text or "获取" in text or "复制" in text:
        f["tx_gain_card"] = 1.0
    if "法力值消耗减少" in text or "法力值消耗为（0）" in text:
        f["tx_mana_cheat"] = 1.0
    if "回合结束时" in text or "回合开始时" in text or "每当你" in text or "在你使用" in text:
        f["tx_persistent"] = 1.0
    if "随机" in text:
        f["tx_random"] = 1.0
    if "变形" in text:
        f["tx_transform"] = 1.0
    if "沉默" in text:
        f["tx_silence"] = 1.0

    dmg_vals = [int(g) for tup in _ZH_DMG_RE.findall(text) for g in tup if g]
    if dmg_vals:
        mx = max(dmg_vals)
        f["tx_damage_amt"] = float(mx)
        f["tx_dmg_per_mana"] = float(mx) / float(cost + 1)
    heal_vals = [int(g1 or g2) for g1, g2 in _ZH_HEAL_RE.findall(text) if (g1 or g2)]
    if heal_vals:
        f["tx_restore_amt"] = float(max(heal_vals))
    if _ZH_ARMOR_RE.search(text):
        f["tx_armor"] = 1.0
    return f


def _discover_default_cards_by_id() -> dict[str, dict[str, Any]]:
    env_cards = os.environ.get("HPC_CARDS_JSON", "").strip()
    proj_root = resolve_project_root()
    candidates: list[Path] = []
    if env_cards:
        candidates.append(Path(env_cards).expanduser())
    candidates.append(resolve_runtime_root() / "cards.json")
    candidates.append(proj_root / "cards.json")
    pkg_dir = proj_root / "packages"
    if pkg_dir.is_dir():
        candidates.extend(sorted(pkg_dir.glob("*/src/*/assets/cards.json")))
    for path in candidates:
        try:
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    return {
                        str(item["id"]): item
                        for item in raw
                        if isinstance(item, dict) and item.get("id")
                    }
        except Exception:
            continue
    return {}


class PublicArenaDraftStrategy(ArenaDraftProvider):
    """Cross-platform Arena draft provider supporting multi-source fusion (Firestone + HSReplay),
    Firestone-only, or HSReplay-only statistical scoring + `cards.json` curve & synergy fit.
    """

    provider_id = "hsreplay_public"

    def __init__(
        self,
        *,
        feed: Optional[HsReplayArenaStatsFeed] = None,
        firestone_feed: Optional[FirestoneArenaStatsFeed] = None,
        draft_source: Optional[str] = None,
        cards_by_id: Optional[dict[str, dict[str, Any]]] = None,
        allow_network: bool = True,
        enable_outside_bucket_debias: bool = True,
        enable_high_win_pick_tiebreak: bool = True,
        enable_package_winrate_blend: bool = True,
    ) -> None:
        if draft_source is None:
            # Preserve legacy behavior when caller explicitly injects a single HSReplay `feed`
            # without passing `firestone_feed` or `draft_source`.
            resolved_source = "hsreplay" if (feed is not None and firestone_feed is None) else "fusion"
        else:
            norm = str(draft_source).strip().lower()
            resolved_source = norm if norm in ("fusion", "firestone", "hsreplay") else "fusion"

        self.draft_source: str = resolved_source
        self.provider_id = (
            "arena_fusion"
            if resolved_source == "fusion"
            else ("firestone_public" if resolved_source == "firestone" else "hsreplay_public")
        )
        self.feed = feed if feed is not None else default_arena_stats_feed()
        if firestone_feed is not None:
            self.firestone_feed: Optional[FirestoneArenaStatsFeed] = firestone_feed
        elif resolved_source in ("fusion", "firestone"):
            self.firestone_feed = default_firestone_arena_feed()
        else:
            self.firestone_feed = None
        self._cards_by_id = cards_by_id
        self._allow_network = bool(allow_network)
        self._enable_outside_bucket_debias = bool(enable_outside_bucket_debias)
        self._enable_high_win_pick_tiebreak = bool(enable_high_win_pick_tiebreak)
        self._enable_package_winrate_blend = bool(enable_package_winrate_blend)
        self._reprint_groups: Optional[dict[str, tuple[str, ...]]] = None
        self._hw_pick_median_cache: dict[tuple[int, str], float] = {}

    @property
    def cards_by_id(self) -> dict[str, dict[str, Any]]:
        if self._cards_by_id is None:
            self._cards_by_id = _discover_default_cards_by_id()
        return self._cards_by_id

    def _ensure_reprint_groups(self) -> dict[str, tuple[str, ...]]:
        if self._reprint_groups is not None:
            return self._reprint_groups
        by_identity: dict[tuple[str, str, str, int], list[str]] = {}
        for cid, card in self.cards_by_id.items():
            if not card.get("collectible"):
                continue
            if cid.startswith(("HERO_", "VAN_")) or str(card.get("set") or "").upper() == "VANILLA":
                continue
            raw_classes = card.get("classes")
            if isinstance(raw_classes, list) and raw_classes:
                cls_sig = "/".join(sorted(str(x).upper() for x in raw_classes if x))
            else:
                cls_sig = str(card.get("cardClass") or "NEUTRAL").upper()
            raw_cost = card.get("cost")
            try:
                cost_sig = int(raw_cost) if raw_cost is not None else -1
            except (TypeError, ValueError):
                cost_sig = -1
            key = (
                _norm_name(card.get("name")),
                cls_sig,
                str(card.get("type") or "").upper(),
                cost_sig,
            )
            if key[0]:
                by_identity.setdefault(key, []).append(cid)
        mapping: dict[str, tuple[str, ...]] = {}
        for group in by_identity.values():
            tup = tuple(sorted(group))
            for cid in tup:
                mapping[cid] = tup
        self._reprint_groups = mapping
        return mapping

    def card_name_zh(self, card_id: str) -> str:
        cid = str(card_id or "").strip().upper()
        if cid in CLASS_ZH_LABELS:
            return CLASS_ZH_LABELS[cid]
        card = self.cards_by_id.get(card_id) or self.cards_by_id.get(cid)
        if card and card.get("name"):
            return str(card["name"]).strip()
        return card_id

    # --------------------------------------------------------- Offline Ridge Heuristic Backstop
    def _heuristic_display_score(self, card_id: str) -> Optional[float]:
        """Unshrunk 0-100 ridge-calibrated score (`15 pts / robust SD`); abstains (`None`) on HERO cards."""
        card = self.cards_by_id.get(card_id)
        if not card:
            return None
        ctype = str(card.get("type") or "MINION").upper()
        if ctype == "HERO" or str(card_id).startswith("HERO_"):
            return None
        feats = _extract_ridge_features(card)
        raw = _RIDGE_INTERCEPT + sum(_RIDGE_WEIGHTS.get(k, 0.0) * v for k, v in feats.items())
        display = 50.0 + _HEURISTIC_POINTS_PER_SD * (raw - _RIDGE_ANCHOR_MEDIAN) / _RIDGE_ANCHOR_SIGMA
        return max(5.0, min(95.0, display))

    def heuristic_base_score(self, card_id: str) -> float:
        """Compute strongly shrunk (`0.35`) offline 0-100 metadata score when empirical stats are absent."""
        display = self._heuristic_display_score(card_id)
        if display is None:
            return 50.0
        shrunk = 50.0 + _MODEL_ONLY_SHRINK * (display - 50.0)
        return max(20.0, min(80.0, shrunk))

    # --------------------------------------------------------- Empirical Stat Lookup
    def _merge_reprints_in_bucket(
        self,
        bucket: dict[str, CardArenaStat],
        candidates: list[str],
    ) -> tuple[Optional[CardArenaStat], Optional[str]]:
        """Sum counts across distinct unmerged printings in `bucket` using explicit `source_card_ids` (not `id()`)."""
        merged: Optional[CardArenaStat] = None
        seen_source_ids: set[str] = set()
        for cid in candidates:
            st = bucket.get(cid)
            if st is None:
                continue
            src_ids = st.effective_source_ids()
            if all(sid in seen_source_ids for sid in src_ids):
                continue
            seen_source_ids.update(src_ids)
            merged = st if merged is None else merge_card_stats(merged, st)
        return merged, (merged.card_id if merged is not None else None)

    def _lookup_card_stats(
        self,
        snap: Optional[ArenaStatsSnapshot],
        card_id: str,
        hero_class: str,
    ) -> tuple[Optional[CardArenaStat], Optional[CardArenaStat], tuple[Optional[float], int, bool], str]:
        """Return `(class_stat, all_stat, (other_wr, other_games, other_is_fallback), resolved_id)`."""
        if snap is None or not snap.pool_card_ids or not card_id:
            return None, None, (None, 0, False), card_id
        cls_key = str(hero_class or "").strip().upper()
        cls_bucket = snap.per_class.get(cls_key) or {}

        candidates = [card_id]
        for alt_id in self._ensure_reprint_groups().get(card_id, ()):
            if alt_id not in candidates:
                candidates.append(alt_id)
        for alt_id in snap.reprint_groups.get(card_id, ()):
            if alt_id not in candidates:
                candidates.append(alt_id)

        cls_st, best_cls_id = self._merge_reprints_in_bucket(cls_bucket, candidates)
        all_st, best_all_id = self._merge_reprints_in_bucket(snap.all_cards, candidates)

        # Aggregate independent out-of-class stats directly from `snap.per_class` (avoids subtracting
        # mismatched inclusion-game denominators from `ALL.drawn_win_rate`).
        auth_wsum = 0.0
        auth_games = 0
        fb_wsum = 0.0
        fb_games = 0
        for other_cls, other_bucket in snap.per_class.items():
            if other_cls == cls_key:
                continue
            o_st, _ = self._merge_reprints_in_bucket(other_bucket, candidates)
            if o_st is None or o_st.num_games <= 0:
                continue
            if not o_st.drawn_win_rate_is_fallback:
                auth_wsum += o_st.drawn_win_rate * o_st.num_games
                auth_games += o_st.num_games
            else:
                fb_wsum += o_st.drawn_win_rate * o_st.num_games
                fb_games += o_st.num_games

        if auth_games > 0:
            other_info: tuple[Optional[float], int, bool] = (auth_wsum / float(auth_games), auth_games, False)
        elif fb_games > 0:
            other_info = (fb_wsum / float(fb_games), fb_games, True)
        else:
            # No other class buckets present (e.g. ALL-only synthetic payload): recover remainder cleanly if ALL > cls
            n_cls = cls_st.num_games if (cls_st is not None and cls_st.num_games > 0) else 0
            if all_st is not None and all_st.num_games > n_cls:
                rem = all_st.num_games - n_cls
                if n_cls == 0:
                    other_info = (all_st.drawn_win_rate, all_st.num_games, all_st.drawn_win_rate_is_fallback)
                else:
                    raw_loo = leave_one_out_target(
                        all_st.drawn_win_rate,
                        all_st.num_games,
                        cls_st.drawn_win_rate if cls_st is not None else all_st.drawn_win_rate,
                        n_cls,
                        fallback=-1.0,
                        min_games=1,
                    )
                    if 0.0 <= raw_loo <= 100.0:
                        other_info = (raw_loo, rem, all_st.drawn_win_rate_is_fallback)
                    else:
                        other_info = (None, 0, False)
            else:
                other_info = (None, 0, False)

        resolved = (
            best_cls_id
            if (cls_st is not None and cls_st.num_games > 0 and best_cls_id)
            else (best_all_id or best_cls_id or card_id)
        )
        return cls_st, all_st, other_info, resolved

    def score_single_card_base(
        self,
        card_id: str,
        hero_class: str,
        snap: Optional[ArenaStatsSnapshot],
    ) -> tuple[float, Optional[float], Optional[float], int, bool, str]:
        """Return `(base_score_0_100, authentic_drawn_wr, deck_wr, display_games, from_public, resolved_id)`.

        Uses one unified continuous empirical-Bayes posterior across all positive sample sizes so
        crossing `MIN_STAT_GAMES` (9 -> 10) or remainder thresholds never causes a score cliff.
        """
        heur_display = self._heuristic_display_score(card_id)
        heur_only = 50.0 if heur_display is None else (50.0 + _MODEL_ONLY_SHRINK * (heur_display - 50.0))

        cls_st, all_st, (other_wr, other_games, other_fb), resolved_id = self._lookup_card_stats(
            snap, card_id, hero_class
        )
        n_cls = cls_st.num_games if (cls_st is not None and cls_st.num_games > 0) else 0

        if snap is None or not snap.pool_card_ids or (n_cls <= 0 and other_games <= 0):
            return max(20.0, min(80.0, heur_only)), None, None, 0, False, resolved_id

        pool_med = snap.pool_median_drawn_wr
        pool_sig = max(0.5, snap.pool_sigma_drawn_wr)
        global_mean = getattr(snap, "pool_mean_drawn_wr", pool_med)

        # Discount fallback inclusion-WR evidence weight by 0.5 since inclusion WR is noisier than drawn WR
        eff_other_n = (0.5 * other_games) if other_fb else float(other_games)
        prior_wr = (
            shrink_winrate(float(other_wr), int(round(eff_other_n)), global_mean, SHRINK_GAMES_ALL)
            if (other_wr is not None and eff_other_n > 0.0)
            else global_mean
        )

        cls_fb = bool(cls_st.drawn_win_rate_is_fallback) if cls_st is not None else False
        eff_cls_n = (0.5 * n_cls) if cls_fb else float(n_cls)

        if n_cls > 0 and cls_st is not None:
            if other_wr is not None and eff_other_n > 0.0:
                # Smooth prior strength: k=60 (global only) -> k=90 (strong out-of-class evidence)
                cls_k = SHRINK_GAMES_ALL + (SHRINK_GAMES_CLASS - SHRINK_GAMES_ALL) * (
                    eff_other_n / (eff_other_n + SHRINK_GAMES_ALL)
                )
                shrunk_wr = (eff_cls_n * cls_st.drawn_win_rate + cls_k * prior_wr) / (eff_cls_n + cls_k)
            else:
                # Pure class card: single empirical-Bayes shrinkage toward global_mean (zero double-counting)
                shrunk_wr = (eff_cls_n * cls_st.drawn_win_rate + SHRINK_GAMES_ALL * global_mean) / (
                    eff_cls_n + SHRINK_GAMES_ALL
                )
        else:
            shrunk_wr = prior_wr

        emp_score = logistic_score((shrunk_wr - pool_med) / pool_sig)

        # Total deduplicated empirical evidence backing this posterior: never drops from 1,998 -> 10 at n_cls=10!
        total_eff_n = eff_cls_n + eff_other_n
        emp_weight = total_eff_n / (total_eff_n + SHRINK_GAMES_ALL)
        heur_weight = _MODEL_ONLY_SHRINK * (SHRINK_GAMES_ALL / (total_eff_n + SHRINK_GAMES_ALL))
        # HERO cards abstain (heur_only == 50.0) and smoothly glide from neutral 50 at n=0 -> emp_score
        blended = (emp_weight * emp_score + heur_weight * heur_only) / max(1e-6, emp_weight + heur_weight)

        # Display provenance: report authentic `raw_drawn_win_rate` (None when fallback!) so UI never mislabels deck WR
        if n_cls >= MIN_STAT_GAMES or (n_cls > 0 and other_games == 0):
            assert cls_st is not None
            disp_drawn = None if cls_st.drawn_win_rate_is_fallback else cls_st.drawn_win_rate
            disp_deck: Optional[float] = cls_st.win_rate
            disp_games = cls_st.num_games
        elif all_st is not None and all_st.num_games > 0:
            disp_drawn = None if all_st.drawn_win_rate_is_fallback else all_st.drawn_win_rate
            disp_deck = all_st.win_rate
            disp_games = all_st.num_games
        else:
            disp_drawn = None if other_fb else other_wr
            disp_deck = other_wr
            disp_games = other_games

        return max(2.0, min(98.5, blended)), disp_drawn, disp_deck, disp_games, True, resolved_id

    # --------------------------------------------------------- Synergy, Curve & Dead-Card Fit
    def _card_dup_key(self, card_id: str) -> str:
        """Canonical identity key for Highlander duplicate detection (treats reprints with same name+cost+type as duplicates)."""
        cid = str(card_id or "").strip()
        if not cid:
            return ""
        card = self.cards_by_id.get(cid)
        if not card:
            return cid
        name = str(card.get("name") or "").strip()
        if name:
            ctype = str(card.get("type") or "").upper()
            cost = int(card.get("cost") or 0)
            return f"{name}|{cost}|{ctype}"
        return cid

    def compute_highlander_penalty(
        self,
        card_id: str,
        drafted_card_ids: tuple[str, ...],
        *,
        arena_mode: str = "normal",
        is_redraft_cut: bool = False,
    ) -> tuple[float, Optional[str]]:
        """Return `(penalty, tag)` enforcing Highlander (宇宙) no-duplicate discipline.

        Covers both directions:
        1. Deck already contains a Highlander payoff (`starting_deck` or `current_deck`) and the candidate
           would duplicate a card already in `drafted_card_ids`.
        2. Candidate itself is a Highlander payoff while `drafted_card_ids` already contains duplicates.
        """
        if not drafted_card_ids or not card_id:
            return 0.0, None
        cand_card = self.cards_by_id.get(card_id)
        cand_key = self._card_dup_key(card_id)
        if not cand_key:
            return 0.0, None

        strict_hl = 0
        classic_hl = 0
        key_counts: dict[str, int] = {}
        for d_cid in drafted_card_ids:
            dk = self._card_dup_key(d_cid)
            if dk:
                key_counts[dk] = key_counts.get(dk, 0) + 1
            hl_kind = classify_highlander_card(self.cards_by_id.get(d_cid))
            if hl_kind == "starting_deck":
                strict_hl += 1
            elif hl_kind == "current_deck":
                classic_hl += 1

        existing_dup_excess = sum(cnt - 1 for cnt in key_counts.values() if cnt >= 2)
        cand_existing_cnt = key_counts.get(cand_key, 0)
        is_underground = str(arena_mode or "").strip().lower() == "underground"
        can_redraft_cut = is_redraft_cut or is_underground or len(drafted_card_ids) >= 30

        # Direction 1: Deck already has a Highlander payoff -> strongly avoid picking a duplicate
        if (strict_hl > 0 or classic_hl > 0) and cand_existing_cnt >= 1:
            total_hl = strict_hl + classic_hl
            if strict_hl > 0:
                if existing_dup_excess == 0:
                    base_pen = _HIGHLANDER_REDRAFT_BREAK_PENALTY if is_redraft_cut else _HIGHLANDER_STRICT_BREAK_PENALTY
                    pen = -(base_pen + (10.0 if total_hl >= 2 else 0.0))
                    return pen, f"破坏宇宙({pen:.1f})"
                if can_redraft_cut:
                    pen = -(_HIGHLANDER_REDRAFT_EXTRA_DUP_PENALTY if is_redraft_cut else 24.0)
                    return pen, f"宇宙重复牌({pen:.1f})"
                if classic_hl > 0:
                    pen = -_HIGHLANDER_EXTRA_DUP_PENALTY
                    return pen, f"宇宙重复牌({pen:.1f})"
                return 0.0, None
            # classic_hl > 0 only ("牌库里没有相同的牌")
            if existing_dup_excess == 0:
                base_pen = _HIGHLANDER_REDRAFT_EXTRA_DUP_PENALTY if is_redraft_cut else _HIGHLANDER_CLASSIC_BREAK_PENALTY
                pen = -(base_pen + (8.0 if classic_hl >= 2 else 0.0))
                return pen, f"破坏宇宙({pen:.1f})"
            pen = -(_HIGHLANDER_REDRAFT_EXTRA_DUP_PENALTY if is_redraft_cut else _HIGHLANDER_EXTRA_DUP_PENALTY)
            return pen, f"宇宙重复牌({pen:.1f})"

        # Direction 2: Candidate itself is a Highlander payoff -> penalize if deck already has duplicates
        cand_hl = classify_highlander_card(cand_card)
        if cand_hl is not None and existing_dup_excess >= 1:
            if cand_hl == "starting_deck":
                if is_underground and not is_redraft_cut and existing_dup_excess <= 2:
                    pen = -14.0
                else:
                    pen = -_HIGHLANDER_ALREADY_DUPED_STRICT_PENALTY
                return pen, f"牌库已有重复·宇宙失效({pen:.1f})"
            pen = -min(22.0, _HIGHLANDER_ALREADY_DUPED_CLASSIC_STEP * existing_dup_excess)
            return pen, f"牌库已有{existing_dup_excess}张重复({pen:.1f})"

        return 0.0, None

    def compute_deck_fit_breakdown(
        self,
        card_id: str,
        drafted_card_ids: tuple[str, ...],
        *,
        hero_class: str = "",
        pick_index: int = 1,
        total_picks: int = 30,
        stats_snapshot: Optional[ArenaStatsSnapshot] = None,
        arena_mode: str = "normal",
        is_redraft_cut: bool = False,
    ) -> tuple[float, float, list[str]]:
        """Compute bounded `(curve_delta, synergy_delta, reason_tags)` from class curve, crowding, synergies & dead-card levers."""
        del pick_index
        card = self.cards_by_id.get(card_id)
        if not card:
            return 0.0, 0.0, []

        drafted_n = len(drafted_card_ids)
        deck_size = max(1, int(total_picks))
        progress = min(1.0, max(0.0, float(drafted_n) / float(deck_size)))
        # This pick occupies 1 slot, so picks remaining AFTER taking this card is `deck_size - drafted_n - 1` (0 on pick 30!).
        picks_left = max(0, deck_size - drafted_n - 1)

        ctype = str(card.get("type") or "").upper()
        cost = max(0, int(card.get("cost") or 0))
        atk = int(card.get("attack") or 0)
        hp = int(card.get("health") or 0)
        dur = int(card.get("durability") or card.get("health") or 0) if ctype == "WEAPON" else 0
        raw_races = card.get("races") or ([card["race"]] if card.get("race") else [])
        races = {_normalize_race(r) for r in raw_races if _normalize_race(r)}
        school = str(card.get("spellSchool") or "").upper()
        mechs = {str(m).upper() for m in (card.get("mechanics") or ())}
        raw_text = str(card.get("text") or "")
        text = _clean_card_text(raw_text)

        cls_key = str(hero_class or "").strip().upper()
        curve_shares, expected_minions, min_minion_floor = _CLASS_CURVE_PROFILES.get(
            cls_key, _DEFAULT_CURVE_PROFILE
        )

        # Summarize drafted deck (tracking genuine tribe counts separately from Race.ALL amalgams!)
        minion_buckets = {1: 0, 2: 0, 3: 0, 4: 0, 5: 0, 6: 0, 7: 0}
        minion_total = 0
        weapon_count = 0
        location_count = 0
        secret_count = 0
        aura_count = 0
        spellpower_count = 0
        damage_spell_count = 0
        tribe_counts: dict[str, int] = {}
        genuine_tribe_counts: dict[str, int] = {}
        school_counts: dict[str, int] = {}
        drafted_texts: list[str] = []

        for d_cid in drafted_card_ids:
            dc = self.cards_by_id.get(d_cid)
            if not dc:
                continue
            d_type = str(dc.get("type") or "").upper()
            d_cost = max(0, int(dc.get("cost") or 0))
            d_mechs = {str(m).upper() for m in (dc.get("mechanics") or ())}
            d_text = _clean_card_text(dc.get("text"))
            drafted_texts.append(d_text)

            if d_type == "MINION":
                minion_total += 1
                minion_buckets[_curve_bucket(d_cost)] += 1
            elif d_type == "WEAPON":
                weapon_count += 1
            elif d_type == "LOCATION":
                location_count += 1
            if "SECRET" in d_mechs:
                secret_count += 1
            if is_paladin_aura_card(dc):
                aura_count += 1
            if _is_spellpower_enabler(d_mechs, d_text):
                spellpower_count += 1
            if _is_spellpower_beneficiary(d_type, d_mechs, d_text):
                damage_spell_count += 1

            d_races = dc.get("races") or ([dc["race"]] if dc.get("race") else [])
            for r in d_races:
                ru = _normalize_race(r)
                if ru == "ALL":
                    for k_tr in _TRIBE_ZH_LABELS:
                        tribe_counts[k_tr] = tribe_counts.get(k_tr, 0) + 1
                elif ru:
                    tribe_counts[ru] = tribe_counts.get(ru, 0) + 1
                    genuine_tribe_counts[ru] = genuine_tribe_counts.get(ru, 0) + 1
            d_sch = str(dc.get("spellSchool") or "").upper()
            if d_sch and d_type == "SPELL":
                school_counts[d_sch] = school_counts.get(d_sch, 0) + 1

        curve_delta = 0.0
        fuzzy_syn = 0.0
        curve_notes: list[tuple[str, float]] = []
        fuzzy_syn_notes: list[tuple[str, float]] = []
        struct_notes: list[str] = []

        # 1) Class-aware Full-Deck-Room Minion Mana Curve (monotone even on early all-spell openings!)
        if ctype == "MINION" and drafted_n >= 4:
            b = _curve_bucket(cost)
            target_full = expected_minions * curve_shares[b]
            actual = float(minion_buckets[b])
            room = target_full - actual
            raw_curve = 9.0 * (room / expected_minions) * progress
            if room >= 0.75 and b in (1, 2, 3, 4, 5):
                cap_bonus = 2.4 if b in (2, 3, 4) else (1.8 if b == 5 else 1.5)
                adj = min(cap_bonus, raw_curve)
                if adj >= 0.25:
                    curve_delta += adj
                    curve_notes.append((f"补{b}费曲线", adj))
            elif room <= -0.5:
                cap_pen = 2.8 if b >= 6 else 2.0
                adj = max(-cap_pen, raw_curve * 1.15)
                if adj <= -0.25:
                    curve_delta += adj
                    label_b = "高费" if b >= 6 else f"{b}费"
                    curve_notes.append((f"{label_b}曲线饱和", adj))

        # 1b) Smooth Spell / Minion ratio guard (starts continuously from 0 at threshold, no 50% step jump)
        if drafted_n >= 10:
            minion_ratio = minion_total / float(drafted_n)
            if minion_ratio < min_minion_floor:
                deficit = min_minion_floor - minion_ratio
                ratio_scale = 0.45 + 0.55 * progress
                if ctype == "MINION" and cost <= 5:
                    boost = min(1.8, (deficit * 8.0) * ratio_scale)
                    if boost >= 0.15:
                        curve_delta += boost
                        curve_notes.append(("补随从占比", boost))
                elif ctype == "SPELL" and deficit > 0.0:
                    pen = -min(1.8, (deficit * 7.0) * ratio_scale)
                    if pen <= -0.15:
                        curve_delta += pen
                        curve_notes.append(("法术偏多缺随从", pen))

        # 2) Weapon & Location Crowding
        if ctype == "WEAPON" and weapon_count >= 2:
            pen = -min(2.2, 0.9 * (weapon_count - 1))
            fuzzy_syn += pen
            fuzzy_syn_notes.append((f"已有{weapon_count}把武器", pen))
        elif ctype == "LOCATION" and location_count >= 2:
            pen = -min(1.0, 0.45 * (location_count - 1))
            fuzzy_syn += pen
            fuzzy_syn_notes.append(("地标拥挤", pen))

        # 3) Bidirectional Tribal Synergy (payoff -> drafted members AND member -> drafted payoffs)
        best_tribe_bonus = 0.0
        best_tribe_label = ""
        for tr, (dep_re, gen_re, _mention_re, own_zone_re, _ext_re) in _TRIBE_PATTERNS.items():
            tr_pts = 0.0
            zh = _TRIBE_ZH_LABELS[tr]
            if _is_deck_dependent(text, dep_re, gen_re, own_zone_re):
                cnt = tribe_counts.get(tr, 0)
                if cnt > 0:
                    tr_pts += 0.45 * min(5, cnt)
            if tr in races or "ALL" in races:
                payoffs = sum(1 for dt in drafted_texts if _is_deck_dependent(dt, dep_re, gen_re, own_zone_re))
                if payoffs > 0:
                    tr_pts += 0.35 * min(3, payoffs)
            if tr_pts > 0.0:
                fuzzy_syn += tr_pts
                if tr_pts > best_tribe_bonus:
                    best_tribe_bonus = tr_pts
                    best_tribe_label = f"{zh}配合"
        if best_tribe_label and best_tribe_bonus >= 0.35:
            fuzzy_syn_notes.append((best_tribe_label, best_tribe_bonus))

        # 4) Bidirectional Spell School Synergy (capped tightly at +1.5)
        school_pts = 0.0
        best_school_pts = 0.0
        best_school_zh = ""
        for sch, (sch_re, sch_gen_re, sch_own_re) in _SCHOOL_PATTERNS.items():
            pts = 0.0
            if _is_deck_dependent(text, sch_re, sch_gen_re, sch_own_re, split_commas=False):
                cnt = school_counts.get(sch, 0)
                if cnt > 0:
                    pts += 0.25 * min(4, cnt)
            if ctype == "SPELL" and school == sch:
                payoffs = sum(
                    1
                    for dt in drafted_texts
                    if _is_deck_dependent(dt, sch_re, sch_gen_re, sch_own_re, split_commas=False)
                )
                if payoffs > 0:
                    pts += 0.25 * min(3, payoffs)
            if pts > 0.0:
                school_pts += pts
                if pts > best_school_pts:
                    best_school_pts = pts
                    best_school_zh = _SPELL_SCHOOL_ZH[sch]
        if school_pts > 0.0:
            capped_sch = min(1.5, school_pts)
            fuzzy_syn += capped_sch
            if capped_sch >= 0.4:
                fuzzy_syn_notes.append((f"{best_school_zh}法术协同", capped_sch))

        # 5) Bidirectional Category Synergy (Secret & Paladin Aura)
        sec_dep, sec_gen, _, sec_own, _ = _SECRET_PATTERNS
        aura_dep, aura_gen, _, aura_own, _ = _AURA_PATTERNS
        is_card_pal_aura = is_paladin_aura_card(card)
        sec_pts = 0.0
        if _is_deck_dependent(text, sec_dep, sec_gen, sec_own) and secret_count > 0:
            sec_pts += 0.35 * min(3, secret_count)
        if "SECRET" in mechs:
            sec_payoffs = sum(1 for dt in drafted_texts if _is_deck_dependent(dt, sec_dep, sec_gen, sec_own))
            if sec_payoffs > 0:
                sec_pts += 0.35 * min(3, sec_payoffs)
        if sec_pts >= 0.35:
            capped_sec = min(1.5, sec_pts)
            fuzzy_syn += capped_sec
            fuzzy_syn_notes.append(("奥秘配合", capped_sec))

        aura_pts = 0.0
        if _is_deck_dependent(text, aura_dep, aura_gen, aura_own) and aura_count > 0:
            aura_pts += 0.35 * min(3, aura_count)
        if is_card_pal_aura:
            aura_payoffs = sum(1 for dt in drafted_texts if _is_deck_dependent(dt, aura_dep, aura_gen, aura_own))
            if aura_payoffs > 0:
                aura_pts += 0.35 * min(3, aura_payoffs)
        if aura_pts >= 0.35:
            capped_aura = min(1.5, aura_pts)
            fuzzy_syn += capped_aura
            fuzzy_syn_notes.append(("光环配合", capped_aura))

        # 6) Spell Damage <-> Damage / Spellpower-scaled Spells Synergy
        sd_pts = 0.0
        if _is_spellpower_enabler(mechs, text) and damage_spell_count >= 2:
            sd_pts += 0.6
        if _is_spellpower_beneficiary(ctype, mechs, text) and spellpower_count >= 1:
            sd_pts += 0.4
        if sd_pts > 0.0:
            fuzzy_syn += sd_pts
            fuzzy_syn_notes.append(("法伤协同", sd_pts))

        # Clamp fuzzy components BEFORE applying the separate structural dead-card / quest lever
        clamped_curve = max(-_MAX_CURVE_PENALTY, min(_MAX_CURVE_BONUS, curve_delta))
        clamped_fuzzy_syn = max(-_MAX_FUZZY_SYNERGY, min(_MAX_FUZZY_SYNERGY, fuzzy_syn))
        fuzzy_total = clamped_curve + clamped_fuzzy_syn
        if fuzzy_total > _MAX_FUZZY_COMBINED:
            overflow = fuzzy_total - _MAX_FUZZY_COMBINED
            clamped_fuzzy_syn = max(0.0, clamped_fuzzy_syn - overflow)
            if clamped_curve + clamped_fuzzy_syn > _MAX_FUZZY_COMBINED:
                clamped_curve = _MAX_FUZZY_COMBINED - clamped_fuzzy_syn
        elif fuzzy_total < -_MAX_FUZZY_COMBINED:
            underflow = -_MAX_FUZZY_COMBINED - fuzzy_total
            clamped_curve = min(0.0, clamped_curve + underflow)
            if clamped_curve + clamped_fuzzy_syn < -_MAX_FUZZY_COMBINED:
                clamped_fuzzy_syn = -_MAX_FUZZY_COMBINED - clamped_curve

        # Reconcile displayed fuzzy note values to the post-clamp contributions (no +5.9 notes when clamped to +4.0!)
        notes: list[str] = []
        if curve_notes:
            c_scale = (clamped_curve / curve_delta) if abs(curve_delta) > 1e-6 else 1.0
            for lbl, val in curve_notes:
                adj_v = val * c_scale
                if abs(adj_v) >= 0.05:
                    notes.append(f"{lbl}({adj_v:+.1f})")
        if fuzzy_syn_notes:
            s_scale = (clamped_fuzzy_syn / fuzzy_syn) if abs(fuzzy_syn) > 1e-6 else 1.0
            for lbl, val in fuzzy_syn_notes:
                adj_v = val * s_scale
                if abs(adj_v) >= 0.05:
                    notes.append(f"{lbl}({adj_v:+.1f})")

        # 7) Structural Dead-Card & Quest Lever (separate from fuzzy clamp, damped by class availability & standalone body/clause)
        dead_penalty = 0.0
        is_quest = "QUEST" in mechs or "QUESTLINE" in mechs or bool(_ZH_QUEST_HEAD_RE.match(text))
        is_sidequest = (not is_quest) and (
            "SIDE_QUEST" in mechs or "SIDEQUEST" in mechs or bool(_ZH_SIDEQUEST_HEAD_RE.match(text))
        )
        if (is_quest or is_sidequest) and drafted_n >= 1:
            q_weight = _SIDEQUEST_FACTOR if is_sidequest else 1.0
            dead_penalty = -_QUEST_PENALTY * q_weight * progress
            if dead_penalty <= -0.05:
                struct_notes.append(f"任务在竞技场偏慢({dead_penalty:.1f})")
        elif drafted_n >= 1 and text:
            missing_tribe: Optional[str] = None
            missing_cat: Optional[str] = None
            missing_pats: Optional[tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]] = None
            any_live_axis = False
            for tr, (dep_re, gen_re, mention_re, own_zone_re, external_re) in _TRIBE_PATTERNS.items():
                if not _is_deck_dependent(text, dep_re, gen_re, own_zone_re):
                    continue
                # Own-race exempts ONLY if the card can satisfy itself (not "手牌中/其他/牌库中/上个回合" requirements!)
                if (tr in races or "ALL" in races) and not external_re.search(text):
                    continue
                # Genuine members only: Race.ALL amalgams NEVER disarm the dead-card penalty!
                if genuine_tribe_counts.get(tr, 0) > 0:
                    any_live_axis = True
                    break
                if missing_tribe is None:
                    missing_tribe = tr
                    missing_pats = (dep_re, gen_re, mention_re)

            if not any_live_axis and missing_tribe is None:
                for cat_key, (c_dep, c_gen, c_men, c_own, _c_ext), is_own_cat, cat_cnt in (
                    ("SECRET", _SECRET_PATTERNS, "SECRET" in mechs, secret_count),
                    ("PALADIN_AURA", _AURA_PATTERNS, is_card_pal_aura, aura_count),
                ):
                    if is_own_cat or not _is_deck_dependent(text, c_dep, c_gen, c_own):
                        continue
                    if cat_cnt > 0:
                        any_live_axis = True
                        break
                    if missing_cat is None:
                        missing_cat = cat_key
                        missing_pats = (c_dep, c_gen, c_men)

            if not any_live_axis and (missing_tribe is not None or missing_cat is not None):
                has_playable_body = (
                    ctype == "HERO"
                    or (ctype == "MINION" and (atk + hp - (2 * cost + 1)) > _DEAD_BODY_STATLINE_FLOOR)
                    or (ctype == "WEAPON" and atk > 0 and dur > 0 and (atk * dur - (2 * cost + 1)) > _DEAD_BODY_STATLINE_FLOOR)
                )
                has_base_clause = bool(
                    missing_pats is not None
                    and _has_unconditional_clause(raw_text, missing_pats[2], missing_pats[0], missing_pats[1])
                )
                standalone = has_playable_body or has_base_clause
                cap = _MAX_DEAD_CARD_PENALTY * (_DEAD_BODY_FACTOR if standalone else 1.0)

                # One-way class availability damping (only reduces penalty when class naturally drafts that tribe/category)
                damping = 1.0
                if stats_snapshot is not None and cls_key:
                    if missing_tribe is not None:
                        share = (stats_snapshot.class_tribe_shares.get(cls_key) or {}).get(missing_tribe)
                    else:
                        share = (stats_snapshot.class_category_shares.get(cls_key) or {}).get(missing_cat or "")
                    if share is not None:
                        expected_future = (float(share) / 100.0) * float(picks_left)
                        damping = max(_DEAD_AVAILABILITY_FLOOR, min(1.0, 1.0 - expected_future / _DEAD_ENOUGH_MEMBERS))

                dead_penalty = -cap * progress * damping
                if dead_penalty <= -0.05:
                    if missing_tribe is not None:
                        target_zh = _TRIBE_ZH_LABELS[missing_tribe]
                    elif missing_cat == "PALADIN_AURA":
                        target_zh = "光环"
                    else:
                        target_zh = "奥秘"
                    suffix = "有基础效果" if standalone else "底座"
                    struct_notes.append(f"缺{target_zh}{suffix}({dead_penalty:.1f})")

        # 8) Highlander (宇宙) No-Duplicate Structural Lever (bypasses fuzzy ±4.0 clamp!)
        hl_penalty, hl_note = self.compute_highlander_penalty(
            card_id,
            drafted_card_ids,
            arena_mode=arena_mode,
            is_redraft_cut=is_redraft_cut,
        )
        if hl_note:
            struct_notes.insert(0, hl_note)

        # Put highest-impact structural Highlander / dead-card / quest alerts first so 2-item overlay captions always surface them
        final_notes = struct_notes + notes
        final_syn = clamped_fuzzy_syn + dead_penalty + hl_penalty
        return round(clamped_curve, 2), round(final_syn, 2), final_notes

    def compute_deck_synergy_delta(
        self,
        card_id: str,
        drafted_card_ids: tuple[str, ...],
        *,
        hero_class: str = "",
        pick_index: int = 1,
        total_picks: int = 30,
        stats_snapshot: Optional[ArenaStatsSnapshot] = None,
    ) -> tuple[float, list[str]]:
        """Compute combined bounded `(delta_points, reason_tags)` (curve + synergy + dead-card)."""
        curve_delta, synergy_delta, notes = self.compute_deck_fit_breakdown(
            card_id,
            drafted_card_ids,
            hero_class=hero_class,
            pick_index=pick_index,
            total_picks=total_picks,
            stats_snapshot=stats_snapshot,
        )
        return round(curve_delta + synergy_delta, 2), notes

    # --------------------------------------------------------- Multi-Source Fusion Helpers
    def _resolve_snapshots(
        self,
        arena_mode: str,
        *,
        need_packages: bool = False,
    ) -> tuple[Optional[ArenaStatsSnapshot], Optional[ArenaStatsSnapshot], Optional[ArenaStatsSnapshot]]:
        """Return `(snap_hsr, snap_fs, primary_snap)` for `arena_mode`."""
        mode = "underground" if str(arena_mode or "").strip().lower() == "underground" else "normal"
        hsr_net = self._allow_network and (self.draft_source in ("fusion", "hsreplay") or need_packages)
        fs_net = self._allow_network and self.draft_source in ("fusion", "firestone")

        snap_hsr = self.feed.snapshot(allow_network=hsr_net) if self.feed is not None else None
        if snap_hsr is not None and not snap_hsr.has_usable_stats:
            snap_hsr = None

        snap_fs: Optional[ArenaStatsSnapshot] = None
        if self.firestone_feed is not None:
            snap_fs = self.firestone_feed.snapshot(arena_mode=mode, allow_network=fs_net)
            if snap_fs is not None and not snap_fs.has_usable_stats:
                snap_fs = None

        if self.draft_source == "hsreplay":
            primary = snap_hsr or snap_fs
        elif self.draft_source == "firestone":
            primary = snap_fs or snap_hsr
        else:
            primary = snap_fs if (snap_fs is not None and snap_fs.pool_card_ids) else snap_hsr
        return snap_hsr, snap_fs, primary

    def _class_high_win_pick_median(self, snap_fs: ArenaStatsSnapshot, hero_class: str) -> float:
        cls_key = str(hero_class or "").strip().upper()
        cache_key = (id(snap_fs), cls_key)
        cached = self._hw_pick_median_cache.get(cache_key)
        if cached is not None:
            return cached
        bucket = snap_fs.per_class.get(cls_key) or snap_fs.all_cards
        vals = [
            float(st.high_win_pick_rate)
            for st in bucket.values()
            if st.high_win_pick_rate is not None and st.high_win_offered >= _HIGH_WIN_PICK_MIN_OFFERED
        ]
        med = _median_and_mad_sigma(vals, min_sigma=5.0)[0] if len(vals) >= 5 else 35.0
        self._hw_pick_median_cache[cache_key] = med
        return med

    def _source_class_baseline(self, snap: Optional[ArenaStatsSnapshot], hero_class: str) -> float:
        if snap is None:
            return 50.0
        cls_key = str(hero_class or "").strip().upper()
        tier = snap.class_tiers.get(cls_key)
        if tier is not None and tier.sample_games > 0:
            return float(tier.win_rate)
        return float(getattr(snap, "pool_mean_drawn_wr", snap.pool_median_drawn_wr))

    def _score_single_card_multi(
        self,
        card_id: str,
        hero_class: str,
        arena_mode: str,
        snap_hsr: Optional[ArenaStatsSnapshot],
        snap_fs: Optional[ArenaStatsSnapshot],
        *,
        apply_outside_bucket: bool = True,
    ) -> tuple[
        float,
        Optional[float],
        Optional[float],
        int,
        bool,
        str,
        tuple[dict[str, Any], ...],
        list[str],
    ]:
        """Score a card across Firestone & HSReplay on standardized per-source 0-100 scales.

        Returns `(base_score, drawn_wr, deck_wr, num_games, from_pub, resolved_id, source_scores, extra_notes)`.
        Never includes NetEase HSBox in fusion weighting.
        """
        extra_notes: list[str] = []

        # 1) Independent standardized evaluation per source (eliminates cross-source baseline shift!)
        if snap_fs is not None and snap_fs.pool_card_ids:
            sc_fs, dwr_fs, deck_fs, n_fs, pub_fs, rid_fs = self.score_single_card_base(card_id, hero_class, snap_fs)
            cls_fs_st, all_fs_st, _, _ = self._lookup_card_stats(snap_fs, card_id, hero_class)
            fs_st = cls_fs_st if (cls_fs_st is not None and cls_fs_st.num_games > 0) else all_fs_st
        else:
            sc_fs, dwr_fs, deck_fs, n_fs, pub_fs, rid_fs = 50.0, None, None, 0, False, card_id
            fs_st = None

        if snap_hsr is not None and snap_hsr.pool_card_ids:
            sc_hsr, dwr_hsr, deck_hsr, n_hsr, pub_hsr, rid_hsr = self.score_single_card_base(card_id, hero_class, snap_hsr)
        else:
            sc_hsr, dwr_hsr, deck_hsr, n_hsr, pub_hsr, rid_hsr = 50.0, None, None, 0, False, card_id

        # 2) Firestone standalone outside-bucket debias (removes legendary package contamination)
        fs_score_adj = sc_fs
        if (
            pub_fs
            and apply_outside_bucket
            and self._enable_outside_bucket_debias
            and fs_st is not None
            and fs_st.outside_bucket_win_rate is not None
            and fs_st.outside_bucket_games >= _OUTSIDE_BUCKET_MIN_GAMES
            and fs_st.win_rate > 0.0
        ):
            ob_diff = float(fs_st.outside_bucket_win_rate) - float(fs_st.win_rate)
            if abs(ob_diff) >= _OUTSIDE_BUCKET_MIN_DIFF:
                ob_pts = max(-_OUTSIDE_BUCKET_CAP, min(_OUTSIDE_BUCKET_CAP, ob_diff * _OUTSIDE_BUCKET_FACTOR))
                fs_score_adj = max(2.0, min(98.5, fs_score_adj + ob_pts))
                if abs(ob_pts) >= 0.4:
                    extra_notes.append(f"孤立去偏 {ob_pts:+.1f}")

        # 3) Firestone 6+ win high-win pick rate bounded tie-breaker
        hw_pr: Optional[float] = None
        hw_delta = 0.0
        if (
            pub_fs
            and snap_fs is not None
            and fs_st is not None
            and fs_st.high_win_pick_rate is not None
            and fs_st.high_win_offered >= _HIGH_WIN_PICK_MIN_OFFERED
        ):
            hw_pr = float(fs_st.high_win_pick_rate)
            if self._enable_high_win_pick_tiebreak:
                cls_hw_med = self._class_high_win_pick_median(snap_fs, hero_class)
                hw_delta = max(-_HIGH_WIN_PICK_CAP, min(_HIGH_WIN_PICK_CAP, (hw_pr - cls_hw_med) / 20.0))

        # 4) Mode-aware weighting (`fusion` vs `firestone` vs `hsreplay`)
        norm_mode = "underground" if str(arena_mode or "").strip().lower() == "underground" else "normal"
        w_fs_norm = 0.0
        w_hsr_norm = 0.0

        if self.draft_source == "hsreplay":
            if pub_hsr:
                w_hsr_norm = 1.0
                base_score = sc_hsr
                drawn_wr, deck_wr, games, from_pub, resolved_id = dwr_hsr, deck_hsr, n_hsr, True, rid_hsr
            else:
                heur = self.heuristic_base_score(card_id)
                base_score, drawn_wr, deck_wr, games, from_pub, resolved_id = (
                    heur,
                    None,
                    None,
                    0,
                    False,
                    rid_hsr,
                )
        elif self.draft_source == "firestone":
            if pub_fs:
                w_fs_norm = 1.0
                base_score = max(2.0, min(98.5, fs_score_adj + hw_delta))
                drawn_wr, deck_wr, games, from_pub, resolved_id = dwr_fs, deck_fs, n_fs, True, rid_fs
            elif snap_fs is None and pub_hsr:
                # Firestone network/cache completely unavailable -> graceful fail-soft to HSReplay
                w_hsr_norm = 1.0
                base_score = sc_hsr
                drawn_wr, deck_wr, games, from_pub, resolved_id = dwr_hsr, deck_hsr, n_hsr, True, rid_hsr
                extra_notes.append("Firestone离线回退HSR")
            else:
                heur = self.heuristic_base_score(card_id)
                base_score, drawn_wr, deck_wr, games, from_pub, resolved_id = heur, None, None, 0, False, card_id
        else:
            # Multi-source weighted fusion (Firestone + HSReplay ONLY)
            prior_fs, prior_hsr = (
                _FUSION_PRIOR_UNDERGROUND if norm_mode == "underground" else _FUSION_PRIOR_NORMAL
            )
            eff_w_fs = prior_fs * (float(n_fs) / (float(n_fs) + _FUSION_K_EFF)) if (pub_fs and n_fs > 0) else 0.0
            eff_w_hsr = prior_hsr * (float(n_hsr) / (float(n_hsr) + _FUSION_K_EFF)) if (pub_hsr and n_hsr > 0) else 0.0
            total_w = eff_w_fs + eff_w_hsr
            if total_w > 1e-9:
                w_fs_norm = eff_w_fs / total_w
                w_hsr_norm = eff_w_hsr / total_w
                fused = w_fs_norm * fs_score_adj + w_hsr_norm * sc_hsr + w_fs_norm * hw_delta
                base_score = max(2.0, min(98.5, fused))
                from_pub = True
                if w_fs_norm >= w_hsr_norm:
                    drawn_wr, deck_wr, games, resolved_id = dwr_fs, deck_fs, n_fs, rid_fs
                else:
                    drawn_wr, deck_wr, games, resolved_id = dwr_hsr, deck_hsr, n_hsr, rid_hsr
            else:
                heur = self.heuristic_base_score(card_id)
                base_score, drawn_wr, deck_wr, games, from_pub, resolved_id = heur, None, None, 0, False, card_id

        # 5) Build per-source transparency payload for overlay plaques & cockpit UI
        source_entries: list[dict[str, Any]] = []
        if pub_fs:
            fs_base_wr = self._source_class_baseline(snap_fs, hero_class)
            fs_disp_wr = dwr_fs if dwr_fs is not None else deck_fs
            fs_impact = (fs_disp_wr - fs_base_wr) if fs_disp_wr is not None else None
            source_entries.append(
                {
                    "key": "firestone",
                    "label": "Firestone",
                    "short_label": "火石",
                    "score": round(fs_score_adj, 1),
                    "win_rate": round(fs_disp_wr, 1) if fs_disp_wr is not None else None,
                    "impact": round(fs_impact, 1) if fs_impact is not None else None,
                    "high_win_pick_rate": round(hw_pr, 1) if hw_pr is not None else None,
                    "num_games": int(n_fs),
                    "weight": round(w_fs_norm, 2),
                    "active": w_fs_norm > 0.0,
                    "metric": "drawn" if dwr_fs is not None else "deck",
                }
            )
        if pub_hsr:
            hsr_base_wr = self._source_class_baseline(snap_hsr, hero_class)
            hsr_disp_wr = dwr_hsr if dwr_hsr is not None else deck_hsr
            hsr_impact = (hsr_disp_wr - hsr_base_wr) if hsr_disp_wr is not None else None
            source_entries.append(
                {
                    "key": "hsreplay",
                    "label": "HSReplay",
                    "short_label": "HSR",
                    "score": round(sc_hsr, 1),
                    "win_rate": round(hsr_disp_wr, 1) if hsr_disp_wr is not None else None,
                    "impact": round(hsr_impact, 1) if hsr_impact is not None else None,
                    "high_win_pick_rate": None,
                    "num_games": int(n_hsr),
                    "weight": round(w_hsr_norm, 2),
                    "active": w_hsr_norm > 0.0,
                    "metric": "drawn" if dwr_hsr is not None else "deck",
                }
            )

        return base_score, drawn_wr, deck_wr, games, from_pub, resolved_id, tuple(source_entries), extra_notes

    # --------------------------------------------------------- Phase Dispatch
    def decide_draft(self, obs: DraftObservation) -> DraftDecision:
        snap_hsr, snap_fs, primary_snap = self._resolve_snapshots(
            obs.arena_mode,
            need_packages=(obs.phase == "LEGENDARY_PACKAGE_PICK"),
        )
        if obs.phase == "HERO_PICK":
            return self._decide_hero(obs, snap_hsr, snap_fs)
        if obs.phase == "REDRAFT_CUT":
            return self._decide_redraft_cut(obs, snap_hsr, snap_fs, primary_snap)
        if obs.phase == "LEGENDARY_PACKAGE_PICK":
            return self._decide_legendary_package(obs, snap_hsr, snap_fs, primary_snap)
        return self._decide_card_pick(obs, snap_hsr, snap_fs, primary_snap)

    @staticmethod
    def _mode_source_note(obs: DraftObservation, snap: Optional[ArenaStatsSnapshot]) -> str:
        if snap is None or not snap.data_source_label:
            return ""
        if snap.data_arena_mode and snap.data_arena_mode != obs.arena_mode:
            return f"参考{snap.data_source_label}"
        return ""

    def _decide_hero(
        self,
        obs: DraftObservation,
        snap_hsr: Optional[ArenaStatsSnapshot],
        snap_fs: Optional[ArenaStatsSnapshot],
    ) -> DraftDecision:
        norm_mode = "underground" if str(obs.arena_mode or "").strip().lower() == "underground" else "normal"
        prior_fs, prior_hsr = (
            _FUSION_PRIOR_UNDERGROUND if norm_mode == "underground" else _FUSION_PRIOR_NORMAL
        )

        # Compute fused class ranking across all measured classes so `class_rank` is accurate
        fused_class_scores: dict[str, float] = {}
        for cls_k in ARENA_CLASSES:
            t_fs = snap_fs.class_tiers.get(cls_k) if snap_fs else None
            t_hsr = snap_hsr.class_tiers.get(cls_k) if snap_hsr else None
            ok_fs = t_fs is not None and t_fs.sample_games > 0
            ok_hsr = t_hsr is not None and t_hsr.sample_games > 0
            if self.draft_source == "hsreplay":
                if ok_hsr:
                    assert t_hsr is not None
                    fused_class_scores[cls_k] = t_hsr.score_100
            elif self.draft_source == "firestone":
                if ok_fs:
                    assert t_fs is not None
                    fused_class_scores[cls_k] = t_fs.score_100
                elif snap_fs is None and ok_hsr:
                    assert t_hsr is not None
                    fused_class_scores[cls_k] = t_hsr.score_100
            else:
                if ok_fs and ok_hsr:
                    assert t_fs is not None and t_hsr is not None
                    fused_class_scores[cls_k] = prior_fs * t_fs.score_100 + prior_hsr * t_hsr.score_100
                elif ok_fs:
                    assert t_fs is not None
                    fused_class_scores[cls_k] = t_fs.score_100
                elif ok_hsr:
                    assert t_hsr is not None
                    fused_class_scores[cls_k] = t_hsr.score_100

        ranked_all = sorted(fused_class_scores.items(), key=lambda kv: (-kv[1], kv[0]))
        fused_rank_map = {cls_k: idx for idx, (cls_k, _) in enumerate(ranked_all, start=1)}
        measured_count = len(fused_rank_map)
        any_live_tiers = measured_count > 0

        primary_snap = snap_fs if (self.draft_source in ("fusion", "firestone") and snap_fs is not None) else snap_hsr
        source_note = self._mode_source_note(obs, primary_snap)
        evals: list[DraftCandidateEval] = []
        for cand in obs.candidates:
            cls = str(cand.hero_class or cand.card_id or "").strip().upper()
            if cls not in ARENA_CLASSES and cand.card_id in self.cards_by_id:
                cls = str(self.cards_by_id[cand.card_id].get("cardClass") or "").upper()
            zh = cand.name_zh or CLASS_ZH_LABELS.get(cls, cls or f"英雄{cand.slot + 1}")
            t_fs = snap_fs.class_tiers.get(cls) if snap_fs else None
            t_hsr = snap_hsr.class_tiers.get(cls) if snap_hsr else None
            ok_fs = t_fs is not None and t_fs.sample_games > 0
            ok_hsr = t_hsr is not None and t_hsr.sample_games > 0

            w_fs_norm = 0.0
            w_hsr_norm = 0.0
            active_tier = None
            if cls in fused_class_scores:
                score = fused_class_scores[cls]
                if self.draft_source == "hsreplay" and ok_hsr:
                    w_hsr_norm = 1.0
                    active_tier = t_hsr
                elif self.draft_source == "firestone":
                    if ok_fs:
                        w_fs_norm = 1.0
                        active_tier = t_fs
                    elif ok_hsr:
                        w_hsr_norm = 1.0
                        active_tier = t_hsr
                else:
                    if ok_fs and ok_hsr:
                        w_fs_norm, w_hsr_norm = prior_fs, prior_hsr
                        active_tier = t_fs
                    elif ok_fs:
                        w_fs_norm = 1.0
                        active_tier = t_fs
                    elif ok_hsr:
                        w_hsr_norm = 1.0
                        active_tier = t_hsr

                assert active_tier is not None
                wr: Optional[float] = active_tier.win_rate
                rank_val: Optional[int] = fused_rank_map.get(cls, active_tier.rank)
                denom = max(measured_count, 1)
                fit_tags_list = [f"职业排名 #{rank_val}/{denom}"]
                if source_note:
                    fit_tags_list.append(source_note)
                fit_tags = tuple(fit_tags_list)
                note_suffix = f" · {source_note}" if source_note else ""
                reason = f"{active_tier.name_zh}校正估计胜率 {active_tier.win_rate:.1f}%（第 {rank_val}/{denom} 位{note_suffix}）"
                from_pub = True
                games = active_tier.sample_games
                metric = "class"
            elif any_live_tiers:
                score = 50.0
                wr = None
                rank_val = None
                fit_tags = ("无实测样本",)
                reason = f"{zh}（当前统计无该职业样本）"
                from_pub = False
                games = 0
                metric = "none"
            else:
                score = _OFFLINE_CLASS_PRIOR_SCORE.get(cls, 50.0)
                wr = None
                rank_val = None
                fit_tags = ("离线职业先验",)
                reason = f"{zh}（离线职业先验评分）"
                from_pub = False
                games = 0
                metric = "none"

            src_entries: list[dict[str, Any]] = []
            if ok_fs and t_fs is not None:
                src_entries.append(
                    {
                        "key": "firestone",
                        "label": "Firestone",
                        "short_label": "火石",
                        "score": round(t_fs.score_100, 1),
                        "win_rate": round(t_fs.win_rate, 1),
                        "impact": None,
                        "high_win_pick_rate": None,
                        "num_games": int(t_fs.sample_games),
                        "weight": round(w_fs_norm, 2),
                        "active": w_fs_norm > 0.0,
                        "metric": "class",
                        "class_rank": int(t_fs.rank),
                    }
                )
            if ok_hsr and t_hsr is not None:
                src_entries.append(
                    {
                        "key": "hsreplay",
                        "label": "HSReplay",
                        "short_label": "HSR",
                        "score": round(t_hsr.score_100, 1),
                        "win_rate": round(t_hsr.win_rate, 1),
                        "impact": None,
                        "high_win_pick_rate": None,
                        "num_games": int(t_hsr.sample_games),
                        "weight": round(w_hsr_norm, 2),
                        "active": w_hsr_norm > 0.0,
                        "metric": "class",
                        "class_rank": int(t_hsr.rank),
                    }
                )

            evals.append(
                DraftCandidateEval(
                    slot=cand.slot,
                    card_id=cls or cand.card_id,
                    name_zh=zh,
                    total_score=score,
                    base_score=score,
                    synergy_delta=0.0,
                    drawn_win_rate=wr,
                    deck_win_rate=wr,
                    num_games=games,
                    from_public_stats=from_pub,
                    fit_notes=fit_tags,
                    class_rank=rank_val,
                    reason=reason,
                    win_rate_metric=metric,
                    data_source_note=source_note,
                    source_scores=tuple(src_entries),
                )
            )

        if not evals:
            return DraftDecision(
                phase="HERO_PICK",
                chosen_slot=0,
                reason="未检测到候选英雄",
                provider_id=self.provider_id,
            )
        best = max(evals, key=lambda e: (e.total_score, 1 if e.from_public_stats else 0, -e.slot))
        return DraftDecision(
            phase="HERO_PICK",
            chosen_slot=best.slot,
            chosen_card_id=best.card_id,
            chosen_name_zh=best.name_zh,
            score=best.total_score,
            reason=best.reason,
            evaluations=tuple(evals),
            provider_id=self.provider_id,
        )

    def _package_wr_to_score(
        self,
        pkg_wr: float,
        hero_class: str,
        snap_hsr: ArenaStatsSnapshot,
    ) -> float:
        cls_key = str(hero_class or "").strip().upper()
        bucket = snap_hsr.package_win_rates.get(cls_key) or snap_hsr.package_win_rates.get("ALL") or {}
        vals = [float(v) for v in bucket.values() if 0.0 < float(v) < 100.0]
        if len(vals) >= 4:
            med, sig = _median_and_mad_sigma(vals, min_sigma=2.0)
        else:
            med, sig = snap_hsr.pool_median_drawn_wr, max(2.0, snap_hsr.pool_sigma_drawn_wr)
        return max(2.0, min(98.5, logistic_score((pkg_wr - med) / sig)))

    def _decide_legendary_package(
        self,
        obs: DraftObservation,
        snap_hsr: Optional[ArenaStatsSnapshot],
        snap_fs: Optional[ArenaStatsSnapshot],
        primary_snap: Optional[ArenaStatsSnapshot],
    ) -> DraftDecision:
        source_note = self._mode_source_note(obs, primary_snap)
        evals: list[DraftCandidateEval] = []
        for cand in obs.candidates:
            base, drawn_wr, deck_wr, games, from_pub, resolved_id, key_sources, extra_notes = (
                self._score_single_card_multi(
                    cand.card_id,
                    obs.hero_class,
                    obs.arena_mode,
                    snap_hsr,
                    snap_fs,
                    apply_outside_bucket=False,
                )
            )
            pkg_ids = cand.package_card_ids
            if not pkg_ids:
                for pkg_snap in (snap_hsr, snap_fs):
                    if pkg_snap is None:
                        continue
                    pkg_ids = pkg_snap.lookup_package_ids(resolved_id) or pkg_snap.lookup_package_ids(cand.card_id)
                    if pkg_ids:
                        break
                    for alias in self._ensure_reprint_groups().get(cand.card_id, ()):
                        pkg_ids = pkg_snap.lookup_package_ids(alias)
                        if pkg_ids:
                            break
                    if pkg_ids:
                        break
            pkg_names = cand.package_names_zh or tuple(self.card_name_zh(pid) for pid in pkg_ids)

            group_cards = [resolved_id or cand.card_id, *pkg_ids]
            member_scores: list[float] = []
            fs_member_scores: list[float] = []
            hsr_member_scores: list[float] = []
            any_pub = from_pub
            for idx, m_cid in enumerate(group_cards):
                m_base, _mdwr, _mwr, _m_games, m_pub, _, m_srcs, _ = self._score_single_card_multi(
                    m_cid,
                    obs.hero_class,
                    obs.arena_mode,
                    snap_hsr,
                    snap_fs,
                    apply_outside_bucket=False,
                )
                any_pub = any_pub or m_pub
                other_in_group = tuple(c for j, c in enumerate(group_cards) if j != idx)
                m_curve, m_syn, _ = self.compute_deck_fit_breakdown(
                    m_cid,
                    obs.drafted_card_ids + other_in_group,
                    hero_class=obs.hero_class,
                    pick_index=obs.pick_index,
                    total_picks=obs.total_picks,
                    stats_snapshot=primary_snap,
                )
                member_scores.append(max(1.0, min(99.5, m_base + m_curve + m_syn)))
                for s_item in m_srcs:
                    if s_item["key"] == "firestone":
                        fs_member_scores.append(float(s_item["score"]))
                    elif s_item["key"] == "hsreplay":
                        hsr_member_scores.append(float(s_item["score"]))

            mean_sc = sum(member_scores) / len(member_scores)
            best_sc = max(member_scores)
            # BestCardTilt: 1st pick is the run's guaranteed bomb opportunity
            member_group_sc = max(1.0, min(99.5, mean_sc + 0.35 * (best_sc - mean_sc)))

            # Blend with authoritative HSReplay measured whole-package (1+3) win rate when available
            pkg_wr: Optional[float] = None
            if (
                self._enable_package_winrate_blend
                and snap_hsr is not None
                and self.draft_source in ("fusion", "hsreplay")
            ):
                pkg_wr = snap_hsr.lookup_package_win_rate(resolved_id, obs.hero_class) or snap_hsr.lookup_package_win_rate(
                    cand.card_id, obs.hero_class
                )
            if pkg_wr is not None and snap_hsr is not None:
                pkg_measured_sc = self._package_wr_to_score(pkg_wr, obs.hero_class, snap_hsr)
                w_pkg = _PKG_MEASURED_BLEND_WEIGHT if self.draft_source == "hsreplay" else 0.45
                group_total = max(1.0, min(99.5, w_pkg * pkg_measured_sc + (1.0 - w_pkg) * member_group_sc))
                any_pub = True
            else:
                group_total = member_group_sc

            syn_delta = group_total - base
            zh_name = cand.name_zh or self.card_name_zh(resolved_id or cand.card_id)
            pkg_desc = f" + 组合[{'/'.join(pkg_names)}]" if pkg_names else ""
            if pkg_wr is not None:
                wr_desc = f"整包胜率 {pkg_wr:.1f}%"
                metric = "deck"
            elif drawn_wr is not None:
                wr_desc = f"抽到胜率 {drawn_wr:.1f}%"
                metric = "drawn"
            elif deck_wr is not None:
                wr_desc = f"套牌胜率 {deck_wr:.1f}%"
                metric = "deck"
            elif any_pub:
                wr_desc = "主卡无统计 · 配套参考公开胜率"
                metric = "none"
            else:
                wr_desc = "离线元数据评估"
                metric = "none"
            if source_note and any_pub:
                wr_desc = f"{wr_desc} · {source_note}"
            pkg_fit_notes: list[str] = list(extra_notes)
            if pkg_wr is not None:
                pkg_fit_notes.append(f"整包胜率 {pkg_wr:.1f}%")
            if pkg_names:
                pkg_fit_notes.append(f"组合包加权({syn_delta:+.1f})")

            # Build package-level per-source summary entries for plaque display
            pkg_source_entries: list[dict[str, Any]] = []
            key_src_map = {item["key"]: item for item in key_sources}
            if fs_member_scores:
                fs_mean = sum(fs_member_scores) / len(fs_member_scores)
                fs_tilt = max(1.0, min(99.5, fs_mean + 0.35 * (max(fs_member_scores) - fs_mean)))
                base_item = key_src_map.get("firestone") or {}
                pkg_source_entries.append(
                    {
                        **base_item,
                        "key": "firestone",
                        "label": "Firestone",
                        "short_label": "火石",
                        "score": round(fs_tilt, 1),
                        "active": self.draft_source in ("fusion", "firestone"),
                    }
                )
            if hsr_member_scores or pkg_wr is not None:
                hsr_tilt = (
                    max(1.0, min(99.5, (sum(hsr_member_scores) / len(hsr_member_scores)) + 0.35 * (max(hsr_member_scores) - (sum(hsr_member_scores) / len(hsr_member_scores)))))
                    if hsr_member_scores
                    else 50.0
                )
                hsr_disp_sc = (
                    self._package_wr_to_score(pkg_wr, obs.hero_class, snap_hsr)
                    if (pkg_wr is not None and snap_hsr is not None)
                    else hsr_tilt
                )
                base_item = key_src_map.get("hsreplay") or {}
                pkg_source_entries.append(
                    {
                        **base_item,
                        "key": "hsreplay",
                        "label": "HSReplay",
                        "short_label": "HSR",
                        "score": round(hsr_disp_sc, 1),
                        "win_rate": round(pkg_wr, 1) if pkg_wr is not None else base_item.get("win_rate"),
                        "active": self.draft_source in ("fusion", "hsreplay"),
                    }
                )

            evals.append(
                DraftCandidateEval(
                    slot=cand.slot,
                    card_id=resolved_id or cand.card_id,
                    name_zh=zh_name,
                    total_score=group_total,
                    base_score=base,
                    synergy_delta=syn_delta,
                    drawn_win_rate=drawn_wr,
                    deck_win_rate=pkg_wr if pkg_wr is not None else deck_wr,
                    num_games=games,
                    from_public_stats=any_pub,
                    package_card_ids=tuple(pkg_ids),
                    package_names_zh=tuple(pkg_names),
                    fit_notes=tuple(pkg_fit_notes),
                    reason=f"{zh_name}{pkg_desc}（{wr_desc}）",
                    package_mean_score=mean_sc,
                    win_rate_metric=metric,
                    data_source_note=source_note if any_pub else "",
                    source_scores=tuple(pkg_source_entries),
                )
            )

        if not evals:
            return DraftDecision(
                phase="LEGENDARY_PACKAGE_PICK",
                chosen_slot=0,
                reason="未检测到候选传说组合包",
                provider_id=self.provider_id,
            )
        best = max(evals, key=lambda e: (e.total_score, -e.slot))
        return DraftDecision(
            phase="LEGENDARY_PACKAGE_PICK",
            chosen_slot=best.slot,
            chosen_card_id=best.card_id,
            chosen_name_zh=best.name_zh,
            score=best.total_score,
            reason=best.reason,
            evaluations=tuple(evals),
            provider_id=self.provider_id,
        )

    def _decide_card_pick(
        self,
        obs: DraftObservation,
        snap_hsr: Optional[ArenaStatsSnapshot],
        snap_fs: Optional[ArenaStatsSnapshot],
        primary_snap: Optional[ArenaStatsSnapshot],
    ) -> DraftDecision:
        source_note = self._mode_source_note(obs, primary_snap)
        evals: list[DraftCandidateEval] = []
        for cand in obs.candidates:
            base, drawn_wr, deck_wr, games, from_pub, resolved_id, source_entries, extra_notes = (
                self._score_single_card_multi(
                    cand.card_id,
                    obs.hero_class,
                    obs.arena_mode,
                    snap_hsr,
                    snap_fs,
                    apply_outside_bucket=True,
                )
            )
            eff_id = resolved_id or cand.card_id
            curve_delta, syn_delta, fit_notes = self.compute_deck_fit_breakdown(
                eff_id,
                obs.drafted_card_ids,
                hero_class=obs.hero_class,
                pick_index=obs.pick_index,
                total_picks=obs.total_picks,
                stats_snapshot=primary_snap,
                arena_mode=obs.arena_mode,
            )
            raw_total = base + curve_delta + syn_delta
            total = max(1.0, min(99.5, raw_total))
            notes_out = [*extra_notes, *fit_notes]
            if raw_total > 99.55:
                notes_out.append("总分封顶")
            elif raw_total < 0.95:
                notes_out.append("总分触底")

            zh_name = cand.name_zh or self.card_name_zh(eff_id)
            parts: list[str] = []
            if drawn_wr is not None:
                parts.append(f"抽到胜率 {drawn_wr:.1f}% ({games}场)")
                metric = "drawn"
            elif deck_wr is not None:
                parts.append(f"套牌胜率 {deck_wr:.1f}% ({games}场)")
                metric = "deck"
            else:
                parts.append("离线元数据评分")
                metric = "none"
            if len(source_entries) >= 2:
                src_brief = " / ".join(f"{s['short_label']}{s['score']:.1f}" for s in source_entries)
                parts.append(src_brief)
            if source_note and from_pub:
                parts.append(source_note)
            if notes_out:
                parts.extend(notes_out)
            evals.append(
                DraftCandidateEval(
                    slot=cand.slot,
                    card_id=eff_id,
                    name_zh=zh_name,
                    total_score=total,
                    base_score=base,
                    curve_delta=curve_delta,
                    synergy_delta=syn_delta,
                    drawn_win_rate=drawn_wr,
                    deck_win_rate=deck_wr,
                    num_games=games,
                    from_public_stats=from_pub,
                    fit_notes=tuple(notes_out),
                    reason=" · ".join(parts),
                    win_rate_metric=metric,
                    data_source_note=source_note if from_pub else "",
                    source_scores=source_entries,
                )
            )

        if not evals:
            return DraftDecision(
                phase=obs.phase,
                chosen_slot=0,
                reason="未检测到候选卡牌",
                provider_id=self.provider_id,
            )
        best = max(evals, key=lambda e: (e.total_score, -e.slot))
        return DraftDecision(
            phase=obs.phase,
            chosen_slot=best.slot,
            chosen_card_id=best.card_id,
            chosen_name_zh=best.name_zh,
            score=best.total_score,
            reason=f"{best.name_zh}（综合 {best.total_score:.1f} 分：{best.reason}）",
            evaluations=tuple(evals),
            provider_id=self.provider_id,
        )

    def _same_card_aliases(self, card_id: str, snap: Optional[ArenaStatsSnapshot]) -> set[str]:
        aliases = {card_id}
        aliases.update(self._ensure_reprint_groups().get(card_id, ()))
        if snap is not None:
            aliases.update(snap.reprint_groups.get(card_id, ()))
        return {a for a in aliases if a}

    def _decide_redraft_cut(
        self,
        obs: DraftObservation,
        snap_hsr: Optional[ArenaStatsSnapshot],
        snap_fs: Optional[ArenaStatsSnapshot],
        primary_snap: Optional[ArenaStatsSnapshot],
    ) -> DraftDecision:
        """Rank the post-loss deck ascending globally; only pick a visible slot if it matches a global cut target."""
        deck = list(obs.drafted_card_ids)
        if obs.redraft_cuts_remaining is not None:
            cuts_needed = max(0, int(obs.redraft_cuts_remaining))
        elif len(deck) > obs.total_picks:
            cuts_needed = len(deck) - obs.total_picks
        elif deck:
            cuts_needed = min(len(deck), 5)
        else:
            cuts_needed = 5 if obs.candidates else 0

        if cuts_needed == 0:
            return DraftDecision(
                phase="REDRAFT_CUT",
                chosen_slot=-1,
                chosen_card_id="",
                chosen_name_zh="",
                score=0.0,
                reason="套牌已满足 30 张上限，无需继续剔牌",
                evaluations=(),
                cut_card_ids=(),
                provider_id=self.provider_id,
            )

        # Score every card instance in the full deck globally
        scored_deck: list[tuple[float, str, int]] = []
        for idx, cid in enumerate(deck):
            rest = tuple(deck[:idx] + deck[idx + 1 :])
            base, *_ = self._score_single_card_multi(
                cid, obs.hero_class, obs.arena_mode, snap_hsr, snap_fs, apply_outside_bucket=True
            )
            curve_d, syn_d, _ = self.compute_deck_fit_breakdown(
                cid,
                rest,
                hero_class=obs.hero_class,
                pick_index=30,
                total_picks=30,
                stats_snapshot=primary_snap,
                arena_mode=obs.arena_mode,
                is_redraft_cut=True,
            )
            scored_deck.append((max(1.0, min(99.5, base + curve_d + syn_d)), cid, idx))
        scored_deck.sort(key=lambda item: (item[0], item[1], item[2]))
        recommended_cuts = tuple(item[1] for item in scored_deck[:cuts_needed])

        evals: list[DraftCandidateEval] = []
        if obs.candidates:
            for cand in obs.candidates:
                base, drawn_wr, deck_wr, games, from_pub, resolved_id, source_entries, _ = (
                    self._score_single_card_multi(
                        cand.card_id,
                        obs.hero_class,
                        obs.arena_mode,
                        snap_hsr,
                        snap_fs,
                        apply_outside_bucket=True,
                    )
                )
                eff_id = resolved_id or cand.card_id
                rest = list(deck)
                cand_aliases = (
                    self._same_card_aliases(cand.card_id, primary_snap)
                    | self._same_card_aliases(eff_id, primary_snap)
                )
                for rem_i, d_cid in enumerate(rest):
                    if d_cid in cand_aliases:
                        rest.pop(rem_i)
                        break
                curve_d, syn_d, notes = self.compute_deck_fit_breakdown(
                    eff_id,
                    tuple(rest),
                    hero_class=obs.hero_class,
                    pick_index=30,
                    total_picks=30,
                    stats_snapshot=primary_snap,
                    arena_mode=obs.arena_mode,
                    is_redraft_cut=True,
                )
                tot = max(1.0, min(99.5, base + curve_d + syn_d))
                metric = "drawn" if drawn_wr is not None else ("deck" if deck_wr is not None else "none")
                evals.append(
                    DraftCandidateEval(
                        slot=cand.slot,
                        card_id=eff_id,
                        name_zh=cand.name_zh or self.card_name_zh(eff_id),
                        total_score=tot,
                        base_score=base,
                        curve_delta=curve_d,
                        synergy_delta=syn_d,
                        drawn_win_rate=drawn_wr,
                        deck_win_rate=deck_wr,
                        num_games=games,
                        from_public_stats=from_pub,
                        fit_notes=tuple(notes),
                        reason=" · ".join(notes) if notes else "低边际贡献待剔除",
                        win_rate_metric=metric,
                        source_scores=source_entries,
                    )
                )

            if recommended_cuts:
                cut_rank_by_slot: list[tuple[int, float, int, DraftCandidateEval]] = []
                for ev in evals:
                    ev_aliases = (
                        self._same_card_aliases(ev.card_id, primary_snap)
                        | self._same_card_aliases(obs.candidates[evals.index(ev)].card_id, primary_snap)
                    )
                    best_rank = None
                    for r_idx, target_cid in enumerate(recommended_cuts):
                        if target_cid in ev_aliases:
                            best_rank = r_idx
                            break
                    if best_rank is not None:
                        cut_rank_by_slot.append((best_rank, ev.total_score, ev.slot, ev))

                if cut_rank_by_slot:
                    cut_rank_by_slot.sort(key=lambda item: (item[0], item[1], item[2]))
                    chosen_ev = cut_rank_by_slot[0][3]
                    return DraftDecision(
                        phase="REDRAFT_CUT",
                        chosen_slot=chosen_ev.slot,
                        chosen_card_id=chosen_ev.card_id,
                        chosen_name_zh=chosen_ev.name_zh,
                        score=chosen_ev.total_score,
                        reason=f"建议剔除「{chosen_ev.name_zh}」（全套牌最低边际分 {chosen_ev.total_score:.1f}）",
                        evaluations=tuple(evals),
                        cut_card_ids=recommended_cuts,
                        provider_id=self.provider_id,
                    )

                top_target = recommended_cuts[0]
                top_zh = self.card_name_zh(top_target)
                top_sc = scored_deck[0][0]
                return DraftDecision(
                    phase="REDRAFT_CUT",
                    chosen_slot=-1,
                    chosen_card_id=top_target,
                    chosen_name_zh=top_zh,
                    score=top_sc,
                    reason=f"建议滚动定位并剔除「{top_zh}」（全套牌最低边际分 {top_sc:.1f}，当前可见列表未包含目标卡）",
                    evaluations=tuple(evals),
                    cut_card_ids=recommended_cuts,
                    provider_id=self.provider_id,
                )

            weakest = min(evals, key=lambda e: (e.total_score, e.card_id, e.slot))
            return DraftDecision(
                phase="REDRAFT_CUT",
                chosen_slot=weakest.slot,
                chosen_card_id=weakest.card_id,
                chosen_name_zh=weakest.name_zh,
                score=weakest.total_score,
                reason=f"建议剔除「{weakest.name_zh}」（可见列表最低边际分 {weakest.total_score:.1f}）",
                evaluations=tuple(evals),
                cut_card_ids=tuple(e.card_id for e in sorted(evals, key=lambda e: (e.total_score, e.card_id))[:cuts_needed]),
                provider_id=self.provider_id,
            )

        first_cut = recommended_cuts[0] if recommended_cuts else ""
        first_zh = self.card_name_zh(first_cut) if first_cut else ""
        first_sc = scored_deck[0][0] if scored_deck else 0.0
        return DraftDecision(
            phase="REDRAFT_CUT",
            chosen_slot=-1,
            chosen_card_id=first_cut,
            chosen_name_zh=first_zh,
            score=first_sc,
            reason=f"建议优先剔除：{', '.join(self.card_name_zh(c) for c in recommended_cuts)}",
            cut_card_ids=recommended_cuts,
            provider_id=self.provider_id,
        )
