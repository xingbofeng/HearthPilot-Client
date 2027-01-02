from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import pytest

from hpc_sim_pilot import hardware, training_service

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_engine_modal_hides_horizontal_overflow() -> None:
    modal_tsx = (
        REPO_ROOT / "frontend" / "src" / "components" / "HearthPilotEngineModal.tsx"
    ).read_text(encoding="utf-8")
    assert "overflowX: 'hidden'" in modal_tsx


def test_importing_training_service_does_not_import_torch() -> None:
    pkg_srcs = [str(p) for p in sorted((REPO_ROOT / "packages").glob("*/src")) if p.is_dir()]
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [*pkg_srcs, *[p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]]
    )
    code = (
        "import json, sys\n"
        "import hpc_sim_pilot._training_metadata\n"
        "import hpc_sim_pilot.training_service\n"
        "print(json.dumps({'torch_loaded': 'torch' in sys.modules}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["torch_loaded"] is False


def test_torch_subprocess_probe_singleflight_and_invalidation(monkeypatch: pytest.MonkeyPatch) -> None:
    hardware.invalidate_torch_probe_cache()
    entered = threading.Event()
    release = threading.Event()
    call_count = 0
    count_lock = threading.Lock()

    def fake_run(cmd, **kwargs):
        nonlocal call_count
        with count_lock:
            call_count += 1
        entered.set()
        assert release.wait(timeout=5.0)
        out = json.dumps(
            {
                "torch_ok": True,
                "torch_version": "2.15.0+cpu",
                "torch_cuda_version": "",
                "cuda_ok": False,
                "mps_ok": False,
                "bf16_ok": False,
                "gpu_name": "",
                "gpu_vram_mb": 0,
            }
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

    monkeypatch.setattr(hardware.subprocess, "run", fake_run)
    fake_exe = "/fake/python-issue21"

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [
                pool.submit(hardware.probe_torch_runtime_subprocess, fake_exe)
                for _ in range(8)
            ]
            assert entered.wait(timeout=2.0)
            time.sleep(0.05)
            release.set()
            results = [f.result(timeout=5.0) for f in futures]

        assert call_count == 1
        for res in results:
            assert res["torch_ok"] is True
            assert res["torch_version"] == "2.15.0+cpu"

        # Subsequent call hits cache without spawning subprocess
        cached = hardware.probe_torch_runtime_subprocess(fake_exe)
        assert cached["torch_ok"] is True
        assert call_count == 1

        # Invalidation forces exactly one new subprocess probe
        hardware.invalidate_torch_probe_cache()
        _ = hardware.probe_torch_runtime_subprocess(fake_exe)
        assert call_count == 2
    finally:
        hardware.invalidate_torch_probe_cache()


def test_probe_torch_runtime_subprocess_does_not_poison_cache_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hardware.invalidate_torch_probe_cache()
    calls = 0

    def flaky_run(cmd, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=45)
        out = json.dumps(
            {
                "torch_ok": True,
                "torch_version": "2.6.0+cu124",
                "torch_cuda_version": "12.4",
                "cuda_ok": True,
                "mps_ok": False,
                "bf16_ok": True,
                "gpu_name": "NVIDIA RTX",
                "gpu_vram_mb": 12288,
            }
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

    monkeypatch.setattr(hardware.subprocess, "run", flaky_run)
    fake_exe = "/fake/python-timeout-recovery"
    try:
        first = hardware.probe_torch_runtime_subprocess(fake_exe)
        assert first["torch_ok"] is False
        assert calls == 1

        # A transient startup timeout must NOT permanently cache torch_ok=False
        second = hardware.probe_torch_runtime_subprocess(fake_exe)
        assert second["torch_ok"] is True
        assert second["cuda_ok"] is True
        assert calls == 2

        # Once verified torch_ok=True, subsequent calls hit cache
        third = hardware.probe_torch_runtime_subprocess(fake_exe)
        assert third["torch_ok"] is True
        assert calls == 2
    finally:
        hardware.invalidate_torch_probe_cache()


def test_training_service_hardware_singleflight_does_not_block_job_lists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = training_service.HearthPilotTrainingService(project_root=tmp_path)
    probe_entered = threading.Event()
    probe_release = threading.Event()
    detect_calls = 0
    detect_lock = threading.Lock()

    def slow_detect(*, project_root=None, force_subprocess_probe=False):
        nonlocal detect_calls
        with detect_lock:
            detect_calls += 1
        probe_entered.set()
        assert probe_release.wait(timeout=5.0)
        return {
            "cpu_brand": "Test CPU",
            "ram_gb": 16,
            "hardware_label": "Test CPU · 16 GB",
            "torch_ok": True,
            "torch_version": "2.15.0",
            "torch_cuda_version": "",
            "device": "cuda" if force_subprocess_probe else "cpu",
            "gpu_name": "RTX Test" if force_subprocess_probe else "",
            "nvidia_gpu_name": "",
            "nvidia_driver_version": "",
            "cuda_upgrade_recommended": False,
            "device_badge": "CUDA 已检出" if force_subprocess_probe else "CPU 模式",
            "start_button_device": "CUDA" if force_subprocess_probe else "CPU",
        }

    monkeypatch.setattr(training_service, "_detect_hardware_spec", slow_detect)

    with ThreadPoolExecutor(max_workers=6) as pool:
        hw_futures = [pool.submit(svc.hardware_info) for _ in range(6)]
        assert probe_entered.wait(timeout=2.0)

        # While hardware_info() is blocked on slow probe, job list & status endpoints must NOT block!
        t0 = time.monotonic()
        assert svc.list_training_jobs() == []
        assert svc.list_evaluation_jobs() == []
        assert svc.training_status(include_logs=False)["status"] == "idle"
        elapsed = time.monotonic() - t0
        assert elapsed < 0.5

        probe_release.set()
        hw_results = [f.result(timeout=5.0) for f in hw_futures]

    assert detect_calls == 1
    assert all(r["device"] == "cpu" for r in hw_results)

    # Verify `_cuda_upgraded` forces one fresh probe and then resets itself
    svc._cuda_upgraded = True
    upgraded_hw = svc.hardware_info()
    assert upgraded_hw["device"] == "cuda"
    assert svc._cuda_upgraded is False
    assert detect_calls == 2

    # Next call hits fresh 60s cache
    _ = svc.hardware_info()
    assert detect_calls == 2


def test_frontend_decouples_job_loading_and_deduplicates_plan() -> None:
    panel_tsx = (
        REPO_ROOT / "frontend" / "src" / "components" / "ModelTrainingPanel.tsx"
    ).read_text(encoding="utf-8")
    assert "loading={loadingJobs || loadingOverview}" not in panel_tsx
    assert "loading={loadingJobs}" in panel_tsx
    assert "lastResolvedPlanKeyRef" in panel_tsx


def test_windows_startup_elevation_coordinator_and_core_stamp() -> None:
    main_cjs = (REPO_ROOT / "desktop" / "main.cjs").read_text(encoding="utf-8")
    assert "_training_metadata.py" in main_cjs
    assert "hardware.py" in main_cjs
    assert "hs:set-always-run-as-admin" in main_cjs
    assert "coordinateWindowsStartupElevation" in main_cjs

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available")

    bootstrap_cjs = str((REPO_ROOT / "desktop" / "windows-bootstrap.cjs").resolve())
    node_script = """
const assert = require('assert');
const {
  shouldAutoElevateOnWindowsStartup,
  coordinateWindowsStartupElevation,
} = require(process.env.BOOTSTRAP_CJS);

// 1. Default off -> never auto-elevate
assert.strictEqual(
  shouldAutoElevateOnWindowsStartup({ platform: 'win32', prefs: null, isAdmin: false, argv: [] }),
  false
);
assert.strictEqual(
  shouldAutoElevateOnWindowsStartup({ platform: 'win32', prefs: { alwaysRunAsAdmin: false }, isAdmin: false, argv: [] }),
  false
);

// 2. Enabled on Windows when non-admin -> should auto-elevate
assert.strictEqual(
  shouldAutoElevateOnWindowsStartup({ platform: 'win32', prefs: { alwaysRunAsAdmin: true }, isAdmin: false, argv: [] }),
  true
);

// 3. Loop & platform guards
assert.strictEqual(
  shouldAutoElevateOnWindowsStartup({ platform: 'darwin', prefs: { alwaysRunAsAdmin: true }, isAdmin: false, argv: [] }),
  false
);
assert.strictEqual(
  shouldAutoElevateOnWindowsStartup({ platform: 'win32', prefs: { alwaysRunAsAdmin: true }, isAdmin: true, argv: [] }),
  false
);
assert.strictEqual(
  shouldAutoElevateOnWindowsStartup({ platform: 'win32', prefs: { alwaysRunAsAdmin: true }, isAdmin: false, argv: ['app.exe', '--elevated-retry'] }),
  false
);
assert.strictEqual(
  shouldAutoElevateOnWindowsStartup({ platform: 'win32', prefs: { alwaysRunAsAdmin: true }, isAdmin: false, argv: [], env: { HEARTHPILOT_CLIENT_NO_ELEVATE: '1' } }),
  false
);

// 4. Second instance exits BEFORE triggering UAC prompt
let relaunchCalls = 0;
const secondRes = coordinateWindowsStartupElevation({
  platform: 'win32',
  argv: ['app.exe'],
  prefs: { alwaysRunAsAdmin: true },
  checkIsAdmin: () => false,
  requestSingleInstanceLock: () => false,
  relaunchElevated: () => { relaunchCalls += 1; return true; },
});
assert.strictEqual(secondRes.action, 'quit-secondary');
assert.strictEqual(relaunchCalls, 0);

// 5. Enabled + UAC accepted -> releases lock, launches elevated, quits bootstrap instance
let released = 0;
const elevOk = coordinateWindowsStartupElevation({
  platform: 'win32',
  argv: ['app.exe'],
  prefs: { alwaysRunAsAdmin: true },
  checkIsAdmin: () => false,
  requestSingleInstanceLock: () => true,
  releaseSingleInstanceLock: () => { released += 1; },
  relaunchElevated: () => { relaunchCalls += 1; return true; },
});
assert.strictEqual(elevOk.action, 'quit-elevating');
assert.strictEqual(released, 1);
assert.strictEqual(relaunchCalls, 1);

// 6. Enabled + UAC declined -> re-acquires lock and falls back gracefully to standard mode
let lockRequests = 0;
const uacDeclined = coordinateWindowsStartupElevation({
  platform: 'win32',
  argv: ['app.exe'],
  prefs: { alwaysRunAsAdmin: true },
  checkIsAdmin: () => false,
  requestSingleInstanceLock: () => { lockRequests += 1; return true; },
  releaseSingleInstanceLock: () => { released += 1; },
  relaunchElevated: () => false,
});
assert.strictEqual(uacDeclined.action, 'continue');
assert.strictEqual(uacDeclined.uacDeclinedFallback, true);
assert.strictEqual(lockRequests, 2);
"""
    env = dict(os.environ)
    env["BOOTSTRAP_CJS"] = bootstrap_cjs
    subprocess.run(
        [node_bin, "-e", node_script],
        cwd=str(REPO_ROOT),
        env=env,
        check=True,
        timeout=10,
    )
