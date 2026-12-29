from __future__ import annotations

from types import SimpleNamespace

import pytest

from hpc_operator.actuator.flow.mulligan_flow import MulliganFlow
from hpc_operator.actuator.fsm_runtime import ocr_probes
from hpc_operator.core.adapters.legacy.actions import PlayCardAction
from hpc_operator.core.adapters.legacy.recommendation import AdaptedAction
from hpc_operator.core.application.recommendation_flow import (
    FlowStepStatus,
    RecommendationFlow,
)
from hpc_operator.core.domain.recommendation import ActionKind, ProposedAction, SlotRef
from hpc_operator.telemetry import battle_record


class _DummyFrame:
    def __init__(self, exact_hash: str) -> None:
        self.exact_hash = exact_hash
        self.frame_id = "frame-1"
        self.foreground = self.panel_visible = True
        self.window_handle = 1


class _DummyCapture:
    crop_recommendation = (0, 0, 100, 100)

    def __init__(self, hash_fn) -> None:
        self._hash_fn = hash_fn

    def capture(self, **_kw):
        return _DummyFrame(self._hash_fn())


class _DummyReader:
    def __init__(self, text_fn) -> None:
        self._text_fn = text_fn

    def read(self, supplier, _crop):
        supplier()
        txt = self._text_fn()
        return SimpleNamespace(normalized_text=txt, lines=[], text=txt,
                               frame_id="frame-1", confidence=1.0)

    def read_frame(self, _frame, _crop):
        txt = self._text_fn()
        return SimpleNamespace(normalized_text=txt, lines=[], text=txt,
                               frame_id="frame-1", confidence=1.0)


class _DummyParser:
    def __init__(self, action_kind=ActionKind.PLAY_CARD, slot_index=6) -> None:
        self._kind = action_kind
        self._slot = slot_index

    def parse(self, evidence, turn_number: int, revision: int, **_kw):
        text = getattr(evidence, "normalized_text", str(evidence))
        return ProposedAction(
            action_id=f"box-{turn_number}-{revision}",
            frame_id="frame-1",
            created_at=1.0,
            turn_number=turn_number,
            log_revision=revision,
            action=self._kind,
            source=SlotRef("hand_slot", index=self._slot),
            raw_instruction=text,
            normalized_instruction=text,
        )


class _DummyValidator:
    def validate(self, proposed, adapted, _sf, _cf, _ce, _state, _rev, _phase, consumed, _stopped):
        key = consumed.key_for(proposed, adapted)
        if consumed.contains(key):
            return SimpleNamespace(accepted=False, code="already_consumed", value=None)
        return SimpleNamespace(accepted=True, code="ok", value=(adapted, key))


class _DummyController:
    def __init__(self) -> None:
        self.executed: list[str] = []
        self.logs: list[str] = []

    def execute(self, action, _state):
        ent = getattr(action, "hand_entity_id", None) or getattr(action, "attacker_entity_id", None)
        self.executed.append(str(ent))
        return SimpleNamespace(executed=True, cancelled=False, recovery_needed=False, message=f"已执行：{ent}")

    def output(self, msg: str) -> None:
        self.logs.append(msg)


def test_bug02_box_slot_lock_prevents_double_play_after_hand_shift():
    rec_text = "打出6号位法术"
    frame_hash = "h1"
    hand = [
        SimpleNamespace(entity_id=f"e{i}", card_id=f"C{i}", cardtype="SPELL", name=f"Card{i}", cost=1)
        for i in range(1, 8)
    ]
    state = SimpleNamespace(is_my_turn=True, game_num_turns_in_play=13, my_hand_cards=hand)
    rev = 10

    def adapter(proposed, st):
        card = st.my_hand_cards[proposed.source.index - 1]
        return AdaptedAction(
            PlayCardAction(proposed.source.index - 1, card.card_id, card.cardtype, hand_entity_id=card.entity_id),
            source_entity_id=card.entity_id,
            target_entity_id=None,
            postcondition="hand_card_left",
        )

    ctrl = _DummyController()
    flow = RecommendationFlow(
        capture=_DummyCapture(lambda: frame_hash),
        reader=_DummyReader(lambda: rec_text),
        parser=_DummyParser(ActionKind.PLAY_CARD, 6),
        state_supplier=lambda: (state, rev),
        adapter=adapter,
        validator=_DummyValidator(),
        controller=ctrl,
        sleep=lambda _s: None,
        clock=lambda: 100.0,
        box_ai=True,
        waiting_update_timeout=0.0,
    )

    # First execution plays entity e6
    res1 = flow.run_player_turn_step()
    assert res1.status in (FlowStepStatus.EXECUTED, FlowStepStatus.OBSERVE)
    assert ctrl.executed == ["e6"]

    # Simulate e6 leaving hand -> e7 shifts into slot 6, while Box UI hasn't refreshed!
    hand.pop(5)  # remove e6; slot 6 is now e7
    rev = 11
    res2 = flow.run_player_turn_step()
    assert res2.status == FlowStepStatus.OBSERVE
    assert res2.diagnostics == "waiting_recommendation_update"
    assert ctrl.executed == ["e6"]  # MUST NOT play e7!


def test_bug02_box_slot_lock_releases_after_grace_or_raw_text_change():
    now = [100.0]
    rec_text = ["打出2号位法术"]
    raw_text = ["打出2号位法术\n私藏魔杖"]
    frame_hash = ["h1"]
    hand = [
        SimpleNamespace(entity_id=f"e{i}", card_id=f"C{i}", cardtype="SPELL", name=f"Card{i}", cost=1)
        for i in range(1, 6)
    ]
    state = SimpleNamespace(is_my_turn=True, game_num_turns_in_play=14, my_hand_cards=hand)
    rev = [20]

    class _RawReader(_DummyReader):
        def read(self, supplier, _crop):
            supplier()
            return SimpleNamespace(normalized_text=rec_text[0], lines=[], text=raw_text[0])

        def read_frame(self, _frame, _crop):
            return SimpleNamespace(normalized_text=rec_text[0], lines=[], text=raw_text[0])

    def adapter(proposed, st):
        card = st.my_hand_cards[proposed.source.index - 1]
        return AdaptedAction(
            PlayCardAction(proposed.source.index - 1, card.card_id, card.cardtype, hand_entity_id=card.entity_id),
            source_entity_id=card.entity_id,
            target_entity_id=None,
            postcondition="hand_card_left",
        )

    # Case 1: Box explicitly updates raw card text -> immediate release without stalling.
    ctrl1 = _DummyController()
    flow1 = RecommendationFlow(
        capture=_DummyCapture(lambda: frame_hash[0]),
        reader=_RawReader(lambda: rec_text[0]),
        parser=_DummyParser(ActionKind.PLAY_CARD, 2),
        state_supplier=lambda: (state, rev[0]),
        adapter=adapter,
        validator=_DummyValidator(),
        controller=ctrl1,
        sleep=lambda _s: None,
        clock=lambda: now[0],
        box_ai=True,
        waiting_update_timeout=0.0,
    )
    flow1.run_player_turn_step()
    assert ctrl1.executed == ["e2"]

    hand.pop(1)  # e2 leaves hand; e3 shifts into slot 2
    rev[0] = 21
    raw_text[0] = "打出2号位法术\n奥术弹幕"
    flow1.run_player_turn_step()
    assert ctrl1.executed == ["e2", "e3"]

    # Case 2: Identical raw text (e.g. duplicate copy in hand) -> blocks briefly, then releases after grace+settle.
    hand.pop(1)  # e3 leaves hand; e4 shifts into slot 2
    rev[0] = 22
    res_block = flow1.run_player_turn_step()
    assert res_block.status == FlowStepStatus.OBSERVE
    assert res_block.diagnostics == "waiting_recommendation_update"
    assert ctrl1.executed == ["e2", "e3"]

    now[0] += 4.0  # past both 3.5s grace and 1.5s settle
    flow1.run_player_turn_step()
    assert ctrl1.executed == ["e2", "e3", "e4"]


