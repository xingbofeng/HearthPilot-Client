"""Unified macOS platform adapter for HSLegendArriver.

Consolidates all proven macOS/Unity solutions from `learnerLj-AutoHS`:
- Quartz `CGWindowListCopyWindowInfo` window discovery (OnScreenOnly -> OptionAll fallback)
- Centered 16:9 letterbox client geometry so DisplayMapping works on 16:10 MacBook Retina & multi-display
- AppKit `NSRunningApplication.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)`
- Front-to-back WindowServer z-order occlusion guard
- Native CoreGraphics `QuartzMouseBackend` emitting `kCGEventLeftMouseDragged` for Unity drags
- `mss` Retina 2x normalized screen capture
- Native Apple `Vision.framework` OCR (`zh-Hans` + `en-US`) replacing PaddleOCR
- Zero-root `CGEventSourceKeyState` global hotkey polling (`Cmd+.`, `Cmd+Shift+P`)
- Non-prompting `CGPreflightScreenCaptureAccess` / `CGPreflightPostEventAccess` checks
"""

from __future__ import annotations

import plistlib
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import cv2
import numpy as np

HEARTHSTONE_WINDOW_KEYWORDS = ("hearthstone", "炉石传说", "爐石戰記")
BATTLENET_WINDOW_KEYWORDS = ("battle.net", "战网", "暴雪战网")
SELF_APP_EXCLUSIONS = ("hearthpilot-client",)

# Carbon virtual keycodes
MAC_VK_Q = 0x0C
MAC_VK_P = 0x23
MAC_VK_PERIOD = 0x2F
MAC_VK_ESCAPE = 0x35
MAC_VK_LCMD = 0x37
MAC_VK_RCMD = 0x36
MAC_VK_LSHIFT = 0x38
MAC_VK_RSHIFT = 0x3C
MAC_VK_LCTRL = 0x3B
MAC_VK_RCTRL = 0x3E


@dataclass(frozen=True)
class MacWindowInfo:
    window_id: int
    pid: int
    left: float
    top: float
    width: float
    height: float
    title: str
    owner: str


def is_macos() -> bool:
    return sys.platform == "darwin"


def check_permissions() -> dict[str, bool]:
    """Non-prompting TCC permission status (`screen` + `input`)."""
    if not is_macos():
        return {"screen": True, "input": True}
    import Quartz  # type: ignore[import-not-found]

    return {
        "screen": bool(Quartz.CGPreflightScreenCaptureAccess()),
        "input": bool(Quartz.CGPreflightPostEventAccess()),
    }


def _estimate_titlebar_height(left: float, top: float, width: float, height: float) -> float:
    """0 in fullscreen/borderless (including 16:10 MacBook notch), ~28pt when windowed."""
    expected_16_9 = width * (9.0 / 16.0)
    extra = height - expected_16_9
    if 20.0 <= extra <= 36.0 and top > 0:
        return round(extra)
    if top <= 40.0 and left == 0.0:
        return 0.0
    if abs(extra) <= 4.0:
        return 0.0
    return 0.0 if extra < 20.0 else 28.0


def _find_window(keywords: tuple[str, ...], *, min_w: float = 640.0, min_h: float = 480.0) -> Optional[MacWindowInfo]:
    if not is_macos():
        return None
    import Quartz  # type: ignore[import-not-found]

    option_sets = (
        (True, Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements),
        (False, Quartz.kCGWindowListOptionAll | Quartz.kCGWindowListExcludeDesktopElements),
    )
    for require_onscreen, opts in option_sets:
        raw_list = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
        candidates: list[MacWindowInfo] = []
        for info in raw_list:
            if int(info.get("kCGWindowLayer", -1)) != 0:
                continue
            if require_onscreen and info.get("kCGWindowIsOnscreen") is False:
                continue
            if float(info.get("kCGWindowAlpha", 1.0)) <= 0.0:
                continue
            owner = str(info.get("kCGWindowOwnerName") or "")
            title = str(info.get("kCGWindowName") or "")
            owner_low = owner.strip().lower()
            title_low = title.strip().lower()
            if any(ex in owner_low or ex in title_low for ex in SELF_APP_EXCLUSIONS):
                continue
            if not any(owner_low == kw or owner_low == f"{kw}.app" for kw in keywords):
                continue
            b = info.get("kCGWindowBounds") or {}
            w, h = float(b.get("Width", 0.0)), float(b.get("Height", 0.0))
            if w < min_w or h < min_h:
                continue
            candidates.append(
                MacWindowInfo(
                    window_id=int(info.get("kCGWindowNumber", 0)),
                    pid=int(info.get("kCGWindowOwnerPID", 0)),
                    left=float(b.get("X", 0.0)),
                    top=float(b.get("Y", 0.0)),
                    width=w,
                    height=h,
                    title=title,
                    owner=owner,
                )
            )
        if candidates:
            return max(candidates, key=lambda c: (c.title.lower() == "hearthstone", c.width * c.height))
    return None


_WIN_BY_ID_CACHE: dict[int, tuple[float, Optional[MacWindowInfo]]] = {}


def find_window_by_id(window_id: int) -> Optional[MacWindowInfo]:
    if not is_macos() or not window_id:
        return None
    wid = int(window_id)
    now = time.monotonic()
    hit = _WIN_BY_ID_CACHE.get(wid)
    if hit is not None and (now - hit[0]) < 0.25:
        return hit[1]
    import Quartz  # type: ignore[import-not-found]

    raw_list = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionIncludingWindow, wid
    ) or []
    for info in raw_list:
        b = info.get("kCGWindowBounds") or {}
        w, h = float(b.get("Width", 0.0)), float(b.get("Height", 0.0))
        if w <= 0 or h <= 0:
            continue
        res = MacWindowInfo(
            window_id=int(info.get("kCGWindowNumber", wid)),
            pid=int(info.get("kCGWindowOwnerPID", 0)),
            left=float(b.get("X", 0.0)),
            top=float(b.get("Y", 0.0)),
            width=w,
            height=h,
            title=str(info.get("kCGWindowName") or ""),
            owner=str(info.get("kCGWindowOwnerName") or ""),
        )
        _WIN_BY_ID_CACHE[wid] = (now, res)
        return res
    _WIN_BY_ID_CACHE[wid] = (now, None)
    return None


