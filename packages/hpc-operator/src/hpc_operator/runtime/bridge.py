"""Bridge connecting any `StrategyProvider` into the real `FSM_action` & `ReadOnlyAdvisor` loop."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Optional

from hpc_protocol import (
    DecisionTrace,
    GameAction,
    MatchTrajectoryRecorder,
    StrategyProvider,
)

from hpc_operator.core.domain.recommendation import ActionKind, ProposedAction
from hpc_operator.perception.observation_adapter import (
    game_action_to_proposed_action,
    observation_from_strategy_state,
    proposed_action_identity_key,
)


class ProtocolEngineBridge:
    """Adapter implementing `StrategyPlannerPort` for any SDK `StrategyProvider`.

    Features:
    - Real turn-clock & visual rope countdown tracking (`update_turn_clock` / `rope_burning`)
    - Drift-proof `entity_id` slot relocation via `game_action_to_proposed_action`
    - Real `CONCEDE` propagation via `consume_concede_request()` for `FSM_action`
    - Optional `.jsonl.zst` per-match trajectory recording
    """

    def __init__(
        self,
        provider: StrategyProvider,
        *,
        strategy_key: str,
        deck_name: str = "",
        deck_code: str = "",
        source_mode: str = "auto",
        sample_store: Any = None,
        report: Callable[[str], None] = print,
        record_dir: Optional[Path] = None,
        turn_duration_sec: float = 75.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.provider = provider
        self.strategy_key = strategy_key
        self.deck_name = deck_name
        self.deck_code = deck_code
        self._source_mode = str(source_mode or "auto")
        self._sample_store = sample_store
        self._report = report
        self._record_dir = Path(record_dir) if record_dir else None
        self._turn_duration_sec = float(turn_duration_sec)
        self._clock = clock

        self._last_turn: Optional[int] = None
        self._turn_started_at: Optional[float] = None
        self._rope_burning: bool = False
        self._latest_winrate: Optional[float] = None
        self._concede_requested: bool = False
        self._recorder: Optional[MatchTrajectoryRecorder] = None
        self._last_match_id: str = ""
        self._loaded = False

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.provider.on_load()
            self._loaded = True

    def notify_turn_state(
        self,
        turn: int,
        *,
        is_my_turn: bool = True,
        rope_burning: bool = False,
        turn_started_at: Optional[float] = None,
    ) -> float:
        """Update real turn timer & rope sensor; returns estimated remaining seconds."""
        now = self._clock()
        if not is_my_turn:
            self._turn_started_at = None
            self._rope_burning = False
            return self._turn_duration_sec
        if self._last_turn != turn or self._turn_started_at is None:
            self._last_turn = turn
            self._turn_started_at = turn_started_at if turn_started_at is not None else now
            self._rope_burning = False
        if rope_burning:
            self._rope_burning = True
        elapsed = max(0.0, now - self._turn_started_at)
        remaining = max(0.0, self._turn_duration_sec - elapsed)
        if self._rope_burning:
            remaining = min(remaining, 15.0)
        return round(remaining, 2)

    def latest_win_rate(self) -> Optional[float]:
        return self._latest_winrate

    def consume_concede_request(self) -> bool:
        if self._concede_requested:
            self._concede_requested = False
            return True
        return False

    def reset_game(self, *, won: Optional[bool] = None) -> None:
        if self._recorder is not None and self._record_dir is not None and self._recorder.steps:
            try:
                self._recorder.flush(self._record_dir, winner=(1 if won else (2 if won is False else None)))
            except Exception:
                pass
        if self._last_match_id:
            if won is not None:
                try:
                    from hpc_operator.telemetry.sample_library import finalize_live_match

                    finalize_live_match(
                        won=won,
                        source_mode=self._source_mode,
                        store=self._sample_store,
                    )
                except Exception:
                    pass
            try:
                self.provider.on_match_end(match_id=self._last_match_id, won=won)
            except Exception:
                pass
        self._recorder = None
        self._last_match_id = ""
        self._last_turn = None
        self._turn_started_at = None
        self._rope_burning = False
        self._concede_requested = False

    def _ensure_match(self, match_id: str) -> None:
        if match_id != self._last_match_id:
            if self._last_match_id:
                self.reset_game()
            self._last_match_id = match_id
            try:
                self.provider.on_match_start(
                    match_id=match_id,
                    deck_name=self.deck_name,
                    deck_code=self.deck_code,
                )
            except Exception:
                pass
            if self._record_dir is not None:
                self._recorder = MatchTrajectoryRecorder(
                    match_id=match_id,
                    deck_name=self.deck_name,
                    deck_code=self.deck_code,
                    provider_id=self.strategy_key,
                )

    def choose_mulligan(self, state: Any) -> list[int]:
        self._ensure_loaded()
        obs = observation_from_strategy_state(
            state,
            deck_name=self.deck_name,
            deck_code=self.deck_code,
            rope_remaining_sec=self._turn_duration_sec,
        )
        self._ensure_match(obs.match_id)
        trace = self.provider.decide(obs)
        if self._recorder is not None:
            self._recorder.record_step(obs, trace)
        try:
            from hpc_operator.telemetry.sample_library import record_sdk_step

            record_sdk_step(
                obs=obs,
                trace=trace,
                strategy_key=self.strategy_key,
                deck_name=self.deck_name,
                deck_code=self.deck_code,
                source_mode=self._source_mode,
                store=self._sample_store,
            )
        except Exception:
            pass
        if trace.action.type == "CONCEDE":
            self._concede_requested = True
            return []
        replace_slots: list[int] = []
        if trace.action.replace_slots is not None:
            replace_slots = list(trace.action.replace_slots)
        elif trace.action.keep_slots is not None and obs.me is not None:
            keep = set(trace.action.keep_slots)
            replace_slots = [c.slot for c in obs.me.hand if c.slot not in keep]
        hand = obs.me.hand if obs.me is not None else ()
        rep_set = set(replace_slots)
        keep_names = [c.name_zh or c.card_id or f"{c.slot + 1}号位" for c in hand if c.slot not in rep_set]
        rep_names = [c.name_zh or c.card_id or f"{c.slot + 1}号位" for c in hand if c.slot in rep_set]
        summary = (
            f"保留 [{', '.join(keep_names) or '无'}] ｜ 替换 [{', '.join(rep_names)}]"
            if rep_names
            else f"全部保留 [{', '.join(keep_names) or '全部'}]"
        )
        self._report(f"[策略换牌] {summary}")
        return replace_slots

    def plan(
        self,
        state: Any,
        cost: int = 0,
        stopped: Optional[Callable[[], bool]] = None,
        *,
        rope_burning: bool = False,
        rope_remaining_sec: Optional[float] = None,
    ) -> tuple[list[ProposedAction], float]:
        if stopped is not None and stopped():
            return [], 0.5
        self._ensure_loaded()
        turn = int(getattr(state, "game_num_turns_in_play", 1) or 1)
        is_my_turn = bool(getattr(state, "is_my_turn", True))
        rem = (
            float(rope_remaining_sec)
            if rope_remaining_sec is not None
            else self.notify_turn_state(turn, is_my_turn=is_my_turn, rope_burning=rope_burning)
        )
        obs = observation_from_strategy_state(
            state,
            deck_name=self.deck_name,
            deck_code=self.deck_code,
            rope_remaining_sec=rem,
            rope_burning=bool(rope_burning or self._rope_burning),
        )
        self._ensure_match(obs.match_id)
        trace: DecisionTrace = self.provider.decide(obs)
        if self._recorder is not None:
            self._recorder.record_step(obs, trace)
        try:
            from hpc_operator.telemetry.sample_library import record_sdk_step

            record_sdk_step(
                obs=obs,
                trace=trace,
                strategy_key=self.strategy_key,
                deck_name=self.deck_name,
                deck_code=self.deck_code,
                source_mode=self._source_mode,
                store=self._sample_store,
            )
        except Exception:
            pass

        if trace.winrate is not None:
            self._latest_winrate = float(trace.winrate)
        score = float(trace.winrate if trace.winrate is not None else 0.5)

        if trace.action.type == "CONCEDE":
            self._concede_requested = True
            self._report(f"[策略推荐] T{obs.turn} 触发投降：{trace.reason or '策略要求认输'}")
            return [], 0.0

        blocked = set(getattr(state, "blocked_action_keys", ()) or ())
        candidate_actions: list[GameAction] = [trace.action]
        for cand in trace.candidates:
            if cand.action is not None and cand.action != trace.action:
                candidate_actions.append(cand.action)

        proposed: Optional[ProposedAction] = None
        blocked_first: Optional[ProposedAction] = None
        for act in candidate_actions:
            if act.type == "CONCEDE":
                continue
            pa = game_action_to_proposed_action(act, state)
            if pa is None:
                continue
            if blocked and pa.action != ActionKind.END_TURN and self.identity_key(state, pa) in blocked:
                if blocked_first is None:
                    blocked_first = pa
                continue
            proposed = pa
            break

        if proposed is None:
            if blocked_first is not None:
                blocked_label = str(blocked_first.raw_instruction or blocked_first.normalized_instruction or "")
                if obs.phase == "MAIN_ACTION" and is_my_turn:
                    end_turn = game_action_to_proposed_action(GameAction.end_turn(), state)
                    if end_turn is not None:
                        self._report(
                            f"[策略推荐] T{obs.turn} 推荐动作已被本回合拉黑跳过，安全结束回合：{blocked_label}"
                        )
                        return [end_turn], score
                self._report(
                    f"[策略推荐] T{obs.turn} 推荐动作已被本回合拉黑跳过，等待下一帧：{blocked_label}"
                )
                return [], score
            self._report(f"[策略推荐] T{obs.turn} 动作实体已失效，等待下一帧重算：{trace.action.summary()}")
            return [], score

        wr_text = f"（预估胜率 {score * 100:.1f}%）" if trace.winrate is not None else ""
        raw_inst = str(proposed.raw_instruction or "").strip()
        reason_clean = str(trace.reason or "").strip()
        if blocked_first is not None:
            skipped = str(blocked_first.raw_instruction or "").strip()
            display = f"{raw_inst}{wr_text} · 已跳过拉黑动作「{skipped}」改用备选"
        elif reason_clean and raw_inst and reason_clean.startswith(raw_inst):
            display = f"{reason_clean}{wr_text}"
        else:
            reason_text = f" · {reason_clean}" if reason_clean else ""
            display = f"{raw_inst}{wr_text}{reason_text}"
        self._report(f"[策略推荐] T{obs.turn} 当前执行：{display}")
        return [proposed], score

    def joint_plan(self, state: Any, actions: Any, score: Any, box_action: Any) -> Optional[dict[str, Any]]:
        return None

    def describe(self, action: Any) -> str:
        return str(getattr(action, "raw_instruction", action))

    @staticmethod
    def _slot_identity(slot: Any) -> str:
        if slot is None:
            return ""
        return f"{getattr(slot, 'kind', '')}:{getattr(slot, 'owner', '') or ''}:{getattr(slot, 'index', '') or ''}"

    def identity_key(self, state: Any, action: Any) -> tuple[Any, ...]:
        del state
        return proposed_action_identity_key(action)

    def close(self) -> None:
        self.reset_game()
        try:
            self.provider.close()
        except Exception:
            pass
