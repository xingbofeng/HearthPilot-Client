"""Online step-by-step `AgentTurnBroker` (`agent:interactive`) with ZERO silent fallback.

Invariants (Protocol v1.1):
1. NEVER invokes `rule:tempo`, `HearthPilot`, or any automatic bot fallback when an external
   Agent is slow, times out, disconnects, or submits an error.
2. Uses short non-blocking wait slices (`wait_slice_sec`) on the operator thread so `FSM_action`
   and `SdkReadOnlyAdvisor` continuously refresh `Power.log` and respond instantaneously to
   natural rope turn-end, opponent concede, manual user plays, or `Ctrl+Q` emergency stop.
3. Enforces strict `state_fingerprint` token binding: stale tokens are rejected with zero mouse
   clicks (`STALE_REVISION`) and attach the latest redacted compact observation.
"""

from __future__ import annotations

import collections
import threading
import time
import uuid
from typing import Any, Callable, Optional

from hpc_protocol import (
    DecisionSubmission,
    DecisionTrace,
    GameObservation,
    ProtocolActionError,
    StrategyProvider,
)

from hpc_operator.perception.observation_adapter import (
    game_action_to_proposed_action,
    validate_and_adapt_game_action,
)
from hpc_operator.telemetry.sample_library.redaction import SampleRedactor


class AgentDecisionPending(Exception):
    """Internal control signal telling `ProtocolEngineBridge` that the Agent is still thinking."""


KNOWN_MCP_CLIENTS: dict[str, str] = {
    "codex": "Codex",
    "claude_code": "Claude Code",
    "cursor": "Cursor",
    "antigravity": "Antigravity",
}


