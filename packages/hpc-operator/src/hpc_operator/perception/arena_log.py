"""Cross-platform Hearthstone `[Arena]` log configuration and `Arena.log` incremental tracker."""

from __future__ import annotations

import base64
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Optional, Union

from .card_catalog import default_catalog
from .power_log import find_latest_power_log, find_latest_session_dir

_ARENA_SECTION_BLOCK = (
    "[Arena]\n"
    "LogLevel=1\n"
    "FilePrinting=true\n"
    "ConsolePrinting=false\n"
    "ScreenPrinting=false\n"
)

_REQUIRED_SECTIONS = ("Power", "LoadingScreen", "Decks", "Arena")

_RE_SET_DRAFT_MODE = re.compile(r"SetDraftMode\s*-\s*(\S+)", re.IGNORECASE)
_RE_HERO_CARD = re.compile(r"Hero\s+Card(?:ID)?\s*=\s*([A-Za-z0-9_]+)", re.IGNORECASE)
_RE_DECK_CARD = re.compile(
    r"(?:Deck\s+card\s*:?|Draft\s+deck\s+contains\s+card\s*:?)\s*([A-Za-z0-9_]+)",
    re.IGNORECASE,
)
_RE_CLIENT_CHOOSES = re.compile(r"Client\s+chooses:.*?\(([A-Za-z0-9_]+)\)", re.IGNORECASE)
_RE_ON_CHOSEN = re.compile(r"OnChosen\(\):.*?hero=([A-Za-z0-9_]+)", re.IGNORECASE)
_RE_SLOT_NUM = re.compile(r"\bSlot[=:\s]+(\d+)", re.IGNORECASE)
_RE_WINS = re.compile(r"\bwins[=:\s]+(\d+)", re.IGNORECASE)
_RE_LOSSES = re.compile(r"\blosses[=:\s]+(\d+)", re.IGNORECASE)
_RE_DRAFT_DECK_ID = re.compile(r"Draft\s+Deck\s+(?:with\s+)?ID:\s*(\d+)", re.IGNORECASE)
_RE_DECKS_LOG_TITLE = re.compile(r"###\s*(.+?)\s*$")
_RE_DECKS_LOG_ID = re.compile(r"#\s*Deck\s+ID:\s*(\d+)", re.IGNORECASE)
_RE_DECKSTRING_LINE = re.compile(r"(?:^|\s)(AA[A-Za-z0-9+/]{10,}={0,2})(?:\s|$)")
_ARENA_DECK_TITLE_HINTS = ("竞技模式", "竞技场", "arena", "underground")


def candidate_log_config_paths() -> list[Path]:
    """Return platform-standard `log.config` locations for macOS and Windows."""
    if sys.platform == "darwin":
        home = Path.home()
        primary = home / "Library" / "Preferences" / "Blizzard" / "Hearthstone" / "log.config"
        secondary = home / "Library" / "Application Support" / "Blizzard" / "Hearthstone" / "log.config"
        paths = [primary]
        try:
            if secondary.parent.is_dir():
                paths.append(secondary)
        except OSError:
            pass
        return paths
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            return [Path(local_app) / "Blizzard" / "Hearthstone" / "log.config"]
    return []


