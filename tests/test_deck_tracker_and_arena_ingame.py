# -*- coding: utf-8 -*-
"""Comprehensive tests for Pure-Log Deck Tracker, Secrets, Counters, Arena In-Game Advisors & Stats Store."""

from __future__ import annotations

from pathlib import Path
import time

import pytest

from hpc_operator.perception import log_op
from hpc_operator.perception.log_state import LogState, update_state
from hpc_operator.perception.tracker import (
    DeckTrackerEngine,
    MatchCountersTracker,
    OpponentArchetypePredictor,
    SecretWatcher,
    TrackerStatsStore,
    evaluate_board_and_lethal,
)
from hpc_strategies.arena import (
    ArenaStatsSnapshot,
    CardArenaStat,
    advise_deck_mulligan,
    classify_hero_power_threat,
    explain_draft_synergies,
    predict_arena_next_turn_threats,
    score_ingame_discover,
)


def _sample_cards_db() -> dict[str, dict]:
    return {
        # Heroes & Hero Powers
        "HERO_08": {"id": "HERO_08", "name": "吉安娜", "type": "HERO", "cardClass": "MAGE", "cost": 0},
        "HERO_08bp": {"id": "HERO_08bp", "name": "火焰冲击", "type": "HERO_POWER", "cardClass": "MAGE", "cost": 2, "text": "造成1点伤害。"},
        "HERO_11": {"id": "HERO_11", "name": "巫妖王", "type": "HERO", "cardClass": "DEATHKNIGHT", "cost": 0},
        "HERO_11bp": {"id": "HERO_11bp", "name": "食尸鬼冲锋", "type": "HERO_POWER", "cardClass": "DEATHKNIGHT", "cost": 2, "text": "召唤一个1/1并具有冲锋的食尸鬼。"},
        "HERO_09": {"id": "HERO_09", "name": "安度因", "type": "HERO", "cardClass": "PRIEST", "cost": 0},
        "HERO_09bp": {"id": "HERO_09bp", "name": "次级治疗术", "type": "HERO_POWER", "cardClass": "PRIEST", "cost": 2, "text": "恢复2点生命值。"},
        # Secrets
        "CORE_EX1_287": {"id": "CORE_EX1_287", "name": "法术反制", "type": "SPELL", "cardClass": "MAGE", "cost": 3, "set": "CORE", "collectible": True, "mechanics": ["SECRET"]},
        "CORE_LOOT_101": {"id": "CORE_LOOT_101", "name": "爆炸符文", "type": "SPELL", "cardClass": "MAGE", "cost": 3, "set": "CORE", "collectible": True, "mechanics": ["SECRET"]},
        "CORE_EX1_289": {"id": "CORE_EX1_289", "name": "寒冰护体", "type": "SPELL", "cardClass": "MAGE", "cost": 3, "set": "CORE", "collectible": True, "mechanics": ["SECRET"]},
        "CORE_BAR_812": {"id": "CORE_BAR_812", "name": "绿洲盟军", "type": "SPELL", "cardClass": "MAGE", "cost": 3, "set": "CORE", "collectible": True, "mechanics": ["SECRET"]},
        "CORE_MAW_006": {"id": "CORE_MAW_006", "name": "异议", "type": "SPELL", "cardClass": "MAGE", "cost": 3, "set": "CORE", "collectible": True, "mechanics": ["SECRET"]},
        # Minions & Spells
        "GAME_005": {"id": "GAME_005", "name": "幸运币", "type": "SPELL", "cardClass": "NEUTRAL", "cost": 0},
        "CS2_029": {"id": "CS2_029", "name": "火球术", "type": "SPELL", "cardClass": "MAGE", "cost": 4, "spellSchool": "FIRE", "text": "造成6点伤害。", "collectible": True},
        "CS2_032": {"id": "CS2_032", "name": "烈焰风暴", "type": "SPELL", "cardClass": "MAGE", "cost": 7, "spellSchool": "FIRE", "text": "对所有敌方随从造成5点伤害。", "collectible": True},
        "CS2_024": {"id": "CS2_024", "name": "寒冰箭", "type": "SPELL", "cardClass": "MAGE", "cost": 2, "spellSchool": "FROST", "text": "造成3点伤害，并使其冻结。", "collectible": True},
        "CS2_023": {"id": "CS2_023", "name": "奥术智慧", "type": "SPELL", "cardClass": "MAGE", "cost": 3, "spellSchool": "ARCANE", "text": "抽两张牌。", "collectible": True},
        "CS2_182": {"id": "CS2_182", "name": "冰风雪人", "type": "MINION", "cardClass": "NEUTRAL", "cost": 4, "attack": 4, "health": 5, "collectible": True},
        "CS2_172": {"id": "CS2_172", "name": "血沼迅猛龙", "type": "MINION", "cardClass": "NEUTRAL", "cost": 2, "attack": 3, "health": 2, "race": "BEAST", "collectible": True},
        "FRAGILE_21": {"id": "FRAGILE_21", "name": "脆皮斥候", "type": "MINION", "cardClass": "NEUTRAL", "cost": 2, "attack": 3, "health": 1, "collectible": True},
        "ELEM_1": {"id": "ELEM_1", "name": "烈焰元素", "type": "MINION", "cardClass": "MAGE", "cost": 1, "attack": 1, "health": 2, "race": "ELEMENTAL", "collectible": True},
        "ELEM_2": {"id": "ELEM_2", "name": "页岩蛛", "type": "MINION", "cardClass": "NEUTRAL", "cost": 2, "attack": 3, "health": 2, "race": "ELEMENTAL", "text": "战吼：如果你在上个回合使用过元素牌，抽一张牌。", "collectible": True},
        "DK_AOE": {"id": "DK_AOE", "name": "邪爆", "type": "SPELL", "cardClass": "DEATHKNIGHT", "cost": 5, "rarity": "RARE", "text": "消耗一具尸体，对所有随从造成1点伤害。", "collectible": True},
        "DK_REM": {"id": "DK_REM", "name": "绝望线缕", "type": "SPELL", "cardClass": "DEATHKNIGHT", "cost": 2, "rarity": "RARE", "text": "使所有随从获得“亡语：对所有随从造成1点伤害”。", "collectible": True},
        "DK_LEG": {"id": "DK_LEG", "name": "无头骑士", "type": "HERO", "cardClass": "DEATHKNIGHT", "cost": 6, "rarity": "LEGENDARY", "text": "战吼：消灭一个敌方随从。", "collectible": True},
    }


def _feed_lines(lines: list[str], state: LogState, engine: DeckTrackerEngine) -> None:
    for ln in lines:
        evt = log_op.parse_line(ln)
        if evt is not None:
            update_state(state, evt)
            engine.feed(evt, state)


def test_power_log_parser_extensions() -> None:
    s = LogState()
    raw_lines = [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintGame() - GameType=GT_ARENA",
        "D 12:00:00.0000004 GameState.DebugPrintGame() - FormatType=FT_WILD",
        "D 12:00:00.0000005 GameState.DebugPrintGame() - ScenarioID=2",
        "D 12:00:00.0000006 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=10 CardID=CS2_029",
        "D 12:00:00.0000007 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -     HIDE_ENTITY - Entity=[entityName=火球术 id=10 zone=HAND zonePos=1 cardId=CS2_029 player=2] tag=ZONE value=DECK",
    ]
    for ln in raw_lines:
        evt = log_op.parse_line(ln)
        assert evt is not None
        update_state(s, evt)

    assert s.game_type == "GT_ARENA"
    assert s.format_type == "FT_WILD"
    assert s.scenario_id == 2
    assert s.entity_dict["10"].query_tag("ZONE") == "DECK"

    blk = log_op.parse_line(
        "D 12:00:01.0000001 GameState.DebugPrintPower() - BLOCK_START BlockType=ATTACK "
        "Entity=[entityName=冰风雪人 id=20 zone=PLAY zonePos=1 cardId=CS2_182 player=1] "
        "EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 "
        "Target=[entityName=吉安娜 id=4 zone=PLAY zonePos=0 cardId=HERO_08 player=2] SubOption=-1 "
    )
    assert blk is not None
    assert blk.info_dict["block_type"] == "ATTACK"
    assert blk.info_dict["entity_id"] == "20"
    assert blk.info_dict["target_id"] == "4"


def test_deck_tracker_player_deck_odds_highlander_and_opponent_hand() -> None:
    db = _sample_cards_db()
    completed: list[dict] = []
    state = LogState()
    engine = DeckTrackerEngine(cards_by_id=db, on_match_complete=completed.append)
    engine.set_initial_deck(
        ["CS2_029", "CS2_024", "CS2_182", "CS2_172"],
        deck_name="测试宇宙法",
        deck_code="AAEC_TEST",
    )

    lines = [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -         tag=STEP value=BEGIN_FIRST",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -         tag=FIRST_PLAYER value=1",
        "D 12:00:00.0000006 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000007 GameState.DebugPrintPower() -         tag=RESOURCES value=4",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -         tag=RESOURCES_USED value=0",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000010 GameState.DebugPrintGame() - GameType=GT_RANKED",
        "D 12:00:00.0000011 GameState.DebugPrintGame() - FormatType=FT_STANDARD",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=4 CardID=HERO_08",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000015 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000016 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=5 CardID=HERO_11",
        "D 12:00:00.0000017 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000018 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000019 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # My known card in hand establishes my_player_id=1
        "D 12:00:00.0000020 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=10 CardID=CS2_029",
        "D 12:00:00.0000021 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000022 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000023 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000024 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=1",
        # Opponent mulligan kept card + Coin
        "D 12:00:00.0000025 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=20 CardID=",
        "D 12:00:00.0000026 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000027 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000028 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=1",
        "D 12:00:00.0000029 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=BEGIN_MULLIGAN ",
        "D 12:00:00.0000030 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=21 CardID=GAME_005",
        "D 12:00:00.0000031 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000032 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000033 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000034 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=2",
        "D 12:00:00.0000035 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=NUM_TURNS_IN_PLAY value=1 ",
        "D 12:00:00.0000036 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION ",
    ]
    # Re-bind initial deck after CREATE_GAME flushed state
    _feed_lines(lines[:1], state, engine)
    engine.set_initial_deck(
        ["CS2_029", "CS2_024", "CS2_182", "CS2_172"],
        deck_name="测试宇宙法",
        deck_code="AAEC_TEST",
    )
    _feed_lines(lines[1:], state, engine)

    snap = engine.snapshot(state)
    assert snap["in_game"] is True
    assert snap["player"]["hero_class"] == "MAGE"
    assert snap["opponent"]["hero_class"] == "DEATHKNIGHT"
    assert snap["player"]["odds"]["highlander_active"] is True
    assert snap["player"]["deck_size"] == 3  # CS2_029 drawn into hand -> 3 left
    assert snap["player"]["odds"]["draw_1_pct"] == pytest.approx(33.3, abs=0.2)

    hand_slots = snap["opponent"]["hand_slots"]
    assert len(hand_slots) == 2
    assert hand_slots[0]["mulligan_kept"] is True
    assert hand_slots[0]["short_label"] == "T1·留"
    assert hand_slots[1]["is_coin"] is True
    assert hand_slots[1]["short_label"] == "币"

    # Shuffle a duplicate CS2_182 into my deck -> Highlander breaks!
    dup_lines = [
        "D 12:00:01.0000001 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=99 CardID=CS2_182",
        "D 12:00:01.0000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:01.0000003 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:01.0000004 GameState.DebugPrintPower() -         tag=CREATOR value=10",
        "D 12:00:01.0000005 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
    ]
    _feed_lines(dup_lines, state, engine)
    snap2 = engine.snapshot(state)
    assert snap2["player"]["odds"]["highlander_active"] is False
    assert "冰风雪人" in snap2["player"]["odds"]["duplicate_names"]

    # End game -> on_match_complete fires once
    _feed_lines(
        [
            "D 12:00:05.0000001 GameState.DebugPrintPower() -     TAG_CHANGE Entity=2 tag=PLAYSTATE value=WON ",
            "D 12:00:05.0000002 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STATE value=COMPLETE ",
        ],
        state,
        engine,
    )
    assert len(completed) == 1
    assert completed[0]["result"] == "WON"
    assert completed[0]["going_first"] is True
    assert completed[0]["my_class"] == "MAGE"
    assert completed[0]["oppo_class"] == "DEATHKNIGHT"


def test_secret_elimination_and_conservative_trigger_guard() -> None:
    db = _sample_cards_db()
    watcher = SecretWatcher(db)

    state = LogState()
    lines = [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000006 GameState.DebugPrintGame() - FormatType=FT_STANDARD",
        "D 12:00:00.0000007 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=10 CardID=CS2_024",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
    ]
    for ln in lines:
        evt = log_op.parse_line(ln)
        if evt is not None:
            update_state(state, evt)

    # Opponent has 1 Mage secret in play
    watcher.on_secret_entered("50", "MAGE", state)
    s0 = watcher.snapshot()
    assert s0["active_count"] == 1
    by_id0 = {c["card_id"]: c for c in s0["merged_candidates"]}
    assert "CORE_EX1_287" in by_id0 and not by_id0["CORE_EX1_287"]["eliminated"]
    assert "CORE_LOOT_101" in by_id0 and not by_id0["CORE_LOOT_101"]["eliminated"]

    # We cast a spell (ID=10) and secret does NOT trigger -> Counterspell eliminated, Explosive Runes still alive!
    watcher.on_block_start({"block_type": "PLAY", "entity_id": "10", "target_id": None}, state)
    watcher.on_block_end(state)
    s1 = watcher.snapshot()
    by_id1 = {c["card_id"]: c for c in s1["merged_candidates"]}
    assert by_id1["CORE_EX1_287"]["eliminated"] is True
    assert "法术" in by_id1["CORE_EX1_287"]["reason"]
    assert by_id1["CORE_LOOT_101"]["eliminated"] is False

    # Now add a second secret (51), cast a minion, and have secret 50 trigger inside the window:
    # 1) Uniqueness rule: 51 coexisted with 50 (CORE_LOOT_101), so 51 cannot also be CORE_LOOT_101.
    # 2) Conservative trigger guard: OTHER minion-triggered secrets (CORE_MAW_006 Objection!) must NOT be eliminated on 51!
    watcher.on_secret_entered("51", "MAGE", state)
    evt_m = log_op.parse_line("D 12:00:01.0000001 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=11 CardID=CS2_182")
    update_state(state, evt_m)
    state.entity_dict["11"].set_tag("CONTROLLER", "1")
    state.entity_dict["11"].set_tag("CARDTYPE", "MINION")
    watcher.on_block_start({"block_type": "PLAY", "entity_id": "11", "target_id": None}, state)
    watcher.on_secret_left("50", "CORE_LOOT_101")
    watcher.on_block_end(state)
    s2 = watcher.snapshot()
    assert s2["active_count"] == 1
    by_id2 = {c["card_id"]: c for c in s2["merged_candidates"]}
    assert by_id2["CORE_LOOT_101"]["eliminated"] is True
    assert by_id2["CORE_MAW_006"]["eliminated"] is False


