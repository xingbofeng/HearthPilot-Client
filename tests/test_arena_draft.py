"""End-to-end unit tests for Arena auto-draft, public stats feed, perception, runner, and RPC routes."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from hpc_operator.actuator import fsm_action
from hpc_operator.actuator.arena_runner import (
    ArenaAutomationRunner,
    ArenaRunConfig,
    compute_mana_curve,
    summarize_drafted_deck,
)
from hpc_operator.perception.arena_log import ArenaLogTracker, ensure_arena_log_config
from hpc_operator.perception.arena_vision import ArenaVisionPerceiver
from hpc_operator.perception.card_catalog import CardCatalog, default_catalog
from hpc_protocol import DraftCandidate, DraftObservation
from hpc_strategies.arena import (
    HsReplayArenaStatsFeed,
    PublicArenaDraftStrategy,
    parse_hsreplay_arena_payload,
)


@pytest.fixture(autouse=True)
def _isolated_arena_test_sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Isolate ui_config.json, HPC_HOME, stats warming, and real log.config from workspace/user state."""
    from engine import arena as engine_arena
    from engine import state as engine_state
    from hpc_operator.actuator import arena_runner as ar_mod
    from hpc_operator.perception import config as cfg_mod
    from hpc_strategies.arena import firestone_feed as fs_feed_mod
    from hpc_strategies.arena import hsreplay_feed as feed_mod

    cfg_file = tmp_path / "isolated_ui_config.json"
    monkeypatch.setenv("HPC_HOME", str(tmp_path))
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", cfg_file)
    monkeypatch.setattr(cfg_mod, "_UI_CONFIG_CACHE", None)
    monkeypatch.setattr(engine_state, "CONFIG_PATH", cfg_file)
    monkeypatch.setattr(ar_mod, "ensure_arena_log_config", lambda: {"arena_log_config_changed": False})
    isolated_feed = HsReplayArenaStatsFeed(
        cache_path=tmp_path / "isolated_hsreplay_cache.json",
        fetcher=lambda _u: (_ for _ in ()).throw(OSError("test network disabled")),
    )
    isolated_fs_feed = fs_feed_mod.FirestoneArenaStatsFeed(
        cache_dir=tmp_path / "isolated_fs_cache",
        fetcher=lambda _u: (_ for _ in ()).throw(OSError("test network disabled")),
    )
    monkeypatch.setattr(feed_mod, "_DEFAULT_FEED", isolated_feed)
    monkeypatch.setattr(fs_feed_mod, "_DEFAULT_FIRESTONE_FEED", isolated_fs_feed)
    monkeypatch.setattr(engine_arena, "_ensure_stats_warmed_async", lambda *_a, **_kw: None)
    cfg_mod.update_ui_config_keys({"name": "Tester#1234", "log_root": str(tmp_path), "strategy": "rule:midrange"})


def _sample_hsreplay_payload() -> dict[str, Any]:
    return {
        "data": {
            "ALL": [
                {
                    "card_id": "END_037",
                    "popularity": 1.2,
                    "avg_copies_in_deck": 1.0,
                    "win_rate": 58.5,
                    "drawn_win_rate": 61.2,
                    "played_win_rate": 63.0,
                    "num_games": 4200,
                    "draft_only": True,
                },
                {
                    "card_id": "TOT_332",
                    "popularity": 1.2,
                    "avg_copies_in_deck": 1.0,
                    "win_rate": 58.5,
                    "drawn_win_rate": 60.4,
                    "played_win_rate": 61.0,
                    "num_games": 4200,
                    "draft_only": False,
                    "package_only": True,
                    "package_key_card_ids": ["END_037"],
                },
                {
                    "card_id": "CS2_029",  # 火球术
                    "popularity": 18.0,
                    "avg_copies_in_deck": 1.35,
                    "win_rate": 56.2,
                    "drawn_win_rate": 58.8,
                    "played_win_rate": 61.5,
                    "num_games": 15000,
                    "draft_only": True,
                    "package_key_card_ids": ["END_037"],
                },
                {
                    "card_id": "CS2_032",  # 烈焰风暴
                    "popularity": 14.0,
                    "avg_copies_in_deck": 1.15,
                    "win_rate": 55.8,
                    "drawn_win_rate": 57.9,
                    "played_win_rate": 60.0,
                    "num_games": 12000,
                    "draft_only": True,
                    "package_key_card_ids": ["END_037"],
                },
                {
                    "card_id": "CS2_231",  # 小精灵 (weak filler)
                    "popularity": 0.4,
                    "avg_copies_in_deck": 1.0,
                    "win_rate": 43.0,
                    "drawn_win_rate": 41.5,
                    "played_win_rate": 40.0,
                    "num_games": 1800,
                    "draft_only": True,
                },
                {
                    "card_id": "CS2_172",  # 血沼迅猛龙 (2-drop minion)
                    "popularity": 9.5,
                    "avg_copies_in_deck": 1.2,
                    "win_rate": 52.0,
                    "drawn_win_rate": 52.6,
                    "played_win_rate": 51.8,
                    "num_games": 8000,
                    "draft_only": True,
                },
                {
                    "card_id": "CS2_186",  # 作战傀儡 (7-drop minion)
                    "popularity": 4.0,
                    "avg_copies_in_deck": 1.05,
                    "win_rate": 51.8,
                    "drawn_win_rate": 52.4,
                    "played_win_rate": 52.0,
                    "num_games": 6000,
                    "draft_only": True,
                },
                {
                    "card_id": "CS2_106",  # 炽炎战斧 (weapon)
                    "popularity": 12.0,
                    "avg_copies_in_deck": 1.3,
                    "win_rate": 53.0,
                    "drawn_win_rate": 53.5,
                    "played_win_rate": 54.0,
                    "num_games": 7500,
                    "draft_only": True,
                },
            ],
            "MAGE": [
                {
                    "card_id": "CS2_029",
                    "popularity": 32.0,
                    "avg_copies_in_deck": 1.4,
                    "win_rate": 57.5,
                    "drawn_win_rate": 59.6,
                    "played_win_rate": 62.0,
                    "num_games": 9500,
                    "draft_only": True,
                },
            ],
            "WARRIOR": [
                {
                    "card_id": "CS2_106",
                    "popularity": 25.0,
                    "avg_copies_in_deck": 1.3,
                    "win_rate": 48.2,
                    "drawn_win_rate": 49.5,
                    "played_win_rate": 50.1,
                    "num_games": 7000,
                    "draft_only": True,
                },
            ],
            "PRIEST": [
                {
                    "card_id": "CS2_231",
                    "popularity": 5.0,
                    "avg_copies_in_deck": 1.0,
                    "win_rate": 45.0,
                    "drawn_win_rate": 44.0,
                    "played_win_rate": 43.0,
                    "num_games": 4000,
                    "draft_only": True,
                },
            ],
        },
        "selected_params": [
            "ArenaGameTypeFilter.BGT_UNDERGROUND_ARENA",
            "ArenaTimestampRangeFilter.LAST_4_DAYS",
        ],
        "metadata": {"meta_period_id": 19},
    }


def test_hsreplay_feed_parsing_packages_and_disk_cache(tmp_path: Path) -> None:
    payload = _sample_hsreplay_payload()
    snap = parse_hsreplay_arena_payload(payload, fetched_at=1700000000.0, source="injected")
    assert "END_037" in snap.pool_card_ids
    assert "TOT_332" in snap.pool_card_ids
    assert snap.meta_period_id == 19
    assert snap.legendary_packages["END_037"] == ("CS2_029", "CS2_032", "TOT_332")
    assert snap.class_tiers["MAGE"].win_rate > snap.class_tiers["WARRIOR"].win_rate
    assert snap.class_tiers["WARRIOR"].win_rate > snap.class_tiers["PRIEST"].win_rate

    cache_file = tmp_path / "arena_stats_cache.json"
    calls = {"n": 0}

    def _fake_fetcher(_url: str) -> bytes:
        import json

        calls["n"] += 1
        return json.dumps(payload).encode("utf-8")

    feed = HsReplayArenaStatsFeed(cache_path=cache_file, fetcher=_fake_fetcher, clock=lambda: 1700000100.0)
    s1 = feed.snapshot(allow_network=True)
    assert s1 is not None and s1.source == "network"
    assert calls["n"] == 1
    assert cache_file.is_file()

    # Second feed instance should load from 24h disk cache without touching network
    feed2 = HsReplayArenaStatsFeed(
        cache_path=cache_file,
        fetcher=lambda _u: (_ for _ in ()).throw(RuntimeError("network disabled")),
        clock=lambda: 1700000500.0,
    )
    s2 = feed2.snapshot(allow_network=True)
    assert s2 is not None and s2.source == "cache"
    assert len(s2.pool_card_ids) == len(s1.pool_card_ids)


def test_public_arena_draft_strategy_hero_package_curve_and_offline_fallback(tmp_path: Path) -> None:
    cat = default_catalog()
    assert cat is not None
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "c.json")
    feed.load_from_payload(_sample_hsreplay_payload())
    strat = PublicArenaDraftStrategy(feed=feed, cards_by_id=cat.raw_cards_dict())

    # 1) Hero pick: Mage > Warrior > Priest
    hero_obs = DraftObservation(
        arena_mode="underground",
        phase="HERO_PICK",
        candidates=(
            DraftCandidate(slot=0, card_id="PRIEST", name_zh="牧师", hero_class="PRIEST", card_type="HERO"),
            DraftCandidate(slot=1, card_id="MAGE", name_zh="法师", hero_class="MAGE", card_type="HERO"),
            DraftCandidate(slot=2, card_id="WARRIOR", name_zh="战士", hero_class="WARRIOR", card_type="HERO"),
        ),
    )
    hero_dec = strat.decide_draft(hero_obs)
    assert hero_dec.chosen_slot == 1
    assert hero_dec.chosen_card_id == "MAGE"

    # 2) Legendary 1+3 package group pick
    leg_obs = DraftObservation(
        arena_mode="underground",
        phase="LEGENDARY_PACKAGE_PICK",
        hero_class="MAGE",
        pick_index=1,
        candidates=(
            DraftCandidate(
                slot=0,
                card_id="CS2_231",
                name_zh="小精灵",
                package_card_ids=("CS2_231", "CS2_231", "CS2_231"),
            ),
            DraftCandidate(
                slot=1,
                card_id="END_037",
                name_zh="末世的姆诺兹多",
                package_card_ids=("CS2_029", "CS2_032", "TOT_332"),
            ),
            DraftCandidate(
                slot=2,
                card_id="CS2_186",
                name_zh="作战傀儡",
                package_card_ids=("CS2_231", "CS2_231", "CS2_186"),
            ),
        ),
    )
    leg_dec = strat.decide_draft(leg_obs)
    assert leg_dec.chosen_slot == 1
    assert leg_dec.chosen_card_id == "END_037"
    assert leg_dec.evaluations[1].package_card_ids == ('CS2_029', 'CS2_032', 'TOT_332')

    # 3) Late-draft mana curve & weapon crowding adjustment:
    # Deck already has six 7-drops and two weapons, zero 2-drops -> 2-drop Raptor beats 7-drop Golem & 3rd Weapon!
    heavy_drafted = ("CS2_186",) * 6 + ("CS2_106",) * 2 + ("CS2_029",) * 12
    curve_obs = DraftObservation(
        arena_mode="underground",
        phase="CARD_PICK",
        hero_class="WARRIOR",
        pick_index=21,
        drafted_card_ids=heavy_drafted,
        candidates=(
            DraftCandidate(slot=0, card_id="CS2_186", name_zh="作战傀儡", card_type="MINION", cost=7),
            DraftCandidate(slot=1, card_id="CS2_106", name_zh="炽炎战斧", card_type="WEAPON", cost=3),
            DraftCandidate(slot=2, card_id="CS2_172", name_zh="血沼迅猛龙", card_type="MINION", cost=2),
        ),
    )
    curve_dec = strat.decide_draft(curve_obs)
    assert curve_dec.chosen_slot == 2

    # 4) Redraft Cut (35 cut 5): chooses weakest filler (Wisp CS2_231) to remove
    cut_obs = DraftObservation(
        arena_mode="underground",
        phase="REDRAFT_CUT",
        hero_class="MAGE",
        drafted_card_ids=("CS2_029", "CS2_032", "CS2_231"),
        candidates=(
            DraftCandidate(slot=0, card_id="CS2_029", name_zh="火球术"),
            DraftCandidate(slot=1, card_id="CS2_231", name_zh="小精灵"),
            DraftCandidate(slot=2, card_id="CS2_032", name_zh="烈焰风暴"),
        ),
    )
    cut_dec = strat.decide_draft(cut_obs)
    assert cut_dec.chosen_slot == 1
    assert cut_dec.chosen_card_id == "CS2_231"

    # 5) Offline fallback when public stats feed is empty
    offline_feed = HsReplayArenaStatsFeed(
        cache_path=tmp_path / "missing.json",
        fetcher=lambda _u: (_ for _ in ()).throw(OSError("offline")),
    )
    offline_strat = PublicArenaDraftStrategy(feed=offline_feed, cards_by_id=cat.raw_cards_dict())
    off_dec = offline_strat.decide_draft(
        DraftObservation(
            arena_mode="normal",
            phase="CARD_PICK",
            hero_class="MAGE",
            pick_index=1,
            candidates=(
                DraftCandidate(slot=0, card_id="CS2_231", name_zh="小精灵"),
                DraftCandidate(slot=1, card_id="CS2_029", name_zh="火球术"),
                DraftCandidate(slot=2, card_id="CS2_172", name_zh="血沼迅猛龙"),
            ),
        )
    )
    assert all(not ev.from_public_stats for ev in off_dec.evaluations)
    assert off_dec.chosen_card_id in ("CS2_029", "CS2_172")


def test_card_catalog_arena_resolution_including_taverns_of_time() -> None:
    cat = default_catalog()
    assert cat is not None
    assert cat.resolve_hero_class("HERO_08a") == "MAGE"
    assert cat.resolve_hero_class("HERO_11b") == "DEATHKNIGHT"
    assert cat.resolve_hero_class("吉安娜·普罗德摩尔") == "MAGE"
    assert cat.resolve_hero_class("死骑") == "DEATHKNIGHT"

    # TOT_332 ("姆诺兹多", set="TAVERNS_OF_TIME") is excluded from ladder but present in Arena pool_ids
    pool = frozenset({"TOT_332", "CS2_029"})
    hit = cat.resolve_arena_card("姆诺兹多", hero_class="MAGE", pool_ids=pool)
    assert hit is not None
    assert "TOT_332" in hit.ids
    assert hit.primary_id == "TOT_332"


def test_arena_log_config_and_tracker(tmp_path: Path) -> None:
    cfg_path = tmp_path / "log.config"
    cfg_path.write_text("[Power]\nLogLevel=1\nFilePrinting=true\n", encoding="utf-8")
    res = ensure_arena_log_config(cfg_path)
    assert res["arena_log_config_changed"] is True
    updated = cfg_path.read_text(encoding="utf-8")
    assert "[Arena]" in updated and "FilePrinting=true" in updated

    # Idempotent second call
    res2 = ensure_arena_log_config(cfg_path)
    assert res2["arena_log_config_changed"] is False

    session_dir = tmp_path / "Hearthstone_2026_12_21_12_00_00"
    session_dir.mkdir()
    arena_log = session_dir / "Arena.log"
    arena_log.write_text(
        "D 12:00:01.000 DraftManager.OnChoicesAndContents - Draft Deck ID: 9988, Hero CardID = HERO_08\n"
        "D 12:00:02.000 SetDraftMode - DRAFTING\n"
        "D 12:00:05.000 Client chooses: 末世的姆诺兹多 (END_037)\n"
        "D 12:00:08.000 Client chooses: 血沼迅猛龙 (CS2_172)\n",
        encoding="utf-8",
    )
    tracker = ArenaLogTracker(
        tmp_path,
        package_lookup=lambda cid: ("CS2_029", "CS2_032", "TOT_332") if cid == "END_037" else (),
    )
    tracker.sync()
    snap = tracker.snapshot()
    assert snap["hero_class"] == "MAGE"
    # 1st pick END_037 expands 1+3 = 4 cards, plus CS2_172 = 5 cards!
    assert snap["drafted_cards"] == ["END_037", "CS2_029", "CS2_032", "TOT_332", "CS2_172"]
    curve = compute_mana_curve(snap["drafted_cards"])
    assert sum(curve.values()) == 5
    rows = summarize_drafted_deck(snap["drafted_cards"])
    assert len(rows) == 5


@dataclass
class _FakeOcrLine:
    text: str
    confidence: float
    box: tuple[tuple[int, int], ...]


@dataclass
class _FakeOcrEvidence:
    lines: tuple[_FakeOcrLine, ...]


class _ScriptedOcrBackend:
    def __init__(self) -> None:
        self.current_lines: list[tuple[str, int, int]] = []

    def warmup_async(self) -> None:
        return None

    def recognize(self, _crop: Any, _stage: str, tag: str) -> _FakeOcrEvidence:
        if tag != "arena_full":
            return _FakeOcrEvidence(lines=())
        # Note: inspect_frame crops (180, 60, 1820, 1020), so offset local box by (-180, -60)
        out: list[_FakeOcrLine] = []
        for text, gx, gy in self.current_lines:
            lx, ly = gx - 180, gy - 60
            box = ((lx - 20, ly - 10), (lx + 20, ly - 10), (lx + 20, ly + 10), (lx - 20, ly + 10))
            out.append(_FakeOcrLine(text=text, confidence=0.96, box=box))
        return _FakeOcrEvidence(lines=tuple(out))


def test_arena_vision_and_runner_end_to_end_draft_to_start(tmp_path: Path) -> None:
    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr)
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "runner_cache.json")
    feed.load_from_payload(_sample_hsreplay_payload())

    screens = [
        # 1) Main Menu
        [("传统对战", 960, 330), ("酒馆战棋", 960, 407), ("竞技模式", 960, 482)],
        # 2) Mode Select (Normal vs Underground)
        [("普通竞技场", 680, 520), ("地下竞技场", 1180, 520)],
        # 3) Hero Pick (3 heroes)
        [("选择英雄", 845, 135), ("牧师", 518, 520), ("法师", 845, 520), ("战士", 1172, 520)],
        # 4) Hero Confirm Modal
        [("选择英雄", 845, 135), ("确认", 960, 815)],
        # 5) 1st-pick Legendary Package Pick
        [("小精灵", 518, 460), ("末世的姆诺兹多", 845, 460), ("作战傀儡", 1172, 460)],
        # 6) Regular Card Pick
        [("小精灵", 518, 460), ("火球术", 845, 460), ("血沼迅猛龙", 1172, 460)],
        # 7) Ready-Up Screen (30/30)
        [("30/30", 1550, 930), ("开始", 1050, 885)],
    ]
    step_idx = {"i": 0}
    clicks: list[tuple[int, int]] = []
    battles_fought = {"count": 0}

    def _capture() -> tuple[Any, None]:
        idx = min(step_idx["i"], len(screens) - 1)
        ocr.current_lines = screens[idx]
        return blank_frame, None

    def _click(x: int, y: int) -> bool:
        clicks.append((x, y))
        step_idx["i"] += 1
        return True

    def _battle_runner() -> bool:
        battles_fought["count"] += 1
        runner.request_stop_after_game(True)
        return True

    cfg = ArenaRunConfig(
        arena_mode="underground",
        auto_battle=True,
        combat_strategy="rule:midrange",
        stability_frames=1,
        poll_interval_sec=0.01,
    )
    runner = ArenaAutomationRunner(
        cfg,
        feed=feed,
        perceiver=perceiver,
        capture_fn=_capture,
        click_fn=_click,
        battle_runner_fn=_battle_runner,
        sleep_fn=lambda _s: None,
    )
    final_snap = runner.run()

    assert battles_fought["count"] == 1
    assert final_snap["matches_played"] == 1
    assert final_snap["matches_won"] == 1
    assert final_snap["hero_class"] == "MAGE"
    # Clicked Main Menu (960,482) -> Underground (1180,520) -> Mage slot 1 (845,485) -> Confirm (960,815)
    # -> Murozond slot 1 (845,460) -> Fireball slot 1 (845,460) -> Start (1050,885)
    assert clicks[0] == (960, 482)
    assert clicks[1] == (1180, 520)
    assert clicks[2][0] == 845
    assert clicks[3] == (960, 815)
    assert clicks[4][0] == 845
    assert clicks[5][0] == 845
    assert clicks[6] == (1050, 885)


def test_fsm_runtime_strategy_override_is_non_destructive() -> None:
    baseline = fsm_action.effective_strategy_setting()
    try:
        fsm_action.set_runtime_strategy_override("rule:tempo")
        assert fsm_action.effective_strategy_setting() == "rule:tempo"
        assert fsm_action.effective_uses_box_ai() is False
    finally:
        fsm_action.set_runtime_strategy_override(None)
    assert fsm_action.effective_strategy_setting() == baseline


def test_rpc_server_arena_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    from engine import arena as engine_arena
    from engine import rpc_server

    monkeypatch.setattr(engine_arena.sys, "platform", "darwin")
    data, code = rpc_server.dispatch_request("GET", "/api/arena/status")
    assert code == 200
    assert data["ok"] is True
    assert data["config"]["arena_mode"] == "normal"
    assert data["config"]["draft_source"] == "fusion"
    assert data["config"]["auto_battle"] is False
    assert data["capabilities"] == {
        "underground_enabled": False,
        "auto_battle_enabled": False,
        "hsbox_draft_enabled": False,
    }
    assert [opt["key"] for opt in data["draft_source_options"]] == ["fusion", "firestone", "hsreplay", "hsbox"]
    assert data["draft_source_options"][3]["disabled"] is True
    assert [opt["key"] for opt in data["combat_strategy_options"]] == ["hsbox"]

    # Saving underground / auto_battle / hsbox on macOS must safely coerce to normal / False / fusion
    save_res, save_code = rpc_server.dispatch_request(
        "POST",
        "/api/arena/config",
        body={
            "arena_mode": "underground",
            "draft_source": "hsbox",
            "auto_battle": True,
            "combat_strategy": "rule:tempo",
        },
    )
    assert save_code == 200 and save_res["ok"] is True
    assert save_res["config"]["arena_mode"] == "normal"
    assert save_res["config"]["draft_source"] == "fusion"
    assert save_res["config"]["auto_battle"] is False
    assert save_res["config"]["combat_strategy"] == "hsbox"

    # Explicit start requests for disabled capabilities on macOS must be rejected cleanly
    assert not engine_arena.api_arena_start({"arena_mode": "underground"})["ok"]
    assert not engine_arena.api_arena_start({"draft_source": "hsbox"})["ok"]
    assert not engine_arena.api_arena_start({"advising_only": False, "auto_battle": True})["ok"]

    # Windows defaults to multi-source fusion (Firestone + HSReplay, excluding HSBox),
    # enables all 4 draft sources, and allows auto_battle (via HSBox DOM) with any draft source
    monkeypatch.setattr(engine_arena.sys, "platform", "win32")
    default_win_cfg = engine_arena._sanitize_arena_config({})
    assert default_win_cfg["draft_source"] == "fusion"
    assert default_win_cfg["combat_strategy"] == "hsbox"
    win_status, win_code = rpc_server.dispatch_request("GET", "/api/arena/status")
    assert win_code == 200 and win_status["ok"] is True
    assert win_status["capabilities"] == {
        "underground_enabled": False,
        "auto_battle_enabled": True,
        "hsbox_draft_enabled": True,
    }
    assert [opt["key"] for opt in win_status["draft_source_options"]] == ["fusion", "firestone", "hsreplay", "hsbox"]
    assert win_status["draft_source_options"][3]["disabled"] is False
    assert win_status["draft_source_options"][3]["label"] == "网易炉石盒子"
    assert [opt["key"] for opt in win_status["combat_strategy_options"]] == ["hsbox"]

    # All 4 draft sources can be saved with auto_battle=True on Windows
    for src_key in ("fusion", "firestone", "hsreplay", "hsbox"):
        src_save, src_code = rpc_server.dispatch_request(
            "POST",
            "/api/arena/config",
            body={"arena_mode": "underground", "draft_source": src_key, "auto_battle": True, "combat_strategy": "rule:aggro"},
        )
        assert src_code == 200 and src_save["ok"] is True
        assert src_save["config"]["arena_mode"] == "normal"
        assert src_save["config"]["draft_source"] == src_key
        assert src_save["config"]["auto_battle"] is True
        assert src_save["config"]["combat_strategy"] == "hsbox"

    monkeypatch.undo()
    sys_snap, sys_code = rpc_server.dispatch_request("GET", "/api/status")
    assert sys_code == 200
    assert "arena" in sys_snap
    assert isinstance(sys_snap["arena"]["running"], bool)


def test_decision_to_dict_and_draft_only_and_ticket_gate(tmp_path: Path) -> None:
    from hpc_operator.actuator.arena_runner import decision_to_dict

    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr)
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "gate_cache.json")
    feed.load_from_payload(_sample_hsreplay_payload())

    # Ticket safety gate: waits without clicking when auto_new_ticket=False.
    ocr.current_lines = [("旅店通票", 960, 420), ("入场费", 960, 500), ("确认", 960, 810)]
    gate_clicks: list[tuple[int, int]] = []
    gate_runner = ArenaAutomationRunner(
        ArenaRunConfig(arena_mode="underground", auto_new_ticket=False, poll_interval_sec=0.01),
        feed=feed,
        perceiver=perceiver,
        capture_fn=lambda: (blank_frame, None),
        click_fn=lambda x, y: (gate_clicks.append((x, y)), True)[1],
        sleep_fn=lambda _s: gate_runner.request_stop("test_waiting"),
    )
    gate_snap = gate_runner.run()
    assert gate_snap["stopped_reason"] == "test_waiting"
    assert gate_clicks == []

    # Draft-only mode (auto_battle=False): stops cleanly at ready_up without clicking Start
    screens = [
        [("小精灵", 518, 460), ("末世的姆诺兹多", 845, 460), ("作战傀儡", 1172, 460)],
        [("30/30", 1550, 930), ("开始", 1050, 885)],
    ]
    idx = {"i": 0}
    draft_clicks: list[tuple[int, int]] = []

    def _cap():
        ocr.current_lines = screens[min(idx["i"], len(screens) - 1)]
        return blank_frame, None

    def _clk(x: int, y: int) -> bool:
        draft_clicks.append((x, y))
        idx["i"] += 1
        return True

    draft_runner = ArenaAutomationRunner(
        ArenaRunConfig(arena_mode="underground", auto_battle=False, stability_frames=1, poll_interval_sec=0.01),
        feed=feed,
        perceiver=perceiver,
        capture_fn=_cap,
        click_fn=_clk,
        sleep_fn=lambda _s: None,
    )
    draft_snap = draft_runner.run()
    assert draft_snap["stopped_reason"] == "draft_completed"
    assert len(draft_clicks) == 1  # Clicked card pick, did NOT click Start!
    last_dec = draft_snap["last_decision"]
    assert last_dec is not None
    assert last_dec["chosen_card_id"] == "END_037"
    assert len(last_dec["evaluations"]) == 3
    chosen_ev = next(e for e in last_dec["evaluations"] if e["chosen"])
    assert len(chosen_ev["package_cards"]) == 3


def test_p1_card_name_collisions_and_non_playable_boss_cards() -> None:
    cat = default_catalog()
    assert cat is not None
    # Non-collectible dungeon/monster-hunt abilities named "嘲讽" / "战吼" must never match as Arena cards
    assert cat.resolve_arena_card("嘲讽", hero_class="WARRIOR") is None
    assert cat.resolve_arena_card("战吼", hero_class="WARRIOR") is None

    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr, catalog=cat)

    # CORE_EX1_096 ("战利品贮藏者") + DMF_113 ("免票入场") must classify as card_pick, NOT rewards or ticket_entry!
    ocr.current_lines = [
        ("战利品贮藏者", 518, 460),
        ("免票入场", 845, 460),
        ("火球术", 1172, 460),
    ]
    perc = perceiver.inspect_frame(blank_frame, hero_class="ROGUE", drafted_count=4)
    assert perc.screen == "card_pick"
    assert len(perc.candidates) == 3

    # Non-first-pick (drafted_count > 0) with a legendary candidate must NOT attach y=635..910 text as package cards
    ocr.current_lines = [
        ("小精灵", 518, 460),
        ("末世的姆诺兹多", 845, 460),
        ("血沼迅猛龙", 1172, 460),
        ("火球术", 845, 720),
    ]
    perc_mid = perceiver.inspect_frame(
        blank_frame,
        hero_class="MAGE",
        drafted_count=8,
        package_lookup=lambda cid: ("CS2_029", "CS2_032", "TOT_332") if cid == "END_037" else (),
    )
    assert perc_mid.screen == "card_pick"
    assert perc_mid.draft_phase == "CARD_PICK"
    murozond_cand = next(c for c in perc_mid.candidates if c.card_id == "END_037")
    assert murozond_cand.package_card_ids == ()


