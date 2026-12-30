"""Desktop & operator host helpers for mounting SDK strategies and external plugins."""

from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from hpc_operator.paths import resolve_project_root, resolve_runtime_dir
from hpc_operator.runtime.agent_broker import (
    KNOWN_MCP_CLIENTS,
    InteractiveAgentStrategyProvider,
    get_agent_turn_broker,
)
from hpc_operator.runtime.bridge import ProtocolEngineBridge
from hpc_operator.runtime.runners import (
    MountedPluginRecord,
    PluginRegistryManager,
    SubprocessStrategyRunner,
)

SDK_STRATEGY_PREFIXES = ("rule:", "ext:", "http:", "agent:")
LIVE_AGENT_STRATEGY_KEY = "agent:interactive"

_REGISTRY_LOCK = threading.RLock()
_REGISTRY_SINGLETON: Optional[PluginRegistryManager] = None
_REGISTRY_HOME: Optional[Path] = None


def is_sdk_strategy_key(key: Optional[str]) -> bool:
    text = str(key or "").strip()
    if not text:
        return False
    return text.startswith(SDK_STRATEGY_PREFIXES)


def resolve_plugins_home() -> Path:
    env_dir = os.environ.get("HPC_PLUGINS_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (resolve_runtime_dir() / "plugins").resolve()


def get_plugin_registry() -> PluginRegistryManager:
    global _REGISTRY_SINGLETON, _REGISTRY_HOME
    target_home = resolve_plugins_home()
    with _REGISTRY_LOCK:
        if _REGISTRY_SINGLETON is None or _REGISTRY_HOME != target_home:
            _REGISTRY_SINGLETON = PluginRegistryManager(plugins_home=target_home)
            _REGISTRY_HOME = target_home
        return _REGISTRY_SINGLETON


def _builtin_rule_labels() -> dict[str, str]:
    try:
        from hpc_strategies import list_builtin_rule_strategies

        return list_builtin_rule_strategies()
    except Exception:
        return {}


def _create_builtin_rule(key: str):
    from hpc_strategies import create_builtin_strategy

    return create_builtin_strategy(key)


def is_live_agent_enabled() -> bool:
    return get_agent_turn_broker().is_enabled()


def set_live_agent_enabled(enabled: bool) -> bool:
    from hpc_operator.perception import config as cfg_mod

    flag = bool(enabled)
    cfg_mod.update_ui_config_keys({"live_agent_enabled": flag})
    broker = get_agent_turn_broker()
    # Clear explicit override so broker reflects persisted config (unless test explicitly overrode)
    broker._explicit_enabled = None
    if not flag:
        broker.reset()
    return broker.is_enabled()


def get_active_mcp_client() -> str:
    return get_agent_turn_broker().get_selected_client()


def get_active_mcp_client_label() -> str:
    cid = get_active_mcp_client()
    return KNOWN_MCP_CLIENTS.get(cid, "")


def set_active_mcp_client(client_id: str) -> str:
    from hpc_operator.perception import config as cfg_mod

    cid = str(client_id or "").strip().lower()
    if cid and cid not in KNOWN_MCP_CLIENTS:
        cid = ""
    cfg_mod.update_ui_config_keys({"active_mcp_client": cid})
    get_agent_turn_broker().set_selected_client(cid)
    return cid


def sdk_strategy_choices() -> dict[str, str]:
    choices: dict[str, str] = {}
    for key, label in _builtin_rule_labels().items():
        choices[key] = f"内置规则 · {label}"
    try:
        for rec in get_plugin_registry().list_plugins():
            if not rec.enabled:
                continue
            if rec.source_type == "http":
                choices[rec.key] = f"远程策略 · {rec.name}"
            else:
                ver = f" v{rec.version}" if rec.version else ""
                choices[rec.key] = f"外部策略 · {rec.name}{ver}"
    except Exception:
        pass
    active_lbl = get_active_mcp_client_label()
    choices[LIVE_AGENT_STRATEGY_KEY] = (
        f"Coding Agent · {active_lbl} 实时接管"
        if active_lbl
        else "Coding Agent · 本地 MCP 实时接管"
    )
    return choices


def sdk_strategy_metadata() -> dict[str, dict[str, Any]]:
    meta: dict[str, dict[str, Any]] = {}
    for key, label in _builtin_rule_labels().items():
        meta[key] = {"deck_code": "", "source_type": "builtin_rule", "clean_name": label}
    try:
        for rec in get_plugin_registry().list_plugins():
            if not rec.enabled:
                continue
            meta[rec.key] = {
                "deck_code": rec.deck_code or "",
                "deck_name": rec.deck_name or "",
                "source_type": rec.source_type,
                "location": rec.location,
                "version": rec.version,
                "timeout_ms": rec.timeout_ms,
                "clean_name": rec.name,
            }
    except Exception:
        pass
    active_lbl = get_active_mcp_client_label()
    meta[LIVE_AGENT_STRATEGY_KEY] = {
        "deck_code": "",
        "deck_name": "",
        "source_type": "live_agent",
        "clean_name": f"MCP · {active_lbl}" if active_lbl else "本地 MCP 步进操控",
    }
    return meta


def build_sdk_decision_engine(
    strategy_key: str,
    *,
    record_matches: bool = False,
    source_mode: str = "auto",
    sample_store: Any = None,
    report: Callable[[str], None] = print,
) -> ProtocolEngineBridge:
    key = str(strategy_key or "").strip()
    deck_name = ""
    deck_code = ""

    if key == LIVE_AGENT_STRATEGY_KEY or key.startswith("agent:"):
        mode_tag = "readonly" if source_mode == "readonly" else "actuate"
        provider = InteractiveAgentStrategyProvider(mode=mode_tag)
        active_lbl = get_active_mcp_client_label()
        deck_name = f"MCP · {active_lbl}" if active_lbl else "MCP 步进 Agent"
    elif key.startswith("rule:"):
        provider = _create_builtin_rule(key)
        deck_name = _builtin_rule_labels().get(key, key)
    elif key.startswith(("ext:", "http:")):
        reg = get_plugin_registry()
        rec = reg.get_plugin(key)
        if rec is None:
            raise KeyError(f"未找到外部策略插件: {key}")
        deck_name = rec.deck_name or rec.name
        deck_code = rec.deck_code or ""
        # Protocol v1.1 invariant: ZERO silent fallback_provider!
        provider = reg.create_provider(key, fallback_provider=None)
    else:
        raise KeyError(f"不支持的 SDK 策略标识: {key}")

    record_dir: Optional[Path] = None
    if record_matches:
        record_dir = resolve_runtime_dir() / "logs" / "sdk_trajectories"

    return ProtocolEngineBridge(
        provider,
        strategy_key=key,
        deck_name=deck_name,
        deck_code=deck_code,
        source_mode=source_mode,
        sample_store=sample_store,
        report=report,
        record_dir=record_dir,
    )


def import_zip_bytes(filename: str, raw_bytes: bytes) -> MountedPluginRecord:
    safe_suffix = ".zip" if not str(filename or "").endswith(".zip") else ""
    base_name = Path(filename or "strategy.zip").name + safe_suffix
    with tempfile.TemporaryDirectory(prefix="hpc_zip_") as tmp_dir:
        tmp_zip = Path(tmp_dir) / base_name
        tmp_zip.write_bytes(raw_bytes)
        return get_plugin_registry().import_zip_package(tmp_zip)


def resolve_eval_strategy_provider(spec: str):
    """Resolve `spec` (local dir / `ext:*` / `http:*` / `rule:*` / `hearthpilot:*` / `.pt` / `.pt2`) to `(StrategyProvider, canonical_id)`."""
    raw = str(spec or "").strip()
    if not raw:
        raise ValueError("缺少策略标识（支持本地目录、ext:*、rule:* 或 hearthpilot:<model_id>）")

    # 1. Local directory containing hpc.toml (or direct path to hpc.toml)
    cand_path = Path(raw).expanduser()
    if cand_path.is_file() and cand_path.name == "hpc.toml":
        cand_path = cand_path.parent
    if cand_path.is_dir() and (cand_path / "hpc.toml").is_file():
        runner = SubprocessStrategyRunner(cand_path, fallback_provider=None)
        return runner, runner.provider_id

    # 2. Built-in rule strategy
    if raw.startswith("rule:"):
        prov = _create_builtin_rule(raw)
        return prov, raw

    # 3. Mounted external / remote HTTP plugin
    if raw.startswith(("ext:", "http:")):
        reg = get_plugin_registry()
        rec = reg.get_plugin(raw)
        if rec is None:
            raise KeyError(f"未找到已挂载策略插件: {raw}")
        prov = reg.create_provider(raw, fallback_provider=None)
        return prov, raw

    # 4. HearthPilot checkpoint / model ID / official ensemble
    if (
        raw == "hearthpilot"
        or raw.startswith(("hearthpilot:", "official:"))
        or cand_path.suffix.lower() in (".pt", ".pt2")
    ):
        from hpc_sim_pilot.snapshot_provider import HearthPilotSnapshotProvider

        model_spec = raw.split(":", 1)[1].strip() if raw.startswith("hearthpilot:") else raw
        if model_spec in ("", "active", "auto"):
            model_spec = "active"
        prov = HearthPilotSnapshotProvider(model_spec=model_spec)
        return prov, prov.provider_id

    # Fallback check: maybe it's a managed training model_id (e.g. `run_...` or `imported_...`)
    try:
        from hpc_sim_pilot.snapshot_provider import HearthPilotSnapshotProvider

        prov = HearthPilotSnapshotProvider(model_spec=raw)
        return prov, prov.provider_id
    except Exception as exc:
        raise KeyError(f"无法解析策略标识 {raw!r}: {exc}") from exc


def discover_template_dir() -> str:
    cand = resolve_project_root() / "packages" / "hpc-strategy-template"
    if cand.is_dir() and (cand / "hpc.toml").is_file():
        return str(cand.resolve())
    return ""


def plugins_overview_payload() -> dict[str, Any]:
    plugins = [rec.to_dict() for rec in get_plugin_registry().list_plugins()]
    builtin_rules = [{"key": k, "label": lbl} for k, lbl in _builtin_rule_labels().items()]
    return {
        "ok": True,
        "plugins_home": str(get_plugin_registry().plugins_home),
        "template_dir": discover_template_dir(),
        "plugins": plugins,
        "builtin_rules": builtin_rules,
    }


class SdkReadOnlyAdvisor:
    """Read-only floating-overlay advisor for any SDK strategy (`rule:*`, `ext:*`, `http:*`)."""

    def __init__(
        self,
        root: Path,
        strategy: str,
        emit: Callable[[str], None],
    ) -> None:
        from hpc_operator.perception.log_state import LogState

        self.root = Path(root)
        self.strategy = strategy
        self.emit = emit
        self.match: Optional[dict[str, Any]] = None
        self.stopped = threading.Event()
        self._path: Optional[Path] = None
        self._offset: int = 0
        self._inode: Optional[int] = None
        self._state = LogState()
        self._bridge: Optional[ProtocolEngineBridge] = None
        self._decision: Any = None
        self._pending_key: Any = None
        self._pending_revision: int = 0
        self._last_choice_seq_logged: int = 0
        self._reports: list[str] = []
        self._opp_observer: Any = None

    def stop(self) -> None:
        self.stopped.set()

    def _finalize_current_sample(self) -> None:
        if self.match is None:
            return
        try:
            from hpc_operator.telemetry.sample_library import finalize_live_match

            st = self._state
            won = None
            conceded = False
            result = "INCOMPLETE"
            if getattr(st, "is_end", False) and getattr(st, "my_entity", None) is not None:
                play_st = str(st.my_entity.query_tag("PLAYSTATE") or "").upper()
                if play_st == "WON":
                    won = True
                    result = "WON"
                elif play_st == "CONCEDED":
                    won = False
                    conceded = True
                    result = "CONCEDED"
                elif play_st in ("LOST", "TIED"):
                    won = False
                    result = "LOST"
                else:
                    won = False
                    result = "LOST"
            finalize_live_match(
                won=won,
                conceded=conceded,
                result=result,
                source_mode="readonly",
                log_state=st,
            )
            if result != "INCOMPLETE":
                get_agent_turn_broker().notify_match_end(won=won, result=result)
        except Exception:
            pass

    def close(self) -> None:
        self._finalize_current_sample()
        if self._bridge is not None:
            self._bridge.close()
        self._bridge = None
        self._path = None
        self._decision = None
        self._pending_key = None
        self._pending_revision = 0
        self._last_choice_seq_logged = 0
        self.match = None

    def _read(self, path: Path) -> None:
        from hpc_operator.perception import log_op
        from hpc_operator.perception.log_state import LogState, update_state
        from hpc_operator.perception.power_log import find_last_create_game_offset

        stat = path.stat()
        if path != self._path or stat.st_ino != self._inode or stat.st_size < self._offset:
            self.close()
            self._state = LogState()
            self._bridge = build_sdk_decision_engine(
                self.strategy, source_mode="readonly", report=self._reports.append
            )
            initial_offset = 0
            fast_off = find_last_create_game_offset(path)
            if fast_off is not None and fast_off > 0:
                initial_offset = fast_off
            elif stat.st_size > 4 * 1024 * 1024:
                initial_offset = stat.st_size
            self._path, self._inode, self._offset = path, stat.st_ino, initial_offset
        if stat.st_size == self._offset:
            return
        with path.open("rb") as fh:
            fh.seek(self._offset)
            data = fh.read()
        end = data.rfind(b"\n") + 1
        if not end:
            return
        self._offset += end
        start = data.rfind(b"GameState.DebugPrintPower() - CREATE_GAME", 0, end)
        start = data.rfind(b"\n", 0, start) + 1 if start >= 0 else 0
        if start > 0 and self.match is not None:
            prev_tail = data[:start].decode("utf-8", errors="replace").splitlines()
            for pline in prev_tail:
                prec = log_op.parse_line(pline)
                if prec is not None:
                    update_state(self._state, prec)
        lines = data[start:end].decode("utf-8", errors="replace").splitlines()
        if start or any(line.endswith(" - CREATE_GAME") for line in lines):
            self._finalize_current_sample()
        for line in lines:
            rec = log_op.parse_line(line)
            if rec is not None:
                try:
                    if self._opp_observer is None:
                        from hpc_operator.telemetry.sample_library import (
                            OpponentActionObserver,
                            record_opponent_step,
                        )

                        self._opp_observer = OpponentActionObserver(
                            on_action=lambda ev: record_opponent_step(event=ev, source_mode="readonly")
                        )
                    self._opp_observer.observe_before_update(self._state, rec)
                except Exception:
                    pass
                update_state(self._state, rec)
        if start or any(line.endswith(" - CREATE_GAME") for line in lines):
            self.match = None
            self._decision = None
            self._pending_key = None
            self._pending_revision = 0
            self._last_choice_seq_logged = 0
            if self._bridge is not None:
                self._bridge.reset_game()

    @staticmethod
    def _decision_key(state: Any, snap: Any, *, turn: int, mulligan: bool, ours: bool) -> Any:
        step = str(getattr(state, "game_step", "") or "").upper()
        choice_pending = bool(
            getattr(state, "general_choice_pending", False)
            or getattr(snap, "discover_choice_pending", False)
        )
        has_choice = bool(
            getattr(state, "discover_choice_count", None)
            or getattr(state, "general_choice_cards", None)
        )
        if mulligan:
            if bool(getattr(state, "is_my_mulligan_done", False)):
                return (
                    "mulligan_done",
                    turn,
                    getattr(state, "game_generation", 0),
                )
            hand = getattr(snap, "my_hand_cards", ()) or ()
            if not hand:
                return None
            return (
                "mulligan",
                turn,
                getattr(state, "game_generation", 0),
                tuple((getattr(c, "entity_id", None), getattr(c, "card_id", "")) for c in hand),
            )
        if not ours and not has_choice and not choice_pending:
            return None
        if not has_choice and not choice_pending and step and step not in ("MAIN_ACTION",):
            return None
        if choice_pending and not has_choice:
            return (
                "choice_pending",
                turn,
                getattr(state, "game_generation", 0),
                getattr(state, "general_choice_id", None),
            )
        hand_sig = tuple(
            (getattr(c, "entity_id", None), getattr(c, "card_id", ""), int(getattr(c, "current_cost", 0) or 0))
            for c in (getattr(snap, "my_hand_cards", ()) or ())
        )
        my_minions_sig = tuple(
            (
                getattr(m, "entity_id", None),
                getattr(m, "card_id", ""),
                int(getattr(m, "attack", 0) or 0),
                int(getattr(m, "health", 0) or 0),
                int(getattr(m, "damage", 0) or 0),
                bool(getattr(m, "can_attack_minion", False)),
                bool(getattr(m, "can_beat_face", False)),
                bool(getattr(m, "exhausted", False)),
                int(getattr(m, "num_attacks_this_turn", 0) or 0),
                bool(getattr(m, "frozen", False)),
                int(getattr(m, "dormant", 0) or 0),
                bool(getattr(m, "taunt", False)),
                bool(getattr(m, "divine_shield", False)),
                int(getattr(m, "ability_uses_turn", 0) or 0),
                int(getattr(m, "zone_pos", 0) or 0),
            )
            for m in (getattr(snap, "my_minions", ()) or ())
        )
        my_locs_sig = tuple(
            (
                getattr(loc, "entity_id", None),
                getattr(loc, "card_id", ""),
                int(getattr(loc, "durability", 0) or 0),
                bool(getattr(loc, "can_activate", False)),
                bool(getattr(loc, "exhausted", False)),
                int(getattr(loc, "zone_pos", 0) or 0),
            )
            for loc in (getattr(snap, "my_locations", ()) or ())
        )
        opp_minions_sig = tuple(
            (
                getattr(m, "entity_id", None),
                getattr(m, "card_id", ""),
                int(getattr(m, "attack", 0) or 0),
                int(getattr(m, "health", 0) or 0),
                int(getattr(m, "damage", 0) or 0),
                bool(getattr(m, "taunt", False)),
                bool(getattr(m, "divine_shield", False)),
                bool(getattr(m, "stealth", False)),
                bool(getattr(m, "immune", False)),
                bool(getattr(m, "frozen", False)),
                int(getattr(m, "dormant", 0) or 0),
                int(getattr(m, "zone_pos", 0) or 0),
            )
            for m in (getattr(snap, "oppo_minions", ()) or ())
        )
        my_hero = getattr(snap, "my_hero", None)
        opp_hero = getattr(snap, "oppo_hero", None)
        my_wp = getattr(snap, "my_weapon", None)
        hp = getattr(snap, "my_hero_power", None)
        choice_cards = tuple(sorted((getattr(snap, "general_choice_cards", None) or {}).items()))
        my_hero_sig = (
            (
                int(getattr(my_hero, "health", 0) or 0),
                int(getattr(my_hero, "damage", 0) or 0),
                int(getattr(my_hero, "armor", 0) or 0),
                int(getattr(my_hero, "attack", 0) or 0),
                bool(getattr(my_hero, "exhausted", True)),
                bool(getattr(my_hero, "frozen", False)),
            )
            if my_hero
            else None
        )
        opp_hero_sig = (
            (
                int(getattr(opp_hero, "health", 0) or 0),
                int(getattr(opp_hero, "damage", 0) or 0),
                int(getattr(opp_hero, "armor", 0) or 0),
                bool(getattr(opp_hero, "immune", False)),
                bool(getattr(opp_hero, "stealth", False)),
            )
            if opp_hero
            else None
        )
        my_wp_sig = (
            (
                getattr(my_wp, "entity_id", None),
                getattr(my_wp, "card_id", ""),
                int(getattr(my_wp, "attack", 0) or 0),
                int(getattr(my_wp, "durability", 0) or 0),
                int(getattr(my_wp, "damage", 0) or 0),
            )
            if my_wp
            else None
        )
        hp_sig = (
            (
                getattr(hp, "entity_id", None),
                getattr(hp, "card_id", ""),
                bool(getattr(hp, "exhausted", True)),
                int(getattr(hp, "current_cost", 2) or 2),
            )
            if hp
            else None
        )
        secrets_sig = (
            tuple(getattr(s, "card_id", s) for s in (getattr(snap, "my_secrets", ()) or ())),
            len(getattr(snap, "oppo_secrets", ()) or ()),
        )
        mana_sig = (
            int(getattr(snap, "my_last_mana", 0) or 0),
            int(getattr(snap, "my_total_mana", 0) or 0),
            int(getattr(snap, "my_used_mana", 0) or 0),
            int(getattr(snap, "my_temp_mana", 0) or 0),
        )
        return (
            "choice" if has_choice else "main",
            turn,
            getattr(state, "game_generation", 0),
            getattr(state, "reset_count", 0),
            getattr(state, "general_choice_seq", 0) if has_choice else 0,
            getattr(state, "general_choice_id", None) if has_choice else None,
            choice_cards,
            mana_sig,
            hand_sig,
            my_minions_sig,
            my_locs_sig,
            opp_minions_sig,
            my_hero_sig,
            opp_hero_sig,
            my_wp_sig,
            hp_sig,
            secrets_sig,
        )

    def poll(self) -> None:
        import time as _time
        from hpc_operator.perception.power_log import find_latest_power_log
        from hpc_operator.perception.strategy import StrategyState

        path = find_latest_power_log(self.root)
        if not path:
            self.close()
            return
        self._read(path)
        state = self._state
        if not state.available or not state.my_entity_id or state.is_end:
            if self.match is not None:
                self._finalize_current_sample()
            self.match = None
            self._decision = None
            self._pending_key = None
            self._pending_revision = 0
            return
        turn = state.game_num_turns_in_play
        mulligan = state.game_step == "BEGIN_MULLIGAN"
        ours = state.is_my_turn
        previous = self.match or {}
        snap = StrategyState(state)
        key = self._decision_key(state, snap, turn=turn, mulligan=mulligan, ours=ours)
        phase_changed = (
            turn != previous.get("turn")
            or ours != previous.get("our_turn")
            or mulligan != previous.get("mulligan")
        )
        if phase_changed:
            self._decision = None
            self._pending_key = None
            self._pending_revision = 0
        had_turn_decision = (not phase_changed) and (self._decision is not None)
        changed = key != self._decision or phase_changed

        if not changed:
            next_rec = previous.get("recommendation")
        elif (
            had_turn_decision
            and isinstance(key, tuple)
            and (ours or mulligan or str(key[0]).startswith("choice"))
        ):
            next_rec = (
                "[策略推荐] 换牌决策：已确认起手换牌，等待对手完成换牌…"
                if key[0] == "mulligan_done"
                else f"[策略推荐] T{turn} 当前推荐：已确认操作，正在分析下一步…"
            )
        else:
            next_rec = None

        self.match = {
            "id": previous.get("id") or str(_time.monotonic_ns()),
            "started": previous.get("started") or _time.time(),
            "turn": turn,
            "our_turn": ours,
            "mulligan": mulligan,
            "recommendation": next_rec,
        }
        if turn != previous.get("turn") or ours != previous.get("our_turn"):
            self.emit("起手换牌" if mulligan else ("我方回合开始" if ours else "对手回合开始"))
        if key is None:
            self._decision = None
            self._pending_key = None
            self._pending_revision = 0
            if not ours and not mulligan:
                if self.strategy.startswith("agent:"):
                    get_agent_turn_broker().notify_turn_progress(
                        phase=str(state.game_step or "MAIN_ACTION"),
                        turn=turn,
                        is_my_turn=False,
                    )
            return
        if not changed or self.stopped.is_set() or self._bridge is None:
            return
        if isinstance(key, tuple) and key[0] == "mulligan_done":
            self._decision = key
            self._pending_key = None
            self._pending_revision = 0
            if not self.match.get("recommendation"):
                self.match = {
                    **self.match,
                    "recommendation": "[策略推荐] 换牌决策：已确认起手换牌，等待对手完成换牌…",
                }
            return

        # Coalesce the ~15-40ms gap between GameState BLOCK_START and post-action
        # DebugPrintOptions / DebugPrintEntityChoices so we never send stale pre-action
        # options or a premature MAIN_ACTION frame right before a Discover modal opens.
        opts_seq = int(getattr(state, "power_options_seq", 0) or 0)
        last_act_opts_seq = int(getattr(state, "_last_action_options_seq", -1))
        gs_age = _time.monotonic() - float(getattr(state, "_gs_anim_last_at", 0.0) or 0.0)
        waiting_post_action_options = (
            isinstance(key, tuple)
            and key[0] == "main"
            and opts_seq > 0
            and opts_seq == last_act_opts_seq
            and 0.0 <= gs_age < 0.45
        )
        if (isinstance(key, tuple) and key[0] == "choice_pending") or waiting_post_action_options:
            if not self.match.get("recommendation"):
                self.match = {
                    **self.match,
                    "recommendation": f"[策略推荐] T{turn} 当前推荐：已确认操作，正在分析下一步…",
                }
            return

        if isinstance(key, tuple) and key[0] == "choice":
            cseq = int(getattr(state, "general_choice_seq", 0) or 0)
            if cseq and cseq != self._last_choice_seq_logged:
                self._last_choice_seq_logged = cseq
                self.emit("触发发现/技能选择")

        # Pin `log_revision` per semantic board `_decision_key` so cosmetic Power.log tag updates
        # (e.g. PET_EVENT_ID / hover metadata) never churn `decision_token` while an MCP Agent thinks,
        # while any genuine player move (`key` changing) immediately advances revision & token.
        if key != self._pending_key:
            self._pending_key = key
            self._pending_revision = int(getattr(state, "revision", 0) or 0)
        snap.log_revision = self._pending_revision

        self._reports.clear()
        if mulligan:
            slots = self._bridge.choose_mulligan(snap)
            if slots is None:
                if self._bridge.last_pending_agent and not self.match.get("recommendation"):
                    self.match = {**self.match, "recommendation": "[策略推荐] 换牌决策：正在推理起手换牌…"}
                return
            rep = "、".join(f"{i + 1}号位" for i in slots)
            fallback = "替换 " + rep if slots else "全部保留"
        else:
            actions, _ = self._bridge.plan(snap, 0, stopped=self.stopped.is_set)
            if not actions:
                if self._bridge.consume_concede_request():
                    fallback = "建议认输"
                elif self._bridge.last_pending_agent or self._bridge.is_waiting_animation:
                    if not self.match.get("recommendation"):
                        self.match = {
                            **self.match,
                            "recommendation": f"[策略推荐] T{turn} 当前推荐：正在推理本回合打法…",
                        }
                    return
                else:
                    self._read(path)
                    if self._state.available and not self._state.is_end:
                        fresh_snap = StrategyState(self._state)
                        fresh_key = self._decision_key(
                            self._state,
                            fresh_snap,
                            turn=self._state.game_num_turns_in_play,
                            mulligan=(self._state.game_step == "BEGIN_MULLIGAN"),
                            ours=self._state.is_my_turn,
                        )
                        if fresh_key == key:
                            self._decision = key
                            self._pending_key = None
                    return
            else:
                fallback = actions[0].raw_instruction
        if self.stopped.is_set():
            return
        match = self.match
        self._read(path)
        if self.match is not match or not self._state.available or self._state.is_end:
            if not self._state.available or self._state.is_end:
               self.match = None
            return
        fresh_snap = StrategyState(self._state)
        fresh_key = self._decision_key(
            self._state,
            fresh_snap,
            turn=self._state.game_num_turns_in_play,
            mulligan=(self._state.game_step == "BEGIN_MULLIGAN"),
            ours=self._state.is_my_turn,
        )
        if fresh_key != key:
            return
        text = self._reports[-1] if self._reports else f"[策略推荐] T{turn} 推荐：{fallback}"
        text = text.replace("当前执行：", "当前推荐：")
        self._decision = key
        self._pending_key = None
        self.match = {**match, "recommendation": text}
        self.emit(text)
