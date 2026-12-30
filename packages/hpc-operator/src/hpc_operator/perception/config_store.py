"""Transactional SQLite-backed configuration store (built-in Python stdlib sqlite3).

Why SQLite instead of raw read-modify-write on ui_config.json?
- Python 3.12 (both macOS arm64 & Windows x64 bundled runtimes) ships sqlite3 built-in — zero user installs.
- Row-per-key storage + WAL + `BEGIN IMMEDIATE` transactions guarantee cross-thread AND cross-process
  concurrent updates (e.g. theme switcher, settings panel, scheduler, calibration tool) NEVER overwrite
  unrelated keys or truncate config to 0 bytes.
- Seamlessly migrates existing legacy `ui_config.json` on first open and maintains an atomic JSON mirror
  for read-only backward compatibility.
"""

from __future__ import annotations

import copy
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

_STORE_LOCK = threading.RLock()
_READ_CACHE: dict[str, tuple[tuple[tuple[int, int], ...], dict[str, Any]]] = {}

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS kv_config (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS kv_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def db_path_for(config_path: Path) -> Path:
    """Derive the SQLite database path adjacent to a ui_config.json path."""
    p = Path(config_path)
    if p.suffix.lower() == ".db":
        return p
    return p.with_suffix(".db")


def _connect(db_file: Path) -> sqlite3.Connection:
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file), timeout=15.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=15000;")
    conn.executescript(_SCHEMA_SQL)
    return conn


def _read_legacy_json(json_path: Path) -> tuple[dict[str, Any], bool]:
    if not json_path.is_file():
        return {}, False
    for attempt in range(2):
        try:
            raw = json_path.read_text(encoding="utf-8")
            parsed = json.loads(raw)
            return (parsed if isinstance(parsed, dict) else {}), False
        except Exception:
            if attempt == 0:
                time.sleep(0.02)
                continue
            return {}, True
    return {}, True


def _write_json_mirror(json_path: Path, data: dict[str, Any]) -> tuple[int, int] | None:
    """Write an atomic read-only compatibility snapshot to ui_config.json."""
    try:
        json_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        tmp = json_path.parent / f".{json_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, json_path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        st = json_path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _get_meta(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM kv_meta WHERE key = ?", (key,)).fetchone()
    return str(row[0]) if row else ""


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO kv_meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def _fetch_all_rows(conn: sqlite3.Connection) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val_json in conn.execute("SELECT key, value_json FROM kv_config ORDER BY key"):
        try:
            out[str(key)] = json.loads(val_json)
        except Exception:
            continue
    return out


def _sync_from_external_json_if_needed(conn: sqlite3.Connection, json_path: Path) -> bool:
    """Import legacy or externally edited ui_config.json into SQLite inside an active transaction.

    Returns True if parsing an existing ui_config.json failed (caller must not clobber it).
    """
    if not json_path.is_file():
        return False
    try:
        st = json_path.stat()
        sig = f"{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return False

    last_sig = _get_meta(conn, "mirror_sig")
    if last_sig == sig:
        return False

    data, parse_failed = _read_legacy_json(json_path)
    if parse_failed:
        return True

    now = time.time()
    # External manual edit or first-time migration from ui_config.json: upsert its keys cleanly.
    for k, v in data.items():
        conn.execute(
            "INSERT INTO kv_config(key, value_json, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
            (str(k), json.dumps(v, ensure_ascii=False), now),
        )
    _set_meta(conn, "mirror_sig", sig)
    return False


def _stat_pair(path: Path) -> tuple[int, int]:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, 0)


def _files_sig(db_file: Path, json_path: Path) -> tuple[tuple[int, int], ...]:
    wal_stat = _stat_pair(Path(str(db_file) + "-wal"))
    # A 0-byte -wal (and -shm) is created/deleted whenever any SQLite connection merely opens/closes
    # in WAL mode without writing; only a non-empty WAL contains uncheckpointed mutations.
    effective_wal = wal_stat if wal_stat[1] > 0 else (0, 0)
    return (
        _stat_pair(db_file),
        effective_wal,
        _stat_pair(json_path),
    )