class AgentTurnBroker:
    """Thread-safe turn handoff broker between `ProtocolEngineBridge` and MCP/IPC Agents."""

    def __init__(
        self,
        *,
        enabled_getter: Optional[Callable[[], bool]] = None,
        wait_slice_sec: float = 0.6,
    ) -> None:
        self._cond = threading.Condition()
        self._enabled_getter = enabled_getter
        self._explicit_enabled: Optional[bool] = None
        self._wait_slice_sec = max(0.05, float(wait_slice_sec))

        self._status: str = "IDLE"
        self._mode: str = "idle"
        self._match_id: str = ""
        self._pending_token: str = ""
        self._pending_fp: str = ""
        self._pending_obs: Optional[GameObservation] = None
        self._pending_raw_state: Any = None
        self._submitted_token: str = ""
        self._submitted_trace: Optional[DecisionTrace] = None
        self._stale_tokens: collections.deque[str] = collections.deque(maxlen=64)
        self._last_phase: str = "IDLE"
        self._last_turn: int = 0
        self._last_is_my_turn: bool = False
        self._match_result: Optional[str] = None
        self._aborted: bool = False
        self._selected_client: Optional[str] = None
        self._connected_client: str = ""
        self._active_waiters: int = 0
        self._last_agent_contact_at: float = 0.0

    def set_selected_client(self, client_id: str) -> None:
        cid = str(client_id or "").strip().lower()
        if cid and cid not in KNOWN_MCP_CLIENTS:
            cid = ""
        with self._cond:
            self._selected_client = cid
            self._cond.notify_all()

    def get_selected_client(self) -> str:
        if self._selected_client is not None:
            return self._selected_client
        from hpc_operator.perception import config as cfg_mod

        try:
            raw = cfg_mod._load_ui_config()
            val = str(raw.get("active_mcp_client") or "").strip().lower()
            return val if val in KNOWN_MCP_CLIENTS else ""
        except Exception:
            return ""

    def _verify_client_allowed_locked(self, client_id: str) -> None:
        cid = str(client_id or "").strip().lower()
        selected = self.get_selected_client()
        if cid in KNOWN_MCP_CLIENTS and selected in KNOWN_MCP_CLIENTS and cid != selected:
            sel_lbl = KNOWN_MCP_CLIENTS[selected]
            cal_lbl = KNOWN_MCP_CLIENTS[cid]
            raise ProtocolActionError(
                "CLIENT_NOT_SELECTED",
                f"当前桌面端选定的接管客户端为「{sel_lbl}」，已拒绝「{cal_lbl}」接入；如需切换请在桌面端点击选用「{cal_lbl}」。",
                details={"selected_client": selected, "caller_client": cid},
            )
        if cid in KNOWN_MCP_CLIENTS:
            self._connected_client = cid
        elif selected in KNOWN_MCP_CLIENTS and not self._connected_client:
            self._connected_client = selected

    def set_enabled(self, enabled: bool) -> None:
        with self._cond:
            self._explicit_enabled = bool(enabled)
            if not enabled:
                self._clear_pending_locked(status="IDLE")
            self._cond.notify_all()

    def is_enabled(self) -> bool:
        if self._explicit_enabled is not None:
            return self._explicit_enabled
        if self._enabled_getter is not None:
            try:
                return bool(self._enabled_getter())
            except Exception:
                return False
        from hpc_operator.perception import config as cfg_mod

        try:
            raw = cfg_mod._load_ui_config()
            return bool(raw.get("live_agent_enabled", False))
        except Exception:
            return False

    def _clear_pending_locked(self, *, status: str) -> None:
        if self._pending_token:
            self._stale_tokens.append(self._pending_token)
        self._pending_token = ""
        self._pending_fp = ""
        self._pending_obs = None
        self._pending_raw_state = None
        self._submitted_token = ""
        self._submitted_trace = None
        self._status = status

    def notify_match_start(self, *, match_id: str = "", mode: str = "actuate") -> None:
        with self._cond:
            self._clear_pending_locked(status="OBSERVING")
            self._match_id = str(match_id or "")
            self._mode = "readonly" if mode == "readonly" else "actuate"
            self._match_result = None
            self._aborted = False
            self._cond.notify_all()

    def notify_match_end(self, *, match_id: str = "", won: Optional[bool] = None, result: str = "") -> None:
        with self._cond:
            self._clear_pending_locked(status="MATCH_ENDED")
            if result:
                self._match_result = result
            elif won is True:
                self._match_result = "WON"
            elif won is False:
                self._match_result = "LOST"
            else:
                self._match_result = "UNKNOWN"
            self._cond.notify_all()

    def notify_turn_progress(self, *, phase: str, turn: int, is_my_turn: bool) -> None:
        """Called when `Power.log` advances out of our decision window (e.g. opponent turn / natural rope)."""
        with self._cond:
            self._last_phase = str(phase or "")
            self._last_turn = int(turn or 0)
            self._last_is_my_turn = bool(is_my_turn)
            if not is_my_turn or phase == "GAME_OVER":
                next_st = "MATCH_ENDED" if phase == "GAME_OVER" else "OBSERVING"
                self._clear_pending_locked(status=next_st)
                self._cond.notify_all()

    def notify_abort(self) -> None:
        with self._cond:
            self._aborted = True
            self._clear_pending_locked(status="ABORTED")
            self._cond.notify_all()

    def reset(self) -> None:
        with self._cond:
            self._aborted = False
            self._match_result = None
            self._mode = "idle"
            self._connected_client = ""
            self._clear_pending_locked(status="IDLE")
            self._cond.notify_all()

    def snapshot_status(self) -> dict[str, Any]:
        with self._cond:
            sel = self.get_selected_client()
            now_m = time.monotonic()
            recently_seen = bool(
                self._active_waiters > 0
                or (self._last_agent_contact_at > 0 and (now_m - self._last_agent_contact_at) < 12.0)
            )
            return {
                "enabled": self.is_enabled(),
                "status": self._status,
                "mode": self._mode,
                "match_id": self._match_id,
                "selected_client": sel,
                "connected_client": self._connected_client or sel,
                "active_waiters": self._active_waiters,
                "agent_recently_seen": recently_seen,
                "decision_pending": bool(
                    self._status == "DECISION_PENDING"
                    and self._pending_token
                    and self._submitted_trace is None
                ),
                "decision_token": self._pending_token if self._submitted_trace is None else "",
                "state_fingerprint": self._pending_fp,
                "phase": self._pending_obs.phase if self._pending_obs else self._last_phase,
                "turn": self._pending_obs.turn if self._pending_obs else self._last_turn,
                "is_my_turn": self._pending_obs.is_my_turn if self._pending_obs else self._last_is_my_turn,
                "match_result": self._match_result,
            }

    def _redacted_compact_obs(
        self,
        obs: GameObservation,
        *,
        include_card_text: bool = True,
    ) -> dict[str, Any]:
        compact = obs.to_compact_prompt_view(include_card_text=include_card_text)
        redactor = SampleRedactor(session_salt=obs.match_id or "live")
        clean, _ = redactor.redact_value(compact)
        return clean if isinstance(clean, dict) else compact

    def poll_or_wait_operator_slice(
        self,
        obs: GameObservation,
        *,
        raw_state: Any = None,
        mode: str = "actuate",
        stopped: Optional[Callable[[], bool]] = None,
        slice_sec: Optional[float] = None,
    ) -> DecisionTrace:
        """Publish `obs` for external Agent consumption and wait one non-blocking slice.

        Raises `AgentDecisionPending` if the Agent has not submitted yet (NEVER auto-plays).
        """
        if stopped is not None and stopped():
            self.notify_abort()
            raise AgentDecisionPending("stopped")

        if not self.is_enabled():
            raise ProtocolActionError(
                "LIVE_AGENT_DISABLED",
                "未开启「允许本地 MCP Agent 步进接入」开关，已拒绝外部步进执行。",
            )

        if obs.phase == "GAME_OVER":
            self.notify_match_end(match_id=obs.match_id)
            raise AgentDecisionPending("game_over")

        if not obs.is_my_turn:
            self.notify_turn_progress(phase=obs.phase, turn=obs.turn, is_my_turn=False)
            raise AgentDecisionPending("opponent_turn")

        fp = obs.effective_fingerprint()
        eff_slice = self._wait_slice_sec if slice_sec is None else max(0.02, float(slice_sec))
        deadline = time.monotonic() + eff_slice

        with self._cond:
            self._aborted = False
            self._match_result = None
            self._mode = "readonly" if mode == "readonly" else "actuate"
            self._match_id = obs.match_id
            self._last_phase = obs.phase
            self._last_turn = obs.turn
            self._last_is_my_turn = obs.is_my_turn

            if fp != self._pending_fp or not self._pending_token:
                if self._pending_token:
                    self._stale_tokens.append(self._pending_token)
                self._pending_token = f"dt_{uuid.uuid4().hex[:12]}"
                self._pending_fp = fp
                self._submitted_token = ""
                self._submitted_trace = None

            self._pending_obs = obs
            self._pending_raw_state = raw_state
            self._status = "DECISION_PENDING"
            my_token = self._pending_token
            self._cond.notify_all()

            while True:
                if self._aborted or (stopped is not None and stopped()):
                    self._aborted = True
                    self._clear_pending_locked(status="ABORTED")
                    self._cond.notify_all()
                    raise AgentDecisionPending("aborted")

                if self._submitted_trace is not None and self._submitted_token == my_token:
                    trace = self._submitted_trace
                    # Consume submission and clear transient raw_state reference immediately
                    self._stale_tokens.append(my_token)
                    self._pending_token = ""
                    self._pending_fp = ""
                    self._pending_obs = None
                    self._pending_raw_state = None
                    self._submitted_token = ""
                    self._submitted_trace = None
                    self._status = "EXECUTING"
                    self._cond.notify_all()
                    return trace

                if self._pending_token != my_token:
                    raise AgentDecisionPending("superseded")

                rem = deadline - time.monotonic()
                if rem <= 0:
                    # Drop raw_state reference between slices to guarantee zero StrategyState leak at rest!
                    self._pending_raw_state = None
                    raise AgentDecisionPending("waiting_agent_submission")

                self._cond.wait(timeout=min(0.1, rem))

    def wait_for_turn(
        self,
        *,
        timeout_sec: float = 25.0,
        include_card_text: bool = True,
        client_id: str = "",
    ) -> dict[str, Any]:
        """Called by `hpc_live_wait_turn`: block until an unsubmitted decision frame is ready."""
        if not self.is_enabled():
            raise ProtocolActionError(
                "LIVE_AGENT_DISABLED",
                "桌面端尚未开启「允许本地 MCP Agent 步进接入」开关，请在外部策略与 Agent 面板开启后重试。",
            )

        deadline = time.monotonic() + max(0.05, min(120.0, float(timeout_sec)))
        with self._cond:
            self._active_waiters += 1
            self._last_agent_contact_at = time.monotonic()
            try:
                while True:
                    if not self.is_enabled():
                        raise ProtocolActionError(
                            "LIVE_AGENT_DISABLED",
                            "「允许本地 MCP Agent 步进接入」已关闭。",
                        )
                    self._verify_client_allowed_locked(client_id)
                    if self._aborted or self._status == "ABORTED":
                        raise ProtocolActionError("ABORTED", "当前对局步进已被急停中止。")
                    if self._status == "MATCH_ENDED":
                        raise ProtocolActionError(
                            "MATCH_ENDED",
                            "对局已结束。",
                            details={"result": self._match_result or "UNKNOWN"},
                        )
                    if (
                        self._status == "DECISION_PENDING"
                        and self._pending_token
                        and self._pending_obs is not None
                        and self._submitted_trace is None
                    ):
                        self._last_agent_contact_at = time.monotonic()
                        return {
                            "ok": True,
                            "status": "DECISION_REQUIRED",
                            "decision_token": self._pending_token,
                            "state_fingerprint": self._pending_fp,
                            "mode": self._mode,
                            "observation": self._redacted_compact_obs(
                                self._pending_obs,
                                include_card_text=include_card_text,
                            ),
                        }
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise ProtocolActionError(
                            "WAIT_TIMEOUT",
                            f"等待 {timeout_sec:.1f}s 内未进入我方待决状态（当前阶段={self._last_phase}，回合={self._last_turn}）。",
                            details={
                                "phase": self._last_phase,
                                "turn": self._last_turn,
                                "is_my_turn": self._last_is_my_turn,
                            },
                        )
                    self._cond.wait(timeout=min(0.25, rem))
            finally:
                self._active_waiters = max(0, self._active_waiters - 1)

    def submit_action(
        self,
        *,
        decision_token: str,
        submission: DecisionSubmission,
        client_id: str = "",
    ) -> dict[str, Any]:
        """Called by `hpc_live_submit_action`: validate token + action and release operator slice."""
        if not self.is_enabled():
            raise ProtocolActionError(
                "LIVE_AGENT_DISABLED",
                "桌面端未开启「允许本地 MCP Agent 步进接入」，拒绝提交动作。",
            )

        token = str(decision_token or "").strip()
        if not token:
            raise ProtocolActionError("STALE_REVISION", "缺少有效的 decision_token。")

        with self._cond:
            self._verify_client_allowed_locked(client_id)
            if self._aborted or self._status == "ABORTED":
                raise ProtocolActionError("ABORTED", "会话已被急停中止，原动作未执行。")
            if self._status == "MATCH_ENDED":
                raise ProtocolActionError(
                    "MATCH_ENDED",
                    "对局已结束，原动作未执行。",
                    details={"result": self._match_result or "UNKNOWN"},
                )

            if (
                self._status != "DECISION_PENDING"
                or token != self._pending_token
                or self._pending_obs is None
                or self._submitted_trace is not None
            ):
                if not self._last_is_my_turn and self._status == "OBSERVING":
                    raise ProtocolActionError(
                        "TURN_ENDED",
                        "当前我方回合已结束（可能已自然烧绳或已结束回合），原动作未执行。",
                    )
                details: dict[str, Any] = {}
                if self._pending_obs is not None and self._pending_token and self._submitted_trace is None:
                    details["latest_decision_token"] = self._pending_token
                    details["latest_state_fingerprint"] = self._pending_fp
                    details["latest_observation"] = self._redacted_compact_obs(
                        self._pending_obs, include_card_text=True
                    )
                raise ProtocolActionError(
                    "STALE_REVISION",
                    "盘面状态已推进或 decision_token 已失效，原动作零点击拒绝；请基于最新观测重新决策。",
                    details=details,
                )

            obs = self._pending_obs
            raw_state = self._pending_raw_state
            trace = submission.resolve_trace(obs)
            self._last_agent_contact_at = time.monotonic()

            mapped_inst = trace.action.summary()
            if raw_state is not None:
                proposed = validate_and_adapt_game_action(trace.action, obs, raw_state)
                if trace.action.type not in ("CONCEDE", "KEEP_MULLIGAN"):
                    mapped_inst = str(proposed.raw_instruction or mapped_inst)
            elif trace.action.type not in ("CONCEDE", "KEEP_MULLIGAN"):
                # Even if operator between-slice cleared raw_state, check against obs metadata if present
                meta_state = (obs.metadata or {}).get("legacy_strategy_state")
                if meta_state is not None:
                    pa = validate_and_adapt_game_action(trace.action, obs, meta_state)
                    mapped_inst = str(pa.raw_instruction or mapped_inst)

            self._submitted_token = token
            self._submitted_trace = trace
            mode = self._mode
            fp = self._pending_fp
            self._cond.notify_all()

            return {
                "ok": True,
                "executed_mode": mode,
                "accepted_action": trace.action.to_dict(),
                "mapped_instruction": mapped_inst,
                "state_fingerprint": fp,
            }


