import re
import time
from pathlib import Path
from hpc_operator.perception.config import LOG_TAIL_WAIT_INTERVAL
from hpc_operator.actuator.constants.constants import *
from hpc_operator.perception.power_log import (
    CREATE_GAME_MARKER as _CREATE_GAME_MARKER,
    FAST_SEEK_CHUNK_BYTES as _FAST_SEEK_CHUNK_BYTES,
    FAST_SEEK_MIN_BYTES as _FAST_SEEK_MIN_BYTES,
    find_last_create_game_offset as _shared_find_last_create_game_offset,
    find_latest_power_log,
)

# 读到 Power.log 尾部（EOF）后等待新行的时间。原来每次 0.2 秒、连续两次
# EOF 才返回，导致 update_log_state 静止时每轮阻塞 0.4 秒；缩短后主循环
# 对日志的响应延迟大幅下降，空轮询的 CPU 开销仍然很低。
# （定义于 config.py，可经 HS_LOG_TAIL_WAIT_INTERVAL 覆盖。）

# "D 04:23:18.0000001 GameState.DebugPrintPower() -     GameEntity EntityID=1"
# 只解析 GameState 前缀。Power.log 里还有 PowerTaskList 前缀的"复述"行，
# 那是任务执行的重复视图，若也作为状态源会把实体的 CONTROLLER/ZONE 等
# 改错（实测把友方手牌 CONTROLLER 从 1 改成 2，导致 my_hand_cards 少算）。
# PowerTaskList 仅提取客户端动画进度标记（STEP / NUM_TURNS_IN_PLAY / BLOCK_START / BLOCK_END），
# 绝不修改 entity_dict 或 state.revision，仅用于精确判断客户端开局/回合/攻击动画何时播完。
GAME_STATE_PATTERN = re.compile(
    r"D [\d]{2}:[\d]{2}:[\d]{2}.[\d]{7} "
    r"GameState\.DebugPrint(Game|Power)\(\) - (.+)")

PTL_STEP_PATTERN = re.compile(
    r" *TAG_CHANGE Entity=GameEntity tag=STEP value=(\w+)")
PTL_TURN_PATTERN = re.compile(
    r" *TAG_CHANGE Entity=GameEntity tag=NUM_TURNS_IN_PLAY value=(\d+)")
PTL_BLOCK_START_PATTERN = re.compile(
    r" *BLOCK_START BlockType=([A-Z]+)\b")

# "GameEntity EntityID=1"
GAME_ENTITY_PATTERN = re.compile(r" *GameEntity EntityID=(\d+)")

# "Player EntityID=2 PlayerID=1 GameAccountId=[hi=112233445566778899 lo=223344556]"
PLAYER_PATTERN = re.compile(r" *Player EntityID=(\d+) PlayerID=(\d+).*")

# "FULL_ENTITY - Creting ID=89 CardID=EX1_538t"
# "FULL_ENTITY - Creating ID=90 CardID="
FULL_ENTITY_PATTERN = re.compile(r" *FULL_ENTITY - Creating ID=(\d+) CardID=(.*)")

# 回溯/回合重置(GAME_RESET)时, 服务器对【已有实体】用 Updating 形态整体重定义
# (而不是 Creating), 每个实体一行 FULL_ENTITY - Updating 后紧跟完整的 tag= 块
# (含 ZONE/CONTROLLER)。卡牌是带括号的 "Entity=[entityName=... id=N ...]" 形态,
# 玩家实体是不带括号的裸名形态(CardID= 为空)。
# 旧代码只识别 Creating, 这类行全部被 parse_line 丢弃 -> current_update_id 在整段
# 重置里不再前进, 后续 tag= 块全部落到一个过期实体上: 回溯后经战吼入手的手牌实体
# 不被删除(幻影 +1 -> my_hand_cards 错位), 玩家法力/回手卡牌也恢复不了。
# "FULL_ENTITY - Updating [entityName=远古迅猛龙 id=121 zone=HAND zonePos=6 cardId=TLC_245 player=2] CardID=TIME_046"
FULL_ENTITY_UPDATING_PATTERN = re.compile(
    r" *FULL_ENTITY - Updating (\[.*\]) CardID=(.*)")
