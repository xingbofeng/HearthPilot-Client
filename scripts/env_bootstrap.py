"""Cross-platform first-run runtime bootstrapper & mirror-aware dependency installer.

Covers BOTH the Operation Layer AND the full `HearthPilot/` Strategy/Simulation Layer:
1. `uv` package manager
2. Operation Layer (`pyproject.toml`) + HearthPilot Python dependencies (`HearthPilot/requirements.txt`: PyTorch, NumPy, etc.)
3. HearthPilot `.NET 10 SDK >= 10.0.402` (required by `HearthPilot/fasterstone/global.json`)
4. HearthPilot `FasterStone` C# simulator NuGet restore + `Experiment.dll` Release build + `advisor-live-smoke` verification
5. HearthPilot neural checkpoint (`hearthpilot-r12a-eotv3-mild-18k.pt`) auto-download + strict SHA-256 verification
6. Hearthstone `log.config` & `client.config` (`FileSizeLimit.Int=-1`) auto-provisioning

Supports selectable package mirrors:
- `tuna`: Tsinghua University Open Source Mirror (TUNA) + domestic NuGet/GitHub Release acceleration
- `ustc`: USTC Open Source Software Mirror + domestic NuGet/GitHub Release acceleration
- `official`: Official Upstream (PyPI, NuGet.org, Microsoft .NET CDN, GitHub Releases)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

IS_WIN = os.name == "nt" or sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

MIN_DOTNET_SDK_VERSION = (10, 0, 402)

DEFAULT_CHECKPOINT_RELEASE_TAG = "V6"
DEFAULT_CHECKPOINT_FILENAME = "hearthpilot-r12a-eotv3-mild-18k.pt"
DEFAULT_CHECKPOINT_SHA256 = "8409979e1b591e2bf92ecdcc135c8001a41d40419eb18275805179e3caa4022a"
OFFICIAL_CHECKPOINT_URL = (
    f"https://github.com/AmazingAmbudance/HearthPilot/releases/download/"
    f"{DEFAULT_CHECKPOINT_RELEASE_TAG}/{DEFAULT_CHECKPOINT_FILENAME}"
)

MIRROR_SOURCES: dict[str, dict[str, Any]] = {
    "tuna": {
        "key": "tuna",
        "label": "清华大学开源软件镜像站 (TUNA · 国内推荐)",
        "label_en": "Tsinghua University Mirror (TUNA)",
        "pypi_index": "https://pypi.tuna.tsinghua.edu.cn/simple",
        "pypi_host": "pypi.tuna.tsinghua.edu.cn",
        "nuget_sources": [
            "https://repo.huaweicloud.com/repository/nuget/v3/index.json",
            "https://api.nuget.org/v3/index.json",
        ],
        "dotnet_feeds": [
            "https://builds.dotnet.microsoft.com/dotnet",
            "https://dotnetcli.azureedge.net/dotnet",
        ],
        "checkpoint_urls": [
            f"https://ghfast.top/{OFFICIAL_CHECKPOINT_URL}",
            f"https://gh-proxy.com/{OFFICIAL_CHECKPOINT_URL}",
            OFFICIAL_CHECKPOINT_URL,
        ],
    },
    "ustc": {
        "key": "ustc",
        "label": "中国科学技术大学开源镜像站 (USTC)",
        "label_en": "USTC Open Source Mirror",
        "pypi_index": "https://pypi.mirrors.ustc.edu.cn/simple",
        "pypi_host": "pypi.mirrors.ustc.edu.cn",
        "nuget_sources": [
            "https://repo.huaweicloud.com/repository/nuget/v3/index.json",
            "https://api.nuget.org/v3/index.json",
        ],
        "dotnet_feeds": [
            "https://builds.dotnet.microsoft.com/dotnet",
            "https://dotnetcli.azureedge.net/dotnet",
        ],
        "checkpoint_urls": [
            f"https://ghfast.top/{OFFICIAL_CHECKPOINT_URL}",
            f"https://gh-proxy.com/{OFFICIAL_CHECKPOINT_URL}",
            OFFICIAL_CHECKPOINT_URL,
        ],
    },
    "official": {
        "key": "official",
        "label": "官方镜像源 (Official PyPI / NuGet / Microsoft / GitHub)",
        "label_en": "Official Upstream (PyPI / NuGet / Microsoft / GitHub)",
        "pypi_index": "https://pypi.org/simple",
        "pypi_host": "pypi.org",
        "nuget_sources": [
            "https://api.nuget.org/v3/index.json",
        ],
        "dotnet_feeds": [
            "https://builds.dotnet.microsoft.com/dotnet",
            "https://dotnetcli.azureedge.net/dotnet",
        ],
        "checkpoint_urls": [
            OFFICIAL_CHECKPOINT_URL,
        ],
    },
}

PYTORCH_CUDA_INDEX_MIRROR = "https://mirrors.nju.edu.cn/pytorch/whl/cu124"
PYTORCH_CUDA_INDEX_OFFICIAL = "https://download.pytorch.org/whl/cu124"


def detect_windows_nvidia_gpu(env: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """Detect NVIDIA GPU and driver via nvidia-smi on Windows."""
    if not IS_WIN:
        return {"available": False, "gpu_name": "", "driver_version": ""}

    search_path = (env or _augmented_env()).get("PATH")
    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    candidates = [
        shutil.which("nvidia-smi", path=search_path),
        str(sys_root / "System32" / "nvidia-smi.exe"),
        r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe",
    ]
    nvsmi = next((c for c in candidates if c and Path(c).is_file()), None)
    if not nvsmi:
        return {"available": False, "gpu_name": "", "driver_version": ""}

    try:
        kwargs: dict[str, Any] = {}
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run(
            [nvsmi, "--query-gpu=name,driver_version", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            env=env or _augmented_env(),
            **kwargs,
        )
        if proc.returncode != 0:
            return {"available": False, "gpu_name": "", "driver_version": ""}
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            parts = [p.strip() for p in line.split(",", 1)]
            gpu_name = parts[0] if parts else ""
            driver = parts[1] if len(parts) > 1 else ""
            if gpu_name:
                return {"available": True, "gpu_name": gpu_name, "driver_version": driver}
    except Exception:
        pass
    return {"available": False, "gpu_name": "", "driver_version": ""}


def mirror_options() -> list[dict[str, str]]:
    return [
        {
            "key": item["key"],
            "label": item["label"],
            "label_en": item["label_en"],
            "pypi_index": item["pypi_index"],
        }
        for item in MIRROR_SOURCES.values()
    ]


def normalize_mirror(mirror: Optional[str]) -> str:
    key = str(mirror or "").strip().lower()
    return key if key in MIRROR_SOURCES else "tuna"


def _augmented_env(extra: Optional[dict[str, str]] = None) -> dict[str, str]:
    home = Path.home()
    extra_dirs = (
        [
            str(home / ".dotnet"),
            str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "dotnet"),
            str(home / ".local" / "bin"),
            str(home / ".cargo" / "bin"),
        ]
        if IS_WIN
        else [
            str(home / ".dotnet"),
            str(home / ".local" / "bin"),
            str(home / ".cargo" / "bin"),
            "/opt/homebrew/bin",
            "/opt/homebrew/sbin",
            "/usr/local/bin",
            "/usr/local/share/dotnet",
            "/usr/bin",
            "/bin",
        ]
    )
    env = dict(os.environ)
    path_key = next((k for k in env if k.lower() == "path"), "PATH")
    cur_parts = [p for p in env.get(path_key, "").split(os.pathsep) if p]
    merged: list[str] = []
    for p in [*extra_dirs, *cur_parts]:
        if p and p not in merged:
            merged.append(p)
    env[path_key] = os.pathsep.join(merged)
    if (home / ".dotnet").is_dir() and not env.get("DOTNET_ROOT"):
        env["DOTNET_ROOT"] = str(home / ".dotnet")
    env["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1"
    env["DOTNET_NOLOGO"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra:
        env.update(extra)
    return env


def _is_windows_store_alias(path_str: Optional[str]) -> bool:
    if not path_str:
        return False
    norm = str(path_str).replace("/", "\\").lower()
    return "\\microsoft\\windowsapps\\" in norm


def _find_usable_python(env: Optional[dict[str, str]] = None) -> Optional[str]:
    search_path = (env or _augmented_env()).get("PATH")
    candidates = [
        sys.executable,
        shutil.which("python3", path=search_path),
        shutil.which("python", path=search_path),
    ]
    for cand in candidates:
        if not cand or _is_windows_store_alias(cand):
            continue
        if Path(cand).is_file():
            return cand
    return None


def find_uv_binary(env: Optional[dict[str, str]] = None) -> Optional[str]:
    home = Path.home()
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    app_data = os.environ.get("APPDATA", "")
    candidates = (
        [
            home / ".local" / "bin" / "uv.exe",
            home / ".cargo" / "bin" / "uv.exe",
            *(
                [Path(local_app_data) / "Microsoft" / "WinGet" / "Links" / "uv.exe"]
                if local_app_data
                else []
            ),
            *(
                [
                    Path(app_data) / "Python" / f"Python{ver}" / "Scripts" / "uv.exe"
                    for ver in ("312", "313", "311", "310")
                ]
                if app_data
                else []
            ),
        ]
        if IS_WIN
        else [
            home / ".local" / "bin" / "uv",
            home / ".cargo" / "bin" / "uv",
            Path("/opt/homebrew/bin/uv"),
            Path("/usr/local/bin/uv"),
        ]
    )
    for c in candidates:
        if c.is_file():
            return str(c)
    search_path = (env or _augmented_env()).get("PATH")
    return shutil.which("uv", path=search_path)


def find_venv_python(project_root: Path) -> Optional[Path]:
    if os.getenv("HPC_RUNTIME"):
        return Path(sys.executable)
    candidates = (
        [
            project_root / ".venv" / "Scripts" / "python.exe",
            project_root / "runtime" / "python" / "python.exe",
        ]
        if IS_WIN
        else [
            project_root / ".venv" / "bin" / "python3",
            project_root / ".venv" / "bin" / "python",
        ]
    )
    for c in candidates:
        if c.is_file():
            return c
    return None


def find_dotnet_binary(env: Optional[dict[str, str]] = None) -> Optional[str]:
    if runtime := os.getenv("HPC_RUNTIME"):
        binary = Path(runtime) / "dotnet" / ("dotnet.exe" if IS_WIN else "dotnet")
        return str(binary) if binary.is_file() else None
    home = Path.home()
    candidates = (
        [
            home / ".dotnet" / "dotnet.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "dotnet" / "dotnet.exe",
        ]
        if IS_WIN
        else [
            home / ".dotnet" / "dotnet",
            Path("/opt/homebrew/bin/dotnet"),
            Path("/usr/local/share/dotnet/dotnet"),
            Path("/usr/local/bin/dotnet"),
        ]
    )
    for c in candidates:
        if c.is_file():
            return str(c)
    search_path = (env or _augmented_env()).get("PATH")
    return shutil.which("dotnet", path=search_path)


def _parse_semver_tuple(ver_text: str) -> tuple[int, int, int]:
    m = re.match(r"^\s*(\d+)\.(\d+)\.(\d+)", ver_text or "")
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _pilot_root(project_root: Path) -> Path:
    """Return the HearthPilot directory, preferring nested vendor path inside hpc-sim-pilot."""
    vendor = project_root / "packages" / "hpc-sim-pilot" / "vendor" / "HearthPilot"
    if vendor.is_dir():
        return vendor
    upper = project_root / "HearthPilot"
    if upper.is_dir():
        return upper
    legacy = project_root / "hearthpilot"
    if legacy.is_dir():
        return legacy
    return vendor


def _read_required_dotnet_sdk(project_root: Path) -> tuple[int, int, int]:
    global_json = _pilot_root(project_root) / "fasterstone" / "global.json"
    if global_json.is_file():
        try:
            data = json.loads(global_json.read_text(encoding="utf-8"))
            ver = str((data.get("sdk") or {}).get("version") or "").strip()
            parsed = _parse_semver_tuple(ver)
            if parsed[0] >= 10:
                return parsed
        except Exception:
            pass
    return MIN_DOTNET_SDK_VERSION


def _check_dotnet10(
    dotnet_bin: Optional[str],
    project_root: Path,
    env: dict[str, str],
) -> tuple[bool, bool, str]:
    """Return `(has_net10_runtime, has_required_net10_sdk, detail)`."""
    req_sdk = _read_required_dotnet_sdk(project_root)
    req_str = f"{req_sdk[0]}.{req_sdk[1]}.{req_sdk[2]}"
    if not dotnet_bin:
        return False, False, f"未检测到 dotnet（HearthPilot 需 .NET SDK >= {req_str}，一键下载将自动安装）"

    has_runtime = False
    has_sdk = False
    runtime_ver = ""
    best_sdk_tuple = (0, 0, 0)
    best_sdk_str = ""
    try:
        rt = subprocess.run(
            [dotnet_bin, "--list-runtimes"],
            capture_output=True,
            text=True,
            timeout=6,
            env=env,
        )
        for line in (rt.stdout or "").splitlines():
            if "Microsoft.NETCore.App 10." in line:
                has_runtime = True
                parts = line.strip().split()
                if len(parts) >= 2:
                    runtime_ver = parts[1]
                break
    except Exception:
        pass
    try:
        sd = subprocess.run(
            [dotnet_bin, "--list-sdks"],
            capture_output=True,
            text=True,
            timeout=6,
            env=env,
        )
        for line in (sd.stdout or "").splitlines():
            ver_token = (line.strip().split() or [""])[0]
            vt = _parse_semver_tuple(ver_token)
            if vt[0] == req_sdk[0] and vt >= best_sdk_tuple:
                best_sdk_tuple = vt
                best_sdk_str = ver_token
        if best_sdk_tuple >= req_sdk:
            has_sdk = True
    except Exception:
        pass

    if has_sdk:
        return True, True, f".NET SDK {best_sdk_str} >= {req_str} ({dotnet_bin})"
    if best_sdk_tuple > (0, 0, 0):
        return (
            has_runtime,
            False,
            f"当前 .NET SDK {best_sdk_str} 低于 HearthPilot global.json 要求 ({req_str})，需一键升级",
        )
    if has_runtime:
        return True, False, f"仅检测到 .NET Runtime {runtime_ver}（若需编译 FasterStone 需 SDK >= {req_str}）"
    return False, False, f"已找到 {dotnet_bin}，但缺少 .NET 10 (需 SDK >= {req_str})"


def _parse_pilot_required_imports(project_root: Path) -> list[str]:
    """Map package names in `HearthPilot/requirements.txt` to import module names."""
    req_file = _pilot_root(project_root) / "requirements.txt"
    modules = ["torch", "numpy"]
    if not req_file.is_file():
        return modules
    pkg_to_mod = {
        "torch": "torch",
        "numpy": "numpy",
        "scipy": "scipy",
        "scikit-learn": "sklearn",
        "lightgbm": "lightgbm",
    }
    for raw in req_file.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        pkg = re.split(r"[<>=!~\[\s]", line, maxsplit=1)[0].strip().lower()
        mod = pkg_to_mod.get(pkg)
        if mod and mod not in modules:
            modules.append(mod)
    return modules


def _check_venv_packages(
    project_root: Path,
    venv_py: Optional[Path],
    env: dict[str, str],
) -> tuple[bool, bool, str, str, dict[str, Any]]:
    """Check BOTH Operation Layer Python packages AND HearthPilot Python packages."""
    if venv_py is None or not venv_py.is_file():
        return (
            False,
            False,
            "尚未创建 .venv 虚拟环境（一键下载将同步操作层 Python 3.12 依赖）",
            "尚未安装 HearthPilot 推理依赖（torch / numpy 等）",
            {"cuda_version": "", "cuda_available": False},
        )

    pilot_mods = _parse_pilot_required_imports(project_root)
    op_mods = ["cv2", "PIL", "psutil", "requests", "skimage"]
    if IS_WIN:
        op_mods += ["win32gui", "keyboard", "setuptools", "paddle", "paddleocr"]
    check_code = (
        "import importlib.metadata, importlib.util, json, sys\n"
        f"pilot_mods = {pilot_mods!r}\n"
        f"op_mods = {op_mods!r}\n"
        "def _has_mod(name):\n"
        "    try:\n"
        "        return importlib.util.find_spec(name) is not None\n"
        "    except Exception:\n"
        "        return False\n"
        "pilot_missing = [m for m in pilot_mods if not _has_mod(m)]\n"
        "op_missing = [m for m in op_mods if not _has_mod(m)]\n"
        "torch_info = ''\n"
        "torch_cuda_version = ''\n"
        "torch_cuda_available = False\n"
        "if 'torch' not in pilot_missing:\n"
        "    try:\n"
        "        tv = importlib.metadata.version('torch')\n"
        "    except Exception:\n"
        "        tv = 'installed'\n"
        "    try:\n"
        "        nv = importlib.metadata.version('numpy')\n"
        "    except Exception:\n"
        "        nv = 'installed'\n"
        "    try:\n"
        "        import torch\n"
        "        torch_cuda_version = str(getattr(getattr(torch, 'version', None), 'cuda', None) or '')\n"
        "        torch_cuda_available = bool(torch.cuda.is_available())\n"
        "    except Exception:\n"
        "        pass\n"
        "    torch_info = f'PyTorch {tv} · NumPy {nv}'\n"
        "print(json.dumps({"
        "'py': sys.version.split()[0], "
        "'op_missing': op_missing, "
        "'pilot_missing': pilot_missing, "
        "'torch_info': torch_info, "
        "'torch_cuda_version': torch_cuda_version, "
        "'torch_cuda_available': torch_cuda_available"
        "}))\n"
    )
    try:
        proc = subprocess.run(
            [str(venv_py), "-c", check_code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
            env=env,
        )
        if proc.returncode == 0 and (proc.stdout or "").strip():
            info = json.loads(proc.stdout.strip().splitlines()[-1])
            op_missing = info.get("op_missing") or []
            pilot_missing = info.get("pilot_missing") or []
            op_ok = len(op_missing) == 0
            pilot_ok = len(pilot_missing) == 0
            cuda_ver = str(info.get("torch_cuda_version") or "")
            cuda_avail = bool(info.get("torch_cuda_available"))
            op_detail = (
                f"Python {info['py']} · 操作层核心包完备 ({venv_py})"
                if op_ok
                else f"操作层缺少依赖：{', '.join(op_missing)}"
            )
            pilot_detail = (
                f"{info['torch_info']} (已同步 HearthPilot/requirements.txt)"
                if pilot_ok
                else f"HearthPilot 缺少 Python 依赖：{', '.join(pilot_missing)}"
            )
            return op_ok, pilot_ok, op_detail, pilot_detail, {
                "cuda_version": cuda_ver,
                "cuda_available": cuda_avail,
            }
        err = ((proc.stderr or proc.stdout or "").strip().splitlines() or ["依赖待安装"])[-1]
        return False, False, f"虚拟环境异常：{err[:100]}", "HearthPilot Python 依赖待安装", {"cuda_version": "", "cuda_available": False}
    except Exception as exc:
        return False, False, f"检测 Python 环境异常：{exc}", "HearthPilot Python 依赖待检测", {"cuda_version": "", "cuda_available": False}


def _compute_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with file_path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _default_repo_root() -> Path:
    here = Path(__file__).resolve().parent
    if here.name == "scripts" and (here.parent / "pyproject.toml").is_file():
        return here.parent
    return here


def probe_environment(project_root: Optional[Path] = None) -> dict[str, Any]:
    root = Path(project_root or _default_repo_root()).resolve()
    env = _augmented_env()

    runtime = os.getenv("HPC_RUNTIME")
    uv_bin = None if runtime else find_uv_binary(env)
    uv_detail = "未安装（一键下载时自动安装 uv）"
    if uv_bin:
        try:
            p = subprocess.run([uv_bin, "--version"], capture_output=True, text=True, timeout=4, env=env)
            uv_detail = f"{(p.stdout or '').strip() or 'uv'} ({uv_bin})"
        except Exception:
            uv_detail = uv_bin

    venv_py = find_venv_python(root)
    op_py_ok, pilot_py_ok, op_py_detail, pilot_py_detail, torch_cuda_meta = _check_venv_packages(root, venv_py, env)
    gpu_info = detect_windows_nvidia_gpu(env)
    torch_cuda_version = str(torch_cuda_meta.get("cuda_version") or "")
    torch_cuda_available = bool(torch_cuda_meta.get("cuda_available"))
    if pilot_py_ok and IS_WIN and gpu_info["available"]:
        if torch_cuda_version:
            pilot_py_detail = f"{pilot_py_detail} · CUDA {torch_cuda_version}"
        else:
            pilot_py_detail = f"{pilot_py_detail} · CPU 版（检测到 {gpu_info['gpu_name']}，支持一键升级 CUDA）"

    dotnet_bin = find_dotnet_binary(env)
    dotnet_rt_ok, dotnet_sdk_ok, dotnet_detail = _check_dotnet10(dotnet_bin, root, env)

    pilot_dir = _pilot_root(root)
    exp_dll = pilot_dir / "exp" / "bin" / "Release" / "net10.0" / "Experiment.dll"
    exp_csproj = pilot_dir / "exp" / "Experiment.csproj"
    if runtime:
        exp_dll = Path(runtime) / "experiment" / "Experiment.dll"
    dll_ok = exp_dll.is_file()
    if dll_ok:
        dll_detail = f"已编译就绪 ({exp_dll})"
    elif exp_csproj.is_file():
        dll_detail = "尚未编译（一键下载将还原 NuGet 并编译 FasterStone / Experiment.dll）"
    else:
        dll_detail = "未找到 HearthPilot/exp/Experiment.csproj"

    ckpt_dir = pilot_dir / "checkpoints"
    ckpts = sorted(ckpt_dir.glob("*.pt")) if ckpt_dir.is_dir() else []
    ckpt_ok = len(ckpts) > 0
    ckpt_detail = (
        f"已就绪：{ckpts[0].name} ({round(ckpts[0].stat().st_size / (1024 * 1024), 1)} MB)"
        if ckpt_ok
        else f"未下载（一键配置将自动下载 {DEFAULT_CHECKPOINT_FILENAME} 并校验 SHA-256）"
    )

    components = [
        {
            "key": "uv",
            "label": "uv 高速包管理器",
            "label_en": "uv Package Manager",
            "ready": bool(uv_bin),
            "optional": bool(op_py_ok and pilot_py_ok),
            "detail": uv_detail,
        },
        {
            "key": "op_python",
            "label": "操作层 Python 3.12 环境 (pyproject.toml)",
            "label_en": "Operation Layer Python 3.12 (.venv)",
            "ready": op_py_ok,
            "optional": False,
            "detail": op_py_detail,
        },
        {
            "key": "pilot_python",
            "label": "HearthPilot 推理层 Python 依赖 (PyTorch/NumPy)",
            "label_en": "HearthPilot Python Env (requirements.txt)",
            "ready": pilot_py_ok,
            "optional": False,
            "detail": pilot_py_detail,
        },
        {
            "key": "dotnet",
            "label": "HearthPilot .NET 10 SDK (>= 10.0.402)",
            "label_en": "HearthPilot .NET 10 SDK (>= 10.0.402)",
            "ready": dotnet_rt_ok and (dll_ok or dotnet_sdk_ok),
            "optional": False,
            "detail": dotnet_detail,
        },
        {
            "key": "simulator",
            "label": "FasterStone C# 模拟引擎 (Experiment.dll)",
            "label_en": "FasterStone C# Simulator (Experiment.dll)",
            "ready": dll_ok,
            "optional": False,
            "detail": dll_detail,
        },
        {
            "key": "checkpoint",
            "label": "HearthPilot 策略模型权重 (.pt)",
            "label_en": "HearthPilot Neural Checkpoint (.pt)",
            "ready": ckpt_ok,
            "optional": False,
            "detail": ckpt_detail,
        },
    ]

    if runtime:
        components = [c for c in components if c["key"] != "uv"]
        for component in components:
            if component["key"] == "dotnet":
                component.update(label=".NET 10 运行时", label_en=".NET 10 Runtime")
            if not component["ready"]:
                component["detail"] = "内置组件不可用，请检查安装包完整性"
    pilot_ready = bool(op_py_ok and pilot_py_ok and dotnet_rt_ok and dll_ok and ckpt_ok)
    ready = bool(op_py_ok) if IS_WIN and not runtime else pilot_ready
    if IS_WIN and not runtime:
        for component in components:
            if component["key"] in ("pilot_python", "dotnet", "simulator", "checkpoint"):
                component["optional"] = True
            elif component["key"] == "uv" and op_py_ok:
                component["optional"] = True
    missing_labels = [c["label"] for c in components if not c["ready"] and not c.get("optional")]

    return {
        "ok": True,
        "ready": ready,
        "pilot_ready": pilot_ready,
        "project_root": str(root),
        "default_mirror": "tuna",
        "mirrors": mirror_options(),
        "nvidia_gpu": gpu_info,
        "torch_cuda_version": torch_cuda_version,
        "torch_cuda_available": torch_cuda_available,
        "components": components,
        "summary": (
            "操作层与 HearthPilot 推理层全部运行依赖已就绪，可直接启动 AI 模型评测"
            if pilot_ready
            else "内置组件不可用，请检查安装包完整性"
            if runtime
            else "Windows 盒子运行环境已就绪，可按需安装 HearthPilot"
            if ready
            else f"初次使用待配置 {len(missing_labels)} 项依赖：{'、'.join(missing_labels)}"
        ),
    }


def _stream_command(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    emit: Callable[[str], None],
) -> int:
    emit(f"$ {' '.join(cmd)}")
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.rstrip("\r\n")
        if line:
            emit(line)
    return proc.wait()


def _install_uv_from_pypi_wheel_win(
    *,
    mirror_cfg: dict[str, Any],
    emit: Callable[[str], None],
) -> Optional[str]:
    import hashlib
    import urllib.parse
    import zipfile

    simple_urls = [f"{mirror_cfg['pypi_index'].rstrip('/')}/uv/"]
    for key in ("tuna", "ustc", "official"):
        u = f"{MIRROR_SOURCES[key]['pypi_index'].rstrip('/')}/uv/"
        if u not in simple_urls:
            simple_urls.append(u)

    dest_dir = Path.home() / ".local" / "bin"
    dest_dir.mkdir(parents=True, exist_ok=True)
    for simple_url in simple_urls:
        try:
            emit(f"[1/6] 正在通过 PyPI 镜像直接提取 Windows uv：{simple_url}")
            with urllib.request.urlopen(simple_url, timeout=20) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            matches = re.findall(r'href=["\']([^"\']*win_amd64\.whl[^"\']*)["\']', html, flags=re.IGNORECASE)
            if not matches:
                continue
            raw_href = matches[-1]
            sha_m = re.search(r"#sha256=([0-9a-fA-F]{64})", raw_href)
            expected_sha = sha_m.group(1).lower() if sha_m else None
            whl_url = urllib.parse.urljoin(simple_url, raw_href.split("#", 1)[0])
            with tempfile.NamedTemporaryFile(suffix=".whl", delete=False) as tf:
                tmp_whl = Path(tf.name)
            try:
                urllib.request.urlretrieve(whl_url, str(tmp_whl))
                if expected_sha:
                    actual = hashlib.sha256(tmp_whl.read_bytes()).hexdigest().lower()
                    if actual != expected_sha:
                        raise RuntimeError(f"SHA256 mismatch: {actual} != {expected_sha}")
                extracted_uv = False
                with zipfile.ZipFile(tmp_whl, "r") as zf:
                    for member in zf.namelist():
                        low = member.lower()
                        if low.endswith(("/scripts/uv.exe", "/scripts/uvx.exe", "/scripts/uvw.exe")):
                            target = dest_dir / Path(member).name
                            target.write_bytes(zf.read(member))
                            if target.name.lower() == "uv.exe":
                                extracted_uv = True
                uv_path = dest_dir / "uv.exe"
                if extracted_uv and uv_path.is_file():
                    emit(f"[1/6] 已通过镜像包提取 uv：{uv_path}")
                    return str(uv_path)
            finally:
                try:
                    tmp_whl.unlink(missing_ok=True)
                except Exception:
                    pass
        except Exception as exc:
            emit(f"[1/6] 当前镜像提取 uv 失败，将自动切换下一源：{exc}")
    return None


def _install_uv_if_missing(
    *,
    project_root: Path,
    mirror_cfg: dict[str, Any],
    env: dict[str, str],
    emit: Callable[[str], None],
) -> str:
    existing = find_uv_binary(env)
    if existing:
        emit(f"[1/6] 已检测到 uv：{existing}")
        return existing

    emit(f"[1/6] 正在通过 {mirror_cfg['label']} 安装 uv 包管理器…")
    sys_py = _find_usable_python(env)
    if sys_py:
        rc = _stream_command(
            [
                sys_py,
                "-m",
                "pip",
                "install",
                "--user",
                "-U",
                "uv",
                "-i",
                mirror_cfg["pypi_index"],
                "--trusted-host",
                mirror_cfg["pypi_host"],
            ],
            cwd=project_root,
            env=env,
            emit=emit,
        )
        if rc == 0:
            try:
                user_base = subprocess.run(
                    [sys_py, "-m", "site", "--user-base"],
                    capture_output=True,
                    text=True,
                    timeout=4,
                    env=env,
                ).stdout.strip()
                if user_base:
                    user_bin = Path(user_base) / ("Scripts" if IS_WIN else "bin")
                    uv_cand = user_bin / ("uv.exe" if IS_WIN else "uv")
                    if uv_cand.is_file():
                        return str(uv_cand)
            except Exception:
                pass
            found = find_uv_binary(env)
            if found:
                return found

    if IS_WIN:
        wheel_uv = _install_uv_from_pypi_wheel_win(mirror_cfg=mirror_cfg, emit=emit)
        if wheel_uv:
            return wheel_uv

    emit("[1/6] pip / 镜像轮子通道未直接产出 uv，正在回退至 Astral 官方安装脚本…")
    if IS_WIN:
        rc = _stream_command(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                "irm https://astral.sh/uv/install.ps1 | iex",
            ],
            cwd=project_root,
            env=env,
            emit=emit,
        )
    else:
        rc = _stream_command(
            ["/bin/sh", "-c", "curl -LsSf https://astral.sh/uv/install.sh | sh"],
            cwd=project_root,
            env=env,
            emit=emit,
        )
    found = find_uv_binary(_augmented_env())
    if rc != 0 or not found:
        raise RuntimeError("自动安装 uv 失败，请检查网络连接或切换镜像源后重试。")
    return found


def _sync_python_environments(
    *,
    uv_bin: str,
    project_root: Path,
    mirror_cfg: dict[str, Any],
    env: dict[str, str],
    emit: Callable[[str], None],
    include_pilot: bool = True,
) -> None:
    emit(f"[2/6] 正在通过 {mirror_cfg['label']} 同步操作层 Python 3.12 虚拟环境 (pyproject.toml)…")
    sync_env = dict(env)
    sync_env["UV_DEFAULT_INDEX"] = mirror_cfg["pypi_index"]
    sync_env["PIP_INDEX_URL"] = mirror_cfg["pypi_index"]
    groups = ["--group", "pilot"] if IS_WIN and include_pilot else []
    if IS_WIN and not include_pilot:
        groups += ["--inexact"]  # Preserve an existing HearthPilot installation.
    index_args = ["--frozen"] if IS_WIN else ["--default-index", mirror_cfg["pypi_index"]]
    rc = _stream_command(
        [uv_bin, "sync", "--python", "3.12", *index_args, *groups],
        cwd=project_root,
        env=sync_env,
        emit=emit,
    )
    if rc != 0 and mirror_cfg["key"] != "official":
        emit("[2/6] 当前镜像源部分包拉取异常，正在自动回退至官方 PyPI 源补齐…")
        fallback_env = dict(env)
        fallback_env["UV_DEFAULT_INDEX"] = MIRROR_SOURCES["official"]["pypi_index"]
        fallback_env["PIP_INDEX_URL"] = MIRROR_SOURCES["official"]["pypi_index"]
        fallback_cmd = (
            [uv_bin, "sync", "--python", "3.12", *index_args, *groups]
            if IS_WIN
            else [uv_bin, "sync", "--python", "3.12"]
        )
        rc = _stream_command(
            fallback_cmd,
            cwd=project_root,
            env=fallback_env,
            emit=emit,
        )
    if rc != 0:
        raise RuntimeError(f"同步操作层 Python 依赖失败（退出码 {rc}）。")

    # Explicitly install HearthPilot's own requirements.txt into the same .venv!
    pilot_req = _pilot_root(project_root) / "requirements.txt"
    venv_py = find_venv_python(project_root)
    if include_pilot and not IS_WIN and pilot_req.is_file() and venv_py is not None:
        emit(f"[2/6] 正在同步 HearthPilot 推理层 Python 依赖 ({pilot_req.relative_to(project_root)})…")
        rc_pilot = _stream_command(
            [
                uv_bin,
                "pip",
                "install",
                "--python",
                str(venv_py),
                "-r",
                str(pilot_req),
                "--default-index",
                mirror_cfg["pypi_index"],
            ],
            cwd=project_root,
            env=sync_env,
            emit=emit,
        )
        if rc_pilot != 0 and mirror_cfg["key"] != "official":
            emit("[2/6] 正在回退官方 PyPI 源补齐 HearthPilot Python 依赖…")
            rc_pilot = _stream_command(
                [
                    uv_bin,
                    "pip",
                    "install",
                    "--python",
                    str(venv_py),
                    "-r",
                    str(pilot_req),
                ],
                cwd=project_root,
                env=env,
                emit=emit,
            )
        if rc_pilot != 0:
            raise RuntimeError(f"安装 HearthPilot/requirements.txt 失败（退出码 {rc_pilot}）。")


def install_windows_cuda_torch(
    *,
    uv_bin: Optional[str] = None,
    project_root: Path,
    mirror_cfg: dict[str, Any],
    env: dict[str, str],
    emit: Callable[[str], None],
    progress: Callable[[str, int | None, int | None], None] | None = None,
) -> bool:
    """Install CUDA on request into user data (packaged) or the development venv."""
    if not IS_WIN:
        return False

    gpu_info = detect_windows_nvidia_gpu(env)
    if not gpu_info["available"]:
        return False

    if os.getenv("HPC_RUNTIME"):
        from cuda_runtime import install
        return install(project_root, _stream_command, emit, mirror=mirror_cfg.get("key", "tuna"), progress=progress)

    from cuda_runtime import _run_cuda_smoke, probe_nvidia_gpu_details, select_cuda_plan

    venv_py = find_venv_python(project_root)
    if venv_py is None or not venv_py.is_file():
        raise RuntimeError("未找到 .venv Python，请先完成基础运行环境初始化。")

    uv_exe = uv_bin or _install_uv_if_missing(project_root=project_root, mirror_cfg=mirror_cfg, env=env, emit=emit)
    _, pilot_ok, _, _, torch_meta = _check_venv_packages(project_root, venv_py, env)
    if pilot_ok and torch_meta.get("cuda_version") and torch_meta.get("cuda_available"):
        smoke_ok = True
        if venv_py.stat().st_size > 0:
            smoke_ok, _ = _run_cuda_smoke(None, python_exe=str(venv_py))
        if smoke_ok:
            emit(
                f"[CUDA] 已检测到 {gpu_info['gpu_name']} 且 PyTorch CUDA {torch_meta['cuda_version']} 真实 GPU 推理已就绪，无需重复安装。"
            )
            return True

    selected_gpu = dict(gpu_info)
    if not selected_gpu.get("driver_version"):
        detailed_gpu = probe_nvidia_gpu_details()
        if detailed_gpu.get("available"):
            selected_gpu = detailed_gpu
    plan = select_cuda_plan(selected_gpu, mirror=mirror_cfg.get("key", "tuna"))
    driver_note = f"，驱动 {plan['driver_version']}" if plan.get("driver_version") else ""
    emit(f"[CUDA] 检测到 NVIDIA 显卡（{plan['gpu_name']}{driver_note}），自动选择 {plan['tag'].upper()} 版 PyTorch…")

    last_rc = 1
    for idx_url in plan["indexes"]:
        if progress is not None:
            progress("downloading", None, None)
        emit(f"[CUDA] 正在从 {idx_url} 拉取并安装 {plan['tag'].upper()} 版 PyTorch (torch>=2.3)…")
        last_rc = _stream_command(
            [
                uv_exe,
                "pip",
                "install",
                "--python",
                str(venv_py),
                "--reinstall-package",
                "torch",
                "torch>=2.3",
                "--index-url",
                idx_url,
            ],
            cwd=project_root,
            env=env,
            emit=emit,
        )
        if last_rc == 0:
            break
        emit(f"[CUDA] 当前源安装失败（退出码 {last_rc}），准备切换下一源重试…")

    if last_rc != 0:
        raise RuntimeError(f"安装 {plan['tag'].upper()} 版 PyTorch 失败（退出码 {last_rc}）。")

    if progress is not None:
        progress("verifying", None, None)
    _, pilot_ok_after, _, pilot_detail_after, torch_meta_after = _check_venv_packages(project_root, venv_py, env)
    if not (pilot_ok_after and torch_meta_after.get("cuda_available")):
        raise RuntimeError(f"CUDA 版 PyTorch 安装完成但未能启用 CUDA：{pilot_detail_after}")

    smoke_detail = f"CUDA {torch_meta_after.get('cuda_version') or plan['tag']}"
    if venv_py.stat().st_size > 0:
        smoke_ok, smoke_detail = _run_cuda_smoke(None, python_exe=str(venv_py))
        if not smoke_ok:
            raise RuntimeError(
                f"CUDA ({plan['tag'].upper()}) 版 PyTorch 安装完成但真实 GPU 矩阵推理校验未通过：{smoke_detail}，请检查显卡驱动版本。"
            )

    emit(f"[CUDA] {plan['tag'].upper()} 版 PyTorch 安装与 GPU 实机推理验证成功！（{smoke_detail}）")
    return True


def _install_dotnet10_if_needed(
    *,
    project_root: Path,
    mirror_cfg: dict[str, Any],
    env: dict[str, str],
    need_sdk: bool,
    emit: Callable[[str], None],
) -> str:
    dotnet_bin = find_dotnet_binary(env)
    has_rt, has_sdk, detail = _check_dotnet10(dotnet_bin, project_root, env)
    if dotnet_bin and has_rt and (has_sdk or not need_sdk):
        emit(f"[3/6] 已检测到 HearthPilot 所需的 .NET 10 环境：{detail}")
        return dotnet_bin

    req_sdk = _read_required_dotnet_sdk(project_root)
    emit(
        f"[3/6] 正在为 HearthPilot 自动下载安装 .NET 10 SDK (>= {req_sdk[0]}.{req_sdk[1]}.{req_sdk[2]}) 至 ~/.dotnet…"
    )
    install_dir = Path.home() / ".dotnet"
    install_dir.mkdir(parents=True, exist_ok=True)
    opener = urllib.request.build_opener()

    if IS_WIN:
        script_urls = [
            "https://builds.dotnet.microsoft.com/dotnet/scripts/v1/dotnet-install.ps1",
            "https://dot.net/v1/dotnet-install.ps1",
        ]
        script_path = Path(tempfile.gettempdir()) / "hpc-dotnet-install.ps1"
        downloaded = False
        for url in script_urls:
            try:
                with opener.open(url, timeout=25) as resp:
                    script_path.write_bytes(resp.read())
                downloaded = True
                break
            except Exception as exc:
                emit(f"  尝试下载安装脚本 {url} 失败：{exc}")
        if not downloaded:
            raise RuntimeError("下载 dotnet-install.ps1 失败，请检查网络连接。")

        installed = False
        for feed in mirror_cfg["dotnet_feeds"]:
            rc = _stream_command(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(script_path),
                    "-Channel",
                    "10.0",
                    "-Quality",
                    "GA",
                    "-InstallDir",
                    str(install_dir),
                    "-AzureFeed",
                    feed,
                ],
                cwd=project_root,
                env=env,
                emit=emit,
            )
            if rc == 0:
                installed = True
                break
    else:
        script_urls = [
            "https://builds.dotnet.microsoft.com/dotnet/scripts/v1/dotnet-install.sh",
            "https://dot.net/v1/dotnet-install.sh",
        ]
        script_path = Path(tempfile.gettempdir()) / "hpc-dotnet-install.sh"
        downloaded = False
        for url in script_urls:
            try:
                with opener.open(url, timeout=25) as resp:
                    script_path.write_bytes(resp.read())
                os.chmod(script_path, 0o755)
                downloaded = True
                break
            except Exception as exc:
                emit(f"  尝试下载安装脚本 {url} 失败：{exc}")
        if not downloaded:
            raise RuntimeError("下载 dotnet-install.sh 失败，请检查网络连接。")

        installed = False
        for feed in mirror_cfg["dotnet_feeds"]:
            rc = _stream_command(
                [
                    "/bin/bash",
                    str(script_path),
                    "--channel",
                    "10.0",
                    "--quality",
                    "GA",
                    "--install-dir",
                    str(install_dir),
                    "--azure-feed",
                    feed,
                ],
                cwd=project_root,
                env=env,
                emit=emit,
            )
            if rc == 0:
                installed = True
                break

    fresh_bin = str(install_dir / ("dotnet.exe" if IS_WIN else "dotnet"))
    if not Path(fresh_bin).is_file():
        fresh_bin = find_dotnet_binary(_augmented_env()) or ""
    if not installed or not fresh_bin:
        raise RuntimeError("自动安装 .NET 10.0 SDK 失败，请检查网络后重试。")
    return fresh_bin


def _build_and_verify_simulator(
    *,
    dotnet_bin: str,
    project_root: Path,
    mirror_cfg: dict[str, Any],
    force_rebuild: bool,
    env: dict[str, str],
    emit: Callable[[str], None],
) -> None:
    pilot_dir = _pilot_root(project_root)
    exp_dll = pilot_dir / "exp" / "bin" / "Release" / "net10.0" / "Experiment.dll"
    exp_csproj = pilot_dir / "exp" / "Experiment.csproj"
    if not exp_csproj.is_file():
        raise RuntimeError(f"未找到 HearthPilot C# 工程：{exp_csproj}")

    if not exp_dll.is_file() or force_rebuild:
        emit(f"[4/6] 正在还原 HearthPilot / FasterStone NuGet 依赖（镜像策略：{mirror_cfg['key']}）…")
        restored = False
        for nuget_src in mirror_cfg["nuget_sources"]:
            rc_res = _stream_command(
                [dotnet_bin, "restore", str(exp_csproj), "--source", nuget_src],
                cwd=pilot_dir,
                env=env,
                emit=emit,
            )
            if rc_res == 0:
                restored = True
                break
            emit(f"  NuGet 源 {nuget_src} 还原未通过，正在尝试备用 NuGet 源…")
        if not restored:
            _stream_command(
                [dotnet_bin, "restore", str(exp_csproj)],
                cwd=pilot_dir,
                env=env,
                emit=emit,
            )

        emit("[4/6] 正在编译 HearthPilot FasterStone 离线模拟引擎 (Experiment.csproj -c Release)…")
        rc = _stream_command(
            [dotnet_bin, "build", str(exp_csproj), "-c", "Release", "--no-restore"],
            cwd=pilot_dir,
            env=env,
            emit=emit,
        )
        if rc != 0:
            rc = _stream_command(
                [dotnet_bin, "build", str(exp_csproj), "-c", "Release"],
                cwd=pilot_dir,
                env=env,
                emit=emit,
            )
        if rc != 0 or not exp_dll.is_file():
            raise RuntimeError(f"编译 Experiment.dll 失败（退出码 {rc}）。")
    else:
        emit(f"[4/6] FasterStone 模拟引擎已存在：{exp_dll.relative_to(project_root)}")

    emit("[4/6] 正在执行 HearthPilot 模拟器离线冒烟自检 (advisor-live-smoke)…")
    rc_smoke = _stream_command(
        [dotnet_bin, str(exp_dll), "advisor-live-smoke"],
        cwd=pilot_dir,
        env=env,
        emit=emit,
    )
    if rc_smoke != 0:
        raise RuntimeError(f"FasterStone 模拟器冒烟测试 (advisor-live-smoke) 未通过（退出码 {rc_smoke}）。")


def _download_checkpoint_if_missing(
    *,
    project_root: Path,
    mirror_cfg: dict[str, Any],
    emit: Callable[[str], None],
) -> Path:
    ckpt_dir = _pilot_root(project_root) / "checkpoints"
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(ckpt_dir.glob("*.pt"))
    target_ckpt = ckpt_dir / DEFAULT_CHECKPOINT_FILENAME

    if target_ckpt.is_file():
        digest = _compute_sha256(target_ckpt)
        if digest.lower() == DEFAULT_CHECKPOINT_SHA256.lower():
            emit(f"[5/6] HearthPilot 模型权重已就绪且 SHA-256 校验通过：{target_ckpt.name}")
            return target_ckpt
        emit(f"[5/6] 检测到本地 {target_ckpt.name} SHA-256 不匹配，准备重新下载…")
    elif existing:
        emit(f"[5/6] 已检测到自定义 HearthPilot 模型权重：{existing[0].name}")
        return existing[0]

    emit(f"[5/6] 正在下载 HearthPilot 官方策略估值模型权重 {DEFAULT_CHECKPOINT_FILENAME} (约 52 MB)…")
    tmp_path = ckpt_dir / f".{DEFAULT_CHECKPOINT_FILENAME}.downloading"

    last_err = ""
    for url in mirror_cfg["checkpoint_urls"]:
        try:
            emit(f"  尝试下载源：{url}")
            req = urllib.request.Request(url, headers={"User-Agent": "HearthPilot-Client-Bootstrap/1.4"})
            with urllib.request.urlopen(req, timeout=45) as resp:
                total = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                next_report_pct = 10
                hasher = hashlib.sha256()
                with tmp_path.open("wb") as out_f:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        out_f.write(chunk)
                        hasher.update(chunk)
                        downloaded += len(chunk)
                        if total > 0:
                            pct = int(downloaded * 100 / total)
                            if pct >= next_report_pct:
                                emit(
                                    f"  下载进度：{pct}% ({round(downloaded / (1024 * 1024), 1)} / "
                                    f"{round(total / (1024 * 1024), 1)} MB)"
                                )
                                next_report_pct = ((pct // 10) + 1) * 10
                digest = hasher.hexdigest()
                if digest.lower() != DEFAULT_CHECKPOINT_SHA256.lower():
                    raise RuntimeError(
                        f"下载文件 SHA-256 校验失败（期望 {DEFAULT_CHECKPOINT_SHA256[:12]}…，实际 {digest[:12]}…）"
                    )
                tmp_path.replace(target_ckpt)
                sums_file = ckpt_dir / "SHA256SUMS.txt"
                if not sums_file.is_file():
                    sums_file.write_text(
                        f"{DEFAULT_CHECKPOINT_SHA256}  {DEFAULT_CHECKPOINT_FILENAME}\n",
                        encoding="utf-8",
                    )
                emit(f"[5/6] 模型权重下载完成并通过 SHA-256 完整性校验：{target_ckpt.name}")
                return target_ckpt
        except Exception as exc:
            last_err = str(exc)
            emit(f"  当前下载源未成功：{last_err}")
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except Exception:
                pass

    raise RuntimeError(f"自动下载 HearthPilot 模型权重失败：{last_err}")


def _provision_hearthstone_log_config(
    *,
    project_root: Path,
    env: dict[str, str],
    emit: Callable[[str], None],
) -> None:
    venv_py = find_venv_python(project_root)
    hs_cfg_py = _pilot_root(project_root) / "client" / "hs_config.py"
    if not venv_py or not hs_cfg_py.is_file():
        return
    emit("[6/6] 正在通过 HearthPilot 自动校准《炉石传说》log.config 与 client.config（解除 10MB 日志上限）…")
    code = (
        "import sys; "
        f"sys.path.insert(0, {str(hs_cfg_py.parent)!r}); "
        "import hs_config; "
        "lp, lc = hs_config.ensure_log_config(); "
        "cp, cc = hs_config.ensure_client_config(size_limit=-1); "
        "print(f'log.config: {lp} (updated={lc}) | client.config: {cp} (updated={cc})')"
    )
    _stream_command([str(venv_py), "-c", code], cwd=project_root, env=env, emit=emit)


def run_bootstrap_install(
    *,
    project_root: Optional[Path] = None,
    mirror: str = "tuna",
    force_sync: bool = False,
    force_rebuild_dotnet: bool = False,
    include_pilot: bool = True,
    emit: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    root = Path(project_root or _default_repo_root()).resolve()
    if os.getenv("HPC_RUNTIME"):
        raise RuntimeError("内置运行环境禁止在线同步")
    mirror_key = normalize_mirror(mirror)
    mirror_cfg = MIRROR_SOURCES[mirror_key]
    log_fn = emit or (lambda msg: print(msg, flush=True))

    include_pilot = include_pilot or not IS_WIN
    target = "HearthPilot-Client + HearthPilot" if include_pilot else "Windows 外部适配器模式"
    log_fn(f"=== 开始配置 {target}（镜像源：{mirror_cfg['label']}）===")
    env = _augmented_env()

    uv_bin = _install_uv_if_missing(
        project_root=root,
        mirror_cfg=mirror_cfg,
        env=env,
        emit=log_fn,
    )
    env = _augmented_env()

    venv_py = find_venv_python(root)
    op_ok, pilot_ok, op_detail, pilot_detail, torch_cuda_meta = _check_venv_packages(root, venv_py, env)
    if not op_ok or (include_pilot and not pilot_ok) or force_sync:
        _sync_python_environments(
            uv_bin=uv_bin,
            project_root=root,
            mirror_cfg=mirror_cfg,
            env=env,
            emit=log_fn,
            include_pilot=include_pilot,
        )
    else:
        log_fn(f"[2/6] 操作层与 HearthPilot Python 环境已就绪：{op_detail} | {pilot_detail}")

    if not include_pilot:
        _provision_hearthstone_log_config(project_root=root, env=env, emit=log_fn)
        return probe_environment(root)

    exp_dll = _pilot_root(root) / "exp" / "bin" / "Release" / "net10.0" / "Experiment.dll"
    need_sdk = force_rebuild_dotnet or (not exp_dll.is_file())
    dotnet_bin = _install_dotnet10_if_needed(
        project_root=root,
        mirror_cfg=mirror_cfg,
        env=env,
        need_sdk=need_sdk,
        emit=log_fn,
    )
    env = _augmented_env()

    _build_and_verify_simulator(
        dotnet_bin=dotnet_bin,
        project_root=root,
        mirror_cfg=mirror_cfg,
        force_rebuild=force_rebuild_dotnet,
        env=env,
        emit=log_fn,
    )

    _download_checkpoint_if_missing(
        project_root=root,
        mirror_cfg=mirror_cfg,
        emit=log_fn,
    )

    _provision_hearthstone_log_config(
        project_root=root,
        env=env,
        emit=log_fn,
    )

    final_status = probe_environment(root)
    if final_status["pilot_ready"]:
        log_fn("=== 运行时与 HearthPilot 推理层全部配置完成，HearthPilot-Client 已就绪！===")
    else:
        log_fn(f"=== 环境配置结束，当前状态：{final_status['summary']} ===")
    return final_status


class EnvInstallManager:
    """Thread-safe background installer for `web_ui.py` HTTP polling."""

    def __init__(self, project_root: Path) -> None:
        self._root = project_root
        self._lock = threading.Lock()
        self._probe_lock = threading.Lock()
        self._running = False
        self._mirror = "tuna"
        self._logs: list[str] = []
        self._last_error: Optional[str] = None
        self._started_at: Optional[float] = None
        self._finished_at: Optional[float] = None
        self._last_env: Optional[dict[str, Any]] = None
        self._last_probe_at: float = 0.0

    def snapshot(self, *, force_probe: bool = False) -> dict[str, Any]:
        with self._lock:
            running = self._running
            cached = dict(self._last_env) if self._last_env is not None else None
            last_probe_at = self._last_probe_at
            task = {
                "running": running,
                "mirror": self._mirror,
                "logs": list(self._logs[-300:]),
                "last_error": self._last_error,
                "started_at": self._started_at,
                "finished_at": self._finished_at,
            }
        # Avoid spawning probe subprocesses against .venv while uv sync is mutating files.
        if running and cached is not None and not force_probe:
            cached["installer"] = task
            return cached
        now = time.monotonic()
        if not force_probe and cached is not None and (now - last_probe_at) < 2.0:
            cached["installer"] = task
            return cached
        with self._probe_lock:
            with self._lock:
                if not force_probe and self._last_env is not None and (time.monotonic() - self._last_probe_at) < 2.0:
                    env = dict(self._last_env)
                    env["installer"] = task
                    return env
            env = probe_environment(self._root)
            with self._lock:
                self._last_env = dict(env)
                self._last_probe_at = time.monotonic()
        env["installer"] = task
        return env

    def start(
        self,
        *,
        mirror: str = "tuna",
        force_sync: bool = True,
        force_rebuild_dotnet: bool = False,
        include_pilot: bool = True,
        log_callback: Optional[Callable[[str], None]] = None,
    ) -> tuple[bool, str]:
        m_key = normalize_mirror(mirror)
        with self._lock:
            if self._running:
                return False, "环境安装任务正在运行中，请等待当前进度完成"
            self._running = True
            self._mirror = m_key
            self._logs = []
            self._last_error = None
            self._started_at = time.time()
            self._finished_at = None

        def _emit(line: str) -> None:
            stamp = time.strftime("%H:%M:%S")
            entry = f"[{stamp}] {line}"
            with self._lock:
                self._logs.append(entry)
                if len(self._logs) > 600:
                    self._logs = self._logs[-600:]
            if log_callback:
                try:
                    log_callback(line)
                except Exception:
                    pass

        def _worker() -> None:
            try:
                run_bootstrap_install(
                    project_root=self._root,
                    mirror=m_key,
                    force_sync=force_sync,
                    force_rebuild_dotnet=force_rebuild_dotnet,
                    include_pilot=include_pilot,
                    emit=_emit,
                )
            except Exception as exc:
                err_msg = str(exc)
                _emit(f"[ERROR] {err_msg}")
                with self._lock:
                    self._last_error = err_msg
            finally:
                try:
                    refreshed = probe_environment(self._root)
                except Exception:
                    refreshed = None
                with self._lock:
                    if refreshed is not None:
                        self._last_env = dict(refreshed)
                        self._last_probe_at = time.monotonic()
                    self._running = False
                    self._finished_at = time.time()

        threading.Thread(target=_worker, name="hs-env-bootstrap", daemon=True).start()
        return True, f"已启动环境下载与配置（镜像源：{MIRROR_SOURCES[m_key]['label']}）"


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = argparse.ArgumentParser(description="HearthPilot-Client + HearthPilot Environment Bootstrapper")
    parser.add_argument("--probe-json", action="store_true", help="Output environment status as JSON")
    parser.add_argument(
        "--mirror",
        default="tuna",
        choices=list(MIRROR_SOURCES.keys()),
        help="Package mirror source: tuna | ustc | official",
    )
    parser.add_argument("--force-sync", action="store_true", help="Force re-run uv sync & hearthpilot requirements")
    parser.add_argument("--force-rebuild", action="store_true", help="Force dotnet build Experiment.csproj")
    parser.add_argument("--project-root", default="", help="Explicit project root directory")
    parser.add_argument("--box-only", action="store_true", help="Install only the Windows box runtime")
    parser.add_argument("--cuda-only", action="store_true", help="Upgrade .venv PyTorch to CUDA 12.4 on NVIDIA Windows PC")
    args = parser.parse_args(argv)

    root = Path(args.project_root).resolve() if args.project_root else _default_repo_root()
    if args.probe_json:
        print(json.dumps(probe_environment(root), ensure_ascii=False))
        return 0

    if args.cuda_only:
        try:
            env = _augmented_env()
            mirror_cfg = MIRROR_SOURCES.get(args.mirror, MIRROR_SOURCES["tuna"])
            ok = install_windows_cuda_torch(
                project_root=root,
                mirror_cfg=mirror_cfg,
                env=env,
                emit=lambda line: print(line, flush=True),
            )
            return 0 if ok else 1
        except Exception as exc:
            print(f"[ERROR] {exc}", file=sys.stderr, flush=True)
            return 1

    try:
        st = run_bootstrap_install(
            project_root=root,
            mirror=args.mirror,
            force_sync=args.force_sync,
            force_rebuild_dotnet=args.force_rebuild,
            include_pilot=not args.box_only,
        )
        return 0 if st.get("ready" if IS_WIN and args.box_only else "pilot_ready") else 1
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