def test_p1_scorer_mechanical_race_reprint_lookup_and_zero_games_no_assert(tmp_path: Path) -> None:
    # 1) Empty payload must raise ValueError rather than wiping valid cache
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "guard.json")
    with pytest.raises(ValueError):
        feed.load_from_payload({"data": {}})

    # 2) Reprint class-bucket preference + zero-game row without ALL bucket must never raise AssertionError
    payload = {
        "data": {
            "ALL": [
                {
                    "card_id": "CS2_029",
                    "win_rate": 50.0,
                    "drawn_win_rate": 50.0,
                    "num_games": 5000,
                },
            ],
            "MAGE": [
                {
                    "card_id": "CORE_CS2_029",
                    "win_rate": 61.0,
                    "drawn_win_rate": 63.5,
                    "num_games": 4000,
                },
                {
                    "card_id": "CS2_231",
                    "win_rate": 0.0,
                    "drawn_win_rate": 0.0,
                    "num_games": 0,
                },
            ],
        }
    }
    feed.load_from_payload(payload)
    cards_by_id = {
        "CS2_029": {"id": "CS2_029", "name": "火球术", "type": "SPELL", "cost": 4, "cardClass": "MAGE", "collectible": True},
        "CORE_CS2_029": {"id": "CORE_CS2_029", "name": "火球术", "type": "SPELL", "cost": 4, "cardClass": "MAGE", "collectible": True},
        "CS2_231": {"id": "CS2_231", "name": "小精灵", "type": "MINION", "cost": 0, "attack": 1, "health": 1, "collectible": True},
        "MECH_1": {"id": "MECH_1", "name": "麦田傀儡", "type": "MINION", "cost": 3, "attack": 2, "health": 3, "race": "MECHANICAL", "collectible": True},
        "MECH_SYN": {
            "id": "MECH_SYN",
            "name": "跃迁金刚",
            "type": "MINION",
            "cost": 3,
            "attack": 3,
            "health": 3,
            "text": "<b>战吼：</b>如果你控制一个机械，抽一张牌。",
            "collectible": True,
        },
    }
    strat = PublicArenaDraftStrategy(feed=feed, cards_by_id=cards_by_id)

    # Candidate passes CS2_029, while MAGE bucket holds reprint CORE_CS2_029 -> must prefer MAGE bucket (63.5% drawn WR)
    obs = DraftObservation(
        arena_mode="underground",
        phase="CARD_PICK",
        hero_class="MAGE",
        pick_index=5,
        candidates=(
            DraftCandidate(slot=0, card_id="CS2_029", name_zh="火球术"),
            DraftCandidate(slot=1, card_id="CS2_231", name_zh="小精灵"),
        ),
    )
    dec = strat.decide_draft(obs)
    assert dec.evaluations[0].card_id == "CORE_CS2_029"
    assert dec.evaluations[0].drawn_win_rate == pytest.approx(63.5)
    assert dec.evaluations[1].num_games == 0

    # 3) MECHANICAL race normalization: 4 drafted mechs trigger positive "机械配合" instead of "缺机械底座" penalty
    delta, tags = strat.compute_deck_synergy_delta(
        "MECH_SYN",
        ("MECH_1", "MECH_1", "MECH_1", "MECH_1"),
        pick_index=18,
    )
    assert delta > 0
    assert any("机械配合" in t for t in tags)
    assert not any("缺机械底座" in t for t in tags)


def test_p1_arena_log_byte_tailing_cross_ticket_reset_and_package_echo_dedup(tmp_path: Path) -> None:
    # Repair LogLevel=2 -> LogLevel=1 in existing [Arena] block
    cfg_path = tmp_path / "log.config"
    cfg_path.write_text("[Arena]\nLogLevel=2\nFilePrinting=true\n", encoding="utf-8")
    res = ensure_arena_log_config(cfg_path)
    assert res["arena_log_config_changed"] is True
    assert "LogLevel=1" in cfg_path.read_text(encoding="utf-8")

    session_dir = tmp_path / "Hearthstone_2026_12_21_15_00_00"
    session_dir.mkdir()
    arena_log = session_dir / "Arena.log"

    # Write complete lines + a half-flushed line without trailing newline
    arena_log.write_bytes(
        (
            "D 15:00:01.000 DraftManager.OnChoicesAndContents - Draft Deck ID: 1001, Hero CardID = HERO_08\n"
            "D 15:00:02.000 Client chooses: 末世的姆诺兹多 (END_037)\n"
            # Echoed companion choices from the 1+3 package should be deduplicated!
            "D 15:00:02.050 Client chooses: 火球术 (CS2_029)\n"
            "D 15:00:02.060 Client chooses: 烈焰风暴 (CS2_032)\n"
            "D 15:00:02.070 Client chooses: 姆诺兹多 (TOT_332)\n"
            "D 15:00:03.000 DraftManager.OnChosen - wins=2 losses=1\n"
            "D 15:00:04.000 Client chooses: 血沼迅猛龙 (CS2_"
        ).encode("utf-8")
    )
    tracker = ArenaLogTracker(
        tmp_path,
        package_lookup=lambda cid: ("CS2_029", "CS2_032", "TOT_332") if cid == "END_037" else (),
    )
    tracker.sync()
    s1 = tracker.snapshot()
    assert s1["drafted_cards"] == ["END_037", "CS2_029", "CS2_032", "TOT_332"]
    assert s1["wins"] == 2 and s1["losses"] == 1

    # Complete the half-written line -> CS2_172 must now be parsed cleanly
    with arena_log.open("ab") as fp:
        fp.write(b"172)\n")
    tracker.sync()
    assert tracker.snapshot()["drafted_cards"] == ["END_037", "CS2_029", "CS2_032", "TOT_332", "CS2_172"]

    # Cross-ticket reset: new Draft Deck ID clears wins/losses and previous deck
    with arena_log.open("ab") as fp:
        fp.write(
            "D 16:00:00.000 DraftManager.OnChoicesAndContents - Draft Deck ID: 1002, Hero CardID = HERO_01\n".encode(
                "utf-8"
            )
        )
    tracker.sync()
    s2 = tracker.snapshot()
    assert s2["draft_deck_id"] == "1002"
    assert s2["hero_class"] == "WARRIOR"
    assert s2["drafted_cards"] == []
    assert s2["wins"] == 0 and s2["losses"] == 0


def test_p1_unadvanced_click_does_not_inflate_optimistic_count_and_bounded_redraft_cut(tmp_path: Path) -> None:
    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr)
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "stall_cache.json")
    feed.load_from_payload(_sample_hsreplay_payload())

    # 1) Unadvanced screen after click must NOT record optimistic pick
    ocr.current_lines = [("小精灵", 518, 460), ("火球术", 845, 460), ("血沼迅猛龙", 1172, 460)]
    clicks = {"n": 0}

    def _stalled_click(_x: int, _y: int) -> bool:
        clicks["n"] += 1
        if clicks["n"] >= 2:
            runner.request_stop("stop_test")
        return True

    runner = ArenaAutomationRunner(
        ArenaRunConfig(arena_mode="normal", auto_battle=False, stability_frames=1, poll_interval_sec=0.01),
        feed=feed,
        perceiver=perceiver,
        capture_fn=lambda: (blank_frame, None),
        click_fn=_stalled_click,
        sleep_fn=lambda _s: None,
    )
    snap = runner.run()
    assert snap["drafted_count"] == 0

    # 2) Bounded redraft_cut stall detection stops safely with redraft_cut_manual_needed
    ocr.current_lines = [
        ("编辑套牌", 845, 130),
        ("35/30", 1550, 930),
        ("小精灵", 1550, 320),
        ("火球术", 1550, 360),
    ]
    cut_clicks: list[tuple[int, int]] = []
    cut_runner = ArenaAutomationRunner(
        ArenaRunConfig(arena_mode="underground", auto_battle=False, stability_frames=1, poll_interval_sec=0.01),
        feed=feed,
        perceiver=perceiver,
        capture_fn=lambda: (blank_frame, None),
        click_fn=lambda x, y: (cut_clicks.append((x, y)), True)[1],
        sleep_fn=lambda _s: None,
    )
    cut_snap = cut_runner.run()
    assert cut_snap["stopped_reason"] == "redraft_cut_manual_needed"
    assert len(cut_clicks) == 3


def test_p1_unavailable_combat_strategy_rejected_when_auto_battle_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from engine import arena as engine_arena

    monkeypatch.setattr(engine_arena.sys, "platform", "win32")
    res = engine_arena.api_arena_start(
        {"advising_only": False, "auto_battle": True, "combat_strategy": "ext:unmounted_missing_plugin"}
    )
    assert res["ok"] is False
    assert "不可用或未挂载" in res["error"]


def test_class_aware_curve_delta_split_and_spell_ratio_guard(tmp_path: Path) -> None:
    from hpc_operator.actuator.arena_runner import decision_to_dict

    cat = default_catalog()
    assert cat is not None
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "curve_split.json")
    feed.load_from_payload(_sample_hsreplay_payload())
    strat = PublicArenaDraftStrategy(feed=feed, cards_by_id=cat.raw_cards_dict())

    # 1) Spell-heavy deck (14 spells + 2 minions = 12.5% minions): affordable 2-drop minion gets positive curve_delta
    #    and extra spell gets negative curve_delta; weapon crowding stays in synergy_delta (not curve_delta).
    spell_heavy = ("CS2_029",) * 12 + ("CS2_106",) * 2 + ("CS2_186",) * 2
    obs = DraftObservation(
        arena_mode="normal",
        phase="CARD_PICK",
        hero_class="HUNTER",
        pick_index=17,
        drafted_card_ids=spell_heavy,
        candidates=(
            DraftCandidate(slot=0, card_id="CS2_172", name_zh="血沼迅猛龙", card_type="MINION", cost=2),
            DraftCandidate(slot=1, card_id="CS2_029", name_zh="火球术", card_type="SPELL", cost=4),
            DraftCandidate(slot=2, card_id="CS2_106", name_zh="炽炎战斧", card_type="WEAPON", cost=3),
        ),
    )
    dec = strat.decide_draft(obs)
    raptor_ev, fireball_ev, axe_ev = dec.evaluations
    assert raptor_ev.curve_delta > 0.0
    assert fireball_ev.curve_delta < 0.0
    assert axe_ev.synergy_delta < 0.0 and axe_ev.curve_delta == 0.0

    # decision_to_dict must surface the real non-zero curve_delta to UI/overlay
    serialized = decision_to_dict(dec, cat)
    assert serialized is not None
    assert serialized["evaluations"][0]["curve_delta"] == pytest.approx(round(raptor_ev.curve_delta, 1))
    assert serialized["evaluations"][1]["curve_delta"] == pytest.approx(round(fireball_ev.curve_delta, 1))

    # 2) Class-aware curve: Hunter (tempo) rewards missing 2-drops more than Mage (control)
    mid_deck = ("CS2_186",) * 4 + ("CS2_029",) * 8
    h_curve, _, _ = strat.compute_deck_fit_breakdown("CS2_172", mid_deck, hero_class="HUNTER")
    m_curve, _, _ = strat.compute_deck_fit_breakdown("CS2_172", mid_deck, hero_class="MAGE")
    assert h_curve > m_curve > 0.0


def test_auto_use_and_gold_purchase_tavern_ticket_flows(tmp_path: Path) -> None:
    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr)
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "gold_ticket_cache.json")
    feed.load_from_payload(_sample_hsreplay_payload())

    # Flow 1: Normal Arena 1-click direct 150 Gold buy button alongside 12 Runestone button
    # Main Menu -> Arena Landing ("竞技模式" + "入场") -> Ticket Shop Modal ("旅店通票", "12" Runestones, "●150" Gold)
    # -> Hero Pick -> Hero Confirm -> Card Pick -> Ready-Up (30/30)
    direct_screens = [
        [("传统对战", 960, 330), ("酒馆战棋", 960, 407), ("竞技模式", 960, 482)],
        [("竞技模式", 960, 120), ("旅店通票", 1410, 865), ("入场", 1485, 865)],
        [("旅店通票", 960, 260), ("12", 820, 760), ("●150", 1100, 760)],
        [("选择英雄", 845, 135), ("牧师", 518, 520), ("法师", 845, 520), ("战士", 1172, 520)],
        [("选择英雄", 845, 135), ("确认", 960, 815)],
        [("小精灵", 518, 460), ("末世的姆诺兹多", 845, 460), ("作战傀儡", 1172, 460)],
        [("30/30", 1550, 930), ("开始", 1050, 885)],
    ]
    d_idx = {"i": 0}
    d_clicks: list[tuple[int, int]] = []

    def _d_cap():
        ocr.current_lines = direct_screens[min(d_idx["i"], len(direct_screens) - 1)]
        return blank_frame, None

    def _d_clk(x: int, y: int) -> bool:
        d_clicks.append((x, y))
        d_idx["i"] += 1
        return True

    direct_runner = ArenaAutomationRunner(
        ArenaRunConfig(
            arena_mode="normal",
            auto_battle=False,
            auto_new_ticket=True,
            auto_buy_ticket_gold=True,
            stability_frames=1,
            poll_interval_sec=0.01,
        ),
        feed=feed,
        perceiver=perceiver,
        capture_fn=_d_cap,
        click_fn=_d_clk,
        sleep_fn=lambda _s: None,
    )
    direct_snap = direct_runner.run()
    assert direct_snap["stopped_reason"] == "draft_completed"
    # Clicked Main Menu (960,482) -> Landing 入场 (1485,865) -> 150 Gold (1100,760) [NEVER 12 Runestone (820,760)!]
    assert d_clicks[0] == (960, 482)
    assert d_clicks[1] == (1485, 865)
    assert d_clicks[2] == (1100, 760)
    assert (820, 760) not in d_clicks

    # Flow 2: 2-step Radio ("12符文石" + "150金币") + "购买" + Post-Purchase Toast ("确定") + Landing "入场"
    radio_screens = [
        [("普通竞技模式", 960, 120), ("入场", 1485, 865)],
        [("旅店通票", 960, 250), ("12符文石", 960, 560), ("150金币", 960, 650), ("购买", 960, 815)],
        [("旅店通票", 960, 250), ("12符文石", 960, 560), ("150金币", 960, 650), ("购买", 960, 815)],
        [("旅店通票", 960, 460), ("确定", 960, 810)],
        [("普通竞技模式", 960, 120), ("1入场", 1485, 865)],
        [("30/30", 1550, 930), ("开始", 1050, 885)],
    ]
    r_idx = {"i": 0}
    r_clicks: list[tuple[int, int]] = []

    def _r_cap():
        ocr.current_lines = radio_screens[min(r_idx["i"], len(radio_screens) - 1)]
        return blank_frame, None

    def _r_clk(x: int, y: int) -> bool:
        r_clicks.append((x, y))
        r_idx["i"] += 1
        return True

    radio_runner = ArenaAutomationRunner(
        ArenaRunConfig(
            arena_mode="normal",
            auto_battle=False,
            auto_new_ticket=True,
            auto_buy_ticket_gold=True,
            stability_frames=1,
            poll_interval_sec=0.01,
        ),
        feed=feed,
        perceiver=perceiver,
        capture_fn=_r_cap,
        click_fn=_r_clk,
        sleep_fn=lambda _s: None,
    )
    radio_snap = radio_runner.run()
    assert radio_snap["stopped_reason"] == "draft_completed"
    # Landing 入场 -> select 150金币 radio -> click 购买 -> dismiss toast 确定 -> click 1入场
    assert r_clicks == [(1485, 865), (960, 650), (960, 815), (960, 810), (1485, 865)]

    # Flow 3: Insufficient Gold text ("金币不足") or disabled/stalled 150 button pauses in awaiting_manual_entry (keeps overlay alive, never touches Runestones)
    ocr.current_lines = [("旅店通票", 960, 260), ("金币不足", 960, 520), ("12符文石", 820, 760), ("150金币", 1100, 760)]
    no_gold_clicks: list[tuple[int, int]] = []
    no_gold_stages: list[tuple[str, str]] = []
    no_gold_runner = ArenaAutomationRunner(
        ArenaRunConfig(arena_mode="normal", auto_battle=False, auto_new_ticket=True, auto_buy_ticket_gold=True, poll_interval_sec=0.01),
        feed=feed,
        perceiver=perceiver,
        capture_fn=lambda: (blank_frame, None),
        click_fn=lambda x, y: (no_gold_clicks.append((x, y)), True)[1],
        sleep_fn=lambda _s: (
            no_gold_stages.append((no_gold_runner.snapshot()["stage"], no_gold_runner.snapshot()["stage_note"])),
            no_gold_runner.request_stop("done_check") if len(no_gold_stages) >= 2 else None,
        )[1],
    )
    no_gold_runner.run()
    assert no_gold_stages and all(st == "awaiting_manual_entry" for st, _ in no_gold_stages)
    assert "金币不足" in no_gold_stages[0][1]
    assert no_gold_clicks == []

    # Stalled greyed-out 150 Gold button: clicks 150 once, sees no progress, transitions to awaiting_manual_entry (never 12!)
    ocr.current_lines = [("旅店通票", 960, 260), ("12", 820, 760), ("150", 1100, 760)]
    stalled_gold_clicks: list[tuple[int, int]] = []
    stalled_stages: list[tuple[str, str]] = []
    stalled_gold_runner = ArenaAutomationRunner(
        ArenaRunConfig(arena_mode="normal", auto_battle=False, auto_new_ticket=True, auto_buy_ticket_gold=True, poll_interval_sec=0.01),
        feed=feed,
        perceiver=perceiver,
        capture_fn=lambda: (blank_frame, None),
        click_fn=lambda x, y: (stalled_gold_clicks.append((x, y)), True)[1],
        sleep_fn=lambda _s: (
            stalled_stages.append((stalled_gold_runner.snapshot()["stage"], stalled_gold_runner.snapshot()["stage_note"])),
            stalled_gold_runner.request_stop("done_check") if len(stalled_stages) >= 3 else None,
        )[1],
    )
    stalled_gold_runner.run()
    assert any(st == "awaiting_manual_entry" and "金币" in note for st, note in stalled_stages)
    assert stalled_gold_clicks == [(1100, 760)]


def test_hdt_upgraded_reprint_sum_loo_prior_curve_room_and_dead_card_levers(tmp_path: Path) -> None:
    from hpc_strategies.arena.hsreplay_feed import leave_one_out_target

    cards_by_id = {
        "CS2_029": {"id": "CS2_029", "name": "火球术", "type": "SPELL", "cost": 4, "cardClass": "MAGE", "text": "造成6点伤害。", "collectible": True},
        "CORE_CS2_029": {"id": "CORE_CS2_029", "name": "火球术", "type": "SPELL", "cost": 4, "cardClass": "MAGE", "text": "造成6点伤害。", "collectible": True},
        "NEUT_A": {"id": "NEUT_A", "name": "中立测试卡", "type": "MINION", "cost": 3, "attack": 3, "health": 4, "cardClass": "NEUTRAL", "collectible": True},
        "TWO_DROP": {"id": "TWO_DROP", "name": "二费随从", "type": "MINION", "cost": 2, "attack": 3, "health": 2, "cardClass": "NEUTRAL", "collectible": True},
        "AMALGAM": {"id": "AMALGAM", "name": "融合怪", "type": "MINION", "cost": 3, "attack": 3, "health": 4, "race": "ALL", "cardClass": "NEUTRAL", "collectible": True},
        "REAL_DRAGON": {"id": "REAL_DRAGON", "name": "真正巨龙", "type": "MINION", "cost": 4, "attack": 4, "health": 5, "race": "DRAGON", "cardClass": "NEUTRAL", "collectible": True},
        "REAL_DEMON": {"id": "REAL_DEMON", "name": "恶魔随从", "type": "MINION", "cost": 2, "attack": 3, "health": 2, "race": "DEMON", "cardClass": "WARLOCK", "collectible": True},
        "PURE_DRAGON_SPELL": {
            "id": "PURE_DRAGON_SPELL", "name": "纯龙条件法术", "type": "SPELL", "cost": 3, "cardClass": "PRIEST",
            "text": "如果你的手牌中有龙牌，对所有敌方随从造成3点伤害。", "collectible": True,
        },
        "BASE_DRAGON_SPELL": {
            "id": "BASE_DRAGON_SPELL", "name": "带基础效果龙法术", "type": "SPELL", "cost": 1, "cardClass": "MAGE",
            "text": "召唤一个0/4并具有嘲讽的随从。如果你的手牌中有龙牌，再召唤一个。", "collectible": True,
        },
        "BODY_DRAGON_MINION": {
            "id": "BODY_DRAGON_MINION", "name": "合格身材龙随从", "type": "MINION", "cost": 5, "attack": 5, "health": 4, "cardClass": "NEUTRAL",
            "text": "<b>战吼：</b>如果你的手牌中有龙牌，造成3点伤害。", "collectible": True,
        },
        "PURE_DEMON_SPELL": {
            "id": "PURE_DEMON_SPELL", "name": "恶魔配合法术", "type": "SPELL", "cost": 3, "cardClass": "WARLOCK",
            "text": "使你的所有恶魔获得+2/+2。", "collectible": True,
        },
        "PURE_SECRET_CONT": {
            "id": "PURE_SECRET_CONT", "name": "远古谜团", "type": "SPELL", "cost": 2, "cardClass": "MAGE",
            "text": "从你的牌库中抽一张奥秘牌。其法力值消耗为（0）点。", "collectible": True,
        },
        "SD_MINION": {
            "id": "SD_MINION", "name": "法伤随从", "type": "MINION", "cost": 2, "attack": 2, "health": 2, "cardClass": "NEUTRAL",
            "mechanics": ["SPELLPOWER"], "text": "<b>法术伤害+1</b>", "collectible": True,
        },
        "ARENA_QUEST": {
            "id": "ARENA_QUEST", "name": "竞技场任务", "type": "SPELL", "cost": 1, "cardClass": "MAGE",
            "mechanics": ["QUEST"], "text": "<b>任务：</b>使用10张法术牌。", "collectible": True,
        },
        "HERO_CARD_NEW": {
            "id": "HERO_CARD_NEW", "name": "无数据英雄牌", "type": "HERO", "cost": 7, "health": 30, "cardClass": "MAGE",
            "rarity": "LEGENDARY", "collectible": True,
        },
    }

    # 1) Reprint summation + per-class tribe shares + pooled games-weighted class recentering
    payload = {
        "data": {
            "ALL": [
                {"card_id": "CORE_CS2_029", "win_rate": 60.0, "drawn_win_rate": 60.0, "num_games": 3000, "popularity": 10.0},
                {"card_id": "CS2_029", "win_rate": 52.0, "drawn_win_rate": 52.0, "num_games": 1000, "popularity": 5.0},
                {"card_id": "NEUT_A", "win_rate": 50.0, "drawn_win_rate": 50.0, "num_games": 1000, "popularity": 8.0},
            ],
            "MAGE": [
                {"card_id": "CORE_CS2_029", "win_rate": 60.0, "drawn_win_rate": 60.0, "num_games": 3000, "popularity": 20.0},
                {"card_id": "CS2_029", "win_rate": 52.0, "drawn_win_rate": 52.0, "num_games": 1000, "popularity": 10.0},
            ],
            "WARLOCK": [
                {"card_id": "NEUT_A", "win_rate": 60.0, "drawn_win_rate": 60.0, "num_games": 600, "popularity": 80.0},
                {"card_id": "REAL_DEMON", "win_rate": 54.0, "drawn_win_rate": 54.0, "num_games": 2000, "popularity": 20.0},
            ],
            "PALADIN": [
                {"card_id": "NEUT_A", "win_rate": 46.0, "drawn_win_rate": 46.0, "num_games": 400, "popularity": 99.0},
                {"card_id": "REAL_DEMON", "win_rate": 45.0, "drawn_win_rate": 45.0, "num_games": 20, "popularity": 1.0},
            ],
        }
    }
    snap = parse_hsreplay_arena_payload(payload, cards_by_id=cards_by_id)
    assert snap.all_cards["CS2_029"].num_games == 4000
    assert snap.all_cards["CORE_CS2_029"].drawn_win_rate == pytest.approx(58.0)
    assert snap.per_class["MAGE"]["CS2_029"].num_games == 4000
    assert snap.class_tribe_shares["WARLOCK"]["DEMON"] == pytest.approx(20.0)
    assert snap.class_tribe_shares["PALADIN"]["DEMON"] == pytest.approx(1.0)
    # Leave-One-Out target removes Warlock's 600 games @ 60% from ALL 1000 @ 50% -> remaining 400 @ 35%
    assert leave_one_out_target(50.0, 1000, 60.0, 600, fallback=50.0) == pytest.approx(35.0)
    assert leave_one_out_target(50.0, 100, 50.0, 95, fallback=49.0) == pytest.approx(49.0)

    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "hdt_upgrade.json")
    feed._snapshot = snap
    strat = PublicArenaDraftStrategy(feed=feed, cards_by_id=cards_by_id, allow_network=False)

    # 2) Full-deck-room curve must NOT falsely penalize a 4th 2-drop at 6/30 (target is ~4.2+)
    early_deck = ("TWO_DROP",) * 3 + ("CS2_029",) * 3
    early_curve, _, _ = strat.compute_deck_fit_breakdown("TWO_DROP", early_deck, hero_class="MAGE", stats_snapshot=snap)
    assert early_curve >= 0.0

    # 3) Race.ALL amalgam must NOT disarm dead-card penalty; genuine Dragon DOES clear it
    deck_with_amalgam = ("AMALGAM",) + ("TWO_DROP",) * 14
    _, syn_amalgam, notes_amalgam = strat.compute_deck_fit_breakdown(
        "PURE_DRAGON_SPELL", deck_with_amalgam, hero_class="PRIEST", stats_snapshot=snap
    )
    assert syn_amalgam < -2.0
    assert any("缺龙底座" in n for n in notes_amalgam)

    deck_with_dragon = ("REAL_DRAGON",) + ("TWO_DROP",) * 14
    _, syn_dragon, _ = strat.compute_deck_fit_breakdown(
        "PURE_DRAGON_SPELL", deck_with_dragon, hero_class="PRIEST", stats_snapshot=snap
    )
    assert syn_dragon > 0.0

    # 4) Standalone body & independent Chinese clause get exact 0.25x dead-card attenuation; pronoun continuation does NOT
    deck_no_dragon = ("TWO_DROP",) * 15
    _, syn_pure_dead, _ = strat.compute_deck_fit_breakdown(
        "PURE_DRAGON_SPELL", deck_no_dragon, hero_class="PRIEST", stats_snapshot=snap
    )
    _, syn_base_clause, _ = strat.compute_deck_fit_breakdown(
        "BASE_DRAGON_SPELL", deck_no_dragon, hero_class="MAGE", stats_snapshot=snap
    )
    _, syn_body_minion, _ = strat.compute_deck_fit_breakdown(
        "BODY_DRAGON_MINION", deck_no_dragon, hero_class="PRIEST", stats_snapshot=snap
    )
    _, syn_secret_cont, _ = strat.compute_deck_fit_breakdown(
        "PURE_SECRET_CONT", deck_no_dragon, hero_class="MAGE", stats_snapshot=snap
    )
    assert syn_pure_dead < syn_base_clause < 0.0
    assert syn_pure_dead < syn_body_minion < 0.0
    assert abs(syn_base_clause) == pytest.approx(abs(syn_pure_dead) * 0.25, rel=0.05)
    assert abs(syn_body_minion) == pytest.approx(abs(syn_pure_dead) * 0.25, rel=0.05)
    assert abs(syn_secret_cont) == pytest.approx(abs(syn_pure_dead), rel=0.05)

    # 5) Class-availability damping: Warlock (20% Demons) gets much softer penalty than Paladin (1% Demons) at 10/30
    deck_10 = ("TWO_DROP",) * 10
    _, syn_wl, _ = strat.compute_deck_fit_breakdown("PURE_DEMON_SPELL", deck_10, hero_class="WARLOCK", stats_snapshot=snap)
    _, syn_pal, _ = strat.compute_deck_fit_breakdown("PURE_DEMON_SPELL", deck_10, hero_class="PALADIN", stats_snapshot=snap)
    assert syn_pal < syn_wl < 0.0
    assert abs(syn_wl) < abs(syn_pal) * 0.5

    # 6) Bidirectional tribal & spell-damage synergy + Quest penalty
    _, syn_member_for_payoff, notes_rev = strat.compute_deck_fit_breakdown(
        "REAL_DRAGON", ("PURE_DRAGON_SPELL", "PURE_DRAGON_SPELL"), hero_class="PRIEST", stats_snapshot=snap
    )
    assert syn_member_for_payoff > 0.5 and any("龙配合" in n for n in notes_rev)
    _, syn_sd, notes_sd = strat.compute_deck_fit_breakdown(
        "SD_MINION", ("CS2_029", "CS2_029"), hero_class="MAGE", stats_snapshot=snap
    )
    assert syn_sd >= 0.5 and any("法伤协同" in n for n in notes_sd)
    _, syn_quest, notes_q = strat.compute_deck_fit_breakdown(
        "ARENA_QUEST", ("TWO_DROP",) * 15, hero_class="MAGE", stats_snapshot=snap
    )
    assert syn_quest <= -2.5 and any("任务" in n for n in notes_q)

    # 7) Offline HERO card abstains to 50.0 (no hand-tuned +9.5 guess)
    assert strat.heuristic_base_score("HERO_CARD_NEW") == pytest.approx(50.0)