def test_bug01_unconfirmed_pending_stops_after_max_retries_and_detects_turn_end():
    now = [0.0]
    turn_state = SimpleNamespace(
        is_my_turn=True,
        game_num_turns_in_play=10,
        my_hand_cards=[],
        my_minions=[],
        my_locations=[],
        my_hero=SimpleNamespace(entity_id="hero-1", num_attacks_this_turn=0),
    )
    rev = [100]
    ctrl = _DummyController()

    def adapter(proposed, st):
        return AdaptedAction(
            SimpleNamespace(attacker_entity_id="hero-1"),
            source_entity_id="hero-1",
            target_entity_id="oppo-hero",
            postcondition="attacker_attacked",
        )

    flow = RecommendationFlow(
        capture=_DummyCapture(lambda: "h-atk"),
        reader=_DummyReader(lambda: "操作我方英雄攻击"),
        parser=_DummyParser(ActionKind.ATTACK, 1),
        state_supplier=lambda: (turn_state, rev[0]),
        adapter=adapter,
        validator=_DummyValidator(),
        controller=ctrl,
        sleep=lambda _s: None,
        clock=lambda: now[0],
        box_ai=True,
        pending_timeout=3.0,
        max_pending_retries=2,
        fallback_enabled=False,
    )

    # Initial dispatch -> pending
    flow.run_player_turn_step()
    assert len(ctrl.executed) == 1

    # Advance past pending_timeout twice; revision stays stuck at 100
    for expected in (2, 3):
        now[0] += 3.5
        flow.run_player_turn_step()  # expires pending -> discards and clears
        flow.run_player_turn_step()  # replays
        assert len(ctrl.executed) == expected

    # On 3rd expiry (attempts == 2 == max_pending_retries), MUST stop replaying even without fallback_planner!
    now[0] += 3.5
    res = flow.run_player_turn_step()
    assert res.status == FlowStepStatus.OBSERVE
    assert res.diagnostics == "waiting_recommendation_update"
    assert flow.pending_action is None
    assert len(ctrl.executed) == 3

    # A still-available attacker cannot bypass the limit via the repeat path.
    for _ in range(3):
        now[0] += 9
        assert flow.run_player_turn_step().diagnostics == "waiting_recommendation_update"
    assert len(ctrl.executed) == 3

    # Also test turn-end idempotency fallback on fresh pending
    flow2 = RecommendationFlow(
        capture=_DummyCapture(lambda: "h-atk2"),
        reader=_DummyReader(lambda: "操作我方英雄攻击"),
        parser=_DummyParser(ActionKind.ATTACK, 1),
        state_supplier=lambda: (turn_state, rev[0]),
        adapter=adapter,
        validator=_DummyValidator(),
        controller=ctrl,
        sleep=lambda _s: None,
        clock=lambda: now[0],
        box_ai=True,
        pending_timeout=3.0,
        max_pending_retries=2,
    )
    flow2.run_player_turn_step()
    # Turn changes to opponent even if revision didn't advance past check
    turn_state.is_my_turn = False
    now[0] += 3.5
    res_turn = flow2.run_player_turn_step()
    assert res_turn.status == FlowStepStatus.OBSERVE
    assert len(ctrl.executed) == 4  # never replayed after turn ended


@pytest.mark.parametrize("change", ["entity", "turn", "rewind", "game", "fallback"])
def test_stale_prepare_stays_blocked_beyond_update_timeout(change):
    now = [0.0]
    ctrl = _DummyController()
    hand = [SimpleNamespace(entity_id=str(i), card_id=f"C{i}") for i in range(1, 8)]
    state = SimpleNamespace(
        game_generation=81, game_num_turns_in_play=6, is_my_turn=True,
        my_hand_cards=hand, my_last_mana=2, reset_count=0,
    )

    def adapt(proposed, snapshot):
        entity = snapshot.my_hand_cards[proposed.source.index - 1].entity_id
        return AdaptedAction(SimpleNamespace(hand_entity_id=entity),
                             entity, None, "tempt_mana_spent")

    fallback_calls = []

    def plan(snapshot, mana, stopped):
        fallback_calls.append(now[0])
        return [], 0

    flow = RecommendationFlow(
        capture=_DummyCapture(lambda: "same-frame"),
        reader=_DummyReader(lambda: "预备7号位卡牌"),
        parser=_DummyParser(ActionKind.TRADE_CARD, 7),
        state_supplier=lambda: (state, 100), adapter=adapt,
        validator=_DummyValidator(), controller=ctrl,
        sleep=lambda _: None, clock=lambda: now[0], box_ai=True,
        pending_timeout=3, max_pending_retries=2, waiting_update_timeout=8,
        fallback_enabled=change == "fallback",
        fallback_planner=SimpleNamespace(plan=plan), fallback_fail_streak=2,
        fallback_stall_seconds=0,
    )
    for tick in (0, 9, 19, 28, 29, 37, 47, 56, 65, 73):
        now[0] = tick
        result = flow.run_player_turn_step()
        if tick >= 28 and change != "fallback":
            assert result.diagnostics == "waiting_recommendation_update"
    assert ctrl.executed == ["7"] * 3

    if change == "fallback":
        assert fallback_calls[0] == 29
        return
    assert not fallback_calls
    if change == "entity":
        hand[-1] = SimpleNamespace(entity_id="8", card_id="C7")
        # Keep the normal same-slot protection until the new card settles.
        assert flow.run_player_turn_step().diagnostics == "waiting_recommendation_update"
        now[0] += 4
    elif change == "turn":
        state.game_num_turns_in_play += 2
    elif change == "rewind":
        state.reset_count += 1
    else:
        state.game_generation += 1
    flow.run_player_turn_step()
    assert ctrl.executed == ["7"] * 3 + [hand[-1].entity_id]