# "FULL_ENTITY - Updating YOURNAME CardID="  (玩家, 无括号)
FULL_ENTITY_UPDATING_PLAYER_PATTERN = re.compile(
    r" *FULL_ENTITY - Updating ([^\[]+) CardID=(.*)")

# "SHOW_ENTITY - Updating Entity=90 CardID=NEW1_033o"
# "SHOW_ENTITY - Updating Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=32 zone=DECK zonePos=0 cardId= player=1] CardID=VAN_EX1_539"
SHOW_ENTITY_PATTERN = re.compile(r" *SHOW_ENTITY - Updating Entity=(.*) CardID=(.*) *")

# CHANGE_ENTITY 比较罕见，主要对应“呱”等变形行为
# "CHANGE_ENTITY - Updating Entity=[entityName=凯恩·血蹄 id=37 zone=PLAY zonePos=3 cardId=VAN_EX1_110 player=2] CardID=hexfrog"
CHANGE_ENTITY_PATTERN = re.compile(r" *CHANGE_ENTITY - Updating Entity=(.*) CardID=(.*) *")

# HIDE_ENTITY：卡牌从公开区回到隐藏区（如洗回牌库、进入对手不可见手牌等）
# "HIDE_ENTITY - Entity=[entityName=火球术 id=42 zone=HAND zonePos=3 cardId=CS2_029 player=2] tag=ZONE value=DECK"
HIDE_ENTITY_PATTERN = re.compile(r" *HIDE_ENTITY - Entity=(.*?) tag=(\S+) value=(\S*)")

# GameState.DebugPrintGame() 中的模式与赛制元数据
# "GameType=GT_RANKED" / "FormatType=FT_STANDARD" / "ScenarioID=2" / "BuildNumber=204578"
GAME_INFO_PATTERN = re.compile(r" *(GameType|FormatType|ScenarioID|BuildNumber)=(\S+)")

# "BLOCK_START BlockType=DEATHS Entity=GameEntity EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1 "
BLOCK_START_PATTERN = re.compile(r" *BLOCK_START BlockType=([A-Z]+) Entity=(.*) EffectCardId=.*")
_BLOCK_TARGET_RE = re.compile(r"\bTarget=(\[[^\]]*\]|\S+)")
_BLOCK_TRIGGER_KW_RE = re.compile(r"\bTriggerKeyword=(\S+)")

# "BLOCK_START BlockType=TRIGGER Entity=[entityName=黑暗主教本尼迪塔斯 id=5 zone=DECK zonePos=0 cardId=SW_448 player=1] EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1 TriggerKeyword=START_OF_GAME_KEYWORD"
# 用于识别"开局生效的全局卡"事件：BlockType=TRIGGER + TriggerKeyword=START_OF_GAME_KEYWORD。
# 这里的 Entity 通常是 "Entity=[... id=N ...]"，卡牌 cardId 可能当时为空格，
# 但实体 id 已由 SHOW_ENTITY 注册过 card_id，所以这里捕获实体 id，由 log_state
# 用 state.entity_dict 解析出真实 card_id（非空才计为一张生效卡）。
BLOCK_START_TRIGGER_PATTERN = re.compile(
    r" *BLOCK_START BlockType=TRIGGER Entity=\[.* id=(\d+) .*"
    r" TriggerKeyword=START_OF_GAME_KEYWORD")

# "BLOCK_END"
BlOCK_END_PATTERN = re.compile(r" *BLOCK_END *")

# "PlayerID=1, PlayerName=UNKNOWN HUMAN PLAYER"
# "PlayerID=2, PlayerName=Example#51234"
PLAYER_ID_PATTERN = re.compile(r"PlayerID=(\d+), PlayerName=(.*)")

# "TAG_CHANGE Entity=GameEntity tag=NEXT_STEP value=FINAL_WRAPUP "
# "TAG_CHANGE Entity=Example#51234 tag=467 value=4 "
# "TAG_CHANGE Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=14 zone=DECK zonePos=0 cardId= player=1] tag=ZONE value=HAND "
TAG_CHANGE_PATTERN = re.compile(r" *TAG_CHANGE Entity=(.*) tag=(.*) value=(.*) ")

