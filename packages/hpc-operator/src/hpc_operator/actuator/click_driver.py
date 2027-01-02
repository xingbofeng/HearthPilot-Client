import sys
if sys.platform == "win32":
    import win32gui
    import win32api
    import win32con
    import pywintypes
else:
    win32gui = win32api = win32con = pywintypes = None
import time
import contextvars
from pynput.mouse import Button, Controller
import random
from contextlib import contextmanager
from hpc_operator.core.adapters.legacy.actions import ActionCancelled, UserYieldInterrupt
from hpc_operator.actuator.user_priority import get_user_priority_controller

_IS_MACOS = sys.platform == "darwin"
_MAC_MOUSE_BACKEND = None


class _UserPriorityMouseProxy:
    """Thin proxy ensuring every synthetic move/click checks for user takeover and stamps cursor."""

    def __init__(self, inner, controller):
        self._inner = inner
        self._ctrl = controller

    @property
    def position(self):
        return self._inner.position

    @position.setter
    def position(self, value):
        self._ctrl.check_mid_action_takeover()
        self._inner.position = value
        try:
            self._ctrl.mark_synthetic_cursor(float(value[0]), float(value[1]))
        except Exception:
            pass

    def press(self, button):
        self._ctrl.check_mid_action_takeover()
        self._inner.press(button)

    def release(self, button):
        self._inner.release(button)

    def release_all(self):
        if hasattr(self._inner, "release_all"):
            self._inner.release_all()
        else:
            try:
                self._inner.release(Button.left)
            except Exception:
                pass


def _default_mouse_controller():
    """Return QuartzMouseBackend on macOS (real LeftMouseDragged) or pynput Controller."""
    global _MAC_MOUSE_BACKEND
    if _IS_MACOS:
        if _MAC_MOUSE_BACKEND is None:
            from hpc_operator.core.adapters.platform.macos import QuartzMouseBackend
            _MAC_MOUSE_BACKEND = QuartzMouseBackend()
        base = _MAC_MOUSE_BACKEND
    else:
        base = Controller()
    up = get_user_priority_controller()
    if up.is_active_and_enabled():
        return _UserPriorityMouseProxy(base, up)
    return base


def _release_mouse_safely(mouse):
    if hasattr(mouse, "release_all"):
        try:
            mouse.release_all()
            return
        except Exception:
            pass
    try:
        mouse.release(Button.left)
    except Exception:
        pass
# import get_screen

from hpc_operator.actuator.constants.constants import *
from hpc_operator.perception.print_info import *
from hpc_operator.viewport.get_screen import *
from hpc_operator.viewport.get_screen import _bitblt_region
from hpc_operator.perception.config import (
    DEFAULT_HUMAN_LIKE, human_like_settings, humanization_config, load_battle_click_points,
)
from hpc_operator.viewport.display_mapping import from_screen as _from_screen
from hpc_operator.viewport.display_mapping import to_screen as _to_screen
from hpc_operator.viewport.display_mapping import display_mapping as _display_mapping
from hpc_operator.core.adapters.input.humanization.runtime import HumanizationRuntime
from hpc_operator.core.adapters.input.humanization.targeting import (
    END_TURN_BOX,
    END_TURN_RETRY_BOXES,
    HAND_CARD_X as _TARGETING_HAND_CARD_X,
    HERO_POWER_BOX,
    MIDDLE_PLAY_BOX,
    MY_DECK_BOX,
    MY_HERO_BOX,
    NEUTRAL_REST_BOXES,
    OPPO_HERO_BOX,
    Rect,
    hand_card_box,
    my_minion_box,
    oppo_minion_box,
    sample_point_in_box,
)


#测试不同分辨率的点击效果，因为屏幕截取未支持不同分辨率，失败了
#炉石传说坐标
# hwnd_left,hwnd_top, hwnd_right, hwnd_bottom = 0,0,0,0
# hwnd_width  = 0
# hwnd_height = 0

#获取炉石传说的分辨率
#得到不同分辨率下的点击位置
# def hs_size():
#     hwnd = get_HS_hwnd()
#     global hwnd_left 
#     global hwnd_top 
#     global hwnd_right 
#     global hwnd_bottom 
#     hwnd_left,hwnd_top,hwnd_right,hwnd_bottom = win32gui.GetWindowRect(hwnd)
#     # print(left)
#     # print(top)
#     # print(right)
#     # print(bottom)
#     global hwnd_width 
#     global hwnd_height
#     hwnd_width = hwnd_right - hwnd_left -16
#     hwnd_height = hwnd_bottom - hwnd_top -39
#     print(hwnd_width)
#     print(hwnd_height)
#     # 1440 900 = 1456 939
#     # 16 39
#     # 1400 1050 = 1416 1089 
#     # 16 39

# def position_x(x):
#     global hwnd_width 
#     global hwnd_left 
#     if hwnd_width == 0:
#      return x
#     return x * (hwnd_width / 1920) + 16 + hwnd_left 

# def position_y(y):
#     global hwnd_height
#     global hwnd_top 
#     if hwnd_height == 0:
#      return y
#     return y * (hwnd_height / 1920) + 39 + hwnd_top 



_CANCEL_EVENT = contextvars.ContextVar("hearthstone_cancel_event", default=None)


@contextmanager
def action_cancellation(stop_event=None):
    """Make click delays and click boundaries cooperative with Ctrl+Q."""
    token = _CANCEL_EVENT.set(stop_event)
    try:
        yield
    finally:
        _CANCEL_EVENT.reset(token)


def _raise_if_cancelled():
    event = _CANCEL_EVENT.get()
    if event is not None and event.is_set():
        raise ActionCancelled("stopped")
    get_user_priority_controller().check_mid_action_takeover()


def _wait_delay(seconds):
    _raise_if_cancelled()
    seconds = max(0.0, float(seconds))
    event = _CANCEL_EVENT.get()
    if event is not None:
        if event.wait(seconds):
            raise ActionCancelled("stopped")
    elif seconds > 0:
        time.sleep(seconds)
    _raise_if_cancelled()


def rand_sleep(interval):
    base_time = interval * 0.75
    rand_time = interval * 0.5 * random.random()  # avg = 0.25 * interval
    _wait_delay(base_time + rand_time)


# 鼠标复位点（只移动、不点击的待命位）：屏幕左上角空白处。
# 历史：最初 (480, 540) 每局结束后会停在牌组选择界面第二行第一个卡组上，
# 复位后偶发误选中该卡组；用户最终指定 (70, 60) 作为待命点。
MOUSE_RESET_POS = (150, 60)

# 右侧辅助点候选：激活后台炉石、取消右键都用它。
# 历史 bug：这两个点原来写死 (1800,500)/(1700,400)，而右上角日志浮窗
# （292×628，屏幕矩形约 x1616..1908 / y12..640）正好把它们盖住 —— 浮窗不穿透
# 鼠标，点击被浮窗吃掉，炉石没被激活，紧接着真正要点的那个左键又被 Unity 当
# 作“激活窗口”吞掉，动作静默失败。同时 16:10 高度适配下 x=1800 贴近屏幕右缘，
# 改成 (1700, 500) 优先，并用 WindowFromPoint 校验。
SIDE_POINT_CANDIDATES = ((1700, 500), (1700, 400), (1700, 760), (1500, 520),
                         (1200, 800))


def side_point(hearthstone_hwnd=0, preferred=None,
               candidates=SIDE_POINT_CANDIDATES, mapping=None):
    """挑一个真正落在炉石窗口上的辅助点（客户区相对坐标，避开置顶日志浮窗）。

    * 按「首选点 → 候选列表」顺序，换算到屏幕坐标后用 point_targets_hearthstone
      （WindowFromPoint）验证该位置最上层窗口属于炉石；
    * 返回值始终是**客户区相对坐标**（基准 1920×1080），供 left_click/right_click
      使用；click_button 等屏幕坐标入口需再经 `_to_screen` 换算；
    * 全部不命中（炉石最小化/被完全遮挡）或拿不到 hwnd 时返回首选点作为诊断值；
      click_button 会在真正发送鼠标事件前再次校验，校验失败时不点击。
    """
    ordered = []
    if preferred is not None:
        ordered.append(tuple(preferred))
    for point in candidates:
        point = tuple(point)
        if point not in ordered:
            ordered.append(point)
    if not ordered:
        return (0, 0)
    if not hearthstone_hwnd:
        return ordered[0]
    active_map = mapping if mapping is not None else _display_mapping()
    for point in ordered:
        try:
            sx, sy = _to_screen(point[0], point[1], active_map)
            if point_targets_hearthstone(sx, sy, hearthstone_hwnd):
                return point
        except Exception:
            break
    return ordered[0]

# ---------------------------------------------------------------- 活人感（可选）
# 只在【对局中识别盒子意见并执行完之后】生效：由 RecommendationFlow 在动作执行
# 成功后经 FSM_action._human_like_post_action_pause() 调用本函数，用 0.5~3s 的
# 随机“思考”延时代替固定延时，期间把手牌区当普通人类一样随手悬停（每处约 1s），
# 最后仍复位到 MOUSE_RESET_POS。**换牌不接**（MulliganFlow 没有这个挂点）。
# 攻击类动作不经过这里（出手后还看手牌最像脚本，而且攻击常常连着来）：
# FSM 层会直接返回 False，让流程走正常的固定「操作后延时」去读下一条推荐。
# 匹配对手、选卡组、错误弹窗取消这类非推荐动作也不会触发。
# 开关与参数在 Web 控制台的「活人感」卡片里设置（ui_config.json 的 human_like 段）。
HAND_HOVER_Y = 1000          # 手牌卡面所在高度（与 choose_card 用的 y 一致）
HAND_HOVER_SIZES = (3, 8)    # 手牌张数未知，按常见张数取卡位


