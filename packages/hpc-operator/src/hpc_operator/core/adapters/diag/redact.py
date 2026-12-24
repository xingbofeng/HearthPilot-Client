# -*- coding: utf-8 -*-
"""Privacy redaction for text logs, config dicts, Power.log snippets, and screenshots."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any, Optional

_BATTLETAG_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff-]{1,15})#(\d{4,6})\b"
)
_WIN_HOME_RE = re.compile(r"(?i)[A-Z]:\\{1,2}Users\\{1,2}[^\\/\s\"']+(?:\\{1,2})?")
_WIN_HOME_FWD_RE = re.compile(r"(?i)[A-Z]:/Users/[^/\s\"']+/?")
_POSIX_HOME_RE = re.compile(r"/(?:home|Users)/[^/\s\"']+/?")
_PLAYER_NAME_RE = re.compile(r"(PlayerName=)([^\r\n]+)")
_SECRET_TOKEN_RE = re.compile(
    r"\b(?:ghp_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{12,}|sk-[A-Za-z0-9]{16,})\b"
)
_SECRET_KV_RE = re.compile(
    r'(?i)(["\']?(?:token|secret|password|passwd|api_key|apikey|cookie|webhook|dsn|authorization)["\']?\s*[:=]\s*["\']?)([^"\'\s,}\]]+)'
)
_IPV4_RE = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")

_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:token|secret|password|passwd|api_key|apikey|cookie|pat|webhook|dsn|auth)"
)


class Redactor:
    """Deterministic per-session redactor for feedback bundles and remote issue reports."""

    def __init__(
        self,
        *,
        session_salt: str = "",
        extra_paths: Optional[dict[str, str]] = None,
    ) -> None:
        self.session_salt = str(session_salt or "default")
        self._extra_paths: list[tuple[str, str]] = []
        if extra_paths:
            items = [
                (str(placeholder), str(path).rstrip("\\/"))
                for placeholder, path in extra_paths.items()
                if path and len(str(path).strip()) >= 3
            ]
            items.sort(key=lambda pair: len(pair[1]), reverse=True)
            self._extra_paths = items

    def _short_hash(self, value: str) -> str:
        raw = f"{self.session_salt}:{value}".encode("utf-8", errors="ignore")
        return hashlib.sha1(raw).hexdigest()[:4]

    def redact_text(self, text: str) -> tuple[str, dict[str, int]]:
        """Redact sensitive data from ``text`` and return ``(cleaned_text, hit_counts)``."""
        out = str(text or "")
        counts: dict[str, int] = {}

        def _bump(key: str, n: int = 1) -> None:
            if n > 0:
                counts[key] = counts.get(key, 0) + n

        # 1. Explicit install/workspace paths first (longest match)
        for placeholder, raw_path in self._extra_paths:
            seen_variants: set[str] = set()
            for variant in (
                raw_path,
                raw_path.replace("\\", "/"),
                raw_path.replace("\\", "\\\\"),
            ):
                if not variant or variant in seen_variants:
                    continue
                seen_variants.add(variant)
                pattern = re.compile(re.escape(variant), re.IGNORECASE)
                out, n = pattern.subn(placeholder, out)
                _bump("path", n)

        # 2. OS home paths
        def _sub_win_home(m: re.Match) -> str:
            tok = m.group(0)
            if tok.endswith("\\\\"):
                return "<HOME>\\\\"
            if tok.endswith("\\"):
                return "<HOME>\\"
            return "<HOME>"

        out, n = _WIN_HOME_RE.subn(_sub_win_home, out)
        _bump("home_path", n)
        out, n = _WIN_HOME_FWD_RE.subn(
            lambda m: "<HOME>/" if m.group(0).endswith("/") else "<HOME>", out
        )
        _bump("home_path", n)
        out, n = _POSIX_HOME_RE.subn(
            lambda m: "<HOME>/" if m.group(0).endswith("/") else "<HOME>", out
        )
        _bump("home_path", n)

        # 3. BattleTags (preserve deterministic per-session suffix)
        def _sub_battletag(m: re.Match) -> str:
            return f"user#{self._short_hash(m.group(0))}"

        out, n = _BATTLETAG_RE.subn(_sub_battletag, out)
        _bump("battletag", n)

        # 4. Power.log PlayerName=
        def _sub_player(m: re.Match) -> str:
            val = m.group(2).strip()
            if val.startswith("PLAYER_"):
                return m.group(0)
            return f"{m.group(1)}PLAYER_{self._short_hash(val)}"

        out, n = _PLAYER_NAME_RE.subn(_sub_player, out)
        _bump("player_name", n)

        # 5. Tokens and secret key/value pairs
        out, n = _SECRET_TOKEN_RE.subn("***", out)
        _bump("secret", n)
        out, n = _SECRET_KV_RE.subn(r"\1***", out)
        _bump("secret", n)

        # 6. Non-loopback IPv4
        def _sub_ip(m: re.Match) -> str:
            octets = [int(m.group(i)) for i in range(1, 5)]
            if any(o > 255 for o in octets):
                return m.group(0)
            if octets[0] in (127, 0):
                return m.group(0)
            _bump("ipv4", 1)
            return "<IP>"

        out = _IPV4_RE.sub(_sub_ip, out)

        return out, counts

    def redact_config(
        self,
        cfg: dict[str, Any],
        defaults: Optional[dict[str, Any]] = None,
    ) -> tuple[dict[str, Any], dict[str, int]]:
        """Redact secrets & paths in a config dict; optionally keep only non-default overrides."""
        total_counts: dict[str, int] = {}

        def _merge_counts(c: dict[str, int]) -> None:
            for k, v in c.items():
                total_counts[k] = total_counts.get(k, 0) + v

        def _walk(obj: Any, key_name: str = "") -> Any:
            if key_name and _SENSITIVE_KEY_RE.search(key_name):
                if obj not in (None, "", False):
                    _merge_counts({"secret": 1})
                    return "***"
                return obj
            if isinstance(obj, dict):
                return {k: _walk(v, str(k)) for k, v in obj.items()}
            if isinstance(obj, list):
                return [_walk(v, "") for v in obj]
            if isinstance(obj, str):
                cleaned, hits = self.redact_text(obj)
                _merge_counts(hits)
                return cleaned
            return obj

        source = dict(cfg or {})
        if isinstance(defaults, dict):
            filtered: dict[str, Any] = {}
            for k, v in source.items():
                if k not in defaults or defaults[k] != v or k in ("feedback", "box_dom", "ocr"):
                    filtered[k] = v
            source = filtered

        return _walk(source), total_counts


def assert_redacted_clean(text: str) -> list[str]:
    """Verify no obvious BattleTags, OS home paths, or tokens remain in ``text``."""
    hits: list[str] = []
    for m in _BATTLETAG_RE.finditer(text):
        if not m.group(1).startswith("user"):
            hits.append(f"battletag:{m.group(0)}")
    if _WIN_HOME_RE.search(text) or _WIN_HOME_FWD_RE.search(text):
        hits.append("windows_home_path")
    if _SECRET_TOKEN_RE.search(text):
        hits.append("secret_token")
    return hits


def redact_screenshot_file(src_path: Path, dst_path: Optional[Path] = None) -> bool:
    """Blur Hearthstone opponent & player nameplate regions in a screenshot if PIL is available."""
    try:
        from PIL import Image, ImageFilter
    except Exception:
        return False
    try:
        src = Path(src_path)
        if not src.is_file():
            return False
        dst = Path(dst_path) if dst_path is not None else src
        with Image.open(src) as img:
            w, h = img.size
            if w < 100 or h < 100:
                return False
            out = img.copy()
            boxes = (
                (0, 0, int(w * 0.22), int(h * 0.11)),          # opponent nameplate
                (0, int(h * 0.87), int(w * 0.22), h),          # player nameplate
            )
            for box in boxes:
                region = out.crop(box).filter(ImageFilter.GaussianBlur(radius=14))
                out.paste(region, box)
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".tmp")
            fmt = "JPEG" if dst.suffix.lower() in (".jpg", ".jpeg") else "PNG"
            out.save(tmp, format=fmt)
            os.replace(tmp, dst)
        return True
    except Exception:
        return False
