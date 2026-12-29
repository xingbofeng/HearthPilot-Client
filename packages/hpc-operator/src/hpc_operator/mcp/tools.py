"""Protocol v1.1 MCP tool implementations & dry-run sandbox for `hpc-operator`."""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Optional

from hpc_protocol import (
    CardEntityView,
    ChoiceOptionView,
    DecisionSubmission,
    DecisionTrace,
    GameObservation,
    ManifestValidationError,
    PlayerSideView,
    ProtocolActionError,
    load_manifest,
)

from hpc_operator.perception.card_catalog import CLASS_ZH_TO_ENUM, card_eligible_for_hero_class, default_catalog
from hpc_operator.perception.observation_adapter import enumerate_legal_actions
from hpc_operator.runtime import sdk_host
from hpc_operator.runtime.local_ipc import LocalEngineIpcClient
from hpc_operator.runtime.runners import SubprocessStrategyRunner
from hpc_operator.telemetry.sample_library import get_sample_library
from hpc_operator.telemetry.sample_library.redaction import SampleRedactor

from .scaffold import scaffold_strategy_project


def _build_observation_from_archived_step(
    row_meta: dict[str, Any],
    step: dict[str, Any],
    *,
    include_card_text: bool = True,
) -> GameObservation:
    """Reconstruct a canonical `GameObservation` (with `legal_actions`) from an archived sample step."""
    from hpc_operator.core.adapters.legacy.card_queries import card_text

    def _txt(cid: str) -> str:
        if not include_card_text or not cid:
            return ""
        try:
            return str(card_text(cid) or "")
        except Exception:
            return ""

    board = step.get("board") or {}
    me_d = board.get("me") or {}
    opp_d = board.get("opponent") or {}

    me_hand = tuple(
        CardEntityView(
            slot=max(0, int(c.get("slot", i + 1)) - 1),
            entity_id=int(c.get("entity_id") or 0) or None,
            card_id=str(c.get("card_id") or ""),
            name_zh=str(c.get("name_zh") or ""),
            card_type=str(c.get("card_type") or "UNKNOWN"),  # type: ignore[arg-type]
            cost=int(c.get("cost") or 0),
            can_use=bool(c.get("can_use", False)),
            is_coin=bool(c.get("is_coin", False)),
            card_text_zh=_txt(str(c.get("card_id") or "")),
        )
        for i, c in enumerate(me_d.get("hand") or ())
    )
    me_board = tuple(
        CardEntityView(
            slot=max(0, int(m.get("slot", i + 1)) - 1),
            entity_id=int(m.get("entity_id") or 0) or None,
            card_id=str(m.get("card_id") or ""),
            name_zh=str(m.get("name_zh") or ""),
            card_type="LOCATION" if m.get("is_location") else "MINION",
            atk=int(m.get("atk") or 0),
            health=int(m.get("hp") or 0),
            max_health=int(m.get("max_hp") or 0),
            can_attack=bool(m.get("can_attack", False)),
            can_use=bool(m.get("is_location") and not m.get("dormant")),
            taunt=bool(m.get("taunt", False)),
            divine_shield=bool(m.get("divine_shield", False)),
            stealth=bool(m.get("stealth", False)),
            frozen=bool(m.get("frozen", False)),
            poisonous=bool(m.get("poisonous", False)),
            reborn=bool(m.get("reborn", False)),
            dormant=int(m.get("dormant") or 0),
            is_location=bool(m.get("is_location", False)),
            card_text_zh=_txt(str(m.get("card_id") or "")),
        )
        for i, m in enumerate(me_d.get("board") or ())
    )
    opp_board = tuple(
        CardEntityView(
            slot=max(0, int(m.get("slot", i + 1)) - 1),
            entity_id=int(m.get("entity_id") or 0) or None,
            card_id=str(m.get("card_id") or ""),
            name_zh=str(m.get("name_zh") or ""),
            card_type="LOCATION" if m.get("is_location") else "MINION",
            atk=int(m.get("atk") or 0),
            health=int(m.get("hp") or 0),
            max_health=int(m.get("max_hp") or 0),
            taunt=bool(m.get("taunt", False)),
            divine_shield=bool(m.get("divine_shield", False)),
            stealth=bool(m.get("stealth", False)),
            frozen=bool(m.get("frozen", False)),
            dormant=int(m.get("dormant") or 0),
            is_location=bool(m.get("is_location", False)),
            card_text_zh=_txt(str(m.get("card_id") or "")),
        )
        for i, m in enumerate(opp_d.get("board") or ())
    )
    choices = tuple(
        ChoiceOptionView(
            slot=max(0, int(ch.get("slot", i + 1)) - 1),
            entity_id=int(ch.get("entity_id") or 0) or None,
            card_id=str(ch.get("card_id") or ""),
            name_zh=str(ch.get("name_zh") or ""),
            card_text_zh=_txt(str(ch.get("card_id") or "")),
        )
        for i, ch in enumerate(board.get("choices") or ())
    )
    phase_val = str(step.get("phase") or "MAIN_ACTION").upper()
    if phase_val == "REWIND":
        phase_val = "TIMELINE"
    if phase_val not in ("MULLIGAN", "MAIN_ACTION", "CHOICE", "TIMELINE"):
        phase_val = "MAIN_ACTION"

    mid = str(row_meta.get("match_id") or "sample")
    turn_no = int(step.get("turn") or 1)
    step_idx = int(step.get("step_index") or 1)
    base_obs = GameObservation(
        state_fingerprint=f"{mid}:t{turn_no}:s{step_idx}:{phase_val}",
        match_id=mid,
        log_revision=step_idx,
        turn=turn_no,
        phase=phase_val,  # type: ignore[arg-type]
        is_my_turn=True,
        deck_name=str(row_meta.get("my_deck_name") or ""),
        deck_code=str(row_meta.get("my_deck_code") or ""),
        me=PlayerSideView(
            player_id=1,
            hero_class=str(me_d.get("hero_class") or row_meta.get("my_class") or "UNKNOWN"),
            hero=CardEntityView(
                entity_id=64,
                card_type="HERO",
                card_id=str(me_d.get("card_id") or ""),
                atk=int(me_d.get("atk") or 0),
                health=int(me_d.get("hp") or 30),
                max_health=int(me_d.get("max_hp") or 30),
                armor=int(me_d.get("armor") or 0),
                can_attack=int(me_d.get("atk") or 0) > 0,
            ),
            mana=int(me_d.get("mana") or 0),
            max_mana=int(me_d.get("max_mana") or 0),
            hand=me_hand,
            hand_count=len(me_hand),
            board=me_board,
            deck_count=int(me_d.get("deck_count") or 15),
        ),
        opponent=PlayerSideView(
            player_id=2,
            hero_class=str(opp_d.get("hero_class") or row_meta.get("opp_class") or "UNKNOWN"),
            hero=CardEntityView(
                entity_id=66,
                card_type="HERO",
                card_id=str(opp_d.get("card_id") or ""),
                atk=int(opp_d.get("atk") or 0),
                health=int(opp_d.get("hp") or 30),
                max_health=int(opp_d.get("max_hp") or 30),
                armor=int(opp_d.get("armor") or 0),
            ),
            board=opp_board,
            hand_count=int(opp_d.get("hand_count") or 0),
            deck_count=int(opp_d.get("deck_count") or 15),
            secret_count=int(opp_d.get("secrets_count") or 0),
        ),
        choice_kind="DISCOVER" if (phase_val == "CHOICE" and choices) else None,
        choice_options=choices,
    )
    return GameObservation(
        **{**base_obs.__dict__, "legal_actions": enumerate_legal_actions(base_obs)}
    )


