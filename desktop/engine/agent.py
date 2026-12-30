"""Desktop engine endpoints for Coding Agent MCP integration, 1-click MCP client setup, custom LLM API, and sandbox."""

from __future__ import annotations

import json
import ntpath
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

from hpc_protocol import DecisionSubmission, ProtocolActionError

from hpc_operator.mcp.scaffold import scaffold_strategy_project
from hpc_operator.mcp.tools import HpcMcpToolset, dry_run_strategy_directory
from hpc_operator.perception import config as cfg_mod
from hpc_operator.runtime import sdk_host
from hpc_operator.runtime.agent_broker import get_agent_turn_broker
from hpc_operator.runtime.local_ipc import resolve_private_ipc_endpoint

from . import automation, state

MCP_SERVER_NAME = "hearthpilot-client"
CUSTOM_LLM_DIR_SLUG = "custom-openai-llm"
CUSTOM_LLM_STRATEGY_ID = "custom.llm-api"
CUSTOM_LLM_PLUGIN_KEY = f"ext:{CUSTOM_LLM_STRATEGY_ID}"

MCP_PLAY_PROMPT_ZH = (
    "请通过 hearthpilot-client MCP 接管当前《炉石传说》对局："
    "持续循环调用 hpc_live_wait_turn(timeout_sec=45) 获取盘面、tactical_hints 与合法动作菜单"
    "（若匹配或对手回合较长返回 WAIT_TIMEOUT 请继续等待）；"
    "轮到我方时严禁调用 hpc_cards_lookup 等额外工具、切勿长篇思考，"
    "必须在 3 秒内直接调用 hpc_live_submit_action 提交最优动作（reason 用18字以内简短中文），"
    "战术优先级：1)先核对 tactical_hints 算场攻+武器+法强直伤斩杀，能杀必杀；"
    "2)survival_warning 或低血时优先解高攻/光环随从、下嘲讽、冻结或回血，严禁低血盲目打脸或卖脸自杀；"
    "3)先打抽牌/发现/减费/法强触发牌再打后续牌与攻击（手牌>=9防爆牌）；"
    "4)严禁空打幸运币（coin_unlocks_play 为 false 时禁止用币），严禁对己方随从/英雄施放纯伤害解牌（敌方空场时宁可留牌结束回合）；5)对战优先优势交换并高效用费。"
    "直到收到 MATCH_ENDED / ABORTED 或 match_ended 为 true。"
)

_TOML_HEADER_RE = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")

