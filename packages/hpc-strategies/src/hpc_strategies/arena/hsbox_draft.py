"""NetEase HSBox CDP DOM Arena drafting strategy (`HsBoxArenaDraftStrategy`).

Reads live NetEase Hearthstone Box (网易炉石传说盒子) Arena drafting recommendations
directly from its local Chrome DevTools Protocol (CDP, default port 9222) DOM pages:
- Hero Pick (`/client-jipaiqi/arena-heros`): `window.ARENA_CARD_CLASS_STATISTICS`
  + `.environment-flex` DOM rows (mode-aware: `GT_ARENA` vs `GT_UNDERGROUND_ARENA`).
- Card Pick & Legendary Package Pick (`/client-jipaiqi/arena`): live `.arena-card`
  DOM recommendations ("主播评分" / "卡牌强度" / "点评") + `window.HSCARDS`.
- Underground Redraft Cut (`/client-jipaiqi/fold` / `/client-jipaiqi/arena`):
  "弃牌推荐" `discard_percentage` (替换率) + `score`.

Gracefully falls back to `PublicArenaDraftStrategy` for individual unscored cards
or if HSBox CDP is temporarily unavailable.
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from dataclasses import dataclass, replace
from typing import Any, Optional

from hpc_protocol import (
    ArenaDraftProvider,
    ArenaMode,
    DraftCandidate,
    DraftCandidateEval,
    DraftDecision,
    DraftObservation,
)

from .hsreplay_feed import CLASS_ZH_LABELS
from .scorer import PublicArenaDraftStrategy

_HSBOX_HERO_STATS_URL = "https://hs2.166.net/hs-public-data/hs_data/ld2_card_group_statistics/arena_card_class_statistics.js"

_STRENGTH_TIER_SCORES: dict[str, float] = {
    "T0": 105.0,
    "S": 102.0,
    "T1": 100.0,
    "A": 90.0,
    "T2": 80.0,
    "B": 70.0,
    "T3": 60.0,
    "C": 50.0,
    "T4": 40.0,
    "D": 30.0,
}

_HERO_ZH_TO_CODE: dict[str, str] = {
    "死亡骑士": "DEATHKNIGHT",
    "恶魔猎手": "DEMONHUNTER",
    "德鲁伊": "DRUID",
    "猎人": "HUNTER",
    "法师": "MAGE",
    "圣骑士": "PALADIN",
    "牧师": "PRIEST",
    "潜行者": "ROGUE",
    "盗贼": "ROGUE",
    "萨满": "SHAMAN",
    "萨满祭司": "SHAMAN",
    "术士": "WARLOCK",
    "战士": "WARRIOR",
}


def _norm_name(text: Any) -> str:
    return re.sub(r"[\s·•・\-_—,:：!！?？'\"‘’“”()（）【】\[\]。，、]", "", str(text or "")).lower()


def _parse_float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    m = re.search(r"-?\d+(?:\.\d+)?", str(value))
    if not m:
        return default
    try:
        return float(m.group(0))
    except ValueError:
        return default


def _parse_strength_tier(value: Any) -> str:
    text = str(value or "").strip().upper()
    if not text or text in ("-", "NONE", "NULL", "暂无"):
        return ""
    m = re.search(r"\b(T[0-4]|[SABCD])\b", text)
    return m.group(1) if m else ""


def _short_comment(text: Any, max_len: int = 34) -> str:
    cleaned = " ".join(str(text or "").split())
    if not cleaned or cleaned in ("-", "暂无", "null", "None"):
        return ""
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip("，,、。 ") + "…"


@dataclass(frozen=True)
class HsBoxHeroStat:
    hero_class: str
    win_rate: float
    avg_wins: float
    num_games: int
    pick_count: int
    rank: int
    window: str = "7d"


@dataclass(frozen=True)
class HsBoxCardRec:
    card_id: str
    name_zh: str
    score: float = 0.0
    arena_strength: str = ""
    recommend: str = ""
    discard_percentage: float = 0.0
    cost: Optional[int] = None
    from_dom_panel: bool = False


@dataclass(frozen=True)
class HsBoxActiveOffer:
    """Exact 3-card offer currently displayed in HSBox's `/client-jipaiqi/arena` DOM panel."""

    cards: tuple[HsBoxCardRec, ...]
    is_legendary: bool = False
    page_url: str = ""


@dataclass(frozen=True)
class HsBoxAiDraftRec:
    """Direct AI draft action rendered in HSBox's left-side `/client-jipaiqi/ai-recommend` panel."""

    action: str  # "choose" | "discard"
    cards: tuple[tuple[str, str], ...]  # tuple of (card_id, name_zh)
    page_url: str = ""