_CACHED_HS_WIN_ID: int = 0
_CACHED_HS_WIN_TS: float = 0.0
_AX_APP_CACHE: dict[int, Any] = {}


def find_hearthstone_window() -> Optional[MacWindowInfo]:
    global _CACHED_HS_WIN_ID, _CACHED_HS_WIN_TS
    now = time.monotonic()
    if _CACHED_HS_WIN_ID > 0 and (now - _CACHED_HS_WIN_TS) < 1.5:
        cached = find_window_by_id(_CACHED_HS_WIN_ID)
        if cached is not None and cached.width >= 640.0 and cached.height >= 480.0:
            return cached
        _CACHED_HS_WIN_ID = 0
    win = _find_window(HEARTHSTONE_WINDOW_KEYWORDS, min_w=640.0, min_h=480.0)
    if win is not None:
        _CACHED_HS_WIN_ID = int(win.window_id)
        _CACHED_HS_WIN_TS = now
    return win


def find_battlenet_window() -> Optional[MacWindowInfo]:
    return _find_window(BATTLENET_WINDOW_KEYWORDS, min_w=400.0, min_h=300.0)


def get_hs_window_id() -> int:
    win = find_hearthstone_window()
    return win.window_id if win is not None else 0


def get_battlenet_window_id() -> int:
    win = find_battlenet_window()
    return win.window_id if win is not None else 0


_UNITY_HEARTHSTONE_PLIST = (
    Path.home() / "Library" / "Preferences" / "unity.Blizzard Entertainment.Hearthstone.plist"
)
_UNITY_PLIST_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
# Cache key: (window_id, left, top, client_w, client_h) -> (monotonic_ts, ttl, insets)
_LETTERBOX_INSET_CACHE: dict[
    tuple[int, int, int, int, int], tuple[float, float, tuple[float, float, float, float]]
] = {}


def clear_letterbox_cache() -> None:
    """Clear cached macOS active-viewport letterbox measurements (for tests/resets)."""
    _LETTERBOX_INSET_CACHE.clear()
    _UNITY_PLIST_CACHE.clear()


def _detect_letterbox_insets_from_image(
    image_bgr: Optional[np.ndarray],
    *,
    client_w: float,
    client_h: float,
) -> Optional[tuple[float, float, float, float]]:
    """Measure symmetric pure-black Metal/Unity letterbox/pillarbox bars in logical points.

    Returns `(left_inset, top_inset, right_inset, bottom_inset)` or `None` if the frame
    is blank / mid-fade / too dark to trust.
    """
    if image_bgr is None or image_bgr.size == 0 or image_bgr.ndim < 3:
        return None
    h, w = image_bgr.shape[:2]
    if h < 32 or w < 32 or client_w <= 0 or client_h <= 0:
        return None

    row_max = image_bgr.max(axis=(1, 2))
    if int(row_max.max()) < 24:
        return None
    col_max = image_bgr.max(axis=(0, 2))

    nonblack_y = np.where(row_max > 10)[0]
    nonblack_x = np.where(col_max > 10)[0]
    if nonblack_y.size == 0 or nonblack_x.size == 0:
        return None

    top_px = int(nonblack_y[0])
    bot_px = int(h - 1 - nonblack_y[-1])
    left_px = int(nonblack_x[0])
    right_px = int(w - 1 - nonblack_x[-1])

    if (h - top_px - bot_px) < h * 0.50 or (w - left_px - right_px) < w * 0.50:
        return None

    v_tol = max(4, int(round(h * 0.015)))
    if top_px >= 4 and bot_px >= 4 and abs(top_px - bot_px) <= v_tol:
        v_bar = ((top_px + bot_px) * 0.5) * (float(client_h) / float(h))
        top_inset = bot_inset = v_bar
    else:
        top_inset = bot_inset = 0.0

    h_tol = max(4, int(round(w * 0.015)))
    if left_px >= 4 and right_px >= 4 and abs(left_px - right_px) <= h_tol:
        h_bar = ((left_px + right_px) * 0.5) * (float(client_w) / float(w))
        left_inset = right_inset = h_bar
    else:
        left_inset = right_inset = 0.0

    return (left_inset, top_inset, right_inset, bot_inset)