def _default_sandbox_observation(*, include_card_text: bool = True) -> GameObservation:
    """Built-in realistic mid-game Standard board frame when `SampleLibrary` is empty."""
    from hpc_operator.core.adapters.legacy.card_queries import card_text

    def _txt(cid: str) -> str:
        return str(card_text(cid) or "") if include_card_text else ""

    base = GameObservation(
        state_fingerprint="sandbox:t4:r12:c0:MAIN_ACTION",
        match_id="sandbox_demo",
        log_revision=12,
        turn=4,
        phase="MAIN_ACTION",
        is_my_turn=True,
        rope_remaining_sec=65.0,
        deck_name="打脸法",
        me=PlayerSideView(
            player_id=1,
            hero_class="MAGE",
            hero=CardEntityView(entity_id=64, card_type="HERO", card_id="HERO_08", name_zh="吉安娜", health=26, max_health=30),
            hero_power=CardEntityView(
                entity_id=65,
                card_type="HERO_POWER",
                card_id="CS2_034",
                name_zh="火焰冲击",
                cost=2,
                can_use=True,
                card_text_zh=_txt("CS2_034"),
            ),
            mana=4,
            max_mana=4,
            deck_count=20,
            hand=(
                CardEntityView(
                    slot=0,
                    entity_id=101,
                    card_id="CS2_029",
                    name_zh="火球术",
                    card_type="SPELL",
                    cost=4,
                    can_use=True,
                    card_text_zh=_txt("CS2_029"),
                ),
                CardEntityView(
                    slot=1,
                    entity_id=102,
                    card_id="CS2_024",
                    name_zh="寒冰箭",
                    card_type="SPELL",
                    cost=2,
                    can_use=True,
                    card_text_zh=_txt("CS2_024"),
                ),
            ),
            hand_count=2,
            board=(
                CardEntityView(
                    slot=0,
                    entity_id=201,
                    card_id="CS2_172",
                    name_zh="血沼迅猛龙",
                    card_type="MINION",
                    cost=2,
                    atk=3,
                    health=2,
                    max_health=2,
                    can_attack=True,
                ),
            ),
        ),
        opponent=PlayerSideView(
            player_id=2,
            hero_class="WARRIOR",
            hero=CardEntityView(entity_id=66, card_type="HERO", card_id="HERO_01", name_zh="加尔鲁什", health=18, max_health=30, armor=2),
            mana=0,
            max_mana=4,
            hand_count=4,
            deck_count=21,
            board=(
                CardEntityView(
                    slot=0,
                    entity_id=301,
                    card_id="CS2_179",
                    name_zh="森金持盾卫士",
                    card_type="MINION",
                    cost=4,
                    atk=3,
                    health=5,
                    max_health=5,
                    taunt=True,
                ),
            ),
        ),
    )
    return GameObservation(
        **{**base.__dict__, "legal_actions": enumerate_legal_actions(base)}
    )