def test_hdt_audit_edge_cases_raptor_token_tutor_sidequest_aura_and_class_rank(tmp_path: Path) -> None:
    cards_by_id = {
        "YETI": {"id": "YETI", "name": "冰风雪人", "type": "MINION", "cost": 4, "attack": 4, "health": 5, "cardClass": "NEUTRAL", "collectible": True},
        "RAPTOR_SPELL": {
            "id": "RAPTOR_SPELL", "name": "卡纳莎的故事", "type": "SPELL", "cost": 1, "cardClass": "HUNTER",
            "text": "将十张法力值消耗为（1）的3/2的迅猛龙洗入你的牌库，这些迅猛龙具有“战吼：抽一张牌。”", "collectible": True,
        },
        "UNDEAD_TOKEN_SPELL": {
            "id": "UNDEAD_TOKEN_SPELL", "name": "耕地轮作", "type": "SPELL", "cost": 3, "cardClass": "DEATHKNIGHT",
            "text": "召唤四个1/1并具有突袭且会在回合结束时死亡的亡灵。", "collectible": True,
        },
        "MECH_TUTOR": {
            "id": "MECH_TUTOR", "name": "整备站", "type": "SPELL", "cost": 2, "cardClass": "ROGUE",
            "text": "从你的牌库中发现一张机械牌，使其获得+2/+1。", "collectible": True,
        },
        "DRAGON_RES": {
            "id": "DRAGON_RES", "name": "碧蓝誓言石", "type": "SPELL", "cost": 5, "cardClass": "MAGE",
            "text": "召唤在本局对战中死亡的你的龙。", "collectible": True,
        },
        "MECH_AURA": {
            "id": "MECH_AURA", "name": "发明家的光环", "type": "SPELL", "cost": 2, "cardClass": "PALADIN",
            "text": "你的机械的法力值消耗减少（1）点。持续2回合。", "collectible": True,
        },
        "UNDEAD_COPY_SPELL": {
            "id": "UNDEAD_COPY_SPELL", "name": "邪恶魂笼", "type": "SPELL", "cost": 3, "cardClass": "DEATHKNIGHT",
            "text": "使一个友方亡灵获得+2/+2。消耗5份残骸，召唤一个它的复制。", "collectible": True,
        },
        "SIDE_QUEST_CARD": {
            "id": "SIDE_QUEST_CARD", "name": "围攻城门", "type": "SPELL", "cost": 1, "cardClass": "NEUTRAL",
            "mechanics": ["SIDE_QUEST"], "text": "支线任务：使用亡灵或野兽牌，总计3张。", "collectible": True,
        },
        "PASSIVE_AURA_MINION": {
            "id": "PASSIVE_AURA_MINION", "name": "布莱恩·铜须", "type": "MINION", "cost": 3, "attack": 2, "health": 4,
            "cardClass": "NEUTRAL", "mechanics": ["AURA"], "text": "你的战吼会触发两次。", "collectible": True,
        },
        "AURA_PAYOFF": {
            "id": "AURA_PAYOFF", "name": "明日巨匠格尔宾", "type": "MINION", "cost": 8, "attack": 6, "health": 6,
            "cardClass": "PALADIN", "text": "奇闻 战吼：将每种不同的光环从你的牌库中置入战场。", "collectible": True,
        },
        "NAGA_GEN_RIDER": {
            "id": "NAGA_GEN_RIDER", "name": "绿洲歹徒", "type": "SPELL", "cost": 1, "cardClass": "DEMONHUNTER",
            "text": "发现一张纳迦牌。如果你在本牌在你手中时使用过纳迦牌，发现的牌法力值消耗减少（1）点。", "collectible": True,
        },
    }
    # Partial payload: MAGE (real 56%), HUNTER (real 44%), other 9 classes absent (0 games)
    payload = {
        "data": {
            "ALL": [
                {"card_id": "PASSIVE_AURA_MINION", "win_rate": 50.0, "drawn_win_rate": 50.0, "num_games": 500, "popularity": 10.0},
                {"card_id": "MECH_AURA", "win_rate": 50.0, "drawn_win_rate": 50.0, "num_games": 500, "popularity": 10.0},
            ],
            "MAGE": [
                {"card_id": "PASSIVE_AURA_MINION", "win_rate": 56.0, "drawn_win_rate": 56.0, "num_games": 500, "popularity": 50.0},
            ],
            "HUNTER": [
                {"card_id": "PASSIVE_AURA_MINION", "win_rate": 44.0, "drawn_win_rate": 44.0, "num_games": 500, "popularity": 50.0},
            ],
            "PALADIN": [
                {"card_id": "MECH_AURA", "win_rate": 52.0, "drawn_win_rate": 52.0, "num_games": 500, "popularity": 10.0},
                {"card_id": "PASSIVE_AURA_MINION", "win_rate": 52.0, "drawn_win_rate": 52.0, "num_games": 500, "popularity": 90.0},
            ],
        }
    }
    snap = parse_hsreplay_arena_payload(payload, cards_by_id=cards_by_id)
    # 1) Measured classes ALWAYS outrank 0-game missing classes (even HUNTER @ 44% < 50%!)
    assert snap.class_tiers["MAGE"].rank == 1
    assert snap.class_tiers["PALADIN"].rank == 2
    assert snap.class_tiers["HUNTER"].rank == 3
    assert snap.class_tiers["WARRIOR"].rank > 3
    # 2) Passive minion `AURA` (Brann) must NOT count as PALADIN_AURA; real Paladin Aura spell DOES
    assert "PALADIN_AURA" not in snap.class_category_shares.get("MAGE", {})
    assert snap.class_category_shares["PALADIN"]["PALADIN_AURA"] == pytest.approx(10.0)

    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "audit_edges.json")
    feed._snapshot = snap
    strat = PublicArenaDraftStrategy(feed=feed, cards_by_id=cards_by_id, allow_network=False)
    deck15 = ("YETI",) * 15

    # 3) Raptor ("迅猛龙") and Undead token summoner ("耕地轮作") must NOT fire dead-card penalty
    _, syn_raptor, notes_raptor = strat.compute_deck_fit_breakdown("RAPTOR_SPELL", deck15, hero_class="HUNTER", stats_snapshot=snap)
    _, syn_token, notes_token = strat.compute_deck_fit_breakdown("UNDEAD_TOKEN_SPELL", deck15, hero_class="DEATHKNIGHT", stats_snapshot=snap)
    assert syn_raptor == 0.0 and not notes_raptor
    assert syn_token == 0.0 and not notes_token

    # 4) Tutor-from-deck ("整备站") & Resurrect ("碧蓝誓言石") MUST fire full dead-card penalty (-3.5 at 15/30)
    _, syn_tutor, _ = strat.compute_deck_fit_breakdown("MECH_TUTOR", deck15, hero_class="ROGUE", stats_snapshot=snap)
    _, syn_res, _ = strat.compute_deck_fit_breakdown("DRAGON_RES", deck15, hero_class="MAGE", stats_snapshot=snap)
    assert syn_tutor == pytest.approx(-3.5, abs=0.05)
    assert syn_res == pytest.approx(-3.5, abs=0.05)

    # 5) "持续2回合" ("发明家的光环") and "召唤一个它的复制" ("邪恶魂笼") are NOT standalone base effects -> full -3.5!
    _, syn_aura_dead, _ = strat.compute_deck_fit_breakdown("MECH_AURA", deck15, hero_class="ROGUE", stats_snapshot=snap)
    _, syn_copy_dead, _ = strat.compute_deck_fit_breakdown("UNDEAD_COPY_SPELL", deck15, hero_class="ROGUE", stats_snapshot=snap)
    assert syn_aura_dead == pytest.approx(-3.5, abs=0.05)
    assert syn_copy_dead == pytest.approx(-3.5, abs=0.05)

    # 6) Pure generator base sentence ("发现一张纳迦牌。") DOES get 0.25x attenuation (-0.88 at 15/30)
    _, syn_naga_gen, _ = strat.compute_deck_fit_breakdown("NAGA_GEN_RIDER", deck15, hero_class="DEMONHUNTER", stats_snapshot=snap)
    assert syn_naga_gen == pytest.approx(-0.88, abs=0.05)

    # 7) HearthstoneJSON `SIDE_QUEST` (underscore) triggers half-weight quest penalty (-1.5 at 15/30)
    _, syn_sq, notes_sq = strat.compute_deck_fit_breakdown("SIDE_QUEST_CARD", deck15, hero_class="MAGE", stats_snapshot=snap)
    assert syn_sq == pytest.approx(-1.5, abs=0.05) and any("任务" in n for n in notes_sq)

    # 8) Paladin Aura dead-card + positive synergy with drafted Paladin Aura
    _, syn_gelbin_dead, notes_gd = strat.compute_deck_fit_breakdown("AURA_PAYOFF", deck15, hero_class="ROGUE", stats_snapshot=snap)
    _, syn_gelbin_live, notes_gl = strat.compute_deck_fit_breakdown("AURA_PAYOFF", ("MECH_AURA",) * 2, hero_class="PALADIN", stats_snapshot=snap)
    assert syn_gelbin_dead == pytest.approx(-3.5, abs=0.05) and any("缺光环" in n for n in notes_gd)
    assert syn_gelbin_live > 0.5 and any("光环配合" in n for n in notes_gl)

    # 9) Second-pass review invariants:
    #    - CJK tooltip `\n` inside `如果你..., \n造成3点伤害。` must NOT look like an unconditional base clause
    #    - `随机使你手牌中一张暗影法术牌...` must trigger Shadow spell synergy (NOT be vetoed by bare `随机`)
    #    - Thin-sample blend (n=0 -> n=9 -> n=10 -> n=60) must glide monotonically without promoting unshrunk model scores
    #    - VANILLA (`VAN_*`) cards must NOT merge into modern reprint groups
    #    - `REDRAFT_CUT` clamps total_score >= 1.0 and removes reprint aliases from `rest`
    extra_cards = {
        **cards_by_id,
        "WRAPPED_COND": {
            "id": "WRAPPED_COND", "name": "折行条件法术", "type": "SPELL", "cost": 3, "cardClass": "MAGE",
            "text": "如果你的手牌中有龙牌，\n造成3点\n伤害。", "collectible": True,
        },
        "SHADOW_DISCOUNT": {
            "id": "SHADOW_DISCOUNT", "name": "飞翼影魔", "type": "MINION", "cost": 2, "attack": 2, "health": 3,
            "cardClass": "PRIEST", "text": "亡语：随机使你手牌中的一张暗影法术牌的法力值消耗减少（2）点。", "collectible": True,
        },
        "SHADOW_SPELL": {
            "id": "SHADOW_SPELL", "name": "暗言术", "type": "SPELL", "cost": 2, "spellSchool": "SHADOW",
            "cardClass": "PRIEST", "text": "造成$3点伤害。", "collectible": True,
        },
        "STRONG_LOC": {
            "id": "STRONG_LOC", "name": "强力地标", "type": "LOCATION", "cost": 3, "health": 3,
            "cardClass": "DEATHKNIGHT", "text": "召唤一个随从。", "collectible": True,
        },
        "HOLY_NOVA_MOD": {"id": "CS1_112", "name": "神圣新星", "type": "SPELL", "cost": 3, "cardClass": "PRIEST", "set": "LEGACY", "collectible": True},
        "HOLY_NOVA_VAN": {"id": "VAN_CS1_112", "name": "神圣新星", "type": "SPELL", "cost": 5, "cardClass": "PRIEST", "set": "VANILLA", "collectible": True},
    }
    strat2 = PublicArenaDraftStrategy(feed=feed, cards_by_id=extra_cards, allow_network=False)
    # 9a) Mid-sentence `，\n` inside conditional dragon spell gets full -3.5 (NOT 0.25x!)
    _, syn_wrap, _ = strat2.compute_deck_fit_breakdown("WRAPPED_COND", deck15, hero_class="ROGUE", stats_snapshot=snap)
    assert syn_wrap == pytest.approx(-3.5, abs=0.05)

    # 9b) "随机使你手牌中一张暗影法术牌..." triggers positive Shadow spell synergy
    _, syn_sh, notes_sh = strat2.compute_deck_fit_breakdown(
        "SHADOW_DISCOUNT", ("SHADOW_SPELL", "SHADOW_SPELL"), hero_class="PRIEST", stats_snapshot=snap
    )
    assert syn_sh > 0.3 and any("暗影法术协同" in n for n in notes_sh)

    # 9c) Thin-sample blend monotonicity: a Location with high heuristic score & 50% empirical WR must glide DOWN from n=0 -> 9 -> 10 -> 60 (zero cliff!)
    s_vals = []
    for n_games in (0, 9, 10, 60):
        p_mono = {
            "data": {
                "ALL": [
                    {"card_id": "YETI", "win_rate": 50.0, "drawn_win_rate": 50.0, "num_games": 1000},
                    *([{"card_id": "STRONG_LOC", "win_rate": 50.0, "drawn_win_rate": 50.0, "num_games": n_games}] if n_games > 0 else []),
                ],
            }
        }
        sp_m = parse_hsreplay_arena_payload(p_mono, cards_by_id=extra_cards)
        b_sc, *_ = strat2.score_single_card_base("STRONG_LOC", "DEATHKNIGHT", sp_m)
        s_vals.append(b_sc)
    assert s_vals[0] >= s_vals[1] >= s_vals[2] >= s_vals[3] >= 49.5
    assert abs(s_vals[1] - s_vals[2]) < 2.0  # No cliff between n=9 and n=10!

    # 9d) VANILLA card must stay isolated from modern card
    p_van = {
        "data": {
            "ALL": [
                {"card_id": "CS1_112", "win_rate": 55.0, "drawn_win_rate": 55.0, "num_games": 1000},
                {"card_id": "VAN_CS1_112", "win_rate": 40.0, "drawn_win_rate": 40.0, "num_games": 1000},
            ]
        }
    }
    sp_v = parse_hsreplay_arena_payload(p_van, cards_by_id=extra_cards)
    assert sp_v.all_cards["CS1_112"].num_games == 1000
    assert sp_v.all_cards["VAN_CS1_112"].num_games == 1000

    # 9e) REDRAFT_CUT clamps weak dead cards to >= 1.0 (never negative)
    p_weak = {
        "data": {
            "ALL": [
                {"card_id": "YETI", "win_rate": 55.0, "drawn_win_rate": 55.0, "num_games": 1000},
                {"card_id": "MECH_TUTOR", "win_rate": 30.0, "drawn_win_rate": 30.0, "num_games": 1000},
            ]
        }
    }
    feed_w = HsReplayArenaStatsFeed(cache_path=tmp_path / "weak_cut.json")
    feed_w._snapshot = parse_hsreplay_arena_payload(p_weak, cards_by_id=extra_cards)
    strat_w = PublicArenaDraftStrategy(feed=feed_w, cards_by_id=extra_cards, allow_network=False)
    dec_cut = strat_w.decide_draft(
        DraftObservation(
            arena_mode="underground",
            phase="REDRAFT_CUT",
            hero_class="ROGUE",
            drafted_card_ids=("YETI",) * 34 + ("MECH_TUTOR",),
            candidates=(DraftCandidate(slot=0, card_id="MECH_TUTOR"),),
            redraft_cuts_remaining=5,
        )
    )
    assert dec_cut.evaluations[0].total_score >= 1.0

    # 10) Dual-class card (`cardClass=None`, `classes=[...]`) must NOT be tagged `is_neutral` in ridge features
    from hpc_strategies.arena.scorer import _extract_ridge_features

    dual_card = {
        "id": "END_002", "name": "邪恶荒裔怪", "type": "MINION", "cost": 2, "attack": 2, "health": 3,
        "cardClass": None, "classes": ["DEATHKNIGHT", "ROGUE"], "collectible": True,
    }
    assert "is_neutral" not in _extract_ridge_features(dual_card)
    # No speculative spell-school synergy when 3 spells of a school exist with ZERO school payoffs
    _, syn_no_payoff, _ = strat2.compute_deck_fit_breakdown(
        "SHADOW_SPELL", ("SHADOW_SPELL",) * 3, hero_class="PRIEST", stats_snapshot=snap
    )
    assert syn_no_payoff == 0.0


def test_audit_p1_p2_full_regression_suite(tmp_path: Path) -> None:
    """Comprehensive regression tests closing all 10 P1 and 9 P2 external audit findings."""
    import dataclasses
    import json
    import threading
    import time
    from hpc_operator.actuator.arena_runner import decision_to_dict

    cards_by_id = {
        "YETI": {"id": "YETI", "name": "冰风雪人", "type": "MINION", "cost": 4, "attack": 4, "health": 5, "cardClass": "NEUTRAL", "collectible": True},
        "BE_993": {"id": "BE_993", "name": "飞翼影魔", "type": "MINION", "cost": 3, "attack": 3, "health": 3, "cardClass": "NEUTRAL", "collectible": True},
        "DEEP_002": {"id": "DEEP_002", "name": "元素伙伴", "type": "SPELL", "cost": 3, "cardClass": "MAGE", "classes": ["HUNTER", "MAGE"], "collectible": True},
        "CS2_029": {"id": "CS2_029", "name": "火球术", "type": "SPELL", "cost": 4, "spellSchool": "FIRE", "cardClass": "MAGE", "text": "造成$6点伤害。", "collectible": True},
        "CORE_CS2_029": {"id": "CORE_CS2_029", "name": "火球术", "type": "SPELL", "cost": 4, "spellSchool": "FIRE", "cardClass": "MAGE", "text": "造成$6点伤害。", "collectible": True},
        "AT_021": {"id": "AT_021", "name": "小鬼骑士", "type": "MINION", "cost": 2, "attack": 3, "health": 2, "cardClass": "WARLOCK", "collectible": True},
        "CORE_AT_021": {"id": "CORE_AT_021", "name": "小鬼骑士", "type": "MINION", "cost": 2, "attack": 3, "health": 2, "cardClass": "WARLOCK", "collectible": True},
        "WON_099": {"id": "WON_099", "name": "小鬼骑士", "type": "MINION", "cost": 2, "attack": 3, "health": 2, "cardClass": "WARLOCK", "collectible": True},
        "CORE_ICC_910": {"id": "CORE_ICC_910", "name": "鬼灵匪贼", "type": "MINION", "cost": 6, "attack": 5, "health": 5, "cardClass": "ROGUE", "collectible": True},
        "ICC_910": {"id": "ICC_910", "name": "鬼灵匪贼", "type": "MINION", "cost": 5, "attack": 5, "health": 5, "cardClass": "ROGUE", "collectible": True},
        "EX1_559": {"id": "EX1_559", "name": "大法师安东尼达斯", "type": "MINION", "cost": 7, "attack": 5, "health": 7, "cardClass": "MAGE", "elite": True, "collectible": True},
        "CORE_EX1_559": {"id": "CORE_EX1_559", "name": "大法师安东尼达斯", "type": "MINION", "cost": 7, "attack": 5, "health": 7, "cardClass": "MAGE", "elite": True, "collectible": True},
        "TIME_209": {"id": "TIME_209", "name": "高山之王穆拉丁", "type": "MINION", "cost": 5, "attack": 4, "health": 6, "cardClass": "SHAMAN", "elite": True, "text": "奇闻", "collectible": True},
        "TIME_209t": {"id": "TIME_209t", "name": "高山之王的战锤", "type": "WEAPON", "cost": 3, "attack": 3, "health": 2, "cardClass": "SHAMAN", "elite": True},
        "TIME_209t2": {"id": "TIME_209t2", "name": "天神下凡形态", "type": "SPELL", "cost": 4, "cardClass": "SHAMAN", "elite": True, "text": "在本回合中，使一个友方角色获得+2攻击力和“在本角色攻击后，对所有敌人造成2点伤害”。"},
        "TIME_875t": {"id": "TIME_875t", "name": "莱恩国王", "type": "MINION", "cost": 4, "attack": 4, "health": 4, "cardClass": "ROGUE", "elite": True},
        "END_002": {"id": "END_002", "name": "邪恶荒裔怪", "type": "MINION", "cost": 4, "attack": 4, "health": 3, "cardClass": None, "classes": ["DEATHKNIGHT", "ROGUE"], "collectible": True},
        "CORE_TRL_111": {"id": "CORE_TRL_111", "name": "猎头者之斧", "type": "WEAPON", "cost": 2, "attack": 2, "health": 2, "durability": 0, "cardClass": "HUNTER", "text": "<b>战吼：</b>如果你控制一个野兽，便获得+1耐久度。", "collectible": True},
        "DRG_033": {"id": "DRG_033", "name": "烛火吐息", "type": "SPELL", "cost": 6, "cardClass": "MAGE", "text": "抽三张牌。如果你的手牌中有龙牌，这张牌的法力值消耗减少（3）点。", "collectible": True},
        "EX1_596": {"id": "EX1_596", "name": "恶魔之火", "type": "SPELL", "cost": 2, "cardClass": "WARLOCK", "text": "对一个随从造成$2点伤害，如果该随从是友方恶魔，则改为使其获得+2/+2。", "collectible": True},
        "AV_224": {"id": "AV_224", "name": "布置陷阱", "type": "SPELL", "cost": 3, "cardClass": "HUNTER", "text": "对一个随从造成$3点伤害，从你的牌库中施放一个奥秘。", "collectible": True},
        "JAM_008": {"id": "JAM_008", "name": "直播事故", "type": "SPELL", "cost": 5, "cardClass": "DEATHKNIGHT", "text": "消灭所有友方亡灵。再次召唤它们。", "collectible": True},
        "DEEP_034": {"id": "DEEP_034", "name": "页岩蛛", "type": "MINION", "cost": 2, "attack": 3, "health": 2, "race": "ELEMENTAL", "cardClass": "NEUTRAL", "text": "<b>战吼：</b>如果你在上个回合使用过元素牌，抽一张牌。", "collectible": True},
        "TTN_479": {"id": "TTN_479", "name": "烈焰亡魂", "type": "MINION", "cost": 2, "attack": 2, "health": 3, "race": "ELEMENTAL", "cardClass": "NEUTRAL", "collectible": True},
        "TTN_920": {"id": "TTN_920", "name": "天才米米尔隆", "type": "MINION", "cost": 3, "attack": 2, "health": 5, "race": "MECHANICAL", "cardClass": "ROGUE", "text": "在你使用一张机械牌后，随机获取一张小工具。", "collectible": True},
        "MECH_M": {"id": "MECH_M", "name": "吵吵机器人", "type": "MINION", "cost": 2, "attack": 1, "health": 2, "race": "MECHANICAL", "cardClass": "NEUTRAL", "collectible": True},
        "SCH_610": {"id": "SCH_610", "name": "动物保镖", "type": "SPELL", "cost": 8, "cardClass": "DRUID", "text": "从你的牌库中召唤两个法力值消耗小于或等于（5）点的野兽，并使其获得突袭。", "collectible": True},
        "BEAST_M": {"id": "BEAST_M", "name": "秃鹫信使", "type": "MINION", "cost": 3, "attack": 3, "health": 3, "race": "BEAST", "cardClass": "HUNTER", "collectible": True},
        "WW_822": {"id": "WW_822", "name": "巨龙魔像", "type": "MINION", "cost": 7, "attack": 3, "health": 4, "race": "DRAGON", "cardClass": "DRUID", "text": "嘲讽。战吼：你手牌中每有一张龙牌，召唤一个本随从的复制。", "collectible": True},
        "DRG_063": {"id": "DRG_063", "name": "龙喉偷猎者", "type": "MINION", "cost": 4, "attack": 4, "health": 4, "cardClass": "NEUTRAL", "text": "战吼：如果你的对手控制着一条龙，便获得+4/+4和突袭。", "collectible": True},
        "GDB_301": {"id": "GDB_301", "name": "超级新星", "type": "SPELL", "cost": 8, "spellSchool": "FIRE", "cardClass": "MAGE", "text": "用随机火焰法术牌填满你的手牌。", "collectible": True},
        "SW_028": {"id": "SW_028", "name": "开进码头", "type": "SPELL", "cost": 1, "cardClass": "WARRIOR", "text": "<b>任务线：</b>使用三张海盗牌。<b>奖励：</b>抽一张武器牌。", "collectible": True},
        "SW_450": {"id": "SW_450", "name": "巫师的计策", "type": "SPELL", "cost": 1, "cardClass": "MAGE", "text": "<b>任务线：</b>施放火焰，冰霜和奥术法术各一个。<b>奖励：</b>抽一张法术牌。", "collectible": True},
        "RLK_819": {"id": "RLK_819", "name": "永歌传送门", "type": "SPELL", "cost": 4, "cardClass": "HUNTER", "text": "召唤$1只4/4并具有突袭的山猫（受法术伤害加成影响）。", "collectible": True},
        "DAL_434": {"id": "DAL_434", "name": "奥术守望者", "type": "MINION", "cost": 3, "attack": 4, "health": 4, "cardClass": "NEUTRAL", "text": "除非你拥有法术伤害，否则无法进行攻击。", "collectible": True},
        "SP_M": {"id": "SP_M", "name": "坑道地卜师", "type": "MINION", "cost": 2, "attack": 2, "health": 2, "cardClass": "NEUTRAL", "mechanics": ["SPELLPOWER"], "text": "法术伤害+1", "collectible": True},
        "TOY_809": {"id": "TOY_809", "name": "纸板魔像", "type": "MINION", "cost": 4, "attack": 4, "health": 4, "cardClass": "PALADIN", "text": "战吼：使你手牌，牌库和战场上的光环持续时间提高1回合。", "collectible": True},
        "PAL_AURA": {"id": "PAL_AURA", "name": "发明家的光环", "type": "SPELL", "cost": 2, "cardClass": "PALADIN", "text": "你的机械的法力值消耗减少（1）点。持续2回合。", "collectible": True},
        "YOG_513": {"id": "YOG_513", "name": "邪恶魂笼", "type": "SPELL", "cost": 3, "cardClass": "DEATHKNIGHT", "text": "使一个友方亡灵获得+2/+2。消耗5份残骸，召唤一个它的复制。", "collectible": True},
        "UNDEAD_M": {"id": "UNDEAD_M", "name": "亡灵测试", "type": "MINION", "cost": 2, "attack": 2, "health": 2, "race": "UNDEAD", "cardClass": "DEATHKNIGHT", "collectible": True},
        "WEAK_1": {"id": "WEAK_1", "name": "极弱卡1", "type": "MINION", "cost": 5, "attack": 1, "health": 1, "cardClass": "ROGUE", "collectible": True},
        "WEAK_2": {"id": "WEAK_2", "name": "极弱卡2", "type": "MINION", "cost": 5, "attack": 1, "health": 1, "cardClass": "ROGUE", "collectible": True},
        "MID_CARD": {"id": "MID_CARD", "name": "中庸卡", "type": "MINION", "cost": 3, "attack": 3, "health": 4, "cardClass": "ROGUE", "collectible": True},
    }

    # P1-1 & P1-2: Unified continuous posterior (9 -> 10 games no cliff) + direct per-class LOO (DEEP_002 = exact 52.4%)
    def _make_be993_snap(druid_n: int) -> ArenaStatsSnapshot:
        return parse_hsreplay_arena_payload(
            {
                "selected_params": ["ArenaGameTypeFilter.BGT_UNDERGROUND_ARENA", "ArenaTimestampRangeFilter.LAST_4_DAYS"],
                "data": {
                    "ALL": [
                        {"card_id": "YETI", "win_rate": 50.0, "drawn_win_rate": 50.0, "num_games": 5000},
                        {"card_id": "BE_993", "win_rate": 52.6, "drawn_win_rate": 52.6, "num_games": 1989 + druid_n},
                        {"card_id": "DEEP_002", "win_rate": 50.5, "drawn_win_rate": 48.4, "num_games": 1575},
                        {"card_id": "TIME_875t", "win_rate": 49.0, "drawn_win_rate": 0.0, "num_games": 208},
                        {"card_id": "CORE_EX1_559", "win_rate": 50.0, "drawn_win_rate": 50.0, "num_games": 1000},
                        {"card_id": "CS2_029", "win_rate": 46.0, "drawn_win_rate": 46.0, "num_games": 2000, "avg_copies_in_deck": 1.2, "package_key_card_ids": ["CORE_EX1_559"]},
                        {"card_id": "TIME_209", "win_rate": 53.0, "drawn_win_rate": 53.0, "num_games": 1000},
                        {"card_id": "TIME_209t", "win_rate": 52.0, "drawn_win_rate": 52.0, "num_games": 1000, "avg_copies_in_deck": 1.0, "package_key_card_ids": ["TIME_209"]},
                        {"card_id": "TIME_209t2", "win_rate": 54.0, "drawn_win_rate": 54.0, "num_games": 1000, "avg_copies_in_deck": 1.0, "package_key_card_ids": ["TIME_209"]},
                    ],
                    "DRUID": [
                        {"card_id": "BE_993", "win_rate": 33.3, "drawn_win_rate": 33.3, "num_games": druid_n},
                        {"card_id": "YETI", "win_rate": 50.0, "drawn_win_rate": 50.0, "num_games": 1000},
                    ],
                    "PRIEST": [
                        {"card_id": "BE_993", "win_rate": 52.7, "drawn_win_rate": 52.7, "num_games": 1989},
                    ],
                    "MAGE": [
                        {"card_id": "DEEP_002", "win_rate": 49.0, "drawn_win_rate": 47.2, "num_games": 1148},
                    ],
                    "HUNTER": [
                        {"card_id": "DEEP_002", "win_rate": 54.6, "drawn_win_rate": 52.4, "num_games": 427},
                    ],
                    "ROGUE": [
                        {"card_id": "TIME_875t", "win_rate": 49.0, "drawn_win_rate": 0.0, "num_games": 208},
                        {"card_id": "WEAK_1", "win_rate": 32.0, "drawn_win_rate": 32.0, "num_games": 500},
                        {"card_id": "WEAK_2", "win_rate": 32.0, "drawn_win_rate": 32.0, "num_games": 500},
                        {"card_id": "MID_CARD", "win_rate": 51.0, "drawn_win_rate": 51.0, "num_games": 500},
                        {"card_id": "YETI", "win_rate": 55.0, "drawn_win_rate": 55.0, "num_games": 500},
                    ],
                    "DEATHKNIGHT": [
                        {"card_id": "UNDEAD_M", "win_rate": 52.0, "drawn_win_rate": 52.0, "num_games": 1000, "popularity": 25.0},
                        {"card_id": "YETI", "win_rate": 50.0, "drawn_win_rate": 50.0, "num_games": 1000, "popularity": 75.0},
                    ],
                },
            },
            cards_by_id=cards_by_id,
        )

    sn9 = _make_be993_snap(9)
    sn10 = _make_be993_snap(10)
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "audit_reg.json")
    feed._snapshot = sn9
    strat = PublicArenaDraftStrategy(feed=feed, cards_by_id=cards_by_id, allow_network=False)

    s9 = strat.score_single_card_base("BE_993", "DRUID", sn9)[0]
    s10 = strat.score_single_card_base("BE_993", "DRUID", sn10)[0]
    assert abs(s10 - s9) < 3.0  # Was -25.43 cliff!

    # Zero-game class row must NOT block a valid 1-9 game ALL row
    sn_zero_cls = parse_hsreplay_arena_payload(
        {
            "data": {
                "ALL": [{"card_id": "CS2_029", "win_rate": 56.0, "drawn_win_rate": 56.0, "num_games": 9}],
                "MAGE": [{"card_id": "CS2_029", "win_rate": 50.0, "drawn_win_rate": 50.0, "num_games": 0}],
            }
        },
        cards_by_id=cards_by_id,
    )
    _, dwr_zc, _, n_zc, pub_zc, _ = strat.score_single_card_base("CS2_029", "MAGE", sn_zero_cls)
    assert pub_zc is True and n_zc == 9 and dwr_zc == pytest.approx(56.0)

    # P1-2: DEEP_002 MAGE out-of-class prior equals exact HUNTER 52.4% (not 51.626% ALL-subtraction!)
    _, _, (o_wr, o_n, o_fb), _ = strat._lookup_card_stats(sn9, "DEEP_002", "MAGE")
    assert o_wr == pytest.approx(52.4) and o_n == 427 and o_fb is False

    # P1-3 & P2-1: Duplicate same-ID row is idempotent, copied snapshot doesn't double-count,
    # 3-printing representative ID is order-independent, and 6-mana vs 5-mana Spectral Pillager stay isolated
    dup_snap = parse_hsreplay_arena_payload(
        {
            "data": {
                "ALL": [
                    {"card_id": "BE_993", "win_rate": 52.6, "drawn_win_rate": 52.6, "num_games": 9},
                    {"card_id": "BE_993", "win_rate": 52.6, "drawn_win_rate": 52.6, "num_games": 9},
                    {"card_id": "CS2_029", "win_rate": 52.0, "drawn_win_rate": 52.0, "num_games": 1000},
                    {"card_id": "CORE_CS2_029", "win_rate": 60.0, "drawn_win_rate": 60.0, "num_games": 3000},
                    {"card_id": "CORE_ICC_910", "win_rate": 38.0, "drawn_win_rate": 38.0, "num_games": 3000},
                    {"card_id": "ICC_910", "win_rate": 60.0, "drawn_win_rate": 60.0, "num_games": 1000},
                ]
            }
        },
        cards_by_id=cards_by_id,
    )
    assert dup_snap.all_cards["BE_993"].num_games == 9
    assert dup_snap.all_cards["CORE_ICC_910"].num_games == 3000
    assert dup_snap.all_cards["ICC_910"].num_games == 1000
    copied_snap = dataclasses.replace(dup_snap, all_cards={k: dataclasses.replace(v) for k, v in dup_snap.all_cards.items()})
    _, fb_st, _, _ = strat._lookup_card_stats(copied_snap, "CS2_029", "MAGE")
    assert fb_st is not None and fb_st.num_games == 4000

    p3_fwd = parse_hsreplay_arena_payload(
        {"data": {"ALL": [
            {"card_id": "AT_021", "win_rate": 55.0, "drawn_win_rate": 55.0, "num_games": 100},
            {"card_id": "CORE_AT_021", "win_rate": 54.0, "drawn_win_rate": 54.0, "num_games": 90},
            {"card_id": "WON_099", "win_rate": 59.0, "drawn_win_rate": 59.0, "num_games": 150},
        ]}},
        cards_by_id=cards_by_id,
    )
    p3_rev = parse_hsreplay_arena_payload(
        {"data": {"ALL": [
            {"card_id": "WON_099", "win_rate": 59.0, "drawn_win_rate": 59.0, "num_games": 150},
            {"card_id": "CORE_AT_021", "win_rate": 54.0, "drawn_win_rate": 54.0, "num_games": 90},
            {"card_id": "AT_021", "win_rate": 55.0, "drawn_win_rate": 55.0, "num_games": 100},
        ]}},
        cards_by_id=cards_by_id,
    )
    assert p3_fwd.all_cards["AT_021"].card_id == "WON_099" == p3_rev.all_cards["AT_021"].card_id

    # P1-4 & P2-6: Fabled TIME_209 has exact 2 unique companions (1+2); EX1_559 alias finds 3x Fireball
    assert sn9.lookup_package_ids("TIME_209") == ("TIME_209t", "TIME_209t2")
    assert sn9.lookup_package_ids("EX1_559") == ("CS2_029", "CS2_029", "CS2_029")

    # P1-5, P1-6, P2-3, P2-5: Base-effect exemptions, triggers, anti-enemy, questlines, spell damage, pick-30 picks_left=0
    deck15 = ("YETI",) * 15
    deck29 = ("YETI",) * 29
    assert strat.compute_deck_fit_breakdown("CORE_TRL_111", deck29, hero_class="HUNTER")[1] == pytest.approx(-1.69, abs=0.05)
    assert strat.compute_deck_fit_breakdown("DRG_033", deck15, hero_class="MAGE")[1] == pytest.approx(-0.88, abs=0.05)
    assert strat.compute_deck_fit_breakdown("EX1_596", deck15, hero_class="WARLOCK")[1] == pytest.approx(-0.88, abs=0.05)
    assert strat.compute_deck_fit_breakdown("AV_224", deck15, hero_class="HUNTER")[1] == pytest.approx(-0.88, abs=0.05)
    assert strat.compute_deck_fit_breakdown("JAM_008", deck15, hero_class="DEATHKNIGHT")[1] == pytest.approx(-3.50, abs=0.05)
    assert strat.compute_deck_fit_breakdown("DEEP_034", ("TTN_479", "TTN_479"), hero_class="MAGE")[1] > 0.5
    assert strat.compute_deck_fit_breakdown("TTN_920", ("MECH_M", "MECH_M"), hero_class="ROGUE")[1] > 0.5
    assert strat.compute_deck_fit_breakdown("SCH_610", ("BEAST_M", "BEAST_M"), hero_class="DRUID")[1] > 0.5
    assert strat.compute_deck_fit_breakdown("TOY_809", ("PAL_AURA", "PAL_AURA"), hero_class="PALADIN")[1] > 0.5
    assert strat.compute_deck_fit_breakdown("WW_822", deck29, hero_class="DRUID")[1] < -5.0
    assert strat.compute_deck_fit_breakdown("DRG_063", ("WW_822", "WW_822"), hero_class="MAGE")[1] == 0.0
    assert strat.compute_deck_fit_breakdown("GDB_301", ("CS2_029", "CS2_029"), hero_class="MAGE")[1] == 0.0
    assert strat.compute_deck_fit_breakdown("SW_028", deck15, hero_class="WARRIOR")[1] == pytest.approx(-3.0, abs=0.05)
    assert strat.compute_deck_fit_breakdown("SW_450", ("CS2_029", "CS2_029"), hero_class="MAGE")[1] > -0.1  # Fire school +0.5 offsets quest -0.4!
    assert strat.compute_deck_fit_breakdown("RLK_819", ("SP_M",), hero_class="HUNTER")[1] == pytest.approx(0.4, abs=0.05)
    assert strat.compute_deck_fit_breakdown("DAL_434", ("CS2_029", "CS2_029"), hero_class="MAGE")[1] == 0.0
    assert strat.compute_deck_fit_breakdown("TIME_209t2", ("SP_M",), hero_class="SHAMAN")[1] == 0.0
    # Pick 30 (29 drafted) has picks_left == 0 -> full -7.0 * (29/30) = -6.77 even for DK with 25% Undead!
    assert strat.compute_deck_fit_breakdown("YOG_513", deck29, hero_class="DEATHKNIGHT", stats_snapshot=sn9)[1] == pytest.approx(-6.77, abs=0.05)

    # P1-8, P1-9, P2-7: Mode source note, King Llane authentic deck WR metric, package_mean_score != base_score, dual-class label
    dec_llane = strat.decide_draft(
        DraftObservation(arena_mode="normal", phase="CARD_PICK", hero_class="ROGUE", candidates=(DraftCandidate(slot=0, card_id="TIME_875t"),))
    )
    ev_ll = dec_llane.evaluations[0]
    assert ev_ll.drawn_win_rate is None and ev_ll.deck_win_rate == pytest.approx(49.0)
    assert ev_ll.win_rate_metric == "deck" and "套牌胜率" in ev_ll.reason
    assert "地下竞技场" in ev_ll.data_source_note

    dec_pkg = strat.decide_draft(
        DraftObservation(arena_mode="normal", phase="LEGENDARY_PACKAGE_PICK", hero_class="MAGE", candidates=(DraftCandidate(slot=0, card_id="EX1_559"),))
    )
    ev_pkg = dec_pkg.evaluations[0]
    assert ev_pkg.package_mean_score is not None and abs(ev_pkg.package_mean_score - ev_pkg.base_score) > 5.0

    # P1-10: REDRAFT_CUT refuses to auto-click off-target visible card & honors redraft_cuts_remaining=0 & 31-card deck=1 cut
    deck35 = ("WEAK_1",) * 3 + ("WEAK_2",) * 2 + ("MID_CARD",) + ("YETI",) * 29
    dec_off = strat.decide_draft(
        DraftObservation(
            arena_mode="underground",
            phase="REDRAFT_CUT",
            hero_class="ROGUE",
            drafted_card_ids=deck35,
            candidates=(DraftCandidate(slot=0, card_id="MID_CARD"), DraftCandidate(slot=1, card_id="YETI")),
        )
    )
    assert dec_off.chosen_slot == -1 and len(dec_off.cut_card_ids) == 5
    dec_31 = strat.decide_draft(
        DraftObservation(arena_mode="underground", phase="REDRAFT_CUT", hero_class="ROGUE", drafted_card_ids=("WEAK_1",) + ("YETI",) * 30)
    )
    assert len(dec_31.cut_card_ids) == 1
    dec_zero = strat.decide_draft(
        DraftObservation(arena_mode="underground", phase="REDRAFT_CUT", hero_class="ROGUE", drafted_card_ids=deck35, redraft_cuts_remaining=0)
    )
    assert dec_zero.chosen_slot == -1 and dec_zero.cut_card_ids == ()

    # P2-2: Partial snapshot with only MAGE must pick MAGE over unmeasured DEATHKNIGHT
    sn_mage_only = parse_hsreplay_arena_payload(
        {"data": {"MAGE": [{"card_id": "CS2_029", "win_rate": 52.0, "drawn_win_rate": 52.0, "num_games": 500}]}},
        cards_by_id=cards_by_id,
    )
    feed_mo = HsReplayArenaStatsFeed(cache_path=tmp_path / "mage_only.json")
    feed_mo._snapshot = sn_mage_only
    strat_mo = PublicArenaDraftStrategy(feed=feed_mo, cards_by_id=cards_by_id, allow_network=False)
    dec_h = strat_mo.decide_draft(
        DraftObservation(
            arena_mode="normal",
            phase="HERO_PICK",
            candidates=(
                DraftCandidate(slot=0, card_id="DEATHKNIGHT", hero_class="DEATHKNIGHT"),
                DraftCandidate(slot=1, card_id="MAGE", hero_class="MAGE"),
            ),
        )
    )
    assert dec_h.chosen_card_id == "MAGE"

    # P2-8 & P2-9: Unknown bucket / all-zero rejected, giant fetched_at never raises OverflowError,
    # concurrent cold-start coalesces to 1 fetch, and older disk read cannot roll back newer memory snapshot
    bad_feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "bad.json")
    with pytest.raises(ValueError):
        bad_feed.load_from_payload({"data": {"ALL": [], "UNKNOWN_BUCKET": [{"card_id": "CS2_029", "win_rate": 50.0, "num_games": 100}]}})
    with pytest.raises(ValueError):
        bad_feed.load_from_payload({"data": {"ALL": [{"card_id": "CS2_029", "win_rate": 50.0, "num_games": 0}]}})

    huge_cache = tmp_path / "huge_ts.json"
    huge_cache.write_text(
        json.dumps({"fetched_at": 1e30, "url": bad_feed.url, "payload": {"data": {"ALL": [{"card_id": "CS2_029", "win_rate": 52.0, "drawn_win_rate": 52.0, "num_games": 100}]}}}),
        encoding="utf-8",
    )
    huge_feed = HsReplayArenaStatsFeed(cache_path=huge_cache)
    st_dict = huge_feed.status_dict(allow_network=False)
    assert st_dict["loaded"] is True and st_dict["updated_at"] is not None

    fetch_count = {"n": 0}
    barrier = threading.Barrier(4)
    valid_bytes = json.dumps({"data": {"ALL": [{"card_id": "CS2_029", "win_rate": 52.0, "drawn_win_rate": 52.0, "num_games": 100}]}}).encode("utf-8")

    def _slow_fetch(_url: str) -> bytes:
        fetch_count["n"] += 1
        time.sleep(0.05)
        return valid_bytes

    conc_feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "conc.json", fetcher=_slow_fetch)
    results: list[Optional[ArenaStatsSnapshot]] = []

    def _worker() -> None:
        barrier.wait()
        results.append(conc_feed.snapshot(allow_network=True))

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert fetch_count["n"] == 1 and len(results) == 4 and all(r is not None for r in results)

    # Older snapshot cannot overwrite newer snapshot via `_publish_snapshot`
    newer = parse_hsreplay_arena_payload({"data": {"ALL": [{"card_id": "CS2_029", "win_rate": 55.0, "drawn_win_rate": 55.0, "num_games": 200}]}}, fetched_at=2000.0, cards_by_id=cards_by_id)
    older = parse_hsreplay_arena_payload({"data": {"ALL": [{"card_id": "CS2_029", "win_rate": 50.0, "drawn_win_rate": 50.0, "num_games": 100}]}}, fetched_at=1000.0, cards_by_id=cards_by_id)
    conc_feed._publish_snapshot(newer, force_replace=True)
    published = conc_feed._publish_snapshot(older)
    assert published.fetched_at == 2000.0

    # P2-7 dual-class serialization in decision_to_dict
    class _MiniCat:
        def raw_cards_dict(self) -> dict[str, dict[str, Any]]:
            return cards_by_id

    dec_dual = strat.decide_draft(
        DraftObservation(arena_mode="normal", phase="CARD_PICK", hero_class="ROGUE", candidates=(DraftCandidate(slot=0, card_id="END_002"),))
    )
    ser_dual = decision_to_dict(dec_dual, _MiniCat())
    assert ser_dual is not None and ser_dual["evaluations"][0]["hero_class"] == "DEATHKNIGHT/ROGUE"
    assert "死亡骑士" in ser_dual["evaluations"][0]["hero_class_zh"] and "潜行者" in ser_dual["evaluations"][0]["hero_class_zh"]


