import sys
import time

from hpc_operator.perception.log_op import *
from hpc_operator.perception.json_op import *
from hpc_operator.perception.strategy_entity import *
from hpc_operator.perception.print_info import *
from hpc_operator.actuator import constants
import hpc_operator.actuator.constants.constants  # noqa: F401


MY_NAME = constants.constants.YOUR_NAME
# 进程级：my_player_id 自愈交换的警告只打一次，避免读取历史日志刷屏。
_MY_PLAYER_SWAP_WARNED = False


def check_name():
    global MY_NAME
    if MY_NAME == "ChangeThis#54321":
        MY_NAME = input("请输入你的炉石用户名, 例子: \"为所欲为、异灵术#54321\" (不用输入引号!)\n").strip()


# 日志里用来表示“名字不可见”的占位名：不能拿它当玩家真名来比对。
# 断线重连时国服炉石会把己方占位名临时写成 "你"，英文客户端为 "You" / "UNKNOWN HUMAN PLAYER"。
_UNKNOWN_PLAYER_MARKERS = ("UNKNOWN",)
_SELF_PLAYER_LABELS = frozenset({"你", "YOU"})
_UNKNOWN_PLAYER_EXACT = _SELF_PLAYER_LABELS | {"OPPONENT", "对手", "你的对手"}


_PLACEHOLDER_NAMES = frozenset({"", "YOURNAME#1234", "ChangeThis#54321"})
# GameState 与 PowerTaskList 实测 100% 严格一一对应的动作/结算动画块类型；
# 不把 TRIGGER 纳入差值计数（极少数结算尾声 TRIGGER 可能被客户端裁剪），
# TRIGGER 的播放中状态直接由 `_ptl_block_stack` 实时捕获。
_PTL_ANIM_BLOCK_TYPES = frozenset({"ATTACK", "DEATHS", "PLAY", "POWER"})
_PTL_BUSY_SAFETY_TIMEOUT_SECONDS = 8.0


def _is_valid_configured_name(name: str) -> bool:
    return bool(name and name.strip() and name.strip() not in _PLACEHOLDER_NAMES)


def _resolve_oppo_player_id(state, my_pid: str) -> str:
    """Resolve opponent's PlayerID from registered game players instead of assuming (1, 2).

    Modern Hearthstone patches / Duos / Brawl slots can assign non-(1, 2) PlayerIDs
    such as (1, 3) or (2, 4); computing `3 - int(my_pid)` yields nonexistent IDs
    ("2" or "-1") and breaks `oppo_entity_id` lookup.
    """
    my_str = str(my_pid or "0")
    for source in (
        getattr(state, "player_id_map_dict", None) or {},
        getattr(state, "player_names", None) or {},
    ):
        others = [str(pid) for pid in source.keys() if str(pid) not in ("", "0", my_str)]
        if others:
            return others[0]
    try:
        num = int(my_str)
        if num in (1, 2):
            return str(3 - num)
    except (TypeError, ValueError):
        pass
    return "0"


def _resolve_player_entity_id(state, entity_string: str) -> tuple[str, bool]:
    """Resolve a player name from `TAG_CHANGE Entity=<player>` to `(entity_id, is_mine)`.

    Crucially, never rely solely on `MY_NAME in entity_string` when `MY_NAME` is blank or
    stale (e.g. first launch / switched Battle.net account): use `state.my_player_id` +
    `state.player_names` first so `is_my_turn` remains 100% accurate even without manual ID setup.
    """
    text = str(entity_string or "").strip()
    if text.upper() in _SELF_PLAYER_LABELS:
        return state.my_entity_id, True
    my_pid = str(getattr(state, "my_player_id", "0") or "0")
    oppo_pid = str(getattr(state, "oppo_player_id", "0") or "0")
    pnames = getattr(state, "player_names", {}) or {}
    my_logged = str(pnames.get(my_pid) or "").strip() if my_pid != "0" else ""
    oppo_logged = str(pnames.get(oppo_pid) or "").strip() if oppo_pid != "0" else ""

    # 1. Exact match against known PlayerID->PlayerName mapping from DebugPrintGame
    if my_logged and oppo_logged and my_logged != oppo_logged:
        if text == my_logged:
            return state.my_entity_id, True
        if text == oppo_logged:
            return state.oppo_entity_id, False

    # 2. Explicit configured MY_NAME (ignoring empty string and placeholder defaults!)
    if _is_valid_configured_name(MY_NAME) and MY_NAME.strip().lower() in text.lower():
        return state.my_entity_id, True

    # 3. Single-sided known player_name match when only one side is mapped
    if my_logged and text == my_logged and "UNKNOWN" not in my_logged.upper():
        return state.my_entity_id, True
    if oppo_logged and text == oppo_logged and "UNKNOWN" not in oppo_logged.upper():
        return state.oppo_entity_id, False

    # 4. UNKNOWN HUMAN PLAYER disambiguation
    if "UNKNOWN" in text.upper():
        if my_logged and "UNKNOWN" in my_logged.upper() and (not oppo_logged or "UNKNOWN" not in oppo_logged.upper()):
            return state.my_entity_id, True
        return state.oppo_entity_id, False

    # 5. Learned in-game my_name fallback (for real BattleTag when opponent is UNKNOWN).
    # CRITICAL: Only map an unrecognized `#` BattleTag to `my_entity_id` when our own
    # real name is NOT yet known. Otherwise, when Hearthstone reveals the opponent's
    # real BattleTag at concede/game-end (after logging `UNKNOWN HUMAN PLAYER` at
    # `CREATE_GAME`), `TAG_CHANGE Entity=<Opponent>#1234 tag=PLAYSTATE value=LOST`
    # would overwrite `my_entity`'s `PLAYSTATE=WON` with `LOST`!
    if state.my_name and text == state.my_name:
        return state.my_entity_id, True
    my_name_known = bool(
        (my_logged and "UNKNOWN" not in my_logged.upper())
        or _is_valid_configured_name(MY_NAME)
        or (state.my_name and "UNKNOWN" not in state.my_name.upper())
    )
    if (
        not my_name_known
        and my_pid != "0"
        and oppo_logged
        and "UNKNOWN" in oppo_logged.upper()
        and "#" in text
    ):
        return state.my_entity_id, True

    return state.oppo_entity_id, False


