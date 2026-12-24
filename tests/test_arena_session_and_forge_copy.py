"""Regression tests for Arena session log archiving and Forge execution log wording/postcondition."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_arena_start_and_stop_archives_runtime_battle_and_incident_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from engine import arena, automation, resident, settings, state
    from hpc_operator.actuator import battle_entry
    from hpc_operator.core.adapters.diag import context as diag_ctx
    from hpc_operator.core.bootstrap import logging_setup
    from hpc_operator.perception import config as cfg_mod
    from hpc_operator.telemetry import battle_record

    cfg_path = tmp_path / "ui_config.json"
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(cfg_mod, "_UI_CONFIG_CACHE", None)
    monkeypatch.setattr(state, "ROOT", tmp_path)
    monkeypatch.setattr(state, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(state, "RUNTIME_LOG", tmp_path / "ui_log_last.txt")
    monkeypatch.setattr(state, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(state, "CTRL", state.Controller())
    monkeypatch.setattr(state, "ENTER_STATE", {"running": False})
    monkeypatch.setattr(state, "RESTART_STATE", {"running": False})
    monkeypatch.setattr(resident, "RESIDENT", None)
    monkeypatch.setattr(arena, "_ARENA_STARTING", False)
    monkeypatch.setattr(arena, "_ARENA_THREAD", None)
    monkeypatch.setattr(arena, "_ARENA_RUNNER", None)
    monkeypatch.setattr(arena, "_ensure_stats_warmed_async", lambda: None)
    monkeypatch.setattr(automation, "register_hotkey", lambda: None)
    monkeypatch.setattr(settings, "stop_calibration", lambda: None)
    monkeypatch.setattr(state, "apply_constants", lambda *_: None)
    monkeypatch.setattr(state, "ensure_macos_awake", lambda: None)
    monkeypatch.setattr(state, "stdout_capture_start", lambda: None)
    monkeypatch.setattr(state, "stdout_capture_stop", lambda: None)
    monkeypatch.setattr(state, "is_process_elevated", lambda *_: False)
    monkeypatch.setattr(battle_entry, "clear_cancel", lambda: None)
    monkeypatch.setattr(logging_setup, "_GLOBAL_RUNTIME", None)
    cfg_mod.update_ui_config_keys(
        {"name": "ArenaTester#1234", "log_root": str(tmp_path), "strategy": "hsbox"},
        cfg_path,
    )

    done = threading.Event()

    class _FakeRunner:
        def __init__(self, run_cfg, *, logger=None, **_kw) -> None:
            self.config = run_cfg
            self.stop_requested = False
            self._logger = logger or (lambda *_a: None)

        def request_stop(self, reason: str = "user_stop") -> None:
            self.stop_requested = True

        def run(self) -> dict:
            self._logger("SYS", "-----对局阶段-----")
            self._logger("SYS", "回合 1 延时结束，开始本轮推荐读取。")
            self._logger("INFO", "[推荐] 锻造2号位卡牌")
            self._logger("WARN", "回合就绪核验失败，继续重试：turn_not_ready")
            done.set()
            return self.snapshot()

        def snapshot(self) -> dict:
            return {
                "stage": "stopped",
                "arena_mode": self.config.arena_mode,
                "draft_source": self.config.draft_source,
                "auto_battle": self.config.auto_battle,
                "picks_made": 3,
                "matches_played": 1,
                "matches_won": 1,
                "arena_wins": 1,
                "arena_losses": 0,
                "stopped_reason": "draft_completed",
            }

    monkeypatch.setattr(arena, "ArenaAutomationRunner", _FakeRunner)

    res = arena.api_arena_start(
        {
            "arena_mode": "normal",
            "draft_source": "hsreplay",
            "auto_battle": False,
            "auto_new_ticket": False,
        }
    )
    try:
        assert res["ok"] is True
        worker = arena._ARENA_THREAD
        assert done.wait(3.0)
        if worker is not None:
            worker.join(timeout=3.0)

        stamp = battle_record.session_stamp()
        assert stamp

        # 1) Runtime JSONL persisted with session.start & session.end (mode=arena)
        runtime_file = tmp_path / "logs" / "runtime" / f"{stamp}.jsonl"
        assert runtime_file.is_file(), f"missing {runtime_file}"
        events = [
            json.loads(line)
            for line in runtime_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        codes = [e.get("code") for e in events]
        assert "session.start" in codes
        assert "session.end" in codes
        end_ev = next(e for e in events if e.get("code") == "session.end")
        assert end_ev["attrs"]["mode"] == "arena"
        assert end_ev["attrs"]["picks_made"] == 3
        assert end_ev["attrs"]["games"] == 1
        assert end_ev["session"] == stamp
        assert diag_ctx.get()["strategy"] == "arena:hsbox"

        # 2) Structured battle log persisted
        battle_file = tmp_path / "logs" / f"对战日志_{stamp}.jsonl"
        assert battle_file.is_file(), f"missing {battle_file}"
        assert battle_file.read_text(encoding="utf-8").strip()

        # 3) Incidents directory uses the real session ID, never "unknown" / session=null
        assert not (tmp_path / "logs" / "incidents" / "unknown").exists()
        inc_dir = tmp_path / "logs" / "incidents" / stamp
        assert inc_dir.is_dir()
        inc_files = list(inc_dir.rglob("incident.json"))
        assert inc_files
        inc_data = json.loads(inc_files[0].read_text(encoding="utf-8"))
        assert inc_data["sample"]["session"] == stamp
        assert diag_ctx.get()["session"] == stamp
    finally:
        try:
            logging_setup.get_runtime(tmp_path).writer.close()
        except Exception:
            pass


def test_arena_advising_only_does_not_start_battle_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from engine import arena, automation, resident, state
    from hpc_operator.perception import config as cfg_mod

    cfg_path = tmp_path / "ui_config.json"
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(cfg_mod, "_UI_CONFIG_CACHE", None)
    monkeypatch.setattr(state, "ROOT", tmp_path)
    monkeypatch.setattr(state, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(state, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(state, "CTRL", state.Controller())
    monkeypatch.setattr(state, "ENTER_STATE", {"running": False})
    monkeypatch.setattr(state, "RESTART_STATE", {"running": False})
    monkeypatch.setattr(resident, "RESIDENT", None)
    monkeypatch.setattr(arena, "_ARENA_STARTING", False)
    monkeypatch.setattr(arena, "_ARENA_THREAD", None)
    monkeypatch.setattr(arena, "_ARENA_RUNNER", None)
    monkeypatch.setattr(arena, "_ensure_stats_warmed_async", lambda: None)
    monkeypatch.setattr(automation, "register_hotkey", lambda: None)
    monkeypatch.setattr(state, "apply_constants", lambda *_: None)
    cfg_mod.update_ui_config_keys(
        {"name": "ArenaTester#1234", "log_root": str(tmp_path)},
        cfg_path,
    )

    called = {"begin": 0}
    monkeypatch.setattr(
        state,
        "begin_battle_session",
        lambda: called.__setitem__("begin", called["begin"] + 1) or "stub",
    )

    done = threading.Event()

    class _FakeAdvisorRunner:
        def __init__(self, run_cfg, **_kw) -> None:
            self.config = run_cfg
            self.stop_requested = False

        def request_stop(self, reason: str = "user_stop") -> None:
            self.stop_requested = True

        def run(self) -> dict:
            done.set()
            return self.snapshot()

        def snapshot(self) -> dict:
            return {"stage": "stopped", "advising_only": True, "stopped_reason": "stopped"}

    monkeypatch.setattr(arena, "ArenaAutomationRunner", _FakeAdvisorRunner)

    res = arena.api_arena_start({"advising_only": True, "draft_source": "hsreplay"})
    assert res["ok"] is True
    worker = arena._ARENA_THREAD
    assert done.wait(3.0)
    if worker is not None:
        worker.join(timeout=3.0)
    assert called["begin"] == 0


def test_forge_instruction_preserves_forge_verb_and_postcondition() -> None:
    from hpc_operator.core.adapters.legacy.actions import TradeCardAction
    from hpc_operator.core.adapters.legacy.recommendation import (
        adapt_action,
        describe_adapted,
    )
    from hpc_operator.core.adapters.legacy.recommendation_parser import (
        RecommendationParser,
    )
    from hpc_operator.core.application.recommendation_flow import RecommendationFlow
    from hpc_operator.core.domain import ActionKind, ProposedAction, SlotRef
    from hpc_operator.core.operation_api import OperationLayer
    from hpc_operator.perception.observation_adapter import game_action_to_proposed_action
    from hpc_protocol.models import EntityRef, GameAction

    from contextlib import nullcontext

    class _RecordingClick:
        _IS_MACOS = False
        _humanization_cfg = staticmethod(lambda: None)
        hearthstone_action_session = staticmethod(lambda **_kw: nullcontext())
        action_cancellation = staticmethod(lambda *_a, **_kw: nullcontext())

        def __init__(self) -> None:
            self.events: list[tuple[str, tuple, dict]] = []

        def __getattr__(self, name: str):
            def _record(*args, **kwargs):
                self.events.append((name, args, kwargs))
                return True

            return _record

    filler_card = SimpleNamespace(
        entity_id="61",
        card_id="CS2_029",
        cardtype="SPELL",
        name="火球术",
        cost=4,
    )
    forge_card = SimpleNamespace(
        entity_id="63",
        card_id="TTN_302",
        cardtype="SPELL",
        name="泰坦锻造陷阱",
        cost=2,
    )
    ignis_card = SimpleNamespace(
        entity_id="64",
        card_id="TTN_751",
        cardtype="MINION",
        name="永恒之火伊格尼斯",
        cost=4,
    )
    state = SimpleNamespace(
        is_my_turn=True,
        game_num_turns_in_play=14,
        my_last_mana=8,
        my_hand_cards=[filler_card, forge_card, ignis_card],
    )

    # 1) Box DOM/OCR recommendation "锻造2号位卡牌"
    parser = RecommendationParser()
    ocr = SimpleNamespace(
        frame_id="f-forge",
        raw_text="锻造2号位卡牌",
        normalized_text="锻造2号位卡牌",
        confidence=0.99,
        captured_at=1.0,
    )
    proposed = parser.parse(ocr, turn_number=14, log_revision=10)
    assert proposed.action == ActionKind.TRADE_CARD

    adapted = adapt_action(proposed, state)
    assert isinstance(adapted.manual_action, TradeCardAction)
    assert adapted.manual_action.verb == "锻造"
    assert adapted.postcondition == "forge_card_changed"
    assert describe_adapted(adapted, proposed, state) == "锻造2号位手牌"

    click_stub = _RecordingClick()
    op = OperationLayer(click_module=click_stub, sleep_func=lambda _s: None)
    out = op.execute_proposed(proposed, state)
    assert out.executed is True
    assert out.adapted.description == "锻造2号位手牌"
    assert out.execution.message == "已锻造手牌：泰坦锻造陷阱"
    assert any(args[:2] == (1, 3) for _, args, _ in click_stub.events)

    # 2) Postcondition confirms when card transforms in-place (CHANGE_ENTITY) or spends mana,
    #    even though entity_id "63" stays in hand (unlike Trade where card leaves hand).
    after_unchanged = SimpleNamespace(
        is_my_turn=True,
        game_num_turns_in_play=14,
        my_last_mana=8,
        my_hand_cards=[filler_card, forge_card, ignis_card],
    )
    assert (
        RecommendationFlow._postcondition(
            "forge_card_changed", state, after_unchanged, source_entity_id="63"
        )
        is False
    )

    forged_card_same_entity = SimpleNamespace(
        entity_id="63",
        card_id="TTN_302t",
        cardtype="SPELL",
        name="泰坦锻造陷阱",
        cost=2,
    )
    after_transformed_only = SimpleNamespace(
        is_my_turn=True,
        game_num_turns_in_play=14,
        my_last_mana=8,  # even with 0-cost forge, CHANGE_ENTITY confirms it
        my_hand_cards=[filler_card, forged_card_same_entity, ignis_card],
    )
    assert (
        RecommendationFlow._postcondition(
            "forge_card_changed", state, after_transformed_only, source_entity_id="63"
        )
        is True
    )

    after_mana_spent = SimpleNamespace(
        is_my_turn=True,
        game_num_turns_in_play=14,
        my_last_mana=6,
        my_hand_cards=[filler_card, forge_card, ignis_card],
    )
    assert (
        RecommendationFlow._postcondition(
            "forge_card_changed", state, after_mana_spent, source_entity_id="63"
        )
        is True
    )

    # 3) Explicit "交易" stays "交易" + hand_card_left (even for a card mentioning 锻造 in battlecry)
    trade_proposed = ProposedAction(
        action_id="t-1",
        frame_id="f-t",
        created_at=1.0,
        turn_number=14,
        log_revision=10,
        action=ActionKind.TRADE_CARD,
        source=SlotRef("hand_slot", "friendly", 3),
        raw_instruction="交易3号位卡牌",
        normalized_instruction="交易3号位卡牌",
    )
    trade_adapted = adapt_action(trade_proposed, state)
    assert trade_adapted.manual_action.verb == "交易"
    assert trade_adapted.postcondition == "hand_card_left"
    assert describe_adapted(trade_adapted, trade_proposed, state) == "交易3号位手牌"

    # 4) Protocol GameAction(type="FORGE_CARD") without custom label preserves "锻造"
    proto_forge = GameAction(
        type="FORGE_CARD",
        source=EntityRef(entity_id="63", card_id="TTN_302", zone="HAND", name="泰坦锻造陷阱"),
        label="",
    )
    proto_proposed = game_action_to_proposed_action(proto_forge, state)
    assert proto_proposed is not None
    assert proto_proposed.normalized_instruction.startswith("锻造")
    proto_adapted = adapt_action(proto_proposed, state)
    assert proto_adapted.manual_action.verb == "锻造"
    assert proto_adapted.postcondition == "forge_card_changed"

    # 5) _pending_already_effective_fallback recognizes forged card so it never double-forges
    flow = RecommendationFlow.__new__(RecommendationFlow)
    pending_forge = SimpleNamespace(
        postcondition="forge_card_changed",
        action_kind=ActionKind.TRADE_CARD,
        turn_number=14,
        before_state=state,
        source_entity_id="63",
        target_entity_id=None,
    )
    assert flow._pending_already_effective_fallback(pending_forge, after_unchanged) is False
    assert flow._pending_already_effective_fallback(pending_forge, after_transformed_only) is True
    assert flow._pending_already_effective_fallback(pending_forge, after_mana_spent) is True


def test_arena_status_lazy_ocr_warmup_gated_by_tab_and_ladder_idle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sys
    from engine import arena, rpc_server, state
    from hpc_operator.perception import config as cfg_mod
    from hpc_strategies.hsbox.ocr import paddle_adapter

    cfg_path = tmp_path / "ui_config.json"
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(cfg_mod, "_UI_CONFIG_CACHE", None)
    monkeypatch.setattr(state, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(state, "CTRL", state.Controller())
    monkeypatch.setattr(arena, "_ensure_stats_warmed_async", lambda *_a, **_kw: None)
    monkeypatch.setattr(arena, "_passive_arena_log_snapshot", lambda *_a, **_kw: None)
    monkeypatch.setattr(arena, "_combined_public_stats_dict", lambda **_kw: {"loaded": True})
    monkeypatch.setattr(sys, "platform", "win32")

    class _FakeSharedOcr:
        def __init__(self) -> None:
            self.ready = False
            self.warming = False
            self.warmup_calls = 0

        def is_ready(self) -> bool:
            return self.ready

        def is_warming_up(self) -> bool:
            return self.warming

        def warmup_async(self) -> bool:
            self.warmup_calls += 1
            self.warming = True
            return True

    fake_ocr = _FakeSharedOcr()
    monkeypatch.setattr(paddle_adapter, "get_shared_ocr_adapter", lambda: fake_ocr)

    # 1) Default prefetch (warm_ocr=False, used while on Ladder tab) NEVER warms OCR
    res0, code0 = rpc_server.dispatch_request("GET", "/api/arena/status")
    assert code0 == 200 and res0["ok"] is True
    assert fake_ocr.warmup_calls == 0
    assert res0["ocr"] == {"ready": False, "warming": False}

    # 2) Explicit warm_ocr=1 while Ladder automation is running MUST NOT warm OCR
    state.CTRL.starting = True
    res1, code1 = rpc_server.dispatch_request("GET", "/api/arena/status?warm_ocr=1")
    assert code1 == 200 and fake_ocr.warmup_calls == 0
    assert res1["ocr"] == {"ready": False, "warming": False}

    # 3) Explicit warm_ocr=1 while Ladder is idle warms PaddleOCR once asynchronously
    state.CTRL.starting = False
    res2, code2 = rpc_server.dispatch_request("GET", "/api/arena/status?warm_ocr=1")
    assert code2 == 200 and fake_ocr.warmup_calls == 1
    assert res2["ocr"] == {"ready": False, "warming": True}

    # 4) Repeated warm_ocr=1 while already warming stays idempotent
    res3, _ = rpc_server.dispatch_request("GET", "/api/arena/status?warm_ocr=1")
    assert fake_ocr.warmup_calls == 1
    assert res3["ocr"] == {"ready": False, "warming": True}


def test_arena_runner_reports_loading_ocr_stage_before_first_cold_inspect() -> None:
    from hpc_operator.actuator.arena_runner import ArenaAutomationRunner, ArenaRunConfig
    from hpc_operator.perception.arena_vision import ArenaScreenPerception

    observed_stages_during_inspect: list[tuple[str, str]] = []
    logs: list[tuple[str, str]] = []

    class _ColdPerceiver:
        def __init__(self) -> None:
            self.ready = False
            self.runner_ref = None

        def warmup_async(self) -> None:
            pass

        def is_ocr_ready(self) -> bool:
            return self.ready

        def inspect_frame(self, _frame, **_kw) -> ArenaScreenPerception:
            snap = self.runner_ref.snapshot()
            observed_stages_during_inspect.append((snap["stage"], snap["stage_label"]))
            self.ready = True
            return ArenaScreenPerception(
                screen="ready_up",
                action_point=(1484, 826),
                note="30/30 套牌就绪",
            )

    perceiver = _ColdPerceiver()
    runner = ArenaAutomationRunner(
        ArenaRunConfig(
            arena_mode="normal",
            draft_source="fusion",
            auto_battle=False,
            advising_only=False,
            log_root="",
        ),
        perceiver=perceiver,
        capture_fn=lambda: ("fake-frame", None),
        click_fn=lambda _x, _y: True,
        sleep_fn=lambda _s: None,
        logger=lambda lvl, msg: logs.append((lvl, msg)),
    )
    perceiver.runner_ref = runner

    final = runner.run()
    assert observed_stages_during_inspect == [("loading_ocr", "加载本地 OCR 引擎")]
    assert any("正在加载本地 OCR 引擎" in msg for _lvl, msg in logs)
    assert final["stopped_reason"] == "draft_completed"

