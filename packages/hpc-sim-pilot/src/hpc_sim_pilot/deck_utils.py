"""Hearthstone deckstring decoding, Chinese card-list preview, and FasterStone validation.

Provides:
- Pure-Python Hearthstone deckstring decoding (format, hero class, main cards, sideboards)
- Cosmetic hero skin normalization (via `normalize_deckstring_hero`) so in-game copied deck codes
  with newer hero skins work seamlessly in FasterStone `Experiment.dll`
- Chinese card metadata (`dbfId` / `cardId` -> Chinese name, mana cost, rarity, type, class)
  merged from `hslegend-arriver/cards.json` and `HearthPilot/client/card_names_zh.json`
- Single & multi-deck paste extraction (supporting `### Deck Name` headers and bare `AAE...` lines)
- Authoritative FasterStone 37.2.2 engine validation via `dotnet Experiment.dll validate-decks`
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional

from .planner import (
    ARRIVER_ROOT,
    PROJECT_ROOT,
    normalize_deckstring_hero,
    resolve_hearthpilot_paths,
)

CLASS_LABELS_ZH: dict[str, str] = {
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
    "NEUTRAL": "中立",
}

FORMAT_LABELS_ZH: dict[int, str] = {
    1: "狂野模式",
    2: "标准模式",
    3: "经典模式",
    4: "幻变模式",
}

_RE_HEADER_LINE = re.compile(r"^\s*###\s*(.+?)\s*$")
_RE_CODE_TOKEN = re.compile(r"(AAE[A-Za-z0-9+/=]{16,})")
_RE_PAREN_CARD_ID = re.compile(r"\(([A-Z0-9_]{3,32})\)")

_CATALOG_LOCK = threading.Lock()
_CARD_BY_DBF: Optional[dict[int, dict[str, Any]]] = None
_CARD_BY_ID: Optional[dict[str, dict[str, Any]]] = None
_BUILTIN_CACHE: dict[str, tuple[int, list[dict[str, Any]]]] = {}
_FACTS_POOL_CACHE: dict[str, tuple[int, frozenset[int], frozenset[str], str]] = {}
_LOCALE_FACTS_RE = re.compile(r"\.[a-z]{2}[A-Z]{2}$")


def load_fasterstone_card_pool(
    pilot_root: str | Path | None = None,
) -> tuple[frozenset[int], frozenset[str], str]:
    """Load & cache supported card DBF IDs and Card IDs from FasterStone's main facts JSON (<5ms cached)."""
    paths = resolve_hearthpilot_paths(pilot_root=pilot_root)
    facts_dir = Path(paths["pilot_root"]) / "fasterstone" / "facts"
    if not facts_dir.is_dir():
        return frozenset(), frozenset(), ""
    candidates = sorted(
        p for p in facts_dir.glob("*.json")
        if p.is_file() and not _LOCALE_FACTS_RE.search(p.stem)
    )
    if not candidates:
        return frozenset(), frozenset(), ""
    target = candidates[-1]
    key = str(target)
    try:
        mtime = target.stat().st_mtime_ns
    except OSError:
        return frozenset(), frozenset(), ""
    with _CATALOG_LOCK:
        cached = _FACTS_POOL_CACHE.get(key)
        if cached is not None and cached[0] == mtime:
            return cached[1], cached[2], cached[3]
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return frozenset(), frozenset(), ""
    cards = raw.get("cards") if isinstance(raw, dict) else None
    overlay = raw.get("overlay") if isinstance(raw, dict) else None
    overlay_cards = overlay.get("cards") if isinstance(overlay, dict) else None
    if not isinstance(cards, list) and not isinstance(overlay_cards, list):
        return frozenset(), frozenset(), ""
    dbfs: set[int] = set()
    cids: set[str] = set()
    for bucket in (cards, overlay_cards):
        if not isinstance(bucket, list):
            continue
        for row in bucket:
            if not isinstance(row, dict):
                continue
            dbf_val = row.get("dbf")
            if isinstance(dbf_val, int) and dbf_val > 0:
                dbfs.add(dbf_val)
            cid_val = str(row.get("id") or "").strip()
            if cid_val:
                cids.add(cid_val)
    frozen_dbfs = frozenset(dbfs)
    frozen_cids = frozenset(cids)
    with _CATALOG_LOCK:
        _FACTS_POOL_CACHE[key] = (mtime, frozen_dbfs, frozen_cids, target.name)
    return frozen_dbfs, frozen_cids, target.name


