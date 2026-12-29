# -*- coding: utf-8 -*-
"""盒子推荐的非 OCR 读取路径（CEF DevTools 读覆盖层 DOM 文本）。

结构（方案 §6.3）：

* :class:`BoxDomSource`：选页 → 连页面 WebSocket → ``Runtime.evaluate`` 读文字。
  对外**永不抛异常**，读不到就返回空串并记 ``last_error``；连接失败后按
  ``retry_seconds`` 退避（不 sleep，避免阻塞主循环超过一次）。
* :class:`BoxApiRecommendationReader`：``read``/``read_frame`` 先走 DOM
  （双读一致闸门 → ``clean_dom_text`` → hints → ``text_normalizer``），
  命中则自己构造 ``OcrEvidence``；未命中回退 OCR reader。

与参考 zip 实现（``.tmp-boxapi``）的五处关键差异：
① ``backend`` 永远委托 ``fallback.backend``（不能返回 None，FSM 有 4 处直调
  ``backend.recognize``）；
② 没有可用文本时抛 ``OcrRejectedError("recommendation_not_stable", (None,))``，
  保住 FSM 的“推荐不稳定”诊断分支；
③ 文本先过 :func:`clean_dom_text`（行内空格/序号/胜率装饰）；
④ 选页先按「盒子覆盖层」URL 精确匹配，再按动作词打分；
⑤ 稳定性闸门：连续两次归一化文本一致才算命中（间隔 ``stable_interval_seconds``，
  默认 0.12s）；不稳定时最多采样 ``stable_attempts`` 次（默认 4），把回合首帧
  的重绘抖动消化在 reader 内部。
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

from hpc_operator.core.adapters.legacy.evidence import OcrEvidence, OcrLine
from hpc_operator.perception.print_info import warn_print

from hpc_strategies.hsbox.box_api.devtools import (
    DEFAULT_EXPRESSION,
    DEFAULT_PORT,
    TRACKER_STATE_EXPRESSION,
    DevToolsSocket,
    is_box_page,
    list_pages,
)
from hpc_strategies.hsbox.box_api.dom_text import clean_dom_text
from hpc_strategies.hsbox.box_api.fields import (
    parse_ai_win_rate,
    parse_deck_cards,
    parse_deck_counter,
    parse_graveyard_cards,
    parse_home_rank,
    parse_home_stats,
    parse_tracker_state_json,
)
from hpc_strategies.hsbox.ocr.stable_reader import OcrRejectedError

# 选页后给页面文本打分用的“动作词”：命中的越多越像对局面板。
ACTION_HINTS = (
    "号位", "结束回合", "使用英雄技能", "保留全部卡牌", "回溯", "维持",
    "拼装", "目标是", "选择卡牌", "个选项",
)

# 对局推荐面板的“必须命中”词（FSM 传给 reader 做闸门）：命中任一才算读到对局
# 推荐，否则当作面板不在场/不是推荐页。
# 英雄攻击必须单列：盒子写的是「操作我方英雄攻击 / 目标是对方英雄」，英雄不在
# 场面号位上，整段文本没有任何「号位」，旧词表会把它当非推荐页丢掉
# （2026-11-14 报障：候选页 ladder-opp:81字(hint=0,score=1) → 「DOM 没读到
# 推荐文本」，纯 DOM 模式于是永远不执行英雄攻击）。
BATTLE_REQUIRED_HINTS = (
    "号位", "结束回合", "使用英雄技能", "保留全部卡牌", "回溯", "维持",
    "拼装", "攻击", "个选项", "选择卡牌",
)

# 覆盖层网页的 URL 特征（方案 §5.1 硬问题④）。
_OVERLAY_HOST = "hs-web-embed.lushi.163.com"
_OVERLAY_PATH = "client-jipaiqi"
# 盒子推荐面板明确提示当前版本/当前局面未适配时的文案特征。
_UNSUPPORTED_HINTS = ("暂未适配", "暂不支持", "未适配当前版本")

# 单页最多回传的文本长度，防止异常页面拖垮主循环。
_MAX_TEXT = 20000

# 双读闸门 / 单次读取的缺省值（config 未给时用）。
_DEFAULT_STABLE_INTERVAL = 0.12
_DEFAULT_READ_TIMEOUT = 1.5
# 一次 ``_read_stable`` 最多采样几次（含第一次）：第 2 次起与上一次比较，
# 连续两次一致即命中。回合首帧重绘时「单次双读」必然漏掉一次，把抖动
# 消化在 reader 内部（4 次采样 = 最多 3×0.12s≈0.36s），别让它冒成 FSM 的重试。
_DEFAULT_STABLE_ATTEMPTS = 4
# 非 OCR 模式把 DOM 读到的推荐记进浮窗旁路的 tag（log_overlay 映射成「盒子推荐」）。
_DOM_STATUS_TAG = "recommendation"


def _config_value(config, key: str, default):
    """从 config 上找 ``box_dom`` 里的数值；找不到返回 default。

    兼容三种写法：``config.box_dom`` 是 dict、是带同名属性的对象，或
    ``config.box_dom_settings()`` 返回 dict（FSM 正常会显式传参，这里只是兜底）。
    """
    if config is None:
        return default
    holder = getattr(config, "box_dom", None)
    if isinstance(holder, dict):
        value = holder.get(key)
        if value is not None:
            return value
    elif holder is not None:
        value = getattr(holder, key, None)
        if value is not None:
            return value
    getter = getattr(config, "box_dom_settings", None)
    if callable(getter):
        try:
            settings = getter()
        except Exception:
            return default
        if isinstance(settings, dict) and settings.get(key) is not None:
            return settings[key]
    return default


def _non_negative_float(value, default: float) -> float:
    """浮点归一到 ``>= 0``；坏值/NaN 回退默认。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    if number != number or number < 0:
        return float(default)
    return number