@pytest.mark.parametrize("box_ai,first_commit_fails", [(True, False), (False, False), (True, True)])
def test_mulligan_persistent_button_only_retries_confirmation(monkeypatch, box_ai, first_commit_fails):
    from hpc_operator.actuator import fsm_action as fsm

    state = SimpleNamespace(
        game_generation=1, game_num_turns_in_play=0, is_end=False,
        my_hand_cards=[SimpleNamespace(card_id=str(i), entity_id=i) for i in range(3)],
    )
    calls = []

    def commit():
        calls.append("confirm")
        if first_commit_fails and calls.count("confirm") == 1:
            raise RuntimeError("click failed")

    flow = MulliganFlow(
        SimpleNamespace(replace_starting_card=lambda i, n: calls.append(i),
                        commit_choose_card=commit, cancel_click=lambda: None),
        lambda: SimpleNamespace(normalized_instruction="替换1、3号位", mulligan_slots=(1, 3)),
        lambda: state, local_chooser=lambda _: [0, 2],
    )
    snapshots = iter([state] * 26)
    started = SimpleNamespace(game_num_turns_in_play=1, is_end=False)
    monkeypatch.setattr(fsm, "log_state", state)
    monkeypatch.setattr(fsm, "mulligan_delay_generation", 1)
    monkeypatch.setattr(fsm, "quitting_flag", False)
    monkeypatch.setattr(fsm, "print_out", lambda: None)
    monkeypatch.setattr(fsm, "refresh_snapshot", lambda: next(snapshots, started))
    monkeypatch.setattr(fsm, "recommendation_config", SimpleNamespace(mulligan_retry_delay_seconds=1))
    monkeypatch.setattr(fsm, "recommendation_flow", SimpleNamespace(box_ai=box_ai))
    monkeypatch.setattr(fsm, "auto_mulligan_flow", flow)
    monkeypatch.setattr(fsm, "_box_fallback", None)
    monkeypatch.setattr(fsm, "_abort_if_box_crashed", lambda **kw: False)
    monkeypatch.setattr(fsm, "_warn_if_box_cdp_degraded", lambda: None)
    monkeypatch.setattr(fsm, "_wait_confirm_panel_ready", lambda: True)
    monkeypatch.setattr(fsm, "confirm_button_present", lambda: True)
    monkeypatch.setattr(fsm, "_report_mulligan_diagnostic", lambda *_: None)
    monkeypatch.setattr(fsm, "time", SimpleNamespace(sleep=lambda _: None))

    assert fsm.ChoosingCardAction() == fsm.FSM_BATTLING
    assert calls == [0, 2, "confirm", "confirm", "confirm"]


def test_mulligan_confirmation_requires_original_hand_and_live_panel():
    state = SimpleNamespace(
        game_generation=1, game_num_turns_in_play=0, is_end=False,
        my_hand_cards=[SimpleNamespace(card_id=str(i), entity_id=i) for i in range(3)],
    )
    commits = []
    stopped = [False]
    flow = MulliganFlow(
        SimpleNamespace(commit_choose_card=lambda: commits.append(1)),
        None, lambda: state, stopped=lambda: stopped[0],
    )
    flow.run_local()
    assert not flow.retry_confirmation(lambda: False)
    stopped[0] = True
    assert not flow.retry_confirmation(lambda: True)
    stopped[0] = False
    state.game_num_turns_in_play = 1
    assert not flow.retry_confirmation(lambda: True)
    state.game_num_turns_in_play = 0
    state.game_generation += 1
    assert not flow.retry_confirmation(lambda: True)
    state.game_generation -= 1
    state.my_hand_cards[0].entity_id = 99
    assert not flow.retry_confirmation(lambda: True)
    assert commits == [1]
    flow.reset_delay()
    assert not flow.selection_applied


def test_bug04_battle_record_clears_transient_retry_detail_on_execution():
    records = [
        {
            "t": 1000.0,
            "level": "INFO",
            "kind": "recommendation",
            "text": "[推荐] 选择第1个选项",
            "info": {"text": "选择第1个选项"},
        },
        {
            "t": 1001.0,
            "level": "INFO",
            "kind": "retry",
            "text": "当前推荐暂不可执行，继续重试：choice_panel_pending",
            "info": {"reason": "choice_panel_pending"},
        },
        {
            "t": 1004.0,
            "level": "INFO",
            "kind": "execution",
            "text": "[执行] 选择1号位选项",
            "info": {"text": "选择1号位选项"},
        },
    ]
    blocks = battle_record.build_blocks(records)
    assert len(blocks) == 1
    step = blocks[0]["steps"][0]
    assert step["retry_reasons"] == {"choice_panel_pending": 1}
    assert step["detail"] == ""


def test_bug07_turn_end_probe_throttles_identical_warnings():
    reports: list[str] = []
    now = [0.0]
    fake_fsm = SimpleNamespace(
        log_state=SimpleNamespace(game_generation=1),
        player_turn_ready_key=None,
        _turn_ready_probe_key=None,
        _turn_ready_next_probe_at=0.0,
        _turn_end_last_text="",
        _turn_end_last_lines=[],
        time=SimpleNamespace(monotonic=lambda: now[0]),
        recommendation_config=SimpleNamespace(turn_start_probe_interval_seconds=2.0),
        recommendation_flow=SimpleNamespace(box_ai=True),
        end_turn_button_present=lambda: False,
        _report_automation_diagnostic=lambda _code, msg: reports.append(msg),
        manual_controller=SimpleNamespace(output=lambda _m: None),
        _box_dom_dom_only=False,
        _box_dom_dom_reader=None,
    )
    snap = SimpleNamespace(is_my_turn=True, game_num_turns_in_play=4, log_revision=1)
    for i in range(12):
        now[0] = i * 2.5
        ocr_probes.player_turn_ready(fake_fsm, snap)
    # 12 polls with unchanged text -> only 1st and 10th logged!
    assert len(reports) == 2