def _looks_like_player_name(entity_string):
    """``TAG_CHANGE Entity=<非数字>`` 是不是玩家名。

    正常对战里非数字的 Entity 只有玩家名（"xxx#1234"、"UNKNOWN HUMAN PLAYER"）；
    酒馆战棋等模式会直接把随从/英雄名写进来（实测 "Entity=暗影之鱼人"、"调酒师鲍勃"），
    它们没有实体 id：当成玩家处理会把 tag 写到玩家实体上，还会逐条 warn 刷屏
    （2026-10-31 用户反馈：启动重放战棋日志时满屏 "Invalid entity_id: 0"）。
    """
    text = str(entity_string or "")
    if not text:
        return False
    if MY_NAME and MY_NAME in text:
        return True
    if "#" in text:  # 战网昵称一律带 #数字
        return True
    upper = text.upper()
    return (upper in _SELF_PLAYER_LABELS
            or ("UNKNOWN" in upper and ("PLAYER" in upper or "OPPONENT" in upper)))


def player_name_check(state, my_name=None):
    """比对日志里的玩家名与配置的用户 ID，返回 None（暂无法判断）或判定结果。

    返回形如 ``{"config": 配置值, "players": {PlayerID: 名字}, "matched": bool}``。

    为什么要做这个校验：脚本完全靠昵称区分敌我（`MY_NAME in entity_string`），
    换战网账号后若忘记改「用户 ID」，整局都会被判成对手回合而不出牌，且日志里
    看不出任何异常。这里在拿到双方玩家名后比对一次，不匹配就交给上层提示。

    判定规则（保守，宁可不提示也不误报）：
      * 必须已经读到两个 PlayerID 的玩家名（日志成对给出，只读到一条时无法判断）；
      * 至少有一个名字是真实昵称（"UNKNOWN HUMAN PLAYER" 这类占位名不算）；
      * 配置昵称出现在任一真实昵称里即视为匹配（与解析层 `in` 的语义一致）。
    """
    name = (MY_NAME if my_name is None else my_name) or ""
    name = str(name).strip()
    players = {str(pid): str(n).strip()
               for pid, n in getattr(state, "player_names", {}).items()
               if str(n).strip()}
    if len(players) < 2:
        return None
    real_names = [
        n for n in players.values()
        if n.strip().upper() not in _UNKNOWN_PLAYER_EXACT
        and not any(marker in n.upper() for marker in _UNKNOWN_PLAYER_MARKERS)
    ]
    if not real_names:
        return None
    target = name.lower()
    matched = bool(target) and any(target in n.lower() for n in real_names)
    return {"config": name, "players": players, "matched": matched}


