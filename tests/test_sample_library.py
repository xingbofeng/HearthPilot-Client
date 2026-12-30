# -*- coding: utf-8 -*-
"""Comprehensive unit & adversarial memory/redaction tests for Sample & Hard-Case Library."""

from __future__ import annotations

import gc
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import weakref
import zipfile

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DESKTOP_DIR = REPO_ROOT / "desktop"
if str(DESKTOP_DIR) not in sys.path:
    sys.path.insert(0, str(DESKTOP_DIR))

from hpc_operator.core.application.recommendation_flow import RecommendationFlow
from hpc_operator.core.domain.recommendation import ActionKind, ProposedAction
from hpc_operator.telemetry.sample_library import (
    SampleLibraryStore,
    SampleRedactor,
    finalize_live_match,
    import_power_log_file,
    record_box_step,
    record_live_anomaly,
    record_pilot_step,
    verify_text_redacted,
)


def _make_fake_strategy_state(
    *,
    gen: int = 1,
    turn: int = 4,
    rev: int = 10,
    my_btag: str = "",
):
    """Build a realistic StrategyState-like object that supports weakrefs."""

    class _FakeState:
        pass

    st = _FakeState()
    st.game_generation = gen
    st.game_num_turns_in_play = turn
    st.log_revision = rev
    st.is_my_turn = True
    st.my_last_mana = 4
    st.my_max_mana = 4
    st.my_deck_card_num = 22
    st.oppo_deck_card_num = 21
    st.oppo_hand_card_num = 5
    st.box_context = {"win_rate": 61.5, "deck_name": "打脸法", "my_btag": my_btag} if my_btag else {}

    hero_me = SimpleNamespace(
        card_id="HERO_08",
        card_class="MAGE",
        health=28,
        max_health=30,
        armor=2,
        attack=0,
        exhausted=True,
    )
    hero_opp = SimpleNamespace(
        card_id="HERO_01",
        card_class="WARRIOR",
        health=24,
        max_health=30,
        armor=6,
        attack=0,
    )
    st.my_hero = hero_me
    st.oppo_hero = hero_opp
    st.my_hero_power = SimpleNamespace(card_id="HERO_08bp", current_cost=2, exhausted=False)
    st.my_weapon = None
    st.oppo_weapon = None
    st.my_secrets = []
    st.oppo_secrets = []
    st.my_locations = []
    st.oppo_locations = []
    st.general_choice_cards = {}

    st.my_hand_cards = [
        SimpleNamespace(
            entity_id="11",
            card_id="CS2_029",
            name="火球术",
            cardtype="SPELL",
            current_cost=4,
            can_use=True,
            is_coin=False,
        ),
        SimpleNamespace(
            entity_id="12",
            card_id="GAME_005",
            name="幸运币",
            cardtype="SPELL",
            current_cost=0,
            can_use=True,
            is_coin=True,
        ),
    ]
    st.my_minions = [
        SimpleNamespace(
            entity_id="21",
            card_id="CS2_189",
            name="精灵弓箭手",
            zone_pos=1,
            attack=1,
            health=1,
            max_health=1,
            taunt=False,
            divine_shield=False,
            stealth=False,
            frozen=False,
            poisonous=False,
            reborn=False,
            windfury=False,
            dormant=0,
            can_attack_minion=True,
            can_beat_face=True,
        )
    ]
    st.oppo_minions = [
        SimpleNamespace(
            entity_id="31",
            card_id="EX1_015",
            name="工程师学徒",
            zone_pos=1,
            attack=1,
            health=1,
            max_health=1,
            taunt=True,
            divine_shield=False,
            stealth=False,
            frozen=False,
            dormant=0,
        )
    ]
    return st


def test_zero_object_retention_and_bounded_steps_and_bytes(tmp_path: Path) -> None:
    """Verify domain objects are GC'd immediately and step count / byte size caps hold strictly."""
    store = SampleLibraryStore(
        root_dir=tmp_path / "lib",
        max_steps_per_match=15,
        max_step_bytes=8192,
    )

    state_obj = _make_fake_strategy_state(gen=1, turn=3, rev=1)
    ref = weakref.ref(state_obj)

    mid = record_pilot_step(
        state=state_obj,
        strategy_key="hearthpilot:打脸法",
        deck_name="打脸法",
        model_name="R12a.pt",
        phase="MAIN_ACTION",
        action_type="PLAY_CARD",
        action_text="打出 1号位「火球术」 → 对方英雄",
        winrate=68.4,
        store=store,
    )
    assert mid is not None

    # Drop local reference and force GC: SampleLibraryStore MUST NOT retain StrategyState!
    del state_obj
    gc.collect()
    assert ref() is None, "Memory leak: StrategyState reference retained by SampleLibraryStore!"

    # Test oversized >100 KB payload trimming & 15-step hard ceiling
    huge_candidates = [
        {"action": "候选动作-" + ("X" * 20000), "winrate": 50.0, "note": "Y" * 20000}
        for _ in range(8)
    ]
    for step_no in range(2, 40):
        st = _make_fake_strategy_state(gen=1, turn=step_no, rev=step_no)
        record_pilot_step(
            state=st,
            strategy_key="hearthpilot:打脸法",
            deck_name="打脸法",
            action_type="PLAY_CARD",
            action_text=f"步骤 {step_no}",
            winrate=max(5.0, 70.0 - step_no * 3.0),
            candidates=huge_candidates,
            dedup_token=("t", step_no),
            store=store,
        )

    # Verify staging file lines never exceed max_step_bytes (8192) and step count stops at 15
    staging_files = list(store.staging_dir.glob("*.steps.jsonl"))
    assert len(staging_files) == 1
    raw_lines = staging_files[0].read_bytes().splitlines()
    assert len(raw_lines) == 15
    for raw_ln in raw_lines:
        assert len(raw_ln) <= 8192

    summary = finalize_live_match(won=False, store=store)
    assert summary is not None
    assert summary["steps_count"] == 15
    assert "step_cap_reached" in summary["quality_tags"]
    assert list(store.staging_dir.glob("*.steps.jsonl")) == []