@pytest.mark.parametrize("new_text,expected", [
    ("打出1号位法术", "TIME_000ta"),
    ("打出1号位法术\n回溯时间线", "TIME_000tb"),
    ("选择我方2号位卡牌", "TIME_000tb"),
    ("维持时间线", "TIME_000ta"),
])
def test_timeline_preempts_stale_play_and_local_fallback(new_text, expected):
    from hpc_operator.core.adapters.legacy.recommendation import RecommendationAdapter
    from hpc_operator.core.adapters.legacy.recommendation_parser import RecommendationParser
    from hpc_operator.guardian.safety.recommendation_validator import RecommendationValidator

    now = [0.0]
    rev = [100]
    text = ["打出1号位法术"]
    state = SimpleNamespace(
        game_num_turns_in_play=11, is_my_turn=True, my_hand_cards=[],
        discover_choice_count=None, discover_choice_pending=True,
        general_choice_cards={0: "TIME_000ta", 1: "TIME_000tb"},
        general_choice_entity_ids={0: "147", 1: "148"}, general_choice_seq=3,
    )
    actions = []
    plans = []

    def execute(action, snapshot, **kw):
        actions.append(action.timeline_card_id)
        state.discover_choice_count = None
        state.general_choice_cards = {}
        rev[0] += 1
        return SimpleNamespace(executed=True, recovery_needed=False, message="ok")

    flow = RecommendationFlow(
        capture=_DummyCapture(lambda: "frame"), reader=_DummyReader(lambda: text[0]),
        parser=RecommendationParser(), adapter=RecommendationAdapter(),
        state_supplier=lambda: (SimpleNamespace(**vars(state)), rev[0]),
        validator=RecommendationValidator(), controller=SimpleNamespace(execute=execute),
        sleep=lambda _: None, clock=lambda: now[0], box_ai=True,
        fallback_enabled=True, fallback_stall_seconds=1, fallback_fail_streak=1,
        fallback_planner=SimpleNamespace(plan=lambda *a, **kw: plans.append(True)),
    )
    # The source spell left hand. The box still wants to play slot 1.
    old = _DummyParser(ActionKind.PLAY_CARD, 1).parse(text[0], 11, 99)
    flow._set_pending(old, AdaptedAction(None, "16", None, "hand_card_left"),
                      SimpleNamespace(), 99)
    assert flow.run_player_turn_step().status == FlowStepStatus.OBSERVE
    assert flow.pending_action is None
    state.discover_choice_pending = False
    state.discover_choice_count = 2
    now[0] = 3
    assert flow.run_player_turn_step().diagnostics == "waiting_recommendation_update"
    now[0] = 7.9
    flow.run_player_turn_step()
    assert not actions and not plans
    text[0] = new_text
    now[0] = 8.1
    result = flow.run_player_turn_step()
    assert actions == [expected]
    assert not plans
    assert result.status in (FlowStepStatus.OBSERVE, FlowStepStatus.EXECUTED)


def test_box_dom_unsupported_banner_and_choice_fallback_for_assemble_discover_timeline():
    """When HSBox shows '推荐打法暂未适配当前版本' or repeatedly fails while a GENERAL choice
    (2x2 Assemble like BE_087 至暗深处, Discover 1-4, or Timeline) is open, automatically pick
    a valid option instead of stalling the turn until rope."""
    from hpc_operator.core.adapters.legacy.actions import AssembleChoiceAction, DiscoverChoiceAction
    from hpc_operator.core.adapters.legacy.recommendation import RecommendationAdapter
    from hpc_strategies.hsbox.box_api.reader import BoxApiRecommendationReader, BoxDomSource
    from hpc_strategies.hsbox.ocr.stable_reader import OcrRejectedError

    # 1) BoxDomSource + BoxApiRecommendationReader detects '推荐打法暂未适配当前版本' and skips OCR
    class _UnsupportedDom(BoxDomSource):
        def _page_list(self, now):
            return [{"url": "https://hs-web-embed.lushi.163.com/client-jipaiqi/analysis"}]

        def _evaluate_page(self, page, now):
            return "对手记牌器 推荐打法 Beta 推荐打法暂未适配当前版本，请留意后续更新公告"

    ocr_calls = {"n": 0}
    fake_ocr = SimpleNamespace(
        backend=SimpleNamespace(),
        read=lambda *a, **kw: (ocr_calls.__setitem__("n", ocr_calls["n"] + 1), None)[1],
        read_frame=lambda *a, **kw: (ocr_calls.__setitem__("n", ocr_calls["n"] + 1), None)[1],
    )
    reader = BoxApiRecommendationReader(
        config={},
        fallback=fake_ocr,
        source=_UnsupportedDom(),
        allow_ocr_fallback=True,
        stable_interval_seconds=0.0,
        stable_attempts=1,
    )
    raised = None
    try:
        reader.read(lambda: SimpleNamespace(exact_hash="h", frame_id="f"), lambda f: f)
    except OcrRejectedError as exc:
        raised = exc
    assert raised is not None and "box_recommendation_unsupported" in str(raised)
    assert ocr_calls["n"] == 0

    # 2) Assemble choice fallback (BE_087 至暗深处 with paired cardIds TIME_100 / CS3_025)
    now = [100.0]
    rev = [10]
    state = SimpleNamespace(
        game_num_turns_in_play=7,
        is_my_turn=True,
        my_hand_cards=[],
        my_minions=[],
        my_locations=[],
        oppo_minions=[],
        oppo_locations=[],
        my_hero=None,
        oppo_hero=None,
        hand_entry_count=0,
        reset_count=0,
        discover_choice_count=4,
        discover_choice_pending=False,
        general_choice_seq=4,
        general_choice_source_card_id="BE_087",
        general_choice_cards={0: "TIME_100", 1: "TIME_100", 2: "CS3_025", 3: "CS3_025"},
        general_choice_entity_ids={0: "98", 1: "99", 2: "100", 3: "101"},
        power_options={},
    )

    class _FailingReader:
        def __init__(self, exc_code: str) -> None:
            self.exc_code = exc_code

        def read(self, frame_supplier, crop_fn):
            raise OcrRejectedError(self.exc_code, (None,))

        def read_frame(self, frame, crop_fn):
            raise OcrRejectedError(self.exc_code, (None,))

    class _ChoiceController:
        def __init__(self) -> None:
            self.executed = []

        def execute(self, action, _st):
            self.executed.append(action)
            rev[0] += 1
            state.discover_choice_count = None
            state.general_choice_cards = {}
            state.general_choice_entity_ids = {}
            return SimpleNamespace(executed=True, recovery_needed=False, message="ok")

    ctrl = _ChoiceController()
    fail_reader = _FailingReader("box_recommendation_unsupported")
    flow = RecommendationFlow(
        capture=_DummyCapture(lambda: "h-asm"),
        reader=fail_reader,
        parser=_DummyParser(ActionKind.ASSEMBLE_CHOICE, 1),
        state_supplier=lambda: (SimpleNamespace(**vars(state)), rev[0]),
        adapter=RecommendationAdapter(),
        validator=_DummyValidator(),
        controller=ctrl,
        sleep=lambda _s: None,
        clock=lambda: now[0],
        box_ai=True,
        post_action_delay=0.0,
    )
    # 1st tick observes unsupported -> waits briefly; 2nd tick triggers AssembleChoiceAction(0)
    r1 = flow.run_player_turn_step()
    assert r1.status == FlowStepStatus.RETRY and len(ctrl.executed) == 0
    now[0] += 0.5
    r2 = flow.run_player_turn_step()
    assert r2.status == FlowStepStatus.EXECUTED
    assert len(ctrl.executed) == 1
    assert isinstance(ctrl.executed[0], AssembleChoiceAction)
    assert ctrl.executed[0].choice_index == 0
    assert ctrl.executed[0].choice_entity_id == "98"

    # 3) Normal 3-option Discover fallback after generic recommendation_not_stable >= 5s
    fail_reader.exc_code = "recommendation_not_stable"
    state.discover_choice_count = 3
    state.general_choice_seq = 5
    state.general_choice_source_card_id = "Core_UNG_072"
    state.general_choice_cards = {0: "DEEP_027", 1: "CORE_CS2_179", 2: "CORE_LOOT_013"}
    state.general_choice_entity_ids = {0: "81", 1: "84", 2: "85"}
    r3 = flow.run_player_turn_step()
    assert r3.status == FlowStepStatus.RETRY and len(ctrl.executed) == 1
    now[0] += 5.5
    r4 = flow.run_player_turn_step()
    assert r4.status == FlowStepStatus.EXECUTED
    assert len(ctrl.executed) == 2
    assert isinstance(ctrl.executed[1], DiscoverChoiceAction)
    assert ctrl.executed[1].choice_index == 0 and ctrl.executed[1].choice_count == 3

    # 4) Timeline (TIME_000ta/TIME_000tb) always picks Keep (TIME_000ta)
    fail_reader.exc_code = "box_recommendation_unsupported"
    state.discover_choice_count = 2
    state.general_choice_seq = 6
    state.general_choice_source_card_id = "TIME_000"
    state.general_choice_cards = {0: "TIME_000tb", 1: "TIME_000ta"}
    state.general_choice_entity_ids = {0: "201", 1: "202"}
    flow.run_player_turn_step()
    now[0] += 2.0
    r5 = flow.run_player_turn_step()
    assert r5.status == FlowStepStatus.EXECUTED
    assert isinstance(ctrl.executed[2], DiscoverChoiceAction)
    assert ctrl.executed[2].timeline_card_id == "TIME_000ta"

    # 5) Safety guard: never fires on hearthstone_not_foreground
    fail_reader.exc_code = "hearthstone_not_foreground"
    state.discover_choice_count = 3
    state.general_choice_seq = 7
    state.general_choice_cards = {0: "A", 1: "B", 2: "C"}
    state.general_choice_entity_ids = {0: "301", 1: "302", 2: "303"}
    flow.run_player_turn_step()
    now[0] += 10.0
    r6 = flow.run_player_turn_step()
    assert r6.status == FlowStepStatus.RETRY and len(ctrl.executed) == 3