def test_audit_review_table_remaining_assertions(tmp_path: Path) -> None:
    """Locks down the remaining assertions from ArenaReview.md's 8-row recommended test table."""
    import concurrent.futures
    import json
    import re
    import threading
    from unittest.mock import patch

    from hpc_strategies.arena.scorer import _RIDGE_WEIGHTS, _extract_ridge_features

    cards_by_id = {
        "YETI": {"id": "YETI", "name": "冰风雪人", "type": "MINION", "cost": 4, "attack": 4, "health": 5, "cardClass": "NEUTRAL", "collectible": True},
        "TWO_M": {"id": "TWO_M", "name": "二费白板", "type": "MINION", "cost": 2, "attack": 2, "health": 3, "cardClass": "NEUTRAL", "collectible": True},
        "SPELL_3": {"id": "SPELL_3", "name": "三费法术", "type": "SPELL", "cost": 3, "cardClass": "MAGE", "text": "抽一张牌。", "collectible": True},
        "DEEP_002": {"id": "DEEP_002", "name": "元素伙伴", "type": "SPELL", "cost": 3, "cardClass": "MAGE", "classes": ["HUNTER", "MAGE"], "collectible": True},
        "END_002": {"id": "END_002", "name": "邪恶荒裔怪", "type": "MINION", "cost": 4, "attack": 4, "health": 3, "cardClass": None, "classes": ["DEATHKNIGHT", "ROGUE"], "collectible": True},
        "WW_825": {"id": "WW_825", "name": "落日灵龙菲伊", "type": "MINION", "cost": 9, "attack": 4, "health": 12, "race": "DRAGON", "cardClass": "DRUID", "mechanics": ["LIFESTEAL", "RUSH", "TAUNT"], "text": "突袭。吸血。嘲讽。在本局对战中，你每召唤一条龙，本牌的法力值消耗便减少（1）点。", "collectible": True},
        "DRG_M": {"id": "DRG_M", "name": "迷时始祖幼龙", "type": "MINION", "cost": 5, "attack": 5, "health": 5, "race": "DRAGON", "cardClass": "NEUTRAL", "collectible": True},
        "WW_807": {"id": "WW_807", "name": "秃鹫信使", "type": "MINION", "cost": 2, "attack": 2, "health": 3, "race": "BEAST", "cardClass": "HUNTER", "collectible": True},
        "BEAST_PAY": {"id": "BEAST_PAY", "name": "驯兽师", "type": "MINION", "cost": 4, "attack": 4, "health": 3, "cardClass": "HUNTER", "text": "战吼：使一个友方野兽获得+2/+2并具有嘲讽。", "collectible": True},
        "TTN_854": {"id": "TTN_854", "name": "发明家的光环", "type": "SPELL", "cost": 2, "cardClass": "PALADIN", "text": "你的机械的法力值消耗减少（1）点。持续2回合。", "collectible": True},
        "TOY_809": {"id": "TOY_809", "name": "纸板魔像", "type": "MINION", "cost": 4, "attack": 4, "health": 4, "cardClass": "PALADIN", "text": "战吼：使你手牌，牌库和战场上的光环持续时间提高1回合。", "collectible": True},
        "EX1_559": {"id": "EX1_559", "name": "大法师安东尼达斯", "type": "MINION", "cost": 7, "attack": 5, "health": 7, "cardClass": "MAGE", "elite": True, "collectible": True},
        "CORE_EX1_559": {"id": "CORE_EX1_559", "name": "大法师安东尼达斯", "type": "MINION", "cost": 7, "attack": 5, "health": 7, "cardClass": "MAGE", "elite": True, "collectible": True},
        "CS2_029": {"id": "CS2_029", "name": "火球术", "type": "SPELL", "cost": 4, "spellSchool": "FIRE", "cardClass": "MAGE", "text": "造成$6点伤害。", "collectible": True},
        "TIE_A": {"id": "TIE_A", "name": "平分卡A", "type": "MINION", "cost": 5, "attack": 1, "health": 1, "cardClass": "ROGUE", "collectible": True},
        "TIE_B": {"id": "TIE_B", "name": "平分卡B", "type": "MINION", "cost": 5, "attack": 1, "health": 1, "cardClass": "ROGUE", "collectible": True},
        "TOP_CARD": {"id": "TOP_CARD", "name": "顶级强卡", "type": "MINION", "cost": 2, "attack": 4, "health": 4, "cardClass": "HUNTER", "collectible": True},
    }

    # 1. Row 1: Out-of-class remaining count m=9 -> m=10 continuity on DEEP_002
    def _mk_rem(rem_n: int) -> ArenaStatsSnapshot:
        return parse_hsreplay_arena_payload(
            {
                "data": {
                    "ALL": [
                        {"card_id": "YETI", "win_rate": 50.0, "drawn_win_rate": 50.0, "num_games": 5000},
                        {"card_id": "DEEP_002", "win_rate": 55.0, "drawn_win_rate": 55.0, "num_games": 60 + rem_n},
                    ],
                    "MAGE": [{"card_id": "DEEP_002", "win_rate": 47.2, "drawn_win_rate": 47.2, "num_games": 60}],
                    "HUNTER": [{"card_id": "DEEP_002", "win_rate": 70.0, "drawn_win_rate": 70.0, "num_games": rem_n}],
                }
            },
            cards_by_id=cards_by_id,
        )

    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "rem.json")
    strat = PublicArenaDraftStrategy(feed=feed, cards_by_id=cards_by_id, allow_network=False)
    s_rem8 = strat.score_single_card_base("DEEP_002", "MAGE", _mk_rem(8))[0]
    s_rem9 = strat.score_single_card_base("DEEP_002", "MAGE", _mk_rem(9))[0]
    s_rem10 = strat.score_single_card_base("DEEP_002", "MAGE", _mk_rem(10))[0]
    # Zero step/cliff across m=8 -> 9 -> 10 (second difference near zero even at narrow sigma=1.5)
    assert abs((s_rem10 - s_rem9) - (s_rem9 - s_rem8)) < 0.25
    assert abs(s_rem10 - s_rem9) < 2.5

    # 2. Row 3: Real END_002 features & sparse feature support gating
    end_feats = _extract_ridge_features(cards_by_id["END_002"])
    assert end_feats["cost"] == 4.0 and end_feats["attack"] == 4.0 and end_feats["health"] == 3.0
    assert "is_neutral" not in end_feats and "is_loc" not in _RIDGE_WEIGHTS

    # 3. Row 4: WW_825 ("每召唤一条龙") bidirectional synergy (not vetoed by summon-generation regex!)
    assert strat.compute_deck_fit_breakdown("WW_825", ("DRG_M", "DRG_M"), hero_class="DRUID")[1] > 0.5
    assert strat.compute_deck_fit_breakdown("DRG_M", ("WW_825", "WW_825"), hero_class="DRUID")[1] > 0.5

    # 4. Row 5: 4/5 all-spell continuity, 25-card 12 vs 13 minion ratio continuity, clamped & mixed note reconciliation, score cap note
    c4_h = strat.compute_deck_fit_breakdown("TWO_M", ("SPELL_3",) * 4, hero_class="HUNTER")[0]
    c5_h = strat.compute_deck_fit_breakdown("TWO_M", ("SPELL_3",) * 5, hero_class="HUNTER")[0]
    assert c4_h > 0.25 and abs(c5_h - c4_h) < 0.15
    c4_m = strat.compute_deck_fit_breakdown("TWO_M", ("SPELL_3",) * 4, hero_class="MAGE")[0]
    c5_m = strat.compute_deck_fit_breakdown("TWO_M", ("SPELL_3",) * 5, hero_class="MAGE")[0]
    assert c5_m >= c4_m >= 0.0 and abs(c5_m - c4_m) <= 0.35
    r12 = strat.compute_deck_fit_breakdown("TWO_M", ("YETI",) * 12 + ("SPELL_3",) * 13, hero_class="HUNTER")[0]
    r13 = strat.compute_deck_fit_breakdown("TWO_M", ("YETI",) * 13 + ("SPELL_3",) * 12, hero_class="HUNTER")[0]
    assert abs(r13 - r12) < 0.5

    # Clamped +4.0 note reconciliation + mixed synergy/small-structural note reconciliation
    def _sum_notes(ns: list[str]) -> float:
        return sum(float(m.group(1)) for n in ns for m in re.finditer(r"\(([+-]?\d+\.\d+)\)", n))

    cv_w, sy_w, notes_w = strat.compute_deck_fit_breakdown(
        "WW_807", ("BEAST_PAY",) * 3 + ("SPELL_3",) * 22, hero_class="HUNTER"
    )
    assert abs(_sum_notes(notes_w) - (cv_w + sy_w)) < 0.15

    cv_a, sy_a, notes_a = strat.compute_deck_fit_breakdown("TTN_854", ("TOY_809", "TOY_809"), hero_class="PALADIN")
    assert abs(_sum_notes(notes_a) - (cv_a + sy_a)) < 0.15

    cap_snap = parse_hsreplay_arena_payload(
        {
            "data": {
                "ALL": [
                    {"card_id": "YETI", "win_rate": 50.0, "drawn_win_rate": 50.0, "num_games": 5000},
                    {"card_id": "TWO_M", "win_rate": 46.0, "drawn_win_rate": 46.0, "num_games": 5000},
                    {"card_id": "SPELL_3", "win_rate": 54.0, "drawn_win_rate": 54.0, "num_games": 5000},
                    {"card_id": "TOP_CARD", "win_rate": 85.0, "drawn_win_rate": 85.0, "num_games": 5000},
                ],
                "HUNTER": [
                    {"card_id": "TOP_CARD", "win_rate": 85.0, "drawn_win_rate": 85.0, "num_games": 5000},
                ],
            }
        },
        cards_by_id=cards_by_id,
    )
    feed._snapshot = cap_snap
    dec_cap = strat.decide_draft(
        DraftObservation(
            phase="CARD_PICK",
            hero_class="HUNTER",
            drafted_card_ids=("YETI",) * 20,
            candidates=(DraftCandidate(slot=0, card_id="TOP_CARD"),),
        )
    )
    assert dec_cap.evaluations[0].total_score == 99.5
    assert any("总分封顶" in n for n in dec_cap.evaluations[0].fit_notes)

    # 5. Row 6: Alias package tracker length == 4 for both EX1_559 & CORE_EX1_559; missing primary card doesn't steal companion sample_games
    pkg_snap = parse_hsreplay_arena_payload(
        {
            "data": {
                "ALL": [
                    {"card_id": "CS2_029", "win_rate": 46.0, "drawn_win_rate": 46.0, "num_games": 2000, "avg_copies_in_deck": 1.2, "package_key_card_ids": ["CORE_EX1_559"]},
                ]
            }
        },
        cards_by_id=cards_by_id,
    )
    for key_id in ("EX1_559", "CORE_EX1_559"):
        tr = ArenaLogTracker(str(tmp_path), package_lookup=pkg_snap.lookup_package_ids)
        tr.feed_line(f"D 15:00:02.000 Client chooses: 大法师安东尼达斯 ({key_id})")
        assert tr.snapshot()["drafted_cards"] == [key_id, "CS2_029", "CS2_029", "CS2_029"]
    feed._snapshot = pkg_snap
    dec_miss_key = strat.decide_draft(
        DraftObservation(
            phase="LEGENDARY_PACKAGE_PICK",
            hero_class="MAGE",
            candidates=(DraftCandidate(slot=0, card_id="CORE_EX1_559"),),
        )
    )
    assert dec_miss_key.evaluations[0].num_games == 0

    # 6. Row 7: Reversed visible order gives identical REDRAFT_CUT recommendation on tied cards
    tie_snap = parse_hsreplay_arena_payload(
        {
            "data": {
                "ALL": [
                    {"card_id": "YETI", "win_rate": 55.0, "drawn_win_rate": 55.0, "num_games": 1000},
                    {"card_id": "TIE_A", "win_rate": 32.0, "drawn_win_rate": 32.0, "num_games": 500},
                    {"card_id": "TIE_B", "win_rate": 32.0, "drawn_win_rate": 32.0, "num_games": 500},
                ],
                "ROGUE": [
                    {"card_id": "YETI", "win_rate": 55.0, "drawn_win_rate": 55.0, "num_games": 1000},
                    {"card_id": "TIE_A", "win_rate": 32.0, "drawn_win_rate": 32.0, "num_games": 500},
                    {"card_id": "TIE_B", "win_rate": 32.0, "drawn_win_rate": 32.0, "num_games": 500},
                ],
            }
        },
        cards_by_id=cards_by_id,
    )
    feed._snapshot = tie_snap
    tie_deck = ("TIE_A", "TIE_B") + ("YETI",) * 33
    d_fwd = strat.decide_draft(
        DraftObservation(
            phase="REDRAFT_CUT",
            hero_class="ROGUE",
            drafted_card_ids=tie_deck,
            candidates=(DraftCandidate(slot=0, card_id="TIE_A"), DraftCandidate(slot=1, card_id="TIE_B")),
            redraft_cuts_remaining=5,
        )
    )
    d_rev = strat.decide_draft(
        DraftObservation(
            phase="REDRAFT_CUT",
            hero_class="ROGUE",
            drafted_card_ids=tie_deck,
            candidates=(DraftCandidate(slot=0, card_id="TIE_B"), DraftCandidate(slot=1, card_id="TIE_A")),
            redraft_cuts_remaining=5,
        )
    )
    assert d_fwd.chosen_card_id == d_rev.chosen_card_id and d_fwd.cut_card_ids == d_rev.cut_card_ids

    # 7. Row 8: Mage-only status_dict class_tiers matches HERO_PICK + disk-miss barrier race coalesces cleanly
    mo_feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "mo_status.json")
    mo_feed.load_from_payload({"data": {"MAGE": [{"card_id": "CS2_029", "win_rate": 52.0, "drawn_win_rate": 52.0, "num_games": 500}]}})
    assert [t["hero_class"] for t in mo_feed.status_dict(allow_network=False)["class_tiers"]] == ["MAGE"]

    barrier = threading.Barrier(4)
    calls: list[int] = []
    valid_bytes = json.dumps({"data": {"ALL": [{"card_id": "CS2_029", "win_rate": 52.0, "drawn_win_rate": 52.0, "num_games": 100}]}}).encode("utf-8")

    def _mock_fetch(_url: str) -> bytes:
        calls.append(1)
        return valid_bytes

    race_feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "race_barrier.json", fetcher=_mock_fetch)

    def _all_miss() -> None:
        barrier.wait(timeout=5)
        return None

    with patch.object(race_feed, "_try_read_disk_cache", side_effect=_all_miss):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            race_res = list(ex.map(lambda _: race_feed.snapshot(), range(4)))
    assert len(calls) == 1 and all(r is not None for r in race_res) and len({id(r) for r in race_res}) == 1


def test_arena_post_game_dismiss_and_auto_next_and_stop_after_game(tmp_path: Path) -> None:
    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr)
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "post_cache.json")
    feed.load_from_payload(_sample_hsreplay_payload())

    # 1) Post-game banners ("点击屏幕继续" / "任务完成") click through until ready_up appears.
    post_screens = [
        [("胜利", 960, 420), ("点击屏幕继续", 960, 780)],
        [("任务完成", 960, 420)],
        [("30/30", 1550, 930), ("开始", 1050, 885)],
    ]
    step = {"i": 0}
    clicks: list[tuple[int, int]] = []

    def _cap():
        ocr.current_lines = post_screens[min(step["i"], len(post_screens) - 1)]
        return blank_frame, None

    def _clk(x: int, y: int) -> bool:
        clicks.append((x, y))
        step["i"] += 1
        return True

    runner = ArenaAutomationRunner(
        ArenaRunConfig(arena_mode="normal", auto_battle=True, stability_frames=1, poll_interval_sec=0.01),
        feed=feed,
        perceiver=perceiver,
        capture_fn=_cap,
        click_fn=_clk,
        sleep_fn=lambda _s: None,
    )
    runner._dismiss_post_game_to_arena()
    assert clicks == [(960, 650), (960, 650)]

    # 2) Auto-next-match loop plays Match 1 -> continues to Match 2 -> stops cleanly when stop_after_game is toggled on.
    ocr.current_lines = [("30/30", 1550, 930), ("开始", 1050, 885)]
    played = {"n": 0}

    def _battle():
        played["n"] += 1
        if played["n"] == 2:
            loop_runner.request_stop_after_game(True)
        return played["n"] == 1

    loop_clicks: list[tuple[int, int]] = []
    loop_runner = ArenaAutomationRunner(
        ArenaRunConfig(arena_mode="normal", auto_battle=True, stability_frames=1, poll_interval_sec=0.01),
        feed=feed,
        perceiver=perceiver,
        capture_fn=lambda: (blank_frame, None),
        click_fn=lambda x, y: (loop_clicks.append((x, y)), True)[1],
        battle_runner_fn=_battle,
        sleep_fn=lambda _s: None,
    )
    snap = loop_runner.run()
    assert snap["stopped_reason"] == "stop_after_game"
    assert snap["matches_played"] == 2
    assert snap["matches_won"] == 1
    assert len(loop_clicks) == 2