class LogState:
    def __init__(self):
        self.session_id = "unknown-session"
        self.game_entity_id = 0
        self.game_type = ""
        self.format_type = ""
        self.scenario_id = 0
        self.build_number = ""
        self.turn_started_at = 0.0
        self.player_id_map_dict = {}
        self.my_name = ""
        self.oppo_name = ""
        # PlayerID -> 日志里给出的完整玩家名（"xxx#12345"）。用于校验配置的
        # 「用户 ID」是否与当前账号一致（换号后忘改昵称会整局不出牌）。
        self.player_names = {}
        self.my_player_id = "0"
        self.oppo_player_id = "0"
        self.entity_dict = {}
        # 本局实际发生过的己方随从死亡（PLAY -> GRAVEYARD）。与当前坟场分开，
        # 这样复生后再次回场/坟场实体状态变化不会抹掉死亡历史。
        self.my_dead_card_ids = set()
        self.current_update_id = 0
        self.revision = 0
        self.game_generation = 0
        # 回溯（GAME_RESET -> RESET_GAME）计数：同回合回溯会复用回合号与选项实体 id，
        # 必须递增此计数器通知执行层清空 consumed/blocked/pending，避免 already_consumed 卡死。
        self.reset_count = 0
        self.general_choice_seq = 0
        self.general_choice_id = None
        self.general_choice_player = None
        self.general_choice_source_card_id = None
        self.general_choice_indexes = set()
        # 选项下标 -> 卡牌 ID：时间线选择（回溯/维持）只能靠卡牌 ID 认出来。
        self.general_choice_cards = {}
        # 选项下标 -> 实体 id：执行前复核"选项还是原来那批"（发现/选择一项菜单）。
        self.general_choice_entity_ids = {}
        self.general_choice_ready = False
        self.target_choice_id = None
        self.power_options = {}
        self.power_options_seq = 0
        self._last_action_options_seq = -1
        self.power_end_turn_error = ""
        self.current_power_option_id = None
        self._current_power_option_entry = None
        self._current_power_suboption_entry = None
        # entity_id(str) -> (回合号, 本回合技能激活次数)。古神本体（克苏恩，
        # 帝国之眼）每回合最多激活 2 次技能，激活记录在 PLAY 块的 SubOption 里。
        self.minion_ability_uses = {}
        # 本局我方已触发过的克苏恩技能下标集合（0..3）；集齐 4 个即解锁四倍。
        self.my_triggered_cthun_abilities = set()
        # 本回合我方已打出的法术数（用于真爱永恒 ETC_335e 续杯判断）。
        self.my_spells_played_turn = None
        self.my_spells_played_count = 0
        # 手牌入口计数（上游逻辑：用于手牌动画延迟判断）。
        self.hand_entry_count = 0
        # 开局生效的全局卡数量（BLOCK_START TRIGGER + START_OF_GAME_KEYWORD
        # + cardId 非空）。第一回合额外延时按此计数（每张 +2s，可配置）。
        self.start_of_game_card_count = 0
        # 本局是否已发送过换牌确认（GameState.SendChoices ChoiceType=MULLIGAN）。
        self.mulligan_choice_sent = False
        # 本局是否已警告过 my_player_id 交换（flush 每局重置，避免刷屏）。
        self._swap_warned = False
        # 本局已告警过的未知实体 id：启动重放历史日志时不逐行刷 WARN。
        self._invalid_entity_warned = set()
        # PowerTaskList 客户端真实动画进度（只读视觉信号，绝不修改 GameState/revision）：
        # 用于精确判定开局/回合切换何时播完进入 MAIN_ACTION，以及回合内攻击/亡语/复生动画是否仍在播放。
        self.has_task_list_stream = False
        self.visual_turn = 0
        self.visual_step = ""
        self.visual_main_action_at = 0.0
        self._ptl_block_stack = []
        self._gs_anim_blocks = 0
        self._ptl_anim_blocks = 0
        self._gs_anim_last_at = 0.0
        self.ptl_last_block_end_at = 0.0
        self._ptl_last_activity_at = 0.0

    def __str__(self):
        res = \
            f"""GameState:
    game_entity_id: {self.game_entity_id}
    my_name: {self.my_name}
    oppo_name: {self.oppo_name}
    my_player_id: {self.my_player_id}
    oppo_player_id: {self.oppo_player_id}
    current_update_id: {self.current_update_id}
    entity_keys: {[list(self.entity_dict.keys())]}

"""
        key_list = list(self.entity_dict.keys())
        key_list.sort(key=int)

        for key in key_list:
            if key == self.game_entity_id:
                res += "GameState-"
            elif key == self.my_entity_id:
                res += "MyEntity-"
            elif key == self.oppo_entity_id:
                res += "OppoEntity-"
            res += f"[{str(key)}]\n"
            res += str(self.entity_dict[key])
            res += "\n"

        return res

    @property
    def is_end(self):
        return self.game_state == "COMPLETE"

    @property
    def current_update_entity(self):
        return self.entity_dict[self.current_update_id]

    @property
    def game_entity(self):
        return self.entity_dict[self.game_entity_id]

    @property
    # 这不是my_player_id, 而是指代表我这个玩家的那个entity的index
    def my_entity_id(self):
        return self.player_id_map_dict.get(self.my_player_id, 0)

    @property
    def my_entity(self):
        return self.entity_dict[self.my_entity_id]

    @property
    def oppo_entity_id(self):
        return self.player_id_map_dict.get(self.oppo_player_id, 0)

    @property
    def oppo_entity(self):
        return self.entity_dict[self.oppo_entity_id]

    @property
    def is_my_turn(self):
        return self.my_entity.query_tag("CURRENT_PLAYER") == "1"

    @property
    def my_last_mana(self):
        return self.my_entity.query_tag("RESOURCES") - \
               self.my_entity.query_tag("RESOURCES_USED")

    @property
    def game_step(self):
        return self.game_entity.query_tag("STEP")

    @property
    def game_state(self):
        return self.game_entity.query_tag("STATE")

    @property
    def game_num_turns_in_play(self):
        return int(self.game_entity.query_tag("NUM_TURNS_IN_PLAY"))

    @property
    def available(self):
        return self.game_entity_id != 0

    @property
    def client_animation_busy(self) -> bool:
        """Return True while PowerTaskList shows client animations are still playing/lagging behind GameState."""
        if not self.has_task_list_stream:
            return False
        now = time.monotonic()
        if self._ptl_block_stack:
            if (now - self._ptl_last_activity_at) < _PTL_BUSY_SAFETY_TIMEOUT_SECONDS:
                return True
        if self._gs_anim_blocks > self._ptl_anim_blocks:
            if (now - self._gs_anim_last_at) < _PTL_BUSY_SAFETY_TIMEOUT_SECONDS:
                return True
        return False

    @property
    def my_mulligan_state(self):
        """我方当前 MULLIGAN_STATE 标签（INPUT / DEALING / WAITING / DONE，未知为空串）。"""
        entity_id = self.my_entity_id
        if not entity_id or entity_id not in self.entity_dict:
            return ""
        val = self.entity_dict[entity_id].query_tag("MULLIGAN_STATE", "")
        return str(val) if val else ""

    @property
    def is_my_mulligan_input(self):
        """Power.log 是否表明我方正处于换牌输入态（确认按钮在场）。"""
        if not self.available or self.mulligan_choice_sent:
            return False
        return (self.game_step == "BEGIN_MULLIGAN"
                and self.my_mulligan_state == "INPUT")

    @property
    def is_my_mulligan_done(self):
        """Power.log 是否表明我方已完成换牌提交（无需等对手）。"""
        if not self.available:
            return False
        if self.mulligan_choice_sent:
            return True
        if self.my_mulligan_state in ("DEALING", "WAITING", "DONE"):
            return True
        return self.game_num_turns_in_play > 0

    @property
    def discover_choice_count(self):
        if (not self.general_choice_ready
                or self.general_choice_player != self.my_player_id):
            return None
        count = len(self.general_choice_indexes)
        return count if 1 <= count <= 4 else None

    @property
    def general_choice_pending(self):
        """选择面板刚出现、日志还没写 BEGIN（ready）的那一小段。

        发现/选项面板的选项行先到、`ChoiceCardMgr... BEGIN` 后到；这期间
        `discover_choice_count` 还是 None。适配层要能区分“面板正在弹出”和
        “选项已结算、现在要选目标”，否则会把「选择我方N号位卡牌」误判成
        选自己的随从。
        """
        return (self.general_choice_id is not None
                and self.general_choice_player in (None, self.my_player_id)
                and not self.general_choice_ready)

    def clear_general_choice(self):
        self.general_choice_id = None
        self.general_choice_player = None
        self.general_choice_source_card_id = None
        self.general_choice_indexes = set()
        self.general_choice_cards = {}
        self.general_choice_entity_ids = {}
        self.general_choice_ready = False

    def ability_uses_this_turn(self, entity_id):
        """这个实体本回合已经激活了几次技能（换回合自动归零）。"""
        turn, count = self.minion_ability_uses.get(str(entity_id), (None, 0))
        if turn is None or turn != self.game_num_turns_in_play:
            return 0
        return count

    @property
    def my_spells_played_this_turn(self):
        if self.my_spells_played_turn != self.game_num_turns_in_play:
            return 0
        return self.my_spells_played_count

    @property
    def cthun_quadruple(self):
        if len(self.my_triggered_cthun_abilities) >= 4:
            return True
        for entity in self.entity_dict.values():
            if not self.is_my_entity(entity):
                continue
            if getattr(entity, "card_id", None) in (
                    "BE_013t1", "BE_013t2", "BE_013t3", "BE_013t4"):
                if int(entity.query_tag("USE_ALTERNATE_CARD_TEXT") or 0) > 0:
                    return True
        return False

    def flush(self):
        revision = self.revision
        game_generation = self.game_generation + 1
        session_id = self.session_id
        self.__init__()
        self.revision = revision
        self.game_generation = game_generation
        self.session_id = session_id

    def add_entity(self, entity_id, entity):
        assert entity_id.isdigit()
        self.entity_dict[entity_id] = entity

    def set_game_entity(self, game_entity_id, game_entity):
        self.game_entity_id = game_entity_id
        self.add_entity(game_entity_id, game_entity)

    def fetch_game_entity(self):
        return self.entity_dict[self.game_entity_id]

    def add_player_entity(self, player_entity_id, player_id, player_entity):
        self.add_entity(player_entity_id, player_entity)
        self.player_id_map_dict[player_id] = player_entity_id

    def is_my_entity(self, entity):
        return entity.query_tag("CONTROLLER") == self.my_player_id


class Entity:
    __slots__ = ("tag_dict",)

    def __init__(self):
        self.tag_dict = {}

    def __str__(self):
        res = ""
        for key, value in self.tag_dict.items():
            res += f"\t{key}: {value}\n"
        return res

    def set_tag(self, tag, val):
        self.tag_dict[tag] = val

    def query_tag(self, tag, default_val="0"):
        return self.tag_dict.get(tag, default_val)

    @property
    def cardtype(self):
        return self.query_tag("CARDTYPE")

    @property
    def zone(self):
        return self.query_tag("ZONE")