def dry_run_strategy_directory(
    *,
    strategy_dir_or_key: str,
    match_id: str = "",
    step_index: Optional[int] = None,
    custom_obs: Optional[dict[str, Any]] = None,
    include_card_text: bool = True,
) -> dict[str, Any]:
    """Run one isolated decision frame against a strategy directory or mounted `ext:*`/`rule:*` key."""
    raw = str(strategy_dir_or_key or "").strip()
    if not raw:
        raise ProtocolActionError("MANIFEST_INVALID", "缺少 strategy_dir 或策略 key")

    manifest_dict: Optional[dict[str, Any]] = None
    runner: Any = None
    stderr_getter = lambda: []  # noqa: E731

    if raw.startswith("rule:"):
        runner, _ = sdk_host.resolve_eval_strategy_provider(raw)
    elif raw.startswith(("ext:", "http:")):
        reg = sdk_host.get_plugin_registry()
        rec = reg.get_plugin(raw)
        if rec is None:
            raise ProtocolActionError("MANIFEST_INVALID", f"未找到已挂载策略: {raw}")
        if rec.source_type != "http" and rec.location:
            try:
                manifest_dict = load_manifest(rec.location).to_dict()
            except ManifestValidationError as exc:
                raise ProtocolActionError("MANIFEST_INVALID", str(exc)) from exc
        runner = reg.create_provider(raw, fallback_provider=None)
        if isinstance(runner, SubprocessStrategyRunner):
            stderr_getter = runner.recent_stderr
    else:
        cand = Path(raw).expanduser().resolve()
        if cand.is_file() and cand.name == "hpc.toml":
            cand = cand.parent
        try:
            manifest = load_manifest(cand)
            manifest_dict = manifest.to_dict()
        except ManifestValidationError as exc:
            raise ProtocolActionError("MANIFEST_INVALID", str(exc)) from exc
        sub_runner = SubprocessStrategyRunner(cand, fallback_provider=None)
        runner = sub_runner
        stderr_getter = sub_runner.recent_stderr

    # Resolve observation frame
    obs_source = "sandbox_default"
    if isinstance(custom_obs, dict) and custom_obs:
        parsed_obs = GameObservation.from_dict(custom_obs)
        if parsed_obs.legal_actions is None:
            parsed_obs = GameObservation(
                **{**parsed_obs.__dict__, "legal_actions": enumerate_legal_actions(parsed_obs)}
            )
        obs = parsed_obs
        obs_source = "custom_obs"
    else:
        lib = get_sample_library()
        obs_built: Optional[GameObservation] = None
        target_mid = str(match_id or "").strip()
        if not target_mid:
            recent = lib.query_matches(limit=1)
            items = recent.get("items") or []
            if items:
                target_mid = str(items[0].get("match_id") or "")
        if target_mid:
            detail = lib.get_match_detail(target_mid, max_steps=400)
            if detail and detail.get("steps"):
                steps = detail["steps"]
                chosen_step = None
                if step_index is not None:
                    chosen_step = next(
                        (s for s in steps if int(s.get("step_index") or 0) == int(step_index)),
                        None,
                    )
                if chosen_step is None:
                    drop_idx = int(detail.get("max_drop_step") or 0)
                    if drop_idx > 0:
                        chosen_step = next(
                            (s for s in steps if int(s.get("step_index") or 0) == drop_idx),
                            None,
                        )
                if chosen_step is None:
                    main_steps = [s for s in steps if s.get("board")]
                    chosen_step = main_steps[-1] if main_steps else steps[-1]
                obs_built = _build_observation_from_archived_step(
                    detail,
                    chosen_step,
                    include_card_text=include_card_text,
                )
                obs_source = f"sample:{target_mid}#step{chosen_step.get('step_index', 1)}"
        obs = obs_built if obs_built is not None else _default_sandbox_observation(include_card_text=include_card_text)

    import time as _time

    t0 = _time.perf_counter()
    try:
        runner.on_load()
        trace: DecisionTrace = runner.decide(obs)
        elapsed_ms = round((_time.perf_counter() - t0) * 1000.0, 2)
    except ProtocolActionError:
        raise
    except Exception as exc:
        raise ProtocolActionError(
            "PLUGIN_ERROR",
            f"外部策略执行异常: {exc}",
            details={"stderr_tail": list(stderr_getter())},
        ) from exc
    finally:
        try:
            runner.close()
        except Exception:
            pass

    action_is_legal = True
    legality_error = ""
    try:
        DecisionSubmission(action=trace.action).resolve_trace(obs)
    except ProtocolActionError as exc:
        action_is_legal = False
        legality_error = exc.message

    return {
        "ok": True,
        "obs_source": obs_source,
        "manifest": manifest_dict,
        "obs_summary": obs.to_compact_prompt_view(include_card_text=include_card_text),
        "legal_actions_count": len(obs.legal_actions or ()),
        "trace": trace.to_dict(),
        "mapped_action_preview": trace.action.summary(),
        "action_is_legal": action_is_legal,
        "legality_error": legality_error,
        "latency_ms": float(trace.latency_ms if trace.latency_ms is not None else elapsed_ms),
        "stderr_tail": list(stderr_getter()),
    }