def _estimate_unity_fullscreen_insets(
    client_w: float,
    client_h: float,
    *,
    plist_path: Optional[Path] = None,
) -> Optional[tuple[float, float, float, float]]:
    """Fallback letterbox estimate from Unity's macOS fullscreen resolution preference plist."""
    if client_w <= 0 or client_h <= 0:
        return None
    path = plist_path or _UNITY_HEARTHSTONE_PLIST
    try:
        st = path.stat()
    except OSError:
        return None
    sig = (int(st.st_mtime_ns), int(st.st_size))
    cache_key = str(path)
    cached = _UNITY_PLIST_CACHE.get(cache_key)
    if cached is not None and cached[0] == sig:
        pl = cached[1]
    else:
        try:
            with path.open("rb") as fh:
                loaded = plistlib.load(fh)
            pl = loaded if isinstance(loaded, dict) else {}
        except Exception:
            return None
        _UNITY_PLIST_CACHE[cache_key] = (sig, pl)

    fs_mode = pl.get("Screenmanager Fullscreen mode")
    if fs_mode not in (0, 1):
        return None
    try:
        res_w = float(pl.get("Screenmanager Resolution Width") or 0.0)
        res_h = float(pl.get("Screenmanager Resolution Height") or 0.0)
    except (TypeError, ValueError):
        return None
    if res_w < 320.0 or res_h < 240.0:
        return None

    res_aspect = res_w / res_h
    win_aspect = float(client_w) / float(client_h)
    if abs(res_aspect - win_aspect) <= 0.015:
        return (0.0, 0.0, 0.0, 0.0)
    if res_aspect > win_aspect:
        active_h = float(client_w) / res_aspect
        v_bar = max(0.0, (float(client_h) - active_h) * 0.5)
        return (0.0, v_bar, 0.0, v_bar)
    active_w = float(client_h) * res_aspect
    h_bar = max(0.0, (float(client_w) - active_w) * 0.5)
    return (h_bar, 0.0, h_bar, 0.0)


def _resolve_active_viewport_insets(
    win: MacWindowInfo,
    tb: float,
    client_w: float,
    client_h: float,
) -> tuple[float, float, float, float]:
    """Resolve symmetric black-bar insets inside the macOS window client area."""
    if tb > 0.0:
        return (0.0, 0.0, 0.0, 0.0)
    key = (
        int(win.window_id),
        int(round(win.left)),
        int(round(win.top)),
        int(round(client_w)),
        int(round(client_h)),
    )
    now = time.monotonic()
    cached = _LETTERBOX_INSET_CACHE.get(key)
    if cached is not None and (now - cached[0]) < cached[1]:
        return cached[2]

    insets: Optional[tuple[float, float, float, float]] = None
    ttl = 1.5
    if is_macos() and win.window_id > 0:
        img = _capture_cg_window_rect_bgr(
            win.window_id,
            int(round(win.left)),
            int(round(win.top + tb)),
            int(round(client_w)),
            int(round(client_h)),
        )
        if img is not None:
            insets = _detect_letterbox_insets_from_image(img, client_w=client_w, client_h=client_h)
            if insets is not None:
                ttl = 5.0
            elif cached is not None:
                # Momentary black fade/loading screen: keep last confirmed geometry.
                _LETTERBOX_INSET_CACHE[key] = (now, 1.0, cached[2])
                return cached[2]

    if insets is None:
        est = _estimate_unity_fullscreen_insets(client_w, client_h)
        if est is not None:
            insets = est
            ttl = 2.0
        else:
            insets = (0.0, 0.0, 0.0, 0.0)

    _LETTERBOX_INSET_CACHE[key] = (now, ttl, insets)
    return insets


def get_letterbox_client_geometry(window_id: int) -> Optional[tuple[tuple[int, int, int, int], tuple[int, int]]]:
    """Return `((0, 0, board_w, board_h), (origin_x, origin_y))` in logical screen points.

    First trims any symmetric pure-black Metal/Unity letterbox or pillarbox bars inside the
    fullscreen window (e.g. a 16:9 `3024x1718` render target centered inside a 16:10 `1512x949`
    MacBook Pro window leaves ~45pt black bars at top and bottom). Then applies Unity
    Hearthstone's height-fit scaling (`rate = min(active_h / 1080.0, active_w / 1440.0)`) on the
    active viewport so both letterboxed 16:9 AND native 16:10 / 4:3 / 21:9 map accurately.
    """
    win = find_window_by_id(window_id) or find_hearthstone_window()
    if win is None:
        return None
    tb = _estimate_titlebar_height(win.left, win.top, win.width, win.height)
    client_w = max(1.0, win.width)
    client_h = max(1.0, win.height - tb)
    inset_l, inset_t, inset_r, inset_b = _resolve_active_viewport_insets(win, tb, client_w, client_h)
    active_l = win.left + inset_l
    active_t = win.top + tb + inset_t
    active_w = max(1.0, client_w - inset_l - inset_r)
    active_h = max(1.0, client_h - inset_t - inset_b)
    rate = min(active_h / 1080.0, active_w / 1440.0)
    board_w = max(1, int(round(1920.0 * rate)))
    board_h = max(1, int(round(1080.0 * rate)))
    origin_x = int(round(active_l + (active_w - board_w) * 0.5))
    origin_y = int(round(active_t + (active_h - board_h) * 0.5))
    return (0, 0, board_w, board_h), (origin_x, origin_y)


def desktop_bounds_macos() -> tuple[int, int, int, int]:
    """Union of all active macOS display bounds in Quartz logical points."""
    if not is_macos():
        return (0, 0, 1920, 1080)
    import Quartz  # type: ignore[import-not-found]

    try:
        err, displays, count = Quartz.CGGetActiveDisplayList(16, None, None)
        if err == 0 and count:
            xs1, ys1, xs2, ys2 = [], [], [], []
            for did in displays[:count]:
                r = Quartz.CGDisplayBounds(did)
                xs1.append(int(round(r.origin.x)))
                ys1.append(int(round(r.origin.y)))
                xs2.append(int(round(r.origin.x + r.size.width)))
                ys2.append(int(round(r.origin.y + r.size.height)))
            return (min(xs1), min(ys1), max(xs2), max(ys2))
    except Exception:
        pass
    r = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    return (
        int(round(r.origin.x)),
        int(round(r.origin.y)),
        int(round(r.origin.x + r.size.width)),
        int(round(r.origin.y + r.size.height)),
    )


def get_window_process_name(window_id: int) -> str:
    win = find_window_by_id(window_id)
    return win.owner if win is not None else ""


