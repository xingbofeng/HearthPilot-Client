"""Regression tests for 2026-12-26 overnight/morning disconnect and playability fixes."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hpc_operator.actuator import click_driver, fsm_action
from hpc_operator.core.adapters.legacy.recommendation import adapt_action
from hpc_operator.core.application.recommendation_flow import (
    FlowStepStatus,
    RecommendationFlow,
)
from hpc_operator.core.domain import (
    ActionKind,
    ProposedAction,
    SlotRef,
)
from hpc_operator.perception import log_op, log_state
from hpc_strategies.hsbox.box_api import health


def test_windows_enter_hs_uses_direct_battlenet_launch_without_window_click(monkeypatch):
    monkeypatch.setattr(click_driver, "_IS_MACOS", False)
    monkeypatch.setattr(click_driver, "rand_sleep", lambda _s: None)
    monkeypatch.setattr(click_driver, "test_hs_available", lambda: False)
    monkeypatch.setattr(click_driver, "get_battlenet_hwnd", Mock(side_effect=AssertionError("should not click occluded window")))

    calls = []

    def fake_launch(log_root=""):
        calls.append(log_root)
        return {"ok": True, "exe_path": r"C:\Battle.net\Battle.net.exe", "message": "ok"}

    from hpc_operator.guardian import hs_restart

    monkeypatch.setattr(hs_restart, "launch_hearthstone_direct", fake_launch)
    assert click_driver.enter_HS() is True
    assert len(calls) == 1


def test_windows_enter_hs_falls_back_to_window_click_when_direct_launch_fails(monkeypatch):
    monkeypatch.setattr(click_driver, "_IS_MACOS", False)
    monkeypatch.setattr(click_driver, "rand_sleep", lambda _s: None)
    monkeypatch.setattr(click_driver, "test_hs_available", lambda: False)
    monkeypatch.setattr(click_driver, "get_battlenet_hwnd", lambda: 0)

    from hpc_operator.guardian import hs_restart

    monkeypatch.setattr(
        hs_restart,
        "launch_hearthstone_direct",
        lambda _lr="": {"ok": False, "error": "missing"},
    )
    assert click_driver.enter_HS() is False


def test_box_self_healing_recovers_and_enforces_rate_limit(monkeypatch):
    health.reset_box_recovery_budget()
    health.reset_box_fault_tracker()
    monkeypatch.setattr("sys.platform", "win32")

    now = [1000.0]
    launched = []

    def fake_launch(mode, **kwargs):
        launched.append((mode, kwargs.get("force_restart"), kwargs.get("port")))
        return {"ok": True, "action": "restarted", "message": "已重启炉石盒子"}

    # 3 attempts within 10 minutes succeed
    for i in range(3):
        now[0] += 10.0
        ok, detail = health.try_recover_box_runtime(
            "炉石盒子未运行",
            clock=lambda: now[0],
            launch_fn=fake_launch,
        )
        assert ok is True
        assert "已重启" in detail

    assert len(launched) == 3
    assert all(fr is True for _, fr, _ in launched)

    # 4th attempt within the same 10-minute window is blocked by rate limit
    now[0] += 10.0
    ok4, detail4 = health.try_recover_box_runtime(
        "炉石盒子未运行",
        clock=lambda: now[0],
        launch_fn=fake_launch,
    )
    assert ok4 is False
    assert "3/3" in detail4
    assert len(launched) == 3

    # After 10 minutes elapse, budget replenishes
    now[0] += 610.0
    ok5, _ = health.try_recover_box_runtime(
        "炉石盒子未运行",
        clock=lambda: now[0],
        launch_fn=fake_launch,
    )
    assert ok5 is True
    assert len(launched) == 4
    health.reset_box_recovery_budget()


def test_abort_if_box_crashed_self_heals_before_tripping_breaker(monkeypatch):
    monkeypatch.setattr(fsm_action.sys, "platform", "win32")
    monkeypatch.setattr(fsm_action, "effective_uses_box_ai", lambda: True)
    monkeypatch.setattr(fsm_action, "quitting_flag", False)
    monkeypatch.setattr(fsm_action, "stop_after_current_game", False)
    monkeypatch.setattr(fsm_action, "box_stop_reason", "")
    fsm_action.shutdown_event.clear()

    monkeypatch.setattr(health, "box_runtime_fault_error", lambda: "炉石盒子未运行，请手动打开盒子后再开始。")
    monkeypatch.setattr(health, "try_recover_box_runtime", lambda err, **kw: (True, "recovered"))

    assert fsm_action._abort_if_box_crashed(before_queue=False) is False
    assert fsm_action.quitting_flag is False
    assert not fsm_action.shutdown_event.is_set()

    # If recovery fails, circuit breaker trips as expected
    monkeypatch.setattr(health, "try_recover_box_runtime", lambda err, **kw: (False, "failed"))
    assert fsm_action._abort_if_box_crashed(before_queue=False) is True
    assert fsm_action.quitting_flag is True
    assert fsm_action.shutdown_event.is_set()

    # Clean up global flags
    fsm_action.quitting_flag = False
    fsm_action.stop_after_current_game = False
    fsm_action.box_stop_reason = ""
    fsm_action.shutdown_event.clear()


def test_debug_print_options_keeps_playable_option_when_prepare_card_has_duplicate_unplayable_entry():
    """Replays real 2026-12-26 G27T11 Power.log lines for 坑道地卜师 (Prepare card)."""
    st = log_state.LogState()
    st.my_player_id = "1"
    lines = [
        "D 05:45:24.5778984 GameState.DebugPrintOptions() - id=38",
        "D 05:45:24.5778984 GameState.DebugPrintOptions() -   option 0 type=END_TURN mainEntity= error=INVALID errorParam=",
        "D 05:45:24.5778984 GameState.DebugPrintOptions() -   option 1 type=POWER mainEntity=[entityName=坑道地卜师 id=27 zone=HAND zonePos=2 cardId=CATA_EVENT_401 player=1] error=NONE errorParam=",
        "D 05:45:24.5778984 GameState.DebugPrintOptions() -   option 3 type=POWER mainEntity=[entityName=坑道地卜师 id=22 zone=HAND zonePos=4 cardId=CATA_EVENT_401 player=1] error=NONE errorParam=",
        "D 05:45:24.5778984 GameState.DebugPrintOptions() -   option 6 type=POWER mainEntity=[entityName=坑道地卜师 id=27 zone=HAND zonePos=2 cardId=CATA_EVENT_401 player=1] error=REQ_ENOUGH_MANA errorParam=",
        "D 05:45:24.5778984 GameState.DebugPrintOptions() -   option 7 type=POWER mainEntity=[entityName=坑道地卜师 id=22 zone=HAND zonePos=4 cardId=CATA_EVENT_401 player=1] error=REQ_ENOUGH_MANA errorParam=",
        "D 05:45:24.5778984 GameState.DebugPrintOptions() -   option 8 type=POWER mainEntity=[entityName=灼烧之风 id=28 zone=HAND zonePos=5 cardId=FIR_910 player=1] error=REQ_ENOUGH_MANA errorParam=",
    ]
    for line in lines:
        container = log_op.parse_line(line)
        log_state.update_state(st, container)

    assert st.power_options["22"]["error"] == "NONE"
    assert st.power_options["27"]["error"] == "NONE"
    assert "REQ_ENOUGH_MANA" in st.power_options["22"]["all_errors"]
    assert st.power_options["28"]["error"] == "REQ_ENOUGH_MANA"

    # Also verify reverse order (REQ_ENOUGH_MANA first, then NONE -> NONE wins)
    lines_rev = [
        "D 05:45:25.0000000 GameState.DebugPrintOptions() - id=39",
        "D 05:45:25.0000000 GameState.DebugPrintOptions() -   option 1 type=POWER mainEntity=[entityName=坑道地卜师 id=22 zone=HAND zonePos=4 cardId=CATA_EVENT_401 player=1] error=REQ_ENOUGH_MANA errorParam=",
        "D 05:45:25.0000000 GameState.DebugPrintOptions() -   option 2 type=POWER mainEntity=[entityName=坑道地卜师 id=22 zone=HAND zonePos=4 cardId=CATA_EVENT_401 player=1] error=NONE errorParam=",
    ]
    for line in lines_rev:
        log_state.update_state(st, log_op.parse_line(line))
    assert st.power_options["22"]["error"] == "NONE"

    # adapt_action succeeds for playable Prepare card id=22
    card = SimpleNamespace(
        entity_id="22",
        card_id="CATA_EVENT_401",
        name="坑道地卜师",
        cardtype="MINION",
        zone_pos=1,
        current_cost=0,
    )
    snap = SimpleNamespace(
        game_num_turns_in_play=11,
        is_my_turn=True,
        my_player_id="1",
        my_hand_cards=[card],
        my_minions=[],
        my_locations=[],
        oppo_minions=[],
        oppo_locations=[],
        my_hero=SimpleNamespace(entity_id="68", name="玛里苟斯"),
        oppo_hero=SimpleNamespace(entity_id="70", name="苔丝"),
        power_options=st.power_options,
        discover_choice_count=None,
        discover_choice_pending=False,
        general_choice_cards={},
        general_choice_entity_ids={},
    )
    proposed = ProposedAction(
        action_id="p1",
        frame_id="f1",
        created_at=1.0,
        action=ActionKind.PLAY_CARD,
        raw_instruction="打出1号位随从",
        normalized_instruction="打出1号位随从",
        source=SlotRef("hand_slot", "friendly", 1),
        destination=SlotRef("board_gap", "friendly", 1),
        card_type="MINION",
        turn_number=11,
        log_revision=100,
        ocr_confidence=0.95,
        semantic_confidence=1.0,
    )
    adapted = adapt_action(proposed, snap)
    assert adapted.source_entity_id == "22"


def test_player_name_check_ignores_reconnect_chinese_placeholder_ni():
    st = log_state.LogState()
    st.player_names = {"1": "你", "2": "UNKNOWN HUMAN PLAYER"}
    assert log_state.player_name_check(st, my_name="哥的狂鼠贼坑#5367") is None

    st.player_names = {"1": "You", "2": "UNKNOWN HUMAN PLAYER"}
    assert log_state.player_name_check(st, my_name="哥的狂鼠贼坑#5367") is None

    # Real mismatch still reports matched=False
    st.player_names = {"1": "其他玩家#9999", "2": "UNKNOWN HUMAN PLAYER"}
    res = log_state.player_name_check(st, my_name="哥的狂鼠贼坑#5367")
    assert res is not None and res["matched"] is False


@pytest.mark.parametrize("label,own_pid", [("你", "1"), ("You", "2"), ("player", "1")])
def test_rewind_player_snapshot_restores_turn_and_mana(monkeypatch, label, own_pid):
    monkeypatch.setattr(log_state, "MY_NAME", "player#1234")
    state = log_state.LogState()

    def feed(text):
        rec = log_op.parse_line(f"D 23:00:10.5239562 GameState.DebugPrintPower() - {text}")
        assert rec is not None
        log_state.update_state(state, rec)

    feed("CREATE_GAME")
    feed("    GameEntity EntityID=1")
    feed("    Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]")
    feed("    Player EntityID=3 PlayerID=2 GameAccountId=[hi=1 lo=2]")
    state.my_player_id = own_pid
    state.oppo_player_id = "2" if own_pid == "1" else "1"
    state.my_name = "player#1234"
    state.player_names = {own_pid: label, state.oppo_player_id: "UNKNOWN HUMAN PLAYER"}
    feed("    RESET_GAME")
    feed(f"    FULL_ENTITY - Updating {label} CardID=")
    feed(f"        tag=PLAYER_ID value={own_pid}")
    feed("        tag=CURRENT_PLAYER value=1")
    feed("        tag=RESOURCES value=6")
    feed("    FULL_ENTITY - Updating UNKNOWN HUMAN PLAYER CardID=")
    feed(f"        tag=PLAYER_ID value={state.oppo_player_id}")
    feed("        tag=RESOURCES value=5")
    assert state.is_my_turn
    assert state.my_entity.query_tag("RESOURCES") == "6"
    assert state.oppo_entity.query_tag("RESOURCES") == "5"
    assert state.my_entity.query_tag("PLAYER_ID") == own_pid
    if label != "player":
        feed(f"TAG_CHANGE Entity={label} tag=CURRENT_PLAYER value=0 ")
        assert not state.is_my_turn
        assert state.my_name == "player#1234"


def test_persistent_card_not_playable_stalemate_falls_back_to_end_turn():
    now = [100.0]
    card = SimpleNamespace(
        entity_id="22",
        card_id="CATA_EVENT_401",
        name="坑道地卜师",
        cardtype="MINION",
        zone_pos=1,
        current_cost=4,
    )
    state = SimpleNamespace(
        game_num_turns_in_play=11,
        log_revision=50,
        is_my_turn=True,
        my_player_id="1",
        my_hand_cards=[card],
        my_minions=[],
        my_locations=[],
        oppo_minions=[],
        oppo_locations=[],
        my_hero=SimpleNamespace(entity_id="68", name="玛里苟斯"),
        oppo_hero=SimpleNamespace(entity_id="70", name="苔丝"),
        power_options={
            "22": {"entity_id": "22", "card_id": "CATA_EVENT_401", "player": "1", "error": "REQ_ENOUGH_MANA"},
        },
        discover_choice_count=None,
        discover_choice_pending=False,
        general_choice_cards={},
        general_choice_entity_ids={},
    )

    executed = []

    class DummyCapture:
        def capture(self, **_kw):
            return SimpleNamespace(frame_id="f1", image_hash="h1")

        def crop_recommendation(self, frame):
            return frame

    class DummyReader:
        def read(self, supplier, _crop):
            supplier()
            return SimpleNamespace(normalized_text="打出1号位随从", lines=[], text="打出1号位随从\n坑道地卜师")

        def read_frame(self, _f, _c):
            return SimpleNamespace(normalized_text="打出1号位随从", lines=[], text="打出1号位随从\n坑道地卜师")

    class DummyParser:
        def parse(self, _ev, turn, rev):
            return ProposedAction(
                action_id=f"p-{rev}",
                frame_id="f1",
                created_at=1.0,
                action=ActionKind.PLAY_CARD,
                raw_instruction="打出1号位随从",
                normalized_instruction="打出1号位随从",
                source=SlotRef("hand_slot", "friendly", 1),
                destination=SlotRef("board_gap", "friendly", 1),
                card_type="MINION",
                turn_number=turn,
                log_revision=rev,
                ocr_confidence=0.95,
                semantic_confidence=1.0,
            )

    class DummyValidator:
        def validate(self, proposed, adapted, *_args, **_kw):
            return SimpleNamespace(accepted=True, code="ok", value=(adapted, "k"))

    class DummyController:
        def execute(self, action, _state, **_kw):
            executed.append(type(action).__name__)
            return SimpleNamespace(executed=True, cancelled=False, recovery_needed=False, message="ok")

    flow = RecommendationFlow(
        capture=DummyCapture(),
        reader=DummyReader(),
        parser=DummyParser(),
        state_supplier=lambda: (state, 50),
        adapter=adapt_action,
        validator=DummyValidator(),
        controller=DummyController(),
        sleep=lambda _s: None,
        clock=lambda: now[0],
        box_ai=True,
    )

    # First retry starts timer; does NOT immediately end turn
    r1 = flow.run_player_turn_step()
    assert r1.status == FlowStepStatus.RETRY
    assert "card_not_playable:req_enough_mana" in r1.diagnostics
    assert executed == []

    # After 5s: still retries without ending turn
    now[0] += 5.0
    r2 = flow.run_player_turn_step()
    assert r2.status == FlowStepStatus.RETRY
    assert executed == []

    # After 16s total stalemate: triggers EndTurn safety valve to prevent 60s rope & AFK penalty
    now[0] += 11.0
    r3 = flow.run_player_turn_step()
    assert r3.status == FlowStepStatus.EXECUTED
    assert r3.diagnostics == "card_not_playable_end_turn_fallback"
    assert executed == ["EndTurnAction"]
