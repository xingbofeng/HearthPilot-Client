"""Rewind entity identity regressions using synthetic GameState events."""

from types import SimpleNamespace

import pytest

from hpc_sim_pilot.planner import HearthPilotPlanner


@pytest.mark.parametrize("separate_play_block", [True, False])
def test_rewind_reused_entity_does_not_revert_to_old_choice_card(separate_play_block):
    planner = HearthPilotPlanner(client=SimpleNamespace(), respect_wall_timers=False)
    power = "D 12:00:00.0000000 GameState.DebugPrintPower() - "
    choices = "D 12:00:00.0000000 GameState.DebugPrintEntityChoices() - "
    old = "[entityName=Old id=168 zone=HAND zonePos=1 cardId=CORE_GIL_622 player=1]"
    planner.feed_lines([power + "CREATE_GAME"])
    tracker = planner._tracker
    tracker.local_player_id = 1
    planner.feed_lines([
        power + "BLOCK_START BlockType=GAME_RESET Entity=12",
        power + "RESET_GAME",
        power + f"FULL_ENTITY - Updating {old} CardID=CORE_GIL_622",
        power + "    tag=ZONE value=HAND",
        power + "    tag=COST value=7",
        power + "    tag=ATK value=6",
        power + "    tag=DARK_GIFT_ENTITY value=99",
    ])
    if separate_play_block:
        planner.feed_lines([power + "BLOCK_END", power + "BLOCK_START BlockType=PLAY Entity=12"])
    planner.feed_lines([
        power + f"FULL_ENTITY - Updating {old} CardID=FIR_908",
        power + "    tag=ZONE value=SETASIDE",
        power + "    tag=COST value=2",
        power + "BLOCK_END",
        choices + "id=10 Player=Player1 TaskList=20 ChoiceType=GENERAL CountMin=1 CountMax=1",
        choices + f"Entities[0]={old}",
    ])
    assert tracker.entities[168].card_id == "FIR_908"
    assert tracker.entities[168].itag("COST") == 2
    assert "ATK" not in tracker.entities[168].tags
    assert "DARK_GIFT_ENTITY" not in tracker.entities[168].tags
    assert tracker.pending_choice["entities"] == [(168, "FIR_908")]

    # Upstream HearthPilot V7 (commit f587df9) also preserves updated entity cardId over stale
    # choice references in PowerLogTracker; verify planner stale map clears cleanly on SendChoices
    # and a genuine entity update still updates card_id normally.
    planner.feed_lines([
        "D 12:00:01.0000000 GameState.SendChoices() - id=10 ChoiceType=GENERAL",
        choices + "id=11 Player=Player1 TaskList=21 ChoiceType=GENERAL CountMin=1 CountMax=1",
        choices + f"Entities[0]={old}",
    ])
    assert planner._rewind_stale_cards is None
    assert tracker.entities[168].card_id == "FIR_908"
    planner.feed_lines([
        power + f"CHANGE_ENTITY - Updating Entity={old} CardID=CORE_GIL_622",
    ])
    assert tracker.entities[168].card_id == "CORE_GIL_622"


@pytest.mark.parametrize("verb", ["SHOW_ENTITY", "CHANGE_ENTITY"])
def test_rewind_show_or_change_entity_stale_bracket_is_corrected(verb):
    planner = HearthPilotPlanner(client=SimpleNamespace(), respect_wall_timers=False)
    power = "D 12:00:00.0000000 GameState.DebugPrintPower() - "
    choices = "D 12:00:00.0000000 GameState.DebugPrintEntityChoices() - "
    old = "[entityName=Old id=168 zone=HAND zonePos=1 cardId=CORE_GIL_622 player=1]"
    planner.feed_lines([
        power + "CREATE_GAME",
        power + "GameEntity EntityID=1",
        power + "BLOCK_START BlockType=GAME_RESET Entity=12",
        power + "RESET_GAME",
        power + "FULL_ENTITY - Updating [entityName=UNKNOWN id=168 zone=HAND zonePos=1 cardId= player=1] CardID=",
        power + "    tag=ZONE value=HAND",
        power + "    tag=CONTROLLER value=1",
        power + "    tag=ZONE_POSITION value=1",
        power + "BLOCK_END",
        power + "BLOCK_START BlockType=PLAY Entity=12",
        power + f"{verb} - Updating Entity={old} CardID=FIR_908",
        power + "BLOCK_END",
    ])
    tracker = planner._tracker
    tracker.local_player_id = 1
    planner.feed_lines([
        choices + "id=10 Player=Player1 TaskList=20 ChoiceType=GENERAL CountMin=1 CountMax=1",
        choices + f"Entities[0]={old}",
    ])
    assert tracker.entities[168].card_id == "FIR_908"
    assert tracker.entities[168].tag("ZONE") == "HAND"
    assert tracker.pending_choice["entities"] == [(168, "FIR_908")]


@pytest.mark.parametrize(
    "clear_line",
    [
        "D 12:00:01.0000000 GameState.SendOption() - selectedOption=1 selectedSubOption=-1 selectedTarget=0 selectedPosition=0",
        "D 12:00:01.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=TURN value=8",
    ],
)
def test_rewind_without_discover_clears_stale_map_on_next_option_or_turn(clear_line):
    planner = HearthPilotPlanner(client=SimpleNamespace(), respect_wall_timers=False)
    power = "D 12:00:00.0000000 GameState.DebugPrintPower() - "
    choices = "D 12:00:00.0000000 GameState.DebugPrintEntityChoices() - "
    old = "[entityName=Old id=168 zone=HAND zonePos=1 cardId=CORE_GIL_622 player=1]"
    planner.feed_lines([
        power + "CREATE_GAME",
        power + "GameEntity EntityID=1",
        power + "BLOCK_START BlockType=GAME_RESET Entity=12",
        power + "RESET_GAME",
        power + f"FULL_ENTITY - Updating {old} CardID=FIR_908",
        power + "    tag=ZONE value=SETASIDE",
        power + "BLOCK_END",
    ])
    tracker = planner._tracker
    tracker.local_player_id = 1
    assert planner._rewind_stale_cards == {168: "CORE_GIL_622"}

    # Rewind card finished without opening any Discover prompt; next action or turn clears stale map.
    planner.feed_lines([
        clear_line,
        choices + "id=12 Player=Player1 TaskList=22 ChoiceType=GENERAL CountMin=1 CountMax=1",
        choices + f"Entities[0]={old}",
    ])
    assert planner._rewind_stale_cards is None
    # Upstream V7 PowerLogTracker keeps FIR_908 instead of reverting to stale choice bracket cardId.
    assert tracker.entities[168].card_id == "FIR_908"