def ensure_arena_log_config(explicit_path: Optional[Union[str, Path]] = None) -> dict[str, Any]:
    """Ensure `[Arena]` (and standard sections if creating fresh) is enabled in Hearthstone's `log.config`."""
    targets = [Path(explicit_path)] if explicit_path is not None else candidate_log_config_paths()
    changed_paths: list[str] = []
    checked_paths: list[str] = []

    for cfg_path in targets:
        checked_paths.append(str(cfg_path))
        try:
            existing = cfg_path.read_text(encoding="utf-8", errors="ignore") if cfg_path.is_file() else ""
        except OSError:
            continue

        if not existing.strip():
            blocks = []
            for sec in _REQUIRED_SECTIONS:
                extra = "Verbose=1\n" if sec == "Power" else ""
                blocks.append(
                    f"[{sec}]\nLogLevel=1\nFilePrinting=true\nConsolePrinting=false\nScreenPrinting=false\n{extra}"
                )
            new_text = "\n".join(blocks).strip() + "\n"
        else:
            if re.search(r"^\s*\[Arena\]\s*$", existing, flags=re.IGNORECASE | re.MULTILINE):
                # Ensure LogLevel=1 and FilePrinting=true inside [Arena] section
                def _patch_arena_sec(match: re.Match[str]) -> str:
                    sec_body = match.group(0)
                    if re.search(r"LogLevel\s*=", sec_body, re.IGNORECASE):
                        sec_body = re.sub(r"LogLevel\s*=\s*\S+", "LogLevel=1", sec_body, flags=re.IGNORECASE)
                    else:
                        sec_body = sec_body.rstrip() + "\nLogLevel=1\n"
                    if not re.search(r"FilePrinting\s*=\s*true", sec_body, re.IGNORECASE):
                        if re.search(r"FilePrinting\s*=", sec_body, re.IGNORECASE):
                            sec_body = re.sub(r"FilePrinting\s*=\s*\S+", "FilePrinting=true", sec_body, flags=re.IGNORECASE)
                        else:
                            sec_body = sec_body.rstrip() + "\nFilePrinting=true\n"
                    return sec_body

                new_text = re.sub(
                    r"(?ims)^\s*\[Arena\]\s*$.*?(?=^\s*\[|\Z)",
                    _patch_arena_sec,
                    existing,
                )
            else:
                new_text = existing.rstrip() + "\n\n" + _ARENA_SECTION_BLOCK

        if new_text != existing:
            try:
                cfg_path.parent.mkdir(parents=True, exist_ok=True)
                cfg_path.write_text(new_text, encoding="utf-8")
                changed_paths.append(str(cfg_path))
            except OSError:
                continue

    return {
        "checked_paths": checked_paths,
        "changed_paths": changed_paths,
        "arena_log_config_changed": bool(changed_paths),
    }


def find_latest_arena_log(log_root: Union[str, Path]) -> Optional[Path]:
    """Return `Arena.log` in the newest Hearthstone session directory (or direct root)."""
    if not log_root:
        return None
    session_dir = find_latest_session_dir(log_root)
    if session_dir is not None:
        try:
            cand = session_dir / "Arena.log"
            if cand.is_file():
                return cand
        except OSError:
            pass
    try:
        root = Path(log_root)
        direct = root / "Arena.log"
        if direct.is_file():
            return direct
    except OSError:
        pass
    return None


def find_recent_arena_log(log_root: Union[str, Path], *, max_sessions: int = 5) -> Optional[Path]:
    """Find `Arena.log` in the newest session first, falling back to recent sessions when idle."""
    latest = find_latest_arena_log(log_root)
    if latest is not None:
        return latest
    if not log_root:
        return None
    try:
        root = Path(log_root)
        if not root.is_dir():
            return None
        sessions = sorted(
            (p for p in root.iterdir() if p.is_dir() and p.name.startswith("Hearthstone_")),
            key=lambda p: p.name,
            reverse=True,
        )
        for sess in sessions[: max(1, int(max_sessions))]:
            cand = sess / "Arena.log"
            if cand.is_file():
                return cand
    except OSError:
        pass
    return None


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    value = 0
    shift = 0
    n = len(buf)
    while pos < n:
        b = buf[pos]
        pos += 1
        value |= (b & 0x7F) << shift
        if not (b & 0x80):
            return value, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint_overflow")
    raise ValueError("varint_truncated")


_DBF_CACHE_LOCK = threading.Lock()
_DBF_CACHE_SIG: tuple[int, int] = (0, 0)
_DBF_CACHE_MAP: dict[int, str] = {}


def _default_dbf_to_card_id() -> dict[int, str]:
    """Cached dbfId -> cardId lookup so decoding 100+ deckstrings never rebuilds a 20k-card dict per call."""
    global _DBF_CACHE_SIG, _DBF_CACHE_MAP
    cat = default_catalog()
    raw_db = cat.raw_cards_dict() if cat is not None else {}
    sig = (id(raw_db), len(raw_db))
    if sig == _DBF_CACHE_SIG and _DBF_CACHE_MAP:
        return _DBF_CACHE_MAP
    with _DBF_CACHE_LOCK:
        if sig == _DBF_CACHE_SIG and _DBF_CACHE_MAP:
            return _DBF_CACHE_MAP
        lookup: dict[int, str] = {}
        for cid, meta in raw_db.items():
            dbf = meta.get("dbfId")
            if dbf is not None:
                try:
                    lookup[int(dbf)] = cid
                except (TypeError, ValueError):
                    pass
        _DBF_CACHE_MAP = lookup
        _DBF_CACHE_SIG = sig
        return lookup


