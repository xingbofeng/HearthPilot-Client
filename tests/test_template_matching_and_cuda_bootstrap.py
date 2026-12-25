"""Regression tests for GitHub Issues #14, #15, and group chat turn/player tracking."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Issue #14: Small windowed mode template match & unselected deck guard
# ---------------------------------------------------------------------------
def test_small_window_downscale_upscale_template_match(tmp_path, monkeypatch):
    from hpc_operator.actuator import battle_entry

    # Create a crisp synthetic high-frequency button template at reference 1920x1080 scale
    rng = np.random.default_rng(42)
    tmpl = rng.integers(30, 225, size=(48, 120), dtype=np.uint8)
    # Add crisp high-contrast stripes that degrade sharply when downscaled to 1024x576 and upscaled back
    tmpl[::2, :] = np.clip(tmpl[::2, :].astype(int) + 60, 0, 255).astype(np.uint8)
    tmpl[1::2, :] = np.clip(tmpl[1::2, :].astype(int) - 60, 0, 255).astype(np.uint8)

    user_dir = tmp_path / "ui_templates"
    user_dir.mkdir()
    ok, buf = cv2.imencode(".png", tmpl)
    assert ok
    (user_dir / "traditional_text.png").write_bytes(buf.tobytes())

    monkeypatch.setattr(battle_entry, "USER_TEMPLATE_DIR", user_dir)
    battle_entry.clear_template_cache()

    # Build a 1920x1080 reference canvas with the template placed in the traditional box,
    # then downscale to 1024x576 (small windowed capture) and upscale via to_reference().
    box = battle_entry.MAIN_MENU_BATTLE_DEFAULT
    canvas = np.full((1080, 1920, 3), 20, dtype=np.uint8)
    cx = (box[0] + box[2]) // 2
    cy = (box[1] + box[3]) // 2
    x0 = cx - tmpl.shape[1] // 2
    y0 = cy - tmpl.shape[0] // 2
    canvas[y0 : y0 + tmpl.shape[0], x0 : x0 + tmpl.shape[1]] = cv2.cvtColor(tmpl, cv2.COLOR_GRAY2BGR)

    small_frame = cv2.resize(canvas, (1024, 576), interpolation=cv2.INTER_AREA)
    ref_gray = cv2.cvtColor(battle_entry.to_reference(small_frame), cv2.COLOR_BGR2GRAY)

    # With source_size=(1024, 576), resolution-matched template fallback succeeds cleanly.
    ev = battle_entry._visible(ref_gray, box, "traditional", source_size=(1024, 576))
    assert ev["visible"] is True
    assert ev["score"] >= 0.72
    battle_entry.clear_template_cache()


def test_user_template_dir_takes_precedence_over_bundled(tmp_path, monkeypatch):
    from hpc_operator.actuator import battle_entry

    custom = np.tile(np.linspace(20, 230, 80, dtype=np.uint8), (32, 1))
    user_dir = tmp_path / "ui_templates"
    user_dir.mkdir()
    ok, buf = cv2.imencode(".png", custom)
    assert ok
    (user_dir / "start_text.png").write_bytes(buf.tobytes())

    monkeypatch.setattr(battle_entry, "USER_TEMPLATE_DIR", user_dir)
    battle_entry.clear_template_cache()
    loaded, reason = battle_entry.load_template("start")
    assert reason is None
    assert loaded is not None
    assert loaded.shape == (32, 80)
    battle_entry.clear_template_cache()


def test_unselected_deck_grey_start_button_blocks_click(monkeypatch):
    from hpc_operator.actuator import battle_entry, fsm_action

    # Simulate deck_select screen where start button is greyed out (visible=False, low score ~0.20)
    monkeypatch.setattr(fsm_action, "quitting_flag", False)
    monkeypatch.setattr(fsm_action, "stop_after_current_game", False)
    monkeypatch.setattr(fsm_action, "choose_hero_count", 0)
    monkeypatch.setattr(fsm_action, "print_out", lambda: None)
    monkeypatch.setattr(fsm_action, "_try_click_offline_reconnect", lambda: False)
    monkeypatch.setattr(fsm_action, "_abort_if_box_crashed", lambda **kw: False)
    monkeypatch.setattr(fsm_action, "_read_rank_target", lambda **kw: "")
    monkeypatch.setattr(fsm_action, "_start_milestone", lambda *a, **kw: None)
    monkeypatch.setattr(
        battle_entry,
        "capture_client_frame",
        lambda: (np.zeros((720, 1280, 3), dtype=np.uint8), None),
    )
    monkeypatch.setattr(
        battle_entry,
        "identify",
        lambda frame, config=None: {
            "state": "deck_select",
            "traditional": {"visible": False, "score": 0.05},
            "deck_select_title": {"visible": True, "score": 0.94},
            "start": {"visible": False, "score": 0.20},
            "source_size": [1280, 720],
        },
    )
    monkeypatch.setattr(fsm_action.time, "sleep", lambda *a, **kw: None)

    clicked = []
    monkeypatch.setattr(fsm_action.click, "run_hearthstone_action", lambda fn: clicked.append(fn))

    next_state = fsm_action.ChoosingHeroAction()
    assert clicked == [], "Must NOT click grey Start button when no deck is selected"
    assert next_state == fsm_action.FSM_CHOOSING_HERO
    assert fsm_action.choose_hero_count == 0, "Waiting for deck selection must not burn choose_hero_count"


def test_desktop_start_button_borderline_score_and_color_glow_guard(monkeypatch):
    """Regression: desktop 1920x1080 active glowing Start button scoring 0.7967 (just under 0.80)
    must pass cleanly, while a truly desaturated grey Start button on a colorful deck-select
    screen must remain blocked even if grayscale NCC is high, and waiting must not hit FSM_ERROR.
    """
    from hpc_operator.actuator import battle_entry, fsm_action

    assert battle_entry.ncc_threshold("start") == battle_entry.START_NCC_MIN
    assert battle_entry.ncc_threshold("start") < 0.7963
    assert battle_entry.ncc_threshold("traditional") == battle_entry.NCC_MIN

    # Warm colorful tavern deck-select frame (BGR)
    def _make_deck_frame(start_bgr: tuple[int, int, int]) -> np.ndarray:
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        frame[:, :] = (42, 88, 148)  # warm tavern wood
        frame[865:935, 1325:1475] = start_bgr
        return frame

    # Case 1: Desktop active glowing blue Start button with score=0.7967 -> clickable!
    active_frame = _make_deck_frame((220, 155, 35))
    ui_borderline = {
        "state": "deck_select",
        "start": {"visible": True, "score": 0.7967, "point": [1400, 900]},
        "source_size": [1920, 1080],
    }
    ok, diag = battle_entry.start_button_clickable(active_frame, ui_borderline)
    assert ok is True
    assert diag["reason"] == "template_ok"
    assert diag["greyed_out"] is False

    # Case 2: Exotic scaling drops NCC to 0.67, but glowing cyan-blue orb rescues it!
    ui_low_ncc_glow = {
        "state": "deck_select",
        "start": {"visible": False, "score": 0.6712, "point": [1400, 900]},
        "source_size": [1920, 1017],
    }
    ok_rescue, diag_rescue = battle_entry.start_button_clickable(active_frame, ui_low_ncc_glow)
    assert ok_rescue is True
    assert diag_rescue["reason"] == "glow_rescue"

    # Case 3: Truly greyed-out Start button on colorful tavern frame is blocked even at score=0.82!
    grey_frame = _make_deck_frame((92, 92, 92))
    ui_grey = {
        "state": "deck_select",
        "start": {"visible": True, "score": 0.8210, "point": [1400, 900]},
        "source_size": [1920, 1080],
    }
    ok_grey, diag_grey = battle_entry.start_button_clickable(grey_frame, ui_grey)
    assert ok_grey is False
    assert diag_grey["reason"] == "greyed_out"
    assert diag_grey["greyed_out"] is True

    # Case 4: Dimmed Start button behind matching spinner (mean_luma < 68) does NOT trigger glow rescue
    dim_frame = _make_deck_frame((65, 45, 12))
    ok_dim, _ = battle_entry.start_button_clickable(dim_frame, ui_low_ncc_glow)
    assert ok_dim is False

    # Case 5: ChoosingHeroAction clicks match_opponent cleanly on active 0.7967 frame
    monkeypatch.setattr(fsm_action, "quitting_flag", False)
    monkeypatch.setattr(fsm_action, "stop_after_current_game", False)
    monkeypatch.setattr(fsm_action, "choose_hero_count", 0)
    monkeypatch.setattr(fsm_action, "print_out", lambda: None)
    monkeypatch.setattr(fsm_action, "_try_click_offline_reconnect", lambda: False)
    monkeypatch.setattr(fsm_action, "_abort_if_box_crashed", lambda **kw: False)
    monkeypatch.setattr(fsm_action, "_read_rank_target", lambda **kw: "")
    monkeypatch.setattr(fsm_action, "_start_milestone", lambda *a, **kw: None)
    monkeypatch.setattr(fsm_action.time, "sleep", lambda *a, **kw: None)

    monkeypatch.setattr(battle_entry, "capture_client_frame", lambda: (active_frame, None))
    monkeypatch.setattr(battle_entry, "identify", lambda frame, config=None: ui_borderline)
    clicked = []
    monkeypatch.setattr(fsm_action.click, "run_hearthstone_action", lambda fn: clicked.append(fn))
    assert fsm_action.ChoosingHeroAction() == fsm_action.FSM_MATCHING
    assert clicked == [fsm_action.click.match_opponent]

    # Case 6: Waiting >20 cycles on a greyed-out Start button never hits FSM_ERROR
    clicked.clear()
    fsm_action.choose_hero_count = 0
    monkeypatch.setattr(battle_entry, "capture_client_frame", lambda: (grey_frame, None))
    monkeypatch.setattr(battle_entry, "identify", lambda frame, config=None: ui_grey)
    for _ in range(25):
        assert fsm_action.ChoosingHeroAction() == fsm_action.FSM_CHOOSING_HERO
    assert clicked == []
    assert fsm_action.choose_hero_count == 0


# ---------------------------------------------------------------------------
# Issue #15: Smart CUDA plan selection, Blackwell check, preflight & overlay
# ---------------------------------------------------------------------------
def test_select_cuda_plan_by_driver_and_gpu():
    cuda_rt = _load_script("cuda_runtime")

    plan_1660 = cuda_rt.select_cuda_plan(
        {"available": True, "gpu_name": "NVIDIA GeForce GTX 1660 SUPER", "driver_version": "560.94", "compute_cap": "7.5"}
    )
    assert plan_1660["tag"] == "cu124"
    assert plan_1660["blackwell"] is False

    plan_5060_575 = cuda_rt.select_cuda_plan(
        {"available": True, "gpu_name": "NVIDIA GeForce RTX 5060", "driver_version": "575.10", "compute_cap": "12.0"}
    )
    assert plan_5060_575["tag"] == "cu128"
    assert plan_5060_575["blackwell"] is True

    plan_5090_585 = cuda_rt.select_cuda_plan(
        {"available": True, "gpu_name": "NVIDIA GeForce RTX 5090", "driver_version": "585.00", "compute_cap": "12.0"}
    )
    assert plan_5090_585["tag"] == "cu132"
    assert plan_5090_585["blackwell"] is True

    with pytest.raises(RuntimeError, match="570"):
        cuda_rt.select_cuda_plan(
            {"available": True, "gpu_name": "NVIDIA GeForce RTX 5070", "driver_version": "560.94", "compute_cap": "12.0"}
        )


def test_preflight_check_cuda_friendly_errors(monkeypatch):
    cuda_rt = _load_script("cuda_runtime")

    monkeypatch.setattr(cuda_rt, "_run_cuda_smoke", lambda *a, **kw: (False, "AssertionError: CPU_ONLY_TORCH"))
    ok, msg = cuda_rt.preflight_check_cuda()
    assert not ok
    assert "CPU 版 PyTorch" in msg

    monkeypatch.setattr(cuda_rt, "_run_cuda_smoke", lambda *a, **kw: (False, "CUDA error: no kernel image is available for execution on the device"))
    ok, msg = cuda_rt.preflight_check_cuda()
    assert not ok
    assert "RTX 50" in msg

    monkeypatch.setattr(cuda_rt, "_run_cuda_smoke", lambda *a, **kw: (True, "OK:2.6.0+cu124:12.4:GTX 1660 SUPER"))
    ok, msg = cuda_rt.preflight_check_cuda()
    assert ok


def test_activate_preserves_verified_cu124_overlay_across_upgrades(tmp_path, monkeypatch):
    cuda_rt = _load_script("cuda_runtime")
    overlay = tmp_path / "data" / "cuda" / "torch-cu124-cp312" / "torch"
    overlay.mkdir(parents=True)
    (overlay / "__init__.py").write_text("", encoding="utf-8")

    monkeypatch.setenv("PYTHONPATH", "")
    monkeypatch.setattr(cuda_rt, "select_cuda_plan", lambda *a, **kw: {"variant": "torch-2.15.0-cu132-cp312"})
    monkeypatch.setattr(cuda_rt, "_usable", lambda p: p.name == "torch-cu124-cp312")
    monkeypatch.setattr(cuda_rt.sys, "path", list(cuda_rt.sys.path))

    assert cuda_rt.activate(tmp_path) is True
    assert Path(cuda_rt.sys.path[0]).name == "torch-cu124-cp312"


# ---------------------------------------------------------------------------
# Group Chat Bug: empty/placeholder/stale MY_NAME still tracks my turn
# ---------------------------------------------------------------------------
def test_group_chat_empty_or_stale_my_name_tracks_my_turn(monkeypatch):
    from hpc_operator.perception import log_state

    for bad_name in ("", "YOURNAME#1234", "OldAccount#9999"):
        monkeypatch.setattr(log_state, "MY_NAME", bad_name)
        st = log_state.LogState()
        # Register game + player entities (Entity 2 -> Player 1, Entity 3 -> Player 2)
        st.add_entity("1", log_state.GameEntity())
        st.game_entity_id = "1"
        st.add_player_entity("2", "1", log_state.PlayerEntity())
        st.add_player_entity("3", "2", log_state.PlayerEntity())

        # Feed Power.log PlayerID mapping lines
        for line in (
            "D 12:00:01.0000000 GameState.DebugPrintGame() - PlayerID=1, PlayerName=哥的狂鼠贼坑#5367",
            "D 12:00:01.0000000 GameState.DebugPrintGame() - PlayerID=2, PlayerName=UNKNOWN HUMAN PLAYER",
        ):
            parsed = log_state.parse_line(line)
            assert parsed is not None
            log_state.update_state(st, parsed)

        assert st.my_player_id == "1", f"Failed with MY_NAME={bad_name!r}: my_player_id={st.my_player_id}"
        assert st.my_name == "哥的狂鼠贼坑#5367"

        # Simulate CURRENT_PLAYER TAG_CHANGE for me vs opponent
        eid_me, is_me = log_state._resolve_player_entity_id(st, "哥的狂鼠贼坑#5367")
        eid_opp, is_opp_me = log_state._resolve_player_entity_id(st, "UNKNOWN HUMAN PLAYER")
        assert (eid_me, is_me) == ("2", True), f"MY_NAME={bad_name!r} -> {(eid_me, is_me)}"
        assert (eid_opp, is_opp_me) == ("3", False), f"MY_NAME={bad_name!r} -> {(eid_opp, is_opp_me)}"

        # Feed real TAG_CHANGE CURRENT_PLAYER=1 on local player and verify is_my_turn becomes True
        turn_line = log_state.parse_line(
            "D 12:00:05.0000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=哥的狂鼠贼坑#5367 tag=CURRENT_PLAYER value=1 \n"
        )
        assert turn_line is not None
        log_state.update_state(st, turn_line)
        assert st.is_my_turn is True, f"MY_NAME={bad_name!r} failed to set is_my_turn=True"

        # When opponent concedes/loses and Hearthstone reveals their real BattleTag
        # (initially UNKNOWN HUMAN PLAYER), their PLAYSTATE=LOST must update oppo_entity,
        # NOT overwrite my_entity's PLAYSTATE=WON!
        for end_line in (
            "D 12:53:44.3448750 GameState.DebugPrintPower() - TAG_CHANGE Entity=Nuyoah#5496 tag=PLAYSTATE value=CONCEDED \n",
            "D 12:53:44.3448750 GameState.DebugPrintPower() - TAG_CHANGE Entity=哥的狂鼠贼坑#5367 tag=PLAYSTATE value=WON \n",
            "D 12:53:44.3448750 GameState.DebugPrintPower() - TAG_CHANGE Entity=Nuyoah#5496 tag=PLAYSTATE value=LOST \n",
        ):
            parsed = log_state.parse_line(end_line)
            assert parsed is not None
            log_state.update_state(st, parsed)
        assert st.my_entity.query_tag("PLAYSTATE") == "WON", f"MY_NAME={bad_name!r} overwrote my PLAYSTATE!"
        assert st.oppo_entity.query_tag("PLAYSTATE") == "LOST"
        assert st.my_name == "哥的狂鼠贼坑#5367"
        assert st.oppo_name == "Nuyoah#5496"


def test_training_worker_metric_scalar_handles_cuda_like_tensors():
    from hpc_sim_pilot import training_worker

    class FakeCudaScalarTensor:
        def __init__(self, val: float):
            self._val = val
            self._on_cpu = False

        def detach(self):
            return self

        def cpu(self):
            cloned = FakeCudaScalarTensor(self._val)
            cloned._on_cpu = True
            return cloned

        def item(self):
            if not self._on_cpu:
                raise TypeError("can't convert cuda:0 device type tensor to numpy")
            return self._val

        def __array__(self, *a, **kw):
            raise TypeError("can't convert cuda:0 device type tensor to numpy")

    updates = [
        {"pg_loss": FakeCudaScalarTensor(0.25), "vf_loss": FakeCudaScalarTensor(0.5), "entropy": FakeCudaScalarTensor(1.2), "policy_steps": 10},
        {"pg_loss": FakeCudaScalarTensor(0.75), "vf_loss": FakeCudaScalarTensor(1.5), "entropy": FakeCudaScalarTensor(0.8), "policy_steps": 14},
    ]
    assert abs(training_worker._mean_metric(updates, "pg_loss") - 0.5) < 1e-6
    assert abs(training_worker._mean_metric(updates, "vf_loss") - 1.0) < 1e-6
    assert abs(training_worker._mean_metric(updates, "entropy") - 1.0) < 1e-6

