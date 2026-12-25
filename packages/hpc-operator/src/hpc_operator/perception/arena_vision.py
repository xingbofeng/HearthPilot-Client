"""Dual-platform (macOS Apple Vision + Windows PaddleOCR) Arena UI stage & 3-slot candidate perception.

All coordinates operate in canonical `1920x1080` client-relative space (`battle_entry.to_reference`),
so arbitrary window resolutions and Retina/Windows DPI scaling map identically across platforms.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from hpc_protocol import ArenaMode, DraftCandidate, DraftPhase

from .card_catalog import (
    ARENA_NON_TITLE_TAGS,
    CardCatalog,
    card_eligible_for_hero_class,
    class_label,
    default_catalog,
    normalize as normalize_card_name,
)

REFERENCE_SIZE = (1920, 1080)

# Main Menu "竞技模式" fallback point (measured in battle_entry.py: traditional=(961,330), BG=(961,407), Arena=(960,482))
MAIN_MENU_ARENA_POINT = (960, 482)

# Canonical 1920x1080 3-slot draft columns (offset left of center due to right-hand deck list sidebar x=1360..1780).
# Measured live card centers are ~508 / ~786 / ~1064 (~278px spacing, ~245px card width);
# bounds also encompass hero-pick portraits (~518 / ~845 / ~1097) and legacy synthetic test coords (518 / 845 / 1172).
SLOT_COLUMNS: tuple[tuple[int, int], ...] = (
    (340, 650),   # Slot 0 (Left, center ~508)
    (650, 935),   # Slot 1 (Center, center ~786)
    (935, 1340),  # Slot 2 (Right, center ~1064)
)
SLOT_DEFAULT_POINTS: tuple[tuple[int, int], ...] = (
    (508, 450),
    (786, 450),
    (1064, 450),
)
HERO_CONFIRM_DEFAULT_POINT = (960, 815)
ARENA_READY_START_DEFAULT_POINT = (1050, 885)
SAFE_MOUSE_PARK_POINT = (155, 145)

_RUNESTONE_TEXT_KWS: tuple[str, ...] = ("符文石", "宝珠", "￥", "¥", "$", "rmb", "人民币", "现金")
_RUNESTONE_PRICE_RE = re.compile(
    r"^(?:购买|使用|消耗|花费)?(?:12|24|120|128|200|240|268|400)(?:符文石|宝珠|枚|元)?$",
    re.IGNORECASE,
)
_GOLD_ICON_PREFIX_RE = re.compile(r"^[Oo●•◎©④×*+]+(?=(?:150|300))")
_GOLD_PRICE_BTN_RE = re.compile(
    r"^(?:购买|使用|消耗|花费|金币|金)?(150|300)(?:金币|金|g|G|购买|入场)?$"
)
_INSUFFICIENT_GOLD_KWS: tuple[str, ...] = (
    "金币不足",
    "没有足够的金币",
    "金币不够",
    "余额不足",
    "无法购买",
    "购买失败",
)
_REAL_MONEY_SHOP_KWS: tuple[str, ...] = ("充值", "合集", "礼包", "战令", "人民币", "现金")
_STARTUP_SPLASH_KWS: tuple[str, ...] = (
    "健康游戏忠告",
    "抵制不良游戏",
    "拒绝盗版游戏",
    "注意自我保护",
    "谨防受骗上当",
    "适度游戏益脑",
    "沉迷游戏伤身",
    "合理安排时间",
    "享受健康生活",
    "健康准则",
    "行为准则",
    "出版物号",
    "版署批号",
    "出版单位",
    "审批文号",
    "著作权人",
    "适龄提示",
    "正在加载",
    "正在登录",
)
_SPLASH_START_KWS: tuple[str, ...] = ("点击开始", "點擊開始", "clicktostart", "taptostart")
_REWARD_EXPLICIT_KWS: tuple[str, ...] = (
    "点击领取",
    "领取奖励",
    "完成竞技",
    "最终奖励",
    "打开宝箱",
    "开启宝箱",
    "点击打开",
    "点击开启",
    "奖励宝箱",
    "竞技场奖励",
    "本次竞技",
    "本轮竞技",
)
_REWARD_LOG_EVIDENCE_KWS: tuple[str, ...] = (
    "领取",
    "完成",
    "打开",
    "开启",
    "宝箱",
    "钥匙",
    "奥术之尘",
    "卡牌包",
    "卡包",
    "旅店通票",
    "通票",
)
_REWARD_SHOP_VETO_KWS: tuple[str, ...] = (
    "符文石",
    "宝珠",
    "购买",
    "支付",
    "充值",
    "礼包",
    "合集",
    "战令",
    "人民币",
    "现金",
    "￥",
    "¥",
    "$",
    "入场",
    "获取更多",
    "獲取更多",
    "切换模式",
    "欢迎来到竞技模式",
    "欢迎来到竟技模式",
    "最佳奖励",
    "5胜或2负",
    "150金币",
    "300金币",
    "扣费",
    "消耗",
    "使用1张",
    "使用2张",
)
_REWARD_DONE_LABELS: tuple[str, ...] = ("完成", "领取", "点击领取", "领取奖励", "确定", "继续")
_TICKET_COUNT_RE = re.compile(r"(?<!\d)(\d+)\s*张(?:旅店)?通票")
_PASS_LEVEL_REWARD_RE = re.compile(r"等级\s*\d+\s*奖励")
_PASS_REWARD_DISMISS_KWS: tuple[str, ...] = (
    "传统对战奖励",
    "獎勵路線",
    "奖励路线",
    "通行证奖励",
    "战令奖励",
    "等级提升",
)
_PASS_REWARD_SHOP_VETO_KWS: tuple[str, ...] = (
    "符文石",
    "宝珠",
    "购买",
    "支付",
    "充值",
    "礼包",
    "合集",
    "获取更多",
    "獲取更多",
    "旅店通票",
    "通票",
    "150金币",
    "300金币",
    "扣费",
    "￥",
    "¥",
    "$",
)


def parse_ticket_inventory_count(text: str) -> Optional[int]:
    """Extract exact integer Tavern Ticket count (e.g. '50张通票' -> 50, '0张通票' -> 0).

    Returns None when no numeric ticket count is present, avoiding substring bugs
    such as `'0张通票' in '50张通票'`.
    """
    counts = [int(m.group(1)) for m in _TICKET_COUNT_RE.finditer(text or "")]
    if not counts:
        return None
    # If multiple counts appear (e.g. shop modal), caller checks shop flags; for lobby inventory take first.
    return counts[0]


def is_pass_level_reward_popup(text: str) -> bool:
    """Return True for Tavern Pass / Reward Track level-up popups (e.g. '等级121奖励！ 传统对战奖励！ 50金币')."""
    compact = _compact(text)
    if not compact:
        return False
    if any(k in compact.lower() for k in _PASS_REWARD_SHOP_VETO_KWS):
        return False
    return bool(
        _PASS_LEVEL_REWARD_RE.search(compact)
        or any(k in compact for k in _PASS_REWARD_DISMISS_KWS)
    )


def _is_ticket_shop_modal(pay_text: str) -> bool:
    counts = {int(m.group(1)) for m in _TICKET_COUNT_RE.finditer(pay_text or "")}
    return (
        "炉石传说：旅店通票" in pay_text
        or "炉石传说:旅店通票" in pay_text
        or 11 in counts
        or 25 in counts
        or ({1, 2}.issubset(counts))
    )
_REWARD_CHEST_OPEN_KWS: tuple[str, ...] = ("打开宝箱", "开启宝箱", "点击打开", "点击开启")


@dataclass(frozen=True)
class ArenaScreenPerception:
    """Structured perception result for a single 1920x1080 Arena client frame."""

    screen: str
    # "main_menu" | "mode_select" | "ticket_entry" | "hero_confirm" | "hero_pick"
    # | "legendary_pick" | "card_pick" | "redraft_cut" | "ready_up" | "rewards" | "unknown"
    draft_phase: Optional[DraftPhase] = None
    candidates: tuple[DraftCandidate, ...] = ()
    action_point: Optional[tuple[int, int]] = None
    secondary_point: Optional[tuple[int, int]] = None
    raw_lines: tuple[str, ...] = ()
    note: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def _quad_center(box: Any) -> tuple[int, int]:
    try:
        xs = [float(pt[0]) for pt in box]
        ys = [float(pt[1]) for pt in box]
        return int(round(sum(xs) / len(xs))), int(round(sum(ys) / len(ys)))
    except Exception:
        return (960, 540)


def _slot_for_x(cx: int) -> Optional[int]:
    for idx, (x0, x1) in enumerate(SLOT_COLUMNS):
        if x0 <= cx < x1:
            return idx
    return None


def _compact(text: str) -> str:
    return "".join(str(text or "").split())


def _strip_edge_symbols(text: str) -> str:
    return re.sub(r"^[^0-9A-Za-z\u4e00-\u9fff]+|[^0-9A-Za-z\u4e00-\u9fff]+$", "", _compact(text))


def _dedupe_points(pts: list[tuple[int, int]], radius: float = 44.0) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for pt in pts:
        if all(math.hypot(pt[0] - ox, pt[1] - oy) >= radius for ox, oy in out):
            out.append(pt)
    return out


_HSBOX_PLAQUE_SLOTS: tuple[tuple[int, int], ...] = (
    (380, 650),
    (650, 930),
    (930, 1220),
)
_PERCENT_RE = re.compile(r"(\d{1,3}(?:\.\d{1,2})?)\s*%")


def _extract_hsbox_pick_rates(
    lines: list[tuple[str, float, tuple[int, int]]],
) -> dict[int, float]:
    """Extract NetEase HSBox on-screen `选择率` percentages under the 3 Arena draft cards (1920x1080)."""
    has_header = any(
        380 <= pt[0] <= 1220
        and 520 <= pt[1] <= 750
        and any(k in _compact(t) for k in ("选择率", "选取率", "選擇率", "强度", "強度", "评分", "評分"))
        for t, _c, pt in lines
    )
    pct_hits: list[tuple[int, float, int]] = []
    for txt, conf, (cx, cy) in lines:
        if conf < 0.45 or not (380 <= cx <= 1220 and 550 <= cy <= 780):
            continue
        m = _PERCENT_RE.search(_compact(txt))
        if not m:
            continue
        try:
            val = float(m.group(1))
        except ValueError:
            continue
        if not (0.0 <= val <= 100.0):
            continue
        slot: Optional[int] = None
        for idx, (x0, x1) in enumerate(_HSBOX_PLAQUE_SLOTS):
            if x0 <= cx < x1:
                slot = idx
                break
        if slot is not None:
            pct_hits.append((slot, val, cy))

    if not pct_hits:
        return {}
    if not has_header:
        # Without header confirmation, require at least 2 distinct horizontally aligned plaques (within 32px in Y)
        if len({s for s, _, _ in pct_hits}) < 2:
            return {}
        ys = [y for _, _, y in pct_hits]
        if max(ys) - min(ys) > 32:
            return {}

    out: dict[int, float] = {}
    for slot, val, _cy in pct_hits:
        if slot not in out:
            out[slot] = val
    return out


def _strip_own_overlay_lines(
    lines: list[tuple[str, float, tuple[int, int]]],
) -> list[tuple[str, float, tuple[int, int]]]:
    """Strip OCR lines belonging to our own HearthPilot-Client sidebar or HSBox's left-side floating widget."""
    def _is_own_header(text: str) -> bool:
        c = _compact(text).lower()
        return (
            c == "hpc"
            or c.startswith(("hpc实测", "hpc只读", "hpc待机", "hpc本局"))
            or "hearthpilot" in c
        )

    has_right_sidebar = any(
        _is_own_header(t) and pt[0] >= 1540 and pt[1] <= 120
        for t, _c, pt in lines
    )
    has_left_sidebar = any(
        _is_own_header(t) and pt[0] <= 380 and pt[1] <= 120
        for t, _c, pt in lines
    )
    has_hsbox_left_widget = any(
        pt[0] <= 340
        and any(
            k in _compact(t)
            for k in ("切换外置", "网易炉石", "竞技场模式环境", "选卡指南", "热度最高", "职业占比")
        )
        for t, _c, pt in lines
    )
    if not has_right_sidebar and not has_left_sidebar and not has_hsbox_left_widget:
        return lines
    return [
        item
        for item in lines
        if not (
            (has_right_sidebar and item[2][0] >= 1560 and item[2][1] <= 560)
            or (has_left_sidebar and item[2][0] <= 360 and item[2][1] <= 560)
            or (has_hsbox_left_widget and item[2][0] <= 325)
        )
    ]