_HUMAN_RUNTIME: HumanizationRuntime | None = None
_ACTIVE_TURN_CONTEXT = None
_IN_BATTLE = False


def set_in_battle(active: bool) -> None:
    """Mark whether automation is currently inside an active match (Battling)."""
    global _IN_BATTLE
    _IN_BATTLE = bool(active)


def attach_humanization_runtime(runtime: HumanizationRuntime) -> None:
    """Attach the active HumanizationRuntime owned by the session/FSM."""
    global _HUMAN_RUNTIME
    _HUMAN_RUNTIME = runtime


def set_active_turn_context(ctx) -> None:
    """Attach current TurnContext for situation-aware post-action pacing."""
    global _ACTIVE_TURN_CONTEXT
    _ACTIVE_TURN_CONTEXT = ctx


def _is_hearthstone_foreground() -> bool:
    """True only when Hearthstone exists and is the active foreground window."""
    try:
        hwnd = get_HS_hwnd()
        if not hwnd:
            return False
        if _IS_MACOS:
            return is_allowed_hearthstone_foreground(hwnd)
        return bool(win32gui.GetForegroundWindow() == hwnd)
    except Exception:
        return False


def _point_safe_for_hearthstone(sx: int, sy: int) -> bool:
    """True only when screen coordinate (sx, sy) hits the Hearthstone window."""
    try:
        hwnd = get_HS_hwnd()
        return bool(hwnd and point_targets_hearthstone(int(sx), int(sy), hwnd))
    except Exception:
        return False


def get_humanization_runtime() -> tuple[HumanizationRuntime, object]:
    """Return the shared HumanizationRuntime and its latest validated config."""
    global _HUMAN_RUNTIME
    cfg = humanization_config()
    if _HUMAN_RUNTIME is None:
        _HUMAN_RUNTIME = HumanizationRuntime(cfg)
    else:
        _HUMAN_RUNTIME.configure(cfg)
    return _HUMAN_RUNTIME, cfg


def _get_humanization_runtime() -> tuple[HumanizationRuntime, object]:
    return get_humanization_runtime()


def _humanization_cfg():
    try:
        _, cfg = _get_humanization_runtime()
        return cfg
    except Exception:
        return None


def _resolve_mouse_button(button):
    if isinstance(button, str):
        key = button.strip().lower()
        if key == "left":
            return Button.left
        if key == "right":
            return Button.right
        if key == "middle":
            return Button.middle
    return button


def _sync_runtime_cursor_screen(sx: float, sy: float, mapping=None) -> None:
    if _HUMAN_RUNTIME is None:
        return
    try:
        active_map = mapping if mapping is not None else _display_mapping()
        cx, cy = _from_screen(sx, sy, active_map)
        _HUMAN_RUNTIME.record_cursor_pos((float(cx), float(cy)))
    except Exception:
        pass


def _build_humanized_mouse(
    mouse=None,
    mapping=None,
    cfg=None,
    *,
    client_space=True,
    require_foreground=False,
    require_hearthstone_point=True,
):
    rt, _ = _get_humanization_runtime()
    if cfg is not None:
        rt.configure(cfg)
    backend = mouse if mouse is not None else _default_mouse_controller()
    up = get_user_priority_controller()
    if up.is_active_and_enabled() and not isinstance(backend, _UserPriorityMouseProxy):
        backend = _UserPriorityMouseProxy(backend, up)
    transform = None
    inverse_transform = None
    if client_space:
        active_map = mapping if mapping is not None else _display_mapping()
        transform = lambda x, y: _to_screen(x, y, active_map)
        inverse_transform = lambda sx, sy: _from_screen(sx, sy, active_map)
    return rt.create_mouse(
        backend,
        sleep_fn=_wait_delay,
        cancel_check=_raise_if_cancelled,
        coord_transform=transform,
        inverse_coord_transform=inverse_transform,
        point_guard=(_point_safe_for_hearthstone if require_hearthstone_point else None),
        move_guard=(_is_hearthstone_foreground if require_foreground else None),
        button_resolver=_resolve_mouse_button,
        track_cursor=bool(client_space),
    )


def sample_end_turn_delay() -> float:
    """Return humanized end-turn confirmation delay (0.0 if humanization is off)."""
    rt, cfg = _get_humanization_runtime()
    if not cfg.enabled:
        return 0.0
    return rt.sample_end_turn_delay()


def center_mouse(mouse=None):
    """Move the pointer to the neutral reset point without clicking.

    MOUSE_RESET_POS 是客户区相对坐标（基准 1920×1080），这里换算成屏幕坐标；
    炉石没开、拿不到客户区映射时原样使用（与改造前一致）。
    """
    if get_user_priority_controller().is_active_and_enabled():
        return
    if mouse is None:
        mouse = _default_mouse_controller()
    active_map = _display_mapping()
    pt = _to_screen(MOUSE_RESET_POS[0], MOUSE_RESET_POS[1], active_map)
    mouse.position = pt
    _sync_runtime_cursor_screen(pt[0], pt[1], active_map)


def smooth_center_mouse(mouse=None):
    """Smoothly move pointer to the neutral reset point when humanization is enabled."""
    if get_user_priority_controller().is_active_and_enabled():
        return
    cfg = _humanization_cfg()
    if cfg is not None and cfg.enabled:
        hm = _build_humanized_mouse(mouse=mouse, cfg=cfg, client_space=True)
        hm.move_to(MOUSE_RESET_POS)
        return
    center_mouse(mouse)


def _random_hand_hover_point(last=None):
    """在“看起来像手牌卡面”的位置里随机取一点（对齐 HAND_CARD_X 的卡位）。

    只移动不点击，所以即使落点处没有牌也无害；尽量避开刚停过的那个点。
    """
    for _ in range(8):
        size = random.randint(*HAND_HOVER_SIZES)
        point = (random.choice(HAND_CARD_X[size]), HAND_HOVER_Y)
        if point != last:
            return point
    return (960, HAND_HOVER_Y)


def human_like_pause(
    mouse=None,
    settings=None,
    stop_event=None,
    tick=None,
    allow_hand_hover: bool | None = None,
):
    """活人感延时：0.5~3s 随机等待，期间鼠标在手牌区随机悬停。

    每处悬停时长同样随机（默认 0.2~1s，见 config.DEFAULT_HUMAN_LIKE）。
    全程只移动、绝不点击；结束前复位到 MOUSE_RESET_POS。返回本次总延时（秒）。

    tick：可选的“扫描心跳”回调，每段悬停结束后调一次（R18H：我方回合里不能
    长时间不读屏，否则浮窗 OCR 框会空掉）。回调异常一律吞掉，绝不影响延时。
    """
    if get_user_priority_controller().is_active_and_enabled():
        # 用户优先模式下不做无意义的悬停挪鼠，仅保留极短的动画缓冲。
        if stop_event is not None:
            stop_event.wait(0.18)
        else:
            time.sleep(0.18)
        return 0.18
    if settings is None:
        h_cfg = _humanization_cfg()
        if h_cfg is not None and h_cfg.enabled:
            if stop_event is not None and stop_event.is_set():
                return 0.0
            rt, _ = _get_humanization_runtime()
            ctx = _ACTIVE_TURN_CONTEXT
            total = rt.sample_action_delay(ctx)
            effective_hand_hover = (
                h_cfg.idle.hand_hover_enabled
                if allow_hand_hover is None
                else bool(allow_hand_hover and h_cfg.idle.hand_hover_enabled)
            )
            if allow_hand_hover is False:
                total = min(total, 0.35)
            sys_print(f"[SYS] 交互节拍 延时 {total:.1f}s 后（步间缓冲与盘面采样）")
            hm = _build_humanized_mouse(
                mouse=mouse, cfg=h_cfg, client_space=True, require_foreground=True,
            )

            def _sleep_chunk(sec: float) -> None:
                if stop_event is not None:
                    if stop_event.wait(max(0.0, sec)):
                        return
                else:
                    time.sleep(max(0.0, sec))

            idle_mgr = rt.create_idle_manager(hm, sleep_fn=_sleep_chunk)
            hand_size = max(1, getattr(ctx, "hand_size", 5) or 5)
            oppo_board = int(getattr(ctx, "oppo_board_size", 0) or 0)
            my_board = int(getattr(ctx, "my_board_size", 0) or 0)
            idle_mgr.perform_thinking_window(
                total,
                hand_size=hand_size,
                oppo_board_count=oppo_board,
                my_board_count=my_board,
                allow_hand_hover=effective_hand_hover,
                interrupt_check=(stop_event.is_set if stop_event is not None else None),
                tick=tick,
            )
            if stop_event is not None and stop_event.is_set():
                return total
            if rt.should_reset_to_corner():
                smooth_center_mouse(mouse)
            else:
                idle_mgr.natural_rest()
            sys_print("[SYS] 延时结束")
            return total

    cfg = settings or human_like_settings()
    if mouse is None:
        mouse = _default_mouse_controller()
    if stop_event is not None and stop_event.is_set():
        return 0.0
    total = random.uniform(cfg["post_delay_min"], cfg["post_delay_max"])
    # 这句同时驱动浮窗底部的延时进度条（log_overlay 解析“延时 X s 后”取总时长），
    # 措辞保持“延时 X.Xs 后”，剩下的文字会作为进度条下方的说明显示。
    sys_print(f"[SYS] 交互节拍 延时 {total:.1f}s 后（等待动画结算）")
    deadline = time.monotonic() + total
    last = None
    mapping = _display_mapping()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        point = _random_hand_hover_point(last)
        # 悬停点同样是客户区相对坐标，落到屏幕上要先换算。
        point = _to_screen(point[0], point[1], mapping)
        mouse.position = point
        last = point
        hover = random.uniform(cfg["hover_min"], cfg["hover_max"])
        if stop_event is not None:
            if stop_event.wait(min(hover, remaining)):
                break
        else:
            time.sleep(min(hover, remaining))
        if tick is not None:
            try:
                tick()
            except Exception:
                pass
        if stop_event is not None and stop_event.is_set():
            break
    if stop_event is not None and stop_event.is_set():
        return total
    center_mouse(mouse)
    # 与固定延时一致的收尾标记：让浮窗进度条立刻清空、显示“延时：无”。
    sys_print("[SYS] 延时结束")
    return total


