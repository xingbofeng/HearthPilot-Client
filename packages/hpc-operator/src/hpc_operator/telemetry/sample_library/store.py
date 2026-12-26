# -*- coding: utf-8 -*-
r"""Zero-leak, bounded-memory trajectory & hard-case sample library store.

Architecture & Memory Safety Guarantees:
1. Streaming Per-Step Disk Staging:
   - Live matches NEVER accumulate `steps` lists in RAM. Each step is serialized to compact
     JSON (`<= 64 KB`), sanitized of all domain object references (`StrategyState`, `LogState`),
     and appended to `staging/<match_id>.steps.jsonl` via a short-lived context-managed file
     handle (0 open FDs at rest, 0 FD leaks on crash or thread exit).
   - Hard step ceiling `MAX_STEPS_PER_MATCH = 400` prevents unbounded disk growth on stuck turns.
2. Zstandard Streaming Archival + SQLite WAL Index:
   - On match completion (or match generation switch / idle timeout / startup orphan sweep),
     `staging/<match_id>.steps.jsonl` is stream-compressed in 64 KB chunks into
     `matches/<match_id>/steps.jsonl.zst` (or `.jsonl.gz` fallback) and indexed in
     `index.sqlite3` (WAL mode, short-lived `closing()` connections, $O(\log N)$ pagination & card search).
3. Dual-Threshold Automatic Ring-Quota Eviction:
   - Enforces `max_unstarred_matches` (default 500) and `max_total_mb` (default 250 MB).
   - Oldest unstarred & non-benchmark matches are pruned automatically; `starred=1` and
     `in_benchmark=1` samples are strictly protected.
"""

from __future__ import annotations

import atexit
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import threading
import time
from typing import Any, Iterable, Optional
import uuid
import zipfile

from hpc_operator.core.adapters.legacy.card_queries import card_name
from hpc_operator.paths import resolve_runtime_dir

from .redaction import SampleRedactor, verify_text_redacted
from .snapshot import (
    CLASS_LABELS_ZH,
    infer_archetype_from_seen_cards,
    lookup_builtin_deck_fallback,
    resolve_hero_class,
    sanitize_json_primitives,
)

try:
    import zstandard as _zstd  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    _zstd = None

MAX_STEPS_PER_MATCH = 400
MAX_STEP_BYTES = 65_536
MAX_ANOMALIES_PER_MATCH = 32
MAX_TRACKED_CARDS_PER_SIDE = 128
MAX_QUALITY_TAGS = 16
IDLE_MATCH_FINALIZE_SECONDS = 2700.0  # 45 minutes
DEFAULT_MAX_UNSTARRED_MATCHES = 500
DEFAULT_MAX_TOTAL_MB = 250.0

ATTRIBUTION_LABELS: dict[str, str] = {
    "": "未归因",
    "strategy_value": "策略估值 / 搜索预算不足",
    "simulator_rule": "FasterStone 模拟器规则偏差",
    "log_parser": "Power.log 状态机解析偏差",
    "box_ocr_dom": "外部参考源推荐 / 识别偏差",
}

CHANNEL_LABELS: dict[str, str] = {
    "hearthpilot": "HearthPilot 神经搜索",
    "hsbox": "炉石盒子参考源",
    "sdk": "自定义 / 内置规则策略",
    "offline_import": "Power.log 离线回放导入",
}


def _safe_card_zh(cid: str) -> str:
    s = str(cid or "").strip()
    if not s:
        return ""
    try:
        return str(card_name(s) or s)[:80]
    except Exception:
        return s[:80]


def _make_match_id(ts: Optional[float] = None) -> str:
    now = ts if ts is not None else time.time()
    stamp = datetime.fromtimestamp(now).strftime("%Y%m%d_%H%M%S")
    return f"m_{stamp}_{uuid.uuid4().hex[:6]}"


@dataclass
class ActiveMatchBuffer:
    """Strictly bounded scalar metadata for one in-progress match (zero step list in RAM)."""

    match_id: str
    session_key: str
    staging_path: Path
    meta_staging_path: Path
    started_at: float
    updated_at: float
    channel: str = "hearthpilot"
    source_mode: str = "auto"
    strategy_key: str = ""
    strategy_label: str = ""
    model_name: str = ""
    game_mode: str = "standard"
    my_class: str = "UNKNOWN"
    my_class_zh: str = "未知"
    opp_class: str = "UNKNOWN"
    opp_class_zh: str = "未知"
    my_deck_name: str = ""
    my_deck_code: str = ""
    going_first: Optional[bool] = None
    turns: int = 0
    steps_count: int = 0
    step_cap_reached: bool = False
    last_dedup_key: Optional[tuple[Any, ...]] = None
    min_winrate: Optional[float] = None
    max_winrate: Optional[float] = None
    final_winrate: Optional[float] = None
    prev_winrate: Optional[float] = None
    prev_winrate_turn: int = 0
    max_winrate_drop: float = 0.0
    max_drop_turn: int = 0
    max_drop_step: int = 0
    anomaly_count: int = 0
    anomalies: list[dict[str, Any]] = field(default_factory=list)
    quality_tags: set[str] = field(default_factory=set)
    own_seen_cards: set[str] = field(default_factory=set)
    opp_seen_cards: set[str] = field(default_factory=set)
    played_cards: set[str] = field(default_factory=set)
    observed_player_names: set[str] = field(default_factory=set)
    concede_reason: str = ""
    _redactor_cache_key: Optional[frozenset[str]] = field(default=None, repr=False, compare=False)
    _redactor_cache: Optional[SampleRedactor] = field(default=None, repr=False, compare=False)

    def get_redactor(self) -> SampleRedactor:
        key = frozenset(self.observed_player_names)
        if self._redactor_cache is None or self._redactor_cache_key != key:
            self._redactor_cache = SampleRedactor(
                session_salt=self.match_id,
                extra_player_names=self.observed_player_names,
            )
            self._redactor_cache_key = key
        return self._redactor_cache

    def to_staging_meta(self) -> dict[str, Any]:
        return {
            "match_id": self.match_id,
            "session_key": self.session_key,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "channel": self.channel,
            "source_mode": self.source_mode,
            "strategy_key": self.strategy_key,
            "strategy_label": self.strategy_label,
            "model_name": self.model_name,
            "game_mode": self.game_mode,
            "my_class": self.my_class,
            "my_class_zh": self.my_class_zh,
            "opp_class": self.opp_class,
            "opp_class_zh": self.opp_class_zh,
            "my_deck_name": self.my_deck_name,
            "my_deck_code": self.my_deck_code,
            "going_first": self.going_first,
            "turns": self.turns,
            "steps_count": self.steps_count,
            "min_winrate": self.min_winrate,
            "max_winrate": self.max_winrate,
            "final_winrate": self.final_winrate,
            "max_winrate_drop": self.max_winrate_drop,
            "max_drop_turn": self.max_drop_turn,
            "max_drop_step": self.max_drop_step,
            "anomaly_count": self.anomaly_count,
            "anomalies": list(self.anomalies),
            "quality_tags": sorted(self.quality_tags),
            "own_seen_cards": sorted(self.own_seen_cards),
            "opp_seen_cards": sorted(self.opp_seen_cards),
            "played_cards": sorted(self.played_cards),
            "concede_reason": self.concede_reason,
        }


