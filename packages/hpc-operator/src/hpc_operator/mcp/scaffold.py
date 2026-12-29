"""Strategy scaffolding generator (`rule` and zero-dependency `llm` templates) for `hpc-protocol v1.1`."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from hpc_protocol import ManifestValidationError, ProtocolActionError, load_manifest

_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")

_RULE_STRATEGY_PY = '''"""Custom rule/search `StrategyProvider` implementing `hpc-protocol v1.1`."""

from __future__ import annotations

from hpc_protocol import (
    DecisionSubmission,
    DecisionTrace,
    GameAction,
    GameObservation,
    StrategyProvider,
)


class CustomPolicyStrategy(StrategyProvider):
    """Readable starter policy runnable in FasterStone SimEnv, Hard-Case Benchmark, and LiveEnv."""

    provider_id = "__STRATEGY_ID__"

    def decide(self, obs: GameObservation) -> DecisionTrace:
        if obs.phase == "MULLIGAN":
            hand = obs.me.hand if obs.me else ()
            keep = tuple(c.slot for c in hand if c.is_coin or c.cost <= 2)
            replace = tuple(c.slot for c in hand if c.slot not in keep)
            return DecisionTrace(
                action=GameAction.keep_mulligan(keep, replace_slots=replace),
                winrate=0.5,
                reason="保留低费前期节奏牌",
                provider_id=self.provider_id,
            )

        if obs.phase == "CHOICE":
            first = obs.choice_options[0] if obs.choice_options else None
            return DecisionTrace(
                action=GameAction.choose_option(0, choice_card_id=first.card_id if first else ""),
                reason=f"选择首项 ({first.name_zh or first.card_id})" if first else "选择首项",
                provider_id=self.provider_id,
            )

        if obs.phase == "TIMELINE":
            return DecisionTrace(
                action=GameAction(type="TIMELINE_DECISION", keep_timeline=True),
                reason="维持当前时间线",
                provider_id=self.provider_id,
            )

        legal = obs.legal_actions or ()
        if not legal:
            return DecisionTrace(action=GameAction.end_turn(), reason="无可用动作", provider_id=self.provider_id)

        # Score each legal action from `obs.legal_actions` and select via `DecisionSubmission`
        best_idx = len(legal) - 1
        best_score = -1.0
        for idx, act in enumerate(legal):
            score = 0.0
            if act.type == "ATTACK" and act.target and act.target.zone == "ENEMY_HERO":
                score = 8.0
            elif act.type in ("PLAY_CARD", "ACTIVATE_OBJECT", "LAUNCH_STARSHIP"):
                score = 6.0
            elif act.type == "ATTACK":
                score = 5.0
            elif act.type == "USE_HERO_POWER":
                score = 3.0
            elif act.type == "END_TURN":
                score = 0.1
            if score > best_score:
                best_score = score
                best_idx = idx

        return DecisionSubmission(
            action_index=best_idx,
            winrate=0.52,
            reason=f"策略选择: {legal[best_idx].summary()}",
            provider_id=self.provider_id,
        ).resolve_trace(obs)
'''

_LLM_STRATEGY_PY = '''"""Zero-dependency OpenAI / DeepSeek / Ollama compatible LLM `StrategyProvider` (`hpc-protocol v1.1`).