def decode_hearthstone_deckstring_full(
    deckstring: str,
    *,
    dbf_to_card_id: Optional[dict[int, str]] = None,
) -> Optional[dict[str, Any]]:
    """Decode a Hearthstone Base64 Deckstring (`AAE...`) including optional Sideboards (E.T.C. / Zilliax 3000)."""
    raw_code = str(deckstring or "").strip()
    if not raw_code:
        return None
    try:
        pad = "=" * ((4 - len(raw_code) % 4) % 4)
        buf = base64.b64decode(raw_code + pad, validate=False)
        if len(buf) < 4 or buf[0] != 0:
            return None
        pos = 1
        version, pos = _read_varint(buf, pos)
        if version != 1:
            return None
        fmt_code, pos = _read_varint(buf, pos)
        num_heroes, pos = _read_varint(buf, pos)
        hero_dbfs: list[int] = []
        for _ in range(num_heroes):
            h_dbf, pos = _read_varint(buf, pos)
            hero_dbfs.append(h_dbf)
        card_entries: list[tuple[int, int]] = []
        for fixed_count in (1, 2):
            cnt, pos = _read_varint(buf, pos)
            for _ in range(cnt):
                c_dbf, pos = _read_varint(buf, pos)
                card_entries.append((c_dbf, fixed_count))
        num_multi, pos = _read_varint(buf, pos)
        for _ in range(num_multi):
            c_dbf, pos = _read_varint(buf, pos)
            c_num, pos = _read_varint(buf, pos)
            if 0 < c_num <= 40:
                card_entries.append((c_dbf, c_num))
        sideboard_entries: list[tuple[int, int, int]] = []
        if pos < len(buf):
            has_sb, pos = _read_varint(buf, pos)
            if has_sb == 1:
                for fixed_sb in (1, 2):
                    if pos >= len(buf):
                        break
                    sb_cnt, pos = _read_varint(buf, pos)
                    for _ in range(sb_cnt):
                        s_dbf, pos = _read_varint(buf, pos)
                        owner_dbf, pos = _read_varint(buf, pos)
                        sideboard_entries.append((s_dbf, owner_dbf, fixed_sb))
                if pos < len(buf):
                    sb_multi, pos = _read_varint(buf, pos)
                    for _ in range(sb_multi):
                        s_dbf, pos = _read_varint(buf, pos)
                        s_num, pos = _read_varint(buf, pos)
                        owner_dbf, pos = _read_varint(buf, pos)
                        if 0 < s_num <= 10:
                            sideboard_entries.append((s_dbf, owner_dbf, s_num))
    except Exception:
        return None

    lookup = dbf_to_card_id
    if lookup is None:
        lookup = _default_dbf_to_card_id()

    hero_card_id = lookup.get(hero_dbfs[0], "") if hero_dbfs else ""
    cards_out: list[str] = []
    for dbf, count in card_entries:
        cid = lookup.get(dbf)
        if cid:
            cards_out.extend([cid] * count)
    if not cards_out:
        return None

    sideboards_out: list[dict[str, Any]] = []
    for s_dbf, owner_dbf, s_cnt in sideboard_entries:
        s_cid = lookup.get(s_dbf, "")
        o_cid = lookup.get(owner_dbf, "")
        if s_cid:
            sideboards_out.append({
                "card_id": s_cid,
                "owner_card_id": o_cid,
                "count": int(s_cnt),
            })

    return {
        "hero_card_id": hero_card_id,
        "format_code": int(fmt_code),
        "cards": cards_out,
        "sideboards": sideboards_out,
    }


def decode_hearthstone_deckstring(
    deckstring: str,
    *,
    dbf_to_card_id: Optional[dict[int, str]] = None,
) -> Optional[tuple[str, list[str]]]:
    """Decode a Hearthstone Base64 Deckstring (`AAE...`) into `(hero_card_id, expanded_card_ids)`."""
    full = decode_hearthstone_deckstring_full(deckstring, dbf_to_card_id=dbf_to_card_id)
    if full is None:
        return None
    return str(full["hero_card_id"]), list(full["cards"])


