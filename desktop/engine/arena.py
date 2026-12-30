"""Desktop engine Arena automation & read-only draft helper service."""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Optional

from hpc_operator.actuator.arena_runner import (
    ArenaAutomationRunner,
    ArenaRunConfig,
    compute_mana_curve,
    summarize_drafted_deck,
)
from hpc_operator.perception import config as cfg_mod
from hpc_operator.perception import hs_logging
from hpc_operator.perception.arena_log import ArenaLogTracker, read_arena_deck_from_decks_log
from hpc_operator.perception.arena_vision import ArenaVisionPerceiver
from hpc_operator.perception.card_catalog import class_label, default_catalog
from hpc_operator.runtime import sdk_host
from hpc_strategies.arena import default_arena_stats_feed, default_firestone_arena_feed

from . import resident, settings, state

UNDERGROUND_ENABLED: bool = False

DEFAULT_ARENA_CONFIG: dict[str, Any] = {
    "arena_mode": "normal",  # "normal" | "underground" (underground disabled for now)
    "draft_source": "fusion",  # "fusion" (default: Firestone + HSReplay, excludes HSBox) | "firestone" | "hsreplay" | "hsbox"
    "auto_battle": False,
    "auto_new_ticket": False,
    "auto_buy_ticket_gold": False,
    "combat_strategy": "hsbox",
}

VALID_DRAFT_SOURCES: tuple[str, ...] = ("fusion", "firestone", "hsreplay", "hsbox")

BUILTIN_ARENA_COMBAT_STRATEGIES: tuple[dict[str, str], ...] = (
    {"key": "hsbox", "label": "网易炉石盒子 DOM"},
)

_ARENA_LOCK = threading.RLock()
_ARENA_RUNNER: Optional[ArenaAutomationRunner] = None
_ARENA_THREAD: Optional[threading.Thread] = None
_ARENA_STARTING: bool = False
_ARENA_LAST_SNAPSHOT: Optional[dict[str, Any]] = None
_ARENA_LAST_ERROR: Optional[str] = None
_STATS_WARMING_LOCK = threading.Lock()
_STATS_WARMING: bool = False
_IDLE_LOG_LOCK = threading.Lock()
_IDLE_LOG_TRACKER: Optional[ArenaLogTracker] = None
_IDLE_DECKS_CACHE: dict[str, Any] = {"key": None, "ts": 0.0, "data": None}
_IDLE_PASSIVE_CACHE: dict[str, Any] = {"key": None, "ts": 0.0, "data": None}


def _lookup_idle_package_ids(key_card_id: str) -> tuple[str, ...]:
    try:
        snap = default_arena_stats_feed().snapshot(allow_network=False)
        if snap is None:
            return ()
        return tuple(snap.legendary_packages.get(key_card_id) or ())
    except Exception:
        return ()


def _idle_log_fingerprint(log_root: str) -> tuple[Any, ...]:
    """Cheap stat fingerprint of latest Arena.log & Decks.log so passive cache invalidates immediately on log updates."""
    try:
        root_p = Path(log_root)
        sessions = sorted(
            (p for p in root_p.iterdir() if p.is_dir() and p.name.startswith("Hearthstone_")),
            key=lambda p: p.name,
            reverse=True,
        )[:4]
    except OSError:
        return ()
    sig: list[tuple[str, int, int]] = []
    for fname in ("Arena.log", "Decks.log"):
        for sdir in sessions:
            cand = sdir / fname
            try:
                st = cand.stat()
                if st.st_size > 0:
                    sig.append((str(cand), int(st.st_mtime_ns), int(st.st_size)))
                    break
            except OSError:
                continue
    return tuple(sig)