def _positive_float(value, default: float) -> float:
    """浮点归一到 ``> 0``；坏值/NaN/非正数回退默认。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    if number != number or number <= 0:
        return float(default)
    return number


def _positive_int(value, default: int) -> int:
    """整数归一到 ``>= 1``；坏值/非正数回退默认。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return int(default)
    return number if number >= 1 else int(default)


def _page_priority(url: str) -> int:
    """页面优先级：0 = 盒子覆盖层，数字越小越优先。"""
    text = (url or "").lower()
    if _OVERLAY_HOST in text and _OVERLAY_PATH in text:
        return 0
    if "battle" in text:
        return 1
    if "jipaiqi" in text:
        return 2
    if "embed" in text:
        return 3
    return 9


def _action_score(text: str) -> int:
    """页面文本里动作词命中次数（越多越像对局面板）。"""
    return sum(text.count(hint) for hint in ACTION_HINTS)


class BoxDomSource:
    """从盒子 CEF 页面读 DOM 文本；线程安全，对外不抛异常。"""

    def __init__(self, host: str = "127.0.0.1", port=None,
                 timeout: float = 0.8, clock=time.time,
                 retry_seconds: float = 8.0, rescan_seconds: float = 2.0,
                 expression: str | None = None):
        self.host = host
        default_port = os.environ.get("HS_BOX_DOM_PORT") or DEFAULT_PORT
        try:
            self.port = int(port if port is not None else default_port)
        except (TypeError, ValueError):
            self.port = DEFAULT_PORT
        self.timeout = float(timeout or 0.8)
        self.retry_seconds = float(retry_seconds)
        self.rescan_seconds = float(rescan_seconds)
        self.expression = expression or DEFAULT_EXPRESSION
        self._clock = clock
        self._lock = threading.Lock()
        self._pages: list[dict] = []
        self._pages_at = 0.0
        self._next_probe = 0.0
        # 诊断用：最近一次失败原因 / 最近一次读到文字的页面 URL / CDP 健康统计。
        self.last_error = ""
        self.last_page_url = ""
        self.last_candidates: list[tuple[str, int, int, int]] = []
        self.last_unsupported_text = ""
        self.consecutive_failures: int = 0
        self.total_failures: int = 0
        self.failed_since: float = 0.0
        self.last_success_at: float = 0.0

    # ---------------------------------------------------------------- 外部接口
    def read_text(self, prefer_hints=()) -> str:
        """读当前推荐文本；读不到返回空串（永不抛异常）。

        ``prefer_hints`` 用来在多个盒子页面里挑「当前阶段该看的那一页」：
        命中这些词的页面优先（例如换牌阶段含「替换」的页），命中数相同再按
        动作词打分。盒子不同阶段会换页/换面板，只按动作词打分容易挑错页。
        """
        with self._lock:
            now = self._clock()
            if now < self._next_probe:
                return ""
            try:
                pages = self._page_list(now)
            except Exception as exc:          # 端口没开/页面列表读不到
                self._register_failure(exc, now)
                return ""

            hints = tuple(hint for hint in (prefer_hints or ()) if hint)
            best_text = ""
            best_key = (0, 0)                 # (prefer 命中数, 动作词得分)
            evaluated = 0
            last_exc = None
            unsupported_text = ""
            candidates: list[tuple[str, int, int, int]] = []
            for page in pages:
                try:
                    text = self._evaluate_page(page, now)
                except Exception as exc:      # 单页读失败：换下一页
                    last_exc = exc
                    continue
                evaluated += 1
                if not text:
                    continue
                hits = sum(text.count(hint) for hint in hints)
                score = _action_score(text)
                page_url = str(page.get("url", "") or "")
                candidates.append(
                    (page_url, len(text), hits, score))
                if (
                    score == 0
                    and not unsupported_text
                    and (_OVERLAY_PATH in page_url.lower() or "jipaiqi" in page_url.lower())
                    and any(marker in text for marker in _UNSUPPORTED_HINTS)
                ):
                    unsupported_text = text[:160]
                if (hits, score) > best_key:
                    best_text, best_key = text, (hits, score)
                    self.last_page_url = page_url
                    if hits >= 1 and score >= 3:   # 已命中阶段词且像对局面板
                        break
            self.last_candidates = candidates[:8]
            if best_key[1]:
                self._mark_cdp_alive(now)
                self.last_unsupported_text = ""
                return best_text[:_MAX_TEXT]
            self.last_unsupported_text = unsupported_text
            if evaluated > 0:
                # 调试端口已正常响应（只是当前面板暂时无动作词或提示未适配）。
                self._mark_cdp_alive(now)
            elif last_exc is not None:
                # 有页面但一条都没读通：当作连接失败，退避，别每秒重连。
                self._register_failure(last_exc, now)
            return ""

    def snapshot_pages(self) -> list[tuple[str, str]]:
        """诊断用：把当前所有页面的 (url, innerText) 读一遍（不缓存、不抛异常）。"""
        result: list[tuple[str, str]] = []
        with self._lock:
            try:
                pages = self._page_list(self._clock())
            except Exception:
                return result
            for page in pages:
                url = str(page.get("url") or "")
                try:
                    text = self._evaluate_page(page, self._clock())
                except Exception as exc:
                    text = "ERR: {}".format(exc)
                result.append((url, text or ""))
        return result

    def read_page_text(self, url_part: str, exclude=()) -> str:
        """读「URL 里含 ``url_part``」的那一页的 innerText（读不到返回空串）。

        与 :meth:`read_text` 的区别：这里**不按动作词打分选页**，而是按 URL 精确
        找一个已知页面（例如 ``winrate-predict`` / ``client-home``），供 AI 胜率、
        段位这类「只在某一页才有」的字段使用。``exclude`` 用来排除形近 URL
        （``ladder`` 不能命中 ``ladder-opp``）。
        """
        return self.evaluate_page(url_part, self.expression, exclude=exclude)

    def evaluate_page(self, url_part: str, expression: str, exclude=()) -> str:
        """对「URL 里含 ``url_part``」的页面执行指定 JS 表达式，返回字符串结果。"""
        needle = str(url_part or "").strip().lower()
        if not needle or not expression:
            return ""
        excluded = tuple(str(item).lower() for item in (exclude or ()) if item)
        with self._lock:
            now = self._clock()
            if now < self._next_probe:
                return ""
            try:
                pages = self._page_list(now)
            except Exception as exc:
                self._register_failure(exc, now)
                return ""
            for page in pages:
                url = str(page.get("url") or "")
                lower = url.lower()
                if needle not in lower or any(item in lower for item in excluded):
                    continue
                try:
                    text = self._evaluate_page(page, now, expression=expression)
                except Exception:
                    continue
                if text:
                    self.last_page_url = url
                    self._mark_cdp_alive(now)
                    return text[:_MAX_TEXT]
            return ""

    def is_cdp_persistently_unavailable(
        self,
        *,
        min_seconds: float = 60.0,
        min_failures: int = 4,
    ) -> bool:
        """Return True when CDP has been failing continuously beyond both thresholds."""
        with self._lock:
            if self.consecutive_failures < max(1, int(min_failures)):
                return False
            if self.failed_since <= 0.0:
                return False
            return (self._clock() - self.failed_since) >= float(min_seconds)

    # ---------------------------------------------------------------- 内部实现
    def _mark_cdp_alive(self, now: float) -> None:
        self._next_probe = 0.0
        self.last_error = ""
        self.consecutive_failures = 0
        self.failed_since = 0.0
        self.last_success_at = now

    def _register_failure(self, exc: Exception, now: float) -> None:
        self.last_error = str(exc) or type(exc).__name__
        self.consecutive_failures += 1
        self.total_failures += 1
        if self.failed_since <= 0.0:
            self.failed_since = now
        if self.retry_seconds <= 0:
            backoff = 0.0
        else:
            # 渐进退避：首错 2s -> 二错 4s -> 三错及以上封顶 retry_seconds(默认 8s)，
            # 避免单次换牌/开局抖动就把 DOM 封死 8 秒并迫使整回合退化为 OCR。
            step = 2.0 * (2 ** min(self.consecutive_failures - 1, 2))
            backoff = min(self.retry_seconds, step)
        self._next_probe = now + backoff
        self._pages = []
        self._pages_at = 0.0

    def _page_list(self, now: float) -> list[dict]:
        """页面列表带短缓存；按覆盖层 URL 优先级排序。"""
        if not self._pages or now - self._pages_at >= self.rescan_seconds:
            pages = list_pages(self.host, self.port, timeout=self.timeout)
            pages = [page for page in pages
                     if is_box_page(page, self.port)]
            pages.sort(key=lambda page: _page_priority(page.get("url", "")))
            self._pages = pages
            self._pages_at = now
        return list(self._pages)

    def _evaluate_page(self, page: dict, now: float, expression: str | None = None) -> str:
        """连一个页面 target，执行一次 JS 表达式（默认读 DOM 文本）。"""
        ws_url = str(page.get("webSocketDebuggerUrl") or "")
        if not ws_url:
            return ""
        if now < self._next_probe:            # 另一个页面刚失败：先不重试
            return ""
        client = DevToolsSocket(ws_url, timeout=self.timeout)
        try:
            return client.evaluate(expression or self.expression, timeout=self.timeout) or ""
        finally:
            client.close()


