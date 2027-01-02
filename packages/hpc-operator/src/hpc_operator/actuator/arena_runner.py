"""Dual-platform (macOS + Windows) Arena auto-draft and auto-battle state machine runner.

Lifecycle covered:
1. Ensure `[Arena]` logging in `log.config` + warm up public HSReplay stats & platform OCR.
2. Launch or focus Hearthstone client.
3. Navigate Main Menu -> Arena Mode (`普通竞技场` / `地下竞技场`) -> Ticket Entry (gated by `auto_new_ticket`).
4. Hero Pick (`选英雄` + confirmation dialog) -> 1st-pick Legendary Package Group (`选传说` 1+3 bundle)
   -> 29× Card Picks (`选卡牌`) -> Underground Post-Loss Redraft (`5 抓补牌 + 35 剔 5`).
5. Ready-Up (`点开始`): either stop cleanly after 30/30 draft (`auto_battle=False`) or click Start and
   hand off combat to `fsm_action` with a non-destructive `runtime_strategy_override` (`rule:midrange`,
   `rule:tempo`, `hsbox`, or external SDK plugin) before returning to Arena post-game.
6. Read-only Draft Helper mode (`advising_only=True`): live 3-candidate evaluation & curve tracking without
   touching the mouse.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import chain
from pathlib import Path
from typing import Any, Callable, Optional

from hpc_protocol import (
    ArenaDraftProvider,
    ArenaMode,
    DraftCandidate,
    DraftDecision,
    DraftObservation,
    DraftPhase,
)
from hpc_strategies.arena import (
    FirestoneArenaStatsFeed,
    HsBoxArenaDomClient,
    HsBoxArenaDraftStrategy,
    HsReplayArenaStatsFeed,
    PublicArenaDraftStrategy,
    default_arena_stats_feed,
    default_firestone_arena_feed,
)

from ..perception.arena_log import (
    ArenaLogTracker,
    arena_power_updates,
    ensure_arena_log_config,
    has_unfinished_power_game,
    inspect_unfinished_power_game,
)
from ..perception.power_log import find_latest_session_dir
from ..perception.arena_vision import (
    HERO_CONFIRM_DEFAULT_POINT,
    SLOT_DEFAULT_POINTS,
    ArenaScreenPerception,
    ArenaVisionPerceiver,
)
from ..perception.card_catalog import CardCatalog, class_label, default_catalog


DRAFT_OVERLAY_PHASES = frozenset({"HERO_PICK", "LEGENDARY_PACKAGE_PICK", "CARD_PICK", "REDRAFT_PICK"})
DRAFT_OVERLAY_TTL = 8.0 if sys.platform == "win32" else 4.5
_REWARD_CHEST_POINT: tuple[int, int] = (960, 540)
_REWARD_PARCEL_SLOTS: tuple[tuple[str, tuple[int, int]], ...] = (
    ("上方", (960, 315)),   # 正上蓝色发光宝箱（3包/5包布局，实测 y≈300..330）
    ("左下", (640, 710)),   # 左下奖励包（3包布局卡包位）
    ("右下", (1290, 710)),  # 右下奖励包（3包布局旅店通票/金币位）
    ("左上", (680, 400)),   # 左上奖励包（4/5包布局）
    ("右上", (1240, 400)),  # 右上奖励包（4/5包布局）
    ("下方", (960, 730)),   # 正下奖励包（5包布局）
    ("底部", (960, 820)),   # 底部完成按钮兜底
    ("中央", (960, 540)),   # 中央宝箱 / 钥匙主体兜底（放最后，避免刚点完中央宝箱立刻重复点）
)
_REWARD_PARCEL_POINTS: tuple[tuple[int, int], ...] = tuple(pt for _, pt in _REWARD_PARCEL_SLOTS)
_REWARD_PAYMENT_VETO_KWS: tuple[str, ...] = (
    "符文石",
    "宝珠",
    "购买",
    "支付",
    "充值",
    "礼包",
    "合集",
    "人民币",
    "￥",
    "¥",
    "$",
    "入场",
    "获取更多",
    "獲取更多",
    "150金币",
    "300金币",
)


@dataclass
class ArenaRunConfig:
    """Runtime configuration for an Arena automation or read-only draft advisor session."""

    arena_mode: ArenaMode = "underground"
    draft_source: str = "fusion"
    auto_battle: bool = True
    auto_new_ticket: bool = False
    auto_buy_ticket_gold: bool = False
    combat_strategy: str = "rule:midrange"
    advising_only: bool = False
    stability_frames: int = 2
    poll_interval_sec: float = 0.65
    # Minimum time (seconds) that newly refreshed draft plaques remain visible on the overlay
    # before an automatic pick click fires. `None` defaults to 0.90s in live runs and 0.0s in mocks.
    min_overlay_dwell_sec: Optional[float] = None
    draft_audit_path: str = ""
    log_root: str = ""
    player_name: str = ""


def compute_mana_curve(card_ids: list[str] | tuple[str, ...], catalog: Optional[CardCatalog] = None) -> dict[str, int]:
    """Compute `{ '0': n0, '1': n1, ..., '7+': n7 }` mana histogram from drafted card IDs."""
    bins = {str(i): 0 for i in range(7)}
    bins["7+"] = 0
    cat = catalog or default_catalog()
    raw_db = cat.raw_cards_dict() if cat is not None else {}
    for cid in card_ids:
        meta = raw_db.get(cid) or {}
        cost_raw = meta.get("cost")
        if cost_raw is None:
            continue
        try:
            cost = max(0, int(cost_raw))
        except (TypeError, ValueError):
            continue
        if cost >= 7:
            bins["7+"] += 1
        else:
            bins[str(cost)] += 1
    return bins


def summarize_drafted_deck(
    card_ids: list[str] | tuple[str, ...],
    catalog: Optional[CardCatalog] = None,
) -> list[dict[str, Any]]:
    """Group drafted `card_ids` into cost-sorted display rows (`card_id`, `name_zh`, `cost`, `count`, `rarity`)."""
    cat = catalog or default_catalog()
    raw_db = cat.raw_cards_dict() if cat is not None else {}
    counts: dict[str, int] = {}
    order: list[str] = []
    for cid in card_ids:
        if not cid:
            continue
        if cid not in counts:
            counts[cid] = 0
            order.append(cid)
        counts[cid] += 1

    rows: list[dict[str, Any]] = []
    for cid in order:
        meta = raw_db.get(cid) or {}
        cost_raw = meta.get("cost")
        try:
            cost = int(cost_raw) if cost_raw is not None else 0
        except (TypeError, ValueError):
            cost = 0
        rows.append(
            {
                "card_id": cid,
                "name_zh": str(meta.get("name") or cid),
                "cost": cost,
                "count": counts[cid],
                "rarity": str(meta.get("rarity") or "COMMON").upper(),
                "card_type": str(meta.get("type") or "").upper(),
            }
        )
    rows.sort(key=lambda r: (r["cost"], r["name_zh"], r["card_id"]))
    return rows


def decision_to_dict(decision: Optional[DraftDecision], catalog: Optional[CardCatalog] = None) -> Optional[dict[str, Any]]:
    """Serialize a `DraftDecision` into a JSON-friendly dictionary for UI telemetry."""
    if decision is None:
        return None
    cat = catalog or default_catalog()
    raw_db = cat.raw_cards_dict() if cat is not None else {}

    def _pkg_names(pkg_ids: tuple[str, ...]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for pid in pkg_ids:
            meta = raw_db.get(pid) or {}
            cost_raw = meta.get("cost")
            try:
                cost = int(cost_raw) if cost_raw is not None else None
            except (TypeError, ValueError):
                cost = None
            items.append(
                {
                    "card_id": pid,
                    "name_zh": str(meta.get("name") or pid),
                    "cost": cost,
                }
            )
        return items

    evals_out: list[dict[str, Any]] = []
    for ev in decision.evaluations:
        meta = raw_db.get(ev.card_id) or {}
        cost: Optional[int] = None
        if meta.get("cost") is not None:
            try:
                cost = int(meta["cost"])
            except (TypeError, ValueError):
                cost = None
        if decision.phase == "HERO_PICK":
            hero_cls = ev.card_id
            hero_cls_zh = class_label(hero_cls) if hero_cls else ""
        else:
            raw_cls = str(meta.get("cardClass") or "").strip().upper()
            raw_classes = meta.get("classes")
            if isinstance(raw_classes, list) and len(raw_classes) >= 2:
                norm_classes = [str(x).strip().upper() for x in raw_classes if str(x).strip()]
                hero_cls = "/".join(norm_classes)
                hero_cls_zh = " / ".join(class_label(c) for c in norm_classes)
            elif raw_cls:
                hero_cls = raw_cls
                hero_cls_zh = class_label(raw_cls)
            elif isinstance(raw_classes, list) and raw_classes:
                hero_cls = str(raw_classes[0]).strip().upper()
                hero_cls_zh = class_label(hero_cls) if hero_cls else ""
            else:
                hero_cls = ""
                hero_cls_zh = ""
        card_type = "HERO" if decision.phase == "HERO_PICK" else str(meta.get("type") or "")
        base_wr = ev.drawn_win_rate if ev.drawn_win_rate is not None else ev.deck_win_rate
        pkg_mean = (
            round(ev.package_mean_score, 1)
            if ev.package_mean_score is not None
            else None
        )
        evals_out.append(
            {
                "slot": ev.slot,
                "card_id": ev.card_id,
                "name_zh": ev.name_zh or str(meta.get("name") or ev.card_id),
                "hero_class": hero_cls,
                "hero_class_zh": hero_cls_zh,
                "card_type": card_type,
                "cost": cost,
                "rarity": str(meta.get("rarity") or ""),
                "package_cards": _pkg_names(ev.package_card_ids),
                "base_winrate": base_wr,
                "win_rate_metric": ev.win_rate_metric,
                "data_source_note": ev.data_source_note,
                "sample_games": ev.num_games,
                "base_score": round(ev.base_score, 1),
                "package_score": pkg_mean,
                "curve_delta": round(ev.curve_delta, 1),
                "synergy_delta": round(ev.synergy_delta, 1),
                "final_score": round(ev.total_score, 1),
                "class_rank": ev.class_rank,
                "fit_notes": list(ev.fit_notes),
                "source": (
                    "hsbox_dom"
                    if (decision.provider_id == "hsbox_dom" and ev.from_public_stats)
                    else ("public_stats" if ev.from_public_stats else "offline_heuristic")
                ),
                "source_scores": [dict(s) for s in ev.source_scores],
                "notes": [ev.reason] if ev.reason else [],
                "chosen": ev.slot == decision.chosen_slot,
            }
        )
    degraded = bool(decision.evaluations) and not any(e.from_public_stats for e in decision.evaluations)
    return {
        "phase": decision.phase,
        "provider_id": decision.provider_id,
        "chosen_slot": decision.chosen_slot,
        "chosen_card_id": decision.chosen_card_id,
        "chosen_name_zh": decision.chosen_name_zh,
        "reason": decision.reason,
        "degraded": degraded,
        "cut_card_ids": list(decision.cut_card_ids),
        "evaluations": evals_out,
    }


class ArenaAutomationRunner:
    """Thread-safe cross-platform Arena draft + match runner."""

    STAGE_LABELS: dict[str, str] = {
        "idle": "待机",
        "initializing": "初始化公开数据与日志",
        "loading_ocr": "加载本地 OCR 引擎",
        "launching_hs": "等待炉石客户端",
        "main_menu": "主菜单 · 进入竞技模式",
        "mode_select": "选择竞技场模式",
        "resume_draft": "竞技场 · 恢复进行中选牌",
        "ticket_entry": "竞技场通票 / 金币入场",
        "awaiting_manual_entry": "等待手动入场",
        "hero_pick": "竞技场 · 选择英雄",
        "hero_confirm": "竞技场 · 确认英雄",
        "legendary_pick": "竞技场 · 首抓传说组合包",
        "card_pick": "竞技场 · 选牌实测中",
        "redraft_pick": "地下竞技场 · 战败补牌",
        "redraft_cut": "地下竞技场 · 编辑套牌剔牌",
        "ready_up": "竞技场 · 备战就绪",
        "matching": "竞技场 · 匹配对手中",
        "battling": "竞技场 · 对局进行中",
        "post_game": "竞技场 · 对局结算过渡",
        "rewards": "竞技场 · 领取奖励",
        "advising": "只读选牌助手运行中",
        "stopping": "正在停止",
        "stopped": "已停止",
    }

    def __init__(
        self,
        config: ArenaRunConfig,
        *,
        feed: Optional[HsReplayArenaStatsFeed] = None,
        firestone_feed: Optional[FirestoneArenaStatsFeed] = None,
        strategy: Optional[ArenaDraftProvider] = None,
        perceiver: Optional[ArenaVisionPerceiver] = None,
        catalog: Optional[CardCatalog] = None,
        log_tracker: Optional[ArenaLogTracker] = None,
        logger: Optional[Callable[[str, str], None]] = None,
        capture_fn: Optional[Callable[[], tuple[Any, Any]]] = None,
        click_fn: Optional[Callable[[int, int], bool]] = None,
        launcher_fn: Optional[Callable[[], dict[str, Any]]] = None,
        battle_runner_fn: Optional[Callable[[], Optional[bool]]] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> None:
        self.config = config
        self._catalog = catalog or default_catalog()
        self.feed = feed or default_arena_stats_feed()
        # Keep custom single-feed unit test injections isolated from live/disk Firestone caches.
        if firestone_feed is not None:
            self.firestone_feed: Optional[FirestoneArenaStatsFeed] = firestone_feed
        elif feed is not None:
            self.firestone_feed = None
        else:
            self.firestone_feed = default_firestone_arena_feed()

        raw_db = self._catalog.raw_cards_dict() if self._catalog is not None else {}
        norm_source = str(self.config.draft_source or "fusion").strip().lower()
        if norm_source not in ("fusion", "firestone", "hsreplay", "hsbox"):
            norm_source = "fusion"
        pub_source = "fusion" if norm_source == "hsbox" else norm_source
        if feed is not None and firestone_feed is None and pub_source == "fusion":
            pub_source = "hsreplay"

        fallback_strategy = PublicArenaDraftStrategy(
            feed=self.feed,
            firestone_feed=self.firestone_feed,
            draft_source=pub_source,
            cards_by_id=raw_db,
            allow_network=False,
        )
        if strategy is not None:
            self.strategy: ArenaDraftProvider = strategy
        elif norm_source == "hsbox" and sys.platform == "win32":
            self.strategy = HsBoxArenaDraftStrategy(
                fallback=fallback_strategy,
                cards_by_id=raw_db,
            )
        else:
            self.strategy = fallback_strategy

        # Optional lightweight Windows HSBox DOM reader purely for exact 3-card ID recognition
        # and read-only multi-source audit logging when HSBox is open alongside a non-HSBox scoring
        # source (NEVER mixes HSBox scores into fusion/Firestone/HSReplay scoring!).
        self._assist_dom_client: Optional[HsBoxArenaDomClient] = (
            HsBoxArenaDomClient(timeout=0.35, allow_official_hero_http=True)
            if (
                sys.platform == "win32"
                and norm_source != "hsbox"
                and perceiver is None
                and capture_fn is None
            )
            else None
        )
        self.perceiver = perceiver or ArenaVisionPerceiver(catalog=self._catalog)
        self.log_tracker = log_tracker or ArenaLogTracker(
            config.log_root,
            package_lookup=self._lookup_package_ids,
        )
        self._emit = logger or (lambda level, msg: None)
        self._capture_fn = capture_fn
        self._click_fn = click_fn
        self._launcher_fn = launcher_fn
        self._battle_runner_fn = battle_runner_fn
        self._raw_sleep_fn = sleep_fn

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._stop_after_game = False
        self._stage: str = "idle"
        self._stage_note: str = ""
        self._last_decision: Optional[DraftDecision] = None
        self._last_decision_ts: float = 0.0
        self._draft_overlay_until = 0.0
        self._draft_sidebar_phase: Optional[DraftPhase] = None
        self._draft_sidebar_until = 0.0
        self._startup_focus_attempted = False
        self._macos_canvas_primed = False
        self._last_logged_sig: Optional[tuple[Any, ...]] = None
        self._decision_first_seen_sig: Optional[tuple[Any, ...]] = None
        self._decision_first_seen_mono: float = 0.0
        self._pending_sig: Optional[tuple[Any, ...]] = None
        self._pending_frames: int = 0
        self._pending_pick_sig: Optional[tuple[Any, ...]] = None
        self._pending_pick_rates: dict[int, float] = {}
        self._confirmed_pick_sig: Optional[tuple[Any, ...]] = None
        self._confirmed_pick_slot_id: Optional[tuple[int, str]] = None
        self._confirmed_pick_slots: dict[int, str] = {}
        self._confirmed_pick_until: float = 0.0
        self._transient_unknown_misses: int = 0
        self._draft_audit_count: int = 0
        self._optimistic_hero_class: str = ""
        self._matches_played: int = 0
        self._matches_won: int = 0
        self._picks_made: int = 0
        self._started_at: float = 0.0
        self._finished_at: float = 0.0
        self._stopped_reason: str = ""
        self._match_updates = None
        self._ocr_pool: Optional[ThreadPoolExecutor] = None

    # ---------------------------------------------------------------- Lifecycle Control
    def request_stop(self, reason: str = "user_stop") -> None:
        with self._lock:
            in_combat = self._stage == "battling" and not self.config.advising_only
            self._stop_event.set()
            self._stopped_reason = reason
            self._stage = "stopping"
            if in_combat:
                fsm = sys.modules.get("hpc_operator.actuator.fsm_action")
                if fsm is not None:
                    try:
                        fsm.request_immediate_stop()
                    except Exception:
                        pass
                cd = sys.modules.get("hpc_operator.actuator.click_driver")
                if cd is not None:
                    try:
                        cd.request_cancel()
                    except Exception:
                        pass

    def request_stop_after_game(self, enabled: bool = True) -> None:
        with self._lock:
            self._stop_after_game = bool(enabled)

    @property
    def stop_requested(self) -> bool:
        return self._stop_event.is_set()

    @property
    def stop_after_game(self) -> bool:
        with self._lock:
            return self._stop_after_game

    def _sleep(self, seconds: float) -> bool:
        """Interruptible sleep. Returns `False` if stop was requested."""
        if self._stop_event.is_set():
            return False
        dur = max(0.0, float(seconds))
        if dur <= 0.0:
            return not self._stop_event.is_set()
        if self._raw_sleep_fn is not None:
            self._raw_sleep_fn(dur)
            return not self._stop_event.is_set()
        return not self._stop_event.wait(timeout=dur)

    def _log(self, level: str, msg: str) -> None:
        try:
            self._emit(level, msg)
        except Exception:
            pass

    def _set_stage(self, stage: str, note: str = "") -> None:
        with self._lock:
            self._stage = stage
            if note:
                self._stage_note = note

    def _lookup_package_ids(self, key_card_id: str) -> tuple[str, ...]:
        try:
            snap = self.feed.snapshot(allow_network=False)
            if snap is None:
                return ()
            return snap.lookup_package_ids(key_card_id)
        except Exception:
            return ()

    def _current_pool_ids(self) -> frozenset[str]:
        try:
            snap = self.feed.snapshot(allow_network=False)
            return snap.pool_card_ids if snap is not None else frozenset()
        except Exception:
            return frozenset()

    # ---------------------------------------------------------------- Platform I/O Wrappers
    def _capture(self) -> tuple[Any, Any]:
        if self._capture_fn is not None:
            return self._capture_fn()
        from . import battle_entry

        return battle_entry.capture_client_frame()

    def _inspect(self, frame: Any, **kwargs: Any) -> ArenaScreenPerception:
        # OCR can outlive a stop request. Only the runner owns input and dispatches actions.
        from .click_driver import ActionCancelled

        if self._ocr_pool is None:
            return self.perceiver.inspect_frame(frame, **kwargs)
        pending = self._ocr_pool.submit(self.perceiver.inspect_frame, frame, **kwargs)
        while not pending.done():
            if self._stop_event.wait(0.04):
                raise ActionCancelled("stopped")
        if self.stop_requested:
            raise ActionCancelled("stopped")
        return pending.result()

    def _extract_pick_rates_fast(self, frame: Any) -> dict[int, float]:
        from .click_driver import ActionCancelled

        fn = getattr(self.perceiver, "extract_hsbox_pick_rates_fast", None)
        if fn is None:
            return {}
        if self._ocr_pool is None:
            return dict(fn(frame) or {})
        pending = self._ocr_pool.submit(fn, frame)
        while not pending.done():
            if self._stop_event.wait(0.04):
                raise ActionCancelled("stopped")
        if self.stop_requested:
            raise ActionCancelled("stopped")
        return dict(pending.result() or {})

    def _click(self, x: int, y: int) -> bool:
        if self.config.advising_only or self._stop_event.is_set():
            return False
        if self._click_fn is not None:
            return bool(self._click_fn(int(x), int(y)))
        import sys
        from . import battle_entry

        if sys.platform == "darwin" and not self._macos_canvas_primed:
            # Unity on macOS frequently swallows the very first left-click after window
            # activation (because `_ensure_hearthstone_window` already set AXFrontmost=True,
            # causing `_ensure_macos_canvas_focused` to skip its primer). Send one harmless
            # right-click on neutral side wood before our first authorized left-click.
            try:
                from . import click_driver as _cd

                _hwnd = battle_entry.hearthstone_hwnd()
                if _hwnd:
                    _m = _cd._display_mapping()
                    _ax, _ay = _cd._to_screen(1700, 500, _m)
                    if _cd.point_targets_hearthstone(_ax, _ay, _hwnd):
                        _mouse = _cd._default_mouse_controller()
                        _cd._send_physical_click(_mouse, _ax, _ay, _cd.Button.right, humanized=False, mapping=_m)
                        _cd.rand_sleep(0.12)
                        self._macos_canvas_primed = True
            except Exception:
                pass
        return bool(battle_entry.click_at(int(x), int(y)))

    def _ensure_hearthstone_window(self) -> bool:
        """Ensure Hearthstone is running (launching via Battle.net if needed in auto mode)."""
        if self._capture_fn is not None:
            frame, _ = self._capture()
            return frame is not None
        from . import battle_entry

        if battle_entry.hearthstone_hwnd() != 0:
            if not self.config.advising_only and not self._startup_focus_attempted and not self.stop_requested:
                from ..viewport.get_screen import focus_hearthstone_if_present

                self._startup_focus_attempted = True
                focus_hearthstone_if_present()
            return True
        if self.config.advising_only:
            return False
        self._set_stage("launching_hs", "未检测到炉石窗口，正在通过战网拉起客户端…")
        self._log("SYS", "[竞技场] 未检测到《炉石传说》窗口，正在自动拉起客户端…")
        launcher = self._launcher_fn or (lambda: battle_entry.default_launcher(logger=lambda m: self._log("INFO", m)))
        res = launcher()
        if not res.get("ok"):
            self._log("WARN", f"[竞技场] 自动拉起炉石未就绪：{res.get('error') or '请手动启动炉石传说'}")
            return False
        # The shared launcher already focuses the new game window.
        self._startup_focus_attempted = True
        return True

    # ---------------------------------------------------------------- Snapshot for UI
    def _clear_draft_overlay(self, *, keep_sidebar: bool = False) -> None:
        with self._lock:
            self._draft_overlay_until = 0.0
            if keep_sidebar:
                if self._draft_sidebar_phase is not None:
                    self._draft_sidebar_until = max(
                        self._draft_sidebar_until,
                        time.monotonic() + DRAFT_OVERLAY_TTL,
                    )
            else:
                self._draft_sidebar_until = 0.0

    def _note_draft_phase(self, phase: DraftPhase) -> None:
        with self._lock:
            self._draft_sidebar_phase = phase
            self._draft_sidebar_until = time.monotonic() + DRAFT_OVERLAY_TTL

    def snapshot(self) -> dict[str, Any]:
        log_snap = self.log_tracker.snapshot()
        with self._lock:
            stage = self._stage
            note = self._stage_note
            decision = self._last_decision
            decision_ts = self._last_decision_ts
            overlay_allowed = stage != "stopped" and not self.stop_requested
            now = time.monotonic()
            draft_visible = overlay_allowed and now < self._draft_overlay_until
            sidebar_phase = (
                self._draft_sidebar_phase if overlay_allowed and now < self._draft_sidebar_until else None
            )
            hero_cls = log_snap["hero_class"] or self._optimistic_hero_class
            drafted_cards = list(log_snap["drafted_cards"])
            matches_played = self._matches_played
            matches_won = self._matches_won
            picks_made = self._picks_made
            started_at = self._started_at
            stop_after = self._stop_after_game
            stopped_reason = self._stopped_reason

        curve = compute_mana_curve(drafted_cards, self._catalog)
        deck_rows = summarize_drafted_deck(drafted_cards, self._catalog)
        return {
            "stage": stage,
            "stage_label": self.STAGE_LABELS.get(stage, stage),
            "stage_note": note,
            "arena_mode": self.config.arena_mode,
            "draft_source": self.config.draft_source,
            "advising_only": self.config.advising_only,
            "auto_battle": self.config.auto_battle,
            "auto_new_ticket": self.config.auto_new_ticket,
            "auto_buy_ticket_gold": self.config.auto_buy_ticket_gold,
            "combat_strategy": self.config.combat_strategy,
            "stop_after_game": stop_after,
            "stopped_reason": stopped_reason,
            "hero_class": hero_cls,
            "hero_class_zh": class_label(hero_cls) if hero_cls else "",
            "draft_mode_log": log_snap["draft_mode"],
            "drafted_count": len(drafted_cards),
            "drafted_cards": drafted_cards,
            "deck_rows": deck_rows,
            "mana_curve": curve,
            "arena_wins": log_snap["wins"],
            "arena_losses": log_snap["losses"],
            "matches_played": matches_played,
            "matches_won": matches_won,
            "picks_made": picks_made,
            "started_at": started_at or None,
            "last_decision": decision_to_dict(decision, self._catalog),
            "last_decision_ts": decision_ts or None,
            "draft_visible": draft_visible,
            "draft_sidebar_phase": sidebar_phase,
            "draft_audit_path": str(self.config.draft_audit_path or ""),
            "draft_audit_count": int(self._draft_audit_count),
        }

    def _box_unavailable_reason(self, *, before_queue: bool = False) -> str:
        """Check Windows HSBox health; returns non-empty error string if crashed, hung, or CDP dead."""
        if (
            sys.platform != "win32"
            or self.config.advising_only
            or not self.config.auto_battle
            or self.config.combat_strategy != "hsbox"
            or self._battle_runner_fn is not None
        ):
            return ""
        try:
            from hpc_strategies.hsbox.box_api.health import (
                box_queue_gate_error,
                box_runtime_fault_error,
                try_recover_box_runtime,
            )

            err = (
                str(
                    box_queue_gate_error(
                        force=True,
                        stop_event=self._stop_event,
                    )
                    or ""
                )
                if before_queue
                else str(box_runtime_fault_error() or "")
            )
            if err and not self._stop_event.is_set():
                recovered, _detail = try_recover_box_runtime(
                    err,
                    stop_event=self._stop_event,
                    log_warn=lambda m: self._log("WARN", f"[竞技场]{m}"),
                    log_info=lambda m: self._log("INFO", f"[竞技场]{m}"),
                )
                if recovered:
                    try:
                        from hpc_operator.viewport.get_screen import focus_hearthstone_if_present

                        focus_hearthstone_if_present()
                    except Exception:
                        pass
                    return ""
            return err
        except Exception:
            return ""

    def _prepare_resume_arena_match(self, info: dict[str, Any]) -> bool:
        """Attach `self._match_updates` to an ongoing confirmed Arena match from its CREATE_GAME offset."""
        if self._battle_runner_fn is not None:
            return True
        path = info.get("path")
        offset = int(info.get("create_offset") or 0)
        if path is None:
            return False
        try:
            updates = arena_power_updates(self.config.log_root, path, offset)
            first = next(updates)
        except Exception as exc:
            self._log("WARN", f"[竞技场] 续接进行中竞技场对局失败：{exc}")
            return False
        if first is None:
            return False
        self._match_updates = chain((first,), updates)
        return True

    # ---------------------------------------------------------------- In-Match Combat Handoff
    def _start_match(self, point: tuple[int, int]) -> bool:
        """Require our own successful queue action and a fresh Arena game in the same session."""
        if self._battle_runner_fn is None:
            session = find_latest_session_dir(self.config.log_root)
            if session is None:
                self._log("WARN", "[竞技场] 未找到当前日志会话，暂停匹配。")
                return False
            path = session / "Power.log"
            offset = path.stat().st_size if path.exists() else 0
        if not self._click(*point):
            return False
        self._set_stage("matching", "已点击开始，等待匹配进入对局…")
        if self._battle_runner_fn is not None:
            return True
        updates = arena_power_updates(self.config.log_root, path, offset)
        requeue_clicks = 0
        # 竞技场高胜段位匹配有时需要 1~2 分钟，最长等待 180 秒（随时可 Ctrl+Q 立即取消）
        for tick in range(225):
            if self.stop_requested:
                return False
            try:
                first = next(updates)
            except (OSError, RuntimeError) as exc:
                self._log("WARN", f"[竞技场] {exc}")
                return False
            if first is not None:
                self._match_updates = chain((first,), updates)
                return True
            # 若点完「开始」10 秒仍未进入匹配（首次点击可能被炉石动画吞掉），检查画面若仍在备战页则补点一次
            if tick in (14, 28) and requeue_clicks < 2:
                try:
                    frame, _ = self._capture()
                    if frame is not None:
                        snap = self.log_tracker.snapshot()
                        perc = self._inspect(
                            frame,
                            target_mode=self.config.arena_mode,
                            hero_class=snap["hero_class"] or self._optimistic_hero_class,
                            drafted_count=snap["drafted_count"],
                            draft_mode_log=snap["draft_mode"],
                            pool_ids=self._current_pool_ids(),
                            package_lookup=self._lookup_package_ids,
                        )
                        if perc.screen == "ready_up" and perc.action_point:
                            requeue_clicks += 1
                            self._log("INFO", f"[执行][竞技场] 仍在备战页，补点「开始」进入匹配 ({perc.action_point[0]}, {perc.action_point[1]})")
                            self._click(*perc.action_point)
                except Exception:
                    pass
            if not self._sleep(0.8):
                return False
        self._log("WARN", "[竞技场] 等待匹配超时（180s），未能确认新竞技场对局，已停止操作。")
        return False

    def _run_active_arena_match(self) -> Optional[bool]:
        """Execute one confirmed Arena match. Only COMPLETE may advance settlement."""
        if self.stop_requested or not self.config.auto_battle or self.config.advising_only:
            return None
        if self._battle_runner_fn is not None:
            self._set_stage("battling", f"正在使用策略 {self.config.combat_strategy} 进行竞技场对战")
            won = self._battle_runner_fn()
            with self._lock:
                self._matches_played += 1
                if won:
                    self._matches_won += 1
            return won

        from . import click_driver
        from . import fsm_action as fsm

        from ..perception import log_op, log_state as ls_mod
        from .constants import constants as cc

        prev_quitting = fsm.quitting_flag
        prev_after = fsm.stop_after_current_game
        prev_shutdown = fsm.shutdown_event.is_set()
        prev_override = fsm.runtime_strategy_override
        prev_state, prev_time = fsm.FSM_state, fsm.time_begin
        prev_reader, prev_log = fsm.log_iter, fsm.log_state
        prev_generation = fsm.active_game_generation
        prev_cache = fsm._snapshot_cache_key, fsm._snapshot_cache
        prev_box_stop_reason = getattr(fsm, "box_stop_reason", "")
        prev_cc_root = getattr(cc, "HEARTHSTONE_LOG_ROOT", "")
        prev_log_op_root = getattr(log_op, "HEARTHSTONE_LOG_ROOT", "")
        prev_ls_root = getattr(ls_mod, "HEARTHSTONE_LOG_ROOT", "")
        prev_fsm_root = getattr(fsm, "HEARTHSTONE_LOG_ROOT", "")
        prev_cc_name = getattr(cc, "YOUR_NAME", "")
        prev_ls_name = getattr(ls_mod, "MY_NAME", "")
        won_match = None
        completed = False
        box_stop_msg = ""
        try:
            if self.config.log_root:
                cc.HEARTHSTONE_LOG_ROOT = self.config.log_root
                log_op.HEARTHSTONE_LOG_ROOT = self.config.log_root
                ls_mod.HEARTHSTONE_LOG_ROOT = self.config.log_root
                fsm.HEARTHSTONE_LOG_ROOT = self.config.log_root
            if self.config.player_name:
                cc.YOUR_NAME = self.config.player_name
                ls_mod.MY_NAME = self.config.player_name
            fsm.quitting_flag = False
            fsm.stop_after_current_game = False
            fsm.time_begin = time.time()
            fsm.set_runtime_strategy_override(self.config.combat_strategy)
            self._set_stage("battling", f"竞技场对局接管中（出牌策略：{self.config.combat_strategy}）")
            if self.stop_requested:
                return None
            # init() closes its previous iterator. Leave the ladder reader untouched.
            fsm.log_iter = None
            fsm.init()
            try:
                from hpc_operator.actuator.user_priority import get_user_priority_controller

                get_user_priority_controller().on_automation_started()
            except Exception:
                pass
            if getattr(fsm, "log_state", None) is not None:
                if self.config.player_name:
                    fsm.log_state.MY_NAME = self.config.player_name
                try:
                    fsm.log_state.game_generation = int(self._matches_played)
                except Exception:
                    pass
            if self._match_updates is not None:
                discarded_iter = fsm.log_iter
                if discarded_iter is not None and hasattr(discarded_iter, "close"):
                    try:
                        discarded_iter.close()
                    except Exception:
                        pass
                fsm.log_iter = self._match_updates
            while not self.stop_requested and not fsm.quitting_flag:
                mid_box_err = self._box_unavailable_reason(before_queue=False)
                if mid_box_err:
                    fsm.box_stop_reason = mid_box_err
                    fsm.quitting_flag = True
                    fsm.shutdown_event.set()
                    break
                if not fsm.update_log_state():
                    break
                ls = fsm.log_state
                if not ls.game_entity_id:
                    break
                if ls.is_end:
                    completed = True
                    break
                if self.stop_requested or fsm.shutdown_event.is_set():
                    break
                try:
                    if ls.game_num_turns_in_play <= 0:
                        fsm.FSM_state = fsm.FSM_CHOOSING_CARD
                        nxt = fsm.ChoosingCardAction()
                    else:
                        fsm.FSM_state = fsm.FSM_BATTLING
                        nxt = fsm.Battling()
                except fsm.UserYieldInterrupt:
                    time.sleep(0.2)
                    continue
                if not fsm.log_state.game_entity_id:
                    break
                if fsm.log_state.is_end:
                    completed = True
                    break
                if nxt in (fsm.FSM_QUITTING_BATTLE, fsm.FSM_ERROR):
                    break
            if completed and not self.stop_requested:
                try:
                    won_match = fsm.log_state.my_entity.query_tag("PLAYSTATE") == "WON"
                except (KeyError, AttributeError):
                    pass
        except (SystemExit, fsm.ActionCancelled):
            completed = False
        finally:
            box_stop_msg = str(getattr(fsm, "box_stop_reason", "") or "")
            with self._lock:
                if self._stage == "battling":
                    self._stage = "post_game"
            click_driver.set_in_battle(False)
            try:
                from hpc_operator.actuator.user_priority import get_user_priority_controller

                get_user_priority_controller().on_automation_stopped()
            except Exception:
                pass
            fsm.set_runtime_strategy_override(prev_override)
            fsm.box_stop_reason = prev_box_stop_reason
            cc.HEARTHSTONE_LOG_ROOT = prev_cc_root
            log_op.HEARTHSTONE_LOG_ROOT = prev_log_op_root
            ls_mod.HEARTHSTONE_LOG_ROOT = prev_ls_root
            fsm.HEARTHSTONE_LOG_ROOT = prev_fsm_root
            cc.YOUR_NAME = prev_cc_name
            ls_mod.MY_NAME = prev_ls_name
            fsm.FSM_state, fsm.time_begin = prev_state, prev_time
            fsm.log_iter, fsm.log_state = prev_reader, prev_log
            fsm.active_game_generation = prev_generation
            fsm._snapshot_cache_key, fsm._snapshot_cache = prev_cache
            fsm.stop_after_current_game = prev_after
            fsm.quitting_flag = prev_quitting
            if prev_shutdown:
                fsm.shutdown_event.set()
            else:
                fsm.shutdown_event.clear()
            self._match_updates = None

        if self.stop_requested:
            return None
        if box_stop_msg:
            self._log("ERROR", f"[竞技场][盒子熔断] {box_stop_msg} 已立即停止本轮实测并禁止开下一把。")
            self.request_stop("box_unavailable")
            return None
        if not completed:
            self._log("WARN", "[竞技场] 对局中断，未确认结算，已停止操作。")
            self.request_stop("match_interrupted")
            return None

        with self._lock:
            self._matches_played += 1
            if won_match:
                self._matches_won += 1

        self._dismiss_post_game_to_arena()
        return won_match

    def _dismiss_post_game_to_arena(self) -> None:
        """Click through victory/defeat/quest banners until any Arena screen (Ready-Up / Redraft / Rewards) appears."""
        if self._stop_event.is_set() or self.config.advising_only:
            return
        self._set_stage("post_game", "对局结束，正在推进结算画面返回竞技场面板…")
        if not self._sleep(3.0):
            return
        pool_ids = self._current_pool_ids()
        payment_guard_kws = ("通票", "符文石", "宝珠", "金币", "购买", "充值", "礼包", "人民币", "￥", "¥", "$")
        dismiss_kws = (
            "胜利", "勝利", "失败", "战败", "戰敗", "平局", "点击继续", "點擊繼續", "点击屏幕", "点击任意", "任意位置",
            "点按任意", "任务完成", "奖励路线", "经验值", "等级提升", "钥匙", "胜场",
            "victory", "defeat", "click to continue", "tap to continue",
        )
        for _ in range(24):
            if self._stop_event.is_set():
                return
            self.log_tracker.sync()
            frame, _ = self._capture()
            if frame is not None:
                snap = self.log_tracker.snapshot()
                perc = self._inspect(
                    frame,
                    target_mode=self.config.arena_mode,
                    hero_class=snap["hero_class"] or self._optimistic_hero_class,
                    drafted_count=snap["drafted_count"],
                    draft_mode_log=snap["draft_mode"],
                    pool_ids=pool_ids,
                    package_lookup=self._lookup_package_ids,
                )
                if perc.screen in (
                    "ready_up",
                    "card_pick",
                    "legendary_pick",
                    "redraft_cut",
                    "rewards",
                    "mode_select",
                    "main_menu",
                    "ticket_entry",
                ):
                    return
                joined_raw = "".join(str(t or "").strip() for t in perc.raw_lines)
                joined_lower = joined_raw.lower()
                if perc.screen == "post_game":
                    pt = perc.action_point or (960, 650)
                    self._log("INFO", f"[执行][竞技场] 对局结算点击继续返回竞技场 ({pt[0]}, {pt[1]})")
                    self._click(pt[0], pt[1])
                elif any(k in joined_raw for k in payment_guard_kws):
                    # 安全红线：结算推进期间绝不点击任何疑似消费/通票弹窗
                    return
                elif any(k in joined_lower for k in dismiss_kws):
                    pt = perc.action_point or (960, 650)
                    self._log("INFO", f"[执行][竞技场] 对局结算点击继续返回竞技场 ({pt[0]}, {pt[1]})")
                    self._click(pt[0], pt[1])
            if not self._sleep(1.2):
                return

    def _claim_arena_rewards(self, first_perc: ArenaScreenPerception) -> bool:
        """Multi-step Arena reward claiming: click chest -> open all reward parcels -> click Done -> verify exit."""
        if self._stop_event.is_set() or self.config.advising_only:
            return False
        self._set_stage("rewards", first_perc.note or "本轮竞技场结束，正在打开宝箱领取奖励…")
        pool_ids = self._current_pool_ids()
        chest_opened = False
        done_clicks = 0
        parcel_idx = 0
        unknown_after_done = 0
        unknown_without_progress = 0

        for step in range(26):
            if self._stop_event.is_set():
                return False
            self.log_tracker.sync()
            log_snap = self.log_tracker.snapshot()

            # Once 「完成/领取」 has been clicked and Hearthstone's Arena.log confirms NO_ACTIVE_DRAFT,
            # reward claiming is already complete — exit immediately without firing any stray parcel click.
            if done_clicks > 0 and log_snap["draft_mode"] == "NO_ACTIVE_DRAFT":
                self._log("INFO", "[操作确认][竞技场] 奖励已结算，本轮竞技场已结束")
                return True

            if step == 0:
                perc = first_perc
            else:
                frame, _ = self._capture()
                if frame is None:
                    if not self._sleep(0.8):
                        return False
                    continue
                perc = self._inspect(
                    frame,
                    target_mode=self.config.arena_mode,
                    hero_class=log_snap["hero_class"] or self._optimistic_hero_class,
                    drafted_count=log_snap["drafted_count"],
                    draft_mode_log=log_snap["draft_mode"],
                    pool_ids=pool_ids,
                    package_lookup=self._lookup_package_ids,
                    in_rewards_flow=(done_clicks == 0),
                )

            # Exited rewards cleanly back to Arena lobby / mode select / main menu / next draft.
            # Never exit on `ticket_entry` while Arena.log still confirms IN_REWARDS (a revealed
            # "旅店通票 x1" reward card is NOT a ticket-purchase screen!).
            if perc.screen in ("mode_select", "main_menu", "hero_pick", "ready_up") or (
                perc.screen == "ticket_entry" and log_snap["draft_mode"] != "IN_REWARDS"
            ):
                self._log("INFO", "[操作确认][竞技场] 奖励已结算，已返回竞技场界面")
                return True

            if done_clicks > 0 and perc.screen == "unknown" and log_snap["draft_mode"] == "NO_ACTIVE_DRAFT":
                self._log("INFO", "[操作确认][竞技场] 奖励已结算，本轮竞技场已结束")
                return True

            joined_raw = "".join(str(t or "").strip() for t in perc.raw_lines).lower()
            if any(k in joined_raw for k in _REWARD_PAYMENT_VETO_KWS):
                # Safety redline: never click inside reward loop if any real-money / shop / entry prompt appears
                self._log("INFO", "[操作确认][竞技场] 检测到入场/商店界面，退出领奖流程交由入场逻辑处理")
                return True

            if perc.screen == "rewards":
                unknown_after_done = 0
                unknown_without_progress = 0
                reward_act = str((perc.extra or {}).get("reward_action") or "open_boxes")

                if reward_act == "click_done" and perc.action_point and done_clicks < 2:
                    pt = perc.action_point
                    self._log("INFO", f"[执行][竞技场] 本轮竞技场结束，点击「完成/领取」结束领奖 ({pt[0]}, {pt[1]})")
                    if self._click(pt[0], pt[1]):
                        done_clicks += 1
                    if not self._sleep(1.8):
                        return False
                    continue

                if not chest_opened:
                    pt = perc.action_point if reward_act == "open_chest" and perc.action_point else _REWARD_CHEST_POINT
                    self._log("INFO", f"[执行][竞技场] 本轮竞技场结束，点击中央宝箱开启奖励 ({pt[0]}, {pt[1]})")
                    if self._click(pt[0], pt[1]):
                        chest_opened = True
                    if not self._sleep(1.8):
                        return False
                    continue

                # Sweep reward parcels (or re-click done after full sweep if a parcel blocked Done)
                if reward_act == "click_done" and perc.action_point and parcel_idx > 0 and parcel_idx % len(_REWARD_PARCEL_SLOTS) == 0:
                    pt = perc.action_point
                    self._log("INFO", f"[执行][竞技场] 再次点击「完成/领取」结束领奖 ({pt[0]}, {pt[1]})")
                    if self._click(pt[0], pt[1]):
                        done_clicks += 1
                    if not self._sleep(1.8):
                        return False
                    continue

                slot_label, pt = _REWARD_PARCEL_SLOTS[parcel_idx % len(_REWARD_PARCEL_SLOTS)]
                parcel_idx += 1
                self._log("INFO", f"[执行][竞技场] 点击开启{slot_label}奖励包 ({pt[0]}, {pt[1]})")
                self._click(pt[0], pt[1])
                if not self._sleep(0.75):
                    return False
                continue

            # Unknown screen during active reward session:
            # 1) After clicking Done: 2 consecutive unknown frames mean rewards screen has already dismissed.
            if done_clicks > 0:
                unknown_after_done += 1
                if unknown_after_done >= 2:
                    self._log("INFO", "[操作确认][竞技场] 奖励界面已关闭")
                    return True
                if not self._sleep(1.0):
                    return False
                continue

            # 2) After clicking Chest open: unopened glowing reward boxes have no text yet,
            #    so sweep the safe center parcel positions until reward text /「完成」appears.
            if chest_opened and parcel_idx < len(_REWARD_PARCEL_SLOTS):
                slot_label, pt = _REWARD_PARCEL_SLOTS[parcel_idx]
                parcel_idx += 1
                self._log("INFO", f"[执行][竞技场] 点击开启{slot_label}奖励包 ({pt[0]}, {pt[1]})")
                self._click(pt[0], pt[1])
                if not self._sleep(0.75):
                    return False
                continue

            unknown_without_progress += 1
            if unknown_without_progress >= 3:
                return False
            if not self._sleep(1.0):
                return False

        return done_clicks > 0

    # ---------------------------------------------------------------- Draft Step Handlers
    @staticmethod
    def _provider_log_tag(provider_id: str) -> str:
        mapping = {
            "arena_fusion": "多源加权",
            "firestone_public": "Firestone",
            "hsreplay_public": "HSReplay",
            "hsbox_dom": "盒子DOM",
        }
        return mapping.get(str(provider_id or "").strip(), str(provider_id or "公开数据"))

    @staticmethod
    def _hsbox_tier_rank(tier: str) -> int:
        order = {
            "T0": 6,
            "S": 6,
            "极强": 6,
            "强": 5,
            "A": 5,
            "较强": 4,
            "B": 4,
            "中": 3,
            "C": 3,
            "较弱": 2,
            "D": 2,
            "弱": 1,
            "差": 1,
        }
        return order.get(str(tier or "").strip().upper(), order.get(str(tier or "").strip(), 0))

    def _collect_hsbox_audit_snapshot(
        self,
        phase: DraftPhase,
        candidates: tuple[DraftCandidate, ...],
        decision: DraftDecision,
        extra: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Read-only NetEase HSBox comparison snapshot for audit logging ONLY.

        NEVER feeds back into `PublicArenaDraftStrategy` scoring; strictly for post-hoc divergence
        inspection between Firestone, HSReplay, multi-source fusion, and HSBox.
        """
        extra_d = extra or {}
        by_slot: dict[int, dict[str, Any]] = {}
        ai_chosen_slot: Optional[int] = None
        ai_chosen_name = ""

        # If HSBox is already the active strategy, read directly from its evaluations.
        if decision.provider_id == "hsbox_dom":
            pick_rates_raw = extra_d.get("hsbox_pick_rates") or extra_d.get("audit_hsbox_pick_rates") or {}
            for ev in decision.evaluations:
                entry: dict[str, Any] = {
                    "score": round(float(ev.total_score), 1),
                    "win_rate": round(float(ev.drawn_win_rate), 1) if ev.drawn_win_rate is not None else None,
                    "class_rank": ev.class_rank,
                    "notes": list(ev.fit_notes),
                }
                if ev.slot in pick_rates_raw:
                    entry["pick_rate"] = round(float(pick_rates_raw[ev.slot]), 1)
                by_slot[int(ev.slot)] = entry
            return {
                "available": bool(by_slot),
                "by_slot": by_slot,
                "chosen_slot": decision.chosen_slot if by_slot else None,
                "ai_chosen_slot": None,
                "ai_chosen_name": "",
            }

        dom_client = self._active_dom_client()
        offer = extra_d.get("audit_hsbox_offer")
        pick_rates = extra_d.get("audit_hsbox_pick_rates") or {}

        if phase == "HERO_PICK":
            hero_stats = extra_d.get("audit_hsbox_hero_stats")
            if hero_stats is None and dom_client is not None:
                try:
                    # Only query HSBox hero stats when HSBox CDP is actually reachable (zero traffic when closed).
                    if dom_client._list_pages():
                        hero_stats = dom_client.read_hero_stats(self.config.arena_mode)
                except Exception:
                    hero_stats = None
            if isinstance(hero_stats, dict) and hero_stats:
                for cand in candidates:
                    cls = str(cand.hero_class or cand.card_id or "").strip().upper()
                    st = hero_stats.get(cls)
                    if st is not None:
                        by_slot[int(cand.slot)] = {
                            "score": round(float(st.win_rate), 1),
                            "win_rate": round(float(st.win_rate), 1),
                            "avg_wins": round(float(st.avg_wins), 2) if getattr(st, "avg_wins", 0) else None,
                            "class_rank": int(st.rank) if getattr(st, "rank", 0) else None,
                            "num_games": int(getattr(st, "num_games", 0) or 0),
                        }
                box_best = (
                    max(by_slot.items(), key=lambda kv: (float(kv[1].get("score") or 0.0), -kv[0]))[0]
                    if by_slot
                    else None
                )
                return {
                    "available": bool(by_slot),
                    "by_slot": by_slot,
                    "chosen_slot": box_best,
                    "ai_chosen_slot": None,
                    "ai_chosen_name": "",
                }
            return {"available": False, "by_slot": {}, "chosen_slot": None, "ai_chosen_slot": None, "ai_chosen_name": ""}

        if offer is None and dom_client is not None and phase in ("CARD_PICK", "LEGENDARY_PACKAGE_PICK", "REDRAFT_PICK"):
            try:
                offer = dom_client.read_active_offer()
            except Exception:
                offer = None

        if offer is not None and getattr(offer, "cards", None):
            for idx, rec in enumerate(offer.cards):
                if idx >= len(candidates):
                    break
                slot = int(candidates[idx].slot)
                entry: dict[str, Any] = {}
                if getattr(rec, "score", 0.0) and float(rec.score) > 0.0:
                    entry["score"] = round(float(rec.score), 1)
                if getattr(rec, "arena_strength", ""):
                    entry["strength_tier"] = str(rec.arena_strength)
                if getattr(rec, "recommend", ""):
                    entry["recommend"] = str(rec.recommend)
                if slot in pick_rates:
                    entry["pick_rate"] = round(float(pick_rates[slot]), 1)
                if entry:
                    by_slot[slot] = entry

        for slot_k, pr_val in (pick_rates or {}).items():
            s_idx = int(slot_k)
            by_slot.setdefault(s_idx, {})["pick_rate"] = round(float(pr_val), 1)

        if dom_client is not None and phase in ("CARD_PICK", "LEGENDARY_PACKAGE_PICK", "REDRAFT_PICK"):
            try:
                ai_rec = dom_client.read_ai_draft_recommendation()
            except Exception:
                ai_rec = None
            if ai_rec is not None and getattr(ai_rec, "action", "") == "choose" and getattr(ai_rec, "cards", None):
                ai_cid, ai_name = ai_rec.cards[0]
                ai_chosen_name = str(ai_name or ai_cid or "")
                for cand in candidates:
                    if (ai_cid and cand.card_id == ai_cid) or (ai_name and cand.name_zh == ai_name):
                        ai_chosen_slot = int(cand.slot)
                        by_slot.setdefault(ai_chosen_slot, {})["ai_chosen"] = True
                        break

        box_best: Optional[int] = ai_chosen_slot
        if box_best is None and by_slot:
            def _box_rank_key(item: tuple[int, dict[str, Any]]) -> tuple[float, float, float, int]:
                sl, d = item
                return (
                    float(d.get("score") or 0.0),
                    float(d.get("pick_rate") or 0.0),
                    float(self._hsbox_tier_rank(str(d.get("strength_tier") or ""))),
                    -sl,
                )

            best_item = max(by_slot.items(), key=_box_rank_key)
            if _box_rank_key(best_item)[:3] > (0.0, 0.0, 0.0):
                box_best = best_item[0]

        return {
            "available": bool(by_slot) or (ai_chosen_slot is not None),
            "by_slot": by_slot,
            "chosen_slot": box_best,
            "ai_chosen_slot": ai_chosen_slot,
            "ai_chosen_name": ai_chosen_name,
        }

    def _record_draft_audit(
        self,
        obs: DraftObservation,
        decision: DraftDecision,
        hsbox_audit: dict[str, Any],
    ) -> tuple[str, list[str]]:
        """Append one structured JSONL audit row and return `(compact_log_candidates, divergence_tags)`."""
        box_by_slot: dict[int, dict[str, Any]] = dict(hsbox_audit.get("by_slot") or {})
        fs_scores: dict[int, float] = {}
        hsr_scores: dict[int, float] = {}
        cand_rows: list[dict[str, Any]] = []
        log_parts: list[str] = []

        for ev in decision.evaluations:
            src_map: dict[str, dict[str, Any]] = {}
            for s in ev.source_scores:
                key = str(s.get("key") or "")
                if key:
                    src_map[key] = dict(s)
            if "firestone" in src_map and src_map["firestone"].get("score") is not None:
                fs_scores[int(ev.slot)] = float(src_map["firestone"]["score"])
            if "hsreplay" in src_map and src_map["hsreplay"].get("score") is not None:
                hsr_scores[int(ev.slot)] = float(src_map["hsreplay"]["score"])

            box_info = box_by_slot.get(int(ev.slot))
            if box_info and "hsbox" not in src_map:
                src_map["hsbox"] = dict(box_info)
            elif box_info and "hsbox" in src_map:
                merged_box = dict(src_map["hsbox"])
                for bk, bv in box_info.items():
                    if bk not in merged_box or merged_box[bk] is None:
                        merged_box[bk] = bv
                src_map["hsbox"] = merged_box

            cand_rows.append(
                {
                    "slot": int(ev.slot),
                    "card_id": ev.card_id,
                    "name_zh": ev.name_zh,
                    "package_card_ids": list(ev.package_card_ids),
                    "package_names_zh": list(ev.package_names_zh),
                    "final_score": round(float(ev.total_score), 1),
                    "base_score": round(float(ev.base_score), 1),
                    "curve_delta": round(float(ev.curve_delta), 1),
                    "synergy_delta": round(float(ev.synergy_delta), 1),
                    "fit_notes": list(ev.fit_notes),
                    "chosen": ev.slot == decision.chosen_slot,
                    "sources": src_map,
                }
            )

            # Compact per-candidate multi-source snippet for runtime UI log
            mini_bits: list[str] = []
            fs_item = src_map.get("firestone")
            if fs_item and fs_item.get("score") is not None:
                mini_bits.append(f"火{float(fs_item['score']):.1f}")
            hsr_item = src_map.get("hsreplay")
            if hsr_item and hsr_item.get("score") is not None:
                mini_bits.append(f"H{float(hsr_item['score']):.1f}")
            bx_item = src_map.get("hsbox")
            if bx_item:
                if bx_item.get("score") is not None:
                    bx_txt = f"盒{float(bx_item['score']):.1f}"
                elif bx_item.get("pick_rate") is not None:
                    bx_txt = f"盒选{float(bx_item['pick_rate']):.1f}%"
                elif bx_item.get("strength_tier"):
                    bx_txt = f"盒{bx_item['strength_tier']}"
                else:
                    bx_txt = ""
                if bx_item.get("ai_chosen"):
                    bx_txt = f"{bx_txt}*" if bx_txt else "盒AI*"
                if bx_txt:
                    mini_bits.append(bx_txt)

            star = "★" if ev.slot == decision.chosen_slot else " "
            src_suffix = f"({'/'.join(mini_bits)})" if mini_bits else ""
            log_parts.append(f"{star}[{ev.slot + 1}]{ev.name_zh} {ev.total_score:.1f}{src_suffix}")

        fs_pick = max(fs_scores.items(), key=lambda kv: (kv[1], -kv[0]))[0] if fs_scores else None
        hsr_pick = max(hsr_scores.items(), key=lambda kv: (kv[1], -kv[0]))[0] if hsr_scores else None
        box_pick = hsbox_audit.get("chosen_slot")
        ours_pick = int(decision.chosen_slot) if decision.evaluations else None

        name_by_slot = {int(ev.slot): ev.name_zh for ev in decision.evaluations}
        disagreements: list[str] = []
        div_notes: list[str] = []
        if box_pick is not None and ours_pick is not None and box_pick != ours_pick:
            disagreements.append("hsbox!=ours")
            div_notes.append(f"盒子推#{box_pick + 1}{name_by_slot.get(box_pick, '')}")
        if fs_pick is not None and hsr_pick is not None and fs_pick != hsr_pick:
            disagreements.append("firestone!=hsreplay")
            div_notes.append(
                f"火石推#{fs_pick + 1}{name_by_slot.get(fs_pick, '')}/HSR推#{hsr_pick + 1}{name_by_slot.get(hsr_pick, '')}"
            )

        audit_path = str(self.config.draft_audit_path or "").strip()
        if audit_path:
            record = {
                "ts": datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds"),
                "phase": obs.phase,
                "arena_mode": obs.arena_mode,
                "draft_source": self.config.draft_source,
                "provider_id": decision.provider_id,
                "hero_class": obs.hero_class,
                "pick_index": int(obs.pick_index),
                "drafted_count": len(obs.drafted_card_ids),
                "chosen_slot": ours_pick,
                "chosen_card_id": decision.chosen_card_id,
                "chosen_name_zh": decision.chosen_name_zh,
                "chosen_score": round(float(decision.score), 1),
                "reason": decision.reason,
                "source_picks": {
                    "ours": ours_pick,
                    "firestone": fs_pick,
                    "hsreplay": hsr_pick,
                    "hsbox": box_pick,
                    "hsbox_ai": hsbox_audit.get("ai_chosen_slot"),
                },
                "disagreements": disagreements,
                "candidates": cand_rows,
            }
            try:
                p = Path(audit_path)
                p.parent.mkdir(parents=True, exist_ok=True)
                with p.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                with self._lock:
                    self._draft_audit_count += 1
            except OSError:
                pass

        return " | ".join(log_parts), div_notes

    def _evaluate_candidates(
        self,
        phase: DraftPhase,
        candidates: tuple[DraftCandidate, ...],
        log_snap: dict[str, Any],
        extra: Optional[dict[str, Any]] = None,
        *,
        redraft_cuts_remaining: Optional[int] = None,
    ) -> DraftDecision:
        hero_cls = log_snap["hero_class"] or self._optimistic_hero_class
        drafted = tuple(log_snap["drafted_cards"])
        pick_index = 0 if phase == "HERO_PICK" else (len(drafted) + 1)
        metadata: dict[str, Any] = {}
        if extra and extra.get("hsbox_pick_rates"):
            metadata["hsbox_pick_rates"] = dict(extra["hsbox_pick_rates"])
        obs = DraftObservation(
            arena_mode=self.config.arena_mode,
            phase=phase,
            hero_class=hero_cls,
            pick_index=pick_index,
            drafted_card_ids=drafted,
            candidates=candidates,
            wins=int(log_snap["wins"]),
            losses=int(log_snap["losses"]),
            redraft_cuts_remaining=redraft_cuts_remaining,
            metadata=metadata,
        )
        decision = self.strategy.decide_draft(obs)
        sig = (phase, tuple(c.card_id for c in candidates))
        with self._lock:
            self._last_decision = decision
            self._last_decision_ts = time.time()
            now = time.monotonic()
            if self._decision_first_seen_sig != sig:
                self._decision_first_seen_sig = sig
                self._decision_first_seen_mono = now
            self._draft_overlay_until = (
                now + DRAFT_OVERLAY_TTL if phase in DRAFT_OVERLAY_PHASES else 0.0
            )
            if phase in DRAFT_OVERLAY_PHASES or phase == "REDRAFT_CUT":
                self._draft_sidebar_phase = phase
                self._draft_sidebar_until = max(self._draft_sidebar_until, now + DRAFT_OVERLAY_TTL)
            already_logged = self._last_logged_sig == sig
            self._last_logged_sig = sig

        if not already_logged:
            hsbox_audit = self._collect_hsbox_audit_snapshot(phase, candidates, decision, extra)
            cand_summary, div_notes = self._record_draft_audit(obs, decision, hsbox_audit)
            src_tag = self._provider_log_tag(decision.provider_id)
            prefix = f"[竞技场建议/{src_tag}]" if self.config.advising_only else f"[策略推荐/{src_tag}]"
            div_suffix = f" [分歧: {'；'.join(div_notes)}]" if div_notes else ""
            self._log(
                "INFO",
                f"{prefix} {phase} 第 {pick_index} 抓：{cand_summary} → 推荐「{decision.chosen_name_zh}」（{decision.reason}）{div_suffix}",
            )
        return decision

    def _confirm_candidate_stability(self, sig: tuple[Any, ...]) -> bool:
        needed = max(1, int(self.config.stability_frames))
        if self.config.advising_only or needed <= 1:
            return True
        with self._lock:
            if self._pending_sig == sig:
                self._pending_frames += 1
            else:
                self._pending_sig = sig
                self._pending_frames = 1
            return self._pending_frames >= needed

    def _reset_stability(self) -> None:
        with self._lock:
            self._pending_sig = None
            self._pending_frames = 0
            self._pending_pick_sig = None
            self._pending_pick_rates = {}
            self._decision_first_seen_sig = None
            self._decision_first_seen_mono = 0.0
            self._transient_unknown_misses = 0

    def _set_confirmed_pick_guard(
        self,
        prev_sig: tuple[Any, ...],
        chosen_cand: DraftCandidate,
        prev_candidates: tuple[DraftCandidate, ...] = (),
        ttl_sec: float = 10.0,
    ) -> None:
        """Remember a pick already confirmed by `Arena.log` so server transition lag never triggers duplicate clicks."""
        slots_map = {int(c.slot): str(c.card_id) for c in prev_candidates if c.card_id}
        if not slots_map and len(prev_sig) >= 2 and isinstance(prev_sig[1], tuple):
            slots_map = {idx: str(cid) for idx, cid in enumerate(prev_sig[1]) if cid}
        with self._lock:
            self._confirmed_pick_sig = prev_sig
            self._confirmed_pick_slot_id = (int(chosen_cand.slot), str(chosen_cand.card_id))
            self._confirmed_pick_slots = slots_map
            self._confirmed_pick_until = time.monotonic() + max(0.0, float(ttl_sec))

    def _clear_confirmed_pick_guard(self) -> None:
        with self._lock:
            self._confirmed_pick_sig = None
            self._confirmed_pick_slot_id = None
            self._confirmed_pick_slots = {}
            self._confirmed_pick_until = 0.0

    def _matches_confirmed_pick_guard(
        self,
        phase: DraftPhase,
        candidates: tuple[DraftCandidate, ...],
    ) -> bool:
        with self._lock:
            if self._confirmed_pick_until <= 0.0 or time.monotonic() >= self._confirmed_pick_until:
                self._confirmed_pick_until = 0.0
                return False
            prev_sig = self._confirmed_pick_sig
            slot_id = self._confirmed_pick_slot_id
            prev_slots = dict(self._confirmed_pick_slots)
        cur_sig = (phase, tuple(c.card_id for c in candidates))
        if prev_sig is not None and cur_sig == prev_sig:
            return True
        if prev_sig is None or prev_sig[0] != phase or slot_id is None:
            return False
        cur_slots = {int(c.slot): str(c.card_id) for c in candidates}
        chosen_slot, chosen_cid = slot_id
        if cur_slots.get(chosen_slot) != chosen_cid:
            return False
        # Chosen card still occupies the exact same slot AND at least one sibling slot is unchanged -> stale screen.
        same_others = sum(
            1
            for s, cid in prev_slots.items()
            if s != chosen_slot and cur_slots.get(s) == cid
        )
        return same_others >= 1

    def _build_hsbox_dom_candidates(
        self,
        offer: Any,
        ocr_by_slot: Optional[dict[int, DraftCandidate]] = None,
    ) -> list[DraftCandidate]:
        raw_db = self._catalog.raw_cards_dict() if self._catalog is not None else {}
        ocr_map = ocr_by_slot or {}
        dom_slot_points = ((510, 440), (790, 440), (1070, 440))
        dom_candidates: list[DraftCandidate] = []
        for idx, rec in enumerate(offer.cards):
            meta = raw_db.get(rec.card_id) or {}
            pkg_ids = self._lookup_package_ids(rec.card_id) if rec.card_id else ()
            pkg_names = tuple(
                str((raw_db.get(pid) or {}).get("name") or pid)
                for pid in pkg_ids
            )
            cost = rec.cost
            if cost is None and meta.get("cost") is not None:
                try:
                    cost = int(meta["cost"])
                except (TypeError, ValueError):
                    cost = None
            ocr_cand = ocr_map.get(idx)
            def_pt = dom_slot_points[min(2, max(0, idx))]
            click_pt = def_pt
            if ocr_cand is not None and ocr_cand.click_point is not None:
                ox, oy = ocr_cand.click_point
                if abs(ox - def_pt[0]) <= 85 and 280 <= oy <= 620:
                    click_pt = (ox, oy)
            dom_candidates.append(
                DraftCandidate(
                    slot=idx,
                    card_id=rec.card_id,
                    name_zh=rec.name_zh or str(meta.get("name") or rec.card_id),
                    hero_class=str(meta.get("cardClass") or ""),
                    card_type=str(meta.get("type") or ""),
                    cost=cost,
                    package_card_ids=pkg_ids,
                    package_names_zh=pkg_names,
                    click_point=click_pt,
                )
            )
        return dom_candidates

    def _active_dom_client(self) -> Optional[HsBoxArenaDomClient]:
        if isinstance(self.strategy, HsBoxArenaDraftStrategy) and self.config.draft_source == "hsbox":
            return self.strategy.dom_client
        return self._assist_dom_client

    def _try_hsbox_dom_card_pick_fast_path(
        self,
        frame: Any,
        log_snap: dict[str, Any],
        *,
        hero_pending: bool,
        awaiting_manual_entry: bool,
    ) -> Optional[ArenaScreenPerception]:
        """Fast Windows HSBox DOM card-pick perception (~0.5s vs ~5.2s full-frame OCR).

        Only activates mid-draft (0 < drafted_count < 30, past Hero Pick & Pick 1 Legendary Package)
        and requires live visual confirmation (`>= 2` HSBox `选择率` plaques on the current frame)
        so Esc menus, disconnect popups, confirm dialogs, or Ready-Up screens always fall back to
        full-frame safety inspection. For non-HSBox draft sources, DOM is strictly used for exact
        3-card ID identification and NEVER passes HSBox pick rates into scoring.
        """
        dom_client = self._active_dom_client()
        if dom_client is None or hero_pending or awaiting_manual_entry:
            return None
        draft_mode = str(log_snap.get("draft_mode") or "").upper()
        drafted_count = int(log_snap.get("drafted_count") or 0)
        if draft_mode not in ("DRAFTING", "REDRAFTING") or not (0 < drafted_count < 30):
            return None
        with self._lock:
            cur_stage = self._stage
            pending_sig = self._pending_sig
            pending_pick_sig = self._pending_pick_sig
            pending_pick_rates = dict(self._pending_pick_rates)
        if cur_stage not in ("card_pick", "legendary_pick", "redraft_pick"):
            return None
        is_paddle_fn = getattr(self.perceiver, "_is_paddle_ocr", None)
        if not (callable(is_paddle_fn) and is_paddle_fn()):
            return None
        try:
            offer = dom_client.read_active_offer()
        except Exception:
            return None
        if offer is None or len(offer.cards) != 3 or offer.is_legendary:
            return None

        phase: DraftPhase = "REDRAFT_PICK" if draft_mode == "REDRAFTING" else "CARD_PICK"
        dom_sig = (phase, tuple(c.card_id for c in offer.cards))

        # Frame 2 stability confirm: Frame 1 already proved the 3 HSBox `选择率` plaques visually
        # on screen ~0.5s ago, and `/client-jipaiqi/arena` DOM still shows the exact same 3 cards ->
        # skip redundant 2nd OCR (0ms instead of 5.0s!).
        if pending_sig == dom_sig and pending_pick_sig == dom_sig and len(pending_pick_rates) >= 2:
            pick_rates = pending_pick_rates
        else:
            pick_rates = self._extract_pick_rates_fast(frame)
            if len(pick_rates) < 2:
                return None
            with self._lock:
                self._pending_pick_sig = dom_sig
                self._pending_pick_rates = dict(pick_rates)

        dom_candidates = self._build_hsbox_dom_candidates(offer)
        is_hsbox_scoring = isinstance(self.strategy, HsBoxArenaDraftStrategy) and self.config.draft_source == "hsbox"
        extra_payload: dict[str, Any] = {
            "candidates_from_hsbox_dom": True,
            "hsbox_fast_path": True,
            "audit_hsbox_offer": offer,
            "audit_hsbox_pick_rates": dict(pick_rates),
        }
        if is_hsbox_scoring:
            extra_payload["hsbox_pick_rates"] = pick_rates
        return ArenaScreenPerception(
            screen="card_pick",
            draft_phase=phase,
            candidates=tuple(dom_candidates),
            note=f"盒子 DOM 极速识别卡牌三选一（{' / '.join(c.name_zh for c in dom_candidates)}）",
            extra=extra_payload,
        )

    def _reconcile_hsbox_dom_offer(
        self,
        perc: ArenaScreenPerception,
        log_snap: dict[str, Any],
    ) -> ArenaScreenPerception:
        """Replace noisy OCR card names with exact 3-card IDs from `/client-jipaiqi/arena` when HSBox DOM is active.

        Visual classification still strictly gates WHICH screen we are on (never clicks during hero_confirm,
        ticket_entry, ready_up, rewards, etc.); HSBox DOM provides exact CardIDs/names so OCR jitter never
        stalls stability or misidentifies a legendary package. For non-HSBox sources, HSBox DOM is ONLY used
        for card-ID identification and NEVER influences scoring.
        """
        dom_client = self._active_dom_client()
        if dom_client is None:
            return perc
        is_card_screen = perc.screen in ("legendary_pick", "card_pick")
        if not is_card_screen:
            if perc.screen != "unknown":
                return perc
            joined = "".join("".join(str(t or "").split()) for t in perc.raw_lines)
            has_draft_heading = any(k in joined for k in ("构筑套牌", "为你的套牌选择", "传说团队", "选择一张", "选一张"))
            has_veto = any(
                k in joined
                for k in ("选择英雄", "英雄技能", "包含卡牌", "30/30", "做好准备", "通票", "符文石", "购买", "确认", "确定", "选择")
            )
            if not has_draft_heading or has_veto:
                return perc
        try:
            offer = dom_client.read_active_offer()
        except Exception:
            return perc
        if offer is None or len(offer.cards) != 3:
            return perc

        ocr_by_slot = {int(c.slot): c for c in perc.candidates}
        dom_candidates = self._build_hsbox_dom_candidates(offer, ocr_by_slot)

        is_legend = offer.is_legendary or perc.screen == "legendary_pick" or any(bool(c.package_card_ids) for c in dom_candidates)
        if log_snap.get("draft_mode") == "REDRAFTING":
            scr, phase = "card_pick", "REDRAFT_PICK"
        elif is_legend:
            scr, phase = "legendary_pick", "LEGENDARY_PACKAGE_PICK"
        else:
            scr, phase = "card_pick", "CARD_PICK"
        return ArenaScreenPerception(
            screen=scr,
            draft_phase=phase,
            candidates=tuple(dom_candidates),
            action_point=perc.action_point,
            secondary_point=perc.secondary_point,
            raw_lines=perc.raw_lines,
            note=f"盒子 DOM 识别到{'传说组合包' if is_legend else '卡牌'}三选一（{' / '.join(c.name_zh for c in dom_candidates)}）",
            extra={
                **(perc.extra or {}),
                "candidates_from_hsbox_dom": True,
                "audit_hsbox_offer": offer,
            },
        )

    def _wait_for_pick_advance(
        self,
        *,
        prev_pick_seq: int,
        prev_sig: tuple[Any, ...],
        chosen_cand: DraftCandidate,
        is_hero: bool,
        is_confirm_step: bool = False,
        prev_candidates: tuple[DraftCandidate, ...] = (),
    ) -> None:
        """Wait for `Arena.log` `pick_seq` or HSBox DOM offer to advance; keep sidebar alive across transition."""
        dom_client = self._active_dom_client() if (not is_hero and not is_confirm_step) else None
        use_hsbox_dom = dom_client is not None
        prev_card_ids = prev_sig[1] if len(prev_sig) >= 2 else ()

        log_advanced = False
        poll_steps = 14 if use_hsbox_dom else 8
        poll_dt = 0.18 if use_hsbox_dom else 0.28

        for step in range(poll_steps):
            if not self._sleep(poll_dt):
                return
            self.log_tracker.sync()
            cur = self.log_tracker.snapshot()
            if cur["pick_seq"] > prev_pick_seq:
                log_advanced = True
                if not use_hsbox_dom:
                    self._clear_draft_overlay(keep_sidebar=True)
                    if not is_hero and not is_confirm_step:
                        self._set_confirmed_pick_guard(prev_sig, chosen_cand, prev_candidates)
                    # Wait for Hearthstone's card-flip transition animation to finish before Frame 1 captures.
                    self._sleep(0.45 if is_confirm_step else 0.85)
                    return

            if use_hsbox_dom:
                cur_mode = str(cur.get("draft_mode") or "").upper()
                cur_count = int(cur.get("drafted_count") or 0)
                if log_advanced and (
                    cur_count >= 30
                    or cur_mode in ("ACTIVE_DRAFT_DECK", "EDITING_DECK", "IN_REWARDS", "NO_ACTIVE_DRAFT")
                ):
                    self._clear_draft_overlay(keep_sidebar=True)
                    self._sleep(0.45)
                    return

                # Keep sidebar & card-plaque lease alive while Hearthstone finishes the ~0.8s card-flip
                # animation so the top score plaques never blink out between consecutive card picks.
                with self._lock:
                    now = time.monotonic()
                    if self._draft_sidebar_phase is not None:
                        self._draft_sidebar_until = max(self._draft_sidebar_until, now + DRAFT_OVERLAY_TTL)
                    if self._draft_overlay_until > 0.0:
                        self._draft_overlay_until = max(self._draft_overlay_until, now + DRAFT_OVERLAY_TTL)

                if step >= 1 and dom_client is not None:
                    try:
                        offer = dom_client.read_active_offer()
                    except Exception:
                        offer = None
                    if offer is not None and len(offer.cards) == 3:
                        cur_ids = tuple(c.card_id for c in offer.cards)
                        if cur_ids != prev_card_ids:
                            if not log_advanced:
                                self.log_tracker.record_optimistic_pick(
                                    chosen_cand.card_id,
                                    hero_class=self._optimistic_hero_class,
                                    package_card_ids=chosen_cand.package_card_ids,
                                )
                            # Wait briefly for Hearthstone's flip animation & HSBox `选择率` plaques to finish drawing
                            # before our fast-path grabs Frame 1 and swaps the plaques cleanly in-place.
                            self._sleep(0.55)
                            return
                    elif log_advanced and offer is None:
                        # HSBox `/arena` panel unavailable while Arena.log already advanced (e.g. non-DOM / end of pick)
                        self._clear_draft_overlay(keep_sidebar=True)
                        self._sleep(0.65)
                        return

        if log_advanced:
            self._clear_draft_overlay(keep_sidebar=True)
            return

        if self.stop_requested:
            return
        # Refresh sidebar lease before fallback transition OCR so slow CPU OCR never hides the sidebar mid-pick.
        self._clear_draft_overlay(keep_sidebar=True)
        frame, _ = self._capture()
        if frame is None:
            return
        snap = self.log_tracker.snapshot()
        if snap["pick_seq"] > prev_pick_seq:
            self._clear_draft_overlay(keep_sidebar=True)
            return
        inspect_kw: dict[str, Any] = {
            "target_mode": self.config.arena_mode,
            "hero_class": snap["hero_class"] or self._optimistic_hero_class,
            "drafted_count": snap["drafted_count"],
            "draft_mode_log": snap["draft_mode"],
            "pool_ids": self._current_pool_ids(),
            "package_lookup": self._lookup_package_ids,
        }
        if use_hsbox_dom:
            inspect_kw["skip_card_repair"] = True
        verify_perc = self._inspect(frame, **inspect_kw)
        if not is_hero:
            verify_perc = self._reconcile_hsbox_dom_offer(verify_perc, snap)
        new_sig = (verify_perc.draft_phase, tuple(c.card_id for c in verify_perc.candidates))
        if new_sig == prev_sig:
            # Same 3 candidates still on screen -> click was swallowed or animation stalled; do NOT inflate card count!
            return
        self._clear_draft_overlay(keep_sidebar=True)

        if is_hero:
            with self._lock:
                self._optimistic_hero_class = chosen_cand.hero_class or chosen_cand.card_id
        elif not snap.get("draft_deck_id") and int(snap.get("pick_seq") or 0) == 0:
            # Only use optimistic counting when Arena.log is NOT actively feeding this session;
            # when Arena.log is active, `Client chooses:` is the sole authoritative counter.
            self.log_tracker.record_optimistic_pick(
                chosen_cand.card_id,
                hero_class=self._optimistic_hero_class,
                package_card_ids=chosen_cand.package_card_ids,
            )

    # ---------------------------------------------------------------- Main Loop
    def run(self) -> dict[str, Any]:
        """Run the Arena automation / read-only draft helper loop until stopped or completed."""
        from . import click_driver

        if self.stop_requested:
            return self.snapshot()
        self._ocr_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="arena-vision")
        try:
            with click_driver.action_cancellation(self._stop_event):
                return self._run_loop()
        except click_driver.ActionCancelled:
            if not self.stop_requested:
                raise
            return self.snapshot()
        finally:
            self._ocr_pool.shutdown(wait=False, cancel_futures=True)
            self._ocr_pool = None

    def _run_loop(self) -> dict[str, Any]:
        with self._lock:
            self._started_at = time.time()
            self._finished_at = 0.0
            self._stage = "initializing"

        mode_zh = "地下竞技场" if self.config.arena_mode == "underground" else "普通竞技场"
        source_labels = {
            "fusion": "多数据源加权 (Firestone + HSReplay)",
            "firestone": "Firestone 公开数据",
            "hsreplay": "HSReplay 公开数据",
            "hsbox": "网易炉石盒子 DOM",
        }
        source_zh = source_labels.get(str(self.config.draft_source or "fusion").lower(), "多数据源加权")
        action_zh = (
            "只读选牌助手"
            if self.config.advising_only
            else ("选牌与对局实测" if self.config.auto_battle else "选牌实测")
        )
        self._log(
            "SYS",
            f"[竞技场] 启动{action_zh}（模式：{mode_zh}，选牌源：{source_zh}，"
            f"选完开打：{'是' if self.config.auto_battle else '否（仅选完30张）'}"
            + (f"，战斗策略：{self.config.combat_strategy}" if self.config.auto_battle else "")
            + "）",
        )

        # 1. Ensure `[Arena]` is configured in Hearthstone's log.config (macOS & Windows)
        try:
            log_cfg_res = ensure_arena_log_config()
            if log_cfg_res.get("arena_log_config_changed"):
                self._log(
                    "SYS",
                    "[竞技场] 已自动在 log.config 启用 [Arena] 日志通道（若炉石当前已运行，本轮将以纯视觉兜底追踪，下次重启炉石后双通道生效）。",
                )
        except Exception as exc:
            self._log("WARN", f"[竞技场] 检查 log.config [Arena] 失败（继续使用纯视觉模式）：{exc}")

        resuming_arena_match: Optional[dict[str, Any]] = None
        if not self.config.advising_only:
            unfinished = inspect_unfinished_power_game(self.config.log_root)
            if unfinished is not None:
                if self.config.auto_battle and unfinished.get("is_arena"):
                    box_err = self._box_unavailable_reason(before_queue=True)
                    if box_err:
                        self._log("ERROR", f"[竞技场][盒子熔断] {box_err} 无法续接当前竞技场对局。")
                        self.request_stop("box_unavailable")
                        self._set_stage("stopped")
                        return self.snapshot()
                    resuming_arena_match = unfinished
                else:
                    gtype = str(unfinished.get("game_type") or "")
                    detail = f"（类型：{gtype}）" if gtype else ""
                    self._log(
                        "WARN",
                        f"[竞技场] 检测到未结束的对局{detail}，已停止操作，请手动完成后重新启动。",
                    )
                    self.request_stop("unowned_game")
                    self._set_stage("stopped")
                    return self.snapshot()

        # 2. Warm up OCR & initialize selected draft source (HSBox DOM or public HSReplay fallback)
        self.perceiver.warmup_async()
        if self.config.draft_source == "hsbox" and sys.platform == "win32":
            if isinstance(self.strategy, HsBoxArenaDraftStrategy):
                dom_client = self.strategy.dom_client
                target_mode = self.config.arena_mode

                def _warm_hsbox_heroes() -> None:
                    try:
                        dom_client.read_hero_stats(target_mode)
                    except Exception:
                        pass

                threading.Thread(
                    target=_warm_hsbox_heroes,
                    name="hs-arena-hsbox-hero-warm",
                    daemon=True,
                ).start()
            self._log(
                "SYS",
                "[竞技场] 选牌引擎已启用「网易炉石盒子 DOM」（端口 9222 实时读取选卡指南/精确卡ID/评分/弃牌推荐）。",
            )
        else:
            snap_hsr = self.feed.snapshot(allow_network=False)
            snap_fs = (
                self.firestone_feed.snapshot(arena_mode=self.config.arena_mode, allow_network=False)
                if self.firestone_feed is not None
                else None
            )
            ready_parts: list[str] = []
            if snap_fs is not None and snap_fs.has_usable_stats:
                ready_parts.append(f"Firestone({len(snap_fs.pool_card_ids)}卡/{snap_fs.data_window_label or '缓存'})")
            if snap_hsr is not None and snap_hsr.pool_card_ids:
                ready_parts.append(
                    f"HSReplay({len(snap_hsr.pool_card_ids)}卡/{len(snap_hsr.legendary_packages)}包)"
                )
            if not ready_parts:
                err_txt = self.feed.last_error or (self.firestone_feed.last_error if self.firestone_feed else "") or "离线"
                self._log(
                    "WARN",
                    f"[竞技场] 公开胜率接口暂不可达（{err_txt}），已自动降级为本地 cards.json 身材关键词启发式选牌。",
                )
            else:
                card_cnt = max(
                    len(snap_fs.pool_card_ids) if snap_fs else 0,
                    len(snap_hsr.pool_card_ids) if snap_hsr else 0,
                )
                pkg_cnt = len(snap_hsr.legendary_packages) if snap_hsr else 0
                self._log(
                    "SYS",
                    f"[竞技场] 公开竞技场胜率库已就绪：{card_cnt} 张当期卡牌、{pkg_cnt} 组传说组合包（{' + '.join(ready_parts)}）。",
                )

        hero_pending = False
        run_entered = False
        awaiting_manual_entry = False
        pending_nav_action = ""
        ticket_flow_state = ""
        get_more_clicked = False
        entry_ticket_clicked = False
        confirm_ticket_clicked = False
        toast_dismiss_clicked = False
        shop_closed_after_purchase = False
        gold_buy_commits = 0
        ticket_step_clicks = 0
        ticket_blocked_streak = 0
        ticket_click_fail_streak = 0
        max_gold_buys = 2 if self.config.arena_mode == "underground" else 1
        redraft_cuts_done = 0
        redraft_stall_streak = 0
        last_redraft_sig: Optional[tuple[str, ...]] = None
        ocr_cold_notice_logged = False
        try:
            if resuming_arena_match is not None and not self._stop_event.is_set():
                self.log_tracker.sync()
                gtype = str(resuming_arena_match.get("game_type") or "GT_ARENA")
                self._log("SYS", f"[竞技场] 检测到进行中的竞技场对局（{gtype}），直接续接当前对战…")
                if not self._prepare_resume_arena_match(resuming_arena_match):
                    self._log("WARN", "[竞技场] 无法同步当前进行中的竞技场日志状态，已安全停止。")
                    self.request_stop("unowned_game")
                    return self.snapshot()
                run_entered = True
                if self._capture_fn is None and not self.stop_requested:
                    try:
                        from ..viewport.get_screen import focus_hearthstone_if_present

                        self._startup_focus_attempted = True
                        focus_hearthstone_if_present()
                    except Exception:
                        pass
                won = self._run_active_arena_match()
                if self.stop_requested:
                    return self.snapshot()
                self._log(
                    "SYS",
                    f"[竞技场] 续接的第 {self._matches_played} 局对局结束（{'胜利' if won else '失利' if won is False else '已结算'}）",
                )
                if self.stop_after_game:
                    self._stopped_reason = "stop_after_game"
                    self._log("SYS", "[竞技场] 续接对局已结束，已按「本局后停止」优雅停止。")
                    return self.snapshot()
                post_box_err = self._box_unavailable_reason(before_queue=True)
                if post_box_err:
                    self._log("ERROR", f"[竞技场][盒子熔断] {post_box_err} 已禁止开下一把并停止当前实测。")
                    self._stopped_reason = "box_unavailable"
                    return self.snapshot()
                self._log("SYS", "[竞技场] 准备继续下一局竞技场对战…")

            while not self._stop_event.is_set():
                self.log_tracker.sync()

                if not self._ensure_hearthstone_window():
                    self._clear_draft_overlay()
                    self._reset_stability()
                    if not self._sleep(1.5):
                        break
                    continue

                frame, _mapping = self._capture()
                if frame is None:
                    self._clear_draft_overlay()
                    self._reset_stability()
                    if not self._sleep(1.0):
                        break
                    continue

                log_snap = self.log_tracker.snapshot()
                eff_hero_class = log_snap["hero_class"] or self._optimistic_hero_class
                fast_perc = self._try_hsbox_dom_card_pick_fast_path(
                    frame,
                    log_snap,
                    hero_pending=hero_pending,
                    awaiting_manual_entry=awaiting_manual_entry,
                )
                if fast_perc is not None:
                    perc = fast_perc
                else:
                    skip_repair = (
                        isinstance(self.strategy, HsBoxArenaDraftStrategy)
                        and self.config.draft_source == "hsbox"
                    )
                    loop_inspect_kw: dict[str, Any] = {
                        "target_mode": self.config.arena_mode,
                        "hero_class": eff_hero_class,
                        "drafted_count": log_snap["drafted_count"],
                        "draft_mode_log": log_snap["draft_mode"],
                        "pool_ids": self._current_pool_ids(),
                        "package_lookup": self._lookup_package_ids,
                        "ticket_flow_state": ticket_flow_state,
                    }
                    if skip_repair:
                        loop_inspect_kw["skip_card_repair"] = True
                    is_ocr_ready_fn = getattr(self.perceiver, "is_ocr_ready", None)
                    if (
                        not ocr_cold_notice_logged
                        and callable(is_ocr_ready_fn)
                        and not is_ocr_ready_fn()
                    ):
                        ocr_cold_notice_logged = True
                        self._set_stage(
                            "loading_ocr",
                            "首次启动正在加载本地 OCR 引擎（约需 20~60s，后续热态秒开）…",
                        )
                        self._log(
                            "SYS",
                            "[竞技场] 首次启动正在加载本地 OCR 引擎（约需 20~60s，完成后自动继续；同进程后续启动无需等待）…",
                        )
                    perc = self._inspect(frame, **loop_inspect_kw)
                    perc = self._reconcile_hsbox_dom_offer(perc, log_snap)

                if perc.extra and perc.extra.get("detected_hero_class") and not eff_hero_class:
                    with self._lock:
                        self._optimistic_hero_class = str(perc.extra["detected_hero_class"])
                    eff_hero_class = self._optimistic_hero_class

                # Confirm previous navigation click once the screen/log visibly advances.
                if pending_nav_action == "splash_start" and perc.screen != "loading":
                    self._log("INFO", "[操作确认][竞技场] 已通过启动画面")
                    pending_nav_action = ""
                elif pending_nav_action == "main_menu" and (
                    perc.screen not in ("main_menu", "loading", "unknown")
                    or (
                        perc.screen == "unknown"
                        and log_snap["draft_mode"]
                        in (
                            "NO_ACTIVE_DRAFT",
                            "DRAFTING",
                            "ACTIVE_DRAFT_DECK",
                            "REDRAFTING",
                            "EDITING_DECK",
                            "IN_REWARDS",
                        )
                    )
                ):
                    self._log("INFO", "[操作确认][竞技场] 已进入竞技场界面")
                    pending_nav_action = ""
                elif pending_nav_action == "mode_select" and perc.screen not in ("mode_select", "unknown"):
                    self._log("INFO", f"[操作确认][竞技场] 已切换到「{mode_zh}」")
                    pending_nav_action = ""
                elif pending_nav_action == "resume_draft" and perc.screen in (
                    "hero_pick",
                    "legendary_pick",
                    "card_pick",
                    "redraft_cut",
                    "ready_up",
                ):
                    self._log("INFO", "[操作确认][竞技场] 已恢复进行中的竞技场选牌界面")
                    pending_nav_action = ""

                if (
                    not awaiting_manual_entry
                    and (
                        (
                            perc.screen == "ticket_entry"
                            and str((perc.extra or {}).get("ticket_action") or "") != "active_run_guard"
                            and log_snap["draft_mode"]
                            not in ("DRAFTING", "REDRAFTING", "EDITING_DECK", "ACTIVE_DRAFT_DECK")
                        )
                        or (
                            perc.screen == "unknown"
                            and log_snap["draft_mode"] == "NO_ACTIVE_DRAFT"
                            and not run_entered
                            and self._stage in ("main_menu", "mode_select")
                        )
                    )
                    and (
                        self.config.advising_only
                        or (not self.config.auto_new_ticket and not self.config.auto_buy_ticket_gold)
                    )
                ):
                    awaiting_manual_entry = True
                    self._clear_draft_overlay()
                    self._reset_stability()
                    self._set_stage("awaiting_manual_entry", "已进入竞技场，请在炉石手动入场，出现选牌后会自动继续。")
                    self._log("SYS", "[竞技场] 等待手动入场。确认进入选牌画面后自动继续，Ctrl+Q 可停止等待。")

                if awaiting_manual_entry:
                    if perc.draft_phase not in DRAFT_OVERLAY_PHASES or not perc.candidates:
                        self._reset_stability()
                        if not self._sleep(max(1.0, self.config.poll_interval_sec)):
                            break
                        continue

                    sig = (perc.draft_phase, tuple(c.card_id for c in perc.candidates))
                    if not self._confirm_candidate_stability(sig):
                        settle_dt = 0.50 if (perc.extra or {}).get("hsbox_fast_path") else 0.32
                        if not self._sleep(settle_dt):
                            break
                        continue
                    if not self.config.advising_only and has_unfinished_power_game(self.config.log_root):
                        self._log("WARN", "[竞技场] 检测到已有对局，已停止等待手动入场。")
                        self.request_stop("unowned_game")
                        break
                    awaiting_manual_entry = False
                    self._log("SYS", "[竞技场] 已进入选牌画面，继续选牌。")

                if perc.draft_phase in DRAFT_OVERLAY_PHASES or perc.draft_phase == "REDRAFT_CUT":
                    self._note_draft_phase(perc.draft_phase)
                    if not perc.candidates:
                        self._clear_draft_overlay(keep_sidebar=True)
                else:
                    self._clear_draft_overlay(keep_sidebar=perc.screen == "unknown")

                if self.config.advising_only:
                    self._set_stage("advising", perc.note or "等待竞技场选英雄 / 选牌画面…")
                    if perc.screen in ("hero_pick", "legendary_pick", "card_pick", "redraft_cut") and perc.candidates:
                        phase = perc.draft_phase or "CARD_PICK"
                        self._evaluate_candidates(phase, perc.candidates, log_snap, extra=perc.extra)
                    if not self._sleep(self.config.poll_interval_sec):
                        break
                    continue

                # A hero/legendary-package confirmation is valid only immediately after our own click.
                if perc.screen not in ("hero_confirm", "unknown"):
                    hero_pending = False
                if perc.screen in ("hero_pick", "hero_confirm", "legendary_pick", "card_pick", "redraft_cut", "ready_up"):
                    run_entered = True
                if (perc.screen == "unknown" and self._capture_fn is None
                        and any("重新连接" in t for t in perc.raw_lines)):
                    from . import battle_entry

                    reconnect = battle_entry.detect_offline_reconnect_point(frame)
                    if reconnect is not None:
                        self._click(*reconnect)
                        self._sleep(3.0)
                        continue

                # ---------------- Active Automation Dispatch ----------------
                if perc.screen == "loading":
                    self._reset_stability()
                    self._set_stage("launching_hs", perc.note or "炉石正在启动加载，等待进入主界面…")
                    if perc.action_point is not None:
                        pt = perc.action_point
                        if self._click_fn is None:
                            try:
                                from ..viewport.get_screen import focus_hearthstone_if_present
                                focus_hearthstone_if_present()
                            except Exception:
                                pass
                        self._log("INFO", f"[执行][竞技场] 启动画面点击「点击开始」({pt[0]}, {pt[1]})")
                        if self._click(pt[0], pt[1]):
                            pending_nav_action = "splash_start"
                        if not self._sleep(2.2):
                            break
                        continue
                    if not self._sleep(max(1.0, self.config.poll_interval_sec)):
                        break
                    continue

                if perc.screen == "main_menu":
                    self._reset_stability()
                    self._set_stage("main_menu", perc.note)
                    pt = perc.action_point or (960, 482)
                    self._log("INFO", f"[执行][竞技场] 主菜单点击「竞技模式」({pt[0]}, {pt[1]})")
                    if self._click(pt[0], pt[1]):
                        pending_nav_action = "main_menu"
                    if not self._sleep(2.2):
                        break
                    continue

                if perc.screen == "mode_select":
                    self._reset_stability()
                    self._set_stage("mode_select", perc.note)
                    pt = perc.action_point or (1180, 520)
                    self._log("INFO", f"[执行][竞技场] 选择「{mode_zh}」({pt[0]}, {pt[1]})")
                    if self._click(pt[0], pt[1]):
                        ticket_flow_state = "mode_selected"
                        pending_nav_action = "mode_select"
                    if not self._sleep(1.6):
                        break
                    continue

                if perc.screen == "resume_draft":
                    self._clear_confirmed_pick_guard()
                    self._reset_stability()
                    ticket_blocked_streak = 0
                    ticket_click_fail_streak = 0
                    self._set_stage("resume_draft", perc.note or "检测到进行中的竞技场选牌，点击「继续」恢复…")
                    pt = perc.action_point or (1482, 828)
                    self._log("INFO", f"[执行][竞技场] 检测到进行中的竞技场轮次，点击「继续」恢复选牌 ({pt[0]}, {pt[1]})")
                    if self._click(pt[0], pt[1]):
                        pending_nav_action = "resume_draft"
                    if not self._sleep(1.8):
                        break
                    continue

                if perc.screen != "ticket_entry":
                    ticket_blocked_streak = 0
                    ticket_click_fail_streak = 0

                if perc.screen == "ticket_entry":
                    self._reset_stability()
                    self._set_stage("ticket_entry", perc.note)
                    ticket_act = str((perc.extra or {}).get("ticket_action") or "blocked")
                    gold_cost = (perc.extra or {}).get("gold_cost")

                    def _pause_for_manual_entry(note: str, warn_log: str) -> bool:
                        nonlocal awaiting_manual_entry
                        awaiting_manual_entry = True
                        self._clear_draft_overlay()
                        self._reset_stability()
                        self._set_stage("awaiting_manual_entry", note)
                        self._log("WARN", warn_log)
                        return self._sleep(max(1.0, self.config.poll_interval_sec))

                    # Hard anti-duplicate-purchase invariant: NEVER spend Gold or Tavern Tickets
                    # when Arena.log or lobby landmarks prove an unfinished run is already active!
                    if ticket_act == "active_run_guard" or log_snap["draft_mode"] in (
                        "DRAFTING",
                        "REDRAFTING",
                        "EDITING_DECK",
                        "ACTIVE_DRAFT_DECK",
                    ):
                        if ticket_blocked_streak < 4:
                            ticket_blocked_streak += 1
                            self._set_stage(
                                "resume_draft",
                                "检测到已有进行中的竞技场轮次，等待「继续」按钮或选牌画面就绪（已禁止购票）…",
                            )
                            if not self._sleep(0.85):
                                break
                            continue
                        if not _pause_for_manual_entry(
                            "检测到当前已有进行中的竞技场轮次，已禁止购票/入场，请在炉石点击「继续」进入选牌后自动继续。",
                            f"[竞技场][防重复购票保护] 检测到进行中的竞技场轮次（{log_snap['draft_mode'] or '已入场'}），已拦截购票/入场，转为等待进入选牌画面。",
                        ):
                            break
                        continue

                    if ticket_act == "insufficient_gold":
                        if not _pause_for_manual_entry(
                            "账号金币不足，请手动处理入场（绝不点符文石），进选牌后自动继续。",
                            "[竞技场] 检测到账号金币不足，无法使用金币购买旅店通票（绝不使用符文石），已转为等待手动入场。",
                        ):
                            break
                        continue

                    if ticket_act in ("open_gold_shop", "zero_tickets", "buy_gold_select", "buy_gold_confirm") and not self.config.auto_buy_ticket_gold:
                        if ticket_act in ("open_gold_shop", "zero_tickets"):
                            note_msg = "当前 0 张通票，请手动购票入场（或开启金币兑换通票），进选牌后继续评测。"
                            warn_msg = "[竞技场] 当前账号 0 张旅店通票，且未开启「使用金币兑换通票」，已转为等待手动入场。"
                        else:
                            note_msg = "未开启金币购票开关，请手动完成购票入场，进选牌后继续评测。"
                            warn_msg = "[竞技场] 检测到金币购票弹窗，但未开启「使用金币兑换通票」，已转为等待手动入场。"
                        if not _pause_for_manual_entry(note_msg, warn_msg):
                            break
                        continue

                    if ticket_act in ("enter_ticket", "confirm_ticket") and not self.config.auto_new_ticket:
                        if not _pause_for_manual_entry(
                            "未开启通票入场开关，请手动点击入场，进选牌后继续评测。",
                            "[竞技场] 检测到旅店通票入场按钮，但未开启「使用旅店通票入场」，已转为等待手动入场。",
                        ):
                            break
                        continue

                    if (
                        not run_entered
                        and ticket_step_clicks < 10
                        and not perc.action_point
                        and ticket_act == "blocked"
                        and ticket_blocked_streak < 3
                    ):
                        ticket_blocked_streak += 1
                        self._set_stage("ticket_entry", "等待竞技场入场界面稳定…")
                        if not self._sleep(0.75):
                            break
                        continue

                    if run_entered or ticket_step_clicks >= 10 or not perc.action_point:
                        raw_preview = " / ".join(t.strip() for t in perc.raw_lines[:16] if t.strip())
                        preview_note = f"（状态：{ticket_act}，画面文本：{raw_preview}）" if raw_preview else f"（状态：{ticket_act}）"
                        if not _pause_for_manual_entry(
                            "未确认安全购票按钮，请手动完成入场，进选牌后自动继续。",
                            f"[竞技场] 未能确认安全的旅店通票或金币购票按钮{preview_note}，为防误触符文石或重复扣费已转为等待手动入场。",
                        ):
                            break
                        continue

                    ticket_blocked_streak = 0
                    pt = perc.action_point

                    def _click_ticket_or_retry(target_pt: tuple[int, int]) -> str:
                        """Return 'ok', 'retry', or 'stop' (after pausing or cancellation)."""
                        nonlocal ticket_click_fail_streak
                        if self._click(target_pt[0], target_pt[1]):
                            ticket_click_fail_streak = 0
                            return "ok"
                        if self.stop_requested:
                            return "stop"
                        ticket_click_fail_streak += 1
                        diag = ""
                        if self._click_fn is None:
                            try:
                                import sys as _sys
                                from ..viewport.get_screen import get_HS_hwnd
                                from ..viewport.display_mapping import display_mapping as _dm
                                from . import click_driver as _cd

                                _hwnd = get_HS_hwnd()
                                _m = _dm(_hwnd) if _hwnd else None
                                _sx, _sy = _cd._to_screen(target_pt[0], target_pt[1], _m) if _m else target_pt
                                _fm = _cd.is_allowed_hearthstone_foreground(_hwnd) if _hwnd else False
                                _pt_ok = _cd.point_targets_hearthstone(_sx, _sy, _hwnd) if _hwnd else False
                                _top = ""
                                if _sys.platform == "darwin":
                                    import Quartz  # type: ignore[import-not-found]

                                    for _info in (
                                        Quartz.CGWindowListCopyWindowInfo(
                                            Quartz.kCGWindowListOptionOnScreenOnly
                                            | Quartz.kCGWindowListExcludeDesktopElements,
                                            Quartz.kCGNullWindowID,
                                        )
                                        or []
                                    ):
                                        if (
                                            int(_info.get("kCGWindowLayer", 0)) != 0
                                            or float(_info.get("kCGWindowAlpha", 1.0)) <= 0.01
                                        ):
                                            continue
                                        _b = _info.get("kCGWindowBounds") or {}
                                        _x, _y = float(_b.get("X", 0)), float(_b.get("Y", 0))
                                        _bw, _bh = float(_b.get("Width", 0)), float(_b.get("Height", 0))
                                        if _bw >= 20 and _bh >= 20 and _x <= _sx <= _x + _bw and _y <= _sy <= _y + _bh:
                                            _top = f"{_info.get('kCGWindowOwnerName')}[id={_info.get('kCGWindowNumber')},pid={_info.get('kCGWindowOwnerPID')}]"
                                            break
                                diag = f"（hwnd={_hwnd}, screen=({_sx},{_sy}), fg={_fm}, hit={_pt_ok}, top={_top or 'none'}）"
                            except Exception as _exc:
                                diag = f"（diag_err={_exc}）"
                        if self._click_fn is None and ticket_click_fail_streak < 3:
                            self._log(
                                "WARN",
                                f"[竞技场] 点击未命中炉石前台窗口（第 {ticket_click_fail_streak}/3 次）{diag}，正在重新聚焦炉石后重试…",
                            )
                            try:
                                from ..viewport.get_screen import focus_hearthstone_if_present

                                focus_hearthstone_if_present()
                            except Exception:
                                pass
                            return "retry" if self._sleep(0.85) else "stop"
                        if not _pause_for_manual_entry(
                            "无法将鼠标落到炉石前台窗口，请切到炉石手动入场，进选牌后自动继续。",
                            "[竞技场] 连续多次未能将点击送达炉石前台窗口（可能被其他窗口遮挡或处于跨桌面切换中），已转为等待手动入场。",
                        ):
                            return "stop"
                        return "retry"

                    if ticket_act == "open_gold_shop":
                        if get_more_clicked:
                            if not _pause_for_manual_entry(
                                "点击「获取更多」后未弹出金币购票，请手动入场，进选牌后自动继续。",
                                "[竞技场] 点击「获取更多」后未弹出金币购票界面，已转为等待手动入场。",
                            ):
                                break
                            continue
                        self._log("INFO", f"[执行][竞技场] 0张通票，点击「获取更多」打开金币购票弹窗 ({pt[0]}, {pt[1]})")
                        res_click = _click_ticket_or_retry(pt)
                        if res_click == "stop":
                            break
                        if res_click == "retry":
                            continue
                        get_more_clicked = True
                        ticket_flow_state = "get_more_clicked"
                    elif ticket_act == "select_mode":
                        if ticket_flow_state != "":
                            if not _pause_for_manual_entry(
                                "请手动确认竞技场模式并入场，进选牌后自动继续。",
                                "[竞技场] 切换竞技场模式后界面未推进，已转为等待手动入场。",
                            ):
                                break
                            continue
                        self._log("INFO", f"[执行][竞技场] 入场前切换至「{mode_zh}」({pt[0]}, {pt[1]})")
                        res_click = _click_ticket_or_retry(pt)
                        if res_click == "stop":
                            break
                        if res_click == "retry":
                            continue
                        ticket_flow_state = "mode_selected"
                    elif ticket_act == "enter_ticket":
                        if entry_ticket_clicked:
                            raw_preview = " / ".join(t.strip() for t in perc.raw_lines[:14] if t.strip())
                            preview_note = f"（画面文本：{raw_preview}）" if raw_preview else ""
                            if not _pause_for_manual_entry(
                                "点击入场后未推进，请手动确认入场，进选牌后自动继续。",
                                f"[竞技场] 点击通票入场后画面未推进{preview_note}，为防重复点击已转为等待手动入场。",
                            ):
                                break
                            continue
                        self._log("INFO", f"[执行][竞技场] 点击入场 / 使用旅店通票 ({pt[0]}, {pt[1]})")
                        res_click = _click_ticket_or_retry(pt)
                        if res_click == "stop":
                            break
                        if res_click == "retry":
                            continue
                        entry_ticket_clicked = True
                        ticket_flow_state = "entry_clicked"
                    elif ticket_act == "confirm_ticket":
                        if confirm_ticket_clicked:
                            if not _pause_for_manual_entry(
                                "请手动确认通票入场，进选牌后自动继续。",
                                "[竞技场] 确认通票入场后画面未推进，已转为等待手动入场。",
                            ):
                                break
                            continue
                        self._log("INFO", f"[执行][竞技场] 确认消耗旅店通票入场 ({pt[0]}, {pt[1]})")
                        res_click = _click_ticket_or_retry(pt)
                        if res_click == "stop":
                            break
                        if res_click == "retry":
                            continue
                        confirm_ticket_clicked = True
                    elif ticket_act == "buy_gold_select":
                        if ticket_flow_state == "gold_selected":
                            if not _pause_for_manual_entry(
                                "金币购票未推进（可能金币不足），请手动入场，进选牌后自动继续。",
                                "[竞技场] 点击金币购买旅店通票后弹窗未推进（可能账号金币不足），已转为等待手动入场。",
                            ):
                                break
                            continue
                        if gold_buy_commits >= max_gold_buys:
                            if not _pause_for_manual_entry(
                                "本轮金币购票次数已达上限，请手动入场，进选牌后自动继续。",
                                "[竞技场] 本轮金币购票次数已达上限，已转为等待手动入场。",
                            ):
                                break
                            continue
                        self._log(
                            "INFO",
                            f"[执行][竞技场] 使用 {gold_cost or 150} 金币兑换旅店通票 ({pt[0]}, {pt[1]})",
                        )
                        res_click = _click_ticket_or_retry(pt)
                        if res_click == "stop":
                            break
                        if res_click == "retry":
                            continue
                        ticket_flow_state = "gold_selected"
                        entry_ticket_clicked = False
                        gold_buy_commits += 1
                    elif ticket_act == "buy_gold_confirm":
                        if ticket_flow_state != "gold_selected":
                            if not _pause_for_manual_entry(
                                "请手动确认金币购票入场，进选牌后自动继续。",
                                "[竞技场] 未匹配金币购票前置状态，已转为等待手动入场。",
                            ):
                                break
                            continue
                        self._log(
                            "INFO",
                            f"[执行][竞技场] 确认使用 {gold_cost or 150} 金币购买旅店通票 ({pt[0]}, {pt[1]})",
                        )
                        res_click = _click_ticket_or_retry(pt)
                        if res_click == "stop":
                            break
                        if res_click == "retry":
                            continue
                        ticket_flow_state = "gold_purchased"
                        entry_ticket_clicked = False
                        toast_dismiss_clicked = False
                    elif ticket_act == "dismiss_ticket_toast":
                        if toast_dismiss_clicked:
                            if not _pause_for_manual_entry(
                                "已点击领取通票但界面未推进，请手动确认入场，进选牌后自动继续。",
                                "[竞技场] 确认领取已购通票后界面未推进，已转为等待手动入场。",
                            ):
                                break
                            continue
                        self._log("INFO", f"[执行][竞技场] 确认领取已购旅店通票 ({pt[0]}, {pt[1]})")
                        res_click = _click_ticket_or_retry(pt)
                        if res_click == "stop":
                            break
                        if res_click == "retry":
                            continue
                        toast_dismiss_clicked = True
                        ticket_flow_state = "gold_purchased"
                        gold_buy_commits = max(gold_buy_commits, max_gold_buys)
                        entry_ticket_clicked = False
                    elif ticket_act == "close_gold_shop":
                        if shop_closed_after_purchase:
                            if not _pause_for_manual_entry(
                                "已购票但商店弹窗未关闭，请手动关闭后入场，进选牌后自动继续。",
                                "[竞技场] 尝试关闭已购票商店弹窗后界面未变化，已转为等待手动入场。",
                            ):
                                break
                            continue
                        self._log("INFO", f"[执行][竞技场] 已购票完成，点击空白处关闭商店弹窗 ({pt[0]}, {pt[1]})")
                        res_click = _click_ticket_or_retry(pt)
                        if res_click == "stop":
                            break
                        if res_click == "retry":
                            continue
                        shop_closed_after_purchase = True
                        entry_ticket_clicked = False
                    else:
                        if not _pause_for_manual_entry(
                            "请手动完成竞技场入场，进选牌后自动继续。",
                            f"[竞技场] 未处理的入场状态（{ticket_act}），已转为等待手动入场。",
                        ):
                            break
                        continue

                    ticket_step_clicks += 1
                    if not self._sleep(1.8):
                        break
                    continue

                if perc.screen == "hero_confirm":
                    self._clear_confirmed_pick_guard()
                    if not hero_pending:
                        if (perc.extra or {}).get("is_preview_modal"):
                            # Resumed after Ctrl+Q while Hearthstone is still on a blurred hero/legendary preview:
                            # click neutral backdrop to return to the 3 options so we re-score and pick cleanly.
                            self._set_stage("hero_confirm", "检测到断点恢复时的确认弹窗，返回三选一重新评分…")
                            self._log("INFO", "[执行][竞技场] 断点恢复：关闭预览弹窗返回三选一重新评分 (220, 220)")
                            self._click(220, 220)
                            if not self._sleep(1.0):
                                break
                            continue
                        self._stopped_reason = "unexpected_hero_confirmation"
                        break
                    hero_pending = False
                    self._reset_stability()
                    self._set_stage("hero_confirm", perc.note)
                    pt = perc.action_point or HERO_CONFIRM_DEFAULT_POINT
                    confirm_label = "传说组合包" if perc.draft_phase == "LEGENDARY_PACKAGE_PICK" else "所选英雄"
                    self._log("INFO", f"[执行][竞技场] 点击确认{confirm_label} ({pt[0]}, {pt[1]})")
                    self._click(pt[0], pt[1])
                    if not self._sleep(1.4):
                        break
                    continue

                if perc.screen in ("hero_pick", "legendary_pick", "card_pick") and perc.candidates:
                    with self._lock:
                        self._transient_unknown_misses = 0
                    phase = perc.draft_phase or ("HERO_PICK" if perc.screen == "hero_pick" else "CARD_PICK")
                    stage_key = "redraft_pick" if phase == "REDRAFT_PICK" else perc.screen

                    # If Arena.log already confirmed the previous pick but Hearthstone's server is still
                    # displaying the old 3 cards while fetching the next offer, wait cleanly without
                    # re-scoring, flashing stale overlay scores, or re-clicking the already-picked card.
                    if phase in ("CARD_PICK", "REDRAFT_PICK") and self._matches_confirmed_pick_guard(
                        phase, perc.candidates
                    ):
                        self._note_draft_phase(phase)
                        self._clear_draft_overlay(keep_sidebar=True)
                        self._reset_stability()
                        self._set_stage(stage_key, "已确认上一次选牌，等待炉石切换下一组候选卡…")
                        if not self._sleep(0.35):
                            break
                        continue
                    self._clear_confirmed_pick_guard()

                    self._set_stage(stage_key, perc.note)
                    sig = (phase, tuple(c.card_id for c in perc.candidates))
                    # Confirm multi-frame candidate stability BEFORE scoring & publishing overlay plaques
                    # so mid-animation / single-frame OCR jitter never flashes a wrong score then jumps 1s later.
                    if not self._confirm_candidate_stability(sig):
                        self._note_draft_phase(phase)
                        settle_dt = 0.45 if (perc.extra or {}).get("hsbox_fast_path") else 0.28
                        if not self._sleep(settle_dt):
                            break
                        continue

                    eval_extra = dict(perc.extra or {})
                    if (
                        perc.screen == "legendary_pick"
                        and self._active_dom_client() is not None
                        and not eval_extra.get("audit_hsbox_pick_rates")
                    ):
                        try:
                            pr_audit = self._extract_pick_rates_fast(frame)
                            if pr_audit:
                                eval_extra["audit_hsbox_pick_rates"] = pr_audit
                        except Exception:
                            pass
                    decision = self._evaluate_candidates(phase, perc.candidates, log_snap, extra=eval_extra)

                    # Ensure newly refreshed stable draft plaques remain visibly displayed on the overlay
                    # before the automatic pick click fires (prevents clicking before HUD paints).
                    dwell_sec = (
                        max(0.0, float(self.config.min_overlay_dwell_sec))
                        if self.config.min_overlay_dwell_sec is not None
                        else (0.75 if self._click_fn is None else 0.0)
                    )
                    if dwell_sec > 0.0:
                        with self._lock:
                            seen_mono = (
                                self._decision_first_seen_mono
                                if self._decision_first_seen_sig == sig
                                else 0.0
                            )
                        if seen_mono > 0.0:
                            rem_dwell = dwell_sec - (time.monotonic() - seen_mono)
                            if rem_dwell > 0.02 and not self._sleep(rem_dwell):
                                break

                    self._reset_stability()
                    chosen_cand = next(
                        (c for c in perc.candidates if c.slot == decision.chosen_slot),
                        perc.candidates[0],
                    )
                    click_pt = chosen_cand.click_point or SLOT_DEFAULT_POINTS[min(2, max(0, chosen_cand.slot))]
                    prev_seq = log_snap["pick_seq"]
                    self._log(
                        "INFO",
                        f"[执行][竞技场] 点击第 {chosen_cand.slot + 1} 号位「{chosen_cand.name_zh}」({click_pt[0]}, {click_pt[1]})",
                    )
                    if not self._click(*click_pt):
                        self._stopped_reason = "pick_click_failed"
                        break
                    hero_pending = perc.screen in ("hero_pick", "legendary_pick")
                    with self._lock:
                        self._picks_made += 1

                    if perc.screen in ("hero_pick", "legendary_pick"):
                        # Hero pick and Legendary Package pick pop up a Confirm ("选择") button
                        if not self._sleep(0.75):
                            break
                        self._wait_for_pick_advance(
                            prev_pick_seq=prev_seq,
                            prev_sig=sig,
                            chosen_cand=chosen_cand,
                            is_hero=(perc.screen == "hero_pick"),
                            is_confirm_step=True,
                            prev_candidates=perc.candidates,
                        )
                    else:
                        self._wait_for_pick_advance(
                            prev_pick_seq=prev_seq,
                            prev_sig=sig,
                            chosen_cand=chosen_cand,
                            is_hero=False,
                            prev_candidates=perc.candidates,
                        )
                    continue

                if perc.screen == "redraft_cut":
                    self._reset_stability()
                    self._set_stage("redraft_cut", perc.note)
                    joined_raw = " ".join("".join(str(t).split()) for t in perc.raw_lines)
                    reached_30 = "30/30" in joined_raw or redraft_cuts_done >= 5
                    cur_cut_sig = tuple(c.card_id for c in perc.candidates)
                    if last_redraft_sig == cur_cut_sig:
                        redraft_stall_streak += 1
                    else:
                        redraft_stall_streak = 0
                        last_redraft_sig = cur_cut_sig

                    if redraft_stall_streak >= 3:
                        self._stopped_reason = "redraft_cut_manual_needed"
                        self._log(
                            "WARN",
                            "[竞技场] 战败编辑套牌（35剔5）连续点击后未检测到牌表变化，为防误操作已安全暂停，请手动确认调整至 30/30 后继续。",
                        )
                        break

                    if not reached_30 and perc.candidates:
                        rem_cuts = max(0, 5 - redraft_cuts_done) if redraft_cuts_done > 0 else None
                        decision = self._evaluate_candidates(
                            "REDRAFT_CUT",
                            perc.candidates,
                            log_snap,
                            redraft_cuts_remaining=rem_cuts,
                        )
                        cut_cand = (
                            next((c for c in perc.candidates if c.slot == decision.chosen_slot), None)
                            if decision.chosen_slot >= 0
                            else None
                        )
                        if cut_cand is None:
                            self._stopped_reason = "redraft_cut_manual_needed"
                            self._log(
                                "WARN",
                                f"[竞技场] 战败编辑套牌（35剔5）：目标剔除卡「{decision.chosen_name_zh or '未命中'}」当前不在可见列表中，已安全暂停防止误点。",
                            )
                            break
                        if cut_cand.click_point:
                            self._log(
                                "INFO",
                                f"[执行][竞技场] 战败编辑套牌（已剔 {redraft_cuts_done}/5）：尝试移除「{cut_cand.name_zh}」({cut_cand.click_point[0]}, {cut_cand.click_point[1]})",
                            )
                            if not self._click(cut_cand.click_point[0], cut_cand.click_point[1]):
                                self._stopped_reason = "redraft_cut_click_failed"
                                break
                            redraft_cuts_done += 1
                            if not self._sleep(0.9):
                                break
                            continue

                    if reached_30 and perc.action_point:
                        self._log("INFO", f"[执行][竞技场] 点击完成战败套牌编辑 ({perc.action_point[0]}, {perc.action_point[1]})")
                        if self._click(perc.action_point[0], perc.action_point[1]):
                            redraft_cuts_done = 0
                            last_redraft_sig = None
                        if not self._sleep(1.5):
                            break
                        continue

                    self._stopped_reason = "redraft_cut_manual_needed"
                    self._log(
                        "WARN",
                        "[竞技场] 战败编辑套牌页暂未确认 30/30 完成状态，已安全暂停，请手动完成套牌编辑后继续。",
                    )
                    break

                if perc.screen == "post_game":
                    self._reset_stability()
                    self._set_stage("post_game", perc.note or "对局结算中，点击继续返回竞技场…")
                    pt = perc.action_point or (960, 650)
                    self._log("INFO", f"[执行][竞技场] 对局结算点击继续返回竞技场 ({pt[0]}, {pt[1]})")
                    self._click(pt[0], pt[1])
                    if not self._sleep(1.4):
                        break
                    continue

                if perc.screen == "ready_up":
                    self._clear_confirmed_pick_guard()
                    self._reset_stability()
                    self._set_stage("ready_up", perc.note)
                    if not self.config.auto_battle:
                        self._stopped_reason = "draft_completed"
                        self._log("SYS", "[竞技场] 30 张竞技场套牌已完成选牌，当前设置为「仅选牌实测」，已停在备战页。")
                        break
                    if self.stop_after_game and self._matches_played > 0:
                        self._stopped_reason = "stop_after_game"
                        self._log("SYS", "[竞技场] 已按「本局后停止」请求停在竞技场备战界面。")
                        break

                    pre_queue_box_err = self._box_unavailable_reason(before_queue=True)
                    if pre_queue_box_err:
                        self._log("ERROR", f"[竞技场][盒子熔断] {pre_queue_box_err} 已禁止点击「开始」开启下一把。")
                        self._stopped_reason = "box_unavailable"
                        break

                    next_match_no = self._matches_played + 1
                    self._log("INFO", f"[执行][竞技场] 点击「开始」进入第 {next_match_no} 局竞技场匹配 ({(perc.action_point or (1050, 885))[0]}, {(perc.action_point or (1050, 885))[1]})")
                    if not perc.action_point or not self._start_match(perc.action_point):
                        if not self.stop_requested:
                            self._stopped_reason = "match_unconfirmed"
                        break
                    won = self._run_active_arena_match()
                    if self.stop_requested:
                        break
                    self._log("SYS", f"[竞技场] 第 {self._matches_played} 局对局结束（{'胜利' if won else '失利' if won is False else '已结算'}）")
                    if self.stop_after_game:
                        self._stopped_reason = "stop_after_game"
                        self._log("SYS", "[竞技场] 本局对战已结束，已按「本局后停止」优雅停止。")
                        break
                    post_box_err = self._box_unavailable_reason(before_queue=True)
                    if post_box_err:
                        self._log("ERROR", f"[竞技场][盒子熔断] {post_box_err} 已停止本轮竞技场实测。")
                        self._stopped_reason = "box_unavailable"
                        break
                    self._log("SYS", "[竞技场] 准备继续下一局竞技场对战…")
                    continue

                if perc.screen == "rewards":
                    self._clear_confirmed_pick_guard()
                    self._reset_stability()
                    claimed = self._claim_arena_rewards(perc)
                    if self.stop_requested:
                        break
                    if not claimed:
                        self._log("WARN", "[竞技场] 奖励界面暂未确认完全退出，继续检测画面…")
                        if not self._sleep(1.2):
                            break
                        continue
                    self.log_tracker.reset()
                    run_entered = False
                    ticket_flow_state = ""
                    get_more_clicked = False
                    entry_ticket_clicked = False
                    confirm_ticket_clicked = False
                    toast_dismiss_clicked = False
                    shop_closed_after_purchase = False
                    gold_buy_commits = 0
                    ticket_step_clicks = 0
                    ticket_blocked_streak = 0
                    ticket_click_fail_streak = 0
                    with self._lock:
                        self._optimistic_hero_class = ""
                    if self.stop_after_game:
                        self._stopped_reason = "stop_after_game"
                        self._log("SYS", "[竞技场] 本轮竞技场奖励已结算，已按「本局后停止」停止。")
                        break
                    if not self.config.auto_new_ticket:
                        self._stopped_reason = "run_rewards_claimed"
                        self._log("SYS", "[竞技场] 本轮竞技场奖励已结算完毕，未开启连续入场，评测任务已停止。")
                        break
                    self._log(
                        "SYS",
                        f"[竞技场] 本轮奖励已领完，已开启连续入场，准备开启下一轮竞技场"
                        f"（无票金币兑换通票：{'开启' if self.config.auto_buy_ticket_gold else '关闭'}）…",
                    )
                    continue

                # Unknown / transition animation screen:
                # Tolerate 1 transient OCR miss during active draft picking so a single animation sparkle
                # frame does not repeatedly reset 1/2 -> 0/2 stability (still strictly requires 2 full matching frames).
                with self._lock:
                    keep_pending = (
                        self._pending_sig is not None
                        and self._transient_unknown_misses < 1
                        and self._stage in ("hero_pick", "legendary_pick", "card_pick", "redraft_pick")
                    )
                    if keep_pending:
                        self._transient_unknown_misses += 1
                if not keep_pending:
                    self._reset_stability()
                self._set_stage(
                    self._stage if self._stage not in ("initializing", "loading_ocr") else "launching_hs",
                    perc.note,
                )
                if not self._sleep(self.config.poll_interval_sec):
                    break
        finally:
            with self._lock:
                self._finished_at = time.time()
                if not self._stopped_reason:
                    self._stopped_reason = "stopped"
                self._stage = "stopped"

        return self.snapshot()
