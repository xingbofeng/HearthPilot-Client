"""#28 回归：未确认动作的重试要「退避 + 换输入路径」。

现场（2026-12-22 18:54，主厨德 T13）：始生怪熊击杀复生嘲讽后，英雄攻击在 16s 内
连打 3 次拖拽全部被客户端吞掉（死亡/复生动画未播完），随后本回合拉黑跳过。
这里锁定两点：
1. 重试前等待按 2^n 递增的退避时间，不再立刻重撞同一动画窗口；
2. 重试时把 retry_attempt 传给执行层，执行层改用点击-点击路径（不再走拖拽）。
"""
from __future__ import annotations

from types import SimpleNamespace

from hpc_operator.actuator import click_driver
from hpc_operator.actuator.manual_controller import ClickExecutor, Target
from hpc_operator.core.adapters.legacy.recommendation import AdaptedAction
from hpc_operator.core.application.recommendation_flow import (
    FlowStepStatus,
    RecommendationFlow,
)
from hpc_operator.core.domain.recommendation import (
    ActionKind,
    ProposedAction,
    SlotRef,
)


def _attack_state():
    hero = SimpleNamespace(entity_id="hero-1", num_attacks_this_turn=0, exhausted=0)
    return SimpleNamespace(
        is_my_turn=True,
        game_num_turns_in_play=13,
        my_hand_cards=[],
        my_minions=[],
        my_locations=[],
        my_hero=hero,
        my_last_mana=0,
        hand_entry_count=0,
        discover_choice_count=None,
        log_revision=100,
    )


def _make_flow(now, executed, *, stopped=lambda: False):
    state = _attack_state()
    rev = [100]

    def proposed():
        return ProposedAction(
            action_id="atk-1",
            frame_id="f",
            created_at=0.0,
            turn_number=13,
            log_revision=rev[0],
            raw_instruction="我方英雄攻击 → 对方1号位随从",
            normalized_instruction="我方英雄攻击 → 对方1号位随从",
            action=ActionKind.ATTACK,
            source=SlotRef("hero", owner="friendly"),
            target=SlotRef("board", owner="enemy", index=1),
        )

    def adapter(act, _state):
        return AdaptedAction(
            SimpleNamespace(attacker=SimpleNamespace(kind="hero"), target=SimpleNamespace(kind="minion")),
            source_entity_id="hero-1",
            target_entity_id=None,
            postcondition="turn_changed",
        )

    class _Planner:
        is_waiting_animation = False

        def plan(self, _state, _mana, stopped=None):
            return [proposed()], 0.6

        def describe(self, act):
            return act.normalized_instruction

    class _Controller:
        output = staticmethod(lambda _msg: None)

        def execute(self, action, _state, *, retry_attempt=0):
            executed.append((now[0], retry_attempt))
            return SimpleNamespace(
                executed=True, recovery_needed=False, cancelled=False, message="已执行攻击。")

    def sleep(seconds):
        now[0] += seconds

    return RecommendationFlow(
        capture=None,
        reader=None,
        parser=None,
        state_supplier=lambda: (state, rev[0]),
        adapter=adapter,
        validator=SimpleNamespace(),
        controller=_Controller(),
        sleep=sleep,
        clock=lambda: now[0],
        stopped=stopped,
        box_ai=False,
        planner=_Planner(),
        pending_timeout=3.0,
        max_pending_retries=2,
        post_action_delay=0.0,
    )


def test_unconfirmed_local_action_backs_off_and_marks_retry_attempt():
    now = [0.0]
    executed: list[tuple[float, int]] = []
    flow = _make_flow(now, executed)

    flow.run_player_turn_step()  # 第一次出手：正常路径 retry_attempt=0
    assert [attempt for _t, attempt in executed] == [0]
    assert flow.pending_action is not None

    # 第 1 次超时：进入退避（3s * 2^1 = 6s），当次不再出手
    now[0] += 3.1
    res = flow.run_player_turn_step()
    assert res.status == FlowStepStatus.OBSERVE
    assert len(executed) == 1
    assert flow._local_retry_not_before - now[0] > 5.5

    # 下一次调用会先睡到退避截止再出手（而不是立刻重击），且 retry_attempt=1
    flow.run_player_turn_step()
    assert [attempt for _t, attempt in executed] == [0, 1]
    assert executed[1][0] >= 9.1
    assert executed[1][0] - executed[0][0] >= 9.0

    # 第 2 次超时：退避翻倍（3s * 2^2 = 12s）
    now[0] += 3.1
    flow.run_player_turn_step()
    assert len(executed) == 2
    assert flow._local_retry_not_before - now[0] > 11.5

    flow.run_player_turn_step()
    assert [attempt for _t, attempt in executed] == [0, 1, 2]
    assert executed[2][0] >= executed[1][0] + 12.0

    # 第 3 次仍超时：达到 max_pending_retries，拉黑跳过本回合
    now[0] += 3.1
    flow.run_player_turn_step()
    assert len(executed) == 3
    assert flow.pending_action is None
    assert flow._local_retry_key is None


