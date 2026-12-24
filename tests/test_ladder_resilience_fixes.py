"""Regression tests for 2026-12-23 ladder automation session fixes."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from hpc_operator.actuator import click_driver, fsm_action, manual_controller
from hpc_operator.core.adapters.input.humanization.targeting import (
    END_TURN_BOX,
    END_TURN_RETRY_BOXES,
)
from hpc_operator.core.adapters.legacy.actions import EndTurnAction
from hpc_operator.core.adapters.legacy.recommendation import (
    RecommendationStateError,
    adapt_action,
)
from hpc_operator.core.application.recommendation_flow import (
    FlowStepResult,
    FlowStepStatus,
)
from hpc_operator.core.domain import ActionKind, ProposedAction, SlotRef
from hpc_strategies.hsbox.box_api import health as box_health_mod
from hpc_strategies.hsbox.box_api.reader import (
    BATTLE_REQUIRED_HINTS,
    BoxApiRecommendationReader,
    BoxDomSource,
)
from hpc_strategies.hsbox.ocr.stable_reader import OcrRejectedError


# ---------------------------------------------------------------------------
# 1. END_TURN retry anti-occlusion & click interception visibility
# ---------------------------------------------------------------------------


def test_end_turn_retry_shifts_left_cancels_first_and_returns_status(monkeypatch):
    calls = []
    monkeypatch.setattr(click_driver.time, "sleep", lambda _s: None)
    monkeypatch.setattr(click_driver, "cancel_click", lambda: calls.append(("cancel",)))
    monkeypatch.setattr(
        click_driver,
        "_click_battle_box",
        lambda box, fallback_xy=None: calls.append(("battle_box", box, fallback_xy)) or True,
    )
    monkeypatch.setattr(
        click_driver,
        "left_click",
        lambda x, y, *a, **kw: calls.append(("left_click", x, y)) or True,
    )

    assert click_driver.end_turn(0) is True
    assert calls[-1] == ("battle_box", END_TURN_BOX, (1560, 500))

    calls.clear()
    assert click_driver.end_turn(1) is True
    assert calls[0] == ("cancel",)
    assert calls[1][0] == "battle_box"
    assert calls[1][1] == END_TURN_RETRY_BOXES[0]
    assert END_TURN_RETRY_BOXES[0].center[0] < END_TURN_BOX.center[0]

    calls.clear()
    assert click_driver.end_turn(2) is True
    assert calls[0] == ("cancel",)
    assert calls[1][0] == "left_click"
    cx, cy = END_TURN_RETRY_BOXES[1].center
    assert calls[1][1:] == (int(cx), int(cy))


def test_manual_controller_end_turn_reports_blocked_false_and_keeps_none_compat():
    class _BlockedExec:
        def __init__(self):
            self.attempts = []

        def end_turn(self, retry_attempt=0):
            self.attempts.append(retry_attempt)
            return False

    blocked = _BlockedExec()
    ctrl = manual_controller.ManualController(output_func=lambda _m: None, executor=blocked)
    res = ctrl.execute(EndTurnAction(), SimpleNamespace(is_my_turn=True), retry_attempt=1)
    assert res.executed is False
    assert blocked.attempts == [1]

    class _LegacyExec:
        def __init__(self):
            self.called = 0

        def end_turn(self):
            self.called += 1
            return None

    legacy = _LegacyExec()
    ctrl2 = manual_controller.ManualController(output_func=lambda _m: None, executor=legacy)
    res2 = ctrl2.execute(EndTurnAction(), SimpleNamespace(is_my_turn=True), retry_attempt=2)
    assert res2.executed is True
    assert legacy.called == 1


def test_click_button_warns_when_target_point_blocked(monkeypatch):
    warnings = []
    monkeypatch.setattr(click_driver, "_BLOCKED_CLICK_WARN_AT", {})
    monkeypatch.setattr(click_driver, "get_HS_hwnd", lambda: 12345)
    monkeypatch.setattr(click_driver, "point_targets_hearthstone", lambda x, y, h: False)
    monkeypatch.setattr(click_driver, "_describe_blocking_window", lambda x, y: "「炉石盒子」(HSAng.exe)")
    monkeypatch.setattr(click_driver, "warn_print", lambda msg: warnings.append(msg))

    ok = click_driver.click_button(2520, 1057, click_driver.Button.left, require_hearthstone=True)
    assert ok is False
    assert len(warnings) == 1
    assert "点击拦截" in warnings[0]
    assert "HSAng.exe" in warnings[0]


# ---------------------------------------------------------------------------
# 2. BoxDomSource progressive backoff + BoxApiRecommendationReader resilience
# ---------------------------------------------------------------------------


def test_box_dom_source_progressive_backoff_and_persistent_outage():
    now = [100.0]
    source = BoxDomSource(port=9222, timeout=0.5, clock=lambda: now[0], retry_seconds=8.0)

    def _fail_list(*_a, **_kw):
        raise TimeoutError("timed out")

    with patch("hpc_strategies.hsbox.box_api.reader.list_pages", side_effect=_fail_list):
        # 1st fail -> 2.0s backoff
        assert source.read_text(BATTLE_REQUIRED_HINTS) == ""
        assert source.consecutive_failures == 1
        assert source._next_probe == pytest.approx(102.0)

        # Within 2.0s backoff -> skipped without incrementing failures
        now[0] = 101.0
        assert source.read_text(BATTLE_REQUIRED_HINTS) == ""
        assert source.consecutive_failures == 1

        # 2nd fail at t=102 -> 4.0s backoff
        now[0] = 102.1
        assert source.read_text(BATTLE_REQUIRED_HINTS) == ""
        assert source.consecutive_failures == 2
        assert source._next_probe == pytest.approx(106.1)

        # 3rd fail at t=107 -> capped at 8.0s
        now[0] = 107.0
        assert source.read_text(BATTLE_REQUIRED_HINTS) == ""
        assert source.consecutive_failures == 3
        assert source._next_probe == pytest.approx(115.0)
        assert not source.is_cdp_persistently_unavailable(min_seconds=60.0, min_failures=4)

        # 4th fail after > 60s -> persistently unavailable
        now[0] = 165.0
        assert source.read_text(BATTLE_REQUIRED_HINTS) == ""
        assert source.consecutive_failures == 4
        assert source.is_cdp_persistently_unavailable(min_seconds=60.0, min_failures=4)

    # Recovery clears consecutive failures immediately
    now[0] = 180.0
    pages = [{"url": "https://hs-web-embed.lushi.163.com/client-jipaiqi/ladder", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/1"}]
    with patch("hpc_strategies.hsbox.box_api.reader.list_pages", return_value=pages), \
         patch.object(BoxDomSource, "_evaluate_page", return_value="结束回合"):
        assert source.read_text(BATTLE_REQUIRED_HINTS) == "结束回合"
        assert source.consecutive_failures == 0
        assert source.failed_since == 0.0
        assert not source.is_cdp_persistently_unavailable(min_seconds=60.0, min_failures=4)


def test_box_reader_retries_empty_dom_before_ocr_fallback():
    class _FlakyEmptyDom(BoxDomSource):
        def __init__(self):
            super().__init__(retry_seconds=8.0)
            self.calls = 0

        def read_text(self, prefer_hints=()):
            self.calls += 1
            self.last_error = ""
            # First frame empty (panel redrawing), next two frames stable
            return "" if self.calls == 1 else "结束回合"

    class _CountingFallback:
        def __init__(self):
            self.backend = SimpleNamespace()
            self.calls = 0

        def read(self, frame_supplier, roi_supplier):
            self.calls += 1
            raise AssertionError("OCR fallback must not run when DOM settles on retry")

    dom = _FlakyEmptyDom()
    fb = _CountingFallback()
    reader = BoxApiRecommendationReader(
        config=None,
        fallback=fb,
        source=dom,
        required_hints=BATTLE_REQUIRED_HINTS,
        stable_interval_seconds=0.0,
        stable_attempts=4,
        allow_ocr_fallback=True,
    )
    ev = reader.read(lambda: SimpleNamespace(frame_id="f1"), lambda: (0, 0, 10, 10))
    assert ev.normalized_text == "结束回合"
    assert ev.backend == "box_dom"
    assert fb.calls == 0
    assert dom.calls == 3


def test_box_reader_skips_cold_paddle_ocr_in_dom_only_mode(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")

    class _DeadDom(BoxDomSource):
        def read_text(self, prefer_hints=()):
            self.last_error = "timed out"
            return ""

    class _ColdPaddleFallback:
        def __init__(self):
            self.backend = SimpleNamespace(
                engine=None,
                engine_factory=None,
                _use_apple_vision=False,
            )
            self.read_calls = 0

        def read(self, frame_supplier, roi_supplier):
            self.read_calls += 1
            return "SHOULD_NOT_LOAD_COLD_PADDLE"

    fb = _ColdPaddleFallback()
    reader = BoxApiRecommendationReader(
        config=None,
        fallback=fb,
        source=_DeadDom(),
        required_hints=BATTLE_REQUIRED_HINTS,
        stable_interval_seconds=0.0,
        allow_ocr_fallback=True,
        skip_cold_ocr_fallback=True,
    )
    with pytest.raises(OcrRejectedError, match="recommendation_not_stable"):
        reader.read(lambda: SimpleNamespace(frame_id="f1"), lambda: (0, 0, 10, 10))
    assert fb.read_calls == 0

    # Once OCR engine is already warm, fallback is still allowed
    fb.backend.engine = object()
    assert reader.read(lambda: SimpleNamespace(frame_id="f2"), lambda: (0, 0, 10, 10)) == "SHOULD_NOT_LOAD_COLD_PADDLE"
    assert fb.read_calls == 1


# ---------------------------------------------------------------------------
# 3. Hand card playability guard (prevents stale OCR dragging 7-mana card at 2 mana)
# ---------------------------------------------------------------------------


def _make_play_state(power_options):
    card = SimpleNamespace(
        entity_id="30",
        card_id="END_004",
        name="愤怒残魂",
        cardtype="MINION",
        zone_pos=2,
        current_cost=7,
    )
    card1 = SimpleNamespace(
        entity_id="18",
        card_id="CORE_RLK_121",
        name="死亡侍僧",
        cardtype="MINION",
        zone_pos=1,
        current_cost=1,
    )
    return SimpleNamespace(
        game_num_turns_in_play=2,
        is_my_turn=True,
        my_player_id="1",
        my_hand_cards=[card1, card],
        my_minions=[],
        my_locations=[],
        oppo_minions=[],
        oppo_locations=[],
        my_hero=SimpleNamespace(entity_id="68", name="伯瓦尔"),
        oppo_hero=SimpleNamespace(entity_id="70", name="麦迪文"),
        power_options=power_options,
        discover_choice_count=None,
        discover_choice_pending=False,
        general_choice_cards={},
        general_choice_entity_ids={},
    )


def test_adapt_play_card_blocks_unplayable_mana_or_full_board_from_power_options():
    proposed = ProposedAction(
        action_id="a1",
        frame_id="f1",
        created_at=1.0,
        action=ActionKind.PLAY_CARD,
        raw_instruction="打出2号位随从",
        normalized_instruction="打出2号位随从",
        source=SlotRef("hand_slot", "friendly", 2),
        destination=SlotRef("board_gap", "friendly", 1),
        card_type="MINION",
        turn_number=2,
        log_revision=10,
        ocr_confidence=0.9,
        semantic_confidence=1.0,
    )
    state_mana = _make_play_state({
        "30": {"entity_id": "30", "card_id": "END_004", "player": "1", "error": "REQ_ENOUGH_MANA"},
    })
    with pytest.raises(RecommendationStateError, match="card_not_playable:req_enough_mana"):
        adapt_action(proposed, state_mana)

    state_cap = _make_play_state({
        "30": {"entity_id": "30", "card_id": "END_004", "player": "1", "error": "REQ_MINION_CAP"},
    })
    with pytest.raises(RecommendationStateError, match="card_not_playable:req_minion_cap"):
        adapt_action(proposed, state_cap)

    # Playable (error=NONE) and empty power_options (mocks) both pass cleanly
    state_ok = _make_play_state({
        "30": {"entity_id": "30", "card_id": "END_004", "player": "1", "error": "NONE"},
    })
    adapted_ok = adapt_action(proposed, state_ok)
    assert adapted_ok.source_entity_id == "30"

    adapted_empty = adapt_action(proposed, _make_play_state({}))
    assert adapted_empty.source_entity_id == "30"

    # TRADE_CARD must NOT be blocked even if normal PLAY has REQ_ENOUGH_MANA
    trade = ProposedAction(
        action_id="a2",
        frame_id="f1",
        created_at=1.0,
        action=ActionKind.TRADE_CARD,
        raw_instruction="交易2号位卡牌",
        normalized_instruction="交易2号位卡牌",
        source=SlotRef("hand_slot", "friendly", 2),
        turn_number=2,
        log_revision=10,
        ocr_confidence=0.9,
        semantic_confidence=1.0,
    )
    adapted_trade = adapt_action(trade, state_mana)
    assert adapted_trade.source_entity_id == "30"


# ---------------------------------------------------------------------------
# 4. Diagnostic ping-pong throttle & CDP /json/list probe
# ---------------------------------------------------------------------------


def test_battle_step_does_not_ping_pong_unsupported_or_already_consumed(monkeypatch):
    outputs = []
    monkeypatch.setattr(fsm_action, "last_automation_diagnostic", None)
    monkeypatch.setattr(fsm_action, "_my_turn_active", False)
    monkeypatch.setattr(fsm_action, "_concede_triggered", False)
    monkeypatch.setattr(fsm_action, "runtime_strategy_override", None)
    monkeypatch.setattr(fsm_action, "_sync_human_like_hand_events", lambda _s: None)
    monkeypatch.setattr(fsm_action, "_maybe_surrender_by_rules", lambda: None)
    monkeypatch.setattr(fsm_action, "_strategy_concede_reason", lambda _s: None)
    monkeypatch.setattr(fsm_action, "_decision_engine", None)
    monkeypatch.setattr(fsm_action, "_scan_tick", lambda force=False: None)
    monkeypatch.setattr(fsm_action, "_player_turn_ready", lambda _s: True)
    monkeypatch.setattr(fsm_action, "_maybe_concede", lambda _s: False)
    monkeypatch.setattr(fsm_action, "_maybe_send_lethal_emote", lambda _s: None)
    monkeypatch.setattr(fsm_action.manual_controller, "output", lambda msg: outputs.append(msg))

    fake_flow = SimpleNamespace(
        box_ai=True,
        pending_action=None,
        run_player_turn_step=lambda: FlowStepResult(
            FlowStepStatus.RETRY, "OcrRejectedError:box_recommendation_unsupported"
        ),
    )
    monkeypatch.setattr(fsm_action, "recommendation_flow", fake_flow)
    snap = SimpleNamespace(is_end=False, is_my_turn=True, game_num_turns_in_play=21)

    for _ in range(10):
        fsm_action._run_automatic_battle_step_with_snapshot(snap)

    unsupported_lines = [m for m in outputs if "暂未适配" in m]
    my_turn_lines = [m for m in outputs if "轮到己方操作" in m]
    assert len(unsupported_lines) == 1
    assert len(my_turn_lines) == 1


def test_probe_cdp_ready_checks_json_list(monkeypatch):
    class _Resp:
        def __init__(self, payload, status=200):
            self.status = status
            self._payload = payload

        def read(self, _n=-1):
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _Opener:
        def __init__(self, payload, url_log):
            self._payload = payload
            self._url_log = url_log

        def open(self, url, timeout=1.5):
            self._url_log.append(url)
            return _Resp(self._payload)

    urls = []
    with patch("urllib.request.build_opener", return_value=_Opener(json.dumps([]).encode(), urls)):
        assert box_health_mod._probe_cdp_ready(9222) is True
        assert urls[-1].endswith("/json/list")

    with patch("urllib.request.build_opener", return_value=_Opener(json.dumps({"not": "a list"}).encode(), urls)):
        assert box_health_mod._probe_cdp_ready(9222) is False


def test_warn_if_box_cdp_degraded_throttles_warnings(monkeypatch):
    warnings = []
    now = [200.0]
    source = BoxDomSource(port=9222, clock=lambda: now[0], retry_seconds=8.0)
    source.consecutive_failures = 5
    source.failed_since = 120.0
    source.last_error = "timed out"

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(fsm_action, "_box_cdp_degraded_warned_at", 0.0)
    monkeypatch.setattr(fsm_action, "_box_dom_dom_reader", SimpleNamespace(source=source))
    monkeypatch.setattr(fsm_action, "_box_dom_mulligan_reader", None)
    monkeypatch.setattr(fsm_action, "recommendation_flow", SimpleNamespace(box_ai=True))
    monkeypatch.setattr(fsm_action, "warn_print", lambda msg: warnings.append(msg))
    monkeypatch.setattr(fsm_action.time, "monotonic", lambda: now[0])

    assert fsm_action._warn_if_box_cdp_degraded() is True
    assert len(warnings) == 1
    assert "盒子警告" in warnings[0]

    # Within 60s cooldown -> still returns True but does not spam warnings
    now[0] = 220.0
    assert fsm_action._warn_if_box_cdp_degraded() is True
    assert len(warnings) == 1


# ---------------------------------------------------------------------------
# 5. Prepare/Trade single continuous drag + post-drop cancel retreat & board-slot log parity
# ---------------------------------------------------------------------------


def test_windows_trade_card_uses_single_continuous_drag_and_settles_with_cancel():
    from contextlib import nullcontext

    events = []
    sleeps = []

    class _ClickStub:
        _IS_MACOS = False
        hearthstone_action_session = staticmethod(lambda **_kw: nullcontext())
        action_cancellation = staticmethod(lambda *_a, **_kw: nullcontext())

        def drag_card_to_deck_from_hand(self, card_index, card_num):
            events.append(("drag_from_hand", card_index, card_num))
            return True

        def choose_card(self, card_index, card_num):
            events.append(("choose_card", card_index, card_num))

        def drag_card_to_deck(self):
            events.append(("drag_card_to_deck",))

        def cancel_click(self):
            events.append(("cancel_click",))

    exec_ = manual_controller.ClickExecutor(
        click_module=_ClickStub(),
        sleep_func=lambda s: sleeps.append(s),
    )
    exec_.trade_card(3, 5)
    assert events == [("drag_from_hand", 3, 5), ("cancel_click",)]
    assert sleeps == [pytest.approx(0.18)]

    # Fallback path when click stub has no drag_card_to_deck_from_hand
    events.clear()
    sleeps.clear()

    class _LegacyClickStub:
        _IS_MACOS = False
        hearthstone_action_session = staticmethod(lambda **_kw: nullcontext())
        action_cancellation = staticmethod(lambda *_a, **_kw: nullcontext())

        def choose_card(self, card_index, card_num):
            events.append(("choose_card", card_index, card_num))

        def drag_card_to_deck(self):
            events.append(("drag_card_to_deck",))

        def cancel_click(self):
            events.append(("cancel_click",))

    exec2 = manual_controller.ClickExecutor(
        click_module=_LegacyClickStub(),
        sleep_func=lambda s: sleeps.append(s),
    )
    exec2.trade_card(1, 4)
    assert events == [("choose_card", 1, 4), ("drag_card_to_deck",), ("cancel_click",)]
    assert sleeps == [pytest.approx(0.18)]


def test_drag_card_to_deck_from_hand_uses_humanized_drag_on_windows(monkeypatch):
    from hpc_operator.core.adapters.input.humanization.targeting import MY_DECK_BOX

    drag_calls = []

    class _FakeHM:
        def drag(self, src, dst, *, button=None, hold_range=None):
            drag_calls.append((src, dst, button, hold_range))
            return ((0.0, 0.0), (1635.0, 640.0))

    monkeypatch.setattr(click_driver, "_IS_MACOS", False)
    monkeypatch.setattr(click_driver, "get_HS_hwnd", lambda: 999)
    monkeypatch.setattr(click_driver, "win32gui", SimpleNamespace(GetForegroundWindow=lambda: 999))
    monkeypatch.setattr(click_driver, "_display_mapping", lambda: None)
    monkeypatch.setattr(click_driver, "_default_mouse_controller", lambda: object())
    monkeypatch.setattr(click_driver, "_humanization_cfg", lambda: SimpleNamespace(enabled=True))
    monkeypatch.setattr(click_driver, "_build_humanized_mouse", lambda **_kw: _FakeHM())

    assert click_driver.drag_card_to_deck_from_hand(2, 4) is True
    assert len(drag_calls) == 1
    src_box, dst_box, btn, hold_range = drag_calls[0]
    assert dst_box == MY_DECK_BOX
    assert src_box.top >= 980.0
    assert btn == click_driver.Button.left
    assert hold_range is not None and hold_range[0] >= 0.85


def test_humanized_cancel_right_click_moves_off_deck_and_end_turn_button(monkeypatch):
    from hpc_operator.core.adapters.input.humanization.targeting import NEUTRAL_REST_BOXES

    for cursor_pos in ((1635.0, 640.0), (1560.0, 500.0), (1522.0, 500.0)):
        clicks = []

        class _FakeHM:
            def _current_client_pos(self):
                return cursor_pos

            def click_in_place(self, **kw):
                clicks.append(("in_place", kw))
                return cursor_pos

            def click(self, target, **kw):
                clicks.append(("move_click", target, kw))
                return target.center

        monkeypatch.setattr(click_driver, "_IN_BATTLE", True)
        monkeypatch.setattr(click_driver, "_humanization_cfg", lambda: SimpleNamespace(enabled=True))
        monkeypatch.setattr(click_driver, "_is_hearthstone_foreground", lambda: True)
        monkeypatch.setattr(click_driver, "_build_humanized_mouse", lambda **_kw: _FakeHM())

        assert click_driver._humanized_safe_cancel_right_click() is True
        assert len(clicks) == 1
        assert clicks[0][0] == "move_click"
        assert clicks[0][1] in NEUTRAL_REST_BOXES


def test_describe_adapted_and_target_label_use_true_board_zone_pos_with_locations():
    from hpc_operator.core.adapters.legacy.recommendation import describe_adapted

    # Friendly board: slot 1 = minion, slot 2 = Location (星界之泉), slot 3 = minion (紫罗兰魔翼鸦)
    # Enemy board: slot 1 = Location (起源熔炉), slot 2 = minion (钢铁魔像), slot 3 = Location (赤红深渊), slot 4 = minion (活体烈焰)
    my_m1 = SimpleNamespace(entity_id="47", card_id="JAIL_321", name="机灵的即兴舞者", cardtype="MINION", zone_pos=1)
    my_loc = SimpleNamespace(entity_id="46", card_id="BE_251", name="星界之泉", cardtype="LOCATION", zone_pos=2)
    my_m2 = SimpleNamespace(entity_id="61", card_id="CORE_DRG_107", name="紫罗兰魔翼鸦", cardtype="MINION", zone_pos=3)

    op_loc1 = SimpleNamespace(entity_id="65", card_id="BE_561", name="起源熔炉", cardtype="LOCATION", zone_pos=1)
    op_m1 = SimpleNamespace(entity_id="101", card_id="BE_561t", name="钢铁魔像", cardtype="MINION", zone_pos=2)
    op_loc2 = SimpleNamespace(entity_id="52", card_id="CORE_REV_990", name="赤红深渊", cardtype="LOCATION", zone_pos=3)
    op_m2 = SimpleNamespace(entity_id="63", card_id="FIR_929", name="活体烈焰", cardtype="MINION", zone_pos=4)

    spell = SimpleNamespace(entity_id="6", card_id="TIME_855", name="奥术弹幕", cardtype="SPELL", zone_pos=1)

    state = SimpleNamespace(
        game_num_turns_in_play=5,
        is_my_turn=True,
        my_player_id="1",
        my_hand_cards=[spell],
        my_minions=[my_m1, my_m2],
        my_locations=[my_loc],
        oppo_minions=[op_m1, op_m2],
        oppo_locations=[op_loc1, op_loc2],
        my_hero=SimpleNamespace(entity_id="68", name="玛里苟斯"),
        oppo_hero=SimpleNamespace(entity_id="70", name="麦格尼·铜须"),
        power_options={},
        discover_choice_count=None,
        discover_choice_pending=False,
        general_choice_cards={},
        general_choice_entity_ids={},
    )

    # 1) Friendly board slot 3 minion attacking enemy board slot 2 minion
    atk = ProposedAction(
        action_id="a-atk",
        frame_id="f1",
        created_at=1.0,
        action=ActionKind.ATTACK,
        raw_instruction="操作3号位随从攻击",
        normalized_instruction="操作3号位随从攻击",
        source=SlotRef("board_slot", "friendly", 3),
        target=SlotRef("board_slot", "enemy", 2),
        turn_number=5,
        log_revision=10,
        ocr_confidence=0.99,
        semantic_confidence=1.0,
    )
    adapted_atk = adapt_action(atk, state)
    assert describe_adapted(adapted_atk, atk, state) == "3号位随从「紫罗兰魔翼鸦」攻击 → 对方2号位随从"
    assert manual_controller.ManualController._target_label(adapted_atk.manual_action.target, state) == "目标：对方2号位"

    # 2) Spell targeting enemy board slot 4 minion (minion collection_index=1, real zone_pos=4)
    cast = ProposedAction(
        action_id="a-spell",
        frame_id="f1",
        created_at=1.0,
        action=ActionKind.PLAY_CARD,
        raw_instruction="打出1号位法术",
        normalized_instruction="打出1号位法术",
        source=SlotRef("hand_slot", "friendly", 1),
        target=SlotRef("board_slot", "enemy", 4),
        card_type="SPELL",
        turn_number=5,
        log_revision=10,
        ocr_confidence=0.99,
        semantic_confidence=1.0,
    )
    adapted_cast = adapt_action(cast, state)
    assert describe_adapted(adapted_cast, cast, state).endswith("→ 对方4号位随从")

    # 3) Friendly location at board slot 2 (location collection_index=0, real zone_pos=2)
    use_loc = ProposedAction(
        action_id="a-loc",
        frame_id="f1",
        created_at=1.0,
        action=ActionKind.USE_LOCATION,
        raw_instruction="操作2号位地标",
        normalized_instruction="操作2号位地标",
        source=SlotRef("board_slot", "friendly", 2),
        turn_number=5,
        log_revision=10,
        ocr_confidence=0.99,
        semantic_confidence=1.0,
    )
    adapted_loc = adapt_action(use_loc, state)
    assert describe_adapted(adapted_loc, use_loc, state) == "使用2号位地标"

    # 4) Fallback when state is None keeps collection_index + 1 compatibility
    assert describe_adapted(adapted_loc, use_loc, None) == "使用1号位地标"