OPPO_MINION_HOVER_Y = 400        # 对手随从卡面中心高度（与 choose_opponent_minion 一致）
OPPO_MINION_HOVER_JITTER = 25    # 落点随机偏移，避免每次都停在同一个像素上


def opponent_minion_hover_point(oppo_index, oppo_num, jitter=True):
    """对手第 oppo_index 个随从卡面上的一点（坐标口径同 choose_opponent_minion）。

    只用于「活人感」移动鼠标、绝不点击，所以落点略有偏差也无害；
    oppo_index/oppo_num 与 choose_opponent_minion 完全一致（按 zone_pos 排序后的序号）。
    """
    x = 960 - (oppo_num - 1) * 70 + oppo_index * 140
    y = OPPO_MINION_HOVER_Y
    if jitter:
        x += random.randint(-OPPO_MINION_HOVER_JITTER, OPPO_MINION_HOVER_JITTER)
        y += random.randint(-OPPO_MINION_HOVER_JITTER, OPPO_MINION_HOVER_JITTER)
    return (x, y)


def hover_opponent_minion(oppo_index, oppo_num, mouse=None, settings=None,
                          duration=None):
    """活人感：把鼠标移到对手新出现的随从上，随机悬停 0.2~1.5s（只移动、不点击）。

    悬停时长取自 ui_config.json 的 human_like.minion_hover_min/max；结束后按配置决定
    是否复位到左上角。日志措辞与其他延时一致：≥1s 的行只驱动浮窗底部进度条，
    <1s 的行留在正文日志里（见 log_overlay._update_delay_from_line）。
    返回本次悬停时长（秒）。
    """
    if get_user_priority_controller().is_active_and_enabled():
        return 0.0
    if settings is None:
        h_cfg = _humanization_cfg()
        if h_cfg is not None and h_cfg.enabled:
            if not _is_hearthstone_foreground():
                return 0.0
            rt, _ = _get_humanization_runtime()
            if duration is None:
                m_hi = max(h_cfg.idle.minion_hover_min, h_cfg.idle.minion_hover_max)
                m_lo = min(m_hi, max(h_cfg.idle.minion_hover_min, 0.55))
                duration = rt.rng.uniform(m_lo, m_hi)
            hm = _build_humanized_mouse(
                mouse=mouse, cfg=h_cfg, client_space=True, require_foreground=True,
            )
            hm.move_to(oppo_minion_box(oppo_index, oppo_num))
            sys_print(f"[SYS] 交互节拍 延时 {duration:.1f}s 后（对手新随从观察窗口）")
            time.sleep(max(0.0, duration))
            if rt.should_reset_to_corner():
                smooth_center_mouse(mouse)
            else:
                hm.move_to(rt.rng.choice(NEUTRAL_REST_BOXES))
            sys_print("[SYS] 延时结束")
            return duration

    cfg = settings or human_like_settings()
    if mouse is None:
        mouse = _default_mouse_controller()
    if duration is None:
        duration = random.uniform(
            float(cfg.get("minion_hover_min", DEFAULT_HUMAN_LIKE["minion_hover_min"])),
            float(cfg.get("minion_hover_max", DEFAULT_HUMAN_LIKE["minion_hover_max"])))
    mouse.position = _to_screen(*opponent_minion_hover_point(oppo_index, oppo_num),
                                _display_mapping())
    sys_print(f"[SYS] 交互节拍 延时 {duration:.1f}s 后（对手新随从观察窗口）")
    time.sleep(max(0.0, duration))
    center_mouse(mouse)
    sys_print("[SYS] 延时结束")
    return duration


def park_mouse(mouse=None):
    """Finish an action: honor the minimum delay, then park without clicking.

    「活人感」的随机延时/手牌悬停**不在这里**：它只在对局中识别盒子意见并执行后
    由流程层调用（RecommendationFlow 的 post_action_pause；换牌不接），
    否则匹配对手、选卡组、错误弹窗取消这类非推荐动作也会被拖慢。
    """
    time.sleep(0.03 if _IS_MACOS else 0.1)
    center_mouse(mouse)


_ACTION_SESSION_DEPTH = contextvars.ContextVar("hearthstone_action_session_depth", default=0)


def _ensure_macos_canvas_focused() -> None:
    """Focus Hearthstone & its Unity 3D canvas ONCE before a multi-step action begins.

    CRITICAL: Never send a primer `Button.right` click inside low-level `click_button()`
    between Click #1 and Click #2 of a multi-click gesture (e.g. Hero Power `火焰冲击`
    -> target, Old God -> skill -> target), because `Button.right` cancels active
    targeting reticles!
    """
    if not _IS_MACOS:
        return
    hwnd = get_HS_hwnd()
    if not hwnd or is_allowed_hearthstone_foreground(hwnd):
        return
    move_window_foreground(hwnd, "炉石传说")
    _raise_if_cancelled()
    mapping = _display_mapping()
    ax, ay = _to_screen(1700, 500, mapping)
    if point_targets_hearthstone(ax, ay, hwnd):
        mouse = _default_mouse_controller()
        _send_physical_click(mouse, ax, ay, Button.right, humanized=False, mapping=mapping)
        rand_sleep(0.10)
        _raise_if_cancelled()


@contextmanager
def hearthstone_action_session(skip_park: bool = False):
    """Park the pointer after every complete Hearthstone action (skipped when requested or natural rest is on)."""
    depth = _ACTION_SESSION_DEPTH.get()
    token = _ACTION_SESSION_DEPTH.set(depth + 1)
    cancelled = False
    up = get_user_priority_controller()
    try:
        if depth == 0:
            up.begin_action_session()
            if _IS_MACOS:
                _ensure_macos_canvas_focused()
                up.mark_hearthstone_focused()
            elif not _is_hearthstone_foreground():
                try:
                    from hpc_operator.viewport.get_screen import focus_hearthstone_if_present
                    if focus_hearthstone_if_present():
                        up.mark_hearthstone_focused()
                        time.sleep(0.15)
                except Exception:
                    pass
            else:
                up.mark_hearthstone_focused()
        yield
    except ActionCancelled:
        cancelled = True
        raise
    finally:
        _ACTION_SESSION_DEPTH.reset(token)
        if depth == 0:
            up.end_action_session(interrupted=cancelled)
        if depth == 0 and not cancelled and not skip_park:
            if up.is_active_and_enabled():
                return
            if _IN_BATTLE:
                try:
                    rt, cfg = _get_humanization_runtime()
                    if cfg.enabled and not rt.should_reset_to_corner():
                        time.sleep(0.03)
                        return
                except Exception:
                    pass
            park_mouse()


def run_hearthstone_action(action):
    with hearthstone_action_session():
        return action()


def _send_physical_click(mouse, x, y, button, *, humanized=False, mapping=None, cfg=None):
    _raise_if_cancelled()
    if humanized:
        active_map = mapping if mapping is not None else _display_mapping()
        hm = _build_humanized_mouse(
            mouse=mouse,
            mapping=active_map,
            cfg=cfg,
            client_space=True,
            require_hearthstone_point=False,
        )
        cx, cy = _from_screen(x, y, active_map)
        hm.click((float(cx), float(cy)), button=button)
        return
    mouse.position = (x, y)
    _sync_runtime_cursor_screen(x, y)
    hover_sec = (0.035 if button == Button.right else 0.055) if _IS_MACOS else 0.1
    dwell_sec = (0.055 if button == Button.right else 0.095) if _IS_MACOS else 0.1
    rand_sleep(hover_sec)
    _raise_if_cancelled()
    mouse.press(button)
    try:
        rand_sleep(dwell_sec)
    finally:
        # Never leave the physical button held when Ctrl+Q arrives mid-click.
        mouse.release(button)


_BLOCKED_CLICK_WARN_AT: dict[str, float] = {}


def _describe_blocking_window(x: int, y: int) -> str:
    """Best-effort description of the top window intercepting screen coordinate (x, y)."""
    if _IS_MACOS or win32gui is None:
        return ""
    try:
        hit = win32gui.WindowFromPoint((int(x), int(y)))
        if not hit:
            return "无命中窗口"
        root = win32gui.GetAncestor(hit, win32con.GA_ROOT) or hit
        title = (win32gui.GetWindowText(root) or "").strip()
        proc = (get_window_process_name(root) or "").strip()
        if title and proc:
            return f"「{title}」({proc})"
        return f"「{title or proc or f'hwnd={root}'}」"
    except Exception:
        return ""