def _passive_arena_log_snapshot(
    full_cfg: Optional[dict[str, Any]] = None,
    arena_cfg: Optional[dict[str, Any]] = None,
    last_snap: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Auto-read current Arena draft progress, hero, wins/losses, and mana curve from `Arena.log` / `Decks.log` when idle."""
    global _IDLE_LOG_TRACKER
    cfg = full_cfg if isinstance(full_cfg, dict) else state.load_config()
    a_cfg = arena_cfg if isinstance(arena_cfg, dict) else load_arena_config(cfg)
    log_root = str(cfg.get("log_root") or "").strip()
    if not log_root or not os.path.isdir(log_root):
        return last_snap

    now_mono = time.monotonic()
    log_sig = _idle_log_fingerprint(log_root)
    passive_key = (log_root, log_sig, a_cfg.get("arena_mode"), a_cfg.get("draft_source"), id(last_snap))
    with _IDLE_LOG_LOCK:
        if (
            _IDLE_PASSIVE_CACHE["key"] == passive_key
            and (now_mono - float(_IDLE_PASSIVE_CACHE["ts"])) < 1.5
        ):
            cached_passive = _IDLE_PASSIVE_CACHE["data"]
            return dict(cached_passive) if isinstance(cached_passive, dict) else cached_passive

    with _IDLE_LOG_LOCK:
        if _IDLE_LOG_TRACKER is None or _IDLE_LOG_TRACKER.log_root != log_root:
            _IDLE_LOG_TRACKER = ArenaLogTracker(log_root, package_lookup=_lookup_idle_package_ids)
        tracker = _IDLE_LOG_TRACKER
        arena_path = tracker.sync(log_root, include_recent_sessions=True)
        log_snap = tracker.snapshot()

    draft_mode = str(log_snap.get("draft_mode") or "").upper()
    draft_deck_id = str(log_snap.get("draft_deck_id") or "")
    hero_class = str(log_snap.get("hero_class") or "")
    drafted_cards = list(log_snap.get("drafted_cards") or ())
    wins = int(log_snap.get("wins") or 0)
    losses = int(log_snap.get("losses") or 0)

    # Fallback to Decks.log deckstring if Arena.log has no card dump yet (and run is not closed).
    if not drafted_cards and draft_mode != "NO_ACTIVE_DRAFT":
        now = time.monotonic()
        cache_key = (log_root, draft_deck_id, draft_mode)
        with _IDLE_LOG_LOCK:
            if _IDLE_DECKS_CACHE["key"] == cache_key and (now - float(_IDLE_DECKS_CACHE["ts"])) < 3.0:
                decks_hit = _IDLE_DECKS_CACHE["data"]
            else:
                decks_hit = read_arena_deck_from_decks_log(log_root, draft_deck_id=draft_deck_id)
                _IDLE_DECKS_CACHE["key"] = cache_key
                _IDLE_DECKS_CACHE["ts"] = now
                _IDLE_DECKS_CACHE["data"] = decks_hit
        if decks_hit and decks_hit.get("drafted_cards"):
            drafted_cards = list(decks_hit["drafted_cards"])
            if not hero_class and decks_hit.get("hero_class"):
                hero_class = str(decks_hit["hero_class"])
            if not draft_mode:
                draft_mode = "ACTIVE_DRAFT_DECK" if len(drafted_cards) >= 30 else "DRAFTING"

    has_live_log_data = bool(
        drafted_cards
        or hero_class
        or wins
        or losses
        or draft_mode in ("DRAFTING", "ACTIVE_DRAFT_DECK", "REDRAFTING", "IN_REWARDS")
    )

    # If latest Arena.log explicitly closed the run, do not keep showing stale deck cards from last_snap.
    if arena_path is not None and draft_mode == "NO_ACTIVE_DRAFT" and not drafted_cards:
        if last_snap is None:
            result_none = None
            with _IDLE_LOG_LOCK:
                _IDLE_PASSIVE_CACHE.update({"key": passive_key, "ts": time.monotonic(), "data": result_none})
            return None
        empty_curve = compute_mana_curve([], default_catalog())
        closed_snap = {
            **last_snap,
            "hero_class": "",
            "hero_class_zh": "",
            "draft_mode_log": "NO_ACTIVE_DRAFT",
            "drafted_count": 0,
            "drafted_cards": [],
            "deck_rows": [],
            "mana_curve": empty_curve,
            "arena_wins": 0,
            "arena_losses": 0,
        }
        with _IDLE_LOG_LOCK:
            _IDLE_PASSIVE_CACHE.update({"key": passive_key, "ts": time.monotonic(), "data": dict(closed_snap)})
        return closed_snap

    if not has_live_log_data:
        with _IDLE_LOG_LOCK:
            _IDLE_PASSIVE_CACHE.update({"key": passive_key, "ts": time.monotonic(), "data": last_snap})
        return last_snap

    cat = default_catalog()
    curve = compute_mana_curve(drafted_cards, cat)
    deck_rows = summarize_drafted_deck(drafted_cards, cat)
    base = dict(last_snap) if isinstance(last_snap, dict) else {}
    live_snap = {
        "stage": base.get("stage") or "idle",
        "stage_label": base.get("stage_label") or "待机",
        "stage_note": base.get("stage_note") or "",
        "arena_mode": a_cfg["arena_mode"],
        "draft_source": a_cfg["draft_source"],
        "advising_only": False,
        "auto_battle": a_cfg["auto_battle"],
        "auto_new_ticket": a_cfg["auto_new_ticket"],
        "auto_buy_ticket_gold": a_cfg["auto_buy_ticket_gold"],
        "combat_strategy": a_cfg["combat_strategy"],
        "stop_after_game": False,
        "stopped_reason": base.get("stopped_reason") or "",
        "hero_class": hero_class,
        "hero_class_zh": class_label(hero_class) if hero_class else "",
        "draft_mode_log": draft_mode,
        "drafted_count": len(drafted_cards),
        "drafted_cards": drafted_cards,
        "deck_rows": deck_rows,
        "mana_curve": curve,
        "arena_wins": wins,
        "arena_losses": losses,
        "matches_played": int(base.get("matches_played") or 0),
        "matches_won": int(base.get("matches_won") or 0),
        "picks_made": int(base.get("picks_made") or 0),
        "started_at": base.get("started_at"),
        "last_decision": base.get("last_decision"),
        "last_decision_ts": base.get("last_decision_ts"),
        "draft_visible": False,
        "draft_sidebar_phase": None,
    }
    with _IDLE_LOG_LOCK:
        _IDLE_PASSIVE_CACHE.update({"key": passive_key, "ts": time.monotonic(), "data": dict(live_snap)})
    return live_snap


class IdleDraftPreview:
    """Refresh the hint from the foreground game without blocking status or sending input."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._window: Optional[tuple[int, ...]] = None
        self._phase: Optional[str] = None
        self._observed_at = 0.0
        self._pending = False
        self._vision = ArenaVisionPerceiver()

    def poll(self, window: Optional[dict[str, Any]]) -> Optional[str]:
        if not window:
            with self._lock:
                self._window = None
                self._phase = None
                self._observed_at = 0.0
            return None

        if sys.platform == "win32":
            # Windows 待机保护：若共享 PaddleOCR 尚未热启加载（且非测试注入的 mock OCR / stub 方法），
            # 绝不在待机状态触发冷启 OCR 或导入 paddle_adapter（会占用 import 锁 ~4s），避免拖垮状态轮询与内存。
            vision_dict = vars(self._vision) if hasattr(self._vision, "__dict__") else {}
            if "_recognize_roi" not in vision_dict and "draft_sidebar_phase" not in vision_dict:
                backend = getattr(self._vision, "_ocr_backend", None)
                if backend is None:
                    paddle_mod = sys.modules.get("hpc_strategies.hsbox.ocr.paddle_adapter")
                    if paddle_mod is None:
                        return None
                    try:
                        shared = paddle_mod.get_shared_ocr_adapter()
                        if not shared.is_ready():
                            return None
                    except Exception:
                        return None
                elif (
                    not getattr(backend, "_use_apple_vision", False)
                    and getattr(backend, "engine", None) is None
                    and getattr(backend, "engine_factory", None) is None
                    and type(backend).__name__ == "PaddleOcrAdapter"
                ):
                    return None

        key = tuple(window[k] for k in ("x", "y", "width", "height")) if window else None
        with self._lock:
            if self._window != key:
                self._window = key
                self._phase = None
                self._observed_at = 0.0
            token = self._window
            if token is None:
                return None
            age = time.monotonic() - self._observed_at
            phase = self._phase if age < 4.0 else None
            if age < 2.0 or self._pending:
                return phase
            self._pending = True

        def probe() -> None:
            from hpc_operator.actuator import battle_entry

            observed = None
            try:
                frame, _ = battle_entry.capture_client_frame()
                observed = self._vision.draft_sidebar_phase(frame) if frame is not None else None
            except Exception:
                pass  # The hint is optional when capture or OCR is unavailable.
            finally:
                with self._lock:
                    if self._window is token:
                        self._phase = observed
                        self._observed_at = time.monotonic()
                    self._pending = False

        try:
            threading.Thread(target=probe, name="arena-draft-preview", daemon=True).start()
        except RuntimeError:
            with self._lock:
                self._pending = False
                self._observed_at = time.monotonic()
        return phase


idle_draft_preview = IdleDraftPreview()


def arena_capabilities() -> dict[str, bool]:
    """Platform & rollout capability gates for Arena mode."""
    is_win = sys.platform == "win32"
    return {
        "underground_enabled": UNDERGROUND_ENABLED,
        "auto_battle_enabled": is_win,
        "hsbox_draft_enabled": is_win,
    }


def draft_source_options() -> list[dict[str, Any]]:
    """Return Arena draft data source options (`fusion` default on all platforms; `hsbox` Windows-only)."""
    is_win = sys.platform == "win32"
    return [
        {
            "key": "fusion",
            "label": "多数据源加权",
            "disabled": False,
            "hint": "融合 Firestone（区分普通/地下模式）+ HSReplay（含 1+3 传说包实测胜率）标准化加权评分，不含网易盒子",
        },
        {
            "key": "firestone",
            "label": "Firestone 公开数据",
            "disabled": False,
            "hint": "仅使用 Firestone 公开竞技场胜率（区分普通/地下模式，支持高胜选率与孤立胜率去偏）",
        },
        {
            "key": "hsreplay",
            "label": "HSReplay 公开数据",
            "disabled": False,
            "hint": "仅使用 HSReplay 公开单卡胜率与 1+3 传说组合包整包胜率",
        },
        {
            "key": "hsbox",
            "label": "网易炉石盒子" if is_win else "网易炉石盒子（仅 Windows）",
            "disabled": not is_win,
            "hint": (
                "直读网易炉石盒子 DOM 选牌推荐（不参与多数据源加权）"
                if is_win
                else "网易炉石盒子仅支持 Windows"
            ),
        },
    ]


def combat_strategy_options() -> list[dict[str, str]]:
    """Return Arena combat strategy options (NetEase HSBox DOM only)."""
    if sys.platform == "win32":
        return [{"key": "hsbox", "label": "网易炉石盒子 DOM"}]
    return [{"key": "hsbox", "label": "网易炉石盒子 DOM（仅 Windows）"}]


def _sanitize_arena_config(raw: Any) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    caps = arena_capabilities()

    mode_raw = str(src.get("arena_mode") or DEFAULT_ARENA_CONFIG["arena_mode"]).strip().lower()
    if caps["underground_enabled"]:
        arena_mode = "underground" if mode_raw == "underground" else "normal"
    else:
        arena_mode = "normal"

    source_raw = str(src.get("draft_source") or DEFAULT_ARENA_CONFIG["draft_source"]).strip().lower()
    if source_raw == "hsbox":
        draft_source = "hsbox" if caps["hsbox_draft_enabled"] else "fusion"
    elif source_raw in ("fusion", "firestone", "hsreplay"):
        draft_source = source_raw
    else:
        draft_source = "fusion"

    raw_auto_battle = state.as_bool(src.get("auto_battle", DEFAULT_ARENA_CONFIG["auto_battle"]))
    auto_battle = raw_auto_battle if caps["auto_battle_enabled"] else False
    auto_new_ticket = state.as_bool(src.get("auto_new_ticket", DEFAULT_ARENA_CONFIG["auto_new_ticket"]))
    auto_buy_ticket_gold = (
        state.as_bool(src.get("auto_buy_ticket_gold", DEFAULT_ARENA_CONFIG["auto_buy_ticket_gold"]))
        if auto_new_ticket
        else False
    )
    combat_strategy = "hsbox"

    return {
        "arena_mode": arena_mode,
        "draft_source": draft_source,
        "auto_battle": auto_battle,
        "auto_new_ticket": auto_new_ticket,
        "auto_buy_ticket_gold": auto_buy_ticket_gold,
        "combat_strategy": combat_strategy,
    }


def load_arena_config(cfg: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    full = cfg if isinstance(cfg, dict) else state.load_config()
    return _sanitize_arena_config(full.get("arena"))


def is_arena_busy() -> bool:
    with _ARENA_LOCK:
        return bool(_ARENA_STARTING or (_ARENA_THREAD is not None and _ARENA_THREAD.is_alive()))


def _ensure_stats_warmed_async(arena_mode: Optional[str] = None) -> None:
    global _STATS_WARMING
    if not arena_mode:
        try:
            arena_mode = str(load_arena_config().get("arena_mode") or "normal")
        except Exception:
            arena_mode = "normal"
    hsr_feed = default_arena_stats_feed()
    fs_feed = default_firestone_arena_feed()
    hsr_cached = hsr_feed.snapshot(allow_network=False)
    fs_cached = fs_feed.snapshot(arena_mode=arena_mode, allow_network=False)
    need_hsr = hsr_cached is None or not hsr_feed.is_fresh(hsr_cached)
    need_fs = fs_cached is None or not fs_feed.is_fresh(fs_cached)
    if not need_hsr and not need_fs:
        return
    with _STATS_WARMING_LOCK:
        if _STATS_WARMING:
            return
        _STATS_WARMING = True

    def _worker() -> None:
        global _STATS_WARMING
        try:
            if need_fs:
                try:
                    fs_feed.snapshot(arena_mode=arena_mode, allow_network=True)
                except Exception:
                    pass
            if need_hsr:
                try:
                    hsr_feed.snapshot(allow_network=True)
                except Exception:
                    pass
        finally:
            with _STATS_WARMING_LOCK:
                _STATS_WARMING = False

    threading.Thread(target=_worker, name="hs-arena-stats-warm", daemon=True).start()


def _combined_public_stats_dict(
    *,
    arena_mode: str = "normal",
    draft_source: str = "fusion",
    warming: bool = False,
) -> dict[str, Any]:
    hsr_info = default_arena_stats_feed().status_dict(allow_network=False)
    fs_info = default_firestone_arena_feed().status_dict(arena_mode=arena_mode, allow_network=False)

    if draft_source == "hsreplay":
        base = dict(hsr_info)
    elif draft_source == "firestone":
        base = dict(fs_info if (fs_info.get("loaded") or not hsr_info.get("loaded")) else hsr_info)
    else:
        # "fusion" (default) or "hsbox" reference summary: combine Firestone + HSReplay status
        if fs_info.get("loaded") and hsr_info.get("loaded"):
            base = dict(fs_info)
            base["loaded"] = True
            base["source"] = "fusion"
            base["card_count"] = max(int(fs_info.get("card_count") or 0), int(hsr_info.get("card_count") or 0))
            base["package_count"] = int(hsr_info.get("package_count") or 0)
            base["meta_period_id"] = hsr_info.get("meta_period_id")
            base["data_source_label"] = "Firestone + HSReplay 双源加权"
            fs_win = str(fs_info.get("data_window_label") or "").strip()
            hsr_win = str(hsr_info.get("data_window_label") or "").strip()
            base["data_window_label"] = " · ".join(p for p in (f"火石 {fs_win}" if fs_win else "", f"HSR {hsr_win}" if hsr_win else "") if p)
            if not base.get("class_tiers"):
                base["class_tiers"] = list(hsr_info.get("class_tiers") or ())
        elif fs_info.get("loaded"):
            base = dict(fs_info)
            if not base.get("package_count"):
                base["package_count"] = int(hsr_info.get("package_count") or 0)
        elif hsr_info.get("loaded"):
            base = dict(hsr_info)
        else:
            base = dict(fs_info)

    base["sources"] = {
        "firestone": fs_info,
        "hsreplay": hsr_info,
    }
    base["warming"] = bool(warming and not base.get("loaded"))
    return base


def arena_brief_snapshot() -> dict[str, Any]:
    """Fast, lock-minimal Arena summary embedded inside `/api/status`."""
    with _ARENA_LOCK:
        runner = _ARENA_RUNNER
        running = bool(_ARENA_THREAD is not None and _ARENA_THREAD.is_alive())
        starting = _ARENA_STARTING
        last_snap = _ARENA_LAST_SNAPSHOT
        last_err = _ARENA_LAST_ERROR

    full_cfg = state.load_config()
    arena_cfg = load_arena_config(full_cfg)
    snap = (
        runner.snapshot()
        if ((running or starting) and runner is not None)
        else _passive_arena_log_snapshot(full_cfg, arena_cfg, last_snap)
    )
    if not snap:
        return {
            "running": running,
            "starting": starting,
            "advising_only": False,
            "auto_battle": bool(arena_cfg["auto_battle"]),
            "combat_strategy": str(arena_cfg["combat_strategy"]),
            "stop_after_game": False,
            "stage": "initializing" if starting else "idle",
            "stage_label": "启动中…" if starting else "待机",
            "arena_mode": arena_cfg["arena_mode"],
            "draft_source": arena_cfg["draft_source"],
            "hero_class": "",
            "hero_class_zh": "",
            "drafted_count": 0,
            "arena_wins": 0,
            "arena_losses": 0,
            "matches_played": 0,
            "matches_won": 0,
            "last_error": last_err,
        }
    draft_overlay = None
    decision = snap.get("last_decision")
    sidebar_phase = snap.get("draft_sidebar_phase")
    stage = str(snap.get("stage") or "idle")
    if (running or starting) and sidebar_phase:
        evaluated = (
            decision["evaluations"]
            if snap.get("draft_visible") and decision and decision["phase"] == sidebar_phase else ()
        )
        drafted_cards_list = list(snap.get("drafted_cards") or ())
        cards_db: dict[str, dict[str, Any]] = {}
        if evaluated and drafted_cards_list and sidebar_phase in ("CARD_PICK", "REDRAFT_PICK"):
            try:
                from hpc_operator.perception.card_catalog import default_catalog
                from hpc_strategies.arena import explain_draft_synergies

                cat = default_catalog()
                cards_db = cat.raw_cards_dict() if cat is not None else {}
            except Exception:
                cards_db = {}
        else:
            explain_draft_synergies = None  # type: ignore[assignment]

        draft_overlay = {
            "phase": sidebar_phase,
            "cards": [
                {
                    **{key: ev[key] for key in (
                        "slot", "name_zh", "base_winrate", "sample_games", "final_score", "chosen",
                    )},
                    "base_score": ev.get("base_score"),
                    "curve_delta": ev.get("curve_delta", 0.0),
                    "synergy_delta": ev.get("synergy_delta", 0.0),
                    "fit_notes": list(ev.get("fit_notes") or ()),
                    "synergy_partners": (
                        explain_draft_synergies(str(ev.get("card_id") or ""), drafted_cards_list, cards_db)[:3]
                        if (explain_draft_synergies is not None and cards_db and ev.get("card_id"))
                        else []
                    ),
                    "class_rank": ev.get("class_rank"),
                    "package_cards": list(ev.get("package_cards") or ()),
                    "cost": ev.get("cost"),
                    "source": ev.get("source") or "public_stats",
                    "source_scores": list(ev.get("source_scores") or ()),
                    "win_rate_metric": ev.get("win_rate_metric") or "drawn",
                    "data_source_note": ev.get("data_source_note") or "",
                }
                for ev in evaluated
            ],
        }
        if int(snap.get("drafted_count") or 0) > 0 and snap.get("mana_curve"):
            draft_overlay["mana_curve"] = snap["mana_curve"]
    elif stage in ("ticket_entry", "awaiting_manual_entry") and running:
        draft_overlay = {"phase": "TICKET_ENTRY", "cards": []}
    elif running and stage == "ready_up":
        draft_overlay = {"phase": "READY_UP", "cards": []}
    elif running and stage == "matching":
        draft_overlay = {"phase": "MATCHING", "cards": []}
    elif running and stage == "post_game":
        draft_overlay = {"phase": "POST_GAME", "cards": []}
    elif running and stage == "rewards":
        draft_overlay = {"phase": "REWARDS", "cards": []}
    elif starting or (running and stage in ("initializing", "loading_ocr", "launching_hs", "main_menu", "mode_select", "resume_draft")):
        draft_overlay = {"phase": "ENTERING", "cards": []}
    return {
        "running": running,
        "starting": starting,
        "advising_only": bool(snap.get("advising_only")) if running else False,
        "auto_battle": bool(snap.get("auto_battle", arena_cfg["auto_battle"])),
        "combat_strategy": str(snap.get("combat_strategy") or arena_cfg["combat_strategy"]),
        "stop_after_game": bool(snap.get("stop_after_game")) if running else False,
        "stage": stage,
        "stage_label": str(snap.get("stage_label") or "待机"),
        "stage_note": str(snap.get("stage_note") or ""),
        "arena_mode": str(snap.get("arena_mode") or arena_cfg["arena_mode"]),
        "draft_source": str(snap.get("draft_source") or arena_cfg["draft_source"]),
        "hero_class": str(snap.get("hero_class") or ""),
        "hero_class_zh": str(snap.get("hero_class_zh") or ""),
        "drafted_count": int(snap.get("drafted_count") or 0),
        "arena_wins": int(snap.get("arena_wins") or 0),
        "arena_losses": int(snap.get("arena_losses") or 0),
        "matches_played": int(snap.get("matches_played") or 0),
        "matches_won": int(snap.get("matches_won") or 0),
        "last_error": last_err,
        "stopped_reason": str(snap.get("stopped_reason") or ""),
        "draft_overlay": draft_overlay,
    }


def is_arena_automation_active() -> bool:
    """Zero-I/O check whether Arena automation (non-advising) is actively running or starting."""
    with _ARENA_LOCK:
        runner = _ARENA_RUNNER
        running = bool(_ARENA_THREAD is not None and _ARENA_THREAD.is_alive())
        starting = _ARENA_STARTING
    if not (running or starting):
        return False
    if runner is not None:
        try:
            snap = runner.snapshot()
            if isinstance(snap, dict) and snap.get("advising_only"):
                return False
        except Exception:
            pass
    return True


def _arena_ocr_status() -> dict[str, bool]:
    """Non-blocking snapshot of shared OCR engine readiness (never triggers cold load or heavy import)."""
    if sys.platform == "darwin":
        return {"ready": True, "warming": False}
    paddle_mod = sys.modules.get("hpc_strategies.hsbox.ocr.paddle_adapter")
    if paddle_mod is None:
        return {"ready": False, "warming": False}
    try:
        shared = paddle_mod.get_shared_ocr_adapter()
        ready = bool(shared.is_ready())
        warming = bool(shared.is_warming_up()) if not ready else False
        return {"ready": ready, "warming": warming}
    except Exception:
        return {"ready": False, "warming": False}


def _maybe_warm_arena_ocr_async() -> bool:
    """Warm up Windows PaddleOCR lazily when the user explicitly opens the Arena tab.

    Strictly skipped while Ladder automation/advisor is active so Ladder DOM mode keeps its
    minimal ~280MB memory footprint untouched.
    """
    if sys.platform != "win32":
        return False
    with state.CTRL.lock:
        if (
            state.CTRL.automation_thread is not None
            or state.CTRL.starting
            or state.CTRL.advisor is not None
        ):
            return False
    try:
        from hpc_strategies.hsbox.ocr.paddle_adapter import get_shared_ocr_adapter

        shared = get_shared_ocr_adapter()
        if shared.is_ready() or shared.is_warming_up():
            return False
        return bool(shared.warmup_async())
    except Exception:
        return False


def api_arena_status(*, warm_ocr: bool = False) -> dict[str, Any]:
    """Return full Arena cockpit snapshot (`/api/arena/status`)."""
    full_cfg = state.load_config()
    cfg = load_arena_config(full_cfg)
    _ensure_stats_warmed_async()
    if warm_ocr:
        _maybe_warm_arena_ocr_async()
    with _ARENA_LOCK:
        runner = _ARENA_RUNNER
        running = bool(_ARENA_THREAD is not None and _ARENA_THREAD.is_alive())
        starting = _ARENA_STARTING
        last_snap = _ARENA_LAST_SNAPSHOT
        last_err = _ARENA_LAST_ERROR
        warming = _STATS_WARMING

    live_snap = (
        runner.snapshot()
        if (running and runner is not None)
        else _passive_arena_log_snapshot(full_cfg, cfg, last_snap)
    )
    pub_stats = _combined_public_stats_dict(
        arena_mode=cfg["arena_mode"],
        draft_source=cfg["draft_source"],
        warming=warming,
    )
    return {
        "ok": True,
        "running": running,
        "starting": starting,
        "advising_only": bool(live_snap.get("advising_only")) if (running and live_snap) else False,
        "config": cfg,
        "capabilities": arena_capabilities(),
        "draft_source_options": draft_source_options(),
        "combat_strategy_options": combat_strategy_options(),
        "runner": live_snap,
        "public_stats": pub_stats,
        "ocr": _arena_ocr_status(),
        "last_error": last_err,
    }


def api_arena_save_config(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Persist Arena configuration under `ui_config.json["arena"]` (`/api/arena/config`)."""
    payload = body if isinstance(body, dict) else {}
    try:
        with state.CTRL.lock, cfg_mod._UI_CONFIG_LOCK:
            cfg, failed = cfg_mod._read_ui_config_file(state.CONFIG_PATH)
            if failed:
                return {"ok": False, "error": "无法读取现有配置，已保留原文件。"}
            clean = _sanitize_arena_config({**load_arena_config(cfg), **payload})
            cfg_mod.update_ui_config_keys({"arena": clean}, state.CONFIG_PATH)
    except Exception as exc:
        return {"ok": False, "error": f"保存竞技场配置失败：{exc}"}
    return {
        "ok": True,
        "config": clean,
        "message": "竞技场实测配置已保存",
    }


def api_arena_refresh_stats(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Force-refresh Firestone + HSReplay public Arena stats and update local cache (`/api/arena/stats/refresh`)."""
    del body
    cfg = load_arena_config()
    arena_mode = cfg["arena_mode"]
    hsr_feed = default_arena_stats_feed()
    fs_feed = default_firestone_arena_feed()

    parts: list[str] = []
    errors: list[str] = []
    try:
        fs_snap = fs_feed.refresh(arena_mode=arena_mode, force=True)
        parts.append(f"Firestone {len(fs_snap.pool_card_ids)} 卡")
    except Exception as exc:
        errors.append(f"Firestone: {exc}")

    try:
        hsr_snap = hsr_feed.refresh(force=True)
        parts.append(f"HSReplay {len(hsr_snap.pool_card_ids)} 卡/{len(hsr_snap.legendary_packages)} 包")
    except Exception as exc:
        errors.append(f"HSReplay: {exc}")

    pub_stats = _combined_public_stats_dict(
        arena_mode=arena_mode,
        draft_source=cfg["draft_source"],
        warming=False,
    )
    if parts:
        summary = " + ".join(parts)
        if errors:
            state.log("WARN", f"[竞技场] 已部分刷新公开胜率库：{summary}（失败：{'; '.join(errors)}）")
            return {
                "ok": True,
                "public_stats": pub_stats,
                "message": f"已部分刷新公开胜率库（{summary}）",
            }
        state.log("SYS", f"[竞技场] 已刷新双源公开竞技场胜率库：{summary}。")
        return {
            "ok": True,
            "public_stats": pub_stats,
            "message": f"已刷新公开胜率库（{summary}）",
        }
    err_msg = f"刷新公开竞技场数据失败：{'; '.join(errors)}"
    state.log("WARN", f"[竞技场] {err_msg}")
    return {
        "ok": False,
        "error": err_msg,
        "public_stats": pub_stats,
    }


def api_arena_start(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Start Arena automation or read-only Arena draft helper (`/api/arena/start`)."""
    global _ARENA_RUNNER, _ARENA_THREAD, _ARENA_STARTING, _ARENA_LAST_ERROR
    from . import automation

    payload = body if isinstance(body, dict) else {}
    advising_only = state.as_bool(payload.get("advising_only", False))

    # If a previous Arena runner was just cancelled (e.g. Ctrl+Q), wait briefly for teardown so instant restart succeeds.
    prev_stopping_thread: Optional[threading.Thread] = None
    with _ARENA_LOCK:
        if (
            _ARENA_THREAD is not None
            and _ARENA_THREAD.is_alive()
            and _ARENA_RUNNER is not None
            and _ARENA_RUNNER.stop_requested
        ):
            prev_stopping_thread = _ARENA_THREAD
    if prev_stopping_thread is not None:
        prev_stopping_thread.join(timeout=1.5)

    with state.CTRL.lock, _ARENA_LOCK:
        if state.CTRL.automation_thread is not None or state.CTRL.starting:
            return {"ok": False, "error": "天梯 AI 实测正在运行中，请先停止天梯实测。"}
        if state.CTRL.advisor is not None:
            return {"ok": False, "error": "天梯只读推理参考正在运行中，请先关闭只读参考。"}
        if _ARENA_STARTING or (_ARENA_THREAD is not None and _ARENA_THREAD.is_alive()):
            return {"ok": False, "error": "竞技场任务已经在运行中。"}

        if (state.CTRL.schedule.get("start") or state.ENTER_STATE.get("running")
                or state.RESTART_STATE.get("running") or resident.is_arm_running()
                or automation.manual_input_busy()):
            return {"ok": False, "error": "天梯定时任务或手动操作尚未结束，请先取消或等待完成。"}

        # Platform & rollout capability guards (checked on raw payload before coercion)
        caps = arena_capabilities()
        req_mode = str(payload.get("arena_mode") or "").strip().lower()
        if req_mode == "underground" and not caps["underground_enabled"]:
            return {"ok": False, "error": "地下竞技场暂不开放，当前仅支持普通竞技场。"}
        req_source = str(payload.get("draft_source") or "").strip().lower()
        if req_source == "hsbox" and not caps["hsbox_draft_enabled"]:
            return {"ok": False, "error": "macOS 端不支持网易炉石盒子，请改用多数据源加权、Firestone 或 HSReplay 公开数据。"}
        if not advising_only and "auto_battle" in payload and state.as_bool(payload.get("auto_battle")):
            if not caps["auto_battle_enabled"]:
                return {"ok": False, "error": "竞技场对局实测仅支持 Windows 端网易炉石盒子，当前仅支持选牌实测与只读选牌助手。"}

        # Start options are session-local. Only /arena/config can grant ticket consent.
        cfg = state.load_config()
        saved = load_arena_config(cfg)
        arena_cfg = _sanitize_arena_config({**saved, **payload})
        if arena_cfg["auto_new_ticket"] and (
            not saved["auto_new_ticket"] or arena_cfg["arena_mode"] != saved["arena_mode"]
        ):
            return {"ok": False, "error": "当前模式的通票入场尚未授权，请先保存竞技场模式和通票设置。"}
        if arena_cfg["auto_buy_ticket_gold"] and (
            not saved["auto_buy_ticket_gold"] or arena_cfg["arena_mode"] != saved["arena_mode"]
        ):
            return {"ok": False, "error": "当前模式的金币购票尚未授权，请先保存金币购票设置。"}

        name = str(cfg.get("name") or "").strip()
        log_root = str(cfg.get("log_root") or "").strip()

        # When auto_battle is active in operation mode, Power.log & BattleTag are required for combat FSM
        if not advising_only and arena_cfg["auto_battle"]:
            if not name:
                return {"ok": False, "error": "开启「选牌 + 对局实测」前，请先填写并保存战网昵称。"}
            if not log_root:
                return {"ok": False, "error": "开启「选牌 + 对局实测」前，请先填写炉石日志目录。"}
            if not os.path.isdir(log_root):
                return {"ok": False, "error": f"炉石日志目录不存在：{log_root}"}

        if not advising_only and arena_cfg["auto_battle"]:
            req_combat = str(payload.get("combat_strategy") or "").strip()
            valid_combat_keys = {item["key"] for item in combat_strategy_options()}
            check_combat = req_combat or arena_cfg["combat_strategy"]
            if check_combat not in valid_combat_keys:
                return {
                    "ok": False,
                    "error": f"所选竞技场策略当前不可用或未挂载：{check_combat}，竞技场对局实测仅支持网易炉石盒子 DOM。",
                }

        if not advising_only and sys.platform == "win32" and not state.IS_ADMIN:
            hs_elev = state.is_process_elevated("Hearthstone.exe")
            box_elev = state.is_process_elevated("HSAng.exe")
            if hs_elev is True:
                return {
                    "ok": False,
                    "need_elevation": True,
                    "error": "检测到《炉石传说》正以管理员身份运行，受 Windows UIPI 限制，请先以管理员身份重启客户端后再开始竞技场实测。",
                }
            if arena_cfg["auto_battle"] and arena_cfg["combat_strategy"] == "hsbox" and box_elev is True:
                return {
                    "ok": False,
                    "need_elevation": True,
                    "error": "网易炉石盒子（HSAng.exe）以管理员权限运行，请以管理员身份重启客户端后再使用盒子策略。",
                }

        if (
            not advising_only
            and arena_cfg["auto_battle"]
            and arena_cfg["combat_strategy"] == "hsbox"
            and sys.platform == "win32"
        ):
            from hpc_strategies.hsbox.box_api.health import box_queue_gate_error

            err = box_queue_gate_error(
                force=True,
                missing_grace_sec=0.0,
                hung_grace_sec=0.0,
                cdp_grace_sec=3.0,
            )
            if err:
                return {"ok": False, "error": err}
            if cfg_mod.box_dom_settings().get("enabled"):
                box_st = settings.cached_box_status(force=True)
                if not box_st.get("cdp_ready"):
                    state.log(
                        "WARN",
                        "[竞技场] 炉石盒子正在运行但 DOM 通道未监听，建议点「启动盒子」以 DOM 模式重启，否则将回退 OCR 识别。",
                    )

        if name or log_root:
            try:
                state.apply_constants(name, log_root)
            except Exception:
                pass

        audit_stamp = time.strftime("%Y%m%d_%H%M%S")
        audit_prefix = "arena_draft_advise" if advising_only else "arena_draft"
        draft_audit_path = os.path.join(state.ROOT, "logs", f"{audit_prefix}_{audit_stamp}.jsonl")
        run_cfg = ArenaRunConfig(
            arena_mode=arena_cfg["arena_mode"],
            draft_source=str(arena_cfg["draft_source"]),
            auto_battle=bool(arena_cfg["auto_battle"]),
            auto_new_ticket=bool(arena_cfg["auto_new_ticket"]),
            auto_buy_ticket_gold=bool(arena_cfg["auto_buy_ticket_gold"]),
            combat_strategy=str(arena_cfg["combat_strategy"]),
            advising_only=advising_only,
            draft_audit_path=draft_audit_path,
            log_root=log_root if (log_root and os.path.isdir(log_root)) else "",
            player_name=name,
        )
        runner = ArenaAutomationRunner(
            run_cfg,
            logger=lambda lvl, msg: state.log(lvl, msg),
        )
        if not advising_only:
            from hpc_operator.actuator import battle_entry
            battle_entry.clear_cancel()
        _ARENA_RUNNER = runner
        _ARENA_LAST_ERROR = None
        _ARENA_STARTING = True

    def _worker() -> None:
        global _ARENA_THREAD, _ARENA_STARTING, _ARENA_LAST_SNAPSHOT, _ARENA_LAST_ERROR
        com_ready = False
        if sys.platform == "win32":
            try:
                import pythoncom

                pythoncom.CoInitialize()
                com_ready = True
            except Exception:
                pass
        with _ARENA_LOCK:
            _ARENA_STARTING = False
        try:
            final_snap = runner.run()
            with _ARENA_LOCK:
                _ARENA_LAST_SNAPSHOT = final_snap
        except Exception as exc:
            tb = traceback.format_exc()
            hs_logging.log_exception("竞技场线程未捕获异常", emit_fn=state.log)
            for ln in tb.rstrip().splitlines():
                state.log("ERROR", "  " + ln)
            with _ARENA_LOCK:
                _ARENA_LAST_ERROR = f"竞技场运行异常：{exc}"
                _ARENA_LAST_SNAPSHOT = runner.snapshot()
        finally:
            if not advising_only:
                state.stdout_capture_stop()
                try:
                    hs_logging.flush_runtime_log()
                except Exception:
                    pass
                snap = runner.snapshot()
                arena_summary = {
                    "mode": "arena",
                    "arena_mode": str(snap.get("arena_mode") or arena_cfg["arena_mode"]),
                    "draft_source": str(snap.get("draft_source") or arena_cfg["draft_source"]),
                    "auto_battle": bool(snap.get("auto_battle")),
                    "picks_made": int(snap.get("picks_made") or 0),
                    "games": int(snap.get("matches_played") or 0),
                    "wins": int(snap.get("matches_won") or 0),
                    "arena_wins": int(snap.get("arena_wins") or 0),
                    "arena_losses": int(snap.get("arena_losses") or 0),
                    "stopped_reason": str(snap.get("stopped_reason") or ""),
                }
                audit_note = ""
                if int(snap.get("draft_audit_count") or 0) > 0 and snap.get("draft_audit_path"):
                    audit_note = f"，多源选牌对照日志：{os.path.basename(str(snap['draft_audit_path']))}（{int(snap['draft_audit_count'])} 条）"
                state.log(
                    "SYS",
                    f"[竞技场] 会话结束：选牌 {arena_summary['picks_made']} 次，"
                    f"对局 {arena_summary['games']} 场（胜 {arena_summary['wins']} 场，"
                    f"当前轮次 {arena_summary['arena_wins']}胜{arena_summary['arena_losses']}负{audit_note}）。",
                )
                state.flush_battle_blocks()
                try:
                    from hpc_operator.core.bootstrap.logging_setup import get_runtime

                    get_runtime(state.ROOT).end_session(
                        reason=arena_summary["stopped_reason"] or "stopped",
                        summary=arena_summary,
                    )
                except Exception:
                    pass
            with _ARENA_LOCK:
                _ARENA_THREAD = None
                _ARENA_STARTING = False
            if com_ready:
                try:
                    import pythoncom

                    pythoncom.CoUninitialize()
                except Exception:
                    pass

    captured = False
    session_started = False
    try:
        _ensure_stats_warmed_async()
        if not state.CTRL.hotkey_registered:
            automation.register_hotkey()
        if not advising_only:
            resident.note_automation_started()
            settings.stop_calibration()
            state.ensure_macos_awake()
            try:
                hs_logging.configure_logging()
            except Exception:
                pass
            session_stamp = state.begin_battle_session()
            session_started = True
            try:
                from hpc_operator.core.adapters.diag import context as _diag_ctx

                _diag_ctx.set(
                    strategy=f"arena:{arena_cfg['combat_strategy']}",
                    box_mode="dom" if cfg_mod.box_dom_settings().get("enabled") else "ocr",
                )
            except Exception:
                pass
            state.log(
                "SYS",
                f"[竞技场] 会话启动（{session_stamp or 'arena'}）："
                f"模式={'地下' if arena_cfg['arena_mode'] == 'underground' else '普通'}，"
                f"选牌={arena_cfg['draft_source']}，"
                f"对局实测={'开' if arena_cfg['auto_battle'] else '关'}，"
                f"连续入场={'开' if arena_cfg['auto_new_ticket'] else '关'}。",
            )
            state.stdout_capture_start()
            captured = True
        t = threading.Thread(target=_worker, name="hs-arena", daemon=True)
        with _ARENA_LOCK:
            _ARENA_THREAD = t
        t.start()
    except Exception as exc:
        if captured:
            state.stdout_capture_stop()
        if session_started:
            state.flush_battle_blocks()
            try:
                from hpc_operator.core.bootstrap.logging_setup import get_runtime

                get_runtime(state.ROOT).end_session(
                    reason="start_failed",
                    summary={"mode": "arena", "error": str(exc)},
                )
            except Exception:
                pass
        with _ARENA_LOCK:
            _ARENA_THREAD = None
            _ARENA_RUNNER = None
            _ARENA_STARTING = False
            _ARENA_LAST_ERROR = f"竞技场启动失败：{exc}"
        return {"ok": False, "error": _ARENA_LAST_ERROR}

    mode_label = "地下竞技场" if arena_cfg["arena_mode"] == "underground" else "普通竞技场"
    msg = (
        f"已开启竞技场只读选牌助手（{mode_label}）"
        if advising_only
        else (
            f"已启动竞技场选牌与对局实测（{mode_label}）"
            if arena_cfg["auto_battle"]
            else f"已启动竞技场选牌实测（{mode_label}）"
        )
    )
    return {"ok": True, "message": msg, "status": api_arena_status()}


def api_arena_stop(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Stop Arena automation or toggle stop-after-game (`/api/arena/stop`)."""
    payload = body if isinstance(body, dict) else {}
    mode = str(payload.get("mode") or "now").strip()

    with _ARENA_LOCK:
        runner = _ARENA_RUNNER
        worker_thread = _ARENA_THREAD
        running = is_arena_busy()

    if not running or runner is None:
        if mode == "now":
            return {"ok": True, "message": "竞技场任务已停止"}
        return {"ok": False, "error": "当前没有正在运行的竞技场任务。"}

    if mode == "after_game":
        runner.request_stop_after_game(True)
        state.log("WARN", "[竞技场] 已设置：当前竞技场对局结束后停止。")
        return {"ok": True, "message": "已设置本局竞技场对局结束后停止"}

    if mode == "cancel_after_game":
        runner.request_stop_after_game(False)
        state.log("SYS", "[竞技场] 已取消本局后停止，竞技场实测将继续运行。")
        return {"ok": True, "message": "已取消本局后停止"}

    _interrupt_arena_runner(runner, reason="user_immediate")
    state.log("WARN", "[竞技场] 已发送立即停止指令。")
    if worker_thread is not None and worker_thread is not threading.current_thread():
        worker_thread.join(timeout=1.8)
    return {"ok": True, "message": "已停止竞技场任务" if not is_arena_busy() else "正在停止竞技场任务…"}


def _interrupt_arena_runner(runner: ArenaAutomationRunner, *, reason: str) -> None:
    try:
        runner.request_stop(reason=reason)
    except Exception as exc:
        state.log("WARN", f"竞技场战斗停止信号发送失败：{exc}")
    if not runner.config.advising_only:
        try:
            battle_entry = sys.modules.get("hpc_operator.actuator.battle_entry")
            if battle_entry is not None:
                battle_entry.request_cancel()
        except Exception as exc:
            state.log("WARN", f"竞技场启动流程取消失败：{exc}")


def cancel_arena_if_running(reason: str = "user_cancel") -> Optional[str]:
    """Emergency cancel hook called by `/api/cancel` (`Ctrl+Q`) and graceful shutdown."""
    with _ARENA_LOCK:
        runner = _ARENA_RUNNER
        if not is_arena_busy() or runner is None:
            return None
        advising_only = bool(runner.config.advising_only)
        _interrupt_arena_runner(runner, reason=reason)
    return "竞技场只读选牌助手" if advising_only else "竞技场 AI 实测"