def _ax_application_element(pid: int):
    el = _AX_APP_CACHE.get(int(pid))
    if el is not None:
        return el
    import ApplicationServices as AS  # type: ignore[import-not-found]

    el = AS.AXUIElementCreateApplication(int(pid))
    if el is not None:
        _AX_APP_CACHE[int(pid)] = el
    return el


_FRONTMOST_CACHE: dict[int, tuple[float, bool]] = {}


def is_window_frontmost(window_id: int) -> bool:
    """Thread-safe live frontmost check via Accessibility IPC (no NSRunLoop dependency)."""
    if not is_macos() or not window_id:
        return False
    wid = int(window_id)
    now = time.monotonic()
    cached_fm = _FRONTMOST_CACHE.get(wid)
    if cached_fm is not None and (now - cached_fm[0]) < 0.12:
        return cached_fm[1]
    win = find_window_by_id(wid) or find_hearthstone_window()
    if win is None or win.pid <= 0:
        return False
    try:
        import ApplicationServices as AS  # type: ignore[import-not-found]

        ax_app = _ax_application_element(win.pid)
        if ax_app is not None:
            err, val = AS.AXUIElementCopyAttributeValue(ax_app, "AXFrontmost", None)
            if err == 0:
                res = bool(val)
                _FRONTMOST_CACHE[wid] = (now, res)
                return res
    except Exception:
        pass
    try:
        import Quartz  # type: ignore[import-not-found]

        raw_list = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID,
        ) or []
        for info in raw_list:
            if int(info.get("kCGWindowLayer", -1)) != 0:
                continue
            if float(info.get("kCGWindowAlpha", 1.0)) <= 0.01:
                continue
            b = info.get("kCGWindowBounds") or {}
            if float(b.get("Width", 0.0)) < 100.0 or float(b.get("Height", 0.0)) < 100.0:
                continue
            return int(info.get("kCGWindowOwnerPID", 0)) == int(win.pid)
    except Exception:
        pass
    return False


_OVERLAY_VIS_CACHE: dict[int, tuple[float, bool]] = {}


def is_window_visible_for_overlay(window_id: int) -> bool:
    """Return True when Hearthstone is frontmost OR visible on the active Space while our host app is frontmost."""
    if not is_macos() or not window_id:
        return False
    if is_window_frontmost(window_id):
        return True
    wid = int(window_id)
    now = time.monotonic()
    cached = _OVERLAY_VIS_CACHE.get(wid)
    if cached is not None and (now - cached[0]) < 0.25:
        return cached[1]
    res = False
    try:
        import Quartz  # type: ignore[import-not-found]

        raw_list = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID,
        ) or []
        top_owner = ""
        hs_on_active_space = False
        for info in raw_list:
            if int(info.get("kCGWindowLayer", -1)) != 0:
                continue
            if float(info.get("kCGWindowAlpha", 1.0)) <= 0.01:
                continue
            b = info.get("kCGWindowBounds") or {}
            if float(b.get("Width", 0.0)) < 200.0 or float(b.get("Height", 0.0)) < 200.0:
                continue
            if not top_owner:
                top_owner = str(info.get("kCGWindowOwnerName") or "").strip().lower()
            if int(info.get("kCGWindowNumber", 0)) == wid and info.get("kCGWindowIsOnscreen") is not False:
                hs_on_active_space = True
        if hs_on_active_space and any(k in top_owner for k in ("electron", "hearthpilot")):
            res = True
    except Exception:
        res = False
    _OVERLAY_VIS_CACHE[wid] = (now, res)
    return res