def test_arena_ingame_discover_mulligan_threats_and_synergies() -> None:
    db = _sample_cards_db()
    fs_snap = ArenaStatsSnapshot(
        fetched_at=time.time(),
        source="test",
        all_cards={
            "CS2_032": CardArenaStat("CS2_032", 56.0, 58.2, 57.0, 40.0, 1.2, 2000, pick_rate=68.0),
            "CS2_023": CardArenaStat("CS2_023", 52.0, 53.5, 51.0, 35.0, 1.1, 1800, pick_rate=44.0),
            "CS2_182": CardArenaStat("CS2_182", 47.0, 46.5, 45.0, 20.0, 1.0, 1500, pick_rate=18.0),
            "DK_AOE": CardArenaStat("DK_AOE", 58.0, 61.0, 59.0, 55.0, 1.3, 2500, pick_rate=64.0, high_win_pick_rate=72.0),
            "DK_REM": CardArenaStat("DK_REM", 56.0, 58.5, 57.0, 48.0, 1.2, 2100, pick_rate=52.0, high_win_pick_rate=58.0),
        },
        per_class={
            "MAGE": {
                "CS2_032": CardArenaStat("CS2_032", 56.0, 58.2, 57.0, 40.0, 1.2, 2000, pick_rate=68.0),
                "CS2_023": CardArenaStat("CS2_023", 52.0, 53.5, 51.0, 35.0, 1.1, 1800, pick_rate=44.0),
                "CS2_182": CardArenaStat("CS2_182", 47.0, 46.5, 45.0, 20.0, 1.0, 1500, pick_rate=18.0),
            },
            "DEATHKNIGHT": {
                "DK_AOE": CardArenaStat("DK_AOE", 58.0, 61.0, 59.0, 55.0, 1.3, 2500, pick_rate=64.0, high_win_pick_rate=72.0),
                "DK_REM": CardArenaStat("DK_REM", 56.0, 58.5, 57.0, 48.0, 1.2, 2100, pick_rate=52.0, high_win_pick_rate=58.0),
            },
        },
        class_tiers={},
        legendary_packages={},
        pool_card_ids=frozenset({"CS2_032", "CS2_023", "CS2_182", "DK_AOE", "DK_REM"}),
        pool_median_drawn_wr=51.0,
        pool_sigma_drawn_wr=4.2,
        meta_period_id=None,
        selected_params=(),
    )

    # 1. Discover scoring + GameStateFacts
    disc = score_ingame_discover(
        offered_card_ids=["CS2_032", "CS2_023", "CS2_182"],
        hero_class="MAGE",
        deck_card_ids=["ELEM_1", "CS2_024"],
        game_facts={"available_mana": 4, "hand_count": 9, "max_hand_size": 10, "friendly_minions": 7, "max_board_size": 7},
        is_arena=True,
        firestone_snapshot=fs_snap,
        hsreplay_snapshot=None,
        cards_by_id=db,
    )
    assert disc["active"] is True
    assert disc["cards"][0]["chosen"] is True  # Flamestrike highest score
    # Arcane Intellect at 9 cards triggers overdraw warning!
    draw_labels = [t["label"] for t in disc["cards"][1]["fact_tags"]]
    assert any("爆牌" in x for x in draw_labels)
    # Chillwind Yeti on 7-minion board triggers full board warning!
    yeti_labels = [t["label"] for t in disc["cards"][2]["fact_tags"]]
    assert any("满场" in x for x in yeti_labels)

    # 2. Deck-Aware Mulligan + Hero Power Threat
    threat_dk = classify_hero_power_threat("HERO_11bp", db)
    assert threat_dk["kind"] == "CHARGE_TOKEN"
    threat_priest = classify_hero_power_threat("HERO_09bp", db)
    assert threat_priest["kind"] == "NONE"

    mull = advise_deck_mulligan(
        opening_card_ids=["CS2_172", "FRAGILE_21", "CS2_032"],
        going_first=True,
        deck_card_ids=["CS2_172", "FRAGILE_21"] + ["CS2_182"] * 28,
        hero_class="MAGE",
        oppo_hero_power_card_id="HERO_11bp",
        stats_snapshot=fs_snap,
        cards_by_id=db,
    )
    assert mull["cards"][0]["verdict"] == "KEEP"       # Scarce solid 2-drop -> 必留
    assert mull["cards"][1]["verdict"] == "LEAN_TOSS"  # 3/1 fragile vs DK ghoul -> 建议换
    assert mull["cards"][2]["verdict"] == "TOSS"       # 7-mana spell -> 换掉

    # 3. Arena next-turn high-threat watch
    threats = predict_arena_next_turn_threats(
        oppo_class="DEATHKNIGHT",
        oppo_next_mana=5,
        firestone_snapshot=fs_snap,
        cards_by_id=db,
    )
    assert len(threats) == 2
    assert threats[0]["card_id"] == "DK_AOE"
    assert threats[0]["threat_tag"] == "AOE清场"

    # 4. Draft synergy explanation
    syns = explain_draft_synergies("ELEM_2", ["ELEM_1", "CS2_182"], db)
    assert len(syns) == 1
    assert syns[0]["card_id"] == "ELEM_1"


def test_archetype_predictor_and_stats_store(tmp_path: Path) -> None:
    db = _sample_cards_db()
    pred = OpponentArchetypePredictor(db.get)
    pred._loaded_local = True
    pred._ingest_entries([
        {
            "name": "元素法",
            "class": "MAGE",
            "card_set": frozenset({"ELEM_1", "ELEM_2", "CS2_029", "CS2_024"}),
            "games": 800,
            "winrate": 56.5,
            "decklist": "AAEC_ELEM",
            "source": "builtin",
        },
        {
            "name": "大法术法",
            "class": "MAGE",
            "card_set": frozenset({"CS2_032", "CS2_023", "CS2_182"}),
            "games": 500,
            "winrate": 52.0,
            "decklist": "AAEC_BIG",
            "source": "builtin",
        },
    ])
    res = pred.predict("MAGE", ["ELEM_1", "ELEM_2", "CS2_029"], allow_remote_warm=False)
    assert res is not None
    assert res["name"] == "元素法"
    assert res["confidence_pct"] >= 60

    # SQLite WAL Stats Store
    store = TrackerStatsStore(tmp_path / "tracker_stats.sqlite3")
    assert store.record_match({
        "match_key": "s1:1",
        "game_mode": "constructed",
        "format_type": "FT_STANDARD",
        "my_class": "DEATHKNIGHT",
        "oppo_class": "MAGE",
        "deck_name": "宇宙星舰死骑",
        "result": "WON",
        "going_first": True,
        "turns": 8,
    })
    assert store.record_match({
        "match_key": "s1:2",
        "game_mode": "constructed",
        "format_type": "FT_STANDARD",
        "my_class": "DEATHKNIGHT",
        "oppo_class": "MAGE",
        "deck_name": "宇宙星舰死骑",
        "result": "LOST",
        "going_first": False,
        "turns": 10,
    })
    assert store.upsert_arena_run({
        "draft_deck_id": "99001",
        "hero_class": "MAGE",
        "wins": 11,
        "losses": 3,
        "avg_score": 68.4,
        "drafted_cards": ["CS2_029", "CS2_032"],
        "mana_curve": {"4": 1, "7+": 1},
    })

    dash = store.dashboard_snapshot()
    assert dash["kpis"]["total_matches"] == 2
    assert dash["kpis"]["constructed_win_rate"] == 50.0
    assert dash["kpis"]["going_first_win_rate"] == 100.0
    assert dash["kpis"]["going_second_win_rate"] == 0.0
    assert dash["kpis"]["arena_best_wins"] == 11
    assert len(dash["matrix_rows"]) == 1
    assert dash["matrix_rows"][0]["vs"]["MAGE"]["win_rate"] == 50.0
    assert len(dash["arena_runs"]) == 1

    cleared = store.clear_history()
    assert cleared["deleted_matches"] == 2
    assert cleared["deleted_runs"] == 1


def test_counters_corpses_elemental_and_turn_timer() -> None:
    db = _sample_cards_db()
    ctr = MatchCountersTracker(db.get)
    state = LogState()
    for ln in [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -         tag=NUM_TURNS_IN_PLAY value=5",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000006 GameState.DebugPrintPower() -         tag=CORPSES value=14",
        "D 12:00:00.0000007 GameState.DebugPrintPower() -         tag=CORPSES_SPENT_ABOVE_CORPSE_COUNTER value=5",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=10 CardID=ELEM_1",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
    ]:
        evt = log_op.parse_line(ln)
        if evt is not None:
            update_state(state, evt)

    ctr.on_card_played("10", True, state, my_hero_class="DEATHKNIGHT")
    ctr.on_turn_start(True, 5, now_mono=100.0)
    timer = ctr.turn_timer_snapshot(state, now_mono=165.0)
    assert timer["limit_sec"] == 75
    assert timer["remaining_sec"] == 10
    assert timer["rope_warning"] is True

    items = {c["key"]: c for c in ctr.counters_snapshot(state, my_hero_class="DEATHKNIGHT", deck_card_ids=["ELEM_1"] * 4)}
    assert items["corpses"]["value"] == "9/14"
    assert "✓" in items["elemental"]["value"]

    # Also verify live Blizzard tag `CORPSES_SPENT_THIS_GAME` takes effect when > ABOVE_CORPSE_COUNTER
    state.entity_dict["2"].set_tag("CORPSES_SPENT_THIS_GAME", "8")
    items2 = {c["key"]: c for c in ctr.counters_snapshot(state, my_hero_class="DEATHKNIGHT", deck_card_ids=["ELEM_1"] * 4)}
    assert items2["corpses"]["value"] == "6/14"


def test_cosmetic_coin_mulligan_and_opponent_delayed_show_entity_spell() -> None:
    """Regression test for live ranked bugs:
    1) Cosmetic coins (`TTN_COIN2` / `COIN_CARD=1`) must be excluded from 4-card mulligan advisor
       and tagged as `币` in opponent hand.
    2) Opponent `BLOCK_START BlockType=PLAY` arriving with empty `cardId` before `SHOW_ENTITY`
       must still count toward `graveyard.oppo_spells_total` and `oppo_spell_schools`.
    """
    db = _sample_cards_db()
    mulligan_seen: list[list[str]] = []

    def _fake_mulligan(**kwargs):
        mulligan_seen.append(list(kwargs["opening_card_ids"]))
        return {
            "active": True,
            "cards": [
                {"slot": i, "card_id": cid, "name_zh": cid, "verdict": "KEEP", "verdict_zh": "留", "tone": "emerald", "reason": "ok"}
                for i, cid in enumerate(kwargs["opening_card_ids"])
            ],
        }

    state = LogState()
    engine = DeckTrackerEngine(cards_by_id=db, arena_mulligan_fn=_fake_mulligan)

    lines = [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -         tag=STEP value=BEGIN_FIRST",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -         tag=FIRST_PLAYER value=1",
        "D 12:00:00.0000006 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000007 GameState.DebugPrintGame() - GameType=GT_RANKED",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=4 CardID=HERO_08",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000011 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=5 CardID=HERO_11",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000015 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # My 4 opening cards (Player 2 going second) + Cosmetic Coin TTN_COIN2 with COIN_CARD=1
        "D 12:00:00.0000016 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=41 CardID=CS2_172",
        "D 12:00:00.0000017 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000018 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000019 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000020 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=1",
        "D 12:00:00.0000021 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=42 CardID=CS2_182",
        "D 12:00:00.0000022 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000023 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000024 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000025 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=2",
        "D 12:00:00.0000026 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=43 CardID=CS2_024",
        "D 12:00:00.0000027 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000028 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000029 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000030 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=3",
        "D 12:00:00.0000031 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=44 CardID=CS2_029",
        "D 12:00:00.0000032 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000033 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000034 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000035 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=4",
        "D 12:00:00.0000036 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=72 CardID=TTN_COIN2",
        "D 12:00:00.0000037 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000038 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000039 GameState.DebugPrintPower() -         tag=COIN_CARD value=1",
        "D 12:00:00.0000040 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000041 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=5",
        # Opponent hidden hand entity (ID=10) + Opponent cosmetic coin (ID=73)
        "D 12:00:00.0000042 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=10 CardID=",
        "D 12:00:00.0000043 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000044 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000045 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=1",
        "D 12:00:00.0000046 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=73 CardID=TTN_COIN2",
        "D 12:00:00.0000047 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000048 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000049 GameState.DebugPrintPower() -         tag=COIN_CARD value=1",
        "D 12:00:00.0000050 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000051 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=2",
        "D 12:00:00.0000052 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=BEGIN_MULLIGAN ",
        "D 12:00:00.0000053 GameState.DebugPrintPower() -     TAG_CHANGE Entity=3 tag=MULLIGAN_STATE value=INPUT ",
    ]
    _feed_lines(lines, state, engine)
    snap_mull = engine.snapshot(state)
    assert snap_mull["mulligan"] is not None
    assert len(snap_mull["mulligan"]["cards"]) == 4
    assert "TTN_COIN2" not in mulligan_seen[-1]
    assert any(slot["is_coin"] and slot["short_label"] == "币" for slot in snap_mull["opponent"]["hand_slots"])

    # Now transition into gameplay and opponent plays hidden spell ID=10 (BLOCK_START before SHOW_ENTITY!)
    play_lines = [
        "D 12:00:01.0000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=3 tag=MULLIGAN_STATE value=DONE ",
        "D 12:00:01.0000001 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=NUM_TURNS_IN_PLAY value=1 ",
        "D 12:00:01.0000002 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION ",
        "D 12:00:02.0000001 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=10 zone=HAND zonePos=1 cardId= player=1] EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1 ",
        "D 12:00:02.0000002 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=10 zone=HAND zonePos=1 cardId= player=1] CardID=CS2_029",
        "D 12:00:02.0000003 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:02.0000004 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:02.0000005 GameState.DebugPrintPower() - BLOCK_END",
    ]
    _feed_lines(play_lines, state, engine)
    snap_play = engine.snapshot(state)
    assert snap_play["mulligan"] is None
    assert snap_play["graveyard"]["oppo_spells_total"] == 1
    assert "火焰" in snap_play["graveyard"]["oppo_spell_schools"]