def test_arena_idle_draft_preview_skips_cold_paddle_on_win32(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    from engine import arena as engine_arena
    from hpc_strategies.hsbox.ocr import paddle_adapter

    preview = engine_arena.IdleDraftPreview()
    monkeypatch.setattr(engine_arena.sys, "platform", "win32")

    class _ColdShared:
        def is_ready(self) -> bool:
            return False

    monkeypatch.setattr(paddle_adapter, "get_shared_ocr_adapter", lambda: _ColdShared())
    started: list[object] = []
    monkeypatch.setattr(threading.Thread, "start", lambda self: started.append(self))

    assert preview.poll({"x": 0, "y": 0, "width": 1920, "height": 1080}) is None
    assert started == []


def test_arena_battling_exposes_match_and_box_winrate(monkeypatch: pytest.MonkeyPatch) -> None:
    import time
    from types import SimpleNamespace
    from engine import arena as engine_arena, system as engine_system
    from hpc_operator.actuator import fsm_action as fsm

    monkeypatch.setattr(
        engine_arena,
        "arena_brief_snapshot",
        lambda: {
            "running": True,
            "starting": False,
            "advising_only": False,
            "auto_battle": True,
            "combat_strategy": "hsbox",
            "stop_after_game": True,
            "stage": "battling",
            "stage_label": "竞技场 · 对局进行中",
            "arena_mode": "normal",
            "draft_source": "hsreplay",
            "hero_class": "MAGE",
            "hero_class_zh": "法师",
            "drafted_count": 30,
            "arena_wins": 2,
            "arena_losses": 1,
            "matches_played": 3,
            "matches_won": 2,
            "last_error": None,
            "stopped_reason": "",
            "draft_overlay": None,
        },
    )
    monkeypatch.setattr(engine_system, "game_window_bounds", lambda: {"x": 0, "y": 0, "width": 1920, "height": 1080})
    monkeypatch.setattr(fsm, "FSM_state", "Battling")
    monkeypatch.setattr(fsm, "time_begin", time.time() - 42)
    monkeypatch.setattr(fsm, "log_state", SimpleNamespace(available=True, game_generation=7, game_num_turns_in_play=4, is_my_turn=True))
    monkeypatch.setattr(fsm, "_concede_last_rate", 63.5)
    monkeypatch.setattr(fsm, "effective_uses_box_ai", lambda value=None: True)

    snap = engine_system.status_snapshot()
    assert snap["in_game"] is True
    assert snap["match"]["arena"] is True
    assert snap["match"]["id"] == "arena:7"
    assert snap["match"]["combat_strategy"] == "hsbox"
    assert snap["match"]["stop_after_game"] is True
    assert snap["match"]["turn"] == 4
    assert snap["match"]["our_turn"] is True
    assert snap["concede_detect"]["rate"] == 63.5


def test_arena_idle_status_auto_syncs_progress_and_mana_curve_from_logs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import base64
    from engine import arena as engine_arena, state as engine_state
    from hpc_operator.perception.arena_log import (
        decode_hearthstone_deckstring,
        read_arena_deck_from_decks_log,
    )

    log_root = tmp_path / "Logs"
    sess_old = log_root / "Hearthstone_2026_12_21_10_00_00"
    sess_new = log_root / "Hearthstone_2026_12_22_11_00_00"
    sess_old.mkdir(parents=True)
    sess_new.mkdir(parents=True)

    # 1) Even when newest session has no Arena.log yet, idle status syncs active draft & mana curve from recent Arena.log
    (sess_old / "Arena.log").write_text(
        "D 10:00:01.000 DraftManager.OnChoicesAndContents - Draft Deck ID: 778899, Hero CardID = HERO_08, wins=3, losses=1\n"
        "D 10:00:02.000 SetDraftMode - DRAFTING\n"
        "D 10:00:03.000 DraftManager.OnChoicesAndContents - Deck card: CS2_029\n"
        "D 10:00:03.001 DraftManager.OnChoicesAndContents - Deck card: CS2_172\n"
        "D 10:00:03.002 DraftManager.OnChoicesAndContents - Deck card: CS2_186\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(engine_state, "load_config", lambda: {"log_root": str(log_root), "name": "Test#1234"})
    st = engine_arena.api_arena_status()
    assert st["running"] is False
    assert st["runner"] is not None
    assert st["runner"]["hero_class"] == "MAGE"
    assert st["runner"]["hero_class_zh"] == "法师"
    assert st["runner"]["drafted_count"] == 3
    assert st["runner"]["arena_wins"] == 3
    assert st["runner"]["arena_losses"] == 1
    assert st["runner"]["mana_curve"]["2"] == 1  # CS2_172 (2-cost)
    assert st["runner"]["mana_curve"]["4"] == 1  # CS2_029 (4-cost)
    assert st["runner"]["mana_curve"]["7+"] == 1  # CS2_186 (7-cost)
    assert len(st["runner"]["deck_rows"]) == 3

    # 2) Deckstring decoder handles 1-copy, 2-copy, and 3+-copy Arena decks via Decks.log fallback
    def _varint(val: int) -> bytes:
        out = bytearray()
        while True:
            b = val & 0x7F
            val >>= 7
            if val:
                out.append(b | 0x80)
            else:
                out.append(b)
                return bytes(out)

    # Build deckstring: version=1, fmt=1, 1 hero (dbf 637=HERO_08), 1 single (dbf 315=CS2_029), 0 double, 1 multi (dbf 216=CS2_172 x3)
    raw_bytes = b"".join([
        b"\x00",
        _varint(1),
        _varint(1),
        _varint(1), _varint(637),
        _varint(1), _varint(315),
        _varint(0),
        _varint(1), _varint(216), _varint(3),
    ])
    code = base64.b64encode(raw_bytes).decode("ascii")
    hero_cid, cards = decode_hearthstone_deckstring(code, dbf_to_card_id={637: "HERO_08", 315: "CS2_029", 216: "CS2_172"})
    assert hero_cid == "HERO_08"
    assert cards == ["CS2_029", "CS2_172", "CS2_172", "CS2_172"]

    (sess_new / "Arena.log").write_text(
        "D 11:00:01.000 DraftManager.OnBegin - Draft Deck ID: 991122, Hero CardID = HERO_08\n"
        "D 11:00:02.000 SetDraftMode - ACTIVE_DRAFT_DECK\n",
        encoding="utf-8",
    )
    (sess_new / "Decks.log").write_text(
        "I 11:00:03.000 ### 竞技模式套牌\n"
        "I 11:00:03.001 # Deck ID: 991122\n"
        f"I 11:00:03.002 {code}\n",
        encoding="utf-8",
    )
    parsed = read_arena_deck_from_decks_log(
        log_root,
        draft_deck_id="991122",
        dbf_to_card_id={637: "HERO_08", 315: "CS2_029", 216: "CS2_172"},
    )
    assert parsed is not None
    assert parsed["drafted_cards"] == ["CS2_029", "CS2_172", "CS2_172", "CS2_172"]

    # Real catalog also resolves CS2_029 & CS2_172 via live api_arena_status() Decks.log fallback!
    st2 = engine_arena.api_arena_status()
    assert st2["runner"]["drafted_count"] == 4
    assert st2["runner"]["mana_curve"]["2"] == 3
    assert st2["runner"]["mana_curve"]["4"] == 1


def test_sidebar_overlay_text_never_hijacks_splash_main_menu_or_mode_select() -> None:
    """Regression: top-right sidebar text at (1660, 92) / (1701, 251) must never hijack clicks."""
    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr)

    # 1) Splash screen: overlay log "点击「点击开始」" sits above real "点击开始" (960, 872)
    ocr.current_lines = [
        ("普通竞技场", 1660, 92),
        ("点击「点击开始」", 1701, 251),
        ("健康游戏忠告", 960, 620),
        ("点击开始", 960, 872),
    ]
    p_splash = perceiver.inspect_frame(blank_frame, target_mode="normal")
    assert p_splash.screen == "loading"
    assert p_splash.action_point == (960, 872)

    # 2) Post-click loading screen: only overlay still says "点击「点击开始」" — must NOT click sidebar!
    ocr.current_lines = [
        ("普通竞技场", 1660, 92),
        ("点击「点击开始」", 1703, 254),
        ("健康游戏忠告", 960, 620),
    ]
    p_loading = perceiver.inspect_frame(blank_frame, target_mode="normal")
    assert p_loading.screen == "loading"
    assert p_loading.action_point is None

    # 3) Main Menu: sidebar header "普通竞技场" (1660, 92) & log "点击「竞技模式」" (1700, 260) sit above real (960, 482)
    ocr.current_lines = [
        ("普通竞技场", 1660, 92),
        ("点击「竞技模式」", 1700, 260),
        ("传统对战", 960, 330),
        ("酒馆战棋", 960, 407),
        ("竞技模式", 960, 482),
    ]
    p_menu = perceiver.inspect_frame(blank_frame, target_mode="normal")
    assert p_menu.screen == "main_menu"
    assert p_menu.action_point == (960, 482)

    # 4) Mode select: sidebar "普通竞技场" (1660, 92) must not hijack real button (680, 520)
    ocr.current_lines = [
        ("普通竞技场", 1660, 92),
        ("普通竞技场", 680, 520),
        ("地下竞技场", 1180, 520),
    ]
    p_mode = perceiver.inspect_frame(blank_frame, target_mode="normal")
    assert p_mode.screen == "mode_select"
    assert p_mode.action_point == (680, 520)

    # 5) Own overlay sidebar header ("HPC") + "等待手动入场" / "通票入场" must NOT false-trigger ticket_entry!
    ocr.current_lines = [
        ("HPC", 1660, 42),
        ("等待手动入场", 1690, 155),
        ("正在检查旅店通票与金币入场", 1700, 195),
        ("选择英雄", 845, 135),
        ("牧师", 518, 520),
        ("法师", 845, 520),
        ("战士", 1172, 520),
    ]
    p_hero = perceiver.inspect_frame(blank_frame, target_mode="normal")
    assert p_hero.screen == "hero_pick"
    assert len(p_hero.candidates) == 3


def test_windows_draft_overlay_ttl_survives_ocr_pass_and_expires_on_stall(monkeypatch: Any) -> None:
    """Windows DRAFT_OVERLAY_TTL survives a 6.5s OCR pass without flickering, and still expires after 10s stall."""
    import sys as _sys
    import threading
    from types import SimpleNamespace
    from hpc_operator.actuator import arena_runner as ar_mod
    from engine import arena as engine_arena

    if _sys.platform == "win32":
        assert ar_mod.DRAFT_OVERLAY_TTL >= 8.0

    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(ar_mod, "time", SimpleNamespace(time=ar_mod.time.time, monotonic=lambda: clock.now))

    runner = ArenaAutomationRunner(
        ArenaRunConfig(arena_mode="normal", draft_source="hsbox", auto_battle=False, advising_only=False)
    )
    runner._set_stage("card_pick", "识别到卡牌三选一")
    runner._note_draft_phase("CARD_PICK")
    monkeypatch.setattr(engine_arena, "_ARENA_RUNNER", runner)
    monkeypatch.setattr(engine_arena, "_ARENA_THREAD", threading.current_thread())
    monkeypatch.setattr(engine_arena, "_ARENA_STARTING", False)

    if _sys.platform == "win32":
        clock.now += 6.5
        assert engine_arena.arena_brief_snapshot()["draft_overlay"] == {"phase": "CARD_PICK", "cards": []}

    clock.now += 10.0
    assert engine_arena.arena_brief_snapshot()["draft_overlay"] is None


def test_arena_rewards_multi_step_chest_open_then_auto_gold_buy_next_run(tmp_path: Path) -> None:
    """End-to-end: chest open -> unlabeled reward parcels -> revealed 55 Gold + Done -> 0 tickets -> 150G buy -> next Hero Pick."""
    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr)
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "rewards_loop_cache.json")
    feed.load_from_payload(_sample_hsreplay_payload())

    screens = [
        # 1) Arena run ended -> Reward chest prompt
        [("最终奖励", 960, 180), ("打开宝箱", 960, 560)],
        # 2) Chest popped open into glowing unlabeled reward boxes (no text yet!)
        [],
        # 3) Parcel clicked -> reveals 55 Gold + Card Pack + Done button (must NOT misclassify 55 Gold as ticket shop!)
        [("55金币", 720, 440), ("1个卡牌包", 1200, 440), ("完成", 960, 860)],
        # 4) Back to Normal Arena lobby with 0 tickets -> click 获取更多
        [("普通竞技场", 760, 120), ("最佳奖励", 760, 260), ("0张通票", 1500, 520), ("获取更多", 1500, 720)],
        # 5) Ticket shop modal -> select 150 Gold (Runestone 12 must be avoided!)
        [("炉石传说：旅店通票", 960, 200), ("1张通票", 780, 460), ("150金币", 800, 760), ("12符文石", 1180, 760), ("购买", 960, 880)],
        # 6) Confirm 150 Gold purchase
        [("炉石传说：旅店通票", 960, 200), ("1张通票", 780, 460), ("150金币", 800, 760), ("购买", 960, 880)],
        # 7) Purchase complete toast -> click 确定
        [("购买完成", 960, 360), ("1张旅店通票", 960, 480), ("确定", 960, 780)],
        # 8) Shop still open behind toast -> close shop via neutral backdrop
        [("炉石传说：旅店通票", 960, 200), ("1张通票", 780, 460), ("2张通票", 1120, 460)],
        # 9) Back to Normal Arena lobby with 1 ticket -> click 入场
        [("普通竞技场", 760, 120), ("1张通票", 1500, 520), ("入场", 1485, 865)],
        # 10) Entered next run's Hero Pick!
        [("选择英雄", 845, 135), ("牧师", 518, 520), ("法师", 845, 520), ("战士", 1172, 520)],
    ]
    step_idx = {"i": 0}
    clicks: list[tuple[int, int]] = []

    def _capture() -> tuple[Any, None]:
        idx = min(step_idx["i"], len(screens) - 1)
        ocr.current_lines = screens[idx]
        return blank_frame, None

    runner_holder: dict[str, ArenaAutomationRunner] = {}

    def _click(x: int, y: int) -> bool:
        clicks.append((x, y))
        step_idx["i"] += 1
        # Stop once next run's Hero Pick is clicked!
        if step_idx["i"] >= len(screens):
            runner_holder["r"].request_stop("next_run_started")
        return True

    cfg = ArenaRunConfig(
        arena_mode="normal",
        draft_source="hsbox",
        auto_battle=True,
        auto_new_ticket=True,
        auto_buy_ticket_gold=True,
        combat_strategy="hsbox",
        advising_only=False,
        stability_frames=1,
        poll_interval_sec=0.0,
    )
    runner = ArenaAutomationRunner(
        cfg,
        feed=feed,
        perceiver=perceiver,
        capture_fn=_capture,
        click_fn=_click,
        sleep_fn=lambda _s: None,
    )
    runner_holder["r"] = runner
    snap = runner.run()

    assert snap["stopped_reason"] == "next_run_started"
    # Verify exact sequence:
    # 0: chest center (960, 540)
    # 1: first parcel sweep (960, 315) — skips redundant (960, 540) right after chest open
    # 2: Done button (960, 860)
    # 3: 获取更多 (1500, 720)
    # 4: 150金币 (800, 760) — never clicked 12符文石 (1180, 760)!
    # 5: 购买 (960, 880)
    # 6: 确定 (960, 780)
    # 7: close shop (220, 420)
    # 8: 入场 (1485, 865)
    # 9: Hero pick slot in next run!
    assert clicks[0] == (960, 540)
    assert clicks[1] == (960, 315)
    assert clicks[2] == (960, 860)
    assert clicks[3] == (1500, 720)
    assert clicks[4] == (800, 760)
    assert clicks[5] == (960, 880)
    assert clicks[6] == (960, 780)
    assert clicks[7] == (220, 420)
    assert clicks[8] == (1485, 865)
    assert all(pt != (1180, 760) for pt in clicks)
    assert len(clicks) == 10


def test_ready_up_deck_never_misclassified_as_ticket_entry_even_with_ticket_and_gold_text() -> None:
    """Regression: already drafted Ready-Up screen with prize/ticket text must classify as ready_up, NOT ticket_entry."""
    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr)

    # Ready-Up screen that also displays "最佳奖励 / 1张通票 / 获取更多 / 5胜或2负" in UI/prize preview
    ocr.current_lines = [
        ("做好准备", 1050, 210),
        ("当前奖励等级：", 780, 360),
        ("最佳奖励", 780, 410),
        ("1张通票", 1473, 504),
        ("获取更多", 1480, 560),
        ("查看套牌", 1500, 610),
        ("胜场：", 780, 620),
        ("失败：", 780, 740),
        ("5胜或2负", 780, 820),
        ("开始", 1480, 820),
    ]
    perc = perceiver.inspect_frame(
        blank_frame,
        target_mode="normal",
        drafted_count=30,
        draft_mode_log="ACTIVE_DRAFT_DECK",
    )
    assert perc.screen == "ready_up"
    assert perc.draft_phase == "READY_UP"
    assert perc.action_point == (1480, 820)


def test_api_arena_stop_idempotent_when_idle() -> None:
    """Calling api_arena_stop('now') when already stopped must return ok=True without false error toast."""
    from engine import arena as engine_arena

    res = engine_arena.api_arena_stop({"mode": "now"})
    assert res["ok"] is True


def test_post_game_bottom_click_to_continue_and_defeat_banner_recognized_in_main_loop(tmp_path: Path) -> None:
    """Regression: CN Hearthstone '点击继续' at y=1030 and '战败' banner must advance in both post-game & main loop."""
    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr)
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "postgame_cache.json")
    feed.load_from_payload(_sample_hsreplay_payload())

    # 1) Bottom-edge "点击继续" at y=1030 (was clipped when y1=1020!)
    ocr.current_lines = [("哥的狂鼠贼坑", 160, 940), ("+47", 1040, 930), ("点击继续", 960, 1030)]
    p1 = perceiver.inspect_frame(blank_frame, target_mode="normal", draft_mode_log="ACTIVE_DRAFT_DECK")
    assert p1.screen == "post_game"
    assert p1.action_point == (960, 650)

    # 2) Defeat banner "战败"
    ocr.current_lines = [("战败", 960, 480)]
    p2 = perceiver.inspect_frame(blank_frame, target_mode="normal", draft_mode_log="ACTIVE_DRAFT_DECK")
    assert p2.screen == "post_game"
    assert p2.action_point == (960, 650)

    # 3) Main loop recovers when stuck on post-game "点击继续" and returns to Ready-Up
    screens = [
        [("点击继续", 960, 1030)],
        [("做好准备", 1050, 210), ("查看套牌", 1500, 560), ("开始", 1480, 820)],
    ]
    idx = {"i": 0}
    clicks: list[tuple[int, int]] = []

    def _capture() -> tuple[Any, None]:
        ocr.current_lines = screens[min(idx["i"], len(screens) - 1)]
        return blank_frame, None

    def _click(x: int, y: int) -> bool:
        clicks.append((x, y))
        idx["i"] += 1
        return True

    runner = ArenaAutomationRunner(
        ArenaRunConfig(arena_mode="normal", draft_source="hsbox", auto_battle=False, advising_only=False, poll_interval_sec=0.0),
        feed=feed,
        perceiver=perceiver,
        capture_fn=_capture,
        click_fn=_click,
        sleep_fn=lambda _s: None,
    )
    snap = runner.run()
    assert clicks == [(960, 650)]
    assert snap["stopped_reason"] == "draft_completed"


def test_inspect_unfinished_power_game_and_arena_mid_match_resume(tmp_path: Path) -> None:
    """Mid-match Arena resume: unfinished GT_ARENA resumes directly when auto_battle=True; GT_RANKED & draft-only still abort."""
    from hpc_operator.perception.arena_log import arena_power_updates, inspect_unfinished_power_game

    session_dir = tmp_path / "Hearthstone_2026_12_22_15_00_00"
    session_dir.mkdir(parents=True)
    power_log = session_dir / "Power.log"

    # 1) Completed game -> None
    power_log.write_text(
        "D 15:00:01.0000000 GameState.DebugPrintPower() - CREATE_GAME\n"
        "D 15:00:01.0100000 GameState.DebugPrintPower() -     GameEntity EntityID=1\n"
        "D 15:00:01.0200000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STATE value=RUNNING\n"
        "D 15:00:01.0300000 GameState.DebugPrintGame() - GameType=GT_ARENA\n"
        "D 15:05:00.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STATE value=COMPLETE\n",
        encoding="utf-8",
    )
    assert inspect_unfinished_power_game(str(tmp_path)) is None

    # 2) Completed GT_RANKED followed by unfinished GT_ARENA -> exact offset + arena_power_updates replays it
    game1 = (
        "D 15:00:01.0000000 GameState.DebugPrintPower() - CREATE_GAME\n"
        "D 15:00:01.0100000 GameState.DebugPrintPower() -     GameEntity EntityID=1\n"
        "D 15:00:01.0200000 GameState.DebugPrintGame() - GameType=GT_RANKED\n"
        "D 15:05:00.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STATE value=COMPLETE\n"
    )
    game2 = (
        "D 15:10:01.0000000 GameState.DebugPrintPower() - CREATE_GAME\n"
        "D 15:10:01.0100000 GameState.DebugPrintPower() -     GameEntity EntityID=1\n"
        "D 15:10:01.0200000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STATE value=RUNNING\n"
        "D 15:10:01.0300000 GameState.DebugPrintGame() - GameType=GT_ARENA\n"
    )
    power_log.write_bytes((game1 + game2).encode("utf-8"))
    info = inspect_unfinished_power_game(str(tmp_path))
    assert info is not None
    assert info["is_arena"] is True
    assert info["game_type"] == "GT_ARENA"
    assert info["create_offset"] == len(game1.encode("utf-8"))

    updates = arena_power_updates(str(tmp_path), info["path"], info["create_offset"])
    first_batch = next(updates)
    assert first_batch is not None
    assert len(first_batch.message_list) >= 2

    # 3) ArenaAutomationRunner with auto_battle=True resumes unfinished GT_ARENA directly (no unowned_game abort)
    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr)
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "resume_cache.json")
    feed.load_from_payload(_sample_hsreplay_payload())
    battle_calls = 0

    def _fake_battle() -> bool:
        nonlocal battle_calls
        battle_calls += 1
        runner.request_stop_after_game()
        return True

    runner = ArenaAutomationRunner(
        ArenaRunConfig(
            arena_mode="normal",
            draft_source="hsbox",
            auto_battle=True,
            advising_only=False,
            log_root=str(tmp_path),
            poll_interval_sec=0.0,
        ),
        feed=feed,
        perceiver=perceiver,
        capture_fn=lambda: (blank_frame, None),
        click_fn=lambda _x, _y: True,
        battle_runner_fn=_fake_battle,
        sleep_fn=lambda _s: None,
    )
    snap = runner.run()
    assert battle_calls == 1
    assert snap["matches_played"] == 1
    assert snap["matches_won"] == 1
    assert snap["stopped_reason"] == "stop_after_game"

    # 4) Draft-only (auto_battle=False) must still refuse unfinished GT_ARENA
    draft_only_runner = ArenaAutomationRunner(
        ArenaRunConfig(
            arena_mode="normal",
            draft_source="hsbox",
            auto_battle=False,
            advising_only=False,
            log_root=str(tmp_path),
            poll_interval_sec=0.0,
        ),
        feed=feed,
        perceiver=perceiver,
        capture_fn=lambda: (blank_frame, None),
        click_fn=lambda _x, _y: True,
        sleep_fn=lambda _s: None,
    )
    snap_draft_only = draft_only_runner.run()
    assert snap_draft_only["stopped_reason"] == "unowned_game"

    # 5) Unfinished GT_RANKED must still be refused even when auto_battle=True
    power_log.write_text(
        "D 15:20:01.0000000 GameState.DebugPrintPower() - CREATE_GAME\n"
        "D 15:20:01.0100000 GameState.DebugPrintPower() -     GameEntity EntityID=1\n"
        "D 15:20:01.0200000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STATE value=RUNNING\n"
        "D 15:20:01.0300000 GameState.DebugPrintGame() - GameType=GT_RANKED\n",
        encoding="utf-8",
    )
    ranked_info = inspect_unfinished_power_game(str(tmp_path))
    assert ranked_info is not None and ranked_info["is_arena"] is False
    ranked_runner = ArenaAutomationRunner(
        ArenaRunConfig(
            arena_mode="normal",
            draft_source="hsbox",
            auto_battle=True,
            advising_only=False,
            log_root=str(tmp_path),
            poll_interval_sec=0.0,
        ),
        feed=feed,
        perceiver=perceiver,
        capture_fn=lambda: (blank_frame, None),
        click_fn=lambda _x, _y: True,
        battle_runner_fn=lambda: True,
        sleep_fn=lambda _s: None,
    )
    snap_ranked = ranked_runner.run()
    assert snap_ranked["stopped_reason"] == "unowned_game"


def test_box_queue_gate_and_arena_box_crash_circuit_breaker(tmp_path: Path, monkeypatch) -> None:
    """Debounced HSBox circuit-breaker tolerates transient hiccups/packet loss and blocks on sustained crashes."""
    import sys

    from hpc_operator.perception import config as cfg_mod
    from hpc_strategies.hsbox.box_api import health

    monkeypatch.setattr(sys, "platform", "win32")
    now = [100.0]

    def _fake_sleep(sec: float, stop_event=None) -> bool:
        now[0] += max(0.5, float(sec))
        return not (stop_event is not None and stop_event.is_set())

    monkeypatch.setattr(health.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(health, "_sleep_interruptible", _fake_sleep)
    health.reset_box_fault_tracker()

    # 1) Mid-match debounce: transient missing (<10s) or hung (<30s) must NOT trip
    monkeypatch.setattr(health, "box_health", lambda force=False: "missing")
    assert health.box_runtime_fault_error() == ""
    now[0] += 8.0
    assert health.box_runtime_fault_error() == ""
    monkeypatch.setattr(health, "box_health", lambda force=False: "running")
    assert health.box_runtime_fault_error() == ""

    # Sustained missing (>=10s) trips
    monkeypatch.setattr(health, "box_health", lambda force=False: "missing")
    assert health.box_runtime_fault_error() == ""
    now[0] += 10.5
    assert "未运行" in health.box_runtime_fault_error()

    # Transient hung (20s < 30s) does NOT trip; sustained hung (>=30s) trips
    health.reset_box_fault_tracker()
    monkeypatch.setattr(health, "box_health", lambda force=False: "hung")
    assert health.box_runtime_fault_error() == ""
    now[0] += 20.0
    assert health.box_runtime_fault_error() == ""
    now[0] += 11.0
    assert "无响应" in health.box_runtime_fault_error()
    health.reset_box_fault_tracker()

    # 2) Pre-queue gate: transient CDP packet loss recovers cleanly within 45s grace window
    monkeypatch.setattr(health, "box_health", lambda force=False: "running")
    monkeypatch.setattr(cfg_mod, "box_dom_settings", lambda: {"enabled": True, "port": 9222, "dom_only": True})
    cdp_attempts = iter([False, False, False, True])
    monkeypatch.setattr(health, "_probe_cdp_ready", lambda port, timeout=2.0: next(cdp_attempts, True))
    assert health.box_queue_gate_error(force=True, cdp_grace_sec=45.0) == ""

    # Sustained CDP 9222 failure past 45s grace window blocks queueing
    monkeypatch.setattr(health, "_probe_cdp_ready", lambda port, timeout=2.0: False)
    assert "9222" in health.box_queue_gate_error(force=True, cdp_grace_sec=45.0)

    # OCR mode (DOM disabled) passes when box_health == "running" even without CDP
    monkeypatch.setattr(cfg_mod, "box_dom_settings", lambda: {"enabled": False, "port": 9222, "dom_only": False})
    monkeypatch.setattr(health, "_probe_cdp_ready", lambda port, timeout=1.5: False)
    assert health.box_queue_gate_error(force=True) == ""

    # 3) Arena Ready-Up must abort with box_unavailable and zero Start clicks when box guard trips
    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    ocr.current_lines = [("做好准备", 1050, 210), ("查看套牌", 1500, 560), ("开始", 1480, 820)]
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr)
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "box_guard_cache.json")
    feed.load_from_payload(_sample_hsreplay_payload())
    clicks: list[tuple[int, int]] = []

    runner = ArenaAutomationRunner(
        ArenaRunConfig(
            arena_mode="normal",
            draft_source="hsbox",
            auto_battle=True,
            advising_only=False,
            combat_strategy="hsbox",
            poll_interval_sec=0.0,
        ),
        feed=feed,
        perceiver=perceiver,
        capture_fn=lambda: (blank_frame, None),
        click_fn=lambda x, y: (clicks.append((x, y)), True)[1],
        sleep_fn=lambda _s: None,
    )
    monkeypatch.setattr(runner, "_box_unavailable_reason", lambda *, before_queue=False: "炉石盒子未运行，请手动打开盒子后再开始。")
    snap = runner.run()
    assert clicks == []
    assert snap["stopped_reason"] == "box_unavailable"


def test_ladder_fsm_box_crash_circuit_breaker_blocks_queue_and_post_game_start(monkeypatch) -> None:
    """Ladder FSM must abort on sustained HSBox crash and never click match_opponent or post-game Start."""
    import sys

    from hpc_operator.actuator import fsm_action
    from hpc_strategies.hsbox.box_api import health

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(fsm_action, "effective_uses_box_ai", lambda: True)
    monkeypatch.setattr(fsm_action, "quitting_flag", False)
    monkeypatch.setattr(fsm_action, "stop_after_current_game", False)
    monkeypatch.setattr(fsm_action, "box_stop_reason", "")
    monkeypatch.setattr(fsm_action, "game_count", 1)
    monkeypatch.setattr(fsm_action, "_sleep_interruptible", lambda _s: None)
    monkeypatch.setattr(fsm_action, "_note_memory_at_game_end", lambda: None)
    monkeypatch.setattr(fsm_action, "print_out", lambda: None)
    monkeypatch.setattr(health, "box_queue_gate_error", lambda **_: "炉石盒子未运行，请手动打开盒子后再开始。")
    monkeypatch.setattr(health, "box_runtime_fault_error", lambda **_: "")
    monkeypatch.setattr(health, "try_recover_box_runtime", lambda *a, **kw: (False, "unavailable"))

    called = {"match": 0, "post_start": 0}
    monkeypatch.setattr(
        fsm_action.click,
        "run_hearthstone_action",
        lambda fn, *a, **kw: called.__setitem__(
            "post_start" if fn is fsm_action.click_post_game_start else "match",
            called["post_start" if fn is fsm_action.click_post_game_start else "match"] + 1,
        ),
    )

    # 1) ChoosingHeroAction must SystemExit before clicking match_opponent
    fsm_action.shutdown_event.clear()
    try:
        try:
            fsm_action.ChoosingHeroAction()
            raise AssertionError("ChoosingHeroAction should have exited on crashed HSBox")
        except SystemExit:
            pass
        assert called["match"] == 0
        assert "未运行" in fsm_action.box_stop_reason
        assert fsm_action.quitting_flag is True
        assert fsm_action.stop_after_current_game is True

        # 2) QuittingBattle must SystemExit before clicking post-game Start when box_queue_gate_error trips
        fsm_action.quitting_flag = False
        fsm_action.stop_after_current_game = False
        fsm_action.box_stop_reason = ""
        fsm_action.shutdown_event.clear()
        monkeypatch.setattr(fsm_action.get_screen, "get_state", lambda: fsm_action.FSM_QUITTING_BATTLE)
        monkeypatch.setattr(fsm_action, "start_button_present", lambda: True)
        try:
            fsm_action.QuittingBattle()
            raise AssertionError("QuittingBattle should have exited before clicking Start on dead HSBox")
        except SystemExit:
            pass
        assert called["post_start"] == 0
        assert "未运行" in fsm_action.box_stop_reason
        assert fsm_action.quitting_flag is True
    finally:
        fsm_action.shutdown_event.clear()