class GameEntity(Entity):
    __slots__ = ()


class PlayerEntity(Entity):
    __slots__ = ()


class CardEntity(Entity):
    __slots__ = ("card_id",)

    def __init__(self, card_id):
        super().__init__()
        self.card_id = card_id

    def __str__(self):
        return "cardID: " + self.card_id + "\n" + \
               "name: " + self.name + "\n" + \
               super().__str__()

    def creator_card_id(self, log_state) -> str:
        """来源牌 card_id：LAST_AFFECTED_BY 指向的实体（缺失/解析不到返回空串）。

        咒怨之墓 TLC_451 发现的临时牌在日志里没有 TEMPORARY tag，但会带
        LAST_AFFECTED_BY = 咒怨之墓实体（2026-10-28 核对 012753 t006：
        手牌 entity 7 的 LAST_AFFECTED_BY=13，entity 13 的 card_id 是 TLC_451）。
        """
        affected = str(self.query_tag("LAST_AFFECTED_BY") or "0")
        creator = log_state.entity_dict.get(affected)
        return str(getattr(creator, "card_id", "") or "")

    def _effective_cost(self):
        if "COST" in self.tag_dict:
            try:
                cost = int(self.tag_dict["COST"])
                if cost >= 0:
                    return cost
            except (TypeError, ValueError):
                pass
        return int(self.query_tag("TAG_LAST_KNOWN_COST_IN_HAND"))

    def generate_strategy_entity(self, log_state, entity_id=None):
        if self.cardtype == "MINION":
            return StrategyMinion(
                entity_id=entity_id,
                card_id=self.card_id,
                zone=self.query_tag("ZONE"),
                zone_pos=int(self.query_tag("ZONE_POSITION")),
                current_cost=self._effective_cost(),
                overload=int(self.query_tag("OVERLOAD")),
                is_mine=log_state.is_my_entity(self),
                attack=int(self.query_tag("ATK")),
                max_health=int(self.query_tag("HEALTH")),
                damage=int(self.query_tag("DAMAGE")),
                taunt=int(self.query_tag("TAUNT")),
                divine_shield=int(self.query_tag("DIVINE_SHIELD")),
                stealth=int(self.query_tag("STEALTH")),
                windfury=int(self.query_tag("WINDFURY")),
                poisonous=int(self.query_tag("POISONOUS")),
                # 吸血：doAction 用它模拟攻击/反击后的英雄回血（用户 2026-10-26）。
                life_steal=int(self.query_tag("LIFESTEAL")),
                freeze=int(self.query_tag("FREEZE")),
                battlecry=int(self.query_tag("BATTLECRY")),
                spell_power=int(self.query_tag("SPELLPOWER")),
                not_targeted_by_spell=int(self.query_tag("CANT_BE_TARGETED_BY_SPELLS")),
                not_targeted_by_power=int(self.query_tag("CANT_BE_TARGETED_BY_HERO_POWERS")),
                charge=int(self.query_tag("CHARGE")),
                rush=int(self.query_tag("RUSH")),
                attackable_by_rush=int(self.query_tag("ATTACKABLE_BY_RUSH")),
                frozen=int(self.query_tag("FROZEN")),
                dormant=int(self.query_tag("DORMANT")),
                untouchable=int(self.query_tag("UNTOUCHABLE")),
                immune=int(self.query_tag("IMMUNE")),
                reborn=int(self.query_tag("REBORN")) > 0,
                # 刚召唤/打出的非冲锋随从（如暗影精华拉出的巴内斯）若 EXHAUSTED 尚未写入或 NUM_TURNS_IN_PLAY==0，强制视作疲劳不可攻击。
                exhausted=(
                    1 if (int(self.query_tag("NUM_TURNS_IN_PLAY")) <= 0 and not int(self.query_tag("CHARGE")))
                    else (
                        0 if (int(self.query_tag("EXHAUSTED", "-1")) < 0 and (int(self.query_tag("CHARGE")) or int(self.query_tag("NUM_TURNS_IN_PLAY")) >= 1))
                        else (1 if int(self.query_tag("EXHAUSTED", "-1")) < 0 else int(self.query_tag("EXHAUSTED")))
                    )
                ),
                cant_attack=int(self.query_tag("CANT_ATTACK")),
                num_attacks_this_turn=int(self.query_tag("NUM_ATTACKS_THIS_TURN")),
                num_turns_in_play=int(self.query_tag("NUM_TURNS_IN_PLAY")),
                temporary=int(self.query_tag("TEMPORARY")),
                created_by=self.creator_card_id(log_state),
                # 古神本体技能：USED_N=1 表示第 N 个技能（1 基标签）本局已用过；
                # 这里换成 0 基下标，方便和技能面板从左到右的下标直接比较。
                ability_used=tuple(
                    index for index in range(4)
                    if int(self.query_tag(
                        f"ACTIVATABLE_MINION_ABILITY_USED_{index + 1}") or 0) > 0),
                ability_uses_turn=log_state.ability_uses_this_turn(entity_id),
            )
        elif self.cardtype == "SPELL":
            spell = StrategySpell(
                entity_id=entity_id,
                card_id=self.card_id,
                zone=self.query_tag("ZONE"),
                zone_pos=int(self.query_tag("ZONE_POSITION")),
                current_cost=self._effective_cost(),
                overload=int(self.query_tag("OVERLOAD")),
                is_mine=log_state.is_my_entity(self),
                temporary=int(self.query_tag("TEMPORARY")),
                created_by=self.creator_card_id(log_state),
            )
            spell.quest_progress = int(self.query_tag("QUEST_PROGRESS") or 0)
            spell.quest_progress_total = int(
                self.query_tag("QUEST_PROGRESS_TOTAL") or 0)
            return spell
        elif self.cardtype == "WEAPON":
            return StrategyWeapon(
                entity_id=entity_id,
                card_id=self.card_id,
                zone=self.query_tag("ZONE"),
                zone_pos=int(self.query_tag("ZONE_POSITION")),
                current_cost=self._effective_cost(),
                overload=int(self.query_tag("OVERLOAD")),
                is_mine=log_state.is_my_entity(self),
                attack=int(self.query_tag("ATK")),
                durability=int(self.query_tag("DURABILITY")),
                damage=int(self.query_tag("DAMAGE")),
                windfury=int(self.query_tag("WINDFURY")),
            )
        elif self.cardtype == "LOCATION":
            return StrategyLocation(
                entity_id=entity_id,
                card_id=self.card_id,
                zone=self.query_tag("ZONE"),
                zone_pos=int(self.query_tag("ZONE_POSITION")),
                current_cost=self._effective_cost(),
                overload=int(self.query_tag("OVERLOAD")),
                is_mine=log_state.is_my_entity(self),
                max_health=int(self.query_tag("HEALTH")),
                damage=int(self.query_tag("DAMAGE")),
                action_cooldown=int(
                    self.query_tag("LOCATION_ACTION_COOLDOWN")),
                exhausted=int(self.query_tag("EXHAUSTED")),
                just_played=int(self.query_tag("JUST_PLAYED")),
            )
        elif self.cardtype == "HERO":
            return StrategyHero(
                entity_id=entity_id,
                card_id=self.card_id,
                zone=self.query_tag("ZONE"),
                zone_pos=int(self.query_tag("ZONE_POSITION")),
                current_cost=self._effective_cost(),
                overload=int(self.query_tag("OVERLOAD")),
                is_mine=log_state.is_my_entity(self),
                max_health=int(self.query_tag("HEALTH")),
                damage=int(self.query_tag("DAMAGE")),
                stealth=int(self.query_tag("STEALTH")),
                immune=int(self.query_tag("IMMUNE")),
                not_targeted_by_spell=int(self.query_tag("CANT_BE_TARGETED_BY_SPELLS")),
                not_targeted_by_power=int(self.query_tag("CANT_BE_TARGETED_BY_HERO_POWERS")),
                armor=int(self.query_tag("ARMOR")),
                attack=int(self.query_tag("ATK")),
                exhausted=int(self.query_tag("EXHAUSTED")),
                frozen=int(self.query_tag("FROZEN")),
                cant_attack=int(self.query_tag("CANT_ATTACK")),
            )
        elif self.cardtype == "HERO_POWER":
            return StrategyHeroPower(
                entity_id=entity_id,
                card_id=self.card_id,
                zone=self.query_tag("ZONE"),
                zone_pos=int(self.query_tag("ZONE_POSITION")),
                current_cost=self._effective_cost(),
                overload=int(self.query_tag("OVERLOAD")),
                is_mine=log_state.is_my_entity(self),
                exhausted=int(self.query_tag("EXHAUSTED")),
            )
        else:
            return None

    @property
    def name(self):
        return query_json_dict(self.card_id)

    def update_card_id(self, card_id):
        self.card_id = card_id


