"""Arena safety boundaries. No real input, account, log.config or network access."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest

from engine import arena, automation, resident, schedule, settings, state
from hpc_operator.actuator import arena_runner, battle_entry, click_driver, fsm_action as fsm
from hpc_operator.actuator.arena_runner import ArenaAutomationRunner, ArenaRunConfig
from hpc_operator.perception import config, log_op
from hpc_operator.perception.arena_vision import ArenaVisionPerceiver
from hpc_strategies.arena import HsReplayArenaStatsFeed


@pytest.fixture(autouse=True)
def sandbox(monkeypatch, tmp_path):
    path = tmp_path / "ui_config.json"
    monkeypatch.setattr(config, "CONFIG_PATH", path)
    monkeypatch.setattr(config, "_UI_CONFIG_CACHE", None)
    monkeypatch.setattr(state, "ROOT", tmp_path)
    monkeypatch.setattr(state, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(state, "RUNTIME_LOG", tmp_path / "ui_log_last.txt")
    monkeypatch.setattr(state, "CONFIG_PATH", path)
    monkeypatch.setattr(state, "CTRL", state.Controller())
    monkeypatch.setattr(state, "ENTER_STATE", {"running": False})
    monkeypatch.setattr(state, "RESTART_STATE", {"running": False})
    monkeypatch.setattr(state, "log", lambda *args: None)
    monkeypatch.setattr(resident, "RESIDENT", None)
    monkeypatch.setattr(arena, "_ARENA_STARTING", False)
    monkeypatch.setattr(arena, "_ARENA_THREAD", None)
    monkeypatch.setattr(arena, "_ARENA_RUNNER", None)
    monkeypatch.setattr(arena_runner, "ensure_arena_log_config", lambda: {})
    monkeypatch.setattr(battle_entry, "_CANCEL", threading.Event())
    monkeypatch.setattr(fsm, "shutdown_event", threading.Event())
    monkeypatch.setattr(fsm, "quitting_flag", False)
    monkeypatch.setattr(fsm, "stop_after_current_game", False)
    monkeypatch.setattr(fsm, "runtime_strategy_override", None)
    monkeypatch.setattr(fsm, "FSM_state", "")
    monkeypatch.setattr(fsm, "time_begin", 0.0)
    monkeypatch.setattr(click_driver, "_IN_BATTLE", False)
    monkeypatch.setattr(fsm, "info_print", lambda *args: None)
    monkeypatch.setenv("HPC_HOME", str(tmp_path))
    config.update_ui_config_keys({"name": "Test#1234", "log_root": str(tmp_path), "strategy": "rule:aggro"})
    yield
    try:
        from hpc_operator.actuator.user_priority import get_user_priority_controller

        get_user_priority_controller().on_automation_stopped()
    except Exception:
        pass


@pytest.fixture
def scene(monkeypatch, tmp_path):
    from hpc_operator.viewport import get_screen

    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "stats.json")
    feed.load_from_payload({"data": {"ALL": [{"card_id": "CS2_029", "win_rate": 50, "num_games": 10}]}})
    vision = ArenaVisionPerceiver()
    data = SimpleNamespace(lines=[], clicks=[], menu={}, waits=0, frame=frame)
    monkeypatch.setattr(vision, "warmup_async", lambda: None)
    monkeypatch.setattr(vision, "_recognize_roi", lambda *a, **kw: [(s, .99, pt) for s, pt in data.lines])
    monkeypatch.setattr(battle_entry, "identify", lambda frame: data.menu)
    monkeypatch.setattr(battle_entry, "hearthstone_hwnd", lambda: 1)
    monkeypatch.setattr(get_screen, "focus_hearthstone_if_present", lambda: True)
    monkeypatch.setattr(battle_entry, "capture_client_frame", lambda: (frame, None))
    monkeypatch.setattr(battle_entry, "detect_offline_reconnect_point", lambda frame: None)
    monkeypatch.setattr(battle_entry, "detect_modal_confirm_point", lambda frame: None)

    def sleep(_seconds):
        data.waits += 1
        if data.waits >= 16:
            data.runner.request_stop("test_timeout")

    data.runner = ArenaAutomationRunner(
        ArenaRunConfig(), feed=feed, perceiver=vision,
        click_fn=lambda x, y: data.clicks.append((x, y)) or True, sleep_fn=sleep,
    )
    return data


@pytest.mark.parametrize("lines", [
    ["地下竞技场", "旅店通票", "入场"],
    ["金币", "确定"],
    ["符文石", "确认"],
    ["购买", "确定"],
    ["选择英雄", "旅店通票", "确认"],
    ["普通竞技场", "地下竞技场", "入场"],
])
def test_no_payment_click_without_ticket_permission(scene, lines):
    scene.lines = [(s, (960, 810 if s == lines[-1] else 480)) for s in lines]
    scene.runner.run()
    assert scene.clicks == []


def test_macos_generic_confirm_cannot_bypass_payment_check(scene, monkeypatch):
    scene.lines = [("旅店通票", (960, 400)), ("确定", (960, 810))]
    monkeypatch.setattr(battle_entry, "detect_modal_confirm_point", lambda frame: (960, 810))
    assert scene.runner.run()["stopped_reason"] == "test_timeout"
    assert not scene.clicks


@pytest.mark.parametrize("label", ["金币", "符文石", "购买", "普通竞技场", "旅店通票"])
def test_opt_in_does_not_authorize_money_wrong_mode_or_unknown_quantity(scene, label):
    scene.runner.config.auto_new_ticket = True
    scene.lines = [(label, (850, 420)), ("旅店通票", (930, 550)), ("确认", (960, 810))]
    scene.runner.run()
    assert not scene.clicks


def test_ticket_opt_in_requires_explicit_mode_quantity_and_button(scene):
    scene.runner.config.auto_new_ticket = True
    scene.lines = [("地下竞技场", (900, 420)), ("使用2张旅店通票", (960, 810))]
    scene.runner.run()
    assert scene.clicks == [(960, 810)]


def test_confirmation_requires_previous_hero_action(scene):
    scene.lines = [("选择英雄", (900, 225)), ("确定", (960, 810))]
    scene.runner.run()
    assert not scene.clicks


def test_rescan_after_mode_change_before_another_click(scene):
    scene.lines = [("普通竞技场", (650, 500)), ("地下竞技场", (1180, 500)), ("进入", (960, 810))]

    def select(x, y):
        scene.clicks.append((x, y))
        scene.lines = [("旅店通票", (870, 510)), ("确定", (960, 810))]
        return True

    scene.runner._click_fn = select
    scene.runner.run()
    assert scene.clicks == [(1180, 500)]


@pytest.mark.parametrize("action", ["stop", "cancel", "hotkey"])
def test_stop_interrupts_battle_and_launcher(scene, action, monkeypatch):
    runner = scene.runner
    runner._set_stage("battling")
    monkeypatch.setattr(arena, "_ARENA_RUNNER", runner)
    monkeypatch.setattr(arena, "_ARENA_THREAD", threading.current_thread())
    monkeypatch.setattr(resident, "record_manual_stop", lambda *a, **kw: None)
    if action == "stop":
        arena.api_arena_stop()
    elif action == "cancel":
        automation.api_cancel()
    else:
        automation.on_ctrl_q()
    assert runner.stop_requested
    assert fsm.shutdown_event.is_set() and fsm.quitting_flag
    assert battle_entry.is_cancelled()


def test_cancel_reaches_fsm_even_if_launcher_cancel_fails(scene, monkeypatch):
    scene.runner._set_stage("battling")
    monkeypatch.setattr(battle_entry, "request_cancel", lambda: 1 / 0)
    arena._interrupt_arena_runner(scene.runner, reason="user_cancel")
    assert fsm.shutdown_event.is_set()


def test_cancel_during_first_click_stops_the_physical_click(scene):
    scene.lines = [("传统对战", (960, 330)), ("竞技模式", (960, 482))]

    def delayed_click(x, y):
        arena._interrupt_arena_runner(scene.runner, reason="user_cancel")
        click_driver._wait_delay(0)
        scene.clicks.append((x, y))
        return True

    scene.runner._click_fn = delayed_click
    scene.runner.run()
    assert not scene.clicks
    assert not fsm.shutdown_event.is_set()


def test_stop_before_thread_starts_is_not_lost(scene, monkeypatch):
    monkeypatch.setattr(arena, "_ARENA_RUNNER", scene.runner)
    monkeypatch.setattr(arena, "_ARENA_STARTING", True)
    scene.lines = [("传统对战", (960, 330)), ("竞技模式", (960, 482))]
    arena.cancel_arena_if_running()
    assert scene.runner.run()["stopped_reason"] == "user_cancel"
    assert not scene.clicks


@pytest.mark.parametrize("auto_battle", [False, True])
def test_preexisting_power_log_never_grants_control(scene, monkeypatch, tmp_path, auto_battle):
    scene.runner.config.log_root = str(tmp_path)
    scene.runner.config.auto_battle = auto_battle
    monkeypatch.setattr(fsm, "init", lambda: pytest.fail("unowned game initialized the combat FSM"))
    scene.runner.run()
    assert not scene.clicks


@pytest.mark.parametrize(("lines", "mode"), [
    ([("选择套牌", (500, 200)), ("开始", (1520, 845))], ""),
    ([("开始", (1520, 845))], ""),
    ([], "ACTIVE_DRAFT_DECK"),
    ([("30/30", (1500, 940))], ""),
    ([("30/30", (1500, 940)), ("开始", (1050, 885))], "REDRAFTING"),
])
def test_ready_requires_live_arena_evidence_and_a_visible_button(scene, lines, mode):
    scene.lines = lines
    result = scene.runner.perceiver.inspect_frame(scene.frame, draft_mode_log=mode)
    assert result.screen != "ready_up"


def test_deck_selection_template_vetoes_ready(scene):
    scene.menu = {"state": "deck_select", "start": {"visible": True, "point": (1050, 885)}}
    scene.lines = [("30/30", (1500, 940)), ("开始", (1050, 885))]
    assert scene.runner.perceiver.inspect_frame(scene.frame).screen != "ready_up"


def test_failed_match_click_never_dispatches_battle(scene):
    scene.lines = [("30/30", (1500, 940)), ("开始", (1050, 885))]
    scene.runner._click_fn = lambda *_: False
    scene.runner._battle_runner_fn = lambda: pytest.fail("battle after failed click")
    scene.runner.run()


POWER_START = "D 12:00:00.0000000 GameState.DebugPrintPower() - CREATE_GAME\n"


@pytest.mark.parametrize("kind", ["old", "ranked", "unknown", "arena"])
def test_handoff_only_for_fresh_arena_game(scene, monkeypatch, tmp_path, kind):
    session = tmp_path / "Hearthstone_2026_12_21_12_00_00"
    session.mkdir()
    power = session / "Power.log"
    power.write_text(POWER_START + "GameType=GT_ARENA\n", encoding="utf-8")
    scene.runner.config.log_root = str(tmp_path)
    scene.lines = [("30/30", (1500, 940)), ("开始", (1050, 885))]
    dispatched = []

    def click(*_):
        if kind != "old":
            with power.open("a", encoding="utf-8") as fp:
                fp.write(POWER_START + "D 12:00:00.0000001 GameState.DebugPrintPower() - GameEntity EntityID=1\n")
                if kind != "unknown":
                    fp.write("GameType=GT_ARENA\n" if kind == "arena" else "GameType=GT_RANKED\n")
        return True

    def handoff():
        dispatched.append(True)
        scene.runner.request_stop()

    scene.runner._click_fn = click
    monkeypatch.setattr(fsm, "init", lambda: None)
    monkeypatch.setattr(fsm, "update_log_state", lambda: True)
    monkeypatch.setattr(fsm, "log_state", SimpleNamespace(game_entity_id=1, is_end=False))
    monkeypatch.setattr(scene.runner, "_run_active_arena_match", handoff)
    scene.runner.run()
    assert bool(dispatched) == (kind == "arena")


@pytest.mark.parametrize("action", ["legacy", "enter", "restart", "mode", "concede", "arm", "recover", "schedule", "calibration"])
def test_ladder_entry_points_refuse_arena_owner(action, monkeypatch):
    from hpc_operator.guardian import hs_restart

    monkeypatch.setattr(arena, "_ARENA_STARTING", True)
    monkeypatch.setattr(threading.Thread, "start", lambda _: pytest.fail("started another worker"))
    monkeypatch.setattr(fsm, "init", lambda: pytest.fail("reset arena FSM"))
    monkeypatch.setattr(automation.cfg_mod, "uses_box_ai", lambda *a: pytest.fail("ladder initialization"))
    monkeypatch.setattr(hs_restart, "resolve_paths", lambda _: {"ok": True})
    monkeypatch.setattr(click_driver, "click_mode_option", lambda *a, **kw: pytest.fail("mode click"))
    monkeypatch.setattr(click_driver, "hearthstone_action_session", lambda: pytest.fail("concede click"))
    monkeypatch.setattr(settings, "start_calibration", lambda *_: pytest.fail("calibration started"))
    monkeypatch.setattr(resident, "_RESIDENT_ARM_RUNNING", False)
    if action == "calibration":
        monkeypatch.setattr(settings.sys, "platform", "win32")
    commands = {
        "legacy": schedule._legacy_start,
        "enter": lambda: automation.api_enter_battle()["ok"],
        "restart": lambda: automation.api_restart_hearthstone({"confirm": True})["ok"],
        "mode": lambda: automation.mode_click_inner("standard")["ok"],
        "concede": lambda: automation.api_concede_now()["ok"],
        "arm": resident._arm_dispatch,
        "recover": lambda: resident._recover_dispatch({}),
        "schedule": lambda: schedule.api_schedule({"start": (datetime.now() + timedelta(hours=1)).isoformat()})["ok"],
        "calibration": lambda: settings.api_calibrate()["ok"],
    }
    assert not commands[action]()


@pytest.mark.parametrize("owner", ["enter", "restart", "arm", "schedule", "concede", "mode"])
def test_arena_refuses_existing_ladder_operation(monkeypatch, owner):
    state.ENTER_STATE["running"] = owner == "enter"
    state.RESTART_STATE["running"] = owner == "restart"
    monkeypatch.setattr(resident, "_RESIDENT_ARM_RUNNING", owner == "arm")
    if owner == "schedule":
        state.CTRL.schedule["start"] = datetime.now() + timedelta(minutes=10)
    for name, key in [("_MANUAL_CONCEDE_LOCK", "concede"), ("_MODE_CLICK_LOCK", "mode")]:
        lock = threading.Lock()
        if owner == key:
            lock.acquire()
        monkeypatch.setattr(automation, name, lock)
    monkeypatch.setattr(arena, "ArenaAutomationRunner", lambda *a, **kw: pytest.fail("arena claimed a busy session"))
    assert not arena.api_arena_start({"advising_only": True})["ok"]


def test_legacy_start_reserves_ladder_before_initialization(monkeypatch):
    def check_reservation():
        assert state.CTRL.starting
        raise RuntimeError("initialization aborted")
    monkeypatch.setattr(config, "uses_box_ai", check_reservation)
    with pytest.raises(RuntimeError, match="initialization aborted"):
        automation.start_automation()
    assert not state.CTRL.starting


def test_arena_save_preserves_interleaved_strategy_write(monkeypatch):
    original = arena._sanitize_arena_config

    def interleave(data):
        if data and data.get("arena_mode") == "normal":
            config.update_ui_config_keys({"strategy": "rule:control"})
        return original(data)

    monkeypatch.setattr(arena, "_sanitize_arena_config", interleave)
    assert arena.api_arena_save_config({"arena_mode": "normal"})["ok"]
    assert state.load_config()["strategy"] == "rule:control"
    assert json.loads(state.CONFIG_PATH.read_text(encoding="utf-8"))["strategy"] == "rule:control"


def test_failed_start_does_not_persist_ticket_consent(tmp_path):
    config.update_ui_config_keys({"log_root": str(tmp_path / "missing")})
    before = state.CONFIG_PATH.read_bytes()
    assert not arena.api_arena_start({"auto_new_ticket": True})["ok"]
    assert state.CONFIG_PATH.read_bytes() == before


def test_unreadable_config_is_not_replaced(tmp_path, monkeypatch):
    path = tmp_path / "corrupt.json"
    path.write_text('{"strategy":', encoding="utf-8")
    monkeypatch.setattr(state, "CONFIG_PATH", path)
    assert not arena.api_arena_save_config({"arena_mode": "normal"})["ok"]
    assert path.read_text(encoding="utf-8") == '{"strategy":'


def test_failed_config_write_is_returned_to_caller(monkeypatch):
    def disk_full(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(config._config_store, "update_keys", disk_full)
    assert not arena.api_arena_save_config({"auto_new_ticket": True})["ok"]


@pytest.fixture
def battle(scene, monkeypatch):
    monkeypatch.setattr(fsm, "init", lambda: None)
    monkeypatch.setattr(fsm, "initialize_recommendation_automation", lambda: None)
    monkeypatch.setattr(fsm, "update_log_state", lambda: True)
    ls = SimpleNamespace(is_end=False, game_entity_id=1, game_num_turns_in_play=1)
    monkeypatch.setattr(fsm, "log_state", ls)
    return scene.runner


@pytest.mark.parametrize("exit_kind", ["system_exit", "cancel", "lost_log", "quitting_without_complete"])
def test_interrupted_match_never_counts_or_clicks(battle, monkeypatch, scene, exit_kind):
    fsm.stop_after_current_game = True

    def interrupted():
        if exit_kind == "system_exit":
            fsm.request_immediate_stop()
            raise SystemExit
        if exit_kind == "cancel":
            battle.request_stop()
        if exit_kind == "lost_log":
            fsm.log_state.game_entity_id = 0
        return fsm.FSM_QUITTING_BATTLE

    monkeypatch.setattr(fsm, "Battling", interrupted)
    battle._run_active_arena_match()
    assert battle.snapshot()["matches_played"] == 0
    assert not scene.clicks
    assert battle.stop_requested
    assert not fsm.shutdown_event.is_set()
    assert fsm.stop_after_current_game
    assert fsm.runtime_strategy_override is None


def test_confirmed_result_still_counts_once(battle, monkeypatch):
    def won():
        fsm.log_state.is_end = True
        fsm.log_state.my_entity = SimpleNamespace(query_tag=lambda _: "WON")
        return fsm.FSM_QUITTING_BATTLE

    monkeypatch.setattr(fsm, "Battling", won)
    monkeypatch.setattr(battle, "_dismiss_post_game_to_arena", lambda: None)
    assert battle._run_active_arena_match() is True
    assert battle.snapshot()["matches_played"] == 1


def test_post_game_never_clicks_unknown_or_payment_screens(scene):
    scene.lines = [("旅店通票", (850, 400)), ("确定", (960, 810))]
    scene.runner._dismiss_post_game_to_arena()
    assert not scene.clicks


@pytest.mark.parametrize("source", ["deck", "threshold", "strategy", "engine"])
@pytest.mark.parametrize("is_arena", [True, False])
def test_automatic_surrender_policy_is_scoped_to_ladder(monkeypatch, source, is_arena):
    if is_arena:
        fsm.set_runtime_strategy_override("rule:midrange")
    conceded = []
    monkeypatch.setattr(fsm, "_concede_triggered", False)
    monkeypatch.setattr(fsm, "_my_turn_active", False)
    monkeypatch.setattr(fsm, "_sync_human_like_hand_events", lambda _: None)
    monkeypatch.setattr(fsm, "_maybe_surrender_by_rules", lambda: {"name": "ladder"} if source == "deck" else None)
    monkeypatch.setattr(fsm, "_maybe_concede", lambda _: source == "threshold")
    monkeypatch.setattr(fsm, "_strategy_concede_reason", lambda _: "ladder" if source == "strategy" else None)
    monkeypatch.setattr(fsm, "_decision_engine", SimpleNamespace(consume_concede_request=lambda: source == "engine"))
    monkeypatch.setattr(fsm, "_do_concede", lambda **kwargs: conceded.append(True))
    monkeypatch.setattr(fsm, "_player_turn_ready", lambda _: True)
    monkeypatch.setattr(fsm, "_report_automation_diagnostic", lambda *_: None)
    monkeypatch.setattr(fsm, "recommendation_flow", None)
    monkeypatch.setattr(fsm, "run_manual_battle_step", lambda: None)
    fsm._run_automatic_battle_step_with_snapshot(SimpleNamespace(is_end=False, is_my_turn=True))
    assert bool(conceded) == (not is_arena)


@pytest.mark.parametrize("blocked", [False, True])
def test_debug_snapshot_cannot_break_power_tracking(tmp_path, monkeypatch, blocked):
    monkeypatch.chdir(tmp_path)
    if blocked:
        (tmp_path / "log").write_text("file", encoding="utf-8")
    container = log_op.LogInfoContainer(log_op.LOG_CONTAINER_INFO)
    for body in ("CREATE_GAME", "GameEntity EntityID=1", "tag=STATE value=RUNNING"):
        container.append_info(log_op.parse_line(f"D 12:00:00.0000000 GameState.DebugPrintPower() - {body}"))
    monkeypatch.setattr(fsm, "log_iter", iter([container]))
    monkeypatch.setattr(fsm, "log_state", fsm.LogState())
    monkeypatch.setattr(fsm, "reset_game_session", lambda: None)
    monkeypatch.setattr(fsm, "check_player_name_match", lambda: None)
    monkeypatch.setattr(fsm, "DEBUG_FILE_WRITE", True)
    monkeypatch.setattr(fsm, "_last_snapshot_write", 0)
    assert fsm.update_log_state()
    if not blocked:
        assert (tmp_path / "log" / "game_state_snapshot.txt").is_file()


def test_partial_create_game_does_not_access_missing_game_entity(battle, monkeypatch):
    monkeypatch.setattr(fsm, "log_state", fsm.LogState())
    battle._run_active_arena_match()
    assert battle.snapshot()["matches_played"] == 0


def test_payment_overrides_background_menu_and_reconnect(scene, monkeypatch):
    scene.menu = {"state": "main_menu"}
    scene.lines = [("旅店通票", (900, 430)), ("确定", (960, 810))]
    monkeypatch.setattr(battle_entry, "detect_offline_reconnect_point", lambda _: (960, 810))
    scene.runner.run()
    assert not scene.clicks


def test_hero_rejected_click_does_not_authorize_confirmation(scene):
    scene.runner.config.stability_frames = 1
    scene.lines = [("选择英雄", (845, 135)), ("牧师", (518, 520)), ("法师", (845, 520)), ("战士", (1172, 520))]

    def rejected(x, y):
        scene.clicks.append((x, y))
        scene.lines = [("选择英雄", (845, 135)), ("确认", (960, 815))]
        return False

    scene.runner._click_fn = rejected
    scene.runner.run()
    assert len(scene.clicks) == 1


def test_ready_with_underground_title_is_not_a_mode_selector(scene):
    scene.lines = [("地下竞技场", (870, 220)), ("30/30", (1500, 940)), ("开始", (1050, 885))]
    assert scene.runner.perceiver.inspect_frame(scene.frame).screen == "ready_up"


def test_non_arena_log_after_click_does_not_retry_matching(scene, tmp_path, monkeypatch):
    session = tmp_path / "Hearthstone_2026_12_21_12_00_00"
    session.mkdir()
    power = session / "Power.log"
    power.touch()
    scene.runner.config.log_root = str(tmp_path)
    scene.lines = [("30/30", (1500, 940)), ("开始", (1050, 885))]
    scene.runner._raw_sleep_fn = lambda _: None
    monkeypatch.setattr(fsm, "init", lambda: None)
    monkeypatch.setattr(fsm, "update_log_state", lambda: False)
    monkeypatch.setattr(fsm, "log_state", fsm.LogState())

    def click(*point):
        scene.clicks.append(point)
        power.write_text(POWER_START + "GameType=GT_RANKED\n", encoding="utf-8")
        if len(scene.clicks) > 1:
            scene.runner.request_stop()
        return True

    scene.runner._click_fn = click
    scene.runner.run()
    assert len(scene.clicks) == 1


def test_arena_battle_does_not_modify_ladder_score(monkeypatch):
    monkeypatch.setattr(fsm, "game_count", 7)
    monkeypatch.setattr(fsm, "win_count", 3)
    monkeypatch.setattr(fsm, "log_state", SimpleNamespace(my_entity=SimpleNamespace(query_tag=lambda _: "WON")))
    monkeypatch.setattr(fsm, "print_out", lambda: None)
    monkeypatch.setattr(fsm, "check_hearthstone_liveness", lambda: None)
    monkeypatch.setattr(fsm, "run_automatic_battle_step", lambda: fsm.FSM_QUITTING_BATTLE)
    monkeypatch.setattr(fsm, "_record_human_session_game_end", lambda: None)
    from hpc_operator.telemetry import cumulative_stats
    monkeypatch.setattr(cumulative_stats, "record_game", lambda **kw: None)
    fsm.set_runtime_strategy_override("rule:midrange")
    assert fsm.Battling() == fsm.FSM_QUITTING_BATTLE
    assert (fsm.game_count, fsm.win_count) == (7, 3)


def test_no_blocking_network_on_stop_sensitive_path(scene, monkeypatch):
    def offline(*, allow_network):
        assert not allow_network
        return None
    monkeypatch.setattr(scene.runner.feed, "snapshot", offline)
    scene.lines = [("小精灵", (518, 460)), ("火球术", (845, 460)), ("血沼迅猛龙", (1172, 460))]
    scene.runner.run()


def test_immediate_stop_during_ocr_returns_without_waiting_for_engine(scene, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def slow_ocr(*a, **kw):
        started.set()
        release.wait(3)
        return [("传统对战", .95, (960, 330)), ("竞技模式", .95, (960, 482))]

    monkeypatch.setattr(scene.runner.perceiver, "_recognize_roi", slow_ocr)
    thread = threading.Thread(target=scene.runner.run)
    thread.start()
    try:
        assert started.wait(2)
        arena._interrupt_arena_runner(scene.runner, reason="user_cancel")
        thread.join(.5)
        assert not thread.is_alive()
    finally:
        release.set()
        thread.join(2)
    assert not scene.clicks


def test_hotkey_signals_arena_before_persisting_schedule(scene, monkeypatch):
    monkeypatch.setattr(arena, "_ARENA_RUNNER", scene.runner)
    monkeypatch.setattr(arena, "_ARENA_THREAD", threading.current_thread())
    monkeypatch.setattr(resident, "record_manual_stop", lambda *a, **kw: None)
    seen = []
    monkeypatch.setattr(state, "persist_schedule", lambda *_: seen.append(scene.runner.stop_requested))
    automation.on_ctrl_q()
    assert seen == [True]


def test_thread_start_failure_releases_arena(monkeypatch):
    monkeypatch.setattr(threading.Thread, "start", lambda *_: (_ for _ in ()).throw(RuntimeError("no threads")))
    monkeypatch.setattr(state, "apply_constants", lambda *_: None)
    monkeypatch.setattr(arena, "_ensure_stats_warmed_async", lambda: None)
    result = arena.api_arena_start({"advising_only": True})
    assert not result["ok"]
    assert not arena.is_arena_busy()


def test_resident_does_not_probe_shared_fsm_while_arena_owns_it(monkeypatch):
    monkeypatch.setattr(arena, "_ARENA_STARTING", True)
    monkeypatch.setattr(resident, "manual_hold", lambda: False)
    monkeypatch.setattr(resident, "_RESIDENT_ARM_PENDING", False)
    monkeypatch.setattr(resident, "_log_in_game", lambda: pytest.fail("shared FSM was probed"))
    assert resident._schedule_hold()
    resident._start_automation_cb()


def test_start_rejects_stale_ticket_authorization(monkeypatch):
    config.update_ui_config_keys({"arena": {"auto_new_ticket": False}})
    monkeypatch.setattr(state, "apply_constants", lambda *_: None)
    monkeypatch.setattr(arena, "ArenaAutomationRunner", lambda *a, **kw: pytest.fail("started with stale consent"))
    assert not arena.api_arena_start({"auto_new_ticket": True})["ok"]


def test_expired_stats_refresh_outside_input_worker(tmp_path, monkeypatch):
    from time import time
    from hpc_strategies.arena.firestone_feed import FirestoneArenaStatsFeed

    payload = {"data": {"ALL": [{"card_id": "CS2_029", "win_rate": 50, "num_games": 10}]}}
    now = time()
    feed = HsReplayArenaStatsFeed(
        cache_path=tmp_path / "stats.json", clock=lambda: now,
        fetcher=lambda _: json.dumps(payload).encode("utf-8"),
    )
    feed.load_from_payload(payload)
    now += feed.ttl_seconds + 1
    fs_feed = FirestoneArenaStatsFeed(
        cache_dir=tmp_path / "fs_cache",
        clock=lambda: now,
        fetcher=lambda _: (_ for _ in ()).throw(OSError("offline")),
    )
    fs_feed.load_from_payloads(
        arena_mode="normal",
        period="last-patch",
        classes_payload={"stats": [{"playerClass": "mage", "totalGames": 1000, "totalsWins": 500}]},
        cards_by_class={"MAGE": {"stats": [{"cardId": "CS2_029", "stats": {"drawn": 100, "drawnThenWin": 55, "decksWithCard": 120, "decksWithCardThenWin": 66}}]}},
        draft_by_class={},
        source="cache",
    )
    monkeypatch.setattr(arena, "default_arena_stats_feed", lambda: feed)
    monkeypatch.setattr(arena, "default_firestone_arena_feed", lambda: fs_feed)
    monkeypatch.setattr(arena, "_STATS_WARMING", False)
    workers = []
    monkeypatch.setattr(threading.Thread, "start", lambda worker: workers.append(worker))
    arena._ensure_stats_warmed_async()
    assert len(workers) == 1
    workers[0].run()
    assert feed.snapshot(allow_network=False).source == "network"
    arena._ensure_stats_warmed_async()
    assert len(workers) == 1


def test_arena_restores_ladder_log_reader_even_on_exit(battle, monkeypatch):
    reader = iter(["ladder"])
    previous_state = fsm.log_state
    monkeypatch.setattr(fsm, "log_iter", reader)
    monkeypatch.setattr(fsm, "active_game_generation", 7)
    battle._match_updates = iter(["arena"])

    def initialize():
        fsm.log_state = SimpleNamespace(is_end=False, game_entity_id=1, game_num_turns_in_play=1)
        fsm.active_game_generation = -1

    def interrupt():
        assert next(fsm.log_iter) == "arena"
        raise SystemExit

    monkeypatch.setattr(fsm, "init", initialize)
    monkeypatch.setattr(fsm, "Battling", interrupt)
    battle._run_active_arena_match()
    assert fsm.log_iter is reader
    assert fsm.log_state is previous_state
    assert fsm.active_game_generation == 7


def test_resident_rechecks_after_arena_starts_during_manual_hold(monkeypatch):
    def concurrent_start():
        arena._ARENA_STARTING = True
        return False

    monkeypatch.setattr(resident, "manual_hold", concurrent_start)
    monkeypatch.setattr(resident, "_RESIDENT_ARM_PENDING", False)
    monkeypatch.setattr(resident, "_log_in_game", lambda: pytest.fail("read Arena events"))
    assert not resident._start_automation_cb()


def test_cancel_still_interrupts_launcher_when_fsm_signal_raises(scene, monkeypatch):
    scene.runner._set_stage("battling")
    monkeypatch.setattr(fsm, "request_immediate_stop", lambda: 1 / 0)
    arena._interrupt_arena_runner(scene.runner, reason="user_cancel")
    assert scene.runner.stop_requested
    assert battle_entry.is_cancelled()


def test_no_second_ocr_on_unrecognized_dialog(scene, monkeypatch):
    scene.lines = [("确定", (960, 810))]
    monkeypatch.setattr(battle_entry, "detect_offline_reconnect_point", lambda _: pytest.fail("second OCR"))
    scene.runner.run()
    assert not scene.clicks


def test_stale_reward_log_cannot_click_on_an_unknown_dialog(scene):
    scene.runner.log_tracker.draft_mode = "IN_REWARDS"
    scene.runner.run()
    assert not scene.clicks


def test_existing_match_discover_is_not_a_draft(scene, tmp_path):
    session = tmp_path / "Hearthstone_2026_12_21_12_00_00"
    session.mkdir()
    (session / "Power.log").write_text(
        POWER_START + "GameType=GT_RANKED\n"
        "D 12:00:00.0000001 GameState.DebugPrintPower() - GameEntity EntityID=1\n"
        "D 12:00:00.0000002 GameState.DebugPrintPower() - tag=STATE value=RUNNING\n",
        encoding="utf-8",
    )
    scene.runner.config.log_root = str(tmp_path)
    scene.runner.config.auto_battle = False
    scene.lines = [("小精灵", (518, 460)), ("火球术", (845, 460)), ("血沼迅猛龙", (1172, 460))]
    scene.runner.run()
    assert not scene.clicks


def test_missing_power_log_aborts_handoff(tmp_path):
    from hpc_operator.perception.arena_log import arena_power_updates

    session = tmp_path / "Hearthstone_2026_12_21_12_00_00"
    session.mkdir()
    path = session / "Power.log"
    path.write_text(POWER_START + "GameType=GT_ARENA\n"
                    "D 12:00:00.0000001 GameState.DebugPrintPower() - GameEntity EntityID=1\n", encoding="utf-8")
    updates = arena_power_updates(str(tmp_path), path, 0)
    assert next(updates).length > 0
    path.rename(session / "Power.old")
    with pytest.raises(RuntimeError, match="Power.log"):
        next(updates)


def test_fresh_underground_game_from_queue_to_complete(scene, tmp_path, monkeypatch):
    session = tmp_path / "Hearthstone_2026_12_21_12_00_00"
    session.mkdir()
    power = session / "Power.log"
    prefix = "D 12:00:00.0000001 GameState.DebugPrintPower() - "

    def append(*lines):
        with power.open("a", encoding="utf-8", newline="\r\n") as output:
            for line in lines:
                output.write(prefix + line + "\n")

    append("CREATE_GAME", "GameEntity EntityID=1", "tag=STATE value=COMPLETE")
    scene.runner.config.log_root = str(tmp_path)
    scene.lines = [("30/30", (1500, 940)), ("开始", (1050, 885))]
    monkeypatch.setattr(fsm, "init", lambda: setattr(fsm, "log_state", fsm.LogState()))
    monkeypatch.setattr(fsm, "reset_game_session", lambda: None)
    monkeypatch.setattr(fsm, "check_player_name_match", lambda: None)
    monkeypatch.setattr(fsm, "DEBUG_FILE_WRITE", False)
    monkeypatch.setattr(fsm.surrender_rules.engine, "observe", lambda *a, **kw: None)

    def queue(*point):
        scene.clicks.append(point)
        append("CREATE_GAME", "GameType=GT_UNDERGROUND_ARENA", "GameEntity EntityID=1",
               "tag=STATE value=RUNNING", "tag=NUM_TURNS_IN_PLAY value=2")
        return True

    def play():
        assert fsm.effective_strategy_setting() == "rule:midrange"
        assert fsm.log_state.game_num_turns_in_play == 2
        scene.runner.request_stop_after_game()
        append("TAG_CHANGE Entity=GameEntity tag=STATE value=COMPLETE ")
        assert fsm.update_log_state()
        return fsm.FSM_QUITTING_BATTLE

    scene.runner._click_fn = queue
    monkeypatch.setattr(fsm, "Battling", play)
    final = scene.runner.run()
    assert final["matches_played"] == 1
    assert final["stopped_reason"] == "stop_after_game"
    assert scene.clicks == [(1050, 885)]
    assert fsm.runtime_strategy_override is None


def test_ticket_permission_cannot_be_reused_for_a_different_mode(monkeypatch):
    config.update_ui_config_keys({"arena": {"arena_mode": "normal", "auto_new_ticket": True}})
    monkeypatch.setattr(state, "apply_constants", lambda *_: None)
    monkeypatch.setattr(arena, "ArenaAutomationRunner", lambda *a, **kw: pytest.fail("wrong ticket cost"))
    assert not arena.api_arena_start({"arena_mode": "underground", "auto_new_ticket": True})["ok"]


def test_hotkey_disarms_ladder_schedule_before_potentially_slow_stop(monkeypatch):
    state.CTRL.schedule["start"] = datetime.now()
    observed = []
    monkeypatch.setattr(resident, "record_manual_stop", lambda *_: observed.append(state.CTRL.schedule["start"]))
    monkeypatch.setattr(state, "persist_schedule", lambda *_: None)
    automation.on_ctrl_q()
    assert observed == [None]


def test_ladder_resume_and_stop_after_arena_interruption(battle, monkeypatch):
    def interrupt():
        battle.request_stop()
        raise SystemExit

    monkeypatch.setattr(fsm, "Battling", interrupt)
    battle._run_active_arena_match()
    monkeypatch.setattr(fsm, "game_count", 9)
    monkeypatch.setattr(fsm, "print_info_init", lambda: None)
    monkeypatch.setattr(automation, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(automation, "register_hotkey", lambda: None)
    monkeypatch.setattr(settings, "stop_calibration", lambda: None)
    monkeypatch.setattr(state, "ensure_macos_awake", lambda: None)
    monkeypatch.setattr(state, "apply_constants", lambda *_: None)
    monkeypatch.setattr(state, "stdout_capture_start", lambda: None)
    monkeypatch.setattr(automation.battle_record, "session_stamp", lambda: "ladder-session")
    monkeypatch.setattr(resident, "after_manual_start", lambda: None)
    monkeypatch.setattr(resident, "record_manual_stop", lambda *_: None)
    monkeypatch.setattr(resident, "clear_manual_stop", lambda *_: None)
    monkeypatch.setattr(resident, "_RESIDENT_ARM_PENDING", False)
    workers = []
    monkeypatch.setattr(threading.Thread, "start", lambda worker: workers.append(worker))

    assert automation.api_start({"keep_score": True, "keep_schedule": True})["ok"]
    assert state.CTRL.starting
    workers.pop().run()
    assert state.CTRL.automation_thread is workers[0]
    assert not state.CTRL.starting
    assert fsm.game_count == 9
    assert fsm.effective_strategy_setting() == "rule:aggro"
    assert not fsm.shutdown_event.is_set()
    assert automation.api_stop({"mode": "after_game"})["ok"]
    assert fsm.stop_after_current_game
    assert automation.api_stop({"mode": "cancel_after_game"})["ok"]
    assert not fsm.stop_after_current_game
    assert automation.api_stop({"mode": "now", "keep_schedule": True})["ok"]
    assert fsm.shutdown_event.is_set()


def test_cancelled_schedule_cannot_restart_ladder_on_its_last_tick(monkeypatch):
    start = datetime.now() - timedelta(milliseconds=1)
    attempts = []
    monkeypatch.setattr(schedule, "_start_at_window", lambda: attempts.append(True))
    schedule._schedule_worker(start, None)
    assert not attempts


def test_startup_health_advisory_splash_never_clicks_arena(scene, monkeypatch):
    scene.lines = [
        ("炉石传说", (960, 260)),
        ("健康游戏忠告", (960, 620)),
        ("抵制不良游戏，拒绝盗版游戏。", (960, 680)),
        ("适度游戏益脑，沉迷游戏伤身。", (960, 740)),
    ]
    # Even if template/OCR helper were to return state='main_menu' without traditional visible, splash must hold
    scene.menu = {"state": "main_menu", "traditional": {"visible": False}}
    snap = scene.runner.run()
    assert scene.clicks == []
    assert snap["stage"] in ("launching_hs", "stopped")


def test_startup_health_advisory_clicks_tap_to_start_when_visible(scene):
    scene.lines = [
        ("抵制不良游戏，拒绝盗版游戏。", (960, 480)),
        ("适度游戏益脑，沉迷游戏伤身。", (960, 600)),
        ("点击开始", (960, 820)),
    ]

    def click_and_advance(x, y):
        scene.clicks.append((x, y))
        scene.runner.request_stop("entered_menu")
        return True

    scene.runner._click_fn = click_and_advance
    scene.runner.run()
    assert scene.clicks == [(960, 820)]


def test_battle_entry_identify_rejects_health_advisory_with_hearthstone_logo(monkeypatch):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    monkeypatch.setattr(battle_entry, "_visible", lambda *a, **kw: {"visible": False, "score": 0.0, "reason": "low_score"})
    monkeypatch.setattr(battle_entry, "plate_pixels", lambda *a, **kw: [0] * 9)
    from hpc_operator.core.adapters.platform import macos as macos_mod
    monkeypatch.setattr(
        macos_mod,
        "vision_ocr_lines",
        lambda *_a, **_kw: [
            ("炉石传说", 0.98, ((700, 120), (1200, 120), (1200, 240), (700, 240))),
            ("健康游戏忠告", 0.96, ((760, 600), (1160, 600), (1160, 660), (760, 660))),
            ("抵制不良游戏", 0.95, ((720, 670), (1200, 670), (1200, 720), (720, 720))),
        ],
    )
    import sys
    monkeypatch.setattr(sys, "platform", "darwin")
    res = battle_entry.identify(frame)
    assert res["state"] == "unknown"


def test_zero_tickets_get_more_blocked_without_gold_buy_permission(scene):
    scene.runner.config.arena_mode = "normal"
    scene.runner.config.auto_new_ticket = True
    scene.runner.config.auto_buy_ticket_gold = False
    scene.lines = [
        ("最佳奖励", (700, 320)),
        ("第10赛季", (700, 380)),
        ("0张通票", (1380, 620)),
        ("获取更多", (1380, 740)),
    ]
    observed = []

    def check_wait(_seconds):
        observed.append(scene.runner.snapshot())
        if len(observed) >= 2:
            scene.runner.request_stop("user_stopped")

    scene.runner._raw_sleep_fn = check_wait
    snap = scene.runner.run()
    assert snap["stopped_reason"] == "user_stopped"
    assert observed and all(s["stage"] == "awaiting_manual_entry" for s in observed)
    assert "0 张通票" in observed[0]["stage_note"]
    assert scene.clicks == []


def test_zero_tickets_clicks_get_more_then_150_gold_when_gold_buy_enabled(scene, monkeypatch):
    scene.runner.config.arena_mode = "normal"
    scene.runner.config.auto_new_ticket = True
    scene.runner.config.auto_buy_ticket_gold = True
    # Match real macOS Apple Vision 0.50 confidence and upper-right y=380 position of 获取更多
    monkeypatch.setattr(scene.runner.perceiver, "_recognize_roi", lambda *a, **kw: [(s, 0.50, pt) for s, pt in scene.lines])
    scene.lines = [
        ("最佳奖励", (700, 260)),
        ("第10赛季", (700, 310)),
        ("0张通票", (1520, 330)),
        ("获取更多", (1520, 380)),
        ("你的等级", (1520, 520)),
        ("4803", (1520, 560)),
        ("切换模式", (1520, 120)),
        ("地下竞技场", (1520, 170)),
    ]

    def on_click(x, y):
        scene.clicks.append((x, y))
        if len(scene.clicks) == 1:
            # Modal opens with 150 Gold option and 12 Runestones option (must pick 150 Gold only!)
            scene.lines = [
                ("旅店通票", (960, 320)),
                ("150金币", (780, 680)),
                ("12符文石", (1140, 680)),
            ]
        else:
            scene.runner.request_stop("gold_clicked")
        return True

    scene.runner._click_fn = on_click
    scene.runner.run()
    assert scene.clicks == [(1520, 380), (780, 680)]


def test_zero_tickets_get_more_works_even_with_gold_or_shop_text_and_duplicate_ocr_hits(scene, monkeypatch):
    scene.runner.config.arena_mode = "normal"
    scene.runner.config.auto_new_ticket = False
    scene.runner.config.auto_buy_ticket_gold = True
    # Reproduce real Normal Arena 0-ticket screen where lines 7-10 contain currency/shop text
    # ("金币" / "购买") AND merged ROI produces two nearby hits on the same "获取更多" button.
    monkeypatch.setattr(scene.runner.perceiver, "_recognize_roi", lambda *a, **kw: [(s, 0.50, pt) for s, pt in scene.lines])
    scene.lines = [
        ("最佳奖励", (700, 260)),
        ("第10赛季", (700, 310)),
        ("0张通票", (1520, 330)),
        ("获取更多", (1520, 380)),
        ("获取更多", (1528, 386)),
        ("你的等级", (1520, 520)),
        ("4803", (1520, 560)),
        ("使用金币购买入场", (1520, 720)),
    ]

    def on_click(x, y):
        scene.clicks.append((x, y))
        scene.runner.request_stop("clicked_get_more")
        return True

    scene.runner._click_fn = on_click
    scene.runner.run()
    assert scene.clicks == [(1520, 380)]


def test_real_cn_arena_lobby_welcome_banner_and_ticket_shop_modal_e2e(scene, monkeypatch):
    """Replay the exact OCR lines captured from live CN Hearthstone Normal Arena (0 tickets -> 150 Gold -> 1 ticket entry)."""
    scene.runner.config.arena_mode = "normal"
    scene.runner.config.auto_new_ticket = True
    scene.runner.config.auto_buy_ticket_gold = True
    monkeypatch.setattr(scene.runner.perceiver, "_recognize_roi", lambda *a, **kw: [(s, 0.50, pt) for s, pt in scene.lines])
    # Step 1: Real Normal Arena lobby with welcome banner ("选择英雄，从我们提供的卡牌中选牌构筑套牌！")
    scene.lines = [
        ("切换模式", (1501, 104)),
        ("旅店通票", (919, 224)),
        ("最佳奖励", (780, 370)),
        ("第10赛季", (769, 427)),
        ("0张通票", (1477, 504)),
        ("获取更多", (1482, 566)),
        ("你的等级", (757, 629)),
        ("4803", (757, 660)),
        ("欢迎来到竞技模式！", (758, 753)),
        ("选择英雄，从我们提供的卡牌中选牌构筑套牌！", (762, 821)),
        ("在达成5胜或2负后游戏即会结束。胜场越多，奖", (764, 851)),
        ("通票", (1493, 849)),
        ("励越好！", (757, 874)),
    ]

    def on_click(x, y):
        scene.clicks.append((x, y))
        if len(scene.clicks) == 1:
            # Step 2: Real CN Tavern Ticket Shop Modal (contains left sidebar "2张通票" SKU tab + "12" Runestones + "150" Gold!)
            scene.lines = [
                ("1张通票", (504, 285)),
                ("炉石传说：旅店通票", (959, 302)),
                ("2张通票", (505, 374)),
                ("旅店通票", (965, 384)),
                ("11张通票", (504, 464)),
                ("25张通票", (504, 551)),
                ("268", (521, 577)),
                ("•1张旅店通票", (820, 728)),
                ("12", (1126, 752)),
                ("•旅店通票可", (808, 764)),
                ("用作竞技模式", (819, 799)),
                ("的入场资格", (799, 838)),
                ("150", (1125, 843)),
                ("8905", (1741, 1006)),
            ]
        elif len(scene.clicks) == 2:
            # Step 2b: Confirmation dialog after clicking 150 Gold
            scene.lines = [
                ("旅店通票", (960, 420)),
                ("确认使用150金币购买", (960, 500)),
                ("购买", (843, 631)),
            ]
        elif len(scene.clicks) == 3:
            # Step 2c: Post-purchase receipt toast ("购买完成！ / 确定")
            scene.lines = [
                ("购买完成！", (960, 580)),
                ("确定", (960, 750)),
            ]
        elif len(scene.clicks) == 4:
            # Step 3: Back on Normal Arena lobby now showing "1张通票" + bottom-right round "通票" button
            scene.lines = [
                ("切换模式", (1501, 104)),
                ("最佳奖励", (780, 370)),
                ("第10赛季", (769, 427)),
                ("1张通票", (1477, 504)),
                ("获取更多", (1482, 566)),
                ("欢迎来到竞技模式！", (758, 753)),
                ("选择英雄，从我们提供的卡牌中选牌构筑套牌！", (762, 821)),
                ("通票", (1493, 849)),
            ]
        else:
            scene.runner.request_stop("entered_arena")
        return True

    scene.runner._click_fn = on_click
    scene.runner.run()
    assert scene.clicks == [(1482, 566), (1125, 843), (843, 631), (960, 750), (1493, 817)]


def test_transient_blocked_ticket_frame_retries_before_manual_pause(scene, monkeypatch):
    """A mid-animation partial modal frame (missing 150) must retry briefly instead of permanently locking manual entry."""
    scene.runner.config.arena_mode = "normal"
    scene.runner.config.auto_new_ticket = True
    scene.runner.config.auto_buy_ticket_gold = True
    monkeypatch.setattr(scene.runner.perceiver, "_recognize_roi", lambda *a, **kw: [(s, 0.50, pt) for s, pt in scene.lines])
    # Frame 1: mid-Space-switch cropped modal without 150
    scene.lines = [
        ("1张通票", (504, 285)),
        ("2张通票", (505, 374)),
        ("11张通票", (504, 464)),
        ("25张通票", (504, 551)),
        ("用作竞技模式", (819, 799)),
    ]

    def on_sleep(_sec):
        # Frame 2: full modal settled with 150 Gold visible
        scene.lines = [
            ("1张通票", (504, 285)),
            ("炉石传说：旅店通票", (959, 302)),
            ("2张通票", (505, 374)),
            ("11张通票", (504, 464)),
            ("25张通票", (504, 551)),
            ("12", (1126, 752)),
            ("150", (1125, 843)),
        ]

    def on_click(x, y):
        scene.clicks.append((x, y))
        scene.runner.request_stop("gold_clicked")
        return True

    scene.runner._raw_sleep_fn = on_sleep
    scene.runner._click_fn = on_click
    scene.runner.run()
    assert scene.clicks == [(1125, 843)]


def test_normal_arena_lobby_with_two_owned_tickets_enters_instead_of_wrong_mode(scene, monkeypatch):
    """Owning 2 tickets ('2张通票' above '获取更多') on Normal Arena lobby must enter via round '1 / 通票' button, not trigger wrong_mode."""
    scene.runner.config.arena_mode = "normal"
    scene.runner.config.auto_new_ticket = True
    scene.runner.config.auto_buy_ticket_gold = True
    monkeypatch.setattr(scene.runner.perceiver, "_recognize_roi", lambda *a, **kw: [(s, 0.50, pt) for s, pt in scene.lines])
    scene.lines = [
        ("切换模式", (1501, 104)),
        ("最佳奖励", (780, 370)),
        ("第10赛季", (769, 427)),
        ("2张通票", (1477, 504)),
        ("获取更多", (1482, 566)),
        ("你的等级", (757, 629)),
        ("4803", (757, 660)),
        ("欢迎来到竞技模式！", (758, 753)),
        ("选择英雄，从我们提供的卡牌中选牌构筑套牌！", (762, 821)),
        ("在达成5胜或2负后游戏即会结束。胜场越多，奖", (764, 851)),
        ("通票", (1493, 849)),
        ("励越好！", (757, 874)),
    ]

    def on_click(x, y):
        scene.clicks.append((x, y))
        scene.runner.request_stop("entered")
        return True

    scene.runner._click_fn = on_click
    scene.runner.run()
    assert scene.clicks == [(1493, 817)]


def test_dismissing_purchase_toast_never_buys_a_second_ticket(scene, monkeypatch):
    """Starting on '购买完成！ / 确定' and then seeing the shop modal still open must close the modal instead of buying a 2nd ticket."""
    scene.runner.config.arena_mode = "normal"
    scene.runner.config.auto_new_ticket = True
    scene.runner.config.auto_buy_ticket_gold = True
    monkeypatch.setattr(scene.runner.perceiver, "_recognize_roi", lambda *a, **kw: [(s, 0.50, pt) for s, pt in scene.lines])
    scene.lines = [("购买完成！", (960, 580)), ("确定", (955, 792))]

    def on_click(x, y):
        scene.clicks.append((x, y))
        if len(scene.clicks) == 1:
            scene.lines = [
                ("1张通票", (504, 285)),
                ("炉石传说：旅店通票", (959, 302)),
                ("2张通票", (505, 374)),
                ("11张通票", (504, 464)),
                ("25张通票", (504, 551)),
                ("12", (1126, 752)),
                ("150", (1125, 843)),
            ]
        else:
            scene.runner.request_stop("shop_closed")
        return True

    scene.runner._click_fn = on_click
    scene.runner.run()
    assert scene.clicks == [(955, 792), (220, 420)]


def test_hero_pick_clicks_blurred_hero_power_confirm_button(scene):
    """After clicking a hero portrait, CN Hearthstone blurs '选择英雄' and shows '英雄技能' + '选择'."""
    scene.runner.config.stability_frames = 1
    scene.lines = [
        ("选择英雄：", (782, 189)),
        ("战士", (480, 477)),
        ("萨满祭司", (788, 477)),
        ("死亡骑士", (1098, 477)),
    ]

    def on_click(x, y):
        scene.clicks.append((x, y))
        if len(scene.clicks) == 1:
            scene.lines = [
                ("食尸鬼冲锋", (1358, 464)),
                ("英雄技能", (1347, 551)),
                ("选择", (940, 804)),
            ]
        else:
            scene.runner.request_stop("hero_confirmed")
        return True

    scene.runner._click_fn = on_click
    scene.runner.run()
    assert len(scene.clicks) == 2
    assert scene.clicks[1] == (940, 804)


def test_legendary_package_pick_clicks_package_confirm_button(scene):
    """After clicking a Legendary Package card, CN Hearthstone shows '包含卡牌：' + '选择'."""
    scene.runner.config.stability_frames = 1
    scene.runner.log_tracker.hero_class = "DEATHKNIGHT"
    scene.lines = [
        ("为你的套牌选择一个传说团队：", (783, 183)),
        ("亡语：召唤被该武器消灭的所有随从。", (508, 480)),
        ("战吼：将全部三种疫病牌洗入你对手的牌库。在本局对战中，对手抽到的疫病不会终结。", (784, 480)),
        ("在你的回合结束时，获得5份残骸。在你的回合开始时，消耗5份残骸，使你的英雄获得+5生命值。", (1060, 480)),
    ]

    def on_click(x, y):
        scene.clicks.append((x, y))
        if len(scene.clicks) == 1:
            scene.lines = [
                ("包含卡牌：", (946, 290)),
                ("缝合巨人", (926, 393)),
                ("气闸破损", (927, 438)),
                ("选择", (948, 733)),
            ]
        else:
            scene.runner.request_stop("legendary_confirmed")
        return True

    scene.runner._click_fn = on_click
    scene.runner.run()
    assert len(scene.clicks) == 2
    assert scene.clicks[1] == (948, 733)


def test_start_rejects_unsaved_gold_buy_consent(monkeypatch):
    config.update_ui_config_keys({"arena": {"arena_mode": "normal", "auto_new_ticket": True, "auto_buy_ticket_gold": False}})
    monkeypatch.setattr(state, "apply_constants", lambda *_: None)
    monkeypatch.setattr(arena, "ArenaAutomationRunner", lambda *a, **kw: pytest.fail("started with unsaved gold consent"))
    res = arena.api_arena_start({"arena_mode": "normal", "auto_new_ticket": True, "auto_buy_ticket_gold": True})
    assert not res["ok"]
    assert "金币购票" in res["error"]


def test_draft_overlay_reports_current_cards_and_clears_after_leaving_draft(scene, monkeypatch):
    scene.runner.config.advising_only = True
    scene.runner.log_tracker.hero_class = "MAGE"
    scene.lines = [("小精灵", (518, 460)), ("火球术", (845, 460)), ("血沼迅猛龙", (1172, 460))]
    monkeypatch.setattr(arena, "_ARENA_RUNNER", scene.runner)
    monkeypatch.setattr(arena, "_ARENA_THREAD", threading.current_thread())
    snapshots = []

    def advance(_seconds):
        snapshots.append(arena.arena_brief_snapshot().get("draft_overlay"))
        scene.lines = [("30/30", (1520, 940)), ("开始", (1050, 885))]
        if len(snapshots) == 2:
            scene.runner.request_stop()

    scene.runner._raw_sleep_fn = advance
    scene.runner.run()
    live, away = snapshots
    assert live is not None
    assert live["phase"] == "CARD_PICK"
    assert [card["slot"] for card in live["cards"]] == [0, 1, 2]
    assert live["cards"][1]["base_winrate"] == 50
    assert sum(card["chosen"] for card in live["cards"]) == 1
    assert away is None
    assert not scene.clicks


def test_automatic_draft_overlay_expires_when_recognition_stalls(scene, monkeypatch):
    scene.runner.log_tracker.hero_class = "MAGE"
    scene.lines = [("小精灵", (518, 460)), ("火球术", (845, 460)), ("血沼迅猛龙", (1172, 460))]
    monkeypatch.setattr(arena, "_ARENA_RUNNER", scene.runner)
    monkeypatch.setattr(arena, "_ARENA_THREAD", threading.current_thread())
    clock = SimpleNamespace(now=10)
    monkeypatch.setattr(arena_runner, "time", SimpleNamespace(time=arena_runner.time.time, monotonic=lambda: clock.now))
    snapshots = []

    def stall(_seconds):
        snapshots.append(arena.arena_brief_snapshot().get("draft_overlay"))
        clock.now += 10
        snapshots.append(arena.arena_brief_snapshot().get("draft_overlay"))
        scene.runner.request_stop()

    scene.runner._raw_sleep_fn = stall
    scene.runner.run()
    assert snapshots[0] is not None
    assert snapshots[1] is None


@pytest.mark.parametrize(("lines", "phase"), [
    ([("选择英雄", (850, 180))], "HERO_PICK"),
    ([("选择一张卡牌", (850, 180)), ("9/30", (1520, 215))], "CARD_PICK"),
    ([("选择一张卡牌", (850, 180))], None),
    ([("选择套牌", (850, 180)), ("9/30", (1520, 215))], None),
])
def test_idle_sidebar_requires_draft_screen_evidence(scene, lines, phase):
    scene.lines = lines
    result = getattr(scene.runner.perceiver, "draft_sidebar_phase", lambda *_: None)(scene.frame)
    assert result == phase


def test_arena_sidebar_stays_during_card_transition_but_drops_old_scores(scene, monkeypatch):
    scene.runner.config.advising_only = True
    scene.runner.log_tracker.hero_class = "MAGE"
    scene.lines = [("小精灵", (518, 460)), ("火球术", (845, 460)), ("血沼迅猛龙", (1172, 460))]
    monkeypatch.setattr(arena, "_ARENA_RUNNER", scene.runner)
    monkeypatch.setattr(arena, "_ARENA_THREAD", threading.current_thread())
    snapshots = []

    def advance(_seconds):
        snapshots.append(arena.arena_brief_snapshot().get("draft_overlay"))
        if len(snapshots) == 1:
            scene.lines = []
        elif len(snapshots) == 2:
            scene.lines = [("30/30", (1520, 940)), ("开始", (1050, 885))]
        else:
            scene.runner.request_stop()

    scene.runner._raw_sleep_fn = advance
    scene.runner.run()
    assert snapshots[1] == {"phase": "CARD_PICK", "cards": []}
    assert snapshots[2] is None


def test_idle_draft_scan_drops_result_after_game_loses_focus(scene, monkeypatch):
    preview = arena.IdleDraftPreview()
    monkeypatch.setattr(preview, "_vision", scene.runner.perceiver)
    scene.lines = [("选择英雄", (850, 180))]
    threads = []
    monkeypatch.setattr(threading.Thread, "start", lambda worker: threads.append(worker))
    window = {"x": 0, "y": 0, "width": 1280, "height": 800}

    assert preview.poll(window) is None
    assert preview.poll(window) is None
    assert len(threads) == 1
    assert preview.poll(None) is None
    threads.pop().run()
    assert preview.poll(window) is None
    threads.pop().run()
    assert preview.poll(window) == "HERO_PICK"
    assert not scene.clicks


def test_hotkey_stop_then_restart_resumes_visible_draft_with_existing_deck(scene, monkeypatch, tmp_path):
    session = tmp_path / "Hearthstone_2026_12_21_12_00_00"
    session.mkdir()
    (session / "Arena.log").write_text(
        "D 12:00:01.000 DraftManager.OnChoicesAndContents - Draft Deck ID: 9988, Hero CardID = HERO_08\n"
        "D 12:00:02.000 SetDraftMode - DRAFTING\n"
        "D 12:00:08.000 Client chooses: 血沼迅猛龙 (CS2_172)\n",
        encoding="utf-8",
    )
    scene.lines = [("小精灵", (518, 460)), ("火球术", (845, 460)), ("血沼迅猛龙", (1172, 460))]
    reached_draft = threading.Event()
    selection = threading.Event()
    runners = []
    monkeypatch.setattr(arena, "_ensure_stats_warmed_async", lambda: None)
    monkeypatch.setattr(state, "apply_constants", lambda *_: None)
    monkeypatch.setattr(state, "ensure_macos_awake", lambda: None)
    monkeypatch.setattr(state, "stdout_capture_start", lambda: None)
    monkeypatch.setattr(state, "stdout_capture_stop", lambda: None)
    monkeypatch.setattr(state, "persist_schedule", lambda *_: None)
    monkeypatch.setattr(automation, "register_hotkey", lambda: None)
    monkeypatch.setattr(resident, "record_manual_stop", lambda *_: None)
    monkeypatch.setattr(state, "is_process_elevated", lambda *_: False)

    def build(run_config, **kwargs):
        def wait(seconds):
            if len(runners) == 1:
                reached_draft.set()
                runner._stop_event.wait(2)
            else:
                runner._stop_event.wait(min(seconds, .03))

        def click(x, y):
            scene.clicks.append((x, y))
            assert runner.log_tracker.snapshot()["drafted_cards"] == ["CS2_172"]
            selection.set()
            runner.request_stop()
            return True

        runner = ArenaAutomationRunner(
            run_config, capture_fn=lambda: (scene.frame, None),
            perceiver=scene.runner.perceiver, feed=scene.runner.feed,
            click_fn=click, sleep_fn=wait, **kwargs,
        )
        runners.append(runner)
        return runner

    monkeypatch.setattr(arena, "ArenaAutomationRunner", build)
    payload = {
        "arena_mode": "normal",
        "draft_source": "hsreplay",
        "auto_battle": False,
        "auto_new_ticket": False,
    }
    try:
        assert arena.api_arena_start(payload)["ok"]
        first_thread = arena._ARENA_THREAD
        assert reached_draft.wait(2)
        automation.on_ctrl_q()
        first_thread.join(2)
        assert not arena.is_arena_busy()
        assert not scene.clicks

        assert arena.api_arena_start(payload)["ok"]
        assert selection.wait(2)
        assert len(scene.clicks) == 1
        assert 335 <= scene.clicks[0][0] < 1355
    finally:
        arena.cancel_arena_if_running()
        if thread := arena._ARENA_THREAD:
            thread.join(2)


def test_auto_draft_focuses_existing_game_even_when_ticket_gate_prevents_click(scene, monkeypatch):
    from hpc_operator.viewport import get_screen

    sequence = []
    scene.lines = [("竞技模式", (760, 110)), ("切换模式", (1500, 115)), ("0张通票", (1500, 520))]
    monkeypatch.setattr(get_screen, "focus_hearthstone_if_present", lambda: sequence.append("foreground") or True)
    monkeypatch.setattr(battle_entry, "capture_client_frame", lambda: (sequence.append("capture") or scene.frame, None))
    scene.runner._raw_sleep_fn = lambda _: scene.runner.request_stop("test_waiting")
    assert scene.runner.run()["stopped_reason"] == "test_waiting"
    assert sequence == ["foreground", "capture"]
    assert not scene.clicks


def test_ambient_sidebar_identifies_ticket_lobby_before_draft(scene):
    scene.lines = [("竞技模式", (760, 78)), ("切换模式", (1500, 108)), ("0张通票", (1500, 520))]
    assert scene.runner.perceiver.draft_sidebar_phase(scene.frame) == "TICKET_ENTRY"


def test_new_arena_session_publishes_sidebar_during_initial_recognition(scene, monkeypatch):
    scene.runner._set_stage("initializing")
    monkeypatch.setattr(arena, "_ARENA_RUNNER", scene.runner)
    monkeypatch.setattr(arena, "_ARENA_THREAD", threading.current_thread())
    assert arena.arena_brief_snapshot()["draft_overlay"] == {"phase": "ENTERING", "cards": []}


@pytest.mark.parametrize("advising_only", [False, True])
def test_ticket_gate_keeps_sidebar_running_until_ctrl_q(scene, monkeypatch, advising_only):
    scene.runner.config.advising_only = advising_only
    scene.lines = [("竞技模式", (760, 110)), ("0张通票", (1500, 520))]
    monkeypatch.setattr(arena, "_ARENA_RUNNER", scene.runner)
    monkeypatch.setattr(arena, "_ARENA_THREAD", threading.current_thread())
    monkeypatch.setattr(resident, "record_manual_stop", lambda *_: None)
    monkeypatch.setattr(state, "persist_schedule", lambda *_: None)
    observed = []

    def check_wait(_seconds):
        observed.append(arena.arena_brief_snapshot())
        if len(observed) == 3:
            automation.on_ctrl_q()

    scene.runner._raw_sleep_fn = check_wait
    assert scene.runner.run()["stopped_reason"] == "user_cancel"
    assert len(observed) == 3
    assert all(s["stage"] == "awaiting_manual_entry" and s["running"] for s in observed)
    assert all(s["draft_overlay"] == {"phase": "TICKET_ENTRY", "cards": []} for s in observed)
    assert not scene.clicks


def test_manual_entry_resumes_current_draft_after_transitions_without_clicking_payments(scene):
    scene.runner.log_tracker.hero_class = "MAGE"
    scene.lines = [("0张通票", (1500, 520)), ("通票", (1500, 865))]
    stages = []

    def change_screen(_seconds):
        stages.append(scene.runner.snapshot()["stage"])
        if len(stages) == 1:
            scene.lines = [("购买", (960, 810)), ("150金币", (1140, 710))]
        elif len(stages) == 2:
            scene.lines = [("传统对战", (960, 330)), ("竞技模式", (960, 482))]
        else:
            scene.lines = [("小精灵", (518, 460)), ("火球术", (845, 460)), ("血沼迅猛龙", (1172, 460))]
        if len(stages) > 8:
            scene.runner.request_stop("test_timeout")

    def pick(x, y):
        scene.clicks.append((x, y))
        scene.runner.request_stop("picked")
        return True

    scene.runner._raw_sleep_fn = change_screen
    scene.runner._click_fn = pick
    assert scene.runner.run()["stopped_reason"] == "picked"
    assert stages[:3] == ["awaiting_manual_entry"] * 3
    assert len(scene.clicks) == 1
    x, y = scene.clicks[0]
    assert 335 <= x <= 1355 and 410 <= y <= 555


def test_real_cn_ready_up_screen_without_30_of_30_stops_cleanly_on_mac(scene):
    """Real CN Normal Arena Ready-Up shows '做好准备 / 当前奖励等级： / 胜场： / 失败： / 查看套牌 / 开始' (no '30/30')."""
    scene.runner.config.auto_battle = False
    scene.lines = [
        ("做好准备", (1050, 210)),
        ("当前奖励等级：", (780, 360)),
        ("胜场：", (780, 620)),
        ("失败：", (780, 740)),
        ("查看套牌", (1500, 560)),
        ("放弃", (1500, 680)),
        ("开始", (1480, 820)),
    ]
    snap = scene.runner.run()
    assert snap["stopped_reason"] == "draft_completed"
    assert scene.clicks == []


def test_ctrl_q_breakpoint_resumes_hero_preview_legendary_and_card_pick_with_curve_breakdown(scene, monkeypatch, tmp_path):
    """Verify Ctrl+Q resume from Hero Pick, blurred Hero Preview, Legendary Pick (visual class fallback), and mid-draft Card Pick with curve deltas & fit_notes."""
    from hpc_operator.perception.arena_log import ArenaLogTracker

    # 1) ArenaLogTracker parses real CN Hearthstone `Got new draft deck with ID:` line and restores hero + drafted deck
    session = tmp_path / "Hearthstone_2026_12_22_02_00_00"
    session.mkdir()
    (session / "Arena.log").write_text(
        "D 02:56:26.995 DraftManager.OnBegin - Got new draft deck with ID: 9616696763\n"
        "D 02:56:26.995 SetDraftMode - DRAFTING\n"
        "D 03:04:45.597 Client chooses: 伯瓦尔·弗塔根 (HERO_11z)\n"
        + "".join("D 03:10:00.000 Client chooses: 作战傀儡 (CS2_186)\n" for _ in range(6))
        + "".join("D 03:10:01.000 Client chooses: 火球术 (CS2_029)\n" for _ in range(10)),
        encoding="utf-8",
    )
    tracker = ArenaLogTracker(tmp_path)
    tracker.sync()
    assert tracker.draft_deck_id == "9616696763"
    assert tracker.hero_class == "DEATHKNIGHT"
    assert len(tracker.drafted_cards) == 16

    # 2) Resuming directly on blurred hero preview modal ('英雄技能' + '选择') dismisses modal back to 3 heroes, then re-scores & picks cleanly
    scene.runner.config.stability_frames = 1
    scene.lines = [
        ("食尸鬼冲锋", (1358, 464)),
        ("英雄技能", (1347, 551)),
        ("选择", (940, 804)),
    ]

    def on_click_resume_hero(x, y):
        scene.clicks.append((x, y))
        if len(scene.clicks) == 1:
            assert (x, y) == (220, 220)
            scene.lines = [
                ("选择英雄：", (782, 189)),
                ("战士", (480, 477)),
                ("萨满祭司", (788, 477)),
                ("死亡骑士", (1098, 477)),
            ]
        else:
            scene.runner.request_stop("resumed_hero_picked")
        return True

    scene.runner._click_fn = on_click_resume_hero
    snap_hero = scene.runner.run()
    assert snap_hero["stopped_reason"] == "resumed_hero_picked"
    assert len(scene.clicks) == 2
    assert snap_hero["last_decision"]["phase"] == "HERO_PICK"
    assert all("base_score" in ev and "fit_notes" in ev for ev in snap_hero["last_decision"]["evaluations"])

    # 3) Mid-draft Card Pick publishes base_score, non-zero curve_delta, fit_notes, and mana_curve in draft_overlay
    scene.runner._stop_event.clear()
    scene.runner._stopped_reason = ""
    scene.runner.config.advising_only = True
    scene.runner.log_tracker.hero_class = "DEATHKNIGHT"
    scene.runner.log_tracker.drafted_cards = ["CS2_186"] * 6 + ["CS2_029"] * 10
    scene.lines = [
        ("为你的套牌选择一张卡牌：", (780, 183)),
        ("小精灵", (518, 460)),
        ("血沼迅猛龙", (845, 460)),
        ("作战傀儡", (1172, 460)),
        ("16/30", (1510, 895)),
    ]
    monkeypatch.setattr(arena, "_ARENA_RUNNER", scene.runner)
    monkeypatch.setattr(arena, "_ARENA_THREAD", threading.current_thread())
    captured_overlay = []

    def capture_once(_sec):
        captured_overlay.append(arena.arena_brief_snapshot().get("draft_overlay"))
        scene.runner.request_stop("overlay_checked")

    scene.runner._raw_sleep_fn = capture_once
    scene.runner.run()
    assert captured_overlay and captured_overlay[0] is not None
    ov = captured_overlay[0]
    assert ov["phase"] == "CARD_PICK"
    assert ov["mana_curve"].get("7+", 0) == 6
    by_name = {c["name_zh"]: c for c in ov["cards"]}
    assert by_name["血沼迅猛龙"]["curve_delta"] > 0.0
    assert by_name["作战傀儡"]["curve_delta"] < 0.0
    assert any("曲线" in tag for tag in by_name["血沼迅猛龙"]["fit_notes"])
    assert any("曲线" in tag for tag in by_name["作战傀儡"]["fit_notes"])
    assert isinstance(by_name["血沼迅猛龙"]["base_score"], float)


