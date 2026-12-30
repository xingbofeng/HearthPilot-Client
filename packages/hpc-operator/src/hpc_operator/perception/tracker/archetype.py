# -*- coding: utf-8 -*-
"""Public Constructed meta archetype predictor and Firestone 12-win Arena runs feed.

Uses strictly public, unauthenticated CDN snapshots (24h/12h disk-cached, fail-soft offline):
- Standard decks: `https://static.zerotoheroes.com/api/constructed/stats/decks/standard/all/last-patch/overview-from-hourly.gz.json`
- Standard archetypes: `https://static.zerotoheroes.com/api/constructed/stats/archetypes/standard/all/last-patch/overview-from-hourly.gz.json`
- Arena high-win runs: `https://static.zerotoheroes.com/api/arena/stats/decks/last-patch/overview.gz.json`
Plus instant offline matching against the built-in 52 HearthPilot Standard deck archetypes!
"""

from __future__ import annotations

import gzip
import json
import math
import re
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

from hpc_operator.paths import resolve_project_root, resolve_runtime_dir
from hpc_operator.perception.arena_log import decode_hearthstone_deckstring

CONSTRUCTED_DECKS_URL = (
    "https://static.zerotoheroes.com/api/constructed/stats/decks/standard/all/last-patch/overview-from-hourly.gz.json"
)
CONSTRUCTED_ARCHETYPES_URL = (
    "https://static.zerotoheroes.com/api/constructed/stats/archetypes/standard/all/last-patch/overview-from-hourly.gz.json"
)
ARENA_HIGH_WINS_URL = (
    "https://static.zerotoheroes.com/api/arena/stats/decks/last-patch/overview.gz.json"
)

CONSTRUCTED_CACHE_TTL_SEC = 24 * 3600.0
ARENA_HIGH_WINS_CACHE_TTL_SEC = 12 * 3600.0
MAX_DOWNLOAD_BYTES = 24 * 1024 * 1024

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
    "NEUTRAL": "中立",
}


def _fetch_json_url(url: str, timeout: float = 10.0) -> Optional[dict[str, Any]]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "HearthPilot-Client/1.2 (+https://github.com/xingbofeng/HearthPilot-Client)",
            "Accept-Encoding": "gzip",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(MAX_DOWNLOAD_BYTES + 1)
        if len(raw) > MAX_DOWNLOAD_BYTES:
            return None
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else None


def _cache_dir() -> Path:
    d = resolve_runtime_dir() / "cache" / "tracker"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_cached_json(path: Path, ttl_sec: float) -> Optional[dict[str, Any]]:
    try:
        if not path.is_file():
            return None
        obj = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(obj, dict):
            return None
        fetched = float(obj.get("_fetched_at") or 0.0)
        if fetched > 0 and (time.time() - fetched) <= ttl_sec:
            return obj
        return None
    except Exception:
        return None