def test_arena_rewards_with_revealed_tavern_ticket_opens_top_chest_and_done(tmp_path: Path) -> None:
    """Regression: revealed '旅店通票 x1' during IN_REWARDS must stay in rewards, click top chest (960,315), then Done (960,540)."""
    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr)
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "reward_ticket_cache.json")
    feed.load_from_payload(_sample_hsreplay_payload())

    # 1) Live repro: HSBox left widget + revealed "旅店通票 x1" + unopened top blue box while Arena.log is IN_REWARDS
    ocr.current_lines = [
        ("切换外置", 220, 420),
        ("地上竞技场模式环境", 210, 460),
        ("21.1%", 240, 520),
        ("旅店通票", 1300, 660),
        ("x1", 1300, 740),
    ]
    p1 = perceiver.inspect_frame(blank_frame, target_mode="normal", draft_mode_log="IN_REWARDS")
    assert p1.screen == "rewards", f"Expected rewards during IN_REWARDS, got {p1.screen}"
    assert (p1.extra or {}).get("reward_action") == "open_boxes"

    # 2) Center Done button at (960, 540) must be recognized as click_done (was previously clipped by y>=640!)
    ocr.current_lines = [("旅店通票", 1300, 660), ("x1", 1300, 740), ("完成", 960, 540)]
    p2 = perceiver.inspect_frame(blank_frame, target_mode="normal", draft_mode_log="IN_REWARDS", in_rewards_flow=True)
    assert p2.screen == "rewards"
    assert (p2.extra or {}).get("reward_action") == "click_done"
    assert p2.action_point == (960, 540)

    # 3) End-to-end reward claiming: clicks chest -> top-center blue box (960,315) -> Done (960,540) -> exits to next run
    session_dir = tmp_path / "Hearthstone_2026_12_22_15_50_00"
    session_dir.mkdir(parents=True)
    arena_log = session_dir / "Arena.log"
    arena_log.write_text("D 15:50:01.0000000 SetDraftMode - IN_REWARDS\n", encoding="utf-8")

    stage = {"step": 0}
    clicks: list[tuple[int, int]] = []

    def _capture() -> tuple[Any, None]:
        if stage["step"] < 3:
            ocr.current_lines = [("旅店通票", 1300, 660), ("x1", 1300, 740)]
        elif stage["step"] == 3:
            ocr.current_lines = [("旅店通票", 1300, 660), ("x1", 1300, 740), ("完成", 960, 540)]
        else:
            ocr.current_lines = [("普通竞技场", 720, 420), ("地下竞技场", 1200, 420)]
        return blank_frame, None

    def _click(x: int, y: int) -> bool:
        clicks.append((x, y))
        stage["step"] += 1
        if stage["step"] == 4:
            with arena_log.open("a", encoding="utf-8") as fh:
                fh.write("D 15:50:20.0000000 SetDraftMode - NO_ACTIVE_DRAFT\n")
        return True

    runner = ArenaAutomationRunner(
        ArenaRunConfig(
            arena_mode="normal",
            draft_source="hsreplay",
            auto_battle=False,
            auto_new_ticket=False,
            advising_only=False,
            log_root=str(tmp_path),
            poll_interval_sec=0.0,
        ),
        feed=feed,
        perceiver=perceiver,
        capture_fn=_capture,
        click_fn=_click,
        sleep_fn=lambda _s: None,
    )
    snap = runner.run()
    assert (960, 315) in clicks, f"Top-center reward chest (960,315) was not clicked! clicks={clicks}"
    assert clicks[-1] == (960, 540)
    assert snap["stopped_reason"] == "run_rewards_claimed"


def test_hsbox_arena_draft_strategy_reads_hero_card_legendary_and_fold_dom(tmp_path: Path) -> None:
    """HsBoxArenaDraftStrategy uses NetEase HSBox DOM hero winrates, card scores, legendary tiers, and fold discard%."""
    from hpc_strategies.arena import HsBoxArenaDomClient, HsBoxArenaDraftStrategy

    class _FakeHsBoxDomClient(HsBoxArenaDomClient):
        def __init__(self) -> None:
            super().__init__(allow_official_hero_http=False)
            self.hero_payload: dict[str, Any] = {
                "stats": [
                    {"game_type": "GT_ARENA", "hero": "DEATHKNIGHT", "win_cnt_7d": 5600, "game_cnt_7d": 10000, "select_cnt_7d": 1400},
                    {"game_type": "GT_ARENA", "hero": "MAGE", "win_cnt_7d": 5100, "game_cnt_7d": 10000, "select_cnt_7d": 1500},
                    {"game_type": "GT_ARENA", "hero": "ROGUE", "win_cnt_7d": 4700, "game_cnt_7d": 10000, "select_cnt_7d": 1600},
                    {"game_type": "GT_UNDERGROUND_ARENA", "hero": "MAGE", "win_cnt_7d": 5900, "game_cnt_7d": 10000, "select_cnt_7d": 1300},
                    {"game_type": "GT_UNDERGROUND_ARENA", "hero": "DEATHKNIGHT", "win_cnt_7d": 5200, "game_cnt_7d": 10000, "select_cnt_7d": 1400},
                ],
                "domRows": [],
                "filterText": "",
            }
            self.card_payload: dict[str, Any] = {}
            self.ai_rec_payload: Optional[dict[str, Any]] = None

        def read_hero_stats(self, arena_mode):
            gt = "GT_UNDERGROUND_ARENA" if arena_mode == "underground" else "GT_ARENA"
            return self._parse_hero_payload(self.hero_payload, gt)

        def read_card_recommendations(self, candidates, *, is_cut=False):
            return self._parse_card_payload(candidates, self.card_payload)

        def read_ai_draft_recommendation(self):
            return self._parse_ai_draft_payload(self.ai_rec_payload) if self.ai_rec_payload else None

    dom = _FakeHsBoxDomClient()
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "hsbox_draft_cache.json")
    feed.load_from_payload(_sample_hsreplay_payload())
    fallback = PublicArenaDraftStrategy(feed=feed, allow_network=False)
    strat = HsBoxArenaDraftStrategy(dom_client=dom, fallback=fallback)

    # 1) Hero pick: normal mode picks DEATHKNIGHT (56.0%), underground picks MAGE (59.0%)
    hero_cands = (
        DraftCandidate(slot=0, card_id="MAGE", name_zh="法师", hero_class="MAGE"),
        DraftCandidate(slot=1, card_id="DEATHKNIGHT", name_zh="死亡骑士", hero_class="DEATHKNIGHT"),
        DraftCandidate(slot=2, card_id="ROGUE", name_zh="潜行者", hero_class="ROGUE"),
    )
    dec_normal = strat.decide_draft(DraftObservation(phase="HERO_PICK", arena_mode="normal", candidates=hero_cands))
    assert dec_normal.provider_id == "hsbox_dom"
    assert dec_normal.chosen_slot == 1 and dec_normal.chosen_card_id == "DEATHKNIGHT"

    dec_ug = strat.decide_draft(DraftObservation(phase="HERO_PICK", arena_mode="underground", candidates=hero_cands))
    assert dec_ug.provider_id == "hsbox_dom"
    assert dec_ug.chosen_slot == 0 and dec_ug.chosen_card_id == "MAGE"

    # 2) Card pick: HSBox DOM的主播评分 (95 vs 70 vs 60) drives choice over HSReplay
    dom.card_payload = {
        "domCards": [
            {"idx": 0, "title": "寒冰箭", "rawText": "寒冰箭\n主播评分：70分\n点评：稳定直伤", "scoreText": "70分", "txtEls": ["主播评分：70分", "点评：稳定直伤"]},
            {"idx": 1, "title": "火球术", "rawText": "火球术\n主播评分：95分\n点评：优质直伤解场一体", "scoreText": "95分", "txtEls": ["主播评分：95分", "点评：优质直伤解场一体"]},
            {"idx": 2, "title": "奥术智慧", "rawText": "奥术智慧\n主播评分：60分\n点评：过牌偏慢", "scoreText": "60分", "txtEls": ["主播评分：60分", "点评：过牌偏慢"]},
        ],
        "foldCards": [],
        "hsMatches": [],
    }
    card_cands = (
        DraftCandidate(slot=0, card_id="CS2_024", name_zh="寒冰箭", cost=2),
        DraftCandidate(slot=1, card_id="CS2_029", name_zh="火球术", cost=4),
        DraftCandidate(slot=2, card_id="CS2_023", name_zh="奥术智慧", cost=3),
    )
    dec_card = strat.decide_draft(DraftObservation(phase="CARD_PICK", arena_mode="normal", hero_class="MAGE", candidates=card_cands))
    assert dec_card.provider_id == "hsbox_dom"
    assert dec_card.chosen_slot == 1 and dec_card.chosen_card_id == "CS2_029"
    assert "95分" in dec_card.reason

    # 3) Legendary Package Pick: T1 beats T2 even when T2 has slightly higher raw score
    dom.card_payload = {
        "domCards": [
            {"idx": 0, "title": "大法师卡雷", "rawText": "大法师卡雷\n卡牌强度：T2\n点评：收益较慢", "scoreText": "T2", "txtEls": ["卡牌强度：T2", "点评：收益较慢"]},
            {"idx": 1, "title": "阿莎曼", "rawText": "阿莎曼\n卡牌强度：T1\n点评：一锤定音", "scoreText": "T1", "txtEls": ["卡牌强度：T1", "点评：一锤定音"]},
            {"idx": 2, "title": "雷弗拉尔", "rawText": "雷弗拉尔\n卡牌强度：T4\n点评：亏节奏", "scoreText": "T4", "txtEls": ["卡牌强度：T4", "点评：亏节奏"]},
        ],
        "foldCards": [],
        "hsMatches": [
            {"slot": 0, "found": True, "card_id": "CATA_458", "name_zh": "大法师卡雷", "score": "80", "arena_strength": "T2", "recommend": "收益较慢", "discard_percentage": 0},
            {"slot": 1, "found": True, "card_id": "EDR_527", "name_zh": "阿莎曼", "score": "90", "arena_strength": "T1", "recommend": "一锤定音", "discard_percentage": 0},
            {"slot": 2, "found": True, "card_id": "EDR_526", "name_zh": "雷弗拉尔", "score": "10", "arena_strength": "T4", "recommend": "亏节奏", "discard_percentage": 0},
        ],
    }
    leg_cands = (
        DraftCandidate(slot=0, card_id="CATA_458", name_zh="大法师卡雷"),
        DraftCandidate(slot=1, card_id="EDR_527", name_zh="阿莎曼"),
        DraftCandidate(slot=2, card_id="EDR_526", name_zh="雷弗拉尔"),
    )
    dec_leg = strat.decide_draft(DraftObservation(phase="LEGENDARY_PACKAGE_PICK", arena_mode="normal", hero_class="ROGUE", candidates=leg_cands))
    assert dec_leg.provider_id == "hsbox_dom"
    assert dec_leg.chosen_slot == 1 and "T1" in dec_leg.reason

    # 4) Redraft Cut (35 cut 5): highest HSBox discard_percentage cuts first
    dom.card_payload = {
        "domCards": [],
        "foldCards": [],
        "hsMatches": [
            {"slot": 0, "found": True, "card_id": "C1", "name_zh": "强牌", "score": "90", "arena_strength": None, "recommend": "", "discard_percentage": 0.02},
            {"slot": 1, "found": True, "card_id": "C2", "name_zh": "废牌", "score": "30", "arena_strength": None, "recommend": "", "discard_percentage": 0.68},
        ],
    }
    cut_cands = (
        DraftCandidate(slot=0, card_id="C1", name_zh="强牌"),
        DraftCandidate(slot=1, card_id="C2", name_zh="废牌"),
    )
    dec_cut = strat.decide_draft(DraftObservation(phase="REDRAFT_CUT", arena_mode="underground", candidates=cut_cands, redraft_cuts_remaining=1))
    assert dec_cut.provider_id == "hsbox_dom"
    assert dec_cut.chosen_slot == 1 and dec_cut.cut_card_ids == ("C2",)

    # 5) On-screen HSBox `选择率` plaques take Priority 1: 70.57% (slot 1) beats T1 27.96% (slot 2) and T4 12.32% (slot 0)
    from hpc_operator.perception.arena_vision import _extract_hsbox_pick_rates

    plaque_lines = [
        ("强度", 0.99, (445, 612)),
        ("选择率", 0.99, (545, 613)),
        ("T4", 0.99, (445, 650)),
        ("12.32%", 0.99, (545, 649)),
        ("强度", 0.99, (726, 613)),
        ("选择率", 0.99, (827, 613)),
        ("70.57%", 0.99, (827, 649)),
        ("强度", 0.99, (1007, 613)),
        ("选择率", 0.99, (1107, 613)),
        ("T1", 0.99, (1006, 650)),
        ("27.96%", 0.99, (1107, 649)),
    ]
    rates = _extract_hsbox_pick_rates(plaque_lines)
    assert rates == {0: 12.32, 1: 70.57, 2: 27.96}

    live_cands = (
        DraftCandidate(slot=0, card_id="VAC_945", name_zh="派对策划者沃娜"),
        DraftCandidate(slot=1, card_id="WW_437", name_zh="列车司机杰里"),
        DraftCandidate(slot=2, card_id="TTN_751", name_zh="永恒之火伊格尼斯"),
    )
    dec_pr = strat.decide_draft(
        DraftObservation(
            phase="LEGENDARY_PACKAGE_PICK",
            arena_mode="normal",
            hero_class="WARLOCK",
            candidates=live_cands,
            metadata={"hsbox_pick_rates": rates},
        )
    )
    assert dec_pr.provider_id == "hsbox_dom"
    assert dec_pr.chosen_slot == 1 and dec_pr.chosen_card_id == "WW_437"
    assert "70.57%" in dec_pr.reason

    # 6) HsBoxArenaDomClient._parse_active_offer_payload extracts exact CardIDs from cropcard/{CardID}.png
    offer = HsBoxArenaDomClient._parse_active_offer_payload(
        {
            "url": "https://hs-web-embed.lushi.163.com/client-jipaiqi/arena",
            "loading": False,
            "cards": [
                {"idx": 0, "cardId": "VAC_945", "nameZh": "派对策划者沃娜", "costTxt": "6", "rawText": "卡牌强度：T4", "scoreText": "T4", "txtEls": ["点评：组合较差"], "hsScore": "50", "hsStrength": "T4", "hsRecommend": "组合较差", "hsDiscard": 0},
                {"idx": 1, "cardId": "WW_437", "nameZh": "列车司机杰里", "costTxt": "7", "rawText": "卡牌强度：暂无", "scoreText": "", "txtEls": ["点评：强力返场"], "hsScore": "80", "hsStrength": None, "hsRecommend": "强力返场", "hsDiscard": 0},
                {"idx": 2, "cardId": "TTN_751", "nameZh": "永恒之火伊格尼斯", "costTxt": "4", "rawText": "卡牌强度：T1", "scoreText": "T1", "txtEls": ["点评：绑定锻造"], "hsScore": "90", "hsStrength": "T1", "hsRecommend": "绑定锻造", "hsDiscard": 0.0685},
            ],
        }
    )
    assert offer is not None and offer.is_legendary is True
    assert [c.card_id for c in offer.cards] == ["VAC_945", "WW_437", "TTN_751"]

    # 7) Dual-verification with left-panel `/client-jipaiqi/ai-recommend` (`选择卡牌` & `舍弃卡牌`):
    p10_cands = (
        DraftCandidate(slot=0, card_id="BE_085", name_zh="召唤仪式"),
        DraftCandidate(slot=1, card_id="CORE_EX1_319", name_zh="烈焰小鬼"),
        DraftCandidate(slot=2, card_id="WORK_021", name_zh="库区守卫"),
    )
    dom.ai_rec_payload = {
        "url": "https://hs-web-embed.lushi.163.com/client-jipaiqi/ai-recommend",
        "actions": [{"title": "打法参考A", "desc": "选择卡牌", "cards": [{"cardId": "BE_085", "nameZh": "召唤仪式"}]}],
    }
    # 7a) Both AI and highest pick-rate agree -> dual-confirmed
    dec_dual = strat.decide_draft(
        DraftObservation(
            phase="CARD_PICK",
            arena_mode="normal",
            hero_class="WARLOCK",
            candidates=p10_cands,
            metadata={"hsbox_pick_rates": {0: 70.17, 1: 22.4, 2: 30.7}},
        )
    )
    assert dec_dual.chosen_slot == 0 and "双重确认" in dec_dual.reason

    # 7b) Pick-rate plaques missing -> left-panel AI takes over as pure CDP second insurance!
    dec_ai_only = strat.decide_draft(
        DraftObservation(phase="CARD_PICK", arena_mode="normal", hero_class="WARLOCK", candidates=p10_cands)
    )
    assert dec_ai_only.provider_id == "hsbox_dom"
    assert dec_ai_only.chosen_slot == 0 and "左侧 AI 推荐" in dec_ai_only.reason

    # 7c) Close pick-rate tie (<= 8% gap): AI breaks tie in favor of slot 0
    dec_tie = strat.decide_draft(
        DraftObservation(
            phase="CARD_PICK",
            arena_mode="normal",
            hero_class="WARLOCK",
            candidates=p10_cands,
            metadata={"hsbox_pick_rates": {0: 44.0, 1: 49.0, 2: 20.0}},
        )
    )
    assert dec_tie.chosen_slot == 0 and "双保险" in dec_tie.reason

    # 7d) Stale AI card (not in current candidates) is safely ignored
    dom.ai_rec_payload = {
        "url": "https://hs-web-embed.lushi.163.com/client-jipaiqi/ai-recommend",
        "actions": [{"title": "打法参考A", "desc": "选择卡牌", "cards": [{"cardId": "OLD_999", "nameZh": "上一抓旧牌"}]}],
    }
    dec_stale = strat.decide_draft(
        DraftObservation(
            phase="CARD_PICK",
            arena_mode="normal",
            hero_class="WARLOCK",
            candidates=p10_cands,
            metadata={"hsbox_pick_rates": {0: 20.0, 1: 60.0, 2: 30.0}},
        )
    )
    assert dec_stale.chosen_slot == 1

    # 7e) Left-panel AI `舍弃卡牌` drives REDRAFT_CUT first
    dom.ai_rec_payload = {
        "url": "https://hs-web-embed.lushi.163.com/client-jipaiqi/ai-recommend",
        "actions": [{"title": "打法参考A", "desc": "舍弃卡牌", "cards": [{"cardId": "C1", "nameZh": "强牌"}]}],
    }
    dec_ai_cut = strat.decide_draft(
        DraftObservation(phase="REDRAFT_CUT", arena_mode="underground", candidates=cut_cands, redraft_cuts_remaining=1)
    )
    assert dec_ai_cut.chosen_slot == 0 and "左侧AI舍弃推荐" in dec_ai_cut.reason


def test_hsbox_dom_fast_path_skips_full_ocr_and_keeps_plaques_steady(tmp_path: Path) -> None:
    """Windows HSBox DOM mid-draft fast-path: skips full-frame OCR via narrow pick-rate strip,
    confirms Frame 2 in pure DOM without a 2nd OCR, keeps top plaques visible across card flips,
    clears cleanly after Pick 30, and falls back to full OCR if pick-rate plaques disappear."""
    from hpc_strategies.arena.hsbox_draft import (
        HsBoxActiveOffer,
        HsBoxAiDraftRec,
        HsBoxArenaDomClient,
        HsBoxArenaDraftStrategy,
        HsBoxCardRec,
    )

    class _MockDom(HsBoxArenaDomClient):
        def __init__(self) -> None:
            super().__init__()
            self.offer_idx = 0
            self.offers = [
                HsBoxActiveOffer(
                    cards=(
                        HsBoxCardRec(card_id="C_A", name_zh="甲卡", score=55.0, from_dom_panel=True),
                        HsBoxCardRec(card_id="C_B", name_zh="乙卡", score=65.0, from_dom_panel=True),
                        HsBoxCardRec(card_id="C_C", name_zh="丙卡", score=70.0, from_dom_panel=True),
                    ),
                    is_legendary=False,
                ),
                HsBoxActiveOffer(
                    cards=(
                        HsBoxCardRec(card_id="C_D", name_zh="丁卡", score=60.0, from_dom_panel=True),
                        HsBoxCardRec(card_id="C_E", name_zh="戊卡", score=80.0, from_dom_panel=True),
                        HsBoxCardRec(card_id="C_F", name_zh="己卡", score=50.0, from_dom_panel=True),
                    ),
                    is_legendary=False,
                ),
            ]

        def read_active_offer(self) -> Optional[HsBoxActiveOffer]:
            return self.offers[self.offer_idx]

        def read_card_recommendations(self, candidates: tuple[DraftCandidate, ...], *, is_cut: bool = False) -> dict[int, HsBoxCardRec]:
            offer = self.offers[self.offer_idx]
            return {idx: rec for idx, rec in enumerate(offer.cards)}

        def read_ai_draft_recommendation(self) -> Optional[HsBoxAiDraftRec]:
            if self.offer_idx == 0:
                return HsBoxAiDraftRec(action="choose", cards=(("C_C", "丙卡"),))
            return HsBoxAiDraftRec(action="choose", cards=(("C_E", "戊卡"),))

    class _MockPerceiver:
        def __init__(self) -> None:
            self.fast_calls = 0
            self.full_calls = 0
            self.rates_to_return: dict[int, float] = {0: 21.0, 1: 32.0, 2: 64.5}

        def _is_paddle_ocr(self) -> bool:
            return True

        def extract_hsbox_pick_rates_fast(self, frame_bgr: Any) -> dict[int, float]:
            self.fast_calls += 1
            return dict(self.rates_to_return)

        def inspect_frame(self, frame_bgr: Any, **kwargs: Any) -> ArenaScreenPerception:
            self.full_calls += 1
            return ArenaScreenPerception(screen="unknown")

    class _MockTracker:
        def __init__(self) -> None:
            self.draft_mode = "DRAFTING"
            self.drafted_count = 10
            self.pick_seq = 10

        def sync(self, *args: Any, **kwargs: Any) -> None:
            return None

        def snapshot(self) -> dict[str, Any]:
            return {
                "hero_class": "WARLOCK",
                "draft_mode": self.draft_mode,
                "drafted_count": self.drafted_count,
                "drafted_cards": ["C_X"] * self.drafted_count,
                "wins": 0,
                "losses": 0,
                "pick_seq": self.pick_seq,
            }

        def record_optimistic_pick(self, *args: Any, **kwargs: Any) -> None:
            self.drafted_count += 1
            self.pick_seq += 1

    dom = _MockDom()
    strat = HsBoxArenaDraftStrategy(dom_client=dom)
    perc_mock = _MockPerceiver()
    tracker = _MockTracker()
    runner = ArenaAutomationRunner(
        ArenaRunConfig(arena_mode="normal", draft_source="hsbox", auto_battle=False, stability_frames=2),
        strategy=strat,
        perceiver=perc_mock,  # type: ignore[arg-type]
        log_tracker=tracker,  # type: ignore[arg-type]
        capture_fn=lambda: (np.zeros((1080, 1920, 3), dtype=np.uint8), None),
        click_fn=lambda x, y: True,
        sleep_fn=lambda _s: None,
    )
    runner._set_stage("card_pick", "选牌中")
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    snap = tracker.snapshot()

    # Frame 1: fast-path runs narrow strip ONCE (0 full-frame OCRs!)
    p1 = runner._try_hsbox_dom_card_pick_fast_path(frame, snap, hero_pending=False, awaiting_manual_entry=False)
    assert p1 is not None and p1.screen == "card_pick" and p1.extra.get("hsbox_fast_path") is True
    assert perc_mock.fast_calls == 1 and perc_mock.full_calls == 0
    dec1 = runner._evaluate_candidates("CARD_PICK", p1.candidates, snap, extra=p1.extra)
    assert dec1.chosen_slot == 2 and "双重确认" in dec1.reason
    sig1 = ("CARD_PICK", tuple(c.card_id for c in p1.candidates))
    assert runner._confirm_candidate_stability(sig1) is False

    # Frame 2: same 3 cards in DOM -> ZERO additional OCR calls!
    p2 = runner._try_hsbox_dom_card_pick_fast_path(frame, snap, hero_pending=False, awaiting_manual_entry=False)
    assert p2 is not None and perc_mock.fast_calls == 1 and perc_mock.full_calls == 0
    assert runner._confirm_candidate_stability(sig1) is True

    # Transition: Arena.log pick_seq advances early on step 0, DOM flips on step 2 -> plaques STAY visible (no blink!)
    step_ctr = {"n": 0}

    def _step_sleep(_sec: float) -> None:
        step_ctr["n"] += 1
        if step_ctr["n"] == 1:
            tracker.pick_seq = 11
            tracker.drafted_count = 11
        elif step_ctr["n"] == 2:
            dom.offer_idx = 1

    runner._raw_sleep_fn = _step_sleep
    runner._wait_for_pick_advance(
        prev_pick_seq=10,
        prev_sig=sig1,
        chosen_cand=p1.candidates[2],
        is_hero=False,
    )
    assert dom.offer_idx == 1
    assert runner.snapshot()["draft_visible"] is True

    # Safety gate: if pick-rate plaques disappear (e.g. Esc menu), fast-path returns None -> full safety OCR runs
    runner._reset_stability()
    perc_mock.rates_to_return = {}
    p_blocked = runner._try_hsbox_dom_card_pick_fast_path(frame, tracker.snapshot(), hero_pending=False, awaiting_manual_entry=False)
    assert p_blocked is None

    # Pick 30 completion clears top plaques cleanly (sidebar kept for Ready-Up transition)
    tracker.drafted_count = 30
    tracker.draft_mode = "ACTIVE_DRAFT_DECK"
    tracker.pick_seq = 30
    runner._raw_sleep_fn = lambda _s: None
    runner._wait_for_pick_advance(
        prev_pick_seq=29,
        prev_sig=("CARD_PICK", ("C_D", "C_E", "C_F")),
        chosen_cand=p1.candidates[0],
        is_hero=False,
    )
    assert runner.snapshot()["draft_visible"] is False


def _sample_firestone_payloads(*, wr_shift: float = 2.5) -> tuple[dict, dict, dict]:
    """Build synthetic Firestone classes / cards / draft payloads matching live schema with a controlled WR shift."""
    classes_payload = {
        "lastUpdated": "2026-12-23T08:00:00Z",
        "stats": [
            {"playerClass": "mage", "totalGames": 25000, "totalsWins": int(25000 * (0.54 + wr_shift / 100.0))},
            {"playerClass": "warrior", "totalGames": 22000, "totalsWins": int(22000 * (0.50 + wr_shift / 100.0))},
            {"playerClass": "priest", "totalGames": 18000, "totalsWins": int(18000 * (0.46 + wr_shift / 100.0))},
        ],
    }
    cards_by_class = {
        "MAGE": {
            "lastUpdated": "2026-12-23T08:00:00Z",
            "stats": [
                {
                    "cardId": "CS2_029",
                    "stats": {
                        "drawn": 4000,
                        "drawnThenWin": int(4000 * ((56.0 + wr_shift) / 100.0)),
                        "decksWithCard": 6000,
                        "decksWithCardThenWin": int(6000 * ((55.0 + wr_shift) / 100.0)),
                        "decksWithCardOutsideBucket": 3200,
                        "decksWithCardOutsideBucketThenWin": int(3200 * ((56.2 + wr_shift) / 100.0)),
                    },
                },
                {
                    "cardId": "CS2_231",
                    "stats": {
                        "drawn": 3500,
                        "drawnThenWin": int(3500 * ((44.0 + wr_shift) / 100.0)),
                        "decksWithCard": 5000,
                        "decksWithCardThenWin": int(5000 * ((44.5 + wr_shift) / 100.0)),
                        "decksWithCardOutsideBucket": 3000,
                        "decksWithCardOutsideBucketThenWin": int(3000 * ((43.8 + wr_shift) / 100.0)),
                    },
                },
                {
                    "cardId": "CS2_186",
                    "stats": {
                        "drawn": 3000,
                        "drawnThenWin": int(3000 * ((51.0 + wr_shift) / 100.0)),
                        "decksWithCard": 4500,
                        "decksWithCardThenWin": int(4500 * ((51.0 + wr_shift) / 100.0)),
                        "decksWithCardOutsideBucket": 2800,
                        "decksWithCardOutsideBucketThenWin": int(2800 * ((47.0 + wr_shift) / 100.0)),
                    },
                },
            ],
        }
    }
    draft_by_class = {
        "MAGE": {
            "stats": [
                {
                    "cardId": "CS2_029",
                    "statsByWins": {
                        "0": {"standalone": {"offered": 5000, "picked": 3500}},
                        "3": {"standalone": {"offered": 400, "picked": 320}},
                        "4": {"standalone": {"offered": 300, "picked": 240}},
                        "6": {"standalone": {"offered": 250, "picked": 210}},
                    },
                },
                {
                    "cardId": "CS2_186",
                    "statsByWins": {
                        "0": {"standalone": {"offered": 5000, "picked": 1200}},
                        "3": {"standalone": {"offered": 400, "picked": 60}},
                        "4": {"standalone": {"offered": 300, "picked": 45}},
                        "6": {"standalone": {"offered": 250, "picked": 30}},
                    },
                },
            ]
        }
    }
    return classes_payload, cards_by_class, draft_by_class