_CUSTOM_LLM_STRATEGY_PY = '''"""User-configured OpenAI-compatible LLM StrategyProvider (`hpc-protocol v1.1`).

Incorporates open-source Hearthstone LLM agent best practices (AutoTavern / hearthstone-ai-coach):
- Plan-first micro-CoT JSON schema (`plan` before `action_index`) for zero-blunder sequencing even with thinking disabled
- Deterministic `tactical_hints` (lethal math, survival alert, spell power, top threats, Coin unlock check, overdraw guard)
- Same-turn working memory (`turn_context`) so multi-card combos execute coherently across steps
- LLM-driven Mulligan reading actual opening card texts & matchup
- 1-shot self-correction retry on invalid index / JSON glitch / empty-Coin blunder (zero silent rule-bot fallback)
"""

from __future__ import annotations

import http.client
import json
from pathlib import Path
import urllib.parse
from typing import Any

from hpc_protocol import (
    DecisionSubmission,
    DecisionTrace,
    GameAction,
    GameObservation,
    StrategyProvider,
)

_CFG_PATH = Path(__file__).resolve().parent / ".secret_config.json"

SYSTEM_PROMPT = (
    "你是《炉石传说》大师级实战智能体。根据盘面 JSON、tactical_hints、turn_context 与 legal_actions_menu，"
    "严格输出唯一一行紧凑 JSON（严禁 Markdown 代码块或任何多余解释），且必须先写 plan 再选 action_index：\\n"
    "{\\"plan\\": \\"<12~30字本回合整体连招规划>\\", \\"action_index\\": <整数>, \\"winrate\\": <0到1小数>, \\"reason\\": \\"<18字以内本步简短中文理由>\\"}\\n"
    "核心决策优先级（严格按序）：\\n"
    "1. 斩杀检验(P1)：核对 tactical_hints.my_ready_board_attack + 武器 + 英雄技能 + 手牌直伤（计入 my_spell_power 与嘲讽/圣盾）；"
    "若本回合可斩杀敌方英雄，必须立刻走脸斩杀，禁止多余随从交换。\\n"
    "2. 生存与防斩杀(P2)：核对 tactical_hints.opp_visible_board_attack 与 my_hp_plus_armor；"
    "当 survival_warning 为 true 或面临下回合被斩杀风险时，优先解 opp_top_threats 高攻/光环/吸血随从、下嘲讽、冻结敌方大怪或回血，"
    "严禁低血盲目打脸，严禁低血时用武器卖脸撞大怪自杀。\\n"
    "3. 出牌顺序(P3)：参考 turn_context 保持本回合连招一致；未爆牌(无 overdraw_warning)且未确认斩杀时，"
    "抽牌/发现/减费/法强/地标/光环触发牌优先于受其影响的后续法术与攻击。\\n"
    "4. 幸运币与法力纪律(P4)：严禁空打幸运币！当 tactical_hints.coin_unlocks_play 为 false 时绝对禁止选择打出幸运币；"
    "仅当+1费能立刻打出原本费用不够的目标牌或组合时才用币。\\n"
    "5. 优势交换与防友伤(P5)：对战优先白吃/小换大并高效用费，避免用高伤直伤打残血杂毛；"
    "严禁对己方随从或己方英雄施放纯伤害/消灭类解牌（如火球/初始之火/传承之火/暗影箭等，除非明确可斩杀或有明确自残增益）；"
    "若敌方空场且伤害法术只能点己方目标，必须放弃打出该法术并结束回合。\\n"
    "输出约束：action_index 必须在 legal_actions_menu 的 index 中；plan 与 reason 必须为简体中文。"
)


def _load_local_cfg() -> dict[str, Any]:
    if _CFG_PATH.is_file():
        return json.loads(_CFG_PATH.read_text(encoding="utf-8"))
    return {}


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("LLM 未返回 JSON 对象")
    return parsed


def _build_tactical_hints(obs: GameObservation) -> dict[str, Any]:
    """Delegate to authoritative `GameObservation.build_tactical_hints()`."""
    return obs.build_tactical_hints()


def _is_coin_play_action(action: GameAction) -> bool:
    if action.type != "PLAY_CARD" or action.source is None:
        return False
    cid = str(action.source.card_id or "").upper()
    name = str(action.source.name or "")
    return cid == "GAME_005" or cid.endswith("_COIN") or "幸运币" in name or name.lower() == "the coin"


def _is_friendly_damage_spell_blunder(obs: GameObservation, action: GameAction) -> bool:
    """Detect casting a pure damage/removal spell onto our own minion or hero."""
    if action.type != "PLAY_CARD" or action.source is None or action.target is None:
        return False
    if str(action.target.zone or "").upper() not in ("MY_BOARD", "MY_HERO"):
        return False
    hand = obs.me.hand if obs.me else ()
    card = None
    for c in hand:
        if action.source.entity_id is not None and c.entity_id == action.source.entity_id:
            card = c
            break
        if action.source.slot is not None and c.slot == action.source.slot:
            card = c
            break
    if card is None or str(card.card_type or "").upper() != "SPELL":
        return False
    txt = str(card.card_text_zh or "")
    if not txt:
        return False
    has_harm = any(k in txt for k in ("点伤害", "造成伤害", "消灭一个", "消灭该", "deal ", "destroy "))
    has_ally_benefit = any(k in txt for k in ("恢复", "护甲", "圣盾", "复制", "使其获得", "友方", "抽", "免疫", "restore", "gain ", "buff"))
    return has_harm and not has_ally_benefit


class CustomOpenAiCompatibleStrategy(StrategyProvider):
    """Fast Keep-Alive OpenAI-compatible `/chat/completions` strategy with plan-first CoT & self-correction."""

    provider_id = "custom.llm-api"

    def __init__(self) -> None:
        cfg = _load_local_cfg()
        self.api_base = str(cfg.get("api_base") or "").strip().rstrip("/")
        self.api_key = str(cfg.get("api_key") or "").strip()
        self.model = str(cfg.get("model") or "").strip()
        timeout_ms = int(cfg.get("timeout_ms") or 15000)
        self.timeout_sec = max(3.0, min(60.0, timeout_ms / 1000.0))
        self.disable_thinking = bool(cfg.get("disable_thinking", True))
        self._thinking_param_supported = True
        self._conn: http.client.HTTPConnection | None = None
        self._conn_key: tuple[str, str, int] | None = None
        # Same-turn working memory so multi-card combos remain coherent across sequential steps
        self._turn_key: tuple[str, int] | None = None
        self._turn_plan: str = ""
        self._turn_done: list[str] = []

    def _reset_conn(self) -> None:
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass
        self._conn = None
        self._conn_key = None

    def _post_once(self, payload: dict[str, Any], headers: dict[str, str]) -> tuple[int, str]:
        parsed = urllib.parse.urlsplit(f"{self.api_base}/chat/completions")
        scheme = (parsed.scheme or "https").lower()
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        ckey = (scheme, host, port)
        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        for attempt in range(2):
            if self._conn is None or self._conn_key != ckey:
                cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
                self._conn = cls(host, port, timeout=self.timeout_sec)
                self._conn_key = ckey
            try:
                req_headers = dict(headers)
                req_headers["Content-Length"] = str(len(body_bytes))
                self._conn.request("POST", path, body=body_bytes, headers=req_headers)
                resp = self._conn.getresponse()
                raw = resp.read().decode("utf-8", errors="replace")
                if resp.status >= 500 and attempt == 0:
                    raise OSError(f"HTTP {resp.status}: {raw[:120]}")
                return resp.status, raw
            except (OSError, http.client.HTTPException):
                self._reset_conn()
                if attempt == 1:
                    raise
        raise RuntimeError("LLM HTTP 连接失败")

    def _call_llm(self, user_payload: dict[str, Any], *, correction: str = "") -> dict[str, Any]:
        if not self.api_base or not self.model:
            raise RuntimeError("大模型 API 尚未填写完整的 Base URL 或 Model")
        headers = {
            "Content-Type": "application/json",
            "Connection": "keep-alive",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        messages: list[dict[str, str]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ]
        if correction:
            messages.append({"role": "user", "content": f"纠错提示：{correction} 请严格重新输出唯一一行合法 JSON。"})

        base_payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0.1,
            "max_tokens": 512,
            "messages": messages,
        }
        use_no_think = self.disable_thinking and self._thinking_param_supported
        if use_no_think:
            payload = dict(base_payload)
            payload["thinking"] = {"type": "disabled"}
            status, raw = self._post_once(payload, headers)
            if status in (400, 422) and "thinking" in raw.lower():
                self._thinking_param_supported = False
                status, raw = self._post_once(base_payload, headers)
        else:
            status, raw = self._post_once(base_payload, headers)

        if status >= 400:
            raise RuntimeError(f"LLM HTTP {status}: {raw[:200]}")
        resp_json = json.loads(raw)
        msg = ((resp_json.get("choices") or [{}])[0].get("message") or {})
        content = str(msg.get("content") or "").strip()
        if not content:
            content = str(msg.get("reasoning_content") or "").strip()
        return _extract_json_object(content)

    def _fallback_curve_mulligan(self, obs: GameObservation) -> DecisionTrace:
        hand = obs.me.hand if obs.me else ()
        has_coin = any(c.is_coin for c in hand)
        keep_list: list[int] = [c.slot for c in hand if c.is_coin or c.cost <= 2]
        has_early = any((not c.is_coin) and c.cost <= 2 for c in hand)
        if has_early or has_coin:
            for c in hand:
                if not c.is_coin and c.cost == 3 and c.card_type == "MINION" and c.slot not in keep_list:
                    keep_list.append(c.slot)
                    break
        keep = tuple(sorted(keep_list))
        replace = tuple(c.slot for c in hand if c.slot not in keep)
        return DecisionTrace(
            action=GameAction.keep_mulligan(keep, replace_slots=replace),
            winrate=0.52,
            reason="起手按曲线保留前期低费与衔接节奏牌",
            provider_id=self.provider_id,
        )

    def decide(self, obs: GameObservation) -> DecisionTrace:
        legal = obs.legal_actions or ()

        if obs.phase == "MULLIGAN":
            if not legal:
                return self._fallback_curve_mulligan(obs)
            try:
                prompt_obs = obs.to_compact_prompt_view(include_card_text=True)
                llm_out = self._call_llm(prompt_obs)
                plan_txt = str(llm_out.get("plan") or "").strip()
                sub = DecisionSubmission.from_dict({
                    **llm_out,
                    "plan_preview": [plan_txt] if plan_txt else [],
                    "provider_id": self.provider_id,
                })
                return sub.resolve_trace(obs)
            except Exception:
                return self._fallback_curve_mulligan(obs)

        if (
            len(legal) == 1
            and obs.phase not in ("CHOICE", "TIMELINE")
            and legal[0].type == "END_TURN"
        ):
            return DecisionSubmission(
                action_index=0,
                winrate=None,
                reason="当前无其他可执行动作，直接结束回合",
                provider_id=self.provider_id,
            ).resolve_trace(obs)

        tkey = (str(obs.match_id or ""), int(obs.turn or 0))
        if self._turn_key != tkey:
            self._turn_key = tkey
            self._turn_plan = ""
            self._turn_done = []

        prompt_obs = obs.to_compact_prompt_view(include_card_text=True)
        hints = prompt_obs.get("tactical_hints") or {}
        if self._turn_plan or self._turn_done:
            prompt_obs["turn_context"] = {
                "previous_plan": self._turn_plan,
                "done_this_turn": list(self._turn_done[-6:]),
            }

        correction = ""
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                llm_out = self._call_llm(prompt_obs, correction=correction)
                plan_txt = str(llm_out.get("plan") or "").strip()
                sub = DecisionSubmission.from_dict({
                    **llm_out,
                    "plan_preview": [plan_txt] if plan_txt else [],
                    "provider_id": self.provider_id,
                })
                trace = sub.resolve_trace(obs)
                # Guardrail 1: if Coin unlocks nothing and another legal action exists, run a 1-shot self-correction
                if (
                    attempt == 0
                    and hints.get("coin_unlocks_play") is False
                    and _is_coin_play_action(trace.action)
                    and any(not _is_coin_play_action(a) for a in legal)
                ):
                    correction = (
                        f"你刚才选择了空打幸运币（index={sub.action_index}），但 tactical_hints.coin_unlocks_play=false，"
                        "本回合+1费无法解锁任何原本费用不够的牌，严禁空打幸运币！请选择其他合法动作或结束回合。"
                    )
                    continue
                # Guardrail 2: prevent casting pure damage/destroy spells on our own minions or hero
                if (
                    attempt == 0
                    and _is_friendly_damage_spell_blunder(obs, trace.action)
                    and any(not _is_friendly_damage_spell_blunder(obs, a) for a in legal)
                ):
                    correction = (
                        f"你刚才对己方单位施放了纯伤害解牌（{trace.action.summary()}），这会误伤/打死己方随从或英雄！"
                        "若敌方空场且该伤害法术只能点己方目标，严禁打出，请选择其他合法动作或直接结束回合。"
                    )
                    continue
                if plan_txt:
                    self._turn_plan = plan_txt[:60]
                self._turn_done.append(trace.action.summary())
                return trace
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    correction = f"上一次输出未通过合法性校验（{exc}），合法 index 范围为 0..{max(0, len(legal) - 1)}。"
                    continue
                raise
        assert last_exc is not None
        raise last_exc
'''


def _error_status_for_code(code: str) -> int:
    if code == "WAIT_TIMEOUT":
        return 408
    if code in (
        "LIVE_AGENT_DISABLED",
        "CLIENT_NOT_SELECTED",
        "STALE_REVISION",
        "TURN_ENDED",
        "MATCH_ENDED",
        "ABORTED",
    ):
        return 409
    return 400


_TEST_ACTIVE_MCP_BY_HOME: dict[str, str] = {}