# "tag=ZONE value=DECK"
TAG_PATTERN = re.compile(r" *tag=(.*) value=(.*)")

GENERAL_CHOICE_START_PATTERN = re.compile(
    r"D [\d]{2}:[\d]{2}:[\d]{2}\.[\d]{7} "
    r"GameState\.DebugPrintEntityChoices\(\) - id=(\d+) .*"
    r"ChoiceType=GENERAL(?: .*)?$")
NON_GENERAL_CHOICE_START_PATTERN = re.compile(
    r"D [\d]{2}:[\d]{2}:[\d]{2}\.[\d]{7} "
    r"GameState\.DebugPrintEntityChoices\(\) - id=(\d+) .*"
    r"ChoiceType=(?!GENERAL\b|MULLIGAN\b)(\w+)(?: .*)?$")
GENERAL_CHOICE_SOURCE_PATTERN = re.compile(
    r"D [\d]{2}:[\d]{2}:[\d]{2}\.[\d]{7} "
    r"GameState\.DebugPrintEntityChoices\(\) - +Source="
    r"\[.*?cardId=(\S*) player=(\d+)\]$")
GENERAL_CHOICE_ENTITY_PATTERN = re.compile(
    r"D [\d]{2}:[\d]{2}:[\d]{2}\.[\d]{7} "
    r"GameState\.DebugPrintEntityChoices\(\) - +Entities\[(\d+)\]="
    r".* player=(\d+)\]$")
GENERAL_CHOICE_READY_PATTERN = re.compile(
    r"D [\d]{2}:[\d]{2}:[\d]{2}\.[\d]{7} "
    r"ChoiceCardMgr\.WaitThenShowChoices\(\) - id=(\d+)\s+BEGIN\b")
GENERAL_CHOICE_RESOLVED_PATTERN = re.compile(
    r"D [\d]{2}:[\d]{2}:[\d]{2}\.[\d]{7} "
    r"GameState\.(?:SendChoices|DebugPrint(?:EntitiesChosen|SendChoices))\(\) - id=(\d+)\b")
CHOICE_HIDE_RESOLVED_PATTERN = re.compile(
    r"D [\d]{2}:[\d]{2}:[\d]{2}\.[\d]{7} "
    r"ChoiceCardMgr\.WaitThenHideChoicesFromPacket\(\) - id=(\d+)\s+END WAIT\b")
CHOICE_ENTITY_CHOSEN_PATTERN = re.compile(
    r"D [\d]{2}:[\d]{2}:[\d]{2}\.[\d]{7} "
    r"GameState\.(?:SendChoices|DebugPrintEntitiesChosen)\(\) - +"
    r"(?:m_chosenEntities|Entities)\[(\d+)\]=.* player=(\d+)\]$")
MULLIGAN_CHOICE_SENT_PATTERN = re.compile(
    r"D [\d]{2}:[\d]{2}:[\d]{2}\.[\d]{7} "
    r"GameState\.SendChoices\(\) - id=(\d+) ChoiceType=MULLIGAN(?: .*)?$")

# Choose One uses the playable action's subOptions, not GENERAL choices.
POWER_OPTIONS_PATTERN = re.compile(
    r"D \d{2}:\d{2}:\d{2}\.\d{7} GameState\.DebugPrintOptions\(\) - (.*)$")
POWER_OPTION_PATTERN = re.compile(
    r"\s+option (\d+) type=(\w+) mainEntity=(.*?) error=(\S+) errorParam=.*$")
POWER_SUBOPTION_PATTERN = re.compile(
    r"\s+subOption (\d+) entity=(.*?) error=(\S+) errorParam=.*$")
POWER_TARGET_PATTERN = re.compile(
    r"(\s+)target (\d+) entity=(.*?) error=(\S+) errorParam=.*$")
OPTION_ENTITY_PATTERN = re.compile(
    r"\[entityName=(.*?) id=(\d+) zone=\w+ zonePos=\d+ cardId=(\S*) player=(\d+)\]$")
_OPTIONS_ID_RE = re.compile(r"id=\d+")
_CHOICE_CARD_RE = re.compile(r"cardId=([^ ]+)")
_CHOICE_ENTITY_ID_RE = re.compile(r" id=(\d+) ")
_SUB_OPTION_RE = re.compile(r"\bSubOption=(-?\d+)")
_PLAYER_RE = re.compile(r"\bplayer=(\d+)")