def compute_deck_signature(deck_code: str) -> str:
    """Compute canonical order-independent signature for a Hearthstone deckstring (ignores cosmetic hero skins)."""
    code = str(deck_code or "").strip()
    if not code:
        return ""
    try:
        dec = decode_deckstring(code)
    except ValueError:
        return ""
    hero_cls = str(dec.get("hero_class") or "").upper()
    main_pairs = sorted(
        (int(c.get("dbf_id") or 0), int(c.get("count") or 1))
        for c in (dec.get("cards") or [])
        if int(c.get("dbf_id") or 0) > 0
    )
    sb_pairs = sorted(
        (int(s.get("owner_dbf_id") or 0), int(s.get("dbf_id") or 0), int(s.get("count") or 1))
        for s in (dec.get("sideboards") or [])
        if int(s.get("dbf_id") or 0) > 0
    )
    payload = json.dumps({"h": hero_cls, "c": main_pairs, "s": sb_pairs}, separators=(",", ":"))
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def check_deck_pool_coverage(
    deck_code: str,
    *,
    name: str = "",
    pilot_root: str | Path | None = None,
) -> dict[str, Any]:
    """Decode a deckstring and check every card against FasterStone's facts card pool in milliseconds."""
    dec = decode_deckstring(deck_code, name=name)
    supported_dbfs, supported_cids, facts_name = load_fasterstone_card_pool(pilot_root=pilot_root)
    facts_checked = bool(supported_dbfs or supported_cids)

    missing_cards: list[dict[str, Any]] = []
    missing_total = 0
    supported_total = 0
    total_cards = int(dec.get("total_cards") or 0)

    if facts_checked:
        for card in dec.get("cards") or []:
            dbf_id = int(card.get("dbf_id") or 0)
            cid = str(card.get("id") or "").strip()
            cnt = max(1, int(card.get("count") or 1))
            if (dbf_id and dbf_id in supported_dbfs) or (cid and cid in supported_cids):
                supported_total += cnt
            else:
                missing_total += cnt
                missing_cards.append({
                    "id": cid,
                    "dbf_id": dbf_id,
                    "name": str(card.get("name") or cid or f"DBF_{dbf_id}"),
                    "cost": int(card.get("cost") or 0),
                    "count": cnt,
                })
        for sb in dec.get("sideboards") or []:
            dbf_id = int(sb.get("dbf_id") or 0)
            cid = str(sb.get("id") or "").strip()
            cnt = max(1, int(sb.get("count") or 1))
            if (dbf_id and dbf_id in supported_dbfs) or (cid and cid in supported_cids):
                continue
            missing_cards.append({
                "id": cid,
                "dbf_id": dbf_id,
                "name": str(sb.get("name") or cid or f"DBF_{dbf_id}"),
                "cost": int(sb.get("cost") or 0),
                "count": cnt,
                "sideboard": True,
            })
    else:
        supported_total = total_cards

    pool_ok = (len(missing_cards) == 0) and bool(dec.get("total_cards", 0) > 0) and not dec.get("unknown_dbfs")
    return {
        **dec,
        "deck_signature": compute_deck_signature(dec["code"]),
        "facts_checked": facts_checked,
        "facts_name": facts_name,
        "supported_cards": supported_total,
        "missing_unique_count": len(missing_cards),
        "missing_total_count": missing_total,
        "missing_cards": missing_cards,
        "pool_ok": pool_ok,
    }