class ArenaVisionPerceiver:
    """Cross-platform Arena screen classifier and 3-slot card/hero OCR recognizer."""

    def __init__(
        self,
        *,
        ocr_backend: Any = None,
        catalog: Optional[CardCatalog] = None,
    ) -> None:
        self._ocr_backend = ocr_backend
        self._catalog = catalog

    @property
    def catalog(self) -> Optional[CardCatalog]:
        if self._catalog is None:
            self._catalog = default_catalog()
        return self._catalog

    def _get_ocr(self) -> Any:
        if self._ocr_backend is None:
            from hpc_strategies.hsbox.ocr.paddle_adapter import get_shared_ocr_adapter

            self._ocr_backend = get_shared_ocr_adapter()
        return self._ocr_backend

    def _is_paddle_ocr(self) -> bool:
        ocr = self._get_ocr()
        return (not getattr(ocr, "_use_apple_vision", False)) and getattr(ocr, "name", "") == "paddleocr"

    def is_ocr_ready(self) -> bool:
        """Non-blocking check: True when native Vision or loaded PaddleOCR engine is ready."""
        ocr = self._get_ocr()
        fn = getattr(ocr, "is_ready", None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:
                return True
        return True

    def warmup_async(self) -> None:
        ocr = self._get_ocr()
        warmup = getattr(ocr, "warmup_async", None)
        if callable(warmup):
            try:
                warmup()
            except Exception:
                pass

    def draft_sidebar_phase(self, frame: Any) -> Optional[str]:
        """Read Arena screen evidence without scoring cards or driving input."""
        from hpc_operator.actuator import battle_entry

        ref = battle_entry.to_reference(frame)
        sidebar_scale = 0.75 if self._is_paddle_ocr() else 1.0
        lines = self._recognize_roi(ref, (350, 45, 1830, 1000), scale=sidebar_scale, tag="arena_sidebar")
        upper = [_compact(text) for text, confidence, (_, y) in lines if confidence >= 0.45 and y < 315]
        if any(text in ("竞技模式", "切换模式", "普通竞技场", "地下竞技场") for text in upper):
            if any("通票" in _compact(text) and confidence >= 0.45 and x >= 1320
                   for text, confidence, (x, _) in lines):
                return "TICKET_ENTRY"
        headings = [_compact(text) for text, confidence, (x, y) in lines
                    if confidence >= 0.55 and 420 <= x <= 1320 and y < 350]
        if any("选" in text and "英雄" in text for text in headings):
            return "HERO_PICK"
        if any("传说团队" in title or "选择传说" in title or "选一张传说" in title for title in headings):
            return "LEGENDARY_PACKAGE_PICK"

        for text, confidence, (x, _) in lines:
            counter = re.fullmatch(r"(\d{1,2})/30", _compact(text))
            if confidence >= 0.6 and x >= 1350 and counter and int(counter[1]) < 30:
                if any("选牌" in title or "为你的套牌选择" in title or ("选" in title and ("卡牌" in title or "一张" in title))
                       for title in headings):
                    return "CARD_PICK"
        return None

    def _recognize_roi(
        self,
        ref_frame: Any,
        roi: tuple[int, int, int, int],
        *,
        scale: float = 1.0,
        tag: str = "arena",
        enhance_contrast: bool = False,
    ) -> list[tuple[str, float, tuple[int, int]]]:
        """Run OCR on `roi=(l, t, r, b)` of a 1920x1080 frame and return `(text, conf, (cx, cy))` in 1920x1080 coords."""
        if ref_frame is None:
            return []
        l, t, r, b = roi
        h, w = ref_frame.shape[:2]
        x0, y0 = max(0, int(l)), max(0, int(t))
        x1, y1 = min(w, int(r)), min(h, int(b))
        if x1 - x0 < 8 or y1 - y0 < 8:
            return []
        crop = ref_frame[y0:y1, x0:x1]
        eff_scale = float(scale or 1.0)
        if eff_scale != 1.0:
            import cv2

            interp = cv2.INTER_AREA if eff_scale < 1.0 else cv2.INTER_CUBIC
            crop = cv2.resize(crop, None, fx=eff_scale, fy=eff_scale, interpolation=interp)
        if enhance_contrast:
            import cv2

            if crop.ndim == 3 and crop.shape[2] >= 3:
                gray = cv2.cvtColor(crop[:, :, :3], cv2.COLOR_BGR2GRAY)
            else:
                gray = crop
            if float(gray.std()) < 4.0:
                return []
            clahe = cv2.createCLAHE(clipLimit=2.6, tileGridSize=(4, 4))
            boosted = clahe.apply(gray)
            crop = cv2.cvtColor(boosted, cv2.COLOR_GRAY2BGR)
        evidence = self._get_ocr().recognize(crop, f"{tag}", tag)
        out: list[tuple[str, float, tuple[int, int]]] = []
        for ln in getattr(evidence, "lines", ()) or ():
            txt = str(getattr(ln, "text", "") or "").strip()
            conf = float(getattr(ln, "confidence", 0.0) or 0.0)
            if not txt or conf < 0.38:
                continue
            lx, ly = _quad_center(getattr(ln, "box", ()))
            gx = x0 + int(round(lx / eff_scale))
            gy = y0 + int(round(ly / eff_scale))
            out.append((txt, conf, (gx, gy)))
        return out

    def _resolve_ticket_action_from_lines(
        self,
        work_lines: list[tuple[str, float, tuple[int, int]]],
        pay_text: str,
        *,
        target_mode: ArenaMode,
        ticket_flow_state: str,
    ) -> tuple[Optional[tuple[int, int]], str, Optional[int], str]:
        """Resolve `(action_point, ticket_action, gold_cost, note)` for Tavern Ticket entry or Gold ticket purchase.

        Safety invariants:
        - Strictly blocks Runestones (`符文石` / `12` / `24` / `200`) and real-money (`￥` / `充值` / `礼包`) both by text and 48px spatial margin.
        - Stops immediately on `金币不足` / `没有足够的金币`.
        - Gold purchase requires an explicit authorized Gold price (`150` for Normal; `300` or `150` for Underground).
        - Supports both 1-click direct Gold price buttons (`150` / `150金币`) and 2-step Radio (`150金币`) + `购买` dialogs.
        """
        if any(k in pay_text for k in _INSUFFICIENT_GOLD_KWS):
            return None, "insufficient_gold", None, "检测到金币不足，无法使用金币购买旅店通票"

        if any(k in pay_text for k in _REAL_MONEY_SHOP_KWS):
            return None, "blocked_real_money", None, "检测到充值或商城礼包提示，已拦截点击操作"

        hazard_points: list[tuple[int, int]] = []
        for txt, _conf, pt in work_lines:
            ct = _compact(txt)
            stripped = re.sub(r"^[^0-9A-Za-z\u4e00-\u9fff]+|[^0-9A-Za-z\u4e00-\u9fff]+$", "", ct)
            if any(k in ct.lower() for k in _RUNESTONE_TEXT_KWS) or (
                stripped and _RUNESTONE_PRICE_RE.match(stripped)
            ):
                hazard_points.append(pt)

        def _is_safe_pt(pt: tuple[int, int]) -> bool:
            return all(math.hypot(pt[0] - hx, pt[1] - hy) >= 48.0 for hx, hy in hazard_points)

        is_ticket_shop_modal = _is_ticket_shop_modal(pay_text)
        is_arena_lobby_inventory = (
            "获取更多" in pay_text
            or "獲取更多" in pay_text
            or "最佳奖励" in pay_text
            or "欢迎来到竞技模式" in pay_text
            or "5胜或2负" in pay_text
        )
        has_ug = "地下竞技场" in pay_text or "地下" in pay_text
        has_nm = any(k in pay_text for k in ("普通竞技场", "普通竞技模式", "普通模式", "普通"))
        ticket_counts_in_text = [int(m.group(1)) for m in _TICKET_COUNT_RE.finditer(pay_text)]
        has_2_cost = (
            any(k in pay_text for k in ("使用2张", "消耗2张", "2入场", "入场2", "300金币"))
            or (
                (not is_ticket_shop_modal)
                and (not is_arena_lobby_inventory)
                and (2 in ticket_counts_in_text)
            )
        )
        has_1_cost = (
            any(k in pay_text for k in ("使用1张", "消耗1张", "1入场", "入场1", "150金币"))
            or (
                (not is_ticket_shop_modal)
                and (not is_arena_lobby_inventory)
                and (1 in ticket_counts_in_text)
            )
        )
        has_hero_pick_heading = any(
            _strip_edge_symbols(t) in ("选择英雄", "选择你的英雄", "选择一个英雄", "选择一位英雄")
            for t, _c, _pt in work_lines
        )
        header_ug = any(
            "地下" in _compact(t)
            for t, _c, pt in work_lines
            if pt[1] < 250 and 480 <= pt[0] <= 1440
        )
        header_nm = any(
            ("普通" in _compact(t) or _compact(t) in ("竞技模式", "竞技场")) and "地下" not in _compact(t)
            for t, _c, pt in work_lines
            if pt[1] < 250 and 480 <= pt[0] <= 1440
        )

        has_money_or_shop = any(k in pay_text for k in ("金币", "符文石", "购买", "支付", "充值", "￥", "¥"))

        # Dual-mode side-by-side cards with an entry button: select target mode card first
        if (
            has_nm
            and has_ug
            and not has_money_or_shop
            and not header_ug
            and not header_nm
            and not has_1_cost
            and not has_2_cost
            and ticket_flow_state == ""
        ):
            wanted = "地下" if target_mode == "underground" else "普通"
            mode_btns = _dedupe_points([
                pt
                for t, conf, pt in work_lines
                if _compact(t) in (wanted, wanted + "竞技场", wanted + "竞技模式")
                and conf >= 0.60
                and 260 <= pt[1] <= 720
                and _is_safe_pt(pt)
            ])
            if len(mode_btns) == 1:
                return mode_btns[0], "select_mode", None, f"入场前切换至{wanted}竞技场"

        if target_mode == "underground":
            mode_mismatch = (
                (has_nm and not has_ug)
                or (header_nm and not header_ug)
                or (
                    has_1_cost
                    and not has_2_cost
                    and "购买" not in pay_text
                    and "金币" not in pay_text
                    and "150" not in pay_text
                )
            )
        else:
            # On Normal Arena, a corner button like "切换模式 / 地下竞技场" can mention "地下" without being inside Underground.
            ug_only_switch_hint = (
                has_ug
                and not header_ug
                and not has_2_cost
                and any(k in pay_text for k in ("切换模式", "0张通票", "0张旅店通票", "最佳奖励"))
            )
            mode_mismatch = (
                (has_ug and not ug_only_switch_hint and not has_nm and not header_nm and not has_1_cost)
                or (header_ug and not header_nm)
                or has_2_cost
            )
        if mode_mismatch:
            return None, "wrong_mode", None, "当前竞技场模式与目标模式不一致，已拦截点击"

        if (
            any(k in pay_text for k in ("购买完成", "购买成功", "已获得", "领取成功"))
            and not has_hero_pick_heading
            and not any(k in pay_text.lower() for k in _RUNESTONE_TEXT_KWS)
        ):
            toast_btns = _dedupe_points([
                pt
                for t, conf, pt in work_lines
                if _strip_edge_symbols(t) in ("确定", "确认", "继续", "完成", "领取")
                and conf >= 0.45
                and 640 <= pt[0] <= 1280
                and 560 <= pt[1] <= 960
                and _is_safe_pt(pt)
            ])
            if len(toast_btns) == 1:
                return toast_btns[0], "dismiss_ticket_toast", None, "购票完成，点击「确定」关闭提示"

        if ticket_flow_state == "gold_purchased" and is_ticket_shop_modal and not has_hero_pick_heading:
            return (220, 420), "close_gold_shop", None, "已购票完成，关闭商店弹窗返回竞技场"

        # 1) Gold Purchase Modal (150 Gold for Normal; 300 or 150 Gold for Underground)
        allowed_gold = ("150",) if target_mode == "normal" else ("300", "150")
        gold_hits: list[tuple[str, tuple[int, int]]] = []
        for txt, conf, pt in work_lines:
            if conf < 0.45 or not (420 <= pt[0] <= 1520 and 350 <= pt[1] <= 955) or not _is_safe_pt(pt):
                continue
            ct = _compact(txt)
            if len(ct) > 14 or any(k in ct.lower() for k in _RUNESTONE_TEXT_KWS) or "12" in ct or "24" in ct:
                continue
            cleaned = _GOLD_ICON_PREFIX_RE.sub("", ct).strip("[]【】()（）·.,，:：")
            m = _GOLD_PRICE_BTN_RE.match(cleaned)
            if m and m.group(1) in allowed_gold:
                gold_hits.append((m.group(1), pt))

        if gold_hits and any(k in pay_text for k in ("通票", "门票", "入场", "竞技", "购买", "金币")):
            best_amt, best_gold_pt = max(
                gold_hits,
                key=lambda item: (1 if (item[0] == "300" and target_mode == "underground") else 0, item[1][1]),
            )
            buy_btns = _dedupe_points([
                pt
                for t, conf, pt in work_lines
                if _strip_edge_symbols(t) in ("购买", "立即购买", "确认", "确定", "金币购买", "使用金币购买")
                and conf >= 0.45
                and 520 <= pt[0] <= 1400
                and 580 <= pt[1] <= 960
                and _is_safe_pt(pt)
                and math.hypot(pt[0] - best_gold_pt[0], pt[1] - best_gold_pt[1]) >= 28.0
            ])
            if ticket_flow_state == "gold_selected" and len(buy_btns) == 1:
                return (
                    buy_btns[0],
                    "buy_gold_confirm",
                    int(best_amt),
                    f"确认使用 {best_amt} 金币购买旅店通票",
                )
            return (
                best_gold_pt,
                "buy_gold_select",
                int(best_amt),
                f"识别到 {best_amt} 金币购买旅店通票按钮",
            )

        if (
            ticket_flow_state == "gold_selected"
            and not has_hero_pick_heading
            and any(k in pay_text for k in ("150", "旅店通票", "通票"))
            and not any(k in pay_text.lower() for k in _RUNESTONE_TEXT_KWS)
        ):
            confirm_buy_btns = _dedupe_points([
                pt
                for t, conf, pt in work_lines
                if _strip_edge_symbols(t) in ("购买", "立即购买", "确认", "确定", "金币购买", "使用金币购买")
                and conf >= 0.45
                and 520 <= pt[0] <= 1400
                and 540 <= pt[1] <= 960
                and _is_safe_pt(pt)
            ])
            if len(confirm_buy_btns) == 1:
                return (
                    confirm_buy_btns[0],
                    "buy_gold_confirm",
                    150 if target_mode == "normal" else None,
                    "确认使用金币购买旅店通票",
                )

        # 1b) Zero-ticket Arena entry screen ("0张通票" + "获取更多") -> open Gold purchase modal.
        # Parse integer ticket count with digit boundaries so "50张通票" / "10张通票" / "20张通票"
        # are NEVER misclassified as 0 tickets via substring match.
        ticket_count = parse_ticket_inventory_count(pay_text)
        zero_tickets = (
            (ticket_count == 0)
            if ticket_count is not None
            else any(k in pay_text for k in ("没有旅店通票", "通票不足"))
        )
        if zero_tickets and not has_hero_pick_heading:
            get_more_matches = _dedupe_points([
                pt
                for t, conf, pt in work_lines
                if _strip_edge_symbols(t) in ("获取更多", "獲取更多", "获取通票", "购买通票")
                and conf >= 0.45
                and 200 <= pt[0] <= 1860
                and 120 <= pt[1] <= 985
                and _is_safe_pt(pt)
            ])
            if len(get_more_matches) == 1:
                return (
                    get_more_matches[0],
                    "open_gold_shop",
                    None,
                    "检测到 0 张旅店通票，识别到「获取更多」按钮",
                )
            return None, "zero_tickets", None, "检测到当前账号 0 张旅店通票"

        # 2) Existing Tavern Ticket Entry / Post-Purchase Claim Toast
        has_ready_deck_landmarks = any(
            k in pay_text for k in ("做好准备", "查看套牌", "当前奖励等级", "30/30")
        )
        if not has_money_or_shop and not has_hero_pick_heading and not has_ready_deck_landmarks:
            count = 2 if target_mode == "underground" else 1
            explicit_btns = {
                f"使用{count}张旅店通票",
                f"使用{count}张通票",
                f"消耗{count}张旅店通票",
                f"消耗{count}张通票",
                f"{count}入场",
                f"入场{count}",
                f"x{count}入场",
                f"×{count}入场",
            }
            if target_mode == "normal" and not has_ug:
                explicit_btns.add("使用旅店通票")

            mode_ok_for_entry = has_ug if target_mode == "underground" else (not has_ug or has_nm or header_nm)
            if mode_ok_for_entry:
                explicit_matches = _dedupe_points([
                    pt
                    for t, conf, pt in work_lines
                    if _compact(t) in explicit_btns
                    and conf >= 0.45
                    and 540 <= pt[0] <= 1760
                    and 580 <= pt[1] <= 985
                    and _is_safe_pt(pt)
                ])
                if len(explicit_matches) == 1:
                    return explicit_matches[0], "enter_ticket", None, "识别到使用旅店通票入场按钮"

                entry_matches = _dedupe_points([
                    pt
                    for t, conf, pt in work_lines
                    if _compact(t) in ("入场", "报名", "立即入场")
                    and conf >= 0.45
                    and 540 <= pt[0] <= 1760
                    and 580 <= pt[1] <= 985
                    and _is_safe_pt(pt)
                ])
                if len(entry_matches) == 1:
                    return entry_matches[0], "enter_ticket", None, "识别到竞技场入场按钮"

                # Real CN Normal Arena lobby bottom-right round glowing entry button ("1 / 通票")
                has_available_tickets = (not zero_tickets) and bool(
                    re.search(r"(?<![0-9])[1-9]\d*张(?:旅店)?通票", pay_text)
                )
                if target_mode == "normal" and not has_ug and has_available_tickets:
                    round_ticket_btns = _dedupe_points([
                        (pt[0], max(740, pt[1] - 32))
                        for t, conf, pt in work_lines
                        if _strip_edge_symbols(t) in ("通票", "1通票", "1张通票")
                        and conf >= 0.45
                        and 1340 <= pt[0] <= 1660
                        and 720 <= pt[1] <= 930
                        and _is_safe_pt(pt)
                    ])
                    if len(round_ticket_btns) == 1:
                        return round_ticket_btns[0], "enter_ticket", None, "识别到普通竞技场通票入场按钮"

                    # The dark embossed "通票" label inside the glowing round button is often
                    # skipped by OCR even at 1.8x zoom. When we have confirmed >=1 owned ticket
                    # AND at least two Normal Arena lobby landmarks, anchor the round button
                    # directly below the "N张通票" counter at canonical y=815.
                    lobby_landmarks = sum(
                        1
                        for k in ("最佳奖励", "欢迎来到竞技模式", "欢迎来到竟技模式", "5胜或2负", "获取更多", "獲取更多")
                        if k in pay_text
                    )
                    if lobby_landmarks >= 2:
                        ticket_count_pts = [
                            pt
                            for t, conf, pt in work_lines
                            if conf >= 0.45
                            and re.search(r"(?<![0-9])[1-9]\d*张(?:旅店)?通票", _compact(t))
                            and 1320 <= pt[0] <= 1700
                            and 380 <= pt[1] <= 660
                        ]
                        if ticket_count_pts:
                            anchor_x = max(1380, min(1580, int(ticket_count_pts[0][0]) + 6))
                            anchor_pt = (anchor_x, 802)
                            if _is_safe_pt(anchor_pt):
                                return anchor_pt, "enter_ticket", None, "识别到普通竞技场通票入场按钮"

            if ticket_flow_state in ("entry_clicked", "gold_selected", "gold_purchased"):
                confirm_matches = _dedupe_points([
                    pt
                    for t, conf, pt in work_lines
                    if _compact(t) in ("确认", "确定", "使用", "继续", "完成", "领取")
                    and conf >= 0.45
                    and 640 <= pt[0] <= 1280
                    and 600 <= pt[1] <= 960
                    and _is_safe_pt(pt)
                ])
                if len(confirm_matches) == 1:
                    act = (
                        "dismiss_ticket_toast"
                        if ticket_flow_state in ("gold_selected", "gold_purchased")
                        else "confirm_ticket"
                    )
                    return confirm_matches[0], act, None, "识别到旅店通票确认按钮"

        return None, "blocked", None, "识别到竞技场入场或支付提示"

    def extract_hsbox_pick_rates_fast(self, frame_bgr: Any) -> dict[int, float]:
        """Fast narrow-strip OCR (~0.5s) solely for HSBox `选择率` plaques under the 3 draft cards."""
        from hpc_operator.actuator import battle_entry

        ref = battle_entry.to_reference(frame_bgr)
        if ref is None:
            return {}
        plaque_lines = self._recognize_roi(ref, (380, 575, 1210, 725), scale=1.0, tag="hsbox_pickrate")
        return _extract_hsbox_pick_rates(plaque_lines)

    def inspect_frame(
        self,
        frame_bgr: Any,
        *,
        target_mode: ArenaMode = "underground",
        hero_class: str = "",
        drafted_count: int = 0,
        draft_mode_log: str = "",
        pool_ids: Optional[frozenset[str]] = None,
        package_lookup: Optional[Callable[[str], tuple[str, ...]]] = None,
        ticket_flow_state: str = "",
        in_rewards_flow: bool = False,
        skip_card_repair: bool = False,
    ) -> ArenaScreenPerception:
        """Classify the current 1920x1080 Hearthstone frame and resolve actionable points/candidates."""
        from hpc_operator.actuator import battle_entry

        ref = battle_entry.to_reference(frame_bgr)
        if ref is None:
            return ArenaScreenPerception(screen="unknown", note="未获取到炉石画面")

        # 1) Fast template check for Main Menu ("传统对战")
        menu_info = battle_entry.identify(ref)
        menu_trad_visible = bool((menu_info.get("traditional") or {}).get("visible"))
        is_paddle = self._is_paddle_ocr()
        if is_paddle and menu_info.get("state") == "main_menu" and menu_trad_visible:
            # Main Menu verified by template NCC: only scan the centered scroll menu
            # (4x smaller than full frame -> ~1s instead of ~6s on Windows CPU PaddleOCR,
            # and completely avoids right-hand overlays).
            lines = self._recognize_roi(ref, (520, 200, 1400, 820), scale=0.85, tag="arena_main_menu")
        elif is_paddle:
            # Windows CPU PaddleOCR: shave off x>1660 (HSBox Deck Tracker panel) unless we're in
            # 35-cut-5 deck editing, extend bottom to y=1072 so post-game "点击继续" (y~1008..1050)
            # is never clipped off, and scale to ~960px wide (matching DBNet det_limit_side_len).
            need_far_right = draft_mode_log == "EDITING_DECK" or drafted_count > 30
            right_edge = 1820 if need_far_right else 1660
            lines = self._recognize_roi(ref, (250, 60, right_edge, 1072), scale=0.65, tag="arena_full")
        else:
            lines = self._recognize_roi(ref, (180, 60, 1820, 1072), scale=1.0, tag="arena_full")
        lines = _strip_own_overlay_lines(lines)
        raw_texts = tuple(txt for txt, _, _ in lines)
        joined = " ".join(_compact(t) for t in raw_texts)

        # Tavern Pass / Reward Track level-up reward popup (e.g. "等级121奖励！ 50 传统对战奖励！ 50金币"):
        # Check BEFORE ticket_entry so a free gold reward popup is dismissed cleanly instead of
        # tripping payment/active_run_guard protection.
        if is_pass_level_reward_popup(joined):
            return ArenaScreenPerception(
                screen="post_game",
                draft_phase="POST_GAME",
                action_point=(960, 540),
                raw_lines=raw_texts,
                note="识别到通行证/奖励路线升级奖励弹窗，点击继续关闭",
            )

        # Ready-Up Screen (already drafted 30-card deck ready to queue!):
        # Check BEFORE ticket_entry so a Ready-Up screen whose reward preview / HSBox panel
        # mentions "旅店通票" or "金币" NEVER gets misclassified as a ticket-purchase screen.
        # Strict veto: any shop/payment/Runestone modal keyword still routes to ticket_entry.
        pay_joined = joined.replace("免票入场", "")
        has_shop_modal_kw = any(
            k in pay_joined.lower()
            for k in (
                "符文石",
                "宝珠",
                "购买",
                "支付",
                "充值",
                "礼包",
                "合集",
                "战令",
                "人民币",
                "现金",
                "￥",
                "¥",
                "$",
                "150金币",
                "300金币",
                "扣费",
            )
        )
        has_ready_evidence = (
            "30/30" in joined
            or ("做好准备" in joined and any(k in joined for k in ("胜场", "查看套牌", "当前奖励等级", "失败", "放弃")))
            or (
                draft_mode_log == "ACTIVE_DRAFT_DECK"
                and any(k in joined for k in ("做好准备", "胜场", "查看套牌", "当前奖励等级", "放弃"))
            )
        )
        if (
            has_ready_evidence
            and not has_shop_modal_kw
            and menu_info.get("state") != "deck_select"
            and "选择套牌" not in joined
            and draft_mode_log != "REDRAFTING"
            and "选择英雄" not in joined
            and "选一张" not in joined
            and "选择一张" not in joined
        ):
            ready_start_pt: Optional[tuple[int, int]] = None
            for text, _, pt in lines:
                if _strip_edge_symbols(text) in ("开始", "開始", "开始对战", "Play") and pt[1] >= 720 and pt[0] >= 720:
                    ready_start_pt = pt
                    break
            if ready_start_pt is None and is_paddle:
                # Targeted tiny zoom-in on CN Ready-Up bottom-right "开始" button (<200ms)
                btn_lines = self._recognize_roi(ref, (1320, 720, 1640, 960), scale=1.5, tag="arena_ready_btn")
                for text, _, pt in btn_lines:
                    if _strip_edge_symbols(text) in ("开始", "開始", "开始对战", "Play") and pt[1] >= 720 and pt[0] >= 720:
                        ready_start_pt = pt
                        break
            if ready_start_pt is not None:
                return ArenaScreenPerception(
                    screen="ready_up",
                    draft_phase="READY_UP",
                    action_point=ready_start_pt,
                    raw_lines=raw_texts,
                    note="识别到竞技场备战界面（套牌已就绪，可点击开始对战）",
                )

        # Active-Draft Resume Hub (user already paid & drafted 1..29 cards, re-entered Arena from Main Menu):
        # The right-hand ticket inventory ALWAYS displays "0张通票 / 获取更多", while the bottom-right button
        # says "继续" alongside "当前游戏 / 查看套牌 / 放弃". Check BEFORE Rewards & ticket_entry so we click
        # "继续" to resume the unfinished draft and NEVER click "获取更多" to buy an extra ticket!
        has_active_run_landmarks = any(k in joined for k in ("当前游戏", "查看套牌", "放弃", "做好准备"))
        has_active_draft_log = draft_mode_log in ("DRAFTING", "REDRAFTING", "EDITING_DECK")
        has_active_any_log = draft_mode_log in ("DRAFTING", "REDRAFTING", "EDITING_DECK", "ACTIVE_DRAFT_DECK")
        if (
            (has_active_run_landmarks or has_active_draft_log)
            and not has_shop_modal_kw
            and menu_info.get("state") != "deck_select"
            and "选择套牌" not in joined
            and "选择英雄" not in joined
            and "选一张" not in joined
            and "选择一张" not in joined
            and "30/30" not in joined
        ):
            resume_pt: Optional[tuple[int, int]] = None
            for text, conf, pt in lines:
                if (
                    conf >= 0.45
                    and 1180 <= pt[0] <= 1760
                    and 680 <= pt[1] <= 950
                    and _strip_edge_symbols(text) in ("继续", "繼續", "继续选牌", "继续编辑", "继续游戏", "Resume")
                ):
                    resume_pt = pt
                    break
            if resume_pt is None and is_paddle and has_active_run_landmarks:
                btn_lines = self._recognize_roi(ref, (1300, 720, 1660, 950), scale=1.5, tag="arena_resume_btn")
                for text, conf, pt in btn_lines:
                    if (
                        conf >= 0.45
                        and 1180 <= pt[0] <= 1760
                        and 680 <= pt[1] <= 950
                        and _strip_edge_symbols(text) in ("继续", "繼續", "继续选牌", "继续编辑", "继续游戏", "Resume")
                    ):
                        resume_pt = pt
                        break
            if resume_pt is not None:
                return ArenaScreenPerception(
                    screen="resume_draft",
                    draft_phase="LOBBY",
                    action_point=resume_pt,
                    raw_lines=raw_texts,
                    note="识别到进行中的竞技场轮次，点击「继续」恢复选牌…",
                )

        # Rewards / Run Complete Screen: check BEFORE ticket_entry so opening a reward chest
        # that grants Gold ("55金币") or a Tavern Ticket ("旅店通票") is never misclassified
        # as a shop/ticket payment prompt! Any shop/entry/Runestone keyword strictly vetoes this branch.
        has_shop_veto = any(k in pay_joined.lower() for k in _REWARD_SHOP_VETO_KWS)
        not_draft_or_ready = (
            "选择英雄" not in joined
            and "选一张" not in joined
            and "选择一张" not in joined
            and "30/30" not in joined
            and "做好准备" not in joined
            and "当前奖励等级" not in joined
        )
        has_explicit_reward = any(k in joined for k in _REWARD_EXPLICIT_KWS)
        has_log_reward = (
            (draft_mode_log == "IN_REWARDS" or in_rewards_flow)
            and (
                any(k in joined for k in _REWARD_LOG_EVIDENCE_KWS)
                or bool(re.search(r"\d+\s*金币", pay_joined))
                or bool(re.search(r"x\s*\d+", pay_joined.lower()))
            )
        )
        if not_draft_or_ready and not has_shop_veto and (has_explicit_reward or has_log_reward):
            done_pt: Optional[tuple[int, int]] = None
            chest_pt: Optional[tuple[int, int]] = None
            for txt, _conf, pt in lines:
                stripped = _strip_edge_symbols(txt)
                if (
                    540 <= pt[0] <= 1380
                    and 420 <= pt[1] <= 980
                    and stripped in _REWARD_DONE_LABELS
                ):
                    done_pt = pt
                    break
                if (
                    480 <= pt[0] <= 1440
                    and 240 <= pt[1] <= 920
                    and any(k in _compact(txt) for k in _REWARD_CHEST_OPEN_KWS)
                ):
                    chest_pt = (960, 540)
            if done_pt is not None:
                reward_action = "click_done"
                act_pt = done_pt
                r_note = "识别到竞技场奖励结算「完成/领取」按钮"
            elif chest_pt is not None:
                reward_action = "open_chest"
                act_pt = chest_pt
                r_note = "识别到竞技场奖励宝箱，准备点击开启"
            else:
                reward_action = "open_boxes"
                act_pt = (960, 540)
                r_note = "识别到竞技场奖励界面，准备点击开启宝箱与奖励包"
            return ArenaScreenPerception(
                screen="rewards",
                draft_phase="REWARDS",
                action_point=act_pt,
                raw_lines=raw_texts,
                extra={"reward_action": reward_action},
                note=r_note,
            )

        # Payment evidence always vetoes background buttons, including generic modals.
        # Strip collectible card name "免票入场" (DMF_113) so drafting it never false-triggers ticket_entry.
        money = any(k in pay_joined for k in ("金币", "符文石", "购买", "支付", "充值"))
        if money or any(k in pay_joined for k in ("通票", "门票", "通行证", "入场", "扣费")):
            # Ironclad guard: if Arena.log or on-screen landmarks confirm an active run is ALREADY in progress
            # (e.g. unfinished 1..29 card draft lobby showing "0张通票 / 获取更多" on the side while "继续" fades in),
            # NEVER authorize clicking "获取更多" / "150金币" / "购买" / "入场"!
            if has_active_any_log or has_active_run_landmarks or "30/30" in joined:
                return ArenaScreenPerception(
                    screen="ticket_entry",
                    draft_phase="LOBBY",
                    raw_lines=raw_texts,
                    action_point=None,
                    note="检测到当前已有进行中的竞技场轮次，已禁止购票或重复消耗通票",
                    extra={"ticket_action": "active_run_guard", "gold_cost": None},
                )
            act_pt, ticket_act, gold_cost, ticket_note = self._resolve_ticket_action_from_lines(
                lines,
                pay_joined,
                target_mode=target_mode,
                ticket_flow_state=ticket_flow_state,
            )
            if (
                act_pt is None
                and ticket_act in ("blocked", "zero_tickets")
                and any(k in pay_joined for k in ("通票", "入场", "购买", "金币"))
            ):
                ticket_scale = 1.25 if is_paddle else 1.8
                sub_lines = self._recognize_roi(ref, (440, 260, 1780, 980), scale=ticket_scale, tag="arena_ticket_roi")
                if sub_lines:
                    seen_keys = {(_compact(t), pt[0] // 16, pt[1] // 16) for t, _c, pt in lines}
                    merged = list(lines)
                    for t, c, pt in sub_lines:
                        key = (_compact(t), pt[0] // 16, pt[1] // 16)
                        if key not in seen_keys:
                            seen_keys.add(key)
                            merged.append((t, c, pt))
                    if len(merged) > len(lines):
                        raw_texts = tuple(txt for txt, _, _ in merged)
                        merged_pay = " ".join(_compact(t) for t in raw_texts).replace("免票入场", "")
                        act_pt, ticket_act, gold_cost, ticket_note = self._resolve_ticket_action_from_lines(
                            merged,
                            merged_pay,
                            target_mode=target_mode,
                            ticket_flow_state=ticket_flow_state,
                        )
            return ArenaScreenPerception(
                screen="ticket_entry",
                draft_phase="LOBBY",
                raw_lines=raw_texts,
                action_point=act_pt,
                note=ticket_note,
                extra={"ticket_action": ticket_act, "gold_cost": gold_cost},
            )

        # Centered Main Menu scroll bounds (excludes right-side overlay sidebar x>=1580 and top headers)
        def _in_main_menu_scroll(pt: tuple[int, int]) -> bool:
            return 560 <= pt[0] <= 1360 and 220 <= pt[1] <= 780

        menu_center_labels = [
            _strip_edge_symbols(t)
            for t, _c, pt in lines
            if _in_main_menu_scroll(pt) and len(_strip_edge_symbols(t)) <= 8
        ]
        menu_center_joined = " ".join(menu_center_labels)

        # Startup / loading / CN health-advisory splash screen (must run BEFORE deck_select, because
        # "点击开始" contains "开始" and dark wooden tavern doors can trigger battle_entry's deck-slot heuristic).
        # Require centered lower-half bounds & concise label so overlay logs like 「点击「点击开始」」 at x~1700 never match.
        has_splash_text = any(k in joined for k in _STARTUP_SPLASH_KWS)
        splash_start_pt: Optional[tuple[int, int]] = None
        for txt, conf, pt in lines:
            ct_low = _compact(txt).lower()
            stripped_low = _strip_edge_symbols(txt).lower()
            if (
                conf >= 0.45
                and 520 <= pt[0] <= 1400
                and 620 <= pt[1] <= 1020
                and len(ct_low) <= 14
                and any(
                    stripped_low == k or ct_low == k or (len(stripped_low) <= 8 and k in stripped_low)
                    for k in _SPLASH_START_KWS
                )
            ):
                splash_start_pt = pt
                break
        if (has_splash_text or splash_start_pt is not None) and "传统对战" not in menu_center_joined and "竞技模式" not in menu_center_joined:
            if splash_start_pt is not None:
                return ArenaScreenPerception(
                    screen="loading",
                    action_point=splash_start_pt,
                    raw_lines=raw_texts,
                    note="识别到启动画面「点击开始」，正在进入主界面…",
                )
            return ArenaScreenPerception(
                screen="loading",
                raw_lines=raw_texts,
                note="炉石正在启动加载（健康游戏忠告），等待进入主界面…",
            )

        is_arena_draft_heading = (
            draft_mode_log == "DRAFTING"
            or any(k in joined for k in ("构筑套牌", "为你的套牌选择", "传说团队", "选择一张", "选一张", "选择英雄"))
        )
        if not is_arena_draft_heading and (menu_info.get("state") == "deck_select" or "选择套牌" in joined):
            return ArenaScreenPerception(screen="unknown", raw_lines=raw_texts, note="当前为天梯套牌选择页")

        for text, _, pt in lines:
            if _compact(text) in ("确认", "确定", "选择") and 560 <= pt[0] <= 1260 and 620 <= pt[1] <= 940:
                if ("选择英雄" in joined or "英雄技能" in joined or "包含卡牌" in joined) and "竞技场" not in joined:
                    is_leg_confirm = "包含卡牌" in joined
                    is_preview_modal = ("英雄技能" in joined) or is_leg_confirm
                    return ArenaScreenPerception(
                        screen="hero_confirm",
                        draft_phase="LEGENDARY_PACKAGE_PICK" if is_leg_confirm else "HERO_PICK",
                        action_point=pt,
                        raw_lines=raw_texts,
                        extra={"is_preview_modal": is_preview_modal},
                        note="识别到传说组合包确认按钮" if is_leg_confirm else "识别到英雄确认按钮",
                    )
                if _compact(text) in ("确认", "确定"):
                    return ArenaScreenPerception(screen="unknown", raw_lines=raw_texts, note="等待手动处理确认框")

        # Main Menu detection: restrict button coordinates & exact labels to the centered tavern scroll
        # so top-right sidebar text (e.g. "普通竞技场" / "点击「竞技模式」" at x~1660, y~92) can NEVER hijack clicks.
        ocr_main_menu = "传统对战" in menu_center_joined and any(
            k in menu_center_joined for k in ("竞技模式", "酒馆战棋", "其他模式", "其它模式", "乱斗模式")
        )
        if (menu_info.get("state") == "main_menu" and menu_trad_visible) or ocr_main_menu:
            arena_pt: Optional[tuple[int, int]] = None
            other_pt: Optional[tuple[int, int]] = None
            for txt, _conf, pt in lines:
                if not _in_main_menu_scroll(pt):
                    continue
                stripped = _strip_edge_symbols(txt)
                if stripped in ("竞技模式", "竞技场", "競技模式", "競技場"):
                    arena_pt = pt
                    break
                if stripped in ("其他模式", "其它模式"):
                    other_pt = pt
            resolved_pt = (
                arena_pt
                if arena_pt is not None
                else (MAIN_MENU_ARENA_POINT if menu_trad_visible else (other_pt or MAIN_MENU_ARENA_POINT))
            )
            return ArenaScreenPerception(
                screen="main_menu",
                draft_phase="LOBBY",
                action_point=resolved_pt,
                raw_lines=raw_texts,
                note="识别到主菜单，准备进入竞技模式",
            )

        # "其他模式" submenu where "竞技模式" is listed
        if ("竞技模式" in joined) and ("选择模式" in joined or "乱斗" in joined or "练习" in joined):
            for txt, _conf, pt in lines:
                if (
                    420 <= pt[0] <= 1500
                    and 180 <= pt[1] <= 860
                    and _strip_edge_symbols(txt) in ("竞技模式", "竞技场", "競技模式", "競技場")
                ):
                    return ArenaScreenPerception(
                        screen="main_menu",
                        draft_phase="LOBBY",
                        action_point=pt,
                        raw_lines=raw_texts,
                        note="识别到模式子菜单中的竞技模式入口",
                    )

        # Match the requested mode itself. The next action needs a fresh frame.
        joined_no_ug = joined.replace("地下竞技场", "").replace("地下竞技模式", "")
        has_normal_label = any(k in joined_no_ug for k in ("普通", "竞技场", "竞技模式"))
        if "地下" in joined and has_normal_label and "选择英雄" not in joined and "30/30" not in joined:
            wanted = "地下" if target_mode == "underground" else "普通"
            wanted_labels = (
                ("地下", "地下竞技场", "地下竞技模式")
                if target_mode == "underground"
                else ("普通", "普通竞技场", "普通竞技模式", "竞技场")
            )
            for text, _, pt in lines:
                ct = _compact(text)
                if ct in wanted_labels and 320 <= pt[0] <= 1560 and 160 <= pt[1] < 850:
                    return ArenaScreenPerception(
                        screen="mode_select", draft_phase="LOBBY", action_point=pt,
                        raw_lines=raw_texts, note=f"选择{wanted}竞技场",
                    )

        # 6) Underground Post-Loss Redraft Deck Edit (35 cut 5)
        if (
            draft_mode_log == "EDITING_DECK"
            or "编辑套牌" in joined
            or "移除5张" in joined
            or "35/30" in joined
            or ("移除" in joined and "完成" in joined and drafted_count > 30)
        ):
            cat = self.catalog
            deck_candidates: list[DraftCandidate] = []
            finish_pt: Optional[tuple[int, int]] = None
            slot_idx = 0
            for txt, _conf, pt in lines:
                ct = _compact(txt)
                if ct in ("完成", "确认", "确定", "保存") and pt[1] >= 800:
                    finish_pt = pt
                    continue
                if pt[0] >= 1320 and 80 <= pt[1] <= 930 and cat is not None:
                    hit = cat.resolve_arena_card(ct, hero_class=hero_class, pool_ids=pool_ids)
                    if hit is not None:
                        deck_candidates.append(
                            DraftCandidate(
                                slot=slot_idx,
                                card_id=hit.primary_id,
                                name_zh=hit.name,
                                hero_class=hit.card_class,
                                card_type=hit.card_type,
                                cost=hit.cost,
                                click_point=pt,
                            )
                        )
                        slot_idx += 1
            return ArenaScreenPerception(
                screen="redraft_cut",
                draft_phase="REDRAFT_CUT",
                candidates=tuple(deck_candidates),
                action_point=finish_pt,
                raw_lines=raw_texts,
                note=f"识别到战败重选编辑套牌页（可见卡组行 {len(deck_candidates)} 条）",
            )

        # A stale log or the shared ladder Start template alone cannot authorize matchmaking.
        has_ready_evidence = (
            "30/30" in joined
            or ("做好准备" in joined and any(k in joined for k in ("胜场", "查看套牌", "当前奖励等级", "失败")))
            or (
                draft_mode_log == "ACTIVE_DRAFT_DECK"
                and any(k in joined for k in ("胜场", "查看套牌", "当前奖励等级"))
            )
        )
        if (
            has_ready_evidence
            and draft_mode_log != "REDRAFTING"
            and "选择英雄" not in joined
            and "选一张" not in joined
            and "选择一张" not in joined
        ):
            for text, _, pt in lines:
                if _compact(text) in ("开始", "開始", "开始对战", "Play") and pt[1] >= 720 and pt[0] >= 720:
                    return ArenaScreenPerception(
                        screen="ready_up", draft_phase="READY_UP", action_point=pt,
                        raw_lines=raw_texts, note="识别到竞技场备战界面（套牌已就绪，可点击开始对战）",
                    )

        # Visual fallback for hero class (bottom-left portrait banner) & drafted count (bottom-right N/30)
        # so resuming after Ctrl+Q works seamlessly even if Arena.log hasn't flushed or wasn't enabled yet.
        detected_hero_class = ""
        if not hero_class and self.catalog is not None:
            for txt, _conf, (cx, cy) in lines:
                if 360 <= cx <= 740 and 770 <= cy <= 960:
                    cls = self.catalog.resolve_hero_class(txt)
                    if cls:
                        detected_hero_class = cls
                        break
        eff_hero_class = hero_class or detected_hero_class

        detected_drafted_count = 0
        for txt, _conf, (cx, cy) in lines:
            if cx >= 1320 and cy >= 780:
                m_cnt = re.fullmatch(r"(\d{1,2})/30", _compact(txt))
                if m_cnt:
                    detected_drafted_count = int(m_cnt.group(1))
                    break
        eff_drafted_count = max(drafted_count, detected_drafted_count)

        # Post-game victory / defeat / XP / quest "点击继续" screen (y~1008..1050 in 1920x1080):
        # Classify explicitly so both `_dismiss_post_game_to_arena()` AND the main loop can advance
        # back to Arena Ready-Up / Rewards (including after resuming automation mid-settlement).
        if not has_shop_modal_kw and not is_arena_draft_heading and not has_ready_evidence:
            has_postgame_continue = any(
                420 <= pt[0] <= 1500
                and pt[1] >= 720
                and any(
                    k in _compact(t).lower()
                    for k in ("点击继续", "點擊繼續", "点击屏幕", "点击任意", "任意位置", "点按任意", "clicktocontinue", "taptocontinue")
                )
                for t, _c, pt in lines
            )
            has_postgame_banner = any(
                420 <= pt[0] <= 1500
                and 180 <= pt[1] <= 860
                and any(
                    k in _compact(t)
                    for k in ("战败", "戰敗", "胜利", "勝利", "平局", "任务完成", "奖励路线", "等级提升")
                )
                for t, _c, pt in lines
            )
            if has_postgame_continue or has_postgame_banner:
                return ArenaScreenPerception(
                    screen="post_game",
                    draft_phase="POST_GAME",
                    action_point=(960, 650),
                    raw_lines=raw_texts,
                    note="识别到对局结算界面「点击继续」，点击推进返回竞技场…",
                )

        # 8) Hero Pick (3 Heroes)
        if "选择英雄" in joined or (not eff_hero_class and eff_drafted_count == 0):
            hero_cands = self._extract_three_hero_candidates(ref, lines)
            if len(hero_cands) == 3 or ("选择英雄" in joined and len(hero_cands) >= 2):
                return ArenaScreenPerception(
                    screen="hero_pick",
                    draft_phase="HERO_PICK",
                    candidates=tuple(hero_cands),
                    raw_lines=raw_texts,
                    note=f"识别到选英雄界面（{' / '.join(c.name_zh for c in hero_cands)}）",
                )

        # 9) Card Pick / Legendary Package Group Pick (3 Cards)
        # Skip 3-card OCR repair passes when Arena.log confirms we already have an active 30-card deck
        # and there is no draft heading (prevents wasting ~6s scanning post-game battle boards).
        if draft_mode_log == "ACTIVE_DRAFT_DECK" and not is_arena_draft_heading:
            return ArenaScreenPerception(
                screen="unknown",
                raw_lines=raw_texts,
                note="已有完整套牌，等待返回竞技场备战界面…",
            )
        hsbox_pick_rates = _extract_hsbox_pick_rates(lines)
        if (
            is_paddle
            and len(hsbox_pick_rates) < 3
            and (
                is_arena_draft_heading
                or draft_mode_log in ("DRAFTING", "REDRAFTING")
                or any(k in joined for k in ("选择率", "选取率", "传说团队", "构筑套牌"))
            )
            and not has_shop_modal_kw
            and not has_ready_evidence
            and "选择英雄" not in joined
        ):
            plaque_lines = self._recognize_roi(ref, (380, 575, 1210, 725), scale=1.0, tag="hsbox_pickrate")
            plaque_rates = _extract_hsbox_pick_rates(plaque_lines)
            if len(plaque_rates) > len(hsbox_pick_rates):
                hsbox_pick_rates = plaque_rates

        card_cands = self._extract_three_card_candidates(
            ref,
            lines,
            hero_class=eff_hero_class,
            drafted_count=eff_drafted_count,
            pool_ids=pool_ids,
            package_lookup=package_lookup,
            allow_repair_pass=not skip_card_repair,
            is_draft_hint=is_arena_draft_heading,
        )
        if len(card_cands) == 3:
            is_legendary_group = (
                "传说团队" in joined
                or any(bool(c.package_card_ids) for c in card_cands)
                or (eff_drafted_count == 0 and self._any_legendary(card_cands))
            )
            if draft_mode_log == "REDRAFTING":
                phase: DraftPhase = "REDRAFT_PICK"
                scr = "card_pick"
            elif is_legendary_group:
                phase = "LEGENDARY_PACKAGE_PICK"
                scr = "legendary_pick"
            else:
                phase = "CARD_PICK"
                scr = "card_pick"
            extra_meta: dict[str, Any] = {}
            if detected_hero_class:
                extra_meta["detected_hero_class"] = detected_hero_class
            if detected_drafted_count > 0:
                extra_meta["detected_drafted_count"] = detected_drafted_count
            if hsbox_pick_rates:
                extra_meta["hsbox_pick_rates"] = hsbox_pick_rates
            return ArenaScreenPerception(
                screen=scr,
                draft_phase=phase,
                candidates=tuple(card_cands),
                raw_lines=raw_texts,
                extra=extra_meta,
                note=f"识别到{'传说组合包' if is_legendary_group else '卡牌'}三选一（{' / '.join(c.name_zh for c in card_cands)}）",
            )

        unknown_extra: dict[str, Any] = {}
        if hsbox_pick_rates:
            unknown_extra["hsbox_pick_rates"] = hsbox_pick_rates
        return ArenaScreenPerception(
            screen="unknown",
            raw_lines=raw_texts,
            extra=unknown_extra,
            note=f"暂未匹配明确竞技场阶段（已识别 {len(card_cands)}/3 张候选卡）",
        )

    def _any_legendary(self, cands: list[DraftCandidate]) -> bool:
        cat = self.catalog
        if cat is None:
            return False
        raw_db = cat.raw_cards_dict()
        return any(str((raw_db.get(c.card_id) or {}).get("rarity") or "").upper() == "LEGENDARY" for c in cands)

    def _extract_three_hero_candidates(
        self,
        ref_frame: Any,
        lines: list[tuple[str, float, tuple[int, int]]],
    ) -> list[DraftCandidate]:
        cat = self.catalog
        if cat is None:
            return []
        by_slot: dict[int, DraftCandidate] = {}
        for txt, _conf, (cx, cy) in lines:
            if not (220 <= cy <= 780):
                continue
            slot = _slot_for_x(cx)
            if slot is None or slot in by_slot:
                continue
            cls = cat.resolve_hero_class(txt)
            if cls:
                by_slot[slot] = DraftCandidate(
                    slot=slot,
                    card_id=cls,
                    name_zh=class_label(cls),
                    hero_class=cls,
                    card_type="HERO",
                    click_point=(cx, 365),
                )

        # Targeted 2x upscaled ROI repair for any missing hero banner slot
        if 1 <= len(by_slot) < 3:
            for slot in range(3):
                if slot in by_slot:
                    continue
                x0, x1 = SLOT_COLUMNS[slot]
                sub_lines = self._recognize_roi(ref_frame, (x0, 360, x1, 740), scale=1.8, tag=f"arena_hero_s{slot}")
                for txt, _conf, (scx, _scy) in sub_lines:
                    cls = cat.resolve_hero_class(txt)
                    if cls:
                        by_slot[slot] = DraftCandidate(
                            slot=slot,
                            card_id=cls,
                            name_zh=class_label(cls),
                            hero_class=cls,
                            card_type="HERO",
                            click_point=(scx, 365),
                        )
                        break

        return [by_slot[s] for s in sorted(by_slot)]

    def _extract_three_card_candidates(
        self,
        ref_frame: Any,
        lines: list[tuple[str, float, tuple[int, int]]],
        *,
        hero_class: str,
        pool_ids: Optional[frozenset[str]],
        package_lookup: Optional[Callable[[str], tuple[str, ...]]],
        allow_repair_pass: bool,
        drafted_count: int = 0,
        is_draft_hint: bool = False,
    ) -> list[DraftCandidate]:
        cat = self.catalog
        if cat is None:
            return []

        raw_db = cat.raw_cards_dict()
        pool = pool_ids or frozenset()
        hero_cls_upper = str(hero_class or "").strip().upper()
        skip_ui_tokens = frozenset({"选择英雄", "竞技模式", "普通", "地下", "确认", "确定", "开始", "构筑套牌"})

        def _pick_best_title_hit(
            cand_lines: list[tuple[str, float, tuple[int, int]]],
        ) -> Optional[tuple[Any, tuple[int, int]]]:
            """Rank title-zone OCR lines so card ribbons (y~355..475) always beat body text or bottom tags."""
            best: Optional[tuple[tuple[int, int, int, int, int, float], Any, tuple[int, int]]] = None
            for txt, conf, (cx, cy) in cand_lines:
                # Bottom spell-school / minion-tribe badges sit around y=525..585; never match titles past y=515.
                if not (180 <= cy <= 515):
                    continue
                ct = _compact(txt)
                if len(ct) < 2 or ct in skip_ui_tokens:
                    continue
                norm_ct = normalize_card_name(ct)
                # Standalone keyword words that also happen to be card names (风怒/冲锋/沉默) below y=465 are body text.
                if cy >= 465 and norm_ct in ARENA_NON_TITLE_TAGS:
                    continue
                hit = cat.resolve_arena_card(ct, hero_class=hero_cls_upper, pool_ids=pool_ids)
                if hit is None or hit.card_type == "HERO_POWER":
                    continue
                in_primary_band = 1 if (315 <= cy <= 480) else 0
                is_exact = 1 if norm_ct == normalize_card_name(hit.name) else 0
                class_ok = (
                    1
                    if (
                        not hero_cls_upper
                        or any(
                            card_eligible_for_hero_class(
                                raw_db.get(cid) or {"cardClass": hit.card_class},
                                hero_cls_upper,
                            )
                            for cid in hit.ids
                        )
                    )
                    else 0
                )
                in_pool = 1 if (pool and any(cid in pool for cid in hit.ids)) else 0
                rank = (in_primary_band, is_exact, class_ok, in_pool, -abs(cy - 420), float(conf))
                click_pt = (cx, max(410, min(500, cy)))
                if best is None or rank > best[0]:
                    best = (rank, hit, click_pt)
            if best is None:
                return None
            return best[1], best[2]

        main_hits: dict[int, tuple[Any, tuple[int, int]]] = {}
        sub_pkg_hits: dict[int, list[str]] = {0: [], 1: [], 2: []}
        slot_title_lines: dict[int, list[tuple[str, float, tuple[int, int]]]] = {0: [], 1: [], 2: []}
        slot_body_lines: dict[int, list[tuple[int, int, str]]] = {0: [], 1: [], 2: []}

        for txt, conf, (cx, cy) in lines:
            slot = _slot_for_x(cx)
            if slot is None:
                continue
            ct = _compact(txt)
            if len(ct) < 2 or ct in skip_ui_tokens:
                continue
            if 180 <= cy <= 635:
                if 180 <= cy <= 515:
                    slot_title_lines[slot].append((txt, conf, (cx, cy)))
                if 420 <= cy <= 575:
                    slot_body_lines[slot].append((cy, cx, ct))
            elif drafted_count == 0 and 635 < cy <= 910:
                hit = cat.resolve_arena_card(ct, hero_class=hero_cls_upper, pool_ids=pool_ids)
                if hit is not None and len(sub_pkg_hits[slot]) < 3:
                    sub_pkg_hits[slot].append(hit.primary_id)

        for slot in range(3):
            picked = _pick_best_title_hit(slot_title_lines[slot])
            if picked is not None:
                main_hits[slot] = picked

        # Pass 1b: match card body description text when curved name ribbons are missed by OCR
        if len(main_hits) < 3 and hasattr(cat, "resolve_arena_card_by_body"):
            for slot in range(3):
                if slot in main_hits:
                    continue
                body_items = sorted(slot_body_lines[slot], key=lambda item: (item[0] // 14, item[1]))
                if not body_items:
                    continue
                body_joined = "".join(item[2] for item in body_items)
                hit = cat.resolve_arena_card_by_body(body_joined, hero_class=hero_cls_upper, pool_ids=pool_ids)
                if hit is not None and hit.card_type != "HERO_POWER":
                    avg_x = int(round(sum(item[1] for item in body_items) / len(body_items)))
                    main_hits[slot] = (hit, (avg_x, 425))

        # Pass 2: targeted 2x upscaled ROI repair on any missing slot.
        # Crop with generous horizontal margin around SLOT_COLUMNS so full curved titles (e.g. Slot 2 center ~1064)
        # are never clipped, then strictly filter line centers back to [x0, x1) so neighbors cannot bleed in.
        # Skip when PaddleOCR saw 0 card titles AND 0 card body text across all 3 columns (mid-swap animation!).
        has_any_body_text = any(bool(slot_body_lines[s]) for s in range(3))
        if (
            allow_repair_pass
            and len(main_hits) < 3
            and (len(main_hits) >= 1 or (is_draft_hint and (not self._is_paddle_ocr() or has_any_body_text)))
        ):
            for slot in range(3):
                if slot in main_hits:
                    continue
                x0, x1 = SLOT_COLUMNS[slot]
                crop_roi = (max(320, x0 - 25), 235, min(1355, x1 + 25), 625)
                sub_lines = [
                    item
                    for item in self._recognize_roi(ref_frame, crop_roi, scale=2.0, tag=f"arena_card_s{slot}")
                    if x0 <= item[2][0] < x1
                ]
                picked = _pick_best_title_hit(sub_lines)
                if picked is not None:
                    main_hits[slot] = picked
                    continue
                sub_bodies: list[tuple[int, int, str]] = []
                for txt, _conf, (cx, cy) in sub_lines:
                    ct = _compact(txt)
                    if len(ct) >= 2 and 420 <= cy <= 575:
                        sub_bodies.append((cy, cx, ct))
                if sub_bodies and hasattr(cat, "resolve_arena_card_by_body"):
                    sub_bodies.sort(key=lambda item: (item[0] // 14, item[1]))
                    hit = cat.resolve_arena_card_by_body(
                        "".join(item[2] for item in sub_bodies),
                        hero_class=hero_cls_upper,
                        pool_ids=pool_ids,
                    )
                    if hit is not None and hit.card_type != "HERO_POWER":
                        avg_x = int(round(sum(item[1] for item in sub_bodies) / len(sub_bodies)))
                        main_hits[slot] = (hit, (avg_x, 425))
                        continue

                # Pass 2b: tight 2.5x title-ribbon rescue (with CLAHE retry when artwork hides short curved titles
                # such as 「图腾魔像」 whose 3-char body 「过载：(1)」 cannot use body-text fallback).
                title_roi = (max(320, x0 - 15), 345, min(1355, x1 + 15), 475)
                ribbon_lines = [
                    item
                    for item in self._recognize_roi(ref_frame, title_roi, scale=2.5, tag=f"arena_title_s{slot}")
                    if x0 <= item[2][0] < x1
                ]
                picked = _pick_best_title_hit(ribbon_lines)
                if picked is not None:
                    main_hits[slot] = picked
                    continue
                if not ribbon_lines:
                    clahe_lines = [
                        item
                        for item in self._recognize_roi(
                            ref_frame,
                            title_roi,
                            scale=2.5,
                            tag=f"arena_title_s{slot}_clahe",
                            enhance_contrast=True,
                        )
                        if x0 <= item[2][0] < x1
                    ]
                    picked = _pick_best_title_hit(clahe_lines)
                    if picked is not None:
                        main_hits[slot] = picked

        result: list[DraftCandidate] = []
        for slot in sorted(main_hits):
            hit, click_pt = main_hits[slot]
            is_leg = str((raw_db.get(hit.primary_id) or {}).get("rarity") or "").upper() == "LEGENDARY"
            pkg_ids: tuple[str, ...] = ()
            if drafted_count == 0 and package_lookup is not None:
                for cand_cid in hit.ids:
                    looked = package_lookup(cand_cid)
                    if looked:
                        pkg_ids = tuple(looked)
                        break
            if drafted_count == 0 and is_leg and not pkg_ids and sub_pkg_hits[slot]:
                pkg_ids = tuple(sub_pkg_hits[slot][:3])
            pkg_names = tuple(
                str((raw_db.get(pid) or {}).get("name") or pid)
                for pid in pkg_ids
            )
            result.append(
                DraftCandidate(
                    slot=slot,
                    card_id=hit.primary_id,
                    name_zh=hit.name,
                    hero_class=hit.card_class,
                    card_type=hit.card_type,
                    cost=hit.cost,
                    package_card_ids=pkg_ids,
                    package_names_zh=pkg_names,
                    click_point=click_pt,
                )
            )
        return result