class LineInfoContainer:
    __slots__ = ("line_type", "info_dict")

    def __init__(self, line_type, **kwargs):
        self.line_type = line_type
        self.info_dict = kwargs

    def __str__(self):
        res = "line_type: " + str(self.line_type) + "\n"
        if len(self.info_dict) > 0:
            res += "info_dict\n"
            for key, value in self.info_dict.items():
                res += "\t" + str(key) + ": " + str(value) + "\n"
        return res


class LogInfoContainer:
    def __init__(self, log_type, source_path: Path | None = None):
        self.log_type = log_type
        self.source_path = Path(source_path) if source_path is not None else None
        self.message_list = []

    def append_info(self, line_info):
        self.message_list.append(line_info)

    @property
    def length(self):
        return len(self.message_list)

    @property
    def session_id(self):
        if self.source_path is None:
            return "unknown-session"
        return self.source_path.parent.name


def fetch_entity_id(input_string):
    if not input_string or input_string[0] != "[":
        return input_string
    pos = input_string.find(" id=")
    if pos == -1:
        return None
    start = pos + 4
    end = input_string.find(" ", start)
    if end == -1:
        end = len(input_string) - 1 if input_string.endswith("]") else len(input_string)
    return input_string[start:end]


def _parse_game_state_body(body: str):
    if body == "CREATE_GAME":
        return LineInfoContainer(LOG_LINE_CREATE_GAME)

    stripped = body.lstrip()
    if stripped == "RESET_GAME":
        return LineInfoContainer(LOG_LINE_RESET_GAME)
    if stripped.startswith("tag="):
        tag_part, sep, val_part = stripped[4:].partition(" value=")
        if sep:
            return LineInfoContainer(LOG_LINE_TAG, tag=tag_part, value=val_part)
        return None

    if stripped.startswith("TAG_CHANGE "):
        match_obj = TAG_CHANGE_PATTERN.match(body)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_TAG_CHANGE,
                entity=fetch_entity_id(match_obj.group(1)),
                tag=match_obj.group(2),
                value=match_obj.group(3),
            )
        return None

    if stripped == "BLOCK_END" or stripped.startswith("BLOCK_END "):
        if BlOCK_END_PATTERN.fullmatch(body):
            return LineInfoContainer(LOG_LINE_BLOCK_END)
        return None

    if stripped.startswith("BLOCK_START "):
        if "START_OF_GAME_KEYWORD" in stripped:
            match_obj = BLOCK_START_TRIGGER_PATTERN.match(body)
            if match_obj is not None:
                return LineInfoContainer(
                    LOG_LINE_BLOCK_START_TRIGGER,
                    entity_id=match_obj.group(1),
                )
        match_obj = BLOCK_START_PATTERN.match(body)
        if match_obj is not None:
            entity_raw = match_obj.group(2)
            sub_match = _SUB_OPTION_RE.search(body)
            player_match = _PLAYER_RE.search(entity_raw)
            entity_id = (fetch_entity_id(entity_raw)
                         if entity_raw.startswith("[") else None)
            target_match = _BLOCK_TARGET_RE.search(body)
            target_raw = target_match.group(1) if target_match else "0"
            target_id = (
                fetch_entity_id(target_raw)
                if target_raw.startswith("[")
                else (target_raw if target_raw.isdigit() and target_raw != "0" else None)
            )
            kw_match = _BLOCK_TRIGGER_KW_RE.search(body)
            return LineInfoContainer(
                LOG_LINE_BLOCK_START,
                type=match_obj.group(1),
                card=entity_raw,
                block_type=match_obj.group(1),
                sub_option=int(sub_match.group(1)) if sub_match else -1,
                entity_id=entity_id,
                player=player_match.group(1) if player_match else None,
                target_id=target_id,
                target_raw=target_raw,
                trigger_keyword=kw_match.group(1) if kw_match else "",
            )
        return None

    if stripped.startswith("FULL_ENTITY "):
        match_obj = FULL_ENTITY_PATTERN.match(body)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_FULL_ENTITY,
                entity=match_obj.group(1),
                card=match_obj.group(2),
            )
        match_obj = FULL_ENTITY_UPDATING_PATTERN.match(body)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_FULL_ENTITY,
                entity=fetch_entity_id(match_obj.group(1)),
                card=match_obj.group(2),
            )
        match_obj = FULL_ENTITY_UPDATING_PLAYER_PATTERN.match(body)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_FULL_ENTITY_PLAYER,
                name=match_obj.group(1).strip(),
            )
        return None

    if stripped.startswith("SHOW_ENTITY "):
        match_obj = SHOW_ENTITY_PATTERN.match(body)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_SHOW_ENTITY,
                entity=fetch_entity_id(match_obj.group(1)),
                card=match_obj.group(2),
            )
        return None

    if stripped.startswith("CHANGE_ENTITY "):
        match_obj = CHANGE_ENTITY_PATTERN.match(body)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_CHANGE_ENTITY,
                entity=fetch_entity_id(match_obj.group(1)),
                card=match_obj.group(2),
            )
        return None

    if stripped.startswith("HIDE_ENTITY "):
        match_obj = HIDE_ENTITY_PATTERN.match(body)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_HIDE_ENTITY,
                entity=fetch_entity_id(match_obj.group(1)),
                tag=match_obj.group(2),
                value=match_obj.group(3),
            )
        return None

    if stripped.startswith(("GameType=", "FormatType=", "ScenarioID=", "BuildNumber=")):
        match_obj = GAME_INFO_PATTERN.match(body)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_GAME_INFO,
                key=match_obj.group(1),
                value=match_obj.group(2),
            )
        return None

    if stripped.startswith("GameEntity "):
        match_obj = GAME_ENTITY_PATTERN.match(body)
        if match_obj is not None:
            return LineInfoContainer(LOG_LINE_GAME_ENTITY, entity=match_obj.group(1))
        return None

    if stripped.startswith("Player "):
        match_obj = PLAYER_PATTERN.match(body)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_PLAYER_ENTITY,
                entity=match_obj.group(1),
                player=match_obj.group(2),
            )
        return None

    if stripped.startswith("PlayerID="):
        match_obj = PLAYER_ID_PATTERN.match(body)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_PLAYER_ID,
                player=match_obj.group(1),
                name=match_obj.group(2),
            )
        return None

    return None