def match_builtin_deck_by_code(
    deck_code: str,
    *,
    pilot_root: str | Path | None = None,
) -> Optional[dict[str, Any]]:
    """Return the built-in deck dict if `deck_code` matches one of the 52 built-in decks by code or 30-card signature."""
    norm = normalize_deckstring_hero(str(deck_code or "").strip())
    sig = compute_deck_signature(norm)
    if not norm and not sig:
        return None
    for item in list_builtin_decks(pilot_root=pilot_root):
        if norm and str(item.get("code") or "") == norm:
            return item
        if sig and compute_deck_signature(str(item.get("code") or "")) == sig:
            return item
    return None


def _load_card_catalog() -> tuple[dict[int, dict[str, Any]], dict[str, dict[str, Any]]]:
    global _CARD_BY_DBF, _CARD_BY_ID
    with _CATALOG_LOCK:
        if _CARD_BY_DBF is not None and _CARD_BY_ID is not None:
            return _CARD_BY_DBF, _CARD_BY_ID

        by_dbf: dict[int, dict[str, Any]] = {}
        by_id: dict[str, dict[str, Any]] = {}

        zh_names: dict[str, str] = {}
        paths = resolve_hearthpilot_paths()
        zh_path = paths["pilot_root"] / "client" / "card_names_zh.json"
        if zh_path.is_file():
            try:
                raw_zh = json.loads(zh_path.read_text(encoding="utf-8"))
                if isinstance(raw_zh, dict):
                    zh_names = {str(k): str(v) for k, v in raw_zh.items() if k and v}
            except Exception:
                pass

        from hpc_operator.paths import resolve_cards_json_path

        cards_file = resolve_cards_json_path()
        if not cards_file.is_file():
            cards_file = ARRIVER_ROOT / "cards.json" if (ARRIVER_ROOT / "cards.json").is_file() else PROJECT_ROOT / "cards.json"
        if cards_file.is_file():
            try:
                raw_cards = json.loads(cards_file.read_text(encoding="utf-8"))
                if isinstance(raw_cards, list):
                    for entry in raw_cards:
                        if not isinstance(entry, dict):
                            continue
                        cid = str(entry.get("id") or "").strip()
                        dbf_raw = entry.get("dbfId")
                        dbf_id = int(dbf_raw) if isinstance(dbf_raw, int) else None
                        name = zh_names.get(cid) or str(entry.get("name") or cid)
                        cost_raw = entry.get("cost")
                        cost = int(cost_raw) if isinstance(cost_raw, (int, float)) else 0
                        card_cls = str(entry.get("cardClass") or "").upper()
                        ctype = str(entry.get("type") or "").upper()
                        rarity = str(entry.get("rarity") or "").upper()
                        item = {
                            "id": cid,
                            "dbf_id": dbf_id or 0,
                            "name": name,
                            "cost": cost,
                            "card_class": card_cls,
                            "type": ctype,
                            "rarity": rarity,
                        }
                        if dbf_id is not None:
                            by_dbf[dbf_id] = item
                        if cid:
                            by_id[cid] = item
            except Exception:
                pass

        for cid, zh_name in zh_names.items():
            if cid not in by_id:
                by_id[cid] = {
                    "id": cid,
                    "dbf_id": 0,
                    "name": zh_name,
                    "cost": 0,
                    "card_class": "",
                    "type": "",
                    "rarity": "",
                }

        _CARD_BY_DBF = by_dbf
        _CARD_BY_ID = by_id
        return by_dbf, by_id


def card_info_by_id(card_id: str) -> dict[str, Any]:
    _, by_id = _load_card_catalog()
    cid = str(card_id or "").strip()
    return dict(
        by_id.get(cid)
        or {
            "id": cid,
            "dbf_id": 0,
            "name": cid,
            "cost": 0,
            "card_class": "",
            "type": "",
            "rarity": "",
        }
    )