def _warn_click_blocked(x: int, y: int, reason: str) -> None:
    now = time.monotonic()
    last = _BLOCKED_CLICK_WARN_AT.get(reason, 0.0)
    if now - last < 3.0:
        return
    _BLOCKED_CLICK_WARN_AT[reason] = now
    blocker = _describe_blocking_window(x, y)
    detail = f"，当前命中最上层窗口：{blocker}" if blocker else ""
    warn_print(f"[点击拦截] {reason}，屏幕坐标 ({int(x)}, {int(y)}){detail}")


def click_button(
    x,
    y,
    button,
    require_hearthstone=True,
    *,
    humanized=False,
    mapping=None,
    cfg=None,
):
    """在**屏幕坐标** (x, y) 上按下/松开按钮。

    这是"屏幕坐标出口"：调用方传进来的必须已经是屏幕坐标。客户区相对坐标
    请走 left_click / right_click（它们负责换算），别在这里再换一次。
    """
    _raise_if_cancelled()
    try:
        x, y = int(x), int(y)
        hearthstone_hwnd = get_HS_hwnd() if require_hearthstone else 0
    except (TypeError, ValueError, OverflowError):
        return False

    if require_hearthstone:
        if not hearthstone_hwnd:
            _warn_click_blocked(x, y, "未找到炉石传说窗口")
            return False
        if _IS_MACOS and not is_allowed_hearthstone_foreground(hearthstone_hwnd):
            if _ACTION_SESSION_DEPTH.get() == 0:
                _ensure_macos_canvas_focused()
            else:
                move_window_foreground(hearthstone_hwnd, "炉石传说")
                _raise_if_cancelled()
        if not point_targets_hearthstone(x, y, hearthstone_hwnd):
            _warn_click_blocked(x, y, "目标位置被其他窗口遮挡或不在炉石窗口内")
            return False

    mouse = _default_mouse_controller()
    rand_sleep(0.015 if _IS_MACOS else 0.1)
    _raise_if_cancelled()
    if (require_hearthstone
            and not _IS_MACOS
            and win32gui is not None
            and win32gui.GetForegroundWindow() != hearthstone_hwnd):
        # The first physical click on a background Unity window can be
        # consumed solely to activate it. Activate via the same harmless
        # right-side point used by cancel_click, then send the real action.
        # 该点必须真的落在炉石上：右上角日志浮窗会盖住固定坐标（见 side_point）。
        active_map = mapping if mapping is not None else _display_mapping()
        activate_cx, activate_cy = side_point(
            hearthstone_hwnd, preferred=(1700, 500), mapping=active_map,
        )
        activate_x, activate_y = _to_screen(activate_cx, activate_cy, active_map)
        if not point_targets_hearthstone(
                activate_x, activate_y, hearthstone_hwnd):
            _warn_click_blocked(activate_x, activate_y, "激活炉石辅助点被其他窗口遮挡")
            return False
        _send_physical_click(
            mouse,
            activate_x,
            activate_y,
            Button.right,
            humanized=humanized,
            mapping=mapping,
            cfg=cfg,
        )
        rand_sleep(0.25)
        _raise_if_cancelled()
    _send_physical_click(
        mouse, x, y, button, humanized=humanized, mapping=mapping, cfg=cfg,
    )
    return True


def left_click(x, y, require_hearthstone=True, mapping=None):
    """点客户区相对坐标 (x, y)（基准 1920×1080）。

    抖动在**客户区相对坐标**里做：±2px 的拟人幅度不随窗口缩放变化。
    换算集中在 click_button（屏幕坐标出口），所以 click_button 的调用方
    传的必须是屏幕坐标。mapping 供测试注入，默认取实时客户区映射。
    """
    x += random.randint(-2, 3)
    y += random.randint(-2, 3)
    x, y = _to_screen(x, y, mapping if mapping is not None else _display_mapping())
    return click_button(x, y, Button.left, require_hearthstone)


def right_click(x, y, require_hearthstone=True, mapping=None):
    x, y = _to_screen(x, y, mapping if mapping is not None else _display_mapping())
    return click_button(x, y, Button.right, require_hearthstone)


def _left_click_box(box: Rect, require_hearthstone=True, mapping=None):
    rt, cfg = get_humanization_runtime()
    active_map = mapping if mapping is not None else _display_mapping()
    if cfg.enabled:
        px, py = sample_point_in_box(box, rt.rng, cfg.click)
        sx, sy = _to_screen(px, py, active_map)
        return click_button(
            sx,
            sy,
            Button.left,
            require_hearthstone,
            humanized=True,
            mapping=active_map,
            cfg=cfg,
        )
    cx, cy = box.center
    return left_click(cx, cy, require_hearthstone=require_hearthstone, mapping=active_map)


def _click_battle_box(box: Rect, fallback_xy: tuple[int, int] | None = None):
    cfg = _humanization_cfg()
    if cfg is not None and cfg.enabled:
        return bool(_left_click_box(box))
    rand_sleep(OPERATE_INTERVAL)
    if fallback_xy is None:
        cx, cy = box.center
        fallback_xy = (int(cx), int(cy))
    return bool(left_click(*fallback_xy))


def choose_my_board_entity(entity_index, entity_num):
    x = 960 - (entity_num - 1) * 70 + entity_index * 140
    _click_battle_box(my_minion_box(entity_index, entity_num), (x, 600))


def choose_my_minion(mine_index, mine_num):
    choose_my_board_entity(mine_index, mine_num)


def choose_my_hero():
    _click_battle_box(MY_HERO_BOX, (960, 850))


def choose_opponent_minion(oppo_index, oppo_num):
    x = 960 - (oppo_num - 1) * 70 + oppo_index * 140
    _click_battle_box(oppo_minion_box(oppo_index, oppo_num), (x, 400))


def choose_oppo_hero():
    _click_battle_box(OPPO_HERO_BOX, (960, 200))


def _humanized_safe_cancel_right_click() -> bool:
    """In-battle humanized right-click: click in place when safe instead of snapping to (1700, 400)."""
    if not _IN_BATTLE:
        return False
    cfg = _humanization_cfg()
    if cfg is None or not cfg.enabled or not _is_hearthstone_foreground():
        return False
    hm = _build_humanized_mouse(
        cfg=cfg,
        client_space=True,
        require_foreground=True,
        require_hearthstone_point=True,
    )
    cur = hm._current_client_pos()
    # Keep right boundary strictly left of End Turn (x>=1500) and Deck (x>=1595)
    # so cancel_click() after Prepare/Trade or End-Turn retry always glides off
    # the deck/button onto a neutral board rest box before right-clicking.
    safe_interior = Rect(240, 80, 1490, 1050)
    my_hero_danger = Rect(
        MY_HERO_BOX.left - 30.0,
        MY_HERO_BOX.top - 30.0,
        MY_HERO_BOX.right + 30.0,
        MY_HERO_BOX.bottom + 30.0,
    )
    oppo_hero_danger = Rect(
        OPPO_HERO_BOX.left - 30.0,
        OPPO_HERO_BOX.top - 30.0,
        OPPO_HERO_BOX.right + 30.0,
        OPPO_HERO_BOX.bottom + 30.0,
    )
    if (
        safe_interior.contains(cur[0], cur[1])
        and not my_hero_danger.contains(cur[0], cur[1])
        and not oppo_hero_danger.contains(cur[0], cur[1])
    ):
        return hm.click_in_place(button=Button.right, fast=True) is not None

    nearest = min(
        NEUTRAL_REST_BOXES,
        key=lambda box: (box.center[0] - cur[0]) ** 2 + (box.center[1] - cur[1]) ** 2,
    )
    return hm.click(nearest, button=Button.right, fast=True) is not None


def cancel_click():
    if _humanized_safe_cancel_right_click():
        return
    rand_sleep(TINY_OPERATE_INTERVAL)
    right_click(*side_point(get_HS_hwnd(), preferred=(1700, 400)))


def test_click():
    rand_sleep(TINY_OPERATE_INTERVAL)
    left_click(*side_point(get_HS_hwnd(), preferred=(1700, 400)))


HAND_CARD_X = [list(row) for row in _TARGETING_HAND_CARD_X]


def choose_card(card_index, card_num):
    assert 0 <= card_index < card_num < len(HAND_CARD_X)
    _click_battle_box(
        hand_card_box(card_index, card_num),
        (HAND_CARD_X[card_num][card_index], 1000),
    )


DISCOVER_CARD_X = {
    1: (960,),
    # Two-option Choose One / Discover layouts in 1920x1080 sit wider apart (~685 / ~1235)
    # with an empty cancel gap around 805..1115; older (760, 1160) could clip the inner gap.
    2: (685, 1235),
    3: (560, 960, 1360),
    # Four-option menus (e.g. BG31_BOB and CATA_190h), at 1920x1080.
    4: (400, 775, 1150, 1525),
}

# 古神「选择一个技能」面板（点场上随从后弹出的模态面板，标题「选择一个技能」）。
# 1920×1080 客户区实测（2026-10-27 截图，逐像素量牌心）：四张技能牌等距横排，
# 牌心 x ≈ 480 / 790 / 1100 / 1410（间距 310，牌宽≈290），落点取牌面美术区
# y=450（四个点都落在牌面内）。和上面 DISCOVER_CARD_X[4] 不是一套布局。
SKILL_CARD_POINTS = {
    4: ((480, 450), (790, 450), (1100, 450), (1410, 450)),
}