def test_phase2_lethal_calculator_taunts_rush_weapons_and_bypass() -> None:
    db = _sample_cards_db()
    db.update({
        "SP_MINION": {"id": "SP_MINION", "name": "血法师萨尔诺斯", "type": "MINION", "cardClass": "NEUTRAL", "cost": 2, "attack": 1, "health": 1, "mechanics": ["DEATHRATTLE"], "text": "法术伤害+1。亡语：抽一张牌。"},
        "RUSH_3": {"id": "RUSH_3", "name": "焦躁的木乃伊", "type": "MINION", "cardClass": "WARRIOR", "cost": 4, "attack": 3, "health": 2, "mechanics": ["RUSH"]},
        "TAUNT_DS": {"id": "TAUNT_DS", "name": "吵吵模组", "type": "MINION", "cardClass": "PALADIN", "cost": 4, "attack": 2, "health": 3, "mechanics": ["TAUNT", "DIVINE_SHIELD"]},
        "WEAP_3": {"id": "WEAP_3", "name": "炽炎战斧", "type": "WEAPON", "cardClass": "WARRIOR", "cost": 2, "attack": 3, "durability": 2},
        "WEAP_5": {"id": "WEAP_5", "name": "奥金斧", "type": "WEAPON", "cardClass": "WARRIOR", "cost": 5, "attack": 5, "durability": 2},
        "DOOM_W": {"id": "DOOM_W", "name": "毁灭之锤", "type": "WEAPON", "cardClass": "SHAMAN", "cost": 5, "attack": 2, "durability": 8, "mechanics": ["WINDFURY"]},
        "ROCK_3": {"id": "ROCK_3", "name": "石化武器", "type": "SPELL", "cardClass": "SHAMAN", "cost": 2, "text": "在本回合中，使你的英雄获得+3攻击力。"},
    })

    state = LogState()
    for ln in [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -         tag=NUM_TURNS_IN_PLAY value=11",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000006 GameState.DebugPrintPower() -         tag=RESOURCES value=7",
        "D 12:00:00.0000007 GameState.DebugPrintPower() -         tag=RESOURCES_USED value=0",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        # My Mage Hero + Fireblast Hero Power
        "D 12:00:00.0000009 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=4 CardID=HERO_08",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000011 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -         tag=HEALTH value=30",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=5 CardID=HERO_08bp",
        "D 12:00:00.0000015 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000016 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO_POWER",
        "D 12:00:00.0000017 GameState.DebugPrintPower() -         tag=COST value=2",
        "D 12:00:00.0000018 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # Enemy Hero at 16 HP + 4 Armor = 20 effective HP
        "D 12:00:00.0000019 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=6 CardID=HERO_11",
        "D 12:00:00.0000020 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000021 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000022 GameState.DebugPrintPower() -         tag=HEALTH value=30",
        "D 12:00:00.0000023 GameState.DebugPrintPower() -         tag=DAMAGE value=14",
        "D 12:00:00.0000024 GameState.DebugPrintPower() -         tag=ARMOR value=4",
        "D 12:00:00.0000025 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # My board: Thalnos (1/1 ready, Spell Damage +1), 8/5 ready minion, and 3/2 Rush just-played minion
        "D 12:00:00.0000026 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=11 CardID=SP_MINION",
        "D 12:00:00.0000027 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000028 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000029 GameState.DebugPrintPower() -         tag=ATK value=1",
        "D 12:00:00.0000030 GameState.DebugPrintPower() -         tag=HEALTH value=1",
        "D 12:00:00.0000031 GameState.DebugPrintPower() -         tag=SPELLPOWER value=1",
        "D 12:00:00.0000032 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000033 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=12 CardID=CS2_182",
        "D 12:00:00.0000034 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000035 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000036 GameState.DebugPrintPower() -         tag=ATK value=8",
        "D 12:00:00.0000037 GameState.DebugPrintPower() -         tag=HEALTH value=5",
        "D 12:00:00.0000038 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000039 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=13 CardID=RUSH_3",
        "D 12:00:00.0000040 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000041 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000042 GameState.DebugPrintPower() -         tag=ATK value=3",
        "D 12:00:00.0000043 GameState.DebugPrintPower() -         tag=HEALTH value=2",
        "D 12:00:00.0000044 GameState.DebugPrintPower() -         tag=RUSH value=1",
        "D 12:00:00.0000045 GameState.DebugPrintPower() -         tag=JUST_PLAYED value=1",
        "D 12:00:00.0000046 GameState.DebugPrintPower() -         tag=EXHAUSTED value=1",
        "D 12:00:00.0000047 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # Enemy Taunt with Divine Shield (2/3): Rush pops shield, 1/1 isn't enough so Rush(3) kills after 1/1 pops shield!
        "D 12:00:00.0000048 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=20 CardID=TAUNT_DS",
        "D 12:00:00.0000049 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000050 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000051 GameState.DebugPrintPower() -         tag=ATK value=2",
        "D 12:00:00.0000052 GameState.DebugPrintPower() -         tag=HEALTH value=3",
        "D 12:00:00.0000053 GameState.DebugPrintPower() -         tag=TAUNT value=1",
        "D 12:00:00.0000054 GameState.DebugPrintPower() -         tag=DIVINE_SHIELD value=1",
        "D 12:00:00.0000055 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # My hand: Coin + Frostbolt (2 mana, 3+1=4 dmg) + Fireball (4 mana, 6+1=7 dmg) -> establishes my_player_id=1
        "D 12:00:00.0000056 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=30 CardID=TTN_COIN2",
        "D 12:00:00.0000057 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000058 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000059 GameState.DebugPrintPower() -         tag=COIN_CARD value=1",
        "D 12:00:00.0000060 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000061 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=31 CardID=CS2_024",
        "D 12:00:00.0000062 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000063 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000064 GameState.DebugPrintPower() -         tag=COST value=2",
        "D 12:00:00.0000065 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000066 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=32 CardID=CS2_029",
        "D 12:00:00.0000067 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000068 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000069 GameState.DebugPrintPower() -         tag=COST value=4",
        "D 12:00:00.0000070 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
    ]:
        evt = log_op.parse_line(ln)
        if evt is not None:
            update_state(state, evt)

    res = evaluate_board_and_lethal(state, db.get)
    # 7 mana + Coin = 8 mana: Frostbolt (2) + Fireball (4) + Hero Power (2) = 8 mana!
    # Rush (3) pops Divine Shield on 2/3 Taunt -> 1/1 isn't 3, so 1/1 + Fireblast(1)? Wait: Rush(3) pops shield,
    # leaving 3 HP Taunt -> Frostbolt(4) or 8/5? No: Fireblast(1) + 1/1 = 2 < 3, so sacrificing Frostbolt(4) leaves
    # 1/1(1) + 8/5(8) + Fireball(7) + Fireblast(1) = 17, OR Rush(3) kills 3HP after 1/1 pops shield?
    # Wait: Rush acts first (pops shield), then 8/5 clears 3HP OR Frostbolt(4) clears 3HP -> 1/1(1) + 8/5(8) + Fireball(7) + Fireblast(1) = 17!
    # When Divine Shield is already popped (DIVINE_SHIELD=0), Rush(3) solos the 3HP Taunt:
    # At 20 HP, shortest lethal uses just Frostbolt(4) + Fireball(7) + Board(9) = 20 (6 mana, saves Coin + Hero Power)!
    # At 21 HP, solver automatically adds Coin + Fireblast(1) = 21 (8 mana) for exact lethal!
    state.entity_dict["20"].set_tag("DIVINE_SHIELD", "0")
    res_lethal_20 = evaluate_board_and_lethal(state, db.get)
    assert res_lethal_20["is_lethal"] is True
    assert res_lethal_20["max_total_damage"] == 20

    state.entity_dict["6"].set_tag("ARMOR", "5")  # 16 HP + 5 Armor = 21 effective HP
    res_lethal = evaluate_board_and_lethal(state, db.get)
    assert res_lethal["is_lethal"] is True
    assert res_lethal["max_total_damage"] == 21
    assert len(res_lethal["steps"]) >= 3

    # Enemy Immune blocks lethal completely
    state.entity_dict["6"].set_tag("IMMUNE", "1")
    res_imm = evaluate_board_and_lethal(state, db.get)
    assert res_imm["is_lethal"] is False
    state.entity_dict["6"].set_tag("IMMUNE", "0")

    # Adversarial check: Bypass-Taunt optimality (small 1/1 on board + 12 HP giant Taunt + Fireball(7) -> should deal 7+4+1=12 burn face, NOT waste burn into 12 HP Taunt!)
    state.entity_dict["12"].set_tag("ZONE", "GRAVEYARD")
    state.entity_dict["13"].set_tag("ZONE", "GRAVEYARD")
    state.entity_dict["20"].set_tag("HEALTH", "15")
    res_bypass = evaluate_board_and_lethal(state, db.get)
    assert res_bypass["max_total_damage"] == 12  # Frostbolt(4) + Fireball(7) + Fireblast(1) straight over the 15-HP Taunt!

    # Adversarial check: 2 weapons in hand do NOT stack, while Doomhammer + Rockbiter DOES multiply (2+3)*2 = 10!
    state.entity_dict["20"].set_tag("ZONE", "GRAVEYARD")
    state.entity_dict["11"].set_tag("ZONE", "GRAVEYARD")
    state.entity_dict["31"].update_card_id("WEAP_3")
    state.entity_dict["31"].set_tag("CARDTYPE", "WEAPON")
    state.entity_dict["31"].set_tag("ATK", "3")
    state.entity_dict["32"].update_card_id("WEAP_5")
    state.entity_dict["32"].set_tag("CARDTYPE", "WEAPON")
    state.entity_dict["32"].set_tag("ATK", "5")
    state.entity_dict["32"].set_tag("COST", "5")
    state.entity_dict["5"].set_tag("EXHAUSTED", "1")
    res_two_weap = evaluate_board_and_lethal(state, db.get)
    assert res_two_weap["max_total_damage"] == 5  # Only best weapon (5), never 3+5=8!

    state.entity_dict["31"].update_card_id("ROCK_3")
    state.entity_dict["31"].set_tag("CARDTYPE", "SPELL")
    state.entity_dict["31"].set_tag("COST", "2")
    state.entity_dict["32"].update_card_id("DOOM_W")
    state.entity_dict["32"].set_tag("CARDTYPE", "WEAPON")
    state.entity_dict["32"].set_tag("ATK", "2")
    state.entity_dict["32"].set_tag("HEALTH", "8")
    state.entity_dict["32"].set_tag("COST", "5")
    res_doom = evaluate_board_and_lethal(state, db.get)
    assert res_doom["max_total_damage"] == 10  # (2 + 3) * 2 = 10!


def test_phase2_graveyard_resurrect_pct_burned_and_discarded_isolation() -> None:
    db = _sample_cards_db()
    state = LogState()
    engine = DeckTrackerEngine(cards_by_id=db)

    lines = [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -         tag=NUM_TURNS_IN_PLAY value=5",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000006 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000007 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=4 CardID=HERO_08",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000011 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=5 CardID=HERO_11",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # Known card in my hand to establish my_player_id=1 (ID=10, Fireball -> will be DISCARDED!)
        "D 12:00:00.0000015 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=10 CardID=CS2_029",
        "D 12:00:00.0000016 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000017 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000018 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        # Card in my hand that will be NORMALLY CAST (ID=11, Frostbolt -> must NOT count as discarded!)
        "D 12:00:00.0000019 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=11 CardID=CS2_024",
        "D 12:00:00.0000020 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000021 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000022 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        # Minion in my deck that will be BURNED (ID=12, Yeti -> must NOT enter Resurrect Pool!)
        "D 12:00:00.0000023 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=12 CardID=",
        "D 12:00:00.0000024 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000025 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        # Two Raptors + One Elemental in PLAY that actually die on board
        "D 12:00:00.0000026 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=21 CardID=CS2_172",
        "D 12:00:00.0000027 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000028 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000029 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000030 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=22 CardID=CS2_172",
        "D 12:00:00.0000031 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000032 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000033 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000034 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=23 CardID=ELEM_1",
        "D 12:00:00.0000035 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000036 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000037 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # 1) Normal cast of Frostbolt (ID=11)
        "D 12:00:01.0000001 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=[entityName=寒冰箭 id=11 zone=HAND zonePos=1 cardId=CS2_024 player=1] EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1 ",
        "D 12:00:01.0000002 GameState.DebugPrintPower() -     TAG_CHANGE Entity=11 tag=ZONE value=PLAY ",
        "D 12:00:01.0000003 GameState.DebugPrintPower() -     TAG_CHANGE Entity=11 tag=ZONE value=GRAVEYARD ",
        "D 12:00:01.0000004 GameState.DebugPrintPower() - BLOCK_END",
        # 2) Discard of Fireball (ID=10: HAND -> GRAVEYARD without PLAY)
        "D 12:00:02.0000001 GameState.DebugPrintPower() -     TAG_CHANGE Entity=10 tag=ZONE value=GRAVEYARD ",
        # 3) Overdraw / Burn of Yeti (ID=12: DECK -> GRAVEYARD via SHOW_ENTITY)
        "D 12:00:03.0000001 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=12 CardID=CS2_182",
        "D 12:00:03.0000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:03.0000003 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:03.0000004 GameState.DebugPrintPower() -         tag=ZONE value=GRAVEYARD",
        # 4) Three board minions die
        "D 12:00:04.0000001 GameState.DebugPrintPower() -     TAG_CHANGE Entity=21 tag=DIED_IN_PLAY value=1 ",
        "D 12:00:04.0000002 GameState.DebugPrintPower() -     TAG_CHANGE Entity=21 tag=ZONE value=GRAVEYARD ",
        "D 12:00:04.0000003 GameState.DebugPrintPower() -     TAG_CHANGE Entity=22 tag=DIED_IN_PLAY value=1 ",
        "D 12:00:04.0000004 GameState.DebugPrintPower() -     TAG_CHANGE Entity=22 tag=ZONE value=GRAVEYARD ",
        "D 12:00:04.0000005 GameState.DebugPrintPower() -     TAG_CHANGE Entity=23 tag=DIED_IN_PLAY value=1 ",
        "D 12:00:04.0000006 GameState.DebugPrintPower() -     TAG_CHANGE Entity=23 tag=ZONE value=GRAVEYARD ",
    ]
    _feed_lines(lines, state, engine)
    gy = engine.snapshot(state)["graveyard"]

    assert gy["my_minion_total"] == 3
    by_cid = {m["card_id"]: m for m in gy["my_minions"]}
    assert "CS2_182" not in by_cid  # Burned minion did NOT pollute Resurrect Pool!
    assert by_cid["CS2_172"]["resurrect_pct"] == pytest.approx(66.7, abs=0.1)
    assert by_cid["ELEM_1"]["resurrect_pct"] == pytest.approx(33.3, abs=0.1)

    assert gy["my_spells_total"] == 1
    assert gy["my_spells"][0]["card_id"] == "CS2_024"

    assert gy["my_loss_total"] == 2
    losses = {(x["card_id"], x["kind"]) for x in gy["my_burned_discarded"]}
    assert losses == {("CS2_182", "burned"), ("CS2_029", "discarded")}


def test_phase2_smart_secrets_bayesian_fifo_witness_and_manual_exclude() -> None:
    db = _sample_cards_db()
    db.update({
        "MAW_014": {"id": "MAW_014", "name": "闭嘴证人", "type": "MINION", "cardClass": "NEUTRAL", "cost": 3, "collectible": True},
        "JAIL_315": {"id": "JAIL_315", "name": "秘法误导", "type": "SPELL", "cardClass": "MAGE", "cost": 3, "set": "ESCAPEFROM_VIOLET_HOLD", "collectible": True, "mechanics": ["SECRET"]},
    })
    watcher = SecretWatcher(db)
    state = LogState()
    for ln in [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000006 GameState.DebugPrintGame() - FormatType=FT_STANDARD",
        "D 12:00:00.0000007 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=10 CardID=CS2_024",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000011 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=15 CardID=MAW_014",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
    ]:
        evt = log_op.parse_line(ln)
        if evt is not None:
            update_state(state, evt)

    # Opponent hangs 2 secrets in order: #1 (ID=50), #2 (ID=51)
    watcher.on_secret_entered("50", "MAGE", state)
    watcher.on_secret_entered("51", "MAGE", state)

    # While Tight-Lipped Witness (ID=15) is in PLAY, casting a spell must NOT eliminate Counterspell!
    watcher.on_block_start({"block_type": "PLAY", "entity_id": "10", "target_id": None}, state)
    watcher.on_block_end(state)
    s_blocked = watcher.snapshot()
    assert not {c["card_id"]: c for c in s_blocked["merged_candidates"]}["CORE_EX1_287"]["eliminated"]

    # Remove Witness; now Secret #2 (played LATER!) triggers Explosive Runes on a minion play:
    # By FIFO play-order & uniqueness rules, Secret #1 CANNOT be Explosive Runes either!
    state.entity_dict["15"].set_tag("ZONE", "GRAVEYARD")
    watcher.on_block_start({"block_type": "PLAY", "entity_id": "15", "target_id": None}, state)
    watcher.on_secret_left("51", "CORE_LOOT_101")
    watcher.on_block_end(state)

    s_after = watcher.snapshot(
        popularity_weights={"CORE_EX1_287": 60.0, "JAIL_315": 25.0, "CORE_EX1_289": 10.0, "CORE_BAR_812": 5.0},
        archetype_cards=["CORE_EX1_287"],
        archetype_confidence=85,
    )
    assert s_after["active_count"] == 1
    cands = s_after["merged_candidates"]
    by_id = {c["card_id"]: c for c in cands}
    assert by_id["CORE_LOOT_101"]["eliminated"] is True
    # Counterspell boosted by both popularity + archetype must rank #1 with highest Bayesian posterior %!
    possible = [c for c in cands if not c["eliminated"]]
    assert possible[0]["card_id"] == "CORE_EX1_287"
    assert possible[0]["prob_pct"] > possible[1]["prob_pct"]
    assert s_after["test_advice"] != ""

    # Manual exclude toggle & reset
    assert watcher.toggle_manual_exclude("CORE_EX1_287") is True
    assert {c["card_id"]: c for c in watcher.snapshot()["merged_candidates"]}["CORE_EX1_287"]["manual_excluded"] is True
    watcher.clear_manual_excludes()
    assert {c["card_id"]: c for c in watcher.snapshot()["merged_candidates"]}["CORE_EX1_287"]["eliminated"] is False