def activate_window(window_id: int, *, settle_seconds: float = 0.12) -> bool:
    """Bring Hearthstone to front reliably on macOS 14/15+, waiting for Fullscreen Space slide transitions."""
    if not is_macos() or not window_id:
        return False
    win = find_window_by_id(window_id) or find_hearthstone_window()
    if win is None or win.pid <= 0:
        return False
    cx = int(round(win.left + win.width * 0.5))
    cy = int(round(win.top + win.height * 0.5))
    if is_window_frontmost(win.window_id) and point_targets_window(cx, cy, win.window_id):
        return True
    ok = False
    try:
        import ApplicationServices as AS  # type: ignore[import-not-found]

        ax_app = _ax_application_element(win.pid)
        if ax_app is not None:
            err = AS.AXUIElementSetAttributeValue(ax_app, "AXFrontmost", True)
            ok = (err == 0)
    except Exception:
        ok = False
    bundle_id = ""
    try:
        import AppKit  # type: ignore[import-not-found]

        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(win.pid)
        if app is not None:
            bundle_id = str(app.bundleIdentifier() or "")
            activated = bool(app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps))
            ok = ok or activated
    except Exception:
        pass
    if ok:
        t0 = time.monotonic()
        deadline = t0 + max(float(settle_seconds), 2.0)
        tried_open = False
        while time.monotonic() < deadline:
            fresh = find_window_by_id(win.window_id) or win
            fcx = int(round(fresh.left + fresh.width * 0.5))
            fcy = int(round(fresh.top + fresh.height * 0.5))
            if point_targets_window(fcx, fcy, fresh.window_id):
                _FRONTMOST_CACHE[int(win.window_id)] = (time.monotonic(), True)
                if settle_seconds > 0:
                    time.sleep(min(0.08, float(settle_seconds)))
                return True
            if not tried_open and (time.monotonic() - t0) >= 0.25:
                tried_open = True
                try:
                    import subprocess

                    if bundle_id:
                        subprocess.Popen(["open", "-b", bundle_id], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    elif win.owner:
                        subprocess.Popen(["open", "-a", win.owner], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except Exception:
                    pass
            time.sleep(0.045)
        _FRONTMOST_CACHE.pop(int(win.window_id), None)
        return False
    return False


def point_targets_window(sx: int, sy: int, window_id: int) -> bool:
    """Check front-to-back WindowServer z-order to confirm no opaque window occludes (sx, sy)."""
    if not is_macos() or not window_id:
        return False
    win = find_window_by_id(window_id) or find_hearthstone_window()
    if win is None:
        return False
    if not (win.left <= sx <= win.left + win.width and win.top <= sy <= win.top + win.height):
        return False
    import Quartz  # type: ignore[import-not-found]

    raw_list = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    ) or []
    for info in raw_list:
        if int(info.get("kCGWindowLayer", 0)) != 0:
            continue
        if float(info.get("kCGWindowAlpha", 1.0)) <= 0.01:
            continue
        b = info.get("kCGWindowBounds") or {}
        x, y = float(b.get("X", 0.0)), float(b.get("Y", 0.0))
        bw, bh = float(b.get("Width", 0.0)), float(b.get("Height", 0.0))
        if bw < 20.0 or bh < 20.0:
            continue
        if x <= sx <= x + bw and y <= sy <= y + bh:
            return (
                int(info.get("kCGWindowNumber", -1)) == win.window_id
                or int(info.get("kCGWindowOwnerPID", -1)) == win.pid
            )
    return False


def _capture_cg_window_rect_bgr(
    window_id: int,
    left: int,
    top: int,
    width: int,
    height: int,
) -> Optional[np.ndarray]:
    """Capture unoccluded pixels directly from a specific macOS window (like Win32 PrintWindow)."""
    if not is_macos() or window_id <= 0 or width <= 0 or height <= 0:
        return None
    try:
        import Quartz  # type: ignore[import-not-found]

        rect = Quartz.CGRectMake(float(left), float(top), float(width), float(height))
        cg = Quartz.CGWindowListCreateImage(
            rect,
            Quartz.kCGWindowListOptionIncludingWindow,
            int(window_id),
            Quartz.kCGWindowImageBoundsIgnoreFraming,
        )
        if cg is None:
            return None
        w = int(Quartz.CGImageGetWidth(cg))
        h = int(Quartz.CGImageGetHeight(cg))
        if w <= 0 or h <= 0:
            return None
        bpr = int(Quartz.CGImageGetBytesPerRow(cg))
        prov = Quartz.CGImageGetDataProvider(cg)
        buf = Quartz.CGDataProviderCopyData(prov)
        if not buf:
            return None
        arr = np.frombuffer(buf, dtype=np.uint8)
        if arr.size < h * bpr:
            return None
        bgra = arr[: h * bpr].reshape((h, bpr))[:, : w * 4].reshape((h, w, 4))
        bgr = cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)
        # Reject completely empty/zero capture if window is minimized
        if not np.any(bgr):
            return None
        if bgr.shape[1] != width or bgr.shape[0] != height:
            bgr = cv2.resize(bgr, (width, height), interpolation=cv2.INTER_AREA)
        return bgr
    except Exception:
        return None


def grab_screen_region_bgr(region: tuple[int, int, int, int]) -> np.ndarray:
    """Capture logical rect `(left, top, right, bottom)`: prefers unoccluded Hearthstone window buffer, falls back to mss."""
    left, top, right, bottom = (int(round(v)) for v in region)
    width = max(1, right - left)
    height = max(1, bottom - top)

    win = find_hearthstone_window()
    if win is not None:
        win_l = int(round(win.left))
        win_t = int(round(win.top))
        win_r = int(round(win.left + win.width))
        win_b = int(round(win.top + win.height))
        inter_l = max(left, win_l)
        inter_t = max(top, win_t)
        inter_r = min(right, win_r)
        inter_b = min(bottom, win_b)
        inter_w = inter_r - inter_l
        inter_h = inter_b - inter_t
        # Prefer unoccluded Hearthstone window buffer whenever the requested region lies
        # within (or mostly overlaps, e.g. 16:10 height-fit full-width box) the window.
        if (
            inter_w > 0
            and inter_h > 0
            and top >= win_t - 4
            and bottom <= win_b + 4
            and inter_w >= width * 0.6
        ):
            direct = _capture_cg_window_rect_bgr(win.window_id, inter_l, inter_t, inter_w, inter_h)
            if direct is not None:
                if inter_w != width or inter_h != height:
                    canvas = np.zeros((height, width, 3), dtype=np.uint8)
                    ox = inter_l - left
                    oy = inter_t - top
                    canvas[oy : oy + inter_h, ox : ox + inter_w] = direct
                    return canvas
                return direct

    import mss

    dl, dt, dr, db = desktop_bounds_macos()
    cap_l = max(dl, min(dr - 1, left))
    cap_t = max(dt, min(db - 1, top))
    cap_r = max(cap_l + 1, min(dr, right))
    cap_b = max(cap_t + 1, min(db, bottom))
    cap_w = max(1, cap_r - cap_l)
    cap_h = max(1, cap_b - cap_t)
    with mss.mss() as sct:
        raw = np.array(sct.grab({"left": cap_l, "top": cap_t, "width": cap_w, "height": cap_h}))
    bgr = cv2.cvtColor(raw, cv2.COLOR_BGRA2BGR)
    if bgr.shape[1] != width or bgr.shape[0] != height:
        bgr = cv2.resize(bgr, (width, height), interpolation=cv2.INTER_AREA)
    return bgr


def grab_screen_region_rgb(region: tuple[int, int, int, int]) -> np.ndarray:
    return cv2.cvtColor(grab_screen_region_bgr(region), cv2.COLOR_BGR2RGB)


