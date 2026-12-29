# -*- coding: utf-8 -*-
"""Zero-leak SQLite WAL persistent stats store for pure-log Deck Tracker history.

Stores:
1. `tracker_matches`: every completed Constructed / Arena match observed by the tracker
   (deduplicated by `match_key`), powering KPIs & 11x11 class matchup winrate matrix.
2. `tracker_arena_runs`: personal Arena run summaries keyed by `draft_deck_id`
   (hero class, wins/losses, drafted cards, mana curve, avg score).
"""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Optional

from hpc_operator.paths import resolve_runtime_dir

CLASS_ZH_MAP: dict[str, str] = {
    "DEATHKNIGHT": "死亡骑士",
    "DEMONHUNTER": "恶魔猎手",
    "DRUID": "德鲁伊",
    "HUNTER": "猎人",
    "MAGE": "法师",
    "PALADIN": "圣骑士",
    "PRIEST": "牧师",
    "ROGUE": "潜行者",
    "SHAMAN": "萨满祭司",
    "WARLOCK": "术士",
    "WARRIOR": "战士",
    "UNKNOWN": "未知",
}

CLASS_SHORT_ZH: dict[str, str] = {
    "DEATHKNIGHT": "死骑",
    "DEMONHUNTER": "瞎子",
    "DRUID": "德鲁伊",
    "HUNTER": "猎人",
    "MAGE": "法师",
    "PALADIN": "圣骑",
    "PRIEST": "牧师",
    "ROGUE": "潜行者",
    "SHAMAN": "萨满",
    "WARLOCK": "术士",
    "WARRIOR": "战士",
}

ALL_11_CLASSES: tuple[str, ...] = (
    "DEATHKNIGHT",
    "MAGE",
    "WARLOCK",
    "WARRIOR",
    "HUNTER",
    "SHAMAN",
    "PALADIN",
    "ROGUE",
    "DRUID",
    "PRIEST",
    "DEMONHUNTER",
)