def choose_skill_card(choice_index, choice_count):
    """点「选择一个技能」面板里的第 N 张技能牌（0 基）。

    只认实测记录过的布局；选项数没记录过就断言失败（上层据此拒绝重试），
    绝不按别的面板布局去猜位置。
    """
    points = SKILL_CARD_POINTS.get(choice_count)
    assert points is not None, f"未记录 {choice_count} 选项的技能面板布局"
    assert 0 <= choice_index < len(points)
    x, y = points[choice_index]
    _click_battle_box(Rect(x - 55, y - 65, x + 55, y + 65), (x, y))


# 「选择一项替换 / 拼装」面板：左右两张牌各有上下两个绿色可选框，
# 客户区 1920×1080 实测中心如下。顺序与盒子原有 1~4 号位一致：
# 左上=1、左下=2、右上=3、右下=4。
ASSEMBLE_CARD_POINTS = (
    (514, 481),   # 左一
    (514, 595),   # 左二
    (1329, 481),  # 右一
    (1329, 595),  # 右二
)
# 选中绿色选项后，底部「拼装」会亮成黄色；必须再点它才会提交。
ASSEMBLE_CONFIRM_POINT = (932, 800)


def choose_assemble_card(choice_index):
    """点拼装选项并确认：绿色选项 → 黄色「拼装」按钮。"""
    assert 0 <= choice_index < len(ASSEMBLE_CARD_POINTS)
    x, y = ASSEMBLE_CARD_POINTS[choice_index]
    _click_battle_box(Rect(x - 45, y - 22, x + 45, y + 22), (x, y))
    cfg = _humanization_cfg()
    if cfg is not None and cfg.enabled:
        rand_sleep(0.18)
        cx, cy = ASSEMBLE_CONFIRM_POINT
        _left_click_box(Rect(cx - 45, cy - 20, cx + 45, cy + 20))
        return
    rand_sleep(OPERATE_INTERVAL)
    left_click(*ASSEMBLE_CONFIRM_POINT)


def choose_discover_card(choice_index, choice_count):
    """Click a centered 1920x1080 discover choice for its layout size."""
    assert choice_count in DISCOVER_CARD_X
    positions = DISCOVER_CARD_X[choice_count]
    assert 0 <= choice_index < len(positions)
    y = 540 if choice_count == 1 else 500
    cx = positions[choice_index]
    half_w = 45 if choice_count == 2 else 55
    _click_battle_box(Rect(cx - half_w, y - 65, cx + half_w, y + 65), (cx, y))


STARTING_CARD_X = {
    3: [600, 960, 1320],
    5: [600, 850, 1100, 1350],
}


def replace_starting_card(card_index, hand_card_num):
    assert hand_card_num in STARTING_CARD_X
    assert card_index < len(STARTING_CARD_X[hand_card_num])

    rand_sleep(OPERATE_INTERVAL)
    left_click(STARTING_CARD_X[hand_card_num][card_index], 500)


def click_middle():
    _click_battle_box(MIDDLE_PLAY_BOX, (960, 500))


def click_setting():
    rand_sleep(OPERATE_INTERVAL)
    if _IS_MACOS:
        from hpc_operator.core.adapters.platform import macos as mac_plat

        win = mac_plat.find_hearthstone_window()
        if win is not None:
            # Unity pins the gear icon to the bottom-right corner of the real window
            # (not the 16:9 logical x=1895, which falls off-screen on 16:10/4:3).
            gx = int(round(win.left + win.width - 28.0))
            gy = int(round(win.top + win.height - 24.0))
            mapping = _display_mapping()
            if mapping is not None:
                cx, cy = mapping.from_screen(gx, gy)
                left_click(cx, cy)
                return
    left_click(1895, 1060)


def click_concede():
    """点击游戏菜单中央的红色“认输”按钮（1920x1080 实测坐标）。"""
    rand_sleep(OPERATE_INTERVAL)
    left_click(960, 380)


def _macos_drag_client_points(start_client: tuple[int, int], end_client: tuple[int, int]) -> bool:
    """Native macOS Unity drag between two 1920x1080 client-space points."""
    hwnd = get_HS_hwnd()
    if not hwnd:
        return False
    mapping = _display_mapping()
    mouse = _default_mouse_controller()
    if not is_allowed_hearthstone_foreground(hwnd):
        if _ACTION_SESSION_DEPTH.get() == 0:
            _ensure_macos_canvas_focused()
        else:
            move_window_foreground(hwnd, "炉石传说")
            _raise_if_cancelled()
    start_pt = _to_screen(
        start_client[0] + random.randint(-2, 2),
        start_client[1] + random.randint(-2, 2),
        mapping,
    )
    end_pt = _to_screen(
        end_client[0] + random.randint(-3, 3),
        end_client[1] + random.randint(-3, 3),
        mapping,
    )
    if not point_targets_hearthstone(start_pt[0], start_pt[1], hwnd):
        return False
    _smooth_drag_screen(mouse, start_pt, end_pt, steps=10, step_delay=0.008, end_hold=0.085)
    return True


def drag_card_to_gap(
    card_index: int,
    card_num: int,
    gap_index: int,
    minion_num: int,
    *,
    board_side: str = "friendly",
) -> bool:
    """Drag a hand card (minion / location) directly onto board `gap_index` on macOS Unity."""
    assert 0 <= card_index < card_num < len(HAND_CARD_X)
    gx = 960 - (minion_num - 1) * 70 + 140 * gap_index - 70
    gy = 400 if board_side == "enemy" else 600
    cfg = _humanization_cfg()
    if cfg is not None and cfg.enabled:
        hm = _build_humanized_mouse(cfg=cfg, client_space=True)
        src = hand_card_box(card_index, card_num)
        dst = Rect(gx - 22.0, gy - 22.0, gx + 22.0, gy + 22.0)
        return hm.drag(src, dst, button=Button.left) is not None
    return _macos_drag_client_points((HAND_CARD_X[card_num][card_index], 1020), (gx, gy))


def drag_card_to_target(card_index: int, card_num: int, target_x: float, target_y: float) -> bool:
    """Drag a targeted spell card directly from hand onto `(target_x, target_y)` on macOS Unity."""
    assert 0 <= card_index < card_num < len(HAND_CARD_X)
    cfg = _humanization_cfg()
    if cfg is not None and cfg.enabled:
        hm = _build_humanized_mouse(cfg=cfg, client_space=True)
        src = hand_card_box(card_index, card_num)
        dst = Rect(target_x - 24.0, target_y - 24.0, target_x + 24.0, target_y + 24.0)
        return hm.drag(src, dst, button=Button.left) is not None
    return _macos_drag_client_points(
        (HAND_CARD_X[card_num][card_index], 1020),
        (int(round(target_x)), int(round(target_y))),
    )


def choose_and_use_spell(card_index, card_num):
    if _IS_MACOS:
        assert 0 <= card_index < card_num < len(HAND_CARD_X)
        cfg = _humanization_cfg()
        if cfg is not None and cfg.enabled:
            hm = _build_humanized_mouse(cfg=cfg, client_space=True)
            if hm.drag(hand_card_box(card_index, card_num), MIDDLE_PLAY_BOX, button=Button.left) is not None:
                return
        if _macos_drag_client_points((HAND_CARD_X[card_num][card_index], 1020), (960, 470)):
            return
    choose_card(card_index, card_num)
    click_middle()


def _smooth_drag_screen(mouse, start_pt, end_pt, *, steps=10, step_delay=0.008, end_hold=0.085):
    """Emit intermediate pointer moves while LMB is held (required by macOS Unity)."""
    sx, sy = float(start_pt[0]), float(start_pt[1])
    ex, ey = float(end_pt[0]), float(end_pt[1])
    mouse.position = (int(round(sx)), int(round(sy)))
    rand_sleep(0.065)
    _raise_if_cancelled()
    mouse.press(Button.left)
    try:
        rand_sleep(0.045)
        for i in range(1, max(1, int(steps)) + 1):
            _raise_if_cancelled()
            t = i / float(max(1, int(steps)))
            mouse.position = (int(round(sx + (ex - sx) * t)), int(round(sy + (ey - sy) * t)))
            _wait_delay(step_delay)
        rand_sleep(end_hold)
    finally:
        mouse.release(Button.left)


def drag_card_to_board_entity(card_index, card_num, entity_index, entity_num):
    """Drag a hand card just left of an existing friendly board entity."""
    assert 0 <= card_index < card_num < len(HAND_CARD_X)
    assert 0 <= entity_index < entity_num <= 7

    board_x = 960 - (entity_num - 1) * 70 + entity_index * 140
    cfg = _humanization_cfg()
    if cfg is not None and cfg.enabled:
        hm = _build_humanized_mouse(cfg=cfg, client_space=True)
        src = hand_card_box(card_index, card_num)
        dst = Rect(board_x - 38, 575, board_x - 12, 625)
        hm.drag(src, dst, button=Button.left)
        return

    mouse = _default_mouse_controller()
    mapping = _display_mapping()
    start_pt = _to_screen(HAND_CARD_X[card_num][card_index], 1000, mapping)
    end_pt = _to_screen(board_x - 25, 600, mapping)
    if _IS_MACOS:
        hwnd = get_HS_hwnd()
        if hwnd and not is_allowed_hearthstone_foreground(hwnd):
            move_window_foreground(hwnd, "炉石传说")
        _smooth_drag_screen(mouse, start_pt, end_pt, steps=14, step_delay=0.012, end_hold=0.14)
        return
    mouse.position = start_pt
    rand_sleep(0.1)
    mouse.press(Button.left)
    try:
        mouse.position = end_pt
        rand_sleep(0.1)
    finally:
        mouse.release(Button.left)