def read_arena_deck_from_decks_log(
    log_root: Union[str, Path],
    *,
    draft_deck_id: str = "",
    max_sessions: int = 3,
    dbf_to_card_id: Optional[dict[int, str]] = None,
) -> Optional[dict[str, Any]]:
    """Recover an active Arena deck from Hearthstone's `Decks.log` by matching Deck ID or Arena title."""
    if not log_root:
        return None
    target_id = str(draft_deck_id or "").strip()
    try:
        root = Path(log_root)
        if not root.is_dir():
            return None
        candidate_files: list[Path] = []
        sessions = sorted(
            (p for p in root.iterdir() if p.is_dir() and p.name.startswith("Hearthstone_")),
            key=lambda p: p.name,
            reverse=True,
        )
        for sess in sessions[: max(1, int(max_sessions))]:
            p = sess / "Decks.log"
            if p.is_file():
                candidate_files.append(p)
        direct = root / "Decks.log"
        if direct.is_file():
            candidate_files.append(direct)
    except OSError:
        return None

    best_id_match: Optional[tuple[str, str, str]] = None
    best_started_match: Optional[tuple[str, str, str]] = None
    best_title_match: Optional[tuple[str, str, str]] = None

    for decks_path in candidate_files:
        try:
            text = decks_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        cur_title = ""
        cur_id = ""
        awaiting_arena_start = False
        for raw_ln in text.splitlines():
            if "Starting Arena Game With Deck:" in raw_ln or "Finding Arena Game With Deck:" in raw_ln:
                awaiting_arena_start = True
                cur_title = ""
                cur_id = ""
                continue
            if "###" in raw_ln:
                m_title = _RE_DECKS_LOG_TITLE.search(raw_ln)
                cur_title = m_title.group(1).strip() if m_title else ""
                cur_id = ""
                continue
            m_id = _RE_DECKS_LOG_ID.search(raw_ln)
            if m_id:
                cur_id = m_id.group(1).strip()
                continue
            m_code = _RE_DECKSTRING_LINE.search(raw_ln)
            if m_code:
                code = m_code.group(1).strip()
                if target_id and cur_id == target_id:
                    best_id_match = (cur_id, cur_title, code)
                elif awaiting_arena_start:
                    best_started_match = (cur_id, cur_title or "竞技场套牌", code)
                elif any(h in cur_title.lower() for h in _ARENA_DECK_TITLE_HINTS):
                    best_title_match = (cur_id, cur_title, code)
                awaiting_arena_start = False
        if best_id_match is not None:
            break
        if not target_id and (best_started_match is not None or best_title_match is not None):
            break

    chosen = best_id_match or best_started_match or best_title_match
    if chosen is None:
        return None
    deck_id, deck_title, code = chosen
    decoded = decode_hearthstone_deckstring(code, dbf_to_card_id=dbf_to_card_id)
    if decoded is None:
        return None
    hero_card_id, card_ids = decoded
    cat = default_catalog()
    hero_class = cat.resolve_hero_class(hero_card_id) if (cat is not None and hero_card_id) else ""
    return {
        "draft_deck_id": deck_id,
        "title": deck_title,
        "hero_card_id": hero_card_id,
        "hero_class": hero_class,
        "drafted_cards": card_ids,
    }


def inspect_unfinished_power_game(log_root: str) -> Optional[dict[str, Any]]:
    """Inspect the latest `Power.log` for an unfinished game and report its GameType and CREATE_GAME byte offset."""
    path = find_latest_power_log(log_root) if log_root else None
    if path is None:
        return None
    try:
        file_size = path.stat().st_size
    except OSError:
        return None
    if file_size <= 0:
        return None

    create_offset: Optional[int] = None
    has_running_or_entity = False
    game_type = ""
    with path.open("rb") as stream:
        end = file_size
        suffix = b""
        while end > 0:
            size = min(end, 65536)
            chunk_start = end - size
            stream.seek(chunk_start)
            data = stream.read(size) + suffix
            raw_lines = data.splitlines(keepends=True)
            if chunk_start > 0 and raw_lines:
                suffix = raw_lines.pop(0)
            else:
                suffix = b""
            cursor = chunk_start + len(data)
            for raw in reversed(raw_lines):
                line_start = cursor - len(raw)
                cursor = line_start
                if not game_type and b"GameType=" in raw:
                    m = re.search(rb"\bGameType\s*=\s*(\w+)", raw)
                    if m:
                        game_type = m.group(1).decode("ascii", errors="ignore").upper()
                if b"GameState.DebugPrintPower()" in raw:
                    if b"tag=STATE value=COMPLETE" in raw:
                        return None
                    if b"GameEntity EntityID=" in raw or b"tag=STATE value=RUNNING" in raw:
                        has_running_or_entity = True
                    if b"CREATE_GAME" in raw:
                        create_offset = line_start
                        break
            if create_offset is not None:
                break
            end = chunk_start

    if not has_running_or_entity:
        return None
    return {
        "path": path,
        "create_offset": int(create_offset or 0),
        "game_type": game_type,
        "is_arena": create_offset is not None and game_type in ("GT_ARENA", "GT_UNDERGROUND_ARENA"),
    }