def test_firestone_feed_parsing_fallback_and_cache(tmp_path: Path) -> None:
    from hpc_strategies.arena.firestone_feed import FirestoneArenaStatsFeed, parse_firestone_arena_payload

    classes_payload, cards_by_class, draft_by_class = _sample_firestone_payloads(wr_shift=2.5)
    snap = parse_firestone_arena_payload(
        classes_payload=classes_payload,
        cards_by_class=cards_by_class,
        draft_by_class=draft_by_class,
        arena_mode="normal",
        period="last-patch",
        source="network",
    )
    assert snap.data_arena_mode == "normal"
    assert snap.class_tiers["MAGE"].rank == 1
    st = snap.per_class["MAGE"]["CS2_029"]
    assert abs((st.drawn_win_rate or 0.0) - 58.5) < 0.2
    assert st.outside_bucket_win_rate is not None and abs(st.outside_bucket_win_rate - 58.7) < 0.2
    assert st.high_win_pick_rate is not None and st.high_win_pick_rate > 75.0

    # Test period fallback (last-patch 404 -> past-7 succeeds) + disk cache round-trip
    calls: list[str] = []

    def _fake_fetch(url: str) -> bytes:
        calls.append(url)
        if "/last-patch/" in url:
            raise OSError("404 simulated")
        if "/classes/" in url:
            return json.dumps(classes_payload).encode("utf-8")
        if "/cards/" in url and "/mage.gz.json" in url:
            return json.dumps(cards_by_class["MAGE"]).encode("utf-8")
        if "/draft/" in url and "/mage.gz.json" in url:
            return json.dumps(draft_by_class["MAGE"]).encode("utf-8")
        return json.dumps({"stats": []}).encode("utf-8")

    cache_dir = tmp_path / "fs_cache"
    feed = FirestoneArenaStatsFeed(
        cache_dir=cache_dir,
        fetcher=_fake_fetch,
    )
    live = feed.snapshot(arena_mode="normal", allow_network=True)
    assert live is not None
    assert live.source == "network"
    assert any("/past-7/" in u for u in calls)
    assert (cache_dir / "firestone_arena_stats.json").is_file()

    # Reload from compact disk cache with zero network calls
    feed2 = FirestoneArenaStatsFeed(
        cache_dir=cache_dir,
        fetcher=lambda _u: (_ for _ in ()).throw(AssertionError("should use cache")),
    )
    cached = feed2.snapshot(arena_mode="normal", allow_network=False)
    assert cached is not None and cached.source == "cache"
    cached_st = cached.per_class["MAGE"]["CS2_029"]
    assert cached_st.high_win_pick_rate is not None
    assert abs(cached_st.high_win_pick_rate - (st.high_win_pick_rate or 0.0)) < 1e-4


def test_hsreplay_packages_overlay_and_cache(tmp_path: Path) -> None:
    packages_payload = {
        "data": {
            "MAGE": [
                {
                    "package_key_card_id": "EX1_559",  # 大法师安东尼达斯
                    "package_card_ids": ["CS2_029", "CS2_023", "CS2_024"],
                    "win_rate": 58.6,
                    "times_offered": 1200,
                }
            ]
        }
    }
    base_payload = _sample_hsreplay_payload()
    calls = {"n": 0}

    def _fake_fetch(url: str) -> bytes:
        calls["n"] += 1
        if "card_packages" in url:
            return json.dumps(packages_payload).encode("utf-8")
        return json.dumps(base_payload).encode("utf-8")

    cache_file = tmp_path / "hsr_pkg_cache.json"
    feed = HsReplayArenaStatsFeed(
        cache_path=cache_file,
        fetcher=_fake_fetch,
        packages_url="https://example.test/card_packages/free/",
    )
    snap = feed.snapshot(allow_network=True)
    assert snap is not None and calls["n"] == 2
    assert snap.legendary_packages["EX1_559"] == ("CS2_029", "CS2_023", "CS2_024")
    assert snap.lookup_package_win_rate("EX1_559", "MAGE") == pytest.approx(58.6)
    assert cache_file.is_file()

    # Reload from cache without network
    feed2 = HsReplayArenaStatsFeed(cache_path=cache_file)
    snap2 = feed2.snapshot(allow_network=False)
    assert snap2 is not None
    assert snap2.lookup_package_win_rate("EX1_559", "MAGE") == pytest.approx(58.6)


def test_multi_source_fusion_scorer_baseline_shift_mode_weights_and_source_scores(tmp_path: Path) -> None:
    from hpc_operator.actuator.arena_runner import decision_to_dict
    from hpc_strategies.arena.firestone_feed import FirestoneArenaStatsFeed

    classes_payload, cards_by_class, draft_by_class = _sample_firestone_payloads(wr_shift=2.5)
    fs_feed = FirestoneArenaStatsFeed(cache_dir=tmp_path / "fs_cache")
    fs_feed.load_from_payloads(
        arena_mode="normal",
        period="last-patch",
        classes_payload=classes_payload,
        cards_by_class=cards_by_class,
        draft_by_class=draft_by_class,
        source="network",
    )
    fs_feed.load_from_payloads(
        arena_mode="underground",
        period="last-patch",
        classes_payload=classes_payload,
        cards_by_class=cards_by_class,
        draft_by_class=draft_by_class,
        source="network",
    )

    hsr_feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "hsr.json")
    hsr_payload = {
        "selected_params": ["game_type:BGT_UNDERGROUND_ARENA", "time_range:LAST_4_DAYS"],
        "data": {
            "MAGE": [
                {"card_id": "CS2_029", "drawn_win_rate": 56.0, "win_rate": 55.2, "num_games": 3000},
                {"card_id": "CS2_231", "drawn_win_rate": 44.0, "win_rate": 44.3, "num_games": 2800},
                {"card_id": "CS2_186", "drawn_win_rate": 51.0, "win_rate": 50.8, "num_games": 2600},
                {"card_id": "EX1_559", "drawn_win_rate": 55.5, "win_rate": 55.0, "num_games": 1800},
            ],
            "WARRIOR": [
                {"card_id": "CS2_108", "drawn_win_rate": 49.0, "win_rate": 49.0, "num_games": 2000},
            ],
            "PRIEST": [
                {"card_id": "CS1_130", "drawn_win_rate": 46.0, "win_rate": 46.0, "num_games": 2000},
            ],
        },
    }
    hsr_pkg_payload = {
        "data": {
            "MAGE": [
                {
                    "package_key_card_id": "EX1_559",
                    "package_card_ids": ["CS2_029", "CS2_186", "CS2_231"],
                    "win_rate": 58.2,
                }
            ]
        }
    }
    hsr_feed.load_from_payload(hsr_payload, packages_payload=hsr_pkg_payload)

    fusion_strat = PublicArenaDraftStrategy(
        feed=hsr_feed,
        firestone_feed=fs_feed,
        draft_source="fusion",
        allow_network=False,
    )
    assert fusion_strat.provider_id == "arena_fusion"

    # 1) HERO_PICK emits both Firestone and HSReplay source_scores (and NEVER includes HSBox)
    hero_obs = DraftObservation(
        arena_mode="normal",
        phase="HERO_PICK",
        candidates=(
            DraftCandidate(slot=0, card_id="PRIEST", name_zh="牧师"),
            DraftCandidate(slot=1, card_id="MAGE", name_zh="法师"),
            DraftCandidate(slot=2, card_id="WARRIOR", name_zh="战士"),
        ),
    )
    hero_dec = fusion_strat.decide_draft(hero_obs)
    assert hero_dec.chosen_slot == 1
    mage_ev = hero_dec.evaluations[1]
    assert [s["key"] for s in mage_ev.source_scores] == ["firestone", "hsreplay"]
    assert all(s["active"] is True for s in mage_ev.source_scores)
    assert all(s["key"] != "hsbox" for s in mage_ev.source_scores)

    # 2) CARD_PICK standardized fusion: +2.5% Firestone baseline shift cancels out on standardized per-source scores!
    card_obs = DraftObservation(
        arena_mode="normal",
        phase="CARD_PICK",
        hero_class="MAGE",
        pick_index=5,
        candidates=(
            DraftCandidate(slot=0, card_id="CS2_231", name_zh="小精灵"),
            DraftCandidate(slot=1, card_id="CS2_029", name_zh="火球术"),
            DraftCandidate(slot=2, card_id="CS2_186", name_zh="作战傀儡"),
        ),
    )
    card_dec = fusion_strat.decide_draft(card_obs)
    assert card_dec.chosen_slot == 1
    fireball_ev = card_dec.evaluations[1]
    assert [s["key"] for s in fireball_ev.source_scores] == ["firestone", "hsreplay"]
    fs_score = fireball_ev.source_scores[0]["score"]
    hsr_score = fireball_ev.source_scores[1]["score"]
    assert abs(fs_score - hsr_score) < 6.0
    # Normal mode weights Firestone much higher (~0.85) than Underground-only HSReplay (~0.15)
    assert fireball_ev.source_scores[0]["weight"] > 0.75
    assert fireball_ev.source_scores[1]["weight"] < 0.25
    # Verify outside_bucket debias penalized CS2_186 (whose outside_bucket WR is 4pp below in-bucket WR)
    golem_ev = card_dec.evaluations[2]
    assert any("孤立" in n for n in golem_ev.fit_notes)

    # Verify Underground mode uses balanced 60/40 weighting
    ug_obs = DraftObservation(
        arena_mode="underground",
        phase="CARD_PICK",
        hero_class="MAGE",
        pick_index=5,
        candidates=card_obs.candidates,
    )
    ug_dec = fusion_strat.decide_draft(ug_obs)
    ug_fb = ug_dec.evaluations[1]
    assert 0.50 <= ug_fb.source_scores[0]["weight"] <= 0.68
    assert 0.32 <= ug_fb.source_scores[1]["weight"] <= 0.50

    # 3) LEGENDARY_PACKAGE_PICK uses measured HSReplay whole-package WR & populates source_scores
    pkg_obs = DraftObservation(
        arena_mode="normal",
        phase="LEGENDARY_PACKAGE_PICK",
        hero_class="MAGE",
        pick_index=1,
        candidates=(
            DraftCandidate(slot=0, card_id="EX1_559", name_zh="大法师安东尼达斯"),
            DraftCandidate(slot=1, card_id="CS2_186", name_zh="作战傀儡"),
            DraftCandidate(slot=2, card_id="CS2_231", name_zh="小精灵"),
        ),
    )
    pkg_dec = fusion_strat.decide_draft(pkg_obs)
    assert pkg_dec.chosen_slot == 0
    assert pkg_dec.evaluations[0].package_card_ids == ("CS2_029", "CS2_186", "CS2_231")
    assert len(pkg_dec.evaluations[0].source_scores) >= 1

    # 4) Single-source firestone-only & hsreplay-only modes weight ONLY the chosen source (other shown as reference)
    fs_only = PublicArenaDraftStrategy(feed=hsr_feed, firestone_feed=fs_feed, draft_source="firestone", allow_network=False)
    hsr_only = PublicArenaDraftStrategy(feed=hsr_feed, firestone_feed=fs_feed, draft_source="hsreplay", allow_network=False)
    fs_dec = fs_only.decide_draft(card_obs)
    hsr_dec = hsr_only.decide_draft(card_obs)
    assert fs_dec.provider_id == "firestone_public"
    assert [s["key"] for s in fs_dec.evaluations[1].source_scores if s["active"]] == ["firestone"]
    assert all(s["weight"] == 0.0 for s in fs_dec.evaluations[1].source_scores if not s["active"])
    assert hsr_dec.provider_id == "hsreplay_public"
    assert [s["key"] for s in hsr_dec.evaluations[1].source_scores if s["active"]] == ["hsreplay"]
    assert all(s["weight"] == 0.0 for s in hsr_dec.evaluations[1].source_scores if not s["active"])

    # 5) Graceful single-source fallback when Firestone feed is empty
    empty_fs = FirestoneArenaStatsFeed(cache_dir=tmp_path / "empty_fs_cache")
    fallback_fusion = PublicArenaDraftStrategy(feed=hsr_feed, firestone_feed=empty_fs, draft_source="fusion", allow_network=False)
    fb_dec = fallback_fusion.decide_draft(card_obs)
    assert fb_dec.chosen_slot == 1
    assert [s["key"] for s in fb_dec.evaluations[1].source_scores] == ["hsreplay"]

    # 6) decision_to_dict preserves source_scores for overlay plaques
    ser = decision_to_dict(card_dec)
    assert ser is not None
    assert ser["provider_id"] == "arena_fusion"
    assert len(ser["evaluations"][1]["source_scores"]) == 2
    assert ser["evaluations"][1]["source_scores"][0]["short_label"] == "火石"
    assert ser["evaluations"][1]["source_scores"][1]["short_label"] == "HSR"

    # 7) HSBox draft strategy attaches active HSBox + cached reference scores without mixing HSBox into fusion
    from dataclasses import replace as _dc_replace
    from hpc_strategies.arena.hsbox_draft import HsBoxArenaDraftStrategy

    class _FakeBoxDom:
        def read_ai_draft_recommendation(self):
            return None

        def read_card_recommendations(self, candidates, is_cut: bool = False):
            del candidates, is_cut
            return {}

    box_strat = HsBoxArenaDraftStrategy(
        dom_client=_FakeBoxDom(),  # type: ignore[arg-type]
        fallback=fusion_strat,
    )
    box_obs = _dc_replace(card_obs, metadata={"hsbox_pick_rates": {0: 12.0, 1: 74.5, 2: 13.5}})
    box_dec = box_strat.decide_draft(box_obs)
    assert box_dec.provider_id == "hsbox_dom"
    assert box_dec.chosen_slot == 1
    box_srcs = box_dec.evaluations[1].source_scores
    assert box_srcs[0]["key"] == "hsbox" and box_srcs[0]["active"] is True
    ref_keys = [s["key"] for s in box_srcs[1:]]
    assert "firestone" in ref_keys and "hsreplay" in ref_keys
    assert all(s["active"] is False for s in box_srcs[1:])


def test_curve_synergy_dead_card_and_package_parity_across_firestone_and_fusion(tmp_path: Path) -> None:
    """Verify mana curve, weapon crowding, tribal/spellpower synergy, dead-card damping, and 1+3 package fit apply identically across hsreplay, firestone, and fusion."""
    from hpc_strategies.arena.firestone_feed import FirestoneArenaStatsFeed

    cat = default_catalog()
    assert cat is not None
    raw_db = cat.raw_cards_dict()

    # Build paired Firestone + HSReplay snapshots with equal 50% card WRs so deck-fit deltas are cleanly isolated
    common_ids = [
        "CS2_186",  # 作战傀儡 7费白板随从
        "CS2_106",  # 炽炎战斧 3费武器
        "CS2_172",  # 血沼迅猛龙 2费野兽随从
        "CS2_029",  # 火球术 4费火焰伤害法术
        "CS2_142",  # 狗头人地卜师 2费法伤随从
        "CS2_023",  # 奥术智慧 3费法术
        "CS2_231",  # 小精灵 0费随从
        "EX1_559",  # 大法师安东尼达斯 7费传说
        "CS2_032",  # 烈焰风暴 7费火焰法术
    ]
    fs_cards = {
        "WARRIOR": {
            "stats": [
                {
                    "cardId": cid,
                    "stats": {
                        "drawn": 2000,
                        "drawnThenWin": 1000,
                        "decksWithCard": 3000,
                        "decksWithCardThenWin": 1500,
                        "decksWithCardOutsideBucket": 2800,
                        "decksWithCardOutsideBucketThenWin": 1400,
                    },
                }
                for cid in common_ids
            ]
        },
        "MAGE": {
            "stats": [
                {
                    "cardId": cid,
                    "stats": {
                        "drawn": 2000,
                        "drawnThenWin": 1000,
                        "decksWithCard": 3000,
                        "decksWithCardThenWin": 1500,
                        "decksWithCardOutsideBucket": 2800,
                        "decksWithCardOutsideBucketThenWin": 1400,
                    },
                }
                for cid in common_ids
            ]
        },
    }
    fs_classes = {
        "stats": [
            {"playerClass": "warrior", "totalGames": 20000, "totalsWins": 10000},
            {"playerClass": "mage", "totalGames": 20000, "totalsWins": 10000},
        ]
    }
    fs_feed = FirestoneArenaStatsFeed(cache_dir=tmp_path / "fs_parity")
    fs_feed.load_from_payloads(
        arena_mode="normal",
        period="last-patch",
        classes_payload=fs_classes,
        cards_by_class=fs_cards,
        draft_by_class={},
        source="network",
    )

    hsr_feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "hsr_parity.json")
    hsr_feed.load_from_payload(
        {
            "data": {
                "WARRIOR": [
                    {"card_id": cid, "drawn_win_rate": 50.0, "win_rate": 50.0, "popularity": 10.0, "num_games": 2000}
                    for cid in common_ids
                ],
                "MAGE": [
                    {"card_id": cid, "drawn_win_rate": 50.0, "win_rate": 50.0, "popularity": 10.0, "num_games": 2000}
                    for cid in common_ids
                ],
            }
        },
        packages_payload={
            "data": {
                "MAGE": [
                    {
                        "package_key_card_id": "EX1_559",
                        "package_card_ids": ["CS2_029", "CS2_032", "CS2_142"],
                        "win_rate": 55.0,
                    }
                ]
            }
        },
    )

    strats = {
        mode: PublicArenaDraftStrategy(
            feed=hsr_feed,
            firestone_feed=fs_feed,
            draft_source=mode,
            cards_by_id=raw_db,
            allow_network=False,
        )
        for mode in ("hsreplay", "firestone", "fusion")
    }

    # 1) Mana curve + weapon crowding: 6x 7-drops & 2x weapons already drafted -> 2-drop Raptor wins in ALL 3 modes with identical curve/synergy deltas!
    heavy_drafted = ("CS2_186",) * 6 + ("CS2_106",) * 2 + ("CS2_029",) * 12
    curve_obs = DraftObservation(
        arena_mode="normal",
        phase="CARD_PICK",
        hero_class="WARRIOR",
        pick_index=21,
        drafted_card_ids=heavy_drafted,
        candidates=(
            DraftCandidate(slot=0, card_id="CS2_186", name_zh="作战傀儡"),
            DraftCandidate(slot=1, card_id="CS2_106", name_zh="炽炎战斧"),
            DraftCandidate(slot=2, card_id="CS2_172", name_zh="血沼迅猛龙"),
        ),
    )
    curve_results = {m: s.decide_draft(curve_obs) for m, s in strats.items()}
    for m, dec in curve_results.items():
        assert dec.chosen_slot == 2, f"{m} failed mana curve pick"
        assert dec.evaluations[2].curve_delta > 1.0
        assert dec.evaluations[0].curve_delta < -1.0
        assert dec.evaluations[1].synergy_delta < -0.5  # weapon crowding
    assert curve_results["firestone"].evaluations[2].curve_delta == pytest.approx(curve_results["hsreplay"].evaluations[2].curve_delta)
    assert curve_results["fusion"].evaluations[2].curve_delta == pytest.approx(curve_results["hsreplay"].evaluations[2].curve_delta)
    assert curve_results["firestone"].evaluations[1].synergy_delta == pytest.approx(curve_results["hsreplay"].evaluations[1].synergy_delta)

    # 2) Spellpower synergy: deck has 3 damage spells -> Kobold Geomancer (CS2_142) gets +0.6 spellpower synergy in ALL 3 modes!
    sp_obs = DraftObservation(
        arena_mode="normal",
        phase="CARD_PICK",
        hero_class="MAGE",
        pick_index=10,
        drafted_card_ids=("CS2_029", "CS2_029", "CS2_032", "CS2_172", "CS2_172"),
        candidates=(
            DraftCandidate(slot=0, card_id="CS2_142", name_zh="狗头人地卜师"),
            DraftCandidate(slot=1, card_id="CS2_231", name_zh="小精灵"),
        ),
    )
    for m, s in strats.items():
        sp_dec = s.decide_draft(sp_obs)
        assert sp_dec.evaluations[0].synergy_delta == pytest.approx(0.6), f"{m} lost spellpower synergy"
        assert any("法伤协同" in n for n in sp_dec.evaluations[0].fit_notes)

    # 3) Pick 1 Legendary Package (1+3): EVEN in firestone-only mode, 1+3 companion cards expand & get intra-package synergy!
    pkg_obs = DraftObservation(
        arena_mode="normal",
        phase="LEGENDARY_PACKAGE_PICK",
        hero_class="MAGE",
        pick_index=1,
        candidates=(
            DraftCandidate(slot=0, card_id="EX1_559", name_zh="大法师安东尼达斯"),
            DraftCandidate(slot=1, card_id="CS2_186", name_zh="作战傀儡"),
        ),
    )
    for m, s in strats.items():
        pkg_dec = s.decide_draft(pkg_obs)
        assert pkg_dec.evaluations[0].package_card_ids == ("CS2_029", "CS2_032", "CS2_142"), f"{m} missing 1+3 package expansion"
        # Companion Kobold Geomancer (CS2_142) + Fireball + Flamestrike triggers intra-package spellpower synergy!
        assert pkg_dec.evaluations[0].total_score > pkg_dec.evaluations[1].total_score

    # 4) Verify Firestone snapshot computes class_tribe_shares identically to HSReplay
    fs_snap = fs_feed.snapshot(arena_mode="normal", allow_network=False)
    hsr_snap = hsr_feed.snapshot(allow_network=False)
    assert fs_snap is not None and hsr_snap is not None
    assert fs_snap.class_tribe_shares["WARRIOR"].get("BEAST", 0.0) > 0.0
    assert fs_snap.class_tribe_shares["WARRIOR"]["BEAST"] == pytest.approx(hsr_snap.class_tribe_shares["WARRIOR"]["BEAST"], abs=0.5)