# 第[i]个随从左边那个空隙记为第[i]个gap
def put_minion(gap_index, minion_num, *, board_side="friendly"):
    if minion_num >= 7:
        warn_print(f"Try to put a minion but there has already been {minion_num} minions")

    x = 960 - (minion_num - 1) * 70 + 140 * gap_index - 70
    y = 400 if board_side == "enemy" else 600
    _click_battle_box(Rect(x - 24, y - 24, x + 24, y + 24), (x, y))


def match_opponent():
    # 一些奇怪的错误提示
    commit_error_report()
    rand_sleep(OPERATE_INTERVAL)
    left_click(1400, 900)


def enter_battle_mode():
    # 一些奇怪的错误提示
    commit_error_report()
    rand_sleep(OPERATE_INTERVAL)
    left_click(950, 320)


def commit_choose_card():
    # 给最后一张起手牌点击动画留 0.35s 落位缓冲，避免「确认」按钮点击被吞导致换牌重试。
    time.sleep(0.35)
    rand_sleep(OPERATE_INTERVAL)
    left_click(960, 850)


def end_turn(retry_attempt: int = 0):
    attempt = max(0, int(retry_attempt or 0))
    if attempt == 0:
        # 给上一张出牌/抽牌尾帧动画留 0.25s 落位缓冲，压低右侧「结束回合」按钮点击被吞重试率。
        time.sleep(0.25)
        ok = _click_battle_box(END_TURN_BOX, (1560, 500))
    else:
        # 重试时先右键取消可能残留的瞄准/手牌预览，再向按钮左半安全区偏移点击，
        # 避开右侧盒子内嵌记牌器/回合计时覆盖层边缘。第 2 次及以上改走直点路径。
        cancel_click()
        time.sleep(0.08)
        box = END_TURN_RETRY_BOXES[(attempt - 1) % len(END_TURN_RETRY_BOXES)]
        cx, cy = box.center
        if attempt >= 2:
            ok = bool(left_click(int(cx), int(cy)))
        else:
            ok = _click_battle_box(box, (int(cx), int(cy)))
    if ok is False:
        warn_print(f"[点击] 结束回合点击未送达炉石窗口（第 {attempt + 1} 次尝试）")
    return ok


# HSAng 左下「时间线」提示按钮中心（1920x1080 实测，见用户截图）：
#   回溯(撤销) ≈ (350, 805)   维持(保留) ≈ (585, 805)
TIMELINE_UNDO_POS = (350, 805)
TIMELINE_KEEP_POS = (585, 805)

# 时间线的两个选项就是这两张「卡」：盒子的推荐可能只写「选择我方N号位卡牌」，
# 没有回溯/维持文字，所以按 Power.log 里的 cardId 认按钮。
TIMELINE_OPTION_POS = {
    "TIME_000tb": TIMELINE_UNDO_POS,   # 回溯
    "TIME_000ta": TIMELINE_KEEP_POS,   # 维持
}


def choose_timeline(card_id):
    """点时间线按钮（回溯 TIME_000tb / 维持 TIME_000ta）。

    坐标是**客户区相对**的；换算统一交给 left_click → click_button，避免
    这里再手工 GetClientRect/ClientToScreen 换算一次（重复实现会漏掉偏移）。
    """
    if card_id not in TIMELINE_OPTION_POS:
        raise ValueError("Unknown timeline option")
    if not get_HS_hwnd():
        raise ValueError("Hearthstone window unavailable")
    x, y = TIMELINE_OPTION_POS[card_id]
    _click_battle_box(Rect(x - 45, y - 20, x + 45, y + 20), (x, y))


def click_timeline_undo():
    """点 HSAng 左下「回溯」：撤销时间线里上一步操作。"""
    choose_timeline("TIME_000tb")


def click_timeline_keep():
    """点 HSAng 左下「维持」：保留当前操作、关掉时间线提示。"""
    choose_timeline("TIME_000ta")


# 星舰「发射」按钮：展开的组件面板右侧（Cancel 旁边）。参考截图是 1920x1080
# 客户区，按钮中心 ≈ (1070, 920)——属于客户区相对坐标，换算由 left_click 统一
# 处理（含窗口偏移与客户区缩放）。
STARSHIP_LAUNCH_REF_POS = (1070, 920)


def click_launch_starship():
    """点开组件面板里的「发射」按钮。

    找不到炉石窗口时直接报错，不做盲目点击。
    """
    if not get_HS_hwnd():
        raise ValueError("Hearthstone window unavailable")
    x, y = STARSHIP_LAUNCH_REF_POS
    _click_battle_box(Rect(x - 38, y - 18, x + 38, y + 18), (x, y))


def drag_card_to_deck_from_hand(card_index: int, card_num: int) -> bool:
    """Drag a Tradeable / Forge / Prepare hand card in ONE continuous gesture onto the friendly deck."""
    assert 0 <= card_index < card_num < len(HAND_CARD_X)
    hwnd = get_HS_hwnd()
    if not hwnd:
        return False
    if _IS_MACOS and not is_allowed_hearthstone_foreground(hwnd):
        if _ACTION_SESSION_DEPTH.get() == 0:
            _ensure_macos_canvas_focused()
        else:
            move_window_foreground(hwnd, "炉石传说")
            _raise_if_cancelled()
    mapping = _display_mapping()
    mouse = _default_mouse_controller()
    cfg = _humanization_cfg()
    if (
        not _IS_MACOS
        and win32gui is not None
        and win32gui.GetForegroundWindow() != hwnd
    ):
        activate_cx, activate_cy = side_point(
            hwnd, preferred=(1700, 500), mapping=mapping,
        )
        activate_x, activate_y = _to_screen(activate_cx, activate_cy, mapping)
        if not point_targets_hearthstone(activate_x, activate_y, hwnd):
            _warn_click_blocked(activate_x, activate_y, "激活炉石辅助点被其他窗口遮挡")
            return False
        _send_physical_click(
            mouse,
            activate_x,
            activate_y,
            Button.right,
            humanized=bool(cfg is not None and cfg.enabled),
            mapping=mapping,
            cfg=cfg,
        )
        rand_sleep(0.25)
        _raise_if_cancelled()
    if cfg is not None and cfg.enabled:
        hm = _build_humanized_mouse(
            mouse=mouse,
            mapping=mapping,
            cfg=cfg,
            client_space=True,
            require_hearthstone_point=True,
        )
        hold_lo = max(0.85, float(DECK_DROP_HOLD_INTERVAL) * 0.95)
        hold_hi = max(hold_lo + 0.05, float(DECK_DROP_HOLD_INTERVAL) * 1.15)
        return (
            hm.drag(
                hand_card_box(card_index, card_num),
                MY_DECK_BOX,
                button=Button.left,
                hold_range=(hold_lo, hold_hi),
            )
            is not None
        )
    start_pt = _to_screen(
        HAND_CARD_X[card_num][card_index] + random.randint(-2, 2),
        1000 + random.randint(-2, 2),
        mapping,
    )
    end_pt = _to_screen(1635, 640, mapping)
    if not point_targets_hearthstone(start_pt[0], start_pt[1], hwnd):
        _warn_click_blocked(start_pt[0], start_pt[1], "手牌拖拽起点被其他窗口遮挡或不在炉石窗口内")
        return False
    if not point_targets_hearthstone(end_pt[0], end_pt[1], hwnd):
        _warn_click_blocked(end_pt[0], end_pt[1], "牌库拖拽落点被其他窗口遮挡或不在炉石窗口内")
        return False
    _smooth_drag_screen(
        mouse,
        start_pt,
        end_pt,
        steps=16,
        step_delay=0.014,
        end_hold=max(0.85, float(DECK_DROP_HOLD_INTERVAL)),
    )
    return True


def drag_card_to_deck():
    """Drag the selected hand card to the friendly deck.

    到达牌库后必须按够 DECK_DROP_HOLD_INTERVAL 再松手：交易/锻造/预备都靠
    “牌库悬停高亮就绪→松开”触发，松太快会概率性失败(卡牌又弹回手牌)。
    """
    cfg = _humanization_cfg()
    if cfg is not None and cfg.enabled:
        hm = _build_humanized_mouse(cfg=cfg, client_space=True)
        src = hm._current_client_pos()
        hm.drag(
            src,
            MY_DECK_BOX,
            button=Button.left,
            hold_range=(DECK_DROP_HOLD_INTERVAL * 0.95, DECK_DROP_HOLD_INTERVAL * 1.15),
        )
        return

    mouse = _default_mouse_controller()
    end_pt = _to_screen(1635, 640, _display_mapping())
    if _IS_MACOS:
        hwnd = get_HS_hwnd()
        if hwnd and not is_allowed_hearthstone_foreground(hwnd):
            move_window_foreground(hwnd, "炉石传说")
        start_pt = mouse.position
        _smooth_drag_screen(
            mouse, start_pt, end_pt, steps=16, step_delay=0.014,
            end_hold=max(0.80, float(DECK_DROP_HOLD_INTERVAL)),
        )
        return
    mouse.press(Button.left)
    try:
        rand_sleep(0.1)
        # 我方牌库中心点（客户区相对坐标，1920x1080 实测：1635,640）。
        mouse.position = end_pt
        rand_sleep(DECK_DROP_HOLD_INTERVAL)
    finally:
        mouse.release(Button.left)


