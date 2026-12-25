"""Regression tests for Issue #35: matchmaking timeout / error modal recovery and
preventing MainMenuAction timeout from falsely transitioning into FSM_BATTLING.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from hpc_operator.actuator import battle_entry, fsm_action
from hpc_operator.core.adapters.platform import macos as mac_plat


def test_macos_matching_cancel_and_error_modal_detection():
    img = np.zeros((1080, 1920, 3), dtype=np.uint8)

    # 1. Stuck zhCN matchmaking spinner ("正在寻找对手" + centered bottom "取消")
    with patch.object(
        mac_plat,
        "vision_ocr_lines",
        return_value=[
            ("正在寻找对手", 0.98, ((760, 260), (1160, 260), (1160, 310), (760, 310))),
            ("取消", 0.99, ((890, 810), (1030, 810), (1030, 860), (890, 860))),
        ],
    ):
        pt = mac_plat.detect_matching_cancel_macos(img)
        assert pt is not None
        assert 0.46 < pt[0] < 0.54 and 0.74 < pt[1] < 0.82

    # 2. Stuck enUS matchmaking spinner ("Finding Opponent" + "Cancel")
    with patch.object(
        mac_plat,
        "vision_ocr_lines",
        return_value=[
            ("Finding Opponent", 0.96, ((760, 260), (1160, 260), (1160, 310), (760, 310))),
            ("Cancel", 0.97, ((890, 810), (1030, 810), (1030, 860), (890, 860))),
        ],
    ):
        pt = mac_plat.detect_matching_cancel_macos(img)
        assert pt is not None
        assert 0.46 < pt[0] < 0.54 and 0.74 < pt[1] < 0.82

    # 3. NEVER fires on offline reconnect dialog even if "取消" is present
    with patch.object(
        mac_plat,
        "vision_ocr_lines",
        return_value=[
            ("当前处于离线状态", 1.0, ((800, 560), (1120, 560), (1120, 605), (800, 605))),
            ("重新连接", 1.0, ((720, 792), (880, 792), (880, 842), (720, 842))),
            ("取消", 1.0, ((900, 792), (1020, 792), (1020, 842), (900, 842))),
        ],
    ):
        assert mac_plat.detect_matching_cancel_macos(img) is None

    # 4. Broader matchmaking error modal ("匹配超时，请稍后再试" + "确定")
    with patch.object(
        mac_plat,
        "vision_ocr_lines",
        return_value=[
            ("匹配超时，请稍后再试", 0.95, ((680, 440), (1240, 440), (1240, 490), (680, 490))),
            ("确定", 0.99, ((900, 620), (1020, 620), (1020, 670), (900, 670))),
        ],
    ):
        err_pt = mac_plat.detect_start_game_error_macos(img)
        assert err_pt is not None
        assert 0.46 < err_pt[0] < 0.54 and 0.56 < err_pt[1] < 0.64

    # 5. Payment guard blocks generic/error confirm clicks on shop/ticket dialogs
    with patch.object(
        mac_plat,
        "vision_ocr_lines",
        return_value=[
            ("使用150金币购买旅店通票", 0.98, ((680, 440), (1240, 440), (1240, 490), (680, 490))),
            ("确定", 0.99, ((900, 620), (1020, 620), (1020, 670), (900, 670))),
        ],
    ):
        assert mac_plat.detect_start_game_error_macos(img) is None
        assert mac_plat.detect_generic_confirm_modal_macos(img) is None


def test_main_menu_timeout_never_enters_battling_when_last_game_ended(monkeypatch):
    """Issue #35 core bug: MainMenuAction timeout when log_state.is_end=True must NOT
    transition into FSM_BATTLING (which immediately triggers the 180s in-game watchdog).
    """
    fake_log = SimpleNamespace(available=True, game_entity_id=1, is_end=True, game_num_turns_in_play=10)
    monkeypatch.setattr(fsm_action, "log_state", fake_log)
    monkeypatch.setattr(fsm_action, "last_automation_diagnostic", "opponent_turn")
    monkeypatch.setattr(fsm_action, "quitting_flag", False)
    monkeypatch.setattr(fsm_action, "stop_after_current_game", False)
    monkeypatch.setattr(fsm_action, "_abort_if_box_crashed", lambda **kw: False)
    monkeypatch.setattr(fsm_action.time, "sleep", lambda _s: None)
    monkeypatch.setattr(fsm_action, "update_log_state", lambda: True)
    monkeypatch.setattr(fsm_action.get_screen, "test_hs_available", lambda: True)
    # Screen blocked by modal/spinner -> get_state() falls back to FSM_BATTLING
    monkeypatch.setattr(fsm_action.get_screen, "get_state", lambda: fsm_action.FSM_BATTLING)
    monkeypatch.setattr(
        battle_entry,
        "enter_battle",
        lambda **kw: {"ok": False, "stage": "timeout_main_menu", "message": "等待主界面超时（0.1835）"},
    )

    nxt = fsm_action.MainMenuAction()
    assert nxt == fsm_action.FSM_ERROR
    assert fsm_action.last_automation_diagnostic is None

    # Legitimate active match reconnect (is_end=False, game_entity_id!=0) still enters FSM_BATTLING
    fake_log.is_end = False
    nxt_live = fsm_action.MainMenuAction()
    assert nxt_live == fsm_action.FSM_BATTLING


def test_matching_action_recovers_from_error_modal_and_timeout_cancel(monkeypatch):
    fake_log = SimpleNamespace(available=True, game_entity_id=1, is_end=True)
    monkeypatch.setattr(fsm_action, "log_state", fake_log)
    monkeypatch.setattr(fsm_action, "quitting_flag", False)
    monkeypatch.setattr(fsm_action, "stop_after_current_game", False)
    monkeypatch.setattr(fsm_action, "_sleep_interruptible", lambda _s: None)
    monkeypatch.setattr(fsm_action, "update_log_state", lambda: True)
    monkeypatch.setattr(fsm_action.get_screen, "get_state", lambda: fsm_action.FSM_BATTLING)
    monkeypatch.setattr(fsm_action.click, "run_hearthstone_action", lambda fn: fn())
    monkeypatch.setattr(fsm_action.click, "commit_error_report", lambda: None)

    # Case A: Error modal appears during matchmaking (at loop 6) -> immediately recovers to FSM_CHOOSING_HERO
    dismiss_calls: list[bool] = []

    def _dismiss_err(*, allow_matching_cancel: bool = False):
        dismiss_calls.append(allow_matching_cancel)
        return "start_game_error"

    monkeypatch.setattr(fsm_action, "_try_dismiss_blocking_modal", _dismiss_err)
    assert fsm_action.MatchingAction() == fsm_action.FSM_CHOOSING_HERO
    assert dismiss_calls == [False]

    # Case B: Stuck matchmaking spinner until 60-loop timeout -> clicks cancel and returns FSM_CHOOSING_HERO
    timeout_calls: list[bool] = []

    def _dismiss_on_timeout(*, allow_matching_cancel: bool = False):
        timeout_calls.append(allow_matching_cancel)
        return "matching_cancel" if allow_matching_cancel else None

    monkeypatch.setattr(fsm_action, "_try_dismiss_blocking_modal", _dismiss_on_timeout)
    screen_states = iter([fsm_action.FSM_BATTLING] * 60 + [fsm_action.FSM_CHOOSING_HERO])
    monkeypatch.setattr(fsm_action.get_screen, "get_state", lambda: next(screen_states, fsm_action.FSM_CHOOSING_HERO))
    assert fsm_action.MatchingAction() == fsm_action.FSM_CHOOSING_HERO
    assert True in timeout_calls


def test_battle_entry_wait_main_menu_clicks_start_error_and_matching_cancel(monkeypatch):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    now = [0.0]
    clicks: list[tuple[int, int]] = []
    stage = ["error"]

    def _clock():
        return now[0]

    def _sleep(sec):
        now[0] += sec

    def _identify(_frame, _cfg=None):
        if stage[0] == "deck_select":
            return {"state": "deck_select", "deck_title": {"point": (720, 135), "visible": True}}
        return {"state": "unknown", "traditional": {"score": 0.1835, "visible": False}}

    def _click(x, y):
        clicks.append((x, y))
        if (x, y) == (960, 640):
            stage[0] = "spinner"
        elif (x, y) == (960, 835):
            stage[0] = "deck_select"
        return True

    monkeypatch.setattr(battle_entry, "identify", _identify)
    monkeypatch.setattr(battle_entry, "detect_update_required_point", lambda _f: None)
    monkeypatch.setattr(battle_entry, "detect_offline_reconnect_point", lambda _f: None)
    monkeypatch.setattr(battle_entry, "detect_modal_confirm_point", lambda _f: None)
    monkeypatch.setattr(
        battle_entry,
        "check_start_game_error",
        lambda _f: (960, 640) if stage[0] == "error" else None,
    )
    monkeypatch.setattr(
        battle_entry,
        "detect_matching_cancel_point",
        lambda _f: (960, 835) if stage[0] == "spinner" else None,
    )

    res = battle_entry.wait_for_main_menu(
        timeout=30.0,
        interval=0.5,
        capture=lambda _cfg=None: (frame, None),
        click_at_fn=_click,
        sleep=_sleep,
        clock=_clock,
        should_abort=lambda: False,
        also_accept=("deck_select",),
    )
    assert res["ok"] is True
    assert res["ui"]["state"] == "deck_select"
    assert clicks == [(960, 640), (960, 835)]