def test_runner_overlay_dwell_and_multi_source_audit_logging(tmp_path: Path) -> None:
    """Verify overlay dwell guard, multi-source provider log tag, JSONL audit recording, and HSBox score isolation."""
    from hpc_operator.perception.arena_vision import ArenaScreenPerception
    from hpc_strategies.arena.firestone_feed import FirestoneArenaStatsFeed
    from hpc_strategies.arena.hsbox_draft import HsBoxActiveOffer, HsBoxCardRec

    cat = CardCatalog(
        [
            {"id": "CS2_029", "name": "火球术", "type": "SPELL", "cost": 4, "cardClass": "MAGE", "collectible": True, "text": "造成6点伤害。"},
            {"id": "CS2_032", "name": "烈焰风暴", "type": "SPELL", "cost": 7, "cardClass": "MAGE", "collectible": True, "text": "对所有敌方随从造成5点伤害。"},
            {"id": "CS2_186", "name": "作战傀儡", "type": "MINION", "cost": 7, "attack": 7, "health": 7, "cardClass": "NEUTRAL", "collectible": True, "text": ""},
        ]
    )
    hsr_feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "hsr_audit.json")
    hsr_feed.load_from_payload(
        {
            "selected_params": ["game_type:BGT_UNDERGROUND_ARENA", "time_range:LAST_4_DAYS"],
            "data": {
                "ALL": [
                    {"card_id": "CS2_029", "num_games": 3000, "win_rate": 58.0, "drawn_win_rate": 61.0, "popularity": 10.0},
                    {"card_id": "CS2_032", "num_games": 3000, "win_rate": 55.0, "drawn_win_rate": 56.0, "popularity": 10.0},
                    {"card_id": "CS2_186", "num_games": 3000, "win_rate": 46.0, "drawn_win_rate": 46.0, "popularity": 10.0},
                ],
                "MAGE": [
                    {"card_id": "CS2_029", "num_games": 2000, "win_rate": 59.0, "drawn_win_rate": 62.0, "popularity": 12.0},
                    {"card_id": "CS2_032", "num_games": 2000, "win_rate": 55.0, "drawn_win_rate": 56.0, "popularity": 10.0},
                    {"card_id": "CS2_186", "num_games": 2000, "win_rate": 46.0, "drawn_win_rate": 46.0, "popularity": 10.0},
                ],
            },
        }
    )
    fs_feed = FirestoneArenaStatsFeed(cache_dir=tmp_path / "fs_audit")
    fs_feed.load_from_payloads(
        arena_mode="normal",
        period="last-patch",
        classes_payload={"stats": [{"playerClass": "mage", "totalGames": 20000, "totalsWins": 11000}]},
        cards_by_class={
            "MAGE": {
                "stats": [
                    {"cardId": "CS2_029", "stats": {"drawn": 2000, "drawnThenWin": 1280, "decksWithCard": 2200, "decksWithCardThenWin": 1342, "decksWithCardOutsideBucket": 2200, "decksWithCardOutsideBucketThenWin": 1342}},
                    {"cardId": "CS2_032", "stats": {"drawn": 2000, "drawnThenWin": 1160, "decksWithCard": 2200, "decksWithCardThenWin": 1254, "decksWithCardOutsideBucket": 2200, "decksWithCardOutsideBucketThenWin": 1254}},
                    {"cardId": "CS2_186", "stats": {"drawn": 2000, "drawnThenWin": 960, "decksWithCard": 2200, "decksWithCardThenWin": 1056, "decksWithCardOutsideBucket": 2200, "decksWithCardOutsideBucketThenWin": 1056}},
                ]
            }
        },
        draft_by_class={},
        source="network",
    )

    # Mock HSBox offer that strongly favors slot 2 (CS2_186, weak card in Firestone/HSReplay) to verify:
    # 1) HSBox scores are recorded in logs & audit JSONL with a divergence flag, AND
    # 2) HSBox NEVER contaminates fusion scoring (fusion still picks slot 0 CS2_029!).
    fake_box_offer = HsBoxActiveOffer(
        cards=(
            HsBoxCardRec(card_id="CS2_029", name_zh="火球术", score=65.0, arena_strength="中"),
            HsBoxCardRec(card_id="CS2_032", name_zh="烈焰风暴", score=70.0, arena_strength="中"),
            HsBoxCardRec(card_id="CS2_186", name_zh="作战傀儡", score=99.0, arena_strength="强"),
        ),
        is_legendary=False,
    )
    cands = (
        DraftCandidate(slot=0, card_id="CS2_029", name_zh="火球术", click_point=(510, 440)),
        DraftCandidate(slot=1, card_id="CS2_032", name_zh="烈焰风暴", click_point=(790, 440)),
        DraftCandidate(slot=2, card_id="CS2_186", name_zh="作战傀儡", click_point=(1070, 440)),
    )
    perc_pick = ArenaScreenPerception(
        screen="card_pick",
        draft_phase="CARD_PICK",
        candidates=cands,
        extra={
            "audit_hsbox_offer": fake_box_offer,
            "audit_hsbox_pick_rates": {0: 25.0, 1: 30.0, 2: 45.0},
        },
    )
    perc_ready = ArenaScreenPerception(screen="ready_up", note="ready")

    class _SeqPerceiver:
        def __init__(self) -> None:
            self.n = 0

        def warmup_async(self) -> None:
            pass

        def inspect_frame(self, _frame: Any, **_kw: Any) -> ArenaScreenPerception:
            self.n += 1
            return perc_pick if self.n <= 2 else perc_ready

    audit_file = tmp_path / "logs" / "arena_draft_test.jsonl"
    logs: list[tuple[str, str]] = []
    clicks: list[tuple[int, int]] = []
    sleeps: list[float] = []

    runner = ArenaAutomationRunner(
        ArenaRunConfig(
            arena_mode="normal",
            draft_source="fusion",
            auto_battle=False,
            stability_frames=2,
            min_overlay_dwell_sec=1.50,
            draft_audit_path=str(audit_file),
            log_root=str(tmp_path),
        ),
        feed=hsr_feed,
        firestone_feed=fs_feed,
        perceiver=_SeqPerceiver(),  # type: ignore[arg-type]
        catalog=cat,
        logger=lambda lvl, msg: logs.append((lvl, msg)),
        capture_fn=lambda: (object(), None),
        click_fn=lambda x, y: (clicks.append((x, y)) or True),
        sleep_fn=lambda sec: sleeps.append(float(sec)),
    )
    snap = runner.run()

    # Fusion MUST still pick slot 0 (Fireball), ignoring HSBox's 99.0 score on War Golem!
    assert clicks == [(510, 440)]
    # Dwell guard MUST have slept before clicking (allow generous CI CPU jitter tolerance)
    assert any(s >= 0.50 for s in sleeps), f"expected overlay dwell sleep >=0.50s, got {sleeps}"

    rec_lines = [msg for _lvl, msg in logs if "[策略推荐/多源加权]" in msg]
    assert len(rec_lines) == 1
    assert "火" in rec_lines[0] and "H" in rec_lines[0] and "盒99.0" in rec_lines[0]
    assert "分歧: 盒子推#3作战傀儡" in rec_lines[0]
    assert not any("[策略推荐/HSReplay]" in msg for _lvl, msg in logs)

    assert snap["draft_audit_count"] == 1
    assert audit_file.is_file()
    rows = [json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1
    row = rows[0]
    assert row["provider_id"] == "arena_fusion"
    assert row["source_picks"]["ours"] == 0
    assert row["source_picks"]["firestone"] == 0
    assert row["source_picks"]["hsreplay"] == 0
    assert row["source_picks"]["hsbox"] == 2
    assert "hsbox!=ours" in row["disagreements"]
    assert row["candidates"][2]["sources"]["hsbox"]["score"] == pytest.approx(99.0)
    assert row["candidates"][2]["sources"]["hsbox"]["pick_rate"] == pytest.approx(45.0)


def test_hsreplay_legacy_cache_backfills_packages_once(tmp_path: Path) -> None:
    """Legacy pre-upgrade HSReplay caches missing `packages_fetched` refresh once to backfill 1+3 package win rates."""
    import json

    cache_file = tmp_path / "legacy_hsr.json"
    base_payload = {
        "data": {
            "ALL": [{"card_id": "EX1_559", "num_games": 500, "win_rate": 53.0, "drawn_win_rate": 56.0, "popularity": 2.0}],
            "MAGE": [{"card_id": "EX1_559", "num_games": 500, "win_rate": 53.0, "drawn_win_rate": 56.0, "popularity": 2.0}],
        }
    }
    pkg_payload = {
        "data": {
            "MAGE": [{"package_key_card_id": "EX1_559", "package_card_ids": ["CS2_029", "CS2_032", "CS2_142"], "win_rate": 59.2, "times_offered": 1200}]
        }
    }
    # Write a legacy fresh cache wrapper WITHOUT `packages_fetched` or `packages_payload`
    cache_file.write_text(
        json.dumps({"fetched_at": 1700000000.0, "url": "https://example.test/cards/", "payload": base_payload}),
        encoding="utf-8",
    )

    calls = {"cards": 0, "pkgs": 0}

    def _fetcher(url: str) -> bytes:
        if "packages" in url:
            calls["pkgs"] += 1
            return json.dumps(pkg_payload).encode("utf-8")
        calls["cards"] += 1
        return json.dumps(base_payload).encode("utf-8")

    feed = HsReplayArenaStatsFeed(
        url="https://example.test/cards/",
        packages_url="https://example.test/packages/",
        cache_path=cache_file,
        fetcher=_fetcher,
        clock=lambda: 1700000100.0,
    )
    snap = feed.snapshot(allow_network=True)
    assert snap is not None
    assert calls["cards"] == 1 and calls["pkgs"] == 1
    assert snap.lookup_package_win_rate("EX1_559", "MAGE") == pytest.approx(59.2)

    # Subsequent instance reading the upgraded cache must NOT re-fetch while still fresh
    feed2 = HsReplayArenaStatsFeed(
        url="https://example.test/cards/",
        packages_url="https://example.test/packages/",
        cache_path=cache_file,
        fetcher=lambda _u: (_ for _ in ()).throw(AssertionError("should use upgraded disk cache")),
        clock=lambda: 1700000200.0,
    )
    snap2 = feed2.snapshot(allow_network=True)
    assert snap2 is not None and snap2.source == "cache"
    assert snap2.lookup_package_win_rate("EX1_559", "MAGE") == pytest.approx(59.2)


def test_arena_ocr_blocks_spell_school_and_tribe_tag_false_hits():
    """Bottom spell-school/tribe/keyword badges must never fuzzy-match unrelated cards (e.g. 自然 -> 自然研习)."""
    cat = default_catalog()
    assert cat is not None

    for badge in ("自然", "纳迦", "圣盾", "机械", "亡灵", "奥术", "神圣", "邪能", "德莱尼", "可交易", "变形", "吸血", "复生"):
        hit = cat.resolve_arena_card(badge, hero_class="SHAMAN")
        assert hit is None, f"badge {badge!r} must not false-match {hit!r}"

    # Real Shaman cards still resolve accurately (exact and 1-char typo within class)
    assert cat.resolve_arena_card("妖术", hero_class="SHAMAN").name == "妖术"
    assert cat.resolve_arena_card("引雷针", hero_class="SHAMAN").name == "引雷针"
    assert cat.resolve_arena_card("图腾魔像", hero_class="SHAMAN").name == "图腾魔像"
    assert cat.resolve_arena_card("潮流逆转", hero_class="SHAMAN").name == "潮流逆转"


def test_arena_vision_title_ribbon_beats_bottom_badge_and_recovers_slot2_totem_golem():
    """Bottom spell badges at y=540 must never hijack titles, and Slot 2 (x~1064) must recover 图腾魔像."""
    cat = default_catalog()
    assert cat is not None
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    class _MockLine:
        def __init__(self, text: str, conf: float, cx: float, cy: float) -> None:
            self.text = text
            self.confidence = conf
            self.box = ((cx - 10, cy - 10), (cx + 10, cy - 10), (cx + 10, cy + 10), (cx - 10, cy + 10))

    class _MockEvidence:
        def __init__(self, lines: list[_MockLine]) -> None:
            self.lines = tuple(lines)

    seen_tags: list[tuple[str, tuple[int, int]]] = []

    class _Slot2TitleRescueOcr:
        name = "apple_vision"
        _use_apple_vision = True

        def recognize(self, image: Any, _fid: str, tag: str) -> _MockEvidence:
            h, w = image.shape[:2]
            seen_tags.append((tag, (w, h)))
            if tag == "arena_full":
                # Apple Vision returns bottom-to-top lines: "自然" at y=542 appears BEFORE "妖术" at y=412!
                # Slot 2 (图腾魔像) is missed on full-frame AND missed on full-card Pass 2,
                # then rescued on Pass 2b tight title-ribbon crop (arena_title_s2).
                # Note: arena_full ROI offset is (180, 60)
                return _MockEvidence(
                    [
                        _MockLine("为你的套牌选择一张卡牌", 0.95, 800 - 180, 140 - 60),
                        _MockLine("自然", 0.98, 788 - 180, 542 - 60),
                        _MockLine("火元素", 0.95, 508 - 180, 412 - 60),
                        _MockLine("妖术", 0.92, 788 - 180, 412 - 60),
                    ]
                )
            if tag == "arena_card_s2":
                # Simulate full-card Pass 2 returning 0 lines on curved minion banner
                return _MockEvidence([])
            if tag == "arena_title_s2":
                # Pass 2b title-ribbon crop ROI starts at x0=max(320, 935-15)=920, y0=345, scale=2.5
                # Local x for global cx=1064 is (1064 - 920) * 2.5 = 360, local y for cy=412 is (412 - 345) * 2.5 = 167.5
                return _MockEvidence([_MockLine("图腾魔像", 0.90, 360.0, 167.5)])
            return _MockEvidence([])

    perceiver = ArenaVisionPerceiver(ocr_backend=_Slot2TitleRescueOcr(), catalog=cat)
    perc = perceiver.inspect_frame(frame, target_mode="normal", hero_class="SHAMAN", drafted_count=29)
    assert perc.screen == "card_pick"
    assert [c.name_zh for c in perc.candidates] == ["火元素", "妖术", "图腾魔像"]
    assert perc.candidates[1].click_point is not None and perc.candidates[1].click_point[1] <= 500
    assert any(t == "arena_title_s2" for t, _ in seen_tags)


def test_arena_runner_confirms_stability_before_overlay_and_guards_lagged_server_pick(tmp_path: Path):
    """Unconfirmed Frame 1 must not flash overlay scores; Arena.log-confirmed picks must not be re-clicked during server lag."""
    from hpc_operator.perception.arena_vision import ArenaScreenPerception

    cat = default_catalog()
    assert cat is not None

    hsr_payload = {
        "data": {
            "ALL": [
                {"card_id": "CS2_029", "num_games": 5000, "win_rate": 55.0, "drawn_win_rate": 58.0, "popularity": 5.0},
                {"card_id": "CS2_032", "num_games": 5000, "win_rate": 52.0, "drawn_win_rate": 54.0, "popularity": 4.0},
                {"card_id": "CS2_186", "num_games": 5000, "win_rate": 46.0, "drawn_win_rate": 45.0, "popularity": 2.0},
                {"card_id": "CS2_024", "num_games": 5000, "win_rate": 54.0, "drawn_win_rate": 57.0, "popularity": 4.5},
            ],
            "MAGE": [
                {"card_id": "CS2_029", "num_games": 3000, "win_rate": 56.0, "drawn_win_rate": 59.0, "popularity": 6.0},
                {"card_id": "CS2_032", "num_games": 3000, "win_rate": 52.5, "drawn_win_rate": 54.5, "popularity": 4.5},
                {"card_id": "CS2_186", "num_games": 3000, "win_rate": 46.0, "drawn_win_rate": 45.0, "popularity": 2.0},
                {"card_id": "CS2_024", "num_games": 3000, "win_rate": 54.5, "drawn_win_rate": 57.5, "popularity": 5.0},
            ],
        }
    }
    hsr_feed = HsReplayArenaStatsFeed(
        cache_path=tmp_path / "hsr_lag_guard.json",
        fetcher=lambda _u: json.dumps(hsr_payload).encode("utf-8"),
    )
    hsr_feed.snapshot(allow_network=True)

    cands_jitter = (
        DraftCandidate(slot=0, card_id="CS2_024", name_zh="寒冰箭", click_point=(508, 420)),
        DraftCandidate(slot=1, card_id="CS2_032", name_zh="烈焰风暴", click_point=(786, 420)),
        DraftCandidate(slot=2, card_id="CS2_186", name_zh="作战傀儡", click_point=(1064, 420)),
    )
    cands_real = (
        DraftCandidate(slot=0, card_id="CS2_029", name_zh="火球术", click_point=(508, 420)),
        DraftCandidate(slot=1, card_id="CS2_032", name_zh="烈焰风暴", click_point=(786, 420)),
        DraftCandidate(slot=2, card_id="CS2_186", name_zh="作战傀儡", click_point=(1064, 420)),
    )
    perc_jitter = ArenaScreenPerception(screen="card_pick", draft_phase="CARD_PICK", candidates=cands_jitter)
    perc_real = ArenaScreenPerception(screen="card_pick", draft_phase="CARD_PICK", candidates=cands_real)
    perc_ready = ArenaScreenPerception(screen="ready_up", draft_phase="READY_UP", action_point=(1050, 885))

    # Sequence:
    # 1) Frame 1 jitter (different slot 0) -> MUST NOT publish overlay scores or audit row!
    # 2) Frame 2 real (stability 1/2) -> MUST NOT publish overlay scores yet!
    # 3) Frame 3 real (stability 2/2) -> publishes ONCE & clicks ONCE -> Arena.log advances!
    # 4..6) Server lags for 3 frames still showing the exact same already-picked `cands_real` ->
    #       MUST NOT re-score, MUST NOT re-click, MUST NOT inflate drafted_count!
    # 7) Ready-up screen -> stops cleanly.
    frames = [perc_jitter, perc_real, perc_real, perc_real, perc_real, perc_real, perc_ready]

    tracker = ArenaLogTracker(log_root="")
    tracker.feed_lines(
        [
            "D 15:16:33.508 DraftManager.OnBegin - Got new draft deck with ID: 9618777154",
            "D 15:16:33.508 SetDraftMode - DRAFTING",
            "D 15:16:36.519 Client chooses: 吉安娜 (HERO_08)",
        ]
    )

    class _SeqPerceiver:
        def __init__(self) -> None:
            self.idx = 0

        def warmup_async(self) -> None:
            pass

        def inspect_frame(self, _frame: Any, **_kw: Any) -> ArenaScreenPerception:
            res = frames[min(self.idx, len(frames) - 1)]
            self.idx += 1
            return res

    audit_file = tmp_path / "logs" / "arena_draft_guard.jsonl"
    clicks: list[tuple[int, int]] = []
    overlay_visible_before_frame3: list[bool] = []

    def _on_click(x: int, y: int) -> bool:
        clicks.append((x, y))
        # Simulate Hearthstone writing Arena.log immediately after accepting click #1
        tracker.feed_line("D 15:16:46.702 Client chooses: 火球术 (CS2_029)")
        return True

    runner_box: dict[str, Any] = {}

    def _on_sleep(_sec: float) -> None:
        r = runner_box.get("runner")
        if r is not None and not clicks:
            overlay_visible_before_frame3.append(bool(r.snapshot()["draft_visible"]))

    runner = ArenaAutomationRunner(
        ArenaRunConfig(
            arena_mode="normal",
            draft_source="hsreplay",
            auto_battle=False,
            stability_frames=2,
            draft_audit_path=str(audit_file),
            log_root=str(tmp_path),
        ),
        feed=hsr_feed,
        perceiver=_SeqPerceiver(),  # type: ignore[arg-type]
        catalog=cat,
        log_tracker=tracker,
        capture_fn=lambda: (object(), None),
        click_fn=_on_click,
        sleep_fn=_on_sleep,
    )
    runner_box["runner"] = runner
    snap = runner.run()

    # Unconfirmed frames (jitter + real 1/2) must NEVER flash overlay card scores
    assert overlay_visible_before_frame3 and all(v is False for v in overlay_visible_before_frame3)
    # Must click ONCE (never re-clicking during the 3 server-lag frames showing the same old cards)
    assert clicks == [(508, 420)]
    # Audit JSONL must have EXACTLY 1 clean row (zero jitter rows, zero duplicate lag rows)
    assert snap["draft_audit_count"] == 1
    # Active Arena.log must keep drafted_count == 1 (never double-counted by optimistic pick!)
    assert snap["drafted_count"] == 1
    # Even explicit optimistic pick call while Arena.log is active must be a no-op
    tracker.record_optimistic_pick("CS2_029")
    assert tracker.snapshot()["drafted_count"] == 1


def test_active_draft_resume_hub_clicks_continue_and_never_buys_ticket(tmp_path: Path):
    """Live regression: unfinished draft hub shows '0张通票 / 获取更多' alongside '当前游戏 / 查看套牌 / 放弃 / 继续'.

    Must classify as `resume_draft` -> click 「继续」 (1482, 828), and even during fade-in when 「继续」
    is not yet rendered (or if a shop modal is open while Arena.log == DRAFTING), NEVER click 「获取更多」 or 150 Gold!
    """
    cat = default_catalog()
    assert cat is not None
    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    class _MockLine:
        def __init__(self, text: str, conf: float, cx: float, cy: float) -> None:
            self.text = text
            self.confidence = conf
            self.box = ((cx - 10, cy - 10), (cx + 10, cy - 10), (cx + 10, cy + 10), (cx - 10, cy + 10))

    class _MockEvidence:
        def __init__(self, lines: list[_MockLine]) -> None:
            self.lines = tuple(lines)

    class _ListOcr:
        name = "apple_vision"
        _use_apple_vision = True

        def __init__(self) -> None:
            self.current: list[tuple[str, int, int]] = []

        def recognize(self, _img: Any, _fid: str, tag: str) -> _MockEvidence:
            if tag != "arena_full":
                return _MockEvidence([])
            return _MockEvidence([_MockLine(t, 1.0, x - 180, y - 60) for t, x, y in self.current])

    ocr = _ListOcr()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr, catalog=cat)

    # 1) Exact live OCR from Hearthstone unfinished-draft Arena hub -> must return resume_draft on 「继续」!
    ocr.current = [
        ("最佳奖励", 778, 354),
        ("第10赛季", 769, 415),
        ("0张通票", 1472, 499),
        ("获取更多", 1478, 568),
        ("当前游戏", 765, 742),
        ("胜场：", 762, 771),
        ("继续", 1482, 828),
        ("失败：", 760, 874),
        ("萨满祭司", 534, 872),
        ("查看套牌", 995, 943),
        ("放弃", 527, 943),
    ]
    p_resume = perceiver.inspect_frame(blank_frame, target_mode="normal", draft_mode_log="DRAFTING", drafted_count=29)
    assert p_resume.screen == "resume_draft"
    assert p_resume.action_point == (1482, 828)

    # 2) Fade-in frame where 「继续」 hasn't appeared yet, only 「0张通票 / 获取更多」 visible while Arena.log == DRAFTING:
    #    MUST return active_run_guard with action_point=None (NEVER open_gold_shop)!
    ocr.current = [
        ("最佳奖励", 778, 354),
        ("0张通票", 1472, 499),
        ("获取更多", 1478, 568),
    ]
    p_guard = perceiver.inspect_frame(blank_frame, target_mode="normal", draft_mode_log="DRAFTING", drafted_count=29)
    assert p_guard.screen == "ticket_entry"
    assert p_guard.action_point is None
    assert p_guard.extra.get("ticket_action") == "active_run_guard"

    # 3) ArenaLogTracker parses real `Draft deck contains card` and `Hero Card = HERO_02k` resume dump lines
    tracker = ArenaLogTracker(log_root="")
    tracker.feed_lines(
        [
            "D 15:42:09.611 DraftManager.OnChoicesAndContents - Draft Deck ID: 9618777154, Hero Card = HERO_02k",
            "D 15:42:09.611 DraftManager.OnChoicesAndContents - Draft deck contains card BE_337",
            "D 15:42:09.611 DraftManager.OnChoicesAndContents - Draft deck contains card TIME_216",
            "D 15:42:09.611 SetDraftMode - DRAFTING",
        ]
    )
    lsnap = tracker.snapshot()
    assert lsnap["hero_class"] == "SHAMAN"
    assert lsnap["draft_mode"] == "DRAFTING"
    assert lsnap["drafted_cards"] == ["BE_337", "TIME_216"]

    # 4) End-to-end runner test: even with auto_new_ticket=True & auto_buy_ticket_gold=True,
    #    a fade-in frame followed by the active-draft hub clicks ONLY 「继续」(1482, 828), NEVER 「获取更多」!
    seq = [
        [("最佳奖励", 778, 354), ("0张通票", 1472, 499), ("获取更多", 1478, 568)],
        [
            ("最佳奖励", 778, 354),
            ("0张通票", 1472, 499),
            ("获取更多", 1478, 568),
            ("当前游戏", 765, 742),
            ("继续", 1482, 828),
            ("查看套牌", 995, 943),
            ("放弃", 527, 943),
        ],
        [("做好准备", 1050, 210), ("查看套牌", 1500, 560), ("开始", 1480, 820)],
    ]
    step = {"i": 0}
    clicks: list[tuple[int, int]] = []

    def _capture():
        ocr.current = seq[min(step["i"], len(seq) - 1)]
        step["i"] += 1
        return blank_frame, None

    runner = ArenaAutomationRunner(
        ArenaRunConfig(
            arena_mode="normal",
            draft_source="hsreplay",
            auto_battle=False,
            auto_new_ticket=True,
            auto_buy_ticket_gold=True,
            stability_frames=1,
            log_root=str(tmp_path),
        ),
        perceiver=perceiver,
        catalog=cat,
        log_tracker=tracker,
        capture_fn=_capture,
        click_fn=lambda x, y: (clicks.append((x, y)) or True),
        sleep_fn=lambda _s: None,
    )
    runner.run()
    assert clicks == [(1482, 828)]


def test_arena_rewards_no_duplicate_center_click_and_exits_immediately_on_no_active_draft(tmp_path: Path) -> None:
    """Regression (2026-12-24 16:28 live log):
    1) After clicking central chest (960, 540), parcel sweep must jump straight to (960, 315)
       with positional labels instead of clicking (960, 540) twice in a row.
    2) After clicking 「完成/领取」 and Arena.log records SetDraftMode - NO_ACTIVE_DRAFT,
       exit immediately with ZERO stray post-Done parcel clicks even if a fading OCR frame still has reward text.
    """
    blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    ocr = _ScriptedOcrBackend()
    perceiver = ArenaVisionPerceiver(ocr_backend=ocr)
    feed = HsReplayArenaStatsFeed(cache_path=tmp_path / "reward_exit_cache.json")
    feed.load_from_payload(_sample_hsreplay_payload())

    session_dir = tmp_path / "Hearthstone_2026_12_24_16_00_00"
    session_dir.mkdir(parents=True)
    arena_log = session_dir / "Arena.log"
    arena_log.write_text("D 16:27:53.0000000 SetDraftMode - IN_REWARDS\n", encoding="utf-8")

    # Sequence reproducing live 16:28 run:
    # Step 0: chest prompt -> click (960, 540)
    # Step 1: unlabeled parcels -> click top (960, 315), NOT duplicate (960, 540)!
    # Step 2: unlabeled parcels -> click bottom-left (640, 710)
    # Step 3: revealed rewards + 「完成」(933, 495) -> click Done, Arena.log writes NO_ACTIVE_DRAFT
    # Step 4: lingering transition OCR frame still showing "卡牌包" — MUST NOT trigger a stray parcel click!
    screens = [
        [("最终奖励", 960, 180), ("打开宝箱", 960, 560)],
        [],
        [],
        [("1个卡牌包", 720, 440), ("完成", 933, 495)],
        [("1个卡牌包", 720, 440)],
    ]
    step = {"i": 0}
    clicks: list[tuple[int, int]] = []
    logs: list[tuple[str, str]] = []

    def _capture():
        ocr.current_lines = screens[min(step["i"], len(screens) - 1)]
        return blank_frame, None

    def _click(x: int, y: int) -> bool:
        clicks.append((x, y))
        step["i"] += 1
        if (x, y) == (933, 495):
            with arena_log.open("a", encoding="utf-8") as fh:
                fh.write("D 16:28:25.8810000 SetDraftMode - NO_ACTIVE_DRAFT\n")
        return True

    runner = ArenaAutomationRunner(
        ArenaRunConfig(
            arena_mode="normal",
            draft_source="hsreplay",
            auto_battle=False,
            auto_new_ticket=False,
            advising_only=False,
            log_root=str(tmp_path),
            poll_interval_sec=0.0,
        ),
        feed=feed,
        perceiver=perceiver,
        capture_fn=_capture,
        click_fn=_click,
        sleep_fn=lambda _s: None,
        logger=lambda lvl, msg: logs.append((lvl, msg)),
    )
    snap = runner.run()
    assert clicks == [(960, 540), (960, 315), (640, 710), (933, 495)], f"Unexpected clicks: {clicks}"
    assert snap["stopped_reason"] == "run_rewards_claimed"
    exec_msgs = [m for _lvl, m in logs if "[执行][竞技场]" in m]
    assert any("点击开启上方奖励包" in m for m in exec_msgs)
    assert any("点击开启左下奖励包" in m for m in exec_msgs)
    assert any("[操作确认][竞技场] 奖励已结算" in m for _lvl, m in logs)


def test_highlander_classification_and_duplicate_avoidance_in_public_scorer() -> None:
    """Drafting a Highlander (宇宙) card must strongly penalize duplicates in both pick and redraft-cut."""
    from hpc_strategies.arena.hsreplay_feed import ArenaStatsSnapshot, CardArenaStat
    from hpc_strategies.arena.scorer import PublicArenaDraftStrategy, classify_highlander_card

    class _StubFeed:
        def __init__(self, snap_obj):
            self._snap = snap_obj

        def snapshot(self, *args, **kwargs):
            return self._snap

    cards = {
        "WW_0700": {
            "id": "WW_0700",
            "name": "孤胆游侠雷诺",
            "type": "HERO",
            "cost": 8,
            "cardClass": "NEUTRAL",
            "text": "<b>战吼：</b>如果你的套牌里没有相同的牌，将所有敌方随从移出对战。",
        },
        "ULD_003": {
            "id": "ULD_003",
            "name": "了不起的杰弗里斯",
            "type": "MINION",
            "cost": 2,
            "attack": 3,
            "health": 2,
            "cardClass": "NEUTRAL",
            "text": "<b>战吼：</b>如果你的牌库里没有相同的牌，则可以许愿获取一张完美的卡牌。",
        },
        "BOT_559": {
            "id": "BOT_559",
            "name": "强能雷象",
            "type": "MINION",
            "cost": 3,
            "attack": 3,
            "health": 4,
            "cardClass": "NEUTRAL",
            "text": "每当你将一张牌洗入牌库，额外洗入一张相同的牌。",
        },
        "CS2_029": {
            "id": "CS2_029",
            "name": "火球术",
            "type": "SPELL",
            "cost": 4,
            "cardClass": "MAGE",
            "text": "造成6点伤害。",
        },
        "CORE_CS2_029": {
            "id": "CORE_CS2_029",
            "name": "火球术",
            "type": "SPELL",
            "cost": 4,
            "cardClass": "MAGE",
            "text": "造成6点伤害。",
        },
        "CS2_024": {
            "id": "CS2_024",
            "name": "寒冰箭",
            "type": "SPELL",
            "cost": 2,
            "cardClass": "MAGE",
            "text": "对一个角色造成3点伤害，并使其冻结。",
        },
        "CS2_023": {
            "id": "CS2_023",
            "name": "奥术智慧",
            "type": "SPELL",
            "cost": 3,
            "cardClass": "MAGE",
            "text": "抽两张牌。",
        },
    }

    assert classify_highlander_card(cards["WW_0700"]) == "starting_deck"
    assert classify_highlander_card(cards["ULD_003"]) == "current_deck"
    assert classify_highlander_card(cards["BOT_559"]) is None
    assert classify_highlander_card(cards["CS2_029"]) is None

    mage_stats = {
        # Duplicate Fireball has much higher raw win rate than Frostbolt
        "CS2_029": CardArenaStat("CS2_029", 58.0, 59.0, 58.5, 12.0, 1.0, 5000),
        "CORE_CS2_029": CardArenaStat("CORE_CS2_029", 58.0, 59.0, 58.5, 12.0, 1.0, 5000),
        "CS2_024": CardArenaStat("CS2_024", 51.0, 52.0, 51.5, 12.0, 1.0, 5000),
        "CS2_023": CardArenaStat("CS2_023", 49.0, 49.0, 49.0, 12.0, 1.0, 5000),
        "WW_0700": CardArenaStat("WW_0700", 59.0, 60.0, 59.5, 12.0, 1.0, 5000),
    }
    snap = ArenaStatsSnapshot(
        all_cards=dict(mage_stats),
        per_class={"MAGE": dict(mage_stats)},
        pool_card_ids=frozenset(mage_stats.keys()),
        legendary_packages={},
        class_tiers={},
        pool_median_drawn_wr=52.0,
        pool_sigma_drawn_wr=4.4,
        meta_period_id=1,
        selected_params=(),
        fetched_at=1_700_000_000.0,
        source="injected",
    )
    feed = _StubFeed(snap)
    strat = PublicArenaDraftStrategy(feed=feed, cards_by_id=cards, allow_network=False, draft_source="hsreplay")

    # 1) Strict Highlander (WW_0700) in deck -> must reject duplicate Fireball (and reprint CORE_CS2_029)
    obs = DraftObservation(
        arena_mode="normal",
        phase="CARD_PICK",
        hero_class="MAGE",
        pick_index=5,
        drafted_card_ids=("WW_0700", "CS2_029", "CS2_023"),
        candidates=(
            DraftCandidate(slot=0, card_id="CS2_029", name_zh="火球术"),
            DraftCandidate(slot=1, card_id="CORE_CS2_029", name_zh="火球术"),
            DraftCandidate(slot=2, card_id="CS2_024", name_zh="寒冰箭"),
        ),
    )
    dec = strat.decide_draft(obs)
    assert dec.chosen_slot == 2
    assert dec.chosen_card_id == "CS2_024"
    ev_dup = next(e for e in dec.evaluations if e.slot == 0)
    ev_reprint = next(e for e in dec.evaluations if e.slot == 1)
    assert ev_dup.synergy_delta <= -25.0
    assert ev_reprint.synergy_delta <= -25.0
    assert any("破坏宇宙" in n for n in ev_dup.fit_notes)

    # 2) Classic Highlander (ULD_003) in deck -> also strongly avoids duplicate
    obs_classic = DraftObservation(
        arena_mode="normal",
        phase="CARD_PICK",
        hero_class="MAGE",
        pick_index=5,
        drafted_card_ids=("ULD_003", "CS2_029"),
        candidates=(
            DraftCandidate(slot=0, card_id="CS2_029", name_zh="火球术"),
            DraftCandidate(slot=1, card_id="CS2_024", name_zh="寒冰箭"),
        ),
    )
    dec_classic = strat.decide_draft(obs_classic)
    assert dec_classic.chosen_slot == 1

    # 3) Reverse direction: deck already has duplicates -> picking WW_0700 gets penalized
    pen_rev, note_rev = strat.compute_highlander_penalty("WW_0700", ("CS2_029", "CS2_029", "CS2_023"))
    assert pen_rev <= -20.0
    assert note_rev and "宇宙失效" in note_rev

    # 4) Redraft cut: 31-card deck with WW_0700 + 2x Fireball -> cuts Fireball ahead of weaker Arcane Intellect
    obs_cut = DraftObservation(
        arena_mode="underground",
        phase="REDRAFT_CUT",
        hero_class="MAGE",
        pick_index=31,
        total_picks=30,
        redraft_cuts_remaining=1,
        drafted_card_ids=("WW_0700", "CS2_029", "CS2_029", "CS2_023", "CS2_024"),
        candidates=(
            DraftCandidate(slot=0, card_id="CS2_029", name_zh="火球术"),
            DraftCandidate(slot=1, card_id="CS2_023", name_zh="奥术智慧"),
        ),
    )
    dec_cut = strat.decide_draft(obs_cut)
    assert dec_cut.chosen_card_id == "CS2_029"


def test_highlander_duplicate_avoidance_in_hsbox_draft_strategy() -> None:
    """HSBox DOM / pick-rate / left-panel AI recommendations must also respect drafted Highlander cards."""
    from hpc_strategies.arena.hsbox_draft import HsBoxArenaDraftStrategy, HsBoxCardRec
    from hpc_strategies.arena.scorer import PublicArenaDraftStrategy

    cards = {
        "WW_0700": {
            "id": "WW_0700",
            "name": "孤胆游侠雷诺",
            "type": "HERO",
            "cost": 8,
            "cardClass": "NEUTRAL",
            "text": "<b>战吼：</b>如果你的套牌里没有相同的牌，将所有敌方随从移出对战。",
        },
        "CS2_029": {
            "id": "CS2_029",
            "name": "火球术",
            "type": "SPELL",
            "cost": 4,
            "cardClass": "MAGE",
            "text": "造成6点伤害。",
        },
        "CS2_024": {
            "id": "CS2_024",
            "name": "寒冰箭",
            "type": "SPELL",
            "cost": 2,
            "cardClass": "MAGE",
            "text": "对一个角色造成3点伤害，并使其冻结。",
        },
    }

    class _FakeDom:
        def read_card_recommendations(self, candidates, is_cut=False):
            return {
                0: HsBoxCardRec(card_id="CS2_029", name_zh="火球术", score=88.0),
                1: HsBoxCardRec(card_id="CS2_024", name_zh="寒冰箭", score=70.0),
            }

        def read_ai_draft_recommendation(self):
            return None

    class _StubFeed:
        def snapshot(self, *args, **kwargs):
            return None

    fallback = PublicArenaDraftStrategy(feed=_StubFeed(), cards_by_id=cards, allow_network=False)
    hsbox = HsBoxArenaDraftStrategy(dom_client=_FakeDom(), fallback=fallback, cards_by_id=cards)

    obs = DraftObservation(
        arena_mode="normal",
        phase="CARD_PICK",
        hero_class="MAGE",
        pick_index=4,
        drafted_card_ids=("WW_0700", "CS2_029"),
        candidates=(
            DraftCandidate(slot=0, card_id="CS2_029", name_zh="火球术"),
            DraftCandidate(slot=1, card_id="CS2_024", name_zh="寒冰箭"),
        ),
        metadata={"hsbox_pick_rates": {0: 52.0, 1: 35.0}},
    )
    # Priority 1 (pick-rate plaques): 52 - 30 = 22 < 35 -> picks non-duplicate Frostbolt
    dec_pr = hsbox.decide_draft(obs)
    assert dec_pr.chosen_slot == 1
    assert dec_pr.chosen_card_id == "CS2_024"

    # Priority 3 (DOM streamer scores without pick-rates): 88 - 30 = 58 < 70 -> picks non-duplicate Frostbolt
    obs_dom = DraftObservation(
        arena_mode="normal",
        phase="CARD_PICK",
        hero_class="MAGE",
        pick_index=4,
        drafted_card_ids=("WW_0700", "CS2_029"),
        candidates=(
            DraftCandidate(slot=0, card_id="CS2_029", name_zh="火球术"),
            DraftCandidate(slot=1, card_id="CS2_024", name_zh="寒冰箭"),
        ),
    )
    dec_dom = hsbox.decide_draft(obs_dom)
    assert dec_dom.chosen_slot == 1
    assert dec_dom.chosen_card_id == "CS2_024"
    ev_dup = next(e for e in dec_dom.evaluations if e.slot == 0)
    assert any("破坏宇宙" in n for n in ev_dup.fit_notes)


