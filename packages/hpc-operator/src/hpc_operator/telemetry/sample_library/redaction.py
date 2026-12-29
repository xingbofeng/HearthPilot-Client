# -*- coding: utf-8 -*-
"""Strict PII redaction for match trajectory samples, batch exports, and AI review prompts.

Guarantees zero leakage of:
- BattleTags (`Name#12345`)
- Configured user ID (`ui_config.json["name"]`, both full BattleTag and bare nickname)
- Power.log `PlayerName=...` and observed `my_name` / `oppo_name` / `box_context.my_btag`
- OS user home paths (`/Users/<name>`, `/home/<name>`, `C:\\Users\\<name>`) & project paths
- Custom private deck titles (replaced with `<职业>-自定义套牌` while preserving public archetype names)
- Secret tokens, API keys, cookies, webhooks, and non-loopback IPv4 addresses
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from hpc_operator.core.adapters.diag.redact import Redactor, assert_redacted_clean
from hpc_operator.paths import resolve_project_root, resolve_runtime_dir

_CACHE_LOCK = threading.Lock()
_PUBLIC_DECK_NAMES_CACHE: Optional[frozenset[str]] = None
_CFG_NAME_CACHE: tuple[float, str] = (0.0, "")
_CFG_NAME_TTL_SEC = 15.0

_PLACEHOLDER_NAMES = frozenset({
    "",
    "yourname#1234",
    "changethis#54321",
    "unknown",
    "unknown human player",
    "the innkeeper",
    "旅店老板",
})

_SAFE_GAME_TERMS = frozenset({
    "战士", "法师", "牧师", "术士", "猎人", "潜行者", "德鲁伊", "萨满", "萨满祭司",
    "圣骑士", "恶魔猎手", "死亡骑士", "死骑", "中立", "标准", "狂野", "竞技场",
    "player", "opponent", "hero", "hearthpilot", "hsbox", "炉石盒子",
})

_DIRECT_PII_DICT_KEYS = frozenset({
    "my_btag",
    "oppo_btag",
    "btag",
    "battletag",
    "my_name",
    "oppo_name",
    "player_name",
    "account_name",
})


def _load_configured_user_name() -> str:
    global _CFG_NAME_CACHE
    now = time.monotonic()
    cached_ts, cached_val = _CFG_NAME_CACHE
    if cached_ts > 0.0 and (now - cached_ts) < _CFG_NAME_TTL_SEC:
        return cached_val
    val = ""
    try:
        from hpc_operator.perception import config as cfg_mod

        cfg = cfg_mod.load_config() or {}
        val = str(cfg.get("name") or "").strip()
    except Exception:
        val = ""
    _CFG_NAME_CACHE = (now, val)
    return val


def _load_public_deck_names() -> frozenset[str]:
    global _PUBLIC_DECK_NAMES_CACHE
    with _CACHE_LOCK:
        if _PUBLIC_DECK_NAMES_CACHE is not None:
            return _PUBLIC_DECK_NAMES_CACHE
        names: set[str] = {
            "炉石盒子 AI",
            "炉石盒子",
            "hsbox",
            "HearthPilot",
            "通用节奏",
            "内置规则",
            "Power.log 离线回放",
            "离线回放",
        }
        loaded_ok = True
        loaded_builtin_decks = False
        try:
            import json as _json
            from hpc_sim_pilot.paths import resolve_workspace_roots

            _, _, pilot_root = resolve_workspace_roots()
            exp_dir = pilot_root / "exp"
            decks_file = exp_dir / "standard-decks-v3722.json"
            if not decks_file.is_file() and exp_dir.is_dir():
                cands = sorted(exp_dir.glob("standard-decks*.json"), reverse=True)
                if cands:
                    decks_file = cands[0]
            if decks_file.is_file():
                raw_decks = _json.loads(decks_file.read_text(encoding="utf-8"))
                if isinstance(raw_decks, dict) and raw_decks:
                    for key in raw_decks.keys():
                        n = str(key or "").strip()
                        if n:
                            names.add(n)
                            names.add(f"HearthPilot · {n}")
                    loaded_builtin_decks = True
        except Exception:
            loaded_builtin_decks = False

        if not loaded_builtin_decks:
            try:
                from hpc_sim_pilot.deck_utils import list_builtin_decks

                for item in list_builtin_decks():
                    n = str(item.get("name") or "").strip()
                    if n:
                        names.add(n)
                        names.add(f"HearthPilot · {n}")
            except Exception:
                loaded_ok = False
        try:
            from hpc_strategies.rules import list_builtin_rule_strategies

            for _, label in list_builtin_rule_strategies().items():
                if label:
                    names.add(str(label).strip())
                    names.add(f"内置规则 · {str(label).strip()}")
        except Exception:
            loaded_ok = False
        frozen = frozenset(names)
        if loaded_ok:
            _PUBLIC_DECK_NAMES_CACHE = frozen
        return frozen


class SampleRedactor:
    """Deterministic redactor tailored for sample archives and batch exports."""

    def __init__(
        self,
        *,
        session_salt: str = "hpc-sample",
        extra_player_names: Optional[Iterable[str]] = None,
        extra_paths: Optional[dict[str, str]] = None,
        public_deck_names: Optional[Iterable[str]] = None,
    ) -> None:
        self.session_salt = str(session_salt or "hpc-sample")
        paths_map: dict[str, str] = {}
        try:
            paths_map["<PROJECT_ROOT>"] = str(resolve_project_root())
        except Exception:
            pass
        try:
            paths_map["<RUNTIME_ROOT>"] = str(resolve_runtime_dir())
        except Exception:
            pass
        try:
            home = str(Path.home())
            if home and len(home) >= 3:
                paths_map["<HOME>"] = home
        except Exception:
            pass
        if extra_paths:
            for placeholder, p in extra_paths.items():
                if p:
                    paths_map[placeholder] = str(p)

        self._base = Redactor(session_salt=self.session_salt, extra_paths=paths_map)
        self._public_decks = set(_load_public_deck_names())
        if public_deck_names:
            self._public_decks.update(str(x).strip() for x in public_deck_names if str(x).strip())

        raw_names: list[str] = []
        cfg_name = _load_configured_user_name()
        if cfg_name:
            raw_names.append(cfg_name)
        if extra_player_names:
            for item in extra_player_names:
                if item:
                    raw_names.append(str(item).strip())

        literal_patterns: list[tuple[re.Pattern[str], str]] = []
        seen_literals: set[str] = set()
        for raw in raw_names:
            cleaned = raw.strip()
            if not cleaned or cleaned.lower() in _PLACEHOLDER_NAMES:
                continue
            candidates = [cleaned]
            if "#" in cleaned:
                bare = cleaned.split("#", 1)[0].strip()
                if len(bare) >= 2 and bare.lower() not in _PLACEHOLDER_NAMES and bare.lower() not in _SAFE_GAME_TERMS:
                    candidates.append(bare)
            for cand in candidates:
                low = cand.lower()
                if len(cand) < 2 or low in seen_literals or low in _SAFE_GAME_TERMS:
                    continue
                seen_literals.add(low)
                tag = f"PLAYER_{self._short_hash(cand)}"
                literal_patterns.append((re.compile(re.escape(cand), re.IGNORECASE), tag))

        # Sort longer literals first so full `Name#1234` matches before bare `Name`
        literal_patterns.sort(key=lambda pair: len(pair[0].pattern), reverse=True)
        self._literal_patterns = literal_patterns

    def _short_hash(self, value: str) -> str:
        raw = f"{self.session_salt}:{value}".encode("utf-8", errors="ignore")
        return hashlib.sha1(raw).hexdigest()[:6]

    def redact_text(self, text: str) -> tuple[str, int]:
        """Scrub all PII from `text`, returning `(redacted_text, total_redaction_hits)`."""
        if not text:
            return "", 0
        out = str(text)
        hits = 0
        for pat, repl in self._literal_patterns:
            out, n = pat.subn(repl, out)
            hits += n
        out, counts = self._base.redact_text(out)
        hits += sum(counts.values())
        return out, hits

    def redact_deck_title(self, deck_name: str, hero_class_zh: str = "") -> tuple[str, int]:
        """Preserve public archetype names; anonymize private custom deck titles."""
        raw = str(deck_name or "").strip()
        if not raw:
            return "", 0
        if raw in self._public_decks:
            return raw, 0
        # Also allow prefixed labels like `HearthPilot · <public>` / `推断 · <public>`
        prefix = ""
        body = raw
        for cand_prefix in ("HearthPilot · ", "内置规则 · ", "推断 · ", "离线回放 + "):
            if raw.startswith(cand_prefix):
                prefix = cand_prefix
                body = raw[len(cand_prefix):].strip()
                break
        if body in self._public_decks or body.startswith(("rule:", "ext:", "http:")):
            return raw, 0
        if re.fullmatch(r"炉石盒子\s*\([^)]{1,24}\)", raw):
            return raw, 0
        # Generic auto-generated labels like `德鲁伊套牌` / `德鲁伊-自定义套牌` are already anonymous
        if re.fullmatch(r"[\u4e00-\u9fff]{2,5}(?:-?(?:套牌|自定义|自定义套牌|卡组))", body):
            return raw, 0
        cls_prefix = str(hero_class_zh or "").strip() or "标准"
        anon = f"{prefix}{cls_prefix}-自定义套牌"
        return anon, 1

    def redact_strategy_label(self, label: str, hero_class_zh: str = "") -> tuple[str, int]:
        """Redact private deck names and PII embedded in `strategy_label`."""
        raw = str(label or "").strip()
        if not raw:
            return "", 0
        # First check known safe system/channel prefixes
        if raw in self._public_decks or re.fullmatch(r"炉石盒子\s*\([^)]{1,24}\)", raw):
            return self.redact_text(raw)
        if raw.startswith(("HearthPilot · ", "内置规则 · ", "推断 · ")):
            anon, n1 = self.redact_deck_title(raw, hero_class_zh)
            cleaned, n2 = self.redact_text(anon)
            return cleaned, n1 + n2
        if raw.startswith(("rule:", "ext:", "http:", "power_log_replay", "离线回放")):
            return self.redact_text(raw)
        # Arbitrary custom label (e.g. from deck_name or custom SDK label)
        anon, n1 = self.redact_deck_title(raw, hero_class_zh)
        cleaned, n2 = self.redact_text(anon)
        return cleaned, n1 + n2

    def redact_value(self, obj: Any, *, key_name: str = "") -> tuple[Any, int]:
        """Recursively redact any JSON-like value and return `(redacted_obj, hit_count)`."""
        hits = 0
        low_key = key_name.lower()
        if low_key in _DIRECT_PII_DICT_KEYS:
            if obj in (None, "", False):
                return obj, 0
            return f"PLAYER_{self._short_hash(str(obj))}", 1

        if isinstance(obj, dict):
            out_dict: dict[str, Any] = {}
            hero_cls_zh = str(obj.get("my_class_zh") or obj.get("hero_class_zh") or "")
            for k, v in obj.items():
                sk = str(k)
                if sk in ("my_deck_name", "deck_name", "custom_deck_name"):
                    clean_title, n = self.redact_deck_title(str(v or ""), hero_cls_zh)
                    clean_title, n2 = self.redact_text(clean_title)
                    out_dict[sk] = clean_title
                    hits += n + n2
                elif sk == "strategy_label":
                    clean_lbl, n = self.redact_strategy_label(str(v or ""), hero_cls_zh)
                    out_dict[sk] = clean_lbl
                    hits += n
                elif sk == "strategy_key" and isinstance(v, str) and v.startswith("hearthpilot:"):
                    suffix = v.split(":", 1)[1].strip()
                    if suffix and suffix not in self._public_decks and suffix not in ("default", "auto"):
                        anon_suf, n = self.redact_deck_title(suffix, hero_cls_zh)
                        out_dict[sk] = f"hearthpilot:{anon_suf}"
                        hits += n
                    else:
                        rv, n = self.redact_text(v)
                        out_dict[sk] = rv
                        hits += n
                else:
                    rv, n = self.redact_value(v, key_name=sk)
                    out_dict[sk] = rv
                    hits += n
            return out_dict, hits

        if isinstance(obj, (list, tuple)):
            out_list = []
            for item in obj:
                rv, n = self.redact_value(item, key_name="")
                out_list.append(rv)
                hits += n
            return out_list, hits

        if isinstance(obj, str):
            return self.redact_text(obj)

        if isinstance(obj, (int, float, bool)) or obj is None:
            return obj, 0

        # Non-primitive fallback: convert to string and redact so serialization never fails
        return self.redact_text(str(obj))


def verify_text_redacted(text: str, forbidden_literals: Optional[Iterable[str]] = None) -> list[str]:
    """Return list of remaining PII leak indicators (empty list = clean)."""
    issues = list(assert_redacted_clean(text))
    if re.search(r"/(?:Users|home)/[^/\s\"']+", text):
        issues.append("posix_home_path")
    if forbidden_literals:
        low = text.lower()
        for lit in forbidden_literals:
            s = str(lit or "").strip()
            if len(s) >= 2 and s.lower() not in _PLACEHOLDER_NAMES and s.lower() in low:
                issues.append(f"forbidden_literal:{s}")
    return issues
