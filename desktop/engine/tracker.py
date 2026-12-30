# -*- coding: utf-8 -*-
"""Independent pure-log Hearthstone Deck Tracker background service & RPC endpoints.

Design invariants:
1. 100% passive log tailing (`Power.log` + `Decks.log` + `Arena.log`), ZERO memory reading
   and ZERO input injection or HearthPilot model loading.
2. Completely independent lifecycle from AI evaluation / Arena automation: users can keep
   the pure-log deck tracker running anytime while playing manually or alongside AI eval.
3. Bounded RAM & FD hygiene: tails incrementally from the latest `CREATE_GAME` offset using
   short-lived file reads (`with open(...)`), never holding open handles across polls.
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Optional

from hpc_operator.perception import config as cfg_mod
from hpc_operator.perception import log_op
from hpc_operator.perception.arena_log import ArenaLogTracker
from hpc_operator.perception.card_catalog import default_catalog
from hpc_operator.perception.log_state import LogState, update_state
from hpc_operator.perception.power_log import find_last_create_game_offset, find_latest_power_log
from hpc_operator.perception.tracker import (
    DeckTrackerEngine,
    TrackerStatsStore,
    fetch_arena_high_win_runs,
    fetch_standard_meta_decks,
)
from hpc_strategies.arena import (
    advise_deck_mulligan,
    default_arena_stats_feed,
    default_firestone_arena_feed,
    predict_arena_next_turn_threats,
    score_ingame_discover,
)

from . import samples, state, system

DEFAULT_TRACKER_CONFIG: dict[str, Any] = {
    "enabled": False,
    "show_player_deck": True,
    "show_opponent_deck": True,
    "show_opponent_hand": True,
    "show_secrets": True,
    "show_counters": True,
    "show_graveyard": True,
    "show_lethal": True,
    "show_turn_timer": True,
    "show_arena_discover": True,
    "show_mulligan_advisor": True,
    "show_arena_threats": True,
    "show_archetype": True,
    "show_drawn_cards": True,
    "show_hover_preview": True,
    "auto_archive_replay": True,
    "compact": False,
    "opacity": 0.92,
    "scale": 1.0,
    "unlocked": False,
    "left_offset": {"x": 0, "y": 0},
    "right_offset": {"x": 0, "y": 0},
}

_BOOL_KEYS = (
    "enabled",
    "show_player_deck",
    "show_opponent_deck",
    "show_opponent_hand",
    "show_secrets",
    "show_counters",
    "show_graveyard",
    "show_lethal",
    "show_turn_timer",
    "show_arena_discover",
    "show_mulligan_advisor",
    "show_arena_threats",
    "show_archetype",
    "show_drawn_cards",
    "show_hover_preview",
    "auto_archive_replay",
    "compact",
    "unlocked",
)


def _normalize_config(raw: Any) -> dict[str, Any]:
    out = dict(DEFAULT_TRACKER_CONFIG)
    if not isinstance(raw, dict):
        return out
    for k in _BOOL_KEYS:
        if k in raw:
            out[k] = bool(raw[k])
    if "opacity" in raw:
        try:
            out["opacity"] = round(max(0.55, min(1.0, float(raw["opacity"]))), 2)
        except (TypeError, ValueError):
            pass
    if "scale" in raw:
        try:
            out["scale"] = round(max(0.8, min(1.25, float(raw["scale"]))), 2)
        except (TypeError, ValueError):
            pass
    for ok in ("left_offset", "right_offset"):
        v = raw.get(ok)
        if isinstance(v, dict):
            try:
                out[ok] = {
                    "x": max(-800, min(800, int(round(float(v.get("x") or 0))))),
                    "y": max(-600, min(600, int(round(float(v.get("y") or 0))))),
                }
            except (TypeError, ValueError):
                pass
    return out


def _arena_pool_provider(arena_mode: str) -> frozenset[str]:
    try:
        fs = default_firestone_arena_feed().snapshot(arena_mode=arena_mode, allow_network=False)
        if fs is not None and fs.pool_card_ids:
            return frozenset(fs.pool_card_ids)
    except Exception:
        pass
    try:
        hs = default_arena_stats_feed().snapshot(allow_network=False)
        if hs is not None and hs.pool_card_ids:
            return frozenset(hs.pool_card_ids)
    except Exception:
        pass
    return frozenset()


def _norm_match_result(raw: Any) -> str:
    r = str(raw or "").strip().upper()
    if r == "CONCEDED":
        return "LOST"
    return r


def _sample_item_end_ts(item: dict[str, Any]) -> float:
    return float(
        item.get("updated_at")
        or item.get("ended_at")
        or item.get("created_at")
        or item.get("started_at")
        or 0.0
    )


def _match_sample_for_tracker_row(
    row: dict[str, Any],
    sample_items: list[dict[str, Any]],
    *,
    used_ids: Optional[set[str]] = None,
    max_skew_sec: float = 600.0,
) -> str:
    """Find the best `SampleLibrary` match_id for a tracker match row, preferring live AI channels."""
    my_cls = str(row.get("my_class") or "").strip().upper()
    oppo_cls = str(row.get("oppo_class") or "").strip().upper()
    rec_res = _norm_match_result(row.get("result"))
    rec_ts = float(row.get("played_at") or 0.0)
    rec_turns = int(row.get("turns") or 0)

    best_id = ""
    best_score: Optional[tuple[int, float, int]] = None

    for item in sample_items:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("match_id") or "").strip()
        if not mid or (used_ids is not None and mid in used_ids):
            continue
        item_my = str(item.get("my_class") or "").strip().upper()
        item_opp = str(item.get("opp_class") or "").strip().upper()
        if my_cls and item_my and item_my != "UNKNOWN" and item_my != my_cls:
            continue
        if oppo_cls and item_opp and item_opp != "UNKNOWN" and item_opp != oppo_cls:
            continue
        item_res = _norm_match_result(item.get("result"))
        if rec_res in ("WON", "LOST") and item_res in ("WON", "LOST") and item_res != rec_res:
            continue
        item_ts = _sample_item_end_ts(item)
        diff_ts = abs(item_ts - rec_ts) if (item_ts > 0 and rec_ts > 0) else 0.0
        if item_ts > 0 and rec_ts > 0 and diff_ts > max_skew_sec:
            continue

        is_offline = str(item.get("channel") or "") == "offline_import"
        # Prefer rich live AI samples over offline_import duplicates when within 180s of match end
        channel_penalty = 1 if (is_offline and diff_ts <= 180.0) else 0
        item_turns = int(item.get("turns") or 0)
        turn_diff = abs(item_turns - rec_turns) if (rec_turns > 0 and item_turns > 0) else 0
        # Bucket diff_ts to 60s when comparing rich live sample vs offline duplicate of the same game
        score_key = (
            channel_penalty if diff_ts <= 120.0 else 2,
            round(diff_ts, 1),
            turn_diff,
        )
        if best_score is None or score_key < best_score:
            best_score = score_key
            best_id = mid
    return best_id


class DeckTrackerService:
    """Thread-safe background daemon tailing Hearthstone logs for the Deck Tracker HUD."""

    def __init__(self, *, stats_db_path: Optional[Path] = None, enable_sample_archive: Optional[bool] = None) -> None:
        self._lock = threading.RLock()
        self._engine_lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._config: dict[str, Any] = self._load_persisted_config()
        self._stats_store = TrackerStatsStore(stats_db_path)
        self._enable_sample_archive = (stats_db_path is None) if enable_sample_archive is None else bool(enable_sample_archive)
        self._log_state = LogState()
        self._arena_run_watcher = ArenaLogTracker("")
        self._last_arena_sync_at: float = 0.0
        self._tailed_path: Optional[Path] = None
        self._offset: int = 0
        self._latest_snapshot: dict[str, Any] = {"in_game": False, "game_generation": 0}
        self._last_poll_error: str = ""
        self._feeds_warmed: bool = False

        cat = default_catalog()
        cards_by_id = cat.raw_cards_dict() if cat is not None else {}
        self._cards_by_id = cards_by_id
        self._engine = DeckTrackerEngine(
            log_root=self._resolve_log_root(),
            cards_by_id=cards_by_id,
            on_match_complete=self._on_match_complete,
            arena_discover_fn=score_ingame_discover,
            arena_mulligan_fn=advise_deck_mulligan,
            arena_threats_fn=predict_arena_next_turn_threats,
            arena_pool_provider=_arena_pool_provider,
        )

        if self._config.get("enabled"):
            self.start()

    def _load_persisted_config(self) -> dict[str, Any]:
        try:
            cfg = state.load_config()
            return _normalize_config(cfg.get("tracker"))
        except Exception:
            return dict(DEFAULT_TRACKER_CONFIG)

    def _save_persisted_config(self, tracker_cfg: dict[str, Any]) -> None:
        try:
            cfg = state.load_config()
            cfg["tracker"] = dict(tracker_cfg)
            state.save_config(cfg)
        except Exception:
            pass

    def _resolve_log_root(self) -> str:
        try:
            cfg = state.load_config()
            return str(cfg.get("log_root") or "").strip()
        except Exception:
            return ""

    def _on_match_complete(self, record: dict[str, Any]) -> None:
        try:
            self._stats_store.record_match(record)
        except Exception:
            pass

        if not self._enable_sample_archive:
            return
        with self._lock:
            auto_arch = bool(self._config.get("auto_archive_replay", True))
            power_log = self._tailed_path
        if not auto_arch or power_log is None:
            return

        match_key = str(record.get("match_key") or "").strip()
        my_cls = str(record.get("my_class") or "").upper()
        oppo_cls = str(record.get("oppo_class") or "").upper()
        rec_result = str(record.get("result") or "").upper()
        rec_played_at = float(record.get("played_at") or time.time())
        ai_was_active = bool(
            state.CTRL.automation_thread is not None
            or state.CTRL.advisor is not None
            or state.CTRL.starting
        )

        def _archive_worker() -> None:
            try:
                from hpc_operator.telemetry.sample_library.importer import import_power_log_file
                from hpc_operator.telemetry.sample_library.store import get_sample_library

                lib = get_sample_library()
                probe_row = {
                    "my_class": my_cls,
                    "oppo_class": oppo_cls,
                    "result": rec_result,
                    "played_at": rec_played_at,
                    "turns": int(record.get("turns") or 0),
                }
                # Wait briefly for live AI recorder (which may finish post-game emote & save 2-4s
                # after PLAYSTATE=WON/LOST) so we link the rich live sample instead of creating an
                # offline_import duplicate.
                wait_steps = (1.0, 1.5, 2.0) if ai_was_active else (0.25,)
                sample_mid = ""
                for delay in wait_steps:
                    time.sleep(delay)
                    recent_items = lib.query_matches(limit=15).get("items") or []
                    sample_mid = _match_sample_for_tracker_row(
                        probe_row, recent_items, max_skew_sec=240.0
                    )
                    if sample_mid:
                        break
                if not sample_mid and power_log.is_file():
                    import_power_log_file(power_log, store=lib, max_games=2)
                    recent_items = lib.query_matches(limit=15).get("items") or []
                    sample_mid = _match_sample_for_tracker_row(
                        probe_row, recent_items, max_skew_sec=360.0
                    )
                if match_key and sample_mid:
                    self._stats_store.link_sample_match_id(match_key, sample_mid)
            except Exception:
                pass

        threading.Thread(target=_archive_worker, name="hs-tracker-replay-archive", daemon=True).start()

    def _warm_public_feeds_async(self) -> None:
        if self._feeds_warmed:
            return
        self._feeds_warmed = True

        def _worker() -> None:
            # Defer background public feed fetches briefly so initial UI RPC burst finishes with zero contention.
            if self._stop_evt.wait(1.5):
                return
            try:
                default_arena_stats_feed().snapshot(allow_network=True)
            except Exception:
                pass
            try:
                default_firestone_arena_feed().snapshot(arena_mode="normal", allow_network=True)
            except Exception:
                pass

        threading.Thread(target=_worker, name="hs-tracker-feeds-warm", daemon=True).start()

    def config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._config)

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            merged = dict(self._config)
            if isinstance(patch, dict):
                merged.update(patch)
            norm = _normalize_config(merged)
            self._config = norm
            self._save_persisted_config(norm)
            should_run = bool(norm.get("enabled"))
        if should_run:
            self.start()
        else:
            self.stop()
        return norm

    def reset_positions(self) -> dict[str, Any]:
        return self.update_config({
            "left_offset": {"x": 0, "y": 0},
            "right_offset": {"x": 0, "y": 0},
            "unlocked": False,
        })

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_evt.clear()
            self._warm_public_feeds_async()
            t = threading.Thread(target=self._run_loop, name="hs-deck-tracker", daemon=True)
            self._thread = t
            t.start()

    def stop(self) -> None:
        self._stop_evt.set()
        with self._lock:
            t = self._thread
            self._thread = None
            self._latest_snapshot = {"in_game": False, "game_generation": 0}
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)

    def _sync_arena_runs(self, log_root: str) -> None:
        now = time.monotonic()
        if (now - self._last_arena_sync_at) < 2.0:
            return
        self._last_arena_sync_at = now
        try:
            self._arena_run_watcher.sync(log_root, include_recent_sessions=True)
            snap = self._arena_run_watcher.snapshot()
            did = str(snap.get("draft_deck_id") or "")
            cls = str(snap.get("hero_class") or "")
            cards = list(snap.get("drafted_cards") or ())
            if did and cls and len(cards) >= 1:
                curve: dict[str, int] = {str(i): 0 for i in range(7)}
                curve["7+"] = 0
                for cid in cards:
                    meta = self._cards_by_id.get(cid) or {}
                    c = int(meta.get("cost") or 0)
                    curve["7+" if c >= 7 else str(max(0, c))] += 1
                avg_score = 0.0
                try:
                    from hpc_strategies.arena.scorer import PublicArenaDraftStrategy

                    scorer = getattr(self, "_arena_run_scorer", None)
                    if scorer is None:
                        scorer = PublicArenaDraftStrategy(cards_by_id=self._cards_by_id, allow_network=False)
                        self._arena_run_scorer = scorer
                    a_snap = default_firestone_arena_feed().snapshot(arena_mode="normal", allow_network=False)
                    if a_snap is None or not getattr(a_snap, "pool_card_ids", None):
                        a_snap = default_arena_stats_feed().snapshot(allow_network=False)
                    scores = [float(scorer.score_single_card_base(cid, cls, a_snap)[0]) for cid in cards if cid]
                    if scores:
                        avg_score = round(sum(scores) / len(scores), 1)
                except Exception:
                    avg_score = 0.0
                self._stats_store.upsert_arena_run({
                    "draft_deck_id": did,
                    "hero_class": cls,
                    "wins": int(snap.get("wins") or 0),
                    "losses": int(snap.get("losses") or 0),
                    "avg_score": avg_score,
                    "drafted_cards": cards,
                    "mana_curve": curve,
                })
        except Exception:
            pass

    def _poll_once(self) -> None:
        log_root = self._resolve_log_root()
        if not log_root or not Path(log_root).is_dir():
            return
        self._engine.set_log_root(log_root)
        self._sync_arena_runs(log_root)

        power_path = find_latest_power_log(log_root)
        if power_path is None:
            return
        resolved = power_path.resolve()

        # Parse Power.log under `_engine_lock` (NOT `_lock`) so `/api/status`, `/api/tracker/state`,
        # and `/api/tracker/dashboard` read `_latest_snapshot`/`_config` without ever waiting on log parsing.
        with self._engine_lock:
            if self._tailed_path != resolved:
                with self._lock:
                    self._tailed_path = resolved
                self._log_state = LogState()
                self._log_state.session_id = resolved.parent.name
                self._engine._reset_match_state()
                offset = find_last_create_game_offset(resolved)
                self._offset = int(offset) if (offset is not None and offset > 0) else 0

            try:
                size = resolved.stat().st_size
            except OSError:
                return
            if size < self._offset:
                self._log_state = LogState()
                self._log_state.session_id = resolved.parent.name
                self._engine._reset_match_state()
                self._offset = 0

            if size > self._offset:
                try:
                    with resolved.open("rb") as fh:
                        fh.seek(self._offset)
                        raw = fh.read(4 * 1024 * 1024)
                    last_nl = raw.rfind(b"\n")
                    if last_nl >= 0:
                        complete = raw[: last_nl + 1]
                        self._offset += last_nl + 1
                        text = complete.decode("utf-8", errors="replace")
                        for line in text.splitlines():
                            evt = log_op.parse_line(line)
                            if evt is not None:
                                update_state(self._log_state, evt)
                                self._engine.feed(evt, self._log_state)
                except OSError:
                    return

            snap = self._engine.snapshot(self._log_state)
        with self._lock:
            self._latest_snapshot = snap
            self._last_poll_error = ""

    def _run_loop(self) -> None:
        while not self._stop_evt.is_set():
            try:
                self._poll_once()
            except Exception as exc:
                self._last_poll_error = str(exc)
            self._stop_evt.wait(0.28)

    @staticmethod
    def _read_cursor_point() -> Optional[dict[str, int]]:
        """Read global screen cursor position (< 0.05ms, read-only) for background NSPanel hover tracking."""
        try:
            if sys.platform == "darwin":
                import Quartz  # type: ignore

                ev = Quartz.CGEventCreate(None)
                if ev is not None:
                    loc = Quartz.CGEventGetLocation(ev)
                    return {"x": int(round(loc.x)), "y": int(round(loc.y))}
            elif sys.platform == "win32":

                class _POINT(ctypes.Structure):
                    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

                pt = _POINT()
                if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                    # Convert physical cursor pixels to logical DIP pixels so high-DPI
                    # (125%-200%) fallback coordinates align with Electron `layout.x/y`.
                    scale = 1.0
                    try:
                        hmon = ctypes.windll.user32.MonitorFromPoint(pt, 2)
                        if hmon:
                            dpi_x = ctypes.c_uint(96)
                            dpi_y = ctypes.c_uint(96)
                            if ctypes.windll.shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0:
                                if dpi_x.value >= 96:
                                    scale = dpi_x.value / 96.0
                    except Exception:
                        scale = 1.0
                    return {"x": int(round(pt.x / scale)), "y": int(round(pt.y / scale))}
        except Exception:
            pass
        return None

    def state_response(self) -> dict[str, Any]:
        with self._lock:
            cfg = dict(self._config)
            snap = dict(self._latest_snapshot)
            running = self.is_running()
            err = self._last_poll_error
        window = system.game_window_bounds() if (cfg.get("enabled") and snap.get("in_game")) else None
        arena_auto = False
        try:
            from . import arena as _arena_mod

            arena_auto = bool(_arena_mod.is_arena_automation_active())
        except Exception:
            arena_auto = False
        auto_running = bool(state.CTRL.automation_thread is not None or state.CTRL.starting or arena_auto)
        ai_active = bool(auto_running or state.CTRL.advisor is not None)
        box_ocr_active = False
        if auto_running and sys.platform == "win32":
            try:
                if cfg_mod.uses_box_ai():
                    box_ocr_active = not bool(cfg_mod.box_dom_settings().get("enabled", True))
            except Exception:
                box_ocr_active = False
        return {
            "ok": True,
            "config": cfg,
            "running": running,
            "active": bool(cfg.get("enabled") and running),
            "in_game": bool(snap.get("in_game")),
            "snapshot": snap,
            "window": window,
            "cursor": self._read_cursor_point() if window else None,
            "ai_overlay_active": ai_active,
            "automation_running": auto_running,
            "box_ocr_active": box_ocr_active,
            "last_error": err,
        }

    def secret_manual_exclude(self, body: dict[str, Any]) -> dict[str, Any]:
        with self._engine_lock:
            if body.get("reset"):
                self._engine.clear_secret_manual_excludes()
                snap = self._engine.snapshot(self._log_state)
                with self._lock:
                    self._latest_snapshot = snap
                return {"ok": True, "excluded": False, "reset": True}
            cid = str(body.get("card_id") or "").strip()
            if not cid:
                return {"ok": False, "error": "缺少 card_id"}
            excluded = self._engine.toggle_secret_manual_exclude(cid)
            snap = self._engine.snapshot(self._log_state)
        with self._lock:
            self._latest_snapshot = snap
        return {"ok": True, "card_id": cid, "excluded": excluded}

    def brief_status(self) -> dict[str, Any]:
        with self._lock:
            cfg = self._config
            snap = self._latest_snapshot
            running = self.is_running()
            player = snap.get("player") if isinstance(snap.get("player"), dict) else {}
            opponent = snap.get("opponent") if isinstance(snap.get("opponent"), dict) else {}
            return {
                "enabled": bool(cfg.get("enabled")),
                "unlocked": bool(cfg.get("unlocked")),
                "config": dict(cfg),
                "running": running,
                "in_game": bool(snap.get("in_game")),
                "is_arena": bool(snap.get("is_arena")),
                "mode_label": str(snap.get("mode_label") or ""),
                "turn": int(snap.get("turn") or 0),
                "my_class_zh": str(player.get("hero_class_zh") or ""),
                "opp_class_zh": str(opponent.get("hero_class_zh") or ""),
            }

    def dashboard(self, query: dict[str, Any]) -> dict[str, Any]:
        mode = str(query.get("mode") or "all")
        deck = str(query.get("deck") or "")
        patch_only = str(query.get("patch") or "").lower() in ("1", "true", "yes", "current")
        try:
            days = int(query.get("days") or 0)
        except (TypeError, ValueError):
            days = 0
        try:
            build_num = int(query.get("build") or 0)
        except (TypeError, ValueError):
            build_num = 0
        sample_stats = None
        lib = None
        try:
            from hpc_operator.telemetry.sample_library.store import get_sample_library

            lib = get_sample_library()
            sample_stats = lib.storage_stats()
        except Exception:
            sample_stats = None
        res = self._stats_store.dashboard_snapshot(
            mode=mode,
            deck_name=deck,
            days=days,
            patch_only=patch_only,
            build_number=build_num,
            sample_stats=sample_stats,
        )
        if lib is not None:
            try:
                self._heal_recent_match_links(lib, res.get("recent_matches") or [])
            except Exception:
                pass
        res["config"] = self.config()
        res["running"] = self.is_running()
        return res

    def _heal_recent_match_links(self, lib: Any, recent_matches: list[dict[str, Any]]) -> None:
        if not recent_matches:
            return
        sample_items = lib.query_matches(limit=60).get("items") or []
        items_by_id = {
            str(it.get("match_id")): it
            for it in sample_items
            if isinstance(it, dict) and it.get("match_id")
        }
        linked_candidates = [
            str(m.get("sample_match_id") or "").strip()
            for m in recent_matches
            if str(m.get("sample_match_id") or "").strip()
        ]
        alive_ids = lib.existing_match_ids(linked_candidates) if linked_candidates else set()

        used_ids: set[str] = set()
        needs_rematch: list[dict[str, Any]] = []

        # Pass 1: validate existing links and clear deleted / cross-linked / suboptimal offline links
        for m in recent_matches:
            cur_sid = str(m.get("sample_match_id") or "").strip()
            if not cur_sid:
                needs_rematch.append(m)
                continue
            if cur_sid not in alive_ids or cur_sid in used_ids:
                m["sample_match_id"] = ""
                needs_rematch.append(m)
                continue
            it = items_by_id.get(cur_sid)
            if it is not None:
                rec_ts = float(m.get("played_at") or 0.0)
                it_ts = _sample_item_end_ts(it)
                skew = abs(it_ts - rec_ts) if (rec_ts > 0 and it_ts > 0) else 0.0
                wrong_cls = (
                    (m.get("my_class") and it.get("my_class") not in ("", "UNKNOWN", m.get("my_class")))
                    or (m.get("oppo_class") and it.get("opp_class") not in ("", "UNKNOWN", m.get("oppo_class")))
                )
                better_candidate = _match_sample_for_tracker_row(
                    m, sample_items, used_ids=used_ids, max_skew_sec=180.0
                )
                upgrade_to_live = (
                    str(it.get("channel") or "") == "offline_import"
                    and bool(better_candidate)
                    and better_candidate != cur_sid
                    and str((items_by_id.get(better_candidate) or {}).get("channel") or "") != "offline_import"
                )
                if wrong_cls or skew > 240.0 or upgrade_to_live:
                    m["sample_match_id"] = ""
                    needs_rematch.append(m)
                    continue
            used_ids.add(cur_sid)

        # Pass 2: greedily link any unlinked or invalidated rows against SampleLibraryStore
        for m in needs_rematch:
            mk = str(m.get("match_key") or "").strip()
            best_sid = _match_sample_for_tracker_row(
                m, sample_items, used_ids=used_ids, max_skew_sec=360.0
            )
            if best_sid:
                used_ids.add(best_sid)
                m["sample_match_id"] = best_sid
                if mk:
                    self._stats_store.link_sample_match_id(mk, best_sid)
            elif mk:
                self._stats_store.link_sample_match_id(mk, "", allow_clear=True)

    def resolve_replay(self, body: dict[str, Any]) -> dict[str, Any]:
        """Resolve (or fast-import on demand) the exact `SampleLibrary` replay ID for a tracker match row."""
        from hpc_operator.perception.power_log import find_latest_power_log
        from hpc_operator.telemetry.sample_library.importer import import_power_log_file
        from hpc_operator.telemetry.sample_library.store import get_sample_library

        lib = get_sample_library()
        match_key = str(body.get("match_key") or "").strip()
        probe_row = {
            "my_class": str(body.get("my_class") or "").strip().upper(),
            "oppo_class": str(body.get("oppo_class") or "").strip().upper(),
            "result": str(body.get("result") or "").strip().upper(),
            "played_at": float(body.get("played_at") or 0.0),
            "turns": int(body.get("turns") or 0),
        }

        sample_items = lib.query_matches(limit=60).get("items") or []
        sample_mid = _match_sample_for_tracker_row(
            probe_row, sample_items, max_skew_sec=420.0
        )

        if not sample_mid:
            with self._lock:
                power_log = self._tailed_path
            if power_log is None or not power_log.is_file():
                power_log = find_latest_power_log(self._resolve_log_root() or None)
            if power_log is not None and power_log.is_file():
                import_power_log_file(power_log, store=lib, max_games=6)
                sample_items = lib.query_matches(limit=60).get("items") or []
                sample_mid = _match_sample_for_tracker_row(
                    probe_row, sample_items, max_skew_sec=900.0
                )

        if sample_mid:
            if match_key:
                self._stats_store.link_sample_match_id(match_key, sample_mid)
            return {"ok": True, "sample_match_id": sample_mid}
        return {
            "ok": False,
            "sample_match_id": "",
            "error": "当前炉石日志中未找到该局完整回放步骤",
        }

    def arena_high_wins(self, query: dict[str, Any]) -> dict[str, Any]:
        hero_class = str(query.get("hero_class") or "ALL")
        force = str(query.get("refresh") or "") in ("1", "true", "yes")
        try:
            limit = int(query.get("limit") or 30)
        except (TypeError, ValueError):
            limit = 30
        return fetch_arena_high_win_runs(
            hero_class=hero_class,
            limit=limit,
            force_refresh=force,
            card_lookup=self._cards_by_id.get,
        )

    def standard_meta_decks(self, query: dict[str, Any]) -> dict[str, Any]:
        hero_class = str(query.get("hero_class") or "ALL")
        sort_by = str(query.get("sort_by") or "games")
        force = str(query.get("refresh") or "") in ("1", "true", "yes")
        try:
            limit = int(query.get("limit") or 72)
        except (TypeError, ValueError):
            limit = 72
        return fetch_standard_meta_decks(
            hero_class=hero_class,
            sort_by=sort_by,
            limit=limit,
            force_refresh=force,
            card_lookup=self._cards_by_id.get,
        )

    def clear_history(self) -> dict[str, Any]:
        res = self._stats_store.clear_history()
        return {"ok": True, **res}


_SERVICE_LOCK = threading.Lock()
_SERVICE: Optional[DeckTrackerService] = None


def get_tracker_service() -> DeckTrackerService:
    global _SERVICE
    if _SERVICE is not None:
        return _SERVICE
    with _SERVICE_LOCK:
        if _SERVICE is None:
            _SERVICE = DeckTrackerService()
        return _SERVICE


def brief_status() -> dict[str, Any]:
    return get_tracker_service().brief_status()


def stop_tracker() -> None:
    global _SERVICE
    if _SERVICE is not None:
        _SERVICE.stop()


def api_tracker_state() -> dict[str, Any]:
    return get_tracker_service().state_response()


def api_tracker_config(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    svc = get_tracker_service()
    cfg = svc.update_config(body or {})
    return {"ok": True, "config": cfg, "running": svc.is_running()}


def api_tracker_reset_positions() -> dict[str, Any]:
    svc = get_tracker_service()
    cfg = svc.reset_positions()
    return {"ok": True, "config": cfg}


def api_tracker_dashboard(query: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    q = {k: (v[0] if isinstance(v, list) and v else v) for k, v in (query or {}).items()}
    return get_tracker_service().dashboard(q)


def api_tracker_arena_high_wins(query: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    q = {k: (v[0] if isinstance(v, list) and v else v) for k, v in (query or {}).items()}
    return get_tracker_service().arena_high_wins(q)


def api_tracker_standard_meta_decks(query: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    q = {k: (v[0] if isinstance(v, list) and v else v) for k, v in (query or {}).items()}
    return get_tracker_service().standard_meta_decks(q)


def api_tracker_clear_history() -> dict[str, Any]:
    return get_tracker_service().clear_history()


def api_tracker_secret_exclude(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return get_tracker_service().secret_manual_exclude(body or {})


def api_tracker_resolve_replay(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return get_tracker_service().resolve_replay(body or {})