def _compute_paired_mcnemar_p(matches: list[dict[str, Any]], first_seed: int, num_seeds: int) -> float:
    """Compute exact two-sided McNemar binomial p-value across seat-swapped seed pairs."""
    by_seed: dict[int, list[bool]] = {}
    for m in matches:
        s = int(m.get("seed") or first_seed)
        by_seed.setdefault(s, []).append(bool(m.get("won")))
    sweeps_won = 0
    sweeps_lost = 0
    for wins_list in by_seed.values():
        if len(wins_list) >= 2:
            w_cnt = sum(1 for w in wins_list[:2] if w)
            if w_cnt == 2:
                sweeps_won += 1
            elif w_cnt == 0:
                sweeps_lost += 1
    del num_seeds
    n_disc = sweeps_won + sweeps_lost
    if n_disc <= 0:
        return 1.0
    k_min = min(sweeps_won, sweeps_lost)
    tail = sum(math.comb(n_disc, j) for j in range(k_min + 1)) / (2.0 ** n_disc)
    return round(min(1.0, 2.0 * tail), 6)


MCP_TOOL_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "hpc_status",
        "description": "查询 HearthPilot-Client 桌面端在线状态、步进门禁开关、当前对局阶段、样本库规模与 FasterStone 模拟器就绪状态。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "hpc_cards_lookup",
        "description": "按中文名、英文名、card_id 或效果关键词查询权威炉石卡牌库（cards.json），支持按职业与费用过滤。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "卡牌名称、card_id 或描述关键词"},
                "hero_class": {"type": "string", "description": "可选职业过滤（如 MAGE / 法师）"},
                "cost": {"type": "integer", "description": "可选法力值过滤"},
                "limit": {"type": "integer", "default": 10},
            },
            "required": ["query"],
        },
    },
    {
        "name": "hpc_samples_list",
        "description": "检索本地样本与错题库对局列表（自动脱敏），支持筛选错题（ΔV 骤降）、基准集、职业、套牌与胜负。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "hard_cases_only": {"type": "boolean", "default": False},
                "benchmark_only": {"type": "boolean", "default": False},
                "channel": {"type": "string"},
                "result": {"type": "string"},
                "my_class": {"type": "string"},
                "opp_class": {"type": "string"},
                "card_query": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
                "offset": {"type": "integer", "default": 0},
            },
        },
    },
    {
        "name": "hpc_sample_inspect",
        "description": "提取指定样本对局在胜率最大骤降回合（或指定步骤）前后的紧凑盘面快照、候选动作估值与异常记录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "match_id": {"type": "string"},
                "focus_step": {"type": "integer"},
                "around_max_drop": {"type": "boolean", "default": True},
                "window": {"type": "integer", "default": 2},
                "include_card_text": {"type": "boolean", "default": True},
            },
            "required": ["match_id"],
        },
    },
    {
        "name": "hpc_strategy_scaffold",
        "description": "初始化符合 hpc-protocol v1.1 规范的外部策略工程目录（支持 'rule' 规则搜索模板与零依赖 'llm' 大模型模板）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_dir": {"type": "string"},
                "strategy_id": {"type": "string"},
                "name": {"type": "string"},
                "template": {"type": "string", "enum": ["rule", "llm"], "default": "rule"},
                "default_deck": {"type": "string", "default": ""},
            },
            "required": ["target_dir", "strategy_id"],
        },
    },
    {
        "name": "hpc_strategy_dry_run",
        "description": "在隔离子进程中用真实样本盘面（或内置标准测试帧）对策略目录执行单帧干跑，校验 hpc.toml、合法动作对齐、延迟 ms 与 stderr。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "strategy_dir": {"type": "string", "description": "策略目录路径或已挂载策略 key"},
                "match_id": {"type": "string"},
                "step_index": {"type": "integer"},
                "custom_obs": {"type": "object"},
                "include_card_text": {"type": "boolean", "default": True},
            },
            "required": ["strategy_dir"],
        },
    },
    {
        "name": "hpc_benchmark_hard_cases",
        "description": "在「实战错题基准集」快照上批量运行策略回测，并支持与 baseline（如 rule:tempo 或 hearthpilot 模型）并排对照决策一致性。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "strategy": {"type": "string", "description": "本地策略目录、ext:*、rule:* 或 hearthpilot:<model_id>"},
                "baseline": {"type": "string", "default": ""},
                "match_ids": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["strategy"],
        },
    },
    {
        "name": "hpc_sim_eval_paired",
        "description": "调用本地 FasterStone (.NET 10) 离线模拟器运行同随机种子先后手镜像配对评测，输出胜率、95% Wilson 置信区间与 McNemar p 值。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "strategy_a": {"type": "string"},
                "strategy_b": {"type": "string", "default": "heuristic"},
                "deck1": {"type": "string", "default": "打脸法"},
                "deck2": {"type": "string", "default": "艾雅贼"},
                "seeds": {"type": "integer", "default": 10},
                "first_seed": {"type": "integer", "default": 2026},
            },
            "required": ["strategy_a"],
        },
    },
    {
        "name": "hpc_desktop_sync_plugin",
        "description": "将本地策略目录挂载或热重载到正在运行的桌面客户端，可选切换为当前选中策略或开启只读悬浮窗实时观察。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "strategy_dir": {"type": "string"},
                "activate_mode": {
                    "type": "string",
                    "enum": ["none", "select_only", "readonly"],
                    "default": "select_only",
                },
            },
            "required": ["strategy_dir"],
        },
    },
    {
        "name": "hpc_live_wait_turn",
        "description": "在线步进（无烧绳替打）：阻塞等待当前对局进入我方待决状态（动画播完），返回 decision_token、紧凑盘面与权威 legal_actions_menu。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "timeout_sec": {"type": "number", "default": 25.0},
                "include_card_text": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "hpc_live_submit_action",
        "description": "在线步进：凭 decision_token 提交本步选择的 action_index（对应 legal_actions 下标，或完整 action 对象）与中文战术依据 reason，由操作层执行实体防漂移点击并在中文悬浮窗展示。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "decision_token": {"type": "string", "description": "hpc_live_wait_turn 返回的一次性状态令牌"},
                "action_index": {"type": "integer", "description": "legal_actions 列表中的 0-based 整数下标"},
                "action": {"type": "object", "description": "可选：完整 GameAction 结构化对象（与 action_index 二选一）"},
                "reason": {
                    "type": "string",
                    "default": "",
                    "description": "请务必使用简明简体中文（10~25字）填写本步战术依据，该文本将直接显示在对局悬浮窗与实时日志界面上，勿用英文。",
                },
                "winrate": {"type": "number"},
                "plan_preview": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["decision_token"],
        },
    },
)