def update_state(state, line_info_container):
    if line_info_container.line_type == LOG_LINE_CREATE_GAME:
        # sys_print("Read in new game and flush state")
        state.flush()

    elif line_info_container.line_type == LOG_LINE_RESET_GAME:
        # 回溯（GAME_RESET -> RESET_GAME）：客户端仅对回溯快照时刻已存在的实体重新输出
        # FULL_ENTITY - Updating，快照之后召唤的随从（如死骑「昨日之影」召唤的4个3/2影子）、
        # 装备的武器或衍生的手牌不会收到任何离场事件。必须在此刻清除所有卡牌实体并重置玩家
        # 可变 tag，只保留 GameEntity 与双方 PlayerEntity 壳，避免残影随从/残影手牌导致槽位错位。
        state.reset_count += 1
        state.clear_general_choice()
        state.target_choice_id = None
        state.power_options = {}
        state._last_action_options_seq = -1
        state.power_end_turn_error = ""
        state.current_power_option_id = None
        state._current_power_option_entry = None
        state._current_power_suboption_entry = None
        state.current_update_id = 0
        state._ptl_block_stack.clear()
        state._gs_anim_blocks = 0
        state._ptl_anim_blocks = 0
        preserved = {}
        if state.game_entity_id in state.entity_dict:
            preserved[state.game_entity_id] = state.entity_dict[state.game_entity_id]
        for peid in (state.my_entity_id, state.oppo_entity_id):
            if peid in state.entity_dict:
                pent = state.entity_dict[peid]
                pid_val = pent.tag_dict.get("PLAYER_ID")
                pent.tag_dict.clear()
                if pid_val is not None:
                    pent.tag_dict["PLAYER_ID"] = pid_val
                preserved[peid] = pent
        state.entity_dict = preserved

    elif line_info_container.line_type == LOG_LINE_BLOCK_START_TRIGGER:
        # 一张开局生效的全局卡事件。Entity 括号里 cardId 可能当时为空，
        # 但实体 id 已在 SHOW_ENTITY 时注册过 card_id。据此解析真实卡牌，
        # 只有 card_id 非空才计为一张生效卡（排除无卡牌的通用机制触发）。
        entity = state.entity_dict.get(
            line_info_container.info_dict["entity_id"])
        card_id = getattr(entity, "card_id", "") if entity is not None else ""
        if card_id:
            state.start_of_game_card_count += 1

    elif line_info_container.line_type == LOG_LINE_PTL_TURN:
        state.has_task_list_stream = True
        state.visual_turn = int(line_info_container.info_dict["value"])
        state._ptl_last_activity_at = time.monotonic()
        return False

    elif line_info_container.line_type == LOG_LINE_PTL_STEP:
        state.has_task_list_stream = True
        step_val = str(line_info_container.info_dict["value"] or "")
        now = time.monotonic()
        state.visual_step = step_val
        state._ptl_last_activity_at = now
        if step_val == "MAIN_ACTION":
            state.visual_main_action_at = now
            # 回合视觉已切入可交互阶段：同步清理跨回合残留计数，防止偶发漂移。
            state._ptl_anim_blocks = state._gs_anim_blocks
            state._ptl_block_stack.clear()
        return False

    elif line_info_container.line_type == LOG_LINE_PTL_BLOCK_START:
        state.has_task_list_stream = True
        bt = str(line_info_container.info_dict.get("block_type") or "")
        state._ptl_block_stack.append(bt)
        state._ptl_last_activity_at = time.monotonic()
        return False

    elif line_info_container.line_type == LOG_LINE_PTL_BLOCK_END:
        state.has_task_list_stream = True
        bt = state._ptl_block_stack.pop() if state._ptl_block_stack else ""
        if bt in _PTL_ANIM_BLOCK_TYPES:
            state._ptl_anim_blocks = min(
                state._gs_anim_blocks, state._ptl_anim_blocks + 1
            )
        now = time.monotonic()
        state.ptl_last_block_end_at = now
        state._ptl_last_activity_at = now
        return False

    elif line_info_container.line_type == LOG_LINE_BLOCK_START:
        # 古神本体（克苏恩，帝国之眼）的技能选择记录在 PLAY 块的 SubOption 里：
        # 打出本体时客户端自动弹面板（第 1 次），同一回合再点本体可再选一次
        # （第 2 次）。按我方实体累加本回合激活次数，供搜索判断还能不能再用。
        info = line_info_container.info_dict
        if info.get("block_type") in _PTL_ANIM_BLOCK_TYPES:
            state._gs_anim_blocks += 1
            state._gs_anim_last_at = time.monotonic()
            state._last_action_options_seq = state.power_options_seq
        if (info.get("block_type") == "PLAY"
                and info.get("entity_id")
                and str(info.get("player")) == str(state.my_player_id)):
            ent = state.entity_dict.get(str(info["entity_id"]))
            if ent is not None and getattr(ent, "cardtype", None) == "SPELL":
                turn = state.game_num_turns_in_play
                if state.my_spells_played_turn == turn:
                    state.my_spells_played_count += 1
                else:
                    state.my_spells_played_turn = turn
                    state.my_spells_played_count = 1
        if (info.get("block_type") == "PLAY"
                and int(info.get("sub_option", -1)) >= 0
                and info.get("entity_id")
                and str(info.get("player")) == str(state.my_player_id)):
            key = str(info["entity_id"])
            turn = state.game_num_turns_in_play
            prev_turn, prev_count = state.minion_ability_uses.get(
                key, (turn, 0))
            state.minion_ability_uses[key] = (
                turn, (prev_count + 1) if prev_turn == turn else 1)
            entity = state.entity_dict.get(key)
            sub_opt = int(info.get("sub_option", -1))
            if (entity is not None
                    and getattr(entity, "card_id", None) == "BE_013"
                    and 0 <= sub_opt <= 3):
                state.my_triggered_cthun_abilities.add(sub_opt)

    elif line_info_container.line_type == LOG_LINE_POWER_OPTIONS_START:
        state.power_options = {}
        state.power_options_seq += 1
        state.power_end_turn_error = ""
        state.current_power_option_id = None
        state._current_power_option_entry = None
        state._current_power_suboption_entry = None
        state.target_choice_id = None

    elif line_info_container.line_type == LOG_LINE_POWER_OPTION:
        info = line_info_container.info_dict
        eid = info.get("entity_id")
        state.current_power_option_id = eid
        state._current_power_suboption_entry = None
        if eid is not None:
            new_err = str(info.get("error") or "").strip().upper()
            new_playable = new_err in ("", "NONE")
            record = {**info, "choices": {}, "targets": {}}
            existing = state.power_options.get(eid)
            if existing is not None:
                old_err = str(existing.get("error") or "").strip().upper()
                old_playable = old_err in ("", "NONE")
                all_errors = list(existing.get("all_errors") or ([old_err] if old_err else []))
                if new_err and new_err not in all_errors:
                    all_errors.append(new_err)
                records = list(existing.get("option_records") or ())
                records.append(record)
                if old_playable and not new_playable:
                    # 炉石对「预备 / 可交易 / 锻造」等双选项卡牌会在同一组 DebugPrintOptions
                    # 中先输出 error=NONE 再输出 error=REQ_ENOUGH_MANA；绝不能让后者覆盖前者。
                    existing["all_errors"] = all_errors
                    existing["option_records"] = records
                    state._current_power_option_entry = record
                else:
                    entry = {
                        **info,
                        "choices": record["choices"],
                        "targets": record["targets"],
                        "all_errors": all_errors,
                        "option_records": records,
                    }
                    state.power_options[eid] = entry
                    state._current_power_option_entry = entry
            else:
                entry = {
                    **info,
                    "choices": record["choices"],
                    "targets": record["targets"],
                    "all_errors": [new_err] if new_err else [],
                    "option_records": [record],
                }
                state.power_options[eid] = entry
                state._current_power_option_entry = entry
        else:
            if str(info.get("option_type") or "").upper() == "END_TURN":
                state.power_end_turn_error = str(info.get("error") or "").strip().upper()
            state._current_power_option_entry = None

    elif line_info_container.line_type == LOG_LINE_POWER_SUBOPTION:
        parent = getattr(state, "_current_power_option_entry", None)
        if parent is not None:
            info = line_info_container.info_dict
            sub_entry = {**info, "targets": {}}
            parent["choices"][info["index"]] = sub_entry
            state._current_power_suboption_entry = sub_entry

    elif line_info_container.line_type == LOG_LINE_POWER_TARGET:
        info = line_info_container.info_dict
        indent = int(info.get("indent") or 0)
        sub_parent = getattr(state, "_current_power_suboption_entry", None)
        opt_parent = getattr(state, "_current_power_option_entry", None)
        if sub_parent is not None and (indent >= 6 or indent == 0):
            sub_parent.setdefault("targets", {})[info["index"]] = dict(info)
        elif opt_parent is not None:
            opt_parent.setdefault("targets", {})[info["index"]] = dict(info)

    elif line_info_container.line_type == LOG_LINE_GENERAL_CHOICE_START:
        state.clear_general_choice()
        state.target_choice_id = None
        state.general_choice_seq += 1
        state.general_choice_id = line_info_container.info_dict["choice_id"]

    elif line_info_container.line_type == LOG_LINE_NON_GENERAL_CHOICE_START:
        state.clear_general_choice()
        if line_info_container.info_dict.get("choice_type") == "TARGET":
            state.target_choice_id = line_info_container.info_dict["choice_id"]
        else:
            state.target_choice_id = None

    elif line_info_container.line_type == LOG_LINE_GENERAL_CHOICE_SOURCE:
        if state.general_choice_id is not None:
            player = line_info_container.info_dict["player"]
            if state.my_player_id != "0" and player != state.my_player_id:
                state.clear_general_choice()
            else:
                state.general_choice_source_card_id = (
                    line_info_container.info_dict.get("card_id") or None
                )

    elif line_info_container.line_type == LOG_LINE_GENERAL_CHOICE_ENTITY:
        if state.general_choice_id is not None:
            player = line_info_container.info_dict["player"]
            if (state.my_player_id != "0"
                    and player != state.my_player_id):
                # 对手的选择菜单：直接丢掉。写进 general_choice_cards 会留下
                # 一张“看起来像我方菜单”的选项表（对手的菜单不一定有
                # SendChoices 行来触发 clear），搜索会把出牌全堵死。
                state.clear_general_choice()
            elif state.general_choice_player in (None, player):
                state.general_choice_player = player
                choice_idx = line_info_container.info_dict["index"]
                choice_eid = line_info_container.info_dict.get("entity_id")
                choice_cid = line_info_container.info_dict.get("card_id")
                # 回溯（RESET_GAME）后客户端会复用旧实体 id（先发 FULL_ENTITY - Updating ...
                # CardID=新卡，再发 DebugPrintEntityChoices），但 Choices 括号里仍打印旧卡名/旧 cardId；
                # 优先以 entity_dict 中已更新的权威 card_id 为准。
                if choice_eid is not None:
                    live_ent = state.entity_dict.get(str(choice_eid))
                    live_cid = getattr(live_ent, "card_id", None) if live_ent is not None else None
                    if live_cid:
                        choice_cid = live_cid
                state.general_choice_indexes.add(choice_idx)
                state.general_choice_cards[choice_idx] = choice_cid
                state.general_choice_entity_ids[choice_idx] = choice_eid
            else:
                state.clear_general_choice()

    elif line_info_container.line_type == LOG_LINE_GENERAL_CHOICE_READY:
        if (state.general_choice_id
                == line_info_container.info_dict["choice_id"]):
            state.general_choice_ready = True

    elif line_info_container.line_type == LOG_LINE_GENERAL_CHOICE_RESOLVED:
        resolved_id = line_info_container.info_dict["choice_id"]
        if state.general_choice_id == resolved_id:
            state.clear_general_choice()
        if state.target_choice_id == resolved_id:
            state.target_choice_id = None

    elif line_info_container.line_type == LOG_LINE_MULLIGAN_CHOICE_SENT:
        state.mulligan_choice_sent = True

    elif line_info_container.line_type == LOG_LINE_GAME_ENTITY:
        game_entity = GameEntity()
        game_entity_id = line_info_container.info_dict["entity"]

        state.current_update_id = game_entity_id
        state.add_entity(game_entity_id, game_entity)
        state.game_entity_id = game_entity_id

    elif line_info_container.line_type == LOG_LINE_PLAYER_ENTITY:
        player_entity = PlayerEntity()
        player_entity_id = line_info_container.info_dict["entity"]
        player_id = line_info_container.info_dict["player"]

        state.current_update_id = player_entity_id
        state.add_player_entity(player_entity_id, player_id, player_entity)
        if state.my_player_id != "0" and (
            state.oppo_player_id == "0"
            or state.oppo_player_id not in state.player_id_map_dict
        ):
            state.oppo_player_id = _resolve_oppo_player_id(state, state.my_player_id)

    elif line_info_container.line_type == LOG_LINE_FULL_ENTITY:
        card_id = line_info_container.info_dict["card"]
        card_entity_id = line_info_container.info_dict["entity"]
        card_entity = CardEntity(card_id)

        state.current_update_id = card_entity_id
        state.add_entity(card_entity_id, card_entity)

    elif line_info_container.line_type == LOG_LINE_FULL_ENTITY_PLAYER:
        # GAME_RESET(回溯)里玩家实体也是 FULL_ENTITY - Updating <裸名> CardID=,
        # 且不带括号 -> parse_line 解析不到实体 id。玩家实体本身不用重建(开局已由
        # PLAYER 行注册), 只需把 current_update_id 指向该玩家, 让它紧随的 tag= 块
        # (RESOURCES/RESOURCES_USED/CURRENT_PLAYER 等)能写到正确的玩家实体上。
        player_name = line_info_container.info_dict["name"]
        bare = player_name.split('#')[0].strip()
        # 回溯快照可写「你」/「You」，而此前 TAG_CHANGE 用了真实战网昵称。
        # 优先按玩家映射和本地占位名解析，保留无编号昵称的兼容路径。
        entity_id, _ = _resolve_player_entity_id(state, player_name)
        if "#" not in player_name and bare and any(
                cand and cand.split('#')[0].strip() == bare
                for cand in (MY_NAME, state.my_name)):
            entity_id = state.my_entity_id
        if entity_id in state.entity_dict:
            state.current_update_id = entity_id

    elif line_info_container.line_type == LOG_LINE_SHOW_ENTITY:
        card_id = line_info_container.info_dict["card"]
        card_entity_id = line_info_container.info_dict["entity"]

        card_entity = state.entity_dict[card_entity_id]
        card_entity.update_card_id(card_id)
        state.current_update_id = card_entity_id

    elif line_info_container.line_type == LOG_LINE_CHANGE_ENTITY:
        card_id = line_info_container.info_dict["card"]
        card_entity_id = line_info_container.info_dict["entity"]

        if card_entity_id in state.entity_dict:
            card_entity = state.entity_dict[card_entity_id]
            card_entity.update_card_id(card_id)
            state.current_update_id = card_entity_id

    elif line_info_container.line_type == LOG_LINE_HIDE_ENTITY:
        hide_eid = line_info_container.info_dict.get("entity")
        hide_tag = line_info_container.info_dict.get("tag")
        hide_val = line_info_container.info_dict.get("value")
        if hide_eid in state.entity_dict and hide_tag:
            entity = state.entity_dict[hide_eid]
            _record_friendly_hand_entry(state, entity, hide_tag, hide_val)
            entity.set_tag(hide_tag, hide_val)

    elif line_info_container.line_type == LOG_LINE_GAME_INFO:
        gkey = str(line_info_container.info_dict.get("key") or "")
        gval = str(line_info_container.info_dict.get("value") or "").strip()
        if gkey == "GameType":
            state.game_type = gval.upper()
        elif gkey == "FormatType":
            state.format_type = gval.upper()
        elif gkey == "ScenarioID":
            try:
                state.scenario_id = int(gval)
            except ValueError:
                pass
        elif gkey == "BuildNumber":
            state.build_number = gval

    elif line_info_container.line_type == LOG_LINE_TAG_CHANGE:
        entity_string = line_info_container.info_dict["entity"]

        # 情形一 "TAG_CHANGE Entity=GameEntity"
        if entity_string == "GameEntity":
            entity_id = state.game_entity_id

        # 情形二 "TAG_CHANGE Entity=Example#51234"
        elif not entity_string.isdigit():
            if not _looks_like_player_name(entity_string):
                # 战棋等模式的随从/英雄名（没有实体 id）：这一行无从落地，
                # 直接跳过。不能当玩家处理，否则 tag 会写到玩家实体上。
                return False
            entity_id, is_mine = _resolve_player_entity_id(state, entity_string)
            if is_mine:
                if (entity_string != state.my_name
                        and entity_string.upper() not in _SELF_PLAYER_LABELS):
                    state.my_name = entity_string
            else:
                if entity_string != state.oppo_name:
                    state.oppo_name = entity_string

            # 玩家实体 id 不一定 ≤3：酒馆战棋 8 个玩家，实体 id 会更大。原来这里
            # 断言 `<= 3`，重放战棋日志会直接抛 AssertionError（实测 3768 次）。
            # 映射不到（my_entity_id 还是 0）时交给下面的 entity_dict 检查兜住。

        # 情形三 "TAG_CHANGE Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=14 ...]"
        # 此时的EntityId已经被提取出来了
        else:
            entity_id = entity_string

        if entity_id not in state.entity_dict:
            # 同一个未知实体只告警一次（每局重置）：启动时会重放当前 Power.log，
            # 历史对局里解析不出的实体不该逐行刷屏。
            if entity_id not in state._invalid_entity_warned:
                state._invalid_entity_warned.add(entity_id)
                warn_print(f"Invalid entity_id: {entity_id}")
                warn_print(f"Current line container: {line_info_container}")
            return False

        tag = line_info_container.info_dict["tag"]
        value = line_info_container.info_dict["value"]

        entity = state.entity_dict[entity_id]
        if entity_id == state.game_entity_id and tag == "STEP" and value == "MAIN_ACTION":
            state.turn_started_at = time.time()
        if (tag == "ZONE" and value == "GRAVEYARD"
                and entity.query_tag("ZONE") == "PLAY"):
            entity.set_tag("DIED_IN_PLAY", "1")
            if state.is_my_entity(entity):
                card_id = getattr(entity, "card_id", None)
                if card_id:
                    state.my_dead_card_ids.add(card_id)
        _record_friendly_hand_entry(state, entity, tag, value)
        entity.set_tag(tag, value)

    elif line_info_container.line_type == LOG_LINE_TAG:
        tag = line_info_container.info_dict["tag"]
        value = line_info_container.info_dict["value"]

        # 在对战的一开始的时候, 对手的任何牌对你都是不可见的.
        # 故而在日志中发现的第一个不是英雄, 不是英雄技能, 而且
        # 你知道它的 CardID 的 Entity 一定是你的牌. 利用这
        # 张牌确定双方的 PlayerID
        if state.my_player_id == "0":
            if tag == "CARDTYPE" \
               and value not in ["HERO", "HERO_POWER", "PLAYER", "GAME"] \
               and "CONTROLLER" in state.current_update_entity.tag_dict:
                state.my_player_id = state.current_update_entity.query_tag("CONTROLLER")
                state.oppo_player_id = _resolve_oppo_player_id(state, state.my_player_id)
                # debug_print(f"my_player_id: {state.my_player_id}")

        entity = state.current_update_entity
        _record_friendly_hand_entry(state, entity, tag, value)
        entity.set_tag(tag, value)

    elif line_info_container.line_type == LOG_LINE_PLAYER_ID:
        player_id = line_info_container.info_dict["player"]
        player_name = line_info_container.info_dict["name"]
        if player_name:
            state.player_names[str(player_id)] = player_name.strip()

        # 我发现用这里的信息很不靠谱, 正常情况下的两个player_name
        # 应该对手的是"UNKNOWN HUMAN PLAYER", 你的是自己的用户名,
        # 但有时两个都是"UNKNOWN HUMAN PLAYER", 有时又都是已知.
        # 所以只拿来做校验

        # 下面这种情况明显是发生了错误. 一般会出现在在对战过程中关闭炉石
        # 再重新启动炉石. 此时在构建过程中看到的第一个确切的卡可能是对手
        # 场上的怪而非我自己的手牌, 进而误判 my_player_id
        if _is_valid_configured_name(MY_NAME) and MY_NAME.strip().lower() in player_name.lower():
            # 日志明确给出“我”的名字：直接确立己方 PlayerID，
            # 不再依赖“第一张卡”的 CONTROLLER 推断（那会因先读到对手怪而反）。
            my_pid = str(player_id)
            oppo_pid = _resolve_oppo_player_id(state, my_pid)
            if my_pid and (state.my_player_id != my_pid
                           or state.oppo_player_id != oppo_pid):
                state.my_player_id = my_pid
                state.oppo_player_id = oppo_pid
            if player_name.strip() and "UNKNOWN" not in player_name.upper():
                state.my_name = player_name.strip()
        elif state.my_player_id == "0" and len(state.player_names) == 2:
            # 未填用户 ID 或刚换号时：若双方恰好一个是 UNKNOWN HUMAN PLAYER、另一个是真实战网昵称，
            # 则真实战网昵称几乎必然是本地玩家（炉石客户端在开局阶段只先知晓己方 BattleTag）。
            real_pids = [
                pid for pid, pname in state.player_names.items()
                if "#" in pname and "UNKNOWN" not in pname.upper()
            ]
            unknown_pids = [
                pid for pid, pname in state.player_names.items()
                if "UNKNOWN" in pname.upper()
            ]
            if len(real_pids) == 1 and len(unknown_pids) == 1:
                my_pid = str(real_pids[0])
                oppo_pid = str(unknown_pids[0])
                state.my_player_id = my_pid
                state.oppo_player_id = oppo_pid
                state.my_name = state.player_names[my_pid]
        elif state.my_player_id != "0" and (
            state.oppo_player_id == "0"
            or state.oppo_player_id not in state.player_id_map_dict
        ):
            state.oppo_player_id = _resolve_oppo_player_id(state, state.my_player_id)
        elif state.my_player_id != "0" and str(player_id) == state.my_player_id:
            if player_name.strip() and "UNKNOWN" not in player_name.upper():
                state.my_name = player_name.strip()
        elif state.my_player_id != "0" and \
                player_id == state.oppo_player_id and _is_valid_configured_name(MY_NAME) and MY_NAME.strip().lower() in player_name.lower():
            global _MY_PLAYER_SWAP_WARNED
            # 兜底：名字没能用于确立（如名字不含我），但发现“对手位是我名字”时交换。
            if not _MY_PLAYER_SWAP_WARNED:
                warn_print("my_player_id may be wrong")
                _MY_PLAYER_SWAP_WARNED = True
            state.my_player_id, state.oppo_player_id = \
                state.oppo_player_id, state.my_player_id

    state.revision += 1
    return True


def _record_friendly_hand_entry(state, entity, tag, value):
    """Count transitions into the known-friendly HAND state."""
    if state.my_player_id == "0":
        return
    old_zone = entity.query_tag("ZONE")
    old_controller = entity.query_tag("CONTROLLER")
    new_zone = value if tag == "ZONE" else old_zone
    new_controller = value if tag == "CONTROLLER" else old_controller
    was_friendly_hand = (
        old_zone == "HAND" and old_controller == state.my_player_id)
    is_friendly_hand = (
        new_zone == "HAND" and new_controller == state.my_player_id)
    if is_friendly_hand and not was_friendly_hand:
        state.hand_entry_count += 1


if __name__ == "__main__":
    log_iter = log_iter_func(HEARTHSTONE_LOG_ROOT)
    log_container = next(log_iter)
    temp_state = LogState()

    for x in log_container.message_list:
        # print(x)
        update_state(temp_state, x)
    print(temp_state)
