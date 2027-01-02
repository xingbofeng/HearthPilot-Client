import _thread
import random
import re
import sys
import threading
import time

from hpc_operator.perception import hs_logging
from hpc_operator.paths import resolve_runtime_dir

from hpc_operator.actuator.fsm_runtime import concede as _fsm_concede, ocr_probes as _fsm_ocr_probes, rank_stop as _fsm_rank_stop
if sys.platform == "win32":
    import keyboard
else:
    keyboard = None
from hpc_operator.core.adapters.platform.macos import register_global_hotkey

from hpc_operator.actuator import click_driver as click

from hpc_operator.viewport import get_screen

from hpc_operator.guardian import surrender_rules

from hpc_operator.perception.config import (
    DEFAULT_AUTO_CONCEDE, DEFAULT_AUTO_SURRENDER, SNAPSHOT_WRITE_INTERVAL,
    box_dom_settings, box_fallback_settings, human_like_settings,
    humanization_config, joint_setting, rank_stop_settings, strategy_label,
    strategy_setting, uses_box_ai,
)
from hpc_operator.actuator.manual_controller import (
    ClickExecutor, GlobalHotkeyInput, ManualController,
)
from hpc_operator.perception.strategy import StrategyState
from hpc_operator.perception import log_state as log_state_module

from hpc_operator.perception.log_state import *
from hpc_operator.actuator.flow.mulligan_flow import (
    MulliganFallbackTracker, MulliganFlow, MulliganStatus,
)
from hpc_operator.core.application.hand_animation import HandAnimationDelay
from hpc_operator.core.application.recommendation_flow import (
    FlowStepStatus, RecommendationFlow, is_timeline_choice,
)
from hpc_operator.core.adapters.legacy.actions import ActionCancelled, UserYieldInterrupt
from hpc_operator.actuator.user_priority import get_user_priority_controller
from hpc_operator.core.adapters.legacy.recommendation import RecommendationAdapter
from hpc_sim_pilot.planner import HearthPilotPlanner
from hpc_strategies.hsbox.ocr.paddle_adapter import PaddleOcrAdapter, get_shared_ocr_adapter
from hpc_strategies.hsbox.ocr.stable_reader import OcrRejectedError, StableRecommendationReader
from hpc_operator.core.adapters.legacy.recommendation_parser import RecommendationParser
from hpc_operator.actuator.recommendation_config import RecommendationConfig
from hpc_operator.core.domain import ActionKind, normalize_card_name
from hpc_operator.guardian.safety.hearthstone_liveness import default_monitor
from hpc_operator.guardian.safety.recommendation_validator import RecommendationValidator


def deck_strategy(key=None):
    """Compat shim: legacy Windows ai/ heuristic strategies were replaced by HearthPilot."""
    del key
    return None


def strategy_class(key=None):
    del key
    return None


_decision_engine = None
_decision_engine_strategy = None
runtime_strategy_override = None
box_stop_reason = ""


def set_runtime_strategy_override(strategy_key=None):
    """Set or clear an ephemeral in-memory strategy override (used by Arena combat without mutating ui_config.json)."""
    global runtime_strategy_override
    cleaned = str(strategy_key or "").strip()
    runtime_strategy_override = cleaned or None


def effective_strategy_setting() -> str:
    """Return `runtime_strategy_override` when active, otherwise persisted `strategy_setting()`."""
    if runtime_strategy_override:
        return runtime_strategy_override
    return strategy_setting()


def effective_uses_box_ai(value=None) -> bool:
    """Check whether the effective strategy uses NetEase HSBox."""
    if value is not None:
        return uses_box_ai(value)
    if runtime_strategy_override:
        return uses_box_ai(runtime_strategy_override)
    return uses_box_ai()


def get_decision_engine(strategy_key=None):
    """Return the active decoupled DecisionEnginePort (warm-reused across matches)."""
    global _decision_engine, _decision_engine_strategy
    from hpc_operator.runtime import sdk_host

    wanted = strategy_key or effective_strategy_setting()
    if _decision_engine is None or _decision_engine_strategy != wanted:
        if _decision_engine is not None:
            try:
                _decision_engine.close()
            except Exception:
                pass
        if sdk_host.is_sdk_strategy_key(wanted):
            _decision_engine = sdk_host.build_sdk_decision_engine(
                wanted,
                report=sys_print,
            )
        else:
            _decision_engine = HearthPilotPlanner(strategy_key=wanted)
        _decision_engine_strategy = wanted
    return _decision_engine


def _box_recommendation_inputs(config, parser, settings):
    from hpc_strategies.hsbox.box_api.dom_capture import DomOnlyCapture
    from hpc_strategies.hsbox.box_api.reader import BATTLE_REQUIRED_HINTS, BoxApiRecommendationReader, BoxDomSource
    from hpc_operator.viewport.capture.desktop_capture import DesktopCapture

    source = None
    if settings["enabled"]:
        source = BoxDomSource(port=settings["port"], timeout=settings["read_timeout_seconds"])

    def build(roi, reader, hints):
        capture = DesktopCapture(config, roi=roi)
        if source is None:
            return capture, reader
        if settings["dom_only"]:
            capture = DomOnlyCapture(config, roi=roi, ocr_capture=capture)
        return capture, BoxApiRecommendationReader(
            config, fallback=reader, source=source, required_hints=hints,
            text_normalizer=parser.normalize_action_text,
            stable_interval_seconds=settings["stable_interval_seconds"],
            allow_ocr_fallback=settings["ocr_fallback"],
            skip_cold_ocr_fallback=bool(settings["dom_only"]),
        )

    turn = build(config.recommendation_roi, recommendation_reader, BATTLE_REQUIRED_HINTS)
    mulligan = build(config.mulligan_recommendation_roi, mulligan_reader, ("替换", "保留全部卡牌"))
    return turn, mulligan


def decision_engine_win_rate():
    """Latest win probability in [0, 100] from the active DecisionEnginePort."""
    engine = _decision_engine
    if engine is None or getattr(recommendation_flow, "box_ai", False):
        return None
    getter = getattr(engine, "win_prob_percent", None)
    if callable(getter):
        try:
            return getter()
        except Exception:
            return None
    sdk_getter = getattr(engine, "latest_win_rate", None)
    if callable(sdk_getter):
        try:
            wr = sdk_getter()
            return round(float(wr) * 100.0, 2) if wr is not None else None
        except Exception:
            return None
    return None


def decision_engine_win_rate_for_turn(turn: int):
    """Turn-synchronized win probability in [0, 100] for `turn` (None until evaluated this turn)."""
    engine = _decision_engine
    if engine is None or getattr(recommendation_flow, "box_ai", False):
        return None
    getter = getattr(engine, "win_prob_for_turn", None)
    if callable(getter):
        try:
            return getter(int(turn))
        except Exception:
            return None
    return decision_engine_win_rate()


FSM_state = ""
time_begin = 0.0
game_count = 0
win_count = 0
concede_count = 0
quitting_flag = False
# 定时计划 / Web 控制台：置 True 表示“本局对战结束后停止自动化”。
# 对局进行中（换牌/对战/结算）不会立即退出，只有回到非对局状态才停止。
stop_after_current_game = False
shutdown_event = threading.Event()
log_state = LogState()
log_iter = log_iter_func(HEARTHSTONE_LOG_ROOT)
choose_hero_count = 0
manual_controller = ManualController(
    input_func=(
        GlobalHotkeyInput(keyboard, shutdown_event=shutdown_event)
        if keyboard is not None
        else input
    ),
    executor=ClickExecutor(
        click,
        stop_event=shutdown_event,
        choice_waiter=lambda parent_id, card_id: _wait_for_choice_option(
            parent_id, card_id),
    ),
)
auto_mulligan_flow = None
recommendation_flow = None
recommendation_config = None
recommendation_capture = None
mulligan_capture = None
recommendation_parser = None
recommendation_reader = None
mulligan_reader = None
recommendation_validator = None
# 非 OCR 直读（R21）：纯 DOM 模式下，回合就绪/换牌面板判定不再走 OCR 截图，
# 改成问这两个 DOM reader 要文本；非该模式时恒为 None，行为与旧路径一致。
_box_dom_dom_only = False
_box_dom_dom_reader = None
_box_dom_mulligan_reader = None
# OCR 兜底总开关（box_dom.ocr_fallback）：False = 已用 DOM 替代的字段一律不截图 OCR。
_box_dom_ocr_fallback = True
# 每局只 dump 一次换牌页面快照（纯 DOM 模式下读不到换牌推荐时排障用）。
_box_dom_mulligan_dumped = False
# 换牌「确认」按钮的 DOM 文字：能读到就说明按钮在（零截图），读不到再退回小 ROI OCR。
_BOX_DOM_CONFIRM_WORDS = ("确认", "確定", "确定")
# 换牌面板的上下文词：光有「确认」可能是别的页面/弹窗，必须同页还有换牌内容才算数。
_BOX_DOM_MULLIGAN_WORDS = ("替换", "保留全部卡牌")
# 选页提示：按钮所在页通常不是动作词最多的那页，把它一起算进选页打分。
_BOX_DOM_CONFIRM_PREFER = (
    _BOX_DOM_CONFIRM_WORDS + _BOX_DOM_MULLIGAN_WORDS)
active_game_generation = -1
mulligan_delay_generation = None
player_turn_ready_key = None
_turn_ready_probe_key = None
_turn_ready_next_probe_at = 0.0
_modal_choice_probe_key = None
_modal_choice_next_probe_at = 0.0
last_automation_diagnostic = None
_snapshot_cache_key = None
_snapshot_cache = None
_mulligan_diagnostic_key = None
# 换牌 OCR 失败诊断：同一段"读到了什么"只打一次（不刷屏），诊断截图另有节流。
_mulligan_ocr_detail_key = None
_mulligan_ocr_dump_at = 0.0
_mulligan_ocr_dump_count = 0
# 自动投降状态：连续低胜率检测 + 触发标记（每局重置）。
_concede_streak = 0
_concede_last_turn = None
_concede_triggered = False
# 供界面显示的最近一次检测结果（None = 本回合没读到/还没检测过）。
_concede_last_rate = None
_concede_last_check = None
# 玩家昵称校验：最近一次“日志玩家名 vs 配置用户 ID”的判定结果，
# 以及已经上报过的 (对局代次, 是否匹配)，避免同一局反复刷同一条提示。
_name_match_result = None
_name_match_reported = None
# 炉石存活检测（进程消失 / Power.log 停滞）：状态机主循环每轮检查一次。
# 与 Web 界面共享同一个检测器实例，浮窗/网页看到的是同一份判定。
hearthstone_liveness = default_monitor()
# 最近一次“判定炉石已退出/无响应”的醒目告警（供网页横幅显示，下一轮开始时清空）。
_liveness_alert = None
# 连续“推荐读取失败（RETRY）”次数：只作为存活告警文案里的旁证，帮助判断卡在哪。
_ocr_fail_streak = 0
# 盒子推荐失效兜底（R18K）：每局 initialize 时按 box_fallback_settings 构建；
# None = 未开启/策略不可用。回合兜底用 planner，换牌兜底用 chooser。
_box_fallback = None
# 调试快照写盘节流：日志每次变化都全量序列化整个 log_state 会拖慢主循环，
# 只在间隔 SNAPSHOT_WRITE_INTERVAL 秒后重新写盘。（定义于 config.py）
_last_snapshot_write = 0.0
# ---------------------------------------------------------------- 活人感：对手新随从
# 记录本局已经见过的对手随从 entity_id：对手回合里出现新 id 就把鼠标移上去
# 随机悬停 0.2~1.5s（只移动不点击）。None = 本局还没取到基线快照（首次只记录、
# 不悬停，避免一进对局就对着一堆已有随从乱晃）。
_oppo_minion_ids = None
_my_hand_card_ids = None
# 一次最多悬停几个新随从：对手一口气铺满场（token/亡语）时不至于长时间发呆。
OPPO_MINION_HOVER_PER_BATCH = 3
# ---------------------------------------------------------------- 上分停止 / 控分
# 每局对战结束后读结算界面的段位数字，命中用户设定的目标就把「本局结束后停止」
# 置位（见 _read_rank_target / DEFAULT_RANK_STOP）。
#   _rank_stop_triggered      : 本局已命中并已请求停止（每局由 reset_game_session 复位）。
#   _rank_stop_stop_reason    : 给网页横幅显示的中文停止原因。
#   _keep_score_count         : 控分模式已投降的局数（供页面显示"压了几局"）。
_rank_stop_triggered = False
_rank_stop_stop_reason = None
_keep_score_count = 0
# 最近一次段位读数（供 Web / 浮窗显示，None = 还没读过）与它发生在哪一步
# （"点「开始」前" / "点「开始」后" / "选择套牌界面"）——页面据此说明"到底检测了没有"。
_rank_last_read = None
_rank_last_phase = None

# ---------------------------------------------------------------- 启动耗时
# 用户反馈「浮窗点开始后按钮变了，但鼠标要等好一会才动」。启动链路里原先有几段
# 固定等待（主界面 sleep 3s、选套牌 sleep 2s、界面识别 3s 一次），光看现象无法
# 判断停在哪一步。这里给每个阶段打一行「进入对战 +x.xs：阶段」，一次自动化最多
# 打几条；里程碑只在本轮启动后的 _START_LOG_LIMIT 秒内输出，避免长时间运行后误报。
_START_T0 = None
_START_MILESTONES = set()
_START_LOG_LIMIT = 30.0


def _sleep_interruptible(seconds: float) -> None:
    """Sleep up to `seconds`, waking immediately when immediate stop is requested."""
    if quitting_flag or shutdown_event.is_set():
        sys.exit(0)
    delay = max(0.0, float(seconds))
    if delay <= 0.0:
        return
    if shutdown_event.wait(timeout=delay) or quitting_flag:
        sys.exit(0)


def _start_milestone(label: str) -> None:
    """记录并打印一条启动阶段耗时（同一阶段本轮只打一次）。"""
    if _START_T0 is None or label in _START_MILESTONES:
        return
    elapsed = time.monotonic() - _START_T0
    if elapsed > _START_LOG_LIMIT:
        return
    _START_MILESTONES.add(label)
    try:
        sys_print(f"[SYS] 进入对战 +{elapsed:.1f}s：{label}")
    except Exception:
        pass


def _reset_start_milestones() -> None:
    """每轮自动化开始：重新计时、清空已打过的阶段。"""
    global _START_T0
    _START_T0 = time.monotonic()
    _START_MILESTONES.clear()


def _automation_state():
    snapshot = refresh_snapshot()
    if snapshot is None:
        raise RuntimeError("power_log_snapshot_unavailable")
    snapshot.log_revision = log_state.revision
    return snapshot


def _automation_state_with_revision():
    snapshot = _automation_state()
    return snapshot, log_state.revision


def _wait_for_choice_option(parent_id, card_id):
    """Wait for the played choose-one card's sub-options to reach Power.log."""
    timeout = float(getattr(
        recommendation_config, "result_timeout_seconds", 5.0) or 5.0)
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() <= deadline:
        if shutdown_event.is_set():
            raise ActionCancelled("stopped")
        try:
            option = (getattr(_automation_state(), "power_options", {})
                      or {}).get(parent_id)
        except Exception:
            option = None
        choices = (option or {}).get("choices") or {}
        if any(choice.get("card_id") == card_id
               and choice.get("error") in (None, "NONE")
               for choice in choices.values()):
            return True
        if shutdown_event.wait(0.05):
            raise ActionCancelled("stopped")
    return False


def _mulligan_stability_key(evidence):
    """换牌 OCR 的「结论指纹」：解析出的号位集合；解析不出动作时退回归一化原文。

    为什么换牌不能只按 OCR 原文判稳：换牌面板要一次读最多 4 行「替换N号位卡牌」，
    OCR 常把同一行读成合并/拆分的两行、或偶尔漏掉一行 ⇒ 原文一抖，整轮读取就
    判 `recommendation_not_stable`，可实际要点的号位根本没变。只要解析出的号位
    集合一致，点下去的结果完全相同。
    解析失败时退回原文，让后面照样报 `recommendation_is_not_mulligan`
    （那条提示比 not stable 准确：说明面板不在/写的不是留牌建议）。
    """
    text = getattr(evidence, "normalized_text", "") or ""
    parser = recommendation_parser
    if parser is not None:
        try:
            action = parser.parse(evidence, 0, 0)
        except Exception:
            action = None
        if action is not None and action.action == ActionKind.MULLIGAN:
            return ("mulligan", tuple(action.mulligan_slots))
    return ("text", text)


def _describe_ocr_attempts(attempts) -> str:
    """把失败那几帧的 OCR 结果压成一行：同样的行只留一次，置信度取最低。"""
    lines = []
    confidences = []
    unreadable = 0
    for item in attempts or ():
        if not item:
            unreadable += 1
            continue
        text, confidence = item
        confidences.append(float(confidence))
        for line in str(text or "").splitlines():
            line = line.strip()
            if line and line not in lines:
                lines.append(line)
    parts = ["读到：" + " / ".join(lines[:6])] if lines else ["没读到留牌文字"]
    if confidences:
        parts.append(f"最低置信度 {min(confidences):.2f}")
    if unreadable:
        parts.append(f"{unreadable} 帧读不清")
    return "；".join(parts)


def _dump_mulligan_ocr_failure(detail: str, source: str = "OCR"):
    """换牌读取失败时存一张「整屏 + 黄绿框」诊断图，供核对框偏没偏。

    ``source`` 是实际失败的 reader（"DOM"/"OCR"）：纯 DOM 模式下文字来自盒子
    页面，框只作现场留痕 —— 2026-11-13 的日志把 DOM 失败打成「换牌 OCR
    未稳定」，照着提示去重校准 OCR 区域是白费功夫。

    框就是程序真正截去 OCR 的 `mulligan_recommendation_roi`（黄绿色，与校准
    窗口第 2 项「换牌推荐面板」同色）。框没罩住留牌建议 → 重新校准；
    罩住了但框内文字在变/没有字 → 盒子面板还没刷新好。

    节流：每 20s 最多一张、每轮自动化最多 8 张（失败会每 5s 重试，不能每个
    重试都写盘）。任何一步出错都静默返回 None —— 诊断不能反过来影响换牌。
    """
    global _mulligan_ocr_dump_at, _mulligan_ocr_dump_count
    now = time.time()
    if _mulligan_ocr_dump_count >= 8 or now - _mulligan_ocr_dump_at < 20.0:
        return None
    _mulligan_ocr_dump_at = now
    _mulligan_ocr_dump_count += 1
    try:
        from pathlib import Path

        import cv2
        import numpy as np

        from hpc_operator.viewport import screen_regions

        from hpc_operator.viewport.display_mapping import (
            box_to_screen,
            display_mapping,
            monitor_bounds_for_window,
        )

        mon_box = monitor_bounds_for_window()
        frame = get_screen._bitblt_region(mon_box)
        if frame is None:
            frame = get_screen.catch_screen()
            mon_box = (0, 0, 0, 0)
        if frame is None:
            return None
        # catch_screen / _bitblt_region 给的是桌面 BGRA（且可能不连续）：转成 BGR 再画。
        image = np.ascontiguousarray(frame[:, :, :3])
        mapping = display_mapping()
        roi = (tuple(recommendation_config.mulligan_recommendation_roi)
               if recommendation_config is not None else ())
        box = box_to_screen(roi, mapping) if roi else (0, 0, 0, 0)
        hex_color = screen_regions.MULLIGAN_RECOMMENDATION_COLOR.lstrip("#")
        color = tuple(int(hex_color[i:i + 2], 16) for i in (4, 2, 0))  # RGB→BGR
        ox, oy = int(mon_box[0]), int(mon_box[1])
        cv2.rectangle(image, (box[0] - ox, box[1] - oy), (box[2] - ox, box[3] - oy), color, 3)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        from hpc_operator.paths import resolve_runtime_dir as _resolve_runtime_dir
        folder = (_resolve_runtime_dir() / "logs"
                  / f"换牌OCR诊断_{time.strftime('%Y%m%d')}" / stamp)
        folder.mkdir(parents=True, exist_ok=True)
        cv2.imencode(".png", image)[1].tofile(str(folder / "截图.png"))
        client = f"{mapping.width}×{mapping.height}" if mapping is not None else "未知"
        (folder / "说明.txt").write_text(
            f"换牌 {source} 未读到推荐诊断\n"
            f"时间       {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"客户区     {client}\n"
            f"截取区域   {roi}（基准 1920×1080 的客户区相对坐标）\n"
            f"屏幕坐标   {box}\n"
            f"读取结果   {detail}\n"
            "\n截图里的黄绿框 = 程序截给换牌 OCR 的区域（校准窗口第 2 项同色）。\n"
            + (
                "· 框没罩住盒子的「留牌建议」→ 打开校准窗口，把第 2 项拖到留牌建议上"
                "保存（那一项现在有实时 OCR 预览，能直接看到读到什么）；\n"
                if source == "OCR" else
                "· 纯 DOM 模式：截图只作现场留痕，面板文字来自盒子页面，"
                "先看日志里 dump 的 box_dom_*.txt 有没有「替换」句式；\n"
            )
            + "· 框罩住了但框内文字在变/没有字 → 盒子面板还没刷新好，等重试即可；\n"
            "· 客户区不是 16:9 或太小 → 先把炉石窗口设成 1920×1080（或 16:9 尺寸）再校准。\n",
            encoding="utf-8",
        )
        return str(folder)
    except Exception:
        return None


