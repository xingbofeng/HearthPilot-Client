# -*- coding: utf-8 -*-
"""Canonical diagnostic codes, legacy message classification, and fingerprint computation."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import PurePath
from typing import Optional


@dataclass(frozen=True)
class DiagSpec:
    code: str
    default_level: str
    summary: str
    hint: str = ""
    auto_report: bool = False
    is_noise: bool = False
    rate_limit_seconds: float = 0.0


CODES: dict[str, DiagSpec] = {
    "runtime.unhandled_exception": DiagSpec(
        code="runtime.unhandled_exception",
        default_level="CRITICAL",
        summary="未捕获运行时异常",
        hint="查看完整堆栈与项目内栈顶文件行号，直接定位崩溃原因。",
        auto_report=True,
    ),
    "runtime.swallowed_exception": DiagSpec(
        code="runtime.swallowed_exception",
        default_level="ERROR",
        summary="被捕获并记录的异常",
        hint="查看堆栈尾与上下文，确认是否需要修复或补全兜底。",
        auto_report=True,
    ),
    "human.attack_interval_failed": DiagSpec(
        code="human.attack_interval_failed",
        default_level="ERROR",
        summary="攻击节拍间隔采样失败",
        hint="检查 FSM_action._get_humanization_runtime() 返回类型与 sample_attack_interval 调用。",
        auto_report=True,
    ),
    "human.pause_failed": DiagSpec(
        code="human.pause_failed",
        default_level="ERROR",
        summary="交互节拍延时执行失败",
        hint="检查 humanization runtime 与鼠标/快照上下文。",
        auto_report=True,
    ),
    "mulligan.strategy_error": DiagSpec(
        code="mulligan.strategy_error",
        default_level="ERROR",
        summary="本地留牌策略执行异常",
        hint="检查对应卡组策略 choose() 实现与入参状态。",
        auto_report=True,
    ),
    "overlay.refresh_error": DiagSpec(
        code="overlay.refresh_error",
        default_level="ERROR",
        summary="日志浮窗刷新异常",
        hint="检查 log_overlay._refresh() 与桥接数据格式。",
        auto_report=True,
    ),
    "exec.board_full": DiagSpec(
        code="exec.board_full",
        default_level="WARN",
        summary="场上已满7随从仍尝试打出随从",
        hint="场上已满7随从但推荐仍要求打随从，属AI/局面同步边界，不计为代码崩溃。",
        auto_report=False,
    ),
    "exec.action_unconfirmed": DiagSpec(
        code="exec.action_unconfirmed",
        default_level="WARN",
        summary="动作执行后未确认，触发重试",
        hint="检查炉石是否在前台、动画是否未播完或点击坐标偏移。",
        auto_report=False,
    ),
    "box.dom_empty": DiagSpec(
        code="box.dom_empty",
        default_level="INFO",
        summary="盒子DOM空窗（暂无推荐文本）",
        hint="盒子面板暂未画出推荐行，通常下一帧自愈。",
        auto_report=False,
        is_noise=True,
    ),
    "box.cdp_recovered": DiagSpec(
        code="box.cdp_recovered",
        default_level="DEBUG",
        summary="盒子调试端口恢复监听",
        auto_report=False,
        is_noise=True,
    ),
    "box.cdp_unavailable": DiagSpec(
        code="box.cdp_unavailable",
        default_level="WARN",
        summary="盒子调试端口不可用",
        hint="检查炉石盒子是否开启 9222 调试端口或重启盒子。",
        auto_report=False,
    ),
    "mulligan.dom_read_failed": DiagSpec(
        code="mulligan.dom_read_failed",
        default_level="WARN",
        summary="换牌DOM读取失败",
        hint="检查盒子换牌页面 DOM 结构或校准框。",
        auto_report=False,
    ),
    "mulligan.unstable_read": DiagSpec(
        code="mulligan.unstable_read",
        default_level="WARN",
        summary="换牌留牌建议连续帧读字不一致",
        hint="打开校准窗口，将第2项黄绿框（换牌推荐面板）重新拖到「留牌建议」上保存。",
        auto_report=False,
    ),
    "mulligan.confirm_retry": DiagSpec(
        code="mulligan.confirm_retry",
        default_level="INFO",
        summary="换牌确认按钮仍在，重新提交",
        auto_report=False,
    ),
    "ocr.turn_end_poll": DiagSpec(
        code="ocr.turn_end_poll",
        default_level="DEBUG",
        summary="结束回合按钮OCR轮询帧",
        auto_report=False,
        is_noise=True,
    ),
    "ocr.slow_or_low_conf": DiagSpec(
        code="ocr.slow_or_low_conf",
        default_level="INFO",
        summary="OCR识别慢或置信度偏低",
        hint="OCR帧耗时>1500ms或置信度<0.55，检查CPU负载与窗口缩放/遮挡。",
        auto_report=False,
    ),
    "ocr.turn_end_waiting": DiagSpec(
        code="ocr.turn_end_waiting",
        default_level="DEBUG",
        summary="等待右侧「结束回合」按钮出现",
        auto_report=False,
        is_noise=True,
        rate_limit_seconds=30.0,
    ),
    "ocr.turn_end_missing": DiagSpec(
        code="ocr.turn_end_missing",
        default_level="WARN",
        summary="长时间未检测到「结束回合」按钮",
        hint="超过30s未检测到结束回合按钮，检查校准框与窗口遮挡。",
        auto_report=False,
    ),
    "env.selfcheck": DiagSpec(
        code="env.selfcheck",
        default_level="INFO",
        summary="环境自检提示",
        auto_report=False,
    ),
    "env.hs_not_foreground": DiagSpec(
        code="env.hs_not_foreground",
        default_level="WARN",
        summary="炉石窗口未在前台或不可抓取",
        hint="检查炉石窗口是否被最小化或遮挡。",
        auto_report=False,
    ),
    "noise.delay_end": DiagSpec(
        code="noise.delay_end",
        default_level="DEBUG",
        summary="延时结束心跳",
        auto_report=False,
        is_noise=True,
    ),
    "noise.human_like": DiagSpec(
        code="noise.human_like",
        default_level="DEBUG",
        summary="交互节拍常规动作与步间延时",
        auto_report=False,
        is_noise=True,
    ),
    "noise.surrender_clear": DiagSpec(
        code="noise.surrender_clear",
        default_level="DEBUG",
        summary="早停阈值检测胜率未低于阈值",
        auto_report=False,
        is_noise=True,
    ),
    "noise.retry_refresh": DiagSpec(
        code="noise.retry_refresh",
        default_level="DEBUG",
        summary="重试前刷新日志revision",
        auto_report=False,
        is_noise=True,
    ),
}

NON_BUG_CODES = frozenset(
    {
        "exec.board_full",
        "exec.action_unconfirmed",
        "box.dom_empty",
        "box.cdp_recovered",
        "box.cdp_unavailable",
        "mulligan.dom_read_failed",
        "mulligan.unstable_read",
        "mulligan.confirm_retry",
        "ocr.turn_end_poll",
        "ocr.slow_or_low_conf",
        "ocr.turn_end_waiting",
        "ocr.turn_end_missing",
        "env.selfcheck",
        "env.hs_not_foreground",
        "noise.delay_end",
        "noise.human_like",
        "noise.surrender_clear",
        "noise.retry_refresh",
    }
)

_OCR_FRAME_RE = re.compile(
    r"\[OCR\]\s*图\s*\d+x\d+\s+行\s*\d+\s+置信\s*([0-9.]+)\s+耗时\s*(\d+)ms"
)
_BOARD_FULL_RE = re.compile(r"Try to put a minion but there has already been \d+ minions")
_BATTLETAG_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff-]{1,15})#(\d{4,6})\b")
_WIN_PATH_RE = re.compile(r"(?i)[A-Z]:\\[^\s\"'`]+")
_HEX_RE = re.compile(r"\b0x[0-9a-fA-F]+\b")
_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_PREFIX_RE = re.compile(
    r"^\s*(?:\[\d{2}:\d{2}:\d{2}(?:\.\d{3})?\s+(?:SYS|INFO|WARN|WARNING|ERROR|DEBUG)\]"
    r"|\[(?:SYS|INFO|WARN|WARNING|ERROR|DEBUG)\])\s*"
)
_TB_FRAME_RE = re.compile(r'File "([^"]+)", line (\d+), in ([^\s]+)')


def strip_prefixes(text: str) -> str:
    out = str(text or "")
    while True:
        nxt = _PREFIX_RE.sub("", out, count=1)
        if nxt == out:
            return out.strip()
        out = nxt


def classify_legacy_message(text: str, level: str = "INFO") -> tuple[str, str, bool]:
    """Classify a legacy text log line into ``(effective_level, code, is_noise)``."""
    raw = str(text or "").strip()
    clean = strip_prefixes(raw)
    lvl = str(level or "INFO").strip().upper() or "INFO"
    if lvl == "WARNING":
        lvl = "WARN"

    if "环境自检" in clean:
        return ("INFO", "env.selfcheck", False)

    if "盒子API" in clean and "没读到推荐文本" in clean:
        return ("INFO", "box.dom_empty", True)

    if "hearthstone_not_foreground" in clean:
        return ("WARN", "env.hs_not_foreground", False)

    if _BOARD_FULL_RE.search(clean):
        return ("WARN", "exec.board_full", False)

    if "节拍延时异常" in clean or "活人感延时失败" in clean:
        if "cannot unpack non-iterable HumanizationRuntime object" in clean:
            return ("ERROR", "human.attack_interval_failed", False)
        return ("ERROR", "human.pause_failed", False)

    if "本地留牌策略不可用" in clean or "卡组策略 choose() 执行失败" in clean:
        return ("ERROR", "mulligan.strategy_error", False)

    if "[overlay] 刷新异常" in clean:
        return ("ERROR", "overlay.refresh_error", False)

    if "调试端口读取失败" in clean:
        return ("WARN", "box.cdp_unavailable", False)

    if "已恢复监听" in clean and "调试端口" in clean:
        return ("DEBUG", "box.cdp_recovered", True)

    if "换牌 DOM 读取失败" in clean:
        return ("WARN", "mulligan.dom_read_failed", False)

    if "换牌留牌建议没读稳" in clean:
        return ("WARN", "mulligan.unstable_read", False)

    if "换牌确认仍在" in clean:
        return ("INFO", "mulligan.confirm_retry", False)

    m_ocr = _OCR_FRAME_RE.search(clean)
    if m_ocr:
        try:
            conf = float(m_ocr.group(1))
            ms = int(m_ocr.group(2))
        except ValueError:
            return ("DEBUG", "ocr.turn_end_poll", True)
        if ms > 1500 or conf < 0.55:
            return ("INFO", "ocr.slow_or_low_conf", False)
        return ("DEBUG", "ocr.turn_end_poll", True)

    if "尚未检测到「结束回合」" in clean:
        return ("DEBUG", "ocr.turn_end_waiting", True)

    if clean == "延时结束" or clean.endswith("延时结束"):
        return ("DEBUG", "noise.delay_end", True)

    if (
        "交互节拍 延时" in clean
        or "交互节拍：点击棋盘彩蛋" in clean
        or "交互节拍：查看场上随从" in clean
        or "活人感 延时" in clean
        or "活人感：点击棋盘彩蛋" in clean
        or "活人感：查看场上随从" in clean
    ):
        return ("DEBUG", "noise.human_like", True)

    if ("早停阈值检测" in clean or "自动投降检测" in clean) and "未低于阈值" in clean:
        return ("DEBUG", "noise.surrender_clear", True)

    if clean.startswith("重试前刷新："):
        return ("DEBUG", "noise.retry_refresh", True)

    if "动作" in clean and "未确认" in clean:
        return ("WARN", "exec.action_unconfirmed", False)

    if lvl == "ERROR" or "⚠️" in raw or "[ERROR" in raw or "ERROR]" in raw:
        return ("ERROR", "", False)
    if lvl == "CRITICAL":
        return ("CRITICAL", "", False)
    if lvl == "WARN" or "[WARN" in raw or "WARN]" in raw:
        return ("WARN", "", False)
    if lvl == "DEBUG" or "[DEBUG" in raw or "DEBUG]" in raw:
        return ("DEBUG", "", False)
    return ("INFO", "", False)


def normalize_message_template(text: str) -> str:
    """Normalize variable numbers, paths, and IDs to group identical messages."""
    clean = strip_prefixes(text)
    clean = _BATTLETAG_RE.sub("user#****", clean)
    clean = _WIN_PATH_RE.sub("<PATH>", clean)
    clean = _HEX_RE.sub("0x#", clean)
    clean = _NUM_RE.sub("#", clean)
    return re.sub(r"\s+", " ", clean).strip()


def extract_project_top_frame(stack_text: str) -> str:
    """Return ``file.py:line`` for the innermost project frame in a traceback."""
    if not stack_text:
        return ""
    matches = _TB_FRAME_RE.findall(stack_text)
    for filepath, lineno, _func in reversed(matches):
        norm = filepath.replace("\\", "/")
        if "/Lib/" in norm or "/site-packages/" in norm or "/.venv/" in norm:
            continue
        if norm.startswith("<") and norm.endswith(">"):
            continue
        return f"{PurePath(norm).name}:{lineno}"
    if matches:
        filepath, lineno, _func = matches[-1]
        return f"{PurePath(filepath.replace('\\', '/')).name}:{lineno}"
    return ""


def compute_fingerprint(
    code: str = "",
    exc_type: str = "",
    stack_text: str = "",
    msg: str = "",
    src: str = "",
) -> str:
    """Compute a stable deduplication fingerprint for an incident."""
    clean_code = str(code or "").strip()
    clean_exc = str(exc_type or "").strip()
    frame = extract_project_top_frame(stack_text)
    if not frame and src:
        parts = str(src).split(":")
        if len(parts) >= 2 and parts[1].isdigit():
            frame = f"{PurePath(parts[0].replace('\\', '/')).name}:{parts[1]}"
    if clean_exc and frame:
        return f"{clean_exc}@{frame}"
    if clean_code and clean_code not in (
        "runtime.unhandled_exception",
        "runtime.swallowed_exception",
    ):
        return clean_code
    if clean_exc:
        return f"{clean_exc}@{hashlib.sha1(normalize_message_template(msg).encode('utf-8')).hexdigest()[:8]}"
    digest = hashlib.sha1(normalize_message_template(msg).encode("utf-8")).hexdigest()[:10]
    return f"msg:{digest}"


def fingerprint_hash(fp: str) -> str:
    """Return a short 12-hex-char identifier suitable for `[fp:<hash>]` issue tags."""
    return hashlib.sha1(str(fp or "").encode("utf-8")).hexdigest()[:12]


def spec_for(code: str) -> Optional[DiagSpec]:
    return CODES.get(str(code or "").strip())