def test_ring_quota_eviction_protects_starred_and_benchmark(tmp_path: Path) -> None:
    """Verify dual-threshold eviction prunes oldest unstarred matches while protecting starred & benchmark items."""
    store = SampleLibraryStore(
        root_dir=tmp_path / "quota_lib",
        max_unstarred_matches=5,
        max_total_mb=250.0,
    )
    created_ids: list[str] = []
    for idx in range(10):
        st = _make_fake_strategy_state(gen=idx + 1, turn=5, rev=idx + 1)
        mid = record_pilot_step(
            state=st,
            strategy_key="hearthpilot:打脸法",
            deck_name="打脸法",
            action_text=f"对局 {idx} 出牌",
            winrate=55.0,
            session_key=f"test-sess-{idx}",
            store=store,
        )
        assert mid is not None
        finalize_live_match(won=(idx % 2 == 0), store=store)
        created_ids.append(mid)
        if idx == 0:
            store.update_match_annotations(mid, starred=True)
        elif idx == 1:
            store.update_match_annotations(mid, in_benchmark=True)

    listing = store.query_matches(limit=50)
    remaining_ids = {item["match_id"] for item in listing["items"]}
    # 2 protected (idx 0 & 1) + 5 newest unstarred (idx 5,6,7,8,9) = 7 matches
    assert len(remaining_ids) == 7
    assert created_ids[0] in remaining_ids, "Starred sample must never be evicted!"
    assert created_ids[1] in remaining_ids, "Benchmark sample must never be evicted!"
    for evicted_idx in (2, 3, 4):
        assert created_ids[evicted_idx] not in remaining_ids

    # Delete without allow_starred must also protect starred & benchmark samples
    del_res = store.delete_matches([created_ids[0], created_ids[1], created_ids[5]], allow_starred=False)
    assert del_res["deleted"] == 1
    assert del_res["skipped_protected"] == 2


def test_orphan_staging_recovery_on_startup(tmp_path: Path) -> None:
    """Simulate a process crash mid-match and verify next startup recovers staging into INCOMPLETE."""
    lib_dir = tmp_path / "crash_lib"
    staging_dir = lib_dir / "staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    orphan_id = "m_20261223_120000_ab12cd"
    (staging_dir / f"{orphan_id}.steps.jsonl").write_text(
        json.dumps({"step_index": 1, "turn": 2, "phase": "MAIN_ACTION", "action_text": "打出火球术", "board": {}})
        + "\n",
        encoding="utf-8",
    )
    (staging_dir / f"{orphan_id}.meta.json").write_text(
        json.dumps(
            {
                "match_id": orphan_id,
                "channel": "hsbox",
                "my_class": "MAGE",
                "my_class_zh": "法师",
                "opp_class": "WARRIOR",
                "opp_class_zh": "战士",
                "turns": 2,
                "steps_count": 1,
            }
        ),
        encoding="utf-8",
    )

    recovered_store = SampleLibraryStore(root_dir=lib_dir)
    detail = recovered_store.get_match_detail(orphan_id)
    assert detail is not None
    assert detail["result"] == "INCOMPLETE"
    assert detail["my_class"] == "MAGE"
    assert detail["opp_class"] == "WARRIOR"
    assert detail["channel"] == "hsbox"
    assert detail["turns"] == 2
    assert detail["steps_count"] == 1
    assert "incomplete_session" in detail["quality_tags"]
    assert len(detail["steps"]) == 1
    assert list(staging_dir.glob("*.steps.jsonl")) == []
    assert list(staging_dir.glob("*.meta.json")) == []