def _compress_steps_streaming(
    src_jsonl: Path,
    dst_dir: Path,
    *,
    redactor: Optional[SampleRedactor] = None,
) -> tuple[Path, int]:
    """Stream-compress `src_jsonl` in bounded memory, optionally redacting each line on the fly."""
    dst_dir.mkdir(parents=True, exist_ok=True)

    def _iter_encoded_lines():
        with src_jsonl.open("rb") as rfh:
            for raw_line in rfh:
                stripped = raw_line.strip()
                if not stripped:
                    continue
                if redactor is None:
                    yield stripped + b"\n"
                    continue
                try:
                    parsed = json.loads(stripped.decode("utf-8", errors="replace"))
                    clean_obj, _ = redactor.redact_value(parsed)
                    yield json.dumps(clean_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
                except Exception:
                    clean_txt, _ = redactor.redact_text(stripped.decode("utf-8", errors="replace"))
                    yield clean_txt.encode("utf-8") + b"\n"

    if _zstd is not None:
        out_path = dst_dir / "steps.jsonl.zst"
        cctx = _zstd.ZstdCompressor(level=3, write_checksum=True)
        if redactor is None:
            with src_jsonl.open("rb") as rfh, out_path.open("wb") as wfh:
                cctx.copy_stream(rfh, wfh, read_size=65536, write_size=65536)
        else:
            with out_path.open("wb") as wfh, cctx.stream_writer(wfh) as zw:
                for chunk in _iter_encoded_lines():
                    zw.write(chunk)
        return out_path, out_path.stat().st_size

    out_path = dst_dir / "steps.jsonl.gz"
    if redactor is None:
        with src_jsonl.open("rb") as rfh, gzip.open(out_path, "wb", compresslevel=5) as gfh:
            shutil.copyfileobj(rfh, gfh, length=65536)
    else:
        with gzip.open(out_path, "wb", compresslevel=5) as gfh:
            for chunk in _iter_encoded_lines():
                gfh.write(chunk)
    return out_path, out_path.stat().st_size


def iter_archived_steps(match_dir: Path, *, max_steps: int = MAX_STEPS_PER_MATCH):
    """Stream archived step dicts line-by-line from `.jsonl.zst`, `.jsonl.gz`, or `.jsonl`."""
    zst_path = match_dir / "steps.jsonl.zst"
    gz_path = match_dir / "steps.jsonl.gz"
    plain_path = match_dir / "steps.jsonl"

    count = 0
    if zst_path.is_file() and _zstd is not None:
        dctx = _zstd.ZstdDecompressor()
        with zst_path.open("rb") as rfh, dctx.stream_reader(rfh, read_across_frames=True) as reader:
            import io

            text_stream = io.TextIOWrapper(reader, encoding="utf-8", errors="replace")
            for raw_line in text_stream:
                if count >= max_steps:
                    break
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                    count += 1
                except Exception:
                    continue
        return

    if gz_path.is_file():
        with gzip.open(gz_path, "rt", encoding="utf-8", errors="replace") as gfh:
            for raw_line in gfh:
                if count >= max_steps:
                    break
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                    count += 1
                except Exception:
                    continue
        return

    if plain_path.is_file():
        with plain_path.open("r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                if count >= max_steps:
                    break
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                    count += 1
                except Exception:
                    continue


class SampleLibraryStore:
    """Thread-safe, bounded-memory & bounded-disk sample archive with SQLite WAL index."""

    def __init__(
        self,
        root_dir: Optional[Path] = None,
        *,
        max_steps_per_match: int = MAX_STEPS_PER_MATCH,
        max_step_bytes: int = MAX_STEP_BYTES,
        max_unstarred_matches: int = DEFAULT_MAX_UNSTARRED_MATCHES,
        max_total_mb: float = DEFAULT_MAX_TOTAL_MB,
    ) -> None:
        base = Path(root_dir) if root_dir is not None else (resolve_runtime_dir() / "logs" / "sample_library")
        self.root_dir = base.resolve()
        self.staging_dir = self.root_dir / "staging"
        self.matches_dir = self.root_dir / "matches"
        self.exports_dir = self.root_dir / "exports"
        self.db_path = self.root_dir / "index.sqlite3"
        self.quota_cfg_path = self.root_dir / "quota.json"

        self.max_steps_per_match = max(10, int(max_steps_per_match))
        self.max_step_bytes = max(4096, int(max_step_bytes))
        self.max_unstarred_matches = max(5, int(max_unstarred_matches))
        self.max_total_mb = max(5.0, float(max_total_mb))

        self._lock = threading.RLock()
        self._initialized = False
        self._active_by_mode: dict[str, ActiveMatchBuffer] = {}

    @property
    def _active(self) -> Optional[ActiveMatchBuffer]:
        """Backward-compatible accessor returning the primary active buffer (`auto` preferred)."""
        if "auto" in self._active_by_mode:
            return self._active_by_mode["auto"]
        if not self._active_by_mode:
            return None
        return max(self._active_by_mode.values(), key=lambda b: b.updated_at)

    @_active.setter
    def _active(self, value: Optional[ActiveMatchBuffer]) -> None:
        if value is None:
            self._active_by_mode.clear()
        else:
            mode = str(value.source_mode or "auto")
            self._active_by_mode[mode] = value

    def _safe_match_dir(self, rel_dir: Any) -> Optional[Path]:
        """Resolve `rel_dir` strictly inside `self.matches_dir`, blocking traversal & root wipe."""
        raw = str(rel_dir or "").strip()
        if not raw or Path(raw).is_absolute():
            return None
        base = self.matches_dir.resolve()
        try:
            target = (base / raw).resolve()
        except OSError:
            return None
        if target == base or not target.is_relative_to(base):
            return None
        return target

    def _remove_match_dir(self, rel_dir: Any) -> bool:
        target = self._safe_match_dir(rel_dir)
        if target is None or not target.exists():
            return False
        shutil.rmtree(target, ignore_errors=True)
        # Clean up empty YYYYMMDD date directory so disk folders do not accumulate
        base = self.matches_dir.resolve()
        parent = target.parent
        if parent != base and parent.is_relative_to(base):
            try:
                if parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
            except OSError:
                pass
        return True

    # ------------------------------------------------------------------ Init & SQLite WAL
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        with self._lock:
            if self._initialized:
                return
            self.root_dir.mkdir(parents=True, exist_ok=True)
            self.staging_dir.mkdir(parents=True, exist_ok=True)
            self.matches_dir.mkdir(parents=True, exist_ok=True)
            self.exports_dir.mkdir(parents=True, exist_ok=True)
            self._load_persisted_quota()
            with closing(self._connect()) as conn, conn:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS matches (
                        match_id TEXT PRIMARY KEY,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        duration_sec REAL NOT NULL DEFAULT 0,
                        channel TEXT NOT NULL,
                        source_mode TEXT NOT NULL DEFAULT 'auto',
                        strategy_key TEXT NOT NULL DEFAULT '',
                        strategy_label TEXT NOT NULL DEFAULT '',
                        model_name TEXT NOT NULL DEFAULT '',
                        game_mode TEXT NOT NULL DEFAULT 'standard',
                        my_class TEXT NOT NULL DEFAULT 'UNKNOWN',
                        my_class_zh TEXT NOT NULL DEFAULT '未知',
                        opp_class TEXT NOT NULL DEFAULT 'UNKNOWN',
                        opp_class_zh TEXT NOT NULL DEFAULT '未知',
                        my_deck_name TEXT NOT NULL DEFAULT '',
                        opp_archetype TEXT NOT NULL DEFAULT '',
                        my_deck_code TEXT NOT NULL DEFAULT '',
                        opp_deck_code TEXT NOT NULL DEFAULT '',
                        opp_deck_confidence REAL NOT NULL DEFAULT 0,
                        going_first INTEGER,
                        result TEXT NOT NULL DEFAULT 'UNKNOWN',
                        turns INTEGER NOT NULL DEFAULT 0,
                        steps_count INTEGER NOT NULL DEFAULT 0,
                        min_winrate REAL,
                        max_winrate REAL,
                        final_winrate REAL,
                        max_winrate_drop REAL NOT NULL DEFAULT 0,
                        max_drop_turn INTEGER NOT NULL DEFAULT 0,
                        max_drop_step INTEGER NOT NULL DEFAULT 0,
                        anomaly_count INTEGER NOT NULL DEFAULT 0,
                        quality_tags_json TEXT NOT NULL DEFAULT '[]',
                        starred INTEGER NOT NULL DEFAULT 0,
                        in_benchmark INTEGER NOT NULL DEFAULT 0,
                        attribution TEXT NOT NULL DEFAULT '',
                        title TEXT NOT NULL DEFAULT '',
                        notes TEXT NOT NULL DEFAULT '',
                        analysis_json TEXT NOT NULL DEFAULT '',
                        disk_bytes INTEGER NOT NULL DEFAULT 0,
                        rel_dir TEXT NOT NULL DEFAULT '',
                        content_hash TEXT NOT NULL DEFAULT ''
                    );
                    CREATE INDEX IF NOT EXISTS idx_matches_created ON matches(created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_matches_channel ON matches(channel, created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_matches_result ON matches(result, created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_matches_starred ON matches(starred, in_benchmark, created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_matches_hash ON matches(content_hash);

                    CREATE TABLE IF NOT EXISTS match_cards (
                        match_id TEXT NOT NULL,
                        card_id TEXT NOT NULL,
                        card_name_zh TEXT NOT NULL DEFAULT '',
                        role TEXT NOT NULL,
                        PRIMARY KEY (match_id, card_id, role),
                        FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE
                    );
                    CREATE INDEX IF NOT EXISTS idx_match_cards_id ON match_cards(card_id);
                    CREATE INDEX IF NOT EXISTS idx_match_cards_name ON match_cards(card_name_zh);
                    """
                )
            self._initialized = True
            self._recover_orphan_staging_files()

    def _load_persisted_quota(self) -> None:
        if not self.quota_cfg_path.is_file():
            return
        try:
            raw = json.loads(self.quota_cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if raw.get("max_unstarred_matches") is not None:
                    self.max_unstarred_matches = max(5, min(10000, int(raw["max_unstarred_matches"])))
                if raw.get("max_total_mb") is not None:
                    self.max_total_mb = max(5.0, min(20480.0, float(raw["max_total_mb"])))
        except Exception:
            pass

    def update_quota_settings(
        self,
        *,
        max_unstarred_matches: Optional[int] = None,
        max_total_mb: Optional[float] = None,
    ) -> dict[str, Any]:
        self._ensure_initialized()
        with self._lock:
            if max_unstarred_matches is not None:
                self.max_unstarred_matches = max(5, min(10000, int(max_unstarred_matches)))
            if max_total_mb is not None:
                self.max_total_mb = max(5.0, min(20480.0, float(max_total_mb)))
            try:
                tmp = self.quota_cfg_path.with_suffix(".json.tmp")
                tmp.write_text(
                    json.dumps(
                        {
                            "max_unstarred_matches": self.max_unstarred_matches,
                            "max_total_mb": self.max_total_mb,
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                os.replace(tmp, self.quota_cfg_path)
            except OSError:
                pass
            evicted = self.enforce_quota()
            return {
                "ok": True,
                "max_unstarred_matches": self.max_unstarred_matches,
                "max_total_mb": self.max_total_mb,
                "evicted": evicted,
            }

    def _recover_orphan_staging_files(self) -> None:
        """Sweep orphan staging files left by a prior crash (bounded to 25 files, zero leak)."""
        try:
            staging_files = sorted(self.staging_dir.glob("*.steps.jsonl"))
        except OSError:
            return
        for steps_file in staging_files[:25]:
            stem = steps_file.name.removesuffix(".steps.jsonl")
            meta_file = steps_file.with_name(f"{stem}.meta.json")
            try:
                if steps_file.stat().st_size == 0:
                    steps_file.unlink(missing_ok=True)
                    meta_file.unlink(missing_ok=True)
                    continue
                meta: dict[str, Any] = {}
                if meta_file.is_file():
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                mid = str(meta.get("match_id") or stem)
                meta_steps = int(meta.get("steps_count") or 0)
                if meta_steps <= 0:
                    line_cnt = 0
                    with steps_file.open("rb") as rfh:
                        for ln in rfh:
                            if ln.strip():
                                line_cnt += 1
                    meta_steps = max(1, line_cnt)
                buf = ActiveMatchBuffer(
                    match_id=mid,
                    session_key=str(meta.get("session_key") or f"orphan:{mid}"),
                    staging_path=steps_file,
                    meta_staging_path=meta_file,
                    started_at=float(meta.get("started_at") or steps_file.stat().st_mtime),
                    updated_at=float(meta.get("updated_at") or steps_file.stat().st_mtime),
                    channel=str(meta.get("channel") or "hearthpilot"),
                    source_mode=str(meta.get("source_mode") or "auto"),
                    strategy_key=str(meta.get("strategy_key") or ""),
                    strategy_label=str(meta.get("strategy_label") or ""),
                    model_name=str(meta.get("model_name") or ""),
                    game_mode=str(meta.get("game_mode") or "standard"),
                    my_class=str(meta.get("my_class") or "UNKNOWN"),
                    my_class_zh=str(meta.get("my_class_zh") or "未知"),
                    opp_class=str(meta.get("opp_class") or "UNKNOWN"),
                    opp_class_zh=str(meta.get("opp_class_zh") or "未知"),
                    my_deck_name=str(meta.get("my_deck_name") or ""),
                    my_deck_code=str(meta.get("my_deck_code") or ""),
                    going_first=meta.get("going_first"),
                    turns=int(meta.get("turns") or 0),
                    steps_count=meta_steps,
                    min_winrate=meta.get("min_winrate"),
                    max_winrate=meta.get("max_winrate"),
                    final_winrate=meta.get("final_winrate"),
                    max_winrate_drop=float(meta.get("max_winrate_drop") or 0.0),
                    max_drop_turn=int(meta.get("max_drop_turn") or 0),
                    max_drop_step=int(meta.get("max_drop_step") or 0),
                    anomaly_count=int(meta.get("anomaly_count") or 0),
                    anomalies=list(meta.get("anomalies") or ())[:MAX_ANOMALIES_PER_MATCH],
                    quality_tags=set(list(meta.get("quality_tags") or ())[:MAX_QUALITY_TAGS]) | {"incomplete_session"},
                    own_seen_cards=set(list(meta.get("own_seen_cards") or ())[:MAX_TRACKED_CARDS_PER_SIDE]),
                    opp_seen_cards=set(list(meta.get("opp_seen_cards") or ())[:MAX_TRACKED_CARDS_PER_SIDE]),
                    played_cards=set(list(meta.get("played_cards") or ())[:MAX_TRACKED_CARDS_PER_SIDE]),
                )
                self._archive_buffer(buf, result="INCOMPLETE")
            except Exception:
                try:
                    steps_file.unlink(missing_ok=True)
                    meta_file.unlink(missing_ok=True)
                except OSError:
                    pass
        # Also remove any orphaned *.meta.json files whose matching .steps.jsonl no longer exists
        try:
            for meta_orphan in sorted(self.staging_dir.glob("*.meta.json"))[:50]:
                stem = meta_orphan.name.removesuffix(".meta.json")
                if not (self.staging_dir / f"{stem}.steps.jsonl").exists():
                    meta_orphan.unlink(missing_ok=True)
        except OSError:
            pass

    # ------------------------------------------------------------------ Live Streaming Capture
    def _ensure_active_buffer(
        self,
        *,
        session_key: str,
        channel: str,
        source_mode: str = "auto",
        strategy_key: str = "",
        strategy_label: str = "",
        model_name: str = "",
        game_mode: str = "standard",
        my_deck_name: str = "",
        my_deck_code: str = "",
    ) -> ActiveMatchBuffer:
        self._ensure_initialized()
        now = time.time()
        mode_key = str(source_mode or "auto")[:24]
        cur = self._active_by_mode.get(mode_key)
        if cur is not None:
            if cur.session_key != session_key or (now - cur.updated_at) > IDLE_MATCH_FINALIZE_SECONDS:
                self.finalize_active_match(result="INCOMPLETE", source_mode=mode_key)
                cur = None
        if cur is None:
            # Cap active buffers tightly (at most 4 modes)
            if len(self._active_by_mode) >= 4:
                oldest_mode = min(self._active_by_mode, key=lambda k: self._active_by_mode[k].updated_at)
                self.finalize_active_match(result="INCOMPLETE", source_mode=oldest_mode)
            mid = _make_match_id(now)
            cur = ActiveMatchBuffer(
                match_id=mid,
                session_key=session_key,
                staging_path=self.staging_dir / f"{mid}.steps.jsonl",
                meta_staging_path=self.staging_dir / f"{mid}.meta.json",
                started_at=now,
                updated_at=now,
                channel=channel,
                source_mode=mode_key,
                strategy_key=str(strategy_key or "")[:120],
                strategy_label=str(strategy_label or "")[:120],
                model_name=str(model_name or "")[:160],
                game_mode=str(game_mode or "standard")[:32],
                my_deck_name=str(my_deck_name or "")[:120],
                my_deck_code=str(my_deck_code or "")[:260],
            )
            self._active_by_mode[mode_key] = cur
        else:
            if channel and cur.channel and channel != cur.channel and len(cur.quality_tags) < MAX_QUALITY_TAGS:
                cur.quality_tags.add("fallback_triggered")
            if strategy_key and not cur.strategy_key:
                cur.strategy_key = str(strategy_key)[:120]
            if strategy_label and not cur.strategy_label:
                cur.strategy_label = str(strategy_label)[:120]
            if model_name and not cur.model_name:
                cur.model_name = str(model_name)[:160]
            if my_deck_name and not cur.my_deck_name:
                cur.my_deck_name = str(my_deck_name)[:120]
            if my_deck_code and not cur.my_deck_code:
                cur.my_deck_code = str(my_deck_code)[:260]
            if game_mode and cur.game_mode in ("", "standard", "unknown") and game_mode != "standard":
                cur.game_mode = str(game_mode)[:32]
        return cur

    def _serialize_step_bounded(self, step_payload: dict[str, Any]) -> bytes:
        clean = sanitize_json_primitives(step_payload)
        raw = json.dumps(clean, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) <= self.max_step_bytes:
            return raw
        # Progressive trim if candidates or extra details made a single step > 64 KB
        if isinstance(clean, dict):
            clean.pop("extra", None)
            if isinstance(clean.get("candidates"), list):
                clean["candidates"] = clean["candidates"][:3]
            clean["payload_trimmed"] = True
        raw = json.dumps(clean, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) <= self.max_step_bytes:
            return raw
        minimal = {
            "step_index": step_payload.get("step_index", 0),
            "ts": step_payload.get("ts", time.time()),
            "turn": step_payload.get("turn", 0),
            "phase": step_payload.get("phase", ""),
            "channel": step_payload.get("channel", ""),
            "action_text": str(step_payload.get("action_text") or "")[:240],
            "winrate": step_payload.get("winrate"),
            "payload_trimmed": True,
        }
        return json.dumps(minimal, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def append_step(
        self,
        *,
        session_key: str,
        channel: str,
        source_mode: str = "auto",
        strategy_key: str = "",
        strategy_label: str = "",
        model_name: str = "",
        game_mode: str = "standard",
        my_deck_name: str = "",
        my_deck_code: str = "",
        turn: int = 0,
        phase: str = "MAIN_ACTION",
        action_type: str = "",
        action_text: str = "",
        raw_instruction: str = "",
        plan_line: str = "",
        winrate: Optional[float] = None,
        winrate_scale: str = "pct",
        lethal: bool = False,
        latency_ms: Optional[float] = None,
        candidates: Optional[list[dict[str, Any]]] = None,
        board_snapshot: Optional[dict[str, Any]] = None,
        own_seen_cards: Optional[Iterable[str]] = None,
        opp_seen_cards: Optional[Iterable[str]] = None,
        played_card_id: str = "",
        quality_tag: str = "",
        dedup_token: Any = None,
        extra: Optional[dict[str, Any]] = None,
        observed_names: Optional[Iterable[str]] = None,
    ) -> Optional[str]:
        """Append one decision step directly to disk staging with strict memory & size bounds."""
        with self._lock:
            buf = self._ensure_active_buffer(
                session_key=session_key,
                channel=channel,
                source_mode=source_mode,
                strategy_key=strategy_key,
                strategy_label=strategy_label,
                model_name=model_name,
                game_mode=game_mode,
                my_deck_name=my_deck_name,
                my_deck_code=my_deck_code,
            )
            if observed_names:
                for n in observed_names:
                    if n and len(buf.observed_player_names) < 8:
                        buf.observed_player_names.add(str(n).strip()[:80])

            if quality_tag and len(buf.quality_tags) < MAX_QUALITY_TAGS:
                buf.quality_tags.add(str(quality_tag)[:40])

            dedup_key = (
                int(turn or 0),
                str(phase or "")[:24],
                str(action_text or "")[:160],
                str(dedup_token) if dedup_token is not None else "",
            )
            if dedup_token is not None and buf.last_dedup_key == dedup_key:
                return buf.match_id
            buf.last_dedup_key = dedup_key

            if buf.steps_count >= self.max_steps_per_match:
                if not buf.step_cap_reached:
                    buf.step_cap_reached = True
                    if len(buf.quality_tags) < MAX_QUALITY_TAGS:
                        buf.quality_tags.add("step_cap_reached")
                return buf.match_id

            now = time.time()
            buf.updated_at = now
            turn_int = max(0, int(turn or 0))
            if buf.steps_count == 0 and turn_int >= 3 and len(buf.quality_tags) < MAX_QUALITY_TAGS:
                buf.quality_tags.add("mid_game_join")
            if turn_int > buf.turns:
                buf.turns = turn_int

            # Extract classes & going_first from snapshot without retaining references
            if isinstance(board_snapshot, dict):
                me_s = board_snapshot.get("me")
                if isinstance(me_s, dict):
                    mc, mcz = resolve_hero_class(me_s.get("card_id"), me_s.get("hero_class"))
                    if mc != "UNKNOWN":
                        buf.my_class, buf.my_class_zh = mc, mcz
                    if buf.going_first is None:
                        hand_items = me_s.get("hand")
                        if isinstance(hand_items, list) and hand_items:
                            has_coin = any(
                                isinstance(c, dict) and (c.get("is_coin") or c.get("card_id") in ("GAME_005", "COIN"))
                                for c in hand_items
                            )
                            if phase == "MULLIGAN":
                                buf.going_first = (not has_coin and len(hand_items) <= 3)
                            elif turn_int in (1, 2):
                                buf.going_first = not has_coin
                opp_s = board_snapshot.get("opponent")
                if isinstance(opp_s, dict):
                    oc, ocz = resolve_hero_class(opp_s.get("card_id"), opp_s.get("hero_class"))
                    if oc != "UNKNOWN":
                        buf.opp_class, buf.opp_class_zh = oc, ocz

            for cid in (own_seen_cards or ()):
                if cid and len(buf.own_seen_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                    buf.own_seen_cards.add(str(cid).strip()[:48])
            for cid in (opp_seen_cards or ()):
                if cid and len(buf.opp_seen_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                    buf.opp_seen_cards.add(str(cid).strip()[:48])
            if played_card_id and len(buf.played_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                pc = str(played_card_id).strip()[:48]
                buf.played_cards.add(pc)
                if len(buf.own_seen_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                    buf.own_seen_cards.add(pc)

            # Normalize winrate using explicit scale ("pct" in [0, 100] vs "ratio" in [0, 1])
            wr_pct: Optional[float] = None
            if winrate is not None:
                try:
                    wv = float(winrate)
                    if wv == wv and wv not in (float("inf"), float("-inf")):
                        if winrate_scale == "ratio":
                            wr_pct = round(max(0.0, min(100.0, wv * 100.0)), 2)
                        else:
                            wr_pct = round(max(0.0, min(100.0, wv)), 2)
                except (TypeError, ValueError):
                    wr_pct = None

            step_idx = buf.steps_count + 1
            winrate_delta: Optional[float] = None
            if wr_pct is not None:
                buf.min_winrate = wr_pct if buf.min_winrate is None else min(buf.min_winrate, wr_pct)
                buf.max_winrate = wr_pct if buf.max_winrate is None else max(buf.max_winrate, wr_pct)
                buf.final_winrate = wr_pct
                if buf.prev_winrate is not None:
                    winrate_delta = round(wr_pct - buf.prev_winrate, 2)
                    drop = round(buf.prev_winrate - wr_pct, 2)
                    if drop > buf.max_winrate_drop:
                        buf.max_winrate_drop = drop
                        buf.max_drop_turn = turn_int
                        buf.max_drop_step = step_idx
                buf.prev_winrate = wr_pct
                buf.prev_winrate_turn = turn_int

            # Reuse per-buffer compiled redactor (rebuilt only when observed_player_names changes)
            redactor = buf.get_redactor()
            clean_action_text, _ = redactor.redact_text(str(action_text or "")[:300])
            clean_raw_inst, _ = redactor.redact_text(str(raw_instruction or "")[:300])
            clean_plan_line, _ = redactor.redact_text(str(plan_line or "")[:500])

            step_record: dict[str, Any] = {
                "step_index": step_idx,
                "ts": round(now, 3),
                "turn": turn_int,
                "phase": str(phase or "MAIN_ACTION")[:24],
                "channel": channel,
                "action_type": str(action_type or "")[:40],
                "action_text": clean_action_text,
                "raw_instruction": clean_raw_inst,
                "plan_line": clean_plan_line,
                "winrate": wr_pct,
                "winrate_delta": winrate_delta,
                "lethal": bool(lethal),
                "latency_ms": round(float(latency_ms), 1) if latency_ms is not None else None,
                "candidates": (candidates or [])[:6],
                "board": board_snapshot or {},
            }
            if extra:
                clean_extra, _ = redactor.redact_value(sanitize_json_primitives(extra))
                step_record["extra"] = clean_extra

            encoded_line = self._serialize_step_bounded(step_record)
            self.staging_dir.mkdir(parents=True, exist_ok=True)
            with buf.staging_path.open("ab") as fh:
                fh.write(encoded_line + b"\n")

            buf.steps_count = step_idx
            # Checkpoint lightweight scalar staging meta every 8 steps (or step 1) for crash recovery
            if step_idx == 1 or step_idx % 8 == 0:
                try:
                    buf.meta_staging_path.write_text(
                        json.dumps(buf.to_staging_meta(), ensure_ascii=False),
                        encoding="utf-8",
                    )
                except OSError:
                    pass
            return buf.match_id

    def record_anomaly(
        self,
        *,
        kind: str,
        detail: str,
        turn: int = 0,
        quality_tag: str = "",
        source_mode: str = "",
    ) -> None:
        """Record an execution/OCR/parser anomaly on the active match (strictly capped at 32)."""
        with self._lock:
            buf = self._active_by_mode.get(source_mode) if source_mode else self._active
            if buf is None:
                return
            buf.anomaly_count += 1
            if quality_tag and len(buf.quality_tags) < MAX_QUALITY_TAGS:
                buf.quality_tags.add(str(quality_tag)[:40])
            if len(buf.anomalies) < MAX_ANOMALIES_PER_MATCH:
                redactor = buf.get_redactor()
                clean_detail, _ = redactor.redact_text(str(detail or "")[:260])
                buf.anomalies.append({
                    "ts": round(time.time(), 3),
                    "turn": int(turn or buf.turns or 0),
                    "kind": str(kind or "anomaly")[:48],
                    "detail": clean_detail,
                })

    def note_concede(self, reason: str = "", *, source_mode: str = "") -> None:
        with self._lock:
            buf = self._active_by_mode.get(source_mode) if source_mode else self._active
            if buf is None:
                return
            buf.concede_reason = str(reason or "concede")[:120]
            if len(buf.quality_tags) < MAX_QUALITY_TAGS:
                low = buf.concede_reason.lower()
                if "对方卡组" in buf.concede_reason or "rule" in low:
                    buf.quality_tags.add("rule_surrender")
                elif "外部策略" in buf.concede_reason or "sdk" in low:
                    buf.quality_tags.add("sdk_concede")
                else:
                    buf.quality_tags.add("auto_concede")

    def finalize_active_match(
        self,
        *,
        result: str = "UNKNOWN",
        won: Optional[bool] = None,
        conceded: bool = False,
        game_mode: str = "",
        source_mode: str = "",
        session_key: str = "",
        extra_own_cards: Optional[Iterable[str]] = None,
        extra_opp_cards: Optional[Iterable[str]] = None,
        observed_names: Optional[Iterable[str]] = None,
    ) -> Optional[dict[str, Any]]:
        """Finalize and index the active match, freeing its buffer and enforcing disk quota."""
        with self._lock:
            buf: Optional[ActiveMatchBuffer] = None
            if session_key:
                for mk, cand in list(self._active_by_mode.items()):
                    if cand.session_key == session_key:
                        buf = self._active_by_mode.pop(mk)
                        break
            elif source_mode:
                buf = self._active_by_mode.pop(source_mode, None)
            else:
                if "auto" in self._active_by_mode:
                    buf = self._active_by_mode.pop("auto")
                elif self._active_by_mode:
                    latest_k = max(self._active_by_mode, key=lambda k: self._active_by_mode[k].updated_at)
                    buf = self._active_by_mode.pop(latest_k)
            if buf is None:
                return None
            if game_mode:
                buf.game_mode = str(game_mode)[:32]
            for cid in (extra_own_cards or ()):
                if cid and len(buf.own_seen_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                    buf.own_seen_cards.add(str(cid).strip()[:48])
            for cid in (extra_opp_cards or ()):
                if cid and len(buf.opp_seen_cards) < MAX_TRACKED_CARDS_PER_SIDE:
                    buf.opp_seen_cards.add(str(cid).strip()[:48])
            if observed_names:
                for n in observed_names:
                    if n and len(buf.observed_player_names) < 8:
                        buf.observed_player_names.add(str(n).strip()[:80])

            eff_result = str(result or "UNKNOWN").upper()
            if won is True:
                eff_result = "WON"
            elif conceded or buf.concede_reason:
                eff_result = "CONCEDED" if won is not True else "WON"
            elif won is False:
                eff_result = "LOST"

            return self._archive_buffer(buf, result=eff_result)

    def archive_external_buffer(
        self,
        buf: ActiveMatchBuffer,
        *,
        result: str,
        content_hash: str = "",
    ) -> Optional[dict[str, Any]]:
        """Thread-safe archiving entry point for offline importers."""
        self._ensure_initialized()
        with self._lock:
            return self._archive_buffer(buf, result=result, content_hash=content_hash)

    def _archive_buffer(
        self,
        buf: ActiveMatchBuffer,
        *,
        result: str,
        content_hash: str = "",
    ) -> Optional[dict[str, Any]]:
        """Compress staging steps, infer opponent archetype, write summary + SQLite WAL row, and enforce quota."""
        try:
            if buf.steps_count <= 0 or not buf.staging_path.is_file() or buf.staging_path.stat().st_size == 0:
                return None

            # Check content_hash deduplication (for repeated offline Power.log imports)
            if content_hash:
                with closing(self._connect()) as conn:
                    existing = conn.execute(
                        "SELECT match_id FROM matches WHERE content_hash = ? LIMIT 1",
                        (content_hash,),
                    ).fetchone()
                    if existing is not None:
                        return {"match_id": str(existing["match_id"]), "deduplicated": True}

            # Infer opponent 30-card archetype deck code
            opp_inf = infer_archetype_from_seen_cards(buf.opp_seen_cards, buf.opp_class)
            opp_archetype = str(opp_inf.get("archetype") or "")
            opp_deck_code = str(opp_inf.get("deck_code") or "")
            opp_conf = float(opp_inf.get("confidence") or 0.0)

            # If own deck code wasn't explicitly set (e.g. Box OCR or offline import without Decks.log),
            # check exact builtin strategy/deck name first, then infer closest 30-card archetype from seen cards!
            my_deck_name = buf.my_deck_name
            my_deck_code = buf.my_deck_code
            if not my_deck_code:
                fb_name, fb_code = lookup_builtin_deck_fallback(
                    strategy_key=buf.strategy_key,
                    deck_name=my_deck_name,
                    hero_class=buf.my_class,
                    allow_class_fallback=False,
                )
                if fb_code:
                    my_deck_code = fb_code
                    if not my_deck_name:
                        my_deck_name = fb_name
            if not my_deck_code and buf.own_seen_cards:
                own_inf = infer_archetype_from_seen_cards(buf.own_seen_cards, buf.my_class)
                if own_inf.get("deck_code"):
                    my_deck_code = str(own_inf["deck_code"])
                    if not my_deck_name and own_inf.get("archetype"):
                        my_deck_name = f"推断 · {own_inf['archetype']}"

            date_sub = datetime.fromtimestamp(buf.started_at).strftime("%Y%m%d")
            rel_dir = f"{date_sub}/{buf.match_id}"
            dst_dir = self.matches_dir / rel_dir

            duration_sec = round(max(0.0, buf.updated_at - buf.started_at), 1)
            redactor = buf.get_redactor()
            # Stream-scrub bare observed_player_names & any PII into the compressed archive
            need_stream_scrub = bool(buf.observed_player_names or buf.channel == "offline_import")
            steps_file, compressed_bytes = _compress_steps_streaming(
                buf.staging_path,
                dst_dir,
                redactor=(redactor if need_stream_scrub else None),
            )
            clean_concede, _ = redactor.redact_text(buf.concede_reason)
            clean_strategy_label, _ = redactor.redact_text(buf.strategy_label)
            clean_anomalies, _ = redactor.redact_value(list(buf.anomalies))

            summary = {
                "schema_version": "1.0",
                "match_id": buf.match_id,
                "created_at": round(buf.started_at, 3),
                "updated_at": round(buf.updated_at, 3),
                "duration_sec": duration_sec,
                "channel": buf.channel,
                "channel_label": CHANNEL_LABELS.get(buf.channel, buf.channel),
                "source_mode": buf.source_mode,
                "strategy_key": buf.strategy_key,
                "strategy_label": clean_strategy_label,
                "model_name": buf.model_name,
                "game_mode": buf.game_mode,
                "my_class": buf.my_class,
                "my_class_zh": buf.my_class_zh,
                "opp_class": buf.opp_class,
                "opp_class_zh": buf.opp_class_zh,
                "my_deck_name": my_deck_name,
                "my_deck_code": my_deck_code,
                "opp_archetype": opp_archetype,
                "opp_deck_code": opp_deck_code,
                "opp_deck_confidence": opp_conf,
                "going_first": buf.going_first,
                "result": result,
                "concede_reason": clean_concede,
                "turns": buf.turns,
                "steps_count": buf.steps_count,
                "min_winrate": buf.min_winrate,
                "max_winrate": buf.max_winrate,
                "final_winrate": buf.final_winrate,
                "max_winrate_drop": buf.max_winrate_drop,
                "max_drop_turn": buf.max_drop_turn,
                "max_drop_step": buf.max_drop_step,
                "anomaly_count": buf.anomaly_count,
                "anomalies": clean_anomalies,
                "quality_tags": sorted(buf.quality_tags),
                "own_seen_cards": sorted(buf.own_seen_cards),
                "opp_seen_cards": sorted(buf.opp_seen_cards),
                "played_cards": sorted(buf.played_cards),
                "steps_filename": steps_file.name,
            }
            summary_bytes = json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8")
            tmp_sum = dst_dir / "summary.json.tmp"
            tmp_sum.write_bytes(summary_bytes)
            os.replace(tmp_sum, dst_dir / "summary.json")
            total_disk_bytes = compressed_bytes + len(summary_bytes)

            card_rows: list[tuple[str, str, str, str]] = []
            for cid in buf.own_seen_cards:
                card_rows.append((buf.match_id, cid, _safe_card_zh(cid), "own"))
            for cid in buf.opp_seen_cards:
                card_rows.append((buf.match_id, cid, _safe_card_zh(cid), "opp"))
            for cid in buf.played_cards:
                card_rows.append((buf.match_id, cid, _safe_card_zh(cid), "played"))

            with closing(self._connect()) as conn, conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO matches (
                        match_id, created_at, updated_at, duration_sec,
                        channel, source_mode, strategy_key, strategy_label, model_name, game_mode,
                        my_class, my_class_zh, opp_class, opp_class_zh,
                        my_deck_name, opp_archetype, my_deck_code, opp_deck_code, opp_deck_confidence,
                        going_first, result, turns, steps_count,
                        min_winrate, max_winrate, final_winrate,
                        max_winrate_drop, max_drop_turn, max_drop_step,
                        anomaly_count, quality_tags_json,
                        starred, in_benchmark, attribution, title, notes, analysis_json,
                        disk_bytes, rel_dir, content_hash
                    ) VALUES (
                        ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?,
                        ?, ?, ?,
                        ?, ?,
                        0, 0, '', '', '', '',
                        ?, ?, ?
                    )
                    """,
                    (
                        buf.match_id,
                        round(buf.started_at, 3),
                        round(buf.updated_at, 3),
                        duration_sec,
                        buf.channel,
                        buf.source_mode,
                        buf.strategy_key,
                        clean_strategy_label,
                        buf.model_name,
                        buf.game_mode,
                        buf.my_class,
                        buf.my_class_zh,
                        buf.opp_class,
                        buf.opp_class_zh,
                        my_deck_name,
                        opp_archetype,
                        my_deck_code,
                        opp_deck_code,
                        opp_conf,
                        (1 if buf.going_first is True else (0 if buf.going_first is False else None)),
                        result,
                        buf.turns,
                        buf.steps_count,
                        buf.min_winrate,
                        buf.max_winrate,
                        buf.final_winrate,
                        buf.max_winrate_drop,
                        buf.max_drop_turn,
                        buf.max_drop_step,
                        buf.anomaly_count,
                        json.dumps(sorted(buf.quality_tags), ensure_ascii=False),
                        total_disk_bytes,
                        rel_dir,
                        content_hash,
                    ),
                )
                if card_rows:
                    conn.executemany(
                        "INSERT OR IGNORE INTO match_cards (match_id, card_id, card_name_zh, role) VALUES (?, ?, ?, ?)",
                        card_rows,
                    )

            self.enforce_quota()
            return summary
        finally:
            try:
                buf.staging_path.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                buf.meta_staging_path.unlink(missing_ok=True)
            except OSError:
                pass

    # ------------------------------------------------------------------ Ring-Quota Eviction
    def enforce_quota(self) -> int:
        """Prune oldest unstarred & non-benchmark matches exceeding count or MB limits."""
        self._ensure_initialized()
        max_bytes = int(self.max_total_mb * 1024 * 1024)
        evicted_ids: list[tuple[str, str]] = []
        with self._lock:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    """
                    SELECT match_id, rel_dir, disk_bytes, starred, in_benchmark
                    FROM matches
                    ORDER BY created_at ASC
                    """
                ).fetchall()

                total_bytes = sum(int(r["disk_bytes"] or 0) for r in rows)
                unprotected = [
                    r for r in rows if not int(r["starred"] or 0) and not int(r["in_benchmark"] or 0)
                ]
                unprotected_count = len(unprotected)

                for r in unprotected:
                    if unprotected_count <= self.max_unstarred_matches and total_bytes <= max_bytes:
                        break
                    evicted_ids.append((str(r["match_id"]), str(r["rel_dir"] or "")))
                    unprotected_count -= 1
                    total_bytes -= int(r["disk_bytes"] or 0)

                if evicted_ids:
                    with conn:
                        conn.executemany(
                            "DELETE FROM matches WHERE match_id = ?",
                            [(mid,) for mid, _ in evicted_ids],
                        )

            for _, rel_dir in evicted_ids:
                self._remove_match_dir(rel_dir)
        return len(evicted_ids)

    # ------------------------------------------------------------------ Queries & Pagination
    @staticmethod
    def _row_to_summary(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["channel_label"] = CHANNEL_LABELS.get(d.get("channel", ""), d.get("channel", ""))
        d["starred"] = bool(d.get("starred"))
        d["in_benchmark"] = bool(d.get("in_benchmark"))
        gf = d.get("going_first")
        d["going_first"] = True if gf == 1 else (False if gf == 0 else None)
        try:
            d["quality_tags"] = json.loads(d.pop("quality_tags_json", "[]") or "[]")
        except Exception:
            d["quality_tags"] = []
        raw_analysis = d.pop("analysis_json", "") or ""
        try:
            d["analysis"] = json.loads(raw_analysis) if raw_analysis else None
        except Exception:
            d["analysis"] = None
        d["attribution_label"] = ATTRIBUTION_LABELS.get(d.get("attribution", ""), d.get("attribution", ""))
        return d

    def storage_stats(self) -> dict[str, Any]:
        self._ensure_initialized()
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_matches,
                    SUM(CASE WHEN starred = 1 THEN 1 ELSE 0 END) AS starred_matches,
                    SUM(CASE WHEN in_benchmark = 1 THEN 1 ELSE 0 END) AS benchmark_matches,
                    SUM(CASE WHEN anomaly_count > 0 OR max_winrate_drop >= 15.0 THEN 1 ELSE 0 END) AS hard_case_matches,
                    COALESCE(SUM(disk_bytes), 0) AS total_bytes
                FROM matches
                """
            ).fetchone()
            by_ch_rows = conn.execute(
                "SELECT channel, COUNT(*) AS cnt FROM matches GROUP BY channel"
            ).fetchall()

        total_bytes = int(row["total_bytes"] or 0) if row else 0
        by_channel = {str(r["channel"]): int(r["cnt"] or 0) for r in by_ch_rows}
        return {
            "total_matches": int(row["total_matches"] or 0) if row else 0,
            "starred_matches": int(row["starred_matches"] or 0) if row else 0,
            "benchmark_matches": int(row["benchmark_matches"] or 0) if row else 0,
            "hard_case_matches": int(row["hard_case_matches"] or 0) if row else 0,
            "total_bytes": total_bytes,
            "total_mb": round(total_bytes / (1024.0 * 1024.0), 2),
            "max_unstarred_matches": self.max_unstarred_matches,
            "max_total_mb": self.max_total_mb,
            "active_recording": self._active.match_id if self._active is not None else None,
            "by_channel": by_channel,
        }

    def query_matches(
        self,
        *,
        channel: str = "",
        result: str = "",
        my_class: str = "",
        opp_class: str = "",
        starred_only: bool = False,
        benchmark_only: bool = False,
        hard_cases_only: bool = False,
        attribution: str = "",
        card_query: str = "",
        card_role: str = "",
        search: str = "",
        limit: int = 30,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Paginated SQLite query with instant card & multi-dimensional filtering."""
        self._ensure_initialized()
        clauses: list[str] = []
        params: list[Any] = []

        if channel and channel != "all":
            clauses.append("m.channel = ?")
            params.append(channel)
        if result and result != "all":
            clauses.append("m.result = ?")
            params.append(result.upper())
        if my_class and my_class != "all":
            clauses.append("m.my_class = ?")
            params.append(my_class.upper())
        if opp_class and opp_class != "all":
            clauses.append("m.opp_class = ?")
            params.append(opp_class.upper())
        if starred_only:
            clauses.append("m.starred = 1")
        if benchmark_only:
            clauses.append("m.in_benchmark = 1")
        if hard_cases_only:
            clauses.append("(m.max_winrate_drop >= 15.0 OR m.anomaly_count > 0 OR m.result IN ('LOST', 'CONCEDED'))")
        if attribution and attribution != "all":
            clauses.append("m.attribution = ?")
            params.append(attribution)

        cq = str(card_query or "").strip()
        if cq:
            role_sql = " AND mc.role = ?" if (card_role and card_role != "all") else ""
            clauses.append(
                f"EXISTS (SELECT 1 FROM match_cards mc WHERE mc.match_id = m.match_id"
                f" AND (mc.card_id LIKE ? OR mc.card_name_zh LIKE ?){role_sql})"
            )
            like_cq = f"%{cq}%"
            params.extend([like_cq, like_cq])
            if role_sql:
                params.append(card_role)

        sq = str(search or "").strip()
        if sq:
            like_sq = f"%{sq}%"
            clauses.append(
                "(m.match_id LIKE ? OR m.my_deck_name LIKE ? OR m.opp_archetype LIKE ?"
                " OR m.strategy_label LIKE ? OR m.model_name LIKE ? OR m.title LIKE ? OR m.notes LIKE ?)"
            )
            params.extend([like_sq] * 7)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(200, int(limit or 30)))
        off = max(0, int(offset or 0))

        with closing(self._connect()) as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM matches m {where_sql}",
                params,
            ).fetchone()
            rows = conn.execute(
                f"""
                SELECT m.*
                FROM matches m
                {where_sql}
                ORDER BY m.created_at DESC
                LIMIT ? OFFSET ?
                """,
                [*params, lim, off],
            ).fetchall()

        return {
            "ok": True,
            "total": int(total_row["cnt"] or 0) if total_row else 0,
            "limit": lim,
            "offset": off,
            "items": [self._row_to_summary(r) for r in rows],
            "stats": self.storage_stats(),
        }

    def get_match_detail(self, match_id: str, *, max_steps: int = MAX_STEPS_PER_MATCH) -> Optional[dict[str, Any]]:
        self._ensure_initialized()
        mid = str(match_id or "").strip()
        if not mid:
            return None
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM matches WHERE match_id = ?", (mid,)).fetchone()
        if row is None:
            return None
        item = self._row_to_summary(row)
        match_dir = self._safe_match_dir(row["rel_dir"])
        file_summary: dict[str, Any] = {}
        steps: list[dict[str, Any]] = []
        if match_dir is not None:
            sum_path = match_dir / "summary.json"
            if sum_path.is_file():
                try:
                    file_summary = json.loads(sum_path.read_text(encoding="utf-8"))
                except Exception:
                    file_summary = {}
            steps = list(iter_archived_steps(match_dir, max_steps=min(MAX_STEPS_PER_MATCH, max(1, int(max_steps)))))
        return {
            **file_summary,
            **item,
            "anomalies": file_summary.get("anomalies", []),
            "own_seen_cards": [
                {"card_id": cid, "name_zh": _safe_card_zh(cid)}
                for cid in (file_summary.get("own_seen_cards") or ())
            ],
            "opp_seen_cards": [
                {"card_id": cid, "name_zh": _safe_card_zh(cid)}
                for cid in (file_summary.get("opp_seen_cards") or ())
            ],
            "steps": steps,
        }

    # ------------------------------------------------------------------ Annotations, Delete & Analysis Import
    def update_match_annotations(
        self,
        match_id: str,
        *,
        starred: Optional[bool] = None,
        in_benchmark: Optional[bool] = None,
        attribution: Optional[str] = None,
        title: Optional[str] = None,
        notes: Optional[str] = None,
        my_deck_code: Optional[str] = None,
        opp_deck_code: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        self._ensure_initialized()
        mid = str(match_id or "").strip()
        if not mid:
            return None
        updates: list[str] = ["updated_at = ?"]
        params: list[Any] = [round(time.time(), 3)]

        if starred is not None:
            updates.append("starred = ?")
            params.append(1 if starred else 0)
        if in_benchmark is not None:
            updates.append("in_benchmark = ?")
            params.append(1 if in_benchmark else 0)
        if attribution is not None:
            att = str(attribution).strip()
            if att not in ATTRIBUTION_LABELS:
                att = ""
            updates.append("attribution = ?")
            params.append(att)
        if title is not None:
            updates.append("title = ?")
            params.append(str(title).strip()[:140])
        if notes is not None:
            updates.append("notes = ?")
            params.append(str(notes).strip()[:2000])
        if my_deck_code is not None:
            updates.append("my_deck_code = ?")
            params.append(str(my_deck_code).strip()[:260])
        if opp_deck_code is not None:
            updates.append("opp_deck_code = ?")
            params.append(str(opp_deck_code).strip()[:260])

        params.append(mid)
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute(
                f"UPDATE matches SET {', '.join(updates)} WHERE match_id = ?",
                params,
            )
            if cur.rowcount <= 0:
                return None
            row = conn.execute("SELECT * FROM matches WHERE match_id = ?", (mid,)).fetchone()
        return self._row_to_summary(row) if row is not None else None

    def delete_matches(self, match_ids: Iterable[str], *, allow_starred: bool = False) -> dict[str, Any]:
        self._ensure_initialized()
        mids = [str(x).strip() for x in (match_ids or ()) if str(x).strip()]
        if not mids:
            return {"ok": True, "deleted": 0, "skipped_protected": 0}
        deleted = 0
        skipped = 0
        rel_dirs: list[str] = []
        with self._lock, closing(self._connect()) as conn, conn:
            for mid in mids:
                row = conn.execute(
                    "SELECT rel_dir, starred, in_benchmark FROM matches WHERE match_id = ?",
                    (mid,),
                ).fetchone()
                if row is None:
                    continue
                if not allow_starred and (int(row["starred"] or 0) or int(row["in_benchmark"] or 0)):
                    skipped += 1
                    continue
                conn.execute("DELETE FROM matches WHERE match_id = ?", (mid,))
                rel_dirs.append(str(row["rel_dir"] or ""))
                deleted += 1

        for rel in rel_dirs:
            self._remove_match_dir(rel)
        return {"ok": True, "deleted": deleted, "skipped_protected": skipped, "stats": self.storage_stats()}

    def clear_all_matches(self, *, include_protected: bool = False) -> dict[str, Any]:
        """Delete all archived match recordings (optionally preserving starred/benchmark samples)."""
        self._ensure_initialized()
        deleted = 0
        skipped = 0
        rel_dirs: list[str] = []
        with self._lock, closing(self._connect()) as conn, conn:
            rows = conn.execute(
                "SELECT match_id, rel_dir, starred, in_benchmark FROM matches"
            ).fetchall()
            for row in rows:
                if not include_protected and (
                    int(row["starred"] or 0) or int(row["in_benchmark"] or 0)
                ):
                    skipped += 1
                    continue
                conn.execute("DELETE FROM matches WHERE match_id = ?", (row["match_id"],))
                rel_dirs.append(str(row["rel_dir"] or ""))
                deleted += 1

        for rel in rel_dirs:
            self._remove_match_dir(rel)
        return {
            "ok": True,
            "deleted": deleted,
            "skipped_protected": skipped,
            "stats": self.storage_stats(),
        }

    def import_analysis_jsonl(self, raw_text: str, *, default_match_id: str = "") -> dict[str, Any]:
        """Import AI Agent review conclusions (`analysis.jsonl` or single JSON object) into samples."""
        self._ensure_initialized()
        text = str(raw_text or "").strip()
        if not text:
            return {"ok": False, "error": "粘贴的分析内容为空。"}

        # Strip optional markdown ```json fences
        if text.startswith("```"):
            lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
            text = "\n".join(lines).strip()

        entries: list[dict[str, Any]] = []

        def _collect_entries(obj: Any) -> None:
            if isinstance(obj, list):
                for x in obj:
                    if isinstance(x, dict):
                        entries.append(x)
            elif isinstance(obj, dict):
                if str(obj.get("match_id") or "").strip():
                    entries.append(obj)
                    return
                # Compatibility: unwrap nested arrays of match dicts (e.g. {"matches": [...]} or {"败局归因": [...]})
                found_nested = False
                for val in obj.values():
                    if isinstance(val, list) and any(
                        isinstance(it, dict) and str(it.get("match_id") or "").strip() for it in val
                    ):
                        for it in val:
                            if isinstance(it, dict) and str(it.get("match_id") or "").strip():
                                entries.append(it)
                                found_nested = True
                if not found_nested:
                    entries.append(obj)

        try:
            whole = json.loads(text)
            _collect_entries(whole)
        except Exception:
            for ln in text.splitlines():
                s = ln.strip()
                if not s:
                    continue
                try:
                    item = json.loads(s)
                    _collect_entries(item)
                except Exception:
                    continue

        if not entries:
            return {"ok": False, "error": "未能解析有效的 JSON / JSONL 复盘结论，请检查格式。"}

        updated = 0
        parsed_with_mid = 0
        invalid_attributions: list[str] = []
        with self._lock, closing(self._connect()) as conn, conn:
            for item in entries:
                mid = str(item.get("match_id") or default_match_id or "").strip()
                if not mid:
                    continue
                parsed_with_mid += 1
                row = conn.execute("SELECT * FROM matches WHERE match_id = ?", (mid,)).fetchone()
                if row is None:
                    continue
                raw_att = str(item.get("attribution") or "").strip()
                if raw_att and raw_att not in ATTRIBUTION_LABELS:
                    if raw_att not in invalid_attributions:
                        invalid_attributions.append(raw_att)
                    att = str(row["attribution"] or "")
                else:
                    att = raw_att or str(row["attribution"] or "")
                add_bench = bool(item.get("add_to_benchmark")) or bool(row["in_benchmark"])
                summary_note = str(item.get("summary") or item.get("root_cause") or "").strip()
                new_notes = str(row["notes"] or "").strip()
                if summary_note and summary_note not in new_notes:
                    new_notes = f"{new_notes}\n[AI 复盘] {summary_note}".strip()[:2000]
                clean_analysis = sanitize_json_primitives(item)
                conn.execute(
                    """
                    UPDATE matches
                    SET analysis_json = ?, attribution = ?, in_benchmark = ?, notes = ?, updated_at = ?
                    WHERE match_id = ?
                    """,
                    (
                        json.dumps(clean_analysis, ensure_ascii=False),
                        att,
                        1 if add_bench else 0,
                        new_notes,
                        round(time.time(), 3),
                        mid,
                    ),
                )
                updated += 1

        if parsed_with_mid == 0:
            return {
                "ok": False,
                "error": (
                    "已解析到 JSON 内容，但未找到包含顶层 match_id 的记录。"
                    "请输出扁平 JSONL（每行一个含 match_id 的对象，可参考导出包中的 AI_REVIEW_PROMPT.md 与 analysis.example.jsonl）。"
                ),
            }
        if updated == 0:
            return {
                "ok": False,
                "error": f"未在本地样本库中找到匹配的 match_id 记录（共解析 {parsed_with_mid} 条）。",
            }
        warnings: list[str] = []
        if invalid_attributions:
            valid_list = " / ".join(ATTRIBUTION_LABELS.keys())
            warnings.append(
                f"检测到 {len(invalid_attributions)} 个非标准 attribution 值（{', '.join(invalid_attributions[:3])}），"
                f"已保留原分类；合法值仅为：{valid_list}"
            )
        msg = f"已导入并关联 {updated} 条 AI 复盘归因结论。"
        if warnings:
            msg = f"{msg} 注意：{warnings[0]}"
        return {"ok": True, "updated": updated, "warnings": warnings, "message": msg}

    # ------------------------------------------------------------------ AI Agent Prompt & Redacted Batch Export
    def build_ai_review_prompt(
        self,
        match_id: str,
        *,
        template: str = "lethal_and_order",
        focus_step_index: Optional[int] = None,
    ) -> dict[str, Any]:
        """Generate a 100% redacted, zero-API local AI Agent review prompt for Claude Code / Codex."""
        detail = self.get_match_detail(match_id)
        if detail is None:
            return {"ok": False, "error": f"未找到对局样本: {match_id}"}

        redactor = SampleRedactor(session_salt=match_id)
        red_detail, hits = redactor.redact_value(detail)
        steps: list[dict[str, Any]] = list(red_detail.get("steps") or ())

        # Select up to 8 most informative steps (focus step +/- 2, max drop step +/- 1, lethal / end steps)
        picked_indices: set[int] = set()
        if focus_step_index is not None:
            for idx, st in enumerate(steps):
                if int(st.get("step_index") or (idx + 1)) == int(focus_step_index):
                    for j in range(max(0, idx - 2), min(len(steps), idx + 3)):
                        picked_indices.add(j)
                    break
        max_drop_step = int(red_detail.get("max_drop_step") or 0)
        if max_drop_step > 0:
            for idx, st in enumerate(steps):
                if int(st.get("step_index") or 0) == max_drop_step:
                    for j in range(max(0, idx - 1), min(len(steps), idx + 2)):
                        picked_indices.add(j)
                    break
        if steps:
            picked_indices.add(0)
            picked_indices.add(len(steps) - 1)
            if len(picked_indices) < 6:
                stride = max(1, len(steps) // 5)
                for j in range(0, len(steps), stride):
                    if len(picked_indices) >= 8:
                        break
                    picked_indices.add(j)

        selected_steps = [steps[i] for i in sorted(picked_indices)[:10]]

        template_titles = {
            "lethal_and_order": "错失斩杀与出牌/攻击顺序深度复盘",
            "winrate_drop": "胜率骤降（ΔV）关键回合策略估值归因",
            "simulator_or_parser": "FasterStone 模拟器规则 vs Power.log 状态机解析偏差排查",
            "model_comparison": "当前策略路线评估与定向自博弈加练建议",
            "github_issue": "生成脱敏 GitHub Issue 技术反馈草稿",
        }
        task_title = template_titles.get(template, template_titles["lethal_and_order"])

        task_instructions = {
            "lethal_and_order": (
                "1. 逐核关键回合是否存在**错失斩杀（Missed Lethal）**或更优解场/抢血顺序（如先过牌再抉择、先光环/破圣盾再解场）。\n"
                "2. 对比 `action_text`（实际采用动作）与 `candidates`（备选动作及胜率评分），指出估值网络或搜索预算是否低估了更优分支。\n"
                "3. 给出明确的归因分类（`strategy_value` / `simulator_rule` / `log_parser` / `box_ocr_dom`）。"
            ),
            "winrate_drop": (
                "1. 聚焦 `max_winrate_drop` 所在回合及前后盘面，拆解导致胜率大幅滑坡的根本原因（我方失误 vs 对手高上限展开）。\n"
                "2. 判断该局面是否适合加入「实战错题基准集（Hard-Case Benchmark）」作为后续模型训练后的回归门禁。"
            ),
            "simulator_or_parser": (
                "1. 检查 `anomalies`、`quality_tags` 与盘面快照中的法力值、随从状态（休眠/嘲讽/地标冷却/发现选项）是否与《炉石传说》37.2.2 真实规则一致。\n"
                "2. 区分问题属于 C# `FasterStone` 模拟器卡牌结算偏差（`simulator_rule`），还是 Python `Power.log` 状态追踪偏差（`log_parser`）。"
            ),
            "model_comparison": (
                "1. 结合我方套牌与推断的对手原型卡组（`opp_archetype`），分析我方宏观对局计划（留牌策略、资源交换节奏、致胜点）是否偏离最优策略。\n"
                "2. 给出在 `HearthPilot-Client` 模型训练中心针对该对局组合进行 FasterStone 定向自博弈加练的轮数与采样建议。"
            ),
            "github_issue": (
                "1. 基于下方完全脱敏的对局元数据、异常记录与盘面快照，撰写一份结构清晰的 GitHub Issue Markdown 草稿（包含复现通道、回合现象、根因初判与关键 JSON 片段）。"
            ),
        }.get(template, "")

        header_meta = {
            "match_id": red_detail.get("match_id"),
            "channel": red_detail.get("channel_label") or red_detail.get("channel"),
            "strategy": red_detail.get("strategy_label") or red_detail.get("strategy_key"),
            "model_name": red_detail.get("model_name"),
            "result": red_detail.get("result"),
            "matchup": f"{red_detail.get('my_class_zh')} ({red_detail.get('my_deck_name') or '未知'}) vs {red_detail.get('opp_class_zh')} ({red_detail.get('opp_archetype') or '未知原型'})",
            "going_first": red_detail.get("going_first"),
            "turns": red_detail.get("turns"),
            "steps_count": red_detail.get("steps_count"),
            "max_winrate_drop_pp": red_detail.get("max_winrate_drop"),
            "max_drop_turn": red_detail.get("max_drop_turn"),
            "quality_tags": red_detail.get("quality_tags"),
            "anomalies": red_detail.get("anomalies"),
            "my_deck_code": red_detail.get("my_deck_code"),
            "opp_inferred_deck_code": red_detail.get("opp_deck_code"),
        }

        prompt = (
            f"# HearthPilot-Client AI 对局深度复盘任务：{task_title}\n\n"
            "你正在辅助分析一局《炉石传说》（HearthPilot-Client 采集并已严格脱敏）的决策轨迹样本。\n"
            "请按以下要求完成分析：\n"
            f"{task_instructions}\n\n"
            "## 一、对局摘要（已脱敏）\n"
            f"```json\n{json.dumps(header_meta, ensure_ascii=False, indent=2)}\n```\n\n"
            f"## 二、关键决策步盘面与候选动作快照（共精选 {len(selected_steps)} / {len(steps)} 步）\n"
            f"```json\n{json.dumps(selected_steps, ensure_ascii=False, indent=2)}\n```\n\n"
            "## 三、结构化回填输出（请固定在回答末尾附带此代码块，以便一键导回 HearthPilot-Client 样本与错题库）\n"
            "```json\n"
            + json.dumps(
                {
                    "match_id": red_detail.get("match_id"),
                    "attribution": "strategy_value",
                    "key_turn": red_detail.get("max_drop_turn") or 1,
                    "add_to_benchmark": True,
                    "root_cause": "在此填写一句话核心根因结论",
                    "recommended_play": "在此填写更优打法路线或修复建议",
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n```\n"
        )
        final_prompt, extra_hits = redactor.redact_text(prompt)
        return {
            "ok": True,
            "match_id": match_id,
            "template": template,
            "redaction_hits": hits + extra_hits,
            "prompt": final_prompt,
        }

    def export_matches_zip(
        self,
        match_ids: Iterable[str],
        *,
        output_path: Optional[Path] = None,
    ) -> dict[str, Any]:
        """Stream-export selected matches into a strictly redacted `.zip` bundle."""
        self._ensure_initialized()
        mids = list(dict.fromkeys(str(x).strip() for x in (match_ids or ()) if str(x).strip()))
        if not mids:
            return {"ok": False, "error": "请至少勾选 1 局样本后再导出。"}

        ts_label = datetime.now().strftime("%Y%m%d-%H%M%S")
        dst = (
            Path(output_path).resolve()
            if output_path is not None
            else (self.exports_dir / f"hpc-samples-redacted-{ts_label}.zip").resolve()
        )
        dst.parent.mkdir(parents=True, exist_ok=True)

        exported_summaries: list[dict[str, Any]] = []
        total_redactions = 0
        leak_warnings: list[str] = []

        tmp_zip = dst.with_name(dst.name + ".tmp")
        try:
            with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for mid in mids[:500]:
                    with self._lock:
                        with closing(self._connect()) as conn:
                            row = conn.execute("SELECT * FROM matches WHERE match_id = ?", (mid,)).fetchone()
                        if row is None:
                            continue
                        summary_obj = self._row_to_summary(row)
                        match_dir = self._safe_match_dir(row["rel_dir"])
                        if match_dir is None:
                            continue
                        file_sum_path = match_dir / "summary.json"
                        if file_sum_path.is_file():
                            try:
                                raw_fs = json.loads(file_sum_path.read_text(encoding="utf-8"))
                                summary_obj = {**raw_fs, **summary_obj}
                            except Exception:
                                pass
                        raw_steps = list(iter_archived_steps(match_dir, max_steps=MAX_STEPS_PER_MATCH))

                    redactor = SampleRedactor(session_salt=mid)
                    red_sum, hits_sum = redactor.redact_value(summary_obj)
                    total_redactions += hits_sum
                    sum_json_text = json.dumps(red_sum, ensure_ascii=False, indent=2)
                    leak_warnings.extend(verify_text_redacted(sum_json_text))
                    zf.writestr(f"matches/{mid}/summary.json", sum_json_text)

                    # Stream steps line-by-line into a bounded list per match
                    step_lines: list[str] = []
                    for step in raw_steps:
                        red_step, hits_st = redactor.redact_value(step)
                        total_redactions += hits_st
                        line_txt = json.dumps(red_step, ensure_ascii=False, separators=(",", ":"))
                        step_lines.append(line_txt)
                    steps_blob = "\n".join(step_lines) + ("\n" if step_lines else "")
                    leak_warnings.extend(verify_text_redacted(steps_blob))
                    zf.writestr(f"matches/{mid}/steps.jsonl", steps_blob)

                    exported_summaries.append({
                        "match_id": mid,
                        "channel": red_sum.get("channel"),
                        "result": red_sum.get("result"),
                        "my_class_zh": red_sum.get("my_class_zh"),
                        "opp_class_zh": red_sum.get("opp_class_zh"),
                        "my_deck_name": red_sum.get("my_deck_name"),
                        "strategy_label": red_sum.get("strategy_label"),
                        "opp_archetype": red_sum.get("opp_archetype"),
                        "turns": red_sum.get("turns"),
                        "steps_count": red_sum.get("steps_count"),
                        "max_winrate_drop": red_sum.get("max_winrate_drop"),
                        "attribution": red_sum.get("attribution"),
                    })

                if not exported_summaries:
                    return {"ok": False, "error": "选中的样本文件不存在或已被清理。"}

                if leak_warnings:
                    return {
                        "ok": False,
                        "redaction_clean": False,
                        "redactions": total_redactions,
                        "leak_warnings": leak_warnings[:10],
                        "error": f"隐私自检拦截：导出内容仍存在疑似敏感信息（{', '.join(leak_warnings[:3])}），已中止导出。",
                    }

                manifest = {
                    "schema_version": "1.0",
                    "bundle_type": "hpc_redacted_sample_bundle",
                    "exported_at": datetime.now().isoformat(timespec="seconds"),
                    "match_count": len(exported_summaries),
                    "redacted": True,
                    "redaction_hits": total_redactions,
                    "redaction_clean": True,
                    "matches": exported_summaries,
                }
                zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))

                example_mid = str(exported_summaries[0].get("match_id") or "m_example_0001")
                example_line = json.dumps(
                    {
                        "match_id": example_mid,
                        "attribution": "strategy_value",
                        "key_turn": 6,
                        "add_to_benchmark": True,
                        "root_cause": "T6 场攻足够斩杀但选择随从交换，错失斩杀窗口。",
                        "recommended_play": "优先法术直伤加全员打脸直接终结对局。",
                    },
                    ensure_ascii=False,
                )
                zf.writestr("analysis.example.jsonl", example_line + "\n")
                zf.writestr(
                    "AI_REVIEW_PROMPT.md",
                    (
                        "# HearthPilot-Client 多局脱敏样本批量 AI 复盘提示词\n\n"
                        "请将下方提示词与本压缩包目录一起交给 Claude Code / Codex / 豆包等本地 AI 工具：\n\n"
                        "---\n\n"
                        "你是一名《炉石传说》AI 策略与工程复盘分析师。请阅读本目录下的 `manifest.json`，"
                        "以及每局位于 `matches/<match_id>/summary.json` 和 `matches/<match_id>/steps.jsonl` 的脱敏轨迹，逐局完成败因/失误复盘，并**将最终结论输出为扁平 JSONL 文件 `analysis.jsonl`**。\n\n"
                        "## 严格输出格式要求（可直接导回客户端）\n\n"
                        "1. **每行一条扁平 JSON 对象**（JSONL 格式，禁止包在 `{\"总体结论\": ..., \"败局归因\": [...]}` 等嵌套结构中），顶层必须包含以下字段：\n"
                        "   - `match_id`（string）：与 `manifest.json` 中完全一致的对局 ID。\n"
                        "   - `attribution`（string，**严格四选一，禁止填写中文自由文本**）：\n"
                        "     - `strategy_value`：策略 / 估值网络决策失误（错失斩杀、出牌顺序、资源规划）\n"
                        "     - `simulator_rule`：模拟器 / 规则建模偏差（卡牌结算或机制理解偏差）\n"
                        "     - `log_parser`：日志状态机 / 盘面同步解析异常\n"
                        "     - `box_ocr_dom`：外部盒子 DOM / OCR 识别或操作确认异常\n"
                        "   - `key_turn`（integer）：最关键的转折回合号（无明显失误填 `0`）。\n"
                        "   - `add_to_benchmark`（boolean）：仅当该局存在**可复现、有回归验证价值的明确失误**时设为 `true`，否则为 `false`。\n"
                        "   - `root_cause`（string）：简明中文根因总结（建议 1-2 句）。\n"
                        "   - `recommended_play`（string）：该关键回合更优打法或修复建议。\n"
                        "2. **事实约束**：若某局 `channel` 为 `offline_import`，`steps.jsonl` 中可能缺少 `winrate` 或 `candidates` 字段，请仅基于真实盘面与出牌序列分析，**严禁编造胜率数值**。\n"
                        "3. 合法单行示例见同目录 `analysis.example.jsonl`。\n"
                    ),
                )
                zf.writestr(
                    "README_AI_REVIEW.md",
                    (
                        "# HearthPilot-Client 脱敏对局样本包\n\n"
                        "本压缩包由 `HearthPilot-Client · 样本与复盘库` 导出，已自动脱敏战网昵称（BattleTag）、玩家名、本机路径、私密自定义套牌标题与凭证信息。\n\n"
                        "## 目录结构\n"
                        "- `manifest.json`：本次导出的全部对局索引摘要。\n"
                        "- `AI_REVIEW_PROMPT.md`：**开箱即用的多局批量 AI 复盘提示词**（含字段规范与四分类枚举）。\n"
                        "- `analysis.example.jsonl`：合法的扁平 JSONL 导入示例。\n"
                        "- `matches/<match_id>/summary.json` & `steps.jsonl`：每局脱敏摘要与逐回合盘面步骤。\n\n"
                        "## 闭环复盘步骤\n"
                        "1. 解压后将目录连同 `AI_REVIEW_PROMPT.md` 交给本地 Claude Code / Codex / 豆包，生成 `analysis.jsonl`。\n"
                        "2. 打开客户端「样本与复盘库」→ 点击 **「导入 AI 复盘结论」**，粘贴 `analysis.jsonl` 内容即可自动关联归因并沉淀错题基准集。\n"
                    ),
                )
            os.replace(tmp_zip, dst)
        finally:
            try:
                tmp_zip.unlink(missing_ok=True)
            except OSError:
                pass

        return {
            "ok": True,
            "path": str(dst),
            "filename": dst.name,
            "match_count": len(exported_summaries),
            "redactions": total_redactions,
            "redaction_clean": len(leak_warnings) == 0,
            "size_bytes": dst.stat().st_size,
            "message": f"已导出 {len(exported_summaries)} 局脱敏样本包（{dst.name}）",
        }

    # ------------------------------------------------------------------ Training Handoff & Benchmark Evaluation
    def get_training_handoff(self, match_id: str) -> dict[str, Any]:
        """Extract ready-to-train own & inferred opponent 30-card deck codes for `ModelTrainingPanel`."""
        detail = self.get_match_detail(match_id, max_steps=5)
        if detail is None:
            return {"ok": False, "error": f"未找到样本: {match_id}"}
        my_code = str(detail.get("my_deck_code") or "").strip()
        opp_code = str(detail.get("opp_deck_code") or "").strip()
        my_name = str(detail.get("my_deck_name") or "").strip() or f"{detail.get('my_class_zh', '标准')}主练套牌"
        opp_arch = str(detail.get("opp_archetype") or "").strip()
        if not my_code:
            fb_name, fb_code = lookup_builtin_deck_fallback(
                strategy_key=str(detail.get("strategy_key") or ""),
                deck_name=my_name,
                hero_class=str(detail.get("my_class") or ""),
                allow_class_fallback=True,
            )
            if fb_code:
                my_code = fb_code
                if not detail.get("my_deck_name") and fb_name:
                    my_name = fb_name
        if not opp_code:
            opp_fb_name, opp_fb_code = lookup_builtin_deck_fallback(
                deck_name=opp_arch,
                hero_class=str(detail.get("opp_class") or ""),
                allow_class_fallback=True,
            )
            if opp_fb_code:
                opp_code = opp_fb_code
                if not opp_arch and opp_fb_name:
                    opp_arch = f"代表原型 · {opp_fb_name}"
        return {
            "ok": True,
            "match_id": match_id,
            "my_class": detail.get("my_class"),
            "my_class_zh": detail.get("my_class_zh"),
            "my_deck_name": my_name,
            "my_deck_code": my_code,
            "opp_class": detail.get("opp_class"),
            "opp_class_zh": detail.get("opp_class_zh"),
            "opp_archetype": opp_arch,
            "opp_deck_code": opp_code,
            "opp_deck_confidence": detail.get("opp_deck_confidence", 0.0),
            "suggested_rounds": 8,
            "suggested_games_per_round": 24,
            "can_direct_train": bool(my_code),
        }

    def run_benchmark_check(
        self,
        *,
        strategy_key: str = "rule:tempo",
        match_ids: Optional[Iterable[str]] = None,
    ) -> dict[str, Any]:
        """Evaluate Hard-Case Benchmark snapshots against an SDK/rule strategy to check decision alignment."""
        self._ensure_initialized()
        from hpc_protocol import CardEntityView, ChoiceOptionView, GameObservation, PlayerSideView
        from hpc_operator.perception.observation_adapter import enumerate_legal_actions
        from hpc_operator.runtime import sdk_host

        key = str(strategy_key or "rule:tempo").strip()
        if not sdk_host.is_sdk_strategy_key(key):
            key = "rule:tempo"
        bridge = sdk_host.build_sdk_decision_engine(key, record_matches=False, report=lambda _: None)

        try:
            with closing(self._connect()) as conn:
                if match_ids:
                    mids = [str(x).strip() for x in match_ids if str(x).strip()]
                    placeholders = ",".join("?" for _ in mids)
                    rows = conn.execute(
                        f"SELECT * FROM matches WHERE match_id IN ({placeholders}) ORDER BY created_at DESC LIMIT 50",
                        mids,
                    ).fetchall() if mids else []
                else:
                    rows = conn.execute(
                        "SELECT * FROM matches WHERE in_benchmark = 1 ORDER BY created_at DESC LIMIT 50"
                    ).fetchall()

            if not rows:
                return {
                    "ok": False,
                    "error": "当前「实战错题基准集」为空，请先在样本详情中将典型错题加入错题基准集。",
                }

            cases_out: list[dict[str, Any]] = []
            aligned_count = 0
            for row in rows:
                mid = str(row["match_id"])
                match_dir = self._safe_match_dir(row["rel_dir"])
                if match_dir is None:
                    continue
                steps = list(iter_archived_steps(match_dir, max_steps=MAX_STEPS_PER_MATCH))
                if not steps:
                    continue
                target_step_idx = int(row["max_drop_step"] or 0)
                chosen_step = next(
                    (s for s in steps if int(s.get("step_index") or 0) == target_step_idx),
                    None,
                )
                if chosen_step is None:
                    main_steps = [s for s in steps if s.get("phase") == "MAIN_ACTION" and s.get("board")]
                    chosen_step = main_steps[-1] if main_steps else steps[-1]

                board = chosen_step.get("board") or {}
                me_d = board.get("me") or {}
                opp_d = board.get("opponent") or {}

                me_hand = tuple(
                    CardEntityView(
                        slot=max(0, int(c.get("slot", i + 1)) - 1),
                        entity_id=int(c.get("entity_id") or 0) or None,
                        card_id=str(c.get("card_id") or ""),
                        name_zh=str(c.get("name_zh") or ""),
                        card_type=str(c.get("card_type") or "UNKNOWN"),  # type: ignore[arg-type]
                        cost=int(c.get("cost") or 0),
                        can_use=bool(c.get("can_use", False)),
                        is_coin=bool(c.get("is_coin", False)),
                    )
                    for i, c in enumerate(me_d.get("hand") or ())
                )
                me_board = tuple(
                    CardEntityView(
                        slot=max(0, int(m.get("slot", i + 1)) - 1),
                        entity_id=int(m.get("entity_id") or 0) or None,
                        card_id=str(m.get("card_id") or ""),
                        name_zh=str(m.get("name_zh") or ""),
                        card_type="LOCATION" if m.get("is_location") else "MINION",
                        atk=int(m.get("atk") or 0),
                        health=int(m.get("hp") or 0),
                        max_health=int(m.get("max_hp") or 0),
                        can_attack=bool(m.get("can_attack", False)),
                        can_use=bool(m.get("is_location") and not m.get("dormant")),
                        taunt=bool(m.get("taunt", False)),
                        divine_shield=bool(m.get("divine_shield", False)),
                        stealth=bool(m.get("stealth", False)),
                        frozen=bool(m.get("frozen", False)),
                        poisonous=bool(m.get("poisonous", False)),
                        reborn=bool(m.get("reborn", False)),
                        dormant=int(m.get("dormant") or 0),
                        is_location=bool(m.get("is_location", False)),
                    )
                    for i, m in enumerate(me_d.get("board") or ())
                )
                opp_board = tuple(
                    CardEntityView(
                        slot=max(0, int(m.get("slot", i + 1)) - 1),
                        entity_id=int(m.get("entity_id") or 0) or None,
                        card_id=str(m.get("card_id") or ""),
                        name_zh=str(m.get("name_zh") or ""),
                        card_type="LOCATION" if m.get("is_location") else "MINION",
                        atk=int(m.get("atk") or 0),
                        health=int(m.get("hp") or 0),
                        max_health=int(m.get("max_hp") or 0),
                        taunt=bool(m.get("taunt", False)),
                        divine_shield=bool(m.get("divine_shield", False)),
                        stealth=bool(m.get("stealth", False)),
                        frozen=bool(m.get("frozen", False)),
                        dormant=int(m.get("dormant") or 0),
                        is_location=bool(m.get("is_location", False)),
                    )
                    for i, m in enumerate(opp_d.get("board") or ())
                )
                choices = tuple(
                    ChoiceOptionView(
                        slot=max(0, int(ch.get("slot", i + 1)) - 1),
                        entity_id=int(ch.get("entity_id") or 0) or None,
                        card_id=str(ch.get("card_id") or ""),
                        name_zh=str(ch.get("name_zh") or ""),
                    )
                    for i, ch in enumerate(board.get("choices") or ())
                )
                phase_val = str(chosen_step.get("phase") or "MAIN_ACTION")
                if phase_val not in ("MULLIGAN", "MAIN_ACTION", "CHOICE", "TIMELINE"):
                    phase_val = "MAIN_ACTION"

                base_obs = GameObservation(
                    match_id=mid,
                    turn=int(chosen_step.get("turn") or 1),
                    phase=phase_val,  # type: ignore[arg-type]
                    is_my_turn=True,
                    deck_name=str(row["my_deck_name"] or ""),
                    deck_code=str(row["my_deck_code"] or ""),
                    me=PlayerSideView(
                        player_id=1,
                        hero_class=str(me_d.get("hero_class") or "UNKNOWN"),
                        hero=CardEntityView(
                            card_type="HERO",
                            card_id=str(me_d.get("card_id") or ""),
                            atk=int(me_d.get("atk") or 0),
                            health=int(me_d.get("hp") or 30),
                            max_health=int(me_d.get("max_hp") or 30),
                            armor=int(me_d.get("armor") or 0),
                            can_attack=int(me_d.get("atk") or 0) > 0,
                        ),
                        mana=int(me_d.get("mana") or 0),
                        max_mana=int(me_d.get("max_mana") or 0),
                        hand=me_hand,
                        hand_count=len(me_hand),
                        board=me_board,
                        deck_count=int(me_d.get("deck_count") or 15),
                    ),
                    opponent=PlayerSideView(
                        player_id=2,
                        hero_class=str(opp_d.get("hero_class") or "UNKNOWN"),
                        hero=CardEntityView(
                            card_type="HERO",
                            card_id=str(opp_d.get("card_id") or ""),
                            atk=int(opp_d.get("atk") or 0),
                            health=int(opp_d.get("hp") or 30),
                            max_health=int(opp_d.get("max_hp") or 30),
                            armor=int(opp_d.get("armor") or 0),
                        ),
                        board=opp_board,
                        hand_count=int(opp_d.get("hand_count") or 0),
                        deck_count=int(opp_d.get("deck_count") or 15),
                    ),
                    choice_options=choices,
                )
                obs = GameObservation(
                    **{**base_obs.__dict__, "legal_actions": enumerate_legal_actions(base_obs)}
                )
                t0 = time.perf_counter()
                trace = bridge.provider.decide(obs)
                dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                new_summary = trace.action.summary()
                rec_action = str(chosen_step.get("action_text") or "")
                same = bool(rec_action and (rec_action in new_summary or new_summary in rec_action))
                if same:
                    aligned_count += 1
                cases_out.append({
                    "match_id": mid,
                    "turn": int(chosen_step.get("turn") or 0),
                    "step_index": int(chosen_step.get("step_index") or 1),
                    "matchup": f"{row['my_class_zh']} vs {row['opp_class_zh']}",
                    "recorded_action": rec_action,
                    "recorded_winrate": chosen_step.get("winrate"),
                    "benchmark_action": new_summary,
                    "benchmark_winrate": round(float(trace.winrate) * 100.0, 2) if trace.winrate is not None else None,
                    "reason": str(trace.reason or ""),
                    "same_action": same,
                    "changed_from_blunder": not same,
                    "latency_ms": dt_ms,
                })
        finally:
            bridge.close()

        total = len(cases_out)
        return {
            "ok": True,
            "strategy_key": key,
            "total_cases": total,
            "same_count": aligned_count,
            "changed_count": total - aligned_count,
            "cases": cases_out,
        }


_GLOBAL_STORE_LOCK = threading.Lock()
_GLOBAL_STORE: Optional[SampleLibraryStore] = None
_PYTEST_TEMP_DIR: Optional[Path] = None


def _resolve_default_library_root() -> Path:
    global _PYTEST_TEMP_DIR
    env_dir = os.environ.get("HPC_SAMPLE_LIBRARY_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    if "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("HPC_HOME", "").strip():
        if _PYTEST_TEMP_DIR is None:
            import tempfile

            _PYTEST_TEMP_DIR = Path(tempfile.mkdtemp(prefix="hpc_pytest_samples_")).resolve()
        return _PYTEST_TEMP_DIR
    return (resolve_runtime_dir() / "logs" / "sample_library").resolve()


def get_sample_library(root_dir: Optional[Path] = None) -> SampleLibraryStore:
    """Return the process-wide `SampleLibraryStore` singleton (or a custom-rooted instance)."""
    global _GLOBAL_STORE
    if root_dir is not None:
        return SampleLibraryStore(root_dir=root_dir)
    target_root = _resolve_default_library_root()
    with _GLOBAL_STORE_LOCK:
        if _GLOBAL_STORE is None or _GLOBAL_STORE.root_dir != target_root:
            _GLOBAL_STORE = SampleLibraryStore(root_dir=target_root)
        return _GLOBAL_STORE


def _flush_on_exit() -> None:
    store = _GLOBAL_STORE
    if store is not None:
        try:
            store.finalize_active_match(result="INCOMPLETE")
        except Exception:
            pass
    if _PYTEST_TEMP_DIR is not None:
        shutil.rmtree(_PYTEST_TEMP_DIR, ignore_errors=True)


atexit.register(_flush_on_exit)