class HsBoxArenaDomClient:
    """Lightweight CDP reader for NetEase HSBox Arena draft pages on localhost."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: Optional[int] = None,
        timeout: float = 1.8,
        cache_ttl_sec: float = 600.0,
        allow_official_hero_http: bool = True,
    ) -> None:
        self.host = host
        self._explicit_port = port
        self.timeout = float(timeout)
        self.cache_ttl_sec = float(cache_ttl_sec)
        self.allow_official_hero_http = bool(allow_official_hero_http)
        self._hero_cache: dict[str, tuple[float, dict[str, HsBoxHeroStat]]] = {}

    def _resolve_port(self) -> int:
        if self._explicit_port is not None:
            return int(self._explicit_port)
        try:
            from hpc_operator.perception import config as cfg_mod

            return int((cfg_mod.box_dom_settings() or {}).get("port") or 9222)
        except Exception:
            return 9222

    def _list_pages(self) -> list[dict[str, Any]]:
        from hpc_strategies.hsbox.box_api.devtools import list_pages

        try:
            return list_pages(self.host, self._resolve_port(), timeout=self.timeout)
        except Exception:
            return []

    def _eval_page_json(self, ws_url: str, expression: str) -> Any:
        from hpc_strategies.hsbox.box_api.devtools import DevToolsSocket

        sock = DevToolsSocket(ws_url, timeout=self.timeout)
        try:
            raw = sock.evaluate(expression, timeout=self.timeout)
            if not raw:
                return None
            return json.loads(raw)
        except Exception:
            return None
        finally:
            sock.close()

    # ------------------------------------------------------------- Hero Stats
    def read_hero_stats(self, arena_mode: ArenaMode) -> dict[str, HsBoxHeroStat]:
        """Read mode-specific Arena hero winrates from HSBox `/client-jipaiqi/arena-heros` DOM."""
        game_type = "GT_UNDERGROUND_ARENA" if arena_mode == "underground" else "GT_ARENA"
        pages = self._list_pages()
        hero_pages = [
            p for p in pages
            if "arena-heros" in str(p.get("url") or "").lower()
            and p.get("webSocketDebuggerUrl")
        ]

        parsed: dict[str, HsBoxHeroStat] = {}
        for page in hero_pages:
            expr = """(() => {
              const stats = Array.isArray(window.ARENA_CARD_CLASS_STATISTICS)
                ? window.ARENA_CARD_CLASS_STATISTICS
                : [];
              const domRows = Array.from(document.querySelectorAll('.environment-flex')).map(el => ({
                hero: (el.querySelector('.environment-flex-left')?.innerText || '').trim(),
                val: (el.querySelector('.environment-rate-value, .environment-stars')?.innerText || '').trim(),
              }));
              const filterText = (document.querySelector('.environment-filter')?.innerText || '').trim();
              return JSON.stringify({stats, domRows, filterText});
            })()"""
            payload = self._eval_page_json(str(page["webSocketDebuggerUrl"]), expr)
            if not isinstance(payload, dict):
                continue
            parsed = self._parse_hero_payload(payload, game_type)
            if parsed:
                self._hero_cache[game_type] = (time.monotonic(), parsed)
                return parsed

        cached = self._hero_cache.get(game_type)
        if cached and (time.monotonic() - cached[0]) <= self.cache_ttl_sec:
            return dict(cached[1])

        # When HSBox closes `/arena-heros` upon entering Hero Pick, fetch the exact same official
        # NetEase HSBox `arena_card_class_statistics.js` dataset so Hero Pick never drops back to HSReplay.
        if self.allow_official_hero_http:
            http_parsed = self._fetch_official_hero_stats(game_type)
            if http_parsed:
                self._hero_cache[game_type] = (time.monotonic(), http_parsed)
                return http_parsed
        return {}

    def _fetch_official_hero_stats(self, game_type: str) -> dict[str, HsBoxHeroStat]:
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(_HSBOX_HERO_STATS_URL, timeout=3.0) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
            m = re.search(r"=\s*(\[.*\])\s*;?\s*$", raw, re.S)
            if not m:
                return {}
            rows = json.loads(m.group(1))
            if not isinstance(rows, list):
                return {}
            # Cache both normal and underground at once so switching modes needs no second fetch
            now = time.monotonic()
            for gt in ("GT_ARENA", "GT_UNDERGROUND_ARENA"):
                parsed = self._parse_hero_payload({"stats": rows, "domRows": [], "filterText": ""}, gt)
                if parsed:
                    self._hero_cache[gt] = (now, parsed)
            cached = self._hero_cache.get(game_type)
            return dict(cached[1]) if cached else {}
        except Exception:
            return {}

    def read_active_offer(self) -> Optional[HsBoxActiveOffer]:
        """Read the exact 3-card Arena offer currently rendered in HSBox `/client-jipaiqi/arena` DOM.

        HSBox's React component renders `.arena-card` elements in Hearthstone's exact left-to-right
        slot order (`window.fRecommend(cardIds, deck, mode)`), embedding `CardID` inside
        `.card-item`'s `backgroundImage` (`cropcard/{CardID}.png`) and exact Chinese name inside
        `.card-item-name`. Using this eliminates OCR card-name jitter completely.
        """
        pages = self._list_pages()
        arena_pages = [
            p for p in pages
            if "/client-jipaiqi/arena" in str(p.get("url") or "").lower()
            and "arena-heros" not in str(p.get("url") or "").lower()
            and p.get("webSocketDebuggerUrl")
        ]
        if not arena_pages:
            return None

        expr = """(() => {
          const loading = (document.body?.innerText || '').trim() === 'loading...';
          const hscards = (window.HSCARDS && typeof window.HSCARDS === 'object') ? window.HSCARDS : null;
          const cards = Array.from(document.querySelectorAll('.arena-card')).map((el, idx) => {
            const rawText = (el.innerText || '').trim();
            const itemEl = el.querySelector('li.card-item, .card-item');
            const bg = itemEl ? (itemEl.style?.backgroundImage || getComputedStyle(itemEl).backgroundImage || '') : '';
            const cidMatch = bg.match(/cropcard\\/([A-Za-z0-9_]+)\\.(?:png|jpg|webp)/i);
            const cardId = cidMatch ? cidMatch[1] : '';
            const nameEl = el.querySelector('.card-item-name');
            const nameZh = nameEl ? (nameEl.innerText || '').trim() : (rawText.split(/\\n/)[0] || '').trim();
            const costEl = el.querySelector('.card-item-wrapper i');
            const costTxt = costEl ? (costEl.innerText || '').trim() : '';
            const scoreEl = el.querySelector('.arena-card-score');
            const scoreText = scoreEl ? (scoreEl.innerText || '').trim() : '';
            const txtEls = Array.from(el.querySelectorAll('.arena-card-txt')).map(p => (p.innerText || '').trim());
            const hs = (hscards && cardId && hscards[cardId]) ? hscards[cardId] : null;
            return {
              idx,
              cardId,
              nameZh: nameZh || (hs ? (hs.CardName || hs.name_cn || '') : ''),
              costTxt,
              rawText,
              scoreText,
              txtEls,
              hsScore: hs ? (hs.score ?? null) : null,
              hsStrength: hs ? (hs.arena_strength ?? null) : null,
              hsRecommend: hs ? (hs.recommend ?? '') : '',
              hsDiscard: hs ? (hs.discard_percentage ?? 0) : 0,
            };
          });
          return JSON.stringify({ url: location.href, loading, cards });
        })()"""

        for attempt in range(2):
            saw_loading = False
            for page in arena_pages:
                payload = self._eval_page_json(str(page["webSocketDebuggerUrl"]), expr)
                if not isinstance(payload, dict):
                    continue
                if payload.get("loading"):
                    saw_loading = True
                    continue
                offer = self._parse_active_offer_payload(payload)
                if offer is not None:
                    return offer
            if saw_loading and attempt == 0:
                time.sleep(0.25)
                continue
            break
        return None

    @staticmethod
    def _parse_active_offer_payload(payload: dict[str, Any]) -> Optional[HsBoxActiveOffer]:
        raw_cards = [c for c in (payload.get("cards") or []) if isinstance(c, dict)]
        if len(raw_cards) != 3:
            return None
        parsed: list[HsBoxCardRec] = []
        any_legend = False
        for item in raw_cards:
            cid = str(item.get("cardId") or "").strip()
            name_zh = str(item.get("nameZh") or "").strip()
            if not cid and not name_zh:
                return None
            raw_txt = str(item.get("rawText") or "")
            score_txt = str(item.get("scoreText") or "")
            is_str_card = "卡牌强度" in raw_txt
            if is_str_card:
                any_legend = True
            strength = _parse_strength_tier(item.get("hsStrength"))
            if is_str_card:
                dom_tier = _parse_strength_tier(score_txt) or _parse_strength_tier(raw_txt)
                if dom_tier:
                    strength = dom_tier
            score = _parse_float(item.get("hsScore"), 0.0)
            if not is_str_card and score_txt:
                dom_sc = _parse_float(score_txt, 0.0)
                if dom_sc > 0:
                    score = dom_sc
            comment = str(item.get("hsRecommend") or "").strip()
            for line in item.get("txtEls") or ():
                if "点评" in str(line):
                    dom_c = str(line).split("点评", 1)[-1].lstrip("：: ").strip()
                    if dom_c and dom_c not in ("-", "暂无"):
                        comment = dom_c
                        break
            cost_val: Optional[int] = None
            cost_txt = str(item.get("costTxt") or "").strip()
            if cost_txt.isdigit():
                cost_val = int(cost_txt)
            parsed.append(
                HsBoxCardRec(
                    card_id=cid or name_zh,
                    name_zh=name_zh or cid,
                    score=score,
                    arena_strength=strength,
                    recommend=comment,
                    discard_percentage=_parse_float(item.get("hsDiscard"), 0.0),
                    cost=cost_val,
                    from_dom_panel=True,
                )
            )
        return HsBoxActiveOffer(
            cards=tuple(parsed),
            is_legendary=any_legend,
            page_url=str(payload.get("url") or ""),
        )

    def read_ai_draft_recommendation(self) -> Optional[HsBoxAiDraftRec]:
        """Read left-side HSBox AI draft recommendation from `/client-jipaiqi/ai-recommend` DOM.

        Parses `打法参考A` -> `选择卡牌` (`choose`) or `舍弃卡牌` (`discard`) along with the exact
        Hearthstone `CardID` embedded in `.recommend-playstyle-action-card`'s `cropcard/{CardID}.png`
        background image and `.recommend-playstyle-action-card-name`.
        """
        pages = self._list_pages()
        ai_pages = [
            p for p in pages
            if "/client-jipaiqi/ai-recommend" in str(p.get("url") or "").lower()
            and p.get("webSocketDebuggerUrl")
        ]
        if not ai_pages:
            return None

        expr = """(() => {
          const actions = Array.from(document.querySelectorAll('.recommend-playstyle-action')).map((el) => {
            const title = (el.querySelector('.recommend-playstyle-action-title')?.innerText || '').trim();
            const desc = (el.querySelector('.arena-recommend-playstyle-action-description, .recommend-playstyle-action-description')?.innerText || '').trim();
            const cards = Array.from(el.querySelectorAll('.recommend-playstyle-action-card')).map((c) => {
              const bg = c.style?.backgroundImage || getComputedStyle(c).backgroundImage || '';
              const m = bg.match(/cropcard\\/([A-Za-z0-9_]+)\\.(?:png|jpg|webp)/i);
              const cardId = m ? m[1] : '';
              const nameZh = (c.querySelector('.recommend-playstyle-action-card-name')?.innerText || c.innerText || '').trim();
              return { cardId, nameZh };
            }).filter(x => x.cardId || x.nameZh);
            return { title, desc, cards };
          });
          return JSON.stringify({ url: location.href, actions });
        })()"""

        for page in ai_pages:
            payload = self._eval_page_json(str(page["webSocketDebuggerUrl"]), expr)
            if not isinstance(payload, dict):
                continue
            parsed = self._parse_ai_draft_payload(payload)
            if parsed is not None:
                return parsed
        return None

    @staticmethod
    def _parse_ai_draft_payload(payload: dict[str, Any]) -> Optional[HsBoxAiDraftRec]:
        actions = [a for a in (payload.get("actions") or []) if isinstance(a, dict)]
        for act in actions:
            desc = str(act.get("desc") or "").strip()
            raw_cards = [c for c in (act.get("cards") or []) if isinstance(c, dict)]
            if not raw_cards:
                continue
            if "舍弃" in desc or "移除" in desc:
                kind = "discard"
            elif "选择" in desc:
                kind = "choose"
            else:
                continue
            cards = tuple(
                (str(c.get("cardId") or "").strip(), str(c.get("nameZh") or "").strip())
                for c in raw_cards
                if str(c.get("cardId") or "").strip() or str(c.get("nameZh") or "").strip()
            )
            if cards:
                return HsBoxAiDraftRec(
                    action=kind,
                    cards=cards,
                    page_url=str(payload.get("url") or ""),
                )
        return None

    @staticmethod
    def _parse_hero_payload(payload: dict[str, Any], game_type: str) -> dict[str, HsBoxHeroStat]:
        stats = payload.get("stats") or []
        mode_rows = [
            row for row in stats
            if isinstance(row, dict) and str(row.get("game_type") or "").upper() == game_type
        ]
        if not mode_rows and stats:
            mode_rows = [row for row in stats if isinstance(row, dict)]

        entries: list[tuple[str, float, float, int, int, str]] = []
        for row in mode_rows:
            hero = str(row.get("hero") or "").strip().upper()
            if not hero:
                continue
            chosen_win = 0.0
            chosen_avg = 0.0
            chosen_games = 0
            chosen_picks = 0
            chosen_win_key = "7d"
            for suffix in ("7d", "3d", "1d", "30d"):
                games = int(_parse_float(row.get(f"game_cnt_{suffix}"), 0.0))
                wins = int(_parse_float(row.get(f"win_cnt_{suffix}"), 0.0))
                picks = int(_parse_float(row.get(f"select_cnt_{suffix}"), 0.0))
                if games > 0:
                    chosen_win = (wins / games) * 100.0
                    chosen_avg = (wins / picks) if picks > 0 else 0.0
                    chosen_games = games
                    chosen_picks = picks
                    chosen_win_key = suffix
                    break
            if chosen_games > 0:
                entries.append((hero, chosen_win, chosen_avg, chosen_games, chosen_picks, chosen_win_key))

        if entries:
            entries.sort(key=lambda item: (item[1], item[2], item[3]), reverse=True)
            out: dict[str, HsBoxHeroStat] = {}
            for rank, (hero, wr, avg_w, games, picks, win_key) in enumerate(entries, start=1):
                out[hero] = HsBoxHeroStat(
                    hero_class=hero,
                    win_rate=wr,
                    avg_wins=avg_w,
                    num_games=games,
                    pick_count=picks,
                    rank=rank,
                    window=win_key,
                )
            return out

        # Secondary fallback: parse visible `.environment-flex` rows ONLY when HSBox is sorted by winrate/avg-wins
        filter_txt = str(payload.get("filterText") or "")
        if "胜率" in filter_txt or "均胜" in filter_txt:
            dom_entries: list[tuple[str, float, float]] = []
            for row in payload.get("domRows") or []:
                hero_zh = str((row or {}).get("hero") or "").strip()
                hero_code = _HERO_ZH_TO_CODE.get(hero_zh, "")
                val_txt = str((row or {}).get("val") or "")
                num = _parse_float(val_txt, 0.0)
                if hero_code and num > 0:
                    if "%" in val_txt:
                        dom_entries.append((hero_code, num, 0.0))
                    elif "场" in val_txt:
                        dom_entries.append((hero_code, 42.0 + num * 3.5, num))
            if dom_entries:
                dom_entries.sort(key=lambda item: (item[1], item[2]), reverse=True)
                return {
                    hero: HsBoxHeroStat(
                        hero_class=hero,
                        win_rate=wr,
                        avg_wins=avg_w,
                        num_games=0,
                        pick_count=0,
                        rank=rank,
                        window="dom",
                    )
                    for rank, (hero, wr, avg_w) in enumerate(dom_entries, start=1)
                }
        return {}

    # ------------------------------------------------------------- Card / Package / Cut Stats
    def read_card_recommendations(
        self,
        candidates: tuple[DraftCandidate, ...],
        *,
        is_cut: bool = False,
    ) -> dict[int, HsBoxCardRec]:
        """Read HSBox Arena card scores/strength/comments/discard% for each candidate slot."""
        if not candidates:
            return {}
        pages = self._list_pages()
        if not pages:
            return {}

        def _page_rank(page: dict[str, Any]) -> int:
            u = str(page.get("url") or "").lower()
            if is_cut:
                if "/client-jipaiqi/fold" in u:
                    return 0
                if "/client-jipaiqi/arena" in u and "arena-heros" not in u:
                    return 1
            else:
                if "/client-jipaiqi/arena" in u and "arena-heros" not in u:
                    return 0
                if "/client-jipaiqi/fold" in u:
                    return 1
            if "/client-jipaiqi/" in u:
                return 2
            return 9

        ordered_pages = [
            p for p in sorted(pages, key=_page_rank)
            if _page_rank(p) < 9 and p.get("webSocketDebuggerUrl")
        ]
        if not ordered_pages:
            return {}

        req_items = [
            {
                "slot": int(c.slot),
                "card_id": str(c.card_id or ""),
                "name_zh": str(c.name_zh or ""),
            }
            for c in candidates
        ]
        req_json = json.dumps(req_items, ensure_ascii=False)
        expr = f"""(() => {{
          const req = {req_json};
          const norm = s => String(s || '').replace(/[\\s·•・\\-_—,:：!！?？'"‘’“”()（）【】\\[\\]。，、]/g, '').toLowerCase();
          const domCards = Array.from(document.querySelectorAll('.arena-card')).map((el, idx) => {{
            const rawText = (el.innerText || '').trim();
            const itemEl = el.querySelector('li.card-item, .card-item');
            const bg = itemEl ? (itemEl.style?.backgroundImage || getComputedStyle(itemEl).backgroundImage || '') : '';
            const cidMatch = bg.match(/cropcard\\/([A-Za-z0-9_]+)\\.(?:png|jpg|webp)/i);
            const cardId = cidMatch ? cidMatch[1] : '';
            const scoreEl = el.querySelector('.arena-card-score');
            const scoreText = scoreEl ? (scoreEl.innerText || '').trim() : '';
            const txtEls = Array.from(el.querySelectorAll('.arena-card-txt')).map(p => (p.innerText || '').trim());
            const nameEl = el.querySelector('.card-item-name, .card-name, .name, .card-title');
            const title = nameEl ? (nameEl.innerText || '').trim() : (rawText.split(/\\n/)[0] || '').trim();
            return {{ idx, cardId, title, rawText, scoreText, txtEls }};
          }});
          const foldCards = Array.from(document.querySelectorAll('.fold-content > div, .fold-view .card-item, .fold-view [class*="card"]')).map((el, idx) => ({{
            idx,
            rawText: (el.innerText || '').trim(),
          }})).filter(x => x.rawText && x.rawText.length <= 80).slice(0, 20);

          const hscards = (window.HSCARDS && typeof window.HSCARDS === 'object') ? window.HSCARDS : null;
          let byName = null;
          const lookup = (cid, nameZh) => {{
            if (!hscards) return null;
            if (cid && hscards[cid]) return hscards[cid];
            const up = String(cid || '').toUpperCase();
            if (up && hscards[up]) return hscards[up];
            const target = norm(nameZh);
            if (!target) return null;
            if (!byName) {{
              byName = Object.create(null);
              for (const k of Object.keys(hscards)) {{
                const entry = hscards[k];
                if (!entry || typeof entry !== 'object') continue;
                const n = norm(entry.CardName || entry.name_cn || entry.name);
                if (!n) continue;
                const prev = byName[n];
                const curScore = parseFloat(entry.score || 0) || 0;
                const prevScore = prev ? (parseFloat(prev.score || 0) || 0) : -1;
                const curHasStr = Boolean(entry.arena_strength);
                const prevHasStr = Boolean(prev && prev.arena_strength);
                const curDisc = parseFloat(entry.discard_percentage || 0) || 0;
                const prevDisc = prev ? (parseFloat(prev.discard_percentage || 0) || 0) : -1;
                if (!prev || (curHasStr && !prevHasStr) || (curScore > prevScore) || (curScore === prevScore && curDisc > prevDisc)) {{
                  byName[n] = entry;
                }}
              }}
            }}
            return byName[target] || null;
          }};

          const hsMatches = req.map(item => {{
            const e = lookup(item.card_id, item.name_zh);
            if (!e) return {{ slot: item.slot, found: false }};
            return {{
              slot: item.slot,
              found: true,
              card_id: e.CardID || item.card_id,
              name_zh: e.CardName || e.name_cn || item.name_zh,
              score: e.score ?? null,
              arena_strength: e.arena_strength ?? null,
              recommend: e.recommend ?? '',
              discard_percentage: e.discard_percentage ?? 0,
            }};
          }});
          return JSON.stringify({{
            url: location.href,
            loading: (document.body?.innerText || '').trim() === 'loading...',
            domCards,
            foldCards,
            hsMatches,
          }});
        }})()"""

        for attempt in range(2):
            best_result: dict[int, HsBoxCardRec] = {}
            saw_loading = False
            for page in ordered_pages:
                payload = self._eval_page_json(str(page["webSocketDebuggerUrl"]), expr)
                if not isinstance(payload, dict):
                    continue
                if payload.get("loading"):
                    saw_loading = True
                    continue
                recs = self._parse_card_payload(candidates, payload)
                if len(recs) > len(best_result) or (
                    len(recs) == len(best_result)
                    and any(r.from_dom_panel for r in recs.values())
                    and not any(r.from_dom_panel for r in best_result.values())
                ):
                    best_result = recs
                if len(best_result) >= len(candidates) and any(r.from_dom_panel for r in best_result.values()):
                    return best_result
            if best_result:
                return best_result
            if saw_loading and attempt == 0:
                time.sleep(0.25)
                continue
            break
        return {}

    @staticmethod
    def _parse_card_payload(
        candidates: tuple[DraftCandidate, ...],
        payload: dict[str, Any],
    ) -> dict[int, HsBoxCardRec]:
        by_slot: dict[int, HsBoxCardRec] = {}
        hs_by_slot: dict[int, dict[str, Any]] = {}
        for item in payload.get("hsMatches") or []:
            if isinstance(item, dict) and item.get("found"):
                hs_by_slot[int(item["slot"])] = item

        dom_cards = [d for d in (payload.get("domCards") or []) if isinstance(d, dict)]
        fold_cards = [d for d in (payload.get("foldCards") or []) if isinstance(d, dict)]

        def _match_dom_card(cand: DraftCandidate, pos_index: int) -> Optional[dict[str, Any]]:
            cid_up = str(cand.card_id or "").strip().upper()
            if cid_up:
                for dc in dom_cards:
                    if str(dc.get("cardId") or "").strip().upper() == cid_up:
                        return dc
            target_n = _norm_name(cand.name_zh)
            if target_n:
                for dc in dom_cards:
                    raw_n = _norm_name(dc.get("rawText"))
                    title_n = _norm_name(dc.get("title"))
                    if target_n == title_n or (len(target_n) >= 2 and target_n in raw_n):
                        return dc
            # Only fall back to positional index when HSBox rendered the exact same count of cards
            # and at least 2 of 3 candidates match cleanly (prevents stale DOM cards from wrong pick).
            if len(dom_cards) == len(candidates) and len(dom_cards) == 3 and 0 <= pos_index < len(dom_cards):
                matched_names = sum(
                    1
                    for c in candidates
                    if (
                        str(c.card_id or "").strip().upper()
                        and any(str(d.get("cardId") or "").strip().upper() == str(c.card_id or "").strip().upper() for d in dom_cards)
                    )
                    or (
                        _norm_name(c.name_zh)
                        and _norm_name(c.name_zh) in _norm_name(" ".join(d.get("rawText", "") for d in dom_cards))
                    )
                )
                if matched_names >= 2:
                    return dom_cards[pos_index]
            return None

        for idx, cand in enumerate(candidates):
            hs = hs_by_slot.get(cand.slot) or {}
            dc = _match_dom_card(cand, idx)

            # Never mix a wrong-card `hs` lookup with a positional DOM card of a DIFFERENT card!
            dom_name_mismatch = False
            if dc is not None:
                dc_cid = str(dc.get("cardId") or "").strip().upper()
                dc_title = _norm_name(dc.get("title"))
                cand_cid = str(cand.card_id or "").strip().upper()
                cand_title = _norm_name(cand.name_zh)
                if dc_cid and cand_cid and dc_cid != cand_cid:
                    dom_name_mismatch = True
                elif dc_title and cand_title and dc_title != cand_title and cand_title not in dc_title and dc_title not in cand_title:
                    dom_name_mismatch = True

            score = 0.0 if dom_name_mismatch else _parse_float(hs.get("score"), 0.0)
            strength = "" if dom_name_mismatch else _parse_strength_tier(hs.get("arena_strength"))
            comment = "" if dom_name_mismatch else str(hs.get("recommend") or "").strip()
            discard_pct = 0.0 if dom_name_mismatch else _parse_float(hs.get("discard_percentage"), 0.0)
            from_dom = False

            if dc is not None:
                from_dom = True
                score_txt = str(dc.get("scoreText") or "")
                raw_txt = str(dc.get("rawText") or "")
                if "卡牌强度" in raw_txt:
                    dom_tier = _parse_strength_tier(score_txt) or _parse_strength_tier(raw_txt)
                    if dom_tier:
                        strength = dom_tier
                elif score_txt:
                    dom_score = _parse_float(score_txt, 0.0)
                    if dom_score > 0:
                        score = dom_score
                for line in dc.get("txtEls") or ():
                    if "点评" in str(line):
                        dom_c = str(line).split("点评", 1)[-1].lstrip("：: ").strip()
                        if dom_c and dom_c not in ("-", "暂无"):
                            comment = dom_c
                            break

            # Parse fold-view discard percentage (e.g. "24.8%") if present
            target_n = _norm_name(cand.name_zh)
            if target_n and fold_cards:
                for fc in fold_cards:
                    rt = str(fc.get("rawText") or "")
                    if len(target_n) >= 2 and target_n in _norm_name(rt):
                        m_pct = re.search(r"(\d+(?:\.\d+)?)\s*%", rt)
                        if m_pct:
                            discard_pct = max(discard_pct, float(m_pct.group(1)) / 100.0)
                            from_dom = True
                            break

            if from_dom or score > 0 or strength or discard_pct > 0:
                by_slot[cand.slot] = HsBoxCardRec(
                    card_id=str(hs.get("card_id") or cand.card_id),
                    name_zh=str(cand.name_zh or hs.get("name_zh") or cand.card_id),
                    score=score,
                    arena_strength=strength,
                    recommend=comment,
                    discard_percentage=discard_pct,
                    from_dom_panel=from_dom,
                )
        return by_slot


class HsBoxArenaDraftStrategy(ArenaDraftProvider):
    """Arena draft strategy powered by live NetEase HSBox DOM recommendations (port 9222)."""

    provider_id = "hsbox_dom"

    def __init__(
        self,
        *,
        dom_client: Optional[HsBoxArenaDomClient] = None,
        fallback: Optional[PublicArenaDraftStrategy] = None,
        cards_by_id: Optional[dict[str, dict[str, Any]]] = None,
    ) -> None:
        self.dom_client = dom_client or HsBoxArenaDomClient()
        self.fallback = fallback or PublicArenaDraftStrategy(cards_by_id=cards_by_id, allow_network=False)

    def _fallback_eval_map(self, obs: DraftObservation) -> dict[int, DraftCandidateEval]:
        try:
            fb = self.fallback.decide_draft(obs)
            return {ev.slot: ev for ev in fb.evaluations}
        except Exception:
            return {}

    def _attach_source_scores(
        self,
        obs: DraftObservation,
        decision: DraftDecision,
    ) -> DraftDecision:
        """Populate per-source display scores on HSBox decisions (+ cached Firestone/HSR references)."""
        if decision.provider_id != self.provider_id or not decision.evaluations:
            return decision
        fb_map = self._fallback_eval_map(obs)
        enriched: list[DraftCandidateEval] = []
        for ev in decision.evaluations:
            if ev.source_scores:
                enriched.append(ev)
                continue
            entries: list[dict[str, Any]] = [
                {
                    "key": "hsbox",
                    "label": "网易盒子",
                    "short_label": "盒子",
                    "score": round(float(ev.total_score), 1),
                    "win_rate": round(float(ev.drawn_win_rate), 1) if ev.drawn_win_rate is not None else None,
                    "impact": None,
                    "high_win_pick_rate": None,
                    "num_games": int(ev.num_games),
                    "weight": 1.0,
                    "active": True,
                    "metric": ev.win_rate_metric if ev.drawn_win_rate is not None else "pick_rate",
                }
            ]
            fb_ev = fb_map.get(ev.slot)
            if fb_ev is not None:
                for ref in fb_ev.source_scores:
                    entries.append({**ref, "active": False, "weight": 0.0})
            enriched.append(replace(ev, source_scores=tuple(entries)))
        return replace(decision, evaluations=tuple(enriched))

    def decide_draft(self, observation: DraftObservation) -> DraftDecision:
        if not observation.candidates:
            return DraftDecision(
                phase=observation.phase,
                chosen_slot=0,
                reason="无可选候选",
                provider_id=self.provider_id,
            )
        if observation.phase == "HERO_PICK":
            res = self._decide_hero(observation)
        elif observation.phase == "REDRAFT_CUT":
            res = self._decide_redraft_cut(observation)
        else:
            res = self._decide_card_or_package(observation)
        return self._attach_source_scores(observation, res)

    # ------------------------------------------------------------- Hero Pick
    def _decide_hero(self, obs: DraftObservation) -> DraftDecision:
        hero_stats = self.dom_client.read_hero_stats(obs.arena_mode)
        if not hero_stats:
            return self.fallback.decide_draft(obs)

        fb_map = self._fallback_eval_map(obs)
        mode_zh = "地下竞技场" if obs.arena_mode == "underground" else "普通竞技场"
        evals: list[DraftCandidateEval] = []
        matched = 0

        for cand in obs.candidates:
            cls = str(cand.hero_class or cand.card_id or "").strip().upper()
            name_zh = cand.name_zh or CLASS_ZH_LABELS.get(cls, cls)
            st = hero_stats.get(cls)
            if st is not None:
                matched += 1
                notes = [f"盒子DOM胜率 {st.win_rate:.1f}%"]
                if st.avg_wins > 0:
                    notes.append(f"均胜 {st.avg_wins:.2f} 场")
                if st.rank > 0:
                    notes.append(f"第 {st.rank} 名")
                reason = (
                    f"网易盒子 DOM · {mode_zh}职业胜率 {st.win_rate:.1f}%"
                    + (f"（均胜 {st.avg_wins:.2f} 场，第 {st.rank} 名）" if st.avg_wins > 0 else f"（第 {st.rank} 名）")
                )
                evals.append(
                    DraftCandidateEval(
                        slot=cand.slot,
                        card_id=cls,
                        name_zh=name_zh,
                        total_score=st.win_rate,
                        base_score=st.win_rate,
                        drawn_win_rate=st.win_rate,
                        deck_win_rate=st.win_rate,
                        num_games=st.num_games,
                        from_public_stats=True,
                        fit_notes=tuple(notes),
                        class_rank=st.rank,
                        reason=reason,
                    )
                )
            elif cand.slot in fb_map:
                fb_ev = fb_map[cand.slot]
                evals.append(
                    DraftCandidateEval(
                        slot=cand.slot,
                        card_id=fb_ev.card_id,
                        name_zh=name_zh,
                        total_score=fb_ev.total_score,
                        base_score=fb_ev.base_score,
                        drawn_win_rate=fb_ev.drawn_win_rate,
                        deck_win_rate=fb_ev.deck_win_rate,
                        num_games=fb_ev.num_games,
                        from_public_stats=fb_ev.from_public_stats,
                        fit_notes=("盒子暂无该职业数据，兜底评估",),
                        class_rank=fb_ev.class_rank,
                        reason=f"兜底评估 · {fb_ev.reason}",
                    )
                )
            else:
                evals.append(
                    DraftCandidateEval(
                        slot=cand.slot,
                        card_id=cls,
                        name_zh=name_zh,
                        total_score=45.0,
                        base_score=45.0,
                        from_public_stats=False,
                        fit_notes=("默认估值",),
                        reason="未命中盒子职业胜率",
                    )
                )

        if matched == 0:
            return self.fallback.decide_draft(obs)

        evals.sort(key=lambda e: (e.total_score, e.num_games), reverse=True)
        best = evals[0]
        ordered = tuple(sorted(evals, key=lambda e: e.slot))
        return DraftDecision(
            phase=obs.phase,
            chosen_slot=best.slot,
            chosen_card_id=best.card_id,
            chosen_name_zh=best.name_zh,
            score=best.total_score,
            reason=best.reason,
            evaluations=ordered,
            provider_id=self.provider_id,
        )

    @staticmethod
    def _match_ai_rec_slots(
        candidates: tuple[DraftCandidate, ...],
        ai_rec: Optional[HsBoxAiDraftRec],
        expected_action: str,
    ) -> list[int]:
        """Match left-panel AI recommendation cards against current candidates (filters out stale picks)."""
        if ai_rec is None or ai_rec.action != expected_action or not ai_rec.cards:
            return []
        matched: list[int] = []
        for ai_cid, ai_name in ai_rec.cards:
            cid_up = ai_cid.upper()
            name_n = _norm_name(ai_name)
            for cand in candidates:
                if cand.slot in matched:
                    continue
                if cid_up and str(cand.card_id or "").strip().upper() == cid_up:
                    matched.append(cand.slot)
                    break
                cand_n = _norm_name(cand.name_zh)
                if name_n and cand_n and (name_n == cand_n or (len(name_n) >= 2 and (name_n in cand_n or cand_n in name_n))):
                    matched.append(cand.slot)
                    break
        return matched

    # ------------------------------------------------------------- Card / Legendary Pick
    def _decide_card_or_package(self, obs: DraftObservation) -> DraftDecision:
        raw_pick_rates = (obs.metadata or {}).get("hsbox_pick_rates") or {}
        pick_rates: dict[int, float] = {}
        if isinstance(raw_pick_rates, dict):
            for k, v in raw_pick_rates.items():
                try:
                    pick_rates[int(k)] = float(v)
                except (TypeError, ValueError):
                    continue

        recs = self.dom_client.read_card_recommendations(obs.candidates, is_cut=False)
        ai_rec = self.dom_client.read_ai_draft_recommendation()
        ai_slots = self._match_ai_rec_slots(obs.candidates, ai_rec, "choose")
        ai_slot: Optional[int] = ai_slots[0] if ai_slots else None

        # Priority 1 (Dual-verification): On-screen HSBox `选择率` + Left-panel AI `打法参考A · 选择卡牌`.
        # - Both agree -> dual-confirmed ("网易盒子双重确认")!
        # - Pick rates close (<= 8% gap) -> left-panel AI breaks the tie!
        # - Pick rates missing/unreadable -> left-panel AI acts as pure CDP DOM second insurance!
        if len(pick_rates) >= 2:
            top_pr_slot = max(
                obs.candidates,
                key=lambda c: (
                    pick_rates.get(c.slot, -1.0),
                    1 if c.slot == ai_slot else 0,
                    recs[c.slot].score if c.slot in recs else 0.0,
                ),
            ).slot
            top_pr_val = pick_rates.get(top_pr_slot, -1.0)
            chosen_slot = top_pr_slot
            dual_confirmed = ai_slot == top_pr_slot
            ai_tiebreak = False
            if ai_slot is not None and ai_slot != top_pr_slot:
                ai_pr_val = pick_rates.get(ai_slot, -1.0)
                if ai_pr_val >= 0.0 and (top_pr_val - ai_pr_val) <= 8.0:
                    chosen_slot = ai_slot
                    ai_tiebreak = True

            ai_cand_name = ""
            if ai_slot is not None:
                ac = next((c for c in obs.candidates if c.slot == ai_slot), None)
                ai_cand_name = ac.name_zh if ac is not None else ""

            evals_pr: list[DraftCandidateEval] = []
            any_hl_pr = False
            for cand in obs.candidates:
                rec = recs.get(cand.slot)
                pr = pick_rates.get(cand.slot)
                eff_cid = cand.card_id or (rec.card_id if rec else "")
                name_zh = cand.name_zh or (rec.name_zh if rec else "") or cand.card_id
                notes: list[str] = []
                hl_pen, hl_note = self.fallback.compute_highlander_penalty(
                    eff_cid, obs.drafted_card_ids, arena_mode=obs.arena_mode
                )
                if hl_note:
                    any_hl_pr = True
                    notes.append(hl_note)
                if cand.slot == ai_slot:
                    notes.append("左侧AI打法推荐")
                if pr is not None:
                    notes.append(f"盒子选择率 {pr:.2f}%")
                else:
                    notes.append("盒子选择率未显示")
                if rec is not None and rec.arena_strength:
                    notes.append(f"强度 {rec.arena_strength}")
                if rec is not None and rec.score > 0:
                    notes.append(f"主播评分 {int(round(rec.score))}分")
                comment = _short_comment(rec.recommend) if rec is not None else ""
                if comment:
                    notes.append(comment)
                score_val = pr if pr is not None else 0.0
                if cand.slot == chosen_slot and dual_confirmed and pr is not None:
                    reason = (
                        f"网易盒子双重确认 · 左侧AI推荐 + 选择率 {pr:.2f}% 最高"
                        + (f" · {comment}" if comment else "")
                    )
                elif cand.slot == chosen_slot and ai_tiebreak and pr is not None:
                    reason = (
                        f"网易盒子双保险 · 选择率接近({pr:.2f}% vs {top_pr_val:.2f}%)，采纳左侧AI推荐"
                        + (f" · {comment}" if comment else "")
                    )
                elif pr is not None:
                    ai_note = f"（左侧AI参考：{ai_cand_name}）" if (ai_cand_name and cand.slot != ai_slot) else ""
                    reason = (
                        f"网易盒子 · 选择率 {pr:.2f}%{ai_note}"
                        + (f"（强度 {rec.arena_strength}）" if (rec is not None and rec.arena_strength) else "")
                        + (f" · {comment}" if comment else "")
                    )
                else:
                    reason = "网易盒子选择率未显示"
                if hl_note:
                    reason = f"{hl_note} · {reason}"
                evals_pr.append(
                    DraftCandidateEval(
                        slot=cand.slot,
                        card_id=eff_cid,
                        name_zh=name_zh,
                        total_score=max(0.0, score_val + hl_pen),
                        base_score=max(0.0, score_val),
                        synergy_delta=round(hl_pen, 2),
                        from_public_stats=(pr is not None or cand.slot == ai_slot),
                        package_card_ids=cand.package_card_ids,
                        package_names_zh=cand.package_names_zh,
                        fit_notes=tuple(notes),
                        reason=reason,
                    )
                )
            best = (
                max(evals_pr, key=lambda e: (e.total_score, e.base_score, -e.slot))
                if any_hl_pr
                else next((e for e in evals_pr if e.slot == chosen_slot), evals_pr[0])
            )
            ordered = tuple(sorted(evals_pr, key=lambda e: e.slot))
            return DraftDecision(
                phase=obs.phase,
                chosen_slot=best.slot,
                chosen_card_id=best.card_id,
                chosen_name_zh=best.name_zh,
                score=best.total_score,
                reason=best.reason,
                evaluations=ordered,
                provider_id=self.provider_id,
            )

        # Priority 2 (Second insurance when pick-rate plaques are absent/unreadable):
        # Use left-panel HSBox AI `打法参考A · 选择卡牌` directly from pure CDP DOM!
        if ai_slot is not None:
            evals_ai: list[DraftCandidateEval] = []
            any_hl_ai = False
            for cand in obs.candidates:
                rec = recs.get(cand.slot)
                eff_cid = cand.card_id or (rec.card_id if rec else "")
                name_zh = cand.name_zh or (rec.name_zh if rec else "") or cand.card_id
                is_ai = cand.slot == ai_slot
                hl_pen, hl_note = self.fallback.compute_highlander_penalty(
                    eff_cid, obs.drafted_card_ids, arena_mode=obs.arena_mode
                )
                if hl_note:
                    any_hl_ai = True
                base = rec.score if (rec is not None and rec.score > 0) else (88.0 if (is_ai and hl_pen >= 0.0) else 50.0)
                if hl_pen < 0.0:
                    total = max(1.0, base + hl_pen)
                else:
                    total = max(base, 96.0) if is_ai else min(base, 90.0)
                notes = ([hl_note] if hl_note else []) + (["左侧AI打法推荐"] if is_ai else [])
                if rec is not None and rec.arena_strength:
                    notes.append(f"强度 {rec.arena_strength}")
                if rec is not None and rec.score > 0:
                    notes.append(f"主播评分 {int(round(rec.score))}分")
                comment = _short_comment(rec.recommend) if rec is not None else ""
                if comment:
                    notes.append(comment)
                reason = (
                    "网易盒子左侧 AI 推荐（打法参考A · 选择卡牌）" + (f" · {comment}" if comment else "")
                    if is_ai
                    else (f"网易盒子 DOM · 主播评分 {int(round(rec.score))}分" if (rec is not None and rec.score > 0) else "候选项")
                )
                if hl_note:
                    reason = f"{hl_note} · {reason}"
                evals_ai.append(
                    DraftCandidateEval(
                        slot=cand.slot,
                        card_id=eff_cid,
                        name_zh=name_zh,
                        total_score=total,
                        base_score=base,
                        synergy_delta=round(hl_pen, 2),
                        from_public_stats=True,
                        package_card_ids=cand.package_card_ids,
                        package_names_zh=cand.package_names_zh,
                        fit_notes=tuple(notes),
                        reason=reason,
                    )
                )
            best = (
                max(evals_ai, key=lambda e: (e.total_score, e.base_score, -e.slot))
                if any_hl_ai
                else next((e for e in evals_ai if e.slot == ai_slot), evals_ai[0])
            )
            ordered = tuple(sorted(evals_ai, key=lambda e: e.slot))
            return DraftDecision(
                phase=obs.phase,
                chosen_slot=best.slot,
                chosen_card_id=best.card_id,
                chosen_name_zh=best.name_zh,
                score=best.total_score,
                reason=best.reason,
                evaluations=ordered,
                provider_id=self.provider_id,
            )

        if not recs:
            return self.fallback.decide_draft(obs)

        is_legend = obs.phase == "LEGENDARY_PACKAGE_PICK"
        any_tier_present = is_legend and any(
            (recs.get(c.slot) is not None and bool(recs[c.slot].arena_strength))
            for c in obs.candidates
        )
        fb_map = self._fallback_eval_map(obs)
        evals: list[DraftCandidateEval] = []
        matched = 0

        for cand in obs.candidates:
            rec = recs.get(cand.slot)
            fb_ev = fb_map.get(cand.slot)
            name_zh = cand.name_zh or (rec.name_zh if rec else "") or cand.card_id

            if rec is not None and (rec.score > 0 or rec.arena_strength):
                matched += 1
                notes: list[str] = []
                if is_legend and rec.arena_strength:
                    tier_base = _STRENGTH_TIER_SCORES.get(rec.arena_strength, 60.0)
                    tie = ((rec.score - 50.0) * 0.08) if rec.score > 0 else 0.0
                    base_score = tier_base + tie
                    total_score = base_score
                    notes.append(f"盒子强度 {rec.arena_strength}")
                    if rec.score > 0:
                        notes.append(f"主播评分 {int(round(rec.score))}分")
                    summary = f"网易盒子 DOM · 传说强度 {rec.arena_strength}" + (
                        f"（主播评分 {int(round(rec.score))}分）" if rec.score > 0 else ""
                    )
                elif rec.score > 0:
                    # In LEGENDARY_PACKAGE_PICK when other slots have official T1-T4 tiers, cap an untiered
                    # score below T1 (<= 90) so a missing-tier card cannot accidentally outrank a T1 package.
                    base_score = min(rec.score, 90.0) if any_tier_present else rec.score
                    # Mild curve tie-break ONLY (capped at +-1.5pt) so HSBox score differences always win.
                    raw_curve = fb_ev.curve_delta if fb_ev is not None else 0.0
                    curve_delta = max(-1.5, min(1.5, raw_curve * 0.25))
                    total_score = base_score + curve_delta
                    notes.append(f"盒子主播评分 {int(round(rec.score))}分")
                    summary = f"网易盒子 DOM · 主播评分 {int(round(rec.score))}分"
                else:
                    tier_base = _STRENGTH_TIER_SCORES.get(rec.arena_strength, 65.0)
                    base_score = tier_base
                    total_score = tier_base
                    notes.append(f"盒子强度 {rec.arena_strength}")
                    summary = f"网易盒子 DOM · 卡牌强度 {rec.arena_strength}"

                comment = _short_comment(rec.recommend)
                if comment:
                    notes.append(comment)
                    summary = f"{summary} · {comment}"

                eff_cid = cand.card_id or rec.card_id
                hl_pen, hl_note = (
                    (0.0, None)
                    if is_legend
                    else self.fallback.compute_highlander_penalty(
                        eff_cid, obs.drafted_card_ids, arena_mode=obs.arena_mode
                    )
                )
                curve_part = round(total_score - base_score, 2)
                if hl_note:
                    notes.insert(0, hl_note)
                    summary = f"{hl_note} · {summary}"
                    total_score = max(1.0, total_score + hl_pen)

                evals.append(
                    DraftCandidateEval(
                        slot=cand.slot,
                        card_id=eff_cid,
                        name_zh=name_zh,
                        total_score=total_score,
                        base_score=base_score,
                        curve_delta=curve_part,
                        synergy_delta=round(hl_pen, 2),
                        drawn_win_rate=fb_ev.drawn_win_rate if fb_ev else None,
                        deck_win_rate=fb_ev.deck_win_rate if fb_ev else None,
                        num_games=fb_ev.num_games if fb_ev else 0,
                        from_public_stats=True,
                        package_card_ids=cand.package_card_ids,
                        package_names_zh=cand.package_names_zh,
                        fit_notes=tuple(notes),
                        reason=summary,
                    )
                )
            elif fb_ev is not None:
                evals.append(
                    DraftCandidateEval(
                        slot=cand.slot,
                        card_id=fb_ev.card_id,
                        name_zh=name_zh,
                        total_score=fb_ev.total_score,
                        base_score=fb_ev.base_score,
                        curve_delta=fb_ev.curve_delta,
                        synergy_delta=fb_ev.synergy_delta,
                        drawn_win_rate=fb_ev.drawn_win_rate,
                        deck_win_rate=fb_ev.deck_win_rate,
                        num_games=fb_ev.num_games,
                        from_public_stats=fb_ev.from_public_stats,
                        package_card_ids=cand.package_card_ids,
                        package_names_zh=cand.package_names_zh,
                        fit_notes=("盒子暂无评分，本地兜底",),
                        reason=f"盒子暂无评分，本地兜底 · {fb_ev.reason}",
                    )
                )
            else:
                evals.append(
                    DraftCandidateEval(
                        slot=cand.slot,
                        card_id=cand.card_id,
                        name_zh=name_zh,
                        total_score=48.0,
                        base_score=48.0,
                        from_public_stats=False,
                        package_card_ids=cand.package_card_ids,
                        package_names_zh=cand.package_names_zh,
                        fit_notes=("盒子暂无评分",),
                        reason="盒子暂无评分",
                    )
                )

        if matched == 0:
            return self.fallback.decide_draft(obs)

        evals.sort(key=lambda e: (e.total_score, e.base_score), reverse=True)
        best = evals[0]
        ordered = tuple(sorted(evals, key=lambda e: e.slot))
        return DraftDecision(
            phase=obs.phase,
            chosen_slot=best.slot,
            chosen_card_id=best.card_id,
            chosen_name_zh=best.name_zh,
            score=best.total_score,
            reason=best.reason,
            evaluations=ordered,
            provider_id=self.provider_id,
        )

    # ------------------------------------------------------------- Redraft Cut (35 cut 5)
    def _decide_redraft_cut(self, obs: DraftObservation) -> DraftDecision:
        recs = self.dom_client.read_card_recommendations(obs.candidates, is_cut=True)
        ai_rec = self.dom_client.read_ai_draft_recommendation()
        ai_cut_slots = set(self._match_ai_rec_slots(obs.candidates, ai_rec, "discard"))
        if not recs and not ai_cut_slots:
            return self.fallback.decide_draft(obs)

        fb_map = self._fallback_eval_map(obs)
        evals: list[DraftCandidateEval] = []
        matched = 0
        scored_for_cut: list[tuple[int, float, float, DraftCandidateEval]] = []

        for cand in obs.candidates:
            rec = recs.get(cand.slot)
            fb_ev = fb_map.get(cand.slot)
            name_zh = cand.name_zh or (rec.name_zh if rec else "") or cand.card_id
            is_ai_cut = cand.slot in ai_cut_slots
            if is_ai_cut or (rec is not None and (rec.discard_percentage > 0 or rec.score > 0)):
                matched += 1
                disc_pct = (rec.discard_percentage * 100.0) if rec is not None else 0.0
                keep_score = rec.score if (rec is not None and rec.score > 0) else max(10.0, 100.0 - disc_pct)
                notes = []
                if is_ai_cut:
                    notes.append("左侧AI舍弃推荐")
                if disc_pct > 0:
                    notes.append(f"盒子弃牌率 {disc_pct:.1f}%")
                if rec is not None and rec.score > 0:
                    notes.append(f"主播评分 {int(round(rec.score))}分")
                reason = "网易盒子 DOM 弃牌推荐 · " + " · ".join(notes)
                ev = DraftCandidateEval(
                    slot=cand.slot,
                    card_id=cand.card_id or (rec.card_id if rec is not None else ""),
                    name_zh=name_zh,
                    total_score=keep_score,
                    base_score=keep_score,
                    from_public_stats=True,
                    fit_notes=tuple(notes),
                    reason=reason,
                )
                # Left-panel AI `舍弃卡牌` cuts FIRST; then highest discard_percentage; ties cut lower score FIRST
                scored_for_cut.append((1 if is_ai_cut else 0, disc_pct, -keep_score, ev))
                evals.append(ev)
            elif fb_ev is not None:
                scored_for_cut.append((0, 0.0, -fb_ev.total_score, fb_ev))
                evals.append(fb_ev)
            else:
                ev = DraftCandidateEval(
                    slot=cand.slot,
                    card_id=cand.card_id,
                    name_zh=name_zh,
                    total_score=50.0,
                    base_score=50.0,
                    from_public_stats=False,
                    reason="默认估值",
                )
                scored_for_cut.append((0, 0.0, -50.0, ev))
                evals.append(ev)

        if matched == 0:
            return self.fallback.decide_draft(obs)

        scored_for_cut.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        worst = scored_for_cut[0][3]
        cut_count = max(1, int(obs.redraft_cuts_remaining or 1))
        cut_ids = tuple(item[3].card_id for item in scored_for_cut[:cut_count])
        ordered = tuple(sorted(evals, key=lambda e: e.slot))
        return DraftDecision(
            phase=obs.phase,
            chosen_slot=worst.slot,
            chosen_card_id=worst.card_id,
            chosen_name_zh=worst.name_zh,
            score=worst.total_score,
            reason=f"优先移除：{worst.reason}",
            evaluations=ordered,
            cut_card_ids=cut_ids,
            provider_id=self.provider_id,
        )
