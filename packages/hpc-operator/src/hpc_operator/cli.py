"""Unified `hpc` CLI combining SDK tools (`play`, `inspect-plugin`, `replay-log`, `safe-port`) and `hsctl`."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Optional

from hpc_protocol import load_manifest
from hpc_protocol.worker import main as worker_main

from . import hsctl_cli
from .perception import log_op
from .perception.log_state import LogState, update_state
from .perception.observation_adapter import observation_from_strategy_state
from .perception.strategy import StrategyState
from .runtime.live_env import HearthstoneLiveEnv
from .runtime.runners import SubprocessStrategyRunner
from .safe_ports import pick_safe_port


def replay_power_log_file(log_path: str | Path) -> dict:
    """Parse a real `Power.log` file through migrated `LogState` into canonical `GameObservation`."""
    p = Path(log_path).expanduser().resolve()
    state = LogState()
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        rec = log_op.parse_line(line)
        if rec is not None:
            update_state(state, rec)
    snap = StrategyState(state)
    snap.log_revision = state.revision
    obs = observation_from_strategy_state(snap, include_card_text=False)
    return obs.to_compact_prompt_view(include_card_text=False)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="hpc", description="HearthPilot-Client Open Operator SDK CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_inspect = sub.add_parser("inspect-plugin", help="Validate and inspect hpc.toml metadata")
    p_inspect.add_argument("path", type=str)

    p_port = sub.add_parser("safe-port", help="Allocate a Chromium-safe localhost port")
    p_port.add_argument("--preferred", type=int, default=8765)

    p_replay = sub.add_parser("replay-log", help="Replay a real Power.log file into GameObservation JSON")
    p_replay.add_argument("log_path", type=str)

    p_worker = sub.add_parser("run-worker", help="Run isolated StrategyProvider JSON-Lines stdio worker")
    p_worker.add_argument("--strategy-dir", type=str, required=True)

    p_mcp = sub.add_parser("mcp", help="Run portless stdio MCP JSON-RPC 2.0 server for Coding Agents")

    p_play = sub.add_parser("play", help="Run a strategy on live Power.log (advise / actuate / record)")
    p_play.add_argument("--strategy", type=str, required=True, help="Strategy dir containing hpc.toml or built-in key like rule:tempo")
    p_play.add_argument("--mode", choices=["advise", "actuate", "record"], default="advise")
    p_play.add_argument("--log-root", type=str, default="")
    p_play.add_argument("--max-steps", type=int, default=0, help="Stop after N decisions (0 = unlimited)")

    p_ctl = sub.add_parser("ctl", help="Forward arguments to hsctl console CLI")
    p_ctl.add_argument("ctl_args", nargs=argparse.REMAINDER)

    args = parser.parse_args(argv)
    if args.cmd == "inspect-plugin":
        manifest = load_manifest(args.path)
        print(json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "safe-port":
        print(pick_safe_port(preferred=args.preferred))
        return 0
    if args.cmd == "replay-log":
        print(json.dumps(replay_power_log_file(args.log_path), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "run-worker":
        return worker_main(["--strategy-dir", args.strategy_dir])
    if args.cmd == "mcp":
        from .mcp.server import run_mcp_stdio_server

        return run_mcp_stdio_server()
    if args.cmd == "ctl":
        return int(hsctl_cli.main(args.ctl_args) or 0)
    if args.cmd == "play":
        from hpc_operator.perception import config

        log_root = args.log_root or config.log_root()
        if args.strategy.startswith("rule:"):
            from hpc_strategies import create_builtin_strategy

            provider = create_builtin_strategy(args.strategy)
        else:
            provider = SubprocessStrategyRunner(args.strategy)
        env = HearthstoneLiveEnv(mode=args.mode, log_root=log_root)
        steps = 0
        try:
            provider.on_load()
            while args.max_steps <= 0 or steps < args.max_steps:
                trace, info = env.run_single_step(provider)
                if trace is not None:
                    steps += 1
                    print(f"[hpc {args.mode}] #{steps}: {trace.action.summary()} | {trace.reason}")
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            provider.close()
            env.close()
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