class TrackerStatsStore:
    """Thread-safe, short-lived-connection SQLite WAL store for tracker analytics."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._db_path = Path(db_path) if db_path is not None else (resolve_runtime_dir() / "tracker_stats.sqlite3")
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path), timeout=8.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            with closing(self._connect()) as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS tracker_matches (
                        match_key TEXT PRIMARY KEY,
                        played_at REAL NOT NULL,
                        game_mode TEXT NOT NULL,
                        game_type TEXT NOT NULL DEFAULT '',
                        format_type TEXT NOT NULL DEFAULT '',
                        my_class TEXT NOT NULL,
                        oppo_class TEXT NOT NULL,
                        deck_name TEXT NOT NULL DEFAULT '',
                        deck_code TEXT NOT NULL DEFAULT '',
                        oppo_archetype TEXT NOT NULL DEFAULT '',
                        result TEXT NOT NULL,
                        going_first INTEGER,
                        turns INTEGER NOT NULL DEFAULT 0,
                        duration_sec INTEGER NOT NULL DEFAULT 0,
                        draft_deck_id TEXT NOT NULL DEFAULT '',
                        sample_match_id TEXT NOT NULL DEFAULT '',
                        build_number INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS idx_tm_played_at ON tracker_matches(played_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_tm_mode ON tracker_matches(game_mode);
                    CREATE INDEX IF NOT EXISTS idx_tm_classes ON tracker_matches(my_class, oppo_class);

                    CREATE TABLE IF NOT EXISTS tracker_arena_runs (
                        draft_deck_id TEXT PRIMARY KEY,
                        updated_at REAL NOT NULL,
                        created_at REAL NOT NULL,
                        arena_mode TEXT NOT NULL DEFAULT 'normal',
                        hero_class TEXT NOT NULL,
                        wins INTEGER NOT NULL DEFAULT 0,
                        losses INTEGER NOT NULL DEFAULT 0,
                        avg_score REAL NOT NULL DEFAULT 0.0,
                        deck_code TEXT NOT NULL DEFAULT '',
                        drafted_cards_json TEXT NOT NULL DEFAULT '[]',
                        mana_curve_json TEXT NOT NULL DEFAULT '{}'
                    );
                    CREATE INDEX IF NOT EXISTS idx_tar_updated ON tracker_arena_runs(updated_at DESC);
                    """
                )
                cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(tracker_matches)").fetchall()}
                if "sample_match_id" not in cols:
                    conn.execute("ALTER TABLE tracker_matches ADD COLUMN sample_match_id TEXT NOT NULL DEFAULT ''")
                if "build_number" not in cols:
                    conn.execute("ALTER TABLE tracker_matches ADD COLUMN build_number INTEGER NOT NULL DEFAULT 0")
                conn.commit()

    def record_match(self, record: dict[str, Any]) -> bool:
        """Upsert one completed match record."""
        key = str(record.get("match_key") or "").strip()
        result = str(record.get("result") or "").upper()
        if not key or result not in ("WON", "LOST", "TIED"):
            return False
        with self._lock:
            with closing(self._connect()) as conn:
                conn.execute(
                    """
                    INSERT INTO tracker_matches (
                        match_key, played_at, game_mode, game_type, format_type,
                        my_class, oppo_class, deck_name, deck_code, oppo_archetype,
                        result, going_first, turns, duration_sec, draft_deck_id, sample_match_id, build_number
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(match_key) DO UPDATE SET
                        result=excluded.result,
                        oppo_archetype=CASE WHEN excluded.oppo_archetype != '' THEN excluded.oppo_archetype ELSE tracker_matches.oppo_archetype END,
                        turns=MAX(tracker_matches.turns, excluded.turns),
                        duration_sec=MAX(tracker_matches.duration_sec, excluded.duration_sec),
                        sample_match_id=CASE WHEN excluded.sample_match_id != '' THEN excluded.sample_match_id ELSE tracker_matches.sample_match_id END,
                        build_number=CASE WHEN excluded.build_number > 0 THEN excluded.build_number ELSE tracker_matches.build_number END
                    """,
                    (
                        key,
                        float(record.get("played_at") or time.time()),
                        str(record.get("game_mode") or "constructed"),
                        str(record.get("game_type") or ""),
                        str(record.get("format_type") or ""),
                        str(record.get("my_class") or "UNKNOWN").upper(),
                        str(record.get("oppo_class") or "UNKNOWN").upper(),
                        str(record.get("deck_name") or "")[:120],
                        str(record.get("deck_code") or "")[:400],
                        str(record.get("oppo_archetype") or "")[:120],
                        result,
                        None if record.get("going_first") is None else (1 if record.get("going_first") else 0),
                        max(0, int(record.get("turns") or 0)),
                        max(0, int(record.get("duration_sec") or 0)),
                        str(record.get("draft_deck_id") or "")[:64],
                        str(record.get("sample_match_id") or "")[:80],
                        max(0, int(record.get("build_number") or 0)),
                    ),
                )
                conn.commit()
        return True

    def link_sample_match_id(
        self, match_key: str, sample_match_id: str, *, allow_clear: bool = False
    ) -> bool:
        """Bind (or clear when `allow_clear=True`) a SampleLibrary `match_id` onto an existing tracker match row."""
        k = str(match_key or "").strip()
        sid = str(sample_match_id or "").strip()
        if not k or (not sid and not allow_clear):
            return False
        with self._lock:
            with closing(self._connect()) as conn:
                cur = conn.execute(
                    "UPDATE tracker_matches SET sample_match_id = ? WHERE match_key = ?",
                    (sid[:80], k),
                )
                conn.commit()
                return (cur.rowcount or 0) > 0

    def upsert_arena_run(self, run: dict[str, Any]) -> bool:
        """Upsert an observed personal Arena run from `Arena.log`."""
        did = str(run.get("draft_deck_id") or "").strip()
        cls = str(run.get("hero_class") or "").strip().upper()
        if not did or not cls:
            return False
        now = time.time()
        cards_json = json.dumps(list(run.get("drafted_cards") or ())[:40], ensure_ascii=False)
        curve_json = json.dumps(dict(run.get("mana_curve") or {}), ensure_ascii=False)
        with self._lock:
            with closing(self._connect()) as conn:
                conn.execute(
                    """
                    INSERT INTO tracker_arena_runs (
                        draft_deck_id, updated_at, created_at, arena_mode, hero_class,
                        wins, losses, avg_score, deck_code, drafted_cards_json, mana_curve_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(draft_deck_id) DO UPDATE SET
                        updated_at=excluded.updated_at,
                        hero_class=CASE WHEN excluded.hero_class != '' THEN excluded.hero_class ELSE tracker_arena_runs.hero_class END,
                        wins=MAX(tracker_arena_runs.wins, excluded.wins),
                        losses=MAX(tracker_arena_runs.losses, excluded.losses),
                        avg_score=CASE WHEN excluded.avg_score > 0 THEN excluded.avg_score ELSE tracker_arena_runs.avg_score END,
                        deck_code=CASE WHEN excluded.deck_code != '' THEN excluded.deck_code ELSE tracker_arena_runs.deck_code END,
                        drafted_cards_json=CASE WHEN length(excluded.drafted_cards_json) > 4 THEN excluded.drafted_cards_json ELSE tracker_arena_runs.drafted_cards_json END,
                        mana_curve_json=CASE WHEN length(excluded.mana_curve_json) > 4 THEN excluded.mana_curve_json ELSE tracker_arena_runs.mana_curve_json END
                    """,
                    (
                        did,
                        now,
                        float(run.get("created_at") or now),
                        str(run.get("arena_mode") or "normal"),
                        cls,
                        max(0, int(run.get("wins") or 0)),
                        max(0, int(run.get("losses") or 0)),
                        round(float(run.get("avg_score") or 0.0), 1),
                        str(run.get("deck_code") or "")[:400],
                        cards_json,
                        curve_json,
                    ),
                )
                conn.commit()
        return True

    def clear_history(self) -> dict[str, int]:
        with self._lock:
            with closing(self._connect()) as conn:
                m_cnt = conn.execute("DELETE FROM tracker_matches").rowcount
                r_cnt = conn.execute("DELETE FROM tracker_arena_runs").rowcount
                conn.commit()
        return {"deleted_matches": int(m_cnt or 0), "deleted_runs": int(r_cnt or 0)}

    def dashboard_snapshot(
        self,
        *,
        mode: str = "all",
        deck_name: str = "",
        days: int = 0,
        patch_only: bool = False,
        build_number: int = 0,
        sample_stats: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Build KPIs, 11-class matchup winrate matrix, recent matches, and Arena runs."""
        with self._lock:
            with closing(self._connect()) as conn:
                builds_rows = conn.execute(
                    "SELECT DISTINCT build_number FROM tracker_matches WHERE build_number > 0 ORDER BY build_number DESC"
                ).fetchall()
        available_builds = [int(r["build_number"]) for r in builds_rows if int(r["build_number"] or 0) > 0]
        latest_build = available_builds[0] if available_builds else 0
        target_build = int(build_number or 0) if int(build_number or 0) > 0 else (latest_build if patch_only else 0)

        where = ["1=1"]
        params: list[Any] = []
        mode_l = str(mode or "all").strip().lower()
        if mode_l in ("constructed", "standard", "wild"):
            # Strictly isolate Ranked/Casual Constructed from Practice (GT_VS_AI), Friendly, & Tavern Brawl
            where.append("game_mode = 'constructed'")
            if mode_l == "standard":
                where.append("(format_type = 'FT_STANDARD' OR format_type = '')")
            elif mode_l == "wild":
                where.append("format_type = 'FT_WILD'")
        elif mode_l == "arena":
            where.append("game_mode = 'arena'")
        elif mode_l in ("practice", "friendly", "brawl"):
            where.append("game_mode = ?")
            params.append(mode_l)
        else:
            # In 'all' competitive overview, exclude AI Practice & Friendly sparring from polluting ladder winrates
            where.append("game_mode NOT IN ('practice', 'friendly', 'spectator')")
        if deck_name and deck_name != "all":
            where.append("deck_name = ?")
            params.append(deck_name)
        if days and int(days) > 0:
            where.append("played_at >= ?")
            params.append(time.time() - int(days) * 86400.0)
        if target_build > 0:
            where.append("build_number = ?")
            params.append(target_build)

        with self._lock:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    f"SELECT * FROM tracker_matches WHERE {' AND '.join(where)} ORDER BY played_at DESC LIMIT 2000",
                    params,
                ).fetchall()
                all_decks_rows = conn.execute(
                    "SELECT DISTINCT deck_name FROM tracker_matches WHERE deck_name != '' AND game_mode NOT IN ('practice', 'friendly', 'spectator') ORDER BY deck_name"
                ).fetchall()
                runs_rows = conn.execute(
                    "SELECT * FROM tracker_arena_runs ORDER BY updated_at DESC LIMIT 50"
                ).fetchall()

        total_matches = len(rows)
        constructed_rows = [r for r in rows if r["game_mode"] == "constructed"]
        arena_rows = [r for r in rows if r["game_mode"] == "arena"]

        c_wins = sum(1 for r in constructed_rows if r["result"] == "WON")
        c_first = [r for r in constructed_rows if r["going_first"] == 1]
        c_second = [r for r in constructed_rows if r["going_first"] == 0]
        c_first_wr = round(100.0 * sum(1 for r in c_first if r["result"] == "WON") / len(c_first), 1) if c_first else None
        c_second_wr = round(100.0 * sum(1 for r in c_second if r["result"] == "WON") / len(c_second), 1) if c_second else None
        c_wr = round(100.0 * c_wins / len(constructed_rows), 1) if constructed_rows else None

        # Arena runs KPIs
        arena_runs: list[dict[str, Any]] = []
        for rr in runs_rows:
            try:
                cards = json.loads(rr["drafted_cards_json"] or "[]")
            except Exception:
                cards = []
            try:
                curve = json.loads(rr["mana_curve_json"] or "{}")
            except Exception:
                curve = {}
            cls = str(rr["hero_class"] or "UNKNOWN").upper()
            arena_runs.append({
                "draft_deck_id": str(rr["draft_deck_id"]),
                "updated_at": float(rr["updated_at"]),
                "created_at": float(rr["created_at"]),
                "arena_mode": str(rr["arena_mode"] or "normal"),
                "hero_class": cls,
                "hero_class_zh": CLASS_ZH_MAP.get(cls, cls),
                "wins": int(rr["wins"] or 0),
                "losses": int(rr["losses"] or 0),
                "avg_score": round(float(rr["avg_score"] or 0.0), 1),
                "deck_code": str(rr["deck_code"] or ""),
                "drafted_count": len(cards),
                "drafted_cards": cards,
                "mana_curve": curve,
            })

        avg_arena_wins = round(sum(r["wins"] for r in arena_runs) / len(arena_runs), 1) if arena_runs else None
        best_arena_wins = max((r["wins"] for r in arena_runs), default=0)

        # Build deck × opponent-class winrate heatmap matrix
        row_buckets: dict[str, dict[str, Any]] = {}
        for r in rows:
            label = str(r["deck_name"] or "").strip() or (
                f"竞技场 · {CLASS_ZH_MAP.get(str(r['my_class']).upper(), r['my_class'])}"
                if r["game_mode"] == "arena"
                else CLASS_ZH_MAP.get(str(r["my_class"]).upper(), r["my_class"])
            )
            b = row_buckets.setdefault(
                label,
                {
                    "row_key": label,
                    "my_class": str(r["my_class"] or "UNKNOWN").upper(),
                    "wins": 0,
                    "losses": 0,
                    "vs": {},
                },
            )
            is_win = r["result"] == "WON"
            is_loss = r["result"] == "LOST"
            if is_win:
                b["wins"] += 1
            elif is_loss:
                b["losses"] += 1
            ocls = str(r["oppo_class"] or "UNKNOWN").upper()
            if ocls in ALL_11_CLASSES:
                cell = b["vs"].setdefault(ocls, {"wins": 0, "losses": 0})
                if is_win:
                    cell["wins"] += 1
                elif is_loss:
                    cell["losses"] += 1

        matrix_rows = sorted(row_buckets.values(), key=lambda x: (x["wins"] + x["losses"]), reverse=True)[:12]
        for mr in matrix_rows:
            tot = mr["wins"] + mr["losses"]
            mr["total"] = tot
            mr["win_rate"] = round(100.0 * mr["wins"] / tot, 1) if tot > 0 else None
            for ocls, cell in mr["vs"].items():
                ct = cell["wins"] + cell["losses"]
                cell["total"] = ct
                cell["win_rate"] = round(100.0 * cell["wins"] / ct, 1) if ct > 0 else None

        def _localize_arch(raw_arch: Any, raw_oppo_cls: Any) -> str:
            txt = str(raw_arch or "").strip()
            if not txt or not txt.isascii():
                return txt
            try:
                from .archetype import _translate_archetype_slug_zh

                zh_name, _ = _translate_archetype_slug_zh(txt, str(raw_oppo_cls or "").upper())
                return zh_name or txt
            except Exception:
                return txt

        recent_matches = [
            {
                "match_key": str(r["match_key"]),
                "played_at": float(r["played_at"]),
                "game_mode": str(r["game_mode"]),
                "format_type": str(r["format_type"]),
                "my_class": str(r["my_class"]),
                "my_class_zh": CLASS_ZH_MAP.get(str(r["my_class"]).upper(), str(r["my_class"])),
                "oppo_class": str(r["oppo_class"]),
                "oppo_class_zh": CLASS_ZH_MAP.get(str(r["oppo_class"]).upper(), str(r["oppo_class"])),
                "deck_name": str(r["deck_name"]),
                "oppo_archetype": _localize_arch(r["oppo_archetype"], r["oppo_class"]),
                "result": str(r["result"]),
                "going_first": None if r["going_first"] is None else bool(r["going_first"]),
                "turns": int(r["turns"] or 0),
                "duration_sec": int(r["duration_sec"] or 0),
                "sample_match_id": str(r["sample_match_id"] or ""),
                "build_number": int(r["build_number"] or 0) if "build_number" in r.keys() else 0,
            }
            for r in rows[:30]
        ]

        return {
            "ok": True,
            "current_build": latest_build,
            "active_build_filter": target_build,
            "available_builds": available_builds,
            "kpis": {
                "total_matches": total_matches,
                "constructed_matches": len(constructed_rows),
                "arena_matches": len(arena_rows),
                "constructed_win_rate": c_wr,
                "going_first_win_rate": c_first_wr,
                "going_second_win_rate": c_second_wr,
                "arena_avg_wins": avg_arena_wins,
                "arena_best_wins": best_arena_wins,
                "arena_runs_count": len(arena_runs),
                "archived_samples": int((sample_stats or {}).get("total_matches") or 0),
                "hard_samples": int(
                    (sample_stats or {}).get("hard_case_matches")
                    or (sample_stats or {}).get("hard_cases_count")
                    or 0
                ),
            },
            "deck_options": [str(r["deck_name"]) for r in all_decks_rows if r["deck_name"]],
            "matrix_classes": [
                {"code": c, "label": CLASS_SHORT_ZH.get(c, c), "label_full": CLASS_ZH_MAP.get(c, c)}
                for c in ALL_11_CLASSES
            ],
            "matrix_rows": matrix_rows,
            "arena_runs": arena_runs,
            "recent_matches": recent_matches,
        }