def card_info_by_dbf(dbf_id: int) -> dict[str, Any]:
    by_dbf, _ = _load_card_catalog()
    return dict(
        by_dbf.get(int(dbf_id))
        or {
            "id": f"DBF_{dbf_id}",
            "dbf_id": int(dbf_id),
            "name": f"未知卡牌 (DBF {dbf_id})",
            "cost": 0,
            "card_class": "",
            "type": "",
            "rarity": "",
        }
    )


def _read_varint(buf: bytes, idx: int) -> tuple[int, int]:
    shift = 0
    result = 0
    length = len(buf)
    while True:
        if idx >= length:
            raise ValueError("套牌码数据不完整（VarInt 截断）")
        b = buf[idx]
        idx += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, idx
        shift += 7
        if shift > 63:
            raise ValueError("套牌码格式损坏（VarInt 溢出）")


def decode_deckstring(deck_code: str, *, name: str = "") -> dict[str, Any]:
    """Decode a Hearthstone deckstring into hero class, format, sorted Chinese card list & sideboards."""
    cleaned = str(deck_code or "").strip()
    m = _RE_CODE_TOKEN.search(cleaned)
    raw_token = m.group(1) if m else cleaned
    if not raw_token:
        raise ValueError("未检测到套牌码，请从《炉石传说》复制套牌码后粘贴。")

    normalized_code = normalize_deckstring_hero(raw_token)
    # Fix missing base64 padding if user slightly clipped `=`
    pad = (-len(normalized_code)) % 4
    padded = normalized_code + ("=" * pad)
    try:
        buf = base64.b64decode(padded, validate=False)
    except Exception as exc:
        raise ValueError("套牌码不是有效的 Base64 编码，请检查是否复制完整。") from exc

    if len(buf) < 6:
        raise ValueError("套牌码长度过短，请从游戏内完整复制套牌。")

    idx = 0
    reserved, idx = _read_varint(buf, idx)
    version, idx = _read_varint(buf, idx)
    if reserved != 0 or version != 1:
        raise ValueError("套牌码头部校验未通过，不是有效的《炉石传说》套牌码。")

    fmt_code, idx = _read_varint(buf, idx)
    num_heroes, idx = _read_varint(buf, idx)
    if num_heroes < 1 or num_heroes > 4:
        raise ValueError("套牌码英雄字段异常。")

    hero_dbfs: list[int] = []
    for _ in range(num_heroes):
        hdbf, idx = _read_varint(buf, idx)
        hero_dbfs.append(hdbf)

    counts_by_dbf: dict[int, int] = {}
    num_single, idx = _read_varint(buf, idx)
    for _ in range(num_single):
        cdbf, idx = _read_varint(buf, idx)
        counts_by_dbf[cdbf] = counts_by_dbf.get(cdbf, 0) + 1

    num_double, idx = _read_varint(buf, idx)
    for _ in range(num_double):
        cdbf, idx = _read_varint(buf, idx)
        counts_by_dbf[cdbf] = counts_by_dbf.get(cdbf, 0) + 2

    num_multi, idx = _read_varint(buf, idx)
    for _ in range(num_multi):
        cdbf, idx = _read_varint(buf, idx)
        qty, idx = _read_varint(buf, idx)
        counts_by_dbf[cdbf] = counts_by_dbf.get(cdbf, 0) + max(1, qty)

    sideboard_items: list[dict[str, Any]] = []
    if idx < len(buf):
        has_sideboard, idx = _read_varint(buf, idx)
        if has_sideboard == 1:
            sb_counts: dict[tuple[int, int], int] = {}
            sb_1, idx = _read_varint(buf, idx)
            for _ in range(sb_1):
                sdbf, idx = _read_varint(buf, idx)
                owner_dbf, idx = _read_varint(buf, idx)
                sb_counts[(sdbf, owner_dbf)] = sb_counts.get((sdbf, owner_dbf), 0) + 1
            if idx < len(buf):
                sb_2, idx = _read_varint(buf, idx)
                for _ in range(sb_2):
                    sdbf, idx = _read_varint(buf, idx)
                    owner_dbf, idx = _read_varint(buf, idx)
                    sb_counts[(sdbf, owner_dbf)] = sb_counts.get((sdbf, owner_dbf), 0) + 2
            if idx < len(buf):
                sb_n, idx = _read_varint(buf, idx)
                for _ in range(sb_n):
                    sdbf, idx = _read_varint(buf, idx)
                    qty, idx = _read_varint(buf, idx)
                    owner_dbf, idx = _read_varint(buf, idx)
                    sb_counts[(sdbf, owner_dbf)] = sb_counts.get((sdbf, owner_dbf), 0) + max(1, qty)
            for (sdbf, owner_dbf), qty in sb_counts.items():
                cinfo = card_info_by_dbf(sdbf)
                oinfo = card_info_by_dbf(owner_dbf)
                sideboard_items.append({
                    **cinfo,
                    "count": qty,
                    "owner_id": oinfo["id"],
                    "owner_name": oinfo["name"],
                })

    if not counts_by_dbf:
        raise ValueError("套牌码内未包含任何卡牌。")

    hero_info = card_info_by_dbf(hero_dbfs[0])
    hero_class = hero_info.get("card_class") or ""
    if hero_dbfs[0] == 64739 and not hero_class:
        hero_class = "WARRIOR"
    hero_class_zh = CLASS_LABELS_ZH.get(hero_class, hero_class or "未知职业")
    format_zh = FORMAT_LABELS_ZH.get(fmt_code, f"模式 {fmt_code}")

    cards: list[dict[str, Any]] = []
    total_cards = 0
    unknown_dbfs: list[int] = []
    for dbf_id, qty in counts_by_dbf.items():
        info = card_info_by_dbf(dbf_id)
        if str(info["id"]).startswith("DBF_"):
            unknown_dbfs.append(dbf_id)
        cards.append({
            "id": info["id"],
            "dbf_id": info["dbf_id"],
            "name": info["name"],
            "cost": info["cost"],
            "count": qty,
            "rarity": info["rarity"],
            "type": info["type"],
            "card_class": info["card_class"],
        })
        total_cards += qty

    cards.sort(key=lambda c: (int(c.get("cost") or 0), str(c.get("name") or ""), str(c.get("id") or "")))
    sideboard_items.sort(key=lambda c: (int(c.get("cost") or 0), str(c.get("name") or "")))

    effective_name = str(name or "").strip() or f"{hero_class_zh}套牌"
    return {
        "name": effective_name,
        "code": normalized_code,
        "raw_code": raw_token,
        "hero_dbf_id": hero_dbfs[0],
        "hero_class": hero_class,
        "hero_class_zh": hero_class_zh,
        "format_code": fmt_code,
        "format_zh": format_zh,
        "total_cards": total_cards,
        "unique_cards": len(cards),
        "cards": cards,
        "sideboards": sideboard_items,
        "unknown_dbfs": unknown_dbfs,
    }