def _parse_power_task_list_body(body: str):
    """Extract client-side animation progress markers from PowerTaskList.DebugPrintPower().

    Never touches GameState entity/tag state; only reports visual STEP / TURN transitions
    and client animation block boundaries (ATTACK / DEATHS / PLAY / POWER / TRIGGER).
    """
    stripped = body.lstrip()
    if stripped == "BLOCK_END" or stripped.startswith("BLOCK_END "):
        if BlOCK_END_PATTERN.fullmatch(body):
            return LineInfoContainer(LOG_LINE_PTL_BLOCK_END)
        return None
    if stripped.startswith("BLOCK_START "):
        match_obj = PTL_BLOCK_START_PATTERN.match(body)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_PTL_BLOCK_START,
                block_type=match_obj.group(1),
            )
        return None
    if stripped.startswith("TAG_CHANGE Entity=GameEntity "):
        if "tag=STEP value=" in stripped:
            match_obj = PTL_STEP_PATTERN.match(body)
            if match_obj is not None:
                return LineInfoContainer(
                    LOG_LINE_PTL_STEP,
                    value=match_obj.group(1),
                )
        elif "tag=NUM_TURNS_IN_PLAY value=" in stripped:
            match_obj = PTL_TURN_PATTERN.match(body)
            if match_obj is not None:
                return LineInfoContainer(
                    LOG_LINE_PTL_TURN,
                    value=int(match_obj.group(1)),
                )
    return None


