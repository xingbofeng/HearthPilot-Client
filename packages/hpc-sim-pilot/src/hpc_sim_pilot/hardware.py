"""Hardware acceleration (CUDA / Apple Silicon MPS / CPU) and .NET 10 probing."""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any

from .paths import resolve_dotnet_cli

class _InflightTorchProbe:
    """Singleflight coordination token for concurrent subprocess PyTorch probes."""

    def __init__(self, epoch: int) -> None:
        self.epoch = epoch
        self.done = threading.Event()
        self.result: dict[str, Any] = {}


_TORCH_PROBE_LOCK = threading.Lock()
_TORCH_PROBE_CACHE: dict[str, dict[str, Any]] = {}
_TORCH_PROBE_EXPIRES: dict[str, float] = {}
_TORCH_PROBE_INFLIGHT: dict[str, _InflightTorchProbe] = {}
_TORCH_PROBE_EPOCH: int = 0
_TORCH_PROBE_NEGATIVE_TTL_SEC: float = 15.0
_TORCH_PROBE_TIMEOUT_SEC: float = 45.0


def invalidate_torch_probe_cache() -> None:
    """Clear cached subprocess torch/CUDA probe results (e.g. after CUDA upgrade)."""
    global _TORCH_PROBE_EPOCH
    with _TORCH_PROBE_LOCK:
        _TORCH_PROBE_EPOCH += 1
        _TORCH_PROBE_CACHE.clear()
        _TORCH_PROBE_EXPIRES.clear()