def _mcp_command_spec() -> tuple[str, list[str], dict[str, str]]:
    repo_root = str(state.REPO_ROOT)
    runtime_home = str(state.ROOT)
    # IMPORTANT: Never call Path.resolve() on sys.executable! Virtualenv `bin/python` / `Scripts/python.exe`
    # may symlink/alias the base interpreter; dereferencing loses `pyvenv.cfg` and site-packages.
    venv_py = (
        Path(repo_root) / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    is_bundled_runtime = "runtime" in str(sys.executable).lower() or bool(os.environ.get("HPC_RUNTIME"))
    if venv_py.exists() and not is_bundled_runtime:
        cmd = os.path.abspath(str(venv_py))
    else:
        cmd = os.path.abspath(sys.executable)
    args = ["-m", "hpc_operator.cli", "mcp"]
    env_map: dict[str, str] = {
        "HPC_PROJECT_ROOT": repo_root,
        "HPC_HOME": runtime_home,
        "PYTHONUTF8": "1",
    }
    if os.environ.get("HPC_RUNTIME"):
        env_map["HPC_RUNTIME"] = os.environ["HPC_RUNTIME"]
        env_map["PYTHONNOUSERSITE"] = "1"
    if os.environ.get("DOTNET_ROOT"):
        env_map["DOTNET_ROOT"] = os.environ["DOTNET_ROOT"]

    pkg_roots: list[str] = []
    dev_root_raw = str(os.environ.get("HEARTHPILOT_DEV_ROOT") or "").strip()
    search_roots = []
    if dev_root_raw and not _paths_equal(dev_root_raw, repo_root):
        search_roots.append(Path(dev_root_raw))
    search_roots.append(Path(repo_root))
    seen_roots: set[str] = set()
    for root_dir in search_roots:
        for cand in (
            root_dir / "desktop",
            *(root_dir / "packages" / pkg / "src" for pkg in ("hpc-protocol", "hpc-operator", "hpc-strategies", "hpc-sim-pilot")),
            root_dir / "scripts",
        ):
            if cand.is_dir():
                s = str(cand)
                k = ntpath.normcase(ntpath.normpath(s)) if os.name == "nt" else os.path.normpath(s)
                if k not in seen_roots:
                    seen_roots.add(k)
                    pkg_roots.append(s)
    if pkg_roots:
        env_map["PYTHONPATH"] = os.pathsep.join(pkg_roots)
    return cmd, args, env_map


def _render_codex_toml_block(cmd: str, args: list[str], env_map: dict[str, str]) -> str:
    args_literal = ", ".join(json.dumps(a, ensure_ascii=False) for a in args)
    lines = [
        f"[mcp_servers.{MCP_SERVER_NAME}]",
        f"command = {json.dumps(cmd, ensure_ascii=False)}",
        f"args = [{args_literal}]",
        "",
        f"[mcp_servers.{MCP_SERVER_NAME}.env]",
    ]
    for k, v in env_map.items():
        lines.append(f"{k} = {json.dumps(str(v), ensure_ascii=False)}")
    return "\n".join(lines)


def _build_mcp_client_snippets() -> dict[str, str]:
    """Generate ready-to-copy MCP configuration snippets for the current host runtime."""
    cmd, args, env_map = _mcp_command_spec()
    repo_root = env_map["HPC_PROJECT_ROOT"]

    mcp_json = json.dumps(
        {
            "mcpServers": {
                MCP_SERVER_NAME: {
                    "command": cmd,
                    "args": args,
                    "env": env_map,
                }
            }
        },
        ensure_ascii=False,
        indent=2,
    )
    env_flags = " ".join(f'-e {k}="{v}"' for k, v in env_map.items())
    claude_cli = f'claude mcp add {MCP_SERVER_NAME} {env_flags} -- "{cmd}" -m hpc_operator.cli mcp'
    return {
        "python_executable": cmd,
        "project_root": repo_root,
        "mcp_servers_json": mcp_json,
        "claude_code_cli": claude_cli,
        "codex_toml": _render_codex_toml_block(cmd, args, env_map),
        "play_prompt_zh": MCP_PLAY_PROMPT_ZH,
    }


def _paths_equal(left: str, right: str) -> bool:
    a = str(left or "").strip()
    b = str(right or "").strip()
    if not a or not b:
        return a == b
    looks_win = os.name == "nt" or (len(a) >= 2 and a[1] == ":") or (len(b) >= 2 and b[1] == ":")
    if looks_win:
        return ntpath.normcase(ntpath.normpath(a)) == ntpath.normcase(ntpath.normpath(b))
    return os.path.normpath(a) == os.path.normpath(b)


def _atomic_write_text(target: Path, content: str, default_mode: int = 0o600) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    preserved_mode: Optional[int] = None
    if target.exists():
        try:
            preserved_mode = target.stat().st_mode & 0o777
        except OSError:
            preserved_mode = None
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        if os.name != "nt":
            try:
                os.chmod(tmp_path, preserved_mode if preserved_mode is not None else default_mode)
            except OSError:
                pass
        elif target.exists():
            try:
                os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
        for attempt in range(3):
            try:
                os.replace(tmp_path, target)
                break
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.05)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _strip_codex_mcp_sections(raw_toml: str) -> str:
    prefix_exact = f"mcp_servers.{MCP_SERVER_NAME}"
    prefix_sub = f"mcp_servers.{MCP_SERVER_NAME}."
    kept: list[str] = []
    skipping = False
    for line in raw_toml.splitlines():
        m = _TOML_HEADER_RE.match(line)
        if m:
            sec = m.group(1).strip().strip('"').strip("'")
            skipping = sec == prefix_exact or sec.startswith(prefix_sub)
        if not skipping:
            kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept)


def _inspect_codex_config(cfg_path: Path, cmd: str, env_map: dict[str, str]) -> tuple[bool, bool]:
    if not cfg_path.is_file():
        return False, False
    try:
        parsed = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        servers = parsed.get("mcp_servers")
        if not isinstance(servers, dict) or MCP_SERVER_NAME not in servers:
            return False, False
        entry = servers.get(MCP_SERVER_NAME) or {}
        entry_env = entry.get("env") or {}
        cur_cmd = str(entry.get("command") or "")
        cur_root = str(entry_env.get("HPC_PROJECT_ROOT") or "")
        cur_home = str(entry_env.get("HPC_HOME") or cur_root)
        matches = (
            _paths_equal(cur_cmd, cmd)
            and _paths_equal(cur_root, env_map["HPC_PROJECT_ROOT"])
            and _paths_equal(cur_home, env_map["HPC_HOME"])
        )
        return True, not matches
    except Exception:
        try:
            txt = cfg_path.read_text(encoding="utf-8", errors="ignore")
            present = f"[mcp_servers.{MCP_SERVER_NAME}]" in txt
            return present, present
        except Exception:
            return False, False


def _inspect_json_mcp_config(cfg_path: Path, cmd: str, env_map: dict[str, str]) -> tuple[bool, bool]:
    if not cfg_path.is_file():
        return False, False
    try:
        parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
        servers = parsed.get("mcpServers")
        if not isinstance(servers, dict) or MCP_SERVER_NAME not in servers:
            return False, False
        entry = servers.get(MCP_SERVER_NAME) or {}
        entry_env = entry.get("env") or {}
        cur_cmd = str(entry.get("command") or "")
        cur_root = str(entry_env.get("HPC_PROJECT_ROOT") or "")
        cur_home = str(entry_env.get("HPC_HOME") or cur_root)
        matches = (
            _paths_equal(cur_cmd, cmd)
            and _paths_equal(cur_root, env_map["HPC_PROJECT_ROOT"])
            and _paths_equal(cur_home, env_map["HPC_HOME"])
        )
        return True, not matches
    except Exception:
        return False, False


def _resolve_client_config_paths(home: Path, *, use_env_overrides: bool) -> dict[str, Path]:
    codex_dir = (
        Path(os.environ["CODEX_HOME"]).expanduser()
        if use_env_overrides and os.environ.get("CODEX_HOME", "").strip()
        else home / ".codex"
    )
    claude_cfg = (
        Path(os.environ["CLAUDE_CONFIG_DIR"]).expanduser() / ".claude.json"
        if use_env_overrides and os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
        else home / ".claude.json"
    )
    # Antigravity 2.x migrated global MCP config from ~/.gemini/antigravity/mcp_config.json
    # to ~/.gemini/config/mcp_config.json; prefer ~/.gemini/config/ whenever it exists.
    agy_modern_dir = home / ".gemini" / "config"
    agy_cfg = (
        agy_modern_dir / "mcp_config.json"
        if agy_modern_dir.is_dir()
        else home / ".gemini" / "antigravity" / "mcp_config.json"
    )
    return {
        "codex": codex_dir / "config.toml",
        "claude_code": claude_cfg,
        "cursor": home / ".cursor" / "mcp.json",
        "antigravity": agy_cfg,
    }


def _any_path_exists(paths: list[Path]) -> bool:
    for p in paths:
        try:
            if p.exists():
                return True
        except OSError:
            continue
    return False


def _config_has_client_id_tag(cfg_path: Path, fmt: str, client_id: str) -> bool:
    if not cfg_path.is_file():
        return False
    try:
        if fmt == "toml":
            parsed = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
            entry = (parsed.get("mcp_servers") or {}).get(MCP_SERVER_NAME) or {}
        else:
            parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
            entry = (parsed.get("mcpServers") or {}).get(MCP_SERVER_NAME) or {}
        entry_env = entry.get("env") or {}
        return str(entry_env.get("HPC_MCP_CLIENT_ID") or "").strip().lower() == client_id
    except Exception:
        return False


def _get_saved_active_mcp_client(home_dir: Optional[Path]) -> str:
    if home_dir is not None:
        return _TEST_ACTIVE_MCP_BY_HOME.get(str(home_dir.expanduser()), "")
    return sdk_host.get_active_mcp_client()


def _set_saved_active_mcp_client(client_id: str, home_dir: Optional[Path]) -> str:
    cid = str(client_id or "").strip().lower()
    if home_dir is not None:
        key = str(home_dir.expanduser())
        if cid:
            _TEST_ACTIVE_MCP_BY_HOME[key] = cid
        else:
            _TEST_ACTIVE_MCP_BY_HOME.pop(key, None)
        return cid
    return sdk_host.set_active_mcp_client(cid)


def _stamp_single_selected_mcp_client(
    clients: list[dict[str, Any]],
    *,
    home_dir: Optional[Path] = None,
) -> tuple[str, str]:
    configured_ids = [str(c["id"]) for c in clients if c.get("configured")]
    cur = _get_saved_active_mcp_client(home_dir)
    if not configured_ids:
        active_id = ""
        if cur and home_dir is None:
            _set_saved_active_mcp_client("", home_dir)
    elif cur in configured_ids:
        active_id = cur
    else:
        active_id = configured_ids[0]
        _set_saved_active_mcp_client(active_id, home_dir)

    active_name = ""
    for c in clients:
        is_sel = bool(active_id and c.get("id") == active_id and c.get("configured"))
        c["selected"] = is_sel
        if is_sel:
            active_name = str(c.get("name") or active_id)
    return active_id, active_name


