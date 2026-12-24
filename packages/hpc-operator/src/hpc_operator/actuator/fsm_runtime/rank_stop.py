# -*- coding: utf-8 -*-
"""Rank-stop & keep-score OCR/state helpers extracted from FSM_action."""

from __future__ import annotations

import re
import time


def rank_bright_pixels(fsm, img) -> int:
    if img is None:
        return -1
    try:
        import numpy as np
        gray = np.asarray(img)
        if gray.ndim == 3:
            gray = gray[:, :, 0] * 0.114 + gray[:, :, 1] * 0.587 + gray[:, :, 2] * 0.299
        return int((gray > fsm._RANK_BRIGHT_THRESHOLD).sum())
    except Exception:
        return -1


def parse_rank_text(fsm, text: str) -> dict:
    result = {"number": None, "legend": False, "raw": text, "empty": False}
    if not text or not str(text).strip():
        return result
    normalized = str(text).translate(fsm._FULLWIDTH_DIGITS)
    compact = re.sub(r"\s+", "", normalized)
    match = re.search(r"\d{1,7}", compact)
    if match:
        value = int(match.group(0))
        if 1 <= value <= fsm._MAX_RANK_NUMBER:
            result["number"] = value
    result["legend"] = result["number"] is not None
    return result


def is_pure_rank_text(fsm, text: str) -> bool:
    compact = re.sub(r"\s+", "", str(text or "").translate(fsm._FULLWIDTH_DIGITS))
    return bool(re.fullmatch(r"#?\d{1,7}", compact))


def read_rank_region(fsm, strict: bool = False, min_confidence: float = 0.0) -> dict:
    result = {
        "number": None,
        "legend": False,
        "raw": None,
        "empty": False,
        "blank": False,
        "bright": -1,
    }
    box = fsm._post_game_rank_box()
    img = fsm._grab_region(box, fsm._POST_GAME_OCR_SCALE)
    blank = fsm._region_is_blank(img)
    result["blank"] = blank
    result["bright"] = rank_bright_pixels(fsm, img)
    if blank:
        result["empty"] = img is not None
        return result

    def _parse_lines(lines):
        for line in lines or ():
            text = str(getattr(line, "text", "") or "").strip()
            confidence = float(getattr(line, "confidence", 0.0) or 0.0)
            if min_confidence and confidence < float(min_confidence):
                continue
            if not text or not any(ch.isdigit() for ch in text):
                continue
            if strict and not fsm.is_pure_rank_text(text):
                continue
            parsed = fsm.parse_rank_text(text)
            if parsed["number"] is not None:
                parsed["blank"] = False
                parsed["bright"] = result["bright"]
                return parsed
        return None

    lines = fsm._ocr_lines(box, fsm._POST_GAME_OCR_SCALE, "rank")
    if lines is None:
        return result
    raw_texts = [
        str(getattr(line, "text", "") or "").strip()
        for line in lines
        if str(getattr(line, "text", "") or "").strip()
    ]
    parsed = _parse_lines(lines)
    if parsed is not None:
        return parsed

    if not strict:
        retry_lines = fsm._ocr_lines_preprocessed(box, fsm._POST_GAME_OCR_SCALE, "rank")
        for line in retry_lines or ():
            text_value = str(getattr(line, "text", "") or "").strip()
            if text_value and text_value not in raw_texts:
                raw_texts.append(text_value)
        parsed = _parse_lines(retry_lines)
        if parsed is not None:
            parsed["raw"] = "\n".join(raw_texts) or parsed["raw"]
            return parsed

    result["raw"] = "\n".join(raw_texts) or None
    return result


def rank_target_number(fsm, cfg) -> int:
    try:
        target = int(cfg.get("legend_number", 1))
    except (TypeError, ValueError):
        target = 1
    return max(1, min(fsm._MAX_RANK_NUMBER, target))