def parse_line(line_str):
    line_str = line_str.rstrip("\r\n")
    if "PowerTaskList.DebugPrintPower() - " in line_str:
        # Fast-path filter: skip 98% of PTL tag lines without regex overhead.
        if ("BLOCK_" not in line_str
                and "Entity=GameEntity tag=STEP " not in line_str
                and "Entity=GameEntity tag=NUM_TURNS_IN_PLAY " not in line_str):
            return None
        _, _, body = line_str.partition("PowerTaskList.DebugPrintPower() - ")
        return _parse_power_task_list_body(body)
    if "GameState." not in line_str and "ChoiceCardMgr." not in line_str:
        return None

    if "GameState.DebugPrintPower() - " in line_str or "GameState.DebugPrintGame() - " in line_str:
        match_obj = GAME_STATE_PATTERN.match(line_str)
        if match_obj is None:
            return None
        return _parse_game_state_body(match_obj.group(2))

    if "DebugPrintOptions()" in line_str:
        options = POWER_OPTIONS_PATTERN.fullmatch(line_str)
        if options:
            body = options.group(1)
            if _OPTIONS_ID_RE.fullmatch(body):
                return LineInfoContainer(LOG_LINE_POWER_OPTIONS_START)
            main = POWER_OPTION_PATTERN.fullmatch(body)
            sub = POWER_SUBOPTION_PATTERN.fullmatch(body) if not main else None
            tgt = POWER_TARGET_PATTERN.fullmatch(body) if (not main and not sub) else None
            if main:
                descriptor = main.group(3)
                entity = OPTION_ENTITY_PATTERN.fullmatch(descriptor)
                fields = (dict(name=entity.group(1), entity_id=entity.group(2),
                               card_id=entity.group(3), player=entity.group(4))
                          if entity else {})
                return LineInfoContainer(
                    LOG_LINE_POWER_OPTION,
                    index=None,
                    option_index=int(main.group(1)),
                    option_type=main.group(2),
                    error=main.group(4),
                    **fields,
                )
            if sub:
                descriptor = sub.group(2)
                entity = OPTION_ENTITY_PATTERN.fullmatch(descriptor)
                fields = (dict(name=entity.group(1), entity_id=entity.group(2),
                               card_id=entity.group(3), player=entity.group(4))
                          if entity else {})
                return LineInfoContainer(
                    LOG_LINE_POWER_SUBOPTION,
                    index=int(sub.group(1)),
                    error=sub.group(3),
                    **fields,
                )
            if tgt:
                descriptor = tgt.group(3)
                entity = OPTION_ENTITY_PATTERN.fullmatch(descriptor)
                fields = (dict(name=entity.group(1), entity_id=entity.group(2),
                               card_id=entity.group(3), player=entity.group(4))
                          if entity else {})
                return LineInfoContainer(
                    LOG_LINE_POWER_TARGET,
                    indent=len(tgt.group(1)),
                    index=int(tgt.group(2)),
                    error=tgt.group(4),
                    **fields,
                )
        return None

    if "DebugPrintEntityChoices()" in line_str:
        match_obj = GENERAL_CHOICE_START_PATTERN.match(line_str)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_GENERAL_CHOICE_START,
                choice_id=match_obj.group(1),
            )
        match_obj = NON_GENERAL_CHOICE_START_PATTERN.match(line_str)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_NON_GENERAL_CHOICE_START,
                choice_id=match_obj.group(1),
                choice_type=match_obj.group(2),
            )
        match_obj = GENERAL_CHOICE_SOURCE_PATTERN.match(line_str)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_GENERAL_CHOICE_SOURCE,
                card_id=match_obj.group(1) or None,
                player=match_obj.group(2),
            )
        match_obj = GENERAL_CHOICE_ENTITY_PATTERN.match(line_str)
        if match_obj is not None:
            card_match = _CHOICE_CARD_RE.search(line_str)
            entity_match = _CHOICE_ENTITY_ID_RE.search(line_str)
            return LineInfoContainer(
                LOG_LINE_GENERAL_CHOICE_ENTITY,
                choice_id=None,
                index=int(match_obj.group(1)),
                player=match_obj.group(2),
                card_id=card_match.group(1) if card_match else None,
                entity_id=entity_match.group(1) if entity_match else None,
            )
        if "PlayerID=" in line_str:
            match_obj = PLAYER_ID_PATTERN.search(line_str)
            if match_obj is not None:
                return LineInfoContainer(
                    LOG_LINE_PLAYER_ID,
                    player=match_obj.group(1),
                    name=match_obj.group(2),
                )
        return None

    if "WaitThenShowChoices()" in line_str:
        match_obj = GENERAL_CHOICE_READY_PATTERN.match(line_str)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_GENERAL_CHOICE_READY,
                choice_id=match_obj.group(1),
            )
        return None

    if "WaitThenHideChoicesFromPacket()" in line_str:
        match_obj = CHOICE_HIDE_RESOLVED_PATTERN.match(line_str)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_GENERAL_CHOICE_RESOLVED,
                choice_id=match_obj.group(1),
            )
        return None

    if (
        "SendChoices()" in line_str
        or "DebugPrintEntitiesChosen()" in line_str
        or "DebugPrintSendChoices()" in line_str
    ):
        match_obj = MULLIGAN_CHOICE_SENT_PATTERN.match(line_str)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_MULLIGAN_CHOICE_SENT,
                choice_id=match_obj.group(1),
            )
        match_obj = GENERAL_CHOICE_RESOLVED_PATTERN.match(line_str)
        if match_obj is not None:
            return LineInfoContainer(
                LOG_LINE_GENERAL_CHOICE_RESOLVED,
                choice_id=match_obj.group(1),
            )
        match_obj = CHOICE_ENTITY_CHOSEN_PATTERN.match(line_str)
        if match_obj is not None:
            card_match = _CHOICE_CARD_RE.search(line_str)
            entity_match = _CHOICE_ENTITY_ID_RE.search(line_str)
            return LineInfoContainer(
                LOG_LINE_CHOICE_ENTITY_CHOSEN,
                index=int(match_obj.group(1)),
                player=match_obj.group(2),
                card_id=card_match.group(1) if card_match else None,
                entity_id=entity_match.group(1) if entity_match else None,
            )
        return None

    return None