def detect_mcp_clients(home_dir: Optional[Path] = None) -> list[dict[str, Any]]:
    use_env = home_dir is None
    home = (home_dir or Path.home()).expanduser()
    cmd, _args, env_map = _mcp_command_spec()
    cfg_paths = _resolve_client_config_paths(home, use_env_overrides=use_env)

    # Support standard Windows (%APPDATA%, %LOCALAPPDATA%, %ProgramFiles%, .local\bin) & macOS locations
    win_appdata = (
        Path(os.environ["APPDATA"])
        if use_env and os.environ.get("APPDATA")
        else home / "AppData" / "Roaming"
    )
    win_localappdata = (
        Path(os.environ["LOCALAPPDATA"])
        if use_env and os.environ.get("LOCALAPPDATA")
        else home / "AppData" / "Local"
    )
    win_progfiles = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) if use_env else home / "ProgramFiles"

    specs = [
        {
            "id": "codex",
            "name": "Codex",
            "format": "toml",
            "config_path": cfg_paths["codex"],
            "detected": _any_path_exists(
                [
                    cfg_paths["codex"].parent,
                    home / ".local" / "bin" / "codex.exe",
                    win_appdata / "npm" / "codex.cmd",
                    win_localappdata / "Programs" / "Codex" / "Codex.exe",
                    win_localappdata / "Programs" / "codex",
                    Path("/Applications/Codex.app"),
                ]
            )
            or (use_env and bool(shutil.which("codex"))),
        },
        {
            "id": "claude_code",
            "name": "Claude Code",
            "format": "json",
            "config_path": cfg_paths["claude_code"],
            "detected": _any_path_exists(
                [
                    cfg_paths["claude_code"],
                    home / ".claude",
                    home / ".local" / "bin" / "claude.exe",
                    home / ".local" / "bin" / "claude",
                    win_appdata / "npm" / "claude.cmd",
                    win_localappdata / "Programs" / "claude-code" / "claude.exe",
                    win_localappdata / "AnthropicClaude",
                ]
            )
            or bool(_find_ide_claude_binaries(home))
            or (use_env and bool(shutil.which("claude"))),
        },
        {
            "id": "cursor",
            "name": "Cursor",
            "format": "json",
            "config_path": cfg_paths["cursor"],
            "detected": _any_path_exists(
                [
                    cfg_paths["cursor"].parent,
                    win_localappdata / "Programs" / "cursor" / "Cursor.exe",
                    win_localappdata / "Programs" / "Cursor" / "Cursor.exe",
                    win_progfiles / "Cursor" / "Cursor.exe",
                    win_appdata / "Cursor",
                    Path("/Applications/Cursor.app") if use_env else home / "Applications" / "Cursor.app",
                ]
            )
            or (use_env and bool(shutil.which("cursor"))),
        },
        {
            "id": "antigravity",
            "name": "Antigravity",
            "format": "json",
            "config_path": cfg_paths["antigravity"],
            "detected": _any_path_exists(
                [
                    home / ".gemini" / "config" / "mcp_config.json",
                    home / ".gemini" / "antigravity",
                    win_localappdata / "Programs" / "Antigravity" / "Antigravity.exe",
                    win_localappdata / "Programs" / "antigravity" / "Antigravity.exe",
                    win_progfiles / "Antigravity" / "Antigravity.exe",
                    win_appdata / "Antigravity",
                    Path("/Applications/Antigravity.app") if use_env else home / "Applications" / "Antigravity.app",
                ]
            )
            or (use_env and bool(shutil.which("antigravity") or shutil.which("agy"))),
        },
    ]

    results: list[dict[str, Any]] = []
    for sp in specs:
        cpath: Path = sp["config_path"]
        if sp["format"] == "toml":
            configured, needs_update = _inspect_codex_config(cpath, cmd, env_map)
        else:
            configured, needs_update = _inspect_json_mcp_config(cpath, cmd, env_map)
        results.append(
            {
                "id": sp["id"],
                "name": sp["name"],
                "detected": bool(sp["detected"] or configured),
                "configured": configured,
                "needs_update": needs_update,
                "config_path": str(cpath),
            }
        )
    _stamp_single_selected_mcp_client(results, home_dir=home_dir)
    return results


def api_agent_install_mcp(
    body: Optional[dict[str, Any]] = None,
    *,
    home_dir: Optional[Path] = None,
) -> tuple[dict[str, Any], int]:
    """Non-destructively inject, select, or remove `hearthpilot-client` MCP config in a local Coding Agent."""
    payload = body or {}
    client_id = str(payload.get("client_id") or "").strip().lower()
    action = str(payload.get("action") or "install").strip().lower()
    if action not in ("install", "remove", "select"):
        return {"ok": False, "error": f"不支持的操作类型: {action}"}, 400

    use_env = home_dir is None
    home = (home_dir or Path.home()).expanduser()
    cmd, args, env_map = _mcp_command_spec()
    client_env = {**env_map, "HPC_MCP_CLIENT_ID": client_id}
    cfg_paths = _resolve_client_config_paths(home, use_env_overrides=use_env)

    target_map: dict[str, tuple[str, str, Path]] = {
        "codex": ("Codex", "toml", cfg_paths["codex"]),
        "claude_code": ("Claude Code", "json_claude", cfg_paths["claude_code"]),
        "cursor": ("Cursor", "json", cfg_paths["cursor"]),
        "antigravity": ("Antigravity", "json", cfg_paths["antigravity"]),
    }
    if client_id not in target_map:
        return {"ok": False, "error": f"未知的 MCP 客户端: {client_id}"}, 400

    label, fmt, cfg_path = target_map[client_id]
    try:
        need_write = True
        if action == "select":
            if fmt == "toml":
                already_ok, needs_upd = _inspect_codex_config(cfg_path, cmd, env_map)
            else:
                already_ok, needs_upd = _inspect_json_mcp_config(cfg_path, cmd, env_map)
            if already_ok and not needs_upd and _config_has_client_id_tag(cfg_path, fmt, client_id):
                need_write = False

        write_mode = "remove" if action == "remove" else "install"
        if need_write:
            if fmt == "toml":
                existing = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else ""
                if existing.strip():
                    # Validate existing TOML before modifying so we never corrupt a broken user file
                    tomllib.loads(existing)
                cleaned = _strip_codex_mcp_sections(existing)
                if write_mode == "install":
                    block = _render_codex_toml_block(cmd, args, client_env)
                    new_text = (f"{cleaned}\n\n{block}\n" if cleaned else f"{block}\n")
                else:
                    new_text = (f"{cleaned}\n" if cleaned else "")
                tomllib.loads(new_text)
                _atomic_write_text(cfg_path, new_text, default_mode=0o600)
            else:
                data: dict[str, Any] = {}
                if cfg_path.is_file():
                    raw = cfg_path.read_text(encoding="utf-8").strip()
                    if raw:
                        loaded = json.loads(raw)
                        if not isinstance(loaded, dict):
                            return {"ok": False, "error": f"{cfg_path.name} 顶层不是 JSON 对象，已中止写入"}, 400
                        data = loaded
                servers = data.get("mcpServers")
                if not isinstance(servers, dict):
                    servers = {}
                    data["mcpServers"] = servers
                if write_mode == "install":
                    entry: dict[str, Any] = {
                        "command": cmd,
                        "args": args,
                        "env": client_env,
                    }
                    if fmt == "json_claude":
                        entry = {"type": "stdio", **entry}
                    servers[MCP_SERVER_NAME] = entry
                else:
                    servers.pop(MCP_SERVER_NAME, None)
                _atomic_write_text(
                    cfg_path,
                    json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                    default_mode=0o600,
                )
                # When removing Antigravity on 2.x (~/.gemini/config/mcp_config.json), also clean
                # any leftover entry in legacy ~/.gemini/antigravity/mcp_config.json if present.
                if write_mode == "remove" and client_id == "antigravity":
                    legacy_agy = home / ".gemini" / "antigravity" / "mcp_config.json"
                    if legacy_agy != cfg_path and legacy_agy.is_file():
                        try:
                            lraw = json.loads(legacy_agy.read_text(encoding="utf-8"))
                            if isinstance(lraw, dict) and isinstance(lraw.get("mcpServers"), dict):
                                if MCP_SERVER_NAME in lraw["mcpServers"]:
                                    lraw["mcpServers"].pop(MCP_SERVER_NAME, None)
                                    _atomic_write_text(
                                        legacy_agy,
                                        json.dumps(lraw, ensure_ascii=False, indent=2) + "\n",
                                        default_mode=0o600,
                                    )
                        except Exception:
                            pass

        if write_mode == "install":
            _set_saved_active_mcp_client(client_id, home_dir)
            if home_dir is None:
                sdk_host.set_live_agent_enabled(True)
                if state.CTRL.advisor is None and state.CTRL.automation_thread is None:
                    try:
                        cfg_mod.save_strategy_setting(sdk_host.LIVE_AGENT_STRATEGY_KEY)
                    except Exception:
                        pass
        else:
            if _get_saved_active_mcp_client(home_dir) == client_id:
                _set_saved_active_mcp_client("", home_dir)

        status = api_agent_status(home_dir=home_dir)
        if action == "select" and not need_write:
            status["message"] = f"已切换当前接管客户端为「{label}」"
        elif write_mode == "install":
            status["message"] = f"已配置并选定「{label}」作为当前接管客户端（{cfg_path}）"
        else:
            fallback_name = status.get("active_mcp_client_name") or ""
            suffix = f"，当前已自动切换至「{fallback_name}」" if fallback_name else ""
            status["message"] = f"已从 {label} 移除 {MCP_SERVER_NAME} MCP 配置{suffix}"
        return status, 200
    except Exception as exc:
        return {"ok": False, "error": f"更新 {label} MCP 配置失败：{exc}"}, 400