# 屏幕中间那两个「点掉遮挡」的位置：
#   (1100, 820) —— 一些奇怪的错误提示；
#   (960, 650)  —— 已断线时点这里取消。
# 每局结束推结算界面也复用这两下（用户口径：回合结束点中间这两个点，**不点右边**
# ——右边那些辅助点会被右上角日志浮窗吃掉/会误点到下一屏）。
ERROR_REPORT_POINTS = ((1100, 820), (960, 650))


def commit_error_report():
    for x, y in ERROR_REPORT_POINTS:
        left_click(x, y)


def emoj(target=None):
    emoj_list = [(800, 880), (800, 780), (800, 680), (1150, 680), (1150, 780), (1150, 880)]
    right_click(960, 830)
    rand_sleep(max(0.36, OPERATE_INTERVAL))

    if target is None:
        x, y = emoj_list[random.randint(1, 4)]
    else:
        x, y = emoj_list[int(target)]
    left_click(x, y)
    rand_sleep(OPERATE_INTERVAL)


def send_greeting_emote():
    """开局向对手发送一次「你好」表情（AutoHS emoj(0)：右键我方英雄 -> 左下气泡 (800, 880)）。"""
    cfg = _humanization_cfg()
    if cfg is not None and cfg.enabled:
        _left_or_right_hero = MY_HERO_BOX
        active_map = _display_mapping()
        rt, _ = get_humanization_runtime()
        hx, hy = sample_point_in_box(_left_or_right_hero, rt.rng, cfg.click)
        sx, sy = _to_screen(hx, hy, active_map)
        click_button(sx, sy, Button.right, True, humanized=True, mapping=active_map, cfg=cfg)
        rand_sleep(0.45)
        _left_click_box(Rect(760, 862, 840, 898), mapping=active_map)
        rand_sleep(0.30)
        return
    emoj(0)


def send_well_played_emote():
    """斩杀对手时发送一次「打得不错」表情（AutoHS emoj(1)：右键我方英雄 -> 左中气泡 (800, 780)）。"""
    cfg = _humanization_cfg()
    if cfg is not None and cfg.enabled:
        active_map = _display_mapping()
        rt, _ = get_humanization_runtime()
        hx, hy = sample_point_in_box(MY_HERO_BOX, rt.rng, cfg.click)
        sx, sy = _to_screen(hx, hy, active_map)
        click_button(sx, sy, Button.right, True, humanized=True, mapping=active_map, cfg=cfg)
        rand_sleep(0.38)
        _left_click_box(Rect(760, 762, 840, 798), mapping=active_map)
        rand_sleep(0.15)
        return
    emoj(1)


def hero_power_point(slot="primary"):
    key = "hero_power_secondary" if slot == "secondary" else "hero_power_primary"
    points = load_battle_click_points()
    return tuple(points.get(key, (1150, 850)))


def click_skill(slot="primary"):
    pt = hero_power_point(slot)
    _click_battle_box(Rect(pt[0] - 34, pt[1] - 34, pt[0] + 34, pt[1] + 34), pt)


def use_skill_no_point(slot="primary"):
    click_skill(slot)
    cancel_click()


def use_skill_point_mine(my_index, my_num, slot="primary"):
    click_skill(slot)

    if my_index < 0:
        choose_my_hero()
    else:
        choose_my_minion(my_index, my_num)

    cancel_click()


def _humanized_interact_boxes(
    src_box: Rect,
    dst_box: Rect,
    *,
    hesitation_boxes=None,
    allow_drag: bool = True,
) -> bool:
    """When humanization is enabled, mix drag and click-click; return True if handled."""
    cfg = _humanization_cfg()
    if cfg is None or not cfg.enabled:
        return False
    hwnd = get_HS_hwnd()
    if not hwnd or not _is_hearthstone_foreground():
        return False
    hm = _build_humanized_mouse(
        cfg=cfg, client_space=True, require_foreground=True, require_hearthstone_point=True,
    )
    return bool(
        hm.interact(
            src_box,
            dst_box,
            button=Button.left,
            allow_drag=allow_drag,
            hesitation_targets=hesitation_boxes,
        )
    )


def maybe_spell_pullout_fakeout(
    card_index: int,
    card_num: int,
    target_box: Rect | None = None,
) -> int:
    """Optionally drag a spell out into preview and return it to hand when humanization is enabled."""
    if not _IN_BATTLE:
        return 0
    cfg = _humanization_cfg()
    if cfg is None or not cfg.enabled:
        return 0
    hwnd = get_HS_hwnd()
    if not hwnd or not _is_hearthstone_foreground():
        return 0
    hm = _build_humanized_mouse(
        cfg=cfg, client_space=True, require_foreground=True, require_hearthstone_point=True,
    )
    preview = (
        Rect(720, 560, 1200, 710)
        if target_box is None
        else Rect(
            max(480.0, target_box.left - 40.0),
            max(480.0, min(650.0, target_box.bottom + 80.0)),
            min(1440.0, target_box.right + 40.0),
            min(740.0, max(560.0, target_box.bottom + 180.0)),
        )
    )
    return int(hm.spell_pullout_fakeout(hand_card_box(card_index, card_num), preview))


def drag_play_card_to_middle(
    card_index: int,
    card_num: int,
    *,
    force_click: bool = False,
) -> bool:
    """Mix drag-play to board middle vs click-click when humanization is enabled."""
    assert 0 <= card_index < card_num < len(HAND_CARD_X)
    if _humanized_interact_boxes(
        hand_card_box(card_index, card_num),
        MIDDLE_PLAY_BOX,
        allow_drag=not force_click,
    ):
        return True
    choose_and_use_spell(card_index, card_num)
    return False


def drag_play_card_to_box(
    card_index: int,
    card_num: int,
    target_box: Rect,
    *,
    hesitation_boxes=None,
    force_click: bool = False,
) -> bool:
    """Mix drag-play to a target Rect vs click-click when humanization is enabled."""
    assert 0 <= card_index < card_num < len(HAND_CARD_X)
    return _humanized_interact_boxes(
        hand_card_box(card_index, card_num),
        target_box,
        hesitation_boxes=hesitation_boxes,
        allow_drag=not force_click,
    )


def minion_beat_minion(mine_index, mine_number, oppo_index, oppo_num, *,
                       hesitation_boxes=None, force_click=False):
    if _humanized_interact_boxes(
        my_minion_box(mine_index, mine_number),
        oppo_minion_box(oppo_index, oppo_num),
        hesitation_boxes=hesitation_boxes,
        allow_drag=not force_click,
    ):
        _finish_attack()
        return
    if _IS_MACOS and not force_click:
        sx = 960 - (mine_number - 1) * 70 + mine_index * 140
        tx = 960 - (oppo_num - 1) * 70 + oppo_index * 140
        if _macos_drag_client_points((sx, 600), (tx, 400)):
            _finish_attack()
            return
    _choose_my_attacker(mine_index, mine_number)
    _choose_attack_target(oppo_index, oppo_num)
    _finish_attack()


def minion_beat_hero(mine_index, mine_number, *, force_click=False):
    if _humanized_interact_boxes(
        my_minion_box(mine_index, mine_number), OPPO_HERO_BOX,
        allow_drag=not force_click,
    ):
        _finish_attack()
        return
    if _IS_MACOS and not force_click:
        sx = 960 - (mine_number - 1) * 70 + mine_index * 140
        if _macos_drag_client_points((sx, 600), (960, 200)):
            _finish_attack()
            return
    _choose_my_attacker(mine_index, mine_number)
    _choose_attack_target_hero()
    _finish_attack()


def hero_beat_minion(oppo_index, oppo_num, *, hesitation_boxes=None, force_click=False):
    if _humanized_interact_boxes(
        MY_HERO_BOX,
        oppo_minion_box(oppo_index, oppo_num),
        hesitation_boxes=hesitation_boxes,
        allow_drag=not force_click,
    ):
        _finish_attack()
        return
    if _IS_MACOS and not force_click:
        tx = 960 - (oppo_num - 1) * 70 + oppo_index * 140
        if _macos_drag_client_points((960, 850), (tx, 400)):
            _finish_attack()
            return
    _choose_my_hero_attacker()
    _choose_attack_target(oppo_index, oppo_num)
    _finish_attack()


def hero_beat_hero(*, force_click=False):
    if _humanized_interact_boxes(MY_HERO_BOX, OPPO_HERO_BOX, allow_drag=not force_click):
        _finish_attack()
        return
    if _IS_MACOS and not force_click:
        if _macos_drag_client_points((960, 850), (960, 200)):
            _finish_attack()
            return
    _choose_my_hero_attacker()
    _choose_attack_target_hero()
    _finish_attack()


def _choose_my_attacker(mine_index, mine_number):
    time.sleep(0.05)
    x = 960 - (mine_number - 1) * 70 + mine_index * 140
    left_click(x, 600)


def _choose_my_hero_attacker():
    time.sleep(0.05)
    left_click(960, 850)


def _choose_attack_target(oppo_index, oppo_num):
    time.sleep(0.05)
    x = 960 - (oppo_num - 1) * 70 + oppo_index * 140
    left_click(x, 400)


def _choose_attack_target_hero():
    time.sleep(0.05)
    left_click(960, 200)


def _finish_attack():
    if _humanized_safe_cancel_right_click():
        return
    time.sleep(0.05)
    right_click(*side_point(get_HS_hwnd(), preferred=(1700, 400)))


