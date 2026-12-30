"""Comprehensive Protocol v1.1, authoritative `DebugPrintOptions`, zero-fallback `AgentTurnBroker`,
private portless IPC, and `hpc mcp` end-to-end verification tests."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpc_protocol import (
    PROTOCOL_SCHEMA_VERSION,
    CardEntityView,
    DecisionSubmission,
    EntityRef,
    GameAction,
    GameObservation,
    PlayerSideView,
    ProtocolActionError,
)

from hpc_operator.actuator.flow.mulligan_flow import MulliganFlow, MulliganStatus
from hpc_operator.core.adapters.legacy import recommendation as legacy_rec
from hpc_operator.core.domain.recommendation import ActionKind
from hpc_operator.mcp.tools import HpcMcpToolset
from hpc_operator.perception import config, log_op, log_state
from hpc_operator.perception.observation_adapter import (
    game_action_to_proposed_action,
    observation_from_strategy_state,
    validate_and_adapt_game_action,
)
from hpc_operator.perception.strategy import StrategyState
from hpc_operator.runtime import sdk_host
from hpc_operator.runtime.agent_broker import AgentTurnBroker, InteractiveAgentStrategyProvider
from hpc_operator.runtime.bridge import ProtocolEngineBridge
from hpc_operator.runtime.local_ipc import LocalEngineIpcClient, LocalEngineIpcServer
from hpc_operator.telemetry.sample_library.store import SampleLibraryStore

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_protocol_v1_1_authoritative_power_options_cthun_and_spells():
    """Replays `standard_cthun_druid_match.power.log` to verify exact `DebugPrintOptions` legal actions."""
    assert PROTOCOL_SCHEMA_VERSION == "1.1"
    fixture = REPO_ROOT / "tests" / "fixtures" / "standard_cthun_druid_match.power.log"
    st = log_state.LogState()
    st.my_player_id = "1"
    st.oppo_player_id = "2"

    obs_at_id2 = None
    obs_at_id3 = None
    lines = fixture.read_text(encoding="utf-8").splitlines()
    for idx, line in enumerate(lines):
        rec = log_op.parse_line(line)
        if rec is not None:
            log_state.update_state(st, rec)
        # Line 90 finishes options id=2 (Innervate + Wild Growth + Minion + Hero Power)
        if "id=13 zone=PLAY zonePos=0 cardId=CS2_017" in line and "DebugPrintOptions" in line:
            snap2 = StrategyState(st)
            obs_at_id2 = observation_from_strategy_state(snap2)
        # Line 115 finishes options id=3 (C'Thun 4 subOptions + Minion attack targets)
        if "target 1 entity=[entityName=冰风雪人 id=41" in line and "DebugPrintOptions" in line:
            snap3 = StrategyState(st)
            obs_at_id3 = observation_from_strategy_state(snap3)

    assert obs_at_id2 is not None
    assert obs_at_id2.legal_actions_source == "power_options"
    # Untargeted spells Innervate (CORE_EX1_169) and Wild Growth (EDR_270) MUST NOT have bogus targets!
    spell_plays = [
        a for a in (obs_at_id2.legal_actions or ())
        if a.type == "PLAY_CARD" and a.source and a.source.card_id in ("CORE_EX1_169", "EDR_270")
    ]
    assert len(spell_plays) == 2
    assert all(a.target is None for a in spell_plays)

    assert obs_at_id3 is not None
    assert obs_at_id3.legal_actions_source == "power_options"
    legal3 = obs_at_id3.legal_actions or ()

    # C'Thun (id=33, BE_013) has 4 sub-abilities; BE_013t6 targets enemy Yeti (id=41)
    cthun_acts = [a for a in legal3 if a.type == "ACTIVATE_OBJECT" and a.source and a.source.card_id == "BE_013"]
    cthun_cids = {a.choice_card_id for a in cthun_acts}
    assert cthun_cids == {"BE_013t1", "BE_013t2", "BE_013t6", "BE_013t4"}
    glare = next(a for a in cthun_acts if a.choice_card_id == "BE_013t6")
    assert glare.target is not None and glare.target.entity_id == 41 and glare.target.zone == "ENEMY_BOARD"

    # Verify Old God `choice_card_id` maps cleanly to `ActionKind.USE_MINION_ABILITY` and passes `adapt_action`
    # EVEN WHEN `DebugPrintOptions` reorders subOptions!
    snap3_live = (obs_at_id3.metadata or {})["legacy_strategy_state"]
    proposed_glare = game_action_to_proposed_action(glare, snap3_live)
    assert proposed_glare is not None
    assert proposed_glare.action == ActionKind.USE_MINION_ABILITY
    assert proposed_glare.choice_card_id == "BE_013t6"
    adapted_glare = legacy_rec.adapt_action(proposed_glare, snap3_live)
    assert adapted_glare.postcondition == "ability_used"

    # Minion BE_204 (id=34) has exact 2 attack targets: enemy hero (id=12) and Yeti (id=41)
    attacks = [a for a in legal3 if a.type == "ATTACK" and a.source and a.source.entity_id == 34]
    assert {a.target.zone for a in attacks if a.target} == {"ENEMY_HERO", "ENEMY_BOARD"}


def test_mulligan_full_combinations_coin_protection_and_zero_click_pending():
    """Verifies 2^4=16 mulligan options (Coin excluded), Coin rejection, and zero-click pending wait."""
    hand = (
        CardEntityView(slot=0, entity_id=11, card_id="CS2_029", name_zh="火球术", cost=4),
        CardEntityView(slot=1, entity_id=12, card_id="CS2_024", name_zh="寒冰箭", cost=2),
        CardEntityView(slot=2, entity_id=13, card_id="CS2_172", name_zh="迅猛龙", cost=2),
        CardEntityView(slot=3, entity_id=14, card_id="CS2_182", name_zh="雪人", cost=4),
        CardEntityView(slot=4, entity_id=15, card_id="GAME_005", name_zh="幸运币", cost=0, is_coin=True),
    )
    obs = GameObservation(
        phase="MULLIGAN",
        turn=0,
        is_my_turn=True,
        me=PlayerSideView(player_id=1, hero_class="MAGE", hand=hand, hand_count=5),
        opponent=PlayerSideView(player_id=2, hero_class="WARRIOR"),
    )
    from hpc_operator.perception.observation_adapter import enumerate_legal_actions

    legal = enumerate_legal_actions(obs)
    assert len(legal) == 16  # 2^4 replaceable cards; Coin is never in replace_slots
    assert all(4 not in (a.replace_slots or ()) for a in legal)

    obs_with_legal = GameObservation(**{**obs.__dict__, "legal_actions": legal})
    # Trying to replace Coin slot 4 MUST raise ILLEGAL_ACTION
    with pytest.raises(ProtocolActionError) as exc_info:
        DecisionSubmission(
            action=GameAction.keep_mulligan((0, 1, 2, 3), replace_slots=(4,))
        ).resolve_trace(obs_with_legal)
    assert exc_info.value.error_code == "ILLEGAL_ACTION"

    # MulliganFlow.run_local MUST NOT click confirm when chooser returns None (waiting for external Agent)!
    clicks: list[str] = []
    fake_executor = SimpleNamespace(
        replace_starting_card=lambda idx, cnt: clicks.append(f"replace:{idx}/{cnt}"),
        commit_choose_card=lambda: clicks.append("commit"),
        cancel_click=lambda: None,
    )
    raw_cards = [
        SimpleNamespace(card_id="CS2_029", entity_id="11", is_coin=False),
        SimpleNamespace(card_id="CS2_024", entity_id="12", is_coin=False),
        SimpleNamespace(card_id="CS2_172", entity_id="13", is_coin=False),
    ]
    fake_state = SimpleNamespace(
        is_end=False,
        game_num_turns_in_play=0,
        game_generation=1,
        my_hand_cards=raw_cards,
    )
    flow = MulliganFlow(
        executor=fake_executor,
        action_supplier=lambda: None,
        state_supplier=lambda: fake_state,
        confirm_ready=lambda: True,
        local_chooser=lambda _st: None,
    )
    m_res = flow.run_local()
    assert m_res.status == MulliganStatus.CONCEDE
    assert m_res.diagnostics == "waiting_agent_mulligan"
    assert clicks == []  # ZERO mouse clicks!


def test_assemble_2x2_and_entity_drift_and_dual_trade_option():
    """Verifies 2x2 Assemble routing, `ENTITY_DRIFTED` protection, and 6-cost Tradeable at 2 mana."""
    # 1) 2x2 Assemble panel (BE_087) -> choice_kind == "ASSEMBLE" -> ActionKind.ASSEMBLE_CHOICE
    asm_state = SimpleNamespace(
        is_end=False,
        is_my_turn=True,
        game_step="MAIN_ACTION",
        game_num_turns_in_play=5,
        game_generation=1,
        log_revision=50,
        general_choice_seq=2,
        discover_choice_count=4,
        general_choice_source_card_id="BE_087",
        general_choice_cards={0: "TIME_100", 1: "TIME_100", 2: "CS3_025", 3: "CS3_025"},
        general_choice_entity_ids={0: "801", 1: "802", 2: "803", 3: "804"},
        my_total_mana=5,
        my_used_mana=0,
        my_temp_mana=0,
        my_last_mana=5,
        my_hand_cards=[],
        my_minions=[],
        my_locations=[],
        oppo_minions=[],
        oppo_locations=[],
        my_hero=SimpleNamespace(entity_id="64", health=30, max_health=30, damage=0, armor=0, attack=0),
        oppo_hero=SimpleNamespace(entity_id="66", health=30, max_health=30, damage=0, armor=0, attack=0),
    )
    asm_obs = observation_from_strategy_state(asm_state)
    assert asm_obs.phase == "CHOICE"
    assert asm_obs.choice_kind == "ASSEMBLE"
    pa_asm = game_action_to_proposed_action(GameAction.choose_option(2, choice_card_id="CS3_025"), asm_state)
    assert pa_asm is not None
    assert pa_asm.action == ActionKind.ASSEMBLE_CHOICE
    assert pa_asm.source is not None and pa_asm.source.kind == "assemble_slot" and pa_asm.source.index == 3

    # 2) Entity drift rejection: card entity_id=999 vanished from hand -> raises ENTITY_DRIFTED (zero blind click)
    live_card = SimpleNamespace(
        entity_id="101",
        card_id="CS2_029",
        name="火球术",
        cardtype="SPELL",
        current_cost=4,
        zone_pos=1,
    )
    play_state = SimpleNamespace(
        is_end=False,
        is_my_turn=True,
        game_step="MAIN_ACTION",
        game_num_turns_in_play=4,
        game_generation=1,
        log_revision=60,
        my_total_mana=4,
        my_used_mana=0,
        my_temp_mana=0,
        my_last_mana=4,
        my_hand_cards=[live_card],
        my_minions=[],
        my_locations=[],
        oppo_minions=[],
        oppo_locations=[],
        my_hero=SimpleNamespace(entity_id="64", health=30, max_health=30, damage=0, armor=0, attack=0),
        oppo_hero=SimpleNamespace(entity_id="66", health=30, max_health=30, damage=0, armor=0, attack=0),
    )
    play_obs = observation_from_strategy_state(play_state)
    # Remove card from live state after observation was captured
    play_state.my_hand_cards = []
    with pytest.raises(ProtocolActionError) as drift_exc:
        validate_and_adapt_game_action(
            GameAction.play_card(0, entity_id=101, card_id="CS2_029"),
            play_obs,
            play_state,
        )
    assert drift_exc.value.error_code == "ENTITY_DRIFTED"

    # 3) 6-cost Tradeable minion at 2 mana with 1 playable option + 1 REQ_ENOUGH_MANA option -> ONLY TRADE_CARD!
    st = log_state.LogState()
    st.my_player_id = "1"
    for ln in (
        "D 01:00:00.0000000 GameState.DebugPrintOptions() - id=10",
        "D 01:00:00.0000001 GameState.DebugPrintOptions() -   option 1 type=POWER mainEntity=[entityName=重甲战马 id=55 zone=HAND zonePos=1 cardId=SW_097 player=1] error=NONE errorParam=",
        "D 01:00:00.0000002 GameState.DebugPrintOptions() -   option 2 type=POWER mainEntity=[entityName=重甲战马 id=55 zone=HAND zonePos=1 cardId=SW_097 player=1] error=REQ_ENOUGH_MANA errorParam=",
    ):
        log_state.update_state(st, log_op.parse_line(ln))
    trade_card = SimpleNamespace(
        entity_id="55",
        card_id="SW_097",
        name="重甲战马",
        cardtype="MINION",
        current_cost=6,
        tradeable=True,
        zone_pos=1,
    )
    trade_state = SimpleNamespace(
        is_end=False,
        is_my_turn=True,
        game_step="MAIN_ACTION",
        game_num_turns_in_play=2,
        game_generation=1,
        log_revision=20,
        my_total_mana=2,
        my_used_mana=0,
        my_temp_mana=0,
        my_last_mana=2,
        my_deck_card_num=24,
        my_hand_cards=[trade_card],
        my_minions=[],
        my_locations=[],
        oppo_minions=[],
        oppo_locations=[],
        my_hero=SimpleNamespace(entity_id="64", health=30, max_health=30, damage=0, armor=0, attack=0),
        oppo_hero=SimpleNamespace(entity_id="66", health=30, max_health=30, damage=0, armor=0, attack=0),
        power_options=st.power_options,
    )
    trade_obs = observation_from_strategy_state(trade_state)
    assert [a.type for a in (trade_obs.legal_actions or ())] == ["TRADE_CARD", "END_TURN"]


def test_agent_turn_broker_zero_fallback_stale_revision_and_abort():
    """Proves `AgentTurnBroker` never invokes fallback bots, preserves token across slices, and rejects stale tokens."""
    broker = AgentTurnBroker(wait_slice_sec=0.08)
    provider = InteractiveAgentStrategyProvider(broker=broker, mode="actuate", slice_sec=0.08)
    bridge = ProtocolEngineBridge(provider, strategy_key="agent:interactive", report=lambda _: None)

    card = SimpleNamespace(
        entity_id="101",
        card_id="CS2_029",
        name="火球术",
        cardtype="SPELL",
        current_cost=4,
        zone_pos=1,
    )
    state_r1 = SimpleNamespace(
        is_end=False,
        is_my_turn=True,
        game_step="MAIN_ACTION",
        game_num_turns_in_play=4,
        game_generation=1,
        log_revision=10,
        my_total_mana=4,
        my_used_mana=0,
        my_temp_mana=0,
        my_last_mana=4,
        my_hand_cards=[card],
        my_minions=[],
        my_locations=[],
        oppo_minions=[],
        oppo_locations=[],
        my_hero=SimpleNamespace(entity_id="64", health=30, max_health=30, damage=0, armor=0, attack=0),
        oppo_hero=SimpleNamespace(entity_id="66", health=20, max_health=30, damage=10, armor=0, attack=0),
    )

    # 1) Gate disabled -> returns empty actions (zero clicks, zero fallback!)
    broker.set_enabled(False)
    acts_disabled, _ = bridge.plan(state_r1)
    assert acts_disabled == []
    with pytest.raises(ProtocolActionError) as gate_exc:
        broker.wait_for_turn(timeout_sec=0.1)
    assert gate_exc.value.error_code == "LIVE_AGENT_DISABLED"

    # 2) Gate enabled, Agent slow across 2 slices -> ZERO fallback actions emitted, same token preserved!
    broker.set_enabled(True)
    acts_slice1, _ = bridge.plan(state_r1)
    assert acts_slice1 == []
    turn_pkt1 = broker.wait_for_turn(timeout_sec=0.5)
    tok1 = turn_pkt1["decision_token"]

    acts_slice2, _ = bridge.plan(state_r1)
    assert acts_slice2 == []
    turn_pkt2 = broker.wait_for_turn(timeout_sec=0.5)
    assert turn_pkt2["decision_token"] == tok1  # Identical state_fingerprint reuses token!

    # 3) Power.log advances to revision 11 -> old tok1 immediately rejected with STALE_REVISION + latest_observation!
    state_r2 = SimpleNamespace(**{**state_r1.__dict__, "log_revision": 11})
    acts_r2_wait, _ = bridge.plan(state_r2)
    assert acts_r2_wait == []
    with pytest.raises(ProtocolActionError) as stale_exc:
        broker.submit_action(
            decision_token=tok1,
            submission=DecisionSubmission(action_index=0, reason="迟到的旧包"),
        )
    assert stale_exc.value.error_code == "STALE_REVISION"
    assert "latest_observation" in stale_exc.value.details
    tok2 = stale_exc.value.details["latest_decision_token"]

    # 4) Concurrent Agent submission on tok2 -> operator slice receives exact ProposedAction!
    result_holder: list[list[object]] = []

    def _operator_tick():
        acts, _ = bridge.plan(state_r2, rope_remaining_sec=5.0)
        result_holder.append(acts)

    t = threading.Thread(target=_operator_tick)
    t.start()
    time.sleep(0.02)
    # Pick END_TURN (last item in legal_actions_menu)
    menu = stale_exc.value.details["latest_observation"]["legal_actions_menu"]
    sub_res = broker.submit_action(
        decision_token=tok2,
        submission=DecisionSubmission(
            action_index=len(menu) - 1,
            winrate=0.68,
            reason="测试步进提交结束回合",
        ),
    )
    t.join(timeout=2.0)
    assert sub_res["ok"] is True
    assert len(result_holder) == 1 and len(result_holder[0]) == 1
    assert result_holder[0][0].action == ActionKind.END_TURN

    # 5) Emergency abort wakes blocked wait_for_turn immediately with ABORTED
    abort_err: list[str] = []

    def _blocked_agent():
        try:
            broker.wait_for_turn(timeout_sec=10.0)
        except ProtocolActionError as e:
            abort_err.append(e.error_code)

    wt = threading.Thread(target=_blocked_agent)
    wt.start()
    time.sleep(0.05)
    broker.notify_abort()
    wt.join(timeout=1.5)
    assert abort_err == ["ABORTED"]


def test_crashing_plugin_has_no_silent_rule_tempo_fallback(tmp_path: Path, monkeypatch):
    """Protocol v1.1 invariant: crashing external plugin MUST raise instead of silently playing `rule:tempo`."""
    monkeypatch.setenv("HPC_PLUGINS_DIR", str(tmp_path / "plugins"))
    sdk_host._REGISTRY_SINGLETON = None
    sdk_host._REGISTRY_HOME = None
    try:
        bad_dir = tmp_path / "broken_bot"
        bad_dir.mkdir()
        (bad_dir / "hpc.toml").write_text(
            '[strategy]\nid = "test.broken"\nname = "Broken"\nentrypoint = "strategy:BrokenBot"\n',
            encoding="utf-8",
        )
        (bad_dir / "strategy.py").write_text(
            "from hpc_protocol import StrategyProvider\n"
            "class BrokenBot(StrategyProvider):\n"
            "    def decide(self, obs):\n"
            "        raise RuntimeError('deliberate plugin failure')\n",
            encoding="utf-8",
        )
        rec = sdk_host.get_plugin_registry().mount_local_dir(bad_dir)
        engine = sdk_host.build_sdk_decision_engine(rec.key, record_matches=False, report=lambda _: None)
        try:
            st = SimpleNamespace(
                is_end=False,
                is_my_turn=True,
                game_step="MAIN_ACTION",
                game_num_turns_in_play=1,
                log_revision=1,
                my_total_mana=1,
                my_used_mana=0,
                my_temp_mana=0,
                my_last_mana=1,
                my_hand_cards=[],
                my_minions=[],
                my_locations=[],
                oppo_minions=[],
                oppo_locations=[],
                my_hero=SimpleNamespace(entity_id="64", health=30, max_health=30, damage=0, armor=0, attack=0),
                oppo_hero=SimpleNamespace(entity_id="66", health=30, max_health=30, damage=0, armor=0, attack=0),
            )
            with pytest.raises(RuntimeError, match="deliberate plugin failure"):
                engine.plan(st)
        finally:
            engine.close()
    finally:
        sdk_host._REGISTRY_SINGLETON = None
        sdk_host._REGISTRY_HOME = None


def test_private_local_ipc_and_mcp_stdio_server_end_to_end(tmp_path: Path, monkeypatch):
    """End-to-end verification of owner-only local IPC, PII redaction, scaffolding, benchmark, and `hpc mcp` stdio."""
    monkeypatch.setenv("HPC_HOME", str(tmp_path))
    monkeypatch.setenv("HPC_SAMPLE_LIBRARY_DIR", str(tmp_path / "samples"))
    monkeypatch.setenv("HPC_PLUGINS_DIR", str(tmp_path / "plugins"))
    cfg_file = tmp_path / "ui_config.json"
    cfg_file.write_text(
        json.dumps({"name": "SecretPlayer#98765", "log_root": str(tmp_path)}, ensure_ascii=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "CONFIG_PATH", cfg_file)

    # Seed one Hard-Case sample containing a BattleTag in notes to prove MCP outbound PII redaction
    from hpc_operator.telemetry import sample_library as sl_pkg

    sl_pkg.store._GLOBAL_STORE = None
    store = sl_pkg.get_sample_library()
    store.append_step(
        session_key="s1",
        channel="sdk",
        strategy_key="rule:tempo",
        turn=4,
        phase="MAIN_ACTION",
        action_type="END_TURN",
        action_text="结束回合",
        winrate=65.0,
        board_snapshot={
            "turn": 4,
            "phase": "MAIN_ACTION",
            "is_my_turn": True,
            "me": {
                "hero_class": "MAGE",
                "hp": 25,
                "max_hp": 30,
                "armor": 0,
                "atk": 0,
                "mana": 4,
                "max_mana": 4,
                "deck_count": 20,
                "hand": [{"slot": 1, "entity_id": 101, "card_id": "CS2_029", "name_zh": "火球术", "card_type": "SPELL", "cost": 4, "can_use": True}],
                "board": [],
            },
            "opponent": {
                "hero_class": "WARRIOR",
                "hp": 12,
                "max_hp": 30,
                "armor": 0,
                "atk": 0,
                "hand_count": 3,
                "deck_count": 20,
                "board": [],
            },
            "choices": [],
        },
        observed_names={"SecretPlayer#98765", "EnemyHero#55555"},
    )
    store.append_step(
        session_key="s1",
        channel="sdk",
        strategy_key="rule:tempo",
        turn=5,
        phase="MAIN_ACTION",
        action_type="END_TURN",
        action_text="结束回合",
        winrate=32.0,
        board_snapshot={"turn": 5, "phase": "MAIN_ACTION", "is_my_turn": True, "me": {"hero_class": "MAGE", "hp": 10, "max_hp": 30, "mana": 5, "max_mana": 5, "hand": [], "board": []}, "opponent": {"hero_class": "WARRIOR", "hp": 12, "max_hp": 30, "board": []}},
    )
    fin = store.finalize_active_match(session_key="s1", won=False, result="LOST")
    assert fin is not None
    mid = fin["match_id"]
    store.update_match_annotations(mid, in_benchmark=True, notes="遇到的对手是 EnemyHero#55555 和 SecretPlayer#98765")

    # 1) Offline headless MCP toolset: live tools return ENGINE_OFFLINE; offline tools succeed & redact PII!
    offline_client = LocalEngineIpcClient(runtime_dir=tmp_path)
    toolset = HpcMcpToolset(ipc_client=offline_client)

    st_off = toolset.call_tool("hpc_status", {})
    assert st_off["ok"] is True and st_off["desktop_online"] is False
    assert st_off["sample_count"] == 1

    wait_off = toolset.call_tool("hpc_live_wait_turn", {"timeout_sec": 0.2})
    assert wait_off["ok"] is False and wait_off["error_code"] == "ENGINE_OFFLINE"

    inspected = toolset.call_tool("hpc_sample_inspect", {"match_id": mid})
    assert inspected["ok"] is True
    serialized_inspect = json.dumps(inspected, ensure_ascii=False)
    assert "SecretPlayer" not in serialized_inspect
    assert "98765" not in serialized_inspect
    assert "EnemyHero#55555" not in serialized_inspect

    cards_res = toolset.call_tool("hpc_cards_lookup", {"query": "CS2_029", "limit": 3})
    assert cards_res["ok"] is True and any(c["card_id"] == "CS2_029" for c in cards_res["cards"])

    # Scaffold both `rule` and `llm` strategies, dry-run, and run Hard-Case Benchmark with baseline comparison
    rule_dir = tmp_path / "scaffolded_rule"
    scaf_rule = toolset.call_tool(
        "hpc_strategy_scaffold",
        {"target_dir": str(rule_dir), "strategy_id": "agent.rule-v1", "name": "Agent 规则策略", "template": "rule"},
    )
    assert scaf_rule["ok"] is True and Path(scaf_rule["manifest_path"]).is_file()

    llm_dir = tmp_path / "scaffolded_llm"
    scaf_llm = toolset.call_tool(
        "hpc_strategy_scaffold",
        {"target_dir": str(llm_dir), "strategy_id": "agent.llm-v1", "name": "Agent LLM 策略", "template": "llm"},
    )
    assert scaf_llm["ok"] is True and Path(scaf_llm["manifest_path"]).is_file()
    compile((llm_dir / "strategy.py").read_text(encoding="utf-8"), str(llm_dir / "strategy.py"), "exec")
    compile((rule_dir / "strategy.py").read_text(encoding="utf-8"), str(rule_dir / "strategy.py"), "exec")

    dry = toolset.call_tool("hpc_strategy_dry_run", {"strategy_dir": str(rule_dir), "match_id": mid})
    assert dry["ok"] is True and dry["action_is_legal"] is True

    bench = toolset.call_tool(
        "hpc_benchmark_hard_cases",
        {"strategy": str(rule_dir), "baseline": "rule:control"},
    )
    assert bench["ok"] is True and bench["total_cases"] == 1
    assert "same_as_baseline_count" in bench

    # 2) Start private LocalEngineIpcServer and verify owner-only 0600 permissions + online round-trip
    def _fake_dispatch(method: str, path: str, query, body):
        if path == "/api/agent/status":
            return {
                "ok": True,
                "live_agent_enabled": True,
                "active_strategy": "agent:interactive",
                "broker": {"phase": "MAIN_ACTION", "turn": 4, "is_my_turn": True, "decision_pending": True},
            }, 200
        return {"ok": True, "echo_path": path, "body": body}, 200

    ipc_srv = LocalEngineIpcServer(_fake_dispatch, runtime_dir=tmp_path)
    ipc_srv.start()
    try:
        if os.name != "nt":
            assert len(ipc_srv.address) < 100  # Safely below macOS 104-byte AF_UNIX sun_path limit
            sock_mode = stat.S_IMODE(os.stat(ipc_srv.address).st_mode)
            assert sock_mode == 0o600
        st_on = toolset.call_tool("hpc_status", {})
        assert st_on["ok"] is True and st_on["desktop_online"] is True
        assert st_on["active_strategy"] == "agent:interactive"
    finally:
        ipc_srv.close()

    # After close(), private IPC endpoint must be cleanly torn down (especially Windows Named Pipe)
    assert offline_client.request_optional("GET", "/api/agent/status", timeout_sec=0.4) is None

    # 3) Real `python -m hpc_operator.cli mcp` stdio subprocess smoke test (JSON-RPC 2.0 initialize + tools/list + tools/call)
    import queue as _queue

    env = dict(os.environ)
    env["HPC_HOME"] = str(tmp_path)
    env["HPC_SAMPLE_LIBRARY_DIR"] = str(tmp_path / "samples")
    env["PYTHONUTF8"] = "1"
    env["HPC_MCP_FAULTHANDLER_SEC"] = "10"
    py_paths = [
        str(REPO_ROOT / "packages" / "hpc-protocol" / "src"),
        str(REPO_ROOT / "packages" / "hpc-operator" / "src"),
        str(REPO_ROOT / "packages" / "hpc-strategies" / "src"),
        str(REPO_ROOT / "packages" / "hpc-sim-pilot" / "src"),
    ]
    env["PYTHONPATH"] = os.pathsep.join(py_paths)

    proc = subprocess.Popen(
        [sys.executable, "-m", "hpc_operator.cli", "mcp"],
        cwd=str(REPO_ROOT),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    stdout_q: "_queue.Queue[str]" = _queue.Queue()
    stderr_lines: list[str] = []

    def _drain_stdout() -> None:
        assert proc.stdout is not None
        for ln in proc.stdout:
            stdout_q.put(ln)

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        for ln in proc.stderr:
            stderr_lines.append(ln.rstrip("\r\n"))

    t_out = threading.Thread(target=_drain_stdout, daemon=True)
    t_err = threading.Thread(target=_drain_stderr, daemon=True)
    t_out.start()
    t_err.start()

    def _read_json_line(label: str, timeout: float = 25.0) -> dict:
        try:
            raw = stdout_q.get(timeout=timeout)
        except _queue.Empty:
            err_tail = "\n".join(stderr_lines[-80:])
            raise AssertionError(
                f"MCP stdio timeout waiting for {label} (rc={proc.poll()}). stderr:\n{err_tail}"
            )
        return json.loads(raw)

    try:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}) + "\n")
        proc.stdin.flush()
        init_resp = _read_json_line("initialize")
        assert init_resp["id"] == 1
        assert init_resp["result"]["serverInfo"]["version"] == "1.1"

        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n")
        proc.stdin.flush()
        list_resp = _read_json_line("tools/list")
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        assert {
            "hpc_status",
            "hpc_cards_lookup",
            "hpc_samples_list",
            "hpc_sample_inspect",
            "hpc_strategy_scaffold",
            "hpc_strategy_dry_run",
            "hpc_benchmark_hard_cases",
            "hpc_sim_eval_paired",
            "hpc_desktop_sync_plugin",
            "hpc_live_wait_turn",
            "hpc_live_submit_action",
        }.issubset(tool_names)

        proc.stdin.write(
            json.dumps({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "hpc_status", "arguments": {}},
            }) + "\n"
        )
        proc.stdin.flush()
        call_resp = _read_json_line("tools/call(hpc_status)")
        assert call_resp["id"] == 3
        assert call_resp["result"]["isError"] is False
        assert call_resp["result"]["structuredContent"]["sample_count"] == 1
    finally:
        if proc.stdin:
            try:
                proc.stdin.close()
            except Exception:
                pass
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)
        sl_pkg.store._GLOBAL_STORE = None


def test_mcp_sim_eval_paired_on_real_fasterstone(tmp_path: Path, monkeypatch):
    """Runs `hpc_sim_eval_paired` against real FasterStone `.NET 10` for a scaffolded rule strategy."""
    from hpc_sim_pilot import resolve_dotnet_cli

    if not resolve_dotnet_cli():
        pytest.skip(".NET 10 CLI not installed on test host")

    monkeypatch.setenv("HPC_HOME", str(tmp_path))
    toolset = HpcMcpToolset(ipc_client=LocalEngineIpcClient(runtime_dir=tmp_path))
    strat_dir = tmp_path / "sim_eval_bot"
    scaf = toolset.call_tool(
        "hpc_strategy_scaffold",
        {"target_dir": str(strat_dir), "strategy_id": "agent.sim-bot", "template": "rule"},
    )
    assert scaf["ok"] is True

    sim_res = toolset.call_tool(
        "hpc_sim_eval_paired",
        {
            "strategy_a": str(strat_dir),
            "strategy_b": "rule:control",
            "deck1": "打脸法",
            "deck2": "艾雅贼",
            "seeds": 2,
            "first_seed": 2026,
        },
    )
    assert sim_res["ok"] is True
    assert sim_res["engine"] == "fasterstone-net10"
    assert sim_res["games"] == 4
    assert 0.0 <= sim_res["mcnemar_p_value"] <= 1.0


def test_live_agent_config_persistence_tmpdir_immunity_and_match_end_signal(tmp_path: Path, monkeypatch):
    """Regression for persisted `live_agent_enabled`, `TMPDIR`-stripped MCP socket parity, and `MATCH_ENDED` close."""
    cfg_file = tmp_path / "ui_config.json"
    cfg_file.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", cfg_file)

    try:
        assert sdk_host.set_live_agent_enabled(True) is True
        assert sdk_host.is_live_agent_enabled() is True
        assert sdk_host.LIVE_AGENT_STRATEGY_KEY in config.strategy_choices()
        assert config.save_strategy_setting(sdk_host.LIVE_AGENT_STRATEGY_KEY) == sdk_host.LIVE_AGENT_STRATEGY_KEY

        if os.name != "nt":
            from hpc_operator.runtime.local_ipc import resolve_private_ipc_endpoint

            monkeypatch.setenv("TMPDIR", str(tmp_path / "custom_tmpdir_a"))
            fam_a, addr_a = resolve_private_ipc_endpoint(tmp_path)
            monkeypatch.delenv("TMPDIR", raising=False)
            fam_b, addr_b = resolve_private_ipc_endpoint(tmp_path)
            assert fam_a == fam_b == "AF_UNIX"
            assert addr_a == addr_b

        broker = AgentTurnBroker(enabled_getter=lambda: True, wait_slice_sec=0.05)
        provider = InteractiveAgentStrategyProvider(broker=broker)
        broker.notify_match_end(won=True, result="WON")
        provider.close()
        with pytest.raises(ProtocolActionError) as exc_info:
            broker.wait_for_turn(timeout_sec=0.1)
        assert exc_info.value.error_code == "MATCH_ENDED"
        assert exc_info.value.details.get("result") == "WON"
    finally:
        sdk_host.set_live_agent_enabled(False)


def test_external_bridge_fingerprint_rebase_prevents_dropping_llm_decision():
    """When PowerTaskList increments `revision` during an external LLM call without changing logical board state,
    `RecommendationFlow._run_local_step` must execute immediately instead of discarding with `revision_changed`."""
    from hpc_operator.actuator.recommendation_config import RecommendationConfig
    from hpc_operator.core.adapters.legacy.recommendation import RecommendationAdapter
    from hpc_operator.core.application.recommendation_flow import FlowStepStatus, RecommendationFlow
    from hpc_operator.guardian.safety.recommendation_validator import RecommendationValidator
    from hpc_operator.runtime.bridge import ProtocolEngineBridge
    from hpc_protocol import DecisionTrace, GameAction, StrategyProvider

    rev_box = [10]

    def _mk_state():
        return SimpleNamespace(
            is_end=False,
            is_my_turn=True,
            game_step="MAIN_ACTION",
            game_num_turns_in_play=3,
            log_revision=rev_box[0],
            my_total_mana=2,
            my_used_mana=2,
            my_temp_mana=0,
            my_last_mana=0,
            my_hand_cards=[],
            my_minions=[],
            my_locations=[],
            oppo_minions=[],
            oppo_locations=[],
            my_hero=SimpleNamespace(entity_id="64", health=30, max_health=30, damage=0, armor=0, attack=0),
            oppo_hero=SimpleNamespace(entity_id="66", health=30, max_health=30, damage=0, armor=0, attack=0),
            discover_choice_count=None,
            discover_choice_pending=False,
            hand_entry_count=2,
            client_animation_busy=False,
            has_task_list_stream=False,
        )

    calls = [0]

    class _SlowLlmProvider(StrategyProvider):
        provider_id = "ext:slow-llm"

        def decide(self, obs):
            calls[0] += 1
            # Simulate PowerTaskList writing background animation lines while LLM HTTP request is in flight!
            rev_box[0] += 3
            return DecisionTrace(action=GameAction.end_turn(), reason="费用已尽，直接结束回合", provider_id=self.provider_id)

    executed = []

    class _Ctrl:
        def execute(self, action, _st, retry_attempt=0):
            executed.append(action)
            rev_box[0] += 1
            return SimpleNamespace(executed=True, cancelled=False, recovery_needed=False, message="ok")

        def output(self, _msg):
            pass

    bridge = ProtocolEngineBridge(_SlowLlmProvider(), strategy_key="ext:slow-llm", report=lambda _: None)
    flow = RecommendationFlow(
        capture=None,
        reader=None,
        parser=None,
        state_supplier=lambda: (_mk_state(), rev_box[0]),
        adapter=RecommendationAdapter(),
        validator=RecommendationValidator(RecommendationConfig()),
        controller=_Ctrl(),
        sleep=lambda _s: None,
        box_ai=False,
        planner=bridge,
    )
    res = flow.run_player_turn_step()
    assert calls[0] == 1
    assert len(executed) == 1
    assert res.status in (FlowStepStatus.EXECUTED, FlowStepStatus.OBSERVE)


def test_one_click_mcp_client_install_update_and_remove_preserves_user_configs(tmp_path: Path, monkeypatch):
    import json
    import sys
    import tomllib

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "desktop"))
    from engine import agent as desktop_agent

    fake_home = tmp_path / "home"
    (fake_home / ".codex").mkdir(parents=True)
    (fake_home / ".codex" / "config.toml").write_text(
        'model = "my-main-model"\n\n'
        '[mcp_servers.other_server]\n'
        'command = "/usr/local/bin/other"\n\n'
        '[mcp_servers.hearthpilot-client]\n'
        'command = "/stale/old/python"\n'
        'args = ["-m", "hpc_operator.cli", "mcp"]\n\n'
        '[mcp_servers.hearthpilot-client.env]\n'
        'HPC_PROJECT_ROOT = "/stale/root"\n\n'
        '[model_providers.custom]\n'
        'base_url = "https://custom.invalid/v1"\n',
        encoding="utf-8",
    )
    (fake_home / ".claude.json").write_text(
        json.dumps({"theme": "dark", "mcpServers": {"keep_me": {"command": "node"}}}),
        encoding="utf-8",
    )

    initial = {c["id"]: c for c in desktop_agent.detect_mcp_clients(home_dir=fake_home)}
    assert initial["codex"]["configured"] is True
    assert initial["codex"]["needs_update"] is True
    assert initial["claude_code"]["detected"] is True
    assert initial["claude_code"]["configured"] is False

    for cid in ("codex", "claude_code", "cursor", "antigravity"):
        payload, code = desktop_agent.api_agent_install_mcp(
            {"client_id": cid, "action": "install"},
            home_dir=fake_home,
        )
        assert code == 200 and payload["ok"] is True

    after_install = {c["id"]: c for c in desktop_agent.detect_mcp_clients(home_dir=fake_home)}
    for cid in ("codex", "claude_code", "cursor", "antigravity"):
        assert after_install[cid]["configured"] is True
        assert after_install[cid]["needs_update"] is False

    parsed_toml = tomllib.loads((fake_home / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert parsed_toml["model"] == "my-main-model"
    assert parsed_toml["mcp_servers"]["other_server"]["command"] == "/usr/local/bin/other"
    assert parsed_toml["model_providers"]["custom"]["base_url"] == "https://custom.invalid/v1"
    assert "hearthpilot-client" in parsed_toml["mcp_servers"]

    parsed_claude = json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))
    assert parsed_claude["theme"] == "dark"
    assert parsed_claude["mcpServers"]["keep_me"]["command"] == "node"
    assert parsed_claude["mcpServers"]["hearthpilot-client"]["type"] == "stdio"
    # Virtualenv python symlink must never be dereferenced into base Homebrew/system Python
    if (REPO_ROOT / ".venv" / "bin" / "python").exists():
        assert ".venv" in parsed_claude["mcpServers"]["hearthpilot-client"]["command"]

    # Removal leaves unrelated user entries untouched
    for cid in ("codex", "claude_code"):
        rm_payload, rm_code = desktop_agent.api_agent_install_mcp(
            {"client_id": cid, "action": "remove"},
            home_dir=fake_home,
        )
        assert rm_code == 200 and rm_payload["ok"] is True

    after_rm = {c["id"]: c for c in desktop_agent.detect_mcp_clients(home_dir=fake_home)}
    assert after_rm["codex"]["configured"] is False
    assert after_rm["claude_code"]["configured"] is False
    parsed_toml_after = tomllib.loads((fake_home / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert "other_server" in parsed_toml_after["mcp_servers"]
    assert "hearthpilot-client" not in parsed_toml_after["mcp_servers"]

    # Production path (home_dir=None) regression: selecting claude_code must persist & reflect immediately
    prod_home = tmp_path / "prod_home"
    prod_home.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: prod_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    active_box = ["codex"]
    monkeypatch.setattr(sdk_host, "get_active_mcp_client", lambda: active_box[0])
    monkeypatch.setattr(sdk_host, "set_active_mcp_client", lambda cid: (active_box.__setitem__(0, cid), cid)[1])
    monkeypatch.setattr(sdk_host, "set_live_agent_enabled", lambda _flag: True)

    desktop_agent.api_agent_install_mcp({"client_id": "codex", "action": "install"})
    desktop_agent.api_agent_install_mcp({"client_id": "claude_code", "action": "install"})
    # Switch back to codex, then select claude_code via action="select"
    sel_codex, _ = desktop_agent.api_agent_install_mcp({"client_id": "codex", "action": "select"})
    assert sel_codex["active_mcp_client"] == "codex"
    sel_claude, _ = desktop_agent.api_agent_install_mcp({"client_id": "claude_code", "action": "select"})
    assert sel_claude["active_mcp_client"] == "claude_code"
    assert sel_claude["active_mcp_client_name"] == "Claude Code"
    by_id = {c["id"]: c for c in sel_claude["mcp_clients"]}
    assert by_id["claude_code"]["selected"] is True
    assert by_id["codex"]["selected"] is False


def test_windows_mcp_client_detection_and_backslash_toml_paths(tmp_path: Path, monkeypatch):
    """Simulates Windows AppData / LocalAppData / .local\\bin installs and C:\\ backslash paths."""
    import tomllib

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "desktop"))
    from engine import agent as desktop_agent

    win_home = tmp_path / "win_user"
    (win_home / "AppData" / "Roaming" / "npm").mkdir(parents=True)
    (win_home / "AppData" / "Roaming" / "npm" / "codex.cmd").write_text("@echo off\n", encoding="utf-8")
    (win_home / ".local" / "bin").mkdir(parents=True)
    (win_home / ".local" / "bin" / "claude.exe").write_text("", encoding="utf-8")
    (win_home / "AppData" / "Local" / "Programs" / "cursor").mkdir(parents=True)
    (win_home / "AppData" / "Local" / "Programs" / "cursor" / "Cursor.exe").write_text("", encoding="utf-8")
    (win_home / "AppData" / "Local" / "Programs" / "Antigravity").mkdir(parents=True)
    (win_home / "AppData" / "Local" / "Programs" / "Antigravity" / "Antigravity.exe").write_text("", encoding="utf-8")

    detected = {c["id"]: c for c in desktop_agent.detect_mcp_clients(home_dir=win_home)}
    for cid in ("codex", "claude_code", "cursor", "antigravity"):
        assert detected[cid]["detected"] is True, f"{cid} should be detected from Windows AppData/.local layout"
        assert detected[cid]["configured"] is False

    # Simulate Windows packaged runtime backslash paths + drive-letter case insensitivity
    win_cmd = r"C:\Program Files\HearthPilot-Client\resources\runtime\python\python.exe"
    win_env = {
        "HPC_PROJECT_ROOT": r"C:\Users\Player\AppData\Roaming\hearthpilot-client-desktop\workspace",
        "HPC_HOME": r"C:\Users\Player\AppData\Roaming\hearthpilot-client-desktop\workspace",
        "PYTHONUTF8": "1",
    }
    monkeypatch.setattr(
        desktop_agent,
        "_mcp_command_spec",
        lambda: (win_cmd, ["-m", "hpc_operator.cli", "mcp"], dict(win_env)),
    )

    for cid in ("codex", "claude_code", "cursor", "antigravity"):
        res, code = desktop_agent.api_agent_install_mcp({"client_id": cid, "action": "install"}, home_dir=win_home)
        assert code == 200 and res["ok"] is True

    # Verify Windows backslashes parse cleanly in TOML and case-insensitive drive check yields needs_update=False
    codex_toml = tomllib.loads((win_home / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert codex_toml["mcp_servers"]["hearthpilot-client"]["command"] == win_cmd
    assert codex_toml["mcp_servers"]["hearthpilot-client"]["env"]["HPC_HOME"] == win_env["HPC_HOME"]

    assert desktop_agent._paths_equal(
        r"c:\program files\HearthPilot-Client\resources\runtime\python\python.exe",
        win_cmd,
    )
    after = {c["id"]: c for c in desktop_agent.detect_mcp_clients(home_dir=win_home)}
    for cid in ("codex", "claude_code", "cursor", "antigravity"):
        assert after[cid]["configured"] is True
        assert after[cid]["needs_update"] is False


def test_zero_preset_custom_llm_api_save_masking_and_reload(tmp_path: Path, monkeypatch):
    import json
    import os
    import sys

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "desktop"))
    from engine import agent as desktop_agent
    from hpc_protocol import GameAction, GameObservation, PlayerSideView

    monkeypatch.setenv("HPC_PLUGINS_DIR", str(tmp_path / "plugins"))
    sdk_host._REGISTRY_SINGLETON = None
    sdk_host._REGISTRY_HOME = None
    try:
        empty_cfg = desktop_agent.api_agent_get_llm_config()
        assert empty_cfg["configured"] is False
        assert empty_cfg["api_base"] == ""
        assert empty_cfg["model"] == ""
        assert empty_cfg["has_api_key"] is False

        saved, code = desktop_agent.api_agent_save_llm_config(
            {
                "name": "我的私有模型",
                "api_base": "https://api.example.invalid/v1/chat/completions",
                "model": "custom-model-v1",
                "api_key": "sk-unitTestDummySecret9876",
                "disable_thinking": True,
                "activate": False,
            }
        )
        assert code == 200 and saved["ok"] is True
        assert saved["configured"] is True
        assert saved["api_base"] == "https://api.example.invalid/v1"
        assert saved["model"] == "custom-model-v1"
        assert saved["has_api_key"] is True
        assert "unitTestDummySecret9876" not in json.dumps(saved)
        assert saved["api_key_masked"].endswith("9876")

        secret_path = tmp_path / "plugins" / "custom-openai-llm" / ".secret_config.json"
        assert secret_path.is_file()
        if sys.platform != "win32":
            assert (os.stat(secret_path).st_mode & 0o777) == 0o600

        # Updating model without resending api_key preserves saved key
        updated, code2 = desktop_agent.api_agent_save_llm_config(
            {
                "name": "我的私有模型",
                "api_base": "https://api.example.invalid/v1",
                "model": "custom-model-v2",
                "api_key": "",
                "activate": False,
            }
        )
        assert code2 == 200 and updated["ok"] is True
        assert updated["model"] == "custom-model-v2"
        assert updated["has_api_key"] is True
        stored_raw = json.loads(secret_path.read_text(encoding="utf-8"))
        assert stored_raw["api_key"] == "sk-unitTestDummySecret9876"

        # Single-action END_TURN fast-path executes cleanly in isolated subprocess runner
        prov = sdk_host.get_plugin_registry().create_provider("ext:custom.llm-api", fallback_provider=None)
        try:
            obs = GameObservation(
                turn=2,
                phase="MAIN_ACTION",
                is_my_turn=True,
                me=PlayerSideView(hero_class="MAGE", mana=0, max_mana=1),
                opponent=PlayerSideView(hero_class="WARRIOR"),
                legal_actions=(GameAction.end_turn(),),
            )
            trace = prov.decide(obs)
            assert trace.action.type == "END_TURN"
        finally:
            close_fn = getattr(prov, "close", None)
            if callable(close_fn):
                close_fn()

        # Verify model listing & connectivity probe reuse saved key ONLY on same origin
        seen_auth: list[tuple[str, str]] = []

        class _FakeResp:
            def __init__(self, status: int, body: dict) -> None:
                self.status = status
                self._raw = json.dumps(body, ensure_ascii=False).encode("utf-8")

            def read(self, _n: int = -1) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        def _fake_urlopen(req, timeout=10.0):
            url = req.full_url
            auth = req.get_header("Authorization") or ""
            seen_auth.append((url, auth))
            if url.endswith("/models"):
                return _FakeResp(
                    200,
                    {
                        "data": [
                            {"id": "deepseek-v4.1-flash-1214", "name": "DeepSeek Flash", "context_length": 1024000},
                            {"id": "hy4-flash", "name": "Hy4 Flash", "context_length": 256000},
                        ]
                    },
                )
            return _FakeResp(
                200,
                {
                    "model": "deepseek-v4.1-flash-1214",
                    "choices": [{"message": {"content": "OK"}}],
                },
            )

        monkeypatch.setattr(desktop_agent.urllib.request, "urlopen", _fake_urlopen)

        # Same-origin with trailing NBSP reuses saved key
        m_res, m_code = desktop_agent.api_agent_fetch_llm_models(
            {"api_base": "https://api.example.invalid/v1/\u00a0"}
        )
        assert m_code == 200 and m_res["ok"] is True
        assert m_res["total"] == 2
        assert m_res["models"][0]["id"] == "deepseek-v4.1-flash-1214"
        assert seen_auth[-1] == ("https://api.example.invalid/v1/models", "Bearer sk-unitTestDummySecret9876")

        # Cross-origin must NOT leak saved key
        m_other, _ = desktop_agent.api_agent_fetch_llm_models({"api_base": "https://other.example.invalid/v1"})
        assert m_other["ok"] is True
        assert seen_auth[-1] == ("https://other.example.invalid/v1/models", "")

        # Live chat/completions connectivity test
        t_res, t_code = desktop_agent.api_agent_test_llm_config(
            {"api_base": "https://api.example.invalid/v1", "model": "deepseek-v4.1-flash-1214"}
        )
        assert t_code == 200 and t_res["ok"] is True
        assert t_res["reply"] == "OK"
        assert "连通成功" in t_res["message"]
    finally:
        sdk_host._REGISTRY_SINGLETON = None
        sdk_host._REGISTRY_HOME = None


def test_mcp_client_exclusive_single_selection_and_broker_enforcement(tmp_path: Path, monkeypatch):
    """When multiple MCP clients are configured, exactly one is selected and non-selected callers get CLIENT_NOT_SELECTED."""
    import json
    import tomllib

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "desktop"))
    from engine import agent as desktop_agent
    from hpc_operator.runtime.agent_broker import AgentTurnBroker

    fake_home = tmp_path / "exclusive_home"
    fake_home.mkdir()

    # Install Codex first -> Codex is selected
    r1, c1 = desktop_agent.api_agent_install_mcp({"client_id": "codex", "action": "install"}, home_dir=fake_home)
    assert c1 == 200 and r1["active_mcp_client"] == "codex"
    assert [c["id"] for c in r1["mcp_clients"] if c["selected"]] == ["codex"]

    # Install Claude Code second -> Claude Code becomes the single selected client; Codex stays configured standby
    r2, c2 = desktop_agent.api_agent_install_mcp({"client_id": "claude_code", "action": "install"}, home_dir=fake_home)
    assert c2 == 200 and r2["active_mcp_client"] == "claude_code"
    by_id2 = {c["id"]: c for c in r2["mcp_clients"]}
    assert by_id2["codex"]["configured"] is True and by_id2["codex"]["selected"] is False
    assert by_id2["claude_code"]["configured"] is True and by_id2["claude_code"]["selected"] is True

    # Verify HPC_MCP_CLIENT_ID was written to both config files
    parsed_toml = tomllib.loads((fake_home / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert parsed_toml["mcp_servers"]["hearthpilot-client"]["env"]["HPC_MCP_CLIENT_ID"] == "codex"
    parsed_json = json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))
    assert parsed_json["mcpServers"]["hearthpilot-client"]["env"]["HPC_MCP_CLIENT_ID"] == "claude_code"

    # Switch selection back to Codex via action="select"
    r3, c3 = desktop_agent.api_agent_install_mcp({"client_id": "codex", "action": "select"}, home_dir=fake_home)
    assert c3 == 200 and r3["active_mcp_client"] == "codex"
    assert [c["id"] for c in r3["mcp_clients"] if c["selected"]] == ["codex"]

    # Remove Codex -> automatically falls back to remaining configured client (Claude Code)!
    r4, c4 = desktop_agent.api_agent_install_mcp({"client_id": "codex", "action": "remove"}, home_dir=fake_home)
    assert c4 == 200 and r4["active_mcp_client"] == "claude_code"
    assert [c["id"] for c in r4["mcp_clients"] if c["selected"]] == ["claude_code"]

    # Production `home_dir=None` path must read & return the newly selected client from ui_config (not stale home map)
    cfg_file = tmp_path / "prod_ui_config.json"
    cfg_file.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", cfg_file)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)

    rp1, cp1 = desktop_agent.api_agent_install_mcp({"client_id": "codex", "action": "install"})
    assert cp1 == 200 and rp1["active_mcp_client"] == "codex"
    assert [c["id"] for c in rp1["mcp_clients"] if c["selected"]] == ["codex"]

    rp2, cp2 = desktop_agent.api_agent_install_mcp({"client_id": "claude_code", "action": "select"})
    assert cp2 == 200 and rp2["active_mcp_client"] == "claude_code"
    assert [c["id"] for c in rp2["mcp_clients"] if c["selected"]] == ["claude_code"]

    # Broker strictly rejects non-selected client (`codex`) when `claude_code` is selected
    broker = AgentTurnBroker(enabled_getter=lambda: True)
    broker.set_selected_client("claude_code")
    with pytest.raises(ProtocolActionError) as exc_info:
        broker.wait_for_turn(timeout_sec=0.1, client_id="codex")
    assert exc_info.value.error_code == "CLIENT_NOT_SELECTED"


def test_auto_mcp_runner_spec_builds_strict_claude_and_slim_codex(tmp_path: Path, monkeypatch):
    import json
    import tomllib

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "desktop"))
    from engine import agent as desktop_agent

    fake_home = tmp_path / "runner_home"
    (fake_home / ".local" / "bin").mkdir(parents=True)
    claude_bin = fake_home / ".local" / "bin" / "claude"
    codex_bin = fake_home / ".local" / "bin" / "codex"
    claude_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    codex_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    (fake_home / ".codex").mkdir(parents=True)
    (fake_home / ".codex" / "config.toml").write_text(
        'model = "my-fast-model"\n'
        'model_provider = "myprov"\n\n'
        '[model_providers.myprov]\n'
        'base_url = "https://example.invalid/v1"\n\n'
        '[mcp_servers.heavy_unrelated_plugin]\n'
        'command = "node"\n',
        encoding="utf-8",
    )
    rt = tmp_path / "runtime"
    rt.mkdir()

    c_spec = desktop_agent._build_auto_mcp_runner_spec("claude_code", runtime_root=rt, home_dir=fake_home)
    assert c_spec is not None
    c_argv, _c_cwd, _c_env = c_spec
    assert "--strict-mcp-config" in c_argv
    assert "--" in c_argv
    mcp_file = Path(c_argv[c_argv.index("--mcp-config") + 1])
    assert mcp_file.is_file()
    mcp_cfg = json.loads(mcp_file.read_text(encoding="utf-8"))
    assert list(mcp_cfg["mcpServers"].keys()) == ["hearthpilot-client"]
    assert mcp_cfg["mcpServers"]["hearthpilot-client"]["env"]["HPC_MCP_CLIENT_ID"] == "claude_code"

    monkeypatch.delenv("CODEX_HOME", raising=False)
    x_spec = desktop_agent._build_auto_mcp_runner_spec("codex", runtime_root=rt, home_dir=fake_home)
    assert x_spec is not None
    x_argv, x_cwd, x_env = x_spec
    assert "exec" in x_argv
    # Isolated workdir avoids Codex discovering user's `~/.codex/config.toml` as project-local config
    assert Path(x_cwd).resolve() != fake_home.resolve()
    iso_codex = Path(x_env["CODEX_HOME"])
    iso_toml = tomllib.loads((iso_codex / "config.toml").read_text(encoding="utf-8"))
    assert iso_toml["model"] == "my-fast-model"
    assert "heavy_unrelated_plugin" not in iso_toml.get("mcp_servers", {})
    assert iso_toml["mcp_servers"]["hearthpilot-client"]["env"]["HPC_MCP_CLIENT_ID"] == "codex"


def test_sdk_readonly_advisor_confirms_manual_play_and_advances_multi_step_turn(
    tmp_path: Path, monkeypatch
):
    """Regression test for Read-Only MCP Advisor multi-step turn:
    1. Emits Step 1 recommendation (`女巫的学徒`);
    2. When player plays the card (triggering `client_animation_busy=True` while `PowerTaskList` lags),
       immediately replaces stale Step 1 HUD text with confirmation & does NOT poison `self._decision`;
    3. Ignores cosmetic `GameState` tag bumps while MCP Agent thinks (no false `STALE_REVISION` token churn);
    4. Coalesces split packet between `BLOCK_START BlockType=PLAY` and `DebugPrintOptions()`;
    5. Advances to Step 2 (`始生浮龙`) and Step 3 (hero damage / `结束回合`).
    """
    from hpc_operator.actuator.constants import constants as const_mod
    from hpc_operator.runtime import agent_broker as ab_mod

    monkeypatch.setattr(const_mod, "YOUR_NAME", "TestPlayer#1234")
    from hpc_operator.perception import log_state as ls_mod

    monkeypatch.setattr(ls_mod, "MY_NAME", "TestPlayer#1234")

    fresh_broker = AgentTurnBroker(enabled_getter=lambda: True, wait_slice_sec=0.05)
    monkeypatch.setattr(ab_mod, "_GLOBAL_BROKER", fresh_broker)
    monkeypatch.setattr(sdk_host, "get_agent_turn_broker", lambda: fresh_broker)

    log_dir = tmp_path / "Hearthstone_2026_12_30_02_10_00"
    log_dir.mkdir(parents=True)
    power_log = log_dir / "Power.log"

    def _append_lines(lines: list[str]) -> None:
        with power_log.open("a", encoding="utf-8") as fh:
            for ln in lines:
                fh.write(ln + "\n")

    # Initial Turn 2 board: 1 Mana, hand has 女巫的学徒 (0 cost, id=19), 始生浮龙 (1 cost, id=24), 幸运币 (0 cost, id=71)
    _append_lines(
        [
            "D 02:13:00.0000000 GameState.DebugPrintPower() - CREATE_GAME",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     GameEntity EntityID=1",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=GAME",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=STATE value=RUNNING",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=STEP value=MAIN_ACTION",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=NUM_TURNS_IN_PLAY value=2",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=1",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=RESOURCES value=1",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=RESOURCES_USED value=0",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=67",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=1 lo=2]",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=2",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=0",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=69",
            "D 02:13:00.0000000 GameState.DebugPrintGame() - PlayerID=1, PlayerName=TestPlayer#1234",
            "D 02:13:00.0000000 GameState.DebugPrintGame() - PlayerID=2, PlayerName=Opponent#5678",
            "D 02:13:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=67 CardID=HERO_02",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=30",
            "D 02:13:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=69 CardID=HERO_04",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=30",
            "D 02:13:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=19 CardID=CORE_GIL_531",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=1",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=COST value=0",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=ATK value=0",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=1",
            "D 02:13:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=24 CardID=BE_255",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=2",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=COST value=1",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=ATK value=2",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=1",
            "D 02:13:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=66 CardID=PET_9_3",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2",
            "D 02:13:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=COSMETIC",
            "D 02:13:00.0100000 GameState.DebugPrintOptions() - id=2",
            "D 02:13:00.0100000 GameState.DebugPrintOptions() -   option 0 type=END_TURN mainEntity= error=INVALID errorParam=",
            "D 02:13:00.0100000 GameState.DebugPrintOptions() -   option 1 type=POWER mainEntity=[entityName=女巫的学徒 id=19 zone=HAND zonePos=1 cardId=CORE_GIL_531 player=1] error=NONE errorParam=",
            "D 02:13:00.0100000 GameState.DebugPrintOptions() -   option 2 type=POWER mainEntity=[entityName=始生浮龙 id=24 zone=HAND zonePos=2 cardId=BE_255 player=1] error=NONE errorParam=",
            "D 02:13:00.0200000 PowerTaskList.DebugPrintPower() - BLOCK_START BlockType=TRIGGER Entity=GameEntity EffectCardId= EffectIndex=0 Target=0",
            "D 02:13:00.0200000 PowerTaskList.DebugPrintPower() - BLOCK_END",
        ]
    )

    emitted: list[str] = []
    advisor = sdk_host.SdkReadOnlyAdvisor(tmp_path, sdk_host.LIVE_AGENT_STRATEGY_KEY, emitted.append)
    try:
        # Step 1: First poll publishes K1 to AgentTurnBroker
        advisor.poll()
        pkt1 = fresh_broker.wait_for_turn(timeout_sec=0.5)
        tok1 = pkt1["decision_token"]
        menu1 = pkt1["observation"]["legal_actions_menu"]
        idx_witch = next(
            item["index"]
            for item in menu1
            if item.get("action", {}).get("type") == "PLAY_CARD"
            and ("女巫的学徒" in str(item) or "CORE_GIL_531" in str(item))
        )

        def _submit_step1():
            time.sleep(0.01)
            fresh_broker.submit_action(
                decision_token=tok1,
                submission=DecisionSubmission(
                    action_index=idx_witch,
                    winrate=0.54,
                    reason="0费学徒站场补法术",
                ),
            )

        t1 = threading.Thread(target=_submit_step1)
        t1.start()
        advisor.poll()
        t1.join(timeout=1.0)
        assert advisor.match is not None
        assert "0费学徒站场补法术" in (advisor.match.get("recommendation") or "")
        assert any("0费学徒站场补法术" in ln for ln in emitted)

        # Step 2a: Player drags 女巫的学徒 onto board — first half of packet arrives BEFORE DebugPrintOptions() id=3,
        # AND PowerTaskList has NOT caught up (`client_animation_busy == True`!).
        _append_lines(
            [
                "D 02:13:56.5332900 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=[entityName=女巫的学徒 id=19 zone=HAND zonePos=1 cardId=CORE_GIL_531 player=1] EffectCardId= EffectIndex=0 Target=0 SubOption=-1",
                "D 02:13:56.5332900 GameState.DebugPrintPower() -     TAG_CHANGE Entity=19 tag=ZONE value=PLAY ",
                "D 02:13:56.5332900 GameState.DebugPrintPower() -     TAG_CHANGE Entity=19 tag=ZONE_POSITION value=1 ",
                "D 02:13:56.5332900 GameState.DebugPrintPower() -     TAG_CHANGE Entity=19 tag=EXHAUSTED value=1 ",
                "D 02:13:56.5332900 GameState.DebugPrintPower() -     TAG_CHANGE Entity=24 tag=ZONE_POSITION value=1 ",
                "D 02:13:56.5332900 GameState.DebugPrintPower() -     BLOCK_START BlockType=POWER Entity=19 EffectCardId= EffectIndex=0 Target=0",
                "D 02:13:56.5332900 GameState.DebugPrintPower() -         FULL_ENTITY - Creating ID=81 CardID=WORK_030",
                "D 02:13:56.5332900 GameState.DebugPrintPower() -             tag=CONTROLLER value=1",
                "D 02:13:56.5332900 GameState.DebugPrintPower() -             tag=CARDTYPE value=SPELL",
                "D 02:13:56.5332900 GameState.DebugPrintPower() -             tag=COST value=2",
                "D 02:13:56.5332900 GameState.DebugPrintPower() -             tag=ZONE value=HAND",
                "D 02:13:56.5332900 GameState.DebugPrintPower() -             tag=ZONE_POSITION value=2",
                "D 02:13:56.5332900 GameState.DebugPrintPower() -     BLOCK_END",
                "D 02:13:56.5332900 GameState.DebugPrintPower() - BLOCK_END",
            ]
        )

        # Polling in the 16ms gap immediately confirms the play on HUD (clearing 女巫的学徒!) and waits for id=3
        advisor.poll()
        assert advisor._state.client_animation_busy is True
        rec_mid = advisor.match.get("recommendation") or ""
        assert "0费学徒站场补法术" not in rec_mid
        assert "已确认操作，正在分析下一步" in rec_mid
        assert advisor._decision != advisor._decision_key(
            advisor._state,
            ls_mod.StrategyState(advisor._state) if hasattr(ls_mod, "StrategyState") else __import__("hpc_operator.perception.strategy", fromlist=["StrategyState"]).StrategyState(advisor._state),
            turn=2,
            mulligan=False,
            ours=True,
        )

        # Step 2b: DebugPrintOptions() id=3 arrives while `client_animation_busy` is STILL True (2.4s animation running!)
        _append_lines(
            [
                "D 02:13:56.5505540 GameState.DebugPrintOptions() - id=3",
                "D 02:13:56.5505540 GameState.DebugPrintOptions() -   option 0 type=END_TURN mainEntity= error=NONE errorParam=",
                "D 02:13:56.5505540 GameState.DebugPrintOptions() -   option 1 type=POWER mainEntity=[entityName=始生浮龙 id=24 zone=HAND zonePos=1 cardId=BE_255 player=1] error=NONE errorParam=",
                "D 02:13:56.5505540 GameState.DebugPrintOptions() -   option 2 type=POWER mainEntity=[entityName=冰冠堡垒宣传单 id=81 zone=HAND zonePos=2 cardId=WORK_030 player=1] error=REQ_ENOUGH_MANA errorParam=",
            ]
        )
        advisor.poll()
        assert advisor._state.client_animation_busy is True  # Still playing animation, yet Agent is ALREADY dispatched!
        pkt2 = fresh_broker.wait_for_turn(timeout_sec=0.5)
        tok2 = pkt2["decision_token"]
        assert tok2 != tok1

        # Cosmetic GameState tag change (PET_EVENT_ID on zone=COSMETIC) bumps `state.revision` while Agent thinks:
        # `tok2` MUST remain valid (no false STALE_REVISION churn on unchanged semantic board)!
        rev_before = advisor._state.revision
        _append_lines(
            [
                "D 02:13:57.1000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=66 tag=PET_EVENT_ID value=3 ",
            ]
        )
        advisor.poll()
        assert advisor._state.revision > rev_before
        pkt2_again = fresh_broker.wait_for_turn(timeout_sec=0.5)
        assert pkt2_again["decision_token"] == tok2

        menu2 = pkt2["observation"]["legal_actions_menu"]
        idx_wyrm = next(
            item["index"]
            for item in menu2
            if item.get("action", {}).get("type") == "PLAY_CARD"
            and ("始生浮龙" in str(item) or "BE_255" in str(item))
        )

        def _submit_step2():
            time.sleep(0.01)
            fresh_broker.submit_action(
                decision_token=tok2,
                submission=DecisionSubmission(
                    action_index=idx_wyrm,
                    winrate=0.58,
                    reason="1费浮龙继续站场",
                ),
            )

        t2 = threading.Thread(target=_submit_step2)
        t2.start()
        advisor.poll()
        t2.join(timeout=1.0)
        assert "1费浮龙继续站场" in (advisor.match.get("recommendation") or "")
        assert any("1费浮龙继续站场" in ln for ln in emitted)

        # Step 3: Enemy hero takes 2 face damage (`TAG_CHANGE Entity=69 tag=DAMAGE value=2`) -> triggers new decision key!
        _append_lines(
            [
                "D 02:14:02.0000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=69 tag=DAMAGE value=2 ",
                "D 02:14:02.0100000 GameState.DebugPrintOptions() - id=4",
                "D 02:14:02.0100000 GameState.DebugPrintOptions() -   option 0 type=END_TURN mainEntity= error=NONE errorParam=",
            ]
        )
        advisor.poll()
        assert "已确认操作，正在分析下一步" in (advisor.match.get("recommendation") or "")
        pkt3 = fresh_broker.wait_for_turn(timeout_sec=0.5)
        tok3 = pkt3["decision_token"]
        assert tok3 not in (tok1, tok2)
    finally:
        advisor.close()


def test_mcp_command_spec_honors_dev_root_and_windows_cli_skips_ps1(tmp_path: Path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "desktop"))
    from engine import agent as desktop_agent

    dev_repo = tmp_path / "dev_repo"
    (dev_repo / "packages" / "hpc-operator" / "src").mkdir(parents=True)
    monkeypatch.setenv("HEARTHPILOT_DEV_ROOT", str(dev_repo))
    _cmd, _args, env_map = desktop_agent._mcp_command_spec()
    py_parts = env_map.get("PYTHONPATH", "").split(os.pathsep)
    assert str(dev_repo / "packages" / "hpc-operator" / "src") in py_parts[0:5]

    if os.name == "nt":
        # Verify Windows `_find_mcp_cli_binary` never returns a `.ps1` shim
        fake_home = tmp_path / "win_home"
        npm_dir = fake_home / "AppData" / "Roaming" / "npm"
        npm_dir.mkdir(parents=True)
        (npm_dir / "codex.cmd").write_text("@echo off\n", encoding="utf-8")
        native_bin = fake_home / "AppData" / "Local" / "OpenAI" / "Codex" / "bin" / "rev1" / "codex.exe"
        native_bin.parent.mkdir(parents=True)
        native_bin.write_bytes(b"MZ")
        found = desktop_agent._find_mcp_cli_binary("codex", home_dir=fake_home)
        assert found is not None and found.lower().endswith("codex.exe")


def test_antigravity_2x_config_path_and_vscode_claude_discovery_and_custom_llm_prompt(tmp_path: Path, monkeypatch):
    """Regression for 3 live Windows bugs:
    1) Antigravity 2.x reads ~/.gemini/config/mcp_config.json (not legacy ~/.gemini/antigravity/mcp_config.json).
    2) Claude Code installed via VS Code extension ships native claude.exe under ~/.vscode/extensions.
    3) CustomOpenAiCompatibleStrategy must call GameObservation.to_compact_prompt_view (not to_agent_prompt_dict).
    """
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "desktop"))
    from engine import agent as desktop_agent

    # 1) Antigravity 2.x migrated ~/.gemini/config/ directory
    agy_home = tmp_path / "agy_home"
    (agy_home / ".gemini" / "config").mkdir(parents=True)
    (agy_home / ".gemini" / "config" / "mcp_config.json").write_text('{"mcpServers":{}}', encoding="utf-8")
    res, code = desktop_agent.api_agent_install_mcp({"client_id": "antigravity", "action": "install"}, home_dir=agy_home)
    assert code == 200 and res["ok"] is True
    agy_written = json.loads((agy_home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    assert "hearthpilot-client" in agy_written["mcpServers"]
    assert agy_written["mcpServers"]["hearthpilot-client"]["env"]["HPC_MCP_CLIENT_ID"] == "antigravity"

    # 2) VS Code extension native claude binary discovery
    ext_bin_name = "claude.exe" if os.name == "nt" else "claude"
    vscode_claude = (
        agy_home / ".vscode" / "extensions" / "anthropic.claude-code-2.1.353-win32-x64"
        / "resources" / "native-binary" / ext_bin_name
    )
    vscode_claude.parent.mkdir(parents=True)
    vscode_claude.write_bytes(b"MZ")
    found_claude = desktop_agent._find_mcp_cli_binary("claude_code", home_dir=agy_home)
    assert found_claude is not None and Path(found_claude) == vscode_claude

    # 3) CustomOpenAiCompatibleStrategy template uses to_compact_prompt_view + deterministic tactical_hints
    assert "to_compact_prompt_view(" in desktop_agent._CUSTOM_LLM_STRATEGY_PY
    assert "to_agent_prompt_dict" not in desktop_agent._CUSTOM_LLM_STRATEGY_PY
    assert "严禁空打幸运币" in desktop_agent._CUSTOM_LLM_STRATEGY_PY
    assert "严禁空打幸运币" in desktop_agent.MCP_PLAY_PROMPT_ZH
    ns: dict[str, object] = {"__file__": str(tmp_path / "strategy.py")}
    exec(compile(desktop_agent._CUSTOM_LLM_STRATEGY_PY, "<custom_llm>", "exec"), ns)
    strat_cls = ns["CustomOpenAiCompatibleStrategy"]
    build_hints = ns["_build_tactical_hints"]
    strat = strat_cls()
    captured: list[tuple[dict, str]] = []

    def fake_call_llm(prompt_obs: dict, *, correction: str = "") -> dict:
        captured.append((prompt_obs, correction))
        # First call simulates an empty-Coin blunder -> guardrail must reject and trigger 1-shot correction!
        if len(captured) == 1:
            return {"plan": "空打幸运币试试", "action_index": 2, "winrate": 0.5, "reason": "空打幸运币"}
        return {"plan": "先打寒冰箭解怪并保留幸运币", "action_index": 1, "winrate": 0.68, "reason": "寒冰箭直伤"}

    strat._call_llm = fake_call_llm
    obs = GameObservation(
        match_id="m_test_1",
        phase="MAIN_ACTION",
        turn=3,
        is_my_turn=True,
        me=PlayerSideView(
            player_id=1,
            hero_class="MAGE",
            mana=3,
            max_mana=3,
            hand=(
                CardEntityView(slot=0, card_id="CS2_024", name_zh="寒冰箭", card_type="SPELL", cost=2),
                CardEntityView(slot=1, card_id="GAME_005", name_zh="幸运币", card_type="SPELL", cost=0, is_coin=True),
            ),
            hand_count=2,
        ),
        opponent=PlayerSideView(
            player_id=2,
            hero_class="WARRIOR",
            board=(
                CardEntityView(slot=0, card_id="CS2_120", name_zh="高攻怪", card_type="MINION", cost=3, atk=6, health=3, max_health=3),
            ),
        ),
        legal_actions=(
            GameAction.end_turn(),
            GameAction.play_card(0),
            GameAction(
                type="PLAY_CARD",
                source=EntityRef(zone="HAND", slot=1, card_id="GAME_005", name="幸运币"),
                label="打出 幸运币",
            ),
        ),
    )
    trace = strat.decide(obs)
    # Must have performed 1-shot self-correction after empty-Coin attempt
    assert len(captured) == 2
    assert captured[0][1] == ""
    assert "严禁空打幸运币" in captured[1][1]
    assert "legal_actions_menu" in captured[0][0]
    assert "tactical_hints" in captured[0][0]
    # Mana=3, only non-coin card costs 2 -> Coin unlocks nothing, must warn!
    assert captured[0][0]["tactical_hints"]["coin_unlocks_play"] is False
    assert "严禁空打幸运币" in captured[0][0]["tactical_hints"]["coin_warning"]
    assert captured[0][0]["tactical_hints"]["opp_top_threats"] == ["高攻怪(6/3)"]
    assert trace.action.type == "PLAY_CARD"
    assert trace.reason == "寒冰箭直伤"
    assert trace.plan_preview == ("先打寒冰箭解怪并保留幸运币",)

    # Second step in the same turn must receive turn_context (previous_plan + done_this_turn)
    strat.decide(obs)
    assert "turn_context" in captured[-1][0]
    assert captured[-1][0]["turn_context"]["previous_plan"] == "先打寒冰箭解怪并保留幸运币"
    assert len(captured[-1][0]["turn_context"]["done_this_turn"]) == 1

    # Low HP vs high enemy board attack must trigger survival_warning
    danger_obs = GameObservation(
        phase="MAIN_ACTION",
        turn=12,
        is_my_turn=True,
        me=PlayerSideView(
            player_id=1,
            hero_class="MAGE",
            hero=CardEntityView(card_type="HERO", health=9, max_health=30),
            mana=6,
            max_mana=6,
        ),
        opponent=PlayerSideView(
            player_id=2,
            hero_class="WARRIOR",
            board=(
                CardEntityView(slot=0, card_id="A", name_zh="海盗A", card_type="MINION", cost=3, atk=5, health=3, max_health=3),
                CardEntityView(slot=1, card_id="B", name_zh="海盗B", card_type="MINION", cost=3, atk=4, health=3, max_health=3),
            ),
        ),
        legal_actions=(GameAction.end_turn(),),
    )
    dhints = build_hints(danger_obs)
    assert dhints["opp_visible_board_attack"] == 9
    assert dhints["survival_warning"] is True
    assert "严禁盲目打脸" in dhints["survival_note"]


def test_sdk_bridge_uses_hud_mulligan_first_with_ai_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """SDK/LLM/Agent strategies use the HUD mulligan data source first, falling back to provider AI only when unavailable."""
    from hpc_protocol import DecisionTrace, StrategyProvider
    from hpc_operator.runtime.bridge import ProtocolEngineBridge
    from hpc_operator.telemetry.sample_library import SampleLibraryStore

    isolated_store = SampleLibraryStore(root_dir=tmp_path / "hud_mull_samples")

    provider_calls: list[str] = []

    class _CountingProvider(StrategyProvider):
        provider_id = "test.llm"

        def decide(self, obs: GameObservation) -> DecisionTrace:
            provider_calls.append(obs.phase)
            return DecisionTrace(
                action=GameAction.keep_mulligan((0,), replace_slots=(1,)),
                winrate=0.55,
                reason="AI兜底换牌",
                provider_id=self.provider_id,
            )

    # Real card IDs: 1-cost Violet Spellwing (CORE_DRG_107) + 9-cost Kalecgos/high-cost Pyroblast (CS2_033 / EX1_279) + Coin
    fake_obs = GameObservation(
        match_id="m_hud_mull",
        phase="MULLIGAN",
        turn=0,
        is_my_turn=True,
        me=PlayerSideView(
            player_id=1,
            hero_class="MAGE",
            hand=(
                CardEntityView(slot=0, entity_id=1, card_id="CORE_DRG_107", name_zh="紫罗兰魔翼鸦", card_type="MINION", cost=1),
                CardEntityView(slot=1, entity_id=2, card_id="EX1_279", name_zh="炎爆术", card_type="SPELL", cost=10),
                CardEntityView(slot=2, entity_id=3, card_id="GAME_005", name_zh="幸运币", card_type="SPELL", cost=0, is_coin=True),
            ),
            hand_count=3,
        ),
        opponent=PlayerSideView(player_id=2, hero_class="DRUID"),
    )
    monkeypatch.setattr(
        "hpc_operator.runtime.bridge.observation_from_strategy_state",
        lambda *_a, **_kw: fake_obs,
    )
    logs: list[str] = []
    bridge = ProtocolEngineBridge(
        _CountingProvider(),
        strategy_key="ext:custom.llm-api",
        sample_store=isolated_store,
        report=logs.append,
    )
    replaced = bridge.choose_mulligan(SimpleNamespace(game_type="GT_RANKED"))
    # HUD Mulligan handled it directly -> ZERO calls to LLM provider, tossed 10-cost Pyroblast, kept 1-drop & Coin!
    assert provider_calls == []
    assert replaced == [1]
    assert any("[HUD 换牌]" in ln for ln in logs)

    # When HUD Mulligan cannot recognize cards (e.g. unknown synthetic card IDs), seamlessly fall back to AI provider!
    unknown_obs = GameObservation(
        match_id="m_hud_mull_fb",
        phase="MULLIGAN",
        turn=0,
        is_my_turn=True,
        me=PlayerSideView(
            player_id=1,
            hero_class="MAGE",
            hand=(
                CardEntityView(slot=0, entity_id=1, card_id="SYNTH_UNKNOWN_1", name_zh="未知牌A", card_type="MINION", cost=1),
                CardEntityView(slot=1, entity_id=2, card_id="SYNTH_UNKNOWN_2", name_zh="未知牌B", card_type="SPELL", cost=8),
            ),
            hand_count=2,
        ),
        opponent=PlayerSideView(player_id=2, hero_class="DRUID"),
    )
    monkeypatch.setattr(
        "hpc_operator.runtime.bridge.observation_from_strategy_state",
        lambda *_a, **_kw: unknown_obs,
    )
    replaced_fb = bridge.choose_mulligan(SimpleNamespace(game_type="GT_RANKED"))
    assert provider_calls == ["MULLIGAN"]
    assert replaced_fb == [1]


def test_custom_llm_strategy_blocks_friendly_damage_spell_blunder():
    """Verify 1-shot self-correction catches casting a pure damage spell onto our own minion (e.g. 传承之火 -> 己方先知)."""
    desktop_dir = str(REPO_ROOT / "desktop")
    if desktop_dir not in sys.path:
        sys.path.insert(0, desktop_dir)
    from engine import agent as agent_mod

    ns: dict[str, Any] = {"__file__": str(REPO_ROOT / "test_custom_llm_ff.py")}
    exec(compile(agent_mod._CUSTOM_LLM_STRATEGY_PY, "<custom_llm_ff>", "exec"), ns)
    strat = ns["CustomOpenAiCompatibleStrategy"]()
    strat.api_base = "https://example.invalid/v1"
    strat.model = "deepseek-test"

    calls: list[str] = []

    def _fake_call_llm(payload: dict[str, Any], *, correction: str = "") -> dict[str, Any]:
        calls.append(correction)
        if not correction:
            return {"plan": "给先知加伤", "action_index": 1, "winrate": 0.62, "reason": "误点己方先知"}
        return {"plan": "敌方空场留解牌", "action_index": 0, "winrate": 0.65, "reason": "敌方空场直接结束回合"}

    strat._call_llm = _fake_call_llm  # type: ignore[method-assign]
    obs = GameObservation(
        match_id="m_ff_guard",
        turn=6,
        phase="MAIN_ACTION",
        is_my_turn=True,
        me=PlayerSideView(
            player_id=1,
            hero_class="MAGE",
            mana=1,
            max_mana=3,
            hero=CardEntityView(card_type="HERO", health=28, max_health=30),
            hand=(
                CardEntityView(
                    slot=0,
                    entity_id=104,
                    card_id="SW_108t",
                    name_zh="传承之火",
                    card_type="SPELL",
                    cost=1,
                    can_use=True,
                    card_text_zh="对一个随从造成2点伤害。",
                ),
            ),
            board=(
                CardEntityView(
                    slot=0,
                    entity_id=48,
                    card_id="END_022",
                    name_zh="时光扭曲先知",
                    card_type="MINION",
                    cost=1,
                    atk=1,
                    health=2,
                    max_health=2,
                ),
            ),
        ),
        opponent=PlayerSideView(
            player_id=2,
            hero_class="DRUID",
            hero=CardEntityView(card_type="HERO", health=25, max_health=30),
            board=(),
        ),
        legal_actions=(
            GameAction.end_turn(),
            GameAction(
                type="PLAY_CARD",
                source=EntityRef(zone="HAND", slot=0, entity_id=104, card_id="SW_108t", name="传承之火"),
                target=EntityRef(zone="MY_BOARD", slot=0, entity_id=48, card_id="END_022", name="时光扭曲先知"),
                label="打出 传承之火 -> 时光扭曲先知",
            ),
        ),
    )
    trace = strat.decide(obs)
    assert len(calls) == 2
    assert "纯伤害解牌" in calls[1]
    assert trace.action.type == "END_TURN"

