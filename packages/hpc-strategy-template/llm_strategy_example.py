"""Zero-dependency OpenAI / DeepSeek / Ollama compatible LLM `StrategyProvider` reference example.

Can be mounted directly or scaffolded via `hpc mcp` (`hpc_strategy_scaffold --template llm`).
Configure via environment variables:
  export HPC_LLM_API_BASE="http://127.0.0.1:11434/v1"   # or https://api.deepseek.com/v1
  export HPC_LLM_API_KEY="sk-..."                       # optional for local Ollama
  export HPC_LLM_MODEL="qwen2.5:14b"                    # or deepseek-chat / gpt-4o-mini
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
    "严格只输出一个 JSON 对象：{\"action_index\": <整数下标>, \"winrate\": <0到1浮点数>, \"reason\": \"<一句话战术依据>\"}。"
    "action_index 必须是 legal_actions_menu 中存在的 index。"
)


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("LLM 未返回有效的 JSON 对象")
    return parsed


class OpenAICompatibleLlmStrategy(StrategyProvider):
    """Reference LLM `StrategyProvider` with strict protocol validation and zero silent fallback."""

    provider_id = "community.llm-openai-compatible"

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