# 战网「开始游戏」按钮：位置随战网窗口大小/DPI 变化（用户随手一拖窗口，
# 写死的偏移就对不上了），所以优先在窗口左下角扫 Blizzard 蓝播放键，取最大
# 色块的中心；扫不到（按钮还没画好、被别的窗口挡住、或游戏正在运行时的
# 灰色「正在游戏中」态）再退回这套历史偏移（上游项目一直用的值）。
BATTLENET_PLAY_FALLBACK_DX = 180
BATTLENET_PLAY_FALLBACK_DY = 110
# 扫描区：左下角。横向到 45% 宽就够（再往右是主内容/好友列，蓝色元素多，
# 容易扫错）；纵向从 70% 高度起（播放键在底部约 10% 处）。
BATTLENET_PLAY_ZONE_X = 0.45
BATTLENET_PLAY_ZONE_Y = 0.70
# 色块最小面积（px²）：播放键是实心大蓝块，小于这个的多半是图标/链接。
BATTLENET_PLAY_MIN_AREA = 1500


def _find_blue_play_button(left, top, right, bottom, grabber=None):
    """在战网窗口左下角找「开始游戏」蓝键，返回**屏幕坐标**中心。

    找不到返回 None（调用方负责退回历史偏移）。grabber 供测试注入。
    """
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return None
    zone = (left, top + int(height * BATTLENET_PLAY_ZONE_Y),
            left + int(width * BATTLENET_PLAY_ZONE_X), bottom)
    frame = (grabber or _bitblt_region)(zone)
    if frame is None:
        return None
    try:
        import numpy
        import cv2
    except Exception:
        return None
    img = numpy.asarray(frame)[:, :, :3]
    if img.size == 0:
        return None
    blue, green, red = (img[:, :, i].astype(int) for i in range(3))
    mask = ((blue > 140) & (blue - red > 50) & (blue - green > 30))
    mask = mask.astype("uint8")
    if not mask.any():
        return None
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if count <= 1:
        return None
    areas = stats[1:, cv2.CC_STAT_AREA]
    best = int(areas.argmax()) + 1
    if int(stats[best, cv2.CC_STAT_AREA]) < BATTLENET_PLAY_MIN_AREA:
        return None
    cx = int(stats[best, cv2.CC_STAT_LEFT] + stats[best, cv2.CC_STAT_WIDTH] // 2)
    cy = int(stats[best, cv2.CC_STAT_TOP] + stats[best, cv2.CC_STAT_HEIGHT] // 2)
    return (zone[0] + cx, zone[1] + cy)


def battlenet_play_point(left, top, right, bottom, grabber=None):
    """战网「开始游戏」的点击点（屏幕坐标）：优先蓝键中心，扫不到用历史偏移。"""
    try:
        found = _find_blue_play_button(left, top, right, bottom, grabber=grabber)
    except Exception:
        found = None
    if found is not None:
        return found
    return (left + BATTLENET_PLAY_FALLBACK_DX,
            bottom - BATTLENET_PLAY_FALLBACK_DY)


def _point_targets_window(x, y, hwnd):
    """这个屏幕坐标的点击会不会真的落到 hwnd 上。判不了时 fail-closed。"""
    if _IS_MACOS:
        from hpc_operator.core.adapters.platform.macos import point_targets_window
        return point_targets_window(int(x), int(y), int(hwnd or 0))
    try:
        hit = win32gui.WindowFromPoint((int(x), int(y)))
        if not hit:
            return False
        return win32gui.GetAncestor(hit, win32con.GA_ROOT) == int(hwnd)
    except Exception:
        return False


def enter_HS():
    rand_sleep(1)

    if test_hs_available():
        move_window_foreground(get_HS_hwnd(), "炉石传说")
        return True

    if not _IS_MACOS:
        try:
            from hpc_operator.guardian.hs_restart import launch_hearthstone_direct
            from hpc_operator.perception import config as _cfg

            log_root = ""
            try:
                log_root = str(_cfg.log_root() or "")
            except Exception:
                log_root = ""
            res = launch_hearthstone_direct(log_root)
            if res.get("ok"):
                info_print(
                    f"已通过战网直接拉起《炉石传说》（{res.get('exe_path') or 'battlenet://WTCG'}），等待游戏窗口启动……"
                )
                return True
            warn_print(f"战网直接拉起炉石失败，回退窗口点击：{res.get('error') or 'unknown'}")
        except Exception as exc:
            warn_print(f"战网直接拉起炉石异常，回退窗口点击：{exc}")

    battlenet_hwnd = get_battlenet_hwnd()

    if battlenet_hwnd == 0 and _IS_MACOS:
        from pathlib import Path

        bnet_app = Path("/Applications/Battle.net.app")
        if bnet_app.is_dir():
            try:
                import subprocess

                info_print("战网窗口未打开，正在拉起 /Applications/Battle.net.app……")
                subprocess.Popen(["open", str(bnet_app)])
                for _ in range(16):
                    time.sleep(0.5)
                    battlenet_hwnd = get_battlenet_hwnd()
                    if battlenet_hwnd != 0:
                        break
            except Exception:
                pass

    if battlenet_hwnd == 0:
        error_print("未找到应用战网")
        return False

    if _IS_MACOS:
        try:
            import subprocess

            subprocess.Popen(["open", "battlenet://WTCG/"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            rand_sleep(0.6)
        except Exception:
            pass
    else:
        try:
            if win32gui.IsIconic(battlenet_hwnd):
                win32gui.ShowWindow(battlenet_hwnd, win32con.SW_RESTORE)
        except Exception:
            pass
    move_window_foreground(battlenet_hwnd, "战网")

    rand_sleep(1)

    if _IS_MACOS:
        from hpc_operator.core.adapters.platform.macos import find_window_by_id, find_battlenet_window
        info = find_battlenet_window() or find_window_by_id(int(battlenet_hwnd))
        if info is None:
            return False
        battlenet_hwnd = info.window_id
        left, top = int(round(info.left)), int(round(info.top))
        right, bottom = int(round(info.left + info.width)), int(round(info.top + info.height))
    else:
        left, top, right, bottom = win32gui.GetWindowRect(battlenet_hwnd)
    # GetWindowRect 给的是**屏幕坐标**，必须走 click_button（屏幕坐标出口）。
    # 早年走的是 left_click，坐标被 to_screen 按炉石客户区又换算一遍：炉石
    # 窗口不在屏幕原点时（窗口化/多屏）点击点整体偏移，落到战网窗外——按钮
    # 「点不到」就是这么来的（实机：想点 (1406,1614)，实际点 (2313,2089)）。
    x, y = battlenet_play_point(left, top, right, bottom)
    if not _point_targets_window(x, y, battlenet_hwnd):
        warn_print(f"战网「开始游戏」按钮位置 ({x}, {y}) 被其它窗口盖住，"
                   "已取消点击")
        return False
    return click_button(x, y, Button.left, require_hearthstone=False)


# 「模式选择」菜单（选卡组界面）。2026-10 实机截图实测，1920x1080 客户区基准：
#   打开菜单按钮（右上角）≈ (1405, 55)
#   弹出菜单里三个盾牌：狂野（无限符号）≈ (617, 380)、标准（圣甲虫）≈ (955, 375)、
#                       休闲（太阳）≈ (1290, 380)
# 坐标的**唯一来源**是 screen_regions.MODE_POINTS（config.load_mode_click_points()
# 在它之上叠加 ui_config.json 顶层 `mode_click` 段），这里不再硬编码。
# 核对方式：`hsctl screenshot --points mode` 只截图、不点击，把四个点画在图上。
# 点开菜单后到三个选项可点之间的动画延迟（保守固定值，不做截图轮询；
# 1.2s 在低配机上偶尔点在下落动画中途，所以给到 1.8s）。
MODE_MENU_OPEN_WAIT_SECONDS = 1.8


def mode_click_points():
    """当前生效的四个模式点击点（客户区相对坐标）。

    惰性走 config.load_mode_click_points()：它在 ui_config.json 里读用户覆盖，
    所以改配置立即生效，不需要重启控制台。
    """
    from hpc_operator.perception.config import load_mode_click_points
    return load_mode_click_points()


def click_mode_option(mode, points=None):
    """打开模式选择菜单并点 wild/standard/casual 之一（同步、约 2-3 秒）。

    前提：当前画面停在「选择套牌」界面（右上角模式按钮可见）。
    points 可选，形如 {"menu_open": (x, y), "wild": (x, y), ...}，用于注入
    用户在 ui_config.json 里微调过的坐标；缺省用 config 的当前值。
    """
    current = mode_click_points()
    open_pos = tuple(current.get("menu_open") or (1405, 55))
    pts = {key: tuple(value) for key, value in current.items()
           if key != "menu_open"}
    if points:
        if points.get("menu_open"):
            open_pos = tuple(points["menu_open"])
        for key in pts:
            if points.get(key):
                pts[key] = tuple(points[key])

    if mode not in pts:
        raise ValueError(f"Unknown mode: {mode!r}")
    if not get_HS_hwnd():
        raise ValueError("Hearthstone window unavailable")

    def _action():
        rand_sleep(OPERATE_INTERVAL)
        left_click(*open_pos)                      # 打开模式选择菜单
        rand_sleep(MODE_MENU_OPEN_WAIT_SECONDS)    # 等弹出动画
        left_click(*pts[mode])                     # 点对应模式
        rand_sleep(OPERATE_INTERVAL)               # 等模式切换动画收尾

    run_hearthstone_action(_action)