def rank_action_for(fsm, reading, cfg) -> str:
    if not reading or not cfg.get("enabled"):
        return ""
    if not reading.get("legend"):
        return ""
    number = reading.get("number")
    if not isinstance(number, int):
        return ""
    target = rank_target_number(fsm, cfg)
    if cfg.get("action") == "keep":
        return "keep" if number < target else ""
    if cfg.get("mode") != "legend_number":
        return "stop"
    return "stop" if number <= target else ""


def read_rank_with(fsm, attempts: int, wait: float, strict: bool = False, min_confidence: float = 0.0):
    total = max(1, int(attempts))
    reading = None
    for attempt in range(1, total + 1):
        reading = fsm.read_rank_region(strict=strict, min_confidence=min_confidence)
        if reading.get("number") is not None or reading.get("raw") is not None:
            return reading
        if attempt < total:
            time.sleep(wait)
    return reading


def read_rank_target(
    fsm,
    attempts=None,
    wait=None,
    label="选择套牌界面",
    strict=False,
    min_confidence=0.0,
    confirm=False,
) -> str:
    if fsm._rank_stop_triggered:
        return ""
    cfg = fsm.rank_stop_settings()
    if not cfg.get("enabled"):
        return ""
    total = fsm._POST_GAME_RANK_READ_ATTEMPTS if attempts is None else int(attempts)
    interval = fsm._POST_GAME_RANK_RETRY_WAIT if wait is None else float(wait)
    reading = read_rank_with(fsm, total, interval, strict, min_confidence)
    if confirm and reading.get("number") is not None and rank_action_for(fsm, reading, cfg):
        time.sleep(max(interval, fsm._POST_GAME_RANK_CONFIRM_WAIT))
        again = fsm.read_rank_region(strict=strict, min_confidence=min_confidence)
        if again.get("number") is None:
            reading = again
    fsm._rank_last_read = reading
    fsm._rank_last_phase = label
    number = reading.get("number")
    if number is None:
        if reading.get("raw") is not None:
            reason = f"读到的内容里没有名次数字（OCR 原文：「{reading['raw']}」；已用增强预处理重试）"
        elif reading.get("empty") and 0 <= reading.get("bright", -1) < fsm._RANK_MIN_BRIGHT_PIXELS:
            reason = f"段位位置还是空白（亮像素 {reading['bright']} 个，不够 {fsm._RANK_MIN_BRIGHT_PIXELS} 个）"
        else:
            reason = f"没读到数字（截图/OCR 未读到，已试 {total} 次）"
        fsm.manual_controller.output(
            f"[SYS] 段位目标检测（{label}）：{reason} —— 按「还没上传说」处理。"
        )
        return ""
    action = rank_action_for(fsm, reading, cfg)
    target = rank_target_number(fsm, cfg)
    if action == "keep":
        fsm.manual_controller.output(
            f"[SYS] 分段区间检测（{label}）：当前名次 {number} 高于目标区间 {target}，本局按区间维持策略提前早停。"
        )
        return "keep"
    if action == "stop":
        fsm._rank_stop_triggered = True
        fsm._rank_stop_stop_reason = f"已到达目标分段（传说 {number} 名），本局结束后停止实盘评测。"
        fsm.manual_controller.output(f"[SYS] 分段评测目标已达成（{label}）：{fsm._rank_stop_stop_reason}")
        fsm.request_stop_after_game()
        return "stop"
    fsm.manual_controller.output(f"[SYS] 段位目标检测（{label}）：当前名次 {number}（目标 {target}），未触发动作。")
    return ""


def rank_stop_detection_state(fsm) -> dict:
    cfg = fsm.rank_stop_settings()
    reading = fsm._rank_last_read or {}
    return {
        "enabled": bool(cfg["enabled"]),
        "mode": cfg["mode"],
        "action": cfg.get("action", "stop"),
        "legend_number": int(cfg["legend_number"]),
        "last_number": reading.get("number"),
        "last_legend": reading.get("legend"),
        "last_raw": reading.get("raw"),
        "last_empty": bool(reading.get("empty")),
        "last_phase": fsm._rank_last_phase,
        "triggered": bool(fsm._rank_stop_triggered),
        "stop_reason": fsm._rank_stop_stop_reason,
        "keep_count": int(fsm._keep_score_count),
    }