_BROKER_LOCK = threading.Lock()
_GLOBAL_BROKER: Optional[AgentTurnBroker] = None


def get_agent_turn_broker() -> AgentTurnBroker:
    global _GLOBAL_BROKER
    with _BROKER_LOCK:
        if _GLOBAL_BROKER is None:
            _GLOBAL_BROKER = AgentTurnBroker()
        return _GLOBAL_BROKER


class InteractiveAgentStrategyProvider(StrategyProvider):
    """`StrategyProvider` (`agent:interactive`) bridging live/readonly operator loop to `AgentTurnBroker`."""

    provider_id = "agent:interactive"

    def __init__(
        self,
        *,
        broker: Optional[AgentTurnBroker] = None,
        mode: str = "actuate",
        slice_sec: Optional[float] = None,
    ) -> None:
        self._broker = broker or get_agent_turn_broker()
        self._mode = "readonly" if mode == "readonly" else "actuate"
        self._slice_sec = slice_sec

    def on_match_start(
        self,
        *,
        match_id: str = "",
        deck_name: str = "",
        deck_code: str = "",
        game_format: str = "STANDARD",
    ) -> None:
        del deck_name, deck_code, game_format
        self._broker.notify_match_start(match_id=match_id, mode=self._mode)

    def decide(
        self,
        obs: GameObservation,
        *,
        stopped: Optional[Callable[[], bool]] = None,
    ) -> DecisionTrace:
        raw_state = (obs.metadata or {}).get("legacy_strategy_state")
        return self._broker.poll_or_wait_operator_slice(
            obs,
            raw_state=raw_state,
            mode=self._mode,
            stopped=stopped,
            slice_sec=self._slice_sec,
        )

    def on_match_end(self, *, match_id: str = "", won: Optional[bool] = None) -> None:
        self._broker.notify_match_end(match_id=match_id, won=won)

    def close(self) -> None:
        if self._broker.snapshot_status().get("status") != "MATCH_ENDED":
            self._broker.reset()