def test_three_channels_and_strict_redacted_batch_zip_export(tmp_path: Path) -> None:
    """Test HearthPilot, HSBox (DOM+OCR), and SDK channels + strict PII redaction on batch .zip export."""
    store = SampleLibraryStore(root_dir=tmp_path / "multi_lib")

    # Channel 1: HearthPilot with sensitive BattleTags, paths, tokens & IPs in notes/extra
    st_pilot = _make_fake_strategy_state(gen=10, turn=6, rev=101, my_btag="SecretHero#12345")
    m_pilot = record_pilot_step(
        state=st_pilot,
        strategy_key="hearthpilot:打脸法",
        deck_name="SecretHero的私密宇宙法",
        model_name="R12a.pt",
        action_type="PLAY_CARD",
        action_text="打出火球术命中 RivalKing#8899 (/Users/counter/private/deck.txt)",
        plan_line="token=sk-abcdef1234567890abcdef connect 203.0.113.88",
        winrate=72.0,
        session_key="ch1",
        store=store,
    )
    record_pilot_step(
        state=_make_fake_strategy_state(gen=10, turn=7, rev=102, my_btag="SecretHero#12345"),
        strategy_key="hearthpilot:打脸法",
        action_type="END_TURN",
        action_text="结束回合",
        winrate=41.0,  # -31% drop -> triggers hard-case filter
        session_key="ch1",
        store=store,
    )
    log_state_mock = SimpleNamespace(
        player_names={"1": "SecretHero", "2": "RivalKing#8899"},
        my_name="SecretHero",
        oppo_name="RivalKing#8899",
        my_player_id="1",
        oppo_player_id="2",
        entity_dict={},
    )
    finalize_live_match(won=False, log_state=log_state_mock, store=store)

    # Channel 2: HSBox via RecommendationFlow execution hook
    executed_calls: list[str] = []
    st_box = _make_fake_strategy_state(gen=11, turn=3, rev=201, my_btag="BoxPlayer#5566")
    proposed = ProposedAction(
        action_id="a1",
        frame_id="f1",
        created_at=1.0,
        turn_number=3,
        log_revision=201,
        raw_instruction="打出 1号位 火球术 攻击 对方英雄",
        normalized_instruction="使用1号位卡牌攻击对方英雄",
        action=ActionKind.PLAY_CARD,
    )
    adapted = SimpleNamespace(
        description="使用 1号位「火球术」 → 对方英雄",
        manual_action=SimpleNamespace(kind="play"),
        source_entity_id="11",
        target_entity_id=None,
        postcondition=lambda *_a: True,
    )

    class _DomReader:
        def read(self, frame_supplier, _crop):
            frame_supplier()
            return SimpleNamespace(normalized_text="打出 1号位 火球术", panel_hash="h1")

        def read_frame(self, _frame, _crop):
            return SimpleNamespace(normalized_text="打出 1号位 火球术", panel_hash="h1")

    capture_mock = SimpleNamespace(
        capture=lambda **_kw: "frame",
        crop_recommendation=lambda f: f,
    )
    parser_mock = SimpleNamespace(parse=lambda *_a: proposed)
    validator_mock = SimpleNamespace(
        validate=lambda *_a: SimpleNamespace(accepted=True, value=(adapted, ("box_play", 3, "11")))
    )

    flow = RecommendationFlow(
        capture=capture_mock,
        reader=_DomReader(),
        parser=parser_mock,
        state_supplier=lambda: (st_box, 201),
        adapter=lambda _p, _s: adapted,
        validator=validator_mock,
        controller=SimpleNamespace(
            execute=lambda *_a, **_kw: (
                executed_calls.append("ok")
                or SimpleNamespace(executed=True, recovery_needed=False, cancelled=False)
            )
        ),
        box_ai=True,
        sample_store=store,
    )
    flow.run_player_turn_step()
    assert executed_calls == ["ok"]
    record_live_anomaly("box_ocr_glitch", "C:\\Users\\counter\\AppData\\HSAng.exe RivalKing#8899", turn=3, store=store)
    sum_box = finalize_live_match(won=True, store=store)
    assert sum_box is not None
    m_box = sum_box["match_id"]

    # Channel 3: Built-in Rule / Open SDK via ProtocolEngineBridge
    from hpc_operator.runtime.sdk_host import build_sdk_decision_engine

    bridge = build_sdk_decision_engine("rule:tempo", sample_store=store, report=lambda _: None)
    st_sdk = _make_fake_strategy_state(gen=12, turn=4, rev=301)
    actions, _ = bridge.plan(st_sdk, 0)
    assert len(actions) >= 1
    bridge.reset_game(won=True)
    bridge.close()

    all_matches = store.query_matches(limit=20)
    assert all_matches["total"] == 3
    channels_seen = {m["channel"] for m in all_matches["items"]}
    assert channels_seen == {"hearthpilot", "hsbox", "sdk"}

    # Hard-case filter must catch m_pilot (-31% winrate drop) & m_box (anomaly_count=1)
    hard_matches = store.query_matches(hard_cases_only=True)
    hard_ids = {m["match_id"] for m in hard_matches["items"]}
    assert m_pilot in hard_ids
    assert m_box in hard_ids

    # Card search filter must find Fireball ("火球术" / "CS2_029")
    card_hits = store.query_matches(card_query="火球术")
    assert card_hits["total"] >= 2

    # Batch export all 3 matches into a redacted .zip and audit every file inside!
    zip_out = tmp_path / "exported_bundle.zip"
    exp = store.export_matches_zip([m["match_id"] for m in all_matches["items"]], output_path=zip_out)
    assert exp["ok"] is True
    assert exp["match_count"] == 3
    assert exp["redaction_clean"] is True
    assert zip_out.is_file()

    forbidden_substrings = (
        "SecretHero#12345",
        "SecretHero",
        "RivalKing#8899",
        "RivalKing",
        "BoxPlayer#5566",
        "/Users/counter",
        "C:\\Users\\counter",
        "sk-abcdef1234567890abcdef",
        "203.0.113.88",
    )
    with zipfile.ZipFile(zip_out, "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "README_AI_REVIEW.md" in names
        for name in names:
            content = zf.read(name).decode("utf-8")
            assert verify_text_redacted(content) == [], f"Redaction leak in {name}"
            for secret in forbidden_substrings:
                assert secret not in content, f"PII '{secret}' leaked in {name}!"

    # Test Zero-API AI Agent Prompt + analysis.jsonl import + Benchmark check + Training handoff
    assert m_pilot is not None
    prompt_res = store.build_ai_review_prompt(m_pilot, template="lethal_and_order")
    assert prompt_res["ok"] is True
    for secret in forbidden_substrings:
        assert secret not in prompt_res["prompt"]

    analysis_payload = json.dumps(
        {
            "match_id": m_pilot,
            "attribution": "strategy_value",
            "key_turn": 7,
            "add_to_benchmark": True,
            "root_cause": "T6 未能计算手牌直伤与下回合抽牌斩杀概率",
            "recommended_play": "优先压低对方血线至火球斩杀区间",
        },
        ensure_ascii=False,
    )
    imp_res = store.import_analysis_jsonl(analysis_payload)
    assert imp_res["ok"] is True
    assert imp_res["updated"] == 1

    bench_res = store.run_benchmark_check(strategy_key="rule:tempo")
    assert bench_res["ok"] is True
    assert bench_res["total_cases"] == 1

    handoff = store.get_training_handoff(m_pilot)
    assert handoff["ok"] is True
    assert handoff["my_class"] == "MAGE"
    assert bool(handoff["my_deck_code"])


def test_offline_power_log_streaming_import_and_dedup_and_rpc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify streaming Power.log import reconstructs steps, infers deck codes, deduplicates, and serves via RPC."""
    fixture_log = REPO_ROOT / "tests" / "fixtures" / "standard_cthun_druid_match.power.log"
    assert fixture_log.is_file()

    sample_dir = tmp_path / "rpc_samples"
    monkeypatch.setenv("HPC_SAMPLE_LIBRARY_DIR", str(sample_dir))

    store = SampleLibraryStore(root_dir=sample_dir)
    first_import = import_power_log_file(fixture_log, store=store, max_games=5, evaluate_strategy="rule:tempo")
    assert first_import["ok"] is True
    assert first_import["imported_count"] >= 1

    # Second import of the exact same Power.log must deduplicate cleanly via content_hash
    second_import = import_power_log_file(fixture_log, store=store, max_games=5)
    assert second_import["ok"] is True
    assert second_import["imported_count"] == 0
    assert second_import["deduplicated_count"] >= 1

    # Test RPC router dispatch end-to-end
    from engine import rpc_server

    data_list, code_list = rpc_server.dispatch_request("GET", "/api/samples", {"limit": "10"}, None)
    assert code_list == 200
    assert data_list["ok"] is True
    assert data_list["total"] >= 1
    first_mid = data_list["items"][0]["match_id"]

    data_det, code_det = rpc_server.dispatch_request("GET", "/api/samples/detail", {"id": first_mid}, None)
    assert code_det == 200
    assert data_det["ok"] is True
    assert len(data_det["sample"]["steps"]) >= 1

    data_ann, code_ann = rpc_server.dispatch_request(
        "POST",
        "/api/samples/annotate",
        None,
        {"match_id": first_mid, "starred": True, "notes": "离线导入回归校验"},
    )
    assert code_ann == 200
    assert data_ann["sample"]["starred"] is True

    # Verify Mulligan SendChoices m_chosenEntities were parsed into the MULLIGAN step (not empty)
    mulligan_steps = [s for s in data_det["sample"]["steps"] if s.get("phase") == "MULLIGAN"]
    assert len(mulligan_steps) >= 1
    assert "激活" in mulligan_steps[0]["action_text"]
    assert "按手牌提交" not in mulligan_steps[0]["action_text"]


def test_p0_path_traversal_and_sibling_prefix_blocked(tmp_path: Path) -> None:
    """P0-1: Malicious rel_dir (prefix collision or root '.') must never delete outside matches_dir."""
    import sqlite3

    store = SampleLibraryStore(root_dir=tmp_path / "sec_lib")
    st = _make_fake_strategy_state(gen=1, turn=3, rev=1)
    mid_legit = record_pilot_step(state=st, strategy_key="hearthpilot:打脸法", deck_name="打脸法", action_text="合法对局", store=store)
    assert mid_legit is not None
    finalize_live_match(won=True, store=store)

    victim_dir = store.root_dir / "matches_victim"
    victim_dir.mkdir(parents=True, exist_ok=True)
    sentinel = victim_dir / "keep.txt"
    sentinel.write_text("do-not-delete", encoding="utf-8")

    # Inject tampered rel_dir rows simulating prefix collision & root wipe
    with sqlite3.connect(str(store.db_path)) as conn:
        conn.execute(
            "INSERT INTO matches (match_id, created_at, updated_at, channel, rel_dir) VALUES (?, 1.0, 1.0, 'hearthpilot', ?)",
            ("m_evil_sibling", "../matches_victim"),
        )
        conn.execute(
            "INSERT INTO matches (match_id, created_at, updated_at, channel, rel_dir) VALUES (?, 2.0, 2.0, 'hearthpilot', ?)",
            ("m_evil_root", "."),
        )
        conn.commit()

    store.delete_matches(["m_evil_sibling", "m_evil_root"], allow_starred=True)
    assert sentinel.is_file(), "Prefix-collision traversal deleted sibling directory!"
    assert store.matches_dir.is_dir(), "Root '.' traversal wiped matches_dir!"
    # Legitimate match must remain completely intact
    legit_detail = store.get_match_detail(mid_legit)
    assert legit_detail is not None and len(legit_detail["steps"]) == 1

    # Deleting legitimate match must also prune its empty YYYYMMDD parent directory
    store.delete_matches([mid_legit], allow_starred=True)
    assert list(store.matches_dir.iterdir()) == []


def test_p0_pii_strategy_label_double_backslash_and_blocking_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0-2: Private deck names in strategy_label, JSON-escaped Windows paths, and leak-blocking gate."""
    from hpc_operator.telemetry.sample_library import store as store_mod

    store = SampleLibraryStore(root_dir=tmp_path / "pii_lib")
    st = _make_fake_strategy_state(gen=2, turn=5, rev=10)
    mid = record_pilot_step(
        state=st,
        strategy_key="hearthpilot:张三私密冲分德",
        deck_name="张三私密冲分德",
        action_text=r"日志路径 C:\\Users\\ZhangSan\\Documents\\secret.txt 对手 孤勇者阿明",
        winrate=52.0,
        store=store,
    )
    assert mid is not None
    log_state_mock = SimpleNamespace(
        player_names={"1": "本地玩家甲", "2": "孤勇者阿明"},
        my_name="本地玩家甲",
        oppo_name="孤勇者阿明",
        my_player_id="1",
        oppo_player_id="2",
        entity_dict={},
    )
    finalize_live_match(won=True, log_state=log_state_mock, store=store)

    # 1. Verify JSON-escaped double-backslash Windows path is caught by verify_text_redacted
    assert verify_text_redacted('{"p": "C:\\\\Users\\\\ZhangSan\\\\x.log"}') != []

    # 2. Verify private deck name & bare player name & double-backslash path never leak in prompt or zip
    prompt_res = store.build_ai_review_prompt(mid)
    assert prompt_res["ok"] is True
    for leaked in ("张三私密冲分德", "ZhangSan", "孤勇者阿明"):
        assert leaked not in prompt_res["prompt"], f"{leaked} leaked in AI prompt!"

    zip_path = tmp_path / "clean_export.zip"
    exp = store.export_matches_zip([mid], output_path=zip_path)
    assert exp["ok"] is True
    assert exp["redaction_clean"] is True
    with zipfile.ZipFile(zip_path, "r") as zf:
        for name in zf.namelist():
            body = zf.read(name).decode("utf-8")
            for leaked in ("张三私密冲分德", "ZhangSan", "孤勇者阿明"):
                assert leaked not in body, f"{leaked} leaked in {name}!"

    # 3. Verify blocking gate aborts zip creation if verify_text_redacted flags a leak
    monkeypatch.setattr(store_mod, "verify_text_redacted", lambda _txt: ["simulated_leak"])
    blocked_zip = tmp_path / "blocked_export.zip"
    blocked = store.export_matches_zip([mid], output_path=blocked_zip)
    assert blocked["ok"] is False
    assert blocked["redaction_clean"] is False
    assert not blocked_zip.exists()


def test_p1_low_winrate_scale_channel_fallback_and_box_dom_detection(tmp_path: Path) -> None:
    """P1-2/P1-3/P1-4/P1-8: 0.8% winrate stays 0.8%, fallback doesn't split match, BoxApi is DOM, weapon has durability."""
    store = SampleLibraryStore(root_dir=tmp_path / "p1_lib")
    st1 = _make_fake_strategy_state(gen=77, turn=6, rev=10)
    st1.my_weapon = SimpleNamespace(card_id="CS2_106", attack=3, durability=2, damage=0)
    st1.box_context = {"win_rate": 12.0, "deck_name": "打脸法"}

    # Step 1 via HSBox, Step 2 via HearthPilot fallback in the EXACT same game generation=77
    m1 = record_box_step(
        state=st1,
        action_text_override="使用1号位火球术",
        box_mode="dom",
        store=store,
    )
    st2 = _make_fake_strategy_state(gen=77, turn=7, rev=11)
    m2 = record_pilot_step(
        state=st2,
        strategy_key="hearthpilot:打脸法",
        deck_name="打脸法",
        action_text="结束回合",
        winrate=0.8,  # 0.8% must NEVER be multiplied by 100 into 80.0%!
        store=store,
    )
    assert m1 is not None and m1 == m2, "Fallback channel switch must stay in the same match!"
    summary = finalize_live_match(won=False, source_mode="auto", store=store)
    assert summary is not None
    assert summary["steps_count"] == 2
    assert summary["final_winrate"] == 0.8
    assert summary["max_winrate_drop"] == 11.2
    assert "fallback_triggered" in summary["quality_tags"]

    det = store.get_match_detail(m1)
    assert det is not None
    w = det["steps"][0]["board"]["me"]["weapon"]
    assert w["atk"] == 3 and w["hp"] == 2 and w["durability"] == 2

    # P1-4: BoxApiRecommendationReader must be detected as "dom", not "ocr"
    class BoxApiRecommendationReader:
        def read_dom_text(self):
            return ""

    flow = RecommendationFlow(
        capture=SimpleNamespace(),
        reader=BoxApiRecommendationReader(),
        parser=SimpleNamespace(),
        state_supplier=lambda: (st1, 10),
        adapter=lambda _p, _s: None,
        validator=SimpleNamespace(),
        controller=SimpleNamespace(),
        box_ai=True,
        sample_store=store,
    )
    assert flow._detect_box_mode(SimpleNamespace(backend="box_dom")) == "dom"
    assert flow._detect_box_mode() == "dom"


def test_compliance_log_classifier_handles_new_pacing_and_early_stop_terms() -> None:
    """Verify updated AI-evaluation terminology classifies & folds cleanly."""
    from hpc_operator.core.adapters.diag.codes import classify_legacy_message
    from hpc_operator.telemetry.action_feed import _is_exec_line, _is_noise_row
    from hpc_operator.telemetry.log_classifier import classify_log_entry

    lvl, code, noise = classify_legacy_message("[SYS] 交互节拍 延时 1.2s 后（步间缓冲与盘面采样）")
    assert lvl == "DEBUG" and code == "noise.human_like" and noise is True

    lvl2, code2, noise2 = classify_legacy_message("[SYS] 早停阈值检测：AI胜率 45.0%（阈值 20%，未低于阈值，连续计数清零）")
    assert lvl2 == "DEBUG" and code2 == "noise.surrender_clear" and noise2 is True

    assert _is_noise_row("交互节拍 延时 1.2s 后（步间缓冲与盘面采样）") is True
    assert _is_exec_line("交互节拍 延时 1.2s 后（步间缓冲与盘面采样）") is True
    entry = classify_log_entry("SYS", "[SYS] 交互节拍 延时 1.2s 后（回合初盘面稳定）")
    assert entry["is_noise"] is True and entry["fold_key"] == "HUMAN_DELAY"


def test_clear_all_matches_protects_starred_by_default_and_clears_all_when_requested(
    tmp_path: Path, monkeypatch
) -> None:
    """Verify clear_all_matches and POST /api/samples/clear remove disk files and respect include_protected."""
    from engine import rpc_server, samples as samples_api

    store = SampleLibraryStore(root_dir=tmp_path / "sample_lib")
    monkeypatch.setattr(samples_api, "get_sample_library", lambda: store)

    # Archive 3 matches: 1 plain, 1 starred, 1 benchmark
    def _add_match(gen: int, won: bool) -> str:
        st = _make_fake_strategy_state(gen=gen, turn=4, rev=gen * 10)
        mid = record_pilot_step(
            state=st,
            source_mode="auto",
            strategy_key="hearthpilot:打脸法",
            deck_name="打脸法",
            action_text="结束回合",
            winrate=52.0,
            store=store,
        )
        assert mid is not None
        finalize_live_match(won=won, source_mode="auto", store=store)
        return mid

    m_plain = _add_match(1, False)
    m_star = _add_match(2, True)
    m_bench = _add_match(3, False)
    store.update_match_annotations(m_star, starred=True)
    store.update_match_annotations(m_bench, in_benchmark=True)

    assert store.storage_stats()["total_matches"] == 3

    # 1) Default clear_all via RPC preserves starred & benchmark
    body1, code1 = rpc_server.dispatch_request(
        "POST", "/api/samples/clear", body={"include_protected": False}
    )
    assert code1 == 200 and body1["ok"] is True
    assert body1["deleted"] == 1
    assert body1["skipped_protected"] == 2
    assert body1["stats"]["total_matches"] == 2
    assert store.get_match_detail(m_plain) is None
    assert store.get_match_detail(m_star) is not None
    assert store.get_match_detail(m_bench) is not None

    # 2) Clear with include_protected=True wipes all remaining matches
    body2, code2 = rpc_server.dispatch_request(
        "POST", "/api/samples/clear", body={"include_protected": True}
    )
    assert code2 == 200 and body2["ok"] is True
    assert body2["deleted"] == 2
    assert body2["skipped_protected"] == 0
    assert body2["stats"]["total_matches"] == 0
    assert store.get_match_detail(m_star) is None
    assert store.get_match_detail(m_bench) is None


def _make_ongoing_midgame_power_log(src_fixture: Path, dst_log: Path) -> tuple[int, str, str]:
    """Build an ongoing mid-game `Power.log` with Mulligan (T0) + PLAY blocks (T3, T5) stopping at T7."""
    from hpc_operator.telemetry.sample_library.importer import (
        find_create_game_offsets,
        parse_power_log_game_slice,
    )

    lines_out: list[str] = []
    injected = False
    for raw in src_fixture.read_text(encoding="utf-8").splitlines():
        if not injected and "TAG_CHANGE Entity=GameEntity tag=TURN value=7" in raw:
            lines_out.extend(
                [
                    "D 23:00:12.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=TURN value=3 ",
                    "D 23:00:12.0000001 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=[entityName=激活 id=31 zone=HAND zonePos=1 cardId=CORE_EX1_169 player=1] EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1 ",
                    "D 23:00:12.0000002 GameState.DebugPrintPower() - BLOCK_END",
                    "D 23:00:18.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=TURN value=5 ",
                    "D 23:00:18.0000001 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=[entityName=野性成长 id=32 zone=HAND zonePos=2 cardId=EDR_270 player=1] EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1 ",
                    "D 23:00:18.0000002 GameState.DebugPrintPower() - BLOCK_END",
                ]
            )
            injected = True
        lines_out.append(raw)
    dst_log.write_text("\n".join(lines_out) + "\n", encoding="utf-8")
    offs = find_create_game_offsets(dst_log, max_games=1)
    assert offs
    parsed = parse_power_log_game_slice(dst_log, offs[0][0], offs[0][1])
    assert parsed["is_end"] is False
    assert len(parsed["steps"]) >= 3
    return int(parsed["cur_turn"] or 7), str(parsed["my_class"]), str(parsed["opp_class"])


def test_mid_game_live_join_backfills_early_turns_from_ongoing_power_log(tmp_path: Path) -> None:
    """Starting live capture mid-match automatically backfills Mulligan & Turn-1+ prefix from active Power.log."""
    fixture_log = REPO_ROOT / "tests" / "fixtures" / "standard_cthun_druid_match.power.log"
    ongoing_log = tmp_path / "ongoing_midgame.power.log"
    cur_turn, my_cls, opp_cls = _make_ongoing_midgame_power_log(fixture_log, ongoing_log)
    join_turn = max(5, cur_turn)

    store = SampleLibraryStore(root_dir=tmp_path / "bf_lib", power_log_path=ongoing_log)
    st = _make_fake_strategy_state(gen=1, turn=join_turn, rev=88)
    st.my_hero.hero_class = my_cls
    st.my_hero.card_id = ""
    st.oppo_hero.hero_class = opp_cls
    st.oppo_hero.card_id = ""

    mid = record_pilot_step(
        state=st,
        strategy_key="hearthpilot:主厨德",
        deck_name="主厨德",
        action_text="使用英雄技能",
        winrate=61.5,
        store=store,
    )
    assert mid is not None
    summary = finalize_live_match(won=True, source_mode="auto", store=store)
    assert summary is not None
    assert "backfilled_prefix" in summary["quality_tags"]
    assert "mid_game_join" not in summary["quality_tags"]

    det = store.get_match_detail(mid)
    assert det is not None
    steps = det["steps"]
    assert len(steps) >= 4
    # Step 1 is the backfilled Mulligan / Turn-1 action rather than jumping directly to join_turn!
    assert steps[0]["step_index"] == 1
    assert steps[0]["phase"] == "MULLIGAN" or steps[0]["turn"] <= 2
    assert steps[-1]["action_text"] == "使用英雄技能"
    assert steps[-1]["winrate"] == 61.5
    assert [s["step_index"] for s in steps] == list(range(1, len(steps) + 1))


def test_hot_restart_resumes_incomplete_first_half_into_single_complete_match(tmp_path: Path) -> None:
    """When a session stops/restarts mid-match, resuming merges the INCOMPLETE first half without splitting."""
    fixture_log = REPO_ROOT / "tests" / "fixtures" / "standard_cthun_druid_match.power.log"
    ongoing_log = tmp_path / "ongoing_resume.power.log"
    cur_turn, my_cls, opp_cls = _make_ongoing_midgame_power_log(fixture_log, ongoing_log)
    resume_turn = max(5, cur_turn)

    store = SampleLibraryStore(root_dir=tmp_path / "resume_lib", power_log_path=ongoing_log)

    # First half: live recording at T1, then interrupted/restarted as INCOMPLETE
    st_t1 = _make_fake_strategy_state(gen=1, turn=1, rev=10)
    st_t1.my_hero.hero_class = my_cls
    st_t1.my_hero.card_id = ""
    st_t1.oppo_hero.hero_class = opp_cls
    st_t1.oppo_hero.card_id = ""
    mid_first = record_pilot_step(
        state=st_t1,
        strategy_key="hearthpilot:主厨德",
        deck_name="主厨德",
        action_text="打出激活",
        winrate=57.2,
        store=store,
    )
    assert mid_first is not None
    finalize_live_match(result="INCOMPLETE", source_mode="auto", store=store)
    assert store.storage_stats()["total_matches"] == 1

    # Second half (e.g. after backend hot-reload): resumes on `resume_turn` with new gen=1 session
    st_resume = _make_fake_strategy_state(gen=2, turn=resume_turn, rev=99)
    st_resume.my_hero.hero_class = my_cls
    st_resume.my_hero.card_id = ""
    st_resume.oppo_hero.hero_class = opp_cls
    st_resume.oppo_hero.card_id = ""
    mid_second = record_pilot_step(
        state=st_resume,
        strategy_key="hearthpilot:主厨德",
        deck_name="主厨德",
        action_text="结束回合",
        winrate=66.4,
        store=store,
    )
    assert mid_second is not None
    summary = finalize_live_match(won=True, source_mode="auto", store=store)
    assert summary is not None

    # The temporary INCOMPLETE split fragment must be superseded into 1 unified WON match
    assert store.storage_stats()["total_matches"] == 1
    assert store.get_match_detail(mid_first) is None

    det = store.get_match_detail(mid_second)
    assert det is not None
    assert det["result"] == "WON"
    assert "resumed_session" in det["quality_tags"]
    assert any(s.get("winrate") == 57.2 for s in det["steps"])
    assert det["steps"][-1]["winrate"] == 66.4
    assert det["steps"][0]["turn"] <= 1


def test_opponent_action_observer_captures_hidden_hand_play_attack_and_end_turn(tmp_path: Path) -> None:
    """Power.log importer and OpponentActionObserver must capture opponent plays (resolved via SHOW_ENTITY), attacks & end turn."""
    from hpc_operator.telemetry.sample_library.importer import (
        find_create_game_offsets,
        parse_power_log_game_slice,
    )

    src_fixture = REPO_ROOT / "tests" / "fixtures" / "standard_cthun_druid_match.power.log"
    dst_log = tmp_path / "opp_turns.power.log"
    lines_out: list[str] = []
    injected = False
    for raw in src_fixture.read_text(encoding="utf-8").splitlines():
        if not injected and "TAG_CHANGE Entity=GameEntity tag=TURN value=7" in raw:
            lines_out.extend(
                [
                    # Opponent (player=2) plays a hidden card from hand revealed via SHOW_ENTITY, then ends turn
                    "D 23:00:14.9000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=999 CardID=",
                    "D 23:00:14.9000001 GameState.DebugPrintPower() -     tag=CONTROLLER value=2",
                    "D 23:00:14.9000002 GameState.DebugPrintPower() -     tag=ZONE value=HAND",
                    "D 23:00:15.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=TURN value=4 ",
                    "D 23:00:15.0000001 GameState.DebugPrintPower() - TAG_CHANGE Entity=2 tag=CURRENT_PLAYER value=0 ",
                    "D 23:00:15.0000002 GameState.DebugPrintPower() - TAG_CHANGE Entity=3 tag=CURRENT_PLAYER value=1 ",
                    "D 23:00:15.1000000 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=999 zone=HAND zonePos=1 cardId= player=2] EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1 ",
                    "D 23:00:15.1000001 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=999 zone=HAND zonePos=1 cardId= player=2] CardID=CS2_029",
                    "D 23:00:15.1000002 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL",
                    "D 23:00:15.1000003 GameState.DebugPrintPower() - BLOCK_END",
                    "D 23:00:16.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_END ",
                ]
            )
            injected = True
        lines_out.append(raw)
    dst_log.write_text("\n".join(lines_out) + "\n", encoding="utf-8")

    offs = find_create_game_offsets(dst_log, max_games=1)
    assert offs
    parsed = parse_power_log_game_slice(dst_log, offs[0][0], offs[0][1])
    opp_steps = [s for s in parsed["steps"] if s.get("phase") == "OPP_ACTION"]
    assert opp_steps, "Expected OPP_ACTION steps to be captured from Power.log"
    play_steps = [s for s in opp_steps if s.get("action_type") == "OPP_PLAY_CARD"]
    assert play_steps, "Expected hidden opponent hand card play to be captured"
    assert play_steps[0]["extra"]["card_id"] == "CS2_029"
    assert "对手打出" in play_steps[0]["action_text"]
    assert "CS2_029" in parsed["opp_seen_cards"]
    assert "CS2_029" not in parsed["played_cards"]
    assert any(s.get("action_type") == "OPP_END_TURN" for s in opp_steps)