class HpcMcpToolset:
    """Stateless/IPC-adaptive Protocol v1.1 MCP tool dispatcher with mandatory PII redaction."""

    def __init__(self, *, ipc_client: Optional[LocalEngineIpcClient] = None) -> None:
        self._ipc = ipc_client or LocalEngineIpcClient()

    @staticmethod
    def list_tools() -> list[dict[str, Any]]:
        return list(MCP_TOOL_DEFINITIONS)

    @staticmethod
    def _redact(payload: dict[str, Any], *, preserve_keys: tuple[str, ...] = ()) -> dict[str, Any]:
        saved = {k: payload[k] for k in preserve_keys if k in payload}
        redactor = SampleRedactor(session_salt="mcp")
        cleaned, _ = redactor.redact_value(payload)
        out = cleaned if isinstance(cleaned, dict) else dict(payload)
        out.update(saved)
        return out

    def call_tool(self, name: str, arguments: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        args = arguments if isinstance(arguments, dict) else {}
        preserve: tuple[str, ...] = ()
        try:
            if name == "hpc_status":
                res = self._tool_status()
            elif name == "hpc_cards_lookup":
                res = self._tool_cards_lookup(args)
            elif name == "hpc_samples_list":
                res = self._tool_samples_list(args)
            elif name == "hpc_sample_inspect":
                res = self._tool_sample_inspect(args)
            elif name == "hpc_strategy_scaffold":
                preserve = ("root_dir", "manifest_path", "files_created")
                res = self._tool_strategy_scaffold(args)
            elif name == "hpc_strategy_dry_run":
                res = self._tool_strategy_dry_run(args)
            elif name == "hpc_benchmark_hard_cases":
                res = self._tool_benchmark_hard_cases(args)
            elif name == "hpc_sim_eval_paired":
                res = self._tool_sim_eval_paired(args)
            elif name == "hpc_desktop_sync_plugin":
                res = self._tool_desktop_sync_plugin(args)
            elif name == "hpc_live_wait_turn":
                res = self._tool_live_wait_turn(args)
            elif name == "hpc_live_submit_action":
                res = self._tool_live_submit_action(args)
            else:
                res = {
                    "ok": False,
                    "error_code": "ILLEGAL_ACTION",
                    "error": f"未知的 MCP 工具: {name!r}",
                }
        except ProtocolActionError as exc:
            res = exc.to_dict()
        except Exception as exc:
            res = {
                "ok": False,
                "error_code": "PLUGIN_ERROR",
                "error": f"{type(exc).__name__}: {exc}",
            }
        return self._redact(res, preserve_keys=preserve)

    def _tool_status(self) -> dict[str, Any]:
        lib = get_sample_library()
        st = lib.storage_stats()
        sim_ready = False
        try:
            from hpc_sim_pilot import resolve_sim_host_paths

            _csproj, dll_path, _pilot_dir = resolve_sim_host_paths()
            sim_ready = bool(dll_path.is_file())
        except Exception:
            sim_ready = False

        online_resp = self._ipc.request_optional("GET", "/api/agent/status", timeout_sec=1.5)
        if online_resp and isinstance(online_resp.get("data"), dict) and online_resp["data"].get("ok"):
            d = online_resp["data"]
            broker = d.get("broker") or {}
            return {
                "ok": True,
                "protocol_version": str(d.get("protocol_version") or "1.1"),
                "desktop_online": True,
                "live_agent_enabled": bool(d.get("live_agent_enabled")),
                "active_strategy": str(d.get("active_strategy") or ""),
                "match_phase": str(broker.get("phase") or d.get("phase") or "IDLE"),
                "turn": int(broker.get("turn") or 0),
                "is_my_turn": bool(broker.get("is_my_turn", False)),
                "decision_pending": bool(broker.get("decision_pending", False)),
                "simulator_ready": sim_ready,
                "sample_count": int(st.get("total_matches") or 0),
            }

        return {
            "ok": True,
            "protocol_version": "1.1",
            "desktop_online": False,
            "live_agent_enabled": sdk_host.is_live_agent_enabled(),
            "active_strategy": "",
            "match_phase": "OFFLINE",
            "turn": 0,
            "is_my_turn": False,
            "decision_pending": False,
            "simulator_ready": sim_ready,
            "sample_count": int(st.get("total_matches") or 0),
        }

    def _tool_cards_lookup(self, args: dict[str, Any]) -> dict[str, Any]:
        q = str(args.get("query") or "").strip()
        if not q:
            raise ProtocolActionError("ILLEGAL_ACTION", "query 不能为空")
        raw_cls = str(args.get("hero_class") or "").strip()
        cls_filter = CLASS_ZH_TO_ENUM.get(raw_cls, raw_cls.upper()) if raw_cls else ""
        cost_filter = args.get("cost")
        limit = max(1, min(50, int(args.get("limit") or 10)))

        cat = default_catalog()
        raw_db = cat.raw_cards_dict() if cat is not None else {}
        q_low = q.lower()

        scored: list[tuple[int, dict[str, Any]]] = []
        for cid, meta in raw_db.items():
            if not isinstance(meta, dict):
                continue
            if cid.startswith("BG") or str(meta.get("type") or "").upper() == "ENCHANTMENT":
                continue
            if cls_filter and not card_eligible_for_hero_class(meta, cls_filter):
                continue
            if cost_filter is not None and int(meta.get("cost") or 0) != int(cost_filter):
                continue

            name_zh = str(meta.get("name") or "")
            name_en = str(meta.get("name_en") or meta.get("ename") or "")
            text_zh = str(meta.get("text") or "")
            mechanics = [str(x) for x in (meta.get("mechanics") or ()) if x]

            rank = 0
            if cid.lower() == q_low or name_zh.lower() == q_low or (name_en and name_en.lower() == q_low):
                rank = 100
            elif q_low in name_zh.lower() or (name_en and q_low in name_en.lower()) or q_low in cid.lower():
                rank = 70
            elif q_low in text_zh.lower() or any(q_low in m.lower() for m in mechanics):
                rank = 40
            if rank <= 0:
                continue
            if meta.get("collectible"):
                rank += 10

            scored.append((
                rank,
                {
                    "card_id": cid,
                    "dbf_id": meta.get("dbfId"),
                    "name_zh": name_zh,
                    "name_en": name_en,
                    "card_class": str(meta.get("cardClass") or "NEUTRAL"),
                    "type": str(meta.get("type") or ""),
                    "cost": int(meta.get("cost") or 0),
                    "atk": int(meta.get("attack") or 0),
                    "health": int(meta.get("health") or meta.get("durability") or 0),
                    "text_zh": text_zh,
                    "mechanics": mechanics,
                    "collectible": bool(meta.get("collectible", False)),
                },
            ))

        scored.sort(key=lambda item: (-item[0], item[1]["cost"], item[1]["card_id"]))
        return {"ok": True, "cards": [x[1] for x in scored[:limit]]}

    def _tool_samples_list(self, args: dict[str, Any]) -> dict[str, Any]:
        lib = get_sample_library()
        return lib.query_matches(
            channel=str(args.get("channel") or ""),
            result=str(args.get("result") or ""),
            my_class=str(args.get("my_class") or ""),
            opp_class=str(args.get("opp_class") or ""),
            benchmark_only=bool(args.get("benchmark_only", False)),
            hard_cases_only=bool(args.get("hard_cases_only", False)),
            card_query=str(args.get("card_query") or ""),
            limit=max(1, min(100, int(args.get("limit") or 20))),
            offset=max(0, int(args.get("offset") or 0)),
        )

    def _tool_sample_inspect(self, args: dict[str, Any]) -> dict[str, Any]:
        mid = str(args.get("match_id") or "").strip()
        if not mid:
            raise ProtocolActionError("ILLEGAL_ACTION", "缺少 match_id")
        lib = get_sample_library()
        detail = lib.get_match_detail(mid, max_steps=400)
        if detail is None:
            raise ProtocolActionError("ILLEGAL_ACTION", f"未找到样本对局: {mid}")

        steps = list(detail.get("steps") or ())
        focus_raw = args.get("focus_step")
        around_drop = bool(args.get("around_max_drop", True))
        window = max(0, min(15, int(args.get("window", 2))))
        include_txt = bool(args.get("include_card_text", True))

        if focus_raw is not None:
            focus_step_idx = int(focus_raw)
        elif around_drop and int(detail.get("max_drop_step") or 0) > 0:
            focus_step_idx = int(detail["max_drop_step"])
        elif steps:
            focus_step_idx = int(steps[-1].get("step_index") or len(steps))
        else:
            focus_step_idx = 1

        center_pos = 0
        for i, st in enumerate(steps):
            if int(st.get("step_index") or (i + 1)) == focus_step_idx:
                center_pos = i
                break

        lo = max(0, center_pos - window)
        hi = min(len(steps), center_pos + window + 1)
        sliced = steps[lo:hi]

        out_steps = []
        for s in sliced:
            obs = _build_observation_from_archived_step(
                detail,
                s,
                include_card_text=include_txt,
            )
            out_steps.append({
                "step_index": int(s.get("step_index") or 1),
                "turn": int(s.get("turn") or 1),
                "phase": str(s.get("phase") or "MAIN_ACTION"),
                "action_text": str(s.get("action_text") or ""),
                "winrate": s.get("winrate"),
                "candidates": s.get("candidates") or [],
                "anomalies": s.get("anomalies") or [],
                "compact_obs": obs.to_compact_prompt_view(include_card_text=include_txt),
            })

        meta = {k: v for k, v in detail.items() if k != "steps"}
        return {
            "ok": True,
            "match_meta": meta,
            "focus_step_index": focus_step_idx,
            "steps": out_steps,
        }

    def _tool_strategy_scaffold(self, args: dict[str, Any]) -> dict[str, Any]:
        return scaffold_strategy_project(
            target_dir=str(args.get("target_dir") or ""),
            strategy_id=str(args.get("strategy_id") or ""),
            name=str(args.get("name") or ""),
            template=str(args.get("template") or "rule"),
            default_deck=str(args.get("default_deck") or ""),
        )

    def _tool_strategy_dry_run(self, args: dict[str, Any]) -> dict[str, Any]:
        step_raw = args.get("step_index")
        return dry_run_strategy_directory(
            strategy_dir_or_key=str(args.get("strategy_dir") or ""),
            match_id=str(args.get("match_id") or ""),
            step_index=int(step_raw) if step_raw is not None else None,
            custom_obs=args.get("custom_obs") if isinstance(args.get("custom_obs"), dict) else None,
            include_card_text=bool(args.get("include_card_text", True)),
        )

    def _tool_benchmark_hard_cases(self, args: dict[str, Any]) -> dict[str, Any]:
        lib = get_sample_library()
        raw_ids = args.get("match_ids")
        mids = [str(x).strip() for x in raw_ids if str(x).strip()] if isinstance(raw_ids, list) else None
        return lib.run_benchmark_check(
            strategy_key=str(args.get("strategy") or ""),
            baseline_key=str(args.get("baseline") or ""),
            match_ids=mids,
        )

    def _tool_sim_eval_paired(self, args: dict[str, Any]) -> dict[str, Any]:
        from hpc_sim_pilot import evaluate_paired

        spec_a = str(args.get("strategy_a") or "").strip()
        spec_b = str(args.get("strategy_b") or "heuristic").strip()
        deck1 = str(args.get("deck1") or "打脸法").strip()
        deck2 = str(args.get("deck2") or "艾雅贼").strip()
        seeds = max(1, min(250, int(args.get("seeds") or 10)))
        first_seed = int(args.get("first_seed") or 2026)

        prov_a, id_a = sdk_host.resolve_eval_strategy_provider(spec_a)
        prov_b = None
        id_b = "heuristic"
        opp_policy = "heuristic"
        if spec_b and spec_b.lower() not in ("heuristic", "random"):
            prov_b, id_b = sdk_host.resolve_eval_strategy_provider(spec_b)
        elif spec_b:
            opp_policy = spec_b.lower()
            id_b = opp_policy

        try:
            report = evaluate_paired(
                prov_a,
                deck1=deck1,
                deck2=deck2,
                num_seeds=seeds,
                first_seed=first_seed,
                opponent_strategy=prov_b,
                opponent_policy=opp_policy,
            )
        finally:
            try:
                prov_a.close()
            except Exception:
                pass
            if prov_b is not None:
                try:
                    prov_b.close()
                except Exception:
                    pass

        p_val = _compute_paired_mcnemar_p(report.get("matches") or [], first_seed, seeds)
        return {
            "ok": True,
            "strategy_a": id_a,
            "strategy_b": id_b,
            "mcnemar_p_value": p_val,
            **report,
        }

    def _tool_desktop_sync_plugin(self, args: dict[str, Any]) -> dict[str, Any]:
        strat_dir = str(args.get("strategy_dir") or "").strip()
        if not strat_dir:
            raise ProtocolActionError("MANIFEST_INVALID", "缺少 strategy_dir")
        mode = str(args.get("activate_mode") or "select_only").strip().lower()
        if mode not in ("none", "select_only", "readonly"):
            raise ProtocolActionError(
                "ILLEGAL_ACTION",
                f"activate_mode 仅支持 'none' | 'select_only' | 'readonly'，收到: {mode!r}",
            )
        return self._ipc.request_online(
            "POST",
            "/api/agent/sync_plugin",
            body={"strategy_dir": strat_dir, "activate_mode": mode},
            timeout_sec=15.0,
        )

    def _tool_live_wait_turn(self, args: dict[str, Any]) -> dict[str, Any]:
        timeout_sec = max(0.1, min(120.0, float(args.get("timeout_sec", 25.0))))
        include_txt = bool(args.get("include_card_text", True))
        client_id = str(os.environ.get("HPC_MCP_CLIENT_ID") or args.get("client_id") or "").strip().lower()
        return self._ipc.request_online(
            "POST",
            "/api/agent/wait_turn",
            body={
                "timeout_sec": timeout_sec,
                "include_card_text": include_txt,
                "client_id": client_id,
            },
            timeout_sec=timeout_sec + 5.0,
        )

    def _tool_live_submit_action(self, args: dict[str, Any]) -> dict[str, Any]:
        token = str(args.get("decision_token") or "").strip()
        if not token:
            raise ProtocolActionError("STALE_REVISION", "缺少 decision_token")
        payload = dict(args)
        env_cid = str(os.environ.get("HPC_MCP_CLIENT_ID") or "").strip().lower()
        if env_cid and not payload.get("client_id"):
            payload["client_id"] = env_cid
        return self._ipc.request_online(
            "POST",
            "/api/agent/submit_action",
            body=payload,
            timeout_sec=10.0,
        )
