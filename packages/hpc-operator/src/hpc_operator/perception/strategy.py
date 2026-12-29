"""Build a user-facing game snapshot from parsed Power.log state."""

from hpc_operator.actuator.constants.constants import DEBUG_PRINT
from hpc_operator.perception.print_info import debug_print
from copy import deepcopy


def _board_slot_count(entities):
    positions = {getattr(entity, "zone_pos", 0) for entity in entities}
    positions.discard(0)
    return len(positions) if positions else len(entities)


class StrategyState:
    def __init__(self, log_state):
        self.is_end = log_state.is_end
        self.is_my_turn = log_state.is_my_turn
        # Power.log 的 STEP（MAIN_START / MAIN_ACTION ...）：本地策略用它判断
        # 主阶段是否真的开始（对手回合收尾动画期间日志已判我方回合）。
        self.game_step = getattr(log_state, "game_step", "") or ""
        self.game_num_turns_in_play = log_state.game_num_turns_in_play
        self.my_total_mana = int(log_state.my_entity.query_tag("RESOURCES"))
        self.my_used_mana = int(log_state.my_entity.query_tag("RESOURCES_USED"))
        self.my_temp_mana = int(log_state.my_entity.query_tag("TEMP_RESOURCES"))

        self.oppo_minions = []
        self.oppo_graveyard = []
        self.my_minions = []
        self.my_locations = []
        self.oppo_locations = []
        self.my_hand_cards = []
        self.my_graveyard = []
        self.my_secrets = []
        self.oppo_secrets = []
        self.my_dead_card_ids = set(
            getattr(log_state, "my_dead_card_ids", ()) or ())
        self.my_play_enchantments = set()
        self.my_spells_played_this_turn = int(
            getattr(log_state, "my_spells_played_this_turn", 0) or 0)
        self.my_triggered_cthun_abilities = set(
            getattr(log_state, "my_triggered_cthun_abilities", ()) or ())
        self.cthun_quadruple = bool(
            getattr(log_state, "cthun_quadruple", False))
        self.box_deck_cards = None
        self.box_graveyard_cards = None
        self.box_tracker_state = None
        self.box_context = None
        self.oppo_archetype = None
        self.my_hero = None
        self.my_hero_power = None
        self.my_hero_powers = []
        self.my_weapon = None
        self.oppo_hero = None
        self.oppo_hero_power = None
        self.oppo_hero_powers = []
        self.oppo_weapon = None
        self.oppo_hand_card_num = 0
        self.discover_choice_count = log_state.discover_choice_count
        # 选择面板正在弹出但还没 ready（见 LogState.general_choice_pending）：
        # 适配层用它避免把「选择我方N号位卡牌」误判成选自己的随从。
        self.discover_choice_pending = bool(
            getattr(log_state, "general_choice_pending", False))
        # 选择项下标 -> 卡牌 ID：复制一份，执行阶段要用它认回溯/维持
        # （日志状态在选择结束后会清空，快照得留着自己的）。
        self.general_choice_cards = dict(
            getattr(log_state, "general_choice_cards", {}))
        self.general_choice_source_card_id = getattr(
            log_state, "general_choice_source_card_id", None)
        # 选项下标 -> 选项实体 id：快照同样留一份。适配层要靠它给「选择我方N号位
        # 卡牌」绑上具体选项，消费去重与点击前复核都按这个 id 认“是不是同一张
        # 选项面板”；漏了它 getattr 恒取默认空表，两张面板的同句推荐就分不开
        # （2026-11-05 日志：同回合第二张面板被 already_consumed 永久拦死）。
        self.general_choice_entity_ids = dict(
            getattr(log_state, "general_choice_entity_ids", {}))
        self.target_choice_id = getattr(log_state, "target_choice_id", None)
        self.my_player_id = log_state.my_player_id
        self.log_revision = int(getattr(log_state, "revision", 0) or 0)
        self.game_type = str(getattr(log_state, "game_type", "") or "")
        self.format_type = str(getattr(log_state, "format_type", "") or "")
        self.game_generation = int(getattr(log_state, "game_generation", 0) or 0)
        self.power_options = deepcopy(log_state.power_options)
        self.power_end_turn_error = str(getattr(log_state, "power_end_turn_error", "") or "")
        self.hand_entry_count = log_state.hand_entry_count
        self.reset_count = int(getattr(log_state, "reset_count", 0) or 0)
        self.general_choice_seq = int(getattr(log_state, "general_choice_seq", 0) or 0)
        self.start_of_game_card_count = getattr(
            log_state, "start_of_game_card_count", 0)
        self.has_task_list_stream = bool(
            getattr(log_state, "has_task_list_stream", False))
        self.visual_turn = int(getattr(log_state, "visual_turn", 0) or 0)
        self.visual_step = str(getattr(log_state, "visual_step", "") or "")
        self.visual_main_action_at = float(
            getattr(log_state, "visual_main_action_at", 0.0) or 0.0)
        self.client_animation_busy = bool(
            getattr(log_state, "client_animation_busy", False))
        self.client_animation_last_end_at = float(
            getattr(log_state, "ptl_last_block_end_at", 0.0) or 0.0)
        self.my_deck_card_num = 0
        self.oppo_deck_card_num = 0

        for entity_id, entity in log_state.entity_dict.items():
            if hasattr(entity, "query_tag") and entity.query_tag("ZONE") == "DECK":
                if log_state.is_my_entity(entity):
                    self.my_deck_card_num += 1
                else:
                    self.oppo_deck_card_num += 1
                continue
            if not hasattr(entity, "generate_strategy_entity"):
                continue
            if entity.query_tag("ZONE") == "HAND":
                if log_state.is_my_entity(entity):
                    converted = entity.generate_strategy_entity(
                        log_state, entity_id)
                    if converted is not None:
                        self.my_hand_cards.append(converted)
                else:
                    self.oppo_hand_card_num += 1
            elif entity.query_tag("ZONE") == "PLAY":
                mine = log_state.is_my_entity(entity)
                if (mine and entity.cardtype == "ENCHANTMENT"
                        and getattr(entity, "card_id", None)):
                    self.my_play_enchantments.add(entity.card_id)
                converted = entity.generate_strategy_entity(
                    log_state, entity_id)
                if converted is None:
                    continue
                if entity.cardtype == "MINION":
                    (self.my_minions if mine else self.oppo_minions).append(converted)
                elif entity.cardtype == "HERO":
                    if mine:
                        self.my_hero = converted
                    else:
                        self.oppo_hero = converted
                elif entity.cardtype == "HERO_POWER":
                    if mine:
                        self.my_hero_powers.append(converted)
                        self.my_hero_power = converted
                    else:
                        self.oppo_hero_powers.append(converted)
                        self.oppo_hero_power = converted
                elif entity.cardtype == "WEAPON":
                    if mine:
                        self.my_weapon = converted
                    else:
                        self.oppo_weapon = converted
                elif entity.cardtype == "LOCATION":
                    (self.my_locations if mine
                     else self.oppo_locations).append(converted)
            elif entity.query_tag("ZONE") == "GRAVEYARD":
                (self.my_graveyard if log_state.is_my_entity(entity)
                 else self.oppo_graveyard).append(entity)
            elif entity.query_tag("ZONE") == "SECRET":
                converted = entity.generate_strategy_entity(
                    log_state, entity_id)
                if converted is not None:
                    (self.my_secrets if log_state.is_my_entity(entity)
                     else self.oppo_secrets).append(converted)

        self.my_minions.sort(key=lambda item: item.zone_pos)
        self.oppo_minions.sort(key=lambda item: item.zone_pos)
        self.my_hand_cards.sort(key=lambda item: item.zone_pos)
        self.my_locations.sort(key=lambda item: item.zone_pos)
        self.oppo_locations.sort(key=lambda item: item.zone_pos)

    @property
    def my_last_mana(self):
        return self.my_total_mana - self.my_used_mana + self.my_temp_mana

    @property
    def my_minion_num(self):
        return len(self.my_minions)

    @property
    def oppo_minion_num(self):
        return len(self.oppo_minions)

    @property
    def my_board_slot_num(self):
        return _board_slot_count(self.my_minions + self.my_locations)

    @property
    def oppo_board_slot_num(self):
        return _board_slot_count(self.oppo_minions + self.oppo_locations)

    @property
    def my_hand_card_num(self):
        return len(self.my_hand_cards)

    @staticmethod
    def _hero_line(hero):
        if hero is None:
            return "未知"
        return f"{hero.name} 生命/护甲: {hero.health - hero.armor}+{hero.armor}"

    @staticmethod
    def _weapon_line(weapon):
        return "无" if weapon is None else str(weapon)

    def format_for_manual_control(self):
        lines = [
            "=== 当前战局 ===",
            f"回合: {self.game_num_turns_in_play}  法力: {self.my_last_mana}/{self.my_total_mana}",
            f"己方英雄: {self._hero_line(self.my_hero)}",
            f"己方武器: {self._weapon_line(self.my_weapon)}",
            "己方随从:",
        ]
        if self.my_minions:
            lines.extend(f"  [{i}] {minion}" for i, minion in enumerate(self.my_minions, 1))
        else:
            lines.append("  无")
        if self.my_locations:
            lines.append("己方地标:")
            lines.extend(
                f"  [{i}] {location}"
                for i, location in enumerate(self.my_locations, 1))
        lines.extend([
            f"敌方英雄: {self._hero_line(self.oppo_hero)}",
            f"敌方武器: {self._weapon_line(self.oppo_weapon)}",
            "敌方随从:",
        ])
        if self.oppo_minions:
            lines.extend(f"  [{i}] {minion}" for i, minion in enumerate(self.oppo_minions, 1))
        else:
            lines.append("  无")
        if self.oppo_locations:
            lines.append("敌方地标:")
            lines.extend(
                f"  [{i}] {location}"
                for i, location in enumerate(self.oppo_locations, 1))
        lines.append("手牌:")
        if self.my_hand_cards:
            lines.extend(
                f"  [{i}] {card.name} 类型: {card.cardtype} 费用: {card.current_cost}"
                for i, card in enumerate(self.my_hand_cards, 1)
            )
        else:
            lines.append("  无")
        return "\n".join(lines)

    def debug_print_out(self):
        if DEBUG_PRINT:
            for line in self.format_for_manual_control().splitlines():
                debug_print(line)