def parse_pasted_decks(raw_text: str, *, default_prefix: str = "自定义卡组") -> list[dict[str, str]]:
    """Extract 1 or more `(name, code)` entries from pasted Hearthstone deck text."""
    text = str(raw_text or "").strip()
    if not text:
        return []

    entries: list[dict[str, str]] = []
    pending_title = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_hdr = _RE_HEADER_LINE.match(line)
        if m_hdr:
            candidate = m_hdr.group(1).strip()
            # Ignore `# 职业：...` / `# 模式：...` metadata lines; `###` is the deck name
            if candidate and not candidate.startswith(("自定义", "#")):
                pending_title = candidate
            elif candidate:
                pending_title = candidate
            continue
        if line.startswith("#"):
            continue
        matches = _RE_CODE_TOKEN.findall(line)
        if matches:
            for code in matches:
                idx = len(entries) + 1
                label = pending_title or (
                    default_prefix if idx == 1 else f"{default_prefix} {idx}"
                )
                entries.append({"name": label, "code": normalize_deckstring_hero(code)})
                pending_title = ""
        else:
            # Non-code line that didn't start with `#` might be `name: AAE...` or invalid code
            entries.append({
                "name": pending_title or f"{default_prefix} {len(entries) + 1}",
                "code": line,
            })
            pending_title = ""

    # Deduplicate labels if multiple decks share the exact same name
    seen_names: dict[str, int] = {}
    for item in entries:
        base = item["name"]
        cnt = seen_names.get(base, 0) + 1
        seen_names[base] = cnt
        if cnt > 1:
            item["name"] = f"{base} #{cnt}"
    return entries