class QuartzMouseBackend:
    """Drop-in replacement for pynput.mouse.Controller on macOS emitting real LeftMouseDragged."""

    def __init__(self) -> None:
        import Quartz  # type: ignore[import-not-found]

        self._quartz: Any = Quartz
        self._left_down = False
        self._right_down = False
        self._pos = self._read_cursor_pos()

    def _read_cursor_pos(self) -> tuple[float, float]:
        ev = self._quartz.CGEventCreate(None)
        loc = self._quartz.CGEventGetLocation(ev)
        return (float(loc.x), float(loc.y))

    @property
    def position(self) -> tuple[int, int]:
        x, y = self._read_cursor_pos()
        self._pos = (x, y)
        return (int(round(x)), int(round(y)))

    @position.setter
    def position(self, value: tuple[int, int]) -> None:
        x, y = float(value[0]), float(value[1])
        self._pos = (x, y)
        q = self._quartz
        if self._left_down:
            ev_type, btn = q.kCGEventLeftMouseDragged, q.kCGMouseButtonLeft
        elif self._right_down:
            ev_type, btn = q.kCGEventRightMouseDragged, q.kCGMouseButtonRight
        else:
            ev_type, btn = q.kCGEventMouseMoved, q.kCGMouseButtonLeft
        ev = q.CGEventCreateMouseEvent(None, ev_type, (x, y), btn)
        q.CGEventPost(q.kCGHIDEventTap, ev)

    def press(self, button: Any) -> None:
        q = self._quartz
        x, y = self._pos
        if "right" in str(button).lower():
            ev = q.CGEventCreateMouseEvent(None, q.kCGEventRightMouseDown, (x, y), q.kCGMouseButtonRight)
            q.CGEventPost(q.kCGHIDEventTap, ev)
            self._right_down = True
        else:
            ev = q.CGEventCreateMouseEvent(None, q.kCGEventLeftMouseDown, (x, y), q.kCGMouseButtonLeft)
            q.CGEventPost(q.kCGHIDEventTap, ev)
            self._left_down = True

    def release(self, button: Any) -> None:
        q = self._quartz
        x, y = self._pos
        if "right" in str(button).lower():
            ev = q.CGEventCreateMouseEvent(None, q.kCGEventRightMouseUp, (x, y), q.kCGMouseButtonRight)
            q.CGEventPost(q.kCGHIDEventTap, ev)
            self._right_down = False
        else:
            ev = q.CGEventCreateMouseEvent(None, q.kCGEventLeftMouseUp, (x, y), q.kCGMouseButtonLeft)
            q.CGEventPost(q.kCGHIDEventTap, ev)
            self._left_down = False

    def release_all(self) -> None:
        if self._left_down:
            self.release("left")
        if self._right_down:
            self.release("right")


class MacOSHotkeyManager:
    """Zero-root global hotkey registry polling CoreGraphics HID key state (replaces `keyboard`)."""

    def __init__(self, *, poll_interval: float = 0.025) -> None:
        self._poll_interval = poll_interval
        self._lock = threading.Lock()
        self._handlers: dict[int, tuple[str, Callable[[], None]]] = {}
        self._next_id = 1
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._prev_state: dict[str, bool] = {}

    def add_hotkey(self, combo: str, callback: Callable[[], None]) -> int:
        norm = str(combo or "").strip().lower().replace(" ", "")
        with self._lock:
            hid = self._next_id
            self._next_id += 1
            self._handlers[hid] = (norm, callback)
            if self._thread is None and is_macos():
                self._stop.clear()
                self._thread = threading.Thread(target=self._loop, name="macos-hotkeys", daemon=True)
                self._thread.start()
            return hid

    def remove_hotkey(self, handle: Any) -> None:
        with self._lock:
            self._handlers.pop(handle, None)

    def _is_combo_down(self, q: Any, combo: str) -> bool:
        st = q.kCGEventSourceStateHIDSystemState
        ctrl = bool(q.CGEventSourceKeyState(st, MAC_VK_LCTRL) or q.CGEventSourceKeyState(st, MAC_VK_RCTRL))
        cmd = bool(q.CGEventSourceKeyState(st, MAC_VK_LCMD) or q.CGEventSourceKeyState(st, MAC_VK_RCMD))
        shift = bool(q.CGEventSourceKeyState(st, MAC_VK_LSHIFT) or q.CGEventSourceKeyState(st, MAC_VK_RSHIFT))
        if combo in ("cmd+.", "command+."):
            return cmd and bool(q.CGEventSourceKeyState(st, MAC_VK_PERIOD))
        if combo == "ctrl+q":
            return ctrl and bool(q.CGEventSourceKeyState(st, MAC_VK_Q))
        if combo in ("cmd+shift+p", "command+shift+p", "ctrl+shift+p"):
            return (cmd or ctrl) and shift and bool(q.CGEventSourceKeyState(st, MAC_VK_P))
        return False

    def _loop(self) -> None:
        import Quartz  # type: ignore[import-not-found]

        while not self._stop.wait(self._poll_interval):
            with self._lock:
                items = list(self._handlers.values())
            for combo, cb in items:
                try:
                    down = self._is_combo_down(Quartz, combo)
                    was = self._prev_state.get(combo, False)
                    self._prev_state[combo] = down
                    if down and not was:
                        cb()
                except Exception:
                    pass


_HOTKEY_MANAGER = MacOSHotkeyManager()


def register_global_hotkey(combo: str, callback: Callable[[], None]) -> Any:
    """Cross-platform hotkey registration (Win32 keyboard or macOS Quartz HID poller)."""
    if is_macos():
        return _HOTKEY_MANAGER.add_hotkey(combo, callback)
    import keyboard  # type: ignore[import-not-found]

    return keyboard.add_hotkey(combo, callback)


def unregister_global_hotkey(handle: Any) -> None:
    if handle is None:
        return
    if is_macos():
        _HOTKEY_MANAGER.remove_hotkey(handle)
        return
    try:
        import keyboard  # type: ignore[import-not-found]

        keyboard.remove_hotkey(handle)
    except Exception:
        pass