def probe_torch_runtime_subprocess(
    py_exe: str | None = None,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Probe PyTorch / CUDA / MPS / bf16 in a short-lived subprocess and cache the result.

    Concurrent callers targeting the same Python interpreter coalesce onto a single
    in-flight subprocess (singleflight) instead of spawning duplicate `import torch`
    processes during initial page load.
    """
    exe = str(py_exe or sys.executable)
    waiter: _InflightTorchProbe | None = None
    with _TORCH_PROBE_LOCK:
        if not force:
            cached = _TORCH_PROBE_CACHE.get(exe)
            if cached is not None:
                expires_at = _TORCH_PROBE_EXPIRES.get(exe)
                if expires_at is None or time.monotonic() < expires_at:
                    return dict(cached)
                _TORCH_PROBE_CACHE.pop(exe, None)
                _TORCH_PROBE_EXPIRES.pop(exe, None)
            waiter = _TORCH_PROBE_INFLIGHT.get(exe)
        if waiter is None:
            inflight = _InflightTorchProbe(_TORCH_PROBE_EPOCH)
            if force or exe not in _TORCH_PROBE_INFLIGHT:
                _TORCH_PROBE_INFLIGHT[exe] = inflight
        else:
            inflight = None

    if waiter is not None:
        waiter.done.wait()
        return dict(waiter.result)

    assert inflight is not None
    result: dict[str, Any] = {
        "torch_ok": False,
        "torch_version": "",
        "torch_cuda_version": "",
        "cuda_ok": False,
        "mps_ok": False,
        "bf16_ok": False,
        "gpu_name": "",
        "gpu_vram_mb": 0,
    }
    code = (
        "import json\n"
        "out = {\n"
        "  'torch_ok': False, 'torch_version': '', 'torch_cuda_version': '',\n"
        "  'cuda_ok': False, 'mps_ok': False, 'bf16_ok': False,\n"
        "  'gpu_name': '', 'gpu_vram_mb': 0,\n"
        "}\n"
        "try:\n"
        "  import torch\n"
        "  out['torch_ok'] = True\n"
        "  out['torch_version'] = str(getattr(torch, '__version__', ''))\n"
        "  out['torch_cuda_version'] = str(getattr(getattr(torch, 'version', None), 'cuda', None) or '')\n"
        "  cuda_ok = bool(torch.cuda.is_available())\n"
        "  out['cuda_ok'] = cuda_ok\n"
        "  if cuda_ok:\n"
        "    try:\n"
        "      out['gpu_name'] = str(torch.cuda.get_device_name(0) or 'CUDA GPU')\n"
        "    except Exception:\n"
        "      out['gpu_name'] = 'CUDA GPU'\n"
        "    try:\n"
        "      props = torch.cuda.get_device_properties(0)\n"
        "      out['gpu_vram_mb'] = int(getattr(props, 'total_memory', 0) // (1024 * 1024))\n"
        "    except Exception:\n"
        "      pass\n"
        "    try:\n"
        "      out['bf16_ok'] = bool(getattr(torch.cuda, 'is_bf16_supported', lambda: False)())\n"
        "    except Exception:\n"
        "      pass\n"
        "  mps_backend = getattr(torch.backends, 'mps', None)\n"
        "  out['mps_ok'] = bool(mps_backend is not None and mps_backend.is_available())\n"
        "except Exception:\n"
        "  pass\n"
        "print(json.dumps(out))\n"
    )
    probe_completed_cleanly = False
    try:
        try:
            kwargs: dict[str, Any] = {}
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            proc = subprocess.run(
                [exe, "-c", code],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_TORCH_PROBE_TIMEOUT_SEC,
                **kwargs,
            )
            if proc.returncode == 0:
                for line in reversed((proc.stdout or "").splitlines()):
                    line = line.strip()
                    if line.startswith("{") and line.endswith("}"):
                        parsed = json.loads(line)
                        if isinstance(parsed, dict):
                            result.update(parsed)
                            probe_completed_cleanly = True
                            break
        except Exception:
            pass
    finally:
        with _TORCH_PROBE_LOCK:
            inflight.result = dict(result)
            if _TORCH_PROBE_EPOCH == inflight.epoch:
                if result.get("torch_ok"):
                    _TORCH_PROBE_CACHE[exe] = dict(result)
                    _TORCH_PROBE_EXPIRES.pop(exe, None)
                elif probe_completed_cleanly:
                    _TORCH_PROBE_CACHE[exe] = dict(result)
                    _TORCH_PROBE_EXPIRES[exe] = time.monotonic() + _TORCH_PROBE_NEGATIVE_TTL_SEC
                else:
                    # Transient timeout / crash during cold boot (e.g., AV scanning CUDA DLLs):
                    # never poison the permanent cache with `torch_ok=False`.
                    _TORCH_PROBE_CACHE.pop(exe, None)
                    _TORCH_PROBE_EXPIRES.pop(exe, None)
            if _TORCH_PROBE_INFLIGHT.get(exe) is inflight:
                _TORCH_PROBE_INFLIGHT.pop(exe, None)
            inflight.done.set()
    return dict(result)


@dataclass(frozen=True)
class HardwareProbeResult:
    platform: str
    arch: str
    status: str  # cuda_ready | mps_ready | cuda_torch_missing | cuda_driver_missing | cpu_only
    recommended_device: str  # cuda | mps | cpu
    torch_available: bool
    torch_version: str
    cuda_available: bool
    mps_available: bool
    gpu_name: str
    gpu_vram_mb: int
    gpu_driver: str
    bf16_supported: bool
    recommended_inference_procs: int
    dotnet_available: bool
    dotnet_path: str
    dotnet_sdks: tuple[str, ...]
    detail: str

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["dotnet_sdks"] = list(self.dotnet_sdks)
        return out


def _probe_nvidia_smi() -> tuple[str, int, str]:
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            first = proc.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first.split(",")]
            name = parts[0] if len(parts) > 0 else ""
            vram = int(float(parts[1])) if len(parts) > 1 and parts[1].replace(".", "", 1).isdigit() else 0
            driver = parts[2] if len(parts) > 2 else ""
            return name, vram, driver
    except Exception:
        pass
    return "", 0, ""


def _probe_windows_nvidia_cim() -> str:
    if os.name != "nt":
        return ""
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-CimInstance Win32_VideoController | Where-Object { $_.Name -match 'NVIDIA' } | Select-Object -First 1 -ExpandProperty Name)",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except Exception:
        pass
    return ""


def _probe_dotnet() -> tuple[bool, str, tuple[str, ...]]:
    dotnet = resolve_dotnet_cli()
    if not dotnet:
        return False, "", ()
    try:
        proc = subprocess.run(
            [dotnet, "--list-sdks"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
        )
        if proc.returncode == 0:
            sdks = tuple(
                line.split()[0].strip()
                for line in proc.stdout.splitlines()
                if line.strip()
            )
            return True, dotnet, sdks
    except Exception:
        pass
    return True, dotnet, ()


def probe_hardware_acceleration() -> HardwareProbeResult:
    """Detect real GPU/PyTorch/.NET acceleration capabilities on macOS, Windows, and Linux."""
    sys_name = platform.system().lower()
    arch = platform.machine().lower()
    dotnet_ok, dotnet_path, dotnet_sdks = _probe_dotnet()

    torch_info = probe_torch_runtime_subprocess()
    torch_ok = bool(torch_info.get("torch_ok"))
    torch_ver = str(torch_info.get("torch_version") or "")
    cuda_ok = bool(torch_info.get("cuda_ok"))
    mps_ok = bool(torch_info.get("mps_ok"))
    bf16_ok = bool(torch_info.get("bf16_ok"))
    gpu_name = str(torch_info.get("gpu_name") or "")
    gpu_vram_mb = int(torch_info.get("gpu_vram_mb") or 0)
    gpu_driver = ""

    smi_name, smi_vram, smi_driver = _probe_nvidia_smi()
    if smi_name and not gpu_name:
        gpu_name = smi_name
    if smi_vram and not gpu_vram_mb:
        gpu_vram_mb = smi_vram
    gpu_driver = smi_driver

    if cuda_ok:
        procs = 4 if gpu_vram_mb >= 12000 else (2 if gpu_vram_mb >= 6000 else 1)
        return HardwareProbeResult(
            platform=sys_name,
            arch=arch,
            status="cuda_ready",
            recommended_device="cuda",
            torch_available=torch_ok,
            torch_version=torch_ver,
            cuda_available=True,
            mps_available=mps_ok,
            gpu_name=gpu_name or "NVIDIA CUDA GPU",
            gpu_vram_mb=gpu_vram_mb,
            gpu_driver=gpu_driver,
            bf16_supported=bf16_ok,
            recommended_inference_procs=procs,
            dotnet_available=dotnet_ok,
            dotnet_path=dotnet_path,
            dotnet_sdks=dotnet_sdks,
            detail=f"NVIDIA CUDA 就绪 ({gpu_name or 'CUDA'} / {gpu_vram_mb} MB)",
        )

    if mps_ok:
        return HardwareProbeResult(
            platform=sys_name,
            arch=arch,
            status="mps_ready",
            recommended_device="mps",
            torch_available=torch_ok,
            torch_version=torch_ver,
            cuda_available=False,
            mps_available=True,
            gpu_name="Apple Silicon Metal MPS",
            gpu_vram_mb=0,
            gpu_driver="",
            bf16_supported=False,
            recommended_inference_procs=1,
            dotnet_available=dotnet_ok,
            dotnet_path=dotnet_path,
            dotnet_sdks=dotnet_sdks,
            detail="Apple Silicon Metal MPS 加速就绪",
        )

    if smi_name:
        return HardwareProbeResult(
            platform=sys_name,
            arch=arch,
            status="cuda_torch_missing",
            recommended_device="cpu",
            torch_available=torch_ok,
            torch_version=torch_ver,
            cuda_available=False,
            mps_available=False,
            gpu_name=smi_name,
            gpu_vram_mb=smi_vram,
            gpu_driver=smi_driver,
            bf16_supported=False,
            recommended_inference_procs=1,
            dotnet_available=dotnet_ok,
            dotnet_path=dotnet_path,
            dotnet_sdks=dotnet_sdks,
            detail=f"检测到 {smi_name}，但当前 PyTorch 未启用 CUDA（需安装 CUDA 版 PyTorch）",
        )

    cim_gpu = _probe_windows_nvidia_cim()
    if cim_gpu:
        return HardwareProbeResult(
            platform=sys_name,
            arch=arch,
            status="cuda_driver_missing",
            recommended_device="cpu",
            torch_available=torch_ok,
            torch_version=torch_ver,
            cuda_available=False,
            mps_available=False,
            gpu_name=cim_gpu,
            gpu_vram_mb=0,
            gpu_driver="",
            bf16_supported=False,
            recommended_inference_procs=1,
            dotnet_available=dotnet_ok,
            dotnet_path=dotnet_path,
            dotnet_sdks=dotnet_sdks,
            detail=f"检测到 {cim_gpu}，但 nvidia-smi 不可用（请更新 NVIDIA 驱动）",
        )

    return HardwareProbeResult(
        platform=sys_name,
        arch=arch,
        status="cpu_only",
        recommended_device="cpu",
        torch_available=torch_ok,
        torch_version=torch_ver,
        cuda_available=False,
        mps_available=False,
        gpu_name=platform.processor() or arch,
        gpu_vram_mb=0,
        gpu_driver="",
        bf16_supported=False,
        recommended_inference_procs=1,
        dotnet_available=dotnet_ok,
        dotnet_path=dotnet_path,
        dotnet_sdks=dotnet_sdks,
        detail="未检测到独立 GPU，使用 CPU 模式",
    )