class BoxApiRecommendationReader:
    """盒子 API 推荐 reader：DOM 优先，失败/不稳定回退 OCR。

    FSM 接线（契约）：

        reader = BoxApiRecommendationReader(
            recommendation_config, fallback=ocr_reader,
            port=box_dom["port"],
            text_normalizer=parser.normalize_action_text,
            required_hints=(...),
            stable_interval_seconds=box_dom["stable_interval_seconds"],
            read_timeout_seconds=box_dom["read_timeout_seconds"],
        )
    """

    def __init__(self, config, fallback, *, port=None, clock=time.time,
                 text_normalizer=None, source=None, required_hints=(),
                 stable_interval_seconds=None, read_timeout_seconds=None,
                 stable_attempts=None, allow_ocr_fallback: bool = True,
                 skip_cold_ocr_fallback: bool = False):
        if fallback is None:
            raise ValueError("box reader 必须传 OCR fallback reader")
        self.config = config
        self.fallback = fallback
        self.text_normalizer = text_normalizer
        self.allow_ocr_fallback = bool(allow_ocr_fallback)
        self.skip_cold_ocr_fallback = bool(skip_cold_ocr_fallback)
        self.required_hints = tuple(
            hint for hint in (required_hints or ()) if hint)
        self._clock = clock
        self._logged_error = ""

        if stable_interval_seconds is None:
            stable_interval_seconds = _config_value(
                config, "stable_interval_seconds", _DEFAULT_STABLE_INTERVAL)
        self.stable_interval = _non_negative_float(
            stable_interval_seconds, _DEFAULT_STABLE_INTERVAL)

        if stable_attempts is None:
            stable_attempts = _config_value(
                config, "stable_attempts", _DEFAULT_STABLE_ATTEMPTS)
        self.stable_attempts = _positive_int(
            stable_attempts, _DEFAULT_STABLE_ATTEMPTS)

        if read_timeout_seconds is None:
            read_timeout_seconds = _config_value(
                config, "read_timeout_seconds", _DEFAULT_READ_TIMEOUT)
        read_timeout = _positive_float(
            read_timeout_seconds, _DEFAULT_READ_TIMEOUT)

        if port is None:                      # FSM 会显式传；这里兜底 config
            port = _config_value(config, "port", None)
        self.source = source if source is not None else BoxDomSource(
            port=port, timeout=read_timeout, clock=clock)

    # ---------------------------------------------------------------- 委托接口
    @property
    def backend(self):
        """FSM 有 4 处直调 ``backend.recognize``，必须始终是 OCR backend。"""
        return self.fallback.backend

    def clear_cache(self) -> None:
        """缓存清理由 OCR 侧负责（DOM 侧没有跨帧缓存）。"""
        clear = getattr(self.fallback, "clear_cache", None)
        if callable(clear):
            clear()

    def _fallback_is_cold_paddle(self) -> bool:
        """Return True if falling back to OCR would trigger a ~30-40s Windows PaddleOCR cold load."""
        if sys.platform == "darwin":
            return False
        backend = getattr(self.fallback, "backend", None)
        if backend is None or not hasattr(backend, "engine"):
            return False
        if getattr(backend, "_use_apple_vision", False):
            return False
        return (
            getattr(backend, "engine", None) is None
            and getattr(backend, "engine_factory", None) is None
        )

    # ---------------------------------------------------------------- 读取入口
    def read(self, frame_supplier, roi_supplier):
        """先读 DOM；命中返回 DOM 证据，否则回退 OCR。"""
        text, raw_text = self._read_stable_with_raw()
        if text:
            self._logged_error = ""
            # 契约要求：返回证据前必须拿到 frame（frame_id 透传给 parser）。
            frame = frame_supplier()
            return self._evidence(frame, text, raw_text=raw_text)

        if getattr(self.source, "last_unsupported_text", ""):
            raise OcrRejectedError("box_recommendation_unsupported", (None,))
        if not self.allow_ocr_fallback:
            raise OcrRejectedError("recommendation_not_stable", (None,))
        if self.skip_cold_ocr_fallback and self._fallback_is_cold_paddle():
            self._note_fallback(skipped_cold_ocr=True)
            raise OcrRejectedError("recommendation_not_stable", (None,))
        self._note_fallback()
        if self.fallback is None:             # 正常构造不会出现，防御性分支
            # attempts 记录一帧“未读到大稳定文本”，与 OCR 侧语义一致。
            raise OcrRejectedError("recommendation_not_stable", (None,))
        return self.fallback.read(frame_supplier, roi_supplier)

    def read_frame(self, frame, roi_supplier):
        """同 :meth:`read`，但 frame 已经拿到。"""
        text, raw_text = self._read_stable_with_raw()
        if text:
            self._logged_error = ""
            return self._evidence(frame, text, raw_text=raw_text)

        if getattr(self.source, "last_unsupported_text", ""):
            raise OcrRejectedError("box_recommendation_unsupported", (None,))
        if not self.allow_ocr_fallback:
            raise OcrRejectedError("recommendation_not_stable", (None,))
        if self.skip_cold_ocr_fallback and self._fallback_is_cold_paddle():
            self._note_fallback(skipped_cold_ocr=True)
            raise OcrRejectedError("recommendation_not_stable", (None,))
        self._note_fallback()
        if self.fallback is None:
            raise OcrRejectedError("recommendation_not_stable", (None,))
        return self.fallback.read_frame(frame, roi_supplier)

    def read_dom_text(self) -> str:
        """读一次 DOM 文本（清洗+归一后），不抛异常、不回退 OCR。

        供「换牌面板/确认按钮这类只看有没有字」的廉价探针用（心跳复查也走这里）；
        与 :meth:`read` 不同，这里不做双读一致闸门（探针要快，正式读仍走 read）。
        回合就绪判定不要用本方法——它单读「有字就算」，放行后正式读会撞上首帧
        重绘；那种场合用 :meth:`read_stable_dom_text`。
        """
        try:
            raw = self.source.read_text(self.required_hints)
        except Exception:
            return ""
        try:
            text = self._prepare(raw) or ""
        except Exception:
            return ""
        if not text:
            self._note_empty_dom()
        else:
            self._note_dom_status(text)
        return text

    def read_stable_dom_text(self) -> str:
        """按正式读取的「连续一致」判据探一次 DOM（回合就绪判定专用）。

        与 :meth:`read_dom_text` 的区别：不做「有字就算」的单读，而是走
        :meth:`_read_stable`（连续两次归一化文本一致才返回）。就绪判定与
        正式读取共用同一判据，回合首帧就不会出现「就绪放行后立刻双读不一致」。

        不抛异常、不回退 OCR。
        """
        try:
            text = self._read_stable()
        except Exception:
            return ""
        if not text:
            self._note_empty_dom()
        else:
            self._note_dom_status(text)
        return text

    def read_raw_text(self, prefer_hints=(), limit: int = 4000) -> str:
        """读一次清洗后的原始 DOM 文本（不套 required_hints / 动作归一）。

        供按钮类探针用：例如换牌面板的「确认」按钮如果也渲染在 DOM 里，
        直接看文本就能判定按钮在不在，不需要截图 OCR。``prefer_hints`` 用来
        让选页优先挑含这些词的页面（按钮所在页通常不是动作词最多的那页）。
        """
        try:
            raw = self.source.read_text(tuple(prefer_hints))
        except Exception:
            return ""
        try:
            text = clean_dom_text(raw or "")
        except Exception:
            text = raw or ""
        return text[: max(0, int(limit))]

    # ---------------------------------------------------------------- 结构化字段
    def read_ai_win_rate(self):
        """读 ``winrate-predict`` 页的 AI 预估胜率（0-100）；读不到返回 None。

        线上实测该页 DOM 形如 ``AI预估胜率`` + ``57.75%``（见
        ``.tmp-boxapi/live/_client-jipaiqi_winrate-predict.txt``），
        因此这里只做 DOM 读取，不截图、不 OCR。
        """
        raw = self._read_page("winrate-predict")
        return parse_ai_win_rate(raw) if raw else None

    def read_home_rank(self):
        """读盒子首页（``client-home``）的段位，返回 dict 或 None。

        注意：这是盒子服务端统计出来的段位（青铜10/钻石5…），**不是**结算界面
        的传说名次；名次即时判定仍走 OCR（盒子数据有刷新延迟）。
        """
        raw = self._read_page("client-home")
        return parse_home_rank(raw) if raw else None

    def read_home_stats(self) -> dict:
        """读盒子首页的个人战绩摘要（拿不到返回空 dict）。"""
        raw = self._read_page("client-home")
        return parse_home_stats(raw) if raw else {}

    def read_deck_counter(self) -> dict:
        """读对局中记牌器摘要（牌库剩余 / 手牌数，拿不到返回空 dict）。"""
        raw = self._read_page("jipaiqi/ladder", exclude=("ladder-opp",))
        return parse_deck_counter(raw) if raw else {}

    def read_tracker_state(self, *, opponent: bool = False) -> dict:
        """直接从盒子 9222 React 状态树读取结构化记牌器数据（无需切页签）。"""
        if opponent:
            raw = self._evaluate_page("jipaiqi/ladder-opp", TRACKER_STATE_EXPRESSION)
        else:
            raw = self._evaluate_page(
                "jipaiqi/ladder", TRACKER_STATE_EXPRESSION, exclude=("ladder-opp",))
        return parse_tracker_state_json(raw) if raw else {}

    def read_full_tracker(self) -> dict:
        """同时读取己方与对手 9222 记牌器结构化状态（``{"my": ..., "oppo": ...}``）。"""
        return {
            "my": self.read_tracker_state(opponent=False),
            "oppo": self.read_tracker_state(opponent=True),
        }

    def read_global_context(self, *, include_home: bool = False) -> dict:
        """采集所有可用 9222 盒子页面的全局结构化上下文并同步到全局缓存。"""
        from hpc_strategies.hsbox.box_api.global_context import collect_global_box_context

        host = getattr(self.source, "host", "127.0.0.1")
        port = getattr(self.source, "port", DEFAULT_PORT)
        timeout = float(getattr(self.source, "timeout", 0.8) or 0.8)
        return collect_global_box_context(
            host=host,
            port=port,
            timeout=timeout,
            include_home=include_home,
        )

    def read_deck_cards(self) -> dict[str, int]:
        """读对局中记牌器的牌库剩余卡牌（优先结构化 CardID，回退 DOM 文本）。"""
        state = self.read_tracker_state(opponent=False)
        if state.get("deck"):
            return dict(state["deck"])
        raw = self._read_page("jipaiqi/ladder", exclude=("ladder-opp",))
        return parse_deck_cards(raw) if raw else {}

    def read_graveyard_cards(self) -> dict[str, int]:
        """读对局中记牌器的坟场/墓地卡牌（优先结构化 CardID，回退 DOM 文本）。"""
        state = self.read_tracker_state(opponent=False)
        if state.get("graveyard"):
            return dict(state["graveyard"])
        raw = self._read_page("jipaiqi/ladder", exclude=("ladder-opp",))
        return parse_graveyard_cards(raw) if raw else {}

    def read_deck_and_graveyard(self) -> tuple[dict[str, int], dict[str, int]]:
        """一次读取 ``jipaiqi/ladder``，同时返回 ``(牌库卡牌, 坟场卡牌)``。"""
        state = self.read_tracker_state(opponent=False)
        if state.get("deck") or state.get("graveyard"):
            return dict(state.get("deck") or {}), dict(state.get("graveyard") or {})
        raw = self._read_page("jipaiqi/ladder", exclude=("ladder-opp",))
        if not raw:
            return {}, {}
        return parse_deck_cards(raw), parse_graveyard_cards(raw)

    def _evaluate_page(self, url_part: str, expression: str, exclude=()) -> str:
        """按 URL 特征在指定页执行 JS 表达式（异常或旧 mock source 返回空串）。"""
        fn = getattr(self.source, "evaluate_page", None)
        if not callable(fn):
            return ""
        try:
            return fn(url_part, expression, exclude=exclude) or ""
        except TypeError:
            try:
                return fn(url_part, expression) or ""
            except Exception:
                return ""
        except Exception:
            return ""

    def _read_page(self, url_part: str, exclude=()) -> str:
        """按 URL 特征读某一页的原文（异常一律吞掉，返回空串）。"""
        try:
            return self.source.read_page_text(url_part, exclude=exclude) or ""
        except TypeError:                     # 兼容没有 exclude 参数的旧 source
            try:
                return self.source.read_page_text(url_part) or ""
            except Exception:
                return ""
        except Exception:
            return ""

    def dump_pages(self, tag: str = "dump") -> str:
        """诊断：把当前所有盒子页面文本写到 ``log/box_dom_<tag>.txt``。

        只有真正需要排障时才写文件（调用方在“读不到推荐”时才调）；
        返回写出的路径，失败返回空串。
        """
        try:
            snapshot = getattr(self.source, "snapshot_pages", None)
            if not callable(snapshot):
                return ""
            pages = snapshot()
            from hpc_strategies.paths import resolve_runtime_root
            root = resolve_runtime_root() / "log"
            root.mkdir(parents=True, exist_ok=True)
            path = root / "box_dom_{}.txt".format(tag)
            with path.open("w", encoding="utf8") as handle:
                handle.write("# {}\n".format(
                    time.strftime("%Y-%m-%d %H:%M:%S")))
                for url, text in pages:
                    handle.write("\n===== {}\n".format(url))
                    handle.write(text)
                    handle.write("\n")
            return str(path)
        except Exception:
            return ""

    # ---------------------------------------------------------------- 内部实现
    def _read_stable_with_raw(self) -> tuple[str, str]:
        """连续采样，最近两次归一化文本一致才算命中（容忍首帧重绘抖动），
        同时保留去噪后、动作归一前的原始 DOM 文本（含卡名行），供解析器和连续发现判变更用。

        最多采样 ``stable_attempts`` 次，任一相邻两次一致即返回；当 CDP 正常
        连接（无 ``last_error``）且仅遇到面板重绘空帧时，即使启用了 OCR 兜底
        也先完成 DOM 采样，避免单帧空读立刻退化为缓慢的 OCR 链路。若 CDP 已
        报错进入退避，则立即返回空串不做无谓 sleep。
        """
        interval = self.stable_interval
        previous = ""
        samples = max(1, int(self.stable_attempts))
        for index in range(samples):
            if index and interval > 0:
                time.sleep(interval)
            current, cleaned = self._prepare_with_raw(
                self.source.read_text(self.required_hints))
            if not current:
                if getattr(self.source, "last_error", ""):
                    return "", ""
                if getattr(self.source, "last_unsupported_text", ""):
                    return "", ""
                if index + 1 < samples:
                    previous = ""
                    continue
                return "", ""
            if previous and current == previous:
                return current, cleaned
            previous = current
        return "", ""

    def _read_stable(self) -> str:
        """连续采样，最近两次归一化文本一致才算命中（容忍首帧重绘抖动）。"""
        return self._read_stable_with_raw()[0]

    def _note_empty_dom(self) -> None:
        """DOM 读不到时打一行候选页提示（10s 内只打一次），便于定位是哪一页。"""
        now = self._clock()
        if now - getattr(self, "_empty_note_at", 0.0) < 10.0:
            return
        self._empty_note_at = now
        candidates = list(getattr(self.source, "last_candidates", ()) or ())
        if not candidates:
            detail = "没有可读页面"
        else:
            detail = ", ".join(
                "{}:{}字(hint={},score={})".format(
                    url.split("//")[-1].split("/")[-1] or url,
                    size, hits, score)
                for url, size, hits, score in candidates[:4])
        warn_print("[盒子API] DOM 没读到推荐文本（候选页：{}）".format(detail))

    def _note_dom_status(self, text: str) -> None:
        """把 DOM 读到的推荐记进浮窗旁路（``src.ocr.status``），供「盒子推荐」显示。

        非 OCR 模式没有截屏 OCR，浮窗原来只能读到「没有 OCR 扫描」这种空状态；
        这里让每次 DOM 探针/正式读都留下一条 ``source="box_dom"`` 的记录，浮窗
        按当前模式挑它显示，用户看到的就是盒子此刻写的推荐原文。
        旁路数据、只读排障用：任何异常都吞掉，绝不能影响推荐主流程。
        """
        try:
            from hpc_strategies.hsbox.ocr import status as ocr_status

            ocr_status.record(
                _DOM_STATUS_TAG, (0, 0), [(text, 1.0)], source="box_dom")
        except Exception:
            pass

    def _prepare_with_raw(self, raw: str) -> tuple[str, str]:
        """清洗 → 动作词过滤 → 归一化；返回 ``(归一化动作文本, 清洗后原文)``。"""
        if not raw or not str(raw).strip():
            return "", ""
        cleaned = clean_dom_text(raw)
        if not cleaned.strip():
            return "", ""
        if self.required_hints and not any(
                hint in cleaned for hint in self.required_hints):
            return "", ""
        text = cleaned
        if self.text_normalizer is not None:
            text = self.text_normalizer(cleaned) or ""
        if not text.strip():
            return "", ""
        return text, cleaned

    def _prepare(self, raw: str) -> str:
        """清洗 → 动作词过滤 → 归一化；任何一步为空都算未命中。"""
        return self._prepare_with_raw(raw)[0]

    def _evidence(self, frame, normalized_text: str, *, raw_text: str = ""):
        """按 OCR 证据的同一形状构造 DOM 证据（parser 只认这几个字段）。"""
        lines = tuple(
            OcrLine(line, 1.0)
            for line in normalized_text.splitlines() if line.strip())
        return OcrEvidence(
            frame_id=getattr(frame, "frame_id", ""),
            created_at=self._clock(),
            lines=lines,
            normalized_text=normalized_text,
            confidence=1.0,
            backend="box_dom",
            preprocessing="dom",
            raw_text=raw_text or normalized_text,
        )

    def _note_fallback(self, *, skipped_cold_ocr: bool = False) -> None:
        """回退时打一行提示；同一个错误只打一次，避免刷屏。"""
        error = getattr(self.source, "last_error", "") or ""
        key = (error, bool(skipped_cold_ocr))
        if not error or key == self._logged_error:
            return
        self._logged_error = key
        if skipped_cold_ocr:
            warn_print(
                "[盒子API] 调试端口读取失败（{}），纯 DOM 模式已跳过冷启 OCR，等待调试端口重试".format(
                    error
                )
            )
            return
        warn_print("[盒子API] 调试端口读取失败，回退 OCR：{}".format(error))


__all__ = [
    "ACTION_HINTS",
    "BATTLE_REQUIRED_HINTS",
    "BoxDomSource",
    "BoxApiRecommendationReader",
]
