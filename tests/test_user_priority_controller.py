"""Unit tests for the user-priority anti-mouse-hijacking controller and handoff API."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional
import pytest

from hpc_operator.actuator.user_priority import (
    ForegroundContext,
    STATE_AI_EXECUTING,
    STATE_DISABLED,
    STATE_OPPONENT_IDLE,
    STATE_ROPE_ALERT,
    STATE_TURN_LOCKED,
    STATE_USER_YIELD,
    UserPriorityController,
)
from hpc_operator.core.adapters.legacy.actions import UserYieldInterrupt
from hpc_operator.perception import config as cfg_mod


@dataclass
class _FakeCard:
    entity_id: str
    card_id: str = "CS2_029"


@dataclass
class _FakeMinion:
    entity_id: str
    exhausted: bool = False
    damage: int = 0


@dataclass
class _FakeSnapshot:
    game_generation: int = 1
    game_num_turns_in_play: int = 5
    is_my_turn: bool = True
    is_end: bool = False
    my_hand_cards: list[Any] = field(default_factory=lambda: [_FakeCard("10"), _FakeCard("11")])
    my_minions: list[Any] = field(default_factory=lambda: [_FakeMinion("20")])
    oppo_minions: list[Any] = field(default_factory=list)
    my_used_mana: int = 0
    my_spells_played_this_turn: int = 0
    my_hero: Any = None
    my_hero_power: Any = None
    discover_choice_count: Optional[int] = None
    general_choice_seq: int = 0


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FakeHooks:
    def __init__(self) -> None:
        self.os_idle: Optional[float] = 0.0
        self.cursor: tuple[int, int] = (300, 400)
        self.hs_foreground: bool = False
        self.foreground_ctx = ForegroundContext(
            platform="darwin",
            cursor=(300, 400),
            pid=9999,
            app_name="Code",
            is_hearthstone=False,
        )
        self.restored: list[ForegroundContext] = []

    def get_os_idle_seconds(self) -> Optional[float]:
        return self.os_idle

    def get_cursor_pos(self) -> Optional[tuple[int, int]]:
        return self.cursor

    def set_cursor_pos(self, x: int, y: int) -> bool:
        self.cursor = (x, y)
        return True

    def is_hearthstone_foreground(self) -> bool:
        return self.hs_foreground

    def capture_foreground_context(self) -> Optional[ForegroundContext]:
        return ForegroundContext(
            platform=self.foreground_ctx.platform,
            cursor=self.cursor,
            hwnd=self.foreground_ctx.hwnd,
            pid=self.foreground_ctx.pid,
            app_name=self.foreground_ctx.app_name,
            is_hearthstone=self.hs_foreground,
        )

    def restore_foreground_context(self, ctx: ForegroundContext) -> bool:
        self.restored.append(ctx)
        if ctx.cursor is not None:
            self.cursor = ctx.cursor
        return True


def _make_controller(enabled: bool = True, **overrides: Any):
    clock = _FakeClock(100.0)
    hooks = _FakeHooks()
    cfg = {**cfg_mod.DEFAULT_USER_PRIORITY, "enabled": enabled, **overrides}
    logs: list[str] = []
    ctrl = UserPriorityController(
        clock=clock,
        platform_hooks=hooks,
        config_supplier=lambda: dict(cfg),
        log_fn=logs.append,
    )
    ctrl.configure(cfg)
    ctrl.on_automation_started()
    return ctrl, clock, hooks, logs


def test_disabled_mode_allows_execution_without_touching_context():
    ctrl, _clock, hooks, _logs = _make_controller(enabled=False)
    snap = _FakeSnapshot()
    decision = ctrl.evaluate_my_turn(snap)
    assert decision.allow_execute is True
    assert decision.state == STATE_DISABLED
    ctrl.begin_action_session()
    ctrl.end_action_session()
    ctrl.on_turn_end(snap)
    assert hooks.restored == []


def test_idle_countdown_imminent_warning_execute_and_restore():
    ctrl, clock, hooks, _logs = _make_controller(idle_return_seconds=3.0)
    snap = _FakeSnapshot()

    # User just moved mouse in browser (os_idle = 0.0)
    hooks.os_idle = 0.0
    d0 = ctrl.evaluate_my_turn(snap)
    assert d0.allow_execute is False
    assert d0.state == STATE_USER_YIELD
    assert d0.idle_remaining_seconds == pytest.approx(3.0, abs=0.1)
    assert ctrl.snapshot()["imminent_return"] is False

    # 2.3s later -> remaining 0.7s -> imminent return warning active
    clock.advance(2.3)
    hooks.os_idle = 2.3
    d1 = ctrl.evaluate_my_turn(snap)
    assert d1.allow_execute is False
    assert d1.state == STATE_USER_YIELD
    assert ctrl.snapshot()["imminent_return"] is True

    # User touches keyboard -> countdown resets immediately!
    clock.advance(0.4)
    hooks.os_idle = 0.05
    d2 = ctrl.evaluate_my_turn(snap)
    assert d2.allow_execute is False
    assert d2.idle_remaining_seconds >= 2.8
    assert ctrl.snapshot()["imminent_return"] is False

    # Wait full 3.1s -> grants AI execution and saves browser context
    clock.advance(3.1)
    hooks.os_idle = 3.15
    d3 = ctrl.evaluate_my_turn(snap)
    assert d3.allow_execute is True
    assert d3.state == STATE_AI_EXECUTING

    # Turn finishes -> automatically restores saved browser window & cursor
    ctrl.on_turn_end(snap)
    assert ctrl.snapshot()["state"] == STATE_OPPONENT_IDLE
    assert len(hooks.restored) == 1
    assert hooks.restored[0].pid == 9999
    assert hooks.restored[0].cursor == (300, 400)


def test_mid_action_mouse_yank_interrupts_cleanly_without_teleporting_back():
    ctrl, clock, hooks, _logs = _make_controller(idle_return_seconds=2.0)
    snap = _FakeSnapshot()
    hooks.os_idle = 5.0
    assert ctrl.evaluate_my_turn(snap).allow_execute is True

    ctrl.begin_action_session()
    hooks.hs_foreground = True
    ctrl.mark_hearthstone_focused()
    ctrl.mark_synthetic_cursor(960, 540)
    hooks.cursor = (960, 540)
    # Small jitter stays allowed
    hooks.cursor = (968, 544)
    ctrl.check_mid_action_takeover()

    # User physically yanks mouse away by > 36px
    hooks.cursor = (400, 200)
    with pytest.raises(UserYieldInterrupt):
        ctrl.check_mid_action_takeover()
    ctrl.end_action_session(interrupted=True)

    st = ctrl.snapshot()
    assert st["state"] == STATE_USER_YIELD
    # Because user explicitly yanked mouse, turn end must not teleport their cursor back to old pos
    ctrl.on_turn_end(snap)
    assert hooks.restored == []


def test_manual_in_game_play_auto_locks_turn_and_invalidates_plan():
    ctrl, clock, hooks, _logs = _make_controller(idle_return_seconds=3.0, lock_on_manual_play=True)
    snap1 = _FakeSnapshot(my_used_mana=0, my_hand_cards=[_FakeCard("10"), _FakeCard("11")])
    hooks.os_idle = 0.0
    d1 = ctrl.evaluate_my_turn(snap1)
    assert d1.state == STATE_USER_YIELD
    assert d1.plan_invalidated is False

    # User plays card 10 manually inside Hearthstone -> hand shrinks & mana used increases
    clock.advance(1.0)
    snap2 = _FakeSnapshot(my_used_mana=2, my_hand_cards=[_FakeCard("11")])
    d2 = ctrl.evaluate_my_turn(snap2, pending_action=None)
    assert d2.allow_execute is False
    assert d2.state == STATE_TURN_LOCKED
    assert d2.plan_invalidated is True
    assert ctrl.snapshot()["manual_interventions"] == 1

    # Even after 8s of thinking motionless, turn remains locked!
    clock.advance(8.0)
    hooks.os_idle = 8.0
    d3 = ctrl.evaluate_my_turn(snap2, pending_action=None)
    assert d3.allow_execute is False
    assert d3.state == STATE_TURN_LOCKED

    # Explicit user handoff (`Alt+R` or pill click) immediately returns control & invalidates old plan
    res = ctrl.request_return_to_ai(source="pill")
    assert res["ok"] is True
    d4 = ctrl.evaluate_my_turn(snap2, pending_action=None)
    assert d4.allow_execute is True
    assert d4.state == STATE_AI_EXECUTING
    assert d4.plan_invalidated is True


def test_smart_toggle_and_rope_policies():
    # warn_only policy: alerts on rope without stealing focus
    ctrl, clock, hooks, _logs = _make_controller(
        idle_return_seconds=3.0,
        rope_policy="warn_only",
        rope_threshold_seconds=15.0,
    )
    snap = _FakeSnapshot(game_num_turns_in_play=5)  # 75s turn budget
    hooks.os_idle = 0.0
    assert ctrl.evaluate_my_turn(snap).state == STATE_USER_YIELD

    # Advance 62s -> 13s left <= 15s threshold
    clock.advance(62.0)
    hooks.os_idle = 0.1
    d_rope = ctrl.evaluate_my_turn(snap)
    assert d_rope.allow_execute is False
    assert d_rope.state == STATE_ROPE_ALERT
    assert d_rope.rope_remaining_seconds == pytest.approx(13.0, abs=0.2)

    # Ignore rope for this turn -> switches to quiet turn_locked
    ctrl.request_ignore_rope()
    d_ign = ctrl.evaluate_my_turn(snap)
    assert d_ign.allow_execute is False
    assert d_ign.state == STATE_TURN_LOCKED

    # Smart toggle while locked -> immediately returns to AI
    ctrl.request_toggle(source="hotkey")
    assert ctrl.evaluate_my_turn(snap).allow_execute is True

    # Smart toggle while AI executing -> immediately locks turn
    ctrl.request_toggle(source="hotkey")
    assert ctrl.evaluate_my_turn(snap).state == STATE_TURN_LOCKED

    # force_takeover policy: grants AI takeover on rope when not manually locked
    ctrl2, clock2, hooks2, _logs2 = _make_controller(
        idle_return_seconds=3.0,
        rope_policy="force_takeover",
        rope_threshold_seconds=15.0,
    )
    hooks2.os_idle = 0.0
    assert ctrl2.evaluate_my_turn(snap).state == STATE_USER_YIELD
    clock2.advance(63.0)
    hooks2.os_idle = 0.1
    d_force = ctrl2.evaluate_my_turn(snap)
    assert d_force.allow_execute is True
    assert d_force.state == STATE_AI_EXECUTING


def test_normalize_user_priority_settings_bounds():
    assert cfg_mod.DEFAULT_USER_PRIORITY["enabled"] is True
    out = cfg_mod.normalize_user_priority_settings(
        {
            "enabled": True,
            "idle_return_seconds": 99.0,
            "rope_threshold_seconds": 1.0,
            "rope_policy": "invalid",
            "hotkey": "  Alt+Q  ",
        }
    )
    assert out["enabled"] is True
    assert out["idle_return_seconds"] == 10.0
    assert out["rope_threshold_seconds"] == 5.0
    assert out["rope_policy"] == "warn_only"
    assert out["hotkey"] == "Alt+Q"
