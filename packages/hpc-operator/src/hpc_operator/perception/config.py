"""用户/站点/机器/自动化 配置的单一来源（分层合并）。

所有设置集中到这一个文件，来源优先级从低到高：

    1. 内置默认值（本文件）
    2. ui_config.json —— Web 控制台 / 校准工具持久化的用户配置
    3. 环境变量 —— 机器 / 高级覆盖（如 HS_LOG_ROOT、HS_USER_NAME、HS_PORT）

约定：
    * 本模块只做"解析站点/用户/机器配置"，不含业务逻辑。
    * 其他模块直接 `from config import ...` 或 `import config` 取值，
      不要再在代码里写死机器路径/用户身份/延时数值。
    * web 层与推荐自动化层共用本文件，不再各自读 ui_config.json。
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# 仓库根目录 = 本文件所在目录（ui_config.json / cards.json / web/ 都在这里）。
from hpc_operator.paths import resolve_runtime_dir as _resolve_runtime_dir
from hpc_operator.perception import config_store as _config_store
ROOT = _resolve_runtime_dir()
# 用户配置持久化文件路径（以内置 SQLite ui_config.db 为事务主存储，并原子镜像 ui_config.json 兼容旧读取方）。
CONFIG_PATH = ROOT / "ui_config.json"
_DEFAULT_CONFIG_PATH = CONFIG_PATH

_env = os.environ.get


_UI_CONFIG_LOCK = threading.RLock()
_UI_CONFIG_CACHE: tuple[str, int, int, str] | None = None


def update_ui_config_keys(patch: dict, config_path: Path | None = None) -> dict:
    """按字段原子写入内置 SQLite 配置库（BEGIN IMMEDIATE + WAL），并发修改互不覆盖。"""
    global _UI_CONFIG_CACHE
    target = Path(config_path) if config_path is not None else CONFIG_PATH
    with _UI_CONFIG_LOCK:
        merged = _config_store.update_keys(target, dict(patch), mirror_json=True)
        _UI_CONFIG_CACHE = None
        return merged


def atomic_write_ui_config(data: dict, config_path: Path | None = None) -> None:
    """原子持久化配置到 SQLite 主库（ui_config.db）并同步原子镜像 ui_config.json。"""
    global _UI_CONFIG_CACHE
    target = Path(config_path) if config_path is not None else CONFIG_PATH
    with _UI_CONFIG_LOCK:
        _config_store.replace_all(target, dict(data), mirror_json=True)
        _UI_CONFIG_CACHE = None


def _read_ui_config_file(config_path: Path | None = None) -> tuple[dict, bool]:
    """从 SQLite 配置库（兼容首次从 ui_config.json 自动迁移）读取配置，返回 (dict, parse_failed)。"""
    target = Path(config_path) if config_path is not None else CONFIG_PATH
    return _config_store.read_all(target)


def _load_ui_config() -> dict:
    """读取用户配置（SQLite WAL 事务一致读）；缺失/非法时返回空 dict（走默认值）。"""
    global _UI_CONFIG_CACHE
    if (
        os.environ.get("HSLEGEND_IGNORE_UI_CONFIG") == "1"
        and CONFIG_PATH == _DEFAULT_CONFIG_PATH
    ):
        return {}
    with _UI_CONFIG_LOCK:
        try:
            data, _failed = _config_store.read_all(CONFIG_PATH)
            return dict(data) if isinstance(data, dict) else {}
        except Exception:
            _UI_CONFIG_CACHE = None
            return {}


# 模块加载时缓存的 ui_config.json 内容（用于 USER_NAME / 日志目录等一次性设置）。
_UI = _load_ui_config()


def _first(*values, default=""):
    """返回第一个非空值，用于默认值回退。

    视为"空"的值：None、空字符串、0。用于环境变量 < ui_config < 内置默认 的
    逐级回退，保证最终一定有一个可用值。
    """
    for value in values:
        if value not in (None, "", 0):
            return value
    return default


# ---------------------------------------------------------------- 用户身份
# 你的战网完整昵称（含 # 及后面数字）。
# 用于：日志里识别“我方”玩家（哪些手牌/随从属于自己），
#       以及 Web 控制台里展示/校验。填错会导致“我方/敌方”判断颠倒。
# 来源优先级：环境变量 HS_USER_NAME > ui_config.json 的 name > 占位默认。
USER_NAME = _first(_env("HS_USER_NAME"), _UI.get("name"), "YOURNAME#1234")

# ---------------------------------------------------------------- 炉石日志根目录
# 炉石 Power.log 所在目录（Hearthstone/Logs 文件夹，不是单文件）。
# 用于：log_iter_func / 自动换牌与对战识别读取对局日志。
# 自动探测路径：%LOCALAPPDATA%\\Blizzard\\Hearthstone\\Logs。
_LOCALAPPDATA_BLIZZARD = os.path.join(
    os.environ.get("LOCALAPPDATA", ""), "Blizzard", "Hearthstone", "Logs"
)
_MACOS_DEFAULT_LOG_ROOTS = (
    "/Applications/Hearthstone/Logs",
    os.path.expanduser("~/Library/Preferences/Blizzard/Hearthstone/Logs"),
)


def _resolve_log_root() -> str:
    """环境变量 HS_LOG_ROOT > ui_config.json 的 log_root > 系统默认目录自动探测。

    只接受“当前真实存在的目录”。若都不存在，返回配置值/空串，
    交由调用方处理（Web 控制台会提示用户填写 & 校验目录存在）。
    """
    candidates = [
        _env("HS_LOG_ROOT"),
        _UI.get("log_root"),
    ]
    if sys.platform == "darwin":
        candidates.extend(_MACOS_DEFAULT_LOG_ROOTS)
    elif os.path.isdir(_LOCALAPPDATA_BLIZZARD):
        candidates.append(_LOCALAPPDATA_BLIZZARD)
    for cand in candidates:
        if cand and os.path.isdir(cand):
            return cand
    # 都不存在：返回配置值/空串，交由调用方处理（web 会提示用户填写）。
    if sys.platform == "darwin":
        return _first(_env("HS_LOG_ROOT"), _UI.get("log_root"), _MACOS_DEFAULT_LOG_ROOTS[0])
    return _first(_env("HS_LOG_ROOT"), _UI.get("log_root"))


HEARTHSTONE_LOG_ROOT = _resolve_log_root()

# ---------------------------------------------------------------- Web 控制台
# Web 控制台监听地址/端口。改端口后需用新端口访问（并同步浏览器收藏夹）。
HOST = _env("HS_HOST", "127.0.0.1")
try:
    BASE_PORT = int(_env("HS_PORT", "8765"))
except ValueError:
    raise ValueError("HS_PORT 必须是 0～65535 之间的整数") from None
if not 0 <= BASE_PORT <= 65535:
    raise ValueError("HS_PORT 必须是 0～65535 之间的整数")
# 内存里保留的实时日志条数（Web 界面上滚动的日志缓冲区大小）。
# 越大能回看越多，但占用内存越多。经环境变量 HS_LOG_BUFFER_SIZE 覆盖。
LOG_BUFFER_SIZE = int(_env("HS_LOG_BUFFER_SIZE", "1500"))

# ---------------------------------------------------------------- 操作节奏
# 这三个是鼠标/点击操作的节奏控制，与“推荐延时”分离：
#   * OPERATE_INTERVAL：普通桌面对局操作（下随从/打法术/右键等）之间的随机延时
#     基准值。越大越“拟人”、越稳，但整体节奏越慢。
#   * STATE_CHECK_INTERVAL：状态机主循环里轮询对局状态/日志的间隔基准（秒）。
#     太小会空转吃 CPU，太大则对局状态切换反应迟钝。
#   * TINY_OPERATE_INTERVAL：极小操作（如取消点击、微调鼠标）之间的延时，
#     用于不希望你感觉到停顿的“无感”操作。
# 三者均可经环境变量 HS_OPERATE_INTERVAL / HS_STATE_CHECK_INTERVAL /
# HS_TINY_OPERATE_INTERVAL 覆盖。注意点击函数内部用 rand_sleep(interval)
# 做 0.75x~1.25x 随机抖动，这里给的是基准值。
OPERATE_INTERVAL = float(_env("HS_OPERATE_INTERVAL", "0.15"))
STATE_CHECK_INTERVAL = float(_env("HS_STATE_CHECK_INTERVAL", "1.0"))
TINY_OPERATE_INTERVAL = float(_env("HS_TINY_OPERATE_INTERVAL", "0.08"))

# ---------------------------------------------------------------- 拖牌入库悬停时长
# 交易/锻造/预备(把卡牌拖到牌库)时，松手前把卡牌按在牌库上的停留时间基准(秒)。
# 引擎需要指针在牌库上悬停一小段、落点高亮就绪后才接受这次拖放；太快松手会
# 概率性失败——卡牌又弹回手牌，动作作废。经 HS_DECK_DROP_HOLD_INTERVAL 覆盖。
DECK_DROP_HOLD_INTERVAL = float(_env("HS_DECK_DROP_HOLD_INTERVAL", "0.8"))

# ---------------------------------------------------------------- 自动投降默认值
# 自动投降功能的默认配置（单一来源：Web 层与 FSM_action 层共用，避免各自硬编码）。
# 真实值保存在 ui_config.json 的 auto_concede 段；这里只提供“没配置时”的兜底。
#   enabled   : 是否启用自动投降。默认 False（需用户在 Web 手动开启）。
#   threshold : AI 胜率阈值（%）。当检测到“我方胜率”低于此值才可能触发。
#   rounds    : 连续低于 threshold 的回合数。达到后才真正点“认输”，
#               避免开局一两次低胜率就误降。
DEFAULT_AUTO_CONCEDE = {"enabled": False, "threshold": 10.0, "rounds": 3}

# ---------------------------------------------------------------- 卡组识别投降默认值
# 与上面的「AI 胜率低自动投降」**并存**：两个开关各自独立，任一命中都会投降。
# 真实值保存在 ui_config.json 的 auto_surrender 段：
#   enabled : 总开关。默认 False。
#   aliases : 卡名别名表（「阿莉扎娜」→「裂魂者阿扎莉娜」），卡名写错时的兜底。
#   decks   : 卡组库，每项 {id, name, enabled, class, action, when}。
#             when 是「和 / 或 / 非」表达式，所有条件默认判**对方**。
# 结构细节见 surrender_rules.py 顶部说明。
DEFAULT_AUTO_SURRENDER = {"enabled": False, "aliases": {}, "decks": []}

# ------------------------------------------------------ 段位目标：上分停止 / 控分（可选）
# 在**选择套牌界面**读一次右上角的段位名次（客户区相对坐标，可在校准窗口里拖
# post_game_rank_roi；未上传说时该处是空白 → 读到数字才表示已上传说，数字就是名次），
# 再按 action 决定动作。真实值保存在 ui_config.json 的 rank_stop 段。
#   enabled       : 是否启用。默认 False（需用户在 Web 手动开启）。
#   mode          : "legend"        上传说即停（只对 action=stop 有意义）；
#                   "legend_number" 用名次数值判断（配合 action 见下）。
#   legend_number : 目标名次（1 = 第一名，越小越靠前）。
#   action        : "stop" 名次数值 <= 目标 → 本局结束后停止自动化；
#                   "keep" 名次数值 <  目标 → 本局开局即投降，把名次往后压，
#                          直到名次数值 >= 目标才恢复正常对战。
# 注意方向：炉石传说的名次**数值越小 = 排名越高**。所以「控制不超过某名次」=
# 名次太靠前（数值太小）时主动投降，数值涨到阈值附近就不再投降。
DEFAULT_RANK_STOP = {
    "enabled": False,
    "mode": "legend",
    "legend_number": 1,
    "action": "stop",
}
# 目标名次的取值范围（防配置写坏成 0 / 负数 / 天文数字）。
RANK_STOP_MIN_NUMBER = 1
RANK_STOP_MAX_NUMBER = 1_000_000
# action 的合法取值（stop = 到点即停；keep = 控分，太靠前就投降压低）。
RANK_STOP_ACTIONS = ("stop", "keep")


def rank_stop_settings() -> dict:
    """读取 ui_config.json 的 rank_stop 段（每次调用都读文件，改完即时生效）。

    缺字段/类型不对时回退默认值；mode 只认 "legend"/"legend_number"，
    action 只认 "stop"/"keep"，目标名次收敛到 RANK_STOP_MIN_NUMBER..
    RANK_STOP_MAX_NUMBER，避免配置写坏导致“永远不触发”或“莫名停止/投降”。
    """
    cfg = dict(DEFAULT_RANK_STOP)
    data = _load_ui_config().get("rank_stop")
    if isinstance(data, dict):
        for key in cfg:
            if data.get(key) is not None:
                cfg[key] = data[key]
    cfg["enabled"] = bool(cfg["enabled"])
    if cfg["mode"] not in ("legend", "legend_number"):
        cfg["mode"] = DEFAULT_RANK_STOP["mode"]
    if cfg["action"] not in RANK_STOP_ACTIONS:
        cfg["action"] = DEFAULT_RANK_STOP["action"]
    try:
        number = int(cfg["legend_number"])
    except (TypeError, ValueError):
        number = DEFAULT_RANK_STOP["legend_number"]
    cfg["legend_number"] = max(RANK_STOP_MIN_NUMBER, min(RANK_STOP_MAX_NUMBER, number))
    return cfg


# ---------------------------------------------------------------- 活人感（可选）
# 三个开关（Web「🎭 活人感」卡片里是三行、三个勾）：
#   enabled            : 总开关（默认关）。
#   hand_hover_enabled : 「看卡牌」——开启后每次操作结束不再是固定的“操作后延时”，
#                        而是用 post_delay_min ~ post_delay_max 的随机延时
#                        （默认 0.5~3.0s），延时期间鼠标在手牌区随机悬停，
#                        每处停留 hover_min ~ hover_max 秒（默认 0.2~1.0s，
#                        每次悬停单独随机），只移动、不点击，最后仍复位到
#                        click.MOUSE_RESET_POS。关掉它 = 随机延时与手牌悬停
#                        一起关掉，回到原来的固定「操作后延时」（默认开）。
#   minion_hover_enabled: 「看随从」——对手场上出现新随从时，鼠标移到该随从上
#                        随机悬停 minion_hover_min ~ minion_hover_max 秒
#                        （默认 0.2~1.5s），只移动不点击，只在【对手回合】生效
#                        （那时脚本本来就在空转等待，不会拖慢自己的出牌）。
# 真实值保存在 ui_config.json 的 human_like 段；这里提供默认值与读取函数。
DEFAULT_HUMAN_LIKE = {
    "enabled": True,
    "hand_hover_enabled": True,
    "minion_hover_enabled": True,
    "post_delay_min": 0.5,
    "post_delay_max": 3.0,
    "hover_min": 0.2,
    "hover_max": 1.0,
    "minion_hover_min": 0.2,
    "minion_hover_max": 1.5,
}

# 新版扩展字段默认表（与 DEFAULT_HUMAN_LIKE 保持分离，避免影响既有 9 键单测契约）。
DEFAULT_HUMAN_LIKE_EXTRAS = {
    "preset": "balanced",
    "start_emote_enabled": True,
    "lethal_emote_enabled": False,
    "board_click_enabled": True,
    "think_hand_hover_enabled": True,
    "fakeout_enabled": False,
    "reset_mouse_to_corner": False,
    "drag_ratio": 1.0 if sys.platform == "darwin" else 0.5,
}

# ---------------------------------------------------------------- 用户优先与防抢鼠礼让
# 解决 Windows / macOS 单桌面下 AI 评测操作与用户日常操作争抢鼠标/焦点的问题：
#   enabled                  : 总开关（默认开启）
#   idle_return_seconds      : 用户停手空闲多久后平滑交回 AI（1.0~10.0 秒）
#   restore_window_and_cursor: 本回合操作完毕或切到对手回合时，自动还原原前台窗口与光标
#   lock_on_manual_play      : 检测到用户在炉石内手动出牌/攻击时，自动锁定本回合不打断
#   rope_policy              : 临近烧绳策略：warn_only（仅提醒不强抢）| force_takeover（兜底接管）
#   rope_threshold_seconds   : 预计回合剩余 <= 该秒数时触发烧绳提醒（默认 15s）
#   hotkey                   : 全局主动交回 / 锁定本回合快捷键（默认 Alt+R）
#   pill_enabled             : 是否显示屏幕顶部全局悬浮控制胶囊
DEFAULT_USER_PRIORITY = {
    "enabled": True,
    "idle_return_seconds": 3.0,
    "restore_window_and_cursor": True,
    "lock_on_manual_play": True,
    "rope_policy": "warn_only",
    "rope_threshold_seconds": 15.0,
    "hotkey": "Alt+R",
    "pill_enabled": True,
}


# ---------------------------------------------------------------- 守护（原常驻/存活检测/中断重启）
# 2026-11-01 合并：原「🩺 存活检测」「🔄 中断重启」「🛰️ 常驻模式」三个功能合并为
# 一个「🛡️ 守护」，统一由 src/safety/resident_supervisor.py 判定：
#   * 炉石进程消失 / 自动化停摆 / 日志停滞（对局中、其它界面两档）→ 自动重启炉石、
#     重进对战、重新开局；统一配额、统一阈值、统一手动停止语义；
#   * 守护**关闭**时保留最小安全网（见 FSM_action.check_hearthstone_liveness）：
#     炉石进程消失 / 对局中日志卡死 → 告警并停止自动化，**不再**自动重启。
# 旧的 ui_config.json 里如果有 `liveness` / `watchdog` 段会被**忽略**（不读取、
# 不迁移）；这些键对应的网页卡与 CLI 子命令已删除。
#
# 判定逻辑在 src/safety/resident_supervisor.py（依赖全部注入、可无 Windows 单测），
# 本段只负责配置的读取与收敛。

#   enabled              : 总开关（默认**关**，要用户显式打开才生效）。
#   mode                 : 目标模式 standard/wild/casual（也接受 标准/狂野/休闲）。
#   deck_index           : 目标卡组序号 1..9；None = 不指定（沿用当前选中卡组）。
#   stale_in_game_seconds: 对局中 Power.log 停滞多少秒判定卡住。
#   stale_other_seconds  : 非对局界面（主菜单/选牌/结算）停滞多少秒判定卡住。
#   warn_seconds         : 提前告警阈值（默认 120s）：日志停滞达到它但未到上面的
#                          处理阈值时只告警、不动作；0 = 关闭提前告警。
#   max_restarts         : 滑动窗口内最多自动恢复几次，超过就暂停守护并告警。
#   window_seconds       : 滑动窗口长度（默认 600s = 10 分钟）。
#   check_seconds        : 判定间隔。
#   settle_seconds       : 一次恢复完成后的宽限期，期间不判定（给日志写起来）。
#   start_delay_seconds  : 开启守护后的倒计时（留出用户在桌面上的操作时间）。
#   dry_run              : 试运行：只判定/告警，不真的重启炉石或启动自动化。
# 真实值保存在 ui_config.json 的 resident 段。
RESIDENT_MODES = ("standard", "wild", "casual")

# 用户可能写中文或大小写混写；统一归一化成上面的英文 key。
RESIDENT_MODE_ALIASES = {
    "standard": "standard",
    "wild": "wild",
    "casual": "casual",
    "标准": "standard",
    "狂野": "wild",
    "休闲": "casual",
}

DEFAULT_RESIDENT = {
    "enabled": False,
    "mode": "standard",
    "deck_index": None,
    "stale_in_game_seconds": 180.0,
    "stale_other_seconds": 300.0,
    "warn_seconds": 120.0,
    "max_restarts": 3,
    "window_seconds": 600.0,
    "check_seconds": 5.0,
    "settle_seconds": 120.0,
    "start_delay_seconds": 5.0,
    "dry_run": False,
}

# 收敛边界（与 DEFAULT_RESIDENT 的说明一一对应）。
_RESIDENT_STALE_IN_GAME_RANGE = (60.0, 3600.0)
_RESIDENT_WARN_RANGE = (0.0, 3600.0)
_RESIDENT_CHECK_RANGE = (2.0, 60.0)
_RESIDENT_MAX_RESTARTS_RANGE = (1, 20)
_RESIDENT_START_DELAY_RANGE = (0.0, 60.0)
_RESIDENT_DECK_RANGE = (1, 9)


def _resident_bool(value, default: bool) -> bool:
    """把 JSON/表单里可能出现的各种布尔写法归一化成 bool。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on", "是", "开"):
            return True
        if text in ("0", "false", "no", "off", "否", "关", ""):
            return False
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _resident_float(source: dict, key: str, default: float) -> float:
    value = source.get(key)
    if value is None or isinstance(value, bool):
        return float(default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _resident_clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _resident_mode(value) -> str:
    if not isinstance(value, str):
        return str(DEFAULT_RESIDENT["mode"])
    text = value.strip()
    mode = RESIDENT_MODE_ALIASES.get(text) or RESIDENT_MODE_ALIASES.get(text.lower())
    return mode if mode in RESIDENT_MODES else str(DEFAULT_RESIDENT["mode"])


def _resident_deck_index(value) -> Optional[int]:
    """卡组序号只接受 1..9 的整数；其余（None/越界/非整数）一律 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value.strip()) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        return None
    if not number.is_integer():
        return None
    index = int(number)
    return index if _RESIDENT_DECK_RANGE[0] <= index <= _RESIDENT_DECK_RANGE[1] else None


def normalize_resident_settings(data: dict) -> dict:
    """把任意（可能缺字段/越界的）resident 配置归一化成完整可用的 dict。

    `resident_settings()` 读文件与 Web API 校验都走这里，保证两边口径一致：
    缺字段回退默认值；类型不对回退默认值；数值夹在安全区间内。返回的 dict
    只包含 `DEFAULT_RESIDENT` 里的键（未知键丢弃）。
    """
    source = data if isinstance(data, dict) else {}

    enabled = _resident_bool(source.get("enabled"), bool(DEFAULT_RESIDENT["enabled"]))
    mode = _resident_mode(source.get("mode"))
    deck_index = _resident_deck_index(source.get("deck_index"))
    dry_run = _resident_bool(source.get("dry_run"), bool(DEFAULT_RESIDENT["dry_run"]))

    stale_in_game = _resident_clamp(
        _resident_float(source, "stale_in_game_seconds",
                        float(DEFAULT_RESIDENT["stale_in_game_seconds"])),
        *_RESIDENT_STALE_IN_GAME_RANGE,
    )
    # 非对局界面的日志本来就安静（选牌/结算），阈值不能比"对局中"还小，
    # 否则刚进主菜单就会被误判卡住；同时不低于 60s 防抖动。
    stale_other = max(
        max(60.0, stale_in_game),
        _resident_float(source, "stale_other_seconds",
                        float(DEFAULT_RESIDENT["stale_other_seconds"])),
    )
    # 提前告警必须在处理阈值之前才有效：夹到 (0, stale_in_game]；0 = 关闭提前告警。
    warn_seconds = _resident_clamp(
        _resident_float(source, "warn_seconds",
                        float(DEFAULT_RESIDENT["warn_seconds"])),
        *_RESIDENT_WARN_RANGE,
    )
    if warn_seconds > 0.0:
        warn_seconds = min(warn_seconds, stale_in_game)
    check_seconds = _resident_clamp(
        _resident_float(source, "check_seconds",
                        float(DEFAULT_RESIDENT["check_seconds"])),
        *_RESIDENT_CHECK_RANGE,
    )
    max_restarts = int(_resident_clamp(
        _resident_float(source, "max_restarts", float(DEFAULT_RESIDENT["max_restarts"])),
        float(_RESIDENT_MAX_RESTARTS_RANGE[0]), float(_RESIDENT_MAX_RESTARTS_RANGE[1]),
    ))
    # 窗口不能比停滞阈值还短，否则"窗口内次数"永远统计不到有意义的重启。
    window_seconds = max(
        stale_other,
        _resident_float(source, "window_seconds",
                        float(DEFAULT_RESIDENT["window_seconds"])),
    )
    settle_seconds = max(
        0.0,
        _resident_float(source, "settle_seconds",
                        float(DEFAULT_RESIDENT["settle_seconds"])),
    )
    start_delay_seconds = _resident_clamp(
        _resident_float(source, "start_delay_seconds",
                        float(DEFAULT_RESIDENT["start_delay_seconds"])),
        *_RESIDENT_START_DELAY_RANGE,
    )

    return {
        "enabled": enabled,
        "mode": mode,
        "deck_index": deck_index,
        "stale_in_game_seconds": stale_in_game,
        "stale_other_seconds": stale_other,
        "warn_seconds": warn_seconds,
        "max_restarts": max_restarts,
        "window_seconds": window_seconds,
        "check_seconds": check_seconds,
        "settle_seconds": settle_seconds,
        "start_delay_seconds": start_delay_seconds,
        "dry_run": dry_run,
    }


def resident_settings() -> dict:
    """读取 ui_config.json 的 resident 段（每次调用都重新读文件，改完即时生效）。

    缺段/段类型不对时整段回退默认值；段内缺字段逐项回退，并做越界收敛，
    避免配置写坏导致「常驻刚开就乱重启」或「配额被绕过」。
    """
    data = _load_ui_config().get("resident")
    return normalize_resident_settings(data if isinstance(data, dict) else {})


# ---------------------------------------------------------------- 策略选择
# 网页「基础配置 → 策略选择」：这一局听谁的。
#   hsbox  盒子AI —— OCR 读炉石盒子的推荐面板，照着面板打（内置项，不在 ai/ 里）
#   其他   本地卡组 —— ai/ 下每个卡组文件夹自动成为一个选项，文件夹名即选项名。
#         文件夹里的核心策略文件是“文件名不含下划线的 .py”，实现
#         choose（留牌，可选）+ rankState（场面/动作评分，必需）。
# 新增卡组 = 在 ai/ 下新建一个文件夹 + 核心 .py，不需要改任何代码；
# 下拉框在下一次刷新（<=5 秒扫描缓存）后自动出现该项。
# 排除：ai/outofdate、ai/__pycache__、以 “_”/“.” 开头的目录。
STRATEGY_BOX = "hsbox"
STRATEGY_PILOT = "hearthpilot"
DEFAULT_STRATEGY = ""

# HearthPilot 推理引擎配置（与操作层完全解耦，支持热切换上游 checkpoint / 目录）
DEFAULT_HEARTHPILOT = {
    "pilot_root": "",          # 空 = 使用内置 ./hearthpilot
    "checkpoint": "",          # 空 = 自动选 ./HearthPilot/checkpoints 下最新 .pt
    "device": "auto",          # auto / mps / cpu / cuda
    "dotnet_bin": "",          # 空 = 自动探测 ~/.dotnet/dotnet 或 PATH
    "ev_rerank_top": 4,        # Top-K 动作模拟前瞻重排
    "ev_prior_lambda": 0.002,  # 策略先验权重
    "deck_file": "",           # 空 = 自动选 HearthPilot/exp/standard-decks-v3722.json
    "deck_match_mode": "auto", # auto (Decks.log 自动识别) | builtin (内置 52 套) | custom (手动粘贴套牌码)
    "custom_deck_code": "",    # 实盘自定义套牌码（deck_match_mode == custom 时生效）
    "custom_deck_name": "",    # 实盘自定义套牌显示名称
}
# 联合模式：本地卡组时读盒子首步，与本地整回合最优比较；本地高 20% 才用本地。
DEFAULT_JOINT = False
# 一次决策最多展开多少个搜索场面（search.MAX_SEARCH）。
DEFAULT_MAX_SEARCH = 1500
# 一次决策的墙钟预算（秒）：超时返回当前最优，避免把回合拖死。
# 首次搜索要加载卡组策略/卡表（实测冷启动 ~2s），留 5s 兜底；热搜索 ~0.1s。
DEFAULT_SEARCH_TIME_LIMIT = 5.0

# 盒子推荐失效兜底（R18K）：盒子AI 路径连续失败/长时间无进展时，用本地策略
# 接管；盒子恢复可执行推荐后自动切回。默认关闭，网页勾选后下一局生效。
#   enabled            ：总开关
#   strategy           ：ai/ 下的本地策略（不能是 hsbox）；默认「通用」
#   fail_streak        ：连续 RETRY 次数阈值
#   stall_seconds      ：我方回合内连续多少秒没有成功动作就接管
#   mulligan_fail_streak：换牌盒子 OCR 连续失败次数阈值
DEFAULT_BOX_FALLBACK = {
    "enabled": False,
    "strategy": "通用",
    "fail_streak": 6,
    "stall_seconds": 8.0,
    "mulligan_fail_streak": 2,
}

# 盒子推荐「非 OCR 模式」（R20）：盒子带 --remote-debugging-port 启动时，用
# Chrome DevTools 协议直接读覆盖层网页 DOM 文本，跳过 OCR。Windows 默认开启；
# 关闭时退回纯 OCR 模式。读不到/不稳定时自动回退 OCR（不会让自动化停摆）。
#   enabled                  ：总开关（Windows 默认 True，即默认盒子 DOM 模式）
#   port                     ：CEF 调试端口（HSAng.exe --remote-debugging-port=9222）
#   stable_interval_seconds  ：DOM 双读一致闸门的间隔（替代 OCR 多帧稳定）
#   read_timeout_seconds     ：单次 CDP 读取超时
#   auto_start               ：端口没开且盒子没在跑时，由脚本带参启动盒子
#   restart_if_running       ：盒子在跑但没开端口时，是否自动重启它（会关掉当前盒子）
#   exe_path                 ：HSAng.exe 路径；空 = 自动探测（HS_BOX_EXE / 常见路径 / 注册表）
#   dom_only                 ：纯 DOM 模式：推荐/换牌只读 DOM，不截图、不做 OCR 兜底
#                              （True 时不再调用截屏；盒子 DOM 读不到就一直等，不转 OCR）
#   ocr_fallback             ：OCR 兜底总开关（已用 DOM 替代的字段才受影响）：
#                              True = DOM 读不到时退回截图 OCR；False = 严格 DOM，绝不截图
DEFAULT_BOX_DOM = {
    "enabled": True,
    "port": 9222,
    "stable_interval_seconds": 0.12,
    "read_timeout_seconds": 1.5,
    "auto_start": False,
    "restart_if_running": False,
    "exe_path": "",
    "dom_only": True,
    "ocr_fallback": True,
}


# ---------------------------------------------------------------- 炉石窗口外观
#   opacity            : 整窗透明度（1–255），255 = 不透明；<255 自动启用 PrintWindow 抓屏
#   stealth_opacity    : 老板键切换时使用的摸鱼透明度（1–254），默认 30 (~12%)
#   reapply_on_restart : 守护重启炉石后是否自动恢复透明度
#   restore_on_exit    : 退出控制台时是否恢复不透明（防止找不到近乎隐形的窗口）
DEFAULT_GAME_WINDOW = {
    "opacity": 255,
    "stealth_opacity": 30,
    "reapply_on_restart": True,
    "restore_on_exit": True,
}


def game_window_settings() -> dict:
    """读取 ui_config.json 的 game_window 段（缺字段/写坏时回退默认）。"""
    cfg = dict(DEFAULT_GAME_WINDOW)
    data = _load_ui_config().get("game_window")
    if isinstance(data, dict):
        if data.get("opacity") is not None:
            try:
                cfg["opacity"] = int(data["opacity"])
            except (TypeError, ValueError):
                pass
        if data.get("stealth_opacity") is not None:
            try:
                cfg["stealth_opacity"] = int(data["stealth_opacity"])
            except (TypeError, ValueError):
                pass
        for bkey in ("reapply_on_restart", "restore_on_exit"):
            if data.get(bkey) is not None:
                cfg[bkey] = bool(data[bkey])
    cfg["opacity"] = max(1, min(255, int(cfg["opacity"])))
    cfg["stealth_opacity"] = max(1, min(254, int(cfg["stealth_opacity"])))
    return cfg


def save_game_window_settings(patch: dict) -> dict:
    """批量更新 ui_config.json 的 game_window 段并返回归一化后的配置。"""
    with _UI_CONFIG_LOCK:
        data, _ = _read_ui_config_file()
        section = data.get("game_window")
        section = dict(section) if isinstance(section, dict) else {}
        for key, value in (patch or {}).items():
            if key not in DEFAULT_GAME_WINDOW:
                raise KeyError(f"未知的炉石窗口配置项：{key}")
            if key == "opacity":
                section[key] = max(1, min(255, int(value)))
            elif key == "stealth_opacity":
                section[key] = max(1, min(254, int(value)))
            else:
                section[key] = bool(value)
        data["game_window"] = section
        atomic_write_ui_config(data)
    return game_window_settings()


def save_game_window_setting(key: str, value) -> dict:
    """写某个炉石窗口外观项进 ui_config.json 的 game_window 段。"""
    return save_game_window_settings({key: value})


def hearthpilot_settings() -> dict:
    """读取 HearthPilot 引擎配置（环境变量 > ui_config.json['hearthpilot'] > 默认）。"""
    cfg = dict(DEFAULT_HEARTHPILOT)
    data = _load_ui_config().get("hearthpilot")
    if isinstance(data, dict):
        for k in DEFAULT_HEARTHPILOT:
            if data.get(k) not in (None, ""):
                cfg[k] = data[k]
    env_map = {
        "pilot_root": "HEARTHPILOT_ROOT",
        "checkpoint": "HEARTHPILOT_CHECKPOINT",
        "device": "HEARTHPILOT_DEVICE",
        "dotnet_bin": "HEARTHPILOT_DOTNET",
        "deck_file": "HEARTHPILOT_DECK_FILE",
    }
    for k, env_name in env_map.items():
        val = _env(env_name)
        if val:
            cfg[k] = val
    try:
        cfg["ev_rerank_top"] = max(0, int(_env("HEARTHPILOT_EV_RERANK_TOP") or cfg["ev_rerank_top"]))
    except (TypeError, ValueError):
        cfg["ev_rerank_top"] = DEFAULT_HEARTHPILOT["ev_rerank_top"]
    try:
        cfg["ev_prior_lambda"] = float(_env("HEARTHPILOT_EV_PRIOR_LAMBDA") or cfg["ev_prior_lambda"])
    except (TypeError, ValueError):
        cfg["ev_prior_lambda"] = DEFAULT_HEARTHPILOT["ev_prior_lambda"]
    return cfg


def save_hearthpilot_settings(patch: dict) -> dict:
    """更新 ui_config.json 的 hearthpilot 段（切换模型权重/设备/目录即刻生效）。"""
    with _UI_CONFIG_LOCK:
        data, _ = _read_ui_config_file()
        section = data.get("hearthpilot")
        section = dict(section) if isinstance(section, dict) else {}
        for key, value in (patch or {}).items():
            if key not in DEFAULT_HEARTHPILOT:
                raise KeyError(f"未知的 HearthPilot 配置项：{key}")
            section[key] = value
        data["hearthpilot"] = section
        atomic_write_ui_config(data)
    return hearthpilot_settings()


def strategy_choices() -> dict:
    """推荐来源、HearthPilot 训练套牌、内置规则与外部策略插件。"""
    choices = {STRATEGY_BOX: "炉石盒子"} if sys.platform == "win32" else {}
    try:
        from hpc_sim_pilot.planner import list_strategy_labels

        choices.update(list_strategy_labels())
    except Exception:
        pass
    try:
        from hpc_operator.runtime.sdk_host import sdk_strategy_choices

        choices.update(sdk_strategy_choices())
    except Exception:
        pass
    return choices


_SPECIAL_HEARTHPILOT_STRATEGIES = {
    "hearthpilot:auto": "HearthPilot · 自动识别套牌",
    "hearthpilot:custom": "HearthPilot · 自定义套牌",
}


def strategy_setting() -> str:
    """读取 ui_config.json 里的策略选择（Windows 首次未选时默认盒子模式，macOS 返回空串要求选择）。"""
    key = _load_ui_config().get("strategy")
    if isinstance(key, dict):            # 兼容 {"key": "..."} 的写法
        key = key.get("key")
    choices = strategy_choices()
    default_key = STRATEGY_BOX if (sys.platform == "win32" and STRATEGY_BOX in choices) else DEFAULT_STRATEGY
    if isinstance(key, str) and (key in choices or key in _SPECIAL_HEARTHPILOT_STRATEGIES):
        return key
    return default_key


def strategy_label(key: str = None) -> str:
    """策略 key 的中文名（网页下拉框与日志「本局算法」都用它）。"""
    if key is None:
        key = strategy_setting()
    if not key:
        return "未选择训练卡组"
    if key in _SPECIAL_HEARTHPILOT_STRATEGIES:
        if key == "hearthpilot:custom":
            cname = str(hearthpilot_settings().get("custom_deck_name") or "").strip()
            if cname:
                return f"HearthPilot · {cname}（自定义）"
        return _SPECIAL_HEARTHPILOT_STRATEGIES[key]
    return strategy_choices().get(key, str(key or ""))


def uses_box_ai(key: str | None = None) -> bool:
    if sys.platform != "win32":
        return False
    if key is None:
        key = strategy_setting()
    return key == STRATEGY_BOX


def strategy_options() -> list:
    """网页下拉框的选项列表（附带对应套牌的炉石卡组代码与插件元数据）。"""
    codes: dict[str, str] = {}
    try:
        from hpc_sim_pilot.planner import list_strategy_deck_codes

        codes = list_strategy_deck_codes()
    except Exception:
        codes = {}
    sdk_meta: dict[str, dict] = {}
    try:
        from hpc_operator.runtime.sdk_host import sdk_strategy_metadata

        sdk_meta = sdk_strategy_metadata()
    except Exception:
        sdk_meta = {}
    options = []
    for key, label in strategy_choices().items():
        extra = sdk_meta.get(key) or {}
        item = {
            "key": key,
            "label": label,
            "deck_code": extra.get("deck_code") or codes.get(key, ""),
        }
        if extra.get("source_type"):
            item["source_type"] = extra["source_type"]
        if extra.get("clean_name"):
            item["clean_name"] = extra["clean_name"]
        if extra.get("version"):
            item["version"] = extra["version"]
        options.append(item)
    return options


def theme_mode_setting() -> Optional[str]:
    """读取持久化在 ui_config.json 中的主题偏好（light / dark / system）。"""
    val = str(_load_ui_config().get("theme_mode") or "").strip().lower()
    return val if val in ("light", "dark", "system") else None


def save_theme_mode_setting(mode: str) -> str:
    """将主题偏好持久化写入 ui_config.json，跨端口/重启/升级永久保留。"""
    norm = str(mode or "").strip().lower()
    if norm not in ("light", "dark", "system"):
        raise ValueError(f"未知主题模式：{mode}")
    with _UI_CONFIG_LOCK:
        data = _load_ui_config()
        data["theme_mode"] = norm
        atomic_write_ui_config(data)
    return norm


def save_strategy_setting(key: str) -> str:
    """把策略选择写进 ui_config.json 的 strategy 键。

    只改 strategy，其余配置（昵称、日志目录、延时、各 ROI 等）原样保留。
    """
    if key not in strategy_choices() and key not in _SPECIAL_HEARTHPILOT_STRATEGIES:
        raise KeyError(f"未知策略：{key}")
    with _UI_CONFIG_LOCK:
        data = _load_ui_config()
        data["strategy"] = key
        atomic_write_ui_config(data)
    return key


def max_search_setting() -> int:
    """读取 ui_config.json 的 max_search（一次决策最多展开的场面数）。"""
    try:
        value = int(_load_ui_config().get("max_search", DEFAULT_MAX_SEARCH))
    except (TypeError, ValueError):
        return DEFAULT_MAX_SEARCH
    return min(100000, max(1, value))


def save_max_search_setting(value) -> int:
    """保存 max_search（1..100000，越界收敛）。"""
    try:
        depth = int(value)
    except (TypeError, ValueError):
        raise ValueError("max_search 必须是整数")
    depth = min(100000, max(1, depth))
    with _UI_CONFIG_LOCK:
        data = _load_ui_config()
        data["max_search"] = depth
        atomic_write_ui_config(data)
    return depth


def joint_setting() -> bool:
    """联合模式开关（只有本地卡组时才生效）。"""
    value = _load_ui_config().get("joint", DEFAULT_JOINT)
    if isinstance(value, dict):
        value = value.get("enabled", DEFAULT_JOINT)
    return bool(value)


def save_joint_setting(enabled) -> bool:
    """保存联合模式开关。"""
    value = bool(enabled)
    with _UI_CONFIG_LOCK:
        data = _load_ui_config()
        data["joint"] = value
        atomic_write_ui_config(data)
    return value


# ---------------------------------------------------------------- 盒子失效兜底
def _box_fallback_bool(value, default: bool) -> bool:
    """把配置里/网页传来的开关归一成 bool（兼容 "false"/"0" 这类字符串）。"""
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
        return default
    if isinstance(value, bool):
        return value
    return bool(value)


def _box_fallback_int(value, low: int, high: int, default: int) -> int:
    """整数收敛到 [low, high]；坏值回退默认。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _box_fallback_float(value, low: float, high: float, default: float) -> float:
    """浮点收敛到 [low, high]；坏值回退默认。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:                       # NaN
        return default
    return max(low, min(high, number))


def normalize_box_fallback(raw) -> dict:
    """把 ui_config.json 的 box_fallback 归一化。

    缺字段/类型不对逐项回退；数值夹到安全区间；`strategy` 必须是 ai/ 下的
    本地策略（不能是盒子AI/未知名字），否则回退「通用」。配置写坏也不能让
    自动化开不了工。
    """
    cfg = dict(DEFAULT_BOX_FALLBACK)
    if isinstance(raw, dict):
        for key in cfg:
            if raw.get(key) is not None:
                cfg[key] = raw[key]
    cfg["enabled"] = _box_fallback_bool(cfg.get("enabled"),
                                        DEFAULT_BOX_FALLBACK["enabled"])
    allowed = strategy_choices()
    strategy = str(cfg.get("strategy") or "").strip()
    if strategy == STRATEGY_BOX or strategy not in allowed:
        strategy = "通用" if "通用" in allowed else ""
    cfg["strategy"] = strategy
    cfg["fail_streak"] = _box_fallback_int(
        cfg.get("fail_streak"), 1, 50, DEFAULT_BOX_FALLBACK["fail_streak"])
    cfg["stall_seconds"] = _box_fallback_float(
        cfg.get("stall_seconds"), 1.0, 120.0,
        DEFAULT_BOX_FALLBACK["stall_seconds"])
    cfg["mulligan_fail_streak"] = _box_fallback_int(
        cfg.get("mulligan_fail_streak"), 1, 10,
        DEFAULT_BOX_FALLBACK["mulligan_fail_streak"])
    return cfg


def box_fallback_settings() -> dict:
    """读取盒子失效兜底配置（每次调用都重读 ui_config.json）。"""
    return normalize_box_fallback(_load_ui_config().get("box_fallback"))


def save_box_fallback_setting(enabled=None, strategy=None, fail_streak=None,
                              stall_seconds=None,
                              mulligan_fail_streak=None) -> dict:
    """保存盒子失效兜底配置（只改 box_fallback，其余配置原样保留）。

    只写调用方显式给出的字段（None = 沿用当前值）。未知/盒子策略抛 KeyError，
    数字非法抛 ValueError（与 save_max_search_setting 的约定一致）。
    """
    with _UI_CONFIG_LOCK:
        data = _load_ui_config()
        current = normalize_box_fallback(data.get("box_fallback"))
        changes = {
            "enabled": enabled,
            "strategy": strategy,
            "fail_streak": fail_streak,
            "stall_seconds": stall_seconds,
            "mulligan_fail_streak": mulligan_fail_streak,
        }
        for key, value in changes.items():
            if value is not None:
                current[key] = value

        # 显式校验：网页/CLI 传了未知策略要报错，而不是悄悄回退。
        key = str(current.get("strategy") or "").strip()
        if key not in strategy_choices() or key == STRATEGY_BOX:
            raise KeyError(f"未知策略：{key}")

        # 数值字段非法时明确报错（不夹取）：避免用户以为保存成功但实际被改。
        for name, caster, low, high in (
                ("fail_streak", int, 1, 50),
                ("stall_seconds", float, 1.0, 120.0),
                ("mulligan_fail_streak", int, 1, 10)):
            value = current.get(name)
            try:
                number = caster(value)
            except (TypeError, ValueError):
                raise ValueError(f"{name} 必须是数字")
            if number != number or number < low or number > high:
                raise ValueError(f"{name} 必须在 {low}..{high} 之间")
            current[name] = number

        current = normalize_box_fallback(current)
        data["box_fallback"] = current
        atomic_write_ui_config(data)
        return current


# ---------------------------------------------------------------- 后台自动进化与教练配置
AUTO_EVOLUTION_TEACHERS = ("human", "box", "both")
DEFAULT_AUTO_EVOLUTION = {
    "enabled": True,
    "poll_interval_seconds": 45.0,
    "cooldown_seconds": 60.0,
    "min_new_games": 1,
    "deck_teachers": {
        "巴克牧": "human",
        "default": "box",
    },
}


def normalize_auto_evolution(raw) -> dict:
    """把 ui_config.json 的 auto_evolution 段归一化（缺字段/坏值逐项回退默认）。"""
    cfg = {
        "enabled": DEFAULT_AUTO_EVOLUTION["enabled"],
        "poll_interval_seconds": DEFAULT_AUTO_EVOLUTION["poll_interval_seconds"],
        "cooldown_seconds": DEFAULT_AUTO_EVOLUTION["cooldown_seconds"],
        "min_new_games": DEFAULT_AUTO_EVOLUTION["min_new_games"],
        "deck_teachers": dict(DEFAULT_AUTO_EVOLUTION["deck_teachers"]),
    }
    if isinstance(raw, dict):
        if raw.get("enabled") is not None:
            cfg["enabled"] = _box_fallback_bool(
                raw.get("enabled"), DEFAULT_AUTO_EVOLUTION["enabled"])
        if raw.get("poll_interval_seconds") is not None:
            cfg["poll_interval_seconds"] = _box_fallback_float(
                raw.get("poll_interval_seconds"),
                10.0,
                3600.0,
                DEFAULT_AUTO_EVOLUTION["poll_interval_seconds"],
            )
        if raw.get("cooldown_seconds") is not None:
            cfg["cooldown_seconds"] = _box_fallback_float(
                raw.get("cooldown_seconds"),
                0.0,
                3600.0,
                DEFAULT_AUTO_EVOLUTION["cooldown_seconds"],
            )
        if raw.get("min_new_games") is not None:
            cfg["min_new_games"] = _box_fallback_int(
                raw.get("min_new_games"),
                1,
                20,
                DEFAULT_AUTO_EVOLUTION["min_new_games"],
            )
        raw_teachers = raw.get("deck_teachers")
        if isinstance(raw_teachers, dict):
            merged = dict(DEFAULT_AUTO_EVOLUTION["deck_teachers"])
            for k, v in raw_teachers.items():
                key = str(k or "").strip()
                val = str(v or "").strip().lower()
                if key and val in AUTO_EVOLUTION_TEACHERS:
                    merged[key] = val
            cfg["deck_teachers"] = merged
    return cfg


def auto_evolution_settings() -> dict:
    """读取后台自动进化与每套卡组教练配置（每次调用都重读 ui_config.json）。"""
    return normalize_auto_evolution(_load_ui_config().get("auto_evolution"))


def deck_teacher_for(deck_name: str, cfg: dict | None = None) -> str:
    """返回指定卡组的教练模式：human | box | both。"""
    if cfg is None:
        cfg = auto_evolution_settings()
    teachers = (cfg or {}).get("deck_teachers") or {}
    key = str(deck_name or "").strip()
    teacher = str(teachers.get(key) or teachers.get("default") or "box").strip().lower()
    return teacher if teacher in AUTO_EVOLUTION_TEACHERS else "box"


def save_auto_evolution_setting(
    enabled=None,
    poll_interval_seconds=None,
    cooldown_seconds=None,
    min_new_games=None,
    deck_teachers=None,
) -> dict:
    """保存后台自动进化配置（只写显式给出的字段，非法值抛 ValueError）。"""
    with _UI_CONFIG_LOCK:
        data = _load_ui_config()
        current = normalize_auto_evolution(data.get("auto_evolution"))
        if enabled is not None:
            current["enabled"] = _box_fallback_bool(enabled, current["enabled"])
        for name, val, caster, low, high in (
            ("poll_interval_seconds", poll_interval_seconds, float, 10.0, 3600.0),
            ("cooldown_seconds", cooldown_seconds, float, 0.0, 3600.0),
            ("min_new_games", min_new_games, int, 1, 20),
        ):
            if val is None:
                continue
            try:
                num = caster(val)
            except (TypeError, ValueError):
                raise ValueError(f"{name} 必须是数字")
            if num != num or num < low or num > high:
                raise ValueError(f"{name} 必须在 {low}..{high} 之间")
            current[name] = num
        if deck_teachers is not None:
            if not isinstance(deck_teachers, dict):
                raise ValueError("deck_teachers 必须是字典")
            merged = dict(current.get("deck_teachers") or {})
            for k, v in deck_teachers.items():
                key = str(k or "").strip()
                val = str(v or "").strip().lower()
                if not key:
                    continue
                if val not in AUTO_EVOLUTION_TEACHERS:
                    raise ValueError(f"未知教练类型 {val!r}，仅支持 {AUTO_EVOLUTION_TEACHERS}")
                merged[key] = val
            current["deck_teachers"] = merged
        current = normalize_auto_evolution(current)
        data["auto_evolution"] = current
        atomic_write_ui_config(data)
        return current


# ---------------------------------------------------------------- 巴克牧神经网络决策与训练
DEFAULT_BAKEMU_NN = {
    "enabled": False,
    "collect_data": True,
    "auto_train": True,
    "train_every_n_games": 1,
    "min_confidence": 0.15,
    "model_path": "log/nn_bakemu/bakemu_nn.npz",
    "data_dir": "log/nn_bakemu/games",
}


def normalize_bakemu_nn(raw) -> dict:
    """把 ui_config.json 的 bakemu_nn 段归一化（缺字段/坏值逐项回退默认）。"""
    cfg = dict(DEFAULT_BAKEMU_NN)
    if isinstance(raw, dict):
        if raw.get("enabled") is not None:
            cfg["enabled"] = _box_fallback_bool(
                raw.get("enabled"), DEFAULT_BAKEMU_NN["enabled"])
        if raw.get("collect_data") is not None:
            cfg["collect_data"] = _box_fallback_bool(
                raw.get("collect_data"), DEFAULT_BAKEMU_NN["collect_data"])
        if raw.get("auto_train") is not None:
            cfg["auto_train"] = _box_fallback_bool(
                raw.get("auto_train"), DEFAULT_BAKEMU_NN["auto_train"])
        if raw.get("train_every_n_games") is not None:
            cfg["train_every_n_games"] = _box_fallback_int(
                raw.get("train_every_n_games"),
                DEFAULT_BAKEMU_NN["train_every_n_games"], 1, 100)
        if raw.get("min_confidence") is not None:
            cfg["min_confidence"] = _box_fallback_float(
                raw.get("min_confidence"),
                DEFAULT_BAKEMU_NN["min_confidence"], 0.0, 1.0)
        for key in ("model_path", "data_dir"):
            val = str(raw.get(key) or "").strip()
            if val:
                cfg[key] = val
    env_flag = os.environ.get("HS_BAKEMU_NN")
    if env_flag is not None and str(env_flag).strip() != "":
        cfg["enabled"] = _box_fallback_bool(env_flag, cfg["enabled"])
    return cfg


def bakemu_nn_settings() -> dict:
    """读取巴克牧神经网络开关与训练配置（每次调用重读 ui_config.json）。"""
    return normalize_bakemu_nn(_load_ui_config().get("bakemu_nn"))


def save_bakemu_nn_setting(
    enabled=None,
    collect_data=None,
    auto_train=None,
    train_every_n_games=None,
    min_confidence=None,
    model_path=None,
    data_dir=None,
) -> dict:
    """保存巴克牧神经网络配置到 ui_config.json。"""
    with _UI_CONFIG_LOCK:
        data = _load_ui_config()
        current = normalize_bakemu_nn(data.get("bakemu_nn"))
        if enabled is not None:
            current["enabled"] = _box_fallback_bool(enabled, current["enabled"])
        if collect_data is not None:
            current["collect_data"] = _box_fallback_bool(collect_data, current["collect_data"])
        if auto_train is not None:
            current["auto_train"] = _box_fallback_bool(auto_train, current["auto_train"])
        if train_every_n_games is not None:
            current["train_every_n_games"] = _box_fallback_int(
                train_every_n_games, current["train_every_n_games"], 1, 100)
        if min_confidence is not None:
            current["min_confidence"] = _box_fallback_float(
                min_confidence, current["min_confidence"], 0.0, 1.0)
        if model_path is not None and str(model_path).strip():
            current["model_path"] = str(model_path).strip()
        if data_dir is not None and str(data_dir).strip():
            current["data_dir"] = str(data_dir).strip()
        current = normalize_bakemu_nn(current)
        data["bakemu_nn"] = current
        atomic_write_ui_config(data)
        return current


# ---------------------------------------------------------------- 盒子非 OCR 模式
# 复用上面 box_fallback 的 bool/int/float 归一函数（它们是通用收敛逻辑，
# 只是当初为兜底配置写的；名称保留以免无谓改动波及既有调用点）。
def normalize_box_dom(raw) -> dict:
    """把 ui_config.json 的 box_dom 段归一化。

    缺字段/类型不对逐项回退；数值夹到安全区间；兼容 "1"/"true"/"on" 这类字符串
    开关。配置写坏也不能让自动化开不了工。
    """
    cfg = dict(DEFAULT_BOX_DOM)
    if isinstance(raw, dict):
        for key in cfg:
            if raw.get(key) is not None:
                cfg[key] = raw[key]
    cfg["enabled"] = _box_fallback_bool(cfg.get("enabled"),
                                        DEFAULT_BOX_DOM["enabled"])
    cfg["port"] = _box_fallback_int(cfg.get("port"), 1, 65535,
                                    DEFAULT_BOX_DOM["port"])
    cfg["stable_interval_seconds"] = _box_fallback_float(
        cfg.get("stable_interval_seconds"), 0.0, 2.0,
        DEFAULT_BOX_DOM["stable_interval_seconds"])
    cfg["read_timeout_seconds"] = _box_fallback_float(
        cfg.get("read_timeout_seconds"), 0.2, 10.0,
        DEFAULT_BOX_DOM["read_timeout_seconds"])
    cfg["auto_start"] = _box_fallback_bool(cfg.get("auto_start"),
                                           DEFAULT_BOX_DOM["auto_start"])
    cfg["restart_if_running"] = _box_fallback_bool(
        cfg.get("restart_if_running"), DEFAULT_BOX_DOM["restart_if_running"])
    cfg["exe_path"] = str(cfg.get("exe_path") or "").strip()
    cfg["dom_only"] = _box_fallback_bool(cfg.get("dom_only"),
                                         DEFAULT_BOX_DOM["dom_only"])
    # OCR 兜底总开关：False = 已用 DOM 替代的字段一律不再截图 OCR（严格 DOM）。
    cfg["ocr_fallback"] = _box_fallback_bool(
        cfg.get("ocr_fallback"), DEFAULT_BOX_DOM["ocr_fallback"])
    return cfg


def box_dom_settings() -> dict:
    """读取盒子非 OCR 模式配置（每次调用都重读 ui_config.json）。

    HS_BOX_DOM / HS_BOX_DOM_PORT 环境变量可临时覆盖（试跑不必改配置文件）。
    """
    cfg = normalize_box_dom(_load_ui_config().get("box_dom"))
    env_enabled = _env("HS_BOX_DOM", "")
    if env_enabled != "":
        cfg["enabled"] = _box_fallback_bool(env_enabled, cfg["enabled"])
    env_port = _env("HS_BOX_DOM_PORT", "")
    if env_port != "":
        cfg["port"] = _box_fallback_int(env_port, 1, 65535, cfg["port"])
    env_exe = _env("HS_BOX_EXE", "")
    if env_exe != "":
        cfg["exe_path"] = env_exe.strip()
    return cfg


def save_box_dom_setting(enabled=None, port=None, stable_interval_seconds=None,
                         read_timeout_seconds=None, auto_start=None,
                         restart_if_running=None, exe_path=None,
                         dom_only=None, ocr_fallback=None) -> dict:
    """保存盒子非 OCR 模式配置（只改 box_dom 段，其余配置原样保留）。

    只写调用方显式给出的字段（None = 沿用当前值）；数值非法抛 ValueError
    （与 save_box_fallback_setting / save_max_search_setting 的约定一致）。
    """
    with _UI_CONFIG_LOCK:
        data = _load_ui_config()
        current = normalize_box_dom(data.get("box_dom"))
        changes = {
            "enabled": enabled,
            "port": port,
            "stable_interval_seconds": stable_interval_seconds,
            "read_timeout_seconds": read_timeout_seconds,
            "auto_start": auto_start,
            "restart_if_running": restart_if_running,
            "exe_path": exe_path,
            "dom_only": dom_only,
            "ocr_fallback": ocr_fallback,
        }
        for key, value in changes.items():
            if value is not None:
                current[key] = value

        # 显式校验：非法值明确报错（不夹取），避免用户以为保存成功但实际被改。
        for name, caster, low, high in (
                ("port", int, 1, 65535),
                ("stable_interval_seconds", float, 0.0, 2.0),
                ("read_timeout_seconds", float, 0.2, 10.0)):
            value = current.get(name)
            try:
                number = caster(value)
            except (TypeError, ValueError):
                raise ValueError(f"{name} 必须是数字")
            if number != number or number < low or number > high:
                raise ValueError(f"{name} 必须在 {low}..{high} 之间")
            current[name] = number

        current = normalize_box_dom(current)
        data["box_dom"] = current
        atomic_write_ui_config(data)
        return current


def search_time_limit_setting() -> float:
    """一次决策的墙钟预算（秒，0 = 不限制）。"""
    try:
        value = float(_load_ui_config().get(
            "search_time_limit", DEFAULT_SEARCH_TIME_LIMIT))
    except (TypeError, ValueError):
        return DEFAULT_SEARCH_TIME_LIMIT
    return max(0.0, value)


def human_like_settings() -> dict:
    """读取 ui_config.json 的 human_like 段（每次调用都读文件，改完即时生效）。

    缺字段/类型不对时回退默认值；数值做基本收敛，避免配置写坏导致异常。
    """
    cfg = dict(DEFAULT_HUMAN_LIKE)
    data = _load_ui_config().get("human_like")
    if isinstance(data, dict):
        for key in cfg:
            if data.get(key) is not None:
                cfg[key] = data[key]
    try:
        cfg["enabled"] = bool(cfg["enabled"])
        cfg["hand_hover_enabled"] = bool(cfg["hand_hover_enabled"])
        cfg["minion_hover_enabled"] = bool(cfg["minion_hover_enabled"])
        lo = max(0.0, float(cfg["post_delay_min"]))
        hi = max(lo, float(cfg["post_delay_max"]))
        h_lo = max(0.05, float(cfg["hover_min"]))
        h_hi = max(h_lo, float(cfg["hover_max"]))
        m_lo = max(0.05, float(cfg["minion_hover_min"]))
        m_hi = max(m_lo, float(cfg["minion_hover_max"]))
        cfg["post_delay_min"], cfg["post_delay_max"] = lo, hi
        cfg["hover_min"], cfg["hover_max"] = h_lo, h_hi
        cfg["minion_hover_min"], cfg["minion_hover_max"] = m_lo, m_hi
    except (TypeError, ValueError):
        return dict(DEFAULT_HUMAN_LIKE)
    return cfg


def humanization_config():
    """读取 ui_config.json 的 human_like 段并构建完整的 HumanizationConfig 对象。

    支持 preset（fast/balanced/casual）、seed（固定随机种子）以及嵌套配置覆盖，
    同时兼容旧版 9 个扁平字段。可通过环境变量 HS_HUMAN_PRESET / HS_HUMAN_SEED 覆盖。
    """
    from hpc_operator.core.adapters.input.humanization.config import HumanizationConfig

    raw = _load_ui_config().get("human_like")
    data = dict(raw) if isinstance(raw, dict) else {}
    env_preset = _env("HS_HUMAN_PRESET", "").strip()
    if env_preset:
        data["preset"] = env_preset
    env_seed = _env("HS_HUMAN_SEED", "").strip()
    if env_seed:
        data["seed"] = env_seed
    return HumanizationConfig.from_dict(data)


def normalize_user_priority_settings(raw: object = None) -> dict:
    """收敛并校验 `user_priority` 配置字典。"""
    cfg = dict(DEFAULT_USER_PRIORITY)
    if isinstance(raw, dict):
        for key in cfg:
            if raw.get(key) is not None:
                cfg[key] = raw[key]
    try:
        cfg["enabled"] = bool(cfg["enabled"])
        cfg["restore_window_and_cursor"] = bool(cfg["restore_window_and_cursor"])
        cfg["lock_on_manual_play"] = bool(cfg["lock_on_manual_play"])
        cfg["pill_enabled"] = bool(cfg["pill_enabled"])
        idle_s = float(cfg["idle_return_seconds"])
        cfg["idle_return_seconds"] = round(max(1.0, min(10.0, idle_s)), 1)
        rope_s = float(cfg["rope_threshold_seconds"])
        cfg["rope_threshold_seconds"] = round(max(5.0, min(35.0, rope_s)), 1)
        policy = str(cfg["rope_policy"] or "warn_only").strip().lower()
        cfg["rope_policy"] = policy if policy in ("warn_only", "force_takeover") else "warn_only"
        hotkey = str(cfg["hotkey"] or "Alt+R").strip()
        cfg["hotkey"] = hotkey[:40] if hotkey else "Alt+R"
    except (TypeError, ValueError):
        return dict(DEFAULT_USER_PRIORITY)
    return cfg


def user_priority_settings() -> dict:
    """读取 ui_config.json 的 user_priority 段（每次调用实时读取，支持热更新）。"""
    return normalize_user_priority_settings(_load_ui_config().get("user_priority"))


# ---------------------------------------------------------------- 浮窗显示偏好
# 日志浮窗自己的显示开关（与自动化行为无关，纯显示）：
#   show_account: 「账号」行是否显示战网昵称。截图/录屏/开直播时点浮窗里的
#                 眼睛按钮即可一键隐藏（👁 → 👁✖），选择记在 ui_config.json。
DEFAULT_OVERLAY = {"show_account": True}


def overlay_settings() -> dict:
    """读取 ui_config.json 的 overlay 段（缺字段/写坏时回退默认值）。"""
    cfg = dict(DEFAULT_OVERLAY)
    data = _load_ui_config().get("overlay")
    if isinstance(data, dict) and data.get("show_account") is not None:
        cfg["show_account"] = bool(data["show_account"])
    return cfg


def save_overlay_setting(key: str, value) -> dict:
    """把某个浮窗显示偏好写进 ui_config.json 的 overlay 段。

    这是本模块唯一的写操作：浮窗（log_overlay）里点眼睛按钮需要立即持久化，
    而配置文件路径与格式集中在这里，避免各模块各写一份。
    **只改 overlay 段，其余配置（昵称、日志目录、延时、ROI 等）原样保留。**
    """
    if key not in DEFAULT_OVERLAY:
        raise KeyError(f"未知的浮窗配置项：{key}")
    with _UI_CONFIG_LOCK:
        data, _ = _read_ui_config_file()
        section = data.get("overlay")
        section = dict(section) if isinstance(section, dict) else {}
        section[key] = bool(value)
        data["overlay"] = section
        atomic_write_ui_config(data)
    return {**DEFAULT_OVERLAY, **section}


# ---------------------------------------------------------------- 出错反馈
# ui_config.json 的 feedback 段（出错自动截图 + 反馈包导出）。
#   enabled:              总开关。
#   retry_threshold:      同一诊断码连续重试多少次触发一次截图（含该次）。
#   capture_on_error:     出现 ERROR/⚠️ 报错时立即截图。
#   throttle_seconds:     两次截图之间的最短间隔（防止刷屏/刷盘）。
#   max_shots_per_run:    每次运行最多截多少张（兜底上限）。
#   auto_export_on_stop:  自动化停止时是否自动导出反馈 zip。
DEFAULT_FEEDBACK = {
    "enabled": True,
    "retry_threshold": 3,
    "capture_on_error": True,
    "throttle_seconds": 10.0,
    "max_shots_per_run": 30,
    "auto_export_on_stop": False,
    "redact_screenshots": True,
    "debug_to_disk": False,
    "auto_report_enabled": False,
    "auto_report_repo": "Donald-Yip/HSArriver-Turbo",
    "auto_report_cooldown_hours": 24,
    "auto_report_max_per_day": 3,
}
_FEEDBACK_FLOAT_KEYS = ("throttle_seconds",)
_FEEDBACK_INT_KEYS = ("retry_threshold", "max_shots_per_run", "auto_report_cooldown_hours", "auto_report_max_per_day")
_FEEDBACK_BOOL_KEYS = ("enabled", "capture_on_error", "auto_export_on_stop", "redact_screenshots", "debug_to_disk", "auto_report_enabled")
_FEEDBACK_STR_KEYS = ("auto_report_repo",)


def feedback_settings() -> dict:
    """读取 ui_config.json 的 feedback 段（缺字段/写坏时回退默认值）。"""
    cfg = dict(DEFAULT_FEEDBACK)
    data = _load_ui_config().get("feedback")
    if not isinstance(data, dict):
        return cfg
    for key in _FEEDBACK_BOOL_KEYS:
        if data.get(key) is not None:
            cfg[key] = bool(data[key])
    for key in _FEEDBACK_INT_KEYS:
        if data.get(key) is None:
            continue
        try:
            value = int(data[key])
        except (TypeError, ValueError):
            continue
        if value >= 1:
            cfg[key] = value
    for key in _FEEDBACK_FLOAT_KEYS:
        if data.get(key) is None:
            continue
        try:
            value = float(data[key])
        except (TypeError, ValueError):
            continue
        if value >= 0:
            cfg[key] = value
    for key in _FEEDBACK_STR_KEYS:
        if data.get(key) is not None:
            text = str(data[key]).strip()
            if text:
                cfg[key] = text
    return cfg


def save_feedback_setting(key: str, value) -> dict:
    """把 feedback 段里的某一项写进 ui_config.json（只改这一段）。"""
    if key not in DEFAULT_FEEDBACK:
        raise KeyError(f"未知的反馈配置项：{key}")
    with _UI_CONFIG_LOCK:
        data, _ = _read_ui_config_file()
        section = data.get("feedback")
        section = dict(section) if isinstance(section, dict) else {}
        if key in _FEEDBACK_BOOL_KEYS:
            section[key] = bool(value)
        elif key in _FEEDBACK_INT_KEYS:
            try:
                number = int(value)
            except (TypeError, ValueError):
                raise ValueError(f"{key} 必须是整数")
            if number < 1:
                raise ValueError(f"{key} 必须 ≥ 1")
            section[key] = number
        elif key in _FEEDBACK_STR_KEYS:
            section[key] = str(value or "").strip()
        else:
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"{key} 必须是数字")
            if number < 0:
                raise ValueError(f"{key} 必须 ≥ 0")
            section[key] = number
        data["feedback"] = section
        atomic_write_ui_config(data)
    return {**DEFAULT_FEEDBACK, **section}


# ---------------------------------------------------------------- 进入对战
# ui_config.json 的 battle_entry 段（「一键进入对战」的行为参数）。
#   deck_index: **已停用的旧设置**（用户 2026-10-23 口径：自动化不再每局自动点
#               卡组，避免覆盖手选）。保留读写只为兼容旧配置与 `deck --clear`；
#               选卡组请用 `deck-click N` / `enter-battle --deck N`。
#   check_interval_seconds: 等界面时"识别一次 / 点一次中心"的间隔。
#   *_timeout_seconds: 等主界面 / 等选择套牌界面的超时，超时就退出（绝不盲点）。
DEFAULT_BATTLE_ENTRY = {
    "deck_index": None,
    "check_interval_seconds": 3.0,
    "main_menu_timeout_seconds": 180.0,
    "deck_select_timeout_seconds": 90.0,
}
_BATTLE_ENTRY_FLOAT_KEYS = (
    "check_interval_seconds",
    "main_menu_timeout_seconds",
    "deck_select_timeout_seconds",
)


def battle_entry_settings() -> dict:
    """读取 ui_config.json 的 battle_entry 段（缺字段/写坏时回退默认值）。

    `deck_index` 已是**停用的旧设置**：只用于状态显示/兼容旧配置，
    自动化不再按它点卡组。
    """
    cfg = dict(DEFAULT_BATTLE_ENTRY)
    data = _load_ui_config().get("battle_entry")
    if not isinstance(data, dict):
        return cfg
    raw = data.get("deck_index")
    if raw is None or str(raw).strip() == "":
        cfg["deck_index"] = None
    else:
        try:
            index = int(raw)
        except (TypeError, ValueError):
            index = 0
        cfg["deck_index"] = index if 1 <= index <= 9 else None
    for key in _BATTLE_ENTRY_FLOAT_KEYS:
        if data.get(key) is None:
            continue
        try:
            value = float(data[key])
        except (TypeError, ValueError):
            continue
        if value > 0:
            cfg[key] = value
    return cfg


def save_battle_entry_setting(key: str, value) -> dict:
    """把 battle_entry 段里的某一项写进 ui_config.json（只改这一段）。

    `deck_index=None` 只用于清掉停用的旧自动选卡组设置；自动化已不读取它。
    非法值抛 ValueError，让接口层把话说清楚，而不是悄悄写成默认值。
    """
    if key not in DEFAULT_BATTLE_ENTRY:
        raise KeyError(f"未知的 battle_entry 配置项：{key}")
    with _UI_CONFIG_LOCK:
        data, _ = _read_ui_config_file()
        section = data.get("battle_entry")
        section = dict(section) if isinstance(section, dict) else {}
        if key == "deck_index":
            if value is None or str(value).strip() == "":
                section[key] = None
            else:
                try:
                    index = int(value)
                except (TypeError, ValueError):
                    raise ValueError("卡组序号必须是 1-9 的整数（或留空表示不自动选）")
                if not 1 <= index <= 9:
                    raise ValueError("卡组序号必须是 1-9（选择套牌界面当前页只有 9 格）")
                section[key] = index
        elif key in _FEEDBACK_STR_KEYS:
            section[key] = str(value or "").strip()
        else:
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"{key} 必须是数字")
            if number <= 0:
                raise ValueError(f"{key} 必须大于 0")
            section[key] = number
        data["battle_entry"] = section
        atomic_write_ui_config(data)
    return {**DEFAULT_BATTLE_ENTRY, **section}


# ---------------------------------------------------------------- 模式选择
# ui_config.json 顶层 `mode_click` 段：「手动切换对战模式」的点击坐标覆盖。
# 键：menu_open（打开模式菜单的按钮）+ wild / standard / casual（三个模式）。
# 值：[x, y] 两元素数值数组，1920x1080 客户区相对坐标。
#
# 默认值**不在这里硬编码**：坐标的唯一来源是 screen_regions.MODE_POINTS
# （2026-10 实机截图实测），这样校准窗口、叠加层、截图标记与这里的默认值永远
# 同一个数。`hsctl screenshot --points mode` 可以把这几个点在图上画出来核对。
def _mode_click_defaults() -> dict:
    try:
        from hpc_operator.viewport.screen_regions import mode_click_points

        return {key: tuple(point) for key, point in mode_click_points().items()}
    except Exception:
        # screen_regions 不可用（理论上不会）时给一份内联兜底，保证点击有坐标可用。
        return {
            "menu_open": (1405, 55),
            "wild": (617, 380),
            "standard": (955, 375),
            "casual": (1290, 380),
        }


_MODE_CLICK_DEFAULTS = _mode_click_defaults()


def load_mode_click_points() -> dict:
    """读取 ui_config.json 顶层 `mode_click` 段的坐标覆盖（默认值打底）。

    返回合并后的完整表 {key: (x, y)}。宽容读取：只接受 2 元素数值数组，
    格式不对的项忽略并回退默认值——这个文件主要由程序写，手改出错不该
    让脚本拒启。每次调用重新读盘，改完 json 立即生效。
    """
    points = {key: tuple(value) for key, value in _MODE_CLICK_DEFAULTS.items()}
    section = _load_ui_config().get("mode_click")
    if not isinstance(section, dict):
        return points
    for key, default in _MODE_CLICK_DEFAULTS.items():
        raw = section.get(key)
        if (
            isinstance(raw, (list, tuple))
            and len(raw) == 2
            and all(isinstance(v, (int, float)) for v in raw)
        ):
            points[key] = (float(raw[0]), float(raw[1]))
    return points


def default_mode_click_points() -> dict:
    """代码默认的模式点击点（不含 ui_config.json 覆盖；测试与提示用）。"""
    return {key: tuple(value) for key, value in _MODE_CLICK_DEFAULTS.items()}


def _battle_click_defaults() -> dict:
    try:
        from hpc_operator.viewport.screen_regions import battle_click_points

        return {key: tuple(point) for key, point in battle_click_points().items()}
    except Exception:
        return {}


_BATTLE_CLICK_DEFAULTS = _battle_click_defaults()


def load_battle_click_points() -> dict:
    """读取 ui_config.json 的 `battle_click` 点击点覆盖（默认值打底）。"""
    points = {key: tuple(value) for key, value in _BATTLE_CLICK_DEFAULTS.items()}
    section = _load_ui_config().get("battle_click")
    if not isinstance(section, dict):
        return points
    for key, default in _BATTLE_CLICK_DEFAULTS.items():
        raw = section.get(key)
        if (
            isinstance(raw, (list, tuple))
            and len(raw) == 2
            and all(isinstance(v, (int, float)) for v in raw)
        ):
            points[key] = (float(raw[0]), float(raw[1]))
    return points


def default_battle_click_points() -> dict:
    """代码默认的战斗界面点击点（不含用户覆盖）。"""
    return {key: tuple(value) for key, value in _BATTLE_CLICK_DEFAULTS.items()}


# ---------------------------------------------------------------- 日志 / 快照
# 读取 Power.log 到尾部(EOF)后、等待下一新行的轮询间隔（秒）。
# 原先 0.2s 且连续两次 EOF 才返回，静止时每轮阻塞 0.4s；缩短后主循环对
# 日志的响应延迟大幅下降，空轮询 CPU 开销仍很低。经 HS_LOG_TAIL_WAIT_INTERVAL 覆盖。
LOG_TAIL_WAIT_INTERVAL = float(_env("HS_LOG_TAIL_WAIT_INTERVAL", "0.05"))
# game_state 快照（调试用 log/game_state_snapshot.txt）写盘的最小间隔（秒）。
# 日志每次变化都全量序列化整个 log_state 会拖慢主循环，故节流到每 N 秒一次。
# 调小能更频繁留档，但更吃 CPU/磁盘。经 HS_SNAPSHOT_WRITE_INTERVAL 覆盖。
SNAPSHOT_WRITE_INTERVAL = float(_env("HS_SNAPSHOT_WRITE_INTERVAL", "5.0"))

# ---------------------------------------------------------------- 卡牌数据下载
# 炉石卡牌 JSON 数据源（hearthstonejson.com，zhCN 最新版本）。
# 用于 cards.json 缺失时联网下载、以及未知卡牌触发一次重下载补齐名称。
# 可通过 HS_JSON_URL 指向镜像/本地文件。
JSON_URL = _env(
    "HS_JSON_URL", "https://api.hearthstonejson.com/v1/latest/zhCN/cards.json"
)
# 联网下载/重下载的超时（秒）。防止无网/慢网时主循环被 requests.get 卡死。
# 经 HS_DOWNLOAD_TIMEOUT_SECONDS 覆盖。
DOWNLOAD_TIMEOUT_SECONDS = int(_env("HS_DOWNLOAD_TIMEOUT_SECONDS", "30"))

# ---------------------------------------------------------------- OCR 模型目录
# PaddleOCR 模型所在目录（det/rec/cls 三个 ppocrv4 子模型）。
# 用于：PaddleOcrAdapter.load() 加载模型；缺模型会报 OCR 不可用。
# 来源优先级：环境变量 HS_OCR_MODEL_ROOT >
#             %LOCALAPPDATA%/AutoHS/ocr_models/paddleocr（默认自动探测）。
OCR_MODEL_ROOT = os.environ.get("HS_OCR_MODEL_ROOT") or os.path.normpath(
    os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
        "AutoHS",
        "ocr_models",
        "paddleocr",
    )
)


# ---------------------------------------------------------------- 推荐自动化调优
# 校准工具可以写回 ui_config.json 的区域键白名单（同时是 RecommendationConfig
# 的字段名）。新增一个可校准区域时，这里和 screen_regions.CALIBRATION_TARGETS
# 一起加即可。
_USER_BOX_KEYS = (
    "recommendation_roi",
    # 换牌阶段专用：比回合推荐区域更大，能框住最多 4 条留牌建议。
    "mulligan_recommendation_roi",
    "mulligan_confirm_roi",
    "turn_end_button_roi",
    "ai_win_rate_roi",
    "ai_win_rate_wide_roi",
    "post_game_start_roi",
    "post_game_rank_roi",
    # 界面识别（battle_entry）：主界面「传统对战」文字框、
    # 选择套牌界面「选择套牌」标题框、9 个卡组网格框。
    "main_menu_battle_roi",
    "deck_select_title_roi",
    "deck_grid_roi",
)


def _roi_declared_client(data: dict) -> bool:
    """ui_config.json 是否**可信地**声明了 ROI 是客户区相对坐标。

    文件里的 ``roi_frame`` 只是一个声明；它还可能是假的（详见
    `display_mapping.roi_frame_is_credible`：在炉石最小化时按保存，存下来的其实
    是屏幕坐标）。所以这里不光看标记，还要验证每个框都落在客户区坐标的可能
    范围内，否则整份配置按"屏幕坐标"处理。
    """
    if str(data.get("roi_frame") or "").strip().lower() != "client":
        return False
    try:
        from hpc_operator.viewport.display_mapping import roi_frame_is_credible
    except Exception:
        return True  # 拿不到判定逻辑时尊重文件里的声明
    boxes = [data[key] for key in _USER_BOX_KEYS if key in data]
    if not boxes:
        return True
    return bool(roi_frame_is_credible(boxes))


_ROI_FRAME_WARNED = False


def _interpret_roi(box, declared_client: bool, default):
    """把配置里的一个框解释成**客户区相对坐标**（口径见 display_mapping）。

    `default` 是代码默认值：与它完全相同的值说明用户没校准过这一项（默认值本来
    就是客户区相对口径），`interpret_roi_box` 会原样返回。
    """
    global _ROI_FRAME_WARNED
    try:
        from hpc_operator.viewport.display_mapping import display_mapping, interpret_roi_box

        mapping = display_mapping()
        converted = interpret_roi_box(
            box, mapping, declared_client=declared_client, default=default
        )
    except Exception:
        return box
    if tuple(converted) != tuple(box) and not _ROI_FRAME_WARNED:
        # 只提示一次：每局都会重建配置，反复刷屏没有意义。
        _ROI_FRAME_WARNED = True
        print(
            "[配置] ui_config.json 里的 ROI 没有「客户区相对」标记（或标记不可信），"
            "已按**屏幕坐标**换算成客户区相对坐标 —— 框仍跟着炉石窗口走；"
            "用校准工具按一次 S 保存即固定该口径。"
        )
    return converted


def _user_box(key: str, default=None) -> Optional[tuple[int, int, int, int]]:
    """读取 ui_config.json 顶层某个区域键，返回**客户区相对坐标**。

    校准工具 calibrate_roi.py 把拖拽的结果写入该文件；这里在每次创建配置时
    应用（打包版/源码版路径一致：应用目录=本文件所在目录）。
    未配置或格式非法时返回 None，调用方继续用代码默认值。

    坐标口径（详见 display_mapping 的模块文档）：**客户区相对**（基准 1920×1080），
    不是屏幕坐标；窗口不在屏幕原点/不是 1920×1080 时由 display_mapping 换算。
    允许**负值**——盒子面板是独立窗口，可以挂在炉石客户区左上角之外，按 ≥0
    夹取会把框挤成空框，反而更糟。这里只校验 left<right && top<bottom。

    `default` 是该字段的代码默认值（用于识别"用户没校准过这一项"），以及
    老配置/口径不可信时按屏幕坐标换算的依据，见 `display_mapping.interpret_roi_box`。
    """
    try:
        cfg_path = ROOT / "ui_config.json"
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        vals = tuple(int(v) for v in data.get(key))
        if len(vals) != 4 or not (vals[0] < vals[2] and vals[1] < vals[3]):
            return None
    except Exception:
        return None
    return _interpret_roi(vals, _roi_declared_client(data), default)


def _code_default(key: str):
    """某个 ROI 字段的**代码默认值**（从 RecommendationConfig 的字段定义读）。

    单独取值是为了让下面两个便捷函数与 `__post_init__` 用同一套口径判断，
    而不是各自复制一份默认值（复制迟早会改岔）。
    """
    try:
        field = RecommendationConfig.__dataclass_fields__.get(key)
        if field is not None:
            return field.default
    except Exception:
        pass
    return None


# 可通过 ui_config.json 的 delays 段覆盖的延时字段白名单。
# 这些字段默认取下方 RecommendationConfig 的上游时序值，但用户可在
# ui_config.json 里写 "delays": { "<字段名>": <数值> } 逐个覆盖，避免写死。
# 对应 Web「⏱️ 延时设置」卡片与 /api/delays 接口。
_USER_DELAY_KEYS = (
    "mulligan_ready_delay_seconds",
    "mulligan_post_ocr_delay_seconds",
    "mulligan_retry_delay_seconds",
    "post_action_delay_seconds",
    "draw_extra_delay_per_card_seconds",
    "discover_target_delay_seconds",
    "ocr_preprocess_scale",
)

# 已废弃的「固定回合开始延时」：R18 起我方回合就绪改为 OCR 右侧「结束回合」按钮
# （见 RecommendationConfig.turn_start_probe_interval_seconds），运行期**不再读取**
# 这两个值。这里集中登记，用来把网页 / CLI / 接口 / 旧 ui_config.json 里的残留
# 一并清掉——别再让用户调一个不会生效的开关（2026-11-01 用户反馈）。
_DEPRECATED_DELAY_KEYS = (
    "first_turn_per_card_delay_seconds",
    "pre_action_delay_seconds",
)


def _user_delays() -> dict:
    """读取用户可修改的延时（ui_config.json 的 delays 段）。

    返回仅含“合法数值”的键：只接受 >=0 的浮点数，非法/缺失的字段直接忽略，
    从而让该类字段继续用 RecommendationConfig 的默认值。这样每次实例化都会
    重新读文件，Web 保存后无需重启即对新开局/下回合生效。
    """
    try:
        cfg_path = ROOT / "ui_config.json"
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        delays = data.get("delays") or {}
        result = {}
        for key in _USER_DELAY_KEYS:
            if key in delays:
                try:
                    value = float(delays[key])
                except (TypeError, ValueError):
                    continue
                if value >= 0:
                    result[key] = value
        return result
    except Exception:
        return {}


@dataclass(frozen=True)
class RecommendationConfig:
    """推荐自动化全局配置（所有实测调优数值集中于此，附来源说明）。

    本类是 frozen（不可变）dataclass，字段默认值即“上游时序/实测最佳值”。
    __post_init__ 会把 ui_config.json 里用户覆盖的推荐ROI、确认ROI、延时
    逐项覆盖到实例上，从而实现“代码默认 < 用户配置”。
    """

    # ------------------------------------------------------------------ 屏幕
    # 分辨率必须与炉石传说一致（程序校验用），DPI 100%。
    desktop_size: tuple[int, int] = (1920, 1080)
    desktop_dpi: int = 96

    # 盒子面板完整区域（屏幕坐标 left, top, right, bottom）。
    # 覆盖左侧“打法参考A”推荐面板：宽 271，高 938。
    # 可通过 ui_config.json 的 recommendation_roi 覆盖（校准工具写入）。
    recommendation_roi: tuple[int, int, int, int] = (7, 92, 202, 492)

    # 换牌阶段专用的推荐面板区域：比回合推荐区域更大，兼容最多 4 张留牌的
    # 建议（回合 OCR 仍用上面的小区域，避免放大截图拖慢每回合识别）。
    # 可通过 ui_config.json 的 mulligan_recommendation_roi 覆盖（校准工具写入）。
    # 默认按左侧整块面板给足：宽 271、高 770，可覆盖 4 条留牌。
    mulligan_recommendation_roi: tuple[int, int, int, int] = (7, 92, 278, 860)

    # ------------------------------------------------------------------ 稳定帧
    # 读取面板需连续 stable_frames 帧识别出相同文本才算稳（防动画中间帧）。
    # 面板在卡片入场/动画期会闪烁，取 2 帧同文本可滤掉不稳定的中间帧。
    # max_attempts=4：换牌那几行字在小窗口/面板刷新期会在两三种读法之间跳，
    # 给 4 帧才能让"同一结论出现 2 次"的兜底真正生效（见 stable_reader.read）。
    max_attempts: int = 4
    stable_frames: int = 2
    # 单行识别置信度低于该值即视为"读不清"重试。太低会误读（点错牌），
    # 太高会频繁重试（卡节奏），0.70 是精度/速度的实测折中。
    min_ocr_confidence: float = 0.70
    # 识别到“不稳定/读不清”后，再次截图+OCR 之间的等待间隔（秒）。
    retry_interval_seconds: float = 0.1

    # ------------------------------------------------------------------ 换牌
    # 每局进入换牌阶段后等待 N 秒，再开始识图和换牌操作（上游时序）。
    # 作用：留出时间让盒子留牌面板就位、避免开局日志/截图尚未稳定。
    # 用户当前设为 18s（本地调优）。可通过 delays 段覆盖。
    mulligan_ready_delay_seconds: float = 18.0
    # 换牌建议已稳定识别后到实际点击之间的缓冲（秒）。
    # 用户当前设为 1s（防止面板动画中间帧导致点错）。可通过 delays 段覆盖。
    mulligan_post_ocr_delay_seconds: float = 1.0
    # 换牌阶段“重试”之间的等待间隔（秒）。区别于上面的 post_ocr：
    # post_ocr 是“识别成功 → 点击”的单次缓冲；本字段是“面板未就绪 /
    # 推荐暂不可执行 / 确认仍未消失”时，每轮重试前等多久。
    # 上游把 post_ocr 设为 0 后，若重试也复用它会变成 0 秒忙等（CPU 空转、
    # 疯狂截图）。因此单独设一个默认 5s 的重试间隔，保证失败后的重试有退避。
    mulligan_retry_delay_seconds: float = 5.0
    # 换牌"确认"按钮区域（屏幕坐标 left, top, right, bottom）。
    # 对齐 commit_choose_card 的点击点 (960,850)，以该点为中心外扩。
    # 点击确认后该按钮消失；仍能识别到"确认"说明换牌未提交成功，需重试。
    # 可通过 ui_config.json 的 mulligan_confirm_roi 覆盖。
    mulligan_confirm_roi: tuple[int, int, int, int] = (860, 810, 1060, 890)

    # 战斗界面右侧「结束回合」按钮。日志判到我方回合后，OCR 必须在这里读到
    # 「结束回合」才开始读取推荐；读不到就每 turn_start_probe_interval_seconds
    # 复查一次。可通过 ui_config.json 的 turn_end_button_roi 校准。
    turn_end_button_roi: tuple[int, int, int, int] = (1380, 430, 1600, 570)

    # 盒子「AI胜率 X%」浮动条区域（开了自动投降时 OCR 读取）。
    # 主区域读不到时用 ai_win_rate_wide_roi（= 主区域外扩一圈）再读一次兜底。
    # 两者都可通过 ui_config.json 同名键覆盖（校准工具写入）。
    ai_win_rate_roi: tuple[int, int, int, int] = (110, 8, 270, 48)
    ai_win_rate_wide_roi: tuple[int, int, int, int] = (95, 0, 300, 60)

    # 每局结束（结算界面）底部的「开始」按钮区域。
    # 作用有两个：① OCR 判定它有没有出现（出现即收尾完成）；② 点击点取它的
    # 正中心（默认 (1400,900)）。用户可以在校准窗口里拖这个框——框中心就是
    # 实际点击的位置，所以按钮挪了位置也能自己校正。
    # 可通过 ui_config.json 的 post_game_start_roi 覆盖（校准工具写入）。
    post_game_start_roi: tuple[int, int, int, int] = (1325, 865, 1475, 935)

    # 选择套牌界面右上角的段位名次数字区域（点「开始匹配」前读取）。
    # 未上传说时这里是空白（靠"亮像素太少"跳过 OCR）；上了传说后框内是名次
    # 数字本身。不同分辨率/窗口位置下这个位置会偏，所以**可校准**：
    # 可通过 ui_config.json 的 post_game_rank_roi 覆盖（校准窗口里能拖）。
    post_game_rank_roi: tuple[int, int, int, int] = (1230, 180, 1385, 225)

    # ------------------------------------------------------------ 界面识别
    # 主界面「传统对战」**文字**框：脚本在框内（±5px）找「传统对战」这四个字的
    # 图案（灰度 NCC，实测真值 1.000、旁边同款银条的「酒馆战棋」只有 0.44），
    # 认到就点**框中心**。所以框要贴着那四个字拖，不用框整条银条。
    # 皮肤/补丁改了字的颜色或反色时，用 `hsctl ui --learn` 按当前框从当前画面重裁。
    # 可通过 ui_config.json 的 main_menu_battle_roi 覆盖（校准工具写入）。
    main_menu_battle_roi: tuple[int, int, int, int] = (832, 317, 1091, 344)

    # 选择套牌界面「选择套牌」**标题**框（客户区相对坐标，只框那四个字）。
    # 用它判"是不是停在选卡组界面"：标题**始终在**，而「开始」按钮在没选中
    # 卡组时是不出现的 —— 若只认「开始」，脚本会一直认不出界面、反复点画面
    # 中心直到超时（用户 2026-10-11 反馈的死循环）。
    # 可通过 ui_config.json 的 deck_select_title_roi 覆盖（校准工具写入）。
    deck_select_title_roi: tuple[int, int, int, int] = (671, 123, 775, 147)

    # 选择套牌界面的 9 个卡组**整块**区域：脚本按 3×3 均分得到 9 个点击点
    # （实测列 486/729/968、行 318/534/750，每格约 226×198），并逐个检查格子里
    # 有没有"名牌白字"——只有像卡组的那一格才会被点，避免在别的界面上乱点。
    # 可通过 ui_config.json 的 deck_grid_roi 覆盖（校准工具写入）。
    deck_grid_roi: tuple[int, int, int, int] = (366, 210, 1089, 858)

    # 我方回合开始后，右侧「结束回合」按钮的 OCR 复查间隔。
    turn_start_probe_interval_seconds: float = 2.0

    # 结束回合被开局强制选择面板遮住时，检查模态技能推荐的间隔。
    modal_choice_probe_interval_seconds: float = 3.0

    # 技能/拼装点击后日志暂时没变化时，先等这么久再重试，避免快速重击。
    unconfirmed_retry_delay_seconds: float = 3.0

    # 旧版的固定回合开始延时（每张开局卡 / 每回合前）已移除：现在以右侧
    # 「结束回合」按钮的 OCR 结果作为就绪信号。这两个字段**保留只为兼容已有
    # 构造调用**（不怕传，但传了不生效），运行期不再读取，也不在网页 / CLI /
    # 接口的延时字段白名单里（见 _DEPRECATED_DELAY_KEYS）。
    first_turn_per_card_delay_seconds: float = 0.0
    pre_action_delay_seconds: float = 0.0

    # ------------------------------------------------------------------ 出牌
    # 一次操作执行完成之后到下轮截图+OCR 的延时（0 = 立即开始）；
    # >0 会拉开操作间距，让盒子有时间更新。
    post_action_delay_seconds: float = 0.5
    # 抽牌额外延时（秒/张）：我方回合里抽到牌时，在「操作后延时」之外再等。
    #   * 每回合开始那一下的常规抽 1 张不算（那 1 张是免费的）；
    #   * 同一回合里再多抽的（例如开局一次抽 2 张）要算；
    #   * 回合内任何操作触发的抽牌，每张都算。
    # 作用：抽牌会连带手牌动画 + 盒子面板刷新，等够了再截图/OCR 才不会读到旧推荐。
    # 可通过 ui_config.json 的 delays 段覆盖（网页「延时设置」可调，0 = 关闭）。
    draw_extra_delay_per_card_seconds: float = 1.0
    # 抉择/发现选项点完之后，到点「选项自带的目标」之间的等待（秒）。
    # 鲍勃「招募随从」（选完选项还要点一个对方随从）这类牌：选项菜单收起、目标
    # 高亮出现需要一点时间，太早点会点空。可通过 delays 段覆盖（网页可调）。
    discover_target_delay_seconds: float = 0.3
    # 单次读取（截图+OCR+解析）的超时保护（秒）。
    recognition_timeout_seconds: float = 2.0
    # 单次执行（点击操作）结果的等待/校验超时（秒）。
    result_timeout_seconds: float = 5.0

    # ------------------------------------------------------------------ OCR
    # 预处理缩放倍数：1.5x 是实测识别精度/速度最佳点
    # （1.0x 快约 28% 但识别率下降不可接受；3.0x 无效且慢）。
    # 上游取 1.4；仍可用环境变量 OCR_PREPROCESS_SCALE 临时覆盖。
    ocr_preprocess_scale: float = 1.4
    # 客户区小于基准 1920×1080 时的 OCR 放大补偿上限（见 stable_reader._client_upscale）。
    # ROI 抓图按客户区缩放，客户区越小面板像素越少；按 1/客户区缩放 把字号补回来，
    # 但补太多会让 OCR 变慢、可能拖崩 recognition_timeout_seconds，故设上限。
    # 2.0 是保守值（客户区约 960×540 时刚好补满）；调大更清晰但更慢。
    ocr_small_window_max_upscale: float = 2.0
    # 自动线程数上下限：OpenMP/MKL 线程默认取机器物理核数，
    # 低于下限取下限，高于上限取上限（高核数 CPU 开满会导致每线程 MKL/OpenMP
    # 张量池按线程数成倍膨胀）；显式环境变量 OMP_NUM_THREADS 仍可覆盖。
    ocr_thread_min: int = 4
    ocr_thread_max: int = 6
    # 调试用：每次 OCR 的实际输入图按顺序存盘目录（空 = 关闭）。
    # 若开启，会在该目录下生成 run_<HHMMSS>/001_*.png 系列，便于排查“识别
    # 到了什么图”。优先被环境变量 OCR_FRAME_DIR 覆盖。
    ocr_frame_dump_dir: str = ""

    def __post_init__(self) -> None:
        # 用户可覆盖项依次应用（代码默认 < ui_config.json）：
        # 1) 校准工具写入的各区域 ROI；2) 各延时。
        # 传当前值作为 default：与它相同的配置项说明用户没校准过（也就谈不上
        # 换算），且老配置/口径不可信时用它判断"这个框是不是屏幕坐标"。
        for key in _USER_BOX_KEYS:
            box = _user_box(key, getattr(self, key))
            if box is not None:
                object.__setattr__(self, key, box)
        # 用户可在 ui_config.json 的 delays 段覆盖延时（默认采用上游时序）。
        for key, value in _user_delays().items():
            object.__setattr__(self, key, value)