def test_phase2_constructed_discover_lethal_completion_and_tutor_pool() -> None:
    db = _sample_cards_db()
    db["SPELL_TUTOR"] = {
        "id": "SPELL_TUTOR",
        "name": "奥术检索师",
        "type": "MINION",
        "cardClass": "MAGE",
        "cost": 2,
        "attack": 2,
        "health": 2,
        "text": "战吼：抽一张法术牌。",
        "collectible": True,
    }

    disc = score_ingame_discover(
        offered_card_ids=["SPELL_TUTOR", "CS2_029", "CS2_182"],
        hero_class="MAGE",
        deck_card_ids=["CS2_029", "CS2_024", "CS2_182"],
        remaining_deck_counts={"CS2_024": 2, "CS2_032": 1, "CS2_182": 4},
        constructed_card_stats={
            "SPELL_TUTOR": {"winrate": 55.0, "inclusion_rate": 45.0, "games": 1200},
            "CS2_029": {"winrate": 54.0, "inclusion_rate": 40.0, "games": 1100},
            "CS2_182": {"winrate": 46.0, "inclusion_rate": 2.0, "games": 100},
        },
        game_facts={
            "available_mana": 4,
            "hand_count": 5,
            "max_hand_size": 10,
            "friendly_minions": 2,
            "max_board_size": 7,
            "missing_lethal_damage": 6,
            "spell_power": 0,
            "enemy_taunt_count": 0,
        },
        is_arena=False,
        cards_by_id=db,
    )
    assert disc["is_arena"] is False
    # Fireball (6 dmg, 4 mana) completes missing_lethal_damage=6 -> promoted to #1 recommended with `可补齐斩杀`!
    by_cid = {c["card_id"]: c for c in disc["cards"]}
    assert by_cid["CS2_029"]["chosen"] is True
    assert any(t["label"] == "可补齐斩杀" for t in by_cid["CS2_029"]["fact_tags"])
    # Spell Tutor carries exact remaining deck spell pool probabilities (2x Frostbolt 66.7%, 1x Flamestrike 33.3%)!
    tpool = by_cid["SPELL_TUTOR"]["tutor_pool"]
    assert tpool is not None and tpool["total_matches"] == 3
    assert tpool["items"][0]["card_id"] == "CS2_024"
    assert tpool["items"][0]["prob_pct"] == pytest.approx(66.7, abs=0.1)


def test_desktop_tracker_rpc_routes(monkeypatch, tmp_path: Path) -> None:
    import sys

    desktop_dir = str(Path(__file__).resolve().parents[1] / "desktop")
    if desktop_dir not in sys.path:
        sys.path.insert(0, desktop_dir)

    from engine import rpc_server, state as engine_state, tracker as engine_tracker

    monkeypatch.setattr(engine_state, "CONFIG_PATH", tmp_path / "ui_config.json")
    monkeypatch.setattr(engine_tracker, "_SERVICE", None)
    svc = engine_tracker.DeckTrackerService(stats_db_path=tmp_path / "rpc_tracker_stats.sqlite3")
    monkeypatch.setattr(engine_tracker, "_SERVICE", svc)

    try:
        st_payload, st_code = rpc_server.dispatch_request("GET", "/api/tracker/state")
        assert st_code == 200 and st_payload["ok"] is True
        assert st_payload["config"]["enabled"] is False

        cfg_payload, cfg_code = rpc_server.dispatch_request(
            "POST", "/api/tracker/config", body={"opacity": 0.85, "show_secrets": True, "enabled": False}
        )
        assert cfg_code == 200 and cfg_payload["ok"] is True
        assert cfg_payload["config"]["opacity"] == 0.85

        dash_payload, dash_code = rpc_server.dispatch_request("GET", "/api/tracker/dashboard", query={"mode": "all"})
        assert dash_code == 200 and dash_payload["ok"] is True
        assert "kpis" in dash_payload and "matrix_classes" in dash_payload

        rst_payload, rst_code = rpc_server.dispatch_request("POST", "/api/tracker/reset-positions")
        assert rst_code == 200 and rst_payload["config"]["left_offset"] == {"x": 0, "y": 0}

        meta_payload, meta_code = rpc_server.dispatch_request(
            "GET", "/api/tracker/standard-meta-decks", query={"hero_class": "ALL", "sort_by": "games"}
        )
        assert meta_code == 200 and meta_payload["ok"] is True
        assert isinstance(meta_payload["decks"], list)

        prev_payload, prev_code = rpc_server.dispatch_request(
            "POST",
            "/api/training/deck/preview",
            body={"name": "竞技场测试轮次", "hero_class": "MAGE", "card_ids": ["CS2_029", "CS2_029", "CS2_024"]},
        )
        assert prev_code == 200 and prev_payload["ok"] is True
        assert prev_payload["deck"]["total_cards"] == 3
        assert prev_payload["deck"]["unique_cards"] == 2
    finally:
        svc.stop()
        monkeypatch.setattr(engine_tracker, "_SERVICE", None)