def _mask_secret(secret: str) -> str:
    s = str(secret or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "••••"
    prefix = s[:3] if s.startswith("sk-") else s[:2]
    return f"{prefix}••••{s[-4:]}"


def _custom_llm_dir() -> Path:
    return sdk_host.resolve_plugins_home() / CUSTOM_LLM_DIR_SLUG


def _normalize_api_base(raw_url: str) -> str:
    url = str(raw_url or "").replace("\u00a0", " ").strip().rstrip("/")
    for suffix in ("/chat/completions", "/completions", "/models"):
        if url.lower().endswith(suffix):
            url = url[: -len(suffix)].rstrip("/")
    return url


def _url_origin(url: str) -> tuple[str, str, int]:
    parsed = urllib.parse.urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else (80 if scheme == "http" else 0))
    return (scheme, host, port)


def _read_saved_llm_secret() -> dict[str, Any]:
    cfg_file = _custom_llm_dir() / ".secret_config.json"
    if not cfg_file.is_file():
        return {}
    try:
        loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _resolve_llm_api_key(api_base: str, incoming_key: str, *, clear_key: bool = False) -> str:
    if clear_key:
        return ""
    clean = str(incoming_key or "").replace("\u00a0", " ").strip()
    if clean:
        return clean
    prev = _read_saved_llm_secret()
    prev_key = str(prev.get("api_key") or "").strip()
    if not prev_key:
        return ""
    prev_base = _normalize_api_base(str(prev.get("api_base") or ""))
    if prev_base and _url_origin(prev_base) == _url_origin(api_base):
        return prev_key
    return ""


def _format_llm_http_error(status_code: int, raw_body: str) -> str:
    msg = ""
    code = ""
    try:
        parsed = json.loads(raw_body)
        if isinstance(parsed, dict):
            err_obj = parsed.get("error") if isinstance(parsed.get("error"), dict) else parsed
            code = str(err_obj.get("code") or "").strip()
            msg = str(err_obj.get("message_zh") or err_obj.get("message") or "").strip()
    except Exception:
        msg = ""
    if not msg:
        msg = raw_body.strip()[:220] or "请求被服务端拒绝"
    code_part = f" ({code})" if code and code not in msg else ""
    return f"HTTP {status_code}{code_part}：{msg}"


def api_agent_fetch_llm_models(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    """Fetch available models from an OpenAI-compatible `GET {api_base}/models` endpoint."""
    payload = body or {}
    api_base = _normalize_api_base(str(payload.get("api_base") or ""))
    if not api_base:
        return {"ok": False, "error": "请先填写请求地址（Base URL）"}, 400
    parsed = urllib.parse.urlsplit(api_base)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return {"ok": False, "error": "请求地址格式无效，需以 http:// 或 https:// 开头"}, 400

    api_key = _resolve_llm_api_key(api_base, str(payload.get("api_key") or ""))
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    target_url = f"{api_base}/models"
    req = urllib.request.Request(target_url, headers=headers, method="GET")
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
            latency_ms = round((time.perf_counter() - t0) * 1000.0)
    except urllib.error.HTTPError as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0)
        err_raw = exc.read(65536).decode("utf-8", errors="replace")
        return {
            "ok": False,
            "status_code": int(exc.code),
            "latency_ms": latency_ms,
            "error": _format_llm_http_error(int(exc.code), err_raw),
        }, 200
    except Exception as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0)
        return {
            "ok": False,
            "latency_ms": latency_ms,
            "error": f"拉取模型列表失败：{exc}",
        }, 200

    try:
        data = json.loads(raw)
    except Exception:
        return {
            "ok": False,
            "latency_ms": latency_ms,
            "error": "接口未返回有效 JSON，请确认请求地址是否为 OpenAI 兼容 /v1 地址",
        }, 200

    raw_items: list[Any] = []
    if isinstance(data, dict):
        if isinstance(data.get("data"), list):
            raw_items = data["data"]
        elif isinstance(data.get("models"), list):
            raw_items = data["models"]
    elif isinstance(data, list):
        raw_items = data

    models_out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_items:
        if len(models_out) >= 500:
            break
        if isinstance(item, str):
            mid = item.strip()
            mname = ""
            ctx_len = None
        elif isinstance(item, dict):
            mid = str(item.get("id") or item.get("model") or item.get("name") or "").strip()
            mname = str(item.get("name") or "").strip()
            if mname == mid:
                mname = ""
            raw_ctx = item.get("context_length") or item.get("context_window")
            ctx_len = int(raw_ctx) if isinstance(raw_ctx, (int, float)) and raw_ctx > 0 else None
        else:
            continue
        if not mid or mid in seen_ids:
            continue
        seen_ids.add(mid)
        models_out.append({
            "id": mid,
            "name": mname[:120],
            "context_length": ctx_len,
        })

    return {
        "ok": True,
        "latency_ms": latency_ms,
        "total": len(models_out),
        "models": models_out,
    }, 200