def _cache_key(db_file: Path, json_path: Path) -> str:
    return f"{os.path.normcase(str(db_file.resolve()))}|{os.path.normcase(str(json_path.resolve()))}"


def read_all(config_path: Path) -> tuple[dict[str, Any], bool]:
    """Read the full configuration dictionary from SQLite (migrating legacy JSON if needed).

    Uses a stat-validated in-memory cache and lock-free read-only SQLite queries on the common
    path so high-frequency `/api/status` polls NEVER acquire `BEGIN IMMEDIATE` write locks or
    contend on WAL fsyncs. Falls back to `BEGIN IMMEDIATE` only when creating the DB or
    ingesting an externally edited `ui_config.json`.

    Returns `(config_dict, legacy_parse_failed)`.
    """
    json_path = Path(config_path)
    db_file = db_path_for(json_path)
    ckey = _cache_key(db_file, json_path)

    with _STORE_LOCK:
        sig = _files_sig(db_file, json_path)
        if sig[0] != (0, 0):
            cached = _READ_CACHE.get(ckey)
            if cached is not None and cached[0] == sig:
                return copy.deepcopy(cached[1]), False

        # If DB does not exist yet and JSON is broken, preserve broken JSON without creating DB.
        if not db_file.is_file() and json_path.is_file():
            data, parse_failed = _read_legacy_json(json_path)
            if parse_failed:
                return {}, True
            if not data:
                return {}, False

        # Fast read-only path when DB already exists and external ui_config.json has not changed.
        if db_file.is_file():
            need_write_sync = False
            try:
                ro_conn = sqlite3.connect(str(db_file), timeout=15.0, isolation_level=None)
                try:
                    ro_conn.execute("PRAGMA busy_timeout=15000;")
                    if json_path.is_file():
                        json_sig_str = f"{sig[2][0]}:{sig[2][1]}"
                        last_sig = _get_meta(ro_conn, "mirror_sig")
                        if last_sig != json_sig_str:
                            need_write_sync = True
                    if not need_write_sync:
                        result = _fetch_all_rows(ro_conn)
                        _READ_CACHE[ckey] = (_files_sig(db_file, json_path), copy.deepcopy(result))
                        return result, False
                finally:
                    ro_conn.close()
            except sqlite3.OperationalError:
                need_write_sync = True

        conn = _connect(db_file)
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                parse_failed = _sync_from_external_json_if_needed(conn, json_path)
                result = _fetch_all_rows(conn)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        if not parse_failed:
            _READ_CACHE[ckey] = (_files_sig(db_file, json_path), copy.deepcopy(result))
        return result, parse_failed


def update_keys(config_path: Path, patch: dict[str, Any], *, mirror_json: bool = True) -> dict[str, Any]:
    """Atomically upsert only the specified keys in SQLite (`BEGIN IMMEDIATE`) and return full config."""
    json_path = Path(config_path)
    db_file = db_path_for(json_path)
    ckey = _cache_key(db_file, json_path)
    with _STORE_LOCK:
        conn = _connect(db_file)
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _sync_from_external_json_if_needed(conn, json_path)
                now = time.time()
                for k, v in patch.items():
                    conn.execute(
                        "INSERT INTO kv_config(key, value_json, updated_at) VALUES (?, ?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
                        (str(k), json.dumps(v, ensure_ascii=False), now),
                    )
                full = _fetch_all_rows(conn)
                if mirror_json:
                    mirror_stat = _write_json_mirror(json_path, full)
                    if mirror_stat is not None:
                        _set_meta(conn, "mirror_sig", f"{mirror_stat[0]}:{mirror_stat[1]}")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        _READ_CACHE[ckey] = (_files_sig(db_file, json_path), copy.deepcopy(full))
        return full


def replace_all(config_path: Path, data: dict[str, Any], *, mirror_json: bool = True) -> dict[str, Any]:
    """Atomically merge/write keys into SQLite without dropping unrelated keys unless explicitly overwritten."""
    return update_keys(config_path, data, mirror_json=mirror_json)