def test_retry_backoff_wait_stops_when_cancelled():
    now = [0.0]
    executed: list[tuple[float, int]] = []
    stop = [False]
    flow = _make_flow(now, executed, stopped=lambda: stop[0])
    flow.run_player_turn_step()
    now[0] += 3.1
    flow.run_player_turn_step()  # 进入退避
    stop[0] = True
    res = flow.run_player_turn_step()
    assert res.status == FlowStepStatus.OBSERVE
    assert res.diagnostics == "stopped"
    assert len(executed) == 1


def test_click_driver_force_click_skips_drag_and_uses_click_click(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(click_driver, "_humanized_interact_boxes", lambda *a, **kw: calls.append(
        f"humanized:drag={kw.get('allow_drag', True)}") or False)
    monkeypatch.setattr(click_driver, "_macos_drag_client_points", lambda *a, **kw: calls.append("macos_drag") or True)
    monkeypatch.setattr(click_driver, "_choose_my_hero_attacker", lambda: calls.append("click_hero"))
    monkeypatch.setattr(click_driver, "_choose_attack_target", lambda *a: calls.append("click_target"))
    monkeypatch.setattr(click_driver, "_finish_attack", lambda: calls.append("finish"))
    monkeypatch.setattr(click_driver, "_IS_MACOS", True)

    click_driver.hero_beat_minion(0, 1)
    assert "macos_drag" in calls and "click_hero" not in calls

    calls.clear()
    click_driver.hero_beat_minion(0, 1, force_click=True)
    assert calls == ["humanized:drag=False", "click_hero", "click_target", "finish"]


def test_click_executor_forwards_force_click_to_click_driver():
    seen: list[dict] = []

    class _Click:
        def hero_beat_minion(self, *args, **kwargs):
            seen.append({"args": args, "kwargs": kwargs})

    ex = ClickExecutor(click_module=_Click(), sleep_func=lambda _s: None)
    ex.attack(Target("friendly", "hero", None), Target("enemy", "minion", 0), 0, 1, force_click=True)
    assert seen and seen[0]["kwargs"].get("force_click") is True

    ex.attack(Target("friendly", "hero", None), Target("enemy", "minion", 0), 0, 1)
    assert not seen[1]["kwargs"].get("force_click")


def test_retry_backoff_refreshes_state_and_aborts_on_turn_change():
    now = [0.0]
    executed: list[tuple[float, int]] = []
    flow = _make_flow(now, executed)
    state, _ = flow.state_supplier()

    flow.run_player_turn_step()
    now[0] += 3.1
    flow.run_player_turn_step()  # 进入退避

    # 退避等待期间回合切换到对手：等待结束后应重读状态并中止重试，而非基于旧盘面重击
    orig_sleep = flow.sleep

    def _sleep_and_end_turn(seconds):
        orig_sleep(seconds)
        state.is_my_turn = False

    flow.sleep = _sleep_and_end_turn
    res = flow.run_player_turn_step()
    assert res.status == FlowStepStatus.OBSERVE
    assert res.diagnostics == "opponent_turn"
    assert len(executed) == 1


def test_rpc_get_macos_permissions_returns_200():
    import sys
    from pathlib import Path

    desktop_dir = str(Path(__file__).resolve().parents[1] / "desktop")
    if desktop_dir not in sys.path:
        sys.path.insert(0, desktop_dir)
    from engine import rpc_server

    payload, status = rpc_server.dispatch_request("GET", "/api/macos/permissions")
    assert status == 200
    assert payload.get("ok") is True
    assert isinstance(payload.get("permissions"), dict)
    assert "accessibility" in payload["permissions"] and "screen" in payload["permissions"]
