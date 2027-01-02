"""Execute exactly one validated recommendation and verify its result."""

from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from functools import lru_cache
import inspect
from pathlib import Path
import time

from hpc_operator.core.application.hand_animation import HandAnimationDelay
from hpc_operator.core.domain import ActionKind, ProposedAction, SlotRef
from hpc_operator.core.application.consumed_actions import (
    ConsumedActionStore,
    choice_option_identity,
    consumed_key,
)


# 「回合号还没记录过」的哨兵：不能用 None，因为有些状态里回合号就是 None。
_UNSET_TURN = object()

# 同一条推荐在一个回合里最多连续执行几次：风怒 2 击、超级风怒 4 击都够用，
# 只防盒子面板卡死（一直给同一行）时无限重复点同一个动作。
_MAX_IDENTICAL_REPEATS = 6

# 尤格-萨隆（BE_009）等自动过回合古神的安静等待窗口（秒），
# 略长于适配层 40s 拦截窗，避免把正常结算判成盒子失效。
_AUTO_ABILITY_QUIET_SECONDS = 45.0

# 重试前刷新的等待上限（秒）：日志/状态类重试先等日志 revision 前进，避免拿
# 上一步的旧场面重算动作（用户 2026-10-31：「重试前要刷新各个信息再重试」）。
RETRY_REFRESH_TIMEOUT = 1.5

# 刷新轮询间隔（秒）：每次睡这么久再问一次状态，直到 revision 前进或超时。
_RETRY_REFRESH_INTERVAL = 0.2

# “状态类”重试码：说明日志/场面已经变了，重试前必须先刷新日志状态，并清掉
# OCR 帧缓存强制下一次重读面板；其它失败码（如 recommendation_not_stable）
# 不等待、不清缓存，保持原有节奏。
_RETRY_REFRESH_CODES = frozenset({
    "revision_changed",
    "duplicate_board_position",
    "turn_changed",
})

# 这些 OBSERVE 码说明盒子面板没有给出下一步可执行推荐（常见于盒子停止刷新）。
# 只有它们参与“超时无进展”兜底；正常的等待动作确认/回合未就绪不在此列。
_FALLBACK_STALL_CODES = frozenset({
    "waiting_recommendation_update",
})

# 「选择一项替换 / 拼装」来源牌集合（与 HearthPilotPlanner 同步），用于盒子推荐失效时
# 自动区分 2x2 拼装面板与常规 1~4 选一发现面板。
_ASSEMBLE_SOURCE_CARD_IDS = frozenset({
    "BE_004", "BE_044", "BE_045", "BE_087", "BE_114",
    "BE_229", "BE_257", "BE_262", "BE_553", "BE_571",
    "BE_702", "BE_740", "BE_851",
})

_CHOICE_FALLBACK_BLOCK_MARKERS = (
    "stopped",
    "hearthstone_not_foreground",
    "required_process_missing",
)

_ZOMBEAST_SOURCE_CARD_IDS = frozenset({
    "TLC_EVENT_400",
    "ICC_828p",
    "RLK_821",
    "TB_ZombeastSpell",
})


def _is_general_choice_modal(state) -> bool:
    """Power.log 是否表明我方通用模态选择面板（发现/僵尸兽/拼装/时间线）正在弹出或已开着。"""
    if getattr(state, "discover_choice_count", None) in (1, 2, 3, 4):
        return True
    return bool(getattr(state, "discover_choice_pending", False))


@lru_cache(maxsize=1)
def _zombeast_card_db() -> dict[str, dict]:
    try:
        import json
        from hpc_operator.paths import resolve_cards_json_path

        raw = json.loads(Path(resolve_cards_json_path()).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): v for k, v in raw.items() if isinstance(v, dict)}
        if isinstance(raw, list):
            return {
                str(item["id"]): item
                for item in raw
                if isinstance(item, dict) and item.get("id")
            }
    except Exception:
        pass
    return {}


def _rank_zombeast_fallback_slots(choices: dict, choice_count: int) -> list[int]:
    """为僵尸兽（如围攻城门 TLC_EVENT_400 一选/二选）在盒子无有效推荐时按实战价值排定 1-based 槽位顺序。"""
    slots = list(range(1, int(choice_count) + 1))
    if not choices or len(slots) <= 1:
        return slots
    db = _zombeast_card_db()
    if not db:
        return slots

    def _score_slot(slot_1based: int) -> tuple[float, int]:
        cid = str(choices.get(slot_1based - 1) or "").strip()
        meta = db.get(cid) if cid else None
        if not isinstance(meta, dict):
            return (0.0, -slot_1based)
        cost = int(meta.get("cost") or 0)
        atk = int(meta.get("attack") or 0)
        hp = int(meta.get("health") or 0)
        txt = str(meta.get("text") or "")
        mechs = {str(m).upper() for m in (meta.get("mechanics") or ())}
        val = (atk + hp) - max(0, cost) * 2.1
        if "CHARGE" in mechs or "冲锋" in txt:
            val += 6.5
        if "RUSH" in mechs or "突袭" in txt:
            val += 5.5
        if "LIFESTEAL" in mechs or "吸血" in txt:
            val += 4.5
        if "POISONOUS" in mechs or "剧毒" in txt:
            val += 4.0
        if "TAUNT" in mechs or "嘲讽" in txt:
            val += 2.8
        if "STEALTH" in mechs or "潜行" in txt:
            val += 2.2
        if "WINDFURY" in mechs or "风怒" in txt:
            val += 2.5
        if "DIVINE_SHIELD" in mechs or "圣盾" in txt:
            val += 2.5
        if "休眠" in txt or "DORMANT" in mechs:
            val -= 4.0
        return (val, -slot_1based)

    return sorted(slots, key=_score_slot, reverse=True)


def is_timeline_choice(state) -> bool:
    """仅认我方正在展开或已就绪的时间线面板，不能只看选项数量。"""
    if not (getattr(state, "discover_choice_count", None) == 2
            or getattr(state, "discover_choice_pending", False)):
        return False
    cards = getattr(state, "general_choice_cards", None) or {}
    return set(cards) == {0, 1} and set(cards.values()) == {"TIME_000ta", "TIME_000tb"}


def _choice_panel_key(state):
    return (
        getattr(state, "game_generation", None),
        getattr(state, "game_num_turns_in_play", None),
        getattr(state, "reset_count", 0),
        getattr(state, "general_choice_seq", 0),
        getattr(state, "discover_choice_count", None),
        tuple(sorted((getattr(state, "general_choice_entity_ids", None) or {}).items())),
        tuple(sorted((getattr(state, "general_choice_cards", None) or {}).items())),
    )


def _is_assemble_choice_state(state) -> bool:
    """判定当前 Power.log 的通用选择面板是否为 2x2「选择一项替换 / 拼装」界面。"""
    choice_count = getattr(state, "discover_choice_count", None)
    if choice_count not in (1, 2, 3, 4):
        return False
    source_cid = str(getattr(state, "general_choice_source_card_id", None) or "").strip()
    if source_cid in _ASSEMBLE_SOURCE_CARD_IDS:
        return True
    if source_cid:
        try:
            from hpc_operator.core.adapters.legacy.card_queries import card_text

            txt = card_text(source_cid) or ""
            if "<b>拼装" in txt or "拼装</b>" in txt:
                return True
        except Exception:
            pass
    if choice_count == 4:
        choices = getattr(state, "general_choice_cards", None) or {}
        c0, c1, c2, c3 = (str(choices.get(i) or "").strip() for i in range(4))
        # 实机 Power.log 通用特征（如 BE_087 至暗深处）：左侧两段共享同一 cardId、右侧两段共享同一 cardId。
        if c0 and c1 and c2 and c3 and c0 == c1 and c2 == c3:
            return True
    return False


def _accepts_action_kind(hook) -> bool:
    """挂点是否接受 action_kind 参数（老挂点只接受 0 个参数）。

    按函数签名判断，而不是靠 TypeError 兜底——挂点内部真正的 TypeError 会被
    误当成“参数不对”，反而把错误吞掉。
    """
    try:
        parameters = inspect.signature(hook).parameters
    except (TypeError, ValueError):
        return False
    for parameter in parameters.values():
        if parameter.kind in (inspect.Parameter.POSITIONAL_ONLY,
                              inspect.Parameter.POSITIONAL_OR_KEYWORD,
                              inspect.Parameter.VAR_POSITIONAL):
            return True
    return False


class FlowStepStatus(str, Enum):
    EXECUTED = "executed"
    OBSERVE = "observe"
    RETRY = "retry"


class ResultStatus(str, Enum):
    COMPLETED = "completed"
    WAITING_RECOMMENDATION = "waiting_recommendation"
    UNCONFIRMED = "unconfirmed"
    RETRY = "retry"


@dataclass(frozen=True)
class FlowStepResult:
    status: FlowStepStatus
    diagnostics: str = ""


@dataclass
class PendingRecommendationAction:
    """A dispatched action whose result cannot yet be confirmed safely."""

    instruction: str
    turn_number: int
    action_kind: ActionKind
    source_entity_id: str | None
    target_entity_id: str | None
    postcondition: str
    before_state: object
    before_revision: int
    phase: str = "await_action_confirmation"
    # 已重试次数（同一个待确认动作）：到上限后只等盒子更新推荐，不再重击。
    attempts: int = 0
    # 到这个时刻（monotonic）仍未确认，就认为这次点击被客户端丢掉了。
    deadline: float = 0.0
    # 点的是哪张选项面板的哪个选项（见 consumed_actions.choice_option_identity）：
    # 拼 pending 的消费 key 时要跟 key_for 用同一份身份，否则解不掉消费标记。
    choice_option_identity: tuple[object, ...] | None = None
    action_identity: tuple[object, ...] | None = None
    # 未剥离卡名行的推荐原文（用于连续发现/同号位换卡名时立刻识别盒子已更新）。
    raw_instruction: str = ""
    # 首次由日志确认动作生效的时刻（monotonic），给连续发现/兜底提供有上限的宽限窗。
    confirmed_at: float | None = None


