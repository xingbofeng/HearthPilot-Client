# -*- coding: utf-8 -*-
"""Declarative Hearthstone Secret pool resolver, block-window eliminator, and Bayesian ranker.

Pure-log, zero-memory-injection secret tracking across Standard, Wild, and Arena:
- Resolves the exact legal secret pool for `(format_type, game_type, secret_class)`:
  * Arena (`GT_ARENA` / `GT_UNDERGROUND_ARENA`): filtered strictly to the active Arena pool
    (`arena_pool_ids`) when available, falling back to `CORE` + recent sets.
  * Standard (`FT_STANDARD`): filtered to `CORE` + active Standard sets.
  * Wild (`FT_WILD` / other): all collectible non-Vanilla secrets of that class.
- Eliminates candidate secrets conservatively at the end of top-level action windows
  (`PLAY`, `ATTACK`, `DEATHS`, `TURN_END`, `TURN_START`, `DAMAGE`, `DRAW`, `MANA_SPENT`) ONLY when:
  1. No secret-blocking aura (`Tight-Lipped Witness` `MAW_014`) is in play.
  2. No opponent secret triggered during that window (prevents false elimination when
     another secret countered a spell or killed an attacker), EXCEPT FIFO play-order
     deduction on secrets played *earlier* than a triggered secret!
  3. Multi-secret uniqueness holds (opponent cannot control two copies of the same secret).
  4. All trigger prerequisites (board space, hand space, minion counts) held.
- Ranks remaining candidates by **Bayesian posterior probability** combining Firestone
  meta popularity priors + opponent archetype decklist boosting, and synthesizes a 1-line
  low-cost optimal **probe order recommendation (`test_advice`)**.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

# Trigger event constants
EVT_SPELL = "spell"
EVT_SPELL_ON_MINION = "spell_on_minion"
EVT_MINION = "minion"
EVT_WEAPON = "weapon"
EVT_HERO_POWER = "hero_power"
EVT_FRESH_CARD = "fresh_card"
EVT_THIRD_CARD = "third_card"
EVT_SECOND_CARD_DRAWN = "second_card_drawn"
EVT_ALL_MANA_SPENT = "all_mana_spent"
EVT_ATTACK = "attack"
EVT_MINION_ATTACKS = "minion_attacks"
EVT_HERO_ATTACKED = "hero_attacked"
EVT_MINION_ATTACKS_HERO = "minion_attacks_hero"
EVT_MINION_ATTACKED = "minion_attacked"
EVT_OPPO_HERO_DAMAGED = "oppo_hero_damaged"
EVT_MINION_DEALT_3_PLUS = "minion_dealt_3_plus"
EVT_MINION_DIES = "minion_dies"
EVT_TURN_START = "turn_start"
EVT_TURN_END = "turn_end"
EVT_TURN_END_ZERO_MANA = "turn_end_zero_mana"
EVT_TURN_END_OPPO_UNDAMAGED = "turn_end_oppo_undamaged"
EVT_OPPO_FRESH_MINION_DIES = "oppo_fresh_minion_dies"
EVT_BARGAIN_BIN_TWO_TYPES = "bargain_bin_two_types"

EVENT_REASON_ZH: dict[str, str] = {
    EVT_SPELL: "你施放了法术未触发",
    EVT_SPELL_ON_MINION: "对随从施放法术未触发",
    EVT_MINION: "你打出了随从未触发",
    EVT_WEAPON: "你打出了武器未触发",
    EVT_HERO_POWER: "使用英雄技能未触发",
    EVT_FRESH_CARD: "使用当回合入手牌未触发",
    EVT_THIRD_CARD: "本回合打出第 3 张牌未触发",
    EVT_SECOND_CARD_DRAWN: "单回合抽第 2 张牌未触发",
    EVT_ALL_MANA_SPENT: "花光全部法力值未触发",
    EVT_ATTACK: "你发起攻击未触发",
    EVT_MINION_ATTACKS: "你的随从攻击未触发",
    EVT_HERO_ATTACKED: "攻击敌方英雄未触发",
    EVT_MINION_ATTACKS_HERO: "随从攻击敌方英雄未触发",
    EVT_MINION_ATTACKED: "攻击敌方随从未触发",
    EVT_OPPO_HERO_DAMAGED: "敌方英雄受伤未触发",
    EVT_MINION_DEALT_3_PLUS: "随从造成 ≥3 点伤害未触发",
    EVT_MINION_DIES: "敌方随从死亡未触发",
    EVT_TURN_START: "对手回合开始未触发",
    EVT_TURN_END: "我方回合结束未触发",
    EVT_TURN_END_ZERO_MANA: "零费结束回合未触发",
    EVT_TURN_END_OPPO_UNDAMAGED: "敌方未受伤结束回合未触发",
    EVT_OPPO_FRESH_MINION_DIES: "上回合进场的敌方随从阵亡未触发",
    EVT_BARGAIN_BIN_TWO_TYPES: "已打出多种类型卡牌且敌方牌库有牌未触发",
}

EVENT_TRIGGER_HINT_ZH: dict[str, str] = {
    EVT_SPELL: "施放法术触发",
    EVT_SPELL_ON_MINION: "法术指随从触发",
    EVT_MINION: "打出随从触发",
    EVT_WEAPON: "打出武器触发",
    EVT_HERO_POWER: "英雄技能触发",
    EVT_FRESH_CARD: "打当回合新牌触发",
    EVT_THIRD_CARD: "单回合出 3 张牌触发",
    EVT_SECOND_CARD_DRAWN: "单回合抽 2 张牌触发",
    EVT_ALL_MANA_SPENT: "花光法力触发",
    EVT_ATTACK: "任意攻击触发",
    EVT_MINION_ATTACKS: "随从攻击触发",
    EVT_HERO_ATTACKED: "攻击英雄触发",
    EVT_MINION_ATTACKS_HERO: "随从打脸触发",
    EVT_MINION_ATTACKED: "攻击随从触发",
    EVT_OPPO_HERO_DAMAGED: "英雄受伤触发",
    EVT_MINION_DEALT_3_PLUS: "随从伤≥3触发",
    EVT_MINION_DIES: "敌随从死亡触发",
    EVT_TURN_START: "敌回合开始触发",
    EVT_TURN_END: "回合结束触发",
    EVT_TURN_END_ZERO_MANA: "零费结束回合触发",
    EVT_TURN_END_OPPO_UNDAMAGED: "未伤敌结束触发",
    EVT_OPPO_FRESH_MINION_DIES: "上回合新随从阵亡触发",
    EVT_BARGAIN_BIN_TWO_TYPES: "打出随从/法术/武器触发",
}

FALLBACK_TRIGGER_HINT_ZH: dict[str, str] = {
    "EX1_295": "承受致命伤害触发",
    "CFM_026": "打出随从(手有随从)",
    "MIS_105": "打出随从/法术/武器",
    "TIME_620": "上回合随从阵亡触发",
}

# Prerequisite flags
NEED_ROOM = "room"             # opponent board < 7
NEED_HAND_ROOM = "hand_room"   # opponent hand < 10
NEED_THEIR_MINION = "their_minion"
NEED_THEIR_TWO = "their_two"
NEED_OUR_MINION = "our_minion"
NEED_OUR_THREE = "our_three"
NEED_OPPO_DECK = "oppo_deck"   # opponent deck >= 2 cards

# Cards in PLAY that prevent secrets from revealing/triggering (e.g. 闭嘴证人 Tight-Lipped Witness)
SECRET_BLOCKING_CARD_IDS: frozenset[str] = frozenset({
    "MAW_014",
    "CORE_MAW_014",
})


@dataclass(frozen=True)
class SecretRule:
    event: str
    needs: frozenset[str] = frozenset()


def _r(event: str, *needs: str) -> SecretRule:
    return SecretRule(event, frozenset(needs))


def _canonical_secret_id(card_id: str) -> str:
    cid = str(card_id or "").strip()
    if cid.startswith("CORE_"):
        return cid[5:]
    if cid.startswith("VAN_"):
        return cid[4:]
    return cid


# Trigger rules keyed by canonical base card ID (Core/Classic reprints match automatically).
# Secrets with hidden/log-ambiguous conditions (e.g. Ice Block, Hidden Cache, Bargain Bin)
# are deliberately omitted from auto-elimination so they are NEVER falsely crossed out.
SECRET_RULES: dict[str, SecretRule] = {
    # Hunter
    "EX1_610": _r(EVT_HERO_ATTACKED),                           # 爆炸陷阱
    "EX1_611": _r(EVT_MINION_ATTACKS),                          # 冰冻陷阱
    "EX1_609": _r(EVT_MINION),                                  # 狙击
    "WON_018": _r(EVT_MINION),                                  # 狙击 (时光之穴)
    "EX1_554": _r(EVT_MINION_ATTACKED, NEED_ROOM),              # 毒蛇陷阱
    "EX1_533": _r(EVT_HERO_ATTACKED),                           # 误导
    "AT_060": _r(EVT_HERO_ATTACKED, NEED_ROOM),                 # 捕熊陷阱
    "LOE_021": _r(EVT_HERO_POWER),                              # 毒镖陷阱
    "KAR_004": _r(EVT_SPELL, NEED_ROOM),                        # 豹子戏法
    "ICC_200": _r(EVT_MINION_ATTACKED, NEED_ROOM),              # 眼镜蛇陷阱
    "LOOT_079": _r(EVT_HERO_ATTACKED, NEED_ROOM),               # 游荡怪物
    "GIL_577": _r(EVT_THIRD_CARD, NEED_ROOM),                   # 捕鼠陷阱
    "ULD_152": _r(EVT_SPELL, NEED_OUR_MINION),                  # 压感陷阱
    "BT_203": _r(EVT_MINION_ATTACKED, NEED_ROOM),               # 集群战术
    "DMF_123": _r(EVT_TURN_START, NEED_THEIR_TWO, NEED_ROOM),   # 打开兽笼
    "AV_226": _r(EVT_SPELL),                                    # 冰霜陷阱
    "TSC_929": _r(EVT_MINION_DIES),                             # 紧急机动
    "MAW_010": _r(EVT_THIRD_CARD),                              # 否决动议
    "NX2_013": _r(EVT_MINION, NEED_ROOM),                       # 僵尸蜂群
    "TTN_504": _r(EVT_MINION_ATTACKED),                         # 诱骗诡计
    "JAM_003": _r(EVT_TURN_END_ZERO_MANA, NEED_ROOM),           # 暗藏深意 (0费结束回合召唤3费随从)
    "TIME_620": _r(EVT_OPPO_FRESH_MINION_DIES, NEED_ROOM),      # 失时往生 (上回合使用的友方随从死亡复活)
    "MIS_105": _r(EVT_BARGAIN_BIN_TWO_TYPES, NEED_HAND_ROOM, NEED_OPPO_DECK),  # 折价篓 (打出至少两类卡牌后敌方仍未抽牌)
    # Mage
    "EX1_287": _r(EVT_SPELL),                                   # 法术反制
    "EX1_289": _r(EVT_HERO_ATTACKED),                           # 寒冰护体
    "EX1_294": _r(EVT_MINION, NEED_ROOM),                       # 镜像实体
    "EX1_594": _r(EVT_MINION_ATTACKS_HERO),                     # 蒸发
    "tt_010": _r(EVT_SPELL_ON_MINION, NEED_ROOM),               # 扰咒术
    "FP1_018": _r(EVT_MINION_DIES, NEED_HAND_ROOM),             # 复制
    "AT_002": _r(EVT_MINION_DIES),                              # 轮回
    "CFM_620": _r(EVT_MINION),                                  # 变形药水
    "UNG_024": _r(EVT_SPELL, NEED_HAND_ROOM),                   # 法术共鸣
    "ICC_082": _r(EVT_MINION, NEED_HAND_ROOM),                  # 寒冰克隆
    "LOOT_101": _r(EVT_MINION),                                 # 爆炸符文
    "TRL_400": _r(EVT_MINION_ATTACKS_HERO, NEED_ROOM),          # 裂魂残像
    "ULD_239": _r(EVT_MINION_ATTACKS_HERO),                     # 火焰结界
    "BT_003": _r(EVT_SPELL, NEED_ROOM),                         # 虚空之风传送门
    "DMF_107": _r(EVT_TURN_END_OPPO_UNDAMAGED, NEED_HAND_ROOM), # 非公平游戏
    "BAR_812": _r(EVT_MINION_ATTACKED, NEED_ROOM),              # 绿洲盟军
    "MAW_006": _r(EVT_MINION),                                  # 异议
    "REV_516": _r(EVT_MINION_ATTACKED, NEED_ROOM),              # 复仇之像
    "WW_422": _r(EVT_FRESH_CARD, NEED_HAND_ROOM),               # 艾泽里特矿脉
    "DEEP_000": _r(EVT_TURN_START, NEED_THEIR_MINION, NEED_ROOM),  # 召唤结界
    "END_024": _r(EVT_TURN_END, NEED_OUR_MINION),               # 无穷烈焰
    "JAIL_315": _r(EVT_MINION_ATTACKS),                         # 秘法误导
    # Paladin
    "EX1_130": _r(EVT_ATTACK, NEED_ROOM),                       # 崇高牺牲
    "EX1_132": _r(EVT_OPPO_HERO_DAMAGED),                       # 以眼还眼
    "EX1_136": _r(EVT_MINION_DIES, NEED_ROOM),                  # 救赎
    "EX1_379": _r(EVT_MINION),                                  # 忏悔
    "FP1_020": _r(EVT_MINION_DIES, NEED_THEIR_MINION),          # 复仇
    "AT_073": _r(EVT_TURN_START, NEED_THEIR_MINION),            # 争强好胜
    "LOE_027": _r(EVT_MINION, NEED_OUR_THREE),                  # 神圣试炼
    "CFM_800": _r(EVT_MINION_DIES, NEED_HAND_ROOM),             # 战术撤离
    "GIL_903": _r(EVT_THIRD_CARD),                              # 隐秘的智慧
    "BOT_908": _r(EVT_MINION_ATTACKED),                         # 自动防御矩阵
    "DAL_570": _r(EVT_SPELL, NEED_THEIR_MINION),                # 永不屈服
    "DMF_236": _r(EVT_SPELL),                                   # 古神在上
    "BAR_550": _r(EVT_MINION_ATTACKED, NEED_ROOM),              # 迅疾救兵
    "WC_033": _r(EVT_THIRD_CARD),                               # 公正审判
    "CS3_016": _r(EVT_MINION_DEALT_3_PLUS),                     # 清算
    # Rogue
    "LOOT_204": _r(EVT_MINION_DIES, NEED_HAND_ROOM),            # 诈死
    "LOOT_210": _r(EVT_MINION_ATTACKED, NEED_OUR_MINION),       # 叛变
    "LOOT_214": _r(EVT_OPPO_HERO_DAMAGED),                      # 闪避
    "BT_707": _r(EVT_MINION, NEED_ROOM),                        # 伏击
    "BT_709": _r(EVT_HERO_ATTACKED),                            # 邪恶计谋
    "BT_042": _r(EVT_SPELL),                                    # 偷天换日
    "SCH_706": _r(EVT_TURN_END, NEED_HAND_ROOM),                # 抄袭
    "DMF_513": _r(EVT_MINION_ATTACKS_HERO, NEED_ROOM),          # 暗影克隆
    "YOP_017": _r(EVT_SECOND_CARD_DRAWN),                       # 蕉猾诡计 (单回合抽第2张牌变香蕉)
    "REV_828": _r(EVT_MINION, NEED_ROOM),                       # 绑架
    "REV_827": _r(EVT_TURN_END, NEED_ROOM),                     # 缠人处境
    "REV_825": _r(EVT_ALL_MANA_SPENT, NEED_HAND_ROOM),          # 双面生意
    "MAW_018": _r(EVT_TURN_START),                              # 伪证
}

# Current Standard legal expansion sets (plus CORE & EVENT) aligned with FasterStone OfflinePoolPolicy
STANDARD_SECRET_SETS: frozenset[str] = frozenset({
    "CORE",
    "EMERALD_DREAM",
    "THE_LOST_CITY",
    "TIME_TRAVEL",
    "CATACLYSM",
    "ESCAPEFROM_VIOLET_HOLD",
    "BE",
    "EVENT",
})

CLASS_SECRET_COST: dict[str, int] = {
    "MAGE": 3,
    "HUNTER": 2,
    "ROGUE": 2,
    "PALADIN": 1,
}


@dataclass
class ActiveOpponentSecret:
    entity_id: str
    secret_class: str
    turn_played: int
    order_seq: int = 0
    candidates: list[str] = field(default_factory=list)
    eliminated: dict[str, str] = field(default_factory=dict)  # card_id -> Chinese reason
    resolved_card_id: str = ""
    played_card_types_seen: set[str] = field(default_factory=set)


class SecretWatcher:
    """Watches opponent secrets, eliminates impossible candidates, and computes Bayesian odds."""

    def __init__(
        self,
        all_cards_by_id: Optional[dict[str, dict[str, Any]]] = None,
        *,
        arena_pool_ids: Optional[Iterable[str]] = None,
    ) -> None:
        self._cards = all_cards_by_id or {}
        self._arena_pool: frozenset[str] = frozenset(str(x) for x in (arena_pool_ids or ()) if x)
        # Pre-index collectible secrets by class
        self._secrets_by_class: dict[str, list[dict[str, Any]]] = {}
        for _cid, meta in self._cards.items():
            if not isinstance(meta, dict) or not meta.get("collectible"):
                continue
            if str(meta.get("set") or "").upper() in ("VANILLA", "CORE_HIDDEN"):
                continue
            mechs = {str(m).upper() for m in (meta.get("mechanics") or ())}
            if "SECRET" not in mechs:
                continue
            cls = str(meta.get("cardClass") or "").upper()
            if cls:
                self._secrets_by_class.setdefault(cls, []).append(meta)
        self.reset()

    def set_arena_pool(self, pool_ids: Optional[Iterable[str]]) -> None:
        self._arena_pool = frozenset(str(x) for x in (pool_ids or ()) if x)

    def reset(self) -> None:
        self._active: dict[str, ActiveOpponentSecret] = {}
        self._next_seq: int = 1
        self._manual_excluded: set[str] = set()
        self._my_cards_played_this_turn: int = 0
        self._my_cards_turn_num: int = -1
        self._my_cards_drawn_this_turn: int = 0
        self._my_draw_turn_num: int = -1
        self._oppo_damaged_turn_num: int = -1
        self._my_hand_entered_turn: dict[str, int] = {}
        self._oppo_minion_played_turn: dict[str, int] = {}
        self._last_damage_source_eid: str = ""
        # Active top-level window state
        self._window_depth: int = 0
        self._window_events: set[str] = set()
        self._window_secret_triggered: bool = False
        self._window_pre_conds: dict[str, bool] = {}
        self._window_play_eid: str = ""
        self._window_play_events: set[str] = set()
        self._window_play_counted: bool = False
        self._window_play_ctype: str = ""
        self._countered_eids: set[str] = set()

    def toggle_manual_exclude(self, card_id: str) -> bool:
        """Manually cross off or restore a secret candidate. Returns True if now excluded."""
        cid = str(card_id or "").strip()
        if not cid:
            return False
        if cid in self._manual_excluded:
            self._manual_excluded.discard(cid)
            return False
        self._manual_excluded.add(cid)
        return True

    def clear_manual_excludes(self) -> None:
        self._manual_excluded.clear()

    def resolve_pool(self, secret_class: str, *, game_type: str = "", format_type: str = "") -> list[str]:
        """Resolve deduplicated legal secret card_ids for the class and game mode."""
        cls = str(secret_class or "").upper()
        all_cls = self._secrets_by_class.get(cls) or []
        if not all_cls:
            return []

        gt = str(game_type or "").upper()
        ft = str(format_type or "").upper()
        is_arena = gt in ("GT_ARENA", "GT_UNDERGROUND_ARENA")

        selected: list[dict[str, Any]] = []
        is_standard = ft == "FT_STANDARD" or (not ft and not is_arena)
        if is_arena and self._arena_pool:
            pool_canon = {_canonical_secret_id(x) for x in self._arena_pool}
            selected = [
                m for m in all_cls
                if m["id"] in self._arena_pool or _canonical_secret_id(m["id"]) in pool_canon
            ]
        elif is_standard:
            selected = [m for m in all_cls if str(m.get("set") or "").upper() in STANDARD_SECRET_SETS]
        elif ft == "FT_WILD":
            selected = list(all_cls)
        else:
            # Arena fallback when live pool is not yet fetched
            selected = [m for m in all_cls if str(m.get("set") or "").upper() in STANDARD_SECRET_SETS] or list(all_cls)

        if not selected:
            # NEVER dump Wild secrets into Standard when a class (e.g. Paladin/Rogue) currently has 0 Standard secrets!
            return []

        by_canon: dict[str, dict[str, Any]] = {}
        for m in selected:
            canon = _canonical_secret_id(m["id"])
            prev = by_canon.get(canon)
            if prev is None or (str(m.get("set") or "").upper() == "CORE" and str(prev.get("set") or "").upper() != "CORE"):
                by_canon[canon] = m
        ordered = sorted(by_canon.values(), key=lambda x: (int(x.get("cost") or 0), str(x.get("name") or x["id"])))
        return [str(m["id"]) for m in ordered]

    def _has_secret_blocker_in_play(self, log_state: Any) -> bool:
        for ent in log_state.entity_dict.values():
            if str(ent.query_tag("ZONE") or "") == "PLAY":
                cid = str(getattr(ent, "card_id", "") or "")
                if cid in SECRET_BLOCKING_CARD_IDS or _canonical_secret_id(cid) == "MAW_014":
                    if int(ent.query_tag("SILENCED") or 0) == 0 and int(ent.query_tag("DORMANT") or 0) == 0:
                        return True
        return False

    def _board_conditions(self, log_state: Any) -> dict[str, bool]:
        my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
        oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
        my_minions = 0
        oppo_minions = 0
        oppo_hand = 0
        oppo_deck = 0
        for ent in log_state.entity_dict.values():
            zone = str(ent.query_tag("ZONE") or "")
            ctrl = str(ent.query_tag("CONTROLLER") or "")
            ctype = str(ent.cardtype or "")
            if zone == "PLAY" and ctype in ("MINION", "LOCATION"):
                if ctrl == my_pid:
                    my_minions += 1
                elif ctrl == oppo_pid:
                    oppo_minions += 1
            elif zone == "HAND" and ctrl == oppo_pid and ctype not in ("HERO", "HERO_POWER", "ENCHANTMENT"):
                oppo_hand += 1
            elif zone == "DECK" and ctrl == oppo_pid and ctype not in ("HERO", "HERO_POWER", "ENCHANTMENT"):
                oppo_deck += 1
        return {
            NEED_ROOM: oppo_minions < 7,
            NEED_HAND_ROOM: oppo_hand < 10,
            NEED_THEIR_MINION: oppo_minions >= 1,
            NEED_THEIR_TWO: oppo_minions >= 2,
            NEED_OUR_MINION: my_minions >= 1,
            NEED_OUR_THREE: my_minions >= 3,
            NEED_OPPO_DECK: oppo_deck >= 2,
        }

    def on_friendly_hand_entry(self, entity_id: str, log_state: Any, *, from_deck: bool = False) -> None:
        turn = int(getattr(log_state, "game_num_turns_in_play", 0) or 0)
        self._my_hand_entered_turn[str(entity_id)] = turn
        if from_deck and self._active:
            is_my_turn = False
            try:
                is_my_turn = bool(log_state.available and log_state.is_my_turn)
            except Exception:
                pass
            if is_my_turn and turn > 0:
                if self._my_draw_turn_num != turn:
                    self._my_draw_turn_num = turn
                    self._my_cards_drawn_this_turn = 0
                self._my_cards_drawn_this_turn += 1
                if self._my_cards_drawn_this_turn >= 2:
                    if self._window_depth > 0:
                        self._window_events.add(EVT_SECOND_CARD_DRAWN)
                    elif not self._has_secret_blocker_in_play(log_state):
                        conds = self._board_conditions(log_state)
                        self._apply_eliminations({EVT_SECOND_CARD_DRAWN}, conds, conds)

    def on_damage_tag(self, target_eid: str, new_damage: int, old_damage: int, log_state: Any) -> None:
        """Observe DAMAGE tag increase on entities to catch hero-damaged & 3+-minion-damage secrets."""
        delta = int(new_damage) - int(old_damage)
        if delta <= 0:
            return
        self._record_damage_amount(target_eid, delta, log_state)

    def on_armor_damaged(self, target_eid: str, armor_lost: int, log_state: Any) -> None:
        """Observe ARMOR loss (armored hero hit without DAMAGE increasing) for Rigged Faire Game / Eye for an Eye."""
        if int(armor_lost) <= 0:
            return
        self._record_damage_amount(target_eid, int(armor_lost), log_state)

    def _record_damage_amount(self, target_eid: str, delta: int, log_state: Any) -> None:
        turn = int(getattr(log_state, "game_num_turns_in_play", 0) or 0)
        target = log_state.entity_dict.get(str(target_eid))
        if target is None:
            return
        oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
        my_pid = str(getattr(log_state, "my_player_id", "0") or "0")

        if str(target.query_tag("CONTROLLER") or "") == oppo_pid and str(target.cardtype or "") == "HERO":
            self._oppo_damaged_turn_num = turn
            try:
                if self._active and log_state.available and log_state.is_my_turn:
                    if self._window_depth > 0:
                        self._window_events.add(EVT_OPPO_HERO_DAMAGED)
                    elif not self._has_secret_blocker_in_play(log_state):
                        conds = self._board_conditions(log_state)
                        self._apply_eliminations({EVT_OPPO_HERO_DAMAGED}, conds, conds)
            except Exception:
                pass

        if delta >= 3 and self._active and self._last_damage_source_eid:
            src = log_state.entity_dict.get(self._last_damage_source_eid)
            if src is not None and str(src.query_tag("CONTROLLER") or "") == my_pid and str(src.cardtype or "") == "MINION":
                try:
                    if log_state.available and log_state.is_my_turn and self._window_depth > 0:
                        self._window_events.add(EVT_MINION_DEALT_3_PLUS)
                except Exception:
                    pass

    def on_card_countered(self, entity_id: str) -> None:
        """Cancel secret elimination events if a played card was countered by a non-secret (e.g. Blademaster Okani)."""
        eid = str(entity_id)
        self._countered_eids.add(eid)
        if eid and eid == self._window_play_eid:
            for ev in self._window_play_events:
                self._window_events.discard(ev)
            self._window_play_events.clear()
            self._window_play_ctype = ""
            if self._window_play_counted and self._my_cards_played_this_turn > 0:
                self._my_cards_played_this_turn -= 1
                self._window_play_counted = False

    def on_Proposed_damage_source(self, source_eid: str) -> None:
        self._last_damage_source_eid = str(source_eid or "")

    def on_mana_changed(self, log_state: Any) -> None:
        """Detect when local player spends all remaining mana crystals (`REV_825` Double Cross)."""
        if not self._active or not getattr(log_state, "available", False):
            return
        try:
            if not log_state.is_my_turn or log_state.my_entity_id not in log_state.entity_dict:
                return
            my_e = log_state.my_entity
            res = int(my_e.query_tag("RESOURCES") or 0)
            used = int(my_e.query_tag("RESOURCES_USED") or 0)
            temp = int(my_e.query_tag("TEMP_RESOURCES") or 0)
            avail = res - used + temp
            if used > 0 and avail <= 0:
                if self._window_depth > 0:
                    self._window_events.add(EVT_ALL_MANA_SPENT)
                elif not self._has_secret_blocker_in_play(log_state):
                    conds = self._board_conditions(log_state)
                    self._apply_eliminations({EVT_ALL_MANA_SPENT}, conds, conds)
        except Exception:
            pass

    def on_secret_entered(
        self,
        entity_id: str,
        secret_class: str,
        log_state: Any,
    ) -> None:
        eid = str(entity_id)
        if eid in self._active:
            return
        turn = max(1, int(getattr(log_state, "game_num_turns_in_play", 1) or 1))
        round_num = max(1, (turn + 1) // 2)
        cls = str(secret_class or "").upper()
        candidates = self.resolve_pool(
            cls,
            game_type=str(getattr(log_state, "game_type", "") or ""),
            format_type=str(getattr(log_state, "format_type", "") or ""),
        )
        seq = self._next_seq
        self._next_seq += 1
        self._active[eid] = ActiveOpponentSecret(
            entity_id=eid,
            secret_class=cls,
            turn_played=round_num,
            order_seq=seq,
            candidates=list(candidates),
        )
        self._propagate_singletons()

    def on_secret_left(self, entity_id: str, revealed_card_id: str = "") -> None:
        eid = str(entity_id)
        popped = self._active.pop(eid, None)
        if popped is None:
            return
        if self._window_depth > 0:
            self._window_secret_triggered = True

        rev_canon = _canonical_secret_id(revealed_card_id) if revealed_card_id else ""
        if rev_canon:
            # 1. Uniqueness rule: no other simultaneously active secret could have been the same card!
            for other in self._active.values():
                if other.secret_class != popped.secret_class:
                    continue
                for cid in other.candidates:
                    if cid not in other.eliminated and _canonical_secret_id(cid) == rev_canon:
                        other.eliminated[cid] = "同名奥秘不可同时并存"

            # 2. FIFO Play-Order rule (Firestone): if a later secret triggered on event E,
            # any EARLIER secret whose rule also triggers on E and had all prerequisites met
            # would have triggered first -> safe to rule out!
            if self._window_depth > 0 and self._window_pre_conds:
                trig_rule = SECRET_RULES.get(rev_canon)
                if trig_rule is not None:
                    for other in self._active.values():
                        if other.order_seq < popped.order_seq:
                            for cid in other.candidates:
                                if cid in other.eliminated:
                                    continue
                                r2 = SECRET_RULES.get(_canonical_secret_id(cid))
                                if (
                                    r2 is not None
                                    and r2.event == trig_rule.event
                                    and all(self._window_pre_conds.get(n, False) for n in r2.needs)
                                ):
                                    other.eliminated[cid] = "后挂奥秘已先触发，按挂出顺序排除"

        self._propagate_singletons()

    def _propagate_singletons(self) -> None:
        """If one active secret is narrowed to 1 candidate, eliminate that card from sibling slots."""
        changed = True
        while changed:
            changed = False
            for eid_a, sec_a in self._active.items():
                rem_a = [c for c in sec_a.candidates if c not in sec_a.eliminated]
                if len(rem_a) != 1:
                    continue
                locked_canon = _canonical_secret_id(rem_a[0])
                for eid_b, sec_b in self._active.items():
                    if eid_b == eid_a or sec_b.secret_class != sec_a.secret_class:
                        continue
                    for cid in sec_b.candidates:
                        if cid not in sec_b.eliminated and _canonical_secret_id(cid) == locked_canon:
                            sec_b.eliminated[cid] = "另一活跃奥秘已锁定为该牌"
                            changed = True

    def on_block_start(self, info: dict[str, Any], log_state: Any) -> None:
        btype = str(info.get("block_type") or "").upper()
        eid = info.get("entity_id")
        oppo_pid = str(getattr(log_state, "oppo_player_id", "0") or "0")
        ent = log_state.entity_dict.get(str(eid)) if eid else None

        # Track turn when opponent plays a minion (even before any secret is hung, for TIME_620!)
        if btype == "PLAY" and ent is not None and oppo_pid != "0" and str(ent.query_tag("CONTROLLER") or "") == oppo_pid:
            ctype_op = str(ent.cardtype or "")
            if not ctype_op or ctype_op in ("0", "INVALID"):
                meta_op = self._cards.get(str(getattr(ent, "card_id", "") or "")) or {}
                ctype_op = str(meta_op.get("type") or "").upper()
            if ctype_op == "MINION":
                self._oppo_minion_played_turn[str(eid)] = int(getattr(log_state, "game_num_turns_in_play", 0) or 0)

        if not self._active:
            self._window_depth += 1
            return
        if self._window_depth == 0:
            self._window_events.clear()
            self._window_secret_triggered = False
            self._window_pre_conds = self._board_conditions(log_state)
            self._window_play_eid = ""
            self._window_play_events.clear()
            self._window_play_counted = False
            self._window_play_ctype = ""
        self._window_depth += 1

        if eid:
            self._last_damage_source_eid = str(eid)

        is_my_turn = False
        try:
            is_my_turn = bool(log_state.available and log_state.is_my_turn)
        except Exception:
            pass
        if not is_my_turn:
            return

        target_id = info.get("target_id")
        my_pid = str(getattr(log_state, "my_player_id", "0") or "0")
        target = log_state.entity_dict.get(str(target_id)) if target_id else None

        if btype == "PLAY" and ent is not None and str(ent.query_tag("CONTROLLER") or "") == my_pid:
            eid_s = str(eid)
            if (
                eid_s in self._countered_eids
                or int(ent.query_tag("CANT_PLAY") or 0) > 0
                or int(ent.query_tag("231") or 0) > 0
                or int(ent.query_tag("COUNTERED") or 0) > 0
            ):
                return
            meta = self._cards.get(str(getattr(ent, "card_id", "") or "")) or {}
            ctype = str(ent.cardtype or "")
            if not ctype or ctype in ("0", "INVALID"):
                ctype = str(meta.get("type") or "").upper()
            turn = int(getattr(log_state, "game_num_turns_in_play", 0) or 0)
            if ctype == "HERO_POWER":
                self._window_events.add(EVT_HERO_POWER)
            elif ctype in ("SPELL", "MINION", "WEAPON", "LOCATION", "HERO"):
                self._window_play_eid = eid_s
                self._window_play_ctype = ctype
                added_ev: set[str] = set()
                if self._my_cards_turn_num != turn:
                    self._my_cards_turn_num = turn
                    self._my_cards_played_this_turn = 0
                self._my_cards_played_this_turn += 1
                self._window_play_counted = True
                if self._my_cards_played_this_turn == 3:
                    added_ev.add(EVT_THIRD_CARD)
                if self._my_hand_entered_turn.get(eid_s) == turn:
                    added_ev.add(EVT_FRESH_CARD)
                if ctype == "SPELL":
                    added_ev.add(EVT_SPELL)
                    if target is not None and str(target.cardtype or "") == "MINION":
                        added_ev.add(EVT_SPELL_ON_MINION)
                elif ctype == "MINION":
                    # Playing a Dormant minion does NOT trigger Mirror Entity / Explosive Runes / Snipe / Repentance!
                    mechs = {str(m).upper() for m in (meta.get("mechanics") or ())}
                    is_dormant = int(ent.query_tag("DORMANT") or 0) > 0 or "DORMANT" in mechs
                    if not is_dormant:
                        added_ev.add(EVT_MINION)
                elif ctype == "WEAPON":
                    added_ev.add(EVT_WEAPON)
                self._window_events.update(added_ev)
                self._window_play_events.update(added_ev)

        elif btype == "POWER" and ent is not None and str(ent.query_tag("CONTROLLER") or "") == my_pid:
            if str(ent.cardtype or "") == "HERO_POWER":
                self._window_events.add(EVT_HERO_POWER)

        elif btype == "ATTACK" and ent is not None and str(ent.query_tag("CONTROLLER") or "") == my_pid:
            self._window_events.add(EVT_ATTACK)
            attacker_is_minion = str(ent.cardtype or "") == "MINION"
            if attacker_is_minion:
                self._window_events.add(EVT_MINION_ATTACKS)
            if target is not None and str(target.query_tag("CONTROLLER") or "") == oppo_pid:
                if str(target.cardtype or "") == "HERO":
                    self._window_events.add(EVT_HERO_ATTACKED)
                    if attacker_is_minion:
                        self._window_events.add(EVT_MINION_ATTACKS_HERO)
                elif str(target.cardtype or "") == "MINION":
                    self._window_events.add(EVT_MINION_ATTACKED)

    def on_opponent_minion_died(self, log_state: Any, minion_eid: str = "") -> None:
        if not self._active:
            return
        try:
            if log_state.available and log_state.is_my_turn:
                self._window_events.add(EVT_MINION_DIES)
                if minion_eid:
                    played_t = self._oppo_minion_played_turn.get(str(minion_eid))
                    cur_t = int(getattr(log_state, "game_num_turns_in_play", 0) or 0)
                    if played_t is not None and cur_t == played_t + 1:
                        self._window_events.add(EVT_OPPO_FRESH_MINION_DIES)
        except Exception:
            pass

    def on_block_end(self, log_state: Any) -> None:
        if self._window_depth <= 0:
            return
        self._window_depth -= 1
        if self._window_depth == 0:
            if self._window_play_eid:
                p_ent = log_state.entity_dict.get(self._window_play_eid)
                if p_ent is not None and (
                    int(p_ent.query_tag("CANT_PLAY") or 0) > 0
                    or int(p_ent.query_tag("231") or 0) > 0
                    or int(p_ent.query_tag("COUNTERED") or 0) > 0
                ):
                    self.on_card_countered(self._window_play_eid)
                elif p_ent is not None and self._window_play_ctype == "MINION" and int(p_ent.query_tag("DORMANT") or 0) > 0:
                    self._window_events.discard(EVT_MINION)
            if (
                self._active
                and not self._window_secret_triggered
                and not self._has_secret_blocker_in_play(log_state)
            ):
                if self._window_play_ctype in ("MINION", "SPELL", "WEAPON"):
                    for sec in self._active.values():
                        sec.played_card_types_seen.add(self._window_play_ctype)
                        if len(sec.played_card_types_seen) >= 2:
                            self._window_events.add(EVT_BARGAIN_BIN_TWO_TYPES)
                if self._window_events:
                    post_conds = self._board_conditions(log_state)
                    self._apply_eliminations(self._window_events, self._window_pre_conds, post_conds)
            self._window_events.clear()
            self._window_secret_triggered = False
            self._window_play_eid = ""
            self._window_play_events.clear()
            self._window_play_counted = False
            self._window_play_ctype = ""

    def on_turn_boundary(self, event: str, log_state: Any) -> None:
        """Eliminate turn-end or opponent-turn-start secrets if they didn't fire."""
        if not self._active or self._has_secret_blocker_in_play(log_state):
            return
        events = {event}
        turn = int(getattr(log_state, "game_num_turns_in_play", 0) or 0)
        if event == EVT_TURN_END and getattr(log_state, "available", False):
            try:
                if log_state.my_entity_id in log_state.entity_dict:
                    my_e = log_state.my_entity
                    avail = (
                        int(my_e.query_tag("RESOURCES") or 0)
                        - int(my_e.query_tag("RESOURCES_USED") or 0)
                        + int(my_e.query_tag("TEMP_RESOURCES") or 0)
                    )
                    if avail <= 0:
                        events.add(EVT_TURN_END_ZERO_MANA)
                if self._oppo_damaged_turn_num != turn:
                    events.add(EVT_TURN_END_OPPO_UNDAMAGED)
            except Exception:
                pass
        conds = self._board_conditions(log_state)
        self._apply_eliminations(events, conds, conds)

    def _apply_eliminations(
        self,
        events: set[str],
        pre_conds: dict[str, bool],
        post_conds: dict[str, bool],
    ) -> None:
        for sec in self._active.values():
            for cid in sec.candidates:
                if cid in sec.eliminated:
                    continue
                rule = SECRET_RULES.get(_canonical_secret_id(cid))
                if rule is None or rule.event not in events:
                    continue
                if all(pre_conds.get(n, False) and post_conds.get(n, False) for n in rule.needs):
                    sec.eliminated[cid] = EVENT_REASON_ZH.get(rule.event, "条件满足但未触发")
        self._propagate_singletons()

    def _trigger_hint(self, card_id: str) -> str:
        canon = _canonical_secret_id(card_id)
        rule = SECRET_RULES.get(canon)
        if rule is not None:
            return EVENT_TRIGGER_HINT_ZH.get(rule.event, "条件触发")
        return FALLBACK_TRIGGER_HINT_ZH.get(canon, "特殊条件触发")

    def _prior_weight(
        self,
        card_id: str,
        popularity_weights: Optional[dict[str, float]],
        archetype_canon_ids: set[str],
        archetype_boost: float,
    ) -> float:
        canon = _canonical_secret_id(card_id)
        w = 1.0
        if popularity_weights:
            raw = popularity_weights.get(card_id)
            if raw is None:
                # Try CORE_ or base canonical fallback
                raw = popularity_weights.get(f"CORE_{canon}") or popularity_weights.get(canon)
            if raw is not None and float(raw) > 0:
                w = 0.25 + float(raw)
            else:
                w = 0.18
        if archetype_canon_ids and canon in archetype_canon_ids:
            w *= archetype_boost
        return max(0.06, w)

    @staticmethod
    def _build_test_advice(possible_rows: list[dict[str, Any]]) -> str:
        """Synthesize a 1-line low-cost probe sequence from top remaining secret candidates."""
        if not possible_rows:
            return ""
        if len(possible_rows) == 1:
            only = possible_rows[0]
            return f"已锁定唯一可能：「{only['name_zh']}」（{only['trigger_hint']}）"

        # Group probability mass by low-cost probe action
        buckets: dict[str, tuple[float, list[str], int]] = {}
        probe_order_cost = {
            "minion": (1, "低费小随从"),
            "spell": (2, "硬币/低费法术"),
            "attack_minion": (3, "小怪撞随从"),
            "attack_hero": (4, "小怪探脸"),
            "hero_power": (5, "英雄技能"),
        }
        for row in possible_rows:
            canon = _canonical_secret_id(row["card_id"])
            rule = SECRET_RULES.get(canon)
            ev = rule.event if rule else ""
            if ev == EVT_MINION:
                bkey = "minion"
            elif ev in (EVT_SPELL, EVT_SPELL_ON_MINION):
                bkey = "spell"
            elif ev == EVT_MINION_ATTACKED:
                bkey = "attack_minion"
            elif ev in (EVT_HERO_ATTACKED, EVT_MINION_ATTACKS_HERO, EVT_MINION_ATTACKS, EVT_ATTACK):
                bkey = "attack_hero"
            elif ev == EVT_HERO_POWER:
                bkey = "hero_power"
            else:
                continue
            prob = float(row.get("prob_pct") or 0.0)
            prev_p, prev_names, _ord = buckets.get(bkey, (0.0, [], probe_order_cost[bkey][0]))
            if len(prev_names) < 2 and row["name_zh"] not in prev_names:
                prev_names = prev_names + [row["name_zh"]]
            buckets[bkey] = (prev_p + prob, prev_names, probe_order_cost[bkey][0])

        if not buckets:
            top = possible_rows[0]
            return f"最高概率：「{top['name_zh']}」({top['prob_pct']}%) · {top['trigger_hint']}"

        # Sort buckets: prioritize high-probability buckets while preferring cheap non-committal probes
        ranked = sorted(buckets.items(), key=lambda kv: (-kv[1][0] + kv[1][2] * 3.0, kv[1][2]))
        steps: list[str] = []
        for idx, (bkey, (_mass, names, _ord)) in enumerate(ranked[:2], 1):
            action_lbl = probe_order_cost[bkey][1]
            target_lbl = "/".join(names)
            prefix = "① 先用" if idx == 1 else "② 再用"
            steps.append(f"{prefix}{action_lbl}探「{target_lbl}」")
        return " → ".join(steps)

    def snapshot(
        self,
        *,
        popularity_weights: Optional[dict[str, float]] = None,
        archetype_cards: Optional[Iterable[str]] = None,
        archetype_confidence: int = 0,
    ) -> dict[str, Any]:
        """Serialize active opponent secrets, per-slot Bayesian probabilities, & probe advice."""
        if not self._active:
            return {
                "active_count": 0,
                "secrets": [],
                "merged_candidates": [],
                "test_advice": "",
                "has_manual_excludes": bool(self._manual_excluded),
            }

        arch_canons = (
            {_canonical_secret_id(c) for c in (archetype_cards or ()) if c}
            if int(archetype_confidence or 0) >= 58
            else set()
        )
        arch_boost = 2.6 if int(archetype_confidence or 0) >= 75 else 1.9

        secrets_out: list[dict[str, Any]] = []
        merged_weights: dict[str, float] = {}
        merged_entries: dict[str, dict[str, Any]] = {}

        ordered_active = sorted(self._active.values(), key=lambda s: s.order_seq)
        for slot_idx, sec in enumerate(ordered_active, 1):
            raw_items: list[dict[str, Any]] = []
            slot_weights: dict[str, float] = {}
            for cid in sec.candidates:
                meta = self._cards.get(cid) or {}
                auto_reason = sec.eliminated.get(cid, "")
                manual = cid in self._manual_excluded
                reason = auto_reason or ("手动标记排除" if manual else "")
                eliminated = bool(reason)
                if not eliminated:
                    slot_weights[cid] = self._prior_weight(cid, popularity_weights, arch_canons, arch_boost)
                raw_items.append({
                    "card_id": cid,
                    "name_zh": str(meta.get("name") or cid),
                    "cost": int(meta.get("cost") or CLASS_SECRET_COST.get(sec.secret_class, 2)),
                    "secret_class": sec.secret_class,
                    "eliminated": eliminated,
                    "manual_excluded": manual,
                    "reason": reason,
                    "trigger_hint": self._trigger_hint(cid),
                    "prob_pct": 0,
                })

            total_w = sum(slot_weights.values())
            for item in raw_items:
                cid = item["card_id"]
                if not item["eliminated"] and total_w > 0:
                    pct = max(1, int(round(100.0 * slot_weights[cid] / total_w)))
                    item["prob_pct"] = pct
                    # Accumulate union survival probability across slots: 1 - prod(1 - p_i)
                    p_i = min(0.99, slot_weights[cid] / total_w)
                    prev_p = merged_weights.get(cid, 0.0)
                    merged_weights[cid] = 1.0 - (1.0 - prev_p) * (1.0 - p_i)

                prev_m = merged_entries.get(cid)
                if prev_m is None or (prev_m["eliminated"] and not item["eliminated"]):
                    merged_entries[cid] = dict(item)

            raw_items.sort(key=lambda x: (1 if x["eliminated"] else 0, -x["prob_pct"], x["cost"], x["name_zh"]))
            possible_slot = [x for x in raw_items if not x["eliminated"]]
            secrets_out.append({
                "slot": slot_idx,
                "entity_id": sec.entity_id,
                "secret_class": sec.secret_class,
                "turn_played": sec.turn_played,
                "possible_count": len(possible_slot),
                "total_pool": len(sec.candidates),
                "candidates": raw_items,
                "test_advice": self._build_test_advice(possible_slot),
            })

        # Normalize merged posterior display weights so remaining options sum cleanly to ~100%
        merged_total_w = sum(merged_weights.values())
        for cid, entry in merged_entries.items():
            if not entry["eliminated"] and merged_total_w > 0:
                entry["prob_pct"] = max(1, int(round(100.0 * merged_weights.get(cid, 0.0) / merged_total_w)))
            else:
                entry["prob_pct"] = 0

        merged_list = sorted(
            merged_entries.values(),
            key=lambda x: (1 if x["eliminated"] else 0, -x["prob_pct"], x["cost"], x["name_zh"]),
        )
        possible_merged = [x for x in merged_list if not x["eliminated"]]
        return {
            "active_count": len(secrets_out),
            "secrets": secrets_out,
            "merged_candidates": merged_list,
            "test_advice": self._build_test_advice(possible_merged),
            "has_manual_excludes": bool(self._manual_excluded),
        }