# --- Native Apple Vision.framework OCR (replaces PaddleOCR on macOS) ---

_VISION_LOADED = False


def vision_ocr_lines(image_bgr: np.ndarray, *, min_confidence: float = 0.45) -> list[tuple[str, float, tuple[tuple[float, float], ...]]]:
    """Run Apple Vision.framework VNRecognizeTextRequest (zh-Hans + en-US).

    Returns list of `(text, confidence, ((x1,y1),(x2,y1),(x2,y2),(x1,y2)))` in image pixel coordinates,
    matching the exact quad-box format consumed by `hslegend.adapters.legacy.evidence.OcrLine`!
    """
    global _VISION_LOADED
    if not is_macos() or image_bgr is None or image_bgr.size == 0:
        return []
    import objc  # type: ignore[import-not-found]
    import Quartz  # type: ignore[import-not-found]

    if not _VISION_LOADED:
        objc.loadBundle(
            "Vision",
            {},
            bundle_path="/System/Library/Frameworks/Vision.framework",
            scan_classes=False,
        )
        _VISION_LOADED = True

    h, w = image_bgr.shape[:2]
    ok, png = cv2.imencode(".png", image_bgr)
    if not ok:
        return []
    src = Quartz.CGImageSourceCreateWithData(png.tobytes(), None)
    if src is None:
        return []
    cg = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    if cg is None:
        return []

    req = objc.lookUpClass("VNRecognizeTextRequest").alloc().init()
    req.setRecognitionLanguages_(["zh-Hans", "en-US"])
    handler = objc.lookUpClass("VNImageRequestHandler").alloc().initWithCGImage_options_(cg, {})
    res = handler.performRequests_error_([req], None)
    success = bool(res[0]) if isinstance(res, tuple) else bool(res)
    if not success:
        return []

    results: list[tuple[str, float, tuple[tuple[float, float], ...]]] = []
    for obs in req.results() or ():
        cands = obs.topCandidates_(1)
        if not cands:
            continue
        cand = cands[0]
        conf = float(cand.confidence())
        if conf < min_confidence:
            continue
        b = obs.boundingBox()
        x1 = float(b.origin.x) * w
        y1 = float(1.0 - b.origin.y - b.size.height) * h
        x2 = x1 + float(b.size.width) * w
        y2 = y1 + float(b.size.height) * h
        quad = ((x1, y1), (x2, y1), (x2, y2), (x1, y2))
        results.append((str(cand.string()).strip(), conf, quad))
    results.sort(key=lambda item: item[2][0][1])
    return results


def detect_assemble_panel_macos(image_bgr: np.ndarray) -> bool:
    """Detect Hearthstone's 2x2 '选择一项替换 / 拼装' modal via Apple Vision OCR."""
    lines = vision_ocr_lines(image_bgr, min_confidence=0.45)
    joined = "".join("".join(text.split()) for text, _, _ in lines)
    return ("选择一项替换" in joined) or ("拼装" in joined and ("替换" in joined or len(lines) >= 3))


_PAYMENT_GUARD_TOKENS = ("符文石", "金币", "购买", "旅店通票", "确认购买")


def detect_start_game_error_macos(image_bgr: np.ndarray) -> Optional[tuple[float, float]]:
    """Detect matchmaking / start-game error modals (e.g. '开始游戏时发生了错误 / 等待几分钟'
    or matchmaking timeout/failure popups) and return normalized (nx, ny) of the confirm button.
    """
    if image_bgr is None or image_bgr.size == 0:
        return None
    h, w = image_bgr.shape[:2]
    lines = vision_ocr_lines(image_bgr, min_confidence=0.45)
    all_text = "".join("".join(text.split()) for text, _, _ in lines)
    if any(tok in all_text for tok in _PAYMENT_GUARD_TOKENS):
        return None
    central = []
    for text, _, quad in lines:
        cx = ((quad[0][0] + quad[2][0]) * 0.5) / max(1, w)
        cy = ((quad[0][1] + quad[2][1]) * 0.5) / max(1, h)
        if 0.22 < cx < 0.78 and 0.24 < cy < 0.86:
            central.append(("".join(text.split()), (cx, cy)))
    joined = "".join(t for t, _ in central)
    joined_lower = joined.lower()
    is_error_modal = (
        all(frag in joined for frag in ("开始游戏", "错误", "等待几分钟"))
        or ("开始游戏" in joined and "错误" in joined)
        or ("匹配" in joined and any(k in joined for k in ("超时", "失败", "错误", "中断")))
        or (any(k in joined for k in ("发生了错误", "发生错误")) and any(k in joined for k in ("等待几分钟", "请稍后", "重试")))
        or ("errorstartingyourgame" in joined_lower)
        or ("matchmaking" in joined_lower and any(k in joined_lower for k in ("error", "failed", "timeout", "timedout")))
    )
    if not is_error_modal:
        return None
    buttons = [
        pt
        for t, pt in central
        if t.strip("[]【】()（）").lower() in ("确定", "确认", "好的", "ok")
        and 0.36 < pt[0] < 0.64
        and 0.48 < pt[1] < 0.86
    ]
    return buttons[0] if len(buttons) == 1 else None