def has_unfinished_power_game(log_root: str) -> bool:
    """Check the last game once before accepting draft clicks, without touching the ladder FSM."""
    return inspect_unfinished_power_game(log_root) is not None


def arena_power_updates(log_root: str, path: Path, offset: int):
    """Feed the FSM only the new game following our Start click, never an earlier session."""
    import time
    from . import log_op
    from .config import LOG_TAIL_WAIT_INTERVAL

    started = typed = has_entity = False
    batch = log_op.LogInfoContainer(log_op.LOG_CONTAINER_INFO, path)
    while True:
        if find_latest_session_dir(log_root) != path.parent:
            raise RuntimeError("炉石日志会话已切换，停止竞技场接管")
        had_bytes = False
        if path.exists():
            with path.open("rb") as stream:
                if stream.seek(0, os.SEEK_END) < offset:
                    raise RuntimeError("Power.log 已重置，停止竞技场接管")
                stream.seek(offset)
                for raw in stream:
                    if not raw.endswith(b"\n"):
                        break
                    had_bytes = True
                    offset += len(raw)
                    line = raw.decode("utf-8", errors="replace")
                    kind = re.search(r"\bGameType\s*=\s*(\w+)", line)
                    if kind:
                        if kind[1] not in ("GT_ARENA", "GT_UNDERGROUND_ARENA"):
                            raise RuntimeError("检测到非竞技场对局，停止接管")
                        typed = True
                    event = log_op.parse_line(line)
                    if event is None:
                        continue
                    if event.line_type == log_op.LOG_LINE_CREATE_GAME:
                        if started:
                            raise RuntimeError("对局已切换，停止竞技场接管")
                        started = True
                    if started:
                        batch.append_info(event)
                        if event.line_type == log_op.LOG_LINE_GAME_ENTITY:
                            has_entity = True
        elif offset:
            raise RuntimeError("Power.log 已消失，停止竞技场接管")
        if typed and has_entity:
            if not had_bytes and not batch.message_list:
                time.sleep(min(0.08, max(0.02, float(LOG_TAIL_WAIT_INTERVAL))))
            yield batch
            batch = log_op.LogInfoContainer(log_op.LOG_CONTAINER_INFO, path)
        else:
            yield None


