# -*- coding: utf-8 -*-
"""Regression tests for GitHub Issues #41, #42, #43, #44, #45 and Windows CI Path(None) fix."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from hpc_operator.actuator import click_driver
from hpc_operator.actuator.click_driver import DISCOVER_CARD_X
from hpc_operator.actuator.manual_controller import ClickExecutor
from hpc_operator.perception.arena_vision import (
    ArenaVisionPerceiver,
    is_pass_level_reward_popup,
    parse_ticket_inventory_count,
)
from hpc_operator.telemetry.sample_library import (
    SampleLibraryStore,
    finalize_live_match,
    record_pilot_step,
)
from hpc_sim_pilot.training_service import HearthPilotTrainingService


def _fake_state():
    st = SimpleNamespace()
    st.game_generation = 1
    st.game_num_turns_in_play = 6
    st.log_revision = 12
    st.is_my_turn = True
    st.my_last_mana = 6
    st.my_max_mana = 6
    st.my_deck_card_num = 18
    st.oppo_deck_card_num = 19
    st.oppo_hand_card_num = 4
    st.box_context = {}
    st.my_hero = SimpleNamespace(
        card_id="HERO_11", card_class="DEATHKNIGHT", health=22, max_health=30, armor=0, attack=0, exhausted=True
    )
    st.oppo_hero = SimpleNamespace(
        card_id="HERO_08", card_class="MAGE", health=25, max_health=30, armor=0, attack=0
    )
    st.my_hero_power = SimpleNamespace(card_id="HERO_11bp", current_cost=2, exhausted=False)
    st.my_weapon = None
    st.oppo_weapon = None
    st.my_secrets = []
    st.oppo_secrets = []
    st.my_locations = []
    st.oppo_locations = []
    st.general_choice_cards = {}
    st.my_hand_cards = []
    st.my_minions = []
    st.oppo_minions = []
    return st


# ---------------------------------------------------------------------------
# Issue #41: Arena 50/10/20 tickets misclassified as 0 tickets via substring
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0张通票", 0),
        ("0张旅店通票", 0),
        ("1张通票", 1),
        ("10张通票", 10),
        ("20张旅店通票", 20),
        ("50张通票", 50),
        ("100张通票", 100),
        ("最佳奖励 50张通票 获取更多", 50),
        ("没有通票数字", None),
    ],
)
def test_issue41_parse_ticket_inventory_count(text: str, expected: int | None):
    assert parse_ticket_inventory_count(text) == expected


def test_issue41_fifty_tickets_not_treated_as_zero_tickets():
    perceiver = ArenaVisionPerceiver(ocr_backend=SimpleNamespace(name="vision"))
    work_lines = [
        ("最佳奖励", 0.99, (300, 200)),
        ("50张通票", 0.99, (1420, 740)),
        ("获取更多", 0.99, (1420, 790)),
        ("1张通票", 0.99, (1420, 860)),
        ("开始", 0.99, (1420, 900)),
    ]
    pay_text = "最佳奖励 50张通票 获取更多 使用1张通票 开始"
    res = perceiver._resolve_ticket_action_from_lines(
        work_lines,
        pay_text,
        target_mode="normal",
        ticket_flow_state="",
    )
    assert res is not None
    _pt, kind, _sec, _note = res
    assert kind != "open_gold_shop"


def test_issue41_zero_tickets_still_opens_gold_shop():
    perceiver = ArenaVisionPerceiver(ocr_backend=SimpleNamespace(name="vision"))
    work_lines = [
        ("最佳奖励", 0.99, (300, 200)),
        ("0张通票", 0.99, (1420, 740)),
        ("获取更多", 0.99, (1420, 790)),
    ]
    pay_text = "最佳奖励 0张通票 获取更多"
    res = perceiver._resolve_ticket_action_from_lines(
        work_lines,
        pay_text,
        target_mode="normal",
        ticket_flow_state="",
    )
    assert res is not None
    _pt, kind, _sec, _note = res
    assert kind == "open_gold_shop"


# ---------------------------------------------------------------------------
# Issue #43: Tavern Pass level-up reward popup ("等级121奖励！ 50金币")
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("等级121奖励！ 50 传统对战奖励！ 50金币", True),
        ("等级 42 奖励！ 奖励路线 100金币", True),
        ("通行证奖励 领取", True),
        ("150金币 购买 旅店通票", False),
        ("等级121奖励！ 符文石 128", False),
        ("等级121奖励！ 购买 300金币", False),
        ("50张通票 获取更多", False),
    ],
)
def test_issue43_is_pass_level_reward_popup(text: str, expected: bool):
    assert is_pass_level_reward_popup(text) is expected


def test_issue43_pass_reward_popup_classified_as_post_game_not_ticket_entry():
    perceiver = ArenaVisionPerceiver(ocr_backend=SimpleNamespace(name="vision", _use_apple_vision=True))
    fake_lines = [
        ("等级121奖励！", 0.99, (960, 280)),
        ("50", 0.99, (960, 520)),
        ("传统对战奖励！", 0.99, (960, 660)),
        ("50金币", 0.99, (960, 710)),
    ]
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    with (
        patch.object(perceiver, "_recognize_roi", return_value=fake_lines),
        patch("hpc_operator.actuator.battle_entry.to_reference", return_value=frame),
        patch("hpc_operator.actuator.battle_entry.identify", return_value={"state": "unknown"}),
    ):
        perc = perceiver.inspect_frame(
            frame,
            target_mode="normal",
            draft_mode_log="ACTIVE_DRAFT_DECK",
        )
    assert perc.screen == "post_game"
    assert perc.action_point == (960, 540)


# ---------------------------------------------------------------------------
# Issue #42: Choose One (2-option) card X coordinates and unfold wait
# ---------------------------------------------------------------------------


def test_issue42_two_option_choose_one_coordinates_avoid_center_gap():
    assert DISCOVER_CARD_X[2] == (685, 1235)
    boxes: list[tuple[object, tuple[int, int]]] = []

    with patch.object(
        click_driver,
        "_click_battle_box",
        side_effect=lambda rect, center: boxes.append((rect, center)),
    ):
        click_driver.choose_discover_card(0, 2)
        click_driver.choose_discover_card(1, 2)

    assert len(boxes) == 2
    left_rect, left_center = boxes[0]
    right_rect, right_center = boxes[1]
    assert left_center == (685, 500)
    assert right_center == (1235, 500)
    assert (left_rect.left, left_rect.right) == (640, 730)
    assert (right_rect.left, right_rect.right) == (1190, 1280)


def test_issue42_choose_one_unfold_delay_at_least_550ms():
    sleeps: list[float] = []
    chosen: list[tuple[int, int]] = []

    executor = ClickExecutor.__new__(ClickExecutor)
    executor.choice_waiter = None
    executor.sleep = lambda sec: sleeps.append(float(sec))  # type: ignore[method-assign]
    executor._popup_unfold_delay = lambda: 0.25  # type: ignore[method-assign]
    executor.click = SimpleNamespace(
        choose_discover_card=lambda idx, cnt: chosen.append((idx, cnt))
    )

    choice = SimpleNamespace(
        choice_index=1,
        choice_count=2,
        choice_entity_id=None,
        choice_card_id=None,
        choice_parent_entity_id=None,
    )
    executor._select_choose_one(choice)
    assert chosen == [(1, 2)]
    assert sleeps and sleeps[-1] >= 0.55


# ---------------------------------------------------------------------------
# Issue #45: Batch redacted export zip prompt/example + nested JSON import
# ---------------------------------------------------------------------------


def test_issue45_redacted_zip_includes_prompt_example_and_nested_import_compat(tmp_path: Path):
    store = SampleLibraryStore(root_dir=tmp_path / "sample_library")
    match_id = record_pilot_step(
        state=_fake_state(),
        strategy_key="hearthpilot:冰霜DK",
        deck_name="冰霜DK",
        action_type="PLAY_CARD",
        action_text="出牌测试",
        winrate=42.5,
        session_key="issue45-test",
        store=store,
    )
    assert match_id is not None
    finalize_live_match(won=False, store=store)

    zip_path = tmp_path / "export.zip"
    res = store.export_matches_zip([match_id], output_path=zip_path)
    assert res["ok"] is True
    assert res["match_count"] == 1

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        assert "README_AI_REVIEW.md" in names
        assert "AI_REVIEW_PROMPT.md" in names
        assert "analysis.example.jsonl" in names

        prompt_text = zf.read("AI_REVIEW_PROMPT.md").decode("utf-8")
        assert "strategy_value" in prompt_text
        assert "simulator_rule" in prompt_text
        assert "log_parser" in prompt_text
        assert "box_ocr_dom" in prompt_text
        assert "match_id" in prompt_text

        example_lines = [
            ln.strip()
            for ln in zf.read("analysis.example.jsonl").decode("utf-8").splitlines()
            if ln.strip()
        ]
        assert len(example_lines) == 1
        example_obj = json.loads(example_lines[0])
        assert example_obj["match_id"] == match_id
        assert example_obj["attribution"] in {
            "strategy_value",
            "simulator_rule",
            "log_parser",
            "box_ocr_dom",
        }

    # Nested report format returned by external AI models (Issue #45 reproduction)
    nested_report = json.dumps(
        {
            "总体结论": {"胜率": "50%"},
            "败局归因": [
                {
                    "match_id": match_id,
                    "attribution": "场面争夺与清场压力",
                    "root_cause": "第 6 回合交解过早导致后续断解",
                    "training_suggestion": "增加对抗快攻场景自博弈权重",
                    "add_to_benchmark": True,
                    "tags": ["clear_timing"],
                }
            ],
        },
        ensure_ascii=False,
    )
    imp = store.import_analysis_jsonl(nested_report)
    assert imp["ok"] is True
    assert imp["updated"] == 1
    assert imp["warnings"] and any("attribution" in w for w in imp["warnings"])

    # Distinguish "no match_id field in JSON" vs "unknown match_id"
    no_id_res = store.import_analysis_jsonl(json.dumps({"summary": "only prose"}))
    assert no_id_res["ok"] is False
    assert "match_id" in no_id_res["error"]

    unknown_id_res = store.import_analysis_jsonl(
        json.dumps({"match_id": "nonexistent_match_999", "attribution": "strategy_value"})
    )
    assert unknown_id_res["ok"] is False
    assert "本地样本库" in unknown_id_res["error"]


# ---------------------------------------------------------------------------
# CI Path(None) fix: delete_model when active checkpoint path is None
# ---------------------------------------------------------------------------


def test_ci_delete_model_handles_none_active_checkpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc = HearthPilotTrainingService(project_root=tmp_path)
    run = svc._runs_dir / "demo-none-ckpt"
    run.mkdir(parents=True)
    (run / "final.pt").write_bytes(b"fake-ckpt")
    model_id = "run:demo-none-ckpt"
    (run / "run_meta.json").write_text(json.dumps({"model_id": model_id, "source": "restored"}), encoding="utf-8")

    monkeypatch.setattr(
        "hpc_sim_pilot.training_service.resolve_hearthpilot_paths",
        lambda *_a, **_kw: {
            "pilot_root": tmp_path / "pilot",
            "checkpoint": None,
            "is_official_bundle": False,
        },
    )

    res = svc.delete_model(model_id)
    assert res["ok"] is True
    assert svc.get_model(model_id) is None