def _translate_simulator_error(raw_error: str) -> str:
    msg = str(raw_error or "").strip()
    if not msg:
        return "模拟器校验未通过。"

    # Replace `(CARD_ID)` with `(中文名 · CARD_ID)` for clarity
    def _repl_cid(match: re.Match[str]) -> str:
        cid = match.group(1)
        info = card_info_by_id(cid)
        zh = info.get("name")
        if zh and zh != cid:
            return f"（{zh} / {cid}）"
        return f"({cid})"

    enriched = _RE_PAREN_CARD_ID.sub(_repl_cid, msg)
    if "cards unavailable in this SoloStone engine:" in enriched:
        tail = enriched.split("cards unavailable in this SoloStone engine:", 1)[1].strip().rstrip(".")
        return f"当前 37.2.2 模拟器暂未实现以下卡牌：{tail}"
    if "outside the" in enriched and "Standard card pool:" in enriched:
        tail = enriched.split("Standard card pool:", 1)[1].strip().rstrip(".")
        return f"套牌标记为标准模式，但包含非当前标准环境卡牌：{tail}"
    if "invalid Hearthstone deck code" in enriched:
        return "套牌码无法被模拟器解析，请确认复制了完整的套牌代码。"
    if "unsupported format" in enriched:
        return "暂不支持该套牌模式，请使用标准或狂野套牌码。"
    if "exceeds card copy limits" in enriched:
        return "套牌内存在超出构筑张数上限的卡牌（橙卡最多 1 张，其余最多 2 张）。"
    if "invalid cards for" in enriched:
        tail = enriched.split(":", 2)[-1].strip().rstrip(".")
        return f"套牌包含与英雄职业不匹配的卡牌：{tail}"
    return f"模拟器规则校验未通过：{enriched}"


