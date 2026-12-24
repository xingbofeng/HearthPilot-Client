"""Pure-function log entry classifier for the desktop troubleshooting log workbench."""

from __future__ import annotations

import re

_RE_DUP_TS_PREFIX = re.compile(r"^(?:\[\d{2}:\d{2}:\d{2}\s+[A-Z]+\]\s*)+")
_RE_DUP_TAG_PREFIX = re.compile(r"^(?:\[(?:SYS|INFO|WARN|ERROR|DEBUG)\]\s*)+")
_RE_OCR_MS = re.compile(r"耗时\s*(\d+)\s*ms")
_RE_REV_STALL = re.compile(r"revision\s+(\d+)\s*(?:→|->)\s*(\1)\b")
_RE_PHASE = re.compile(r"^-{3,}.+-{3,}$")
_RE_ERR_CODE = re.compile(r"([A-Za-z]+Error:[A-Za-z0-9_.-]+|[A-Za-z]+Error)\b")


def classify_log_entry(level: str, msg: str) -> dict:
    """Extract structured diagnostic metadata from a single runtime log line."""
    raw_lvl = str(level or "INFO").strip().upper() or "INFO"
    raw_msg = str(msg or "")
    clean = _RE_DUP_TS_PREFIX.sub("", raw_msg)
    clean = _RE_DUP_TAG_PREFIX.sub("", clean).strip() or raw_msg.strip()

    mod = "SYS"
    eff_lvl = raw_lvl
    incident = None
    err_code = None
    ocr_ms = None
    is_noise = False
    fold_key = None
    is_phase = bool(_RE_PHASE.match(clean))

    m_ms = _RE_OCR_MS.search(clean)
    if m_ms:
        try:
            ocr_ms = int(m_ms.group(1))
        except ValueError:
            ocr_ms = None

    m_err = _RE_ERR_CODE.search(clean)
    if m_err:
        err_code = m_err.group(1)

    if "hearthstone_not_foreground" in clean:
        mod = "ENV"
        eff_lvl = "ERROR"
        incident = "hearthstone_not_foreground"
        err_code = "CaptureEnvironmentError:hearthstone_not_foreground"
    elif "[兜底]" in clean or "盒子推荐失效" in clean:
        mod = "FALLBACK"
        eff_lvl = "WARN"
        incident = "box_recommend_fallback"
        err_code = err_code or "box_recommend_fallback"
    elif _RE_REV_STALL.search(clean):
        mod = "EXEC"
        eff_lvl = "WARN"
        incident = "powerlog_revision_stall"
        err_code = "powerlog_revision_stall"
    elif "paddleocr" in clean.lower() and ("失败" in clean or "Error" in clean):
        mod = "SELFCHECK"
        eff_lvl = "ERROR"
        incident = "ocr_dependency_error"
        err_code = err_code or "paddleocr_import_error"
    elif raw_lvl == "ERROR" or "异常退出" in clean or "Traceback" in clean:
        mod = "SELFCHECK" if "环境自检" in clean else "SYS"
        eff_lvl = "ERROR"
        incident = "runtime_exception"
    elif "还没识别到主界面" in clean:
        mod = "ENV"
        eff_lvl = "WARN"
        incident = "lobby_not_detected"
        fold_key = "LOBBY_RETRY"
    elif "未确认" in clean or "换牌重试" in clean or "重新执行" in clean:
        mod = "EXEC"
        eff_lvl = "WARN"
        incident = "action_retry"
    elif "[OCR]" in clean:
        mod = "OCR"
        is_noise = "(turn_end)" in clean
        if is_noise:
            fold_key = "OCR_TURN_END_POLL"
    elif "尚未检测到「结束回合」" in clean:
        mod = "OCR"
        is_noise = True
        fold_key = "WAIT_TURN_END"
    elif "交互节拍" in clean or "活人感" in clean or clean == "延时结束":
        mod = "SYS"
        is_noise = True
        fold_key = "HUMAN_DELAY"
    elif "[执行]" in clean or "执行结果：" in clean:
        mod = "EXEC"
    elif "[推荐]" in clean or "盒子" in clean or "DOM" in clean:
        mod = "BOX"
    elif "环境自检" in clean:
        mod = "SELFCHECK"
        fold_key = f"SELFCHECK:{clean[:24]}"
    elif "常驻：" in clean or "常驻恢复" in clean or "守护" in clean:
        mod = "RESIDENT"

    return {
        "clean": clean,
        "eff_level": eff_lvl,
        "mod": mod,
        "incident": incident,
        "err_code": err_code,
        "ocr_ms": ocr_ms,
        "is_noise": is_noise,
        "fold_key": fold_key,
        "is_phase": is_phase,
    }
