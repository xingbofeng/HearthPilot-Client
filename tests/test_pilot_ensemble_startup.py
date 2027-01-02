"""Regression tests for HearthPilot ensemble cold startup responsiveness and CPU thread policy."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "desktop") not in sys.path:
    sys.path.insert(0, str(ROOT / "desktop"))

from hpc_sim_pilot import advisor_bridge
from hpc_sim_pilot.planner import HearthPilotPlanner


def _make_planner_with_slow_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    model_mode: str = "ensemble",
    device: str = "cpu",
    reports: list[str] | None = None,
):
    fake_ckpt = tmp_path / "best.pt"
    fake_ckpt.write_bytes(b"pt")
    fake_dll = tmp_path / "Experiment.dll"
    fake_dll.write_bytes(b"dll")
    fake_decks = tmp_path / "decks.json"
    fake_decks.write_text('{"打脸法": "AAECAf0EAAAAAAAAAAAAAAAA"}', encoding="utf-8")

    fake_paths = {
        "pilot_root": ROOT / "packages" / "hpc-sim-pilot" / "vendor" / "HearthPilot",
        "client_dir": ROOT / "packages" / "hpc-sim-pilot" / "vendor" / "HearthPilot" / "client",
        "exp_dir": ROOT / "packages" / "hpc-sim-pilot" / "vendor" / "HearthPilot" / "exp",
        "bridge_py": ROOT / "packages" / "hpc-sim-pilot" / "vendor" / "HearthPilot" / "exp" / "autostone_advisor_bridge.py",
        "worker_dll": fake_dll,
        "checkpoint": fake_ckpt,
        "decks_file": fake_decks,
        "dotnet_bin": "dotnet",
        "device": device,
        "ev_rerank_top": 4,
        "ev_prior_lambda": 0.002,
        "model_mode": model_mode,
        "bundle_work_root": tmp_path,
        "bundle_tokenizer": None,
        "official_bundle_supported": True,
        "official_bundle_ready": True,
    }

    monkeypatch.setattr("hpc_sim_pilot.planner.resolve_hearthpilot_paths", lambda **kwargs: dict(fake_paths))
    monkeypatch.setattr("hpc_sim_pilot.planner.ensure_hearthstone_logging", lambda *a, **kw: {})

    logs = reports if reports is not None else []
    planner = HearthPilotPlanner(
        strategy_key="hearthpilot:打脸法",
        device=device,
        report=logs.append,
    )
    return planner, logs


def test_warmup_does_not_block_reset_game_and_emits_cpu_ensemble_progress(tmp_path, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    stopped_clients: list[str] = []

    class FakeClient:
        ready_info = {"status": "ready", "device": "cpu"}

        def stop(self):
            stopped_clients.append("stopped")
            release.set()

    def fake_start_client(paths, device_override=None, *, on_client_created=None):
        client = FakeClient()
        if on_client_created is not None:
            on_client_created(client)
        entered.set()
        release.wait(timeout=5.0)
        return client

    planner, logs = _make_planner_with_slow_client(tmp_path, monkeypatch, model_mode="ensemble", device="cpu")
    monkeypatch.setattr(planner, "start_client", fake_start_client)

    assert planner.warmup_async() is True
    assert entered.wait(timeout=2.0), "warmup thread should enter start_client promptly"
    assert planner.is_warming_up is True

    # Main FSM thread calling reset_game() during cold startup MUST NOT block!
    t0 = time.monotonic()
    planner.reset_game()
    elapsed = time.monotonic() - t0
    assert elapsed < 0.3, f"reset_game() blocked for {elapsed:.2f}s while warmup was running"

    # Resident guardian must see warming state and suppress false log_stale
    from engine import resident as resident_mod
    from engine import state as state_mod

    prev_fsm = state_mod.CTRL.fsm
    try:
        state_mod.CTRL.fsm = SimpleNamespace(_decision_engine=planner)
        assert resident_mod._decision_engine_warming() is True
        assert resident_mod._log_age() is None
    finally:
        state_mod.CTRL.fsm = prev_fsm

    # Release warmup and verify completion logs + CPU ensemble notice
    release.set()
    client = planner._ensure_client()
    assert isinstance(client, FakeClient)
    assert planner.is_warming_up is False
    joined = "\n".join(logs)
    assert "正在加载推理引擎：官方 HearthPilot 冠军集成" in joined
    assert "当前未检测到 CUDA/MPS 加速" in joined
    assert "推理引擎已就绪" in joined


def test_cancel_startup_unblocks_waiting_caller_immediately(tmp_path, monkeypatch):
    entered = threading.Event()
    unblock = threading.Event()
    kill_called = threading.Event()

    class BlockingClient:
        ready_info = {"status": "ready", "device": "cpu"}

        def stop(self):
            kill_called.set()
            unblock.set()

    def fake_start_client(paths, device_override=None, *, on_client_created=None):
        client = BlockingClient()
        if on_client_created is not None:
            on_client_created(client)
        entered.set()
        unblock.wait(timeout=10.0)
        raise RuntimeError("Decision provider did not start: terminated")

    planner, _logs = _make_planner_with_slow_client(tmp_path, monkeypatch, model_mode="ensemble", device="cpu")
    monkeypatch.setattr(planner, "start_client", fake_start_client)

    assert planner.warmup_async() is True
    assert entered.wait(timeout=2.0)

    stop_flag = threading.Event()
    waiter_errors: list[Exception] = []

    def waiter():
        try:
            planner._ensure_client(stopped=stop_flag.is_set)
        except Exception as exc:
            waiter_errors.append(exc)

    wt = threading.Thread(target=waiter, daemon=True)
    wt.start()
    time.sleep(0.05)

    t0 = time.monotonic()
    stop_flag.set()
    planner.cancel_startup()
    wt.join(timeout=1.5)
    elapsed = time.monotonic() - t0

    assert not wt.is_alive(), "waiting caller did not exit after cancel_startup()"
    assert elapsed < 1.0
    assert kill_called.is_set(), "in-flight starting client should be stopped immediately"
    assert waiter_errors and "已取消" in str(waiter_errors[0])


def test_cpu_thread_policy_lifts_upstream_single_thread_cap(monkeypatch):
    monkeypatch.delenv("HPC_PILOT_CPU_THREADS", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    assert advisor_bridge.resolve_cpu_num_threads() == 8

    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    assert advisor_bridge.resolve_cpu_num_threads() == 4

    monkeypatch.setenv("HPC_PILOT_CPU_THREADS", "1")
    assert advisor_bridge.resolve_cpu_num_threads() == 1

    monkeypatch.setenv("HPC_PILOT_CPU_THREADS", "6")
    assert advisor_bridge.resolve_cpu_num_threads() == 6

    recorded: list[int] = []
    fake_torch = SimpleNamespace(set_num_threads=lambda n: recorded.append(int(n)))
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    target = advisor_bridge.install_cpu_thread_policy_patch()
    assert target == 6
    fake_torch.set_num_threads(1)
    fake_torch.set_num_threads(3)
    assert recorded == [6, 3]