def validate_decks(
    raw_text: str,
    *,
    custom_name: str = "",
    allow_multiple: bool = False,
    pilot_root: str | Path | None = None,
) -> dict[str, Any]:
    """Decode and validate 1 (or multiple) pasted Hearthstone deckstrings."""
    parsed_entries = parse_pasted_decks(
        raw_text,
        default_prefix=custom_name.strip() or ("对手卡组" if allow_multiple else "自定义主练卡组"),
    )
    if not parsed_entries:
        return {
            "ok": False,
            "error": "请先粘贴套牌码后再执行校验。",
            "decks": [],
            "simulator_checked": False,
        }

    if not allow_multiple and len(parsed_entries) > 1:
        return {
            "ok": False,
            "error": f"主练卡组每次仅支持 1 套牌码（当前检测到 {len(parsed_entries)} 段），多套牌请填入对手卡组。",
            "decks": [],
            "simulator_checked": False,
        }

    if custom_name.strip() and len(parsed_entries) == 1:
        parsed_entries[0]["name"] = custom_name.strip()

    decoded_list: list[dict[str, Any]] = []
    decode_errors: list[str] = []
    for idx, entry in enumerate(parsed_entries, start=1):
        try:
            dec = check_deck_pool_coverage(entry["code"], name=entry["name"], pilot_root=pilot_root)
            if not entry["name"] or entry["name"].startswith(("自定义主练卡组", "对手卡组")):
                if not custom_name.strip():
                    suffix = f" #{idx}" if allow_multiple and len(parsed_entries) > 1 else ""
                    dec["name"] = f"{dec['hero_class_zh']}自定义{suffix}"
            missing_list = list(dec.get("missing_cards") or [])
            missing_preview = "、".join(str(m.get("name") or m.get("id") or "") for m in missing_list[:5])
            if len(missing_list) > 5:
                missing_preview += f" 等 {len(missing_list)} 种"
            dec["ok"] = (
                len(dec["unknown_dbfs"]) == 0
                and dec["format_code"] in (1, 2)
                and len(missing_list) == 0
            )
            dec["error"] = (
                f"检测到 {len(missing_list)} 种（{dec['missing_total_count']} 张）卡牌不在 FasterStone 模拟卡池内：{missing_preview}"
                if missing_list
                else (
                    f"包含未识别的卡牌 DBF ID：{dec['unknown_dbfs']}"
                    if dec["unknown_dbfs"]
                    else (
                        f"暂不支持{dec['format_zh']}，请粘贴标准或狂野套牌码。"
                        if dec["format_code"] not in (1, 2)
                        else ""
                    )
                )
            )
            dec["simulator_verified"] = False
            decoded_list.append(dec)
            if not dec["ok"]:
                decode_errors.append(f"{dec['name']}：{dec['error']}")
        except ValueError as exc:
            err_msg = str(exc)
            decoded_list.append({
                "ok": False,
                "name": entry["name"],
                "code": entry["code"],
                "hero_class": "",
                "hero_class_zh": "未知",
                "format_code": 0,
                "format_zh": "未知",
                "total_cards": 0,
                "unique_cards": 0,
                "cards": [],
                "sideboards": [],
                "simulator_verified": False,
                "error": err_msg,
            })
            decode_errors.append(f"{entry['name']}：{err_msg}")

    if decode_errors:
        return {
            "ok": False,
            "error": "；".join(decode_errors),
            "decks": decoded_list,
            "simulator_checked": False,
        }

    # Authoritative FasterStone 37.2.2 C# simulator validation when dotnet + Experiment.dll are ready
    paths = resolve_hearthpilot_paths(pilot_root=pilot_root)
    dotnet_bin = paths.get("dotnet_bin")
    worker_dll = Path(paths["worker_dll"])
    exp_dir = Path(paths["exp_dir"])
    simulator_checked = False
    simulator_note = ""

    if dotnet_bin and Path(dotnet_bin).is_file() and worker_dll.is_file():
        payload = [
            {
                "rank": idx,
                "arch": item["name"],
                "title": item["name"],
                "date": "2026-12-17",
                "code": item["code"],
            }
            for idx, item in enumerate(decoded_list, start=1)
        ]
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".json", prefix="hp_validate_", encoding="utf-8", delete=False
            ) as fh:
                json.dump(payload, fh, ensure_ascii=False)
                tmp_path = Path(fh.name)

            env = dict(os.environ)
            dotnet_dir = str(Path(dotnet_bin).parent)
            env.setdefault("DOTNET_ROOT", dotnet_dir)
            env["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1"
            env["DOTNET_NOLOGO"] = "1"
            proc = subprocess.run(
                [str(dotnet_bin), str(worker_dll), "validate-decks", str(tmp_path)],
                cwd=str(exp_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=25,
                env=env,
            )
            if proc.returncode == 0 and (proc.stdout or "").strip():
                last_line = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()][-1]
                sim_rows = json.loads(last_line)
                if isinstance(sim_rows, list) and len(sim_rows) == len(decoded_list):
                    simulator_checked = True
                    sim_errors: list[str] = []
                    for item, sim in zip(decoded_list, sim_rows):
                        if bool(sim.get("ok")):
                            item["ok"] = True
                            item["simulator_verified"] = True
                            sim_cls = str(sim.get("heroClass") or "").upper()
                            if sim_cls:
                                item["hero_class"] = sim_cls
                                item["hero_class_zh"] = CLASS_LABELS_ZH.get(sim_cls, sim_cls)
                        else:
                            item["ok"] = False
                            item["simulator_verified"] = True
                            item["error"] = _translate_simulator_error(str(sim.get("error") or ""))
                            sim_errors.append(f"{item['name']}：{item['error']}")
                    if sim_errors:
                        return {
                            "ok": False,
                            "error": "；".join(sim_errors),
                            "decks": decoded_list,
                            "simulator_checked": True,
                        }
            else:
                err_tail = ((proc.stderr or proc.stdout or "").strip().splitlines() or ["校验进程异常"])[-1]
                simulator_note = f"模拟器进程未完成深层校验（{err_tail[:120]}），已完成本地牌表结构校验。"
        except Exception as exc:
            simulator_note = f"模拟器校验暂未执行（{exc}），已完成本地牌表结构校验。"
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
    else:
        simulator_note = "当前尚未就绪 .NET 10 / FasterStone 模拟器，已完成套牌码结构与牌表解析；请检查所选引擎目录后重试。"

    all_ok = all(bool(d.get("ok")) for d in decoded_list)
    summary_parts = [
        f"{d['name']}（{d['hero_class_zh']} · {d['format_zh']} · {d['total_cards']} 张）"
        for d in decoded_list
    ]
    return {
        "ok": all_ok,
        "error": "" if all_ok else "部分套牌未通过校验。",
        "summary": "、".join(summary_parts),
        "simulator_checked": simulator_checked,
        "simulator_note": simulator_note,
        "decks": decoded_list,
    }


def list_builtin_decks(pilot_root: str | Path | None = None) -> list[dict[str, Any]]:
    """Return all 52 built-in HearthPilot decks with decoded class, card count, and deck code."""
    paths = resolve_hearthpilot_paths(pilot_root=pilot_root)
    decks_file = Path(paths["decks_file"])
    if not decks_file.is_file():
        return []
    key = str(decks_file)
    try:
        mtime = decks_file.stat().st_mtime_ns
    except OSError:
        return []

    cached = _BUILTIN_CACHE.get(key)
    if cached is not None and cached[0] == mtime:
        return [dict(item) for item in cached[1]]

    try:
        raw = json.loads(decks_file.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, dict):
        return []

    items: list[dict[str, Any]] = []
    for label, code in raw.items():
        code_str = str(code or "").strip()
        if not code_str:
            continue
        try:
            dec = decode_deckstring(code_str, name=str(label))
            items.append({
                "name": str(label),
                "code": dec["code"],
                "hero_class": dec["hero_class"],
                "hero_class_zh": dec["hero_class_zh"],
                "format_code": dec["format_code"],
                "format_zh": dec["format_zh"],
                "total_cards": dec["total_cards"],
                "unique_cards": dec["unique_cards"],
            })
        except Exception:
            items.append({
                "name": str(label),
                "code": code_str,
                "hero_class": "",
                "hero_class_zh": "标准",
                "format_code": 2,
                "format_zh": "标准模式",
                "total_cards": 30,
                "unique_cards": 0,
            })

    _BUILTIN_CACHE[key] = (mtime, items)
    return [dict(item) for item in items]


def preview_builtin_or_custom_deck(
    *,
    deck_name: str = "",
    deck_code: str = "",
    pilot_root: str | Path | None = None,
) -> dict[str, Any]:
    """Return full sorted card list for either a built-in deck name or a pasted deckstring."""
    code = str(deck_code or "").strip()
    name = str(deck_name or "").strip()
    if not code and name:
        for item in list_builtin_decks(pilot_root=pilot_root):
            if item["name"] == name:
                code = item["code"]
                break
    if not code:
        raise ValueError(f"未找到卡组「{name or '空'}」对应的套牌码。")
    return decode_deckstring(code, name=name)


__all__ = [
    "CLASS_LABELS_ZH",
    "FORMAT_LABELS_ZH",
    "card_info_by_dbf",
    "card_info_by_id",
    "check_deck_pool_coverage",
    "compute_deck_signature",
    "decode_deckstring",
    "list_builtin_decks",
    "load_fasterstone_card_pool",
    "match_builtin_deck_by_code",
    "parse_pasted_decks",
    "preview_builtin_or_custom_deck",
    "validate_decks",
]