def api_agent_test_llm_config(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    """Run a lightweight live connectivity & latency probe against `/chat/completions` (or `/models` if model empty)."""
    payload = body or {}
    api_base = _normalize_api_base(str(payload.get("api_base") or ""))
    model = str(payload.get("model") or "").replace("\u00a0", " ").strip()
    disable_thinking = bool(payload.get("disable_thinking", True))

    if not api_base:
        return {"ok": False, "error": "请先填写请求地址（Base URL）"}, 400
    parsed = urllib.parse.urlsplit(api_base)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return {"ok": False, "error": "请求地址格式无效，需以 http:// 或 https:// 开头"}, 400

    if not model:
        res, code = api_agent_fetch_llm_models(payload)
        if res.get("ok"):
            res["message"] = f"接口连通成功（{res['latency_ms']} ms，获取到 {res['total']} 个模型）"
        return res, code

    api_key = _resolve_llm_api_key(api_base, str(payload.get("api_key") or ""))
    is_local_host = (parsed.hostname or "").lower() in ("127.0.0.1", "localhost", "::1")
    if not api_key and not is_local_host:
        return {"ok": False, "error": "请填写 API Key（或保留原地址以使用已保存密钥）"}, 400

    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    base_req: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": "请只回复 OK"}],
        "max_tokens": 16,
        "temperature": 0,
    }

    def _send(req_body: dict[str, Any]) -> tuple[int, str, int]:
        req = urllib.request.Request(
            f"{api_base}/chat/completions",
            data=json.dumps(req_body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                txt = resp.read(262144).decode("utf-8", errors="replace")
                return int(resp.status), txt, round((time.perf_counter() - t0) * 1000.0)
        except urllib.error.HTTPError as exc:
            txt = exc.read(65536).decode("utf-8", errors="replace")
            return int(exc.code), txt, round((time.perf_counter() - t0) * 1000.0)

    try:
        if disable_thinking:
            st_code, raw, latency_ms = _send({**base_req, "thinking": {"type": "disabled"}})
            if st_code in (400, 422) and "thinking" in raw.lower():
                st_code, raw, latency_ms = _send(base_req)
        else:
            st_code, raw, latency_ms = _send(base_req)
    except Exception as exc:
        return {"ok": False, "error": f"请求连接失败：{exc}"}, 200

    if st_code >= 400:
        return {
            "ok": False,
            "status_code": st_code,
            "latency_ms": latency_ms,
            "error": _format_llm_http_error(st_code, raw),
        }, 200

    try:
        parsed_resp = json.loads(raw)
        choice = (parsed_resp.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        reply = str(msg.get("content") or msg.get("reasoning_content") or "").strip()[:80]
        used_model = str(parsed_resp.get("model") or model)
    except Exception:
        reply = ""
        used_model = model

    return {
        "ok": True,
        "status_code": st_code,
        "latency_ms": latency_ms,
        "model_used": used_model,
        "reply": reply,
        "message": f"连通成功 · {latency_ms} ms" + (f" · 回复：{reply}" if reply else ""),
    }, 200


def api_agent_get_llm_config() -> dict[str, Any]:
    """Return user-configured custom OpenAI-compatible LLM metadata (never exposing raw API key)."""
    pdir = _custom_llm_dir()
    cfg_file = pdir / ".secret_config.json"
    data: dict[str, Any] = {}
    if cfg_file.is_file():
        try:
            loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}

    api_base = str(data.get("api_base") or "").strip()
    model = str(data.get("model") or "").strip()
    raw_key = str(data.get("api_key") or "").strip()
    name = str(data.get("name") or "").strip()
    disable_thinking = bool(data.get("disable_thinking", True))
    timeout_ms = int(data.get("timeout_ms") or 15000)
    mounted = sdk_host.get_plugin_registry().get_plugin(CUSTOM_LLM_PLUGIN_KEY) is not None
    configured = bool(api_base and model and mounted)
    return {
        "ok": True,
        "configured": configured,
        "plugin_key": CUSTOM_LLM_PLUGIN_KEY,
        "name": name,
        "api_base": api_base,
        "model": model,
        "has_api_key": bool(raw_key),
        "api_key_masked": _mask_secret(raw_key),
        "disable_thinking": disable_thinking,
        "timeout_ms": timeout_ms,
    }


def api_agent_save_llm_config(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    """Create or update the local isolated OpenAI-compatible LLM strategy plugin without presets."""
    payload = body or {}
    pdir = _custom_llm_dir()
    cfg_file = pdir / ".secret_config.json"

    prev: dict[str, Any] = {}
    if cfg_file.is_file():
        try:
            loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                prev = loaded
        except Exception:
            prev = {}

    api_base = _normalize_api_base(str(payload.get("api_base") or ""))
    model = str(payload.get("model") or "").strip()
    name = str(payload.get("name") or "").strip() or "自定义大模型 API"
    disable_thinking = bool(payload.get("disable_thinking", True))
    try:
        timeout_ms = max(3000, min(60000, int(payload.get("timeout_ms") or 15000)))
    except (TypeError, ValueError):
        timeout_ms = 15000

    if not api_base:
        return {"ok": False, "error": "请填写接口 Base URL（例如 https://.../v1）"}, 400
    parsed = urllib.parse.urlsplit(api_base)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return {"ok": False, "error": "Base URL 格式无效，需以 http:// 或 https:// 开头"}, 400
    if not model:
        return {"ok": False, "error": "请填写模型名称（Model）"}, 400

    incoming_key = str(payload.get("api_key") or "").strip()
    clear_key = bool(payload.get("clear_api_key", False))
    if clear_key:
        final_key = ""
    elif incoming_key:
        final_key = incoming_key
    else:
        final_key = str(prev.get("api_key") or "").strip()

    is_local_host = (parsed.hostname or "").lower() in ("127.0.0.1", "localhost", "::1")
    if not final_key and not is_local_host:
        return {"ok": False, "error": "请填写 API Key"}, 400

    try:
        pdir.mkdir(parents=True, exist_ok=True)
        secret_obj = {
            "name": name,
            "api_base": api_base,
            "api_key": final_key,
            "model": model,
            "disable_thinking": disable_thinking,
            "timeout_ms": timeout_ms,
        }
        _atomic_write_text(
            cfg_file,
            json.dumps(secret_obj, ensure_ascii=False, indent=2) + "\n",
            default_mode=0o600,
        )

        safe_toml_name = json.dumps(name, ensure_ascii=False)
        manifest_toml = (
            "[strategy]\n"
            f'id = "{CUSTOM_LLM_STRATEGY_ID}"\n'
            f"name = {safe_toml_name}\n"
            'version = "1.0.0"\n'
            'entrypoint = "strategy:CustomOpenAiCompatibleStrategy"\n'
            'transport = "subprocess"\n'
            'supported_formats = ["STANDARD", "WILD", "ARENA"]\n'
            'modes = ["advise", "actuate", "record"]\n'
            f"timeout_ms = {timeout_ms}\n"
        )
        _atomic_write_text(pdir / "hpc.toml", manifest_toml, default_mode=0o644)
        _atomic_write_text(pdir / "strategy.py", _CUSTOM_LLM_STRATEGY_PY, default_mode=0o644)

        reg = sdk_host.get_plugin_registry()
        rec = reg.mount_local_dir(str(pdir))
        try:
            rec = reg.reload_plugin(rec.key)
        except Exception:
            pass

        activate = bool(payload.get("activate", True))
        if activate and state.CTRL.advisor is None and state.CTRL.automation_thread is None:
            cfg_mod.save_strategy_setting(rec.key)

        res = api_agent_get_llm_config()
        res["active_strategy"] = cfg_mod.strategy_setting()
        res["plugin"] = rec.to_dict()
        res["message"] = f"已保存并启用「{name}」（{model}）"
        return res, 200
    except Exception as exc:
        return {"ok": False, "error": f"保存大模型 API 策略失败：{exc}"}, 400


def api_agent_status(*, home_dir: Optional[Path] = None) -> dict[str, Any]:
    clients = detect_mcp_clients(home_dir=home_dir)
    active_id = next((str(c["id"]) for c in clients if c.get("selected")), "")
    active_name = next((str(c["name"]) for c in clients if c.get("selected")), "")
    broker = get_agent_turn_broker()
    fam, addr = resolve_private_ipc_endpoint()
    return {
        "ok": True,
        "protocol_version": "1.1",
        "live_agent_enabled": sdk_host.is_live_agent_enabled(),
        "live_agent_strategy_key": sdk_host.LIVE_AGENT_STRATEGY_KEY,
        "active_strategy": cfg_mod.strategy_setting(),
        "active_mcp_client": active_id,
        "active_mcp_client_name": active_name,
        "phase": state.CTRL.phase,
        "ipc_family": fam,
        "ipc_endpoint": addr,
        "broker": broker.snapshot_status(),
        "mcp_snippets": _build_mcp_client_snippets(),
        "mcp_clients": clients,
        "custom_llm": api_agent_get_llm_config(),
    }


def api_agent_save_config(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    enabled = bool(payload.get("live_agent_enabled", False))
    sdk_host.set_live_agent_enabled(enabled)

    # If user disables the live-agent gate while `agent:interactive` is selected or running, cleanly disarm it.
    cur_strat = cfg_mod.strategy_setting()
    if not enabled and cur_strat == sdk_host.LIVE_AGENT_STRATEGY_KEY:
        if state.CTRL.advisor is not None:
            automation.api_advisor({"enabled": False})
        if state.CTRL.automation_thread is not None:
            automation.api_stop({"mode": "now"})
        try:
            cfg_mod.save_strategy_setting("rule:tempo")
        except Exception:
            pass
    elif enabled and payload.get("activate_strategy"):
        try:
            cfg_mod.save_strategy_setting(sdk_host.LIVE_AGENT_STRATEGY_KEY)
        except Exception:
            pass

    status = api_agent_status()
    status["message"] = (
        "已开启「允许本地 MCP Agent 实时接管」"
        if enabled
        else "已关闭本地 MCP Agent 实时接管"
    )
    return status, 200


def api_agent_wait_turn(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    timeout_sec = max(0.05, min(120.0, float(payload.get("timeout_sec", 25.0))))
    include_txt = bool(payload.get("include_card_text", True))
    client_id = str(payload.get("client_id") or "").strip().lower()
    try:
        res = get_agent_turn_broker().wait_for_turn(
            timeout_sec=timeout_sec,
            include_card_text=include_txt,
            client_id=client_id,
        )
        return res, 200
    except ProtocolActionError as exc:
        return exc.to_dict(), _error_status_for_code(exc.error_code)


def api_agent_submit_action(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    token = str(payload.get("decision_token") or "").strip()
    client_id = str(payload.get("client_id") or "").strip().lower()
    try:
        sub = DecisionSubmission.from_dict(payload)
        res = get_agent_turn_broker().submit_action(
            decision_token=token,
            submission=sub,
            client_id=client_id,
        )
        return res, 200
    except ProtocolActionError as exc:
        return exc.to_dict(), _error_status_for_code(exc.error_code)


def api_agent_sync_plugin(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    dir_path = str(payload.get("strategy_dir") or payload.get("path") or "").strip()
    activate_mode = str(payload.get("activate_mode") or "select_only").strip().lower()
    if not dir_path:
        return {"ok": False, "error_code": "MANIFEST_INVALID", "error": "缺少 strategy_dir"}, 400
    if activate_mode not in ("none", "select_only", "readonly"):
        return {
            "ok": False,
            "error_code": "ILLEGAL_ACTION",
            "error": f"不支持的 activate_mode: {activate_mode}",
        }, 400

    try:
        reg = sdk_host.get_plugin_registry()
        rec = reg.mount_local_dir(dir_path)
        reloaded = True
        try:
            rec = reg.reload_plugin(rec.key)
        except Exception:
            pass

        if activate_mode == "select_only":
            cfg_mod.save_strategy_setting(rec.key)
        elif activate_mode == "readonly":
            cfg_mod.save_strategy_setting(rec.key)
            automation.api_advisor({"enabled": True, "strategy": rec.key})

        return {
            "ok": True,
            "plugin_key": rec.key,
            "name": rec.name,
            "version": rec.version,
            "reloaded": reloaded,
            "activate_mode": activate_mode,
            "active_strategy": cfg_mod.strategy_setting(),
        }, 200
    except Exception as exc:
        return {"ok": False, "error_code": "MANIFEST_INVALID", "error": str(exc)}, 400


def api_plugins_dry_run(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    target = str(payload.get("strategy") or payload.get("strategy_dir") or payload.get("key") or "").strip()
    match_id = str(payload.get("match_id") or "").strip()
    step_raw = payload.get("step_index")
    step_idx: Optional[int] = None
    if step_raw is not None and step_raw != "":
        try:
            step_idx = int(step_raw)
        except (TypeError, ValueError):
            step_idx = None
    try:
        res = dry_run_strategy_directory(
            strategy_dir_or_key=target,
            match_id=match_id,
            step_index=step_idx,
            custom_obs=payload.get("custom_obs") if isinstance(payload.get("custom_obs"), dict) else None,
            include_card_text=bool(payload.get("include_card_text", True)),
        )
        return res, 200
    except ProtocolActionError as exc:
        return exc.to_dict(), 400
    except Exception as exc:
        return {"ok": False, "error_code": "PLUGIN_ERROR", "error": str(exc)}, 400


def api_plugins_scaffold(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    target_dir = str(payload.get("target_dir") or "").strip()
    strategy_id = str(payload.get("strategy_id") or "").strip()
    name = str(payload.get("name") or strategy_id).strip()
    template = str(payload.get("template") or "rule").strip().lower()
    default_deck = str(payload.get("default_deck") or "").strip()
    auto_mount = bool(payload.get("mount", True))
    try:
        res = scaffold_strategy_project(
            target_dir=target_dir,
            strategy_id=strategy_id,
            name=name,
            template=template,
            default_deck=default_deck,
        )
        if auto_mount:
            rec = sdk_host.get_plugin_registry().mount_local_dir(res["root_dir"])
            res["plugin"] = rec.to_dict()
        return res, 200
    except ProtocolActionError as exc:
        return exc.to_dict(), 400
    except Exception as exc:
        return {"ok": False, "error_code": "MANIFEST_INVALID", "error": str(exc)}, 400


def api_plugins_sim_eval(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    try:
        res = HpcMcpToolset()._tool_sim_eval_paired({
            "strategy_a": str(payload.get("strategy_a") or ""),
            "strategy_b": str(payload.get("strategy_b") or "heuristic"),
            "deck1": str(payload.get("deck1") or "打脸法"),
            "deck2": str(payload.get("deck2") or "艾雅贼"),
            "seeds": max(1, min(100, int(payload.get("seeds") or 8))),
            "first_seed": int(payload.get("first_seed") or 2026),
        })
        return res, 200
    except ProtocolActionError as exc:
        return exc.to_dict(), 400
    except Exception as exc:
        return {"ok": False, "error_code": "PLUGIN_ERROR", "error": str(exc)}, 400


# ---------------------------------------------------------------- Managed Headless CLI Agent Supervisor
def _find_ide_claude_binaries(home: Path) -> list[Path]:
    """Locate Anthropic's official Claude Code native CLI bundled inside VS Code / Cursor / Trae / Antigravity extensions."""
    bin_name = "claude.exe" if os.name == "nt" else "claude"
    found: list[Path] = []
    for ext_root in (
        home / ".vscode" / "extensions",
        home / ".cursor" / "extensions",
        home / ".antigravity" / "extensions",
        home / ".trae" / "extensions",
    ):
        try:
            if not ext_root.is_dir():
                continue
            for cand in ext_root.glob(f"anthropic.claude-code-*/resources/native-binary/{bin_name}"):
                if cand.is_file():
                    found.append(cand)
        except OSError:
            continue
    found.sort(key=lambda p: (p.stat().st_mtime, str(p)), reverse=True)
    return found


def _find_mcp_cli_binary(client_id: str, *, home_dir: Optional[Path] = None) -> Optional[str]:
    """Locate `claude` or `codex` CLI binary across macOS, Windows, and Linux."""
    cid = str(client_id or "").strip().lower()
    use_env = home_dir is None
    home = (home_dir or Path.home()).expanduser()
    win_appdata = (
        Path(os.environ["APPDATA"])
        if use_env and os.environ.get("APPDATA")
        else home / "AppData" / "Roaming"
    )
    win_localappdata = (
        Path(os.environ["LOCALAPPDATA"])
        if use_env and os.environ.get("LOCALAPPDATA")
        else home / "AppData" / "Local"
    )

    if cid == "claude_code":
        if use_env:
            found = shutil.which("claude")
            if found and not (os.name == "nt" and found.lower().endswith(".ps1")):
                return found
        candidates = [
            home / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude"),
            home / ".local" / "bin" / "claude.exe",
            home / ".local" / "bin" / "claude",
            win_appdata / "npm" / "claude.cmd",
            win_localappdata / "Programs" / "claude-code" / "claude.exe",
            *_find_ide_claude_binaries(home),
            Path("/opt/homebrew/bin/claude"),
            Path("/usr/local/bin/claude"),
        ]
    elif cid == "codex":
        native_codex_bins: list[Path] = []
        if os.name == "nt":
            try:
                codex_bin_root = win_localappdata / "OpenAI" / "Codex" / "bin"
                if codex_bin_root.is_dir():
                    native_codex_bins = sorted(
                        (p for p in codex_bin_root.glob("*/codex.exe") if p.is_file()),
                        key=lambda p: p.stat().st_mtime,
                        reverse=True,
                    )
            except OSError:
                native_codex_bins = []
        if use_env:
            found = shutil.which("codex")
            if found and not (os.name == "nt" and found.lower().endswith(".ps1")):
                # Prefer native codex.exe over cmd.exe wrapper when available on Windows
                if os.name == "nt" and found.lower().endswith((".cmd", ".bat")) and native_codex_bins:
                    return str(native_codex_bins[0])
                return found
        candidates = [
            *native_codex_bins,
            home / ".local" / "bin" / ("codex.exe" if os.name == "nt" else "codex"),
            home / ".local" / "bin" / "codex.exe",
            home / ".local" / "bin" / "codex",
            win_appdata / "npm" / "codex.cmd",
            win_localappdata / "Programs" / "Codex" / "Codex.exe",
            Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"),
            Path("/opt/homebrew/bin/codex"),
            Path("/usr/local/bin/codex"),
        ]
    else:
        return None

    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return None


def _prepare_isolated_codex_home(runtime_root: Path, home: Path) -> Path:
    """Create a slim `CODEX_HOME` retaining user auth & model provider without 100k-token unrelated plugins."""
    iso_dir = runtime_root / "logs" / ".auto_codex_home"
    iso_dir.mkdir(parents=True, exist_ok=True)
    src_codex = (
        Path(os.environ["CODEX_HOME"]).expanduser()
        if os.environ.get("CODEX_HOME", "").strip()
        else home / ".codex"
    )
    for auth_name in ("auth.json", "credentials.json"):
        src_auth = src_codex / auth_name
        if src_auth.is_file():
            dst_auth = iso_dir / auth_name
            try:
                shutil.copy2(src_auth, dst_auth)
                if os.name != "nt":
                    os.chmod(dst_auth, 0o600)
            except OSError:
                pass

    cmd, args, env_map = _mcp_command_spec()
    client_env = {**env_map, "HPC_MCP_CLIENT_ID": "codex"}
    mcp_block = _render_codex_toml_block(cmd, args, client_env)

    preserved_lines: list[str] = [
        'approval_policy = "never"',
        'sandbox_mode = "danger-full-access"',
    ]
    src_cfg = src_codex / "config.toml"
    if src_cfg.is_file():
        try:
            parsed = tomllib.loads(src_cfg.read_text(encoding="utf-8"))
            if isinstance(parsed.get("model"), str) and parsed["model"].strip():
                preserved_lines.append(f'model = {json.dumps(parsed["model"].strip(), ensure_ascii=False)}')
            if isinstance(parsed.get("model_provider"), str) and parsed["model_provider"].strip():
                preserved_lines.append(
                    f'model_provider = {json.dumps(parsed["model_provider"].strip(), ensure_ascii=False)}'
                )
            providers = parsed.get("model_providers")
            if isinstance(providers, dict):
                for pname, pcfg in providers.items():
                    if not isinstance(pcfg, dict):
                        continue
                    preserved_lines.append("")
                    preserved_lines.append(f"[model_providers.{pname}]")
                    for pk, pv in pcfg.items():
                        if isinstance(pv, (str, bool, int, float)):
                            preserved_lines.append(f"{pk} = {json.dumps(pv, ensure_ascii=False)}")
                        elif isinstance(pv, dict):
                            pairs = ", ".join(
                                f"{json.dumps(str(ik), ensure_ascii=False)} = {json.dumps(str(iv), ensure_ascii=False)}"
                                for ik, iv in pv.items()
                            )
                            preserved_lines.append(f"{pk} = {{ {pairs} }}")
        except Exception:
            pass

    final_toml = "\n".join(preserved_lines) + "\n\n" + mcp_block + "\n"
    _atomic_write_text(iso_dir / "config.toml", final_toml, default_mode=0o600)
    return iso_dir


def _build_auto_mcp_runner_spec(
    client_id: str,
    *,
    runtime_root: Optional[Path] = None,
    home_dir: Optional[Path] = None,
) -> Optional[tuple[list[str], str, dict[str, str]]]:
    """Build `(argv, cwd, env)` to launch a fast headless CLI MCP session for `claude_code` or `codex`."""
    cid = str(client_id or "").strip().lower()
    exe = _find_mcp_cli_binary(cid, home_dir=home_dir)
    if not exe:
        return None
    rt = runtime_root or state.ROOT
    home = (home_dir or Path.home()).expanduser()
    cmd, args, env_map = _mcp_command_spec()
    client_env = {**env_map, "HPC_MCP_CLIENT_ID": cid}

    child_env = dict(os.environ)
    child_env["PYTHONUTF8"] = "1"
    extra_bins = [str(home / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin"]
    path_key = next((k for k in child_env if k.lower() == "path"), "PATH")
    child_env[path_key] = os.pathsep.join(extra_bins + [child_env.get(path_key, "")])

    isolated_cwd = rt / "logs" / ".auto_agent_cwd"
    try:
        isolated_cwd.mkdir(parents=True, exist_ok=True)
        run_cwd = str(isolated_cwd)
    except OSError:
        run_cwd = str(home)

    if cid == "claude_code":
        mcp_file = rt / "logs" / ".auto_claude_mcp.json"
        mcp_obj = {
            "mcpServers": {
                MCP_SERVER_NAME: {
                    "type": "stdio",
                    "command": cmd,
                    "args": args,
                    "env": client_env,
                }
            }
        }
        _atomic_write_text(
            mcp_file,
            json.dumps(mcp_obj, ensure_ascii=False, indent=2) + "\n",
            default_mode=0o600,
        )
        argv = [
            exe,
            "-p",
            "--dangerously-skip-permissions",
            "--strict-mcp-config",
            "--mcp-config",
            str(mcp_file),
            "--effort",
            "low",
            "--disallowedTools",
            "Bash,Edit,Write,NotebookEdit",
            "--",
            MCP_PLAY_PROMPT_ZH,
        ]
        if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
            argv = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", *argv]
        return argv, run_cwd, child_env

    if cid == "codex":
        try:
            iso_home = _prepare_isolated_codex_home(rt, home)
            child_env["CODEX_HOME"] = str(iso_home)
        except Exception:
            pass
        argv = [
            exe,
            "exec",
            "--dangerously-bypass-approvals-and-sandbox",
            "--skip-git-repo-check",
            "-c",
            'model_reasoning_effort="low"',
            MCP_PLAY_PROMPT_ZH,
        ]
        if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
            argv = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", *argv]
        return argv, run_cwd, child_env

    return None


class _ManagedMcpAgentSupervisor:
    """Automatically launches and supervises headless `claude` / `codex` CLI sessions during live runs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen[str]] = None

    def _terminate_proc_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None or proc.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3.0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                )
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except Exception:
                    proc.terminate()
                proc.wait(timeout=2.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def stop(self) -> None:
        self._stop_evt.set()
        with self._lock:
            self._terminate_proc_locked()

    def start_if_needed(self) -> None:
        cur_strat = str(cfg_mod.strategy_setting() or "")
        if cur_strat != sdk_host.LIVE_AGENT_STRATEGY_KEY and not cur_strat.startswith("agent:"):
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_evt.clear()
            t = threading.Thread(target=self._run_loop, name="hs-mcp-auto-agent", daemon=True)
            self._thread = t
            t.start()

    def _session_still_active(self) -> bool:
        if self._stop_evt.is_set():
            return False
        cur_strat = str(cfg_mod.strategy_setting() or "")
        if cur_strat != sdk_host.LIVE_AGENT_STRATEGY_KEY and not cur_strat.startswith("agent:"):
            return False
        return bool(state.CTRL.automation_thread is not None or state.CTRL.advisor is not None or state.CTRL.starting)

    def _run_loop(self) -> None:
        # Give any user-launched external terminal/IDE Agent 1.5s to connect first
        if self._stop_evt.wait(1.5):
            return
        if not self._session_still_active():
            return

        broker = get_agent_turn_broker()
        snap = broker.snapshot_status()
        selected_cid = str(sdk_host.get_active_mcp_client() or snap.get("selected_client") or "claude_code").lower()
        client_label = sdk_host.KNOWN_MCP_CLIENTS.get(selected_cid, selected_cid or "MCP Agent")

        if snap.get("agent_recently_seen"):
            state.log("SYS", f"[MCP] 已检测到外部「{client_label}」会话在线接管。")
            return

        if selected_cid in ("cursor", "antigravity"):
            state.log(
                "SYS",
                f"[MCP] 当前选定桌面 IDE「{client_label}」，请复制左侧「开打口令」粘贴至 {client_label} 对话框以接管对局。",
            )
            return

        spec = _build_auto_mcp_runner_spec(selected_cid)
        if spec is None:
            state.log(
                "WARN",
                f"[MCP] 未在本机检测到「{client_label}」命令行可执行文件，请手动在终端启动或复制开打口令。",
            )
            return

        argv, cwd, child_env = spec
        consecutive_fast_exits = 0

        try:
            while self._session_still_active():
                cur_snap = broker.snapshot_status()
                if cur_snap.get("agent_recently_seen") and (self._proc is None or self._proc.poll() is not None):
                    if self._stop_evt.wait(2.0):
                        break
                    continue

                if cur_snap.get("status") == "MATCH_ENDED":
                    # Wait until next game clears MATCH_ENDED or automation finishes
                    if self._stop_evt.wait(1.5):
                        break
                    continue

                spawn_t = time.monotonic()
                popen_kwargs: dict[str, Any] = {
                    "cwd": cwd,
                    "env": child_env,
                    "stdin": subprocess.DEVNULL,
                    "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.PIPE,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                }
                if os.name == "nt":
                    popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                else:
                    popen_kwargs["start_new_session"] = True

                with self._lock:
                    if self._stop_evt.is_set():
                        break
                    proc = subprocess.Popen(argv, **popen_kwargs)
                    self._proc = proc

                state.log("SYS", f"[MCP] 已在后台自动拉起「{client_label}」纯净接管会话（无需手动开终端）。")

                # Continuously drain stderr on a daemon thread so Windows's 4KB anonymous pipe
                # buffer NEVER blocks `codex` / `claude` mid-match while logging tool calls!
                stderr_lines: list[str] = []

                def _drain_stderr(pipe: Any) -> None:
                    try:
                        for raw_ln in pipe:
                            stderr_lines.append(raw_ln.rstrip("\r\n"))
                            if len(stderr_lines) > 120:
                                del stderr_lines[:40]
                    except Exception:
                        pass

                drain_t: Optional[threading.Thread] = None
                if proc.stderr is not None:
                    drain_t = threading.Thread(
                        target=_drain_stderr,
                        args=(proc.stderr,),
                        name="hs-mcp-stderr-drain",
                        daemon=True,
                    )
                    drain_t.start()

                err_tail = ""
                try:
                    while proc.poll() is None:
                        if not self._session_still_active():
                            with self._lock:
                                self._terminate_proc_locked()
                            return
                        if self._stop_evt.wait(1.0):
                            with self._lock:
                                self._terminate_proc_locked()
                            return
                    if drain_t is not None:
                        drain_t.join(timeout=1.5)
                    err_tail = "\n".join(stderr_lines).strip()
                except Exception:
                    pass

                if not self._session_still_active():
                    break

                ran_for = time.monotonic() - spawn_t
                if proc.returncode not in (0, None) and err_tail:
                    clean_err = next(
                        (
                            ln.strip()
                            for ln in reversed(err_tail.splitlines())
                            if ln.strip() and "unrecognized_model" not in ln and "context window" not in ln
                        ),
                        "",
                    )
                    if clean_err:
                        state.log("WARN", f"[MCP] {client_label} 会话退出（code={proc.returncode}）：{clean_err[:160]}")

                if ran_for < 4.0:
                    consecutive_fast_exits += 1
                    if consecutive_fast_exits >= 3:
                        state.log(
                            "ERROR",
                            f"[MCP] 后台「{client_label}」连续快速退出，已停止自动重拉，请检查该客户端登录或模型配置。",
                        )
                        break
                else:
                    consecutive_fast_exits = 0

                if self._stop_evt.wait(2.0):
                    break
        finally:
            with self._lock:
                self._terminate_proc_locked()


_AUTO_AGENT_SUPERVISOR = _ManagedMcpAgentSupervisor()


def start_managed_mcp_agent() -> None:
    _AUTO_AGENT_SUPERVISOR.start_if_needed()


def stop_managed_mcp_agent() -> None:
    _AUTO_AGENT_SUPERVISOR.stop()