class RecommendationFlow:
    def __init__(self, capture, reader, parser, state_supplier, adapter,
                 validator, controller, sleep=time.sleep,
                 clock=time.monotonic,
                 result_timeout=5.0, stopped=lambda: False,
                 consumed=None, post_action_delay=0.0,
                 post_action_pause=None,
                 hand_animation_delay=None,
                 draw_extra_delay_per_card=0.0,
                 unconfirmed_retry_delay=3.0,
                 pending_timeout=3.0,
                 max_pending_retries=2,
                 box_ai=True,
                 planner=None,
                 joint=False,
                 strategy_name="",
                 fallback_planner=None,
                 fallback_enabled=None,
                 fallback_fail_streak=6,
                 fallback_stall_seconds=8.0,
                 fallback_strategy_name="",
                 waiting_update_timeout=8.0,
                 box_choice_fallback_enabled=True,
                 box_choice_fallback_fail_streak=2,
                 box_choice_fallback_seconds=5.0,
                 box_choice_unsupported_seconds=1.5,
                 sample_store=None):
        self.capture = capture
        self.sample_store = sample_store
        self.reader = reader
        self.parser = parser
        self.state_supplier = state_supplier
        self.adapter = adapter
        self.validator = validator
        self.controller = controller
        self.sleep = sleep
        self.clock = clock
        # Kept for constructor compatibility; callers now wait in pending state
        # instead of replaying an unconfirmed action.
        self.result_timeout = result_timeout
        self.stopped = stopped
        self.consumed = consumed or ConsumedActionStore()
        self.post_action_delay = post_action_delay
        # 「活人感」（可选）：盒子意见执行完后的随机延时 + 鼠标悬停。
        # 返回 True 表示已接管本次延时，就不再叠加固定的 post_action_delay。
        # 只有走到这里的“识别盒子意见并执行完”的对局动作才会触发它。
        self.post_action_pause = post_action_pause
        # 挂点是否接受 action_kind（新挂点会据此决定“看手牌”还是“看场面”）。
        self._pause_takes_action_kind = (
            post_action_pause is not None
            and _accepts_action_kind(post_action_pause))
        # 「抽牌额外延时」（秒/张，网页「延时设置」可调）。判定看手牌入场数：
        #   * 每回合开始那一下的常规抽 1 张不算（那 1 张是免费的）；
        #   * 同一回合里再多抽的（比如开局一次抽 2 张）要算；
        #   * 回合内任何操作触发的抽牌，每张都算。
        self.draw_extra_delay_per_card = float(draw_extra_delay_per_card or 0.0)
        self.unconfirmed_retry_delay = max(
            0.0, float(unconfirmed_retry_delay or 0.0))
        # 待确认动作的等待上限：点击发出后客户端可能还在播动画，InputManager
        # 会把这一下直接丢掉（实测日志 "You clicked on something that is not
        # being handled by InputManager"）。没有上限时 pending 会一直等下去，
        # 同一段推荐每 0.3s 刷一遍，整回合卡死（用户 2026-10-30 实测）。
        # 超过 pending_timeout 仍未确认就按「这一下没生效」重试，最多重试
        # max_pending_retries 次；之后只等盒子更新推荐，不再重击。
        self.pending_timeout = max(0.0, float(pending_timeout or 0.0))
        self.max_pending_retries = max(0, int(max_pending_retries or 0))
        self.waiting_update_timeout = max(
            0.0, float(waiting_update_timeout or 0.0))
        self._waiting_update_key = None
        self._waiting_update_since = None
        # 重试耗尽的动作不能被普通的推荐更新超时或风怒连击重新放行。
        self._exhausted_box_keys = set()
        self._exhausted_turn = _UNSET_TURN
        self._seen_game_generation = None
        # 本回合已在模态通用选择面板上消费过的原始推荐文本 (turn, canonical_raw)：
        # 面板关闭后若盒子 DOM 仍冻结在该旧文案（如僵尸兽二选结束后仍停在一选野兽名，
        # 而合成进手牌的僵尸兽在 Power.log 中恰好继承一选野兽 CardID/卡名），
        # 绝不能被 _adapt_choice_target_only 误判为“点手牌/随从选目标”。
        self._consumed_discover_raws: set[tuple[int, str]] = set()
        self._stale_choice_stall_key: tuple[int, str] | None = None
        self._stale_choice_stall_since: float | None = None
        self._seen_entry_count = None
        # 免费那张只让给“我方这个回合还没执行过动作时”出现的第一次手牌增加，
        # 这样 Power.log 晚几拍、出牌抽到的牌先被看到时，也不会被误当成免费那张。
        self._entry_turn = _UNSET_TURN
        self._entry_turn_exempt_used = False
        self._acted_this_turn = False
        self.hand_animation_delay = (
            hand_animation_delay
            if hand_animation_delay is not None
            else HandAnimationDelay(clock=clock))
        self.waiting_instruction = None
        self.waiting_panel_hash = None
        self.waiting_turn_number = None
        self.waiting_action_kind = None
        self.pending_action = None
        # 同一条推荐连续重做的计数（每回合重置）。盒子在「风怒第二击」「连续打
        # 同一号位」时会给出完全相同的推荐行：确认上一步真的生效后必须再执行一次，
        # 不能当成“已完成”干等面板更新（用户 2026-10-31 实测：风怒只打了一下）。
        self._repeat_counts = {}
        self._repeat_turn = _UNSET_TURN
        # 最近一次已经打到日志里的 OCR 原文：同一段原文只留一次，
        # 重试几十次时不再刷屏（见 _log_ocr_raw）。
        self._last_logged_ocr_text = None
        # 本次 run_player_turn_step 入口读到的日志 revision：状态类重试
        # （revision_changed/turn_changed/…）要用来判断日志有没有前进。
        self._last_revision = None
        # BUG-02 guard: lock the exact entity executed for a box slot instruction so
        # left-shifted cards cannot trigger a second play while the Box UI hasn't updated.
        # Tuple: (turn_number, normalized_instruction, entity_id, locked_at, raw_text)
        self._locked_box_slot: tuple[int, str, str | None, float, str] | None = None
        self._locked_box_slot_hit_at: float | None = None
        self._box_slot_lock_grace_seconds = 1.8
        self._box_slot_lock_settle_seconds = 0.8
        # Safety valve for persistent `card_not_playable:*` stalemates (e.g. Box state
        # desync after an in-game reconnect): avoid burning the entire turn rope.
        self._unplayable_stall_key: tuple[int, int, str] | None = None
        self._unplayable_stall_since: float | None = None
        self._unplayable_stall_timeout_seconds = 15.0
        # ------------------------------------------------------------ 决策源
        # box_ai=True：现有 OCR 路径；False：本地卡组策略（planner）。
        # planner 缺失时强制回退盒子，避免“选了本地却没有搜索器”把流程带崩。
        self.planner = planner
        self.box_ai = bool(box_ai) or planner is None
        if not box_ai and planner is None:
            print("[SYS] 本地策略缺少搜索器，本局回退盒子AI。")
        # 联合模式：本地卡组时读盒子首步，与本地整回合最优比较。
        self.joint = bool(joint) and not self.box_ai and planner is not None
        self.strategy_name = str(strategy_name or "")
        # ------------------------------------------------------------ 盒子失效兜底
        # 盒子AI 路径连续失败/长时间无进展时，用 fallback_planner（显式策略）
        # 接管一步；盒子恢复可执行推荐后自动切回。默认不启用。
        self.fallback_planner = fallback_planner
        self.fallback_enabled = (
            bool(fallback_enabled) if fallback_enabled is not None
            else fallback_planner is not None)
        if self.fallback_enabled and fallback_planner is None:
            self.fallback_enabled = False
        self.fallback_fail_streak = max(1, int(fallback_fail_streak or 1))
        self.fallback_stall_seconds = max(
            0.0, float(fallback_stall_seconds or 0.0))
        self.fallback_strategy_name = str(fallback_strategy_name or "")
        # 兜底计数/状态：每个我方回合重置；pending 动作期间绝不触发。
        self._box_fail_streak = 0
        self._box_progress_at = 0.0
        self._box_progress_turn = _UNSET_TURN
        self._box_was_my_turn = False
        self._fallback_active = False
        self._fallback_failures = 0
        self._fallback_disabled_turn = None
        # 兜底需要一份最新快照；入口/等待手牌动画/重试刷新时顺手记录，避免
        # 每轮多读一次 StrategyState。
        self._latest_state = None
        self._latest_revision = None
        # 浮窗「推荐打法」：最近一次本地搜索的最高分 + 最佳动作序列。
        self.last_plan = None
        # 本回合同一动作的失败计数/拉黑（本地路径，6 次后跳过该动作）。
        self._failed_local_actions = {}
        self._blocked_local_actions = set()
        # 预备过的实体（本回合不能重复预备/交易）。
        self._prepared_entity_ids = set()
        self._auto_ability_seen = {}
        # 本地待确认动作的重试计数（跨 pending 清空后仍保留，最多 max 次）。
        self._local_retry_key = None
        self._local_retry_count = 0
        # 重试退避：上次未确认后，最早到这个时刻（monotonic）才重新出手。
        self._local_retry_not_before = 0.0
        # 回溯（RESET_GAME）次数：递增时必须重置已消费/拉黑/待确认/手牌基线，
        # 避免同回合复用旧实体 id 的二次发现被 already_consumed 永久卡死。
        self._seen_reset_count = 0
        # 回溯后首个发现面板在 ChoiceCardMgr BEGIN 之后仍有 ~1s 展开动画，
        # 紧跟着点击会被 Unity 吃掉；标记一次落定等待避免次次 3s 超时重试。
        self._post_reset_choice_settle_pending = False
        # 联合模式对局小结（每局一行写 ai.txt）。
        self._joint_stats = {"diff": 0, "local": 0, "box": 0, "same": 0}
        self._joint_seen = set()
        self._box_note_warned = False
        # 盒子模式下「发现 / 拼装 / 时间线选择面板」兜底防烧绳状态：
        # 当盒子显示「推荐打法暂未适配当前版本」或连续读不到推荐时，自动选一个合法选项脱困。
        self.box_choice_fallback_enabled = bool(box_choice_fallback_enabled)
        self.box_choice_fallback_fail_streak = max(
            1, int(box_choice_fallback_fail_streak or 1))
        self.box_choice_fallback_seconds = max(
            0.0, float(box_choice_fallback_seconds or 0.0))
        self.box_choice_unsupported_seconds = max(
            0.0, float(box_choice_unsupported_seconds or 0.0))
        self._choice_fallback_key = None
        self._choice_fallback_since = 0.0
        self._choice_fallback_failures = 0
        self._choice_fallback_tries = 0

    def _note_readable_recommendation(self):
        """A readable recommendation starts a new raw-evidence episode."""
        self._last_logged_ocr_text = None

    def _retry(self, code):
        """Keep retrying until the next read becomes executable.

        Turn-transition animations can leave a stale recommendation visible for
        many seconds.  Failure counts are therefore not interpreted as a stuck
        recommendation and never suppress later retries.

        状态类失败（日志 revision / 场面 / 回合已经变了）说明手里这份信息已过期：
        先等日志 revision 前进并清掉 OCR 帧缓存，让上层重读，而不是拿旧场面
        重算动作（用户 2026-10-31：「每次操作重试前都要刷新各个信息」）。
        """
        if code in _RETRY_REFRESH_CODES:
            self._refresh_before_retry(self._last_revision, timeout=0.8)
            clear_cache = getattr(self.reader, "clear_cache", None)
            if clear_cache is not None:
                try:
                    clear_cache()
                except Exception:
                    pass
        return FlowStepResult(FlowStepStatus.RETRY, code)

    def _remember_state(self, state, revision):
        """记录最近一次拿到的战局快照（只给兜底用，不改 `_last_revision` 语义）。"""
        self._latest_state = state
        self._latest_revision = revision

    def _refresh_before_retry(self, min_revision, timeout=None, announce=True):
        """重试前先刷新日志状态，最多等 ``timeout`` 秒让 revision 前进。

        先取一次 ``(state, revision)``；revision 还没超过 ``min_revision`` 时
        sleep ``_RETRY_REFRESH_INTERVAL`` 再取，直到 revision 前进 / 等待超过
        上限 / ``stopped()``；返回最新的 ``(state, revision)``。真的等待过才打
        一行诊断（A→B + 等待时长），让日志能区分“刷新过”和“还在用旧信息”。

        等待时长按实际 sleep 累加，不依赖注入的 clock：测试里冻结的假时钟也
        不会让这里空转。

        ``announce=False`` 时不打 ``[SYS] 重试前刷新`` 诊断行：执行后的证据
        窗口也走这里等日志落地，那种“等待”不是重试，打出来会被当成异常。
        """
        limit = (RETRY_REFRESH_TIMEOUT if timeout is None
                 else max(0.0, float(timeout)))
        state, revision = self.state_supplier()
        waited = 0.0
        advanced_from = revision if min_revision is None else min_revision
        while (revision <= advanced_from and waited < limit
               and not self.stopped()):
            self.sleep(_RETRY_REFRESH_INTERVAL)
            waited += _RETRY_REFRESH_INTERVAL
            state, revision = self.state_supplier()
        if waited > 0 and announce:
            self._announce(
                f"[SYS] 重试前刷新：日志 revision {advanced_from}→{revision}"
                f"（等待 {waited:.1f}s）")
        self._remember_state(state, revision)
        return state, revision

    def _log_ocr_raw(self, text):
        """把这一次读到的盒子面板原文留痕（失败时用）。

        前缀必须是 `[推荐] 原文：`：battle_record 只把这种行归成
        recommendation_raw，web_ui 才会把它放进反馈上下文（错误.json 的
        `raw`）。之前解析失败打的是 `[推荐] OCR原文：`，会被当成一条**新的
        推荐指令**，于是反馈包里反而一条原文都没有（2026-10-27 反馈的
        `"raw": []` 就是这么来的）。

        同一段原文只打一次：面板没变时会连续重试几十次，重复打印只会刷屏。
        面板重新读通（`_note_readable_recommendation`）后清零，下一次“读不懂”
        插曲还会各自留一份，新的反馈包仍然有原文。每种预处理/抖动后的新
        文本也各自留一次，最多 12 行。
        """
        text = str(text or "")
        if not text or text == self._last_logged_ocr_text:
            return
        self._last_logged_ocr_text = text
        printed = 0
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            print(f"[推荐] 原文：{line}")
            printed += 1
            if printed >= 12:
                break

    def _handle_game_reset_if_needed(self, state):
        """换局或回溯（RESET_GAME）后清空消费/拉黑/重试记录，实体 ID 可能复用。"""
        generation = getattr(state, "game_generation", None)
        new_game = (self._seen_game_generation is not None
                    and generation != self._seen_game_generation)
        self._seen_game_generation = generation
        turn = getattr(state, "game_num_turns_in_play", None)
        cur_reset = int(getattr(state, "reset_count", 0) or 0)
        rewound = cur_reset > 0 and cur_reset != self._seen_reset_count
        self._seen_reset_count = cur_reset
        if turn != self._exhausted_turn or new_game or rewound:
            self._exhausted_box_keys.clear()
            self._consumed_discover_raws.clear()
            self._stale_choice_stall_key = None
            self._stale_choice_stall_since = None
            self._exhausted_turn = turn
            self._waiting_update_key = None
            self._waiting_update_since = None
        if not (new_game or rewound):
            return
        clear_fn = getattr(self.consumed, "clear", None)
        if callable(clear_fn):
            clear_fn()
        self._blocked_local_actions.clear()
        self._failed_local_actions.clear()
        self._prepared_entity_ids.clear()
        self._repeat_counts.clear()
        self._locked_box_slot = None
        self._locked_box_slot_hit_at = None
        self._unplayable_stall_key = None
        self._unplayable_stall_since = None
        self._local_retry_key = None
        self._local_retry_count = 0
        self._local_retry_not_before = 0.0
        self._clear_pending()
        self._clear_waiting()
        self._reset_choice_fallback()
        # 回溯重建快照时会重新为手牌写入 ZONE=HAND，重置手牌计数基线避免误触发「抽到 N 张牌」延时。
        self._seen_entry_count = getattr(state, "hand_entry_count", None)
        self._post_reset_choice_settle_pending = rewound
        if rewound:
            self._announce("[SYS] 检测到时间线回溯（RESET_GAME），已重置本回合执行去重状态。")

    def _detect_box_mode(self, evidence=None) -> str:
        ev_backend = str(getattr(evidence, "backend", "") or "").lower()
        if "dom" in ev_backend:
            return "dom"
        if hasattr(self.reader, "read_dom_text"):
            return "dom"
        r_cls = type(self.reader).__name__.lower()
        b_cls = type(getattr(self.reader, "backend", None)).__name__.lower()
        if "dom" in r_cls or "dom" in b_cls or "boxapi" in r_cls:
            return "dom"
        return "ocr"

    @staticmethod
    def _sample_phase_for_action(proposed) -> str:
        act = getattr(proposed, "action", None)
        if act in (ActionKind.CHOOSE_DISCOVER, ActionKind.ASSEMBLE_CHOICE):
            return "CHOICE"
        if act in (ActionKind.TIMELINE_KEEP, ActionKind.TIMELINE_UNDO):
            return "REWIND"
        return "MAIN_ACTION"

    def run_player_turn_step(self, allowed_action_kinds=None):
        """走一次决策源；盒子路径失败时按阈值切本地兜底（R18K）或选择面板脱困兜底。"""
        result = self._run_decision_source(allowed_action_kinds)
        result = self._maybe_box_fallback(result, allowed_action_kinds)
        return self._maybe_box_choice_fallback(result, allowed_action_kinds)

    def _prioritize_timeline(self, state, proposed=None):
        """兼容入口：委托给通用模态选择面板抢占守卫。"""
        return self._prioritize_modal_choice(state, proposed)

    def _prioritize_modal_choice(self, state, proposed=None):
        """模态选择面板（时间线/发现/围攻城门僵尸兽一二选/拼装）打开或正在弹出时，
        旧的出牌/攻击/技能/结束回合动作既不能在模态框底下盲点，也不能挂着 pending 挡死选项兜底。"""
        if not _is_general_choice_modal(state):
            return False
        timeline = is_timeline_choice(state)
        pending = self.pending_action
        if pending is not None:
            if pending.postcondition != "choice_resolved":
                self.consumed.mark_consumed(self._pending_consumed_key(pending))
                self._clear_pending()
            elif timeline and _choice_panel_key(pending.before_state) != _choice_panel_key(state):
                self.consumed.mark_consumed(self._pending_consumed_key(pending))
                self._clear_pending()
        choice_count = getattr(state, "discover_choice_count", None)
        if timeline and choice_count != 2:
            return True  # 选项已写入，但尚未收到 ChoiceCardMgr BEGIN。
        if choice_count not in (1, 2, 3, 4):
            return True  # 通用选择（如围攻城门奖励动画期）尚未收到 ChoiceCardMgr BEGIN。
        if proposed is None:
            return False
        if timeline:
            valid_actions = (
                ActionKind.TIMELINE_KEEP,
                ActionKind.TIMELINE_UNDO,
                ActionKind.CHOOSE_DISCOVER,
            )
        elif _is_assemble_choice_state(state):
            valid_actions = (
                ActionKind.ASSEMBLE_CHOICE,
                ActionKind.CHOOSE_DISCOVER,
            )
        else:
            valid_actions = (ActionKind.CHOOSE_DISCOVER,)
        stale = proposed.action not in valid_actions
        if stale and self.pending_action is not None:
            if (
                self.pending_action.postcondition != "choice_resolved"
                or self._pending_choice_advanced(self.pending_action, state)
            ):
                # 连续选择（如僵尸兽二选）已弹出，但盒子反而退回了普通出牌/结束回合文案：
                # 立即结清上一选 pending，让 _maybe_box_choice_fallback 第一时间接管二选。
                self.consumed.mark_consumed(
                    self._pending_consumed_key(self.pending_action))
                self._clear_pending()
            elif self.pending_timeout > 0 and self.clock() >= self.pending_action.deadline:
                # 补点后面板仍在，盒子又退回出牌文案：释放失效的选项点击，
                # 让有次数上限的面板兜底可以继续，而非永远等待这一击。
                self._release_unreadable_pending()
        return stale

    def _maybe_end_turn_on_wedged_post_choice(
        self, state, allowed_action_kinds, reason_detail: str
    ):
        """当模态选择已全部关闭、未配置本地 fallback_planner，且盒子 DOM 长时间（15s）
        卡死在旧的已消费选择文案不刷新时，主动结束回合防止烧绳。"""
        if self.fallback_enabled and self.fallback_planner is not None:
            return None
        if (
            state is None
            or not getattr(state, "is_my_turn", False)
            or _is_general_choice_modal(state)
            or (allowed_action_kinds is not None and ActionKind.END_TURN not in allowed_action_kinds)
        ):
            return None
        cur_turn = int(getattr(state, "game_num_turns_in_play", 0) or 0)
        cur_rev = int(getattr(state, "log_revision", 0) or 0)
        self._stale_choice_stall_key = None
        self._stale_choice_stall_since = None
        self._clear_pending()
        self._announce(
            f"[兜底] 盒子连续 {self._unplayable_stall_timeout_seconds:.0f}s 停留在已结算的选择推荐"
            f"（{reason_detail}）未刷新，主动结束回合避免烧绳惩罚。"
        )
        end_proposed = ProposedAction(
            action_id=f"box-wedged-choice-endturn-{cur_rev}",
            frame_id=f"box-wedged-choice-endturn-{cur_rev}",
            created_at=time.time(),
            turn_number=cur_turn,
            log_revision=cur_rev,
            raw_instruction="结束回合",
            normalized_instruction="结束回合",
            action=ActionKind.END_TURN,
            semantic_confidence=1.0,
        )
        try:
            end_adapted = self.adapter(end_proposed, state)
            print(f"[执行] {self._execution_text(end_adapted, end_proposed)}")
            end_res = self.controller.execute(end_adapted.manual_action, state)
            if getattr(end_res, "cancelled", False):
                return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
            if end_res.executed:
                self._print_execution_result(end_res)
                self._acted_this_turn = True
                return FlowStepResult(
                    FlowStepStatus.EXECUTED, "wedged_choice_end_turn_fallback"
                )
        except Exception:
            pass
        return None

    def _run_decision_source(self, allowed_action_kinds=None):
        try:
            if self.stopped():
                return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
            state, revision = self.state_supplier()
            self._last_revision = revision
            self._remember_state(state, revision)
            self._handle_game_reset_if_needed(state)
            self.hand_animation_delay.observe(
                getattr(state, "hand_entry_count", 0))
            # 回合开始的常规抽 1 张不算；这里处理“抽了 2 张以上”和上一步动作
            # 触发、日志晚几拍才写出来的抽牌。
            self._account_hand_entries(state)
            if not state.is_my_turn:
                self._clear_pending()
                return FlowStepResult(FlowStepStatus.OBSERVE, "opponent_turn")
            if (self.waiting_turn_number is not None
                    and self.waiting_turn_number
                    != state.game_num_turns_in_play):
                self._clear_waiting()
            if (self.pending_action is not None
                    and self.pending_action.turn_number
                    != state.game_num_turns_in_play):
                self._clear_pending()
            if not self.box_ai:
                return self._run_local_step(
                    state, revision, allowed_action_kinds)
            if self._prioritize_timeline(state):
                return FlowStepResult(FlowStepStatus.OBSERVE, "waiting_recommendation_update")
            observed = {}
            def frame_supplier():
                observed["frame"] = self.capture.capture(ocr_panel_ok=True)
                return observed["frame"]
            try:
                evidence = self.reader.read(
                    frame_supplier, self.capture.crop_recommendation)
            except Exception:
                # 面板一时读不到（盒子在重绘/没画出推荐行）时，先把"其实已经
                # 生效"的 pending 解开再抛：否则 pending 既不确认也不超时，
                # _maybe_box_fallback 的"盒子待确认动作"守卫会一直返回，整回合
                # 空转到烧绳（2026-11-13 长跑 5 段就是这样，一次兜底都没触发）。
                self._release_unreadable_pending()
                raise
            stable_frame = observed["frame"]
            try:
                proposed = self.parser.parse(
                    evidence, state.game_num_turns_in_play, revision)
            except Exception:
                # 解析失败也把 OCR 原文留痕（[推荐] 原文： → 进反馈包的 raw）。
                # 2026-10-24「目标是已方2号位」、2026-10-27「目标是已方1号位」
                # 都是靠这段原文才定位到 OCR 把「己」认成「已」的。
                self._log_ocr_raw(getattr(evidence, "normalized_text", ""))
                if self.pending_action is not None:
                    # 面板读得到、但解析不出推荐，等价于“这段读不到”：先按
                    # 日志证据/超时解除挂起，否则 pending 会让兜底一直不接管。
                    if self._release_unreadable_pending():
                        return self._retry("panel_unparsable_after_pending")
                    return FlowStepResult(
                        FlowStepStatus.OBSERVE,
                        "awaiting_action_confirmation")
                raise
            # 先留痕再适配：适配抛错时也要能看到"盒子到底写了什么"。线上出现过
            # 连续 3090 次 choose_one_name_not_unique 却一条原文都没留下的情况，
            # 就是因为这行原来打在适配之后。
            self._note_readable_recommendation()
            pending = self.pending_action
            same_pending = self._matches_pending(pending, proposed)
            if not same_pending:
                print(f"[推荐] {proposed.normalized_instruction}")
                raw_text = getattr(proposed, "raw_instruction", "") or ""
                if raw_text and raw_text != proposed.normalized_instruction:
                    for line in raw_text.splitlines():
                        if line.strip():
                            print(f"[推荐] 原文：{line.strip()}")
            if self._locked_box_slot is not None and (
                proposed.turn_number, proposed.normalized_instruction
            ) != self._locked_box_slot[:2]:
                self._locked_box_slot = None
                self._locked_box_slot_hit_at = None
            if proposed.action == ActionKind.MULLIGAN:
                return FlowStepResult(
                    FlowStepStatus.OBSERVE,
                    "stale_mulligan_recommendation")
            if (allowed_action_kinds is not None
                    and proposed.action not in allowed_action_kinds):
                return FlowStepResult(
                    FlowStepStatus.OBSERVE, "turn_not_ready")
            next_attempts = 0
            # 先刷新状态再构造动作：以前盒子路径用入口时读到的旧 state 调
            # adapter，实体 id/坐标/postcondition 与随后校验用的 state 不是
            # 同一份（本地策略路径一直是先 fresh_state 再 adapter）。用户
            # 2026-10-31：「每次操作重试前都要刷新各个信息再重试」。
            fresh_state, fresh_revision = self._wait_for_hand_animation()
            if self.stopped():
                return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
            if self._prioritize_timeline(fresh_state, proposed):
                return FlowStepResult(FlowStepStatus.OBSERVE, "waiting_recommendation_update")
            pending = self.pending_action
            if pending is not None:
                if not same_pending:
                    still_unconfirmed_same_choice = (
                        pending.postcondition == "choice_resolved"
                        and getattr(fresh_state, "discover_choice_count", None) in (1, 2, 3, 4)
                        and _choice_panel_key(pending.before_state) == _choice_panel_key(fresh_state)
                    )
                    if still_unconfirmed_same_choice:
                        self.consumed.discard(self._pending_consumed_key(pending))
                    self._clear_pending()
                else:
                    confirmed = (
                        fresh_revision > pending.before_revision
                        and self._postcondition(
                            pending.postcondition,
                            pending.before_state,
                            fresh_state,
                            pending.source_entity_id,
                            pending.target_entity_id,
                        )
                    )
                    if confirmed and self._repeat_allowed(proposed, fresh_state):
                        # 盒子又把同一条推荐给了一遍，而且上一步确实生效：
                        # 这是「再做一次」（风怒第二击、连续打同一号位），不是
                        # 「已完成」。解除消费标记后立刻再执行，不等盒子更新
                        # 面板、也不等动作结果确认（用户 2026-10-31 要求）。
                        self._note_repeat(proposed)
                        self.consumed.discard(
                            self._pending_consumed_key(pending))
                        self._clear_pending()
                    elif confirmed:
                        now = self.clock()
                        pending.phase = "confirmed_waiting_update"
                        if pending.confirmed_at is None:
                            pending.confirmed_at = now
                        if self._pending_choice_advanced(pending, fresh_state):
                            cur_raw = self._evidence_raw_text(proposed, evidence)
                            raw_changed = bool(
                                pending.raw_instruction
                                and cur_raw
                                and cur_raw != pending.raw_instruction
                            )
                            grace = (
                                min(
                                    self.pending_timeout,
                                    self.box_choice_fallback_seconds,
                                )
                                if self.pending_timeout > 0
                                else 2.0
                            )
                            if raw_changed:
                                # 连续选择面板（如围攻城门僵尸兽第二选、发现后点目标）：
                                # 面板已切换且盒子原文已更新卡名，立刻释放旧 pending 并当拍执行。
                                self.consumed.mark_consumed(
                                    self._pending_consumed_key(pending))
                                self._clear_pending()
                            elif now - pending.confirmed_at >= grace:
                                # 连续选择面板已弹出，但盒子在宽限期内一直停留在上一选文案：
                                # 释放旧 pending（旧选项实体已记为已消费），让下一拍按新选项实体
                                # 执行或交由 _maybe_box_choice_fallback 接管，避免永久卡死烧绳。
                                self.consumed.mark_consumed(
                                    self._pending_consumed_key(pending))
                                self._clear_pending()
                                self._announce(
                                    "[SYS] 新选择面板已弹出且盒子推荐未刷新，"
                                    "解除挂起继续处理后续选择")
                                return FlowStepResult(
                                    FlowStepStatus.OBSERVE,
                                    "waiting_recommendation_update")
                            else:
                                return FlowStepResult(
                                    FlowStepStatus.OBSERVE,
                                    "waiting_recommendation_update")
                        else:
                            if (
                                pending.action_kind in (
                                    ActionKind.CHOOSE_DISCOVER,
                                    ActionKind.ASSEMBLE_CHOICE,
                                )
                                and not _is_general_choice_modal(fresh_state)
                                and getattr(fresh_state, "target_choice_id", None) is None
                                and self._unplayable_stall_timeout_seconds > 0
                                and (now - pending.confirmed_at) >= self._unplayable_stall_timeout_seconds
                            ):
                                rescued = self._maybe_end_turn_on_wedged_post_choice(
                                    fresh_state,
                                    allowed_action_kinds,
                                    pending.raw_instruction or pending.instruction,
                                )
                                if rescued is not None:
                                    return rescued
                            return FlowStepResult(
                                FlowStepStatus.OBSERVE,
                                "waiting_recommendation_update")
                    elif (self.pending_timeout > 0
                            and self.clock() >= pending.deadline):
                        # 点击没被客户端处理（动画期 InputManager 会丢弃）。只要盒子
                        # 推荐还在，就持续刷新状态并在未确认时不断重试该推荐动作。
                        fresh_state, fresh_revision = (
                            self._refresh_before_retry(
                                pending.before_revision))
                        retried_confirmed = (
                            (
                                fresh_revision > pending.before_revision
                                and self._postcondition(
                                    pending.postcondition,
                                    pending.before_state,
                                    fresh_state,
                                    pending.source_entity_id,
                                    pending.target_entity_id,
                                )
                            )
                            or self._pending_already_effective_fallback(
                                pending, fresh_state
                            )
                        )
                        if retried_confirmed:
                            # 动作其实已经生效：标记已消费并等盒子更新推荐。
                            self.consumed.mark_consumed(
                                self._pending_consumed_key(pending))
                            self._clear_pending()
                            return FlowStepResult(
                                FlowStepStatus.OBSERVE,
                                "waiting_recommendation_update")
                        next_attempts = pending.attempts + 1
                        if pending.attempts >= self.max_pending_retries:
                            try:
                                from hpc_operator.telemetry.sample_library import record_live_anomaly

                                record_live_anomaly(
                                    "box_action_unconfirmed",
                                    f"盒子动作多次未确认: {pending.instruction}",
                                    turn=int(getattr(fresh_state, "game_num_turns_in_play", 0) or 0),
                                    quality_tag="unconfirmed_retry",
                                    store=self.sample_store,
                                )
                            except Exception:
                                pass
                            exhausted_key = self._pending_consumed_key(pending)
                            self._exhausted_box_keys.add(exhausted_key)
                            self._clear_pending()
                            if (self.fallback_enabled
                                    and self.fallback_planner is not None):
                                self._announce(
                                    "[SYS] 动作多次未确认，交回重试/兜底")
                                return self._retry("pending_unconfirmed_escalated")
                            self.consumed.mark_consumed(exhausted_key)
                            self._announce(
                                "[SYS] 动作多次未确认，停止重复点击，等待推荐更新")
                            return FlowStepResult(
                                FlowStepStatus.OBSERVE,
                                "waiting_recommendation_update")
                        self.consumed.discard(
                            self._pending_consumed_key(pending))
                        self._announce(
                            f"[SYS] 动作 {self.pending_timeout:.0f}s 未确认，"
                            f"重新执行（第 {next_attempts} 次）")
                        self._clear_pending()
                    else:
                        return FlowStepResult(
                            FlowStepStatus.OBSERVE,
                            "awaiting_action_confirmation")
            fresh_state, fresh_revision = self._wait_for_client_animation(
                fresh_state, fresh_revision
            )
            if self.stopped():
                return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
            if proposed.turn_number != fresh_state.game_num_turns_in_play:
                return self._retry("turn_changed")
            if (not getattr(fresh_state, "is_my_turn", True)
                    and getattr(fresh_state, "discover_choice_count", None)
                    not in (1, 2, 3, 4)):
                return FlowStepResult(FlowStepStatus.OBSERVE, "opponent_turn")
            # 动画等待或重试刷新期间，面板可能刚弹出，也可能已由用户选完。
            if (self._prioritize_modal_choice(fresh_state, proposed)
                    or (_is_general_choice_modal(state)
                        and _choice_panel_key(state) != _choice_panel_key(fresh_state))):
                return FlowStepResult(FlowStepStatus.OBSERVE, "waiting_recommendation_update")
            if (
                self.box_ai
                and proposed.action == ActionKind.CHOOSE_DISCOVER
                and not _is_general_choice_modal(fresh_state)
                and getattr(fresh_state, "target_choice_id", None) is None
            ):
                cur_raw = self._evidence_raw_text(proposed, evidence)
                if cur_raw and (proposed.turn_number, cur_raw) in self._consumed_discover_raws:
                    now = self.clock()
                    stall_key = (proposed.turn_number, cur_raw)
                    if self._stale_choice_stall_key != stall_key:
                        self._stale_choice_stall_key = stall_key
                        self._stale_choice_stall_since = now
                    elif (
                        self._unplayable_stall_timeout_seconds > 0
                        and self._stale_choice_stall_since is not None
                        and (now - self._stale_choice_stall_since)
                        >= self._unplayable_stall_timeout_seconds
                    ):
                        rescued = self._maybe_end_turn_on_wedged_post_choice(
                            fresh_state, allowed_action_kinds, cur_raw
                        )
                        if rescued is not None:
                            return rescued
                    return FlowStepResult(
                        FlowStepStatus.OBSERVE, "waiting_recommendation_update"
                    )
            self._stale_choice_stall_key = None
            self._stale_choice_stall_since = None
            adapted = self.adapter(proposed, fresh_state)
            if self._box_slot_entity_changed(proposed, adapted, evidence=evidence):
                return FlowStepResult(
                    FlowStepStatus.OBSERVE,
                    "waiting_recommendation_update",
                )
            # 别用 consumed_key 当变量名：那是本模块 import 的建 key 函数。
            action_key = self.consumed.key_for(proposed, adapted)
            if action_key in self._exhausted_box_keys:
                if self.fallback_enabled and self.fallback_planner is not None:
                    return self._retry("pending_unconfirmed_escalated")
                return FlowStepResult(
                    FlowStepStatus.OBSERVE, "waiting_recommendation_update")
            if (self.consumed.contains(action_key)
                    and proposed.action == ActionKind.ATTACK
                    and self._repeat_allowed(proposed, fresh_state)):
                # 没留下 pending（上一步被判定为完成）但盒子还在给同一击：
                # 风怒第二击同样是合法动作，解除消费标记后照常执行。
                self._note_repeat(proposed)
                self.consumed.discard(action_key)
                self._waiting_update_key = None
                self._waiting_update_since = None
            elif self.consumed.contains(action_key):
                now = self.clock()
                if self._waiting_update_key != action_key:
                    self._waiting_update_key = action_key
                    self._waiting_update_since = now
                elif (self.waiting_update_timeout > 0
                      and self._waiting_update_since is not None
                      and now - self._waiting_update_since
                      >= self.waiting_update_timeout):
                    self._announce(
                        "[SYS] 等待盒子更新推荐超时"
                        f"（{self.waiting_update_timeout:.0f}s），"
                        "解除消费标记并重新读取")
                    self.consumed.discard(action_key)
                    self._waiting_update_key = None
                    self._waiting_update_since = None
            else:
                self._waiting_update_key = None
                self._waiting_update_since = None
            current_frame = self.capture.capture(ocr_panel_ok=True)
            current_evidence = self.reader.read_frame(
                current_frame, self.capture.crop_recommendation)
            if (current_evidence.normalized_text
                    != evidence.normalized_text):
                return self._retry("recommendation_changed")
            validation = self.validator.validate(
                proposed, adapted, stable_frame, current_frame,
                current_evidence,
                fresh_state, fresh_revision, "PLAYER_TURN", self.consumed,
                self.stopped())
            if not validation.accepted:
                return self._retry(validation.code)
            adapted, key = validation.value
            # 执行日志写清楚“执行了什么”：适配层把描述放在纯数据字段
            # description 里（应用层不 import 适配层，只 getattr 读字符串）。
            if (
                self.box_ai
                and proposed.action in (
                    ActionKind.PLAY_CARD,
                    ActionKind.TRADE_CARD,
                    ActionKind.USE_LOCATION,
                )
                and getattr(adapted, "source_entity_id", None) is not None
            ):
                raw_lock_text = self._evidence_raw_text(proposed, current_evidence)
                self._locked_box_slot = (
                    proposed.turn_number,
                    proposed.normalized_instruction,
                    adapted.source_entity_id,
                    self.clock(),
                    raw_lock_text,
                )
                self._locked_box_slot_hit_at = None
            print(f"[执行] {self._execution_text(adapted, proposed)}")
            try:
                # next_attempts>0 表示未确认后的重试：通知执行层清理残余瞄准并切为点击-点击路径。
                result = self.controller.execute(
                    adapted.manual_action, fresh_state, retry_attempt=next_attempts
                )
            except TypeError:
                result = self.controller.execute(adapted.manual_action, fresh_state)
            if getattr(result, "cancelled", False):
                return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
            if not result.executed and not result.recovery_needed:
                return self._retry("execution_failed")
            if self.box_ai and result.executed:
                try:
                    from hpc_operator.telemetry.sample_library import record_box_step

                    record_box_step(
                        state=fresh_state,
                        proposed=proposed,
                        adapted=adapted,
                        phase=self._sample_phase_for_action(proposed),
                        box_mode=self._detect_box_mode(current_evidence),
                        store=self.sample_store,
                    )
                except Exception:
                    pass
            retryable_unconfirmed = proposed.action in (
                ActionKind.ASSEMBLE_CHOICE, ActionKind.USE_ABILITY)
            defer_consumption = retryable_unconfirmed
            if not defer_consumption:
                self.consumed.mark_consumed(key)
            if not result.executed:
                if defer_consumption:
                    return self._retry("execution_failed")
                self._set_pending(proposed, adapted, fresh_state, fresh_revision,
                                  attempts=next_attempts,
                                  before_evidence=current_evidence)
                return FlowStepResult(
                    FlowStepStatus.OBSERVE, "awaiting_action_confirmation")
            self._print_execution_result(result)
            self._unplayable_stall_key = None
            self._unplayable_stall_since = None
            if (
                self.box_ai
                and proposed.action == ActionKind.CHOOSE_DISCOVER
                and getattr(fresh_state, "discover_choice_count", None) in (1, 2, 3, 4)
            ):
                consumed_raw = self._evidence_raw_text(proposed, current_evidence)
                if consumed_raw:
                    self._consumed_discover_raws.add(
                        (proposed.turn_number, consumed_raw)
                    )
            # 本回合已经动过手：之后再出现的手牌增加都是“操作触发的抽牌”，
            # 不能再当成回合开始那张免费的。
            self._acted_this_turn = True
            # 操作结束后延时再开始下一轮截图+OCR（盒子更新面板留时间）。
            # 通过 controller.output 推送延时行，让浮窗底部计时表显示该延时。
            # 「活人感」开启时由 post_action_pause 接管（随机 0.5~3s + 鼠标悬停），
            # 此时不再叠加固定延时。把刚执行完的 action_kind 一起传过去：攻击之后
            # 就不再盯手牌，改看己方随从行（新挂点才收这个参数，老的照旧 0 参数调）。
            return self._finish_execution(
                proposed, adapted, current_frame, fresh_state, fresh_revision,
                next_attempts, check_recommendation=True,
                defer_consumption=defer_consumption, key=key,
                before_evidence=current_evidence,
            )
        except Exception as exc:
            code = f"{type(exc).__name__}:{exc}"
            if "card_not_playable:" in code and self.box_ai:
                cur_state = self._latest_state
                cur_turn = int(getattr(cur_state, "game_num_turns_in_play", 0) or 0)
                cur_rev = int(getattr(cur_state, "log_revision", 0) or 0)
                stall_key = (cur_turn, cur_rev, code)
                now = self.clock()
                if self._unplayable_stall_key != stall_key:
                    self._unplayable_stall_key = stall_key
                    self._unplayable_stall_since = now
                elif (
                    self._unplayable_stall_timeout_seconds > 0
                    and self._unplayable_stall_since is not None
                    and (now - self._unplayable_stall_since) >= self._unplayable_stall_timeout_seconds
                    and cur_state is not None
                    and getattr(cur_state, "is_my_turn", False)
                    and getattr(cur_state, "discover_choice_count", None) not in (1, 2, 3, 4)
                    and (allowed_action_kinds is None or ActionKind.END_TURN in allowed_action_kinds)
                ):
                    self._unplayable_stall_key = None
                    self._unplayable_stall_since = None
                    self._announce(
                        f"[兜底] 盒子连续 {self._unplayable_stall_timeout_seconds:.0f}s 推荐不可打出的手牌"
                        f"（{exc}），疑似状态不同步，主动结束回合避免烧绳惩罚。"
                    )
                    end_proposed = ProposedAction(
                        action_id=f"box-unplayable-endturn-{cur_rev}",
                        frame_id=f"box-unplayable-endturn-{cur_rev}",
                        created_at=time.time(),
                        turn_number=cur_turn,
                        log_revision=cur_rev,
                        raw_instruction="结束回合",
                        normalized_instruction="结束回合",
                        action=ActionKind.END_TURN,
                        semantic_confidence=1.0,
                    )
                    try:
                        end_adapted = self.adapter(end_proposed, cur_state)
                        print(f"[执行] {self._execution_text(end_adapted, end_proposed)}")
                        end_res = self.controller.execute(end_adapted.manual_action, cur_state)
                        if getattr(end_res, "cancelled", False):
                            return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
                        if end_res.executed:
                            self._print_execution_result(end_res)
                            self._acted_this_turn = True
                            return FlowStepResult(FlowStepStatus.EXECUTED, "card_not_playable_end_turn_fallback")
                    except Exception:
                        pass
            else:
                self._unplayable_stall_key = None
                self._unplayable_stall_since = None
            if "ability_auto_resolved:" in code:
                auto_key = code.split("ability_auto_resolved:", 1)[1].split()[0]
                now = self.clock()
                first = self._auto_ability_seen.get(auto_key)
                if first is None:
                    self._auto_ability_seen[auto_key] = now
                    self._announce(
                        "[推荐] 尤格-萨隆战吼会自动结束回合并随机放技能，"
                        "等待其自动结算完成。")
                if now - (first if first is not None else now) < _AUTO_ABILITY_QUIET_SECONDS:
                    self._box_progress_at = now
                    self._box_fail_streak = 0
                    return FlowStepResult(
                        FlowStepStatus.OBSERVE, "ability_auto_play")
            return self._retry(code)

    # ------------------------------------------------------------ 盒子失效兜底
    def _maybe_box_fallback(self, result, allowed_action_kinds=None):
        """盒子路径失败时，按阈值切本地兜底策略；盒子恢复后自动切回。

        触发条件（只看当前我方回合）：
          * 连续 RETRY 达到 fallback_fail_streak（兜底中只需 2 次，给盒子
            更新面板留一次机会）；
          * 或连续 fallback_stall_seconds 秒没有成功执行动作，且当前结果是
            RETRY / waiting_recommendation_update。

        绝不触发：本地模式、兜底关闭、对手回合、待确认动作、已停止、本回合
        本地兜底已连续失败 3 次。
        """
        if not (self.box_ai and self.fallback_enabled
                and self.fallback_planner is not None):
            return result
        if self.stopped():
            return result
        state = self._latest_state
        if state is None or is_timeline_choice(state):
            return result
        if not getattr(state, "is_my_turn", False):
            self._box_was_my_turn = False
            return result

        turn = getattr(state, "game_num_turns_in_play", None)
        if (not self._box_was_my_turn
                or self._box_progress_turn is _UNSET_TURN
                or turn != self._box_progress_turn):
            # 新我方回合：清零所有兜底计数，重新给盒子机会。
            self._box_was_my_turn = True
            self._box_progress_turn = turn
            self._box_progress_at = self.clock()
            self._box_fail_streak = 0
            self._fallback_active = False
            self._fallback_failures = 0
        if result.status is FlowStepStatus.EXECUTED:
            self._box_fail_streak = 0
            self._box_progress_at = self.clock()
            if self._fallback_active:
                self._fallback_active = False
                self._announce("[兜底] 盒子推荐恢复，切回盒子AI。")
            return result
        if (self._fallback_disabled_turn == turn
                and not (self._fallback_active
                         and self.pending_action is not None)):
            return result
        confirmed_pending = (
            self.pending_action is not None
            and getattr(self.pending_action, "phase", None)
            == "confirmed_waiting_update"
        )
        if self.pending_action is not None and not confirmed_pending:
            # 盒子自己执行的动作在待确认时继续等盒子，不抢。
            # 但兜底动作的待确认在盒子 OCR 失败时必须交给本地路径确认：
            # 盒子路径先读 OCR 再判 pending，OCR 失败时永远走不到确认逻辑，
            # 不接管的话本地动作会一直挂在 pending 上。
            if not (self._fallback_active
                    and result.status is FlowStepStatus.RETRY):
                return result
            reason = "本地兜底动作待确认，盒子仍不可用"
        else:
            reason = None
            if (result.status is FlowStepStatus.RETRY
                    and result.diagnostics != "stopped"):
                self._box_fail_streak += 1
                threshold = (2 if self._fallback_active
                             else self.fallback_fail_streak)
                if self._box_fail_streak >= threshold:
                    reason = f"连续 {self._box_fail_streak} 次未读到可执行推荐"

            stalled_seconds = self.clock() - self._box_progress_at
            stalled = (self.fallback_stall_seconds > 0
                       and stalled_seconds >= self.fallback_stall_seconds)
            if reason is None and stalled and (
                    result.status is FlowStepStatus.RETRY
                    or (result.status is FlowStepStatus.OBSERVE
                        and result.diagnostics in _FALLBACK_STALL_CODES)):
                reason = f"{stalled_seconds:.0f}s 没有成功执行盒子推荐"
        if reason is None:
            return result

        if confirmed_pending and self.pending_action is not None:
            self.consumed.mark_consumed(
                self._pending_consumed_key(self.pending_action))
            self._clear_pending()

        try:
            fallback_state, fallback_revision = self.state_supplier()
        except Exception as exc:
            self._announce(
                "[兜底] 读取最新战局失败，继续等盒子："
                f"{type(exc).__name__}: {exc}")
            return result
        self._remember_state(fallback_state, fallback_revision)
        if is_timeline_choice(fallback_state):
            return result
        self._fallback_active = True
        self._announce(
            f"[兜底] 盒子推荐失效（{reason}）→ 改用本地「"
            f"{self.fallback_strategy_name or '通用'}」策略。")
        fallback = self._run_local_step(
            fallback_state, fallback_revision, allowed_action_kinds,
            planner=self.fallback_planner)
        if fallback.status is FlowStepStatus.EXECUTED:
            self._box_progress_at = self.clock()
            self._box_fail_streak = 0
        elif fallback.status is FlowStepStatus.RETRY:
            self._fallback_failures += 1
            if self._fallback_failures >= 3:
                self._fallback_disabled_turn = turn
                self._announce(
                    "[兜底] 本地兜底连续失败，本回合不再接管，继续等盒子。")
        return fallback

    def _reset_choice_fallback(self) -> None:
        self._choice_fallback_key = None
        self._choice_fallback_since = 0.0
        self._choice_fallback_failures = 0
        self._choice_fallback_tries = 0

    def _maybe_box_choice_fallback(self, result, allowed_action_kinds=None):
        """盒子模式下当发现 / 拼装 / 时间线选择面板弹出但盒子推荐失败（如暂未适配当前版本）时，
        自动选择一个合法选项（拼装会自动点绿框 + 黄色「拼装」按钮），避免整回合卡死烧绳。"""
        if not (self.box_ai and self.box_choice_fallback_enabled):
            return result
        if self.stopped() or self.pending_action is not None:
            return result
        state = self._latest_state
        if state is None or not getattr(state, "is_my_turn", False):
            self._reset_choice_fallback()
            return result
        choice_count = getattr(state, "discover_choice_count", None)
        if choice_count not in (1, 2, 3, 4):
            self._reset_choice_fallback()
            return result
        if result.status is FlowStepStatus.EXECUTED:
            self._reset_choice_fallback()
            return result

        diag = str(getattr(result, "diagnostics", "") or "")
        if any(marker in diag for marker in _CHOICE_FALLBACK_BLOCK_MARKERS):
            return result

        is_unsupported = "box_recommendation_unsupported" in diag
        is_failed = (
            result.status is FlowStepStatus.RETRY
            or (
                result.status is FlowStepStatus.OBSERVE
                and diag in ("waiting_recommendation_update", "turn_not_ready", "stale_mulligan_recommendation")
            )
        )
        if not is_failed:
            return result

        choice_key = _choice_panel_key(state)
        now = self.clock()
        if self._choice_fallback_key != choice_key:
            self._choice_fallback_key = choice_key
            self._choice_fallback_since = now
            self._choice_fallback_failures = 0
            self._choice_fallback_tries = 0

        if self._choice_fallback_tries >= 8:
            return result

        self._choice_fallback_failures += 1
        elapsed = max(0.0, now - self._choice_fallback_since)
        if is_unsupported:
            ready = (
                self._choice_fallback_failures >= 2
                or elapsed >= self.box_choice_unsupported_seconds
            )
            reason_zh = "盒子提示推荐暂未适配当前版本"
        else:
            ready = (
                self._choice_fallback_failures >= self.box_choice_fallback_fail_streak
                and elapsed >= self.box_choice_fallback_seconds
            )
            reason_zh = f"连续 {self._choice_fallback_failures} 次未读到盒子选择推荐"
        if not ready:
            return result

        try:
            fresh_state, fresh_revision = self.state_supplier()
        except Exception:
            return result
        self._remember_state(fresh_state, fresh_revision)
        if self.stopped() or not getattr(fresh_state, "is_my_turn", False):
            self._reset_choice_fallback()
            return result
        fresh_count = getattr(fresh_state, "discover_choice_count", None)
        if _choice_panel_key(fresh_state) != choice_key:
            self._reset_choice_fallback()
            return result

        attempt_idx = self._choice_fallback_tries
        choices = dict(getattr(fresh_state, "general_choice_cards", None) or {})
        fresh_turn = int(getattr(fresh_state, "game_num_turns_in_play", 0) or 0)

        if is_timeline_choice(fresh_state):
            keep_slot = next(i for i, cid in choices.items() if cid == "TIME_000ta") + 1
            proposed = ProposedAction(
                action_id=f"box-choice-fallback-{fresh_revision}-{attempt_idx}",
                frame_id=f"box-choice-fallback-{fresh_revision}",
                created_at=time.time(),
                turn_number=fresh_turn,
                log_revision=fresh_revision,
                raw_instruction="维持",
                normalized_instruction=f"选择我方{keep_slot}号位卡牌",
                action=ActionKind.CHOOSE_DISCOVER,
                source=SlotRef("discover_slot", owner="friendly", index=keep_slot),
                semantic_confidence=1.0,
            )
            action_desc = "维持当前时间线"
        elif _is_assemble_choice_state(fresh_state):
            slot_1based = (attempt_idx % 4) + 1
            proposed = ProposedAction(
                action_id=f"box-choice-fallback-{fresh_revision}-{attempt_idx}",
                frame_id=f"box-choice-fallback-{fresh_revision}",
                created_at=time.time(),
                turn_number=fresh_turn,
                log_revision=fresh_revision,
                raw_instruction=f"拼装选择{slot_1based}号位",
                normalized_instruction=f"拼装选择{slot_1based}号位",
                action=ActionKind.ASSEMBLE_CHOICE,
                source=SlotRef("assemble_slot", owner="friendly", index=slot_1based),
                semantic_confidence=1.0,
            )
            action_desc = f"选择拼装第 {slot_1based} 号位并确认"
        else:
            source_cid = str(
                getattr(fresh_state, "general_choice_source_card_id", None) or ""
            ).strip()
            if source_cid in _ZOMBEAST_SOURCE_CARD_IDS:
                ranked_slots = _rank_zombeast_fallback_slots(choices, fresh_count)
                slot_1based = ranked_slots[attempt_idx % len(ranked_slots)]
            else:
                slot_1based = (attempt_idx % fresh_count) + 1
            proposed = ProposedAction(
                action_id=f"box-choice-fallback-{fresh_revision}-{attempt_idx}",
                frame_id=f"box-choice-fallback-{fresh_revision}",
                created_at=time.time(),
                turn_number=fresh_turn,
                log_revision=fresh_revision,
                raw_instruction=f"选择我方{slot_1based}号位卡牌",
                normalized_instruction=f"选择我方{slot_1based}号位卡牌",
                action=ActionKind.CHOOSE_DISCOVER,
                source=SlotRef("discover_slot", owner="friendly", index=slot_1based),
                semantic_confidence=1.0,
            )
            action_desc = f"选择第 {slot_1based}/{fresh_count} 号位选项"

        if allowed_action_kinds is not None and proposed.action not in allowed_action_kinds:
            return result

        try:
            adapted = self.adapter(proposed, fresh_state)
        except Exception as exc:
            self._choice_fallback_tries += 1
            self._choice_fallback_failures = 0
            self._choice_fallback_since = self.clock()
            self._announce(f"[兜底] 兜底选择适配失败（{type(exc).__name__}: {exc}），稍后重试。")
            return result

        self._choice_fallback_tries += 1
        self._choice_fallback_failures = 0
        self._choice_fallback_since = self.clock()
        self._announce(f"[兜底] {reason_zh}，执行{action_desc}以继续对局。")
        print(f"[执行] {self._execution_text(adapted, proposed)}")
        exec_res = self.controller.execute(adapted.manual_action, fresh_state)
        if getattr(exec_res, "cancelled", False):
            return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
        if not exec_res.executed and not exec_res.recovery_needed:
            return self._retry("choice_fallback_execution_failed")
        if self.box_ai and exec_res.executed:
            try:
                from hpc_operator.telemetry.sample_library import record_box_step

                record_box_step(
                    state=fresh_state,
                    proposed=proposed,
                    adapted=adapted,
                    phase="CHOICE",
                    box_mode=self._detect_box_mode(),
                    quality_tag="choice_fallback",
                    store=self.sample_store,
                )
            except Exception:
                pass
        self._print_execution_result(exec_res)
        self._acted_this_turn = True
        self._box_fail_streak = 0
        self._box_progress_at = self.clock()
        finished = self._finish_execution(
            proposed, adapted, None, fresh_state, fresh_revision,
            0, check_recommendation=False,
        )
        if finished.status is FlowStepStatus.EXECUTED:
            self._reset_choice_fallback()
        return finished

    # ------------------------------------------------------------ 本地策略路径
    def _wait_local_retry_backoff(self) -> bool:
        """分段睡到重试退避截止（可被停止信号打断）。返回 False 表示期间收到停止。"""
        while True:
            if self.stopped():
                return False
            remaining = self._local_retry_not_before - self.clock()
            if remaining <= 0:
                break
            clock_before = self.clock()
            wall_before = time.monotonic()
            self.sleep(min(remaining, 0.25))
            # 空 sleep 替身既不推进时钟也不消耗真实时间：直接结束等待，避免死循环
            if self.clock() == clock_before and time.monotonic() - wall_before < 0.01:
                break
        self._local_retry_not_before = 0.0
        return True

    def _run_local_step(self, state, revision, allowed_action_kinds,
                        planner=None):
        """本地卡组策略：search 出整回合最优，执行首步；不读推荐面板。

        `planner` 缺省用构造时的 planner（本地主模式）；兜底时显式传
        fallback_planner，执行链路完全复用。
        """
        planner = planner or self.planner
        if planner is None:
            return self._retry("local_strategy_unavailable")
        # 1) 待确认动作：只读日志后置条件，不跑搜索（搜索很贵，不能每 0.3s 一次）。
        pending = self.pending_action
        if pending is not None:
            confirmed = (
                revision > pending.before_revision
                and self._postcondition(
                    pending.postcondition, pending.before_state, state,
                    pending.source_entity_id, pending.target_entity_id)
            )
            if confirmed:
                print(f"[操作确认] {pending.instruction}")
                self._local_retry_key = None
                self._local_retry_count = 0
                self._local_retry_not_before = 0.0
                self._clear_pending()
            elif self.pending_timeout > 0 and self.clock() >= pending.deadline:
                if pending.attempts < self.max_pending_retries:
                    # 点击没被客户端处理：解除消费标记，等动画窗口过去后再重新搜索并重击。
                    self._local_retry_key = (
                        pending.turn_number, pending.instruction)
                    self._local_retry_count = pending.attempts + 1
                    # 退避：死亡/复生/战吼等客户端动画可持续十几秒，期间输入会被整段吞掉；
                    # 立刻重击只会连续撞在同一个动画窗口里（见 #28：英雄攻击 3 次重试
                    # 全部落在 18:54:18–18:54:34，而客户端到 18:54:37 才恢复响应）。
                    backoff = min(
                        self.pending_timeout * (2 ** self._local_retry_count),
                        max(self.pending_timeout * 4, 10.0),
                    )
                    self._local_retry_not_before = self.clock() + backoff
                    self.consumed.discard(self._pending_consumed_key(pending))
                    self._announce(
                        f"[SYS] 动作 {self.pending_timeout:.0f}s 未确认，"
                        f"{backoff:.0f}s 后重新执行（第 {self._local_retry_count} 次）")
                    self._clear_pending()
                    return FlowStepResult(
                        FlowStepStatus.OBSERVE, "awaiting_action_confirmation")
                # 已达重试上限仍未确认（常见于打不了的牌）：本回合拉黑跳过，避免卡死整回合。
                if (pending.action_kind != ActionKind.END_TURN
                        and pending.action_identity is not None):
                    self._blocked_local_actions.add(pending.action_identity)
                self._local_retry_key = None
                self._local_retry_count = 0
                self._local_retry_not_before = 0.0
                self.consumed.discard(self._pending_consumed_key(pending))
                self._announce(
                    f"[SYS] 动作连续 {pending.attempts + 1} 次未确认，"
                    f"本回合拉黑跳过：{pending.instruction}")
                try:
                    from hpc_operator.telemetry.sample_library import record_live_anomaly

                    record_live_anomaly(
                        "local_action_blacklisted",
                        f"动作连续 {pending.attempts + 1} 次未确认拉黑: {pending.instruction}",
                        turn=int(getattr(state, "game_num_turns_in_play", 0) or 0),
                        quality_tag="action_blacklisted",
                        store=self.sample_store,
                    )
                except Exception:
                    pass
                self._clear_pending()
                return FlowStepResult(
                    FlowStepStatus.OBSERVE, "awaiting_action_confirmation")
            else:
                return FlowStepResult(
                    FlowStepStatus.OBSERVE, "awaiting_action_confirmation")
        # 2) 重试退避：上次动作未确认时先等到退避截止，期间只观察不重击。
        if self._local_retry_not_before > 0.0:
            if not self._wait_local_retry_backoff():
                return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
            if self.pending_action is not None:
                return FlowStepResult(
                    FlowStepStatus.OBSERVE, "awaiting_action_confirmation")
            # 退避等待可能持续 6~12s：重读最新状态，避免基于过期盘面误规划或回合切换后误操作。
            state, revision = self.state_supplier()
            if (not getattr(state, "is_my_turn", False)
                    and getattr(state, "discover_choice_count", None)
                    not in (1, 2, 3, 4)):
                self._local_retry_key = None
                self._local_retry_count = 0
                return FlowStepResult(FlowStepStatus.OBSERVE, "opponent_turn")
        # 3) 搜索（把本回合的失败拉黑/预备实体/已动作信号带给搜索）。
        uses_fp_rebase = bool(
            getattr(planner, "supports_fingerprint_rebase", False)
            or getattr(planner, "is_interactive_agent", False)
        )
        if uses_fp_rebase:
            state, revision = self._wait_for_hand_animation()
            state, revision = self._wait_for_client_animation(state, revision)
            if self.stopped():
                return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
            if (not getattr(state, "is_my_turn", False)
                    and getattr(state, "discover_choice_count", None)
                    not in (1, 2, 3, 4)):
                return FlowStepResult(FlowStepStatus.OBSERVE, "opponent_turn")
        try:
            state.log_revision = revision
            state.blocked_action_keys = set(self._blocked_local_actions)
            state.prepared_entity_ids = set(self._prepared_entity_ids)
            state.acted_this_turn = self._acted_this_turn
        except Exception:
            pass
        box_note = None
        if self.joint:
            box_note = self._capture_box_recommendation(state, revision)
        try:
            actions, score = planner.plan(
                state, getattr(state, "my_last_mana", 0),
                stopped=self.stopped)
        except Exception as exc:
            self._announce(
                f"[SYS] 本地策略搜索失败：{type(exc).__name__}: {exc}")
            return self._retry("search_failed")
        if not actions:
            if getattr(planner, "is_waiting_animation", False):
                return FlowStepResult(
                    FlowStepStatus.OBSERVE, "waiting_client_animation"
                )
            if getattr(planner, "last_pending_agent", False):
                return FlowStepResult(
                    FlowStepStatus.OBSERVE, "waiting_agent_decision"
                )
            return self._retry("no_local_action")
        self.last_plan = {
            "turn": getattr(state, "game_num_turns_in_play", None),
            "score": score,
            "steps": [planner.describe(item) for item in actions],
        }
        chosen = actions[0]
        if self.joint:
            chosen = self._choose_joint_action(
                state, actions, score, box_note)
        print(f"[推荐] {chosen.normalized_instruction} 最佳评分 {score}")
        if (allowed_action_kinds is not None
                and chosen.action not in allowed_action_kinds):
            return FlowStepResult(FlowStepStatus.OBSERVE, "turn_not_ready")
        if chosen.action == ActionKind.MULLIGAN:
            return FlowStepResult(
                FlowStepStatus.OBSERVE, "stale_mulligan_recommendation")
        next_attempts = 0
        key = (chosen.turn_number, chosen.normalized_instruction)
        if self._local_retry_key == key:
            next_attempts = self._local_retry_count
        else:
            self._local_retry_key = None
            self._local_retry_count = 0
            self._local_retry_not_before = 0.0
        fresh_state, fresh_revision = self._wait_for_hand_animation()
        fresh_state, fresh_revision = self._wait_for_client_animation(
            fresh_state, fresh_revision
        )
        if self.stopped():
            return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
        if chosen.turn_number != fresh_state.game_num_turns_in_play:
            return self._retry("turn_changed")
        if revision != fresh_revision or chosen.log_revision != revision:
            fp_matcher = getattr(planner, "matches_submitted_fingerprint", None)
            if (
                uses_fp_rebase
                and callable(fp_matcher)
                and fp_matcher(fresh_state)
            ):
                revision = fresh_revision
                chosen = replace(chosen, log_revision=fresh_revision)
            else:
                return self._retry("revision_changed")
        if (not getattr(fresh_state, "is_my_turn", False)
                and getattr(fresh_state, "discover_choice_count", None)
                not in (1, 2, 3, 4)):
            return FlowStepResult(FlowStepStatus.OBSERVE, "opponent_turn")
        adapted = self.adapter(chosen, fresh_state)
        key = self.consumed.key_for(chosen, adapted)
        if self.consumed.contains(key):
            if self._repeat_allowed(chosen, fresh_state):
                self._note_repeat(chosen)
                self.consumed.discard(key)
            else:
                return FlowStepResult(FlowStepStatus.OBSERVE, "already_consumed")
        if (
            self._post_reset_choice_settle_pending
            and chosen.action == ActionKind.CHOOSE_DISCOVER
        ):
            self._post_reset_choice_settle_pending = False
            self._announce("[SYS] 回溯后发现面板展开中，等待 1.2s 动画落定后点击……")
            self.sleep(1.2)
            if self.stopped():
                return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
        print(f"[执行] {self._execution_text(adapted, chosen)}")
        try:
            # next_attempts>0 表示这是未确认后的重试：交给执行层换输入路径（点击-点击）。
            result = self.controller.execute(
                adapted.manual_action, fresh_state, retry_attempt=next_attempts)
        except TypeError:
            result = self.controller.execute(adapted.manual_action, fresh_state)
        if getattr(result, "cancelled", False):
            return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
        if not result.executed and not result.recovery_needed:
            print(f"[操作失败] {chosen.normalized_instruction}")
            self._record_local_failure(chosen, adapted)
            return self._retry("execution_failed")
        self._print_execution_result(result)
        self.consumed.mark_consumed(key)
        self._acted_this_turn = True
        if (chosen.action == ActionKind.TRADE_CARD
                and chosen.normalized_instruction.startswith("预备")
                and adapted.source_entity_id is not None):
            self._remember_prepared_card(chosen, adapted, fresh_state)
        return self._finish_execution(
            chosen, adapted, None, fresh_state, fresh_revision,
            next_attempts, check_recommendation=False,
        )

    def _finish_execution(self, proposed, adapted, before_frame, fresh_state,
                          fresh_revision, next_attempts, *,
                          check_recommendation, defer_consumption=False,
                          key=None, before_evidence=None):
        """执行后统一收尾：活人感/固定延时 → 抽牌记账 → 结果校验与 pending 挂载。"""
        paused = False
        if self.post_action_pause is not None and next_attempts == 0:
            try:
                if self._pause_takes_action_kind:
                    paused = bool(self.post_action_pause(proposed.action))
                else:
                    paused = bool(self.post_action_pause())
            except Exception:
                paused = False
        if not paused and self.post_action_delay:
            output = getattr(self.controller, "output", None)
            if output is not None:
                try:
                    output(
                        f"[SYS] 操作结束，延时 "
                        f"{self.post_action_delay:.1f}s 后继续")
                except Exception:
                    pass
            self.sleep(self.post_action_delay)
        if self.stopped():
            return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
        # 动作执行后立刻查一次手牌有没有变多（这个操作触发了抽牌）：
        # 查到了就按张数追加延时；还没写进日志就留到下一步再查。
        # 关闭该功能（0）时不做这次额外读取，保持原有节奏。
        if self.draw_extra_delay_per_card > 0:
            self._account_hand_entries(self.state_supplier()[0])
        verified = self._verify_result(
            proposed, adapted, before_frame, fresh_state, fresh_revision,
            check_recommendation=check_recommendation,
            before_evidence=before_evidence)
        if verified == ResultStatus.COMPLETED:
            if not check_recommendation:
                print(f"[操作确认] {proposed.normalized_instruction}")
            if defer_consumption and key is not None:
                self.consumed.mark_consumed(key)
            return FlowStepResult(FlowStepStatus.EXECUTED)
        if verified in (ResultStatus.WAITING_RECOMMENDATION,
                        ResultStatus.UNCONFIRMED):
            if defer_consumption and key is not None:
                if verified == ResultStatus.WAITING_RECOMMENDATION:
                    self.consumed.mark_consumed(key)
                    return FlowStepResult(
                        FlowStepStatus.OBSERVE,
                        "waiting_recommendation_update")
                if self.unconfirmed_retry_delay:
                    output = getattr(self.controller, "output", None)
                    if output is not None:
                        output(
                            "[SYS] 动作暂未确认，"
                            f"{self.unconfirmed_retry_delay:.1f}s 后重试")
                    self.sleep(self.unconfirmed_retry_delay)
                if self.stopped():
                    return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
                after_state, after_revision = self.state_supplier()
                if (after_revision > fresh_revision
                        and self._postcondition(
                            adapted.postcondition, fresh_state, after_state,
                            adapted.source_entity_id,
                            adapted.target_entity_id)):
                    self.consumed.mark_consumed(key)
                    return FlowStepResult(
                        FlowStepStatus.OBSERVE,
                        "waiting_recommendation_update")
                return self._retry("result_not_confirmed")
            self._set_pending(proposed, adapted, fresh_state, fresh_revision,
                              attempts=next_attempts,
                              before_evidence=before_evidence)
            return FlowStepResult(
                FlowStepStatus.OBSERVE,
                "waiting_recommendation_update"
                if verified == ResultStatus.WAITING_RECOMMENDATION
                else "awaiting_action_confirmation")
        return self._retry("result_not_confirmed")

    def _choose_joint_action(self, state, actions, score, box_note):
        """联合模式：本地整回合 vs 盒子首步（补齐）；返回最终采用的动作。"""
        plan = None
        try:
            plan = self.planner.joint_plan(state, actions, score, box_note)
        except Exception as exc:
            print(f"[WARN] [联合] 方案比较失败，改用本地：{type(exc).__name__}: {exc}")
        if plan is not None:
            self._note_joint(state, plan)
            if (getattr(state, "discover_choice_count", None) in (1, 2, 3, 4)
                    and box_note is not None
                    and box_note.action == ActionKind.CHOOSE_DISCOVER):
                # 菜单里唯一合法输入是“点哪个选项”，本地整回合比较无意义。
                print("[联合] 发现/选择菜单 → 采用 盒子选项")
                return box_note
            box = plan.get("box") or {}
            if plan.get("chosen") == "box" and box_note is not None:
                print(f"[联合] 本地 {(plan.get('local') or {}).get('score')} vs "
                      f"盒子 {box.get('score')} → 采用 盒子")
                return box_note
            if box:
                print(f"[联合] 本地 {(plan.get('local') or {}).get('score')} vs "
                      f"盒子 {box.get('score')} → 采用 本地")
        return actions[0]

    def _capture_box_recommendation(self, state, revision):
        """联合模式：顺手读一次盒子面板推荐（读不到不影响对局）。"""
        try:
            frame = self.capture.capture(ocr_panel_ok=True)
            evidence = self.reader.read_frame(
                frame, self.capture.crop_recommendation)
            if not getattr(evidence, "normalized_text", ""):
                return None
            proposed = self.parser.parse(
                evidence, state.game_num_turns_in_play, revision)
            if self._locked_box_slot is not None and (
                proposed.turn_number, proposed.normalized_instruction
            ) != self._locked_box_slot[:2]:
                self._locked_box_slot = None
                self._locked_box_slot_hit_at = None
            if proposed.action == ActionKind.MULLIGAN:
                return None
            return proposed
        except Exception as exc:
            if not self._box_note_warned:
                self._box_note_warned = True
                print(f"[联合] 盒子推荐读取失败（不影响对局）："
                      f"{type(exc).__name__}: {exc}")
            return None

    def _note_joint(self, state, plan):
        """记一个联合模式决策点（每局汇总，对局结束写 ai.txt）。"""
        try:
            key = (int(getattr(state, "game_num_turns_in_play", 0) or 0),
                   int(getattr(state, "log_revision", 0) or 0))
        except (TypeError, ValueError):
            return
        if key in self._joint_seen:
            return
        self._joint_seen.add(key)
        plan = plan or {}
        if plan.get("diff"):
            self._joint_stats["diff"] += 1
        outcome = plan.get("outcome") or "same"
        if outcome not in self._joint_stats:
            outcome = "same"
        self._joint_stats[outcome] += 1

    def _joint_battle_name(self):
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return f"{stamp}_{self.strategy_name}" if self.strategy_name else stamp

    def flush_joint_log(self):
        """把本局联合模式小结追加到仓库根目录 ai.txt；没有数据返回 None。"""
        counts = dict(self._joint_stats)
        total = counts["local"] + counts["box"] + counts["same"]
        if total <= 0:
            return None
        line = (f"{self._joint_battle_name()}"
                f" | 打法差异 {counts['diff']} 次"
                f" | 本地胜出 {counts['local']} 次"
                f" | 盒子胜出 {counts['box']} 次"
                f" | 差不多 {counts['same']} 次"
                f" | 共 {total} 个决策点")
        try:
            from hpc_operator.paths import resolve_runtime_dir as _resolve_runtime_dir
            path = _resolve_runtime_dir() / "ai.txt"
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except Exception as exc:
            print(f"[WARN] [联合] 写 ai.txt 失败（不影响对局）："
                  f"{type(exc).__name__}: {exc}")
            return None
        self._joint_stats = {"diff": 0, "local": 0, "box": 0, "same": 0}
        self._joint_seen.clear()
        print(f"[联合] {line}")
        return line

    @staticmethod
    def _slot_identity(slot):
        if slot is None:
            return ""
        return f"{slot.kind}:{slot.owner or ''}:{slot.index or ''}"

    def _action_identity(self, proposed, adapted):
        """同一动作的去重键：动作类型 + 实体（或位置）+ 目标。"""
        source_entity_id = (
            (getattr(adapted, "source_entity_id", None)
             if adapted is not None else None)
            or getattr(proposed, "entity_id", None))
        target_entity_id = (
            (getattr(adapted, "target_entity_id", None)
             if adapted is not None else None)
            or getattr(proposed, "target_entity_id", None))
        source_key = (str(source_entity_id) if source_entity_id
                      else self._slot_identity(proposed.source))
        target_key = (str(target_entity_id) if target_entity_id
                      else self._slot_identity(proposed.target))
        return (proposed.action.value, source_key, target_key,
                getattr(proposed, "choice_card_id", None) or "")

    def _record_local_failure(self, proposed, adapted):
        """同一动作连续失败 6 次后本回合跳过（等动画播完再重试的兜底）。"""
        identity = self._action_identity(proposed, adapted)
        attempts = self._failed_local_actions.get(identity, 0) + 1
        self._failed_local_actions[identity] = attempts
        if attempts >= 6 and identity not in self._blocked_local_actions:
            self._blocked_local_actions.add(identity)
            print(f"[兜底] 相同动作连续失败 {attempts} 次，本回合跳过："
                  f"{proposed.normalized_instruction}")
        return attempts

    def _remember_prepared_card(self, proposed, adapted, before_state):
        """记住预备后的手牌实体（Power.log 可能换新 entity id）。"""
        source_id = str(adapted.source_entity_id)
        before_card = next(
            (card for card in before_state.my_hand_cards
             if str(getattr(card, "entity_id", "")) == source_id), None)
        if before_card is None:
            self._prepared_entity_ids.add(source_id)
            return
        try:
            expected_cost = max(
                0, int(before_card.current_cost)
                - int(before_state.my_last_mana) - 1)
        except (TypeError, ValueError, AttributeError):
            expected_cost = None
        after_state, _ = self.state_supplier()
        after_cards = list(getattr(after_state, "my_hand_cards", ()) or ())
        if any(str(getattr(card, "entity_id", "")) == source_id
               for card in after_cards):
            self._prepared_entity_ids.add(source_id)
            return
        old_ids = {str(getattr(card, "entity_id", ""))
                   for card in before_state.my_hand_cards}
        candidates = [
            card for card in after_cards
            if getattr(card, "card_id", None)
            == getattr(before_card, "card_id", None)
            and str(getattr(card, "entity_id", "")) not in old_ids
            and (expected_cost is None
                 or getattr(card, "current_cost", None) == expected_cost)
        ]
        if len(candidates) == 1:
            self._prepared_entity_ids.add(
                str(getattr(candidates[0], "entity_id", "")))
        else:
            self._prepared_entity_ids.add(source_id)

    def _wait_for_client_animation(
        self,
        state,
        revision,
        *,
        max_wait: float = 4.5,
        settle_after_block: float = 0.25,
    ):
        """Wait briefly for PowerTaskList client animations (deathrattle/reborn/attack) to settle.

        No-op when ``has_task_list_stream`` is False (legacy logs / unit-test mocks).
        Bounded by ``max_wait`` and interruptible by ``self.stopped()`` so a turn can never stall.
        """
        if not getattr(state, "has_task_list_stream", False):
            return state, revision
        stopped = getattr(self, "stopped", lambda: False)
        started = self.clock()
        waited = False
        while True:
            if stopped():
                return state, revision
            remaining = max_wait - (self.clock() - started)
            if remaining <= 0.0:
                break
            if getattr(state, "client_animation_busy", False):
                step = min(0.15, remaining)
            else:
                last_end = float(getattr(state, "client_animation_last_end_at", 0.0) or 0.0)
                if last_end > 0.0 and settle_after_block > 0.0:
                    since_end = self.clock() - last_end
                    if 0.0 <= since_end < settle_after_block:
                        step = min(settle_after_block - since_end, remaining)
                    else:
                        break
                else:
                    break
            clock_before = self.clock()
            wall_before = time.monotonic()
            self.sleep(step)
            waited = True
            if self.clock() == clock_before and time.monotonic() - wall_before < 0.01:
                break
            state, revision = self.state_supplier()
        if waited:
            self._remember_state(state, revision)
        return state, revision

    def _wait_for_hand_animation(self):
        """等待手牌入场动画完成，再取最新状态做校验（上游性能调优逻辑）。"""
        stopped = getattr(self, "stopped", lambda: False)
        while True:
            if stopped():
                state, revision = self.state_supplier()
                self._remember_state(state, revision)
                return state, revision
            state, revision = self.state_supplier()
            self.hand_animation_delay.observe(
                getattr(state, "hand_entry_count", 0))
            remaining = self.hand_animation_delay.remaining()
            if remaining <= 0:
                self._remember_state(state, revision)
                return state, revision
            self.sleep(remaining)
            if stopped():
                state, revision = self.state_supplier()
                self._remember_state(state, revision)
                return state, revision

    # -------------------------------------------------- 抽牌额外延时（回合内抽牌）
    @staticmethod
    def _hand_entry_count(state):
        """手牌入场计数（Power.log 里 ZONE→HAND 的累计次数）。"""
        try:
            return int(getattr(state, "hand_entry_count", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def _account_hand_entries(self, state):
        """我方回合手牌变多 = 抽到牌 → 每张追加「抽牌额外延时」。

        规则（按需求）：
          * 每回合开始那一下的常规抽 1 张不算（本回合我方还没动作过时让掉 1 张）；
          * 同一回合里再多抽的（开局一次抽 2 张）算；
          * 回合内任何操作触发的抽牌，每张都算。
        对手回合的抽牌不归我们延时；换局导致计数清零时重新开始记账。
        该功能关闭（0 秒/张）时直接不记账。
        """
        if self.draw_extra_delay_per_card <= 0:
            return 0
        self._handle_game_reset_if_needed(state)
        count = self._hand_entry_count(state)
        previous = self._seen_entry_count
        self._seen_entry_count = count

        turn = getattr(state, "game_num_turns_in_play", None)
        if self._entry_turn is _UNSET_TURN or turn != self._entry_turn:
            # 新回合（或新的一局）：免费那张与“本回合动作记录”都重新开始。
            self._entry_turn = turn
            self._entry_turn_exempt_used = False
            self._acted_this_turn = False

        if previous is None or count == previous:
            return 0
        if count < previous:                     # 换局/计数清零
            return 0
        if not getattr(state, "is_my_turn", False):
            return 0

        gained = count - previous
        if not self._entry_turn_exempt_used and not self._acted_this_turn:
            # 我方本回合还没动作过 → 这次增加是回合开始的常规抽牌，让掉 1 张。
            self._entry_turn_exempt_used = True
            gained -= 1
        if gained <= 0:
            return 0
        extra = gained * self.draw_extra_delay_per_card
        if extra <= 0:
            return gained
        self._announce(f"[SYS] 抽到 {gained} 张牌，额外延时 {extra:.1f}s 后继续")
        self.sleep(extra)
        return gained

    def _announce(self, text):
        """把延时说明打到控制台与浮窗（浮窗按「延时」关键字收）。

        只走**一个**通道：ManualController.output 默认就是 print，而 web_ui 用
        _TeeStream 把 stdout 转进 _log → log_overlay.push。原来 print + output
        各推一次，同一行会在浮窗里出现两条完全一样的日志（抽牌额外延时实测）。
        """
        output = getattr(self.controller, "output", None)
        if output is not None:
            try:
                output(text)
            except Exception:
                pass
            return
        try:
            print(text)
        except Exception:
            pass

    @staticmethod
    def _execution_text(adapted, proposed):
        """执行日志里“执行了什么”：适配描述优先，缺失时退回推荐原文。

        应用层不 import 适配层（分层约束），只 getattr 读纯数据字段；旧测试
        注入的动作对象没有 description 时同样走兜底。
        """
        description = str(getattr(adapted, "description", "") or "")
        return description or str(
            getattr(proposed, "normalized_instruction", "") or "")

    @staticmethod
    def _print_execution_result(result):
        """点击成功后补一行执行结果（``message`` 为空则不打印）。"""
        if not getattr(result, "executed", False):
            return
        message = str(getattr(result, "message", "") or "")
        if message:
            print(f"[SYS] 执行结果：{message}")

    def _frame_for(self, frame_id):
        # Capture implementations may retain the stable reader's current frame.
        current = getattr(self.capture, "last_frame", None)
        if current is not None and current.frame_id == frame_id:
            return current
        # Tests and simple suppliers can provide a fresh identity-equivalent frame.
        return type("FrameProxy", (), {
            "frame_id": frame_id, "desktop_size": (1920, 1080), "dpi": 96,
            "window_handle": 1, "foreground": True, "panel_visible": True,
        })()

    def _verify_result(self, proposed, adapted, before_frame, before_state,
                       before_revision, check_recommendation=True,
                       before_evidence=None):
        """Check the result once right after executing; no timeout waiting.

        A changed recommendation text confirms completion. A discover
        action or a satisfied log postcondition waits for the next
        recommendation. Anything else is UNCONFIRMED and must not be replayed
        before new evidence authorizes another attempt.

        本地策略路径没有推荐面板可读，`check_recommendation=False` 只看日志。
        """
        before_instruction = proposed.normalized_instruction
        before_raw = self._evidence_raw_text(proposed, before_evidence)
        after_state, after_revision = self.state_supplier()
        log_changed = (after_revision > before_revision
                       and self._postcondition(
                           adapted.postcondition, before_state, after_state,
                           adapted.source_entity_id,
                           adapted.target_entity_id))
        if not log_changed:
            # 点击后 Power.log 常晚 0.5~2s 才落盘：先等一小段证据再判“未确认”。
            # 以前立刻判 UNCONFIRMED 会把它当成“点丢了”，3s 后重击同一条推荐
            # （2026-11-13 长跑 145 次、占执行 22%，每次多花约 5.6s，还存在
            # 重复点击/误操作风险）。复用 _retry 里同样的 0.8s，不新增延时参数。
            after_state, after_revision = self._refresh_before_retry(
                before_revision, timeout=0.8, announce=False)
            log_changed = (after_revision > before_revision
                           and self._postcondition(
                               adapted.postcondition, before_state, after_state,
                               adapted.source_entity_id,
                               adapted.target_entity_id))
        recommendation_changed = False
        if check_recommendation:
            try:
                after_frame = self.capture.capture(ocr_panel_ok=True)
                dom_mode = (
                    not getattr(after_frame, "exact_hash", "")
                    and not getattr(before_frame, "exact_hash", "")
                )
                if after_frame.exact_hash != before_frame.exact_hash or dom_mode:
                    supplied = False
                    def frame_supplier():
                        nonlocal supplied
                        if not supplied:
                            supplied = True
                            return after_frame
                        return self.capture.capture(ocr_panel_ok=True)
                    after_evidence = self.reader.read(
                        frame_supplier, self.capture.crop_recommendation)
                    if after_evidence.normalized_text != before_instruction:
                        recommendation_changed = True
                    elif (
                        log_changed
                        and proposed.action in (
                            ActionKind.CHOOSE_DISCOVER,
                            ActionKind.ASSEMBLE_CHOICE,
                        )
                    ):
                        after_raw = self._raw_text_from_evidence(after_evidence)
                        if before_raw and after_raw and after_raw != before_raw:
                            recommendation_changed = True
            except Exception:
                recommendation_changed = False
        if not check_recommendation:
            return (ResultStatus.COMPLETED if log_changed
                    else ResultStatus.UNCONFIRMED)
        same_open_modal_choice = (
            not log_changed
            and proposed.action in (
                ActionKind.CHOOSE_DISCOVER,
                ActionKind.ASSEMBLE_CHOICE,
            )
            and getattr(before_state, "discover_choice_count", None) in (1, 2, 3, 4)
            and bool(getattr(before_state, "general_choice_entity_ids", None))
            and _choice_panel_key(before_state) == _choice_panel_key(after_state)
        )
        if recommendation_changed and not same_open_modal_choice:
            return ResultStatus.COMPLETED
        if proposed.action in (ActionKind.TIMELINE_UNDO,
                               ActionKind.TIMELINE_KEEP):
            # 回溯/维持只影响 HSAng 侧 UI，不改动 Power.log：面板文本变了才算
            # 完成；没变也不能立刻 RETRY 重击（会二次撤销/误操作）。返回
            # WAITING 让上层标记已消费并等待盒子更新推荐。
            return ResultStatus.WAITING_RECOMMENDATION
        if proposed.action == ActionKind.ASSEMBLE_CHOICE:
            # 拼装点击发出后若日志和面板都没变化，说明四选一没点中；
            # 交给上层延时后重试。
            return (ResultStatus.WAITING_RECOMMENDATION if log_changed
                    else ResultStatus.UNCONFIRMED)
        if proposed.action == ActionKind.CHOOSE_DISCOVER:
            return ResultStatus.WAITING_RECOMMENDATION
        if proposed.action == ActionKind.SELECT_TARGET:
            # 选项结算后的“点目标”：点一下游戏就会继续结算，面板文本可能
            # 稍后才更新。和发现一样先 WAITING，避免同一目标被连续重点。
            return ResultStatus.WAITING_RECOMMENDATION
        if proposed.action == ActionKind.USE_ABILITY:
            # 古神技能：结算一定有日志痕迹（伤害/召唤/加 Buff/扣蓝）。
            # 日志一点没动也只能进入待确认；日志动了就当已发动并等盒子更新。
            # 没看到日志就先延时重试；看到日志才算已发动。
            return (ResultStatus.WAITING_RECOMMENDATION if log_changed
                    else ResultStatus.UNCONFIRMED)
        if log_changed:
            return ResultStatus.WAITING_RECOMMENDATION
        return ResultStatus.UNCONFIRMED

    def _box_slot_entity_changed(self, proposed, adapted, evidence=None) -> bool:
        """Prevent replaying a stale box slot instruction onto a newly shifted card.

        Releases automatically when:
          1. Box's raw recommendation text (including card name) has explicitly changed; OR
          2. Both the post-execution grace window (3.5s) and post-shift settle window (1.5s)
             have elapsed while Box still stably recommends the same slot, avoiding an
             infinite deadlock when the newly shifted card is legitimately the next play.
        """
        if not self.box_ai or self._locked_box_slot is None:
            return False
        if proposed.action not in (
            ActionKind.PLAY_CARD,
            ActionKind.TRADE_CARD,
            ActionKind.USE_LOCATION,
        ):
            return False
        lock_turn, lock_instr, lock_entity, locked_at, lock_raw = self._locked_box_slot
        if (proposed.turn_number, proposed.normalized_instruction) != (
            lock_turn,
            lock_instr,
        ):
            return False
        if lock_entity is None:
            return False
        if getattr(adapted, "source_entity_id", None) == lock_entity:
            return False
        cur_raw = self._evidence_raw_text(proposed, evidence)
        if lock_raw and cur_raw and cur_raw != lock_raw:
            self._locked_box_slot = None
            self._locked_box_slot_hit_at = None
            return False
        now = self.clock()
        if self._locked_box_slot_hit_at is None:
            self._locked_box_slot_hit_at = now
        if (
            (now - locked_at) >= self._box_slot_lock_grace_seconds
            and (now - self._locked_box_slot_hit_at) >= self._box_slot_lock_settle_seconds
        ):
            self._locked_box_slot = None
            self._locked_box_slot_hit_at = None
            self._announce(
                "[SYS] 槽位防连击保护期已过，盒子仍稳定推荐同号位新牌，继续执行"
            )
            return False
        return True

    @staticmethod
    def _find_entity_in_state(state, entity_id):
        if state is None or entity_id is None:
            return None
        target_id = str(entity_id)
        for attr in ("my_hand_cards", "my_minions", "my_locations"):
            for entry in getattr(state, attr, None) or ():
                if str(getattr(entry, "entity_id", None)) == target_id:
                    return entry
        hero = getattr(state, "my_hero", None)
        if hero is not None and str(getattr(hero, "entity_id", None)) == target_id:
            return hero
        return None

    def _pending_already_effective_fallback(self, pending, fresh_state) -> bool:
        """Non-revision idempotency checks before replaying an unconfirmed click."""
        if fresh_state is None:
            return False
        if not getattr(fresh_state, "is_my_turn", True):
            return True
        cur_turn = getattr(fresh_state, "game_num_turns_in_play", None)
        if cur_turn is not None and cur_turn != pending.turn_number:
            return True
        if pending.postcondition == "hand_card_left" and pending.source_entity_id is not None:
            hand = getattr(fresh_state, "my_hand_cards", None) or ()
            if all(str(getattr(c, "entity_id", None)) != str(pending.source_entity_id) for c in hand):
                return True
        if pending.postcondition == "forge_card_changed":
            if self._postcondition(
                "forge_card_changed",
                pending.before_state,
                fresh_state,
                pending.source_entity_id,
                pending.target_entity_id,
            ):
                return True
        if pending.action_kind == ActionKind.ATTACK and pending.source_entity_id is not None:
            before_ent = self._find_entity_in_state(pending.before_state, pending.source_entity_id)
            cur_ent = self._find_entity_in_state(fresh_state, pending.source_entity_id)
            if before_ent is not None and cur_ent is None:
                return True
            if before_ent is not None and cur_ent is not None:
                before_atk = int(getattr(before_ent, "num_attacks_this_turn", 0) or 0)
                cur_atk = int(getattr(cur_ent, "num_attacks_this_turn", 0) or 0)
                if cur_atk > before_atk:
                    return True
        return False

    @staticmethod
    def _board_entry(state, source):
        """按盒子号位（1 基，随从+地标按 zone_pos 排序）取己方场上的实体。"""
        if getattr(source, "kind", None) != "board_slot":
            return None
        index = getattr(source, "index", 0) or 0
        entries = (list(getattr(state, "my_minions", ()) or ())
                   + list(getattr(state, "my_locations", ()) or ()))
        entries.sort(key=lambda entry: getattr(entry, "zone_pos", 0) or 0)
        if not 1 <= index <= len(entries):
            return None
        return entries[index - 1]

    @classmethod
    def _attack_source_available(cls, proposed, state) -> bool:
        """同一条攻击推荐又出现时，日志里的攻击者还能不能再打一次。

        风怒随从第一击后 EXHAUSTED 仍是 0（第二击才置 1，实测 2026-10-31
        Power.log：影焰猎豹第一击只写 NUM_ATTACKS_THIS_TURN=1，第二击才写
        EXHAUSTED=1），盒子在两次攻击之间给的是同一行推荐。
        """
        source = getattr(proposed, "source", None)
        if getattr(source, "kind", None) == "hero":
            hero = getattr(state, "my_hero", None)
            return hero is not None and getattr(hero, "exhausted", 1) == 0
        entry = cls._board_entry(state, source)
        if entry is None:
            return False
        target = getattr(proposed, "target", None)
        if getattr(target, "kind", None) == "hero":
            ready = getattr(entry, "exhausted", 1) == 0
        else:
            ready = (getattr(entry, "exhausted", 1) == 0
                     or bool(getattr(entry, "attackable_by_rush", 0)))
        wf = int(getattr(entry, "windfury", 0) or 0)
        attacks_allowed = 4 if wf >= 2 else (2 if wf == 1 else 1)
        attacks_done = int(getattr(entry, "num_attacks_this_turn", 0) or 0)
        return (ready
                and attacks_done < attacks_allowed
                and not getattr(entry, "frozen", 0)
                and not getattr(entry, "cant_attack", 0)
                and not getattr(entry, "dormant", 0))

    @classmethod
    def _ability_source_available(cls, proposed, state) -> bool:
        """古神本体（克苏恩，帝国之眼）每回合最多激活 2 次技能。

        第一次技能后盒子会给同一行推荐，第二次点完就不能再点了。
        """
        entry = cls._board_entry(state, getattr(proposed, "source", None))
        if entry is None:
            return False
        return getattr(entry, "ability_uses_turn", 0) < 2

    @staticmethod
    def _repeat_key(proposed) -> tuple:
        source = getattr(proposed, "source", None)
        target = getattr(proposed, "target", None)
        return (
            proposed.turn_number,
            proposed.normalized_instruction,
            getattr(source, "kind", None),
            getattr(source, "index", None),
            getattr(target, "kind", None),
            getattr(target, "index", None),
        )

    def _repeat_allowed(self, proposed, state) -> bool:
        """同一条推荐能不能马上再执行一次。

        只在“上一步确实生效”（confirmed）时才会问这个问题：盒子把同一行推荐
        又给一遍，说明它还要再做一次（风怒第二击、连续打同一号位、古神技能
        两次），不是动作已完成。只放行“再做一次一定还是同一个动作”的类型：
        攻击要求攻击者还能出手、古神技能要求本回合还有次数；面板/手势类动作
        （结束回合、发现、拼装、选目标…）重复执行容易点空，交给原有的超时重试。
        """
        if self._repeat_turn != proposed.turn_number:
            self._repeat_turn = proposed.turn_number
            self._repeat_counts = {}
        if proposed.action == ActionKind.ATTACK:
            if not self._attack_source_available(proposed, state):
                return False
        elif proposed.action in (ActionKind.USE_ABILITY,
                                 ActionKind.USE_MINION_ABILITY):
            if not self._ability_source_available(proposed, state):
                return False
        elif proposed.action == ActionKind.USE_HERO_POWER:
            powers = list(getattr(state, "my_hero_powers", ()) or ())
            if not powers and getattr(state, "my_hero_power", None) is not None:
                powers = [state.my_hero_power]
            wanted_eid = getattr(proposed, "entity_id", None)
            if wanted_eid is not None:
                matched = [
                    p for p in powers
                    if str(getattr(p, "entity_id", "")) == str(wanted_eid)
                ]
                powers = matched or powers
            if not any(getattr(p, "exhausted", 1) == 0 for p in powers):
                return False
        elif proposed.action == ActionKind.USE_LOCATION:
            entry = self._board_entry(state, getattr(proposed, "source", None))
            if (entry is None
                    or getattr(entry, "action_cooldown", 0) != 0
                    or getattr(entry, "exhausted", 0) != 0):
                return False
        elif proposed.action in (ActionKind.PLAY_CARD,
                                 ActionKind.TRADE_CARD):
            wanted_eid = getattr(proposed, "entity_id", None)
            if wanted_eid is not None:
                hand = getattr(state, "my_hand_cards", ()) or ()
                if not any(str(getattr(c, "entity_id", "")) == str(wanted_eid)
                           for c in hand):
                    return False
        else:
            return False
        return self._repeat_counts.get(
            self._repeat_key(proposed), 0) < _MAX_IDENTICAL_REPEATS

    def _note_repeat(self, proposed) -> None:
        key = self._repeat_key(proposed)
        self._repeat_counts[key] = self._repeat_counts.get(key, 0) + 1

    @staticmethod
    def _matches_pending(pending, proposed) -> bool:
        """当前读取到的推荐是不是待确认的那一条（同回合、同指令）。"""
        return (pending is not None
                and pending.turn_number == proposed.turn_number
                and pending.instruction == proposed.normalized_instruction)

    @staticmethod
    def _pending_consumed_key(pending) -> tuple:
        """与 ConsumedActionStore.key_for 同构，用来在重试前解除消费标记。"""
        return consumed_key(
            pending.turn_number,
            pending.instruction,
            pending.source_entity_id,
            pending.target_entity_id,
            pending.postcondition,
            pending.choice_option_identity,
        )

    def _canonical_raw_text(self, text) -> str:
        raw = str(text or "").strip()
        if not raw:
            return ""
        ref_fn = getattr(self.parser, "reference_a_text", None)
        if callable(ref_fn):
            try:
                sliced = str(ref_fn(raw) or "").strip()
                if sliced:
                    return sliced
            except Exception:
                pass
        return raw

    def _raw_text_from_evidence(self, evidence) -> str:
        if evidence is None:
            return ""
        for attr in ("text", "raw_text", "normalized_text"):
            val = getattr(evidence, attr, None)
            if val:
                return self._canonical_raw_text(val)
        return ""

    def _evidence_raw_text(self, proposed, evidence=None) -> str:
        """提取含卡名行的规范化推荐原文（Box DOM/OCR/测试桩共用同一口径）。"""
        prop_raw = str(getattr(proposed, "raw_instruction", "") or "").strip()
        prop_norm = str(getattr(proposed, "normalized_instruction", "") or "").strip()
        if prop_raw and prop_raw != prop_norm:
            return self._canonical_raw_text(prop_raw)
        if evidence is not None:
            for attr in ("text", "raw_text"):
                val = getattr(evidence, attr, None)
                if val:
                    return self._canonical_raw_text(val)
        return self._canonical_raw_text(prop_raw or prop_norm)

    @staticmethod
    def _pending_choice_advanced(pending, fresh_state) -> bool:
        """判断已确认的发现/拼装动作是否推进到了下一层选择面板（如僵尸兽二选）或选目标态。"""
        if pending.action_kind not in (
            ActionKind.CHOOSE_DISCOVER,
            ActionKind.ASSEMBLE_CHOICE,
        ):
            return False
        if getattr(fresh_state, "discover_choice_count", None) in (1, 2, 3, 4):
            before_eids = getattr(pending.before_state, "general_choice_entity_ids", None) or {}
            after_eids = getattr(fresh_state, "general_choice_entity_ids", None) or {}
            if before_eids and after_eids and before_eids != after_eids:
                return True
            before_seq = int(getattr(pending.before_state, "general_choice_seq", 0) or 0)
            after_seq = int(getattr(fresh_state, "general_choice_seq", 0) or 0)
            if after_seq > before_seq > 0:
                return True
        if (
            pending.action_kind == ActionKind.CHOOSE_DISCOVER
            and getattr(fresh_state, "target_choice_id", None) is not None
        ):
            return True
        return False

    def _set_pending(self, proposed, adapted, before_state, before_revision,
                     attempts=0, *, before_evidence=None):
        self.pending_action = PendingRecommendationAction(
            instruction=proposed.normalized_instruction,
            turn_number=proposed.turn_number,
            action_kind=proposed.action,
            source_entity_id=adapted.source_entity_id,
            target_entity_id=adapted.target_entity_id,
            postcondition=adapted.postcondition,
            before_state=before_state,
            before_revision=before_revision,
            attempts=attempts,
            deadline=self.clock() + self.pending_timeout,
            choice_option_identity=choice_option_identity(adapted),
            action_identity=self._action_identity(proposed, adapted),
            raw_instruction=self._evidence_raw_text(proposed, before_evidence),
        )

    def _clear_pending(self):
        self.pending_action = None

    def invalidate_for_manual_intervention(self) -> None:
        """Drop stale pending/cached recommendations after a manual player action."""
        self.pending_action = None
        self.waiting_instruction = None
        self.waiting_panel_hash = None
        self.waiting_action_kind = None
        self._locked_box_slot = None
        self._locked_box_slot_hit_at = None
        self._unplayable_stall_key = None
        self._unplayable_stall_since = None
        self._stale_choice_stall_key = None
        self._stale_choice_stall_since = None
        clear_reader = getattr(self.reader, "clear_cache", None)
        if callable(clear_reader):
            try:
                clear_reader()
            except Exception:
                pass
        clear_planner = getattr(self.planner, "clear_cache", None)
        if callable(clear_planner):
            try:
                clear_planner()
            except Exception:
                pass

    def _release_unreadable_pending(self) -> bool:
        """盒子面板读不到时，解除会把本地兜底挡死的 pending。

        正常路径先读面板再判 pending：读失败直接 RETRY，pending 既不确认也
        不超时。只要它还挂着，``_maybe_box_fallback`` 的"盒子待确认动作"守卫
        就一直返回（那是 R18J 防本地动作抢盒子的保护，不能整体放开），于是
        盒子一时读不到推荐就整回合不动，直到烧绳把回合收走。

        只解除两种有依据的情况，其余原样保留（不猜、不伪造确认）：
          * 日志已证明生效：revision 前进且后置条件成立 → 记成已消费；
          * 已经过了确认超时且没有生效证据 → 与「动作 3s 未确认」同语义。

        返回 True 表示这次真的解除了挂起（调用方据此决定 RETRY 还是继续
        OBSERVE）。
        """
        pending = self.pending_action
        if pending is None:
            return False
        try:
            state, revision = self.state_supplier()
        except Exception:
            return False
        confirmed = (revision > pending.before_revision
                     and self._postcondition(
                         pending.postcondition, pending.before_state, state,
                         pending.source_entity_id, pending.target_entity_id))
        timed_out = (self.pending_timeout > 0
                     and self.clock() >= pending.deadline)
        if not confirmed and not timed_out:
            return False
        self._remember_state(state, revision)
        if confirmed:
            self.consumed.mark_consumed(self._pending_consumed_key(pending))
            self._announce(
                "[SYS] 面板暂时读不到推荐，上一步动作已由日志确认，解除挂起。")
        else:
            self.consumed.discard(self._pending_consumed_key(pending))
            self._announce(
                "[SYS] 面板暂时读不到推荐，上一步动作等待超时，按未生效处理。")
        self._clear_pending()
        return True

    def _clear_waiting(self):
        self.waiting_instruction = None
        self.waiting_panel_hash = None
        self.waiting_turn_number = None
        self.waiting_action_kind = None

    @staticmethod
    def _hash_distance(left, right):
        if not left or not right or len(left) != len(right):
            return float("inf")
        try:
            return sum(
                (int(a, 16) ^ int(b, 16)).bit_count()
                for a, b in zip(left, right))
        except ValueError:
            return 0 if left == right else float("inf")

    @staticmethod
    def _postcondition(kind, before, after, source_entity_id=None,
                       target_entity_id=None):
        if kind == "turn_changed":
            return (after.game_num_turns_in_play != before.game_num_turns_in_play
                    or not after.is_my_turn)
        if kind == "hand_card_left":
            return source_entity_id not in {
                getattr(card, "entity_id", None)
                for card in after.my_hand_cards}
        if kind == "tempt_mana_spent":
            # 预备：卡牌拖进牌库后马上回到手牌（实体可能换新 id），判定依据是
            # 剩余法力被消耗（预备消耗全部剩余法力）或手牌内容发生变化。
            if after.my_last_mana != before.my_last_mana:
                return True
            before_ids = {getattr(card, "entity_id", None)
                          for card in before.my_hand_cards}
            after_ids = {getattr(card, "entity_id", None)
                         for card in after.my_hand_cards}
            return before_ids != after_ids
        if kind == "forge_card_changed":
            # 锻造：卡牌拖进牌库后留在原手牌实体，但 CHANGE_ENTITY 会改变 card_id，
            # 同时消耗法力（通常 2 费）；若因特殊效果离开手牌也视为生效。
            if after.my_last_mana != before.my_last_mana:
                return True
            if source_entity_id is not None:
                before_card = next(
                    (c for c in before.my_hand_cards
                     if str(getattr(c, "entity_id", None)) == str(source_entity_id)),
                    None,
                )
                after_card = next(
                    (c for c in after.my_hand_cards
                     if str(getattr(c, "entity_id", None)) == str(source_entity_id)),
                    None,
                )
                if after_card is None:
                    return True
                if (before_card is not None
                        and getattr(after_card, "card_id", None)
                        != getattr(before_card, "card_id", None)):
                    return True
            before_ids = {getattr(card, "entity_id", None)
                          for card in before.my_hand_cards}
            after_ids = {getattr(card, "entity_id", None)
                         for card in after.my_hand_cards}
            return before_ids != after_ids
        if kind == "hero_power_changed":
            return (getattr(after.my_hero_power, "exhausted", 0)
                    != getattr(before.my_hero_power, "exhausted", 0)
                    or after.my_last_mana != before.my_last_mana)
        if kind == "choice_resolved":
            if (getattr(before, "discover_choice_count", None) in (1, 2, 3, 4)
                    and getattr(after, "discover_choice_count", None) is None):
                return True
            if (getattr(before, "discover_choice_count", None) in (1, 2, 3, 4)
                    and getattr(after, "target_choice_id", None) is not None):
                return True
            # 连续两次发现/古神双技能弹窗：选项数量可能仍为 3 或 4，但选项实体 id 已换新一批
            before_eids = getattr(before, "general_choice_entity_ids", None) or {}
            after_eids = getattr(after, "general_choice_entity_ids", None) or {}
            if before_eids and before_eids != after_eids:
                return True
            before_hand = tuple(
                (getattr(card, "entity_id", None),
                 getattr(card, "card_id", None),
                 getattr(card, "current_cost", None))
                for card in before.my_hand_cards)
            after_hand = tuple(
                (getattr(card, "entity_id", None),
                 getattr(card, "card_id", None),
                 getattr(card, "current_cost", None))
                for card in after.my_hand_cards)
            if before_hand != after_hand:
                return True
            for attr in ("my_minions", "oppo_minions"):
                if (RecommendationFlow._minion_stats(before, attr)
                        != RecommendationFlow._minion_stats(after, attr)):
                    return True
            return False
        if kind == "location_changed":
            old = RecommendationFlow._entity_by_id(
                before.my_locations, source_entity_id)
            new = RecommendationFlow._entity_by_id(
                after.my_locations, source_entity_id)
            if old is None:
                # 术士任务裂隙（TLC_446t1）在日志中是 MINION，但通过地标交互激活
                old = RecommendationFlow._entity_by_id(
                    before.my_minions, source_entity_id)
                new = RecommendationFlow._entity_by_id(
                    after.my_minions, source_entity_id)
            if new is None:
                return True
            if (getattr(new, "action_cooldown", 0) != getattr(old, "action_cooldown", 0)
                    or getattr(new, "exhausted", 0) != getattr(old, "exhausted", 0)
                    or getattr(new, "damage", 0) != getattr(old, "damage", 0)):
                return True
            before_hand = tuple(getattr(c, "entity_id", None) for c in getattr(before, "my_hand_cards", ()) or ())
            after_hand = tuple(getattr(c, "entity_id", None) for c in getattr(after, "my_hand_cards", ()) or ())
            return before_hand != after_hand
        if kind == "starship_launched":
            old = RecommendationFlow._entity_by_id(
                before.my_minions, source_entity_id)
            new = RecommendationFlow._entity_by_id(
                after.my_minions, source_entity_id)
            return old is not None and (
                new is None
                or getattr(new, "card_id", None)
                != getattr(old, "card_id", None))
        if kind == "ability_used":
            # 四大古神 16 个技能的后置观测信号全覆盖：
            # 扣蓝、场面随从增减/受伤/Buff、敌我英雄血量护甲、手牌增减/变形（尤格）、
            # 触发后续发现弹窗（恩佐斯 BE_017t3）、光环附魔（尤格/亚煞极）、
            # 或古神本体攻击计数/疲劳态推进（每次激活都会改 NUM_ATTACKS_THIS_TURN/EXHAUSTED）。
            if (getattr(after, "my_last_mana", None)
                    != getattr(before, "my_last_mana", None)):
                return True
            for attr in ("my_minions", "oppo_minions"):
                if (RecommendationFlow._minion_stats(before, attr)
                        != RecommendationFlow._minion_stats(after, attr)):
                    return True
            for hero_attr in ("my_hero", "oppo_hero"):
                bh = getattr(before, hero_attr, None)
                ah = getattr(after, hero_attr, None)
                if (getattr(ah, "health", None) != getattr(bh, "health", None)
                        or getattr(ah, "damage", None) != getattr(bh, "damage", None)
                        or getattr(ah, "armor", None) != getattr(bh, "armor", None)):
                    return True
            before_hand = tuple(
                (getattr(c, "entity_id", None), getattr(c, "card_id", None), getattr(c, "current_cost", None))
                for c in getattr(before, "my_hand_cards", ()) or ()
            )
            after_hand = tuple(
                (getattr(c, "entity_id", None), getattr(c, "card_id", None), getattr(c, "current_cost", None))
                for c in getattr(after, "my_hand_cards", ()) or ()
            )
            if before_hand != after_hand:
                return True
            if (getattr(after, "discover_choice_count", None) in (1, 2, 3, 4)
                    and getattr(after, "general_choice_entity_ids", None)
                    != getattr(before, "general_choice_entity_ids", None)):
                return True
            if (getattr(after, "my_play_enchantments", None)
                    != getattr(before, "my_play_enchantments", None)
                    or getattr(after, "my_triggered_cthun_abilities", None)
                    != getattr(before, "my_triggered_cthun_abilities", None)):
                return True
            if source_entity_id is not None:
                old_god = RecommendationFlow._entity_by_id(before.my_minions, source_entity_id)
                new_god = RecommendationFlow._entity_by_id(after.my_minions, source_entity_id)
                if new_god is None or (
                    getattr(new_god, "exhausted", 0) != getattr(old_god, "exhausted", 0)
                    or getattr(new_god, "num_attacks_this_turn", 0)
                    != getattr(old_god, "num_attacks_this_turn", 0)
                ):
                    return True
            return False
        if kind == "target_selected":
            if (getattr(before, "target_choice_id", None) is not None
                    and getattr(after, "target_choice_id", None)
                    != getattr(before, "target_choice_id", None)):
                return True
            for attr in ("my_minions", "oppo_minions"):
                if (RecommendationFlow._minion_stats(before, attr)
                        != RecommendationFlow._minion_stats(after, attr)):
                    return True
            for hero_attr in ("my_hero", "oppo_hero"):
                bh = getattr(before, hero_attr, None)
                ah = getattr(after, hero_attr, None)
                if (getattr(ah, "health", None) != getattr(bh, "health", None)
                        or getattr(ah, "damage", None) != getattr(bh, "damage", None)
                        or getattr(ah, "armor", None) != getattr(bh, "armor", None)):
                    return True
            before_hand = tuple(
                (getattr(c, "entity_id", None), getattr(c, "card_id", None), getattr(c, "cost", None))
                for c in getattr(before, "my_hand_cards", ()) or ()
            )
            after_hand = tuple(
                (getattr(c, "entity_id", None), getattr(c, "card_id", None), getattr(c, "cost", None))
                for c in getattr(after, "my_hand_cards", ()) or ()
            )
            if before_hand != after_hand:
                return True
            return getattr(after, "power_options", None) != getattr(before, "power_options", None)
        if kind == "timeline_clicked":
            return (getattr(after, "discover_choice_count", None) is None
                    or getattr(after, "general_choice_entity_ids", None)
                    != getattr(before, "general_choice_entity_ids", None))
        if kind == "combat_state_changed":
            old_source = RecommendationFlow._entity_by_id(
                before.my_minions, source_entity_id)
            new_source = RecommendationFlow._entity_by_id(
                after.my_minions, source_entity_id)
            old_target = RecommendationFlow._entity_by_id(
                before.oppo_minions, target_entity_id)
            new_target = RecommendationFlow._entity_by_id(
                after.oppo_minions, target_entity_id)
            return (new_source is None or new_target is None
                    or getattr(new_source, "exhausted", 0)
                    != getattr(old_source, "exhausted", 0)
                    or getattr(new_source, "num_attacks_this_turn", 0)
                    != getattr(old_source, "num_attacks_this_turn", 0)
                    or getattr(new_source, "attackable_by_rush", 0)
                    != getattr(old_source, "attackable_by_rush", 0)
                    or getattr(new_source, "divine_shield", 0)
                    != getattr(old_source, "divine_shield", 0)
                    or getattr(new_target, "damage", 0)
                    != getattr(old_target, "damage", 0)
                    or getattr(new_target, "divine_shield", 0)
                    != getattr(old_target, "divine_shield", 0))
        if kind == "hero_combat_state_changed":
            old_hero = getattr(before, "my_hero", None)
            new_hero = getattr(after, "my_hero", None)
            old_target = RecommendationFlow._entity_by_id(
                before.oppo_minions, target_entity_id)
            new_target = RecommendationFlow._entity_by_id(
                after.oppo_minions, target_entity_id)
            return (new_hero is None or new_target is None
                    or getattr(new_hero, "exhausted", 0)
                    != getattr(old_hero, "exhausted", 0)
                    or getattr(new_hero, "damage", 0)
                    != getattr(old_hero, "damage", 0)
                    or getattr(new_target, "damage", 0)
                    != getattr(old_target, "damage", 0)
                    or getattr(new_target, "divine_shield", 0)
                    != getattr(old_target, "divine_shield", 0))
        return False

    @staticmethod
    def _minion_stats(state, attr):
        """场上随从的 {实体 id: 状态元组}，覆盖伤害/血量/攻击力/圣盾/嘲讽/冻结/潜行/休眠。"""
        return {
            getattr(entity, "entity_id", None): (
                getattr(entity, "damage", None),
                getattr(entity, "health", None),
                getattr(entity, "attack", None),
                getattr(entity, "divine_shield", None),
                getattr(entity, "taunt", None),
                getattr(entity, "frozen", None),
                getattr(entity, "stealth", None),
                getattr(entity, "cant_attack", None),
                getattr(entity, "dormant", None),
            )
            for entity in (getattr(state, attr, ()) or ())
        }

    @staticmethod
    def _entity_by_id(collection, entity_id):
        return next((entity for entity in collection
                     if getattr(entity, "entity_id", None) == entity_id), None)