Environment variables:
- `HPC_LLM_API_BASE` : e.g. `http://127.0.0.1:11434/v1` (Ollama) or `https://api.deepseek.com/v1`
- `HPC_LLM_API_KEY`  : API key (optional for local Ollama)
- `HPC_LLM_MODEL`    : e.g. `qwen2.5:14b`, `deepseek-chat`, `gpt-4o-mini`
"""

from __future__ import annotations

import http.client
import json
import os
import urllib.parse
from typing import Any

from hpc_protocol import (
    DecisionSubmission,
    DecisionTrace,
    GameObservation,
    StrategyProvider,
)

SYSTEM_PROMPT = (
    "你是一名严谨的《炉石传说》博弈推理智能体。请根据输入的紧凑盘面 JSON 与 legal_actions_menu，"
    "严格只输出一个 JSON 对象：{\\"action_index\\": <整数下标>, \\"winrate\\": <0到1浮点数>, \\"reason\\": \\"<一句话战术依据>\\"}。"
    "action_index 必须是 legal_actions_menu 中存在的 index。"
)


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


class OpenAICompatibleLlmStrategy(StrategyProvider):
    """Calls an OpenAI-compatible `/chat/completions` endpoint with zero silent bot fallback."""

    provider_id = "__STRATEGY_ID__"

    def __init__(self) -> None:
        self.api_base = os.environ.get("HPC_LLM_API_BASE", "http://127.0.0.1:11434/v1").rstrip("/")
        self.api_key = os.environ.get("HPC_LLM_API_KEY", "").strip()
        self.model = os.environ.get("HPC_LLM_MODEL", "qwen2.5:7b").strip()
        self.timeout_sec = float(os.environ.get("HPC_LLM_TIMEOUT_SEC", "12.0"))
        raw_no_think = os.environ.get("HPC_LLM_DISABLE_THINKING", "").strip().lower()
        self.disable_thinking = (
            raw_no_think in ("1", "true", "yes")
            if raw_no_think
            else ("deepseek" in self.model.lower() and "r1" not in self.model.lower())
        )
        self._conn: http.client.HTTPConnection | None = None
        self._conn_key: tuple[str, str, int] | None = None

    def _post_chat_completions(self, body_bytes: bytes, headers: dict[str, str]) -> dict[str, Any]:
        parsed = urllib.parse.urlsplit(f"{self.api_base}/chat/completions")
        scheme = (parsed.scheme or "https").lower()
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        ckey = (scheme, host, port)

        for attempt in range(2):
            if self._conn is None or self._conn_key != ckey:
                cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
                self._conn = cls(host, port, timeout=self.timeout_sec)
                self._conn_key = ckey
            try:
                self._conn.request("POST", path, body=body_bytes, headers=headers)
                resp = self._conn.getresponse()
                raw = resp.read().decode("utf-8", errors="replace")
                if resp.status >= 500 and attempt == 0:
                    raise OSError(f"HTTP {resp.status}: {raw[:120]}")
                if resp.status >= 400:
                    raise RuntimeError(f"LLM HTTP {resp.status}: {raw[:200]}")
                return json.loads(raw)
            except (OSError, http.client.HTTPException):
                try:
                    if self._conn is not None:
                        self._conn.close()
                except Exception:
                    pass
                self._conn = None
                if attempt == 1:
                    raise
        raise RuntimeError("LLM 请求重试耗尽")

    def decide(self, obs: GameObservation) -> DecisionTrace:
        if len(obs.legal_actions) == 1:
            only = obs.legal_actions[0]
            reason_zh = "当前无其他可执行动作，直接结束回合" if only.type == "END_TURN" else f"执行唯一合法动作：{only.summary()}"
            return DecisionSubmission(action_index=0, reason=reason_zh, provider_id=self.provider_id).resolve_trace(obs)

        compact = obs.to_compact_prompt_view(include_card_text=True)
        body: dict[str, Any] = {
            "model": self.model,
            "temperature": 0.1,
            "max_tokens": 512,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(compact, ensure_ascii=False)},
            ],
        }
        if self.disable_thinking:
            body["thinking"] = {"type": "disabled"}
        headers = {
            "Content-Type": "application/json",
            "Connection": "keep-alive",
            "User-Agent": "HPC-SDK/1.1",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload = self._post_chat_completions(json.dumps(body, ensure_ascii=False).encode("utf-8"), headers)
        msg = payload["choices"][0]["message"]
        content = str(msg.get("content") or msg.get("reasoning_content") or "")
        decision_obj = _extract_json_object(content)
        return DecisionSubmission(
            action_index=int(decision_obj["action_index"]),
            winrate=float(decision_obj["winrate"]) if decision_obj.get("winrate") is not None else None,
            reason=str(decision_obj.get("reason") or ""),
            provider_id=self.provider_id,
        ).resolve_trace(obs)
'''


def scaffold_strategy_project(
    *,
    target_dir: str | Path,
    strategy_id: str,
    name: str = "",
    template: str = "rule",
    default_deck: str = "",
) -> dict[str, Any]:
    """Create a complete `hpc.toml` strategy directory (`rule` or `llm`)."""
    sid = str(strategy_id or "").strip()
    if not sid or not _ID_RE.match(sid):
        raise ProtocolActionError(
            "MANIFEST_INVALID",
            f"strategy_id 无效 ({sid!r})，仅允许字母/数字/._-，长度 1-64",
        )
    tmpl = str(template or "rule").strip().lower()
    if tmpl not in ("rule", "llm"):
        raise ProtocolActionError(
            "MANIFEST_INVALID",
            f"不支持的策略模板类型: {tmpl!r}（可选 'rule' 或 'llm'）",
        )

    display_name = str(name or sid).strip()
    deck_str = str(default_deck or "").strip()
    root = Path(target_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    entrypoint = (
        "strategy:OpenAICompatibleLlmStrategy"
        if tmpl == "llm"
        else "strategy:CustomPolicyStrategy"
    )
    timeout_ms = 15000 if tmpl == "llm" else 4000

    toml_text = (
        "[strategy]\n"
        f'id = "{sid}"\n'
        f'name = "{display_name}"\n'
        'version = "0.1.0"\n'
        f'entrypoint = "{entrypoint}"\n'
        'transport = "subprocess"\n'
        'supported_formats = ["STANDARD", "WILD", "ARENA"]\n'
        'modes = ["advise", "actuate", "record"]\n'
        f"timeout_ms = {timeout_ms}\n"
        f'default_deck = "{deck_str}"\n'
    )
    manifest_path = root / "hpc.toml"
    manifest_path.write_text(toml_text, encoding="utf-8")

    code_body = (
        _LLM_STRATEGY_PY.replace("__STRATEGY_ID__", sid)
        if tmpl == "llm"
        else _RULE_STRATEGY_PY.replace("__STRATEGY_ID__", sid)
    )
    strat_path = root / "strategy.py"
    strat_path.write_text(code_body, encoding="utf-8")

    readme_path = root / "README.md"
    readme_path.write_text(
        f"# {display_name} (`{sid}`)\n\n"
        f"- 协议版本：`hpc-protocol v1.1`（模板：`{tmpl}`）\n"
        "- 干跑验证：`uv run hpc inspect-plugin .`\n",
        encoding="utf-8",
    )

    try:
        load_manifest(root)
    except ManifestValidationError as exc:
        raise ProtocolActionError("MANIFEST_INVALID", str(exc)) from exc

    return {
        "ok": True,
        "root_dir": str(root),
        "manifest_path": str(manifest_path),
        "template": tmpl,
        "files_created": [str(manifest_path), str(strat_path), str(readme_path)],
    }