def test_zombeast_consecutive_discover_in_box_dom_mode_never_deadlocks(monkeypatch):
    """Regression for 围攻城门 (TLC_EVENT_400) Build-A-Beast 2nd Discover stall in Box DOM mode.

    Covers five real Box DOM flows end-to-end with DomOnlyCapture + BoxApiRecommendationReader +
    RecommendationParser + RecommendationAdapter + RecommendationValidator:
      1. Choice #2 updates Box DOM to a new beast at the SAME slot after pending was pinned ->
         immediate release & execution on the same tick.
      2. Choice #2 opens while Box DOM stays frozen on Choice #1's stale text -> waits brief
         grace window, then clears pending and executes Choice #2 instead of deadlocking to rope.
      3. Choice #2 opens and Box DOM refreshes to a new beast at the same slot within
         _verify_result -> DomOnlyCapture (exact_hash='') detects DOM text change and completes
         immediately without pinning pending_action.
      4. Choice #2 has fewer slots than Choice #1's frozen Box DOM text -> clears pending after
         grace window and hands off to _maybe_box_choice_fallback cleanly.
      5. Single Discover closes cleanly (no Choice #2) while Box DOM stays frozen on Choice #1
         text -> never misclicks a matching hand card via _adapt_choice_target_only, and
         _maybe_box_fallback can still rescue after fallback_stall_seconds.
    """
    from hpc_operator.actuator.recommendation_config import RecommendationConfig
    from hpc_operator.core.adapters.legacy.actions import DiscoverChoiceAction
    from hpc_operator.core.adapters.legacy.recommendation import RecommendationAdapter
    from hpc_operator.core.adapters.legacy.recommendation_parser import RecommendationParser
    from hpc_operator.guardian.safety import recommendation_validator as validator_mod
    from hpc_operator.guardian.safety.recommendation_validator import RecommendationValidator
    from hpc_strategies.hsbox.box_api.dom_capture import DomOnlyCapture
    from hpc_strategies.hsbox.box_api.reader import (
        BATTLE_REQUIRED_HINTS,
        BoxApiRecommendationReader,
        BoxDomSource,
    )

    monkeypatch.setattr(validator_mod, "_live_client_size", lambda: None)

    class _FakeDomSource(BoxDomSource):
        def __init__(self, text_ref: list[str]) -> None:
            super().__init__(port=9222, timeout=0.5)
            self._text_ref = text_ref

        def read_text(self, required_hints=()):
            return self._text_ref[0]

    def _make_state(choice_count, seq, cards, eids):
        return SimpleNamespace(
            game_num_turns_in_play=8,
            is_my_turn=True,
            my_hand_cards=[],
            my_minions=[],
            my_locations=[],
            oppo_minions=[],
            oppo_locations=[],
            my_hero=None,
            oppo_hero=None,
            hand_entry_count=0,
            reset_count=0,
            discover_choice_count=choice_count,
            discover_choice_pending=False,
            general_choice_seq=seq,
            general_choice_source_card_id="TLC_EVENT_400",
            general_choice_cards=dict(cards),
            general_choice_entity_ids=dict(eids),
            target_choice_id=None,
            power_options={},
        )

    def _build_env(dom_text, state_box, rev_box, now_box, on_execute):
        cfg = RecommendationConfig()
        parser = RecommendationParser()
        capture = DomOnlyCapture(
            cfg,
            clock=lambda: now_box[0],
            window_reader=lambda: (1001, True, cfg.desktop_size),
            process_checker=lambda: True,
        )
        reader = BoxApiRecommendationReader(
            cfg,
            fallback=SimpleNamespace(backend=SimpleNamespace()),
            source=_FakeDomSource(dom_text),
            required_hints=BATTLE_REQUIRED_HINTS,
            text_normalizer=parser.normalize_action_text,
            stable_interval_seconds=0.0,
            stable_attempts=2,
            allow_ocr_fallback=False,
            clock=lambda: now_box[0],
        )

        class _Ctrl:
            def __init__(self):
                self.executed = []

            def execute(self, action, _st):
                self.executed.append(action)
                on_execute(action)
                return SimpleNamespace(
                    executed=True,
                    cancelled=False,
                    recovery_needed=False,
                    message=f"discover:{getattr(action, 'choice_entity_id', '')}",
                )

            def output(self, _msg):
                pass

        ctrl = _Ctrl()
        flow = RecommendationFlow(
            capture=capture,
            reader=reader,
            parser=parser,
            state_supplier=lambda: (SimpleNamespace(**vars(state_box[0])), rev_box[0]),
            adapter=RecommendationAdapter(),
            validator=RecommendationValidator(cfg),
            controller=ctrl,
            sleep=lambda _s: None,
            clock=lambda: now_box[0],
            box_ai=True,
            pending_timeout=3.0,
            box_choice_fallback_seconds=4.0,
            post_action_delay=0.0,
        )
        return flow, ctrl

    # --- Case 1: Same slot, updated beast card name on Choice #2 (delayed DOM refresh) ---
    now1 = [100.0]
    rev1 = [10]
    dom1 = ["打法参考A\n选择我方1号位卡牌\n森林狼\n打法参考B\n选择我方2号位卡牌\n恐狼前锋"]
    st1 = [_make_state(3, 1, {0: "DS1_175", 1: "EX1_162", 2: "CS2_120"}, {0: "101", 1: "102", 2: "103"})]

    def _on_exec_1(action):
        rev1[0] += 1
        if action.choice_entity_id == "101":
            st1[0] = _make_state(3, 2, {0: "CS2_172", 1: "CS2_119", 2: "CS2_173"}, {0: "201", 1: "202", 2: "203"})
        else:
            st1[0] = _make_state(None, 2, {}, {})

    flow1, ctrl1 = _build_env(dom1, st1, rev1, now1, _on_exec_1)
    r1 = flow1.run_player_turn_step()
    assert r1.status == FlowStepStatus.OBSERVE
    assert r1.diagnostics == "waiting_recommendation_update"
    assert flow1.pending_action is not None
    assert [a.choice_entity_id for a in ctrl1.executed] == ["101"]

    # Box DOM refreshes to Choice #2's beast at the SAME slot 1!
    dom1[0] = "打法参考A\n选择我方1号位卡牌\n血沼迅猛龙\n打法参考B\n选择我方3号位卡牌\n蓝鳃战士"
    now1[0] += 0.4
    flow1.run_player_turn_step()
    assert [a.choice_entity_id for a in ctrl1.executed] == ["101", "201"]
    assert isinstance(ctrl1.executed[1], DiscoverChoiceAction)
    assert ctrl1.executed[1].choice_index == 0

    # --- Case 2: Box DOM completely frozen on Choice #1 text during Choice #2 ---
    now2 = [200.0]
    rev2 = [20]
    dom2 = ["打法参考A\n选择我方1号位卡牌\n森林狼"]
    st2 = [_make_state(3, 1, {0: "DS1_175", 1: "EX1_162", 2: "CS2_120"}, {0: "111", 1: "112", 2: "113"})]

    def _on_exec_2(action):
        rev2[0] += 1
        if action.choice_entity_id == "111":
            st2[0] = _make_state(3, 2, {0: "CS2_172", 1: "CS2_119", 2: "CS2_173"}, {0: "211", 1: "212", 2: "213"})
        else:
            st2[0] = _make_state(None, 2, {}, {})

    flow2, ctrl2 = _build_env(dom2, st2, rev2, now2, _on_exec_2)
    flow2.run_player_turn_step()
    assert [a.choice_entity_id for a in ctrl2.executed] == ["111"]
    assert flow2.pending_action is not None

    # Within grace window -> still waiting for Box DOM to refresh (no premature click)
    now2[0] += 0.5
    r_wait = flow2.run_player_turn_step()
    assert r_wait.status == FlowStepStatus.OBSERVE
    assert r_wait.diagnostics == "waiting_recommendation_update"
    assert [a.choice_entity_id for a in ctrl2.executed] == ["111"]
    assert flow2.pending_action is not None

    # Past grace window (3.0s) -> pending releases cleanly
    now2[0] += 3.1
    r_release = flow2.run_player_turn_step()
    assert r_release.status == FlowStepStatus.OBSERVE
    assert flow2.pending_action is None

    # Next tick executes Choice #2 (new entity_id 211) cleanly!
    now2[0] += 0.3
    flow2.run_player_turn_step()
    assert [a.choice_entity_id for a in ctrl2.executed] == ["111", "211"]

    # --- Case 3: Fast DOM refresh right inside _verify_result (DomOnlyCapture exact_hash=='') ---
    now3 = [300.0]
    rev3 = [30]
    dom3 = ["打法参考A\n选择我方1号位卡牌\n森林狼"]
    st3 = [_make_state(3, 1, {0: "DS1_175", 1: "EX1_162", 2: "CS2_120"}, {0: "121", 1: "122", 2: "123"})]

    def _on_exec_3(action):
        rev3[0] += 1
        if action.choice_entity_id == "121":
            st3[0] = _make_state(3, 2, {0: "CS2_172", 1: "CS2_119", 2: "CS2_173"}, {0: "221", 1: "222", 2: "223"})
            dom3[0] = "打法参考A\n选择我方1号位卡牌\n血沼迅猛龙"
        else:
            st3[0] = _make_state(None, 2, {}, {})
            dom3[0] = "打法参考A\n结束回合"

    flow3, ctrl3 = _build_env(dom3, st3, rev3, now3, _on_exec_3)
    r3_1 = flow3.run_player_turn_step()
    assert r3_1.status == FlowStepStatus.EXECUTED
    assert flow3.pending_action is None
    r3_2 = flow3.run_player_turn_step()
    assert r3_2.status == FlowStepStatus.EXECUTED
    assert [a.choice_entity_id for a in ctrl3.executed] == ["121", "221"]

    # --- Case 4: Frozen Box DOM slot out-of-range on Choice #2 -> releases pending & choice fallback rescues ---
    now4 = [400.0]
    rev4 = [40]
    dom4 = ["打法参考A\n选择我方3号位卡牌\n森林狼"]
    st4 = [_make_state(3, 1, {0: "DS1_175", 1: "EX1_162", 2: "CS2_120"}, {0: "131", 1: "132", 2: "133"})]

    def _on_exec_4(action):
        rev4[0] += 1
        if action.choice_entity_id == "133":
            st4[0] = _make_state(2, 2, {0: "CS2_172", 1: "CS2_119"}, {0: "231", 1: "232"})
        else:
            st4[0] = _make_state(None, 2, {}, {})

    flow4, ctrl4 = _build_env(dom4, st4, rev4, now4, _on_exec_4)
    flow4.run_player_turn_step()
    assert [a.choice_entity_id for a in ctrl4.executed] == ["133"]
    assert flow4.pending_action is not None

    now4[0] += 0.5
    flow4.run_player_turn_step()  # registers confirmed_at
    now4[0] += 3.1
    flow4.run_player_turn_step()  # releases pending after grace
    assert flow4.pending_action is None

    # Subsequent ticks hit discover_slot_out_of_range -> _maybe_box_choice_fallback rescues!
    now4[0] += 0.5
    flow4.run_player_turn_step()
    now4[0] += 4.5
    r4_fb = flow4.run_player_turn_step()
    assert r4_fb.status == FlowStepStatus.EXECUTED
    assert [a.choice_entity_id for a in ctrl4.executed] == ["133", "231"]

    # --- Case 5: Single Discover closes while Box DOM freezes on Choice #1 text ->
    #     must NOT misclick hand card '森林狼', and local fallback can still take over after stall ---
    now5 = [500.0]
    rev5 = [50]
    dom5 = ["打法参考A\n选择我方1号位卡牌\n森林狼"]
    st5 = [_make_state(3, 1, {0: "DS1_175", 1: "EX1_162", 2: "CS2_120"}, {0: "141", 1: "142", 2: "143"})]

    def _on_exec_5(action):
        rev5[0] += 1
        if getattr(action, "choice_entity_id", None) == "141":
            closed = _make_state(None, 1, {}, {})
            closed.my_hand_cards = [
                SimpleNamespace(entity_id="h1", card_id="DS1_175", name="森林狼", cardtype="MINION", current_cost=1)
            ]
            closed.my_last_mana = 0
            st5[0] = closed

    flow5, ctrl5 = _build_env(dom5, st5, rev5, now5, _on_exec_5)

    class _EndTurnFallback:
        def plan(self, state, _mana, stopped=None):
            return [
                ProposedAction(
                    action_id="fb-end",
                    frame_id="fb",
                    created_at=now5[0],
                    turn_number=state.game_num_turns_in_play,
                    log_revision=rev5[0],
                    raw_instruction="结束回合",
                    normalized_instruction="结束回合",
                    action=ActionKind.END_TURN,
                )
            ], 0.5

        def describe(self, act):
            return act.normalized_instruction

    flow5.fallback_enabled = True
    flow5.fallback_planner = _EndTurnFallback()
    flow5.fallback_stall_seconds = 8.0

    flow5.run_player_turn_step()
    assert [getattr(a, "choice_entity_id", None) for a in ctrl5.executed] == ["141"]

    # At +4s (below 8s stall): still waiting, NEVER misclicks hand slot 1 ('森林狼')!
    now5[0] += 4.0
    r5_mid = flow5.run_player_turn_step()
    assert r5_mid.status == FlowStepStatus.OBSERVE
    assert r5_mid.diagnostics == "waiting_recommendation_update"
    assert len(ctrl5.executed) == 1

    # Past 8s stall: confirmed pending no longer blocks _maybe_box_fallback -> rescues with EndTurn!
    now5[0] += 5.0
    r5_fb = flow5.run_player_turn_step()
    assert len(ctrl5.executed) == 2
    assert type(ctrl5.executed[1]).__name__ == "EndTurnAction"
    assert r5_fb.status in (FlowStepStatus.EXECUTED, FlowStepStatus.OBSERVE)

    # --- Case 6: Choice #2 opens while Box DOM prematurely jumps to main-turn PLAY_CARD / END_TURN ->
    #     must NEVER drag hand cards underneath Zombeast modal, clears Choice #1 pending immediately,
    #     and smart Zombeast fallback picks the highest-value keyword beast! ---
    now6 = [600.0]
    rev6 = [60]
    dom6 = ["打法参考A\n选择我方1号位卡牌\n远古翼手龙"]
    st6_c1 = _make_state(3, 1, {0: "TLC_246", 1: "TLC_827", 2: "CORE_BT_201"}, {0: "161", 1: "162", 2: "163"})
    st6_c1.my_hand_cards = [
        SimpleNamespace(entity_id="h6", card_id="BE_193", name="膨水鳐", cardtype="MINION", current_cost=1)
    ]
    st6 = [st6_c1]

    def _on_exec_6(action):
        rev6[0] += 1
        if getattr(action, "choice_entity_id", None) == "161":
            # Choice #2 opens (CS2_172 vanilla 3/2 vs UNG_808 Stubborn Gastropod Taunt+Poisonous vs CS2_119 2/7)
            c2 = _make_state(3, 2, {0: "CS2_172", 1: "UNG_808", 2: "CS2_119"}, {0: "261", 1: "262", 2: "263"})
            c2.my_hand_cards = list(st6_c1.my_hand_cards)
            st6[0] = c2
            # HSBox mistakenly switches back to playing a hand minion while Choice #2 modal is open!
            dom6[0] = "打法参考A\n打出1号位随从\n膨水鳐"
        else:
            closed6 = _make_state(None, 2, {}, {})
            closed6.my_hand_cards = list(st6_c1.my_hand_cards)
            st6[0] = closed6

    flow6, ctrl6 = _build_env(dom6, st6, rev6, now6, _on_exec_6)
    flow6.run_player_turn_step()
    assert [getattr(a, "choice_entity_id", None) for a in ctrl6.executed] == ["161"]

    # Tick 1 on Choice #2: preempts PLAY_CARD immediately, clears pending_action, starts choice fallback clock!
    now6[0] += 0.3
    r6_wait = flow6.run_player_turn_step()
    assert r6_wait.status == FlowStepStatus.OBSERVE
    assert r6_wait.diagnostics == "waiting_recommendation_update"
    assert flow6.pending_action is None
    assert len(ctrl6.executed) == 1  # ZERO blind PlayCardAction clicks!

    # After 4.2s (>= box_choice_fallback_seconds=4.0), fallback rescues Choice #2 with UNG_808 (Taunt+Poisonous, slot 2 -> eid 262)!
    now6[0] += 4.2
    r6_fb = flow6.run_player_turn_step()
    assert r6_fb.status == FlowStepStatus.EXECUTED
    assert len(ctrl6.executed) == 2
    assert isinstance(ctrl6.executed[1], DiscoverChoiceAction)
    assert ctrl6.executed[1].choice_entity_id == "262"

    # --- Case 7: Real production config (fallback_enabled=False) where Choice #2 closes and puts
    #     crafted Zombeast into hand slot 1 inheriting Choice #1's CardID/name ('远古翼手龙'),
    #     while Box DOM remains wedged on Choice #1's '选择我方1号位卡牌\n远古翼手龙' ---
    now7 = [700.0]
    rev7 = [70]
    dom7 = ["打法参考A\n选择我方1号位卡牌\n远古翼手龙"]
    st7 = [_make_state(3, 1, {0: "TLC_246", 1: "TLC_827", 2: "CORE_BT_201"}, {0: "171", 1: "172", 2: "173"})]

    def _on_exec_7(action):
        rev7[0] += 1
        eid = getattr(action, "choice_entity_id", None)
        if eid == "171":
            # Choice #2 has 2 options while Box stays stuck on slot 1 '远古翼手龙', then let's simulate
            # Choice #2 closing via fallback (or grace) and Zombeast entering hand slot 1 with card_id='TLC_246'!
            st7[0] = _make_state(3, 2, {0: "CS2_172", 1: "UNG_808", 2: "CS2_119"}, {0: "271", 1: "272", 2: "273"})
        elif eid in ("271", "272", "273"):
            closed7 = _make_state(None, 2, {}, {})
            closed7.my_hand_cards = [
                SimpleNamespace(entity_id="z1", card_id="TLC_246", name="远古翼手龙", cardtype="MINION", current_cost=2)
            ]
            st7[0] = closed7

    flow7, ctrl7 = _build_env(dom7, st7, rev7, now7, _on_exec_7)
    flow7.fallback_enabled = False
    flow7.fallback_planner = None
    flow7.run_player_turn_step()  # Choice #1 -> 171
    now7[0] += 0.4
    flow7.run_player_turn_step()
    now7[0] += 3.1
    flow7.run_player_turn_step()  # Releases Choice #1 pending
    now7[0] += 0.3
    flow7.run_player_turn_step()  # Choice #2 -> 271, closes Choice #2, Zombeast enters hand slot 1!
    assert [getattr(a, "choice_entity_id", None) for a in ctrl7.executed] == ["171", "271"]

    # Force pending clear (as if Choice #2 had been clicked by fallback) to verify _consumed_discover_raws
    # blocks _adapt_choice_target_only from misclicking the Zombeast in hand slot 1!
    flow7._clear_pending()
    now7[0] += 1.0
    r7_guard = flow7.run_player_turn_step()
    assert r7_guard.status == FlowStepStatus.OBSERVE
    assert r7_guard.diagnostics == "waiting_recommendation_update"
    assert len(ctrl7.executed) == 2  # Never misclicked Zombeast as SelectTargetAction!

    # If Box DOM stays permanently wedged on that consumed choice past 15s (fallback_enabled=False),
    # safety valve ends turn cleanly instead of burning rope!
    now7[0] += 15.5
    r7_end = flow7.run_player_turn_step()
    assert r7_end.status == FlowStepStatus.EXECUTED
    assert len(ctrl7.executed) == 3
    assert type(ctrl7.executed[2]).__name__ == "EndTurnAction"

    # --- Case 8: Box DOM uses '选择第2个选项' (without '号位') in pure DOM mode ---
    now8 = [800.0]
    rev8 = [80]
    dom8 = ["打法参考A\n选择第2个选项\n铁鬃灰熊"]
    st8 = [_make_state(3, 2, {0: "UNG_808", 1: "CS2_125", 2: "EX1_170"}, {0: "281", 1: "282", 2: "283"})]

    def _on_exec_8(_action):
        rev8[0] += 1
        st8[0] = _make_state(None, 2, {}, {})

    flow8, ctrl8 = _build_env(dom8, st8, rev8, now8, _on_exec_8)
    r8 = flow8.run_player_turn_step()
    assert r8.status in (FlowStepStatus.EXECUTED, FlowStepStatus.OBSERVE)
    assert [getattr(a, "choice_entity_id", None) for a in ctrl8.executed] == ["282"]

    # --- Case 9: Box DOM /client-jipaiqi/ai-recommend renders card-name-only '选择卡牌\n<野兽名>'
    #     without slot index on Zombeast Choice #2 in pure DOM mode ---
    now9 = [900.0]
    rev9 = [90]
    dom9 = ["打法参考A\n选择卡牌\n帝王眼镜蛇"]
    st9 = [_make_state(3, 2, {0: "UNG_808", 1: "CS2_125", 2: "EX1_170"}, {0: "291", 1: "292", 2: "293"})]

    def _on_exec_9(_action):
        rev9[0] += 1
        st9[0] = _make_state(None, 2, {}, {})

    flow9, ctrl9 = _build_env(dom9, st9, rev9, now9, _on_exec_9)
    r9 = flow9.run_player_turn_step()
    assert r9.status in (FlowStepStatus.EXECUTED, FlowStepStatus.OBSERVE)
    assert [getattr(a, "choice_entity_id", None) for a in ctrl9.executed] == ["293"]

    # --- Case 10: Unity drops initial Choice #2 click during stitch/fly-in animation while Box DOM
    #     flickers -> never falsely marks Choice #2 COMPLETED or poisons consumed slot ---
    now10 = [1000.0]
    rev10 = [100]
    dom10 = ["打法参考A\n选择2号位卡牌\n铁鬃灰熊"]
    st10 = [_make_state(3, 2, {0: "UNG_808", 1: "CS2_125", 2: "EX1_170"}, {0: "301", 1: "302", 2: "303"})]
    clicks10 = [0]

    def _on_exec_10(_action):
        clicks10[0] += 1
        if clicks10[0] == 1:
            # First click dropped by Unity fly-in animation (no revision/panel change),
            # while Box DOM flickers briefly to main-turn text during _verify_result!
            dom10[0] = "打法参考A\n打出1号位随从\n膨水鳐"
        else:
            rev10[0] += 1
            st10[0] = _make_state(None, 2, {}, {})

    flow10, ctrl10 = _build_env(dom10, st10, rev10, now10, _on_exec_10)
    r10_first = flow10.run_player_turn_step()
    # Must NOT return EXECUTED / COMPLETED when Choice #2 entities (301/302/303) are still open!
    assert r10_first.status == FlowStepStatus.OBSERVE
    assert flow10.pending_action is not None

    # Box DOM settles back to '选择2号位卡牌\n铁鬃灰熊': first tick preempts main-turn flicker / unmarks
    # unconfirmed pending, and retry cleanly clicks 302 without waiting 8s!
    now10[0] += 3.2
    dom10[0] = "打法参考A\n选择2号位卡牌\n铁鬃灰熊"
    flow10.run_player_turn_step()
    assert [getattr(a, "choice_entity_id", None) for a in ctrl10.executed] == ["302", "302"]
    assert st10[0].discover_choice_count is None

