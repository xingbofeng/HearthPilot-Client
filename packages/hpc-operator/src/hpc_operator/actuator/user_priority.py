"""User-priority input controller: yield on human activity, lock on manual play, restore context.

Implements the single-desktop anti-mouse-hijacking state machine (Win32 & macOS):
  * `disabled`      : feature off (zero behavioral change)
  * `opponent_idle` : opponent turn / non-action phase (restores user's window + cursor)
  * `ai_executing`  : AI briefly holds cursor during our turn (any user mouse yank aborts cleanly)
  * `user_yield`    : our turn, yielded to user with live idle countdown (last 1.0s imminent warning)
  * `turn_locked`   : manual turn lock (auto-triggered by manual in-game play or explicit lock)
  * `rope_alert`    : turn nearing rope while user is busy (warns politely unless force_takeover)
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import sys
import threading
import time
from typing import Any, Callable, Optional

from hpc_operator.core.adapters.legacy.actions import UserYieldInterrupt
from hpc_operator.perception import config as cfg_mod

# States emitted in status / overlay payloads
STATE_DISABLED = "disabled"
STATE_OPPONENT_IDLE = "opponent_idle"
STATE_AI_EXECUTING = "ai_executing"
STATE_USER_YIELD = "user_yield"
STATE_TURN_LOCKED = "turn_locked"
STATE_ROPE_ALERT = "rope_alert"

# Displacement thresholds (screen pixels / points)
_HUMAN_POLL_MOVE_PX = 8.0
_MID_ACTION_TAKEOVER_PX = 36.0
_SYNTHETIC_GRACE_SECONDS = 0.28


@dataclass(frozen=True)
class ForegroundContext:
    platform: str
    cursor: Optional[tuple[int, int]] = None
    hwnd: int = 0
    pid: int = 0
    bundle_id: str = ""
    app_name: str = ""
    is_hearthstone: bool = False


@dataclass(frozen=True)
class UserPriorityDecision:
    allow_execute: bool
    state: str
    reason: str = ""
    plan_invalidated: bool = False
    idle_remaining_seconds: float = 0.0
    rope_remaining_seconds: Optional[float] = None


def snapshot_board_fingerprint(snapshot: Any) -> tuple[Any, ...]:
    """Build a lightweight player-action fingerprint to detect manual in-game interventions."""
    if snapshot is None:
        return ()
    hand = tuple(
        str(getattr(c, "entity_id", "") or getattr(c, "card_id", ""))
        for c in (getattr(snapshot, "my_hand_cards", None) or ())
    )
    my_minions = tuple(
        (
            str(getattr(m, "entity_id", "") or getattr(m, "card_id", "")),
            bool(getattr(m, "exhausted", False)),
            int(getattr(m, "damage", 0) or 0),
        )
        for m in (getattr(snapshot, "my_minions", None) or ())
    )
    oppo_minions = tuple(
        (
            str(getattr(m, "entity_id", "") or getattr(m, "card_id", "")),
            int(getattr(m, "damage", 0) or 0),
        )
        for m in (getattr(snapshot, "oppo_minions", None) or ())
    )
    my_hero = getattr(snapshot, "my_hero", None)
    my_hp = getattr(snapshot, "my_hero_power", None)
    return (
        hand,
        my_minions,
        oppo_minions,
        int(getattr(snapshot, "my_used_mana", 0) or 0),
        int(getattr(snapshot, "my_spells_played_this_turn", 0) or 0),
        bool(getattr(my_hero, "exhausted", False)) if my_hero is not None else False,
        bool(getattr(my_hp, "exhausted", False)) if my_hp is not None else False,
        getattr(snapshot, "discover_choice_count", None),
        int(getattr(snapshot, "general_choice_seq", 0) or 0),
    )


class _DefaultPlatformHooks:
    """Best-effort native Win32 / macOS HID idle, cursor, and foreground window hooks."""

    def get_os_idle_seconds(self) -> Optional[float]:
        if sys.platform == "darwin":
            try:
                import Quartz  # type: ignore[import-not-found]

                val = Quartz.CGEventSourceSecondsSinceLastEventType(
                    Quartz.kCGEventSourceStateHIDSystemState,
                    Quartz.kCGAnyInputEventType,
                )
                return max(0.0, float(val))
            except Exception:
                return None
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                class _LASTINPUTINFO(ctypes.Structure):
                    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

                lii = _LASTINPUTINFO()
                lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
                if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
                    tick = int(ctypes.windll.kernel32.GetTickCount()) & 0xFFFFFFFF
                    elapsed_ms = (tick - int(lii.dwTime)) & 0xFFFFFFFF
                    return max(0.0, elapsed_ms / 1000.0)
            except Exception:
                return None
        return None

    def get_cursor_pos(self) -> Optional[tuple[int, int]]:
        if sys.platform == "darwin":
            try:
                import Quartz  # type: ignore[import-not-found]

                ev = Quartz.CGEventCreate(None)
                loc = Quartz.CGEventGetLocation(ev)
                return (int(round(float(loc.x))), int(round(float(loc.y))))
            except Exception:
                return None
        if sys.platform == "win32":
            try:
                import win32api  # type: ignore[import-not-found]

                x, y = win32api.GetCursorPos()
                return (int(x), int(y))
            except Exception:
                return None
        return None

    def set_cursor_pos(self, x: int, y: int) -> bool:
        if sys.platform == "darwin":
            try:
                import Quartz  # type: ignore[import-not-found]

                Quartz.CGWarpMouseCursorPosition((float(x), float(y)))
                Quartz.CGAssociateMouseAndMouseCursorPosition(True)
                return True
            except Exception:
                return False
        if sys.platform == "win32":
            try:
                import ctypes

                return bool(ctypes.windll.user32.SetCursorPos(int(x), int(y)))
            except Exception:
                return False
        return False

    def is_hearthstone_foreground(self) -> bool:
        try:
            from hpc_operator.viewport.get_screen import (
                get_HS_hwnd,
                is_allowed_hearthstone_foreground,
            )

            hwnd = get_HS_hwnd()
            if not hwnd:
                return False
            if sys.platform == "darwin":
                return bool(is_allowed_hearthstone_foreground(hwnd))
            if sys.platform == "win32":
                import win32gui  # type: ignore[import-not-found]

                return bool(win32gui.GetForegroundWindow() == hwnd)
        except Exception:
            return False
        return False

    def capture_foreground_context(self) -> Optional[ForegroundContext]:
        cursor = self.get_cursor_pos()
        if sys.platform == "darwin":
            try:
                import AppKit  # type: ignore[import-not-found]

                ws = AppKit.NSWorkspace.sharedWorkspace()
                app = ws.frontmostApplication() if ws is not None else None
                if app is None:
                    return ForegroundContext(platform="darwin", cursor=cursor)
                pid = int(app.processIdentifier() or 0)
                bundle = str(app.bundleIdentifier() or "")
                name = str(app.localizedName() or "")
                is_hs = (
                    "hearthstone" in bundle.lower()
                    or "hearthstone" in name.lower()
                    or "炉石" in name
                    or self.is_hearthstone_foreground()
                )
                return ForegroundContext(
                    platform="darwin",
                    cursor=cursor,
                    pid=pid,
                    bundle_id=bundle,
                    app_name=name,
                    is_hearthstone=is_hs,
                )
            except Exception:
                return ForegroundContext(platform="darwin", cursor=cursor)
        if sys.platform == "win32":
            try:
                import win32gui  # type: ignore[import-not-found]
                from hpc_operator.viewport.get_screen import get_HS_hwnd

                fg = int(win32gui.GetForegroundWindow() or 0)
                hs = int(get_HS_hwnd() or 0)
                title = str(win32gui.GetWindowText(fg) or "") if fg else ""
                return ForegroundContext(
                    platform="win32",
                    cursor=cursor,
                    hwnd=fg,
                    app_name=title,
                    is_hearthstone=bool(fg and hs and fg == hs),
                )
            except Exception:
                return ForegroundContext(platform="win32", cursor=cursor)
        return ForegroundContext(platform=sys.platform, cursor=cursor)

    def restore_foreground_context(self, ctx: ForegroundContext) -> bool:
        if ctx is None:
            return False
        restored_win = False
        if not ctx.is_hearthstone:
            if ctx.platform == "darwin" and ctx.pid > 0:
                try:
                    import AppKit  # type: ignore[import-not-found]

                    app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(
                        int(ctx.pid)
                    )
                    if app is not None and not app.isTerminated():
                        restored_win = bool(
                            app.activateWithOptions_(
                                AppKit.NSApplicationActivateIgnoringOtherApps
                            )
                        )
                except Exception:
                    restored_win = False
            elif ctx.platform == "win32" and ctx.hwnd > 0:
                try:
                    import win32gui  # type: ignore[import-not-found]
                    from hpc_operator.viewport.get_screen import move_window_foreground

                    if win32gui.IsWindow(ctx.hwnd):
                        restored_win = bool(move_window_foreground(ctx.hwnd))
                except Exception:
                    restored_win = False
        restored_cursor = False
        if ctx.cursor is not None:
            restored_cursor = self.set_cursor_pos(int(ctx.cursor[0]), int(ctx.cursor[1]))
        return restored_win or restored_cursor


class UserPriorityController:
    """Thread-safe state machine coordinating human priority, turn locks, and context restore."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        platform_hooks: Any = None,
        config_supplier: Optional[Callable[[], dict[str, Any]]] = None,
        log_fn: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._clock = clock
        self._hooks = platform_hooks or _DefaultPlatformHooks()
        self._config_supplier = config_supplier or cfg_mod.user_priority_settings
        self._log_fn = log_fn

        self._config_override: Optional[dict[str, Any]] = None
        self._active_automation: bool = False
        self._state: str = STATE_DISABLED
        self._reason: str = ""
        self._turn_key: Optional[tuple[int, int]] = None
        self._turn_started_at: float = 0.0
        self._turn_budget_seconds: float = 75.0
        self._our_turn: bool = False

        self._last_human_input_at: float = 0.0
        self._last_synthetic_at: float = 0.0
        self._expected_cursor: Optional[tuple[float, float]] = None
        self._last_polled_cursor: Optional[tuple[int, int]] = None

        self._saved_context: Optional[ForegroundContext] = None
        self._action_session_active: bool = False
        self._hs_focused_in_session: bool = False
        self._estimated_return_seconds: float = 0.8

        self._turn_locked: bool = False
        self._turn_lock_reason: str = ""
        self._force_return_requested: bool = False
        self._rope_ignored_turn_key: Optional[tuple[int, int]] = None
        self._rope_remaining_seconds: Optional[float] = None
        self._idle_remaining_seconds: float = 0.0
        self._imminent_return: bool = False

        self._yield_board_fingerprint: Optional[tuple[Any, ...]] = None
        self._manual_interventions_count: int = 0
        self._pending_plan_invalidation: bool = False
        self._last_state_change_at: float = self._clock()
        self._last_event_text: str = ""

    def _emit_log(self, msg: str) -> None:
        if not msg:
            return
        if self._log_fn is not None:
            try:
                self._log_fn(msg)
                return
            except Exception:
                pass
        try:
            from hpc_operator.perception.print_info import sys_print

            sys_print(msg)
        except Exception:
            pass

    def get_config(self) -> dict[str, Any]:
        with self._lock:
            if self._config_override is not None:
                return dict(self._config_override)
        try:
            return cfg_mod.normalize_user_priority_settings(self._config_supplier())
        except Exception:
            return dict(cfg_mod.DEFAULT_USER_PRIORITY)

    def configure(self, raw: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Hot-apply updated settings (pass None to clear override and re-read ui_config)."""
        with self._lock:
            if raw is None:
                self._config_override = None
                cfg = self.get_config()
            else:
                cfg = cfg_mod.normalize_user_priority_settings(raw)
                self._config_override = dict(cfg)
            if not cfg["enabled"]:
                self._reset_runtime_unlocked(keep_active=self._active_automation)
                self._state = STATE_DISABLED
            elif self._state == STATE_DISABLED:
                self._state = STATE_OPPONENT_IDLE
            return cfg

    def is_enabled(self) -> bool:
        return bool(self.get_config().get("enabled", False))

    def _reset_runtime_unlocked(self, *, keep_active: bool = False) -> None:
        self._active_automation = keep_active
        self._turn_key = None
        self._turn_started_at = 0.0
        self._our_turn = False
        self._expected_cursor = None
        self._saved_context = None
        self._action_session_active = False
        self._hs_focused_in_session = False
        self._turn_locked = False
        self._turn_lock_reason = ""
        self._force_return_requested = False
        self._rope_ignored_turn_key = None
        self._rope_remaining_seconds = None
        self._idle_remaining_seconds = 0.0
        self._imminent_return = False
        self._yield_board_fingerprint = None
        self._pending_plan_invalidation = False

    def _set_state_unlocked(self, new_state: str, reason: str = "") -> None:
        if self._state != new_state or (reason and reason != self._reason):
            self._state = new_state
            self._reason = reason
            self._last_state_change_at = self._clock()

    def _poll_human_activity_unlocked(self, now: float) -> float:
        """Return seconds since the last genuine human mouse/keyboard event."""
        since_synth = now - self._last_synthetic_at
        if not self._action_session_active and since_synth >= _SYNTHETIC_GRACE_SECONDS:
            os_idle = self._hooks.get_os_idle_seconds()
            if os_idle is not None and os_idle >= 0.0:
                # Only attribute OS input to the human if it occurred AFTER our synthetic grace window.
                inferred_at = now - os_idle
                if inferred_at > (self._last_synthetic_at + 0.05):
                    if inferred_at > self._last_human_input_at:
                        self._last_human_input_at = inferred_at
            pos = self._hooks.get_cursor_pos()
            if pos is not None:
                if self._last_polled_cursor is not None:
                    dx = pos[0] - self._last_polled_cursor[0]
                    dy = pos[1] - self._last_polled_cursor[1]
                    if math.hypot(dx, dy) >= _HUMAN_POLL_MOVE_PX:
                        self._last_human_input_at = now
                self._last_polled_cursor = pos
        if self._last_human_input_at <= 0.0:
            # First observation: trust OS idle directly if available
            os_idle = self._hooks.get_os_idle_seconds()
            if os_idle is not None and os_idle >= 0.0:
                self._last_human_input_at = max(0.0, now - os_idle)
                return os_idle
            return 999.0
        return max(0.0, now - self._last_human_input_at)

    def _turn_key_of(self, snapshot: Any) -> tuple[int, int]:
        gen = int(getattr(snapshot, "game_generation", 0) or 0)
        turn = int(getattr(snapshot, "game_num_turns_in_play", 0) or 0)
        return (gen, turn)

    def _turn_budget_for(self, snapshot: Any) -> float:
        turn = int(getattr(snapshot, "game_num_turns_in_play", 0) or 0)
        # Hearthstone Turn 1 (first two half-turns) is 45s; subsequent turns are 75s.
        return 45.0 if 0 < turn <= 2 else 75.0

    def _maybe_capture_user_context_unlocked(self) -> None:
        if self._saved_context is not None:
            return
        cfg = self.get_config()
        if not cfg.get("restore_window_and_cursor", True):
            return
        ctx = self._hooks.capture_foreground_context()
        if ctx is not None:
            self._saved_context = ctx

    def _maybe_restore_user_context_unlocked(self, reason: str = "") -> bool:
        ctx = self._saved_context
        self._saved_context = None
        if ctx is None:
            return False
        cfg = self.get_config()
        if not cfg.get("restore_window_and_cursor", True):
            return False
        # Do not yank focus away from Hearthstone if user was already in Hearthstone.
        if ctx.is_hearthstone:
            return False
        now = self._clock()
        self._last_synthetic_at = now
        restored = self._hooks.restore_foreground_context(ctx)
        if restored:
            if ctx.cursor is not None:
                self._last_polled_cursor = ctx.cursor
                self._expected_cursor = (float(ctx.cursor[0]), float(ctx.cursor[1]))
            self._last_event_text = reason or "本回合结束，已还原原窗口与光标"
            self._emit_log(f"[SYS] 用户优先：{self._last_event_text}")
        return restored

    # ---------------------------------------------------------------- Lifecycle hooks
    def on_automation_started(self) -> None:
        with self._lock:
            self._reset_runtime_unlocked(keep_active=True)
            cfg = self.get_config()
            self._state = STATE_OPPONENT_IDLE if cfg["enabled"] else STATE_DISABLED
            self._reason = "等待对局回合" if cfg["enabled"] else ""

    def on_automation_stopped(self) -> None:
        with self._lock:
            self._maybe_restore_user_context_unlocked("评测已停止，已还原原窗口与光标")
            self._reset_runtime_unlocked(keep_active=False)
            self._state = STATE_DISABLED if not self.is_enabled() else STATE_OPPONENT_IDLE
            self._reason = ""

    def on_match_reset(self) -> None:
        with self._lock:
            was_active = self._active_automation
            self._reset_runtime_unlocked(keep_active=was_active)
            if self.is_enabled():
                self._state = STATE_OPPONENT_IDLE
                self._reason = "新一局准备中"
            else:
                self._state = STATE_DISABLED

    def on_opponent_turn(self, snapshot: Any = None) -> None:
        with self._lock:
            cfg = self.get_config()
            self._active_automation = True
            if not cfg["enabled"]:
                self._state = STATE_DISABLED
                return
            was_our_turn = self._our_turn
            self._our_turn = False
            self._turn_locked = False
            self._turn_lock_reason = ""
            self._force_return_requested = False
            self._rope_remaining_seconds = None
            self._idle_remaining_seconds = 0.0
            self._imminent_return = False
            self._yield_board_fingerprint = None
            if was_our_turn:
                self._maybe_restore_user_context_unlocked("已进入对方回合，归还原窗口与光标")
            self._set_state_unlocked(STATE_OPPONENT_IDLE, "对方回合 · 鼠标已归还")

    def on_turn_end(self, snapshot: Any = None) -> None:
        self.on_opponent_turn(snapshot)

    # ---------------------------------------------------------------- User Handoff Actions
    def request_return_to_ai(self, source: str = "ui") -> dict[str, Any]:
        with self._lock:
            if not self.is_enabled():
                return {"ok": True, "state": STATE_DISABLED, "message": "用户优先礼让模式未开启"}
            was_locked = self._turn_locked
            self._turn_locked = False
            self._turn_lock_reason = ""
            self._rope_ignored_turn_key = None
            self._force_return_requested = True
            self._idle_remaining_seconds = 0.0
            self._imminent_return = False
            if was_locked:
                self._pending_plan_invalidation = True
            self._last_event_text = "用户主动交回控制权给 AI"
            self._emit_log(f"[SYS] 用户优先：{self._last_event_text}（来源：{source}）")
            if self._our_turn:
                self._set_state_unlocked(STATE_AI_EXECUTING, "已交回控制权，正在切回执行")
            return {"ok": True, "message": "已交回 AI 执行", "control_handoff": self.snapshot()}

    def request_lock_turn(self, reason: str = "用户主动锁定本回合") -> dict[str, Any]:
        with self._lock:
            if not self.is_enabled():
                return {"ok": True, "state": STATE_DISABLED, "message": "用户优先礼让模式未开启"}
            self._turn_locked = True
            self._turn_lock_reason = reason
            self._force_return_requested = False
            self._idle_remaining_seconds = 0.0
            self._imminent_return = False
            self._last_event_text = reason
            self._set_state_unlocked(STATE_TURN_LOCKED, reason)
            self._emit_log(f"[SYS] 用户优先：{reason}")
            return {"ok": True, "message": "已锁定本回合手动操作", "control_handoff": self.snapshot()}

    def request_ignore_rope(self) -> dict[str, Any]:
        with self._lock:
            if not self.is_enabled():
                return {"ok": True, "state": STATE_DISABLED, "message": "用户优先礼让模式未开启"}
            self._rope_ignored_turn_key = self._turn_key
            self._turn_locked = True
            self._turn_lock_reason = "本回合已忽略烧绳提醒，保持人工控制"
            self._force_return_requested = False
            self._last_event_text = self._turn_lock_reason
            self._set_state_unlocked(STATE_TURN_LOCKED, self._turn_lock_reason)
            self._emit_log(f"[SYS] 用户优先：{self._turn_lock_reason}")
            return {"ok": True, "message": "本回合不再提醒烧绳", "control_handoff": self.snapshot()}

    def request_toggle(self, source: str = "hotkey") -> dict[str, Any]:
        """Smart toggle for Alt+R: if AI is executing -> lock turn; otherwise -> return to AI."""
        with self._lock:
            if not self.is_enabled():
                return {"ok": True, "state": STATE_DISABLED, "message": "用户优先礼让模式未开启"}
            if self._state == STATE_AI_EXECUTING or self._action_session_active:
                return self.request_lock_turn("快捷键接管，本回合手动锁定")
            return self.request_return_to_ai(source=source)

    # ---------------------------------------------------------------- Turn Evaluation
    def evaluate_my_turn(
        self,
        snapshot: Any,
        *,
        pending_action: Any = None,
        phase_label: str = "battle",
    ) -> UserPriorityDecision:
        """Called on each FSM loop tick during our turn (or mulligan) before any mouse action."""
        with self._lock:
            cfg = self.get_config()
            self._active_automation = True
            if not cfg["enabled"]:
                self._state = STATE_DISABLED
                return UserPriorityDecision(allow_execute=True, state=STATE_DISABLED)

            now = self._clock()
            tkey = self._turn_key_of(snapshot)
            if tkey != self._turn_key or not self._our_turn:
                self._turn_key = tkey
                self._our_turn = True
                self._turn_started_at = now
                self._turn_budget_seconds = 60.0 if phase_label == "mulligan" else self._turn_budget_for(snapshot)
                self._turn_locked = False
                self._turn_lock_reason = ""
                self._force_return_requested = False
                self._rope_ignored_turn_key = None
                self._yield_board_fingerprint = snapshot_board_fingerprint(snapshot)
                self._pending_plan_invalidation = False

            plan_invalidated = False
            if self._pending_plan_invalidation:
                plan_invalidated = True
                self._pending_plan_invalidation = False

            # Detect manual in-game play while AI was yielded (no AI action in flight).
            cur_fp = snapshot_board_fingerprint(snapshot)
            if (
                pending_action is None
                and not self._action_session_active
                and self._state in (STATE_USER_YIELD, STATE_TURN_LOCKED, STATE_ROPE_ALERT)
                and self._yield_board_fingerprint is not None
                and cur_fp != self._yield_board_fingerprint
                and cur_fp
            ):
                self._yield_board_fingerprint = cur_fp
                plan_invalidated = True
                self._manual_interventions_count += 1
                self._last_human_input_at = now
                if cfg.get("lock_on_manual_play", True) and not self._force_return_requested:
                    self._turn_locked = True
                    self._turn_lock_reason = "检测到炉石内手动出牌，已锁定本回合并作废旧计划"
                    self._last_event_text = self._turn_lock_reason
                    self._emit_log(f"[人工干预] {self._turn_lock_reason}")
                else:
                    self._last_event_text = "检测到盘面变化，已作废旧计划准备重规划"
                    self._emit_log(f"[人工干预] {self._last_event_text}")

            # Estimate turn remaining time for rope guard
            turn_elapsed = max(0.0, now - self._turn_started_at)
            rope_rem = max(0.0, self._turn_budget_seconds - turn_elapsed)
            self._rope_remaining_seconds = round(rope_rem, 1)
            rope_threshold = float(cfg.get("rope_threshold_seconds", 15.0))
            in_rope = rope_rem <= rope_threshold and self._rope_ignored_turn_key != self._turn_key

            # 1. Explicit manual return by user overrides idle wait immediately
            if self._force_return_requested:
                self._force_return_requested = False
                self._idle_remaining_seconds = 0.0
                self._imminent_return = False
                self._yield_board_fingerprint = cur_fp
                self._maybe_capture_user_context_unlocked()
                self._set_state_unlocked(STATE_AI_EXECUTING, "AI 执行中 · 动鼠标即抢回")
                return UserPriorityDecision(
                    allow_execute=True,
                    state=STATE_AI_EXECUTING,
                    reason=self._reason,
                    plan_invalidated=plan_invalidated,
                    rope_remaining_seconds=self._rope_remaining_seconds,
                )

            # 2. Manual turn lock (user clicked lock, pressed hotkey, or manually played a card)
            if self._turn_locked:
                self._idle_remaining_seconds = 0.0
                self._imminent_return = False
                self._set_state_unlocked(
                    STATE_TURN_LOCKED,
                    self._turn_lock_reason or "本回合手动锁定 · 盘面变更将重规划",
                )
                return UserPriorityDecision(
                    allow_execute=False,
                    state=STATE_TURN_LOCKED,
                    reason=self._reason,
                    plan_invalidated=plan_invalidated,
                    rope_remaining_seconds=self._rope_remaining_seconds,
                )

            # 3. Check live human activity
            idle_sec = self._poll_human_activity_unlocked(now)
            target_idle = float(cfg.get("idle_return_seconds", 3.0))

            # If we are already mid-turn in AI_EXECUTING and user hasn't touched mouse/keyboard,
            # continue executing our turn burst cleanly without stalling between cards.
            if self._state == STATE_AI_EXECUTING and idle_sec >= _SYNTHETIC_GRACE_SECONDS:
                self._idle_remaining_seconds = 0.0
                self._imminent_return = False
                self._yield_board_fingerprint = cur_fp
                return UserPriorityDecision(
                    allow_execute=True,
                    state=STATE_AI_EXECUTING,
                    reason="AI 执行中 · 动鼠标即抢回",
                    plan_invalidated=plan_invalidated,
                    rope_remaining_seconds=self._rope_remaining_seconds,
                )

            # User is idle long enough -> grant AI execution
            if idle_sec >= target_idle:
                self._idle_remaining_seconds = 0.0
                self._imminent_return = False
                self._yield_board_fingerprint = cur_fp
                self._maybe_capture_user_context_unlocked()
                self._set_state_unlocked(STATE_AI_EXECUTING, "AI 执行中 · 动鼠标即抢回")
                return UserPriorityDecision(
                    allow_execute=True,
                    state=STATE_AI_EXECUTING,
                    reason=self._reason,
                    plan_invalidated=plan_invalidated,
                    rope_remaining_seconds=self._rope_remaining_seconds,
                )

            # User is active (idle_sec < target_idle): check rope policy
            remaining = max(0.0, target_idle - idle_sec)
            self._idle_remaining_seconds = round(remaining, 1)
            self._imminent_return = 0.0 < remaining <= 1.0
            if self._yield_board_fingerprint is None:
                self._yield_board_fingerprint = cur_fp

            if in_rope:
                if cfg.get("rope_policy") == "force_takeover":
                    self._idle_remaining_seconds = 0.0
                    self._imminent_return = False
                    self._maybe_capture_user_context_unlocked()
                    self._set_state_unlocked(STATE_AI_EXECUTING, "临近烧绳，已按策略兜底接管")
                    self._emit_log("[SYS] 用户优先：临近烧绳，按设置强制兜底切回执行")
                    return UserPriorityDecision(
                        allow_execute=True,
                        state=STATE_AI_EXECUTING,
                        reason=self._reason,
                        plan_invalidated=plan_invalidated,
                        rope_remaining_seconds=self._rope_remaining_seconds,
                    )
                self._set_state_unlocked(
                    STATE_ROPE_ALERT,
                    f"炉石即将烧绳 ({int(math.ceil(rope_rem))}s) · 未强抢鼠标",
                )
                return UserPriorityDecision(
                    allow_execute=False,
                    state=STATE_ROPE_ALERT,
                    reason=self._reason,
                    plan_invalidated=plan_invalidated,
                    idle_remaining_seconds=self._idle_remaining_seconds,
                    rope_remaining_seconds=self._rope_remaining_seconds,
                )

            msg = (
                f"即将切回炉石 ({remaining:.1f}s) · 动鼠标取消"
                if self._imminent_return
                else f"已让出鼠标 · 空闲 {remaining:.1f}s 后交回"
            )
            self._set_state_unlocked(STATE_USER_YIELD, msg)
            return UserPriorityDecision(
                allow_execute=False,
                state=STATE_USER_YIELD,
                reason=msg,
                plan_invalidated=plan_invalidated,
                idle_remaining_seconds=self._idle_remaining_seconds,
                rope_remaining_seconds=self._rope_remaining_seconds,
            )

    # ---------------------------------------------------------------- Low-level Actuator Hooks
    def begin_action_session(self) -> None:
        """Called when `hearthstone_action_session` enters outermost depth."""
        with self._lock:
            if not self.is_enabled():
                return
            if self._turn_locked or self._state in (STATE_USER_YIELD, STATE_TURN_LOCKED, STATE_ROPE_ALERT):
                raise UserYieldInterrupt(self._reason or "用户优先模式已让出鼠标")
            self._maybe_capture_user_context_unlocked()
            self._action_session_active = True
            self._hs_focused_in_session = False
            self._expected_cursor = None
            self._set_state_unlocked(STATE_AI_EXECUTING, "AI 执行中 · 动鼠标即抢回")

    def mark_hearthstone_focused(self) -> None:
        with self._lock:
            if self._action_session_active:
                self._hs_focused_in_session = True
                self._last_synthetic_at = self._clock()

    def mark_synthetic_cursor(self, sx: float, sy: float) -> None:
        """Record the exact screen position we just moved the cursor to."""
        with self._lock:
            if not self.is_enabled():
                return
            self._expected_cursor = (float(sx), float(sy))
            self._last_polled_cursor = (int(round(sx)), int(round(sy)))
            self._last_synthetic_at = self._clock()

    def check_mid_action_takeover(self) -> None:
        """Abort the active click/drag immediately if the user yanks the mouse or locks turn."""
        with self._lock:
            if not self.is_enabled() or not self._action_session_active:
                return
            now = self._clock()
            if self._turn_locked or self._state != STATE_AI_EXECUTING:
                raise UserYieldInterrupt(self._reason or "用户已接管本回合")

            if self._expected_cursor is not None:
                live = self._hooks.get_cursor_pos()
                if live is not None:
                    dist = math.hypot(
                        float(live[0]) - self._expected_cursor[0],
                        float(live[1]) - self._expected_cursor[1],
                    )
                    if dist > _MID_ACTION_TAKEOVER_PX:
                        self._last_human_input_at = now
                        self._last_polled_cursor = live
                        self._action_session_active = False
                        self._expected_cursor = None
                        # User took over the cursor — drop saved context so we do not teleport them back.
                        self._saved_context = None
                        target_idle = float(self.get_config().get("idle_return_seconds", 3.0))
                        self._idle_remaining_seconds = round(target_idle, 1)
                        self._imminent_return = False
                        self._last_event_text = "检测到你移动了鼠标，已立即松手让出控制权"
                        self._set_state_unlocked(
                            STATE_USER_YIELD,
                            f"已让出鼠标 · 空闲 {target_idle:.1f}s 后交回",
                        )
                        self._emit_log(f"[SYS] 用户优先：{self._last_event_text}")
                        raise UserYieldInterrupt(self._last_event_text)

            if self._hs_focused_in_session and (now - self._last_synthetic_at) > 0.12:
                if not self._hooks.is_hearthstone_foreground():
                    self._last_human_input_at = now
                    self._action_session_active = False
                    self._expected_cursor = None
                    self._saved_context = None
                    target_idle = float(self.get_config().get("idle_return_seconds", 3.0))
                    self._idle_remaining_seconds = round(target_idle, 1)
                    self._imminent_return = False
                    self._last_event_text = "检测到你切换了其他窗口，已立即暂停操作"
                    self._set_state_unlocked(
                        STATE_USER_YIELD,
                        f"已让出鼠标 · 空闲 {target_idle:.1f}s 后交回",
                    )
                    self._emit_log(f"[SYS] 用户优先：{self._last_event_text}")
                    raise UserYieldInterrupt(self._last_event_text)

    def end_action_session(self, *, interrupted: bool = False) -> None:
        with self._lock:
            self._action_session_active = False
            self._hs_focused_in_session = False
            self._expected_cursor = None
            if not interrupted:
                self._last_synthetic_at = self._clock()

    # ---------------------------------------------------------------- Status Snapshot for UI / Overlay
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            cfg = self.get_config()
            enabled = bool(cfg.get("enabled", False))
            if not enabled:
                return {
                    "enabled": False,
                    "active": False,
                    "state": STATE_DISABLED,
                    "our_turn": False,
                    "reason": "",
                    "idle_return_seconds": float(cfg.get("idle_return_seconds", 3.0)),
                    "idle_remaining_seconds": 0.0,
                    "imminent_return": False,
                    "rope_remaining_seconds": None,
                    "estimated_return_seconds": self._estimated_return_seconds,
                    "turn_locked": False,
                    "hotkey": str(cfg.get("hotkey", "Alt+R")),
                    "pill_enabled": bool(cfg.get("pill_enabled", True)),
                    "rope_policy": str(cfg.get("rope_policy", "warn_only")),
                    "restore_window_and_cursor": bool(cfg.get("restore_window_and_cursor", True)),
                    "manual_interventions": self._manual_interventions_count,
                    "last_event": self._last_event_text,
                }
            # Refresh live countdown gently when queried by UI poll between FSM ticks
            idle_rem = self._idle_remaining_seconds
            imminent = self._imminent_return
            if self._active_automation and self._our_turn and self._state == STATE_USER_YIELD:
                now = self._clock()
                idle_sec = self._poll_human_activity_unlocked(now)
                target_idle = float(cfg.get("idle_return_seconds", 3.0))
                idle_rem = round(max(0.0, target_idle - idle_sec), 1)
                imminent = 0.0 < idle_rem <= 1.0
                self._idle_remaining_seconds = idle_rem
                self._imminent_return = imminent
            return {
                "enabled": True,
                "active": bool(self._active_automation),
                "state": self._state,
                "our_turn": bool(self._our_turn),
                "reason": self._reason,
                "idle_return_seconds": float(cfg.get("idle_return_seconds", 3.0)),
                "idle_remaining_seconds": idle_rem,
                "imminent_return": imminent,
                "rope_remaining_seconds": self._rope_remaining_seconds,
                "estimated_return_seconds": self._estimated_return_seconds,
                "turn_locked": bool(self._turn_locked),
                "hotkey": str(cfg.get("hotkey", "Alt+R")),
                "pill_enabled": bool(cfg.get("pill_enabled", True)),
                "rope_policy": str(cfg.get("rope_policy", "warn_only")),
                "restore_window_and_cursor": bool(cfg.get("restore_window_and_cursor", True)),
                "manual_interventions": self._manual_interventions_count,
                "last_event": self._last_event_text,
            }


_CONTROLLER: Optional[UserPriorityController] = None
_CONTROLLER_LOCK = threading.Lock()


def get_user_priority_controller() -> UserPriorityController:
    global _CONTROLLER
    if _CONTROLLER is None:
        with _CONTROLLER_LOCK:
            if _CONTROLLER is None:
                _CONTROLLER = UserPriorityController()
    return _CONTROLLER