def detect_matching_cancel_macos(image_bgr: np.ndarray) -> Optional[tuple[float, float]]:
    """Detect a stuck matchmaking spinner ('正在寻找对手' / 'Finding Opponent') and return
    normalized (nx, ny) of its bottom-center '取消' / 'Cancel' button.

    Strictly requires explicit matchmaking context AND a single centered cancel button so it
    never fires on offline-reconnect, quit, or shop dialogs.
    """
    if image_bgr is None or image_bgr.size == 0:
        return None
    h, w = image_bgr.shape[:2]
    lines = vision_ocr_lines(image_bgr, min_confidence=0.45)
    all_text = "".join("".join(text.split()) for text, _, _ in lines)
    if any(tok in all_text for tok in (*_PAYMENT_GUARD_TOKENS, "重新连接", "退出游戏", "有新版本可用")):
        return None
    spinner_context = False
    cancel_buttons: list[tuple[float, float]] = []
    for text, _, quad in lines:
        clean = "".join(text.split()).strip("[]【】()（）")
        clean_lower = clean.lower()
        cx = ((quad[0][0] + quad[2][0]) * 0.5) / max(1, w)
        cy = ((quad[0][1] + quad[2][1]) * 0.5) / max(1, h)
        if 0.20 < cx < 0.80 and 0.14 < cy < 0.74:
            if any(
                frag in clean
                for frag in ("正在寻找对手", "寻找对手", "寻找可匹配的对手", "正在匹配", "匹配对手")
            ) or any(frag in clean_lower for frag in ("findingopponent", "searchingforopponent")):
                spinner_context = True
        if clean_lower in ("取消", "cancel") and 0.38 < cx < 0.62 and 0.68 < cy < 0.94:
            cancel_buttons.append((cx, cy))
    if not spinner_context or len(cancel_buttons) != 1:
        return None
    return cancel_buttons[0]


def detect_offline_reconnect_macos(image_bgr: np.ndarray) -> Optional[tuple[float, float]]:
    """Detect Hearthstone's '当前处于离线状态 / 游戏连接中断' modal and return normalized (nx, ny) of '重新连接'."""
    if image_bgr is None or image_bgr.size == 0:
        return None
    h, w = image_bgr.shape[:2]
    lines = vision_ocr_lines(image_bgr, min_confidence=0.45)
    central = []
    for text, _, quad in lines:
        cx = ((quad[0][0] + quad[2][0]) * 0.5) / max(1, w)
        cy = ((quad[0][1] + quad[2][1]) * 0.5) / max(1, h)
        if 0.20 < cx < 0.80 and 0.18 < cy < 0.85:
            central.append(("".join(text.split()), (cx, cy)))
    joined = "".join(t for t, _ in central)
    is_offline_modal = (
        "当前处于离线状态" in joined
        or "处于离线状态" in joined
        or "游戏连接中断" in joined
        or ("重新连接" in joined and "取消" in joined and ("离线" in joined or "连接" in joined))
    )
    if not is_offline_modal:
        return None
    # Select the bottom-left '重新连接' button (y ~ 0.70, x ~ 0.42), NOT the top header (y ~ 0.22) or '取消' (x ~ 0.58)
    buttons = [
        pt
        for t, pt in central
        if "重新连接" in t and 0.28 < pt[0] < 0.54 and 0.58 < pt[1] < 0.84
    ]
    if buttons:
        return buttons[0]
    return (800.0 / 1920.0, 818.0 / 1080.0)


def detect_update_required_macos(image_bgr: np.ndarray) -> Optional[tuple[float, float]]:
    """Detect Hearthstone's '有新版本可用 / 请重新启动《炉石传说》 / 退出游戏' modal and return normalized (nx, ny) of '退出游戏'."""
    if image_bgr is None or image_bgr.size == 0:
        return None
    h, w = image_bgr.shape[:2]
    lines = vision_ocr_lines(image_bgr, min_confidence=0.45)
    central = []
    for text, _, quad in lines:
        cx = ((quad[0][0] + quad[2][0]) * 0.5) / max(1, w)
        cy = ((quad[0][1] + quad[2][1]) * 0.5) / max(1, h)
        if 0.20 < cx < 0.80 and 0.18 < cy < 0.88:
            central.append(("".join(text.split()), (cx, cy)))
    joined = "".join(t for t, _ in central)
    is_update_modal = (
        "有新版本可用" in joined
        or ("请重新启动" in joined and ("最新版本" in joined or "退出游戏" in joined))
    )
    if not is_update_modal:
        return None
    buttons = [
        pt
        for t, pt in central
        if "退出游戏" in t and 0.35 < pt[0] < 0.65 and 0.58 < pt[1] < 0.86
    ]
    if buttons:
        return buttons[0]
    return (960.0 / 1920.0, 818.0 / 1080.0)


_MODAL_SAFE_CONFIRM_LABELS = frozenset({"确定", "知道了", "继续", "完成", "好", "好的", "关闭", "ok"})


def detect_generic_confirm_modal_macos(image_bgr: np.ndarray) -> Optional[tuple[float, float]]:
    """Detect non-battle modal confirm buttons (e.g. '这张卡牌有所变动 -> 确定', season chest, notices).

    Strictly matches exact positive confirm button labels in the central/lower modal band and
    never clicks '取消' / '退出' / '认输' / '购买' or any payment/shop dialog.
    """
    if image_bgr is None or image_bgr.size == 0:
        return None
    h, w = image_bgr.shape[:2]
    lines = vision_ocr_lines(image_bgr, min_confidence=0.50)
    all_text = "".join("".join(text.split()) for text, _, _ in lines)
    if any(tok in all_text for tok in _PAYMENT_GUARD_TOKENS):
        return None
    for text, _, quad in lines:
        clean = "".join(text.split()).strip("[]【】()（）").lower()
        if clean not in _MODAL_SAFE_CONFIRM_LABELS:
            continue
        cx = ((quad[0][0] + quad[2][0]) * 0.5) / max(1, w)
        cy = ((quad[0][1] + quad[2][1]) * 0.5) / max(1, h)
        if 0.34 < cx < 0.66 and 0.48 < cy < 0.90:
            return (cx, cy)
    return None