def _load_stale_cached_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        if not path.is_file():
            return None
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _save_cached_json(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        wrapped = dict(payload)
        wrapped["_fetched_at"] = time.time()
        tmp.write_text(json.dumps(wrapped, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _canon_card_id(card_id: str) -> str:
    cid = str(card_id or "").strip()
    if cid.startswith("CORE_"):
        return cid[5:]
    if cid.startswith("VAN_"):
        return cid[4:]
    if cid.startswith("LEGACY_"):
        return cid[7:]
    return cid


def _build_deck_count_maps(cids: list[str]) -> tuple[dict[str, int], dict[str, int], bool]:
    exact: dict[str, int] = {}
    canon: dict[str, int] = {}
    for raw in cids:
        c = str(raw or "").strip()
        if not c:
            continue
        exact[c] = exact.get(c, 0) + 1
        ck = _canon_card_id(c)
        canon[ck] = canon.get(ck, 0) + 1
    is_hl = len(cids) >= 26 and all(v == 1 for v in canon.values())
    return exact, canon, is_hl


class OpponentArchetypePredictor:
    """Matches opponent's exposed cards against local 52-deck catalog + public Standard meta decks."""

    def __init__(self, card_lookup: Optional[Callable[[str], Optional[dict[str, Any]]]] = None) -> None:
        self._card_lookup = card_lookup
        self._lock = threading.RLock()
        # class_upper -> list of {"name": str, "card_set": frozenset[str], "games": int, "winrate": float, "decklist": str, "source": str}
        self._by_class: dict[str, list[dict[str, Any]]] = {}
        self._idf: dict[str, float] = {}
        self._card_stats_cache: dict[str, dict[str, dict[str, float]]] = {}
        self._loaded_local = False
        self._loaded_remote = False
        self._remote_loading = False

    def _ensure_local_catalog(self) -> None:
        if self._loaded_local:
            return
        with self._lock:
            if self._loaded_local:
                return
            self._loaded_local = True
            entries: list[dict[str, Any]] = []
            for b in _load_builtin_standard_decks(self._card_lookup):
                exact_cnts, canon_cnts, is_hl = _build_deck_count_maps(list(b.get("cards") or b["card_set"]))
                entries.append({
                    "name": b["name"],
                    "class": b["hero_class"],
                    "card_set": b["card_set"],
                    "canon_set": frozenset(canon_cnts.keys()),
                    "deck_counts": exact_cnts,
                    "canon_counts": canon_cnts,
                    "is_highlander": is_hl,
                    "games": 1000,
                    "winrate": 50.0,
                    "decklist": b["deck_code"],
                    "source": "builtin",
                })
            self._ingest_entries(entries)

    def _ingest_entries(self, entries: list[dict[str, Any]]) -> None:
        for e in entries:
            cls = str(e.get("class") or "").upper()
            if not cls or not e.get("card_set"):
                continue
            if "canon_counts" not in e:
                ex_c, ca_c, is_hl = _build_deck_count_maps(list(e["card_set"]))
                e["deck_counts"] = ex_c
                e["canon_counts"] = ca_c
                e["canon_set"] = frozenset(ca_c.keys())
                e["is_highlander"] = is_hl
            self._by_class.setdefault(cls, []).append(e)
        # Recompute smoothed IDF weights across all indexed decks (keyed by both exact and canonical ID)
        df: dict[str, int] = {}
        total_decks = 0
        for decks in self._by_class.values():
            for d in decks:
                total_decks += 1
                seen_in_d: set[str] = set()
                for cid in d["card_set"]:
                    seen_in_d.add(cid)
                    seen_in_d.add(_canon_card_id(cid))
                for k in seen_in_d:
                    df[k] = df.get(k, 0) + 1
        if total_decks > 0:
            self._idf = {
                cid: math.log((total_decks + 1.0) / (freq + 1.0)) + 1.0
                for cid, freq in df.items()
            }
        self._card_stats_cache.clear()

    def warm_remote_async(self) -> None:
        """Load cached or remote Firestone Standard archetypes in a daemon thread (non-blocking)."""
        with self._lock:
            if self._loaded_remote or self._remote_loading:
                return
            self._remote_loading = True

        def _worker() -> None:
            try:
                self._load_remote_sync()
            finally:
                with self._lock:
                    self._remote_loading = False

        threading.Thread(target=_worker, name="hs-archetype-warm", daemon=True).start()

    def _load_remote_sync(self) -> None:
        cdir = _cache_dir()
        arch_cache = cdir / "firestone_standard_archetypes.json"
        decks_cache = cdir / "firestone_standard_decks.json"

        arch_data = _load_cached_json(arch_cache, CONSTRUCTED_CACHE_TTL_SEC)
        if arch_data is None:
            try:
                arch_data = _fetch_json_url(CONSTRUCTED_ARCHETYPES_URL, timeout=10.0)
                if arch_data:
                    _save_cached_json(arch_cache, arch_data)
            except Exception:
                arch_data = _load_stale_cached_json(arch_cache)

        decks_data = _load_cached_json(decks_cache, CONSTRUCTED_CACHE_TTL_SEC)
        if decks_data is None:
            try:
                decks_data = _fetch_json_url(CONSTRUCTED_DECKS_URL, timeout=12.0)
                if decks_data:
                    _save_cached_json(decks_cache, decks_data)
            except Exception:
                decks_data = _load_stale_cached_json(decks_cache)

        arch_names: dict[int, str] = {}
        if isinstance(arch_data, dict):
            for row in arch_data.get("archetypeStats") or ():
                if isinstance(row, dict) and row.get("id") is not None:
                    try:
                        arch_names[int(row["id"])] = str(row.get("name") or "").strip()
                    except (TypeError, ValueError):
                        pass

        # Keep top 25 most played decks per class to stay tiny in RAM (< 1 MB)
        raw_by_cls: dict[str, list[dict[str, Any]]] = {}
        if isinstance(decks_data, dict):
            for row in decks_data.get("deckStats") or ():
                if not isinstance(row, dict):
                    continue
                cls = str(row.get("playerClass") or "").strip().upper()
                code = str(row.get("decklist") or "").strip()
                games = int(row.get("totalGames") or 0)
                if not cls or not code or games < 20:
                    continue
                raw_by_cls.setdefault(cls, []).append(row)

        entries: list[dict[str, Any]] = []
        for cls, rows in raw_by_cls.items():
            rows.sort(key=lambda r: int(r.get("totalGames") or 0), reverse=True)
            seen_arch: dict[int, int] = {}
            for row in rows[:40]:
                arch_id = int(row.get("archetypeId") or 0)
                if arch_id and seen_arch.get(arch_id, 0) >= 3:
                    continue
                dec = decode_hearthstone_deckstring(str(row.get("decklist") or ""))
                if not dec:
                    continue
                _h, cids = dec
                games = int(row.get("totalGames") or 0)
                wins = int(row.get("totalWins") or 0)
                raw_name = arch_names.get(arch_id) or ""
                zh_name, _en = _translate_archetype_slug_zh(raw_name, cls)
                exact_cnts, canon_cnts, is_hl = _build_deck_count_maps(cids)
                entries.append({
                    "name": zh_name,
                    "class": cls,
                    "card_set": frozenset(cids),
                    "canon_set": frozenset(canon_cnts.keys()),
                    "deck_counts": exact_cnts,
                    "canon_counts": canon_cnts,
                    "is_highlander": is_hl,
                    "games": games,
                    "winrate": round(100.0 * wins / games, 1) if games > 0 else 50.0,
                    "decklist": str(row.get("decklist") or ""),
                    "source": "firestone",
                })
                if arch_id:
                    seen_arch[arch_id] = seen_arch.get(arch_id, 0) + 1

        with self._lock:
            self._ingest_entries(entries)
            self._loaded_remote = True

    def predict(
        self,
        oppo_class: str,
        seen_card_ids: list[str] | set[str],
        *,
        allow_remote_warm: bool = True,
        seen_card_counts: Optional[dict[str, int]] = None,
        format_type: str = "",
    ) -> Optional[dict[str, Any]]:
        """Predict opponent's archetype with copy-count / Highlander enforcement & full 30-card projection."""
        self._ensure_local_catalog()
        if allow_remote_warm:
            self.warm_remote_async()

        cls = str(oppo_class or "").strip().upper()
        obs_canon_counts: dict[str, int] = {}
        if seen_card_counts:
            for raw_c, cnt in seen_card_counts.items():
                if raw_c and int(cnt or 0) > 0:
                    ck = _canon_card_id(str(raw_c))
                    obs_canon_counts[ck] = obs_canon_counts.get(ck, 0) + int(cnt)
        else:
            for raw_c in seen_card_ids:
                s = str(raw_c or "").strip()
                if s:
                    ck = _canon_card_id(s)
                    obs_canon_counts[ck] = obs_canon_counts.get(ck, 0) + 1

        seen_canons = set(obs_canon_counts.keys())
        has_observed_duplicate = any(v >= 2 for v in obs_canon_counts.values())
        if not cls or len(seen_canons) < 2:
            return None

        with self._lock:
            candidates = list(self._by_class.get(cls) or ())
            idf = dict(self._idf)
        if not candidates:
            return None

        best: Optional[tuple[float, float, dict[str, Any], set[str]]] = None
        for deck in candidates:
            d_canons: frozenset[str] = deck.get("canon_set") or frozenset(_canon_card_id(x) for x in deck["card_set"])
            d_canon_counts: dict[str, int] = deck.get("canon_counts") or {ck: 2 for ck in d_canons}
            is_hl_deck = bool(deck.get("is_highlander"))

            # Hard rule: if opponent played 2 non-created copies of ANY card, they CANNOT be a Highlander deck!
            if is_hl_deck and has_observed_duplicate:
                continue

            overlap = seen_canons & d_canons
            if not overlap:
                continue

            hit_w = sum(idf.get(c, 1.5) for c in overlap)
            # Smooth unmatched tech-card noise (e.g. Dirty Rat / Viper) by capping unmatched IDF penalty at 2.1
            miss_w = sum(min(2.1, idf.get(c, 1.4)) for c in (seen_canons - d_canons))
            denom = hit_w + miss_w
            if denom <= 0:
                continue
            precision = hit_w / denom

            # Copy-count excess penalty (e.g. deck normally runs 1x of a card, opponent played 2x)
            excess_penalty = 0.0
            for ck in overlap:
                obs_n = obs_canon_counts.get(ck, 1)
                exp_n = d_canon_counts.get(ck, 2)
                if obs_n > exp_n:
                    excess_penalty += 0.14 * (obs_n - exp_n)

            pop_bonus = min(0.06, math.log10(max(10, int(deck.get("games") or 10))) * 0.015)
            lang_bonus = 0.03 if deck.get("source") == "builtin" else 0.0
            score = precision - excess_penalty + pop_bonus + lang_bonus
            if best is None or score > best[0]:
                best = (score, max(0.0, precision - excess_penalty), deck, overlap)

        if best is None:
            return None
        _score, adj_ratio, deck, overlap = best
        # Wild mode slightly caps Standard-catalog confidence so uncertain Wild brews aren't overstated
        is_wild = str(format_type or "").upper() == "FT_WILD"
        max_cap = 0.82 if is_wild else 0.96
        evidence_cap = min(max_cap, 0.52 + 0.09 * len(seen_canons))
        conf_pct = int(round(min(evidence_cap, adj_ratio) * 100))
        if conf_pct < 38:
            return None

        deck_counts: dict[str, int] = deck.get("deck_counts") or {c: 1 for c in deck["card_set"]}
        # Suggest up to 5 unseen key high-IDF cards likely in opponent's remaining deck
        unseen_keys = sorted(
            [c for c in deck["card_set"] if _canon_card_id(c) not in seen_canons],
            key=lambda c: idf.get(_canon_card_id(c), idf.get(c, 1.0)),
            reverse=True,
        )[:5]
        key_cards = []
        for cid in unseen_keys:
            meta = (self._card_lookup(cid) or {}) if self._card_lookup else {}
            key_cards.append({
                "card_id": cid,
                "name_zh": str(meta.get("name") or cid),
                "cost": int(meta.get("cost") or 0),
            })

        # Build full 30-card predicted decklist marking seen vs expected remaining copies
        predicted_deck: list[dict[str, Any]] = []
        for cid, exp_cnt in deck_counts.items():
            ck = _canon_card_id(cid)
            seen_cnt = min(exp_cnt, obs_canon_counts.get(ck, 0))
            rem_cnt = max(0, exp_cnt - seen_cnt)
            meta = (self._card_lookup(cid) or {}) if self._card_lookup else {}
            predicted_deck.append({
                "card_id": cid,
                "name_zh": str(meta.get("name") or cid),
                "cost": int(meta.get("cost") or 0),
                "rarity": str(meta.get("rarity") or "COMMON").upper(),
                "card_class": str(meta.get("cardClass") or "NEUTRAL").upper(),
                "expected_count": int(exp_cnt),
                "seen_count": int(seen_cnt),
                "remaining_count": int(rem_cnt),
            })
        predicted_deck.sort(key=lambda r: (r["cost"], 1 if r["remaining_count"] == 0 else 0, r["name_zh"]))

        return {
            "name": str(deck["name"]),
            "confidence_pct": conf_pct,
            "matched_cards": len(overlap),
            "seen_cards": len(seen_canons),
            "is_highlander": bool(deck.get("is_highlander")),
            "sample_games": int(deck.get("games") or 0),
            "winrate": float(deck.get("winrate") or 50.0),
            "source": str(deck.get("source") or "builtin"),
            "deck_code": str(deck.get("decklist") or ""),
            "deck_cards": sorted(deck["card_set"]),
            "key_cards": key_cards,
            "predicted_deck": predicted_deck,
        }

    def constructed_card_stats(
        self,
        hero_class: str = "",
        *,
        allow_remote_warm: bool = True,
    ) -> dict[str, dict[str, float]]:
        """Aggregate per-card Constructed inclusion rate (%) and weighted winrate (%) for `hero_class`."""
        self._ensure_local_catalog()
        if allow_remote_warm:
            self.warm_remote_async()

        cls = str(hero_class or "ALL").strip().upper() or "ALL"
        with self._lock:
            cached = self._card_stats_cache.get(cls)
            if cached is not None:
                return cached
            if cls == "ALL":
                decks = [d for lst in self._by_class.values() for d in lst]
            else:
                decks = list(self._by_class.get(cls) or ())
                if not decks:
                    decks = [d for lst in self._by_class.values() for d in lst]

        total_games = sum(max(10, int(d.get("games") or 10)) for d in decks)
        if total_games <= 0:
            return {}

        card_games: dict[str, int] = {}
        card_wr_sum: dict[str, float] = {}
        for d in decks:
            g = max(10, int(d.get("games") or 10))
            wr = float(d.get("winrate") or 50.0)
            for cid in d["card_set"]:
                card_games[cid] = card_games.get(cid, 0) + g
                card_wr_sum[cid] = card_wr_sum.get(cid, 0.0) + g * wr

        stats: dict[str, dict[str, float]] = {}
        for cid, g in card_games.items():
            stats[cid] = {
                "inclusion_rate": round(100.0 * g / total_games, 2),
                "winrate": round(card_wr_sum[cid] / g, 2),
                "games": float(g),
            }
        with self._lock:
            self._card_stats_cache[cls] = stats
        return stats

    def secret_popularity_weights(
        self,
        secret_class: str,
        *,
        allow_remote_warm: bool = False,
    ) -> dict[str, float]:
        """Return meta inclusion-rate priors for secrets of `secret_class`."""
        cstats = self.constructed_card_stats(secret_class, allow_remote_warm=allow_remote_warm)
        if not cstats:
            return {}
        return {cid: max(0.05, float(v.get("inclusion_rate") or 0.0)) for cid, v in cstats.items()}


def fetch_arena_high_win_runs(
    *,
    hero_class: str = "",
    limit: int = 30,
    force_refresh: bool = False,
    card_lookup: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
) -> dict[str, Any]:
    """Fetch public Firestone recent high-win (10-12 wins) Arena runs with 12h disk cache."""
    cache_path = _cache_dir() / "firestone_arena_high_wins.json"
    data = None if force_refresh else _load_cached_json(cache_path, ARENA_HIGH_WINS_CACHE_TTL_SEC)
    source = "cache"
    if data is None:
        try:
            data = _fetch_json_url(ARENA_HIGH_WINS_URL, timeout=10.0)
            if data:
                _save_cached_json(cache_path, data)
                source = "network"
        except Exception:
            data = _load_stale_cached_json(cache_path)
            source = "stale_cache" if data else "offline"

    if not isinstance(data, dict):
        return {"ok": False, "source": source, "runs": [], "last_updated": None, "error": "暂无法拉取当期高胜卡组数据"}

    cls_filter = str(hero_class or "").strip().upper()
    raw_runs = data.get("runs") if isinstance(data.get("runs"), list) else []
    # Pre-filter & sort lightweight metadata FIRST so we only decode/summarize the top `limit`
    # deckstrings instead of decoding thousands of runs (which previously exceeded 12s RPC timeout).
    eligible: list[tuple[tuple[int, int, float, str], dict[str, Any]]] = []
    for row in raw_runs:
        if not isinstance(row, dict):
            continue
        pcls = str(row.get("playerClass") or "").strip().upper()
        if cls_filter and cls_filter != "ALL" and pcls != cls_filter:
            continue
        code = str(row.get("decklist") or "").strip()
        if not code:
            continue
        wins = int(row.get("wins") or 0)
        losses = int(row.get("losses") or 0)
        score = round(float(row.get("deckScore") or 0.0), 1)
        created_at = str(row.get("creationDate") or "")
        eligible.append(((wins, -losses, score, created_at), row))

    total_available = len(eligible)
    eligible.sort(key=lambda item: item[0], reverse=True)
    max_out = max(1, min(100, int(limit or 30)))

    filtered: list[dict[str, Any]] = []
    for (wins, _neg_losses, deck_score, created_at), row in eligible[: max_out * 2]:
        if len(filtered) >= max_out:
            break
        pcls = str(row.get("playerClass") or "").strip().upper()
        losses = int(row.get("losses") or 0)
        code = str(row.get("decklist") or "").strip()

        decoded_cids: list[str] = []
        dec = decode_hearthstone_deckstring(code)
        if dec and dec[1]:
            decoded_cids = dec[1]

        curve, auto_notables, dust_cost, composition, cards_preview = _summarize_deck_cards(
            decoded_cids, card_lookup
        )

        notable_raw = row.get("notableCards") if isinstance(row.get("notableCards"), list) else []
        notable: list[dict[str, Any]] = []
        seen_notable: set[str] = set()
        for cid in notable_raw[:4]:
            scid = str(cid or "").strip()
            if not scid or scid in seen_notable:
                continue
            seen_notable.add(scid)
            meta = (card_lookup(scid) or {}) if card_lookup else {}
            notable.append({
                "card_id": scid,
                "name_zh": str(meta.get("name") or scid),
                "cost": int(meta.get("cost") or 0),
                "rarity": str(meta.get("rarity") or "LEGENDARY").upper(),
            })
        for item in auto_notables:
            if len(notable) >= 4:
                break
            if item["card_id"] not in seen_notable:
                seen_notable.add(item["card_id"])
                notable.append(item)

        filtered.append({
            "id": str(row.get("id") or ""),
            "created_at": created_at,
            "hero_class": pcls,
            "hero_class_zh": CLASS_ZH_MAP.get(pcls, pcls),
            "wins": wins,
            "losses": losses,
            "deck_score": deck_score,
            "deck_code": code,
            "card_count": len(decoded_cids) or 30,
            "dust_cost": dust_cost,
            "mana_curve": curve,
            "composition": composition,
            "notable_cards": notable[:4],
            "cards_preview": cards_preview,
        })

    return {
        "ok": True,
        "source": source,
        "last_updated": data.get("lastUpdated"),
        "time_period": data.get("timePeriod") or "last-patch",
        "total_available": total_available,
        "runs": filtered[:max_out],
    }


_CLASS_SHORT_ZH: dict[str, str] = {
    "DEATHKNIGHT": "死骑",
    "DEMONHUNTER": "瞎",
    "DRUID": "德",
    "HUNTER": "猎",
    "MAGE": "法",
    "PALADIN": "骑",
    "PRIEST": "牧",
    "ROGUE": "贼",
    "SHAMAN": "萨",
    "WARLOCK": "术",
    "WARRIOR": "战",
}

_ARCHETYPE_EXACT_ZH: dict[str, str] = {
    "chef-druid": "主厨德",
    "cthun-druid": "克苏恩德",
    "zee-shaman": "随从萨",
    "zee-cthun-shaman": "随从克苏恩萨",
    "void-cthun-dh": "虚空克苏恩瞎",
    "void-soul-dh": "虚空灵魂瞎",
    "harold-void-soul-dh": "兆示虚空瞎",
    "yogg-warrior": "傻龙战",
    "armor-warrior": "防战",
    "burn-mage": "打脸法",
    "quest-priest": "任务牧",
    "thief-priest": "脏牧",
    "control-priest": "控制牧",
    "blood-dk": "鲜血死骑",
    "harold-blood-dk": "兆示鲜血死骑",
    "bb-harold-blood-dk": "兆示鲜血死骑",
    "rainbow-dk": "彩虹死骑",
    "zoolock": "动物园术",
    "egglock": "破蛋术",
    "dino-egglock": "恐龙蛋术",
    "harold-egglock": "兆示破蛋术",
    "tauntlock": "嘲讽术",
    "xl-rafaamlock": "40拉法姆术",
    "j-lock": "J术",
    "harold-warlock": "兆示术",
    "end-of-turnadin": "回合结束骑",
    "pure-paladin": "光铸骑",
    "holy-paladin": "神圣骑",
    "dude-paladin": "报告骑",
    "infinity-paladin": "无限骑",
    "ayaya-rogue": "艾雅贼",
    "ayaya-harold-rogue": "艾雅兆示贼",
    "sneaky-harold-rogue": "潜行兆示贼",
    "sneaky-rogue": "潜行贼",
    "harold-rogue": "兆示贼",
    "harold-shaman": "兆示萨",
    "mug-shaman": "吉兆穆格萨",
    "mug-quest-shaman": "穆格任务萨",
    "face-hunter": "T7猎",
    "contraband-face-hunter": "走私T7猎",
    "nzoth-mech-hunter": "恩佐斯机械猎",
    "dragon-pirate-warrior": "龙海盗战",
    "no-minion-dh": "法术瞎",
}

_ARCHETYPE_TOKEN_ZH: dict[str, str] = {
    "bbb": "三红",
    "bfu": "彩虹",
    "rainbow": "彩虹",
    "buu": "一红两绿",
    "bbu": "两红一绿",
    "bbf": "两红一冰",
    "bff": "一红两冰",
    "fff": "三冰",
    "ffu": "两冰一绿",
    "fuu": "一冰两绿",
    "bu": "红绿",
    "bb": "双红",
    "ff": "双冰",
    "cthun": "克苏恩",
    "nzoth": "恩佐斯",
    "yshaarj": "亚煞极",
    "yogg": "尤格",
    "harold": "兆示",
    "zee": "随从",
    "chef": "主厨",
    "imbue": "灌注",
    "handbuff": "污手",
    "quest": "任务",
    "burn": "打脸",
    "aggro": "快攻",
    "control": "控制",
    "armor": "防",
    "pirate": "海盗",
    "dragon": "龙",
    "drake": "幼龙",
    "mech": "机械",
    "beast": "野兽",
    "elemental": "元素",
    "murloc": "鱼人",
    "demon": "恶魔",
    "treant": "树人",
    "token": "铺场",
    "overload": "过载",
    "arcane": "奥术",
    "secret": "奥秘",
    "holy": "神圣",
    "pure": "光铸",
    "aura": "光环",
    "dude": "报告",
    "infinity": "无限",
    "shadow": "暗影",
    "thief": "剽窃",
    "mill": "爆牌",
    "weapon": "武器",
    "combo": "连击",
    "sneaky": "潜行",
    "face": "打脸",
    "rush": "突袭",
    "fel": "邪能",
    "void": "虚空",
    "soul": "灵魂",
    "blood": "鲜血",
    "frost": "冰霜",
    "unholy": "邪恶",
    "egg": "破蛋",
    "deathrattle": "亡语",
    "attack": "咬人",
    "hybrid": "混合",
    "patron": "奴隶",
    "gladiator": "角斗士",
    "companion": "伙伴",
    "contraband": "走私",
    "tripwire": "绊线",
    "summoner": "召唤",
    "leyline": "魔网",
    "manastorm": "法力风暴",
    "toki": "托奇",
    "merithra": "麦琳瑟拉",
    "krona": "克罗娜",
    "azshara": "艾萨拉",
    "medivh": "麦迪文",
    "tyrande": "泰兰德",
    "deios": "戴欧斯",
    "sanctum": "圣所",
    "soothsayer": "预言",
    "wilted": "枯萎",
    "mug": "穆格",
    "neptulon": "耐普图隆",
    "securitybot": "安保",
    "masochist": "自残",
    "raza": "拉兹",
    "broxigar": "布洛克斯加",
    "archmage": "大法师",
    "garona": "迦罗娜",
    "ashamane": "阿莎曼",
    "vanessa": "瓦妮莎",
    "ayaya": "艾雅",
    "bwomsamdi": "邦桑迪",
    "stego": "剑龙",
    "herenn": "赫伦",
    "vyranoth": "维拉诺斯",
    "logosh": "洛戈什",
    "godfrey": "高弗雷",
    "animancer": "塑灵",
    "zuramat": "祖拉玛特",
    "wallow": "沉沦",
    "impfernal": "地狱火",
    "impformant": "小鬼",
    "magmaw": "熔喉",
    "mother": "母舰",
    "big": "大",
    "spell": "法术",
    "damage": "法强",
    "xl": "40",
}

_CLASS_TRAILING_TOKENS = {
    "dk", "deathknight", "dh", "demon", "hunter", "druid", "mage",
    "paladin", "priest", "rogue", "shaman", "warlock", "warrior", "archetype",
}


def _translate_archetype_slug_zh(raw_slug: str, hero_class: str) -> tuple[str, str]:
    slug = str(raw_slug or "").strip().lower()
    short_cls = _CLASS_SHORT_ZH.get(hero_class, CLASS_ZH_MAP.get(hero_class, hero_class))
    if not slug:
        return f"热门{short_cls}", ""
    if not slug.isascii():
        return slug, ""
    slug = re.sub(r"[\s_']+", "-", slug).strip("-")

    pretty_en = (
        slug.replace("-dh", " DH")
        .replace("-dk", " DK")
        .replace("cthun", "C'Thun")
        .replace("nzoth", "N'Zoth")
        .replace("yshaarj", "Y'Shaarj")
        .replace("-", " ")
        .title()
        .replace(" Dh", " DH")
        .replace(" Dk", " DK")
        .replace("Xl ", "XL ")
        .replace("C'thun", "C'Thun")
        .replace("N'zoth", "N'Zoth")
        .replace("Y'shaarj", "Y'Shaarj")
    )
    if slug in _ARCHETYPE_EXACT_ZH:
        return _ARCHETYPE_EXACT_ZH[slug], pretty_en

    if slug.endswith("lock") and not slug.endswith("warlock"):
        stem = slug[:-4].rstrip("-")
        stem_zh, _ = _translate_archetype_slug_zh(f"{stem}-warlock", "WARLOCK")
        return stem_zh, pretty_en

    parts = [p for p in slug.replace("spell-damage", "damage").replace("tick-tock", "发条").replace("two-bit", "双面").split("-") if p]
    while parts and parts[-1] in _CLASS_TRAILING_TOKENS:
        if len(parts) >= 2 and parts[-2] == "demon" and parts[-1] == "hunter":
            parts = parts[:-2]
            break
        if parts[-1] == "demon" and hero_class == "WARLOCK":
            break
        parts.pop()

    zh_parts: list[str] = []
    for p in parts:
        if not p.isascii():
            zh_parts.append(p)
        elif p in _ARCHETYPE_TOKEN_ZH:
            mapped = _ARCHETYPE_TOKEN_ZH[p]
            if not zh_parts or zh_parts[-1] != mapped:
                zh_parts.append(mapped)
        else:
            zh_parts.append(p.capitalize())

    if not zh_parts:
        return f"经典{short_cls}", pretty_en
    body = "".join(zh_parts)
    if not body.endswith(short_cls):
        body = f"{body}{short_cls}"
    return body, pretty_en


def _load_builtin_standard_decks(
    card_lookup: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
) -> list[dict[str, Any]]:
    proj = resolve_project_root()
    rdir = resolve_runtime_dir()
    exp_dirs = [
        proj / "packages" / "hpc-sim-pilot" / "vendor" / "HearthPilot" / "exp",
        rdir / "packages" / "hpc-sim-pilot" / "vendor" / "HearthPilot" / "exp",
    ]
    preferred_names = (
        "standard-decks-v3722.json",
        "standard-decks-top50.json",
        "standard-decks-legend18.json",
        "standard-decks.json",
    )

    if card_lookup is None:
        try:
            from hpc_operator.perception.card_catalog import default_catalog

            cat = default_catalog()
            if cat is not None:
                card_lookup = cat.raw_cards_dict().get
        except Exception:
            card_lookup = None

    out: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    seen_names: set[tuple[str, str]] = set()

    for ed in exp_dirs:
        if not ed.is_dir():
            continue
        dir_files: list[Path] = []
        for pname in preferred_names:
            cand = ed / pname
            if cand.is_file():
                dir_files.append(cand)
        for extra in sorted(ed.glob("standard-decks*.json"), reverse=True):
            if extra.name.endswith(".meta.json") or extra in dir_files:
                continue
            dir_files.append(extra)
        p_v62 = ed / "v62" / "decks.json"
        if p_v62.is_file():
            dir_files.append(p_v62)

        for path in dir_files:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                items_to_parse: list[tuple[str, str, str, list[str]]] = []
                if isinstance(raw, dict) and "decks" not in raw:
                    for label, val in raw.items():
                        if isinstance(val, str) and val.strip():
                            items_to_parse.append((str(label).strip(), val.strip(), "", []))
                else:
                    rows = raw if isinstance(raw, list) else (raw.get("decks") if isinstance(raw, dict) else [])
                    for item in rows or ():
                        if isinstance(item, dict):
                            items_to_parse.append((
                                str(item.get("name_zh") or item.get("name") or item.get("key") or "").strip(),
                                str(item.get("deck_code") or item.get("code") or "").strip(),
                                str(item.get("hero_class") or item.get("class") or "").strip().upper(),
                                [str(c) for c in (item.get("cards") or ()) if c] if isinstance(item.get("cards"), list) else [],
                            ))

                for name, code, cls, cids in items_to_parse:
                    if not (name and code) or code in seen_codes:
                        continue
                    hero_cid = ""
                    dec = decode_hearthstone_deckstring(code)
                    if dec:
                        hero_cid, dec_cids = dec
                        if dec_cids:
                            cids = dec_cids
                    if not cids:
                        continue
                    if not cls and hero_cid and card_lookup is not None:
                        hm = card_lookup(hero_cid) or {}
                        hc = str(hm.get("cardClass") or "").upper()
                        if hc and hc != "NEUTRAL":
                            cls = hc
                    if not cls and card_lookup is not None:
                        for cid in cids:
                            m = card_lookup(cid) or {}
                            cc = str(m.get("cardClass") or "").upper()
                            if cc and cc != "NEUTRAL":
                                cls = cc
                                break
                    if cls and (cls, name) not in seen_names:
                        seen_codes.add(code)
                        seen_names.add((cls, name))
                        out.append({
                            "name": name,
                            "hero_class": cls,
                            "deck_code": code,
                            "cards": cids,
                            "card_set": frozenset(cids),
                        })
            except Exception:
                continue
        if out:
            break
    return out


_DUST_BY_RARITY: dict[str, int] = {
    "LEGENDARY": 1600,
    "EPIC": 400,
    "RARE": 100,
    "COMMON": 40,
    "FREE": 0,
}


def _summarize_deck_cards(
    card_ids: list[str],
    card_lookup: Optional[Callable[[str], Optional[dict[str, Any]]]],
) -> tuple[dict[str, int], list[dict[str, Any]], int, dict[str, int], list[dict[str, Any]]]:
    curve: dict[str, int] = {str(i): 0 for i in range(7)}
    curve["7+"] = 0
    dust_cost = 0
    comp = {"minion": 0, "spell": 0, "weapon_location": 0}
    counts: dict[str, int] = {}
    for cid in card_ids:
        if cid:
            counts[cid] = counts.get(cid, 0) + 1

    unique_scored: list[tuple[int, int, str, dict[str, Any]]] = []
    preview_rows: list[dict[str, Any]] = []
    rarity_rank = {"LEGENDARY": 3, "EPIC": 2, "RARE": 1, "COMMON": 0, "FREE": 0}

    for cid, cnt in counts.items():
        meta = (card_lookup(cid) or {}) if card_lookup else {}
        cost = int(meta.get("cost") or 0)
        bkey = "7+" if cost >= 7 else str(max(0, cost))
        curve[bkey] += cnt
        rar = str(meta.get("rarity") or "COMMON").upper()
        dust_cost += _DUST_BY_RARITY.get(rar, 40) * cnt
        ctype = str(meta.get("type") or "MINION").upper()
        if ctype == "MINION":
            comp["minion"] += cnt
        elif ctype == "SPELL":
            comp["spell"] += cnt
        else:
            comp["weapon_location"] += cnt

        name_zh = str(meta.get("name") or cid)
        cls_bonus = 1 if str(meta.get("cardClass") or "NEUTRAL").upper() != "NEUTRAL" else 0
        unique_scored.append((
            rarity_rank.get(rar, 0) * 10 + cls_bonus * 3 + min(9, cost),
            cost,
            cid,
            {
                "card_id": cid,
                "name_zh": name_zh,
                "cost": cost,
                "rarity": rar,
            },
        ))
        preview_rows.append({
            "id": cid,
            "name": name_zh,
            "cost": cost,
            "rarity": rar,
            "type": ctype,
            "count": cnt,
        })

    unique_scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    preview_rows.sort(key=lambda r: (int(r["cost"]), str(r["name"]), str(r["id"])))
    return curve, [t[3] for t in unique_scored[:4]], dust_cost, comp, preview_rows


def fetch_standard_meta_decks(
    *,
    hero_class: str = "ALL",
    sort_by: str = "games",
    limit: int = 72,
    force_refresh: bool = False,
    card_lookup: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
) -> dict[str, Any]:
    """Fetch public Firestone Standard meta tier decks (with 24h cache + offline built-in 52-deck fallback)."""
    cdir = _cache_dir()
    arch_cache = cdir / "firestone_standard_archetypes.json"
    decks_cache = cdir / "firestone_standard_decks.json"

    arch_data = None if force_refresh else _load_cached_json(arch_cache, CONSTRUCTED_CACHE_TTL_SEC)
    if arch_data is None:
        try:
            arch_data = _fetch_json_url(CONSTRUCTED_ARCHETYPES_URL, timeout=10.0)
            if arch_data:
                _save_cached_json(arch_cache, arch_data)
        except Exception:
            arch_data = _load_stale_cached_json(arch_cache)

    decks_data = None if force_refresh else _load_cached_json(decks_cache, CONSTRUCTED_CACHE_TTL_SEC)
    source = "cache" if decks_data is not None else "offline"
    if decks_data is None:
        try:
            decks_data = _fetch_json_url(CONSTRUCTED_DECKS_URL, timeout=12.0)
            if decks_data:
                _save_cached_json(decks_cache, decks_data)
                source = "network"
            else:
                decks_data = _load_stale_cached_json(decks_cache)
                source = "stale_cache" if decks_data else "offline"
        except Exception:
            decks_data = _load_stale_cached_json(decks_cache)
            source = "stale_cache" if decks_data else "offline"

    builtins = _load_builtin_standard_decks(card_lookup)
    builtins_by_cls: dict[str, list[dict[str, Any]]] = {}
    for b in builtins:
        builtins_by_cls.setdefault(b["hero_class"], []).append(b)

    cls_filter = str(hero_class or "ALL").strip().upper()
    sort_mode = str(sort_by or "games").strip().lower()
    if sort_mode not in ("games", "winrate", "dust"):
        sort_mode = "games"

    results: list[dict[str, Any]] = []
    last_updated = None
    time_period = "last-patch"
    total_meta_games = 0

    if isinstance(decks_data, dict) and isinstance(decks_data.get("deckStats"), list):
        last_updated = decks_data.get("lastUpdated")
        time_period = str(decks_data.get("timePeriod") or "last-patch")
        arch_names: dict[int, str] = {}
        if isinstance(arch_data, dict):
            for row in arch_data.get("archetypeStats") or ():
                if isinstance(row, dict) and row.get("id") is not None:
                    try:
                        arch_names[int(row["id"])] = str(row.get("name") or "").strip()
                    except (TypeError, ValueError):
                        pass

        for row in decks_data.get("deckStats") or ():
            if isinstance(row, dict):
                total_meta_games += max(0, int(row.get("totalGames") or 0))

        base_min_games = 60 if sort_mode == "winrate" else 25
        high_min_games = (
            (1200 if sort_mode == "winrate" else 250)
            if total_meta_games >= 50_000
            else base_min_games
        )

        def _collect_candidates(floor_games: int) -> list[dict[str, Any]]:
            collected: list[dict[str, Any]] = []
            for row in decks_data.get("deckStats") or ():
                if not isinstance(row, dict):
                    continue
                pcls = str(row.get("playerClass") or "").strip().upper()
                if not pcls or (cls_filter not in ("", "ALL") and pcls != cls_filter):
                    continue
                games = int(row.get("totalGames") or 0)
                if games < floor_games:
                    continue
                code = str(row.get("decklist") or "").strip()
                if not code:
                    continue
                wins = int(row.get("totalWins") or 0)
                wr = round(100.0 * wins / games, 1) if games > 0 else 50.0
                collected.append({
                    "row": row,
                    "pcls": pcls,
                    "code": code,
                    "games": games,
                    "wins": wins,
                    "winrate": wr,
                    "arch_id": int(row.get("archetypeId") or 0),
                })
            return collected

        candidates = _collect_candidates(high_min_games)
        if len(candidates) < 12 and high_min_games > base_min_games:
            candidates = _collect_candidates(base_min_games)

        if sort_mode == "winrate":
            candidates.sort(key=lambda c: (c["winrate"], c["games"]), reverse=True)
        else:
            candidates.sort(key=lambda c: (c["games"], c["winrate"]), reverse=True)

        seen_arch: dict[tuple[str, str], int] = {}
        seen_codes: set[str] = set()
        max_out = max(1, min(120, int(limit or 72)))
        for cand in candidates:
            if len(results) >= max_out:
                break
            code = cand["code"]
            if code in seen_codes:
                continue
            pcls = cand["pcls"]
            arch_id = cand["arch_id"]
            raw_slug = arch_names.get(arch_id) or ""
            slug_zh, pretty_en = _translate_archetype_slug_zh(raw_slug, pcls)

            dec = decode_hearthstone_deckstring(code)
            if not dec:
                continue
            _hero_cid, cids = dec
            if not cids:
                continue

            cset = frozenset(cids)
            matched_zh = ""
            norm_slug_zh = slug_zh.replace("死骑", "K")
            if slug_zh == "吉兆穆格萨":
                norm_alt_zh = "吉兆萨"
            else:
                norm_alt_zh = slug_zh
            for b in builtins_by_cls.get(pcls, ()):
                if b["name"] in (slug_zh, norm_slug_zh, norm_alt_zh):
                    matched_zh = b["name"]
                    break
            if not matched_zh:
                best_ov = 0.0
                for b in builtins_by_cls.get(pcls, ()):
                    bset = b["card_set"]
                    if not bset:
                        continue
                    ov = len(cset & bset) / max(1, min(len(cset), len(bset)))
                    if ov >= 0.65 and ov > best_ov:
                        best_ov = ov
                        matched_zh = b["name"]

            display_zh = matched_zh or slug_zh or f"{CLASS_ZH_MAP.get(pcls, pcls)}热门构筑"
            arch_group_key = f"{pcls}::{display_zh}"
            if seen_arch.get((pcls, arch_group_key), 0) >= 3:
                continue

            seen_codes.add(code)
            seen_arch[(pcls, arch_group_key)] = seen_arch.get((pcls, arch_group_key), 0) + 1

            curve, notables, dust_cost, comp, cards_preview = _summarize_deck_cards(cids, card_lookup)
            wr_val = cand["winrate"]
            tier = "T1" if wr_val >= 58.0 else ("T2" if wr_val >= 54.0 else "T3")
            meta_share = round(100.0 * cand["games"] / max(1, total_meta_games), 2)

            results.append({
                "id": f"fs-{pcls}-{arch_id}-{len(results)}",
                "name": display_zh,
                "name_en": pretty_en,
                "archetype_key": arch_group_key,
                "builtin_name": matched_zh,
                "v7_matched": bool(matched_zh),
                "tier": tier,
                "hero_class": pcls,
                "hero_class_zh": CLASS_ZH_MAP.get(pcls, pcls),
                "games": cand["games"],
                "wins": cand["wins"],
                "winrate": wr_val,
                "meta_share": meta_share,
                "dust_cost": dust_cost,
                "deck_code": code,
                "card_count": len(cids),
                "source": "firestone",
                "mana_curve": curve,
                "composition": comp,
                "notable_cards": notables,
                "cards_preview": cards_preview,
            })

    # Offline fallback to built-in 52 HearthPilot Standard decks if remote/cache empty
    if not results and builtins:
        source = "builtin"
        for idx, b in enumerate(builtins):
            pcls = b["hero_class"]
            if cls_filter not in ("", "ALL") and pcls != cls_filter:
                continue
            curve, notables, dust_cost, comp, cards_preview = _summarize_deck_cards(b["cards"], card_lookup)
            results.append({
                "id": f"builtin-{pcls}-{idx}",
                "name": b["name"],
                "name_en": "",
                "archetype_key": f"{pcls}::{b['name']}",
                "builtin_name": b["name"],
                "v7_matched": True,
                "tier": "T1",
                "hero_class": pcls,
                "hero_class_zh": CLASS_ZH_MAP.get(pcls, pcls),
                "games": 0,
                "wins": 0,
                "winrate": None,
                "meta_share": 0.0,
                "dust_cost": dust_cost,
                "deck_code": b["deck_code"],
                "card_count": len(b["cards"]),
                "source": "builtin",
                "mana_curve": curve,
                "composition": comp,
                "notable_cards": notables,
                "cards_preview": cards_preview,
            })

    if sort_mode == "dust":
        results.sort(key=lambda r: (int(r.get("dust_cost") or 99999), -(r.get("games") or 0)))

    return {
        "ok": True,
        "source": source,
        "last_updated": last_updated,
        "time_period": time_period,
        "total_meta_games": total_meta_games,
        "total_available": len(results),
        "decks": results[: max(1, min(120, int(limit or 72)))],
    }