def _report_mulligan_ocr_failure(exc, source: str = "OCR") -> None:
    """换牌读取失败留痕：读到什么只打一次（原因变了才再打）+ 落一张诊断图。

    ``source`` 是实际失败的 reader："DOM" 时文字来自盒子页面，报成「换牌
    OCR 未稳定」会把人引去重校准 OCR 区域（2026-11-13 15:42 就是这样）。
    """
    global _mulligan_ocr_detail_key
    detail = _describe_ocr_attempts(getattr(exc, "attempts", ()))
    if not detail or detail == _mulligan_ocr_detail_key:
        return
    _mulligan_ocr_detail_key = detail
    try:
        warn_print(f"[SYS] 换牌 {source} 未读到推荐：{detail}")
    except Exception:
        pass
    folder = _dump_mulligan_ocr_failure(detail, source)
    if folder:
        try:
            warn_print(f"[SYS] 换牌诊断截图已保存：{folder}")
        except Exception:
            pass


def current_strategy_label():
    """当前策略的中文名（盒子AI / 任务牧 / 动物园术 / ...），供网页与浮窗显示。

    “本局听谁的”只有一个来源：网页「基础配置 → 策略选择」（config.strategy_setting）。
    盒子AI 走 OCR 读推荐面板，本地卡组走 ai/ 下策略的 search；判据就是
    config.uses_box_ai()，不额外维护 using_hsbox 之类的标志变量。
    """
    return strategy_label(effective_strategy_setting())


def _log_current_strategy():
    """开局把「本局算法」打到日志，方便回看这一局到底听谁的。"""
    try:
        print(f"[SYS] 本局算法：{current_strategy_label()}")
        fallback = _box_fallback
        if fallback:
            print(
                "[SYS] 盒子兜底：本地「"
                f"{fallback['label']}」（连续 {fallback['fail_streak']} 次 / "
                f"{fallback['stall_seconds']:g}s 无进展时接管）")
        elif effective_uses_box_ai():
            print("[SYS] 盒子兜底：未开启")
    except Exception:
        pass


def _local_mulligan_chooser(state):
    """解耦推理层留牌：调用当前 DecisionEnginePort.choose_mulligan()（返回 0 基下标）。"""
    try:
        engine = get_decision_engine()
        try:
            return tuple(engine.choose_mulligan(state, stopped=shutdown_event.is_set) or ())
        except TypeError:
            return tuple(engine.choose_mulligan(state) or ())
    except Exception as exc:
        tail = hs_logging.format_exception_tail(exc)
        suffix = f" [{tail}]" if tail else ""
        print(f"[ERROR] HearthPilot 留牌不可用，本局全部保留：{type(exc).__name__}: {exc}{suffix}")
        return ()


def _build_box_fallback():
    """旧版规则卡组兜底已由 HearthPilot 替代，默认不启用本地规则兜底。"""
    return None


def initialize_recommendation_automation():
    """Rebuild per-game Operation Layer flows wired to the decoupled DecisionEnginePort.

    每局重建轻量的 RecommendationFlow / MulliganFlow 与配置快照，而昂贵的
    HearthPilot 推理进程（.NET 10 + PyTorch MPS）与 Apple Vision OCR 跨局热复用。
    """
    global auto_mulligan_flow, recommendation_flow
    global recommendation_config, recommendation_capture, mulligan_capture
    global recommendation_parser, recommendation_reader
    global mulligan_reader, recommendation_validator, _box_fallback
    global _box_dom_dom_only, _box_dom_dom_reader, _box_dom_mulligan_reader
    global _box_dom_mulligan_dumped, _box_dom_ocr_fallback

    recommendation_config = RecommendationConfig()
    recommendation_capture = None
    mulligan_capture = None

    if recommendation_parser is None:
        recommendation_parser = RecommendationParser()

    if recommendation_reader is None:
        recommendation_reader = StableRecommendationReader(
            recommendation_config, get_shared_ocr_adapter(),
            text_normalizer=recommendation_parser.normalize_action_text)
    if mulligan_reader is None:
        mulligan_reader = StableRecommendationReader(
            recommendation_config, recommendation_reader.backend,
            text_normalizer=recommendation_parser.normalize_action_text,
            stability_key=_mulligan_stability_key)
        recommendation_validator = RecommendationValidator(
            recommendation_config)

    _box_dom_dom_only = False
    _box_dom_dom_reader = None
    _box_dom_mulligan_reader = None
    _box_dom_mulligan_dumped = False
    _box_dom_ocr_fallback = False

    strategy = effective_strategy_setting()
    box_ai = effective_uses_box_ai(strategy)
    engine = None
    active_reader = active_mulligan_reader = None
    if box_ai:
        settings = box_dom_settings()
        (recommendation_capture, active_reader), (mulligan_capture, active_mulligan_reader) = (
            _box_recommendation_inputs(recommendation_config, recommendation_parser, settings))
        _box_dom_ocr_fallback = not settings["enabled"] or settings["ocr_fallback"]
        if settings["enabled"]:
            _box_dom_dom_only = settings["dom_only"]
            _box_dom_dom_reader = active_reader
            _box_dom_mulligan_reader = active_mulligan_reader
        else:
            # 仅在纯盒子 OCR 模式下异步预热 PaddleOCR；盒子 DOM 模式全程走 DOM/Power.log/像素识别，
            # 不在启动时拉起 500MB+ 的 PaddleOCR，避免与启动流程抢占 GIL/导入锁导致卡顿。
            ocr_warmup = getattr(getattr(recommendation_reader, "backend", None), "warmup_async", None)
            if callable(ocr_warmup):
                ocr_warmup()
    else:
        engine = get_decision_engine(strategy)
        engine.reset_game()
        warmup = getattr(engine, "warmup_async", None)
        if callable(warmup):
            warmup()

    def read_box_mulligan():
        evidence = active_mulligan_reader.read(
            lambda: mulligan_capture.capture(ocr_panel_ok=True),
            mulligan_capture.crop_recommendation,
        )
        action = recommendation_parser.parse(
            evidence, log_state.game_num_turns_in_play, log_state.revision)
        if action.action != ActionKind.MULLIGAN:
            raise RuntimeError("recommendation_is_not_mulligan")
        return action

    auto_mulligan_flow = MulliganFlow(
        click, read_box_mulligan, _automation_state,
        action_context=click.hearthstone_action_session,
        stopped=shutdown_event.is_set,
        first_delay=recommendation_config.mulligan_post_ocr_delay_seconds,
        retry_delay=recommendation_config.mulligan_post_ocr_delay_seconds,
        local_chooser=_local_mulligan_chooser)

    _box_fallback = None
    _custom_delays = {}
    try:
        from hpc_operator.perception.config import _user_delays
        _custom_delays = _user_delays() or {}
    except Exception:
        _custom_delays = {}
    _eff_post_delay = (
        recommendation_config.post_action_delay_seconds
        if box_ai or "post_action_delay_seconds" in _custom_delays
        else min(0.10, float(recommendation_config.post_action_delay_seconds))
    )
    _eff_draw_delay = (
        recommendation_config.draw_extra_delay_per_card_seconds
        if box_ai or "draw_extra_delay_per_card_seconds" in _custom_delays
        else min(0.15, float(recommendation_config.draw_extra_delay_per_card_seconds))
    )
    _eff_retry_delay = (
        recommendation_config.unconfirmed_retry_delay_seconds
        if box_ai or "unconfirmed_retry_delay_seconds" in _custom_delays
        else min(0.45, float(recommendation_config.unconfirmed_retry_delay_seconds))
    )
    _eff_result_timeout = (
        recommendation_config.result_timeout_seconds
        if box_ai or "result_timeout_seconds" in _custom_delays
        else min(2.0, float(recommendation_config.result_timeout_seconds))
    )
    recommendation_flow = RecommendationFlow(
        capture=recommendation_capture,
        reader=active_reader,
        parser=recommendation_parser if box_ai else None,
        state_supplier=_automation_state_with_revision,
        adapter=RecommendationAdapter(),
        validator=recommendation_validator,
        controller=manual_controller,
        sleep=_scan_aware_sleep,
        result_timeout=_eff_result_timeout,
        post_action_delay=_eff_post_delay,
        hand_animation_delay=HandAnimationDelay(seconds_per_card=0.45),
        unconfirmed_retry_delay=_eff_retry_delay,
        pending_timeout=3.0,
        draw_extra_delay_per_card=_eff_draw_delay,
        post_action_pause=_human_like_post_action_pause,
        stopped=shutdown_event.is_set,
        box_ai=box_ai,
        planner=engine,
        joint=False,
        strategy_name=strategy,
        fallback_planner=None,
        fallback_enabled=False,
    )
    _log_current_strategy()


_turn_start_delay_key = None
_my_turn_started_at = 0.0
_greeted_game_generation = None
_well_played_game_generation = None


def _is_start_emote_enabled() -> bool:
    try:
        from hpc_operator.perception.config import _load_ui_config, DEFAULT_HUMAN_LIKE_EXTRAS

        hl = (_load_ui_config() or {}).get("human_like")
        if isinstance(hl, dict) and hl.get("start_emote_enabled") is not None:
            return bool(hl.get("start_emote_enabled"))
        return bool(DEFAULT_HUMAN_LIKE_EXTRAS.get("start_emote_enabled", True))
    except Exception:
        return True


def _is_lethal_emote_enabled() -> bool:
    try:
        from hpc_operator.perception.config import _load_ui_config, DEFAULT_HUMAN_LIKE_EXTRAS

        hl = (_load_ui_config() or {}).get("human_like")
        if isinstance(hl, dict) and hl.get("lethal_emote_enabled") is not None:
            return bool(hl.get("lethal_emote_enabled"))
        return bool(DEFAULT_HUMAN_LIKE_EXTRAS.get("lethal_emote_enabled", False))
    except Exception:
        return False


def _has_lethal_signal(snapshot) -> bool:
    """Detect whether we currently have lethal (HearthPilot >=99.5%, Box >=99.5%, or open board lethal)."""
    try:
        if not effective_uses_box_ai():
            pilot_rate = decision_engine_win_rate()
            if pilot_rate is not None and float(pilot_rate) >= 99.5:
                return True
        else:
            box_rate = _read_box_dom_ai_win_rate()
            if box_rate is None:
                box_rate = _concede_last_rate
            if box_rate is not None and float(box_rate) >= 99.5:
                return True
    except Exception:
        pass
    if snapshot is None:
        return False
    try:
        oppo_hero = getattr(snapshot, "oppo_hero", None)
        if oppo_hero is None:
            return False
        if getattr(oppo_hero, "immune", 0):
            return False
        oppo_ehp = int(getattr(oppo_hero, "max_health", 0) or 0) - int(getattr(oppo_hero, "damage", 0) or 0) + int(getattr(oppo_hero, "armor", 0) or 0)
        if oppo_ehp <= 0:
            return True
        oppo_minions = getattr(snapshot, "oppo_minions", None) or ()
        if any(getattr(m, "taunt", False) and not getattr(m, "stealth", False) for m in oppo_minions):
            return False
        ready_dmg = 0
        for m in (getattr(snapshot, "my_minions", None) or ()):
            if getattr(m, "can_attack", False) and not getattr(m, "cant_attack_heroes", False):
                atk = max(0, int(getattr(m, "attack", 0) or 0))
                mult = 2 if getattr(m, "windfury", 0) else 1
                ready_dmg += atk * mult
        my_hero = getattr(snapshot, "my_hero", None)
        if my_hero is not None and not getattr(my_hero, "exhausted", 1) and not getattr(my_hero, "frozen", 0) and not getattr(my_hero, "cant_attack", 0):
            ready_dmg += max(0, int(getattr(my_hero, "attack", 0) or 0))
        return ready_dmg >= oppo_ehp
    except Exception:
        return False


def _maybe_send_lethal_emote(snapshot=None, *, force_on_win: bool = False) -> bool:
    """When enabled, send '打得不错' (Well Played) at most once per game on lethal."""
    global _well_played_game_generation
    if quitting_flag or shutdown_event.is_set():
        return False
    try:
        if get_user_priority_controller().is_active_and_enabled():
            return False
        rt = _get_humanization_runtime()
        if not rt.config.enabled or not _is_lethal_emote_enabled():
            return False
        gen = getattr(log_state, "game_generation", None)
        if gen is None or _well_played_game_generation == gen:
            return False
        if not force_on_win and not _has_lethal_signal(snapshot):
            return False
        _well_played_game_generation = gen
        click.sys_print("[SYS] 交互节拍：终局礼仪表情「打得不错」")
        click.run_hearthstone_action(click.send_well_played_emote)
        return True
    except ActionCancelled:
        raise
    except Exception:
        return False


def _get_humanization_runtime():
    return click.get_humanization_runtime()[0]


def _interruptible_idle_sleep(seconds: float) -> None:
    total = max(0.0, float(seconds or 0.0))
    if total > 0 and shutdown_event.wait(total):
        raise ActionCancelled("stopped")


def _current_turn_context(snapshot=None):
    from hpc_operator.core.adapters.input.humanization.pacing import TurnContext

    try:
        mana = int(getattr(log_state, "my_last_mana", 0) or 0)
    except Exception:
        mana = 0
    try:
        hand_size = len(getattr(snapshot, "my_hand_cards", None) or ())
        my_board = len(getattr(snapshot, "my_minions", None) or ())
        oppo_board = len(getattr(snapshot, "oppo_minions", None) or ())
        turn_no = int(getattr(snapshot, "game_num_turns_in_play", 1) or 1)
    except Exception:
        hand_size = my_board = oppo_board = 0
        turn_no = 1
    return TurnContext(
        mana=mana,
        max_mana=mana,
        hand_size=hand_size,
        my_board_size=my_board,
        oppo_board_size=oppo_board,
        turn_number=turn_no,
    )


def _on_player_turn_became_ready(snapshot, probe_key) -> None:
    global _turn_start_delay_key, _my_turn_started_at, _greeted_game_generation
    try:
        rt = _get_humanization_runtime()
        turn_val = getattr(snapshot, "game_num_turns_in_play", None)
        rt.on_turn_start(turn_val)
        if _turn_start_delay_key != probe_key:
            _my_turn_started_at = time.monotonic()
        if not rt.config.enabled or _turn_start_delay_key == probe_key:
            return
        _turn_start_delay_key = probe_key
        if get_user_priority_controller().is_active_and_enabled():
            return

        # AutoHS 经典开局礼貌互动：每局我方首个回合（先手 T1 / 后手 T2）发送一次「你好」表情
        gen = getattr(log_state, "game_generation", None)
        turn_int = int(turn_val or 0)
        if (
            0 < turn_int <= 2
            and gen is not None
            and _greeted_game_generation != gen
            and _is_start_emote_enabled()
        ):
            _greeted_game_generation = gen
            try:
                click.sys_print("[SYS] 交互节拍：开局礼仪表情「你好」")
                click.run_hearthstone_action(click.send_greeting_emote)
            except ActionCancelled:
                raise
            except Exception:
                pass

        if str(effective_strategy_setting() or "").startswith(("ext:", "http:", "agent:")):
            # 外部大模型 / 远程策略 / Coding Agent 本身每步已有 ~1s 真实推理耗时，不再叠加人工回合初空等
            return
        ctx = _current_turn_context(snapshot)
        delay = rt.sample_turn_start_delay(ctx)
        if delay > 0:
            click.sys_print(f"[SYS] 交互节拍 延时 {delay:.1f}s 后（回合初盘面稳定）")
            if rt.config.idle.think_hand_hover_enabled and rt.time_budget.allow_idle():
                hm = click._build_humanized_mouse(
                    cfg=rt.config, client_space=True, require_foreground=True,
                )
                idle_mgr = rt.create_idle_manager(hm, sleep_fn=_scan_aware_sleep)
                idle_mgr.perform_thinking_window(
                    delay,
                    hand_size=max(1, ctx.hand_size or 5),
                    oppo_board_count=ctx.oppo_board_size,
                    my_board_count=ctx.my_board_size,
                    allow_hand_hover=True,
                    interrupt_check=shutdown_event.is_set,
                    tick=_scan_tick,
                )
            else:
                _scan_aware_sleep(delay)
            click.sys_print("[SYS] 延时结束")
    except Exception:
        pass


_LAST_IDLE_LOG_AT = 0.0
_LAST_IDLE_ERROR_AT = 0.0


def _log_opponent_idle_action(kind: str) -> None:
    global _LAST_IDLE_LOG_AT
    now = time.monotonic()
    if now - _LAST_IDLE_LOG_AT < 4.0:
        return
    labels = {
        "board_click": "点击棋盘彩蛋",
        "observe_hand_sweep": "划拉手牌",
        "observe_minion": "查看场上随从",
        "observe_new_minion": "查看对手新随从",
    }
    label = labels.get(kind)
    if not label:
        return
    _LAST_IDLE_LOG_AT = now
    click.sys_print(f"[SYS] 交互节拍：{label}")


def _run_opponent_turn_idle_step(snapshot) -> None:
    global _LAST_IDLE_ERROR_AT
    try:
        if get_user_priority_controller().is_active_and_enabled():
            return
        rt = _get_humanization_runtime()
        if not rt.config.enabled or not rt.config.idle.opponent_turn_enabled:
            return
        hand_size = len(getattr(snapshot, "my_hand_cards", None) or ()) or 5
        oppo_board_count = len(getattr(snapshot, "oppo_minions", None) or ())
        my_board_count = len(getattr(snapshot, "my_minions", None) or ())

        def _should_stop() -> bool:
            if shutdown_event.is_set():
                return True
            try:
                return bool(log_state.is_my_turn)
            except Exception:
                return False

        hm = click._build_humanized_mouse(
            cfg=rt.config,
            client_space=True,
            require_foreground=True,
            require_hearthstone_point=True,
        )
        rt.opponent_idle(hm, sleep_fn=_interruptible_idle_sleep).step(
            interrupt_check=_should_stop,
            oppo_board_count=oppo_board_count,
            my_board_count=my_board_count,
            hand_size=hand_size,
            on_action=_log_opponent_idle_action,
        )
    except ActionCancelled:
        raise
    except Exception as exc:
        now = time.monotonic()
        if now - _LAST_IDLE_ERROR_AT >= 15.0:
            _LAST_IDLE_ERROR_AT = now
            warn_print(f"[SYS] 对手回合节拍异常：{exc}")


def _record_human_session_game_end() -> None:
    try:
        rt = _get_humanization_runtime()
        if not rt.config.enabled:
            return
        pause_s = rt.record_game_completed()
        if pause_s > 0:
            click.sys_print(f"[SYS] 交互节拍 局间冷却 {pause_s:.0f}s")
            _interruptible_idle_sleep(pause_s)
            rt.session_rhythm.mark_break_taken()
    except ActionCancelled:
        raise
    except Exception:
        pass


def _sync_human_like_hand_events(snapshot) -> None:
    """Detect newly acquired friendly hand cards (post-mulligan) and notify humanization runtime."""
    global _my_hand_card_ids
    if snapshot is None:
        return
    try:
        if int(getattr(snapshot, "game_num_turns_in_play", 0) or 0) <= 0:
            return
        cards = list(getattr(snapshot, "my_hand_cards", None) or ())
    except Exception:
        return
    ids = {cid for cid in (getattr(c, "entity_id", None) for c in cards) if cid is not None}
    if _my_hand_card_ids is None:
        _my_hand_card_ids = ids
        return
    new_ids = ids - _my_hand_card_ids
    _my_hand_card_ids = ids
    if not new_ids:
        return
    new_indices = [idx for idx, card in enumerate(cards) if getattr(card, "entity_id", None) in new_ids]
    try:
        rt = _get_humanization_runtime()
        if rt.config.enabled:
            rt.notify_hand_cards_added(len(new_ids), new_indices)
    except Exception:
        pass