def test_player_deck_dredge_waveshaping_and_top_bottom_order() -> None:
    db = _sample_cards_db()
    db.update({
        "DREDGE_1": {
            "id": "DREDGE_1",
            "name": "深海探底仪",
            "type": "SPELL",
            "cardClass": "DRUID",
            "cost": 1,
            "text": "<b>探底</b>。",
            "mechanics": ["DREDGE"],
            "collectible": True,
        },
        "TIME_701": {
            "id": "TIME_701",
            "name": "波涛形塑",
            "type": "SPELL",
            "cardClass": "DRUID",
            "cost": 1,
            "text": "从你的牌库中<b>发现</b>一张牌。将其余选项置于牌库底。",
            "collectible": True,
        },
        "EDR_978": {
            "id": "EDR_978",
            "name": "踏青驼鹿",
            "type": "MINION",
            "cardClass": "DRUID",
            "cost": 6,
            "text": "<b>嘲讽</b>。<b>亡语：</b>将一张踏青驼鹿置于你的牌库底，其法力值消耗为（1）点。",
            "collectible": True,
        },
        "SHUFFLE_1": {
            "id": "SHUFFLE_1",
            "name": "博学者普克尔特",
            "type": "MINION",
            "cardClass": "NEUTRAL",
            "cost": 4,
            "text": "<b>战吼：</b>将你的牌库按法力值消耗由高到低重新排序。",
            "collectible": True,
        },
    })
    state = LogState()
    engine = DeckTrackerEngine(cards_by_id=db)
    engine.set_initial_deck(
        ["CS2_029", "CS2_024", "CS2_032", "CS2_182", "CS2_172", "EDR_978"],
        deck_name="探底测试套牌",
    )

    lines = [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000006 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=4 CardID=HERO_08",
        "D 12:00:00.0000007 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=5 CardID=HERO_11",
        "D 12:00:00.0000011 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # Known hand card to establish my_player_id=1
        "D 12:00:00.0000014 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=10 CardID=DREDGE_1",
        "D 12:00:00.0000015 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000016 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000017 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        # Hidden deck entities
        "D 12:00:00.0000018 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=31 CardID=",
        "D 12:00:00.0000019 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000020 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:00.0000021 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=32 CardID=",
        "D 12:00:00.0000022 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000023 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:00.0000024 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=33 CardID=",
        "D 12:00:00.0000025 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000026 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:00.0000027 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=34 CardID=",
        "D 12:00:00.0000028 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000029 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:00.0000030 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION ",
        # 1) Dredge offers [CS2_029, CS2_024, CS2_032], player picks CS2_029 -> CS2_029 on TOP, [CS2_024, CS2_032] on BOTTOM!
        "D 12:00:01.0000001 GameState.DebugPrintEntityChoices() - id=3 Player=Me#1111 TaskList=10 ChoiceType=GENERAL CountMin=1 CountMax=1",
        "D 12:00:01.0000002 GameState.DebugPrintEntityChoices() -   Source=[entityName=深海探底仪 id=10 zone=PLAY zonePos=0 cardId=DREDGE_1 player=1]",
        "D 12:00:01.0000003 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=火球术 id=101 zone=SETASIDE zonePos=0 cardId=CS2_029 player=1]",
        "D 12:00:01.0000004 GameState.DebugPrintEntityChoices() -   Entities[1]=[entityName=寒冰箭 id=102 zone=SETASIDE zonePos=0 cardId=CS2_024 player=1]",
        "D 12:00:01.0000005 GameState.DebugPrintEntityChoices() -   Entities[2]=[entityName=烈焰风暴 id=103 zone=SETASIDE zonePos=0 cardId=CS2_032 player=1]",
        "D 12:00:01.0000006 ChoiceCardMgr.WaitThenShowChoices() - id=3 BEGIN",
        "D 12:00:01.5000001 GameState.SendChoices() - id=3 ChoiceType=GENERAL",
        "D 12:00:01.5000002 GameState.SendChoices() -   m_chosenEntities[0]=[entityName=火球术 id=101 zone=SETASIDE zonePos=0 cardId=CS2_029 player=1]",
        "D 12:00:01.6000001 GameState.DebugPrintEntitiesChosen() - id=3 Player=Me#1111 EntitiesCount=1",
        "D 12:00:01.6000002 GameState.DebugPrintEntitiesChosen() -   Entities[0]=[entityName=火球术 id=101 zone=SETASIDE zonePos=0 cardId=CS2_029 player=1]",
        "D 12:00:01.6000003 ChoiceCardMgr.WaitThenHideChoicesFromPacket() - id=3 END WAIT",
    ]
    _feed_lines(lines, state, engine)
    snap1 = engine.snapshot(state)
    assert [c["card_id"] for c in snap1["player"]["odds"]["top_cards"]] == ["CS2_029"]
    assert [c["card_id"] for c in snap1["player"]["odds"]["bottom_cards"]] == ["CS2_024", "CS2_032"]

    # 2) Player draws top card CS2_029 (ID=31 DECK -> HAND) -> automatically pops from top_cards!
    _feed_lines(
        [
            "D 12:00:02.0000001 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=31 CardID=CS2_029",
            "D 12:00:02.0000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
            "D 12:00:02.0000003 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
            "D 12:00:02.0000004 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        ],
        state,
        engine,
    )
    snap2 = engine.snapshot(state)
    assert snap2["player"]["odds"]["top_cards"] == []
    assert [c["card_id"] for c in snap2["player"]["odds"]["bottom_cards"]] == ["CS2_024", "CS2_032"]

    # 3) Waveshaping (TIME_701) discovers [CS2_182, CS2_172], picks CS2_182 -> unchosen CS2_172 appended to bottom_cards!
    _feed_lines(
        [
            "D 12:00:03.0000001 GameState.DebugPrintEntityChoices() - id=4 Player=Me#1111 TaskList=12 ChoiceType=GENERAL CountMin=1 CountMax=1",
            "D 12:00:03.0000002 GameState.DebugPrintEntityChoices() -   Source=[entityName=波涛形塑 id=70 zone=PLAY zonePos=0 cardId=TIME_701 player=1]",
            "D 12:00:03.0000003 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=冰风雪人 id=201 zone=SETASIDE zonePos=0 cardId=CS2_182 player=1]",
            "D 12:00:03.0000004 GameState.DebugPrintEntityChoices() -   Entities[1]=[entityName=血沼迅猛龙 id=202 zone=SETASIDE zonePos=0 cardId=CS2_172 player=1]",
            "D 12:00:03.5000001 GameState.SendChoices() - id=4 ChoiceType=GENERAL",
            "D 12:00:03.5000002 GameState.SendChoices() -   m_chosenEntities[0]=[entityName=冰风雪人 id=201 zone=SETASIDE zonePos=0 cardId=CS2_182 player=1]",
            "D 12:00:03.6000001 ChoiceCardMgr.WaitThenHideChoicesFromPacket() - id=4 END WAIT",
            "D 12:00:03.7000001 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=32 CardID=CS2_182",
            "D 12:00:03.7000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
            "D 12:00:03.7000003 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
            "D 12:00:03.7000004 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        ],
        state,
        engine,
    )
    snap3 = engine.snapshot(state)
    assert [c["card_id"] for c in snap3["player"]["odds"]["bottom_cards"]] == ["CS2_024", "CS2_032", "CS2_172"]

    # 4) Whole-deck reorder minion (Polkelt SHUFFLE_1) enters PLAY -> clears known top/bottom order!
    _feed_lines(
        [
            "D 12:00:04.0000001 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=90 CardID=SHUFFLE_1",
            "D 12:00:04.0000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
            "D 12:00:04.0000003 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
            "D 12:00:04.0000004 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        ],
        state,
        engine,
    )
    snap4 = engine.snapshot(state)
    assert snap4["player"]["odds"]["top_cards"] == []
    assert snap4["player"]["odds"]["bottom_cards"] == []


def test_standard_meta_decks_feed_offline_and_cached(monkeypatch, tmp_path: Path) -> None:
    import json
    from hpc_operator.perception.tracker import archetype as arch_mod
    from hpc_operator.perception.tracker import fetch_standard_meta_decks

    monkeypatch.setattr(arch_mod, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(arch_mod, "_fetch_json_url", lambda *_a, **_kw: None)

    # 1) Pure offline fallback uses built-in 52 HearthPilot Standard decks cleanly
    offline_res = fetch_standard_meta_decks(hero_class="ALL", limit=12)
    assert offline_res["ok"] is True
    assert offline_res["source"] == "builtin"
    assert len(offline_res["decks"]) >= 1
    first_code = offline_res["decks"][0]["deck_code"]
    first_cls = offline_res["decks"][0]["hero_class"]

    # 2) Cached Firestone payload decodes deckstring, computes curve & notables, and sorts by winrate
    (tmp_path / "firestone_standard_archetypes.json").write_text(
        json.dumps({"_fetched_at": 9999999999.0, "archetypeStats": [{"id": 77, "name": "handbuff-archetype"}]}),
        encoding="utf-8",
    )
    (tmp_path / "firestone_standard_decks.json").write_text(
        json.dumps(
            {
                "_fetched_at": 9999999999.0,
                "lastUpdated": "2026-12-29T10:00:00Z",
                "timePeriod": "last-patch",
                "deckStats": [
                    {
                        "playerClass": first_cls,
                        "decklist": first_code,
                        "totalGames": 400,
                        "totalWins": 236,
                        "archetypeId": 77,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    cached_res = fetch_standard_meta_decks(hero_class=first_cls, sort_by="winrate", limit=10)
    assert cached_res["ok"] is True
    assert cached_res["source"] == "cache"
    assert len(cached_res["decks"]) == 1
    d0 = cached_res["decks"][0]
    assert d0["winrate"] == 59.0
    assert d0["games"] == 400
    assert sum(d0["mana_curve"].values()) >= 25
    assert int(d0.get("dust_cost") or 0) > 0
    assert isinstance(d0.get("cards_preview"), list) and len(d0["cards_preview"]) >= 10
    assert d0["tier"] == "T1"

    # 3) Slug localization & Arena high-win decoded preview enrichment
    zh_chef, en_chef = arch_mod._translate_archetype_slug_zh("chef-druid", "DRUID")
    assert zh_chef == "主厨德" and en_chef == "Chef Druid"
    zh_dino, _ = arch_mod._translate_archetype_slug_zh("dino-egglock", "WARLOCK")
    assert "术" in zh_dino

    (tmp_path / "firestone_arena_high_wins.json").write_text(
        json.dumps(
            {
                "_fetched_at": 9999999999.0,
                "lastUpdated": "2026-12-29T10:00:00Z",
                "runs": [
                    {
                        "id": "hw-1",
                        "creationDate": "2026-12-29T09:00:00Z",
                        "playerClass": first_cls,
                        "wins": 12,
                        "losses": 0,
                        "deckScore": 74.6,
                        "decklist": first_code,
                        "notableCards": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    hw_res = arch_mod.fetch_arena_high_win_runs(hero_class="ALL", limit=5)
    assert hw_res["ok"] is True and len(hw_res["runs"]) == 1
    r0 = hw_res["runs"][0]
    assert r0["wins"] == 12 and r0["losses"] == 0
    assert int(r0.get("dust_cost") or 0) > 0
    assert len(r0.get("notable_cards") or []) >= 1
    assert isinstance(r0.get("cards_preview"), list) and len(r0["cards_preview"]) >= 10


def test_player_deck_hex_transform_reprint_controller_swap_and_trade_shuffle() -> None:
    db = _sample_cards_db()
    db["EX1_287"] = {
        "id": "EX1_287",
        "name": "法术反制",
        "type": "SPELL",
        "cardClass": "MAGE",
        "cost": 3,
        "rarity": "RARE",
        "collectible": True,
        "mechanics": ["SECRET"],
    }
    db["hexfrog"] = {"id": "hexfrog", "name": "青蛙", "type": "MINION", "cardClass": "NEUTRAL", "cost": 0}
    db["TRADE_1"] = {
        "id": "TRADE_1",
        "name": "锈烂蝰蛇",
        "type": "MINION",
        "cardClass": "NEUTRAL",
        "cost": 3,
        "text": "<b>可交易</b>",
        "mechanics": ["TRADEABLE"],
    }
    db["DREDGE_1"] = {
        "id": "DREDGE_1",
        "name": "深海探底仪",
        "type": "SPELL",
        "cardClass": "MAGE",
        "cost": 1,
        "text": "<b>探底</b>。",
        "mechanics": ["DREDGE"],
    }
    db["BOMB_1"] = {
        "id": "BOMB_1",
        "name": "炸弹",
        "type": "SPELL",
        "cardClass": "NEUTRAL",
        "cost": 5,
        "text": "<b>抽到时施放</b>\n受到5点伤害。",
        "mechanics": ["TOPDECK"],
    }

    state = LogState()
    engine = DeckTrackerEngine(cards_by_id=db)
    _feed_lines(["D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME"], state, engine)
    # Bind deck with base `EX1_287` while Power.log will reveal `CORE_EX1_287`!
    engine.set_initial_deck(["CS2_182", "EX1_287", "TRADE_1", "CS2_029"], deck_name="防变形测试")

    setup_lines = [
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000006 GameState.DebugPrintGame() - GameType=GT_RANKED",
        "D 12:00:00.0000007 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=4 CardID=HERO_08",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000011 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=5 CardID=HERO_11",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # Friendly initial cards: ID=11 (Yeti in HAND), ID=12 (CORE_EX1_287 in HAND), ID=13 (TRADE_1 in HAND), ID=14 (Fireball in DECK)
        "D 12:00:00.0000015 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=11 CardID=CS2_182",
        "D 12:00:00.0000016 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000017 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000018 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000019 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=12 CardID=CORE_EX1_287",
        "D 12:00:00.0000020 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000021 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000022 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000023 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=13 CardID=TRADE_1",
        "D 12:00:00.0000024 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000025 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000026 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000027 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=14 CardID=",
        "D 12:00:00.0000028 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000029 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:00.0000030 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=BEGIN_MULLIGAN ",
        "D 12:00:00.0000031 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=NUM_TURNS_IN_PLAY value=1 ",
        "D 12:00:00.0000032 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION ",
        # Play Yeti (ID=11) onto board, then opponent Hexes it (`CHANGE_ENTITY CardID=hexfrog`)!
        "D 12:00:01.0000001 GameState.DebugPrintPower() -     TAG_CHANGE Entity=11 tag=ZONE value=PLAY ",
        "D 12:00:01.0000002 GameState.DebugPrintPower() -     CHANGE_ENTITY - Updating Entity=11 CardID=hexfrog",
        # Theotar swaps our `CORE_EX1_287` (ID=12) directly into opponent's HAND (`TAG_CHANGE tag=CONTROLLER value=2`)!
        "D 12:00:01.0000003 GameState.DebugPrintPower() -     TAG_CHANGE Entity=12 tag=CONTROLLER value=2 ",
    ]
    _feed_lines(setup_lines, state, engine)
    snap1 = engine.snapshot(state)
    by_id = {r["card_id"]: r for r in snap1["player"]["cards"]}
    # 1) Hexed Yeti MUST remain drawn_out (count == 0), never resurrected!
    assert by_id["CS2_182"]["count"] == 0 and by_id["CS2_182"]["drawn_out"] is True
    # 2) `CORE_EX1_287` drawn/swapped out MUST deduct `EX1_287` via canonical reprint matching!
    assert by_id["EX1_287"]["count"] == 0 and by_id["EX1_287"]["drawn_out"] is True
    # 3) Opponent hand slot now knows it holds our swapped `CORE_EX1_287`!
    assert any(s["card_id"] == "CORE_EX1_287" for s in snap1["opponent"]["hand_slots"])

    # 4) Dredge puts Fireball on top, then Trading `TRADE_1` into DECK must clear top_cards!
    dredge_and_trade = [
        "D 12:00:02.0000001 GameState.DebugPrintEntityChoices() - id=5 Player=1 TaskList=10 ChoiceType=GENERAL CountMin=1 CountMax=1",
        "D 12:00:02.0000002 GameState.DebugPrintEntityChoices() -   Source=[entityName=深海探底仪 id=90 zone=PLAY zonePos=0 cardId=DREDGE_1 player=1]",
        "D 12:00:02.0000003 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=火球术 id=14 zone=SETASIDE zonePos=0 cardId=CS2_029 player=1]",
        "D 12:00:02.0000004 ChoiceCardMgr.WaitThenShowChoices() - id=5 BEGIN",
        "D 12:00:02.0000005 GameState.SendChoices() - id=5 ChoiceType=GENERAL",
        "D 12:00:02.0000006 GameState.SendChoices() -   m_chosenEntities[0]=[entityName=火球术 id=14 zone=SETASIDE zonePos=0 cardId=CS2_029 player=1]",
    ]
    _feed_lines(dredge_and_trade, state, engine)
    assert len(engine.snapshot(state)["player"]["odds"]["top_cards"]) == 1

    _feed_lines(
        [
            "D 12:00:03.0000001 GameState.DebugPrintPower() - BLOCK_START BlockType=TRADE Entity=[entityName=锈烂蝰蛇 id=13 zone=HAND zonePos=1 cardId=TRADE_1 player=1] EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1 ",
            "D 12:00:03.0000002 GameState.DebugPrintPower() -     TAG_CHANGE Entity=13 tag=ZONE value=DECK ",
            "D 12:00:03.0000003 GameState.DebugPrintPower() - BLOCK_END",
            # Opponent shuffles a Bomb into our DECK!
            "D 12:00:03.0000004 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=99 CardID=BOMB_1",
            "D 12:00:03.0000005 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
            "D 12:00:03.0000006 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
            "D 12:00:03.0000007 GameState.DebugPrintPower() -         tag=CREATOR value=5",
            "D 12:00:03.0000008 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        ],
        state,
        engine,
    )
    snap2 = engine.snapshot(state)
    assert snap2["player"]["odds"]["top_cards"] == []
    assert snap2["player"]["odds"]["hazard_count"] == 1
    assert snap2["player"]["odds"]["hazard_draw_1_pct"] > 0


def test_secret_cross_class_standard_empty_pool_okani_dormant_and_armor_hit() -> None:
    db = _sample_cards_db()
    db["HERO_03"] = {"id": "HERO_03", "name": "瓦莉拉", "type": "HERO", "cardClass": "ROGUE"}
    db["DMF_107"] = {
        "id": "DMF_107",
        "name": "非公平游戏",
        "type": "SPELL",
        "cardClass": "MAGE",
        "cost": 3,
        "set": "CORE",
        "collectible": True,
        "mechanics": ["SECRET"],
    }
    db["LOOT_214"] = {
        "id": "LOOT_214",
        "name": "闪避",
        "type": "SPELL",
        "cardClass": "ROGUE",
        "cost": 2,
        "set": "LOOTAPALOOZA",
        "collectible": True,
        "mechanics": ["SECRET"],
    }
    db["DORM_1"] = {
        "id": "DORM_1",
        "name": "休眠魔仆",
        "type": "MINION",
        "cardClass": "NEUTRAL",
        "cost": 1,
        "mechanics": ["DORMANT"],
    }

    state = LogState()
    engine = DeckTrackerEngine(cards_by_id=db)
    # 1) Standard Rogue native pool must NOT dump Wild LOOTAPALOOZA secrets!
    assert engine._secrets.resolve_pool("ROGUE", game_type="GT_RANKED", format_type="FT_STANDARD") == []

    lines = [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000006 GameState.DebugPrintGame() - GameType=GT_RANKED",
        "D 12:00:00.0000007 GameState.DebugPrintGame() - FormatType=FT_STANDARD",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=4 CardID=HERO_08",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000011 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=5 CardID=HERO_03",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000015 GameState.DebugPrintPower() -         tag=ARMOR value=5",
        "D 12:00:00.0000016 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000017 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=10 CardID=CS2_024",
        "D 12:00:00.0000018 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000019 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000020 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000021 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=11 CardID=DORM_1",
        "D 12:00:00.0000022 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000023 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000024 GameState.DebugPrintPower() -         tag=DORMANT value=2",
        "D 12:00:00.0000025 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        # Opponent Rogue hangs a discovered Mage secret (`CardID=""`, `tag=CLASS value=4` = MAGE!)
        "D 12:00:00.0000026 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=60 CardID=",
        "D 12:00:00.0000027 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000028 GameState.DebugPrintPower() -         tag=CLASS value=4",
        "D 12:00:00.0000029 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000030 GameState.DebugPrintPower() -     TAG_CHANGE Entity=60 tag=ZONE value=SECRET ",
        "D 12:00:00.0000031 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=NUM_TURNS_IN_PLAY value=3 ",
        "D 12:00:00.0000032 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION ",
        # A) We cast Frostbolt (ID=10), countered by Okani (`tag=CANT_PLAY value=1`) -> Counterspell MUST survive & my_spells_total == 0!
        "D 12:00:01.0000001 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=[entityName=寒冰箭 id=10 zone=HAND zonePos=1 cardId=CS2_024 player=1] EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1 ",
        "D 12:00:01.0000002 GameState.DebugPrintPower() -     TAG_CHANGE Entity=10 tag=CANT_PLAY value=1 ",
        "D 12:00:01.0000003 GameState.DebugPrintPower() - BLOCK_END",
        # B) We play Dormant minion (ID=11) -> Explosive Runes / Objection MUST survive!
        "D 12:00:02.0000001 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=[entityName=休眠魔仆 id=11 zone=HAND zonePos=1 cardId=DORM_1 player=1] EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1 ",
        "D 12:00:02.0000002 GameState.DebugPrintPower() -     TAG_CHANGE Entity=11 tag=ZONE value=PLAY ",
        "D 12:00:02.0000003 GameState.DebugPrintPower() - BLOCK_END",
        # C) We hit opponent Rogue's Armor (`ARMOR 5 -> 3`, `DAMAGE` stays 0) and end turn -> Rigged Faire Game (`DMF_107`) MUST survive!
        "D 12:00:03.0000001 GameState.DebugPrintPower() -     TAG_CHANGE Entity=5 tag=ARMOR value=3 ",
        "D 12:00:03.0000002 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_END ",
    ]
    _feed_lines(lines, state, engine)
    snap = engine.snapshot(state)
    assert snap["graveyard"]["my_spells_total"] == 0
    cands = {c["card_id"]: c for c in snap["opponent"]["secrets"]["merged_candidates"]}
    assert "CORE_EX1_287" in cands and cands["CORE_EX1_287"]["eliminated"] is False
    assert "CORE_LOOT_101" in cands and cands["CORE_LOOT_101"]["eliminated"] is False
    assert "DMF_107" in cands and cands["DMF_107"]["eliminated"] is False


def test_lethal_enemy_hero_stealth_school_spellpower_and_power_options() -> None:
    db = _sample_cards_db()
    db["AOE_BURN"] = {
        "id": "AOE_BURN",
        "name": "心灵震爆",
        "type": "SPELL",
        "cardClass": "PRIEST",
        "cost": 2,
        "spellSchool": "SHADOW",
        "text": "对敌方英雄造成5点伤害。",
    }
    state = LogState()
    for ln in [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -         tag=RESOURCES value=8",
        "D 12:00:00.0000006 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000007 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=4 CardID=HERO_08",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000011 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=5 CardID=HERO_11",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=HEALTH value=14",
        "D 12:00:00.0000015 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # Friendly minion with SPELLPOWER_FIRE=2 and 3 ATK ready
        "D 12:00:00.0000016 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=20 CardID=CS2_172",
        "D 12:00:00.0000017 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000018 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000019 GameState.DebugPrintPower() -         tag=ATK value=3",
        "D 12:00:00.0000020 GameState.DebugPrintPower() -         tag=HEALTH value=2",
        "D 12:00:00.0000021 GameState.DebugPrintPower() -         tag=SPELLPOWER_FIRE value=2",
        "D 12:00:00.0000022 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # Hand: Fireball (6 + 2 fire SP = 8!) + Frostbolt (3 + 0 frost SP = 3)
        "D 12:00:00.0000023 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=30 CardID=CS2_029",
        "D 12:00:00.0000024 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000025 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000026 GameState.DebugPrintPower() -         tag=COST value=4",
        "D 12:00:00.0000027 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000028 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=31 CardID=CS2_024",
        "D 12:00:00.0000029 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000030 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000031 GameState.DebugPrintPower() -         tag=COST value=2",
        "D 12:00:00.0000032 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
    ]:
        evt = log_op.parse_line(ln)
        if evt is not None:
            update_state(state, evt)

    # 1) Fire Spellpower (+2) applies ONLY to Fireball (8) and NOT Frostbolt (3): 3(board) + 8 + 3 = 14!
    res1 = evaluate_board_and_lethal(state, db.get)
    assert res1["max_total_damage"] == 14
    assert res1["is_lethal"] is True

    # 2) Enemy hero gains STEALTH=1 -> neither minion swing (3) nor targeted Fireball/Frostbolt can hit face!
    state.entity_dict["5"].set_tag("STEALTH", "1")
    res_stealth = evaluate_board_and_lethal(state, db.get)
    assert res_stealth["max_total_damage"] == 0
    assert res_stealth["is_lethal"] is False

    # 3) Remove stealth, but `power_options` marks Fireball (ID=30) unplayable (`REQ_ENOUGH_MANA` e.g. Loatheb) -> max drops to 3 + 3 = 6!
    state.entity_dict["5"].set_tag("STEALTH", "0")
    state.power_options = {"30": {"error": "REQ_ENOUGH_MANA"}, "31": {"error": "NONE"}}
    res_locked = evaluate_board_and_lethal(state, db.get)
    assert res_locked["max_total_damage"] == 6
    assert res_locked["is_lethal"] is False


def test_archetype_highlander_disqualification_constructed_mulligan_and_practice_isolation(tmp_path: Path) -> None:
    from hpc_operator.perception.tracker.archetype import OpponentArchetypePredictor
    from hpc_operator.perception.tracker.stats_store import TrackerStatsStore

    db = _sample_cards_db()
    db["RAMP_4"] = {
        "id": "RAMP_4",
        "name": "过度生长",
        "type": "SPELL",
        "cardClass": "DRUID",
        "cost": 4,
        "text": "获得两个空的法力水晶。",
    }
    pred = OpponentArchetypePredictor(db.get)
    pred._loaded_local = True
    pred._loaded_remote = True
    hl_cards = [f"HL_{i}" for i in range(30)]
    dup_cards = ["HL_0", "HL_0", "HL_1", "HL_1"] + [f"DUP_{i}" for i in range(26)]
    pred._ingest_entries([
        {"name": "宇宙法", "class": "MAGE", "card_set": frozenset(hl_cards), "deck_counts": {c: 1 for c in hl_cards}, "canon_counts": {c: 1 for c in hl_cards}, "is_highlander": True, "games": 5000, "winrate": 54.0, "decklist": "HL", "source": "builtin"},
        {"name": "节奏法", "class": "MAGE", "card_set": frozenset(dup_cards), "deck_counts": {"HL_0": 2, "HL_1": 2, **{f"DUP_{i}": 1 for i in range(26)}}, "canon_counts": {"HL_0": 2, "HL_1": 2, **{f"DUP_{i}": 1 for i in range(26)}}, "is_highlander": False, "games": 2000, "winrate": 52.0, "decklist": "DUP", "source": "builtin"},
    ])
    # 1 copy each -> Highlander Mage wins (higher games) and exposes 30-card `predicted_deck`!
    p1 = pred.predict("MAGE", ["HL_0", "HL_1"], allow_remote_warm=False, seen_card_counts={"HL_0": 1, "HL_1": 1})
    assert p1 is not None and p1["name"] == "宇宙法"
    assert len(p1["predicted_deck"]) == 30
    # 2nd copy of `HL_0` played -> Highlander Mage immediately disqualified, switches to `节奏法`!
    p2 = pred.predict("MAGE", ["HL_0", "HL_1"], allow_remote_warm=False, seen_card_counts={"HL_0": 2, "HL_1": 1})
    assert p2 is not None and p2["name"] == "节奏法"

    # Constructed Mulligan keeps 4-mana ramp spell, whereas Arena Mulligan tosses it
    m_con = advise_deck_mulligan(opening_card_ids=["RAMP_4"], going_first=True, is_arena=False, cards_by_id=db)
    m_are = advise_deck_mulligan(opening_card_ids=["RAMP_4"], going_first=True, is_arena=True, cards_by_id=db)
    assert m_con["cards"][0]["verdict"] == "KEEP"
    assert m_are["cards"][0]["verdict"] == "TOSS"

    # StatsStore isolates AI Practice (`practice`) from `constructed_win_rate` and filters by `patch_only` (`build_number`)
    store = TrackerStatsStore(tmp_path / "stats.sqlite3")
    store.record_match({"match_key": "m1", "game_mode": "constructed", "my_class": "DRUID", "oppo_class": "PRIEST", "result": "WON", "build_number": 260100})
    store.record_match({"match_key": "m2", "game_mode": "constructed", "my_class": "DRUID", "oppo_class": "DEMONHUNTER", "result": "LOST", "build_number": 260747})
    store.record_match({"match_key": "m_ai", "game_mode": "practice", "my_class": "DRUID", "oppo_class": "MAGE", "result": "LOST", "build_number": 260747})

    snap_all = store.dashboard_snapshot(mode="all")
    assert snap_all["kpis"]["constructed_matches"] == 2
    assert snap_all["kpis"]["constructed_win_rate"] == 50.0
    assert len(snap_all["matrix_classes"]) == 11

    snap_patch = store.dashboard_snapshot(mode="all", patch_only=True)
    assert snap_patch["active_build_filter"] == 260747
    assert snap_patch["kpis"]["constructed_matches"] == 1
    assert snap_patch["kpis"]["constructed_win_rate"] == 0.0


def test_opponent_going_second_hidden_coin_transformed_coin_and_played_coin_list() -> None:
    db = _sample_cards_db()
    db["CATA_200"] = {
        "id": "CATA_200",
        "name": "古神的眼线",
        "type": "MINION",
        "cardClass": "ROGUE",
        "cost": 1,
        "text": "<b>战吼：</b>选择你手牌中的一张牌，将其变形成为幸运币。",
        "collectible": True,
    }
    db["TSC_COIN1"] = {
        "id": "TSC_COIN1",
        "name": "幸运币",
        "type": "SPELL",
        "cardClass": "NEUTRAL",
        "cost": 0,
        "text": "在本回合中，获得一个法力水晶。",
    }

    state = LogState()
    engine = DeckTrackerEngine(cards_by_id=db)
    lines = [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -         tag=FIRST_PLAYER value=1",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000006 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000007 GameState.DebugPrintGame() - GameType=GT_RANKED",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=4 CardID=HERO_08",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000011 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=5 CardID=HERO_11",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000015 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000016 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=10 CardID=CS2_029",
        "D 12:00:00.0000017 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000018 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000019 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        # Opponent initial 4 cards + unrevealed 5th-slot Coin (ID=72, empty CardID!) + 1 deck card (ID=56)
        "D 12:00:00.0000020 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=35 CardID=",
        "D 12:00:00.0000021 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000022 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000023 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=1",
        "D 12:00:00.0000024 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=51 CardID=",
        "D 12:00:00.0000025 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000026 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000027 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=4",
        "D 12:00:00.0000028 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=72 CardID=",
        "D 12:00:00.0000029 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000030 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000031 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=5",
        "D 12:00:00.0000032 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=56 CardID=",
        "D 12:00:00.0000033 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000034 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:00.0000035 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=53 CardID=",
        "D 12:00:00.0000036 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000037 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:00.0000038 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=BEGIN_MULLIGAN ",
        # Opponent mulligans ID=35 back into DECK and draws replacement ID=56 during BEGIN_MULLIGAN
        "D 12:00:00.0000039 GameState.DebugPrintPower() -     TAG_CHANGE Entity=35 tag=ZONE value=DECK ",
        "D 12:00:00.0000040 GameState.DebugPrintPower() -     TAG_CHANGE Entity=56 tag=ZONE value=HAND ",
        "D 12:00:00.0000041 GameState.DebugPrintPower() -     TAG_CHANGE Entity=56 tag=ZONE_POSITION value=1 ",
        "D 12:00:00.0000042 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=NUM_TURNS_IN_PLAY value=1 ",
        "D 12:00:00.0000043 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION ",
    ]
    _feed_lines(lines, state, engine)

    snap1 = engine.snapshot(state)
    slots1 = {s["entity_id"]: s for s in snap1["opponent"]["hand_slots"]}
    # ID=72 is detected as Coin ("币"), ID=51 as kept ("T1·留"), and replacement ID=56 as "T1" (NOT "T1·留"!)
    assert snap1["opponent"]["has_coin"] is True and snap1["opponent"]["coin_count"] == 1
    assert slots1["72"]["is_coin"] is True and slots1["72"]["short_label"] == "币"
    assert slots1["51"]["mulligan_kept"] is True and slots1["51"]["short_label"] == "T1·留"
    assert slots1["56"]["mulligan_kept"] is False and slots1["56"]["short_label"] == "T1"

    # Opponent draws CATA_200 (ID=53), plays starting Coin (ID=72), and transforms ID=56 in hand into a 2nd Coin!
    play_coin_and_transform = [
        "D 12:00:01.0000001 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=NUM_TURNS_IN_PLAY value=2 ",
        "D 12:00:01.0000002 GameState.DebugPrintPower() -     TAG_CHANGE Entity=53 tag=ZONE value=HAND ",
        "D 12:00:01.0000003 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=72 EffectCardId=0 EffectIndex=0 Target=0 SubOption=-1 ",
        "D 12:00:01.0000004 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=72 CardID=TSC_COIN1",
        "D 12:00:01.0000005 GameState.DebugPrintPower() -         tag=COIN_CARD value=1",
        "D 12:00:01.0000006 GameState.DebugPrintPower() -     TAG_CHANGE Entity=72 tag=ZONE value=GRAVEYARD ",
        "D 12:00:01.0000007 GameState.DebugPrintPower() - BLOCK_END",
        "D 12:00:01.0000008 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=53 EffectCardId=0 EffectIndex=0 Target=56 SubOption=-1 ",
        "D 12:00:01.0000009 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=53 CardID=CATA_200",
        "D 12:00:01.0000010 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:01.0000011 GameState.DebugPrintPower() -     TAG_CHANGE Entity=56 tag=DISPLAYED_CREATOR value=53 ",
        "D 12:00:01.0000012 GameState.DebugPrintPower() - BLOCK_END",
    ]
    _feed_lines(play_coin_and_transform, state, engine)

    snap2 = engine.snapshot(state)
    slots2 = {s["entity_id"]: s for s in snap2["opponent"]["hand_slots"]}
    # Transformed card ID=56 immediately becomes `币` in hand even before opponent plays it!
    assert snap2["opponent"]["has_coin"] is True and snap2["opponent"]["coin_count"] == 1
    assert slots2["56"]["is_coin"] is True and slots2["56"]["short_label"] == "币"
    # Played Coin appears in opponent's played cards list (`0 幸运币`, `created=True`) without polluting `original_seen_card_ids`!
    oppo_by_id = {c["card_id"]: c for c in snap2["opponent"]["cards"]}
    assert "GAME_005" in oppo_by_id
    assert oppo_by_id["GAME_005"]["name_zh"] == "幸运币" and oppo_by_id["GAME_005"]["created"] is True
    assert engine._opponent.original_seen_card_ids() == ["CATA_200"]


def test_tracker_dashboard_replay_auto_heal_and_resolve_replay(tmp_path: Path, monkeypatch) -> None:
    """Verify dashboard auto-heals unlinked/mislinked sample_match_ids, localizes ASCII archetypes, and resolves replays fast."""
    import sys

    desktop_dir = Path(__file__).resolve().parents[1] / "desktop"
    if str(desktop_dir) not in sys.path:
        sys.path.insert(0, str(desktop_dir))

    from engine import tracker as tracker_mod
    from hpc_operator.perception.tracker.stats_store import TrackerStatsStore
    from hpc_operator.telemetry.sample_library.importer import import_power_log_file
    from hpc_operator.telemetry.sample_library.store import SampleLibraryStore

    sample_dir = tmp_path / "sample_lib"
    monkeypatch.setenv("HPC_SAMPLE_LIBRARY_DIR", str(sample_dir))
    lib = SampleLibraryStore(root_dir=sample_dir)
    monkeypatch.setattr("hpc_operator.telemetry.sample_library.store.get_sample_library", lambda: lib)

    fixture_log = Path(__file__).resolve().parent / "fixtures" / "standard_cthun_druid_match.power.log"
    imp1 = import_power_log_file(fixture_log, store=lib, max_games=5)
    assert imp1["ok"] is True and imp1["imported_count"] >= 1
    assert len(imp1["matched_match_ids"]) == imp1["imported_count"]

    # Fast hash short-circuit on second import: 0 newly imported, matched_match_ids still populated!
    imp2 = import_power_log_file(fixture_log, store=lib, max_games=5)
    assert imp2["ok"] is True and imp2["imported_count"] == 0 and imp2["deduplicated_count"] >= 1
    assert imp2["matched_match_ids"] == imp1["imported_match_ids"]

    sample_item = lib.query_matches(limit=5)["items"][0]
    real_mid = sample_item["match_id"]
    sample_ts = float(sample_item["updated_at"])

    stats_db = tmp_path / "tracker_stats.sqlite3"
    stats_store = TrackerStatsStore(db_path=stats_db)
    stats_store.record_match({
        "match_key": "mk_unlinked_1",
        "played_at": sample_ts + 2.0,
        "game_mode": "constructed",
        "format_type": "FT_STANDARD",
        "my_class": sample_item["my_class"],
        "oppo_class": sample_item["opp_class"],
        "deck_name": "邪DK",
        "oppo_archetype": "Harold Blood Dk",
        "result": "LOST",
        "going_first": sample_item["going_first"],
        "turns": sample_item["turns"],
        "sample_match_id": "m_deleted_stale_id",
    })

    svc = tracker_mod.DeckTrackerService.__new__(tracker_mod.DeckTrackerService)
    svc._lock = __import__("threading").RLock()
    svc._stats_store = stats_store
    svc._config = {"enabled": True, "auto_archive_replay": True}
    svc._tailed_path = fixture_log
    svc.config = lambda: dict(svc._config)
    svc.is_running = lambda: False

    dash = svc.dashboard({})
    assert dash["ok"] is True
    assert dash["kpis"]["archived_samples"] >= 1
    m0 = dash["recent_matches"][0]
    # Legacy English slug localized to Chinese AND dead sample_match_id healed to real_mid!
    assert m0["oppo_archetype"] == "兆示鲜血死骑"
    assert m0["sample_match_id"] == real_mid

    # Explicit resolve_replay endpoint returns real_mid immediately when cleared
    stats_store.link_sample_match_id("mk_unlinked_1", "", allow_clear=True)
    res_rep = svc.resolve_replay({
        "match_key": "mk_unlinked_1",
        "my_class": sample_item["my_class"],
        "oppo_class": sample_item["opp_class"],
        "result": "LOST",
        "played_at": sample_ts + 2.0,
        "turns": sample_item["turns"],
    })
    assert res_rep["ok"] is True and res_rep["sample_match_id"] == real_mid


def test_hud_oppo_hand_cost_buff_and_defensive_lethal_alert() -> None:
    """Verify opponent hand bounce cost delta, handbuff tracking, and discrete Taunt-aware defensive lethal alert."""
    db = _sample_cards_db()
    db.update({
        "EX1_116": {
            "id": "EX1_116",
            "name": "火车王里诺艾",
            "type": "MINION",
            "cardClass": "NEUTRAL",
            "cost": 5,
            "attack": 6,
            "health": 2,
            "mechanics": ["CHARGE"],
            "text": "<b>冲锋</b>。<b>战吼：</b>为你的对手召唤两条1/1的雏龙。",
            "collectible": True,
        },
        "EX1_144": {
            "id": "EX1_144",
            "name": "暗影步",
            "type": "SPELL",
            "cardClass": "ROGUE",
            "cost": 0,
            "text": "将一个友方随从移回你的手牌，它的法力值消耗减少（2）点。",
            "collectible": True,
        },
        "HANDBUFF_E": {
            "id": "HANDBUFF_E",
            "name": "污手街军火",
            "type": "ENCHANTMENT",
            "cardClass": "PALADIN",
            "cost": 0,
            "text": "获得+2/+2。",
        },
        "TAUNT_3": {
            "id": "TAUNT_3",
            "name": "霜狼步兵",
            "type": "MINION",
            "cardClass": "NEUTRAL",
            "cost": 2,
            "attack": 2,
            "health": 3,
            "mechanics": ["TAUNT"],
            "text": "<b>嘲讽</b>",
            "collectible": True,
        },
        "GVG_085": {
            "id": "GVG_085",
            "name": "吵吵机器人",
            "type": "MINION",
            "cardClass": "NEUTRAL",
            "cost": 2,
            "attack": 1,
            "health": 2,
            "mechanics": ["TAUNT", "DIVINE_SHIELD"],
            "text": "<b>嘲讽，圣盾</b>",
            "collectible": True,
        },
    })

    state = LogState()
    engine = DeckTrackerEngine(cards_by_id=db)
    lines = [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -         tag=RESOURCES value=6",
        "D 12:00:00.0000006 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000007 GameState.DebugPrintPower() -         tag=RESOURCES value=5",
        "D 12:00:00.0000008 GameState.DebugPrintGame() - GameType=GT_RANKED",
        # My Hero at 12 HP (30 - 18 damage)
        "D 12:00:00.0000009 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=4 CardID=HERO_08",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000011 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -         tag=HEALTH value=30",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=DAMAGE value=18",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000015 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=5 CardID=HERO_03",
        "D 12:00:00.0000016 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000017 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000018 GameState.DebugPrintPower() -         tag=HEALTH value=30",
        "D 12:00:00.0000019 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # Friendly revealed hand card establishes Player 1 as my_player_id in LogState
        "D 12:00:00.0000019 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=10 CardID=CS2_024",
        "D 12:00:00.0000019 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000019 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000019 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000020 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=NUM_TURNS_IN_PLAY value=9 ",
        "D 12:00:00.0000021 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION ",
        # Opponent plays Leeroy (ID=40) and Shadowsteps (ID=41, revealed via SHOW_ENTITY on play) it back to HAND (-2 cost -> 3 mana!)
        "D 12:00:00.0000022 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=40 CardID=EX1_116",
        "D 12:00:00.0000023 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000024 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000025 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000026 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=41 CardID=",
        "D 12:00:00.0000027 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000029 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000030 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=[entityName=暗影步 id=41 zone=HAND zonePos=1 cardId=EX1_144 player=2] EffectCardId=0 EffectIndex=0 Target=40 SubOption=-1 ",
        "D 12:00:00.0000030 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=41 CardID=EX1_144",
        "D 12:00:00.0000030 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000030 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000030 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000031 GameState.DebugPrintPower() -     TAG_CHANGE Entity=40 tag=ZONE value=HAND ",
        "D 12:00:00.0000032 GameState.DebugPrintPower() -     TAG_CHANGE Entity=40 tag=ZONE_POSITION value=1 ",
        "D 12:00:00.0000033 GameState.DebugPrintPower() -     TAG_CHANGE Entity=41 tag=ZONE value=GRAVEYARD ",
        "D 12:00:00.0000034 GameState.DebugPrintPower() - BLOCK_END",
        # Opponent also holds an unknown handbuffed card (ID=42) with ATTACHED +2/+2 enchantment (ID=43)
        "D 12:00:00.0000035 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=42 CardID=",
        "D 12:00:00.0000036 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000037 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000038 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=2",
        "D 12:00:00.0000039 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=43 CardID=HANDBUFF_E",
        "D 12:00:00.0000040 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000041 GameState.DebugPrintPower() -         tag=CARDTYPE value=ENCHANTMENT",
        "D 12:00:00.0000042 GameState.DebugPrintPower() -         tag=ATTACHED value=42",
        "D 12:00:00.0000043 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        # Standing board: Opponent has 4/4 (ID=50) and 6/6 (ID=51); We have a 2/3 Taunt (ID=60)
        "D 12:00:00.0000044 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=50 CardID=CS2_182",
        "D 12:00:00.0000045 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000046 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000047 GameState.DebugPrintPower() -         tag=ATK value=4",
        "D 12:00:00.0000048 GameState.DebugPrintPower() -         tag=HEALTH value=4",
        "D 12:00:00.0000049 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000050 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=51 CardID=CS2_182",
        "D 12:00:00.0000051 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000052 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000053 GameState.DebugPrintPower() -         tag=ATK value=6",
        "D 12:00:00.0000054 GameState.DebugPrintPower() -         tag=HEALTH value=6",
        "D 12:00:00.0000055 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000056 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=60 CardID=TAUNT_3",
        "D 12:00:00.0000057 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000058 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:00.0000059 GameState.DebugPrintPower() -         tag=ATK value=2",
        "D 12:00:00.0000060 GameState.DebugPrintPower() -         tag=HEALTH value=3",
        "D 12:00:00.0000061 GameState.DebugPrintPower() -         tag=TAUNT value=1",
        "D 12:00:00.0000062 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
    ]
    _feed_lines(lines, state, engine)
    snap = engine.snapshot(state)

    slots = {s["entity_id"]: s for s in snap["opponent"]["hand_slots"]}
    # Leeroy bounced via Shadowstep: base_cost=5, live cost=3, cost_delta=-2, short_label carries `↓`!
    assert slots["40"]["card_id"] == "EX1_116"
    assert slots["40"]["returned_to_hand"] is True
    assert slots["40"]["base_cost"] == 5 and slots["40"]["cost"] == 3 and slots["40"]["cost_delta"] == -2
    assert slots["40"]["short_label"].endswith("↓")
    # Handbuffed slot ID=42 carries +2/+2 and `+` suffix!
    assert slots["42"]["atk_buff"] == 2 and slots["42"]["hp_buff"] == 2
    assert slots["42"]["short_label"].endswith("+")

    # Defensive lethal alert: 4/4 clears 2/3 Taunt, leaving 6/6 (6) + 3-mana Leeroy (6) = 12 >= 12 HP!
    lt = snap["opponent"]["lethal_threat"]
    assert lt["danger_level"] == "lethal"
    assert lt["total_threat"] == 12
    assert lt["known_hand_burst"] == 6

    # Adding Annoy-o-Tron alongside Frostwolf Grunt requires 3 physical hits (shield + 2 bodies),
    # absorbing all 3 physical swings (4/4 + 6/6 + Charge Leeroy) -> net face threat drops to 0 (safe)!
    _feed_lines([
        "D 12:00:01.0000001 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=61 CardID=GVG_085",
        "D 12:00:01.0000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:01.0000003 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:01.0000004 GameState.DebugPrintPower() -         tag=ATK value=1",
        "D 12:00:01.0000005 GameState.DebugPrintPower() -         tag=HEALTH value=2",
        "D 12:00:01.0000006 GameState.DebugPrintPower() -         tag=TAUNT value=1",
        "D 12:00:01.0000007 GameState.DebugPrintPower() -         tag=DIVINE_SHIELD value=1",
        "D 12:00:01.0000008 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
    ], state, engine)
    lt_safe = engine.snapshot(state)["opponent"]["lethal_threat"]
    assert lt_safe["total_threat"] == 0
    assert lt_safe["danger_level"] == "safe"


def test_hud_related_cards_sideboard_titan_cthun_herald_libram_and_oppo_hazards() -> None:
    """Verify related_cards (E.T.C. taken, Titan used/ready, BE_013 skills), 2026 counters, and opponent deck hazards."""
    db = _sample_cards_db()
    db.update({
        "ETC_080": {"id": "ETC_080", "name": "乐队经理精英牛头人酋长", "type": "MINION", "cardClass": "NEUTRAL", "cost": 4, "rarity": "LEGENDARY", "collectible": True},
        "TTN_737": {"id": "TTN_737", "name": "兵主", "type": "MINION", "cardClass": "DEATHKNIGHT", "cost": 8, "rarity": "LEGENDARY", "mechanics": ["TITAN"], "collectible": True},
        "TTN_737t": {"id": "TTN_737t", "name": "鲜血符文", "type": "SPELL", "cardClass": "DEATHKNIGHT", "cost": 0},
        "TTN_737t1": {"id": "TTN_737t1", "name": "邪恶符文", "type": "SPELL", "cardClass": "DEATHKNIGHT", "cost": 0},
        "TTN_737t2": {"id": "TTN_737t2", "name": "兵主的仆从", "type": "MINION", "cardClass": "DEATHKNIGHT", "cost": 2},
        "TTN_737t3": {"id": "TTN_737t3", "name": "冰霜符文", "type": "SPELL", "cardClass": "DEATHKNIGHT", "cost": 0},
        "BE_013": {"id": "BE_013", "name": "克苏恩，帝国之眼", "type": "MINION", "cardClass": "NEUTRAL", "cost": 10, "rarity": "LEGENDARY", "collectible": True},
        "BE_013t1": {"id": "BE_013t1", "name": "克苏恩的愤怒", "type": "SPELL", "cardClass": "NEUTRAL", "cost": 0},
        "BE_013t2": {"id": "BE_013t2", "name": "克苏恩的领域", "type": "SPELL", "cardClass": "NEUTRAL", "cost": 2},
        "BE_013t3": {"id": "BE_013t3", "name": "克苏恩的凝视", "type": "SPELL", "cardClass": "NEUTRAL", "cost": 0},
        "BE_013t4": {"id": "BE_013t4", "name": "克苏恩的仆从", "type": "SPELL", "cardClass": "NEUTRAL", "cost": 2},
        "BE_013t6": {"id": "BE_013t6", "name": "克苏恩的凝视", "type": "SPELL", "cardClass": "NEUTRAL", "cost": 0},
        "CATA_525": {"id": "CATA_525", "name": "装甲放血纳迦", "type": "MINION", "cardClass": "DEMONHUNTER", "cost": 2, "text": "<b>突袭</b>。<b>战吼：</b><b>兆示</b>{0}。", "collectible": True},
        "CATA_158": {"id": "CATA_158", "name": "癫狂的追随者", "type": "MINION", "cardClass": "ROGUE", "cost": 1, "text": "<b>潜行</b>。<b>亡语：</b><b>兆示</b>{0}。", "collectible": True},
        "CATA_190h": {"id": "CATA_190h", "name": "灭世者死亡之翼", "type": "HERO", "cardClass": "NEUTRAL", "cost": 9, "text": "<b>战吼：</b>选择并释放1项灾变！<i><b>兆示</b>两次后升级。</i>", "collectible": True},
        "GDB_721": {"id": "GDB_721", "name": "星际旅行者", "type": "MINION", "cardClass": "PALADIN", "cost": 4, "text": "<b>圣盾</b>。<b>战吼，亡语：</b>在本局对战中，你的圣契的法力值消耗减少（1）点。", "collectible": True},
        "GDB_726": {"id": "GDB_726", "name": "斩星巨刃", "type": "WEAPON", "cardClass": "PALADIN", "cost": 3, "text": "<b>战吼，亡语：</b>在本局对战中，你的圣契的法力值消耗减少（1）点。", "collectible": True},
        "GDB_138": {"id": "GDB_138", "name": "神性圣契", "type": "SPELL", "cardClass": "PALADIN", "cost": 4, "text": "使一个随从获得+3/+3。", "collectible": True},
        "TTN_450t": {"id": "TTN_450t", "name": "鲜血疫病", "type": "SPELL", "cardClass": "DEATHKNIGHT", "cost": 2, "mechanics": ["TOPDECK"], "text": "<b>抽到时施放</b>对你的英雄造成2点伤害。"},
    })

    state = LogState()
    engine = DeckTrackerEngine(cards_by_id=db)
    engine.set_initial_deck(
        ["ETC_080", "TTN_737", "BE_013", "CATA_525", "CATA_158", "CATA_190h", "GDB_721", "GDB_726", "GDB_138"],
        deck_name="全机制综合测试",
        sideboards=[
            {"card_id": "CS2_029", "owner_card_id": "ETC_080", "count": 1},
            {"card_id": "CS2_024", "owner_card_id": "ETC_080", "count": 1},
        ],
    )

    _feed_lines([
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
    ], state, engine)
    # Re-bind after CREATE_GAME
    engine.set_initial_deck(
        ["ETC_080", "TTN_737", "BE_013", "CATA_525", "CATA_158", "CATA_190h", "GDB_721", "GDB_726", "GDB_138"],
        deck_name="全机制综合测试",
        sideboards=[
            {"card_id": "CS2_029", "owner_card_id": "ETC_080", "count": 1},
            {"card_id": "CS2_024", "owner_card_id": "ETC_080", "count": 1},
        ],
    )
    _feed_lines([
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000006 GameState.DebugPrintGame() - GameType=GT_RANKED",
        "D 12:00:00.0000007 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=4 CardID=HERO_04",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000011 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=5 CardID=HERO_10",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=10 CardID=GDB_138",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000015 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=NUM_TURNS_IN_PLAY value=3 ",
        "D 12:00:00.0000016 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION ",
        # 1) E.T.C. choice pulls CS2_029 from sideboard
        "D 12:00:01.0000001 GameState.DebugPrintEntityChoices() - id=1 Player=1 TaskList=1 ChoiceType=GENERAL CountMin=1 CountMax=1",
        "D 12:00:01.0000002 GameState.DebugPrintEntityChoices() -   Source=[entityName=牛牛 id=20 zone=PLAY zonePos=1 cardId=ETC_080 player=1]",
        "D 12:00:01.0000003 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=火球术 id=21 zone=SETASIDE zonePos=0 cardId=CS2_029 player=1]",
        "D 12:00:01.0000004 GameState.DebugPrintEntityChoices() -   Entities[1]=[entityName=寒冰箭 id=22 zone=SETASIDE zonePos=0 cardId=CS2_024 player=1]",
        "D 12:00:01.0000005 GameState.DebugPrintEntitiesChosen() - id=1 Player=1 EntitiesCount=1",
        "D 12:00:01.0000006 GameState.DebugPrintEntitiesChosen() -   Entities[0]=[entityName=火球术 id=21 zone=SETASIDE zonePos=0 cardId=CS2_029 player=1]",
        # 2) Titan TTN_737 uses ability TTN_737t1
        "D 12:00:02.0000001 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=25 CardID=TTN_737t1",
        "D 12:00:02.0000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:02.0000003 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:02.0000004 GameState.DebugPrintPower() -         tag=ZONE value=SETASIDE",
        # 3) Trigger 3 C'Thun BE_013 skills (including BE_013t6 alias for BE_013t3!)
        "D 12:00:03.0000001 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=30 CardID=BE_013t1",
        "D 12:00:03.0000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:03.0000003 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=31 CardID=BE_013t2",
        "D 12:00:03.0000004 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:03.0000005 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=32 CardID=BE_013t6",
        "D 12:00:03.0000006 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        # 4) Herald Battlecry (CATA_525 -> +1), Deathwing play (CATA_190h -> +0!), Deathrattle Herald play + death (CATA_158 -> +1 on death!)
        "D 12:00:04.0000001 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=40 CardID=CATA_525",
        "D 12:00:04.0000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:04.0000003 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:04.0000004 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:04.0000005 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=40 EffectCardId=0 EffectIndex=0 Target=0 SubOption=-1 ",
        "D 12:00:04.0000006 GameState.DebugPrintPower() -     TAG_CHANGE Entity=40 tag=ZONE value=PLAY ",
        "D 12:00:04.0000007 GameState.DebugPrintPower() - BLOCK_END",
        "D 12:00:04.0000008 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=41 CardID=CATA_190h",
        "D 12:00:04.0000009 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:04.0000010 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:04.0000011 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:04.0000012 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=41 EffectCardId=0 EffectIndex=0 Target=0 SubOption=-1 ",
        "D 12:00:04.0000013 GameState.DebugPrintPower() -     TAG_CHANGE Entity=41 tag=ZONE value=PLAY ",
        "D 12:00:04.0000014 GameState.DebugPrintPower() - BLOCK_END",
        "D 12:00:04.0000015 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=42 CardID=CATA_158",
        "D 12:00:04.0000016 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:04.0000017 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:04.0000018 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:04.0000019 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=42 EffectCardId=0 EffectIndex=0 Target=0 SubOption=-1 ",
        "D 12:00:04.0000020 GameState.DebugPrintPower() -     TAG_CHANGE Entity=42 tag=ZONE value=PLAY ",
        "D 12:00:04.0000021 GameState.DebugPrintPower() - BLOCK_END",
        "D 12:00:04.0000022 GameState.DebugPrintPower() -     TAG_CHANGE Entity=42 tag=DIED_IN_PLAY value=1 ",
        "D 12:00:04.0000023 GameState.DebugPrintPower() -     TAG_CHANGE Entity=42 tag=ZONE value=GRAVEYARD ",
        # 5) Librams: GDB_721 play (-1) & death (-1), GDB_726 weapon play (-1) & break (-1) -> total -4!
        "D 12:00:05.0000001 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=50 CardID=GDB_721",
        "D 12:00:05.0000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:05.0000003 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 12:00:05.0000004 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:05.0000005 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=50 EffectCardId=0 EffectIndex=0 Target=0 SubOption=-1 ",
        "D 12:00:05.0000006 GameState.DebugPrintPower() -     TAG_CHANGE Entity=50 tag=ZONE value=PLAY ",
        "D 12:00:05.0000007 GameState.DebugPrintPower() - BLOCK_END",
        "D 12:00:05.0000008 GameState.DebugPrintPower() -     TAG_CHANGE Entity=50 tag=DIED_IN_PLAY value=1 ",
        "D 12:00:05.0000009 GameState.DebugPrintPower() -     TAG_CHANGE Entity=50 tag=ZONE value=GRAVEYARD ",
        "D 12:00:05.0000010 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=51 CardID=GDB_726",
        "D 12:00:05.0000011 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:05.0000012 GameState.DebugPrintPower() -         tag=CARDTYPE value=WEAPON",
        "D 12:00:05.0000013 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:05.0000014 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=51 EffectCardId=0 EffectIndex=0 Target=0 SubOption=-1 ",
        "D 12:00:05.0000015 GameState.DebugPrintPower() -     TAG_CHANGE Entity=51 tag=ZONE value=PLAY ",
        "D 12:00:05.0000016 GameState.DebugPrintPower() - BLOCK_END",
        "D 12:00:05.0000017 GameState.DebugPrintPower() -     TAG_CHANGE Entity=51 tag=ZONE value=GRAVEYARD ",
        # 6) Shuffle 2 Blood Plagues into opponent's 10-card deck
        "D 12:00:06.0000001 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=70 CardID=TTN_450t",
        "D 12:00:06.0000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:06.0000003 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:06.0000004 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:06.0000005 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=71 CardID=TTN_450t",
        "D 12:00:06.0000006 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:06.0000007 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:06.0000008 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:06.0000009 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=72 CardID=",
        "D 12:00:06.0000010 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:06.0000011 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:06.0000012 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=73 CardID=",
        "D 12:00:06.0000013 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:06.0000014 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
    ], state, engine)

    snap = engine.snapshot(state)
    p_cards = {c["card_id"]: c for c in snap["player"]["cards"]}

    # E.T.C. sideboard status: CS2_029 is "taken", CS2_024 is "ready"
    etc_rel = {r["card_id"]: r for r in p_cards["ETC_080"]["related_cards"]}
    assert etc_rel["CS2_029"]["status"] == "taken" and etc_rel["CS2_029"]["status_label"] == "已取出"
    assert etc_rel["CS2_024"]["status"] == "ready"

    # Titan TTN_737 has exact 3 SPELL abilities (excluding minion TTN_737t2!), with TTN_737t1 marked "used"
    titan_rel = p_cards["TTN_737"]["related_cards"]
    assert [r["card_id"] for r in titan_rel] == ["TTN_737t", "TTN_737t1", "TTN_737t3"]
    assert {r["card_id"]: r["status"] for r in titan_rel} == {
        "TTN_737t": "ready",
        "TTN_737t1": "used",
        "TTN_737t3": "ready",
    }

    # C'Thun BE_013 related_cards & counters
    cthun_rel = {r["card_id"]: r["status"] for r in p_cards["BE_013"]["related_cards"]}
    assert cthun_rel == {"BE_013t1": "used", "BE_013t2": "used", "BE_013t3": "used", "BE_013t4": "ready"}

    ctrs = {c["key"]: c for c in snap["counters"]}
    assert ctrs["cthun_skills"]["value"] == "3/4 技能" and "仆从" in ctrs["cthun_skills"]["detail"]
    assert ctrs["herald"]["value"] == "2次 (2阶)"
    assert ctrs["libram"]["value"] == "-4费"

    # Opponent deck hazards: 2 Blood Plagues out of 4 cards -> 50.0% 1-draw hit!
    haz = snap["opponent"]["hazards"]
    assert haz["total"] == 2
    assert haz["draw_1_pct"] == 50.0
    assert "鲜血疫病×2" in haz["summary"]


def test_hud_auto_infer_friendly_deck_without_decks_log() -> None:
    """Verify automatic 30-card friendly deck inference from drawn cards when Decks.log is absent."""
    from hpc_operator.perception.card_catalog import default_catalog

    cat = default_catalog()
    db = cat.raw_cards_dict()
    engine = DeckTrackerEngine(log_root="", cards_by_id=db)
    engine._archetype._ensure_local_catalog()
    # Pick any built-in Standard deck to simulate drawing 3 non-created cards from it without Decks.log
    sample_cls = next(iter(engine._archetype._by_class.keys()))
    sample_deck = engine._archetype._by_class[sample_cls][0]
    distinct_cards = sorted(sample_deck["card_set"])[:3]
    hero_cid_map = {
        "MAGE": "HERO_08",
        "DEATHKNIGHT": "HERO_11",
        "DEMONHUNTER": "HERO_10",
        "DRUID": "HERO_06",
        "HUNTER": "HERO_05",
        "PALADIN": "HERO_04",
        "PRIEST": "HERO_09",
        "ROGUE": "HERO_03",
        "SHAMAN": "HERO_02",
        "WARLOCK": "HERO_07",
        "WARRIOR": "HERO_01",
    }
    hero_cid = hero_cid_map[sample_cls]

    state = LogState()
    lines = [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000006 GameState.DebugPrintGame() - GameType=GT_RANKED",
        "D 12:00:00.0000007 GameState.DebugPrintGame() - FormatType=FT_STANDARD",
        f"D 12:00:00.0000008 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=4 CardID={hero_cid}",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000011 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=5 CardID=HERO_08",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000015 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
    ]
    for idx, cid in enumerate(distinct_cards, start=20):
        lines.extend([
            f"D 12:00:00.0000020 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID={idx} CardID={cid}",
            "D 12:00:00.0000021 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
            "D 12:00:00.0000022 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
            "D 12:00:00.0000023 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        ])
    lines.append("D 12:00:00.0000099 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=BEGIN_MULLIGAN ")
    _feed_lines(lines, state, engine)

    snap = engine.snapshot(state)
    assert snap["player"]["deck_resolved"] is True
    assert snap["player"]["deck_inferred"] is True
    assert snap["player"]["deck_name"].startswith("反推 · ")
    assert len(snap["player"]["cards"]) >= 15


def test_bombs_and_plagues_injected_as_card_rows_in_both_player_and_opponent_decks() -> None:
    """Verify revealed and hidden (CREATOR_DBID-only) Bombs/Plagues appear as real card rows in BOTH deck piles."""
    db = _sample_cards_db()
    db.update({
        "DAL_060": {
            "id": "DAL_060",
            "dbfId": 51735,
            "name": "发条地精",
            "type": "MINION",
            "cardClass": "WARRIOR",
            "cost": 3,
            "text": "<b>战吼：</b>将一张“炸弹”牌洗入你对手的牌库。当抽到“炸弹”时，便会受到5点伤害。",
            "collectible": True,
        },
        "BOT_511t": {
            "id": "BOT_511t",
            "dbfId": 48754,
            "name": "炸弹",
            "type": "SPELL",
            "cardClass": "NEUTRAL",
            "cost": 5,
            "mechanics": ["TOPDECK"],
            "text": "<b>抽到时施放</b>\n你受到5点伤害。",
        },
        "TTN_736": {
            "id": "TTN_736",
            "dbfId": 98283,
            "name": "兵主之杖",
            "type": "WEAPON",
            "cardClass": "DEATHKNIGHT",
            "cost": 1,
            "text": "在你的英雄攻击后，随机将一张疫病牌洗入你对手的牌库。",
            "collectible": True,
        },
        "TTN_450t2": {
            "id": "TTN_450t2",
            "dbfId": 97271,
            "name": "邪恶疫病",
            "type": "SPELL",
            "cardClass": "DEATHKNIGHT",
            "cost": 1,
            "mechanics": ["TOPDECK"],
            "text": "<b>抽到时施放</b>\n受到2点伤害。为你的对手召唤一个2/2的亡灵。",
        },
        "BE_044e": {
            "id": "BE_044e",
            "name": "已拼装",
            "type": "ENCHANTMENT",
            "cardClass": "NEUTRAL",
            "cost": 0,
        },
    })

    state = LogState()
    engine = DeckTrackerEngine(cards_by_id=db)
    _feed_lines([
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
    ], state, engine)
    engine.set_initial_deck(["CS2_029", "CS2_024"], deck_name="测试套牌")
    _feed_lines([
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
        "D 12:00:00.0000006 GameState.DebugPrintGame() - GameType=GT_RANKED",
        "D 12:00:00.0000007 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=4 CardID=HERO_01",
        "D 12:00:00.0000008 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000009 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000010 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000011 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=5 CardID=HERO_11",
        "D 12:00:00.0000012 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000013 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
        "D 12:00:00.0000014 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
        "D 12:00:00.0000015 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=10 CardID=CS2_029",
        "D 12:00:00.0000016 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000017 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:00.0000018 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        "D 12:00:00.0000019 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=11 CardID=",
        "D 12:00:00.0000020 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000021 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:00.0000022 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=21 CardID=",
        "D 12:00:00.0000023 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000024 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:00.0000025 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=BEGIN_MULLIGAN ",
        "D 12:00:00.0000026 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=NUM_TURNS_IN_PLAY value=2 ",
        "D 12:00:00.0000027 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION ",
        # 1) Opponent shuffles an UNREVEALED Plague (CardID="", CREATOR_DBID=98283 Staff of the Primus) into OUR deck!
        "D 12:00:01.0000001 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=80 CardID=",
        "D 12:00:01.0000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:01.0000003 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:01.0000004 GameState.DebugPrintPower() -         tag=CREATOR_DBID value=98283",
        "D 12:00:01.0000005 GameState.DebugPrintPower() -         tag=CASTS_WHEN_DRAWN value=1",
        # 2) We shuffle 2 Bombs (1 revealed BOT_511t, 1 unrevealed CREATOR_DBID=51735 Clockwork Goblin) into OPPONENT's deck!
        "D 12:00:02.0000001 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=90 CardID=BOT_511t",
        "D 12:00:02.0000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:02.0000003 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
        "D 12:00:02.0000004 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:02.0000005 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=91 CardID=",
        "D 12:00:02.0000006 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:02.0000007 GameState.DebugPrintPower() -         tag=ZONE value=DECK",
        "D 12:00:02.0000008 GameState.DebugPrintPower() -         tag=CREATOR_DBID value=51735",
        # 3) Opponent enchantment (BE_044e, without explicit CARDTYPE tag yet) must NEVER pollute opponent.cards!
        "D 12:00:03.0000000 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=99 CardID=",
        "D 12:00:03.0000001 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=99 CardID=BE_044e",
        "D 12:00:03.0000002 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:03.0000003 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
    ], state, engine)

    snap = engine.snapshot(state)
    # Friendly deck pile includes the unrevealed Plague as an explicit card row (`疫病`, TTN_450t2 art, is_hazard=True)!
    my_haz_rows = [c for c in snap["player"]["cards"] if c.get("created_in_deck")]
    assert len(my_haz_rows) == 1
    assert my_haz_rows[0]["card_id"] == "TTN_450t2"
    assert my_haz_rows[0]["name_zh"] == "疫病"
    assert my_haz_rows[0]["is_hazard"] is True
    assert snap["player"]["odds"]["hazard_count"] == 1
    assert snap["player"]["odds"]["hazard_summary"] == "疫病×1"

    # Opponent deck pile ALSO includes the 2 Bombs as a real card row (`炸弹`, count=2, created_in_deck=True, is_hazard=True)!
    oppo_cards = snap["opponent"]["cards"]
    assert all(c["card_id"] != "BE_044e" for c in oppo_cards)
    oppo_bombs = [c for c in oppo_cards if c["card_id"] == "BOT_511t" and c.get("created_in_deck")]
    assert len(oppo_bombs) == 1
    assert oppo_bombs[0]["name_zh"] == "炸弹"
    assert oppo_bombs[0]["count"] == 2
    assert oppo_bombs[0]["is_hazard"] is True


def test_non_dk_class_suppresses_corpse_counter_and_arena_high_wins_decodes_top_only(monkeypatch, tmp_path: Path) -> None:
    """Verify non-DK classes (e.g. Mage) don't show spurious corpse counters and Arena high-wins sorts before decoding."""
    import json
    from hpc_operator.perception.tracker import archetype as arch_mod
    from hpc_operator.perception.tracker.counters import MatchCountersTracker

    db = _sample_cards_db()
    ctr = MatchCountersTracker(db.get)
    st = LogState()
    for ln in [
        "D 12:00:00.0000001 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000002 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000003 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000004 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 12:00:00.0000005 GameState.DebugPrintPower() -         tag=CORPSES value=3",
        "D 12:00:00.0000006 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]",
    ]:
        evt = log_op.parse_line(ln)
        if evt is not None:
            update_state(st, evt)
    mage_items = {c["key"]: c for c in ctr.counters_snapshot(st, my_hero_class="MAGE", deck_card_ids=["CS2_029"])}
    assert "corpses" not in mage_items
    dk_items = {c["key"]: c for c in ctr.counters_snapshot(st, my_hero_class="DEATHKNIGHT", deck_card_ids=[])}
    assert "corpses" in dk_items

    # Arena high-wins pre-sort: 200 raw rows with limit=3 must NOT decode all 200 deckstrings
    decode_calls = 0
    orig_decode = arch_mod.decode_hearthstone_deckstring

    def counting_decode(code: str):
        nonlocal decode_calls
        if code == "AAECAf0EAA==":
            decode_calls += 1
        return orig_decode(code)

    monkeypatch.setattr(arch_mod, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(arch_mod, "decode_hearthstone_deckstring", counting_decode)
    sample_runs = [
        {
            "id": f"r-{i}",
            "playerClass": "MAGE",
            "wins": 12 if i < 5 else 8,
            "losses": 0 if i < 5 else 3,
            "deckScore": float(80 - (i % 10)),
            "creationDate": f"2026-12-29T00:{i % 60:02d}:00Z",
            "decklist": "AAECAf0EAA==",
        }
        for i in range(200)
    ]
    (tmp_path / "firestone_arena_high_wins.json").write_text(
        json.dumps({"_fetched_at": 9999999999.0, "runs": sample_runs}),
        encoding="utf-8",
    )
    res = arch_mod.fetch_arena_high_win_runs(hero_class="ALL", limit=3)
    assert res["ok"] is True
    assert res["total_available"] == 200
    assert len(res["runs"]) == 3
    assert all(r["wins"] == 12 for r in res["runs"])
    assert decode_calls <= 6