class ArenaLogTracker:
    """Incremental stateful parser for Hearthstone's `Arena.log`."""

    def __init__(
        self,
        log_root: Union[str, Path] = "",
        *,
        package_lookup: Optional[Callable[[str], tuple[str, ...]]] = None,
    ) -> None:
        self.log_root = str(log_root or "")
        self._package_lookup = package_lookup
        self._lock = threading.RLock()
        self._tailed_path: Optional[Path] = None
        self._offset: int = 0
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.draft_deck_id: str = ""
            self.draft_mode: str = ""
            self.hero_card_id: str = ""
            self.hero_class: str = ""
            self.drafted_cards: list[str] = []
            self.slot_num: int = 0
            self.pick_seq: int = 0
            self.wins: int = 0
            self.losses: int = 0
            self.last_chosen_card_id: str = ""
            self._reading_contents_dump: bool = False
            self._contents_buffer: list[str] = []
            self._pending_package_companions: list[str] = []
            self._decks_log_checked_id: str = ""

    def _commit_contents_dump_if_ready(self) -> None:
        if not self._reading_contents_dump:
            return
        if self._contents_buffer:
            # Accept authoritative snapshot when starting fresh, reconnecting, or after post-loss deck edit (35->30)
            if not self.drafted_cards or len(self._contents_buffer) != len(self.drafted_cards):
                if len(self._contents_buffer) >= len(self.drafted_cards) or len(self.drafted_cards) > 30:
                    self.drafted_cards = list(self._contents_buffer)
        self._reading_contents_dump = False
        self._contents_buffer = []
        self._pending_package_companions.clear()

    def _resolve_hero_class(self, card_id: str) -> str:
        cat = default_catalog()
        if cat is not None:
            cls = cat.resolve_hero_class(card_id)
            if cls:
                return cls
        return ""

    def feed_line(self, raw_line: str) -> None:
        line = str(raw_line or "").strip()
        if not line:
            return
        with self._lock:
            m_deck_card = _RE_DECK_CARD.search(line)
            if m_deck_card:
                cid = m_deck_card.group(1).strip()
                if cid:
                    self._reading_contents_dump = True
                    self._contents_buffer.append(cid)
                return

            if self._reading_contents_dump and not _RE_DRAFT_DECK_ID.search(line):
                self._commit_contents_dump_if_ready()

            m_deck_id = _RE_DRAFT_DECK_ID.search(line)
            if m_deck_id:
                new_id = m_deck_id.group(1)
                if self.draft_deck_id and self.draft_deck_id != new_id:
                    # A brand-new Arena ticket started: clear all stale state from prior run
                    self.draft_mode = ""
                    self.hero_card_id = ""
                    self.hero_class = ""
                    self.drafted_cards.clear()
                    self.slot_num = 0
                    self.wins = 0
                    self.losses = 0
                    self.last_chosen_card_id = ""
                    self._pending_package_companions.clear()
                self.draft_deck_id = new_id
                self._reading_contents_dump = True
                self._contents_buffer = []

            m_hero = _RE_HERO_CARD.search(line) or _RE_ON_CHOSEN.search(line)
            if m_hero:
                h_cid = m_hero.group(1).strip()
                if h_cid:
                    changed_hero = h_cid != self.hero_card_id
                    self.hero_card_id = h_cid
                    cls = self._resolve_hero_class(h_cid)
                    if cls:
                        if changed_hero and not self.hero_class:
                            self.pick_seq += 1
                        self.hero_class = cls

            m_slot = _RE_SLOT_NUM.search(line)
            if m_slot:
                try:
                    self.slot_num = int(m_slot.group(1))
                except ValueError:
                    pass

            m_wins = _RE_WINS.search(line)
            if m_wins:
                try:
                    self.wins = int(m_wins.group(1))
                except ValueError:
                    pass

            m_losses = _RE_LOSSES.search(line)
            if m_losses:
                try:
                    self.losses = int(m_losses.group(1))
                except ValueError:
                    pass

            m_choose = _RE_CLIENT_CHOOSES.search(line)
            if m_choose:
                chosen = m_choose.group(1).strip()
                if chosen:
                    self.last_chosen_card_id = chosen
                    self.pick_seq += 1
                    if chosen.upper().startswith("HERO_"):
                        self.hero_card_id = chosen
                        cls = self._resolve_hero_class(chosen)
                        if cls:
                            self.hero_class = cls
                    elif chosen in self._pending_package_companions:
                        # Client explicitly echoed a companion card we already expanded on pick #1
                        self._pending_package_companions.remove(chosen)
                    else:
                        self._pending_package_companions.clear()
                        is_first_pick = len(self.drafted_cards) == 0
                        self.drafted_cards.append(chosen)
                        if is_first_pick and self._package_lookup is not None:
                            pkg_cards = list(self._package_lookup(chosen) or ())
                            for pkg_cid in pkg_cards:
                                self.drafted_cards.append(pkg_cid)
                            self._pending_package_companions = list(pkg_cards)

            m_mode = _RE_SET_DRAFT_MODE.search(line)
            if m_mode:
                self.draft_mode = m_mode.group(1).strip().upper()
                if self.draft_mode == "NO_ACTIVE_DRAFT":
                    self.draft_deck_id = ""
                    self.drafted_cards.clear()
                    self.hero_card_id = ""
                    self.hero_class = ""
                    self.slot_num = 0
                    self.wins = 0
                    self.losses = 0
                    self.last_chosen_card_id = ""
                    self._pending_package_companions.clear()

    def feed_lines(self, lines: list[str] | tuple[str, ...]) -> None:
        with self._lock:
            for ln in lines:
                self.feed_line(ln)
            # Note: keep _reading_contents_dump open across sync() batches until a non-Deck-card line arrives;
            # if callers invoke feed_lines() directly in tests with no trailing line and drafted_cards is empty, seed it.
            if self._reading_contents_dump and self._contents_buffer and not self.drafted_cards:
                self.drafted_cards = list(self._contents_buffer)

    def sync(
        self,
        log_root: Optional[Union[str, Path]] = None,
        *,
        include_recent_sessions: bool = False,
    ) -> Optional[Path]:
        """Tail complete newline-terminated lines from active `Arena.log` without losing partial flushes."""
        eff_root = str(log_root if log_root is not None else self.log_root).strip()
        if not eff_root:
            return None
        path = find_recent_arena_log(eff_root) if include_recent_sessions else find_latest_arena_log(eff_root)
        if path is None:
            return None
        with self._lock:
            resolved = path.resolve()
            if self._tailed_path != resolved:
                self.reset()
                self._tailed_path = resolved
                self._offset = 0
            try:
                size = resolved.stat().st_size
                if size < self._offset:
                    self.reset()
                    self._offset = 0
                if size == self._offset:
                    return resolved
                with resolved.open("rb") as fh:
                    fh.seek(self._offset)
                    raw = fh.read()
                last_nl = raw.rfind(b"\n")
                if last_nl < 0:
                    return resolved
                complete_bytes = raw[: last_nl + 1]
                self._offset += last_nl + 1
                text = complete_bytes.decode("utf-8", errors="replace")
                if text:
                    for ln in text.splitlines():
                        self.feed_line(ln)
                    if self._reading_contents_dump and self._contents_buffer:
                        if (
                            not self.drafted_cards
                            or len(self._contents_buffer) > len(self.drafted_cards)
                            or len(self.drafted_cards) > 30
                        ):
                            self.drafted_cards = list(self._contents_buffer)
            except OSError:
                pass
            if (
                not self.drafted_cards
                and self.draft_deck_id
                and self.draft_mode != "NO_ACTIVE_DRAFT"
                and self._decks_log_checked_id != self.draft_deck_id
            ):
                self._decks_log_checked_id = self.draft_deck_id
                recovered = read_arena_deck_from_decks_log(eff_root, draft_deck_id=self.draft_deck_id)
                if recovered and recovered.get("drafted_cards"):
                    self.drafted_cards = list(recovered["drafted_cards"])
                    if not self.hero_class and recovered.get("hero_class"):
                        self.hero_class = str(recovered["hero_class"])
            return resolved

    def has_active_log(self) -> bool:
        """Return True when `Arena.log` is actively feeding deck/pick events for this session."""
        with self._lock:
            return bool(self.draft_deck_id or self.pick_seq > 0)

    def record_optimistic_pick(
        self,
        card_id: str,
        *,
        hero_class: str = "",
        package_card_ids: tuple[str, ...] = (),
        allow_when_log_active: bool = False,
    ) -> None:
        """Record a UI-confirmed pick even if `Arena.log` was not enabled before HS launched."""
        with self._lock:
            if hero_class and not self.hero_class:
                self.hero_class = hero_class
            if not allow_when_log_active and (self.draft_deck_id or self.pick_seq > 0):
                return
            if card_id and not card_id.upper().startswith("HERO_") and card_id not in (
                "DEATHKNIGHT",
                "DRUID",
                "HUNTER",
                "MAGE",
                "PALADIN",
                "PRIEST",
                "ROGUE",
                "SHAMAN",
                "WARLOCK",
                "WARRIOR",
                "DEMONHUNTER",
            ):
                self.drafted_cards.append(card_id)
                for p_cid in package_card_ids:
                    if p_cid:
                        self.drafted_cards.append(p_cid)
                self.last_chosen_card_id = card_id

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "draft_deck_id": self.draft_deck_id,
                "draft_mode": self.draft_mode,
                "hero_card_id": self.hero_card_id,
                "hero_class": self.hero_class,
                "drafted_cards": list(self.drafted_cards),
                "drafted_count": len(self.drafted_cards),
                "slot_num": self.slot_num,
                "pick_seq": self.pick_seq,
                "wins": self.wins,
                "losses": self.losses,
                "last_chosen_card_id": self.last_chosen_card_id,
            }