def _human_like_post_action_pause(action_kind=None) -> bool:
    """「活人感」延时：只在“对局中识别盒子意见并执行完”之后调用。

    只由 RecommendationFlow 在对局内动作执行成功后调用，返回 True 表示本次延时
    已被接管（随机 0.5~3s + 鼠标悬停），流程层不再叠加固定延时。未开启时返回
    False，走原来的固定「操作后延时」。匹配对手、选卡组、错误弹窗取消这类非推荐
    动作不会经过这里；**换牌也不经过这里**（MulliganFlow 不接这个挂点）。

    action_kind：刚执行完的动作类型（ActionKind，可能为 None）。**攻击类动作不做
    活人感表演**（出手后还盯着手牌最像脚本，而且攻击常常是连着来的）：直接返回
    False，让流程走正常的固定「操作后延时」去读下一条推荐。星舰发射同理——它也是
    场面上的动作（点场上星舰 → 点发射按钮），不看手牌。换牌（MULLIGAN）也跳过：
    即便将来有人重新挂上挂点，也绝不在换牌后随机看手牌。其它动作（出牌/技能/
    交易/地标）才看手牌。

    门禁是“总开关 + 看卡牌”：「随机延时」本身就是手牌悬停的那段等待窗口，所以
    关掉「看卡牌」= 连随机延时一起关掉（回到固定「操作后延时」），不再走到
    click.human_like_pause()。对手随从悬停是另一个独立开关，互不影响。
    """
    try:
        settings = human_like_settings()
        if not settings.get("enabled"):
            return False
        if str(effective_strategy_setting() or "").startswith(("ext:", "http:", "agent:")):
            # 外部大模型 / Coding Agent 每步推理已自带真实人类级思考间隔，跳过额外步间随机延时避免双重叠加卡顿
            return False
        # 烧绳保护：单回合已耗时超过 32s（如硬币贼/法术萨高连击回合或古神长动画）时自动切入极速收官，杜绝烧绳超时
        if _my_turn_started_at > 0 and (time.monotonic() - _my_turn_started_at) >= 32.0:
            return False
        if action_kind == ActionKind.ATTACK:
            try:
                latest = refresh_snapshot()
            except Exception:
                latest = None
            active_snap = latest if latest is not None else _snapshot_cache
            rt = _get_humanization_runtime()
            ctx = _current_turn_context(active_snap)
            interval = rt.sample_attack_interval(ctx)
            _scan_aware_sleep(interval)
            return True
        if not settings.get("hand_hover_enabled", True):
            return False
        # ActionKind 是 str 枚举，所以字符串 "attack" 也能匹配上。
        # MULLIGAN 是防御性兜底：换牌流程本来就不挂这个挂点。
        # SELECT_TARGET 是同一次出牌的收尾（选项结算后点目标），不额外看手牌。
        # USE_ABILITY 是古神随从的场面动作（点随从 → 点技能 → 目标），和攻击/
        # 星舰同类，同样不看手牌。
        if action_kind in (
            ActionKind.LAUNCH_STARSHIP,
            ActionKind.MULLIGAN,
            ActionKind.SELECT_TARGET,
            ActionKind.USE_ABILITY,
            ActionKind.USE_MINION_ABILITY,
            ActionKind.CHOOSE_DISCOVER,
            ActionKind.ASSEMBLE_CHOICE,
            ActionKind.TIMELINE_KEEP,
            ActionKind.TIMELINE_UNDO,
            ActionKind.END_TURN,
        ):
            return False
        try:
            latest = refresh_snapshot()
        except Exception:
            latest = None
        active_snap = latest if latest is not None else _snapshot_cache
        _sync_human_like_hand_events(active_snap)
        try:
            _get_humanization_runtime()
            click.set_active_turn_context(_current_turn_context(active_snap))
        except Exception:
            pass
        click.human_like_pause(
            stop_event=shutdown_event,
            tick=_scan_tick,
            allow_hand_hover=(action_kind != ActionKind.END_TURN),
        )
        return True
    except Exception as exc:
        try:
            tail = hs_logging.format_exception_tail(exc)
            suffix = f" [{tail}]" if tail else ""
            print(f"[ERROR] 节拍延时异常，回退固定间隔：{type(exc).__name__}: {exc}{suffix}")
        except Exception:
            pass
        return False


def _scan_tick(force=False):
    """我方回合内的「扫描心跳」：至少每 2 秒读一次屏（只读，绝不点击）。

    用户 2026-10-31：「直到扫描到回合结束并点击，否则应该一直扫描并执行」。
    作用：① 浮窗「OCR 扫描」框始终有最新读数，不会“卡住时没有 OCR 扫描”；
    ② 读屏本身是“回合还在不在我方”的第二信号（读到「对手回合」= 已经换人）。
    对手回合/还没进对局/已经点掉结束回合时什么都不做。异常一律吞掉。
    """
    global _last_scan_tick_at
    try:
        if not _my_turn_active or log_state.game_entity_id == 0:
            return
        now = time.monotonic()
        if not force and now - _last_scan_tick_at < _TURN_SCAN_INTERVAL:
            return
        _last_scan_tick_at = now
        if _box_dom_dom_only and _box_dom_dom_reader is not None:
            # 纯 DOM 模式：扫描心跳也不截图，只顺带刷新一次 DOM 文本（读不到就算了）。
            _box_dom_dom_reader.read_dom_text()
            return
        if not effective_uses_box_ai():
            # 非盒子模式（HearthPilot / 内置规则 / 外部 SDK）全程基于 Power.log 状态推进，无需在休眠心跳里做同步 OCR
            return
        end_turn_button_present()
    except Exception:
        pass


def _scan_aware_sleep(seconds: float) -> None:
    """流程内的等待也带扫描心跳（R18H）。

    注入给 ``RecommendationFlow`` 当 ``sleep``：把等待切成 ≤0.25s 的片，每片后
    调一次 ``_scan_tick()``。总时长按**实际经过的时间**扣减，心跳的 OCR 时间
    不会把配置的延时拉长；收到停止指令就提前退出。
    """
    try:
        total = max(0.0, float(seconds or 0.0))
    except (TypeError, ValueError):
        total = 0.0
    started = time.monotonic()
    while True:
        if shutdown_event.is_set():
            return
        remaining = total - (time.monotonic() - started)
        if remaining <= 0:
            return
        time.sleep(min(remaining, 0.25))
        _scan_tick()


def automation_phase_state() -> dict:
    """浮窗「OCR 扫描」框空状态用：当前卡在哪一步 + 日志静默多久。

    返回 ``{"code", "label", "log_idle_s"}``：``log_idle_s`` 是 Power.log 最近
    一次有新内容距今的秒数（None = 还没读到过）；它比“没有 OCR”更能说明
    “脚本真的卡住了”。异常一律不外溢（浮窗渲染不能因此报错）。
    """
    try:
        code = str(last_automation_diagnostic or "")
        label = _diagnostic_label(code)
        idle = None
        if _log_revision_at is not None:
            idle = max(0.0, time.monotonic() - _log_revision_at)
        return {"code": code, "label": label, "log_idle_s": idle}
    except Exception:
        return {"code": "", "label": "", "log_idle_s": None}


def _diagnostic_label(code: str) -> str:
    """诊断码 → 中文说明（``observe:x`` / ``retry:x`` 取后缀再查表）。"""
    code = str(code or "").strip()
    if not code:
        return ""
    for prefix in ("observe:", "retry:"):
        if code.startswith(prefix):
            code = code[len(prefix):]
            break
    return _DIAGNOSTIC_LABELS.get(code, code)


def _human_like_opponent_minions(snapshot) -> int:
    """对手场上出现新随从时，鼠标移上去随机悬停 0.2~1.5s（活人感）。

    只在【对手回合】悬停：那时脚本本来就在空转等对手，不会拖慢自己的出牌；
    我方回合出现的“新随从”只记入基线，不悬停（避免打断自己的操作节奏）。
    返回本次实际悬停的随从个数；未开启活人感/没有新随从时返回 0。
    """
    global _oppo_minion_ids, _my_hand_card_ids
    try:
        minions = list(getattr(snapshot, "oppo_minions", None) or ())
    except Exception:
        return 0
    ids = {mid for mid in (getattr(m, "entity_id", None) for m in minions)
           if mid is not None}
    if _oppo_minion_ids is None:
        # 本局第一份快照：只建立基线，不对已有随从悬停。
        _oppo_minion_ids = ids
        return 0
    new_ids = ids - _oppo_minion_ids
    _oppo_minion_ids = ids
    if not new_ids or getattr(snapshot, "is_my_turn", False):
        return 0
    try:
        settings = human_like_settings()
        if not settings.get("enabled"):
            return 0
    except Exception:
        return 0
    try:
        _get_humanization_runtime().notify_opponent_minion_played(len(new_ids))
    except Exception:
        pass
    if not settings.get("minion_hover_enabled", True):
        return 0
    total = len(minions)
    hovered = 0
    for index, minion in enumerate(minions):
        if getattr(minion, "entity_id", None) not in new_ids:
            continue
        if hovered >= OPPO_MINION_HOVER_PER_BATCH:
            break
        fresh = refresh_snapshot()
        if fresh is not None and getattr(fresh, "is_my_turn", False):
            break
        try:
            click.hover_opponent_minion(index, total)
            hovered += 1
        except Exception as exc:
            try:
                tail = hs_logging.format_exception_tail(exc)
                suffix = f" [{tail}]" if tail else ""
                print(f"[ERROR] 对手回合观察动作异常：{type(exc).__name__}: {exc}{suffix}")
            except Exception:
                pass
            break
    return hovered


def reset_game_session():
    """Clear every match-scoped automation state for a newly created game."""
    global active_game_generation, choose_hero_count
    global mulligan_delay_generation, player_turn_ready_key
    global last_automation_diagnostic
    global _snapshot_cache_key, _snapshot_cache, _mulligan_diagnostic_key
    global _mulligan_ocr_detail_key
    global _concede_streak, _concede_last_turn, _concede_triggered
    global _concede_last_rate, _concede_last_check
    global _name_match_result
    global _oppo_minion_ids, _my_hand_card_ids
    global _rank_stop_triggered, _rank_stop_stop_reason
    if active_game_generation >= 0 and active_game_generation != getattr(log_state, "game_generation", -1):
        try:
            from hpc_operator.telemetry.sample_library import finalize_live_match

            # `log_state` already belongs to the NEW game generation; never harvest its cards into the OLD match!
            finalize_live_match(result="INCOMPLETE", source_mode="auto", log_state=None)
        except Exception:
            pass
    initialize_recommendation_automation()
    active_game_generation = log_state.game_generation
    try:
        from hpc_operator.core.adapters.diag import context as _diag_ctx

        _diag_ctx.bind_game(active_game_generation)
    except Exception:  # silent-ok: diagnostics context is best-effort
        pass
    choose_hero_count = 0
    mulligan_delay_generation = None
    player_turn_ready_key = None
    last_automation_diagnostic = None
    _snapshot_cache_key = None
    _snapshot_cache = None
    _mulligan_diagnostic_key = None
    _mulligan_ocr_detail_key = None
    _concede_streak = 0
    _concede_last_turn = None
    _concede_triggered = False
    _concede_last_rate = None
    _concede_last_check = None
    # 新一局重新允许“段位目标”检测（上分停止 / 控分）：已触发的停止不再撤销，
    # 但本局标志要复位，否则下一局打完不会再检查段位。最近读数保留，方便网页显示。
    _rank_stop_triggered = False
    _rank_stop_stop_reason = None
    # 新一局重新校验昵称（换号提示按局给一次）。
    _name_match_result = None
    # 新一局重新建立“对手随从基线”，第一份快照只记录不悬停。
    _oppo_minion_ids = None
    _my_hand_card_ids = None
    if getattr(click, "_HUMAN_RUNTIME", None) is not None:
        click._HUMAN_RUNTIME.reset_match_state()
    # 卡组识别投降：清掉上一局的事实（职业/打出/揭示/开局生效卡）。
    surrender_rules.engine.reset()
    # OCR 帧缓存跨局没用（面板像素每局都变），开局清掉把内存还回去（R18F）。
    for reader in (recommendation_reader, mulligan_reader):
        clear_cache = getattr(reader, "clear_cache", None)
        if clear_cache is None:
            continue
        try:
            clear_cache()
        except Exception:
            pass
    try:
        get_user_priority_controller().on_match_reset()
    except Exception:
        pass
    click.center_mouse()


def init():
    global log_state, log_iter, choose_hero_count, active_game_generation
    global mulligan_delay_generation, player_turn_ready_key
    global last_automation_diagnostic
    global _snapshot_cache_key, _snapshot_cache, _mulligan_diagnostic_key
    global _mulligan_ocr_detail_key
    global _mulligan_ocr_dump_at, _mulligan_ocr_dump_count
    global _concede_streak, _concede_last_turn, _concede_triggered
    global _concede_last_rate, _concede_last_check
    global _name_match_result, _name_match_reported
    global _liveness_alert, _ocr_fail_streak
    global _oppo_minion_ids, _my_hand_card_ids
    global _rank_stop_triggered, _rank_stop_stop_reason
    global _rank_last_read
    global _keep_score_count
    global box_stop_reason

    old_log_iter = log_iter
    if old_log_iter is not None and hasattr(old_log_iter, "close"):
        try:
            old_log_iter.close()
        except Exception:
            pass
    log_state = LogState()
    log_iter = log_iter_func(HEARTHSTONE_LOG_ROOT)
    choose_hero_count = 0
    active_game_generation = -1
    mulligan_delay_generation = None
    player_turn_ready_key = None
    last_automation_diagnostic = None
    _snapshot_cache_key = None
    _snapshot_cache = None
    _mulligan_diagnostic_key = None
    _mulligan_ocr_detail_key = None
    _mulligan_ocr_dump_at = 0.0
    _mulligan_ocr_dump_count = 0
    _concede_streak = 0
    _concede_last_turn = None
    _concede_triggered = False
    _concede_last_rate = None
    _concede_last_check = None
    _name_match_result = None
    _name_match_reported = None
    _liveness_alert = None
    _ocr_fail_streak = 0
    _oppo_minion_ids = None
    # 段位目标（上分停止 / 控分）：新一轮自动化从头开始（最近读数与控分局数
    # 也清掉，避免显示上一次运行的旧值、或把上一轮的投降局数算进上限）。
    _rank_stop_triggered = False
    _rank_stop_stop_reason = None
    _rank_last_read = None
    _keep_score_count = 0
    # 存活检测按“本轮自动化”重新开始计数：本轮没见过的炉石进程不算“消失”，
    # 否则“启动脚本 → 脚本拉起炉石”的正常流程会被误判成闪退。
    try:
        hearthstone_liveness.reset()
    except Exception:
        pass
    shutdown_event.clear()
    box_stop_reason = ""
    try:
        from hpc_strategies.hsbox.box_api.health import reset_box_fault_tracker

        reset_box_fault_tracker()
    except Exception:
        pass
    initialize_recommendation_automation()
    click.center_mouse()


def _zone_before_update(state, container):
    """这一行会不会改 ZONE？会的话返回改之前的旧区域。

    为什么需要：`update_state()` 直接把新值写进实体，写完之后就再也拿不到
    "原来在哪个区域"，而"打出"的判据正是 HAND → PLAY。所以必须在更新前
    偷看一眼旧值。

    两种写法都要认：
    * `TAG_CHANGE Entity=[...] tag=ZONE value=PLAY` —— 只出现在**自己的牌**
      打出时（日志里自己的手牌一直是已知实体）；
    * `SHOW_ENTITY`/`FULL_ENTITY` 块里的 `tag=ZONE value=PLAY` —— **对手的牌**
      打出时日志只会先 SHOW_ENTITY 揭示 CardID，再在它自己的 tag 块里移进
      PLAY，没有 TAG_CHANGE 行。漏了后者，"对方打出过 X"的条件永远不成立。
    """
    try:
        line_type = getattr(container, "line_type", None)
        info = getattr(container, "info_dict", {}) or {}
        if str(info.get("tag") or "") != "ZONE":
            return None
        if line_type == LOG_LINE_TAG_CHANGE:
            entity = state.entity_dict.get(str(info.get("entity") or ""))
        elif line_type == LOG_LINE_TAG:
            entity = state.current_update_entity
        else:
            return None
        if entity is None:
            return None
        return str(entity.query_tag("ZONE", "") or "")
    except Exception:
        return None


_opponent_action_observer = None


def _observe_opponent_step(state, container) -> None:
    """Fail-safe passive capture of opponent-turn actions into the active sample buffer."""
    global _opponent_action_observer
    try:
        if _opponent_action_observer is None:
            from hpc_operator.telemetry.sample_library import (
                OpponentActionObserver,
                record_opponent_step,
            )

            _opponent_action_observer = OpponentActionObserver(
                on_action=lambda ev: record_opponent_step(event=ev, source_mode="auto")
            )
        _opponent_action_observer.observe_before_update(state, container)
    except Exception:
        pass


def update_log_state():
    global active_game_generation
    global _last_snapshot_write, _log_revision_at
    log_container = next(log_iter)
    if log_container.log_type == LOG_CONTAINER_ERROR:
        return False

    previous_revision = log_state.revision
    for log_line_container in log_container.message_list:
        # 卡组识别投降：先记住旧 ZONE（判断"打出"要用），再记录对手回合复盘步骤、更新状态，
        # 最后把这行喂给规则引擎（内部 try/except，绝不影响主循环）。
        prev_zone = _zone_before_update(log_state, log_line_container)
        _observe_opponent_step(log_state, log_line_container)
        ok = update_state(log_state, log_line_container)
        surrender_rules.engine.observe(log_state, log_line_container,
                                       prev_zone=prev_zone)
        # if not ok:
        #     return False

    if log_state.game_generation != active_game_generation:
        reset_game_session()

    # 日志有新内容就记一次时刻：浮窗用它判断“日志多久没更新了”（真卡住信号）。
    if log_state.revision != previous_revision:
        _log_revision_at = time.monotonic()

    # 昵称校验：日志已经给出双方玩家名时比对配置的用户 ID（对不上就提示一次）。
    check_player_name_match()

    if (DEBUG_FILE_WRITE and log_state.revision != previous_revision
            and time.time() - _last_snapshot_write
            >= SNAPSHOT_WRITE_INTERVAL):
        _last_snapshot_write = time.time()
        try:
            log_dir = resolve_runtime_dir() / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "game_state_snapshot.txt").write_text(str(log_state), encoding="utf-8")
        except OSError as exc:
            warn_print(f"调试快照写入失败，继续读取对局日志：{exc}")

    # 注意如果Power.log没有更新, 这个函数依然会返回. 应该考虑到game_state只是被初始化
    # 过而没有进一步更新的可能
    if log_state.game_entity_id == 0:
        return False

    return True


def _attach_box_tracker_info(snapshot):
    """把盒子 9222 全局结构化信息（战网号/卡表/牌库/坟场/对手/胜率）挂到快照上。"""
    if snapshot is None:
        return
    reader = _box_dom_dom_reader
    if reader is not None:
        read_global = getattr(reader, "read_global_context", None)
        if callable(read_global):
            try:
                ctx = read_global(include_home=False) or {}
                if ctx.get("connected"):
                    snapshot.box_context = ctx
                    my_state = ctx.get("my") or {}
                    oppo_state = ctx.get("oppo") or {}
                    if my_state or oppo_state:
                        snapshot.box_tracker_state = {"my": my_state, "oppo": oppo_state}
                    if my_state.get("deck"):
                        snapshot.box_deck_cards = dict(my_state["deck"])
                    if my_state.get("graveyard"):
                        snapshot.box_graveyard_cards = dict(my_state["graveyard"])
                    return
            except Exception:
                pass
    if effective_uses_box_ai() or reader is None:
        return
    read_full = getattr(reader, "read_full_tracker", None)
    if callable(read_full):
        try:
            full = read_full() or {}
            my_state = full.get("my") or {}
            oppo_state = full.get("oppo") or {}
            if my_state or oppo_state:
                snapshot.box_tracker_state = full
                if my_state.get("deck"):
                    snapshot.box_deck_cards = dict(my_state["deck"])
                if my_state.get("graveyard"):
                    snapshot.box_graveyard_cards = dict(my_state["graveyard"])
                return
        except Exception:
            pass
    read_both = getattr(reader, "read_deck_and_graveyard", None)
    if not callable(read_both):
        return
    try:
        deck_cards, graveyard_cards = read_both()
        if deck_cards:
            snapshot.box_deck_cards = deck_cards
        if graveyard_cards:
            snapshot.box_graveyard_cards = graveyard_cards
    except Exception:
        pass


def refresh_snapshot():
    """Read pending Power.log events and build a fresh manual snapshot."""
    global _snapshot_cache_key, _snapshot_cache
    if not update_log_state():
        return None
    cache_key = (log_state.game_generation, log_state.revision)
    if cache_key != _snapshot_cache_key:
        _snapshot_cache = StrategyState(log_state)
        _attach_box_tracker_info(_snapshot_cache)
        _snapshot_cache_key = cache_key
    if _snapshot_cache is not None:
        # 同步 PowerTaskList 客户端动画进度标量（不触碰 log_state.revision，避免触发整份快照深拷贝）。
        _snapshot_cache.has_task_list_stream = bool(
            getattr(log_state, "has_task_list_stream", False)
        )
        _snapshot_cache.visual_turn = int(getattr(log_state, "visual_turn", 0) or 0)
        _snapshot_cache.visual_step = str(getattr(log_state, "visual_step", "") or "")
        _snapshot_cache.visual_main_action_at = float(
            getattr(log_state, "visual_main_action_at", 0.0) or 0.0
        )
        _snapshot_cache.client_animation_busy = bool(
            getattr(log_state, "client_animation_busy", False)
        )
        _snapshot_cache.client_animation_last_end_at = float(
            getattr(log_state, "ptl_last_block_end_at", 0.0) or 0.0
        )
        try:
            from hpc_operator.core.adapters.diag import context as _diag_ctx

            turn_val = getattr(_snapshot_cache, "game_num_turns_in_play", None)
            if turn_val is not None:
                _diag_ctx.bind_turn(int(turn_val))
        except Exception:  # silent-ok: diagnostics context is best-effort
            pass
    return _snapshot_cache


def wait_for_log_update(start_revision=None, timeout=2.0):
    """Wait briefly for evidence that an input changed game state."""
    if start_revision is None:
        start_revision = log_state.revision
    deadline = time.time() + timeout
    while time.time() < deadline:
        if update_log_state() and log_state.revision > start_revision:
            return True
    manual_controller.output("尚未检测到状态变化，请查看游戏后刷新或重试。")
    return False


def wait_until_battle_starts():
    loop_count = 0
    while True:
        if not update_log_state():
            return FSM_ERROR
        if log_state.is_end:
            return FSM_QUITTING_BATTLE
        if log_state.game_num_turns_in_play > 0:
            return FSM_BATTLING
        loop_count += 1
        if loop_count >= 60:
            warn_print("Time out in Choosing Card")
            return FSM_ERROR
        time.sleep(STATE_CHECK_INTERVAL)


def system_exit():
    global quitting_flag

    sys_print(f"一共完成了{game_count}场对战, 赢了{win_count}场")
    print_info_close()

    quitting_flag = True
    shutdown_event.set()
    if threading.current_thread() is threading.main_thread():
        raise SystemExit(0)
    _thread.interrupt_main()