def _find_last_create_game_offset(path) -> int | None:
    """Binary reverse-scan a large Power.log to locate the byte offset of the last CREATE_GAME line."""
    return _shared_find_last_create_game_offset(
        path,
        min_bytes=_FAST_SEEK_MIN_BYTES,
        chunk_bytes=_FAST_SEEK_CHUNK_BYTES,
        marker=_CREATE_GAME_MARKER,
    )


def log_iter_func(log_root=HEARTHSTONE_LOG_ROOT, *, compact_past_games=True):
    while True:
        path = find_latest_power_log(log_root)
        if path is None:
            time.sleep(0.2)
            yield LogInfoContainer(LOG_CONTAINER_ERROR)
            continue

        try:
            file_handle = open(path, "r", encoding="utf8", errors="replace")
        except OSError:
            time.sleep(0.2)
            yield LogInfoContainer(LOG_CONTAINER_ERROR, path)
            continue

        with file_handle as f:
            if compact_past_games:
                offset = _find_last_create_game_offset(path)
                if offset is not None and offset > 0:
                    try:
                        f.seek(offset)
                    except OSError:
                        f.seek(0)
            switch_log = False
            while not switch_log:

                log_container = LogInfoContainer(LOG_CONTAINER_INFO, path)

                while True:
                    line = f.readline()

                    if line == "":
                        # 文件暂时写完：短等后重试一次，仍无新行就返回
                        # 已读到的增量，避免长时间阻塞主循环。
                        time.sleep(LOG_TAIL_WAIT_INTERVAL)
                        line = f.readline()
                        if line == "":
                            break
                    line_container = parse_line(line)
                    if line_container is not None:
                        if (compact_past_games
                                and line_container.line_type == LOG_LINE_CREATE_GAME
                                and log_container.message_list):
                            # 同一批追赶里遇到新一局 CREATE_GAME：上一局的实体/标签
                            # 会被 state.flush() 全部清掉，只保留 CREATE_GAME 标记以维持
                            # 准确的 game_generation，避免通宵大 Power.log 一次撑爆内存。
                            log_container.message_list = [
                                item for item in log_container.message_list
                                if item.line_type == LOG_LINE_CREATE_GAME
                            ]
                        log_container.append_info(line_container)

                latest_path = find_latest_power_log(log_root)
                if latest_path != path:
                    switch_log = True

                yield log_container


if __name__ == "__main__":
    line_str = input()
    print(parse_line(line_str))