def request_stop_after_game():
    """请求“本局对战结束后停止”。

    对局进行中时不会中断当前操作；当状态机回到非对局状态
    （主菜单/选职业/匹配/炉石未运行等）后自动化线程自动退出。
    再次调用 request_cancel_stop_after_game() 可在本局结束前撤销。
    """
    global stop_after_current_game
    stop_after_current_game = True
    info_print("已请求：本局结束后停止实盘评测。")
    return True


def request_cancel_stop_after_game():
    """撤销“本局结束后停止”，让评测会话继续运行。"""
    global stop_after_current_game
    stop_after_current_game = False
    info_print("已取消「本局结束后停止」，实盘评测继续运行。")
    return True


def request_immediate_stop():
    """立即停止：只终止当前实盘评测线程，不影响客户端主进程。"""
    global quitting_flag
    info_print("收到立即停止指令，正在终止实盘评测……")
    quitting_flag = True
    shutdown_event.set()
    cancel_startup = getattr(_decision_engine, "cancel_startup", None)
    if callable(cancel_startup):
        try:
            cancel_startup()
        except Exception:
            pass
    return True


def print_out():
    global FSM_state
    global time_begin
    global game_count

    # sys_print("Enter State " + str(FSM_state))

    if FSM_state == FSM_LEAVE_HS:
        warn_print("HearthStone not found! Try to go back to HS")

    if FSM_state == FSM_CHOOSING_CARD:
        # 只在“真正打完一局”时计数（见 Battling），开局只记录开始时间。
        # sys_print("The " + str(game_count) + " game begins")
        time_begin = time.time()
    elif FSM_state == FSM_QUITTING_BATTLE:
        # sys_print("The " + str(game_count) + " game ends")
        time_now = time.time()
        if time_begin > 0:
            info_print("The last game last for : {} mins {} secs"
                       .format(int((time_now - time_begin) // 60),
                               int(time_now - time_begin) % 60))
        # 对局已结算结束：立即清零本局计时起点，防止结算后或停机待机时继续累加耗时
        time_begin = 0.0
    elif FSM_state != FSM_BATTLING:
        time_begin = 0.0

    return


_box_cdp_degraded_warned_at = 0.0


def _warn_if_box_cdp_degraded() -> bool:
    """Emit a throttled warning when HSBox CDP 9222 stays continuously unavailable."""
    global _box_cdp_degraded_warned_at
    if sys.platform != "win32":
        return False
    using_box = bool(getattr(recommendation_flow, "box_ai", False)) or effective_uses_box_ai()
    if not using_box:
        return False
    for reader in (_box_dom_dom_reader, _box_dom_mulligan_reader):
        source = getattr(reader, "source", None)
        checker = getattr(source, "is_cdp_persistently_unavailable", None)
        if not callable(checker):
            continue
        try:
            if not checker(min_seconds=60.0, min_failures=4):
                continue
        except Exception:
            continue
        now = time.monotonic()
        if now - _box_cdp_degraded_warned_at >= 60.0:
            _box_cdp_degraded_warned_at = now
            err = str(getattr(source, "last_error", "") or "timed out")
            warn_print(
                f"[盒子警告] 炉石盒子调试端口持续无响应超过 60s（{err}），"
                "疑似盒子内置浏览器卡死，建议本局结束后点击「退出盒子 → 启动盒子」。"
            )
        return True
    return False


def _abort_if_box_crashed(*, before_queue: bool = False) -> bool:
    """Windows 盒子熔断守卫：检测到炉石盒子持续闪退/卡死/DOM 断连时先尝试限流自愈重启，失败再熔断停机。"""
    global quitting_flag, stop_after_current_game, box_stop_reason
    if sys.platform != "win32":
        return False
    using_box = bool(getattr(recommendation_flow, "box_ai", False)) or effective_uses_box_ai()
    if not using_box:
        return False
    try:
        from hpc_strategies.hsbox.box_api.health import (
            box_queue_gate_error,
            box_runtime_fault_error,
            try_recover_box_runtime,
        )

        err = (
            box_queue_gate_error(force=True, stop_event=shutdown_event)
            if before_queue
            else box_runtime_fault_error()
        )
    except Exception:
        return False
    if not err:
        return False
    if not quitting_flag and not shutdown_event.is_set():
        recovered, _detail = try_recover_box_runtime(
            err,
            stop_event=shutdown_event,
            log_warn=warn_print,
            log_info=info_print,
        )
        if recovered:
            try:
                from hpc_operator.viewport.get_screen import focus_hearthstone_if_present

                focus_hearthstone_if_present()
            except Exception:
                pass
            return False
    box_stop_reason = err
    error_print(f"[盒子熔断] {err} 已禁止开启下一局并停止当前实测。")
    quitting_flag = True
    stop_after_current_game = True
    shutdown_event.set()
    return True


def ChoosingHeroAction():
    global choose_hero_count, last_automation_diagnostic

    if quitting_flag or stop_after_current_game:
        sys.exit(0)
    if _abort_if_box_crashed(before_queue=True):
        sys.exit(0)

    last_automation_diagnostic = None
    print_out()

    if _try_click_offline_reconnect():
        time.sleep(3.0)

    # 有时脚本会卡在某个地方, 从而在FSM_Matching
    # 和FSM_CHOOSING_HERO之间反复横跳. 这时候要
    # 重启炉石
    # choose_hero_count会在每一次开始留牌时重置
    choose_hero_count += 1
    if choose_hero_count >= 20:
        return FSM_ERROR

    # 只留一帧的 UI 稳定时间：原来固定等 2 秒，段位读取本身有重试（卡面没画出来
    # 会重读），这里再死等只会把「点开始匹配」整体往后推。
    time.sleep(0.2)
    # 排队前段位闸门（用户口径）：
    #   action=stop「上分停止」：读到名次已达标 → **不点**「开始匹配」，本局结束后停止；
    #   action=keep「控分」    ：读到名次比目标更靠前 → 进这一局后**开局即投降**，
    #                            把名次压后，再回来重新检查（见 _keep_score_once）。
    # 实测漏过：打完一局后画面自己回到这个界面，结算里的段位检测没跑到，
    # 脚本照样排队进了下一局——所以这道闸放在"点开始之前"。
    try:
        action = _read_rank_target(
            attempts=_CHOOSING_HERO_RANK_READ_ATTEMPTS,
            wait=_CHOOSING_HERO_RANK_RETRY_WAIT,
            label="选择套牌界面",
            min_confidence=_POST_GAME_MIN_CONFIDENCE,
            confirm=True)
    except Exception as exc:
        action = ""
        warn_print(f"选择套牌界面段位检测失败（忽略，继续匹配）：{exc}")
    _start_milestone("段位检测完成")

    if action == "stop":
        info_print(
            "已到上分停止条件：不点「开始匹配」，本局结束后停止"
            "（要继续打请在页面关掉「🏁 段位目标」）。")
        return FSM_CHOOSING_HERO

    if action == "keep":
        # 控分：投一局压名次。投完回到这里重新读名次，直到不再"太靠前"才正常开打。
        if _keep_score_count >= _KEEP_SCORE_MAX_PER_RUN:
            warn_print(
                f"[SYS] 控分：本次运行已投降 {_keep_score_count} 局仍未达到目标名次，"
                "为避免无限投降，改为正常对战（请检查「🏁 段位目标」设置）。")
        else:
            _keep_score_once()
            return FSM_CHOOSING_HERO

    # 选卡组：**不在自动化里自动点**（用户 2026-10-23 口径）。
    # Issue #14: 若当前停在选择套牌界面但未选中任何卡组（「开始」按钮为灰色不可用），
    # 绝不能盲点并切入 Match Opponent，而是明确提示用户点选卡组后继续等待。
    try:
        from hpc_operator.actuator import battle_entry as _be

        _chk_frame, _ = _be.capture_client_frame()
        if _chk_frame is not None:
            _ui = _be.identify(_chk_frame)
            if (_ui or {}).get("state") == "deck_select":
                _clickable, _start_diag = _be.start_button_clickable(_chk_frame, _ui)
                if not _clickable:
                    _sz = _start_diag.get("source_size")
                    _sz_txt = f", size={_sz[0]}x{_sz[1]}" if isinstance(_sz, list) and len(_sz) == 2 else ""
                    _chroma_txt = (
                        f", chroma={_start_diag.get('mean_chroma', 0):.1f}"
                        f", vivid={_start_diag.get('vivid_ratio', 0):.2f}"
                        f", luma={_start_diag.get('mean_luma', 0):.0f}"
                    )
                    warn_print(
                        f"⚠️ 当前停在选择套牌界面但尚未选中套牌（「开始」按钮不可用，"
                        f"score={_start_diag.get('score', -1)}{_sz_txt}{_chroma_txt}），"
                        "请在炉石中先选择一套卡组，评测客户端将继续等待…"
                    )
                    # 明确等待用户点选卡组时不计入异常横跳次数，避免等满 40s 误触发重启炉石
                    choose_hero_count = max(0, choose_hero_count - 1)
                    time.sleep(2.0)
                    return FSM_CHOOSING_HERO
    except Exception:
        pass

    if _abort_if_box_crashed(before_queue=True):
        sys.exit(0)
    click.run_hearthstone_action(click.match_opponent)
    _start_milestone("已点「开始匹配」")
    time.sleep(1)
    return FSM_MATCHING


def _start_button_visible_on_deck_select() -> bool:
    """匹配轮盘弹出时，背景里的「选择套牌」与「开始」只被半透明黑幕压暗，亮度无关的 NCC 仍会给高分；
    加上「开始」按钮区域的平均亮度阈值（未压暗时青蓝高亮均值 > 68，压暗后显著降低）即可精确区分。
    """
    try:
        from hpc_operator.actuator import battle_entry

        frame, _ = battle_entry.capture_client_frame()
        if frame is not None:
            ui = battle_entry.identify(frame)
            start_info = (ui or {}).get("start") or {}
            if start_info.get("visible"):
                ref = battle_entry.to_reference(frame)
                if ref is not None:
                    roi = ref[865:935, 1325:1475]
                    if roi.size > 0 and float(roi.mean()) >= 68.0:
                        return True
    except Exception:
        pass
    return False


def MatchingAction():
    global last_automation_diagnostic
    last_automation_diagnostic = None
    print_out()
    loop_count = 0

    while True:
        if quitting_flag or (stop_after_current_game and game_count > 0):
            sys.exit(0)

        _sleep_interruptible(STATE_CHECK_INTERVAL+random.random()+random.random()+random.random())

        ok = update_log_state()
        if ok:
            if not log_state.is_end:
                return FSM_CHOOSING_CARD

        curr_state = get_screen.get_state()
        if curr_state == FSM_CHOOSING_HERO:
            # 只有「开始」按钮真露出来（或已等满 12 轮 ≈ 36s 兜底点错弹窗），才判回选牌页重排；
            # 否则说明正在正常转匹配轮盘，不要每 3s 乱点或累加 choose_hero_count！
            if _start_button_visible_on_deck_select() or loop_count >= 12:
                click.run_hearthstone_action(click.commit_error_report)
                return FSM_CHOOSING_HERO
        elif loop_count > 0 and loop_count % 6 == 0:
            modal_kind = _try_dismiss_blocking_modal(allow_matching_cancel=False)
            if modal_kind == "update_required":
                return FSM_LEAVE_HS
            if modal_kind in ("start_game_error", "modal_confirm"):
                _sleep_interruptible(1.5)
                return FSM_CHOOSING_HERO
            if modal_kind is None:
                click.run_hearthstone_action(click.commit_error_report)

        loop_count += 1
        if loop_count >= 60:
            warn_print("Time out in Matching Opponent")
            modal_kind = _try_dismiss_blocking_modal(allow_matching_cancel=True)
            if modal_kind == "update_required":
                return FSM_LEAVE_HS
            if modal_kind == "offline_reconnect":
                _sleep_interruptible(3.5)
                return FSM_MAIN_MENU
            if modal_kind in ("start_game_error", "matching_cancel", "modal_confirm"):
                _sleep_interruptible(2.0)
                recovered = get_screen.get_state()
                if recovered in (FSM_CHOOSING_HERO, FSM_MAIN_MENU):
                    return recovered
                return FSM_CHOOSING_HERO
            try:
                click.run_hearthstone_action(click.commit_error_report)
            except Exception:
                pass
            return FSM_ERROR


def ChoosingCardAction():
    global choose_hero_count, mulligan_delay_generation
    global quitting_flag, stop_after_current_game, shutdown_event
    global _box_dom_mulligan_dumped
    choose_hero_count = 0

    print_out()
    snapshot = refresh_snapshot()
    if snapshot is None:
        return FSM_ERROR
    if snapshot.is_end:
        return FSM_QUITTING_BATTLE
    if snapshot.game_num_turns_in_play > 0:
        return FSM_BATTLING

    # CREATE_GAME increments game_generation.  Bind the ready delay to that
    # generation so every match waits once, including matches after the first.
    while mulligan_delay_generation != log_state.game_generation:
        waiting_generation = log_state.game_generation
        delay = recommendation_config.mulligan_ready_delay_seconds
        if not effective_uses_box_ai():
            _eng = _decision_engine
            _warmup = getattr(_eng, "warmup_async", None)
            if callable(_warmup):
                _warmup()
            if _fsm_ocr_probes.ocr_backend_is_cold_paddle(sys.modules[__name__]):
                # Windows HearthPilot mode: NEVER trigger a ~35s cold PaddleOCR load
                # just to probe the Confirm button! Wait out the bounded mulligan intro
                # in interruptible ticks while HearthPilot warms up in parallel.
                wait_sec = max(0.0, float(delay))
                try:
                    manual_controller.output(f"[SYS] 换牌前准备：延时 {wait_sec:.0f}s 后……")
                except Exception:
                    pass
                try:
                    deadline = time.monotonic() + wait_sec
                    while time.monotonic() < deadline and not quitting_flag:
                        snap_chk = refresh_snapshot()
                        if snap_chk is None or snap_chk.is_end or snap_chk.game_num_turns_in_play > 0:
                            break
                        time.sleep(min(0.35, max(0.0, deadline - time.monotonic())))
                finally:
                    try:
                        manual_controller.output("[SYS] 延时结束")
                    except Exception:
                        pass
            else:
                # Native HearthPilot mode (macOS Apple Vision or warm OCR): don't sleep
                # a blind 18s once the Mulligan confirm button is already rendered on screen!
                _sleep_with_delay(min(2.5, float(delay)), "换牌前准备")
                deadline = time.monotonic() + max(0.0, float(delay) - 2.5)
                while time.monotonic() < deadline and not quitting_flag:
                    snap_chk = refresh_snapshot()
                    if snap_chk is None or snap_chk.is_end or snap_chk.game_num_turns_in_play > 0:
                        break
                    # Power.log 在 CREATE_GAME 瞬间就置 is_my_mulligan_input=True（此时 13s 开场
                    # VS 动画仍在播放），所以提早放行必须以画面真画出「确认」按钮（Vision OCR）为准！
                    if _ocr_confirm_button_present():
                        time.sleep(0.65)
                        break
                    time.sleep(0.35)
        else:
            if not _box_dom_dom_only:
                ocr_warmup = getattr(getattr(recommendation_reader, "backend", None), "warmup_async", None)
                if callable(ocr_warmup):
                    ocr_warmup()
            # 用统一的 _sleep_with_delay：推送"延时 Ns 后"启动浮窗进度条，
            # sleep 后再推"延时结束"清除，与换牌重试的进度表行为一致。
            _sleep_with_delay(delay, "换牌前识别")
        mulligan_delay_generation = waiting_generation
        snapshot = refresh_snapshot()
        if snapshot is None:
            return FSM_ERROR
        if snapshot.is_end:
            return FSM_QUITTING_BATTLE
        if snapshot.game_num_turns_in_play > 0:
            return FSM_BATTLING

    if auto_mulligan_flow is not None:
        auto_mulligan_flow.reset_delay()  # 每局首次用 ready(7)，重试用 post_ocr(5)
        # ready 是**固定计时**：到点那一刻换牌面板可能还在淡入（每局第一把、
        # 炉石刚起来/动画没结束时最明显）。以前这里只探一次就判「确认按钮
        # 未检测到」再傻等 5s，日志上就表现成“第一次换牌检测总失败”。先按
        # 0.4s 短轮询等按钮真画出来；等不到再回落到下面的重试逻辑。
        panel_ready_cached = bool(_wait_confirm_panel_ready())
        # 换牌自动流（理想流程）：
        #   每局 ready(20s) 等待 + 面板就绪轮询后进入循环 → 每隔 mulligan_retry(5s) 一次：
        #     ① 先检测屏幕中间“确认”按钮是否在场（面板就绪的物理信号）
        #     ② 在    → OCR 左侧留牌建议并执行换牌（替换+确认）
        #        不在 → 等 mulligan_retry_delay 再试
        #   点击后只校验和补点确认，不再进入选牌分支。
        confirmed_waiting = False
        verified = False
        confirmation_retries = 0
        max_confirmation_retries = 2
        # 重试间隔（面板未就绪/推荐暂不可执行/确认未消失时每轮等待）。
        # 不复用 post_ocr（那是“识别→点击”缓冲）：上游 post_ocr=0 时，
        # 若重试也取 0 会变成 0 秒忙等（CPU 空转 + 疯狂截图）。独立默认 5s。
        retry_delay = recommendation_config.mulligan_retry_delay_seconds
        # 换牌兜底（R18K）：盒子换牌 OCR 连续失败后，用兜底策略的 choose() 提交。
        mulligan_fallback = None
        if _box_fallback is not None:
            mulligan_fallback = MulliganFallbackTracker(
                _box_fallback["mulligan_fail_streak"])
        mulligan_fallback_logged = False
        while True:
            # 循环内必须检查停止标志：主循环只在状态分发处检查，
            # 本循环若能无限运行，立即停止后鼠标会继续点击。
            # 「本局结束后停止」不在此处生效（那是打完本局才停），
            # 本局内随时可通过 request_cancel_stop_after_game 反悔。
            if quitting_flag:
                sys.exit(0)
            if _abort_if_box_crashed(before_queue=False):
                sys.exit(0)
            _warn_if_box_cdp_degraded()
            fresh = refresh_snapshot()
            if fresh is None:
                return FSM_ERROR
            if fresh.is_end:
                return FSM_QUITTING_BATTLE
            if fresh.game_num_turns_in_play > 0:
                return FSM_BATTLING
            if confirmed_waiting:
                if not verified:
                    verified = True
                    # 给界面切换和 Power.log 更新留出时间。
                    still_present = True
                    for _ in range(4):
                        time.sleep(0.35)
                        if quitting_flag:
                            sys.exit(0)
                        fresh_after = refresh_snapshot()
                        if fresh_after is None:
                            return FSM_ERROR
                        if fresh_after.is_end:
                            return FSM_QUITTING_BATTLE
                        if fresh_after.game_num_turns_in_play > 0:
                            return FSM_BATTLING
                        if not confirm_button_present():
                            still_present = False
                            break
                    if still_present:
                        if confirmation_retries >= max_confirmation_retries:
                            _report_mulligan_diagnostic(
                                "confirm_retry_limit",
                                "换牌确认仍在，已停止补点，等待对局开始……")
                        elif auto_mulligan_flow.retry_confirmation(confirm_button_present):
                            confirmation_retries += 1
                            verified = False
                            _report_mulligan_diagnostic(
                                "confirm_still_there",
                                f"已保留换牌选择，仅补点确认（第 {confirmation_retries} 次）")
                time.sleep(0.3)
                continue
            # 每轮开头先检测“确认”按钮：在 → 执行换牌；不在 → 等 retry 再试。
            # 纯 DOM 模式下先看 DOM 有没有按钮字，看不到再退回小 ROI OCR —— 按钮
            # 检测不能只看「换牌句式在不在」，那是面板内容、不是按钮本身。
            if panel_ready_cached:
                panel_ready_cached = False
            elif not confirm_button_present():
                if _box_dom_dom_only and _box_dom_mulligan_reader is not None:
                    # DOM 里没有按钮字时 dump 一次全部页面快照，日志里能直接看到是哪一页。
                    if not _box_dom_mulligan_dumped:
                        _box_dom_mulligan_dumped = True
                        dump = getattr(
                            _box_dom_mulligan_reader, "dump_pages", None)
                        if callable(dump):
                            path = dump("mulligan")
                            if path:
                                print(f"[SYS] 换牌 DOM 读取失败，"
                                      f"页面快照已写入：{path}")
                    _report_mulligan_diagnostic(
                        "box_dom_mulligan_absent",
                        "换牌确认按钮未检测到（先查盒子 DOM 按钮字，"
                        "必要时退回按钮小 ROI 识别），继续等待……")
                else:
                    _report_mulligan_diagnostic(
                        "confirm_absent",
                        "确认按钮未检测到（面板尚未就绪或已提交），等待重试……")
                _sleep_with_delay(retry_delay, "换牌重试")
                continue
            if get_user_priority_controller().is_active_and_enabled():
                up_mull = get_user_priority_controller().evaluate_my_turn(
                    snapshot,
                    phase_label="mulligan",
                )
                if not up_mull.allow_execute:
                    _report_mulligan_diagnostic(
                        f"user_priority:{up_mull.state}",
                        up_mull.reason or "手动接管中，等待继续评测……",
                    )
                    time.sleep(0.18)
                    continue
            # 换牌意见来源：盒子AI 读左侧面板；本地卡组用策略 choose()。
            # 用流程对象上的 box_ai（初始化时已处理“本地策略加载失败回退盒子”）。
            box_ai = getattr(recommendation_flow, "box_ai", None)
            if box_ai is None:
                box_ai = effective_uses_box_ai()
            use_mulligan_fallback = bool(
                box_ai and mulligan_fallback is not None
                and mulligan_fallback.active)
            try:
                if use_mulligan_fallback:
                    if not mulligan_fallback_logged:
                        mulligan_fallback_logged = True
                        print(
                            "[兜底] 换牌盒子推荐连续 "
                            f"{mulligan_fallback.fail_streak} 次不可用 → 本地"
                            f"「{_box_fallback['label']}」策略接管。")
                    # 换牌 ready 延时在进入循环前已经等过，兜底执行不再重复等。
                    auto_mulligan_flow.mark_panel_ready()
                    result = auto_mulligan_flow.run_local(
                        chooser=_box_fallback["chooser"])
                elif box_ai:
                    result = auto_mulligan_flow.run()
                    if result.status == MulliganStatus.CONFIRMED:
                        try:
                            from hpc_operator.telemetry.sample_library import record_box_step

                            mull_snap = StrategyState(log_state)
                            rep_slots = tuple(getattr(result, "selected_zero_based_slots", ()) or ())
                            rep_txt = (
                                "替换 " + "、".join(f"{i + 1}号位" for i in rep_slots)
                                if rep_slots
                                else "保留全部卡牌"
                            )
                            b_mode = "dom" if _box_dom_mulligan_reader is not None else "ocr"
                            record_box_step(
                                state=mull_snap,
                                phase="MULLIGAN",
                                action_text_override=rep_txt,
                                raw_text_override=rep_txt,
                                box_mode=b_mode,
                            )
                        except Exception:
                            pass
                    if mulligan_fallback is not None:
                        if result.status == MulliganStatus.CONFIRMED:
                            mulligan_fallback.note_box_success()
                        else:
                            mulligan_fallback.note_box_failure()
                else:
                    result = auto_mulligan_flow.run_local()
            except UserYieldInterrupt as exc:
                _report_mulligan_diagnostic(
                    "user_priority:user_yield",
                    str(exc) or "用户操作优先，已暂停换牌点击",
                )
                time.sleep(0.18)
                continue
            if auto_mulligan_flow.selection_applied:
                confirmed_waiting = True
                verified = False
                if result.status == MulliganStatus.CONFIRMED:
                    _report_mulligan_diagnostic(
                        "confirmed", "已执行换牌，检测确认按钮……")
                else:
                    _report_mulligan_diagnostic(
                        "confirm_failed",
                        f"换牌选择已完成，检查确认按钮：{result.diagnostics}")
                time.sleep(0.3)
                continue
            message = f"换牌推荐暂不可执行，继续重试：{result.diagnostics}"
            if "required_process_missing" in str(result.diagnostics or ""):
                if _abort_if_box_crashed(before_queue=False):
                    sys.exit(0)
            if "hearthstone_not_foreground" in str(result.diagnostics or ""):
                if not get_user_priority_controller().is_active_and_enabled():
                    try:
                        from hpc_operator.viewport.get_screen import focus_hearthstone_if_present
                        if focus_hearthstone_if_present():
                            time.sleep(0.2)
                    except Exception:
                        pass
            # 换牌面板已不在/阶段已变更时给出更明确提示，避免误以为卡死。
            diag = result.diagnostics
            if (diag == "recommendation_is_not_mulligan"
                    or diag.endswith(":recommendation_is_not_mulligan")
                    or diag == "mulligan_stage_changed"
                    or diag == "hand_changed"
                    or diag == "confirm_button_absent"
                    or diag.endswith(":confirm_button_absent")):
                message = ("换牌阶段未检测到可执行的留牌面板（可能已提交或"
                           "面板未就绪），等待对局开始……")
            elif "recommendation_not_stable" in diag:
                message = ("换牌留牌建议没读稳（连续几帧读出的文字不一致），继续重试……"
                           "一直这样的话打开校准窗口，把第 2 项黄绿框（换牌推荐面板）"
                           "重新拖到「留牌建议」上保存；那一项现在有实时 OCR 预览。"
                           "最近一次读到的原文和截图已写进日志。")
            _report_mulligan_diagnostic(result.diagnostics, message)
            _sleep_with_delay(retry_delay, "换牌重试")

    selected = manual_controller.choose_mulligan(snapshot)
    fresh_snapshot = refresh_snapshot()
    if fresh_snapshot is None:
        return FSM_ERROR
    if not manual_controller.mulligan_is_current(snapshot, fresh_snapshot):
        manual_controller.output("留牌状态已经变化，本次选择未点击，请重新确认。")
        if fresh_snapshot.is_end:
            return FSM_QUITTING_BATTLE
        if fresh_snapshot.game_num_turns_in_play > 0:
            return FSM_BATTLING
        return FSM_CHOOSING_CARD
    try:
        with click.hearthstone_action_session():
            try:
                for hand_index in selected:
                    click.replace_starting_card(
                        hand_index, fresh_snapshot.my_hand_card_num)
                click.commit_choose_card()
            except Exception:
                try:
                    click.cancel_click()
                except Exception:
                    pass
                raise
    except Exception as exc:
        manual_controller.output(f"留牌鼠标操作失败：{exc}")
        return FSM_ERROR
    return wait_until_battle_starts()


def run_manual_battle_step():
    snapshot = refresh_snapshot()
    if snapshot is None:
        return FSM_ERROR
    if snapshot.is_end:
        return FSM_QUITTING_BATTLE
    if not snapshot.is_my_turn:
        return None

    manual_controller.output(snapshot.format_for_manual_control())
    action = manual_controller.prompt_turn_action(snapshot)
    action = manual_controller.bind_to_turn(action, snapshot)
    fresh_snapshot = refresh_snapshot()
    if fresh_snapshot is None:
        return FSM_ERROR
    revision_before = log_state.revision
    result = manual_controller.execute(action, fresh_snapshot)
    manual_controller.output(result.message)
    if result.recovery_needed:
        return FSM_ERROR
    if result.executed:
        wait_for_log_update(revision_before)
    return None


def _report_automation_diagnostic(code, message):
    """Report a stable automation state once instead of every loop."""
    global last_automation_diagnostic
    if last_automation_diagnostic == code:
        return
    try:
        manual_controller.output(message)
    except Exception:
        pass
    last_automation_diagnostic = code


def _report_mulligan_diagnostic(code, message):
    """Report a stable mulligan retry state once instead of every 0.3s loop.

    换牌阶段如果 OCR 暂时读不出/面板已变更，原逻辑会每 0.3s 打印一次
    「换牌推荐暂不可执行」，在浮窗里刷屏。这里按诊断码去重，只在原因
    变化时输出一次，浮窗能稳定看见卡在哪一步。
    """
    global _mulligan_diagnostic_key
    if _mulligan_diagnostic_key == code:
        return
    try:
        manual_controller.output(message)
    except Exception:
        pass
    _mulligan_diagnostic_key = code


def _sleep_with_delay(seconds: float, desc: str) -> None:
    """等待并驱动浮窗底部延时进度条（进度条识别"延时 Ns 后"字样）。

    换牌重试/等待类延时若直接用 time.sleep，浮窗倒计时表不会启动（它只
    解析含"延时/等待 Ns 后"的日志行）。这里在 sleep 前推送一条带数字的
    延时行让进度条显示当前等待，sleep 后再推"延时结束"清除进度条。
    """
    seconds = max(0.0, float(seconds))
    try:
        manual_controller.output(f"[SYS] {desc}：延时 {seconds:.0f}s 后……")
    except Exception:
        pass
    interrupted = False
    try:
        if seconds > 0:
            interrupted = bool(shutdown_event.wait(timeout=seconds) or quitting_flag)
    finally:
        try:
            manual_controller.output("[SYS] 延时结束")
        except Exception:
            pass
    if interrupted:
        sys.exit(0)


# ---------------------------------------------------------------- 炉石存活检测
# 「炉石不见了」有两种：进程没了（闪退/被杀）与进程还在但卡死（画面冻结）。
# 原来的代码只看窗口标题，且对局中的 OCR 重试循环不会退出，于是炉石闪退后
# 脚本会对着失效画面空转几个小时（issue 反馈）。这里在主循环里每轮判断一次，
# 判定退出后：日志 ERROR 级别醒目告警 + 推入浮窗 + 自动停止自动化。
# 判定细节（进程信号权威、日志停滞只在对局中参考）见
# src/safety/hearthstone_liveness.py 的模块说明。
_LIVENESS_IN_GAME_STATES = (FSM_CHOOSING_CARD, FSM_BATTLING,
                            FSM_QUITTING_BATTLE)


def _liveness_detail() -> str:
    """存活告警的旁证：最近一次自动化诊断 + 连续推荐读取失败次数。"""
    parts = []
    if last_automation_diagnostic:
        parts.append(f"最近实测诊断：{last_automation_diagnostic}")
    if _ocr_fail_streak:
        parts.append(f"连续 {_ocr_fail_streak} 次推荐读取失败")
    return "；".join(parts)


def _alert_hearthstone_gone(message: str) -> None:
    """判定炉石已退出/无响应：醒目告警并停止实盘评测。"""
    global quitting_flag, _liveness_alert
    alert = f"⚠️ {message}；实盘评测已停止。请重新启动炉石后再启动评测。"
    _liveness_alert = alert
    try:
        error_print(alert)
    except Exception:
        pass
    try:
        manual_controller.output(f"[SYS] {alert}")
    except Exception:
        pass
    quitting_flag = True
    shutdown_event.set()


def check_hearthstone_liveness():
    """状态机主循环调用：存活检测 + 告警/自动停止（守护关闭时的**最小安全网**）。

    返回本次事件（``None`` = 正常或无需处理），方便日志/测试观察。

    **与「守护」的关系（2026-11-01 三卡合并）**：原来的「🩺 存活检测」「🔄 中断
    重启」「🛰️ 常驻模式」看的是同一批信号，三套阈值/计数器互相打架。现在统一成
    一个「守护」（判定在 src/safety/resident_supervisor.py）：

    * 守护此刻真的会动手（``_guardian_takes_over()``：enabled 且非 dry_run、
      状态在 countdown/starting/running/recovering、未暂停）→ 炉石进程消失 /
      日志停滞都交给守护自动重启恢复。这里只写一条 [SYS] 说明，**不告警、不停止
      自动化**，避免「自动化已自动停止」+「守护恢复成功」两套矛盾文案；
    * 守护关闭 / 暂停 / 配额耗尽 / 出错 → 这里就是最小安全网：致命信号照旧
      「告警 + 停止自动化」，不会再自动重启（等人工处理）。

    ``log_stale_warn``（提前告警，非致命）在这里只写日志，不改状态。
    """
    global quitting_flag, box_stop_reason
    if sys.platform == "win32" and (getattr(recommendation_flow, "box_ai", False) or effective_uses_box_ai()):
        from hpc_strategies.hsbox.box_api.health import box_runtime_fault_error

        box_stop_reason = box_runtime_fault_error()
        if box_stop_reason:
            error_print(f"[盒子熔断] {box_stop_reason}")
            quitting_flag = True
            shutdown_event.set()
            return {"fatal": True, "message": box_stop_reason}
    try:
        event = hearthstone_liveness.check(
            in_game=FSM_state in _LIVENESS_IN_GAME_STATES,
            detail=_liveness_detail())
    except Exception:
        return None
    if event is None:
        return None
    takeover = _guardian_takes_over()
    if event.get("fatal"):
        if takeover:
            try:
                manual_controller.output(
                    f"[SYS] {event.get('message', '')}"
                    "：交由「守护」执行故障恢复（保持实测会话）。")
            except Exception:
                pass
            return event
        _alert_hearthstone_gone(event["message"])
        return event
    # 非致命 = 提前告警（log_stale_warn）。守护会动手时，它自己会按
    # resident.warn_seconds 发同名告警；这里不重复，也不能说「将自动停止」——
    # 守护实际会重启恢复，两句话互相矛盾（R9 复审 should-fix）。
    if takeover:
        return event
    try:
        manual_controller.output(f"[SYS] {event['message']}")
    except Exception:
        pass
    return event


def _guardian_takes_over() -> bool:
    """「守护」此刻是否真的会动手（决定存活检测要不要让位）。

    只看 ``web_ui._resident_will_act``（enabled 且非 dry_run、状态在
    countdown/starting/running/recovering）；旧版 web_ui 没有该函数时返回 False
    = 保持最小安全网行为（告警 + 停止）。

    暂停 / 配额耗尽 / 出错 / 关闭的守护不会动作，这时安全网必须接管，否则卡死
    既不自愈也不停 —— 这正是原来三套逻辑互相打架的地方。
    """
    try:
        import sys

        web_ui = sys.modules.get("web_ui")
        will_act = getattr(web_ui, "_resident_will_act", None) if web_ui else None
        if not callable(will_act):
            return False
        return bool(will_act())
    except Exception:
        return False


def hearthstone_liveness_state() -> dict:
    """供 Web 界面/日志浮窗显示的存活状态（含最近一次告警文案）。"""
    in_game = FSM_state in _LIVENESS_IN_GAME_STATES
    try:
        state = dict(hearthstone_liveness.sample(in_game=in_game))
    except Exception:
        state = {"enabled": True, "status": "unknown", "process": "unknown",
                 "saw_process": False, "log_age": None, "alert": None}
    state["alert"] = state.get("alert") or _liveness_alert
    state["in_game"] = in_game
    return state


# ---------------------------------------------------------------- 玩家昵称校验
def check_player_name_match():
    """校验日志里的玩家名与配置的「用户 ID」是否对得上，对不上就提示。

    脚本靠昵称区分敌我：配置昵称与日志玩家名不匹配时，整局都会被当成对手
    回合而导致一直不出牌（issue 反馈：换战网账号后忘记改昵称）。这里在读到
    双方玩家名之后比对一次，不匹配就输出醒目提示（同一局只提示一次）。
    """
    global _name_match_result, _name_match_reported
    try:
        info = player_name_check(log_state)
    except Exception:
        return None
    if info is None:
        return None
    _name_match_result = info
    key = (log_state.game_generation, info["matched"])
    if key == _name_match_reported:
        return info
    _name_match_reported = key
    if not info["matched"]:
        names = " / ".join(sorted(info["players"].values()))
        warn_print(
            f"⚠️ 用户 ID 与日志玩家名不匹配：日志中玩家为 {names}，"
            f"当前配置为 {info['config']}。若刚换过战网账号，请把网页里的"
            f"「用户 ID」改成现在的完整战网昵称（含 #编号），否则评测客户端会把"
            f"整局都当成对手回合而不出牌。")
    return info


def player_name_state() -> dict:
    """最近一次昵称校验结果（供 Web 界面显示）；matched=None 表示还无法判断。"""
    if _name_match_result:
        return dict(_name_match_result)
    try:
        config_name = log_state_module.MY_NAME
    except Exception:
        config_name = ""
    return {"config": config_name, "players": {}, "matched": None}


# ---------------------------------------------------------------- 每局结束流程 / 段位
# 一局打完（Power.log 报 COMPLETE）后进入 FSM_QUITTING_BATTLE。结算界面会有
# 胜负横幅、段位升降级动画、奖励面板等好几屏，必须一路点掉，直到出现「开始」
# 按钮才算收尾完成。只在对局结算阶段使用：
#   * _POST_GAME_START_BUTTON_ROI ：结算界面底部「开始」按钮的默认框，
#     用户可以校准（ui_config.json 的 post_game_start_roi），点击点取框中心；
#   * _POST_GAME_START_FALLBACK_ROI：检测「开始」的兜底框（框被拖小后仍能认出）；
#   * _POST_GAME_RANK_ROI         ：段位数字的默认框（没上传说时这里是空白），
#     同样可以校准（ui_config.json 的 post_game_rank_roi）。
# 推进结算界面点哪儿：**中间那两个点**（`click.ERROR_REPORT_POINTS` =
# (1100,820) + (960,650)，原来用于错误弹窗/断线提示），每轮各点一次；
# 第三个点（「开始」按钮正中心）只在检测到「开始」之后的收尾里点。右边那些
# 辅助点不用（会被右上角日志浮窗吃掉/可能误点到下一屏），屏幕正中 (960,540)
# 会落到下一局「选择卡组」界面的卡组上，也不用它。
_POST_GAME_START_BUTTON_ROI = (1325, 865, 1475, 935)
_POST_GAME_START_FALLBACK_ROI = (1250, 845, 1550, 945)
_POST_GAME_START_DEFAULT_POINT = (1400, 900)
_POST_GAME_RANK_ROI = (1230, 180, 1385, 225)
_MAX_RANK_NUMBER = 1_000_000
# 小字号放大后再送 OCR（与 AI胜率浮动条同一套做法）。
_POST_GAME_OCR_SCALE = 2.0
# 收尾总轮数上限：每轮 = 点一下待命点 + 等 _POST_GAME_CLICK_WAIT 秒 +（可选）OCR。
# 40 轮约 2~3 分钟；超时走原 FSM_ERROR 自愈路径（重启炉石），与改动前一致。
_POST_GAME_MAX_CYCLES = 40
_POST_GAME_CLICK_WAIT = 1.2
# 检测「开始」的尝试间隔：每轮点完前两个点就检查一次，读不到就下一轮再查。
# 段位的读取时机见 QuittingBattle / ChoosingHeroAction（点「开始」之前先读一次，
# 收尾后再兜底读一次，排队点「开始匹配」之前再读一次）。
_POST_GAME_RANK_READ_ATTEMPTS = 3
_POST_GAME_RANK_RETRY_WAIT = 1.5
# 收尾前预读的复核间隔：预读读到数字时，隔这么久再读一次，两次都读到才算数
# （那会儿屏幕上还是结算界面，不能把过渡画面里的误识别当成名次）。
_POST_GAME_RANK_CONFIRM_WAIT = 0.6
# 「选择套牌/选人」界面（点「开始匹配」之前）的名次检测：名次是**点完「开始」
# 之后那一屏**才画出来的，实测要 ~3 秒，所以这里多试几次；读到名次就不点
# 「开始匹配」，直接停在本局之后。
# 重试间隔从 1.2s 缩到 0.6s：卡面还没画出来时照样能重读到，但不会让「点开始匹配」
# 白等（用户反馈按开始后要等好一会鼠标才动）。
_CHOOSING_HERO_RANK_READ_ATTEMPTS = 4
_CHOOSING_HERO_RANK_RETRY_WAIT = 0.6
# 「开始」按钮的 OCR 关键词与最低置信度（繁体/英文一并兜住）。
_POST_GAME_START_KEYWORDS = ("开始", "開始", "Play")
_POST_GAME_MIN_CONFIDENCE = 0.5

# ---------------------------------------------------------------- 回合就绪信号
# 日志先报 TURN=我方，但对手结束回合动画还没播完时，右侧仍是「对手回合」。
# 只把 OCR 读到的「结束回合」当作可操作信号；框与校准目标同源（测试校验）。
_TURN_END_BUTTON_ROI = (1420, 430, 1690, 570)
# 兜底框：主框只框住按钮主体，客户区缩放/布局微调时会把最后一个字裁掉
# （实测读到「结束回」→ 关键字匹配失败、整回合白等）。主框读不到时用
# 「主框四周各外扩这么多像素」的框再读一次——只补“最后一个字被裁”这一种情况。
# 旧实现是写死 400×260 的框，放大 2 倍后把按钮右边的场面一起框进来，实测读到
# 12 行卡名/倒计时垃圾字（`[OCR] 图 982x634 行 12`），所以改成按主框外扩。
_TURN_END_FALLBACK_MARGIN = 20
# 客户区基准尺寸（与 display_mapping.REFERENCE_CLIENT 同口径）：外扩后夹取用。
_TURN_END_BASELINE_SIZE = (1920, 1080)
_TURN_END_OCR_SCALE = 2.0
_TURN_END_MIN_CONFIDENCE = 0.5
_TURN_END_KEYWORDS = ("结束回合", "結束回合", "回合结束", "回合結束", "endturn")
# 被裁掉右边字或发光曲面的写法（实测出现「结束回」「结束」）：
# 拼起来的文本里出现就认，但出现「对手」字样时绝不算。
_TURN_END_TRUNCATED_KEYWORDS = ("结束回", "結束回", "回合结", "回合結", "结束", "結束")
# 「对手回合」里的字样：出现就不算就绪（哪怕是兜底框读到了卡名/倒计时）。
_TURN_END_OPPONENT_KEYWORDS = ("对手", "對方", "对方", "敌方", "敵人")
# 最近一次「结束回合」框 OCR 读到的内容：只给诊断日志用（用户 2026-10-31
# 反馈“老是检测不到结束回合”，日志里只有“行 2 置信 0.91”，看不出读到了什么）。
# ``_turn_end_last_lines`` 是按行去重的原文列表（诊断只取前 2 行 + 总行数，
# 避免旧兜底框读到的十几行把浮窗诊断行撑爆）；``_turn_end_last_text`` 是拼好
# 的整段原文，保留给旧日志/旧代码看。
# 浮窗的「OCR 扫描」框显示的是同一份数据（src.ocr.status），这里是为了让
# 落盘的 ui_log_last.txt 里也能直接看到原文，事后排障不用重现。
_turn_end_last_text = ""
_turn_end_last_lines = []
# ---------------------------------------------------------------- 回合扫描心跳
# 用户 2026-10-31：「直到扫描到回合结束并点击，否则应该一直扫描并执行」。
# 我方回合里原本有几段**完全不读屏**的空窗：活人感悬停（0.5~5s）、抽牌额外延时
# （每张最多 2s，实测一次 9s）、动作结果等待/未确认重试（最长 3s×3）。这些空窗
# 一长，浮窗「OCR 扫描」框就空了、用户也看不出脚本到底在等什么。
# 心跳：我方回合内、本回合还没点掉「结束回合」时，至少每 2 秒读一次屏（只读）。
_TURN_SCAN_INTERVAL = 2.0
_last_scan_tick_at = 0.0
# 当前这一轮快照是不是我方回合（run_automatic_battle_step 每轮更新）。
# 心跳不自己读快照（贵），只看这个标志。
_my_turn_active = False
# 诊断码 → 中文说明（浮窗 OCR 框空状态用，见 automation_phase_state）。
_DIAGNOSTIC_LABELS = {
    "opponent_turn": "等待对手操作",
    "my_turn": "轮到我方出牌",
    "waiting_turn_end_button": "等待「结束回合」按钮",
    "power_log_unavailable": "Power.log 暂不可用",
    "turn_not_ready": "等待右侧「结束回合」出现",
    "awaiting_action_confirmation": "等待动作结果确认",
    "waiting_client_animation": "等待客户端动画结算",
    "waiting_recommendation_update": "等待盒子更新推荐",
    "stale_mulligan_recommendation": "等待盒子刷新对局推荐",
    "already_consumed": "这条推荐已经执行过",
    "stopped": "已收到停止指令",
    "discover_choice_still_open": "发现选择仍在，准备重新点击",
}
# 最近一次 Power.log revision 变化的时刻（monotonic）：日志静默多久 = 可能卡住。
_log_revision_at = None
# -------------------------------------------------------------- 控分（action=keep）
# 读到"名次比目标更靠前"时：点开始匹配 → 等进入对局 → 立刻投降 → 回到选卡组界面，
# 再由主循环重新读名次（每次 dispatch 只投降一局，主循环持续做存活检测）。
#   _KEEP_SCORE_ENTER_ATTEMPTS/W AIT：点开始后等"进入对局"的轮询次数与间隔；
#   _KEEP_SCORE_BACK_ATTEMPTS/WAIT  ：投降后等"回到选卡组界面"的轮询次数与间隔；
#   _KEEP_SCORE_MAX_PER_RUN          ：单次自动化最多投降多少局（防死循环/控分线打不到）。
_KEEP_SCORE_ENTER_ATTEMPTS = 20
_KEEP_SCORE_ENTER_WAIT = 2.0
_KEEP_SCORE_BACK_ATTEMPTS = 20
_KEEP_SCORE_BACK_WAIT = 2.0
# 进局后等「换牌阶段结束」的轮询：换牌要等玩家/对手确认，90s 足够覆盖正常
# 换牌超时；超时就不点认输（宁可这局不控分，也绝不能在换牌阶段投降）。
_KEEP_SCORE_MULLIGAN_ATTEMPTS = 90
_KEEP_SCORE_MULLIGAN_WAIT = 1.0
_KEEP_SCORE_MAX_PER_RUN = 40
# 段位区域「是否空白」判定：区域内足够亮的像素少于这么多，就当没有数字。
# 未上传说时该处是纯背景，直接跳过 OCR（省一次推理，也避免空图被误识别成数字）。
_RANK_MIN_BRIGHT_PIXELS = 8
_RANK_BRIGHT_THRESHOLD = 150.0
# 全角数字/空格 → 半角（OCR 有时会把全角数字读出来）。
_FULLWIDTH_DIGITS = str.maketrans(
    "０１２３４５６７８９　", "0123456789 ")


def _config_roi(key: str, default) -> tuple:
    """读用户校准过的区域（ui_config.json 顶层 [left,top,right,bottom]）。

    坐标是**客户区相对**口径（见 display_mapping），允许负值（盒子面板可以挂在
    炉石客户区之外）。非法/缺失时回退 default，保证自动化永远有一个可用的框。
    """
    try:
        box = getattr(recommendation_config, key, None)
        if box is not None:
            left, top, right, bottom = (int(v) for v in box)
            if left < right and top < bottom:
                return (left, top, right, bottom)
    except Exception:
        pass
    return tuple(int(v) for v in default)


def _grab_region(box, scale: float = 1.0):
    """截取屏幕区域并返回放大后的 BGR ndarray；依赖缺失/截图失败返回 None。

    box 是**客户区相对坐标**（基准 1920×1080）：这里先经 display_mapping 换算成
    屏幕坐标再截——炉石窗口不在屏幕原点时，不换算就会框到别的地方去。
    客户区比基准小时框内文字像素也会变小，按同一比例把放大倍数补水回去，
    保证送给 OCR 的字号与"客户区正好 1920×1080"时一致。
    **窗口移动的原子性**：抓图约 100ms，期间窗口被拖动就会截到别的位置。这里先
    读一次新鲜几何（窗口一动就失效，见 window_tracker）→ 抓 ROI → 复测；只有
    复测发现"真的移动过了"才退回 `capture_region` 重抓（少见路径）。
    """
    try:
        import cv2
        import numpy as np
        from PIL import ImageGrab
    except Exception:
        return None
    try:
        from hpc_operator.viewport.display_mapping import box_to_screen, display_mapping
        from hpc_operator.viewport import window_tracker as wt

        wt.ensure_started()

        mapping = display_mapping()
        screen_box = box_to_screen(box, mapping)
        if screen_box[2] - screen_box[0] < 2 or screen_box[3] - screen_box[1] < 2:
            # 被窗口边界夹没了：截出来也没有意义，直接当作失败。
            return None

        def _grab(region):
            if sys.platform == "darwin":
                try:
                    from hpc_operator.core.adapters.platform.macos import grab_screen_region_bgr
                    bgr = grab_screen_region_bgr(tuple(int(v) for v in region))
                    if bgr is not None and bgr.size > 0:
                        return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                except Exception:
                    pass
            try:
                from hpc_operator.viewport import get_screen as _gs

                if _gs.effective_transparent():
                    return _gs.grab_region_rgb(region)
            except Exception:
                pass
            with ImageGrab.grab(
                    bbox=tuple(int(v) for v in region),
                    all_screens=True) as shot:
                return np.asarray(shot)

        started = time.time()
        rgb = _grab(screen_box)
        if wt.moved_since(started):
            # 抓图期间窗口动过：这一帧与几何对不上了 → 走原子重抓（少见路径）。
            rgb = None
        if rgb is None:
            from hpc_operator.viewport.display_mapping import capture_region
            rgb, _fresh = capture_region(
                grabber=_grab_region_client_grabber(), region=box,
                region_is_client=True)
            if rgb is None:
                return None

        if mapping is not None:
            smallest = min(mapping.scale_x, mapping.scale_y) or 1.0
            if smallest < 1.0:
                scale = float(scale) / smallest
        img = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        if scale and scale != 1.0:
            img = cv2.resize(img, None, fx=scale, fy=scale,
                             interpolation=cv2.INTER_CUBIC)
        return img
    except Exception:
        return None


def _grab_region_client_grabber():
    """给 `capture_region` 用的抓图器：按屏幕框截一块（支持透明模式）。"""
    def grab(region):
        try:
            from hpc_operator.viewport import get_screen as _gs

            if _gs.effective_transparent():
                return _gs.grab_region_rgb(region)
        except Exception:
            pass
        try:
            import numpy as np
            from PIL import ImageGrab
            with ImageGrab.grab(
                    bbox=tuple(int(v) for v in region),
                    all_screens=True) as shot:
                return np.asarray(shot)
        except Exception:
            return None
    return grab


def _ocr_lines(box, scale: float, tag: str):
    """对屏幕区域做一次 OCR，返回 OcrLine 列表；不可用/异常返回 None。

    复用换牌/胜率同一个 OCR backend（mulligan_reader 跨局复用），所以结算
    阶段不会额外加载引擎；引擎没就绪时返回 None，由调用方回退。
    """
    reader = mulligan_reader
    img = _grab_region(box, scale)
    if img is None or reader is None:
        return None
    try:
        evidence = reader.backend.recognize(
            img, f"{tag}-{time.time():.3f}", tag)
    except Exception:
        return None
    return list(evidence.lines)


def _ocr_lines_preprocessed(box, scale: float, tag: str):
    """Retry rank OCR with contrast/binary variants when the raw read misses digits.

    Rank numerals are often gold-on-gold against the badge background.  The raw
    colour read can confidently return only the label (for example ``传说``),
    so use the same versioned preprocessing candidates as recommendation OCR.
    """
    reader = mulligan_reader
    img = _grab_region(box, scale)
    if img is None or reader is None:
        return None
    try:
        from hpc_strategies.hsbox.ocr.preprocess import iter_preprocess_recommendation
        best = None
        for name, candidate in iter_preprocess_recommendation(img, 1.0):
            if name == "scaled_color_v1":
                continue
            try:
                evidence = reader.backend.recognize(
                    candidate, f"{tag}-{name}-{time.time():.3f}", f"{tag}_{name}")
            except Exception:
                continue
            current = list(evidence.lines)
            if best is None:
                best = current
            if any(any(ch.isdigit() for ch in str(getattr(line, "text", "")))
                   for line in current):
                return current
        return best
    except Exception:
        return None


def _region_is_blank(img) -> bool:
    """段位区域是不是「没有数字」的纯背景（未上传说）。

    未上传说时段位数字的位置是空的，靠“亮像素太少”判定，直接跳过 OCR。
    判不准（依赖异常）时返回 False = 当作有内容，交给 OCR 去读；
    img 为 None（截图失败）也算“空”，但调用方会把它当成**还没读到**去重试。
    """
    if img is None:
        return True
    try:
        import numpy as np
        gray = np.asarray(img)
        if gray.ndim == 3:
            gray = gray[:, :, 0] * 0.114 + gray[:, :, 1] * 0.587 \
                + gray[:, :, 2] * 0.299
        return int((gray > _RANK_BRIGHT_THRESHOLD).sum()) < _RANK_MIN_BRIGHT_PIXELS
    except Exception:
        return False


def _rank_bright_pixels(img) -> int:
    return _fsm_rank_stop.rank_bright_pixels(sys.modules[__name__], img)


def parse_rank_text(text: str) -> dict:
    return _fsm_rank_stop.parse_rank_text(sys.modules[__name__], text)


def is_pure_rank_text(text: str) -> bool:
    return _fsm_rank_stop.is_pure_rank_text(sys.modules[__name__], text)


def read_rank_region(strict: bool = False, min_confidence: float = 0.0) -> dict:
    return _fsm_rank_stop.read_rank_region(
        sys.modules[__name__], strict=strict, min_confidence=min_confidence
    )


def _rank_target_number(cfg) -> int:
    return _fsm_rank_stop.rank_target_number(sys.modules[__name__], cfg)


def _rank_action_for(reading, cfg) -> str:
    return _fsm_rank_stop.rank_action_for(sys.modules[__name__], reading, cfg)


def _read_rank_with(attempts: int, wait: float, strict: bool = False, min_confidence: float = 0.0):
    return _fsm_rank_stop.read_rank_with(
        sys.modules[__name__], attempts, wait, strict=strict, min_confidence=min_confidence
    )


def _read_rank_target(
    attempts=None, wait=None, label="选择套牌界面", strict=False, min_confidence=0.0, confirm=False
) -> str:
    return _fsm_rank_stop.read_rank_target(
        sys.modules[__name__],
        attempts=attempts,
        wait=wait,
        label=label,
        strict=strict,
        min_confidence=min_confidence,
        confirm=confirm,
    )


def rank_stop_detection_state() -> dict:
    return _fsm_rank_stop.rank_stop_detection_state(sys.modules[__name__])


def _post_game_start_box() -> tuple:
    """结算「开始」按钮的检测框：优先用用户校准的 post_game_start_roi。

    recommendation_config 每次对局都会重建，所以校准完重开一局即生效。
    配置缺失/非法时回退代码默认值（_POST_GAME_START_BUTTON_ROI）。
    """
    return _config_roi("post_game_start_roi", _POST_GAME_START_BUTTON_ROI)


def _turn_end_button_box() -> tuple:
    """战斗右侧「结束回合」按钮框：优先用户校准值。"""
    return _config_roi("turn_end_button_roi", _TURN_END_BUTTON_ROI)


def _turn_end_fallback_box() -> tuple:
    """「结束回合」兜底框：以当前主框为基准，四周各外扩 16 像素。

    主框读不到时**只补“客户区缩放/布局微调把最后一个字裁掉”这一种情况**，所以
    只外扩一圈，不再扫按钮右边的场面（旧实现写死 400×260，放大 2 倍后读到 12 行
    卡名/倒计时垃圾字）。坐标是基准 1920×1080 客户区口径，外扩后 clamp 回边界内。
    主框来自 :func:`_turn_end_button_box`，用户校准改框时兜底框跟着变。
    """
    left, top, right, bottom = _turn_end_button_box()
    margin = _TURN_END_FALLBACK_MARGIN
    width, height = _TURN_END_BASELINE_SIZE
    return (
        max(0, int(left) - margin),
        max(0, int(top) - margin),
        min(width, int(right) + margin),
        min(height, int(bottom) + margin),
    )


def _post_game_rank_box() -> tuple:
    """段位数字的读取框：优先用用户校准的 post_game_rank_roi。

    段位数字的位置随分辨率/窗口位置变化（且不同界面布局下会偏），所以和其它
    区域一样允许在校准窗口里拖（`screen_regions` 的 "rank" 目标）。
    配置缺失/非法时回退代码默认值（_POST_GAME_RANK_ROI）。
    """
    return _config_roi("post_game_rank_roi", _POST_GAME_RANK_ROI)


def post_game_start_point() -> tuple:
    """点「开始」按钮用的坐标：校准框的正中心（默认正好 (1400,900)）。

    框是用户在校准窗口里拖的，中心就是实际点击位置；配置异常时回退默认中心。
    """
    try:
        left, top, right, bottom = _post_game_start_box()
        return ((int(left) + int(right)) // 2, (int(top) + int(bottom)) // 2)
    except Exception:
        return _POST_GAME_START_DEFAULT_POINT


def click_post_game_start():
    """点一下结算界面的「开始」按钮正中心（坐标可校准）。"""
    x, y = post_game_start_point()
    info_print(f"已点击结算界面「开始」按钮的中心：({x}, {y})")
    click.left_click(x, y)


def start_button_present() -> bool:
    """结算界面的「开始」按钮是否已经出现（出现即收尾完成）。

    1. 优先用 battle_entry 毫秒级纯像素识别（deck_select 标题 / 开始按钮），
       避免在盒子 DOM 或 HearthPilot 模式下首局打完结算瞬间触发 35-45s PaddleOCR 冷加载。
    2. 像素未命中且 OCR 已经就绪（macOS Apple Vision 或已热启的 PaddleOCR / 纯盒子 OCR 模式）
       时，再走校准框 + 兜底框 OCR 识别。
    """
    if quitting_flag or shutdown_event.is_set():
        return False
    try:
        from hpc_operator.actuator import battle_entry

        frame, _ = battle_entry.capture_client_frame()
        if frame is not None:
            ui = battle_entry.identify(frame)
            deck_title_ok = bool((ui.get("deck_title") or {}).get("visible"))
            start_ok = bool((ui.get("start") or {}).get("visible"))
            slots_found = int((ui.get("deck") or {}).get("slots_found") or 0)
            if start_ok or (deck_title_ok and slots_found >= battle_entry.DECK_MIN_SLOTS_FOUND):
                return True
    except Exception:
        pass
    # Windows 非 OCR 模式（盒子 DOM / HearthPilot）下，若 PaddleOCR 尚未加载，
    # 不在此处同步冷启动 35-45s 卡死结算退出；等待像素识别命中即可。
    if (
        (_box_dom_dom_only or not effective_uses_box_ai())
        and _fsm_ocr_probes.ocr_backend_is_cold_paddle(sys.modules[__name__])
    ):
        return False
    for box in (_post_game_start_box(), _POST_GAME_START_FALLBACK_ROI):
        if quitting_flag or shutdown_event.is_set():
            return False
        lines = _ocr_lines(box, _POST_GAME_OCR_SCALE, "start")
        if lines is None:
            continue
        for line in lines:
            text = str(getattr(line, "text", "") or "")
            confidence = float(getattr(line, "confidence", 0.0) or 0.0)
            if confidence < _POST_GAME_MIN_CONFIDENCE:
                continue
            if any(keyword in text for keyword in _POST_GAME_START_KEYWORDS):
                return True
    return False


def click_post_game_point():
    """点掉结算界面：**屏幕中间那两个点**（`click.ERROR_REPORT_POINTS`）。

    这两下是原来就用来应对错误弹窗/断线提示的位置：`(1100, 820)`（奇怪的错误提示）
    → `(960, 650)`（断线时取消）。用户口径：回合结束推结算界面点**中间**这两下，
    **不点右边**（右边那些辅助点会被右上角日志浮窗吃掉，也可能误点到下一屏）。
    每轮先点这两下把结算界面推过去，再由调用方 `QuittingBattle` 检测「开始」
    按钮——检测到了才收尾，收尾里才点第三个点（「开始」按钮正中心）。
    """
    click.commit_error_report()


def _ocr_line_texts(lines) -> list:
    return _fsm_ocr_probes.ocr_line_texts(lines)


def _ocr_text_summary(lines) -> str:
    return _fsm_ocr_probes.ocr_text_summary(lines)


def _turn_end_lines_ready(lines) -> bool:
    return _fsm_ocr_probes.turn_end_lines_ready(sys.modules[__name__], lines)


def _turn_end_read_preview() -> str:
    return _fsm_ocr_probes.turn_end_read_preview(sys.modules[__name__])


def end_turn_button_present() -> bool:
    return _fsm_ocr_probes.end_turn_button_present(sys.modules[__name__])


def _box_dom_text_hint() -> str:
    return _fsm_ocr_probes.box_dom_text_hint(sys.modules[__name__])


def _player_turn_ready(snapshot) -> bool:
    return _fsm_ocr_probes.player_turn_ready(sys.modules[__name__], snapshot)


def _ocr_confirm_button_present() -> bool:
    return _fsm_ocr_probes.ocr_confirm_button_present(sys.modules[__name__])


def _log_mulligan_confirm_present() -> bool | None:
    return _fsm_ocr_probes.log_mulligan_confirm_present(sys.modules[__name__])


def confirm_button_present() -> bool:
    return _fsm_ocr_probes.confirm_button_present(sys.modules[__name__])


_MULLIGAN_PANEL_WAIT_SECONDS = 6.0
_MULLIGAN_PANEL_POLL_SECONDS = 0.4


def _wait_confirm_panel_ready(timeout=None, interval=None,
                              probe=None, sleep=None) -> bool:
    return _fsm_ocr_probes.wait_confirm_panel_ready(
        sys.modules[__name__],
        timeout=timeout,
        interval=interval,
        probe=probe,
        sleep=sleep,
    )


# ---------------------------------------------------------------- 自动投降检测
# 盒子浮动条“AI胜率 X%”的截图区域（1920x1080 实测）：主区域 + 放宽的兜底区域。
# 这是代码默认值；用户用校准工具改过之后走 ui_config.json 的
# ai_win_rate_roi / ai_win_rate_wide_roi（见 _ai_win_rate_regions）。
_AI_WIN_RATE_REGIONS = ((110, 8, 270, 48), (95, 0, 300, 60))
# 浮动条字号很小，放大后再送 OCR，识别率明显更高。
_AI_WIN_RATE_SCALE = 2.0
# 同一回合内 OCR 读不到时的重试次数与间隔：盒子浮动条常常要等面板画好才出现，
# 只读一次就丢掉整个回合会表现为“有时候根本没在检测”。
_CONCEDE_MAX_ATTEMPTS = 3
_CONCEDE_RETRY_WAIT = 0.6


_NAME_MISMATCH_SURRENDER_WARNED = None


def _ai_win_rate_regions() -> tuple:
    return _fsm_concede.ai_win_rate_regions(sys.modules[__name__])


def concede_detection_state() -> dict:
    return _fsm_concede.concede_detection_state(sys.modules[__name__])


def _load_concede_config():
    return _fsm_concede.load_concede_config(sys.modules[__name__])


def _load_surrender_config():
    return _fsm_concede.load_surrender_config(sys.modules[__name__])


def _maybe_surrender_by_rules():
    return _fsm_concede.maybe_surrender_by_rules(sys.modules[__name__])


def surrender_rule_state():
    return _fsm_concede.surrender_rule_state(sys.modules[__name__])


def _read_box_dom_ai_win_rate():
    return _fsm_concede.read_box_dom_ai_win_rate(sys.modules[__name__])


def read_ai_win_rate():
    return _fsm_concede.read_ai_win_rate(sys.modules[__name__])


def _strategy_concede_reason(snapshot):
    return _fsm_concede.strategy_concede_reason(sys.modules[__name__], snapshot)


def _concede_guard_reason(snapshot):
    return _fsm_concede.concede_guard_reason(sys.modules[__name__], snapshot)


def _maybe_concede(snapshot):
    return _fsm_concede.maybe_concede(sys.modules[__name__], snapshot)


def _do_concede(reason=None):
    return _fsm_concede.do_concede(sys.modules[__name__], reason=reason)


def _wait_until(predicate, attempts, wait, on_tick=None) -> bool:
    """轮询等待某个条件成立；predicate() 返回真即成功。

    仅在本函数内轮询（不 sleep 更长），且尝试次数固定，不会无限等。
    on_tick(attempt) 可选：每轮打一次进度日志，方便用户从日志看到"在等什么"。
    """
    total = max(1, int(attempts))
    for attempt in range(1, total + 1):
        try:
            if predicate():
                return True
        except Exception:
            pass
        if on_tick is not None:
            try:
                on_tick(attempt)
            except Exception:
                pass
        if attempt < total:
            time.sleep(wait)
    return False


def _in_match_state() -> bool:
    """当前是否已经进入对局（换牌 / 战斗）——用来判断"点开始后进没进局"。

    **主判据 = 界面状态**：只有界面确实停在换牌 / 战斗，才算进局。
    日志兜底（Power.log 已消费到本局、且回合数 > 0）只作补充——不能用
    `log_state.game_entity_id != 0` 这种"库里有残留"的弱证据，否则点开始前
    上一局的日志残留会让"还没进局"被误判成"已进局"，控分就会朝一个并不
    存在的对局乱点齿轮。
    """
    try:
        if get_screen.get_state() in (FSM_CHOOSING_CARD, FSM_BATTLING):
            return True
    except Exception:
        pass
    try:
        if update_log_state() and log_state.game_num_turns_in_play > 0:
            return True
    except Exception:
        pass
    return False


def _at_deck_select() -> bool:
    """当前是否回到了"选卡组/选人"界面（投降收尾完成的判据）。"""
    try:
        return get_screen.get_state() == FSM_CHOOSING_HERO
    except Exception:
        return False


def _game_ended() -> bool:
    """对局是否已经结束（COMPLETE）。日志不可用/异常返回 False。"""
    try:
        return bool(update_log_state() and log_state.is_end)
    except Exception:
        return False


def _mulligan_finished(baseline_generation=None) -> bool:
    """换牌阶段是否已经结束（第一回合已开始）。

    用 `game_num_turns_in_play > 0` 作为判据（与 `ChoosingCardAction` /
    `wait_until_battle_starts` 同一口径）。`baseline_generation` 是点「开始匹配」
    前的日志 generation：只有 generation 变了、并且回合数 > 0，才说明是**这一局**
    的换牌真的结束了——否则上一局日志残留的回合数会让控分在换牌阶段就投降。
    """
    try:
        if not update_log_state():
            return False
        if log_state.is_end:
            return False
        if (baseline_generation is not None
                and log_state.game_generation == baseline_generation):
            return False
        return int(log_state.game_num_turns_in_play or 0) > 0
    except Exception:
        return False


def _confirm_mulligan_if_ready() -> bool:
    """换牌确认按钮在场时提交空换牌（不替换任何牌）。

    控分局的目标是尽快输掉，没必要按留牌推荐换牌；但也不能在换牌界面
    直接投降。先确认按钮在场再点，避免换牌还没画好就盲点。
    """
    try:
        if not confirm_button_present():
            return False
        click.run_hearthstone_action(click.commit_choose_card)
        info_print("[SYS] 控分：已提交换牌（不替换手牌），等待换牌阶段结束……")
        return True
    except Exception as exc:
        warn_print(f"控分：提交换牌失败：{type(exc).__name__}: {exc}")
        return False


def _wait_for_mulligan_end(baseline_generation=None) -> bool:
    """等换牌阶段真正结束；期间尝试提交一次空换牌。

    返回 True 才允许认输。收到停止请求、对局提前结束或超时都返回 False，
    调用方据此放弃本次投降，绝不把「换牌中」当成「换牌结束」。
    """
    confirmed = False
    total = max(1, int(_KEEP_SCORE_MULLIGAN_ATTEMPTS))
    for attempt in range(1, total + 1):
        if quitting_flag or stop_after_current_game:
            warn_print("[SYS] 控分：收到停止请求，中止换牌等待，不点认输。")
            return False
        if _mulligan_finished(baseline_generation):
            return True
        if _game_ended():
            warn_print("[SYS] 控分：对局在换牌阶段就结束了，不点认输。")
            return False
        if not confirmed:
            confirmed = _confirm_mulligan_if_ready()
        if attempt % 5 == 0:
            info_print(
                f"[SYS] 控分：等待换牌阶段结束……（{attempt}/{total}）")
        time.sleep(_KEEP_SCORE_MULLIGAN_WAIT)
    return False


def _keep_score_once() -> bool:
    """控分：投一局把名次往后压。成功返回 True（已回到选卡组界面）。

    流程（用户 2026-10-23 口径）：
      ① 点「开始匹配」进对局 → ② 等到真的进了局 → ③ **等换牌阶段结束**
      （确认按钮在场时提交空换牌）→ ④ 才认输 → ⑤ 等回到选卡组界面。
      换牌阶段内绝不点投降；等待失败/对局提前结束都不投降。

    **每次只投一局**，然后交还主循环：这样存活检测照常跑，也不会在这里长时间阻塞。
    任何一步超时都返回 False（不硬撑、不空转），由调用方决定后续。
    """
    global _keep_score_count
    _keep_score_count += 1
    manual_controller.output(
        f"[SYS] 控分：本局名次比目标更靠前，开始「开局即投降」"
        f"（本次运行第 {_keep_score_count} 局）。")
    try:
        baseline_generation = log_state.game_generation
    except Exception:
        baseline_generation = None
    # ① 点「开始匹配」（与正常开局同一个动作，保证语义一致）。
    if _abort_if_box_crashed(before_queue=True):
        return False
    try:
        click.run_hearthstone_action(click.match_opponent)
    except Exception as exc:
        warn_print(f"控分：点「开始匹配」失败：{type(exc).__name__}: {exc}")
        return False
    # ② 等进入对局：没进局就不投降（避免在非对局界面乱点）。
    entered = _wait_until(
        _in_match_state, _KEEP_SCORE_ENTER_ATTEMPTS, _KEEP_SCORE_ENTER_WAIT,
        on_tick=lambda n: info_print(
            f"[SYS] 控分：等待进入对局……（{n}/{_KEEP_SCORE_ENTER_ATTEMPTS}）"))
    if not entered:
        warn_print("[SYS] 控分：等了很久也没进对局，放弃本次投降（下局再试）。")
        return False
    # ③ 等换牌阶段结束：这是用户明确要求的投降时机。
    manual_controller.output(
        "[SYS] 控分：已进入对局，等待换牌阶段结束（不替换手牌）……")
    if not _wait_for_mulligan_end(baseline_generation):
        warn_print("[SYS] 控分：换牌阶段未结束或对局已结束，本次不点认输（下局再试）。")
        return False
    if _game_ended():
        warn_print("[SYS] 控分：对局已结束，跳过认输。")
        return False
    manual_controller.output("[SYS] 控分：换牌阶段已结束，开始认输。")
    try:
        click.run_hearthstone_action(_do_concede)
    except Exception as exc:
        warn_print(f"控分：认输点击失败：{type(exc).__name__}: {exc}")
        return False
    # ④ 等回到选卡组界面（投降 → 结算画面 → 回选卡组）。
    back = _wait_until(
        _at_deck_select, _KEEP_SCORE_BACK_ATTEMPTS, _KEEP_SCORE_BACK_WAIT,
        on_tick=lambda n: info_print(
            f"[SYS] 控分：等待回到选择套牌界面……（{n}/{_KEEP_SCORE_BACK_ATTEMPTS}）"))
    if not back:
        warn_print("[SYS] 控分：投降后没等到选卡组界面，交由状态机自己找路。")
        return False
    time.sleep(1.5)  # 留一点时间让界面稳定，方便下一步读名次。
    manual_controller.output(
        f"[SYS] 控分：已投降 {_keep_score_count} 局，重新检查名次。")
    return True


def _choice_panel_open() -> bool:
    """日志是否确认我方「进行选择」面板正开着（选项已出、还没结算）。

    回合开始的触发效果会把选项面板盖在右侧「结束回合」按钮上：实测
    「克苏恩仪式 / 克苏恩的子嗣」的四选一（4 个技能选项）、发现菜单、
    拼装面板、回溯/维持都是这一类。面板开着时按钮根本读不到，只能先把
    选项点掉，不能干等按钮 —— 否则整回合卡在「尚未检测到结束回合」。
    """
    try:
        if log_state.discover_choice_count is not None:
            return True
        return bool(getattr(log_state, "general_choice_pending", False))
    except Exception:
        return False


def _modal_choice_probe_due(snapshot) -> bool:
    """Return whether it is time to look for a forced ability choice."""
    global _modal_choice_probe_key, _modal_choice_next_probe_at

    probe_key = (log_state.game_generation,
                 snapshot.game_num_turns_in_play)
    now = time.monotonic()
    if _modal_choice_probe_key != probe_key:
        _modal_choice_probe_key = probe_key
        _modal_choice_next_probe_at = now
    if now < _modal_choice_next_probe_at:
        return False
    interval = float(recommendation_config.modal_choice_probe_interval_seconds)
    _modal_choice_next_probe_at = now + interval
    return True


def _handle_automation_flow_result(result, choice_panel_open=False) -> None:
    """Translate one recommendation-flow result into automation diagnostics."""
    global last_automation_diagnostic, _ocr_fail_streak

    if result.status == FlowStepStatus.RETRY:
        _ocr_fail_streak += 1
        if result.diagnostics == "discover_choice_still_open":
            message = "发现选择仍在，准备重新点击。"
        elif "box_recommendation_unsupported" in str(result.diagnostics or ""):
            message = "盒子提示「推荐打法暂未适配当前版本」，若存在选择/拼装面板将自动兜底随机选择。"
        elif "card_not_playable:" in str(result.diagnostics or ""):
            message = "推荐的手牌当前不可打出（法力不足或场面已满），等待盒子刷新推荐……"
        else:
            message = (
                "当前推荐暂不可执行，继续重试："
                f"{result.diagnostics}")
            if "required_process_missing" in str(result.diagnostics or ""):
                _abort_if_box_crashed(before_queue=False)
            if "hearthstone_not_foreground" in str(result.diagnostics or ""):
                if not get_user_priority_controller().is_active_and_enabled():
                    try:
                        from hpc_operator.viewport.get_screen import focus_hearthstone_if_present
                        if focus_hearthstone_if_present():
                            time.sleep(0.2)
                    except Exception:
                        pass
        _report_automation_diagnostic(
            f"retry:{result.diagnostics}", message)
    elif result.status == FlowStepStatus.OBSERVE:
        observe_messages = {
            "opponent_turn": "等待对手操作。",
            "waiting_recommendation_update": "等待盒子更新推荐。",
            "stale_mulligan_recommendation": "等待盒子刷新对局推荐。",
            "turn_not_ready": (
                "「进行选择」面板盖住了右侧按钮，等待可执行的选项推荐。"
                if choice_panel_open
                else "等待右侧「结束回合」出现后再执行推荐。"),
            "awaiting_action_confirmation": "等待动作结果确认。",
            "waiting_client_animation": "等待客户端动画结算……",
            "stopped": "已收到停止指令。",
        }
        message = observe_messages.get(
            result.diagnostics,
            f"自动流程观察中：{result.diagnostics}")
        _report_automation_diagnostic(
            f"observe:{result.diagnostics}", message)
    else:
        _ocr_fail_streak = 0
        last_automation_diagnostic = None


def run_automatic_battle_step():
    """Observe opponent turns; execute one newly validated player action."""
    global player_turn_ready_key, _turn_ready_probe_key, _turn_ready_next_probe_at
    global _modal_choice_probe_key, _modal_choice_next_probe_at
    global last_automation_diagnostic, _ocr_fail_streak
    global _concede_triggered
    global _my_turn_active, _last_scan_tick_at

    snapshot = refresh_snapshot()
    if snapshot is None:
        _my_turn_active = False
        _report_automation_diagnostic(
            "power_log_unavailable", "Power.log 暂不可用，继续重试。")
        return None
    with hs_logging.log_context(
        turn=getattr(snapshot, "game_num_turns_in_play", None),
        phase="BATTLE",
    ):
        return _run_automatic_battle_step_with_snapshot(snapshot)


def _run_automatic_battle_step_with_snapshot(snapshot):
    global player_turn_ready_key, _turn_ready_probe_key, _turn_ready_next_probe_at
    global _modal_choice_probe_key, _modal_choice_next_probe_at
    global last_automation_diagnostic, _ocr_fail_streak
    global _concede_triggered
    global _my_turn_active, _last_scan_tick_at
    if snapshot.is_end:
        _my_turn_active = False
        return FSM_QUITTING_BATTLE
    _sync_human_like_hand_events(snapshot)
    if _concede_triggered:
        # 已触发自动认输：等待日志确认对局真正结束（COMPLETE）后再走结算计数，
        # 避免点完认输立刻计数导致“完成对局”时机不准。
        _my_turn_active = False
        return None
    # 卡组识别投降：**在 is_my_turn 之前**判定 —— 特征卡往往是对手在他自己
    # 回合打出的，等到我方回合再看就已经晚了。命中就立刻点认输。
    # Arena has no opt-in for ladder surrender rules or automatic concessions.
    surrender_hit = None if runtime_strategy_override else _maybe_surrender_by_rules()
    if surrender_hit is not None:
        _my_turn_active = False
        _concede_triggered = True
        _do_concede(reason=f"识别为对方卡组「{surrender_hit['name']}」")
        return None
    force_concede = None if runtime_strategy_override else _strategy_concede_reason(snapshot)
    if not runtime_strategy_override and not force_concede:
        if _decision_engine is not None and hasattr(_decision_engine, "consume_concede_request"):
            if _decision_engine.consume_concede_request():
                force_concede = "外部策略发起认输"
    if force_concede:
        _my_turn_active = False
        _concede_triggered = True
        _do_concede(reason=force_concede)
        return None
    if not snapshot.is_my_turn:
        was_my_turn = _my_turn_active
        _my_turn_active = False
        up_ctrl = get_user_priority_controller()
        if was_my_turn:
            try:
                _get_humanization_runtime().on_turn_end()
            except Exception:
                pass
            up_ctrl.on_turn_end(snapshot)
        else:
            up_ctrl.on_opponent_turn(snapshot)
        # 对手回合心跳停表：回到我方回合时立刻再扫一次（不等 2s 间隔）。
        _last_scan_tick_at = 0.0
        # 活人感：对手回合里出现新随从就移上去悬停（只移动不点击）；
        # 用户优先模式下严禁对手回合触碰系统鼠标。
        if not up_ctrl.is_active_and_enabled():
            hovered = _human_like_opponent_minions(snapshot)
            if not hovered:
                _run_opponent_turn_idle_step(snapshot)
        _report_automation_diagnostic("opponent_turn", "等待对手操作。")
        # 回到我方回合后，必须重新等到右侧「结束回合」出现。
        player_turn_ready_key = None
        _turn_ready_probe_key = None
        _turn_ready_next_probe_at = 0.0
        _modal_choice_probe_key = None
        _modal_choice_next_probe_at = 0.0
        return None
    _my_turn_active = True
    up_ctrl = get_user_priority_controller()
    if up_ctrl.is_active_and_enabled():
        up_decision = up_ctrl.evaluate_my_turn(
            snapshot,
            pending_action=getattr(recommendation_flow, "pending_action", None),
        )
        if up_decision.plan_invalidated and recommendation_flow is not None:
            invalidate = getattr(recommendation_flow, "invalidate_for_manual_intervention", None)
            if callable(invalidate):
                invalidate()
        if not up_decision.allow_execute:
            _report_automation_diagnostic(
                f"user_priority:{up_decision.state}",
                up_decision.reason or "手动接管中，等待继续评测。",
            )
            return None
    is_box_mode = bool(getattr(recommendation_flow, "box_ai", True))
    # 盒子模式下保持每拍扫描心跳；本地 HearthPilot 模式下无需每轮抓屏跑 OCR，
    # 仅在回合就绪前用 _player_turn_ready 做轻量检测，彻底消除每 0.2s 一次的 OCR 卡顿。
    if is_box_mode:
        _scan_tick(force=True)
    # 日志判到我方回合后，动画可能还没结束：右侧按钮仍是「对手回合」时
    # 不读取推荐、不点牌；出现「结束回合」才继续。
    if not _player_turn_ready(snapshot):
        # 回合开始的触发效果会把选项面板盖在「结束回合」按钮上（克苏恩仪式/
        # 子嗣的四选一、发现菜单、拼装、回溯/维持）。按钮读不到时不能干等：
        # 面板自己的点击动作必须放行，否则整回合卡在「尚未检测到结束回合」。
        #   * 盒子AI：古神技能面板 → USE_ABILITY（原有行为）；
        #     日志确认我方「进行选择」面板开着时，再放行选项点击 —— 盒子这时
        #     写的正是「选择我方N号位卡牌」/「拼装 左一 中二」；
        #   * 本地卡组策略：选择菜单本身就是阻塞式的，放行 CHOOSE_DISCOVER。
        # 普通出牌/攻击/结束回合仍然必须等到按钮出现，避免动画期误点。
        if (recommendation_flow is not None
                and _modal_choice_probe_due(snapshot)):
            choice_open = _choice_panel_open()
            if (
                not getattr(recommendation_flow, "box_ai", True)
                and not choice_open
                and getattr(snapshot, "target_choice_id", None) is None
            ):
                return None
            allowed = {ActionKind.USE_ABILITY}
            if not getattr(recommendation_flow, "box_ai", True):
                allowed.update({
                    ActionKind.USE_MINION_ABILITY,
                    ActionKind.CHOOSE_DISCOVER,
                    ActionKind.ASSEMBLE_CHOICE,
                    ActionKind.SELECT_TARGET,
                    ActionKind.TIMELINE_KEEP,
                    ActionKind.TIMELINE_UNDO,
                })
            else:
                # 拼装面板「选择一项替换」不写 Power.log 的「进行选择」，
                # 盒子文本含「进行拼装【...】」本身即面板在场证据，直接放行。
                allowed.add(ActionKind.ASSEMBLE_CHOICE)
                if choice_open:
                    allowed.add(ActionKind.CHOOSE_DISCOVER)
                    allowed.add(ActionKind.TIMELINE_KEEP)
                    if is_timeline_choice(snapshot):
                        allowed.add(ActionKind.TIMELINE_UNDO)
            try:
                modal_result = recommendation_flow.run_player_turn_step(
                    allowed_action_kinds=frozenset(allowed))
                _handle_automation_flow_result(
                    modal_result, choice_panel_open=choice_open)
            except UserYieldInterrupt as exc:
                invalidate = getattr(recommendation_flow, "invalidate_for_manual_intervention", None)
                if callable(invalidate):
                    invalidate()
                _report_automation_diagnostic(
                    "user_priority:user_yield",
                    str(exc) or "检测到用户操作，已暂停执行并让出控制权。",
                )
        return None
    # 自动投降：只在我方回合检测（对手回合不计入“连续回合”），
    # 连续低于阈值达到设定回合数则主动认输。
    # 竞技场永不触发自动投降，但盒子模式下仍被动采样实时胜率供浮窗展示。
    if not runtime_strategy_override:
        if _maybe_concede(snapshot):
            _do_concede()
            # 认输后不立即返回结算，等上面 is_end 分支（日志 COMPLETE）再计数。
            return None
    elif effective_uses_box_ai():
        _fsm_concede._sample_box_win_rate_passive(
            sys.modules[__name__],
            getattr(snapshot, "game_num_turns_in_play", 0),
        )
    # 待确认动作或稳态重试/等待期间不重复报「轮到己方操作」：否则会把上一轮的
    # 诊断码顶掉，导致 `already_consumed` / `暂未适配` / `等待动作结果确认` 每 0.3s
    # 乒乓刷屏上百条（2026-12-23 天梯日志实测刷屏 242 次）。
    if (
        getattr(recommendation_flow, "pending_action", None) is None
        and last_automation_diagnostic in (
            None,
            "opponent_turn",
            "observe:opponent_turn",
            "observe:turn_not_ready",
            "waiting_turn_end_button",
            "power_log_unavailable",
        )
    ):
        _report_automation_diagnostic(
            "my_turn", "轮到己方操作：开始读取推荐……")
    if recommendation_flow is None:
        return run_manual_battle_step()

    _maybe_send_lethal_emote(snapshot)
    try:
        result = recommendation_flow.run_player_turn_step()
        _handle_automation_flow_result(result)
    except UserYieldInterrupt as exc:
        invalidate = getattr(recommendation_flow, "invalidate_for_manual_intervention", None)
        if callable(invalidate):
            invalidate()
        _report_automation_diagnostic(
            "user_priority:user_yield",
            str(exc) or "检测到用户操作，已暂停执行并让出控制权。",
        )
        return None
    if is_box_mode:
        # 动作做完再补一拍扫描：下一次循环可能先走延时，面板/日志都要保持新鲜。
        _scan_tick()
    return None


def Battling():
    global win_count, game_count

    print_out()
    click.set_in_battle(True)
    try:
        while True:
            if quitting_flag:
                sys.exit(0)
            # 对局中每轮都做存活检测：炉石闪退/卡死时这里会自动停止，
            # 不会再对着失效画面一直重试 OCR。
            check_hearthstone_liveness()
            if quitting_flag:
                sys.exit(0)
            _warn_if_box_cdp_degraded()
            next_state = run_automatic_battle_step()
            if next_state == FSM_QUITTING_BATTLE:
                my_playstate = (
                    str(log_state.my_entity.query_tag("PLAYSTATE") or "").upper()
                    if getattr(log_state, "my_entity", None) is not None
                    else ""
                )
                won_game = my_playstate == "WON"
                try:
                    from hpc_operator.telemetry.sample_library import finalize_live_match

                    finalize_live_match(
                        won=won_game,
                        conceded=bool(_concede_triggered or my_playstate == "CONCEDED"),
                        game_mode="arena" if runtime_strategy_override else "standard",
                        source_mode="auto",
                        log_state=log_state,
                    )
                except Exception:
                    pass
                try:
                    from hpc_operator.runtime.agent_broker import get_agent_turn_broker

                    end_res = (
                        "CONCEDED"
                        if (_concede_triggered or my_playstate == "CONCEDED")
                        else ("WON" if won_game else "LOST")
                    )
                    get_agent_turn_broker().notify_match_end(won=won_game, result=end_res)
                except Exception:
                    pass
                if runtime_strategy_override:
                    return next_state  # ArenaRunner records Arena results separately.
                # 对局真正结束才计数：game_count=已完成场数，win_count=胜场。
                game_count += 1
                if won_game:
                    win_count += 1
                    info_print("你赢得了这场对战")
                    if getattr(log_state, "is_my_turn", False):
                        _maybe_send_lethal_emote(None, force_on_win=True)
                else:
                    info_print("你输了")
                try:
                    from hpc_operator.telemetry import cumulative_stats
                    cumulative_stats.record_game(won=won_game)
                except Exception:
                    pass
                _record_human_session_game_end()
                return next_state
            if next_state == FSM_ERROR:
                return next_state
            _maybe_guard_memory()
            _sleep_interruptible(0.2 if getattr(recommendation_flow, "box_ai", True) else 0.06)
    finally:
        click.set_in_battle(False)
        try:
            get_user_priority_controller().on_opponent_turn()
        except Exception:
            pass


def _maybe_guard_memory():
    """周期性检查进程 RSS，必要时收缩或重建 OCR 引擎（节流，内部兜底）。"""
    try:
        from hpc_operator.guardian import memory_watch


        backend = getattr(recommendation_reader, "backend", None)
        shrink = (getattr(backend, "shrink_memory", None)
                  if backend is not None else None)
        recycle = None
        if backend is not None and hasattr(backend, "reload"):
            def recycle():
                for reader in (recommendation_reader, mulligan_reader):
                    clear_cache = getattr(reader, "clear_cache", None)
                    if callable(clear_cache):
                        try:
                            clear_cache()
                        except Exception:
                            pass
                backend.reload()
        memory_watch.maybe_recycle(on_shrink=shrink, on_recycle=recycle)
    except Exception:
        pass


def _note_memory_at_game_end():
    """对局结束记一行内存读数；RSS 过高时重建 OCR 引擎回收内存（R18F）。

    用户反馈「脚本运行久了占用的内存越来越多」。这里只做两件轻量的事：
    ① 每局结束打一行 RSS（基线/峰值），长跑趋势直接进日志；
    ② RSS 超过阈值时**在对局结束这个安全点**重建 OCR 引擎（引擎常驻几百 MB，
       重建把碎片还回系统），不会打断正在进行的出牌。

    观测/回收失败一律不外溢：对局收尾不能被内存观测打断。
    """
    try:
        from hpc_operator.guardian import memory_watch


        backend = getattr(recommendation_reader, "backend", None)
        shrink = (getattr(backend, "shrink_memory", None)
                  if backend is not None else None)
        if callable(shrink):
            try:
                shrink()
            except Exception:
                pass
        recycle = None
        if backend is not None and hasattr(backend, "reload"):
            def recycle():
                for reader in (recommendation_reader, mulligan_reader):
                    clear_cache = getattr(reader, "clear_cache", None)
                    if callable(clear_cache):
                        try:
                            clear_cache()
                        except Exception:
                            pass
                backend.reload()
                memory_watch.trim_process_heap()
        memory_watch.note_game_end(on_recycle=recycle)
        memory_watch.trim_process_heap()
    except Exception:
        pass


def QuittingBattle():
    """对局结束收尾：点掉结算界面 → 等「开始」→ 点「开始」。

    结算界面（胜负横幅 / 段位升降级动画 / 奖励面板）要点好几下才会出现底部
    「开始」按钮。顺序是用户定的：

    1. 每轮点**中间那两个点**（`click_post_game_point()` → `(1100,820)` +
       `(960,650)`，原来就是用来应对错误弹窗/断线提示的位置）把结算界面推过去；
    2. 每轮用 OCR 检测「开始」按钮（读的是可校准的 post_game_start_roi，
       读不到再用兜底区域）——**没检测到就继续点，不做别的**；
    3. 检测到「开始」就点它（`click_post_game_start()`，按钮正中心）收尾；
    4. 返回 FSM_CHOOSING_HERO 继续下一局。

    段位读取**只在选择套牌界面做**（用户 2026-10-11 口径）：结算界面的名次
    画得晚、又容易被胜负动画干扰，读它既不准也没必要——回到选卡组界面时
    右上角就是当前名次，那里的读数才是权威。
    """
    global last_automation_diagnostic
    last_automation_diagnostic = None
    print_out()
    # 对局结束的安全点：记一行内存读数（必要时重建 OCR 引擎回收内存，见 R18F）。
    _note_memory_at_game_end()

    _sleep_interruptible(5)

    cycle = 0
    while True:
        if quitting_flag or shutdown_event.is_set() or (stop_after_current_game and game_count > 0):
            sys.exit(0)
        if _abort_if_box_crashed(before_queue=False):
            sys.exit(0)

        state = get_screen.get_state()
        if state in [FSM_CHOOSING_HERO, FSM_LEAVE_HS]:
            return state

        if quitting_flag or shutdown_event.is_set():
            sys.exit(0)

        if start_button_present():
            if quitting_flag or shutdown_event.is_set():
                sys.exit(0)
            if _abort_if_box_crashed(before_queue=True):
                sys.exit(0)
            info_print("检测到结算界面「开始」按钮：点掉它，回到选卡组界面。")
            # 只点「开始」按钮正中心（坐标可以在校准窗口里拖）；段位留到
            # 选卡组界面再读，这里不做任何停止/投降判断。
            click.run_hearthstone_action(click_post_game_start)
            info_print("结算界面已出现「开始」按钮，收尾完成。")
            return FSM_CHOOSING_HERO

        if quitting_flag or shutdown_event.is_set():
            sys.exit(0)

        if _try_click_offline_reconnect():
            _sleep_interruptible(2.5)
            continue

        if quitting_flag or shutdown_event.is_set():
            sys.exit(0)

        click_post_game_point()
        cycle += 1

        if cycle >= _POST_GAME_MAX_CYCLES:
            warn_print(
                f"结算界面超过 {_POST_GAME_MAX_CYCLES} 轮仍未出现「开始」按钮，"
                "进入错误处理。")
            return FSM_ERROR

        _maybe_guard_memory()
        _sleep_interruptible(_POST_GAME_CLICK_WAIT + random.random())


def GoBackHSAction():
    global FSM_state

    print_out()
    _sleep_interruptible(3)

    while not get_screen.test_hs_available():
        if quitting_flag or shutdown_event.is_set() or stop_after_current_game:
            sys.exit(0)
        click.enter_HS()
        _sleep_interruptible(10)

    # 有时候炉石进程会直接重写Power.log, 这时应该重新创建文件操作句柄
    init()

    return FSM_WAIT_MAIN_MENU


def MainMenuAction():
    global last_automation_diagnostic
    if _abort_if_box_crashed(before_queue=True):
        sys.exit(0)
    last_automation_diagnostic = None
    """主界面 → 认出「传统对战」→ 点它 → 等到「开始」（= 已进选择套牌界面）。

    识别交给 battle_entry：**认不出来只点画面中心**（关掉挡住弹窗/公告），到超时
    就走错误处理 —— 不再像以前那样每 5 秒盲点一次「传统对战」（那会在别的界面上
    乱点）。点「开始」仍然由 ChoosingHeroAction 负责，因为**段位目标**那道闸门
    必须在点「开始」之前跑，顺序反了就会在到了目标段位后照样排队。
    """
    print_out()

    # 只留一帧的 UI 稳定时间：能走到这里说明 _initial_fsm_state 已经认出主界面，
    # enter_battle 自己会「识别 → 点中心 → 再识别」，原来固定等 3 秒纯属白等
    # （用户反馈：点开始后鼠标要等好一会才动）。
    time.sleep(0.2)

    from hpc_operator.actuator import battle_entry

    entered_game_via_log = False
    last_log_probe = [0.0]

    def _should_abort_main_menu() -> bool:
        nonlocal entered_game_via_log
        if quitting_flag or stop_after_current_game:
            return True
        now = time.monotonic()
        if now - last_log_probe[0] >= 1.0:
            last_log_probe[0] = now
            try:
                update_log_state()
                if log_state.game_entity_id != 0 and not log_state.is_end:
                    entered_game_via_log = True
                    return True
            except Exception:
                pass
        return False

    result = battle_entry.enter_battle(
        click_start=False,
        should_abort=_should_abort_main_menu,
        logger=lambda text: sys_print(f"[SYS] {text}"))
    if entered_game_via_log:
        if log_state.game_num_turns_in_play > 0:
            info_print("[SYS] 主界面等待期间检测到 Power.log 已进入对局，立即接管战斗。")
            return FSM_BATTLING
        info_print("[SYS] 主界面等待期间检测到 Power.log 已进入换牌阶段，立即接管换牌。")
        return FSM_CHOOSING_CARD
    if result.get("ok"):
        _start_milestone("已点「传统对战」并认出选套牌界面")
        return FSM_CHOOSING_HERO
    if result.get("stage") == "aborted":
        sys.exit(0)
    if result.get("stage") == "update_required":
        info_print("[SYS] 炉石需要热更补丁，正在关闭客户端并交由战网自动更新拉起……")
        get_screen.terminate_HS()
        time.sleep(4.0)
        return FSM_LEAVE_HS

    # 进不去：仍然按老逻辑看一眼"是不是其实已经在对局里"（断线重连之类）。
    warn_print(f"进入对战未完成：{result.get('message')}")
    if not get_screen.test_hs_available():
        return FSM_LEAVE_HS
    state = get_screen.get_state()
    if state == FSM_LEAVE_HS:
        return FSM_LEAVE_HS
    if state == FSM_BATTLING:
        ok = update_log_state()
        # 严格校验 Power.log 确实处于未结束的对局中（与 HandleErrorAction / _initial_fsm_state 一致）：
        # 大厅被弹窗或匹配轮盘遮挡时 get_state() 默认兜底返回 FSM_BATTLING，若上一局已结束
        # (log_state.is_end=True) 仍误转进 FSM_BATTLING，会立刻触发 180s 对局日志停滞 watchdog 误杀整晚挂机（#35）。
        if ok and log_state.available and log_state.game_entity_id != 0 and not log_state.is_end:
            return FSM_BATTLING
    if state == FSM_CHOOSING_HERO:
        return FSM_CHOOSING_HERO
    return FSM_ERROR


def WaitMainMenu():
    """等到主界面（认出「传统对战」）为止；认不出只点画面中心，绝不盲点按钮。

    进入本状态时炉石通常刚被拉起来（画面还在加载），所以这里等的是"主界面画出来
    了没有"，而不是"点得够不够多"。
    """
    print_out()

    from hpc_operator.actuator import battle_entry

    result = battle_entry.wait_for_main_menu(
        should_abort=lambda: bool(quitting_flag or stop_after_current_game),
        logger=lambda text: sys_print(f"[SYS] {text}"))
    if result.get("ok"):
        return FSM_MAIN_MENU
    if result.get("reason") == "update_required":
        get_screen.terminate_HS()
        time.sleep(4.0)
        return FSM_LEAVE_HS
    warn_print(f"等待主界面未完成：{result.get('message')}")
    # 等不到也继续走主界面流程：那一步自己会再识别一次，认不出来只会点中心。
    return FSM_MAIN_MENU


def _try_dismiss_blocking_modal(*, allow_matching_cancel: bool = False) -> str | None:
    """检测并关闭大厅/匹配阶段阻塞画面的弹窗或卡死匹配轮盘，返回命中的类型或 None。"""
    try:
        from hpc_operator.actuator import battle_entry

        frame, _ = battle_entry.capture_client_frame()
        if frame is None:
            return None
        upd_pt = battle_entry.detect_update_required_point(frame)
        if upd_pt is not None:
            info_print(f"[SYS] 检测到炉石「有新版本可用」弹窗，触发点击「退出游戏」{upd_pt} 并交由战网更新重开……")
            click.run_hearthstone_action(lambda: click.left_click(upd_pt[0], upd_pt[1]))
            time.sleep(1.5)
            get_screen.terminate_HS()
            return "update_required"
        pt = battle_entry.detect_offline_reconnect_point(frame)
        if pt is not None:
            info_print(f"[SYS] 检测到炉石离线弹窗，触发点击「重新连接」{pt}……")
            click.run_hearthstone_action(lambda: click.left_click(pt[0], pt[1]))
            return "offline_reconnect"
        err_pt = battle_entry.check_start_game_error(frame)
        if err_pt is not None:
            info_print(f"[SYS] 检测到炉石「开始游戏/匹配错误」弹窗，触发点击「确定」{err_pt}……")
            click.run_hearthstone_action(lambda: click.left_click(err_pt[0], err_pt[1]))
            return "start_game_error"
        if allow_matching_cancel:
            cancel_pt = battle_entry.detect_matching_cancel_point(frame)
            if cancel_pt is not None:
                info_print(f"[SYS] 检测到匹配轮盘卡死，触发点击「取消」{cancel_pt} 退出匹配重排……")
                click.run_hearthstone_action(lambda: click.left_click(cancel_pt[0], cancel_pt[1]))
                return "matching_cancel"
        confirm_pt = battle_entry.detect_modal_confirm_point(frame)
        if confirm_pt is not None:
            info_print(f"[SYS] 检测到模态确认按钮（确定/继续），触发点击 {confirm_pt}……")
            click.run_hearthstone_action(lambda: click.left_click(confirm_pt[0], confirm_pt[1]))
            return "modal_confirm"
    except Exception:
        pass
    return None


def _try_click_offline_reconnect() -> bool:
    """若炉石弹出「当前处于离线状态 / 游戏连接中断」或热更弹窗，自动点击按钮恢复在线。"""
    try:
        from hpc_operator.actuator import battle_entry

        frame, _ = battle_entry.capture_client_frame()
        upd_pt = battle_entry.detect_update_required_point(frame)
        if upd_pt is not None:
            info_print(f"[SYS] 检测到炉石「有新版本可用」弹窗，触发点击「退出游戏」{upd_pt} 并交由战网更新重开……")
            click.run_hearthstone_action(lambda: click.left_click(upd_pt[0], upd_pt[1]))
            time.sleep(1.5)
            get_screen.terminate_HS()
            return True
        pt = battle_entry.detect_offline_reconnect_point(frame)
        if pt is not None:
            info_print(f"[SYS] 检测到炉石离线弹窗，触发点击「重新连接」{pt}……")
            click.run_hearthstone_action(lambda: click.left_click(pt[0], pt[1]))
            return True
    except Exception:
        pass
    return False


_ERROR_RECOVERY_STREAK = 0


def HandleErrorAction():
    global _ERROR_RECOVERY_STREAK
    print_out()

    if not get_screen.test_hs_available():
        _ERROR_RECOVERY_STREAK = 0
        return FSM_LEAVE_HS
    modal_kind = _try_dismiss_blocking_modal(allow_matching_cancel=True)
    if modal_kind == "update_required":
        _ERROR_RECOVERY_STREAK = 0
        return FSM_LEAVE_HS
    if modal_kind is not None:
        _ERROR_RECOVERY_STREAK = 0
        _sleep_interruptible(2.5 if modal_kind != "offline_reconnect" else 3.5)
    else:
        _ERROR_RECOVERY_STREAK += 1
        manual_controller.output("状态暂不可确认，等待后重新检测。")
        if _ERROR_RECOVERY_STREAK >= 12:
            error_print(
                f"连续 {_ERROR_RECOVERY_STREAK} 次无法识别游戏界面（可能匹配卡死或存在未知弹窗），"
                "停止无意义重试，请检查《炉石传说》客户端状态。"
            )
            _ERROR_RECOVERY_STREAK = 0
            return FSM_MAIN_MENU
    _maybe_guard_memory()
    _sleep_interruptible(STATE_CHECK_INTERVAL)
    try:
        update_log_state()
    except Exception:
        pass
    state = get_screen.get_state()
    if state != FSM_ERROR:
        _ERROR_RECOVERY_STREAK = 0
    if state == FSM_BATTLING and (log_state.game_entity_id == 0 or log_state.is_end):
        # 日志已明确不在对局中：画面不匹配主界面/选牌说明被弹窗遮挡，交给 MainMenu (battle_entry) 清弹窗/重连
        return FSM_MAIN_MENU
    known_states = {
        FSM_LEAVE_HS, FSM_MAIN_MENU, FSM_CHOOSING_HERO, FSM_MATCHING,
        FSM_CHOOSING_CARD, FSM_BATTLING, FSM_QUITTING_BATTLE,
        FSM_WAIT_MAIN_MENU,
    }
    return state if state in known_states else FSM_ERROR


def FSM_dispatch(next_state):
    dispatch_dict = {
        FSM_LEAVE_HS: GoBackHSAction,
        FSM_MAIN_MENU: MainMenuAction,
        FSM_CHOOSING_HERO: ChoosingHeroAction,
        FSM_MATCHING: MatchingAction,
        FSM_CHOOSING_CARD: ChoosingCardAction,
        FSM_BATTLING: Battling,
        FSM_ERROR: HandleErrorAction,
        FSM_QUITTING_BATTLE: QuittingBattle,
        FSM_WAIT_MAIN_MENU: WaitMainMenu,
    }

    debug_print(f"当前状态为：+{next_state}")
    if next_state not in dispatch_dict:
        error_print("Unknown state!")
        return FSM_ERROR
    else:
        return dispatch_dict[next_state]()


def _initial_fsm_state():
    """启动/恢复时判断当前所处阶段，用于“立即接管”。

    屏幕像素(get_screen.get_state)在 BATTLING 时常不可靠，可能把对局误判成
    主菜单，导致恢复后要等下一回合才进入战斗。改用 Power.log 兜底：
    对局中(含对方回合)直接进入 Battling，换牌期进入 ChoosingCard；
    只有未对局时才退回屏幕检测。
    log_iter_func 每次开新 Power.log 会从头读到 EOF 一次性产出，
    因此一次 update_log_state() 即可把 log_state 快进到当前最新。
    """
    try:
        update_log_state()
    except Exception:
        pass
    if log_state.game_entity_id != 0 and not log_state.is_end:
        if log_state.game_num_turns_in_play > 0:
            _start_milestone("初始状态=对战中（Power.log）")
            return FSM_BATTLING
        _start_milestone("初始状态=换牌（Power.log）")
        return FSM_CHOOSING_CARD
    state = get_screen.get_state()
    # 若像素已明确识别出主菜单/选套牌/匹配界面，说明当前没有被离线/更新弹窗遮挡，
    # 直接跳过会触发 Windows PaddleOCR 40~54s 冷启动的弹窗 OCR 扫描，让「开始挂机」秒级响应。
    if state in (FSM_MAIN_MENU, FSM_CHOOSING_HERO, FSM_MATCHING):
        _start_milestone(f"初始状态={state}（屏幕识别）")
        return state
    if not _fsm_ocr_probes.ocr_backend_is_cold_paddle(sys.modules[__name__]):
        if _try_click_offline_reconnect():
            time.sleep(3.5)
            state = get_screen.get_state()
    if state == FSM_BATTLING:
        # Power.log 已确认当前不在对局中（上一局 COMPLETE 或尚未开局）：
        # get_screen 兜底返回 Battling 说明当前被离线重连弹窗/活动公告/结算画面遮挡，
        # 绝不能误进 Battling 触发 300s Power.log 无响应停机，统一交给 MainMenu 自动清弹窗并进入选牌！
        _start_milestone("初始状态=主菜单/清弹窗（Power.log确认非对局）")
        return FSM_MAIN_MENU
    _start_milestone(f"初始状态={state or FSM_MAIN_MENU}（屏幕识别）")
    return state if state else FSM_MAIN_MENU


def AutoHS_automata():
    global FSM_state, quitting_flag

    _reset_start_milestones()

    if get_screen.test_hs_available():
        hs_hwnd = get_screen.get_HS_hwnd()
        get_screen.move_window_foreground(hs_hwnd)
        time.sleep(0.5+random.random())

    # 出现这些状态时对局一定不在进行中，满足“打完本局再停止”的条件
    between_game_states = (
        FSM_MAIN_MENU, FSM_CHOOSING_HERO, FSM_MATCHING,
        FSM_WAIT_MAIN_MENU, FSM_LEAVE_HS, "",
    )

    while 1:
        if quitting_flag:
            sys.exit(0)
        # 每轮状态机分派前做一次存活检测（对局中还会检查 Power.log 是否停滞）：
        # 炉石进程消失/卡死时自动停止并醒目告警，不再空转到天亮。
        check_hearthstone_liveness()
        if quitting_flag:
            sys.exit(0)
        if FSM_state == "":
            FSM_state = _initial_fsm_state()
        if (
            stop_after_current_game
            and FSM_state in between_game_states
            and (game_count > 0 or FSM_state in (FSM_MAIN_MENU, FSM_CHOOSING_HERO))
        ):
            if _rank_stop_stop_reason:
                info_print(f"实盘评测停止：{_rank_stop_stop_reason}")
            else:
                info_print("已到计划结束窗口，本局对战已完结，实盘评测停止。")
            quitting_flag = True
            shutdown_event.set()
            sys.exit(0)
        try:
            FSM_state = FSM_dispatch(FSM_state)
        except UserYieldInterrupt:
            _sleep_interruptible(0.25)
            continue
        except ActionCancelled:
            sys.exit(0)





if __name__ == "__main__":
    register_global_hotkey("ctrl+q", system_exit)

    init()
