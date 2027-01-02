"""HearthPilot training, paired evaluation, deck preview, and model repository service.

Manages:
1. Hardware & training environment readiness probing (Apple Silicon MPS / CUDA / CPU, RAM,
   PyTorch, .NET 10, FasterStone `Experiment.dll`, checkpoints)
2. Hardware-calibrated time-budget training plan estimation (`recommend_plan`)
3. Real-time subprocess lifecycle for ExIt online self-play training, offline rollout training,
   and paired model evaluation (`training_worker.py`)
4. Persistent model management under `<PROJECT_ROOT>/data/hearthpilot_training/`:
   - Auto-discovery of official checkpoints in `HearthPilot/checkpoints/`
   - Local trained runs, imported `.pt` weights, and restored `.zip` training backups
   - Renaming (`maxlength=64`), `.pt` export, full-run `.zip` backup export, `.pt`/`.zip` import
   - Explicit active inference model switching & hot-reload (`HearthPilotPlanner.reload_checkpoint`)
"""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from datetime import datetime
from filecmp import cmp
from hashlib import sha256
import io
import json
import math
import os
import platform
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from typing import Any, Callable, Literal, Optional

from hpc_operator.perception import config
from hpc_operator.core.log_tail import bounded_lines, bounded_log_text, log_page
from .custom_pilot import infer_pilot_root_target_deck
from .deck_utils import (
    decode_deckstring,
    check_deck_pool_coverage,
    compute_deck_signature,
    list_builtin_decks,
    match_builtin_deck_by_code,
    preview_builtin_or_custom_deck,
    validate_decks,
)
from .planner import (
    ARRIVER_ROOT,
    DEFAULT_PILOT_ROOT,
    HearthPilotPlanner,
    PROJECT_ROOT,
    _find_latest_decks_log,
    list_checkpoints,
    list_strategy_deck_codes,
    list_strategy_labels,
    match_live_deck_archetype,
    parse_decks_log_file,
    probe_hearthpilot_environment,
    resolve_hearthpilot_paths,
)
from ._training_metadata import (
    PORTABLE_MANIFEST_FILENAME,
    is_portable_model_path,
    is_portable_zip_bytes,
    read_portable_manifest,
    EVENT_PREFIX,
    OPTIMIZER_STATE_FILENAME,
    RESUME_STATE_FILENAME,
    _atomic_write_json,
)
from .official_bundle import (
    OFFICIAL_ARCHIVE_SIZE_BYTES,
    OFFICIAL_BUNDLE_DISPLAY_NAME,
    OFFICIAL_BUNDLE_MODEL_ID,
    OFFICIAL_BUNDLE_SENTINEL,
    OFFICIAL_BUNDLE_SOURCE_LABEL,
    download_and_install_official_bundle,
    inspect_official_bundle,
    is_official_bundle_spec,
    remove_official_bundle,
)

OFFICIAL_RECOMMENDED_FILENAME = "hearthpilot-r12a-eotv3-mild-18k.pt"
ALLOWED_GAMES_PER_ROUND = (2, 4, 8, 16, 24, 32)
ALLOWED_EVAL_SIZES = (4, 8, 16, 40, 100, 250, 400, 500)
CURVE_GAMES_PER_MODEL = 40
CURVE_FIRST_SEED = 6800000
DEEP_EVAL_FIRST_SEED = 6801000
ROUND_MODEL_ID = re.compile(r"(run:[^:]+):round:([1-9][0-9]{0,3})")
TRAINING_LOG_HISTORY = 600
WORKER_EVENT_MAX_CHARS = 1024 * 1024
JOB_LIST_METADATA = ".job-list.json"


def _safe_filename(text: str, fallback: str = "hearthpilot-model") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "-", str(text or "").strip())
    cleaned = re.sub(r"\s+", "-", cleaned).strip("-. ")
    return (cleaned[:60] or fallback)


def _detect_windows_nvidia_gpu() -> dict[str, str]:
    """Detect NVIDIA GPU name & driver via nvidia-smi on Windows."""
    if os.name != "nt":
        return {"gpu_name": "", "driver_version": ""}
    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    candidates = [
        shutil.which("nvidia-smi"),
        str(sys_root / "System32" / "nvidia-smi.exe"),
        r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe",
    ]
    nvsmi = next((c for c in candidates if c and Path(c).is_file()), None)
    if not nvsmi:
        return {"gpu_name": "", "driver_version": ""}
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
            **kwargs,
        )
        if proc.returncode == 0:
            for line in (proc.stdout or "").splitlines():
                line = line.strip()
                if not line:
                    continue
                parts = [p.strip() for p in line.split(",", 1)]
                if parts[0]:
                    return {
                        "gpu_name": parts[0],
                        "driver_version": parts[1] if len(parts) > 1 else "",
                    }
    except Exception:
        pass
    return {"gpu_name": "", "driver_version": ""}


def _probe_torch_in_subprocess(py_exe: str) -> Optional[dict[str, Any]]:
    """Probe torch version & CUDA availability in a fresh .venv subprocess (avoids stale in-process imports)."""
    code = (
        "import json\n"
        "import torch\n"
        "cuda_ok = bool(torch.cuda.is_available())\n"
        "gpu_name = ''\n"
        "if cuda_ok:\n"
        "    try:\n"
        "        gpu_name = str(torch.cuda.get_device_name(0) or 'CUDA GPU')\n"
        "    except Exception:\n"
        "        gpu_name = 'CUDA GPU'\n"
        "print(json.dumps({\n"
        "    'torch_version': str(getattr(torch, '__version__', '')).split('+')[0],\n"
        "    'torch_cuda_version': str(getattr(getattr(torch, 'version', None), 'cuda', None) or ''),\n"
        "    'cuda_ok': cuda_ok,\n"
        "    'gpu_name': gpu_name,\n"
        "}))\n"
    )
    try:
        kwargs: dict[str, Any] = {}
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run(
            [py_exe, "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            **kwargs,
        )
        if proc.returncode == 0 and (proc.stdout or "").strip():
            return json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception:
        pass
    return None


def _detect_hardware_spec(
    *,
    project_root: Optional[Path] = None,
    force_subprocess_probe: bool = False,
) -> dict[str, Any]:
    cpu_brand = ""
    ram_gb = 0
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            cpu_brand = (out.stdout or "").strip()
        except Exception:
            pass
        try:
            out_mem = subprocess.run(
                ["/usr/sbin/sysctl", "-n", "hw.memsize"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            mem_bytes = int((out_mem.stdout or "0").strip() or "0")
            if mem_bytes > 0:
                ram_gb = round(mem_bytes / (1024 ** 3))
        except Exception:
            pass

    if not cpu_brand:
        cpu_brand = platform.processor() or platform.machine() or "本地处理器"
    if ram_gb <= 0:
        try:
            import psutil

            ram_gb = round(psutil.virtual_memory().total / (1024 ** 3))
        except Exception:
            ram_gb = 16

    torch_ok = False
    torch_version = ""
    torch_cuda_version = ""
    device = "cpu"
    gpu_name = ""
    if force_subprocess_probe and project_root is not None:
        sub_py = _find_python_executable(project_root)
        sub_info = _probe_torch_in_subprocess(sub_py) if sub_py else None
        if sub_info:
            torch_ok = True
            torch_version = str(sub_info.get("torch_version") or "")
            torch_cuda_version = str(sub_info.get("torch_cuda_version") or "")
            if sub_info.get("cuda_ok"):
                device = "cuda"
                gpu_name = str(sub_info.get("gpu_name") or "CUDA GPU")

    if not torch_ok:
        try:
            from .hardware import probe_torch_runtime_subprocess

            sub_info = probe_torch_runtime_subprocess(force=force_subprocess_probe)
            if sub_info.get("torch_ok"):
                torch_ok = True
                torch_version = str(sub_info.get("torch_version") or "").split("+")[0]
                torch_cuda_version = str(sub_info.get("torch_cuda_version") or "")
                if sub_info.get("cuda_ok"):
                    device = "cuda"
                    gpu_name = str(sub_info.get("gpu_name") or "CUDA GPU")
                elif sub_info.get("mps_ok"):
                    device = "mps"
                    gpu_name = "Apple Metal (MPS)"
                else:
                    device = "cpu"
        except Exception:
            torch_ok = False

    nvidia_gpu = _detect_windows_nvidia_gpu() if os.name == "nt" else {"gpu_name": "", "driver_version": ""}
    nvidia_gpu_name = gpu_name if device == "cuda" else nvidia_gpu.get("gpu_name", "")
    nvidia_driver_version = nvidia_gpu.get("driver_version", "")
    cuda_upgrade_recommended = bool(
        os.name == "nt" and torch_ok and device != "cuda" and nvidia_gpu_name
    )

    if device == "mps":
        device_badge = "MPS 已检出"
        start_button_device = "MPS"
    elif device == "cuda":
        device_badge = f"CUDA 已检出 ({gpu_name})" if gpu_name else "CUDA 已检出"
        start_button_device = "CUDA"
    else:
        device_badge = "CPU 模式" if torch_ok else "PyTorch 不可用"
        start_button_device = "CPU"

    hw_title = f"{cpu_brand} · {ram_gb} GB" if ram_gb > 0 else cpu_brand
    return {
        "cpu_brand": cpu_brand,
        "ram_gb": ram_gb,
        "hardware_label": hw_title,
        "torch_ok": torch_ok,
        "torch_version": torch_version,
        "torch_cuda_version": torch_cuda_version,
        "device": device,
        "gpu_name": gpu_name,
        "nvidia_gpu_name": nvidia_gpu_name,
        "nvidia_driver_version": nvidia_driver_version,
        "cuda_upgrade_recommended": cuda_upgrade_recommended,
        "device_badge": device_badge,
        "start_button_device": start_button_device,
    }


def _find_python_executable(project_root: Path) -> str:
    if os.getenv("HPC_RUNTIME"):
        return sys.executable
    candidates = (
        [
            project_root / ".venv" / "Scripts" / "python.exe",
            project_root / "runtime" / "python" / "python.exe",
        ]
        if os.name == "nt"
        else [
            project_root / ".venv" / "bin" / "python3",
            project_root / ".venv" / "bin" / "python",
        ]
    )
    for cand in candidates:
        if cand.is_file():
            return os.path.abspath(cand)
    return sys.executable


def _official_display_name(filename: str) -> tuple[str, bool]:
    if filename == OFFICIAL_RECOMMENDED_FILENAME:
        return "官方 HearthPilot R12a", True
    if "r12" in filename.lower():
        stem = Path(filename).stem
        return f"官方 {stem}", False
    return f"官方权重 · {Path(filename).stem}", False


def _validate_checkpoint_file(pt_path: Path) -> dict[str, Any]:
    """Verify `.pt` file is a genuine, compatible HearthPilot AutoStoneNet checkpoint."""
    if not pt_path.is_file() or pt_path.stat().st_size < 1024:
        raise ValueError("权重文件不存在或文件体积异常。")
    paths = resolve_hearthpilot_paths()
    exp_dir = str(Path(paths["exp_dir"]).resolve())
    loaded_mod = sys.modules.get("train_autostone")
    loaded_file = getattr(loaded_mod, "__file__", "") if loaded_mod is not None else ""
    if loaded_file and str(Path(loaded_file).resolve().parent) != exp_dir:
        from hpc_sim_pilot.planner import evict_pilot_module_cache

        evict_pilot_module_cache(paths["pilot_root"])
    if not sys.path or sys.path[0] != exp_dir:
        if exp_dir in sys.path:
            sys.path.remove(exp_dir)
        sys.path.insert(0, exp_dir)
    try:
        from train_autostone import load_checkpoint
        model, vocab = load_checkpoint(pt_path, "cpu")
    except Exception as exc:
        raise ValueError(f"权重无法由当前 HearthPilot 加载：{str(exc).splitlines()[0]}") from exc
    return {
        "vocab_size": len(vocab),
        "arch_version": model.config.arch_version,
        "d_model": model.config.d_model,
    }


class HearthPilotTrainingService:
    """Thread-safe singleton service backing `/api/training/*`, `/api/evaluation/*`, `/api/models/*`."""

    def __init__(
        self,
        *,
        project_root: Optional[Path] = None,
        log_sink: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self._project_root = Path(project_root or PROJECT_ROOT).resolve()
        self._storage_root = self._project_root / "data" / "hearthpilot_training"
        self._runs_dir = self._storage_root / "runs"
        self._imported_dir = self._storage_root / "imported"
        self._evals_dir = self._storage_root / "evaluations"
        self._exports_dir = self._storage_root / "exports"
        self._index_path = self._storage_root / "models_index.json"
        self._calibration_path = self._storage_root / "calibration.json"
        self._log_sink = log_sink

        for d in (self._runs_dir, self._imported_dir, self._evals_dir, self._exports_dir):
            d.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._hw_probe_lock = threading.Lock()
        self._model_switch_lock = threading.Lock()
        self._job_start_lock = threading.Lock()
        self._hw_cache: Optional[tuple[float, dict[str, Any]]] = None

        # CUDA PyTorch upgrade background task state
        self._cuda_lock = threading.RLock()
        self._cuda_running: bool = False
        self._cuda_ok: bool = False
        self._cuda_upgraded: bool = False
        self._cuda_error: Optional[str] = None
        self._cuda_logs: list[str] = []
        self._cuda_progress: dict[str, str | int | None] | None = None
        self._cuda_finished_at: Optional[float] = None

        # Official champion bundle on-demand download background task state
        self._bundle_lock = threading.RLock()
        self._bundle_running: bool = False
        self._bundle_ok: bool = False
        self._bundle_error: Optional[str] = None
        self._bundle_logs: list[str] = []
        self._bundle_progress: Optional[dict[str, Any]] = None
        self._bundle_cancel_event: Optional[threading.Event] = None
        self._bundle_finished_at: Optional[float] = None

        # Active training job runtime state
        self._train_proc: Optional[subprocess.Popen] = None
        self._train_state: dict[str, Any] = self._empty_train_state()
        self._train_log_seq: int = 0

        # Active evaluation job runtime state
        self._eval_proc: Optional[subprocess.Popen] = None
        self._eval_state: dict[str, Any] = self._empty_eval_state()
        self._eval_queue: deque[dict[str, Any]] = deque()
        self._eval_batch_info: Optional[dict[str, Any]] = None
        self._pending_auto_bind_eval: Optional[dict[str, Any]] = None

        self._restore_paused_run_on_boot()

    @staticmethod
    def _empty_train_state() -> dict[str, Any]:
        return {
            "status": "idle",  # idle | running | paused | completed | stopped | failed
            "run_id": "",
            "model_id": "",
            "model_name": "",
            "mode": "online",
            "device": "auto",
            "round": 0,
            "total_rounds": 0,
            "completed_rounds": 0,
            "percent": 0,
            "stage": -1,
            "stage_label": "等待开始",
            "games_done": 0,
            "games_target": 0,
            "total_games": 0,
            "current_text": "等待开始",
            "budget_minutes": 30,
            "started_at": None,
            "finished_at": None,
            "paused_at": None,
            "elapsed_sec": 0.0,
            "prior_elapsed_sec": 0.0,
            "pause_requested": False,
            "can_resume": False,
            "stopped_by_budget": False,
            "stopped_by_user": False,
            "saved_checkpoint": "",
            "saved_checkpoint_display": "",
            "primary_deck_label": "",
            "opponent_label": "",
            "start_model_id": "",
            "auto_eval_and_bind": False,
            "auto_bind_threshold_wr": 52.0,
            "post_bind_phase": "",  # "" | "evaluating" | "bound" | "not_met" | "skipped"
            "post_bind_summary": "",
            "custom_deck_code": "",
            "error": "",
            "metrics_history": [],
            "logs": deque(maxlen=TRAINING_LOG_HISTORY),
        }

    @staticmethod
    def _empty_eval_state() -> dict[str, Any]:
        return {
            "status": "idle",  # idle | running | completed | stopped | failed
            "eval_id": "",
            "before_model_id": "",
            "after_model_id": "",
            "scope": "pool",
            "games_per_model": 40,
            "games_done": 0,
            "games_total": 80,
            "percent": 0,
            "stage_text": "准备评测",
            "started_at": None,
            "finished_at": None,
            "error": "",
            "report": None,
            "batch": None,
        }

    def _emit_app_log(self, kind: str, msg: str) -> None:
        if self._log_sink is not None:
            try:
                self._log_sink(kind, msg)
            except Exception:
                pass

    # ------------------------------------------------------------------ Calibration & Plan
    def _load_calibration(self) -> dict[str, float]:
        if self._calibration_path.is_file():
            try:
                raw = json.loads(self._calibration_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return {str(k): float(v) for k, v in raw.items() if isinstance(v, (int, float))}
            except Exception:
                pass
        return {}

    def _record_calibrated_speed(self, device: str, sec_per_game: float) -> None:
        if not (1.0 <= sec_per_game <= 600.0):
            return
        with self._lock:
            cal = self._load_calibration()
            key = f"online_{device.lower()}"
            prev = cal.get(key)
            cal[key] = round(sec_per_game if prev is None else (0.65 * sec_per_game + 0.35 * prev), 2)
            try:
                self._calibration_path.write_text(
                    json.dumps(cal, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            except OSError:
                pass

    def _estimated_sec_per_game(self, device: str) -> tuple[float, bool]:
        cal = self._load_calibration()
        key = f"online_{device.lower()}"
        if key in cal and cal[key] > 0:
            return float(cal[key]), True
        defaults = {"cuda": 16.0, "mps": 26.0, "cpu": 48.0}
        return defaults.get(device.lower(), 30.0), False

    def recommend_plan(
        self,
        *,
        budget_minutes: int = 30,
        mode: str = "online",
        manual: bool = False,
        manual_games_per_round: int = 16,
        manual_rounds: int = 3,
        opponent_count: int = 0,
    ) -> dict[str, Any]:
        hw = self.hardware_info()
        device = hw["device"]
        budget = max(2, min(2880, int(budget_minutes or 30)))
        budget_sec = budget * 60.0
        min_games = max(2, int(opponent_count) * 2) if opponent_count > 0 else 2
        if min_games % 2 != 0:
            min_games += 1

        if mode == "offline":
            sec_per_round = 18.0
            calibrated = False
            if manual:
                rounds = max(1, min(1000, int(manual_rounds or 3)))
                est_sec = rounds * sec_per_round + 6.0
            else:
                rounds = max(1, min(40, int(max(1.0, (budget_sec - 6.0) // max(12.0, sec_per_round * 2)))))
                rounds = min(rounds, 12) if budget <= 30 else min(rounds, 50)
                est_sec = rounds * sec_per_round + 6.0
            est_min = max(1, round(est_sec / 60.0))
            return {
                "mode": "offline",
                "device": device,
                "budget_minutes": budget,
                "games_per_round": 0,
                "seeds_per_round": 0,
                "rounds": rounds,
                "total_games": 0,
                "min_games_per_round": 2,
                "estimated_minutes": est_min,
                "exceeds_budget": est_sec > budget_sec * 1.05,
                "calibrated": calibrated,
                "sec_per_game": 0.0,
            }

        sec_per_game, calibrated = self._estimated_sec_per_game(device)
        startup_sec = 8.0
        per_round_overhead = 5.0

        if manual:
            games = max(min_games, int(manual_games_per_round or 16))
            if games % 2 != 0:
                games += 1
            rounds = max(1, min(1000, int(manual_rounds or 3)))
            est_sec = startup_sec + rounds * (games * sec_per_game + per_round_overhead)
            est_min = max(1, round(est_sec / 60.0))
            return {
                "mode": "online",
                "device": device,
                "budget_minutes": budget,
                "games_per_round": games,
                "seeds_per_round": games // 2,
                "rounds": rounds,
                "total_games": games * rounds,
                "min_games_per_round": min_games,
                "estimated_minutes": est_min,
                "exceeds_budget": est_sec > budget_sec * 1.03,
                "calibrated": calibrated,
                "sec_per_game": round(sec_per_game, 1),
            }

        # Automatic recommendation tailored to budget_minutes
        allowed_games = [g for g in ALLOWED_GAMES_PER_ROUND if g >= min_games] or [min_games]
        target_sec = max(30.0, budget_sec * 0.90 - startup_sec)

        if budget <= 8:
            pref_games = allowed_games[0]
        elif budget <= 20:
            pref_games = next((g for g in allowed_games if g >= 8), allowed_games[-1])
        elif budget <= 90:
            pref_games = next((g for g in allowed_games if g >= 16), allowed_games[-1])
        else:
            # Long / overnight runs (e.g. 2h ~ 12h): 24 or 16 games per round gives frequent checkpoints!
            pref_games = next((g for g in allowed_games if g >= 24), allowed_games[-1])

        round_cost = pref_games * sec_per_game + per_round_overhead
        while round_cost > target_sec and pref_games > allowed_games[0]:
            smaller = [g for g in allowed_games if g < pref_games]
            if not smaller:
                break
            pref_games = smaller[-1]
            round_cost = pref_games * sec_per_game + per_round_overhead

        rounds = max(1, min(1000, int(target_sec // max(1.0, round_cost))))
        est_sec = startup_sec + rounds * round_cost
        est_min = max(1, round(est_sec / 60.0))
        return {
            "mode": "online",
            "device": device,
            "budget_minutes": budget,
            "games_per_round": pref_games,
            "seeds_per_round": pref_games // 2,
            "rounds": rounds,
            "total_games": pref_games * rounds,
            "min_games_per_round": min_games,
            "estimated_minutes": est_min,
            "exceeds_budget": est_sec > budget_sec * 1.05,
            "calibrated": calibrated,
            "sec_per_game": round(sec_per_game, 1),
        }

    # ------------------------------------------------------------------ Environment & Hardware
    def hardware_info(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if (
                self._hw_cache is not None
                and (now - self._hw_cache[0]) < 60.0
                and not self._cuda_upgraded
            ):
                return dict(self._hw_cache[1])
        with self._hw_probe_lock:
            now = time.monotonic()
            with self._lock:
                if (
                    self._hw_cache is not None
                    and (now - self._hw_cache[0]) < 60.0
                    and not self._cuda_upgraded
                ):
                    return dict(self._hw_cache[1])
                force_sub = self._cuda_upgraded
            spec = _detect_hardware_spec(
                project_root=self._project_root,
                force_subprocess_probe=force_sub,
            )
            finished_at = time.monotonic()
            with self._lock:
                if force_sub:
                    self._cuda_upgraded = False
                self._hw_cache = (finished_at, dict(spec))
            return dict(spec)

    def cuda_upgrade_status(self) -> dict[str, Any]:
        with self._cuda_lock:
            return {
                "ok": True,
                "running": self._cuda_running,
                "succeeded": self._cuda_ok,
                "error": self._cuda_error,
                "logs": list(self._cuda_logs),
                "progress": self._cuda_progress,
                "finished_at": self._cuda_finished_at,
            }

    def start_cuda_upgrade(self, *, mirror: str = "tuna") -> tuple[dict[str, Any], int]:
        if os.name != "nt":
            return {"ok": False, "error": "仅 Windows 环境支持安装 CUDA 版 PyTorch"}, 400
        with self._cuda_lock:
            if self._cuda_running:
                return {"ok": False, "error": "CUDA 加速组件正在安装中，请稍候…", "status": self.cuda_upgrade_status()}, 409
            self._cuda_running = True
            self._cuda_ok = False
            self._cuda_error = None
            self._cuda_logs = []
            self._cuda_progress = {"phase": "preparing", "downloaded_bytes": None, "total_bytes": None}
            self._cuda_finished_at = None

        boot_path = self._project_root / "scripts" / "env_bootstrap.py"
        if not boot_path.is_file():
            with self._cuda_lock:
                self._cuda_running = False
                self._cuda_error = f"未找到引导脚本: {boot_path}"
                self._cuda_finished_at = time.time()
            return {"ok": False, "error": self._cuda_error}, 500

        def _emit(line: str) -> None:
            text = str(line or "").rstrip()
            if not text:
                return
            with self._cuda_lock:
                self._cuda_logs.append(text)
                if len(self._cuda_logs) > 400:
                    self._cuda_logs = self._cuda_logs[-300:]

        def _report_progress(phase: str, downloaded: int | None, total: int | None) -> None:
            with self._cuda_lock:
                self._cuda_progress = {"phase": phase, "downloaded_bytes": downloaded, "total_bytes": total}

        def _worker() -> None:
            try:
                import importlib.util

                spec = importlib.util.spec_from_file_location("hs_env_bootstrap_cuda", boot_path)
                if spec is None or spec.loader is None:
                    raise RuntimeError("无法加载 env_bootstrap.py")
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                m_key = mirror if mirror in mod.MIRROR_SOURCES else "tuna"
                mirror_cfg = mod.MIRROR_SOURCES[m_key]
                ok = mod.install_windows_cuda_torch(
                    project_root=self._project_root,
                    mirror_cfg=mirror_cfg,
                    env=mod._augmented_env(),
                    emit=_emit,
                    progress=_report_progress,
                )
                with self._cuda_lock:
                    self._cuda_ok = bool(ok)
                    if ok:
                        self._cuda_upgraded = True
                    else:
                        self._cuda_error = "未检测到可用的 NVIDIA 显卡或 CUDA 安装未完成"
            except Exception as exc:
                err_msg = str(exc)
                _emit(f"[ERROR] {err_msg}")
                with self._cuda_lock:
                    self._cuda_ok = False
                    self._cuda_error = err_msg
            finally:
                try:
                    from .hardware import invalidate_torch_probe_cache

                    invalidate_torch_probe_cache()
                except Exception:
                    pass
                with self._lock:
                    self._hw_cache = None
                with self._cuda_lock:
                    self._cuda_running = False
                    self._cuda_finished_at = time.time()

        threading.Thread(target=_worker, name="hs-cuda-upgrade", daemon=True).start()
        return {"ok": True, "status": self.cuda_upgrade_status()}, 200

    # ------------------------------------------------------------------ Official Ensemble Weights
    def official_bundle_status(self) -> dict[str, Any]:
        paths = resolve_hearthpilot_paths()
        info = inspect_official_bundle(
            self._project_root,
            Path(paths["pilot_root"]),
            verify_sha256=False,
        )
        with self._bundle_lock:
            return {
                "ok": True,
                **info,
                "model_id": OFFICIAL_BUNDLE_MODEL_ID,
                "display_name": OFFICIAL_BUNDLE_DISPLAY_NAME,
                "is_active": paths.get("model_mode") == "ensemble" and bool(info["ready"]),
                "running": self._bundle_running,
                "succeeded": self._bundle_ok,
                "error": self._bundle_error,
                "logs": list(self._bundle_logs),
                "progress": dict(self._bundle_progress) if self._bundle_progress else None,
                "finished_at": self._bundle_finished_at,
            }

    def start_official_bundle_download(
        self,
        *,
        mirror: str = "tuna",
        auto_activate: bool = False,
        urls_override: Optional[list[str]] = None,
        on_activated: Optional[Callable[[], None]] = None,
    ) -> tuple[dict[str, Any], int]:
        paths = resolve_hearthpilot_paths()
        pilot_root = Path(paths["pilot_root"])
        pre = inspect_official_bundle(self._project_root, pilot_root, verify_sha256=False)
        if not pre["supported"]:
            return {
                "ok": False,
                "error": "当前启用的 HearthPilot 引擎不支持官方冠军集成权重，请先切回内置官方引擎。",
            }, 400

        with self._bundle_lock:
            if self._bundle_running:
                return {"ok": False, "error": "官方权重正在下载中，请稍候。"}, 409
            cancel_ev = threading.Event()
            self._bundle_running = True
            self._bundle_ok = False
            self._bundle_error = None
            self._bundle_logs = [f"准备下载{OFFICIAL_BUNDLE_DISPLAY_NAME}（约 {pre['archive_size_mb']} MB）…"]
            self._bundle_progress = {
                "phase": "preparing",
                "downloaded_bytes": 0,
                "total_bytes": OFFICIAL_ARCHIVE_SIZE_BYTES,
                "percent": 0,
                "speed_mb_s": None,
            }
            self._bundle_cancel_event = cancel_ev
            self._bundle_finished_at = None

        def _append_log(msg: str) -> None:
            clean = str(msg or "").strip()
            if not clean:
                return
            with self._bundle_lock:
                self._bundle_logs.append(clean)
                if len(self._bundle_logs) > 120:
                    self._bundle_logs = self._bundle_logs[-120:]
            self._emit_app_log("SYS", f"[官方权重] {clean}")

        def _on_progress(
            phase: str,
            downloaded: Optional[int],
            total: Optional[int],
            speed_bps: Optional[float],
        ) -> None:
            pct: Optional[int] = None
            if phase == "downloading" and downloaded is not None and total and total > 0:
                pct = max(0, min(92, int(round((downloaded / total) * 92))))
            elif phase == "extracting":
                pct = 95
            elif phase == "verifying":
                pct = 98
            elif phase == "preparing":
                pct = 0
            with self._bundle_lock:
                self._bundle_progress = {
                    "phase": phase,
                    "downloaded_bytes": downloaded,
                    "total_bytes": total,
                    "percent": pct,
                    "speed_mb_s": round(speed_bps / (1024 * 1024), 2) if speed_bps is not None else None,
                }

        def _worker() -> None:
            try:
                download_and_install_official_bundle(
                    self._project_root,
                    pilot_root,
                    mirror=mirror,
                    urls_override=urls_override,
                    cancel_event=cancel_ev,
                    emit=_append_log,
                    progress=_on_progress,
                )
                if auto_activate and not cancel_ev.is_set():
                    try:
                        with self._bundle_lock:
                            self._bundle_progress = {
                                "phase": "activating",
                                "downloaded_bytes": None,
                                "total_bytes": None,
                                "percent": 99,
                                "speed_mb_s": None,
                            }
                        _append_log(f"正在加载并启用{OFFICIAL_BUNDLE_DISPLAY_NAME}…")
                        self.activate_inference_model(OFFICIAL_BUNDLE_MODEL_ID)
                        if on_activated is not None:
                            try:
                                on_activated()
                            except Exception:
                                pass
                    except Exception as act_exc:
                        _append_log(f"权重已下载并校验完成，但自动切换被跳过：{act_exc}（可稍后在模型列表中一键切换）")
                with self._bundle_lock:
                    self._bundle_ok = True
                    self._bundle_progress = {
                        "phase": "done",
                        "downloaded_bytes": None,
                        "total_bytes": None,
                        "percent": 100,
                        "speed_mb_s": None,
                    }
            except Exception as exc:
                err_msg = str(exc)
                with self._bundle_lock:
                    self._bundle_ok = False
                    self._bundle_error = err_msg
                    self._bundle_logs.append(f"下载未完成：{err_msg}")
                self._emit_app_log("WARN", f"[官方权重] {err_msg}")
            finally:
                with self._bundle_lock:
                    self._bundle_running = False
                    self._bundle_cancel_event = None
                    self._bundle_finished_at = time.time()

        threading.Thread(target=_worker, name="hs-official-bundle-download", daemon=True).start()
        return {"ok": True, "status": self.official_bundle_status()}, 200

    def cancel_official_bundle_download(self) -> dict[str, Any]:
        with self._bundle_lock:
            if self._bundle_cancel_event is not None:
                self._bundle_cancel_event.set()
                self._bundle_logs.append("正在取消官方模型权重下载…")
        return {"ok": True, "status": self.official_bundle_status()}

    def environment_overview(self) -> dict[str, Any]:
        hw = self.hardware_info()
        paths = resolve_hearthpilot_paths()
        probe = probe_hearthpilot_environment()

        dotnet_ok = bool(paths.get("dotnet_bin") and Path(str(paths["dotnet_bin"])).is_file())
        dll_ok = Path(paths["worker_dll"]).is_file()
        decks_ok = Path(paths["decks_file"]).is_file()
        ckpts = self.list_models()
        ckpt_ok = len(ckpts) > 0
        torch_ok = bool(hw["torch_ok"])

        components = [
            {
                "key": "pytorch",
                "label": "PyTorch 深度学习框架",
                "ready": torch_ok,
                "detail": (
                    f"PyTorch {hw['torch_version']} ({hw['device_badge']})"
                    if torch_ok
                    else "PyTorch 未安装"
                ),
            },
            {
                "key": "dotnet",
                "label": ".NET 10 运行时",
                "ready": dotnet_ok,
                "detail": str(paths.get("dotnet_bin") or ".NET 10 未安装"),
            },
            {
                "key": "simulator",
                "label": "FasterStone 模拟引擎 (Experiment.dll)",
                "ready": dll_ok and decks_ok,
                "detail": (
                    str(Path(paths["worker_dll"]).relative_to(self._project_root))
                    if dll_ok and Path(paths["worker_dll"]).is_relative_to(self._project_root)
                    else ("FasterStone 已编译" if dll_ok else "FasterStone 待编译")
                ),
            },
            {
                "key": "checkpoint",
                "label": "起始模型权重 (.pt)",
                "ready": ckpt_ok,
                "detail": (
                    f"已就绪 {len(ckpts)} 份本地模型权重"
                    if ckpt_ok
                    else "官方模型权重待下载"
                ),
            },
        ]
        missing = [c for c in components if not c["ready"]]
        online_ready = len(missing) == 0
        offline_ready = bool(torch_ok and ckpt_ok)

        return {
            "ready": online_ready,
            "online_ready": online_ready,
            "offline_ready": offline_ready,
            "hardware": hw,
            "components": components,
            "missing": [c["detail"] if not c["ready"] else c["label"] for c in missing],
            "missing_labels": [c["label"] for c in missing],
            "summary": (
                "PyTorch、FasterStone 模拟器和起始权重均已就绪"
                if online_ready
                else f"缺少 {len(missing)} 项训练组件：{'、'.join(c['label'] for c in missing)}"
            ),
            "pilot_probe": probe,
        }

    # ------------------------------------------------------------------ Model Registry
    def _read_index_raw(self) -> dict[str, dict[str, Any]]:
        if not self._index_path.is_file():
            return {}
        try:
            data = json.loads(self._index_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("models"), dict):
                return dict(data["models"])
        except Exception:
            pass
        return {}

    def _write_index_raw(self, models_map: dict[str, dict[str, Any]]) -> None:
        tmp = self._index_path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps({"version": 1, "models": models_map}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(self._index_path)

    def _display_path(self, path: Path) -> str:
        try:
            return str(path.resolve().relative_to(self._project_root))
        except ValueError:
            return str(path.resolve())

    def _sync_discovered_models_locked(self) -> dict[str, dict[str, Any]]:
        models_map = self._read_index_raw()
        changed = False
        paths = resolve_hearthpilot_paths()
        active_pilot_root = Path(paths["pilot_root"]).resolve()
        default_pilot_root = DEFAULT_PILOT_ROOT.resolve()

        # 1. Discover official checkpoints in built-in HearthPilot/checkpoints/ AND active custom pilot
        discovered_engine_ckpts: list[tuple[Path, bool]] = []
        seen_names: set[str] = set()
        for pt in list_checkpoints(active_pilot_root):
            is_builtin = False
            try:
                pt.resolve().relative_to(default_pilot_root)
                is_builtin = True
            except ValueError:
                is_builtin = False
            discovered_engine_ckpts.append((pt, is_builtin))
            seen_names.add(pt.name)
        if active_pilot_root != default_pilot_root:
            for pt in list_checkpoints(default_pilot_root):
                if pt.name not in seen_names:
                    discovered_engine_ckpts.append((pt, True))
                    seen_names.add(pt.name)

        for pt, is_builtin in discovered_engine_ckpts:
            mid = f"official:{pt.name}"
            default_name, recommended = _official_display_name(pt.name)
            if not is_builtin:
                default_name = f"引擎权重 · {pt.stem}"
            src_label = "官方模型" if is_builtin else "自定义引擎权重"
            inferred_custom_deck = (
                None
                if is_builtin
                else infer_pilot_root_target_deck(active_pilot_root, checkpoint_name=pt.name)
            )
            default_primary_deck = inferred_custom_deck or "内置 52 套标准卡组"
            default_opp_label = "自定义引擎专属权重" if inferred_custom_deck else "全池均衡训练"
            existing = models_map.get(mid)
            if existing is None:
                models_map[mid] = {
                    "id": mid,
                    "display_name": default_name,
                    "source": "official",
                    "source_label": src_label,
                    "recommended": recommended and is_builtin,
                    "checkpoint_path": str(pt.resolve()),
                    "pilot_root": "" if is_builtin else str(active_pilot_root),
                    "created_at": pt.stat().st_mtime,
                    "primary_deck_label": default_primary_deck,
                    "opponent_label": default_opp_label,
                    "rounds": 0,
                    "total_games": 0,
                    "run_dir": "",
                    "eval_report": None,
                }
                changed = True
            else:
                if existing.get("checkpoint_path") != str(pt.resolve()):
                    existing["checkpoint_path"] = str(pt.resolve())
                    changed = True
                if existing.get("source_label") != src_label:
                    existing["source_label"] = src_label
                    changed = True
                expected_pilot_root = "" if is_builtin else str(active_pilot_root)
                if existing.get("pilot_root", "") != expected_pilot_root:
                    existing["pilot_root"] = expected_pilot_root
                    changed = True
                if (
                    inferred_custom_deck
                    and existing.get("primary_deck_label") in ("", "内置 52 套标准卡组")
                ):
                    existing["primary_deck_label"] = inferred_custom_deck
                    if existing.get("opponent_label") == "全池均衡训练":
                        existing["opponent_label"] = default_opp_label
                    changed = True

        # 2. Discover any run directories with final.pt + run_meta.json not yet in index
        if self._runs_dir.is_dir():
            for run_dir in sorted(self._runs_dir.iterdir()):
                if not run_dir.is_dir():
                    continue
                final_pt = run_dir / "final.pt"
                meta_file = run_dir / "run_meta.json"
                if not final_pt.is_file() or not meta_file.is_file():
                    continue
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except Exception:
                    continue
                mid = str(meta.get("model_id") or f"run:{run_dir.name}")
                if mid not in models_map:
                    src = str(meta.get("source") or "trained")
                    models_map[mid] = {
                        "id": mid,
                        "display_name": str(meta.get("display_name") or f"本地训练 · {run_dir.name}"),
                        "source": src,
                        "source_label": "备份恢复" if src == "restored" else "本地训练",
                        "recommended": False,
                        "checkpoint_path": str(final_pt.resolve()),
                        "created_at": float(meta.get("created_at") or final_pt.stat().st_mtime),
                        "primary_deck_label": str(meta.get("primary_deck_label") or ""),
                        "opponent_label": str(meta.get("opponent_label") or ""),
                        "rounds": int(meta.get("completed_rounds") or meta.get("rounds") or 0),
                        "total_games": int(meta.get("total_games") or 0),
                        "run_dir": str(run_dir.resolve()),
                        "start_model_id": str(meta.get("start_model_id") or ""),
                        "eval_report": meta.get("eval_report"),
                        "bound_deck_code": str(meta.get("bound_deck_code") or ""),
                        "bound_deck_name": str(meta.get("bound_deck_name") or ""),
                        "bound_deck_signature": str(meta.get("bound_deck_signature") or ""),
                        "bound_hero_class": str(meta.get("bound_hero_class") or ""),
                        "bound_auto_switch": bool(meta.get("bound_auto_switch", True)) if meta.get("bound_deck_code") else False,
                    }
                    changed = True

        # 3. Prune entries whose checkpoint_path was deleted from disk
        stale_ids = [
            mid
            for mid, rec in models_map.items()
            if not Path(str(rec.get("checkpoint_path") or "")).is_file()
        ]
        for mid in stale_ids:
            models_map.pop(mid, None)
            changed = True

        if changed:
            self._write_index_raw(models_map)
        return models_map

    def list_models(self) -> list[dict[str, Any]]:
        with self._lock:
            models_map = self._sync_discovered_models_locked()
            paths = resolve_hearthpilot_paths()
            is_ensemble_active = paths.get("model_mode") == "ensemble" and bool(paths.get("official_bundle_ready"))
            active_ckpt = (
                Path(paths["checkpoint"]).resolve()
                if paths.get("checkpoint") and Path(paths["checkpoint"]).exists()
                else None
            )

            active_pilot_root = Path(paths["pilot_root"]).resolve()
            items: list[dict[str, Any]] = []
            for mid, rec in models_map.items():
                ckpt_path = Path(str(rec["checkpoint_path"])).resolve()
                # Hide checkpoints scoped to a different inactive custom HearthPilot engine
                rec_pilot_root = str(rec.get("pilot_root") or "").strip()
                if rec_pilot_root:
                    try:
                        if Path(rec_pilot_root).resolve() != active_pilot_root:
                            continue
                    except OSError:
                        continue
                is_portable = str(rec.get("source") or "") == "portable" or is_portable_model_path(ckpt_path)
                try:
                    stat = ckpt_path.stat()
                    if is_portable and ckpt_path.name == PORTABLE_MANIFEST_FILENAME:
                        size_bytes = sum(
                            f.stat().st_size for f in ckpt_path.parent.rglob("*") if f.is_file()
                        )
                    else:
                        size_bytes = stat.st_size
                except OSError:
                    continue
                is_active = (not is_ensemble_active) and (active_ckpt is not None and ckpt_path == active_ckpt)
                run_dir_str = str(rec.get("run_dir") or "").strip()
                has_run_backup = bool(run_dir_str and Path(run_dir_str).is_dir())
                resume_info = self._inspect_run_resume(Path(run_dir_str)) if has_run_backup else None
                eval_rep = rec.get("eval_report")
                if isinstance(eval_rep, dict) and rec["source"] == "restored":
                    eval_rep = {**eval_rep, "after_model_id": mid}
                items.append({
                    "id": mid,
                    "display_name": str(rec.get("display_name") or ckpt_path.stem),
                    "source": "portable" if is_portable else str(rec.get("source") or "trained"),
                    "source_label": "便携推理模型" if is_portable else str(rec.get("source_label") or "本地训练"),
                    "recommended": bool(rec.get("recommended")),
                    "is_active_inference": is_active,
                    "is_portable": is_portable,
                    "is_official_ensemble": False,
                    "trainable": not is_portable,
                    "custom_layers": list(rec.get("custom_layers") or ()),
                    "checkpoint_path": str(ckpt_path),
                    "pilot_root": rec_pilot_root,
                    "location_display": self._display_path(ckpt_path.parent if is_portable and ckpt_path.name == PORTABLE_MANIFEST_FILENAME else ckpt_path),
                    "filename": ckpt_path.parent.name if is_portable and ckpt_path.name == PORTABLE_MANIFEST_FILENAME else ckpt_path.name,
                    "size_bytes": size_bytes,
                    "size_mb": round(size_bytes / (1024 * 1024), 1),
                    "created_at": float(rec.get("created_at") or stat.st_mtime),
                    "primary_deck_label": str(rec.get("primary_deck_label") or ""),
                    "opponent_label": str(rec.get("opponent_label") or ""),
                    "rounds": int(rec.get("rounds") or 0),
                    "planned_rounds": int(resume_info["total_rounds"]) if resume_info else int(rec.get("rounds") or 0),
                    "total_games": int(rec.get("total_games") or 0),
                    "start_model_id": str(rec.get("start_model_id") or ""),
                    "has_run_backup": has_run_backup,
                    "run_id": Path(run_dir_str).name if has_run_backup else "",
                    "can_resume": bool(resume_info and resume_info["can_resume"]),
                    "resume_status": str(resume_info["status"]) if resume_info else "",
                    "has_saved_eval": isinstance(eval_rep, dict),
                    "eval_report": eval_rep if isinstance(eval_rep, dict) else None,
                    "bound_deck_code": str(rec.get("bound_deck_code") or ""),
                    "bound_deck_name": str(rec.get("bound_deck_name") or ""),
                    "bound_deck_signature": str(rec.get("bound_deck_signature") or ""),
                    "bound_hero_class": str(rec.get("bound_hero_class") or ""),
                    "bound_auto_switch": bool(rec.get("bound_auto_switch", True)) if rec.get("bound_deck_code") else False,
                })

            bundle_info = inspect_official_bundle(self._project_root, active_pilot_root, verify_sha256=False)
            if bundle_info["supported"] and bundle_info["ready"] and bundle_info.get("base_checkpoint_path"):
                base_p = Path(bundle_info["base_checkpoint_path"]).resolve()
                try:
                    bundle_mtime = float(base_p.stat().st_mtime)
                except OSError:
                    bundle_mtime = time.time()
                items.append({
                    "id": OFFICIAL_BUNDLE_MODEL_ID,
                    "display_name": OFFICIAL_BUNDLE_DISPLAY_NAME,
                    "source": "official",
                    "source_label": OFFICIAL_BUNDLE_SOURCE_LABEL,
                    "recommended": True,
                    "is_active_inference": is_ensemble_active,
                    "is_portable": False,
                    "is_official_ensemble": True,
                    "trainable": False,
                    "custom_layers": [],
                    "checkpoint_path": str(base_p),
                    "pilot_root": "",
                    "location_display": self._display_path(Path(bundle_info["checkpoints_dir"])),
                    "filename": OFFICIAL_BUNDLE_SENTINEL,
                    "size_bytes": int(bundle_info["total_bytes"]),
                    "size_mb": float(bundle_info["size_mb"]),
                    "created_at": bundle_mtime,
                    "primary_deck_label": "内置 52 套标准卡组 · 8 模型异构集成",
                    "opponent_label": "官方冻结冠军集成",
                    "rounds": 0,
                    "planned_rounds": 0,
                    "total_games": 0,
                    "start_model_id": "",
                    "has_run_backup": False,
                    "run_id": "",
                    "can_resume": False,
                    "resume_status": "",
                    "has_saved_eval": False,
                    "eval_report": None,
                    "bound_deck_code": "",
                    "bound_deck_name": "",
                    "bound_deck_signature": "",
                    "bound_hero_class": "",
                    "bound_auto_switch": False,
                })

            def _sort_key(m: dict[str, Any]) -> tuple[int, int, int, float]:
                is_off = 0 if m["source"] == "official" else 1
                is_ens = 0 if m.get("is_official_ensemble") else 1
                is_rec = 0 if m.get("recommended") else 1
                return (is_off, is_ens, is_rec, -float(m["created_at"]))

            items.sort(key=_sort_key)
            return items

    # ---------------------------------------------------------------- Deckstring <-> Model Binding & Preflight
    def _bind_model_to_deck_locked(
        self,
        model_id: str,
        deck_code: str,
        *,
        deck_name: str = "",
        auto_switch: bool = True,
    ) -> dict[str, Any]:
        models_map = self._sync_discovered_models_locked()
        rec = models_map.get(model_id)
        if rec is None:
            raise ValueError(f"未找到模型：{model_id}")
        cov = check_deck_pool_coverage(deck_code, name=deck_name)
        if not cov.get("pool_ok"):
            missing_names = "、".join(str(m.get("name") or "") for m in (cov.get("missing_cards") or [])[:5])
            raise ValueError(f"套牌存在未收录卡牌，无法绑定：{missing_names or '卡池预检未通过'}")
        sig = str(cov.get("deck_signature") or compute_deck_signature(cov["code"]))
        norm_code = str(cov["code"])
        final_name = (
            str(deck_name or "").strip()
            or str(cov.get("name") or "").strip()
            or f"{cov.get('hero_class_zh') or '标准'}自定义套牌"
        )
        hero_cls = str(cov.get("hero_class") or "").upper()

        # Keep 1-to-1 active auto-switch binding per deck signature so auto-match is unambiguous
        if sig and auto_switch:
            for other_id, other_rec in models_map.items():
                if other_id != model_id and str(other_rec.get("bound_deck_signature") or "") == sig:
                    other_rec["bound_auto_switch"] = False

        rec["bound_deck_code"] = norm_code
        rec["bound_deck_name"] = final_name
        rec["bound_deck_signature"] = sig
        rec["bound_hero_class"] = hero_cls
        rec["bound_auto_switch"] = bool(auto_switch)
        self._write_index_raw(models_map)

        run_dir_str = str(rec.get("run_dir") or "").strip()
        if run_dir_str:
            meta_p = Path(run_dir_str) / "run_meta.json"
            if meta_p.is_file():
                try:
                    rmeta = json.loads(meta_p.read_text(encoding="utf-8"))
                    rmeta["bound_deck_code"] = norm_code
                    rmeta["bound_deck_name"] = final_name
                    rmeta["bound_deck_signature"] = sig
                    rmeta["bound_hero_class"] = hero_cls
                    rmeta["bound_auto_switch"] = bool(auto_switch)
                    meta_p.write_text(json.dumps(rmeta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                except Exception:
                    pass
        return dict(rec)

    def bind_model_to_deck(
        self,
        model_id: str,
        deck_code: str,
        *,
        deck_name: str = "",
        auto_switch: bool = True,
    ) -> dict[str, Any]:
        mid = str(model_id or "").strip()
        if mid == OFFICIAL_BUNDLE_MODEL_ID:
            raise ValueError("官方集成模型覆盖全部内置套牌，无需单独绑定套牌码。")
        with self._lock:
            rec = self._bind_model_to_deck_locked(mid, deck_code, deck_name=deck_name, auto_switch=auto_switch)
        self._emit_app_log(
            "SYS",
            f"[模型绑定] 已将模型「{rec.get('display_name')}」绑定至套牌「{rec.get('bound_deck_name')}」（开局自动切模：{'开启' if auto_switch else '关闭'}）",
        )
        return {"ok": True, "model": self.get_model(mid), "models": self.list_models()}

    def unbind_model_deck(self, model_id: str) -> dict[str, Any]:
        mid = str(model_id or "").strip()
        with self._lock:
            models_map = self._sync_discovered_models_locked()
            rec = models_map.get(mid)
            if rec is None:
                raise ValueError(f"未找到模型：{mid}")
            rec["bound_deck_code"] = ""
            rec["bound_deck_name"] = ""
            rec["bound_deck_signature"] = ""
            rec["bound_hero_class"] = ""
            rec["bound_auto_switch"] = False
            self._write_index_raw(models_map)
            run_dir_str = str(rec.get("run_dir") or "").strip()
            if run_dir_str:
                meta_p = Path(run_dir_str) / "run_meta.json"
                if meta_p.is_file():
                    try:
                        rmeta = json.loads(meta_p.read_text(encoding="utf-8"))
                        for k in ("bound_deck_code", "bound_deck_name", "bound_deck_signature", "bound_hero_class"):
                            rmeta[k] = ""
                        rmeta["bound_auto_switch"] = False
                        meta_p.write_text(json.dumps(rmeta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    except Exception:
                        pass
        self._emit_app_log("SYS", f"[模型绑定] 已解除模型「{mid}」的套牌码绑定。")
        return {"ok": True, "model": self.get_model(mid), "models": self.list_models()}

    def resolve_deck_binding(self, deck_code: str) -> Optional[dict[str, Any]]:
        """Find the active auto-switch custom model bound to `deck_code` (by 30-card signature or normalized code)."""
        sig = compute_deck_signature(deck_code)
        norm = str(deck_code or "").strip()
        if not sig and not norm:
            return None
        for m in self.list_models():
            if not m.get("bound_deck_code") or not m.get("bound_auto_switch"):
                continue
            m_sig = str(m.get("bound_deck_signature") or "") or compute_deck_signature(str(m.get("bound_deck_code") or ""))
            if (sig and m_sig and sig == m_sig) or (norm and str(m.get("bound_deck_code") or "") == norm):
                return m
        return None

    def preflight_live_deck(
        self,
        *,
        mode: str = "",
        deck_code: str = "",
        deck_name: str = "",
        strategy_key: str = "",
        decks_log_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """Inspect active/pasted deck against FasterStone card pool, built-in 52 decks, and bound custom models."""
        from hpc_operator.perception import config as cfg_mod

        hp_cfg = cfg_mod.hearthpilot_settings()
        eff_mode = str(mode or hp_cfg.get("deck_match_mode") or "auto").strip().lower()
        if eff_mode not in ("auto", "builtin", "custom"):
            eff_mode = "auto"

        pilot_root = str(hp_cfg.get("pilot_root") or "").strip() or None
        decks_log_file = Path(decks_log_path) if decks_log_path else _find_latest_decks_log()
        local_codes, last_queued = parse_decks_log_file(decks_log_file) if decks_log_file else ({}, "")
        decks_log_entries = [
            {"name": n, "code": c, "is_last_queued": (n == last_queued)}
            for n, c in local_codes.items()
            if c
        ]

        source = "none"
        target_code = ""
        target_name = ""

        if eff_mode == "custom":
            raw_paste = str(deck_code or hp_cfg.get("custom_deck_code") or "").strip()
            raw_name = str(deck_name or hp_cfg.get("custom_deck_name") or "").strip()
            if raw_paste:
                source = "custom"
                target_code = raw_paste
                target_name = raw_name
        elif eff_mode == "auto":
            if last_queued and last_queued in local_codes:
                source = "decks_log"
                target_name = last_queued
                target_code = local_codes[last_queued]
            elif not local_codes:
                # Fallback to selected builtin strategy only when Decks.log is completely absent
                sk = str(strategy_key or cfg_mod.strategy_setting() or "").strip()
                if sk.startswith("hearthpilot:") and sk not in ("hearthpilot:auto", "hearthpilot:custom"):
                    bname = sk.split(":", 1)[1].strip()
                    bcode = list_strategy_deck_codes(pilot_root).get(sk, "")
                    if bcode:
                        source = "builtin"
                        target_name = bname
                        target_code = bcode
        else:  # builtin
            sk = str(strategy_key or cfg_mod.strategy_setting() or "").strip()
            if sk.startswith("hearthpilot:") and sk not in ("hearthpilot:auto", "hearthpilot:custom"):
                bname = sk.split(":", 1)[1].strip()
                bcode = list_strategy_deck_codes(pilot_root).get(sk, "")
                if bcode:
                    source = "builtin"
                    target_name = bname
                    target_code = bcode

        if not target_code:
            return {
                "ok": True,
                "status": "no_deck",
                "mode": eff_mode,
                "source": "none",
                "deck_name": "",
                "deck_code": "",
                "deck_signature": "",
                "hero_class": "",
                "hero_class_zh": "",
                "format_code": 0,
                "format_zh": "",
                "total_cards": 0,
                "supported_cards": 0,
                "missing_unique_count": 0,
                "missing_total_count": 0,
                "missing_cards": [],
                "pool_ok": True,
                "facts_checked": False,
                "in_builtin_pool": False,
                "builtin_deck_name": "",
                "builtin_strategy_key": "",
                "bound_model": None,
                "decks_log_available": bool(decks_log_entries),
                "decks_log_count": len(decks_log_entries),
                "decks_log_has_queued": bool(last_queued and last_queued in local_codes),
                "message": (
                    "请粘贴 30 张炉石套牌码"
                    if eff_mode == "custom"
                    else (
                        f"已读取 {len(decks_log_entries)} 套收藏；炉石选牌页点击不写日志，进入匹配排队后实时同步你当前选中的套牌。"
                        if decks_log_entries
                        else "尚未在 Decks.log 检测到套牌（进入对局匹配后实时同步识别）"
                    )
                ),
            }

        try:
            cov = check_deck_pool_coverage(target_code, name=target_name, pilot_root=pilot_root)
        except ValueError as exc:
            return {
                "ok": False,
                "status": "invalid_code",
                "mode": eff_mode,
                "source": source,
                "deck_name": target_name,
                "deck_code": target_code,
                "deck_signature": "",
                "hero_class": "",
                "hero_class_zh": "",
                "format_code": 0,
                "format_zh": "",
                "total_cards": 0,
                "supported_cards": 0,
                "missing_unique_count": 0,
                "missing_total_count": 0,
                "missing_cards": [],
                "pool_ok": False,
                "facts_checked": False,
                "in_builtin_pool": False,
                "builtin_deck_name": "",
                "builtin_strategy_key": "",
                "bound_model": None,
                "decks_log_available": bool(decks_log_entries),
                "decks_log_count": len(decks_log_entries),
                "decks_log_has_queued": bool(last_queued and last_queued in local_codes),
                "error": str(exc),
                "message": str(exc),
            }

        builtin_match = match_builtin_deck_by_code(cov["code"], pilot_root=pilot_root)
        bound_model = self.resolve_deck_binding(cov["code"]) if cov["pool_ok"] else None

        if not cov["pool_ok"]:
            status = "missing_cards"
            names_preview = "、".join(str(m.get("name") or "") for m in cov["missing_cards"][:4])
            msg = (
                f"检测到 {cov['missing_unique_count']} 种（{cov['missing_total_count']} 张）卡牌不在 FasterStone 模拟卡池内"
                + (f"（如：{names_preview}）" if names_preview else "")
                + "，已拦截空转；狂野模式请改用 Windows 盒子源或外部 SDK 策略。"
            )
        elif bound_model is not None:
            status = "bound_custom"
            msg = f"已自动绑定专属模型「{bound_model['display_name']}」，开局自动切换生效。"
        elif builtin_match is not None:
            status = "builtin_matched"
            msg = f"精确命中内置套牌「{builtin_match['name']}」（30/30 卡池通过）。"
        else:
            status = "ood_standard"
            msg = "FasterStone 卡池 30/30 全部支持，但该套牌不在内置 52 套内，通用模型决策可能下降；建议一键定向微调专属模型。"

        bound_brief = (
            {
                "id": bound_model["id"],
                "display_name": bound_model["display_name"],
                "checkpoint_path": bound_model["checkpoint_path"],
                "bound_deck_name": bound_model.get("bound_deck_name") or "",
                "eval_report": bound_model.get("eval_report"),
            }
            if bound_model is not None
            else None
        )
        return {
            "ok": True,
            "status": status,
            "mode": eff_mode,
            "source": source,
            "deck_name": (
                str(cov.get("name") or "").strip()
                or (str(builtin_match["name"]) if builtin_match else "")
                or f"{cov.get('hero_class_zh') or '标准'}自定义套牌"
            ),
            "deck_code": cov["code"],
            "deck_signature": cov["deck_signature"],
            "hero_class": cov["hero_class"],
            "hero_class_zh": cov["hero_class_zh"],
            "format_code": cov["format_code"],
            "format_zh": cov["format_zh"],
            "total_cards": cov["total_cards"],
            "supported_cards": cov["supported_cards"],
            "missing_unique_count": cov["missing_unique_count"],
            "missing_total_count": cov["missing_total_count"],
            "missing_cards": cov["missing_cards"],
            "pool_ok": cov["pool_ok"],
            "facts_checked": cov["facts_checked"],
            "in_builtin_pool": builtin_match is not None,
            "builtin_deck_name": str(builtin_match["name"]) if builtin_match else "",
            "builtin_strategy_key": f"hearthpilot:{builtin_match['name']}" if builtin_match else "",
            "bound_model": bound_brief,
            "decks_log_available": bool(decks_log_entries),
            "decks_log_count": len(decks_log_entries),
            "decks_log_has_queued": bool(last_queued and last_queued in local_codes),
            "message": msg,
        }

    def get_model(self, model_id: str) -> Optional[dict[str, Any]]:
        wanted = str(model_id or "").strip()
        if not wanted:
            return None
        for m in self.list_models():
            if m["id"] == wanted or m["filename"] == wanted:
                return m
        return None

    def _evaluation_model(self, model_id: str) -> Optional[dict[str, Any]]:
        match = ROUND_MODEL_ID.fullmatch(model_id)
        if match is None:
            return self.get_model(model_id)
        parent_id, round_text = match.groups()
        parent = self.get_model(parent_id)
        if parent is None or not parent["has_run_backup"]:
            return None
        round_no = int(round_text)
        path = Path(parent["checkpoint_path"]).with_name(f"round-{round_no:04d}.pt")
        if round_no > parent["rounds"] or not path.is_file():
            return None
        return {
            **parent,
            "id": model_id,
            "checkpoint_path": str(path),
            "display_name": f"{parent['display_name']} · 第 {round_no} 轮",
        }

    @staticmethod
    def _pick_sample_curve_rounds(rounds: list[dict[str, Any]], max_points: int = 5) -> list[int]:
        avail = [r for r in rounds if r.get("model_id")]
        if not avail:
            return []
        if len(avail) <= max_points:
            return [int(r["round"]) for r in avail]
        chosen: list[int] = []
        total = len(avail)
        for i in range(1, max_points + 1):
            idx = min(total - 1, max(0, int(round(i * total / max_points)) - 1))
            rno = int(avail[idx]["round"])
            if rno not in chosen:
                chosen.append(rno)
        last_rno = int(avail[-1]["round"])
        if last_rno not in chosen:
            chosen[-1] = last_rno
        return sorted(chosen)

    def learning_curve(self, model_id: str) -> dict[str, Any]:
        model = self.get_model(model_id)
        if model is None or not model["has_run_backup"]:
            raise ValueError("未找到这次训练的归档。")
        run_dir = Path(model["checkpoint_path"]).parent
        meta = json.loads((run_dir / "run_meta.json").read_text(encoding="utf-8"))
        baseline_id = model["start_model_id"]
        baseline = self.get_model(baseline_id)
        deck_file = run_dir / "decks.json"
        # Legacy runs without a local deck snapshot may still compare weights on the current pool.
        suite_digest = sha256(deck_file.read_bytes()).hexdigest() if deck_file.is_file() else None
        benchmarks: dict[str, dict[str, Any]] = {}
        deep_benchmarks: dict[str, dict[str, Any]] = {}
        if baseline_id and suite_digest:
            for report_file in self._evals_dir.glob("*/eval_report.json"):
                try:
                    report = json.loads(report_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(report, dict):
                    continue
                if (
                    report.get("before_model_id") != baseline_id
                    or report.get("scope") != "run"
                    or not isinstance(report.get("valid_games"), int)
                    or report["valid_games"] <= 0
                    or report.get("suite_digest") != suite_digest
                ):
                    continue
                target = report.get("after_model_id")
                if not isinstance(target, str) or not (
                    target == model["id"] or target.startswith(f"{model['id']}:round:")
                ):
                    continue
                if (
                    report.get("games_per_model") == CURVE_GAMES_PER_MODEL
                    and report["valid_games"] <= CURVE_GAMES_PER_MODEL
                    and report.get("first_seed") == CURVE_FIRST_SEED
                ):
                    previous = benchmarks.get(target)
                    if previous is None or (report["valid_games"], report.get("created_at", 0)) > (
                        previous["valid_games"], previous.get("created_at", 0)
                    ):
                        benchmarks[target] = report
                elif report.get("games_per_model") != CURVE_GAMES_PER_MODEL:
                    previous = deep_benchmarks.get(target)
                    if previous is None or (report["valid_games"], report.get("created_at", 0)) > (
                        previous["valid_games"], previous.get("created_at", 0)
                    ):
                        deep_benchmarks[target] = report

        raw_metrics = meta.get("metrics_history") if isinstance(meta.get("metrics_history"), list) else []
        metrics_by_round: dict[int, dict[str, Any]] = {}
        for metric in raw_metrics:
            if isinstance(metric, dict) and isinstance(metric.get("round"), int):
                metrics_by_round[metric["round"]] = metric

        completed = min(model["rounds"], 1000)
        cumulative: Optional[int] = 0
        rounds = []
        metrics_history = []
        for round_no in range(1, completed + 1):
            metric = metrics_by_round.get(round_no)
            games = metric.get("games") if isinstance(metric, dict) else None
            cumulative = cumulative + games if cumulative is not None and isinstance(games, int) else None
            checkpoint_id = f"{model['id']}:round:{round_no}"
            if round_no == completed:
                checkpoint_id = model["id"]
            elif not (run_dir / f"round-{round_no:04d}.pt").is_file():
                checkpoint_id = None
            rounds.append({
                "round": round_no,
                "model_id": checkpoint_id,
                "games": games,
                "cumulative_games": cumulative,
                "benchmark": benchmarks.get(checkpoint_id),
                "deep_benchmark": deep_benchmarks.get(checkpoint_id),
            })
            if isinstance(metric, dict):
                metrics_history.append({
                    "round": round_no,
                    "games": games,
                    "cumulative_games": cumulative,
                    "policy_steps": int(metric.get("policy_steps") or 0),
                    "pg_loss": float(metric.get("pg_loss") or 0.0),
                    "vf_loss": float(metric.get("vf_loss") or 0.0),
                    "entropy": float(metric.get("entropy") or 0.0),
                    "lr": float(metric.get("lr") or 0.0),
                    "round_seconds": float(metric.get("round_seconds") or 0.0),
                })

        sample_rounds = self._pick_sample_curve_rounds(rounds, max_points=5)
        rounds_by_no = {r["round"]: r for r in rounds}
        pending_sample_rounds = [
            rno
            for rno in sample_rounds
            if not (
                isinstance(rounds_by_no.get(rno, {}).get("benchmark"), dict)
                and rounds_by_no[rno]["benchmark"].get("valid_games") == CURVE_GAMES_PER_MODEL
            )
        ]
        return {
            "run_model_id": model["id"],
            "baseline_id": baseline_id,
            "baseline_name": baseline["display_name"] if baseline else meta.get("start_model_name") or "",
            "has_matchups": bool(suite_digest),
            "can_benchmark": bool(baseline and suite_digest and meta.get("mode") != "offline"),
            "games_per_model": CURVE_GAMES_PER_MODEL,
            "rounds": rounds,
            "metrics_history": metrics_history,
            "sample_rounds": sample_rounds,
            "pending_sample_rounds": pending_sample_rounds,
        }

    def active_inference_model(self) -> Optional[dict[str, Any]]:
        return next((m for m in self.list_models() if m["is_active_inference"]), None)

    def rename_model(self, model_id: str, new_name: str) -> dict[str, Any]:
        if str(model_id or "").strip() == OFFICIAL_BUNDLE_MODEL_ID:
            raise ValueError("官方集成模型为官方托管条目，不支持重命名。")
        trimmed = str(new_name or "").strip()
        if not trimmed:
            raise ValueError("模型名称不能为空。")
        if len(trimmed) > 64:
            raise ValueError("模型名称最多 64 个字符。")

        with self._lock:
            models_map = self._sync_discovered_models_locked()
            rec = models_map.get(model_id)
            if rec is None:
                raise ValueError("未找到指定的模型。")
            rec["display_name"] = trimmed
            self._write_index_raw(models_map)

            run_dir_str = str(rec.get("run_dir") or "").strip()
            if run_dir_str:
                meta_file = Path(run_dir_str) / "run_meta.json"
                if meta_file.is_file():
                    try:
                        meta = json.loads(meta_file.read_text(encoding="utf-8"))
                        meta["display_name"] = trimmed
                        meta_file.write_text(
                            json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8",
                        )
                    except Exception:
                        pass

            if self._train_state.get("model_id") == model_id:
                self._train_state["model_name"] = trimmed

        updated = self.get_model(model_id)
        assert updated is not None
        return updated

    def _infer_model_target_deck(self, model: dict[str, Any]) -> Optional[str]:
        """Infer a single target HearthPilot deck name for deck-specific models.

        Returns None for multi-deck general models (e.g., official R12a or full-pool self-play)
        so switching to a general model preserves whatever deck the user already chose.
        """
        try:
            labels = list_strategy_labels()
        except Exception:
            labels = {}
        deck_names = {
            k.split(":", 1)[1].strip()
            for k in labels
            if isinstance(k, str) and k.startswith("hearthpilot:") and ":" in k
        }
        if not deck_names:
            return None

        primary = str(model.get("primary_deck_label") or "").strip()
        if primary in deck_names:
            return primary

        ckpt_raw = str(model.get("checkpoint_path") or "").strip()
        ckpt_path = Path(ckpt_raw) if ckpt_raw else None
        extra_deck_code = ""
        if ckpt_path and (model.get("is_portable") or ckpt_path.name == PORTABLE_MANIFEST_FILENAME):
            try:
                manifest = read_portable_manifest(ckpt_path)
                deck_from_manifest = str(manifest.get("deck_name") or "").strip()
                if deck_from_manifest in deck_names:
                    return deck_from_manifest
                extra_deck_code = str(manifest.get("deck_code") or "").strip()
            except Exception:
                pass

        # Trained custom-deck runs store `custom_deck_code` in `run_meta.json`: match closest catalog archetype by 30-card overlap.
        if not extra_deck_code:
            run_dir_raw = str(model.get("run_dir") or "").strip()
            if run_dir_raw:
                meta_path = Path(run_dir_raw) / "run_meta.json"
                if meta_path.is_file():
                    try:
                        run_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                        extra_deck_code = str(run_meta.get("custom_deck_code") or "").strip()
                    except Exception:
                        pass
        if extra_deck_code:
            try:
                raw_codes = list_strategy_deck_codes()
                catalog_decks = {
                    k.split(":", 1)[1].strip(): v
                    for k, v in raw_codes.items()
                    if isinstance(k, str) and k.startswith("hearthpilot:") and ":" in k and v
                }
                matched = match_live_deck_archetype(primary, extra_deck_code, catalog_decks)
                if matched in deck_names:
                    return matched
            except Exception:
                pass

        # Skip substring matching for multi-deck official / full-pool models.
        filename = str(model.get("filename") or (ckpt_path.name if ckpt_path else "")).strip()
        if filename == OFFICIAL_RECOMMENDED_FILENAME:
            return None
        if "全池" in primary or "全池" in str(model.get("display_name") or ""):
            return None
        if model.get("source") == "official" and not model.get("pilot_root") and model.get("source_label") == "官方模型":
            return None

        pilot_root_raw = str(model.get("pilot_root") or "").strip()
        if (
            not pilot_root_raw
            and ckpt_path is not None
            and model.get("source_label") == "自定义引擎权重"
            and ckpt_path.parent.name == "checkpoints"
        ):
            pilot_root_raw = str(ckpt_path.parent.parent)

        if pilot_root_raw:
            inferred_from_engine = infer_pilot_root_target_deck(
                pilot_root_raw,
                display_name=str(model.get("display_name") or ""),
                checkpoint_name=ckpt_path.name if ckpt_path else "",
                deck_names=deck_names,
            )
            if inferred_from_engine in deck_names:
                return inferred_from_engine

        candidates = [
            str(model.get("display_name") or "").strip(),
            ckpt_path.stem if ckpt_path else "",
            Path(pilot_root_raw).name if pilot_root_raw else "",
        ]
        for text in candidates:
            if not text:
                continue
            hits = [d for d in deck_names if d and d in text]
            if not hits:
                continue
            # Keep maximal matches (exclude a shorter deck name wholly contained in a longer hit).
            maximal = [h for h in hits if not any(other != h and h in other for other in hits)]
            if len(maximal) == 1:
                return maximal[0]
        return None

    def activate_inference_model(self, model_id: str) -> dict[str, Any]:
        target = self.get_model(model_id)
        if target is None:
            raise ValueError("未找到要切换的推理模型。")
        is_ensemble = bool(target.get("is_official_ensemble")) or target["id"] == OFFICIAL_BUNDLE_MODEL_ID
        if is_ensemble:
            cur_pilot_root = Path(resolve_hearthpilot_paths()["pilot_root"])
            bundle_check = inspect_official_bundle(self._project_root, cur_pilot_root, verify_sha256=True)
            if not bundle_check["ready"]:
                bad = ", ".join(bundle_check.get("missing_files", []) + bundle_check.get("corrupt_files", []))
                raise ValueError(f"官方集成权重不完整或 SHA-256 校验失败：{bad or '请重新下载'}")
            cfg_value = OFFICIAL_BUNDLE_SENTINEL
            pinned = os.environ.get("HEARTHPILOT_CHECKPOINT", "").strip()
            if pinned and not is_official_bundle_spec(pinned):
                raise ValueError("当前推理模型由 HEARTHPILOT_CHECKPOINT 指定，请清除该环境变量后重启客户端。")

            saved_cfg = None

            def save_bundle_selection() -> None:
                nonlocal saved_cfg
                saved_cfg = config.save_hearthpilot_settings({"checkpoint": cfg_value})

            with self._model_switch_lock:
                FSM_action = sys.modules.get("hpc_operator.actuator.fsm_action")
                engine = getattr(FSM_action, "_decision_engine", None) if FSM_action is not None else None
                reloaded = None
                if engine is not None:
                    reloaded = engine.reload_checkpoint(OFFICIAL_BUNDLE_SENTINEL, on_ready=save_bundle_selection)
                else:
                    bundle_paths = resolve_hearthpilot_paths(checkpoint=OFFICIAL_BUNDLE_SENTINEL)
                    if bundle_paths.get("model_mode") != "ensemble":
                        raise ValueError("当前引擎无法解析官方集成权重，请检查安装目录。")
                    if not Path(bundle_paths["worker_dll"]).is_file():
                        raise ValueError(f"FasterStone 模拟引擎缺失：{bundle_paths['worker_dll']}")
                    # All 8 ensemble weights are already SHA-256 verified above; skip spinning up
                    # all 8 models synchronously while idle (on Windows CPU card-cache build takes
                    # several minutes and would time out the UI RPC).
                    save_bundle_selection()

                self._emit_app_log(
                    "SYS",
                    f"[模型管理] 已切换推理模型为「{target['display_name']}」({target['location_display']})",
                )
                return {
                    "ok": True,
                    "active_model": self.get_model(OFFICIAL_BUNDLE_MODEL_ID) or target,
                    "config": saved_cfg,
                    "reloaded": reloaded,
                    "models": self.list_models(),
                    "official_bundle": self.official_bundle_status(),
                    "synced_strategy": None,
                    "synced_deck_name": None,
                }

        ckpt_path = Path(target["checkpoint_path"]).resolve()
        if not ckpt_path.is_file():
            raise ValueError(f"权重文件不存在：{ckpt_path}")

        if target["source"] == "official":
            cfg_value = ckpt_path.name
        else:
            try:
                cfg_value = str(ckpt_path.relative_to(self._project_root))
            except ValueError:
                cfg_value = str(ckpt_path)

        pinned = os.environ.get("HEARTHPILOT_CHECKPOINT", "").strip()
        if pinned and Path(resolve_hearthpilot_paths()["checkpoint"]).resolve() != ckpt_path:
            raise ValueError("当前推理模型由 HEARTHPILOT_CHECKPOINT 指定，请清除该环境变量后重启客户端。")

        saved_cfg = None

        def save_checkpoint_selection() -> None:
            nonlocal saved_cfg
            saved_cfg = config.save_hearthpilot_settings({"checkpoint": cfg_value})

        with self._model_switch_lock:
            if not ckpt_path.is_file():
                raise ValueError("所选权重已被删除，请重新选择。")
            FSM_action = sys.modules.get("hpc_operator.actuator.fsm_action")

            engine = getattr(FSM_action, "_decision_engine", None) if FSM_action is not None else None
            reloaded = None
            if engine is not None:
                reloaded = engine.reload_checkpoint(str(ckpt_path), on_ready=save_checkpoint_selection)
            else:
                cur_paths = resolve_hearthpilot_paths()
                cur_ckpt = (
                    Path(cur_paths["checkpoint"]).resolve()
                    if cur_paths.get("checkpoint") and Path(cur_paths["checkpoint"]).is_file()
                    else None
                )
                already_active = (
                    cur_paths.get("model_mode") != "ensemble"
                    and bool(target.get("is_active_inference"))
                    and cur_ckpt == ckpt_path
                )
                if not already_active:
                    # Verify the same bridge and device used for inference even while the cockpit is idle.
                    paths = {**cur_paths, "checkpoint": ckpt_path, "model_mode": "checkpoint"}
                    candidate = HearthPilotPlanner.start_client(paths)
                    candidate.stop()
                save_checkpoint_selection()

            synced_deck_name: Optional[str] = None
            synced_strategy: Optional[str] = None
            inferred_deck = self._infer_model_target_deck(target)
            if inferred_deck:
                target_strategy = f"hearthpilot:{inferred_deck}"
                cur_strategy = config.strategy_setting()
                if not cur_strategy or cur_strategy.startswith("hearthpilot:"):
                    if cur_strategy != target_strategy:
                        config.save_strategy_setting(target_strategy)
                    synced_deck_name = inferred_deck
                    synced_strategy = target_strategy
                    if engine is not None and hasattr(engine, "set_strategy_key"):
                        try:
                            engine.set_strategy_key(target_strategy)
                            FSM_action._decision_engine_strategy = target_strategy
                        except Exception:
                            pass

            sync_note = f"（已自动联动套牌「{synced_deck_name}」）" if synced_deck_name else ""
            self._emit_app_log(
                "SYS",
                f"[模型管理] 已切换推理模型为「{target['display_name']}」({target['location_display']}){sync_note}",
            )
            return {
                "ok": True,
                "active_model": self.get_model(target["id"]) or target,
                "config": saved_cfg,
                "reloaded": reloaded,
                "models": self.list_models(),
                "official_bundle": self.official_bundle_status(),
                "synced_strategy": synced_strategy,
                "synced_deck_name": synced_deck_name,
            }

    def delete_model(self, model_id: str) -> dict[str, Any]:
        if str(model_id or "").strip() == OFFICIAL_BUNDLE_MODEL_ID:
            with self._bundle_lock:
                if self._bundle_running:
                    raise RuntimeError("官方权重正在下载中，请先取消下载。")
            with self._model_switch_lock, self._lock:
                paths = resolve_hearthpilot_paths()
                if paths.get("model_mode") == "ensemble" and paths.get("official_bundle_ready"):
                    raise RuntimeError("官方集成模型正在用于推理，请先切换到其他权重后再删除。")
                removed = remove_official_bundle(self._project_root)
                if not removed:
                    raise ValueError("本地托管目录未发现已下载的官方权重文件。")
            self._emit_app_log("SYS", f"[模型管理] 已清理本地官方集成权重（{OFFICIAL_BUNDLE_DISPLAY_NAME}）")
            return {
                "ok": True,
                "models": self.list_models(),
                "training": self.training_status(),
                "official_bundle": self.official_bundle_status(),
                "warning": None,
            }

        if not self._job_start_lock.acquire(blocking=False):
            raise RuntimeError("有任务正在启动，请稍候再删除模型。")
        try:
            with self._model_switch_lock, self._lock:
                models = self._sync_discovered_models_locked()
                model = models.get(model_id)
                if model is None:
                    raise ValueError("未找到要删除的模型。")
                checkpoint = Path(model["checkpoint_path"]).resolve()
                paths = resolve_hearthpilot_paths()
                run_dir_value = model.get("run_dir")
                retained = {
                    Path(other["checkpoint_path"]).resolve()
                    for key, other in models.items() if key != model_id
                }
                if checkpoint in retained:
                    raise ValueError("这份权重由多个模型条目共用，无法单独删除。")
                if run_dir_value:
                    run_dir = Path(run_dir_value).resolve()
                    if run_dir.parent != self._runs_dir.resolve() or checkpoint != run_dir / "final.pt":
                        raise ValueError("训练归档位置无效。")
                    shared = [path for path in retained if path.is_relative_to(run_dir)]
                    targets = [
                        child for child in run_dir.iterdir()
                        if not any(path.is_relative_to(child) for path in shared)
                    ] if shared else [run_dir]
                else:
                    official_dir = (Path(paths["pilot_root"]) / "checkpoints").resolve()
                    if not (
                        checkpoint.parent == official_dir
                        or checkpoint.is_relative_to(self._imported_dir.resolve())
                        or (
                            checkpoint.is_relative_to(self._runs_dir.resolve())
                            and checkpoint.parent.name == "references"
                        )
                    ):
                        raise ValueError("模型文件不在本地模型库目录内。")
                    if (
                        checkpoint.name == PORTABLE_MANIFEST_FILENAME
                        and checkpoint.parent.parent == self._imported_dir.resolve()
                    ):
                        targets = [checkpoint.parent]
                    else:
                        targets = [checkpoint]

                active = Path(paths["checkpoint"]).resolve() if paths.get("checkpoint") else None
                if active is not None and any(active.is_relative_to(target) for target in targets):
                    raise RuntimeError("这份模型正在用于推理，请先切换到另一份权重。")
                if self._train_proc is not None and model_id in (
                    self._train_state["model_id"], self._train_state["start_model_id"],
                ):
                    raise RuntimeError("这份模型正在用于训练，请等待当前任务结束。")
                if self._eval_proc is not None and any(
                    used_id == model_id or used_id.startswith(f"{model_id}:round:")
                    for used_id in (self._eval_state["before_model_id"], self._eval_state["after_model_id"])
                ):
                    raise RuntimeError("这份模型正在用于评测，请等待当前任务结束。")

                staging = Path(tempfile.mkdtemp(prefix=".delete-model-", dir=targets[0].parent))
                contents = staging / "contents"
                contents.mkdir()
                moved: list[tuple[Path, Path]] = []
                try:
                    for target in targets:
                        dest = contents / target.name
                        target.replace(dest)
                        moved.append((target, dest))
                    del models[model_id]
                    self._write_index_raw(models)
                except Exception:
                    for target, dest in reversed(moved):
                        dest.replace(target)
                    shutil.rmtree(staging, ignore_errors=True)
                    raise
                if self._train_state["model_id"] == model_id:
                    self._train_state = self._empty_train_state()
        finally:
            self._job_start_lock.release()

        warning = None
        try:
            shutil.rmtree(staging)
        except OSError as exc:
            warning = f"模型已从库中移除，部分文件未清理：{staging}（{exc}）"
        self._emit_app_log("SYS", f"[模型管理] 已删除模型「{model['display_name']}」")
        return {
            "ok": True,
            "models": self.list_models(),
            "training": self.training_status(),
            "warning": warning,
        }

    def revert_to_official_model(self) -> dict[str, Any]:
        models = self.list_models()
        official = (
            next((m for m in models if m.get("is_official_ensemble")), None)
            or next(
                (m for m in models if m["source"] == "official" and m["filename"] == OFFICIAL_RECOMMENDED_FILENAME),
                None,
            )
            or next((m for m in models if m["source"] == "official"), None)
        )
        if official is None:
            raise ValueError("未检测到本地官方 HearthPilot 权重，请先点击「一键下载并启用」获取官方权重包。")
        return self.activate_inference_model(official["id"])

    def export_weight_file(self, model_id: str) -> tuple[Path, str]:
        model = self.get_model(model_id)
        if model is None:
            raise ValueError("未找到要导出的模型。")
        if model.get("is_official_ensemble"):
            raise ValueError("官方集成权重为 8 份冻结权重包，可随时在界面按需下载，不支持导出为单文件权重。")
        pt_path = Path(model["checkpoint_path"]).resolve()
        if not pt_path.is_file():
            raise ValueError("模型权重文件不存在。")
        if model.get("is_portable") or pt_path.name == PORTABLE_MANIFEST_FILENAME:
            base_dir = pt_path.parent
            dl_name = f"{_safe_filename(model['display_name'])}-portable.zip"
            zip_path = self._exports_dir / dl_name
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
                for file_p in sorted(base_dir.rglob("*")):
                    if file_p.is_file():
                        zf.write(file_p, arcname=str(file_p.relative_to(base_dir)))
            return zip_path, dl_name
        dl_name = (
            pt_path.name
            if model["source"] == "official"
            else f"{_safe_filename(model['display_name'])}.pt"
        )
        return pt_path, dl_name

    def build_run_backup_zip(self, model_id: str) -> tuple[Path, str]:
        model = self.get_model(model_id)
        if model is None:
            raise ValueError("未找到要备份的模型。")
        with self._lock:
            models_map = self._sync_discovered_models_locked()
            rec = models_map.get(model["id"]) or {}
            run_dir_str = str(rec.get("run_dir") or "").strip()

        if not run_dir_str or not Path(run_dir_str).is_dir():
            raise ValueError("该模型不包含本地训练归档目录，请使用「导出权重」导出 .pt 文件。")

        run_dir = Path(run_dir_str).resolve()
        final_pt = run_dir / "final.pt"
        if not final_pt.is_file():
            raise ValueError("训练归档目录缺少 final.pt 权重文件。")

        meta_path = run_dir / "run_meta.json"
        meta: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        meta["display_name"] = model["display_name"]
        meta["eval_report"] = model.get("eval_report")
        meta["backed_up_at"] = time.time()
        report = meta["eval_report"] or {}
        referenced_ids = dict.fromkeys((meta.get("start_model_id"), report.get("before_model_id")))
        references = [
            reference for mid in referenced_ids
            if mid and mid != model["id"] and (reference := self.get_model(mid)) is not None
        ]

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        zip_filename = f"{_safe_filename(model['display_name'])}-backup-{stamp}.zip"
        zip_path = self._exports_dir / zip_filename

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(final_pt, arcname="final.pt")
            zf.writestr("run_meta.json", json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
            if references:
                zf.writestr("references.json", json.dumps([
                    {"id": ref["id"], "display_name": ref["display_name"]} for ref in references
                ], ensure_ascii=False))
                for idx, ref in enumerate(references):
                    zf.write(ref["checkpoint_path"], arcname=f"references/{idx}.pt")
            for optional_name in ("decks.json", "train.log", "job.json", RESUME_STATE_FILENAME):
                opt_p = run_dir / optional_name
                if opt_p.is_file():
                    zf.write(opt_p, arcname=optional_name)
            rollouts_dir = run_dir / "rollouts"
            if rollouts_dir.is_dir():
                for shard in sorted(rollouts_dir.glob("*.jsonl")):
                    zf.write(shard, arcname=f"rollouts/{shard.name}")

        return zip_path, zip_filename

    def import_model_or_backup(
        self,
        *,
        filename: str,
        raw_bytes: bytes,
        custom_name: str = "",
    ) -> dict[str, Any]:
        orig_name = Path(str(filename or "imported.pt")).name
        lower_name = orig_name.lower()
        if not raw_bytes:
            raise ValueError("上传的文件为空。")

        if lower_name.endswith(".pt"):
            import_id = uuid.uuid4().hex[:10]
            dest_dir = self._imported_dir / import_id
            dest_dir.mkdir(parents=True, exist_ok=True)
            safe_pt_name = f"{_safe_filename(Path(orig_name).stem)}.pt"
            dest_pt = dest_dir / safe_pt_name
            dest_pt.write_bytes(raw_bytes)
            try:
                ckpt_info = _validate_checkpoint_file(dest_pt)
            except Exception:
                shutil.rmtree(dest_dir, ignore_errors=True)
                raise

            display_name = (
                custom_name.strip()[:64]
                or Path(orig_name).stem[:64]
                or f"导入权重 · {import_id[:6]}"
            )
            model_id = f"import:{import_id}"
            now = time.time()
            with self._lock:
                models_map = self._sync_discovered_models_locked()
                models_map[model_id] = {
                    "id": model_id,
                    "display_name": display_name,
                    "source": "imported",
                    "source_label": "导入权重",
                    "recommended": False,
                    "checkpoint_path": str(dest_pt.resolve()),
                    "created_at": now,
                    "primary_deck_label": "",
                    "opponent_label": "",
                    "rounds": 0,
                    "total_games": 0,
                    "run_dir": "",
                    "eval_report": None,
                    "arch_version": ckpt_info["arch_version"],
                }
                self._write_index_raw(models_map)

            imported = self.get_model(model_id)
            return {
                "ok": True,
                "kind": "weight",
                "model": imported,
                "models": self.list_models(),
                "message": f"已导入模型权重「{display_name}」（未覆盖当前推理模型）。",
            }

        if lower_name.endswith(".zip") and is_portable_zip_bytes(raw_bytes):
            import_id = f"portable-{uuid.uuid4().hex[:10]}"
            dest_dir = self._imported_dir / import_id
            dest_dir.mkdir(parents=True, exist_ok=True)
            try:
                with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
                    for member in zf.infolist():
                        rel = Path(member.filename)
                        if rel.is_absolute() or ".." in rel.parts:
                            raise ValueError("便携模型压缩包包含非法路径，已拒绝导入。")
                        target_p = (dest_dir / rel).resolve()
                        if not target_p.is_relative_to(dest_dir.resolve()):
                            raise ValueError("便携模型压缩包路径越界，已拒绝导入。")
                        if member.is_dir():
                            target_p.mkdir(parents=True, exist_ok=True)
                        else:
                            target_p.parent.mkdir(parents=True, exist_ok=True)
                            with zf.open(member, "r") as src_f, target_p.open("wb") as dst_f:
                                shutil.copyfileobj(src_f, dst_f)

                manifest_path = dest_dir / PORTABLE_MANIFEST_FILENAME
                if not manifest_path.is_file():
                    found = [p for p in dest_dir.rglob(PORTABLE_MANIFEST_FILENAME) if p.is_file()]
                    if not found:
                        raise ValueError(f"压缩包内未找到 {PORTABLE_MANIFEST_FILENAME}。")
                    manifest_path = found[0]

                from .portable_model import validate_portable_model
                portable_info = validate_portable_model(manifest_path)
            except Exception:
                shutil.rmtree(dest_dir, ignore_errors=True)
                raise

            display_name = (
                custom_name.strip()[:64]
                or portable_info["display_name"][:64]
                or Path(orig_name).stem[:64]
                or f"便携模型 · {import_id[-6:]}"
            )
            model_id = f"import:{import_id}"
            now = time.time()
            with self._lock:
                models_map = self._sync_discovered_models_locked()
                models_map[model_id] = {
                    "id": model_id,
                    "display_name": display_name,
                    "source": "portable",
                    "source_label": "便携推理模型",
                    "recommended": False,
                    "checkpoint_path": str(manifest_path.resolve()),
                    "created_at": now,
                    "primary_deck_label": portable_info["deck_name"],
                    "opponent_label": "",
                    "rounds": 0,
                    "total_games": 0,
                    "run_dir": "",
                    "eval_report": None,
                    "arch_version": portable_info["arch_version"],
                    "custom_layers": portable_info["custom_layers"],
                }
                self._write_index_raw(models_map)

            imported = self.get_model(model_id)
            layers_note = (
                f"（含自定义层：{', '.join(portable_info['custom_layers'])}，免源码直接可用）"
                if portable_info["custom_layers"]
                else "（自包含推理包，免源码直接可用）"
            )
            self._emit_app_log("SYS", f"[模型管理] 已导入便携推理模型「{display_name}」{layers_note}")
            return {
                "ok": True,
                "kind": "portable",
                "model": imported,
                "models": self.list_models(),
                "message": f"已导入便携推理模型「{display_name}」{layers_note}。",
            }

        if lower_name.endswith(".zip"):
            restore_id = f"restored-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
            dest_run_dir = self._runs_dir / restore_id
            staging_dir = Path(tempfile.mkdtemp(prefix="restore-", dir=self._storage_root))
            try:
                with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
                    names = zf.namelist()
                    pt_members = [n for n in names if n.endswith(".pt") and not Path(n).name.startswith(".")]
                    if not pt_members:
                        raise ValueError("备份压缩包内未找到 .pt 模型权重文件。")
                    for member in zf.infolist():
                        rel = Path(member.filename)
                        if rel.is_absolute() or ".." in rel.parts:
                            raise ValueError("备份包包含非法路径，已拒绝导入。")
                        target_p = (staging_dir / rel).resolve()
                        if not target_p.is_relative_to(staging_dir):
                            raise ValueError("备份包路径越界，已拒绝导入。")
                        if member.is_dir():
                            target_p.mkdir(parents=True, exist_ok=True)
                        else:
                            target_p.parent.mkdir(parents=True, exist_ok=True)
                            with zf.open(member, "r") as src_f, target_p.open("wb") as dst_f:
                                shutil.copyfileobj(src_f, dst_f)

                final_pt = staging_dir / "final.pt"
                if not final_pt.is_file():
                    first_pt = next(staging_dir.rglob("*.pt"))
                    shutil.copy2(first_pt, final_pt)

                _validate_checkpoint_file(final_pt)

                meta_path = staging_dir / "run_meta.json"
                meta: dict[str, Any] = {}
                if meta_path.is_file():
                    try:
                        meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    except Exception:
                        meta = {}

                model_id = f"run:{restore_id}"
                original_model_id = str(meta.get("model_id") or "")
                base_title = (
                    custom_name.strip()[:64]
                    or str(meta.get("display_name") or "").strip()[:64]
                    or Path(orig_name).stem[:64]
                )
                now = time.time()
                meta["model_id"] = model_id
                meta["display_name"] = base_title
                meta["source"] = "restored"
                meta["restored_at"] = now
                reference_file = staging_dir / "references.json"
                reference_entries = []
                if reference_file.is_file():
                    entries = json.loads(reference_file.read_text(encoding="utf-8"))
                    if not isinstance(entries, list) or len(entries) > 2:
                        raise ValueError("备份中的基准权重索引无效。")
                    for idx, ref in enumerate(entries):
                        if not isinstance(ref, dict) or not isinstance(ref.get("id"), str) or not ref["id"]:
                            raise ValueError("备份中的基准权重记录无效。")
                        path = Path("references") / f"{idx}.pt"
                        _validate_checkpoint_file(staging_dir / path)
                        reference_entries.append((ref, path))

                with self._lock:
                    models_map = self._sync_discovered_models_locked()
                    restored_ids = {original_model_id: model_id} if original_model_id else {}
                    for idx, (ref, rel_path) in enumerate(reference_entries):
                        original_id = ref["id"]
                        previous = models_map.get(original_id)
                        if previous and cmp(previous["checkpoint_path"], staging_dir / rel_path, shallow=False):
                            restored_ids[original_id] = original_id
                            continue
                        reference_id = f"import:{restore_id}-ref-{idx}"
                        restored_ids[original_id] = reference_id
                        models_map[reference_id] = {
                            "id": reference_id,
                            "source": "imported",
                            "source_label": "备份基准权重",
                            "display_name": str(ref.get("display_name") or "恢复的基准权重")[:64],
                            "checkpoint_path": str(dest_run_dir / rel_path),
                            "created_at": now,
                        }
                    start_id = str(meta.get("start_model_id") or "")
                    meta["start_model_id"] = restored_ids.get(start_id, start_id)
                    if isinstance(meta.get("eval_report"), dict):
                        report = meta["eval_report"]
                        before_id = str(report.get("before_model_id") or "")
                        report["before_model_id"] = restored_ids.get(before_id, before_id)
                        report["after_model_id"] = model_id
                    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    staging_dir.rename(dest_run_dir)
                    models_map[model_id] = {
                        "id": model_id,
                        "display_name": base_title,
                        "source": "restored",
                        "source_label": "备份恢复",
                        "recommended": False,
                        "checkpoint_path": str(dest_run_dir / "final.pt"),
                        "created_at": now,
                        "primary_deck_label": str(meta.get("primary_deck_label") or ""),
                        "opponent_label": str(meta.get("opponent_label") or ""),
                        "rounds": int(meta.get("completed_rounds") or meta.get("rounds") or 0),
                        "total_games": int(meta.get("total_games") or 0),
                        "run_dir": str(dest_run_dir.resolve()),
                        "start_model_id": str(meta.get("start_model_id") or ""),
                        "eval_report": meta.get("eval_report"),
                    }
                    self._write_index_raw(models_map)

                restored_model = self.get_model(model_id)
                return {
                    "ok": True,
                    "kind": "backup",
                    "model": restored_model,
                    "models": self.list_models(),
                    "message": f"已恢复训练备份「{base_title}」（包含配置与评测记录，未覆盖当前推理模型）。",
                }
            except Exception:
                shutil.rmtree(dest_run_dir, ignore_errors=True)
                raise
            finally:
                if staging_dir.exists():
                    shutil.rmtree(staging_dir, ignore_errors=True)

        raise ValueError("仅支持导入 .pt 权重文件或 .zip 训练备份压缩包。")

    # ------------------------------------------------------------------ Deck Setup Builder
    def _prepare_run_decks(
        self,
        *,
        run_dir: Path,
        deck_source: str,
        builtin_target: str,
        custom_deck_code: str,
        custom_deck_name: str,
        opponent_mode: str,
        opponent_builtin_names: list[str],
        opponent_paste_codes: str,
    ) -> dict[str, Any]:
        paths = resolve_hearthpilot_paths()
        std_decks_path = Path(paths["decks_file"])
        if not std_decks_path.is_file():
            raise ValueError("未找到内置标准卡组池文件 standard-decks-v3722.json。")
        builtin_map: dict[str, str] = json.loads(std_decks_path.read_text(encoding="utf-8"))

        # Case A: Built-in full pool sampling
        if deck_source == "builtin" and not str(builtin_target or "").strip():
            run_decks_path = run_dir / "decks.json"
            shutil.copyfile(std_decks_path, run_decks_path)
            return {
                "decks_file": str(run_decks_path.resolve()),
                "primary_deck": "",
                "primary_deck_label": "内置 52 套标准卡组全池抽样",
                "opponent_label": "内置卡组池自动配对",
                "custom_deck_code": "",
                "opponent_count": 0,
            }

        # Determine primary deck (either fixed built-in deck or validated custom deck)
        if deck_source == "builtin":
            target_name = str(builtin_target).strip()
            if target_name not in builtin_map:
                raise ValueError(f"内置卡组池中不存在「{target_name}」。")
            primary_label = target_name
            primary_code = builtin_map[target_name]
        else:
            val = validate_decks(
                custom_deck_code,
                custom_name=custom_deck_name,
                allow_multiple=False,
            )
            if not val["ok"] or not val["decks"]:
                raise ValueError(val.get("error") or "主练自定义卡组校验未通过。")
            p_deck = val["decks"][0]
            primary_label = str(p_deck["name"]).strip() or "自定义主练卡组"
            primary_code = str(p_deck["code"]).strip()

        # Determine opponent pool
        opp_mode = str(opponent_mode or "auto").strip().lower()
        run_decks: dict[str, str] = {primary_label: primary_code}
        opponent_count = 0

        if opp_mode == "builtin":
            picked = [str(n).strip() for n in (opponent_builtin_names or []) if str(n).strip()]
            if not picked:
                raise ValueError("请至少选择 1 套指定的内置对手卡组。")
            opp_labels: list[str] = []
            for name in picked:
                if name not in builtin_map:
                    raise ValueError(f"对手内置卡组「{name}」不存在。")
                key = f"{name} (对手)" if name == primary_label else name
                run_decks[key] = builtin_map[name]
                opp_labels.append(name)
            opponent_count = len(opp_labels)
            opponent_label = "、".join(opp_labels[:3]) + (f" 等 {len(opp_labels)} 套" if len(opp_labels) > 3 else "")
        elif opp_mode == "paste":
            opp_val = validate_decks(
                opponent_paste_codes,
                allow_multiple=True,
            )
            if not opp_val["ok"] or not opp_val["decks"]:
                raise ValueError(opp_val.get("error") or "对手套牌码校验未通过。")
            opp_labels = []
            for idx, od in enumerate(opp_val["decks"], start=1):
                raw_lbl = str(od["name"]).strip() or f"对手套牌 #{idx}"
                key = f"{raw_lbl} (对手#{idx})" if raw_lbl in run_decks else raw_lbl
                run_decks[key] = str(od["code"]).strip()
                opp_labels.append(raw_lbl)
            opponent_count = len(opp_labels)
            opponent_label = "、".join(opp_labels[:3]) + (f" 等 {len(opp_labels)} 套" if len(opp_labels) > 3 else "")
        else:
            # Auto match against all 52 built-in standard decks
            for b_name, b_code in builtin_map.items():
                key = f"{b_name} (内置池)" if b_name == primary_label and b_code != primary_code else b_name
                if key not in run_decks:
                    run_decks[key] = b_code
            opponent_label = "自动从内置 52 套卡组池匹配"

        custom_decks_path = run_dir / "decks.json"
        custom_decks_path.write_text(
            json.dumps(run_decks, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return {
            "decks_file": str(custom_decks_path.resolve()),
            "primary_deck": primary_label,
            "primary_deck_label": primary_label,
            "opponent_label": opponent_label,
            "custom_deck_code": primary_code if deck_source == "custom" else "",
            "opponent_count": opponent_count,
        }

    # ------------------------------------------------------------------ Training Job Lifecycle
    def _load_run_log_entries(self, run_dir: Path, limit: int = 200) -> deque[dict[str, Any]]:
        entries: deque[dict[str, Any]] = deque(maxlen=TRAINING_LOG_HISTORY)
        log_file = run_dir / "train.log"
        if not log_file.is_file():
            return entries
        try:
            raw_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return entries
        line_re = re.compile(r"^\[(\d{2}:\d{2}:\d{2})\]\s+\[([^\]]+)\]\s+(.*)$")
        now = time.time()
        for raw in raw_lines[-limit:]:
            self._train_log_seq += 1
            m = line_re.match(raw)
            if m:
                t_str, tag, msg = m.group(1), m.group(2)[:32], bounded_log_text(m.group(3))
            else:
                t_str, tag, msg = "", "日志", bounded_log_text(raw)
            entries.append({
                "seq": self._train_log_seq,
                "ts": now,
                "time_str": t_str,
                "tag": tag,
                "message": msg,
            })
        return entries

    def _inspect_run_resume(self, run_dir: Path) -> Optional[dict[str, Any]]:
        if not run_dir.is_dir():
            return None
        job_path = run_dir / "job.json"
        meta_path = run_dir / "run_meta.json"
        if not job_path.is_file() or not meta_path.is_file():
            return None
        try:
            job = json.loads(job_path.read_text(encoding="utf-8"))
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(job, dict) or not isinstance(meta, dict):
            return None

        mode = str(job.get("mode") or meta.get("mode") or "online").strip().lower()
        total_rounds = max(1, int(job.get("rounds") or meta.get("rounds") or 1))
        resume_file = run_dir / RESUME_STATE_FILENAME
        resume_state: Optional[dict[str, Any]] = None
        if resume_file.is_file():
            try:
                raw_rs = json.loads(resume_file.read_text(encoding="utf-8"))
                if isinstance(raw_rs, dict):
                    resume_state = raw_rs
            except Exception:
                resume_state = None

        final_pt = run_dir / "final.pt"
        if resume_state is None:
            # Synthesize resume state for older/interrupted runs that predate resume_state.json
            completed_rounds = max(0, int(meta.get("completed_rounds") or 0))
            if completed_rounds <= 0 or completed_rounds >= total_rounds or not final_pt.is_file():
                return None
            history = meta.get("metrics_history") if isinstance(meta.get("metrics_history"), list) else []
            elapsed_est = sum(
                float(m.get("round_seconds") or 0.0)
                for m in history
                if isinstance(m, dict)
            )
            pool_entries: list[dict[str, Any]] = []
            start_ckpt = str(job.get("start_checkpoint") or "").strip()
            if start_ckpt and Path(start_ckpt).is_file():
                pool_entries.append({"path": str(Path(start_ckpt).resolve()), "reward_sum": 0.0, "games": 0})
            round_pts = sorted(run_dir.glob("round-*.pt"))
            for rp in round_pts[-6:]:
                pool_entries.append({"path": str(rp.resolve()), "reward_sum": 0.0, "games": 0})
            replay_groups: list[list[str]] = []
            rollouts_dir = run_dir / "rollouts"
            if rollouts_dir.is_dir():
                latest_shards = sorted(rollouts_dir.glob(f"rollout-{completed_rounds:04d}-*.jsonl"))
                if latest_shards:
                    replay_groups.append([str(p.relative_to(run_dir)) for p in latest_shards])
            latest_round_pt = run_dir / f"round-{completed_rounds:04d}.pt"
            resume_state = {
                "version": 1,
                "run_id": run_dir.name,
                "mode": mode,
                "status": str(meta.get("status") or "stopped"),
                "completed_rounds": completed_rounds,
                "total_rounds": total_rounds,
                "next_round": completed_rounds + 1,
                "total_games": int(meta.get("total_games") or 0),
                "elapsed_sec": round(elapsed_est, 2),
                "budget_minutes": int(job.get("budget_minutes") or meta.get("budget_minutes") or 30),
                "anchor_checkpoint": start_ckpt,
                "latest_checkpoint": str((latest_round_pt if latest_round_pt.is_file() else final_pt).resolve()),
                "optimizer_path": str((run_dir / OPTIMIZER_STATE_FILENAME).resolve())
                if (run_dir / OPTIMIZER_STATE_FILENAME).is_file()
                else "",
                "pool": pool_entries,
                "replay_rounds_files": replay_groups,
                "first_seed": int(job.get("first_seed") or 6900000),
                "updated_at": float(meta.get("updated_at") or meta_path.stat().st_mtime),
            }

        status_str = str(resume_state.get("status") or meta.get("status") or "")
        completed_rounds = max(0, int(resume_state.get("completed_rounds") or 0))
        rs_total_rounds = max(1, int(resume_state.get("total_rounds") or total_rounds))
        decks_ok = True
        if mode == "online":
            decks_file = str(job.get("decks_file") or "").strip()
            decks_ok = bool(decks_file and Path(decks_file).is_file())
        else:
            rollout_dir = str(job.get("rollout_dir") or "").strip()
            decks_ok = bool(rollout_dir and Path(rollout_dir).exists())

        latest_ckpt = str(resume_state.get("latest_checkpoint") or "").strip()
        start_ckpt = str(job.get("start_checkpoint") or "").strip()
        ckpt_ok = bool(
            (latest_ckpt and Path(latest_ckpt).is_file())
            or final_pt.is_file()
            or (completed_rounds == 0 and start_ckpt and Path(start_ckpt).is_file())
        )
        can_resume = (
            status_str != "completed"
            and completed_rounds < rs_total_rounds
            and decks_ok
            and ckpt_ok
        )
        return {
            "can_resume": can_resume,
            "status": status_str,
            "completed_rounds": completed_rounds,
            "total_rounds": rs_total_rounds,
            "next_round": completed_rounds + 1,
            "total_games": int(resume_state.get("total_games") or meta.get("total_games") or 0),
            "elapsed_sec": float(resume_state.get("elapsed_sec") or meta.get("elapsed_sec") or 0.0),
            "budget_minutes": int(resume_state.get("budget_minutes") or job.get("budget_minutes") or 30),
            "updated_at": float(resume_state.get("updated_at") or 0.0),
            "resume_state": resume_state,
            "job": job,
            "meta": meta,
        }

    def _restore_paused_run_on_boot(self) -> None:
        if not self._runs_dir.is_dir():
            return
        candidates: list[tuple[float, Path, dict[str, Any]]] = []
        for run_dir in self._runs_dir.iterdir():
            if not run_dir.is_dir():
                continue
            info = self._inspect_run_resume(run_dir)
            if info and info["can_resume"] and info["status"] == "paused":
                candidates.append((float(info["updated_at"]), run_dir, info))
        if not candidates:
            return
        candidates.sort(key=lambda item: item[0], reverse=True)
        _, run_dir, info = candidates[0]
        job = info["job"]
        meta = info["meta"]
        comp_r = int(info["completed_rounds"])
        total_r = int(info["total_rounds"])
        elapsed_sec = float(info["elapsed_sec"])
        final_pt = run_dir / "final.pt"
        saved_ckpt = str(final_pt.resolve()) if final_pt.is_file() else ""
        model_id = str(meta.get("model_id") or f"run:{run_dir.name}")
        display_name = str(meta.get("display_name") or run_dir.name)
        pct = min(99, int(round((comp_r / max(1, total_r)) * 100)))
        with self._lock:
            self._train_state = {
                **self._empty_train_state(),
                "status": "paused",
                "run_id": run_dir.name,
                "model_id": model_id,
                "model_name": display_name,
                "mode": str(job.get("mode") or meta.get("mode") or "online"),
                "device": str(job.get("device") or meta.get("device") or "auto"),
                "round": min(total_r, comp_r + 1),
                "total_rounds": total_r,
                "completed_rounds": comp_r,
                "percent": pct,
                "stage": 2 if comp_r > 0 else 0,
                "stage_label": "已暂停",
                "games_done": 0,
                "games_target": int(job.get("games_per_round") or meta.get("games_per_round") or 0),
                "total_games": int(info["total_games"]),
                "current_text": (
                    f"已暂停（已完成 {comp_r} / {total_r} 轮，权重与优化器断点已保留，可随时恢复）"
                    if comp_r > 0
                    else "已暂停（尚未完成第 1 轮，可随时恢复）"
                ),
                "budget_minutes": int(info["budget_minutes"]),
                "started_at": None,
                "finished_at": None,
                "paused_at": float(meta.get("paused_at") or info["updated_at"] or time.time()),
                "elapsed_sec": round(elapsed_sec, 1),
                "prior_elapsed_sec": round(elapsed_sec, 2),
                "pause_requested": False,
                "can_resume": True,
                "saved_checkpoint": saved_ckpt,
                "saved_checkpoint_display": self._display_path(final_pt) if saved_ckpt else "",
                "primary_deck_label": str(meta.get("primary_deck_label") or ""),
                "opponent_label": str(meta.get("opponent_label") or ""),
                "start_model_id": str(meta.get("start_model_id") or ""),
                "metrics_history": list(meta.get("metrics_history") or []),
                "logs": self._load_run_log_entries(run_dir),
            }

    def training_status(self, *, include_logs: bool = True) -> dict[str, Any]:
        with self._lock:
            snap = dict(self._train_state)
            snap["logs"] = list(self._train_state["logs"])[-300:] if include_logs else []
            snap["metrics_history"] = list(self._train_state["metrics_history"])
            if snap["status"] == "running" and snap["started_at"]:
                base = float(snap.get("prior_elapsed_sec") or 0.0)
                snap["elapsed_sec"] = round(base + max(0.0, time.time() - float(snap["started_at"])), 1)
            return snap

    def training_log_tail(self, after: int, stream_id: str) -> dict[str, Any]:
        with self._lock:
            return log_page(
                self._train_state["logs"], self._train_log_seq, self._train_state["run_id"],
                after, stream_id,
            )

    def is_busy(self) -> bool:
        with self._lock:
            return self._job_start_lock.locked() or self._train_proc is not None or self._eval_proc is not None

    @contextmanager
    def _reserve_job_start(self):
        if not self._job_start_lock.acquire(blocking=False):
            raise RuntimeError("正在启动训练或评测任务，请稍候。")
        try:
            with self._lock:
                if self._train_proc is not None or self._eval_proc is not None:
                    raise RuntimeError("已有训练或评测任务，请等待当前任务结束。")
            yield
        finally:
            self._job_start_lock.release()

    def _append_train_log_locked(self, tag: str, message: str, run_dir: Optional[Path] = None) -> None:
        self._train_log_seq += 1
        now = time.time()
        t_str = datetime.fromtimestamp(now).strftime("%H:%M:%S")
        tag = tag[:32]
        message = bounded_log_text(message)
        entry = {
            "seq": self._train_log_seq,
            "ts": now,
            "time_str": t_str,
            "tag": tag,
            "message": message,
        }
        self._train_state["logs"].append(entry)
        if run_dir is not None and run_dir.is_dir():
            try:
                with (run_dir / "train.log").open("a", encoding="utf-8") as fh:
                    fh.write(f"[{t_str}] [{tag}] {message}\n")
            except OSError:
                pass

    def start_training(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._reserve_job_start():
            return self._start_training(payload)

    def _start_training(self, payload: dict[str, Any]) -> dict[str, Any]:
        mode = str(payload.get("mode") or "online").strip().lower()
        if mode not in ("online", "offline"):
            mode = "online"

        env_info = self.environment_overview()
        if mode == "online" and not env_info["online_ready"]:
            raise ValueError(f"训练环境尚未就绪：{env_info['summary']}。请检查所选引擎和模型。")
        if mode == "offline" and not env_info["offline_ready"]:
            raise ValueError("缺少 PyTorch 或起始模型权重，请先准备环境。")

        start_model_id = str(payload.get("start_model_id") or "").strip()
        start_model = self.get_model(start_model_id) if start_model_id else None
        if start_model_id and start_model is None:
            raise ValueError("所选起始权重已不存在，请重新选择。")
        if start_model is None:
            models = self.list_models()
            start_model = next(
                (m for m in models if m.get("recommended") and m.get("trainable", True)),
                next((m for m in models if m.get("trainable", True)), None),
            )
        if start_model is None:
            raise ValueError("未找到可用的起始模型权重。")
        if start_model.get("is_official_ensemble"):
            raise ValueError(
                "官方冠军集成为冻结的多模型异构集成，用于实盘与只读推理；本地自博弈微调请选择单权重 .pt 模型。"
            )
        if start_model.get("is_portable") or is_portable_model_path(start_model.get("checkpoint_path")):
            raise ValueError(
                "所选模型为便携推理包（.zip），仅支持实盘评测与模型推理，不支持作为续训起点；如需续训请使用原版 .pt 权重或切换到其自定义引擎目录。"
            )

        budget_minutes = max(2, min(2880, int(payload.get("budget_minutes") or 30)))
        manual = bool(payload.get("manual"))
        deck_source = str(payload.get("deck_source") or "builtin").strip().lower()
        builtin_target = str(payload.get("builtin_target") or "").strip()
        custom_deck_code = str(payload.get("custom_deck_code") or "").strip()
        custom_deck_name = str(payload.get("custom_deck_name") or "").strip()
        opponent_mode = str(payload.get("opponent_mode") or "auto").strip().lower()
        raw_opp_names = payload.get("opponent_builtin_names")
        if isinstance(raw_opp_names, str):
            opp_builtin_names = [raw_opp_names] if raw_opp_names.strip() else []
        elif isinstance(raw_opp_names, list):
            opp_builtin_names = [str(x) for x in raw_opp_names if str(x).strip()]
        else:
            opp_builtin_names = []
        opponent_paste_codes = str(payload.get("opponent_paste_codes") or "").strip()

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_id = f"train-{stamp}-{uuid.uuid4().hex[:6]}"
        run_dir = self._runs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        resolved_rollout_dir = ""
        try:
            if mode == "online":
                deck_cfg = self._prepare_run_decks(
                    run_dir=run_dir,
                    deck_source=deck_source,
                    builtin_target=builtin_target,
                    custom_deck_code=custom_deck_code,
                    custom_deck_name=custom_deck_name,
                    opponent_mode=opponent_mode,
                    opponent_builtin_names=opp_builtin_names,
                    opponent_paste_codes=opponent_paste_codes,
                )
            else:
                rollout_dir = str(payload.get("rollout_dir") or "").strip()
                if not rollout_dir:
                    candidates: list[tuple[float, Path]] = []
                    if self._runs_dir.is_dir():
                        for prev_run in self._runs_dir.iterdir():
                            if prev_run == run_dir or not prev_run.is_dir():
                                continue
                            r_dir = prev_run / "rollouts"
                            if r_dir.is_dir() and any(r_dir.glob("*.jsonl")):
                                candidates.append((r_dir.stat().st_mtime, r_dir))
                    if not candidates:
                        raise ValueError("尚未生成过本地模拟对局记录，请先使用「生成模拟对局」模式训练，或指定对局记录目录。")
                    candidates.sort(key=lambda item: item[0], reverse=True)
                    exp_rollout = candidates[0][1].resolve()
                else:
                    exp_rollout = Path(rollout_dir).expanduser().resolve()
                    if not exp_rollout.exists():
                        raise ValueError(f"对局记录目录不存在：{exp_rollout}")
                resolved_rollout_dir = str(exp_rollout)
                deck_cfg = {
                    "decks_file": "",
                    "primary_deck": "",
                    "primary_deck_label": f"离线轨迹 ({exp_rollout.parent.name if exp_rollout.name == 'rollouts' else exp_rollout.name})",
                    "opponent_label": "使用已有对局记录",
                    "custom_deck_code": "",
                    "opponent_count": 0,
                }

            plan = self.recommend_plan(
                budget_minutes=budget_minutes,
                mode=mode,
                manual=manual,
                manual_games_per_round=int(payload.get("games_per_round") or 16),
                manual_rounds=int(payload.get("rounds") or 3),
                opponent_count=int(deck_cfg["opponent_count"]),
            )
        except Exception:
            shutil.rmtree(run_dir, ignore_errors=True)
            raise

        paths = resolve_hearthpilot_paths()
        hw = env_info["hardware"]
        device = str(payload.get("device") or hw["device"] or "auto")
        rollout_k = max(2, min(64, int(payload.get("rollout_k") or 16)))

        short_deck = (
            deck_cfg["primary_deck"]
            if deck_cfg["primary_deck"]
            else ("离线轨迹" if mode == "offline" else "全池自博弈")
        )
        default_display_name = (
            str(payload.get("model_name") or "").strip()[:64]
            or f"{short_deck} · {datetime.now().strftime('%m-%d %H:%M')}"
        )
        model_id = f"run:{run_id}"
        stop_file = run_dir / "stop.flag"
        pause_file = run_dir / "pause.flag"
        stop_file.unlink(missing_ok=True)
        pause_file.unlink(missing_ok=True)
        # Randomize seed block slightly per run inside 6,900,000+ range (strictly disjoint from eval 6,800,000)
        first_seed = 6900000 + (int(time.time()) % 50000) * 20

        job_spec = {
            "job_type": "train",
            "run_id": run_id,
            "model_id": model_id,
            "mode": mode,
            "device": device,
            "exp_dir": str(Path(paths["exp_dir"]).resolve()),
            "run_dir": str(run_dir.resolve()),
            "start_checkpoint": start_model["checkpoint_path"],
            "dotnet_bin": str(paths.get("dotnet_bin") or ""),
            "worker_dll": str(Path(paths["worker_dll"]).resolve()),
            "decks_file": deck_cfg["decks_file"],
            "primary_deck": deck_cfg["primary_deck"],
            "rollout_dir": resolved_rollout_dir,
            "rounds": plan["rounds"],
            "games_per_round": plan["games_per_round"],
            "budget_minutes": budget_minutes,
            "rollout_k": rollout_k,
            "update_epochs": 2,
            "lr": 3e-5,
            "first_seed": first_seed,
            "stop_file": str(stop_file.resolve()),
            "pause_file": str(pause_file.resolve()),
            "resume": False,
        }
        job_file = run_dir / "job.json"
        job_file.write_text(json.dumps(job_spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        run_meta = {
            "run_id": run_id,
            "model_id": model_id,
            "display_name": default_display_name,
            "source": "trained",
            "status": "running",
            "mode": mode,
            "device": device,
            "created_at": time.time(),
            "start_model_id": start_model["id"],
            "start_model_name": start_model["display_name"],
            "budget_minutes": budget_minutes,
            "rounds": plan["rounds"],
            "completed_rounds": 0,
            "games_per_round": plan["games_per_round"],
            "total_games": 0,
            "elapsed_sec": 0.0,
            "deck_source": deck_source,
            "builtin_target": builtin_target,
            "primary_deck": deck_cfg["primary_deck"],
            "primary_deck_label": deck_cfg["primary_deck_label"],
            "opponent_mode": opponent_mode,
            "opponent_builtin_names": opp_builtin_names,
            "opponent_paste_codes": opponent_paste_codes,
            "opponent_label": deck_cfg["opponent_label"],
            "custom_deck_code": deck_cfg["custom_deck_code"],
            "auto_eval_and_bind": bool(payload.get("auto_eval_and_bind")) and bool(deck_cfg["custom_deck_code"]),
            "auto_bind_threshold_wr": float(payload.get("auto_bind_threshold_wr") if payload.get("auto_bind_threshold_wr") is not None else 52.0),
            "auto_eval_games": max(4, min(200, int(payload.get("auto_eval_games") or 20))),
            "metrics_history": [],
            "eval_report": None,
        }
        (run_dir / "run_meta.json").write_text(
            json.dumps(run_meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        py_exe = _find_python_executable(self._project_root)
        env = dict(os.environ)
        _pkg_srcs = [str(p) for p in sorted((PROJECT_ROOT / "packages").glob("*/src")) if p.is_dir()]
        py_paths = [
            *_pkg_srcs,
            str(ARRIVER_ROOT / "src"),
            str(ARRIVER_ROOT),
            *[p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p],
        ]
        env["PYTHONPATH"] = os.pathsep.join(py_paths)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        proc = subprocess.Popen(
            [
                py_exe,
                "-u",
                "-m",
                "hpc_sim_pilot.training_worker",
                "--job-file",
                str(job_file),
            ],
            cwd=str(self._project_root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

        with self._lock:
            self._train_proc = proc
            self._train_state = {
                **self._empty_train_state(),
                "status": "running",
                "run_id": run_id,
                "model_id": model_id,
                "model_name": default_display_name,
                "mode": mode,
                "device": device,
                "round": 1,
                "total_rounds": plan["rounds"],
                "completed_rounds": 0,
                "percent": 0,
                "stage": 0,
                "stage_label": "读取对局记录" if mode == "offline" else "模拟对局",
                "games_done": 0,
                "games_target": plan["games_per_round"],
                "total_games": 0,
                "current_text": "正在初始化训练进程…",
                "budget_minutes": budget_minutes,
                "started_at": time.time(),
                "primary_deck_label": deck_cfg["primary_deck_label"],
                "opponent_label": deck_cfg["opponent_label"],
                "start_model_id": start_model["id"],
                "auto_eval_and_bind": bool(run_meta["auto_eval_and_bind"]),
                "auto_bind_threshold_wr": float(run_meta["auto_bind_threshold_wr"]),
                "post_bind_phase": "",
                "post_bind_summary": "",
                "custom_deck_code": str(deck_cfg["custom_deck_code"] or ""),
            }
            self._append_train_log_locked(
                "启动",
                f"已启动训练任务「{default_display_name}」（起始权重：{start_model['display_name']} · 预算 {budget_minutes} 分钟）",
                run_dir=run_dir,
            )

        self._emit_app_log("SYS", f"[模型训练] 已启动训练任务：{default_display_name}（{plan['rounds']} 轮）")
        threading.Thread(
            target=self._watch_train_process,
            args=(proc, run_dir, model_id, default_display_name),
            name=f"hp-train-{run_id}",
            daemon=True,
        ).start()
        return self.training_status()

    def _watch_train_process(
        self,
        proc: subprocess.Popen,
        run_dir: Path,
        model_id: str,
        initial_name: str,
    ) -> None:
        meta_path = run_dir / "run_meta.json"
        assert proc.stdout is not None
        last_diagnostic = ""

        for line in bounded_lines(proc.stdout, WORKER_EVENT_MAX_CHARS):
            if not line:
                continue
            if line.startswith(EVENT_PREFIX):
                try:
                    evt = json.loads(line[len(EVENT_PREFIX):])
                except Exception:
                    continue
                self._handle_train_event(evt, run_dir, meta_path, model_id, initial_name)
            else:
                last_diagnostic = bounded_log_text(line)

        rc = proc.wait()
        with self._lock:
            if self._train_proc is proc:
                self._train_proc = None
            cur_status = self._train_state.get("status")
            if cur_status == "running":
                if self._train_state.get("pause_requested") and rc == 0:
                    comp_r = int(self._train_state.get("completed_rounds") or 0)
                    total_r = max(1, int(self._train_state.get("total_rounds") or 1))
                    self._train_state["status"] = "paused"
                    self._train_state["pause_requested"] = False
                    self._train_state["paused_at"] = time.time()
                    self._train_state["can_resume"] = comp_r < total_r
                    self._train_state["current_text"] = (
                        f"已暂停（已完成 {comp_r} / {total_r} 轮，权重与优化器断点已保留，可随时恢复）"
                        if comp_r > 0
                        else "已暂停（尚未完成第 1 轮，可随时恢复）"
                    )
                elif rc == 0 and self._train_state.get("completed_rounds", 0) > 0:
                    self._train_state["status"] = "completed"
                    self._train_state["pause_requested"] = False
                    self._train_state["can_resume"] = False
                    self._train_state["finished_at"] = time.time()
                    self._train_state["percent"] = 100
                    self._train_state["current_text"] = "训练完成"
                else:
                    err_msg = last_diagnostic or f"训练进程异常退出（退出码 {rc}）"
                    resume_info = self._inspect_run_resume(run_dir)
                    self._train_state["status"] = "failed"
                    self._train_state["pause_requested"] = False
                    self._train_state["can_resume"] = bool(resume_info and resume_info["can_resume"])
                    self._train_state["finished_at"] = time.time()
                    self._train_state["error"] = err_msg
                    self._train_state["current_text"] = f"训练失败：{err_msg[:80]}"
                    self._append_train_log_locked("错误", err_msg, run_dir=run_dir)
            should_auto_bind = (
                self._train_state.get("status") == "completed"
                and not self._train_state.get("stopped_by_user")
                and bool(self._train_state.get("auto_eval_and_bind"))
                and bool(self._train_state.get("custom_deck_code"))
            )

        if should_auto_bind:
            self._trigger_post_train_auto_eval_and_bind(run_dir, model_id)

    def _trigger_post_train_auto_eval_and_bind(self, run_dir: Path, model_id: str) -> None:
        """Kick off paired evaluation after custom-deck training and auto-bind to deckstring if threshold met."""
        meta_path = run_dir / "run_meta.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
        except Exception:
            meta = {}
        deck_code = str(meta.get("custom_deck_code") or "").strip()
        deck_name = str(meta.get("primary_deck_label") or "").strip()
        start_model_id = str(meta.get("start_model_id") or "").strip()
        threshold_wr = float(meta.get("auto_bind_threshold_wr") if meta.get("auto_bind_threshold_wr") is not None else 52.0)
        eval_games = max(4, min(200, int(meta.get("auto_eval_games") or 20)))
        if not deck_code or not start_model_id:
            return
        with self._lock:
            self._train_state["post_bind_phase"] = "evaluating"
            self._train_state["post_bind_summary"] = (
                f"正在定向配对评测（每模型 {eval_games} 局 vs 起始底座），达标阈值 ≥ {threshold_wr:.0f}%…"
            )
            self._pending_auto_bind_eval = {
                "after_model_id": model_id,
                "deck_code": deck_code,
                "deck_name": deck_name,
                "threshold_wr": threshold_wr,
                "run_dir": str(run_dir),
            }
            self._append_train_log_locked(
                "评测",
                f"训练完成，自动启动定向配对评测（每模型 {eval_games} 局 vs 起始底座，达标 ≥{threshold_wr:.0f}% 将自动绑定实盘）…",
                run_dir=run_dir,
            )
        try:
            self.start_evaluation(
                {
                    "before_model_id": start_model_id,
                    "after_model_id": model_id,
                    "scope": "deck",
                    "custom_deck_code": deck_code,
                    "custom_deck_name": deck_name,
                    "games_per_model": eval_games,
                }
            )
        except Exception as exc:
            with self._lock:
                self._pending_auto_bind_eval = None
                self._train_state["post_bind_phase"] = "skipped"
                self._train_state["post_bind_summary"] = f"自动配对评测未启动（{exc}），可在模型管理中手动绑定套牌码。"
                self._append_train_log_locked(
                    "评测",
                    f"自动配对评测未能启动（{exc}），权重已保留，可手动评测或绑定实盘。",
                    run_dir=run_dir,
                )

    def _handle_train_event(
        self,
        evt: dict[str, Any],
        run_dir: Path,
        meta_path: Path,
        model_id: str,
        initial_name: str,
    ) -> None:
        etype = str(evt.get("type") or "")
        with self._lock:
            if etype == "log":
                self._append_train_log_locked(
                    str(evt.get("tag") or "信息"),
                    str(evt.get("message") or ""),
                    run_dir=run_dir,
                )
                return

            if etype == "progress":
                r = int(evt.get("round") or 1)
                total_r = max(1, int(evt.get("total_rounds") or self._train_state["total_rounds"] or 1))
                comp_r = int(evt.get("completed_rounds") or 0)
                stage = int(evt.get("stage") or 0)
                g_done = int(evt.get("games_done") or 0)
                g_target = max(1, int(evt.get("games_target") or 1))
                stage_frac = (
                    0.72 * min(1.0, g_done / g_target)
                    if stage == 0
                    else (0.88 if stage == 1 else 0.96)
                )
                pct = min(99, int(round(((comp_r + stage_frac) / total_r) * 100)))
                self._train_state.update({
                    "round": r,
                    "total_rounds": total_r,
                    "completed_rounds": comp_r,
                    "stage": stage,
                    "stage_label": str(evt.get("stage_label") or ""),
                    "games_done": g_done,
                    "games_target": int(evt.get("games_target") or 0),
                    "percent": max(int(self._train_state.get("percent") or 0), pct),
                    "current_text": str(evt.get("current_text") or ""),
                })
                return

            if etype == "round_saved":
                comp_r = int(evt.get("completed_rounds") or evt.get("round") or 1)
                total_r = max(1, int(evt.get("total_rounds") or self._train_state["total_rounds"] or 1))
                ckpt_str = str(evt.get("checkpoint") or "")
                ckpt_p = Path(ckpt_str).resolve() if ckpt_str else (run_dir / "final.pt")
                metrics = evt.get("metrics") or {}
                total_games = int(evt.get("total_games") or 0)
                self._train_state["completed_rounds"] = comp_r
                self._train_state["total_games"] = total_games
                self._train_state["percent"] = min(100, int(round((comp_r / total_r) * 100)))
                self._train_state["saved_checkpoint"] = str(ckpt_p)
                self._train_state["saved_checkpoint_display"] = self._display_path(ckpt_p)
                if isinstance(metrics, dict):
                    self._train_state["metrics_history"].append(metrics)

                # Update run_meta.json & register/update in ModelRegistry immediately!
                cur_name = str(self._train_state.get("model_name") or initial_name)
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
                except Exception:
                    meta = {}
                meta["completed_rounds"] = comp_r
                meta["total_games"] = total_games
                meta["display_name"] = cur_name
                meta["metrics_history"] = list(self._train_state["metrics_history"])
                meta["elapsed_sec"] = float(evt.get("elapsed_sec") or meta.get("elapsed_sec") or 0.0)
                meta["updated_at"] = time.time()
                try:
                    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                except OSError:
                    pass

                if ckpt_p.is_file():
                    models_map = self._sync_discovered_models_locked()
                    existing = models_map.get(model_id) or {}
                    models_map[model_id] = {
                        **existing,
                        "id": model_id,
                        "display_name": str(existing.get("display_name") or cur_name),
                        "source": "trained",
                        "source_label": "本地训练",
                        "recommended": False,
                        "checkpoint_path": str(ckpt_p),
                        "created_at": float(existing.get("created_at") or time.time()),
                        "primary_deck_label": str(self._train_state.get("primary_deck_label") or ""),
                        "opponent_label": str(self._train_state.get("opponent_label") or ""),
                        "rounds": comp_r,
                        "total_games": total_games,
                        "run_dir": str(run_dir.resolve()),
                        "start_model_id": str(self._train_state.get("start_model_id") or ""),
                    }
                    self._write_index_raw(models_map)

                sec_per_game = float(metrics.get("sec_per_game") or 0.0) if isinstance(metrics, dict) else 0.0
                dev = str(self._train_state.get("device") or "mps")
                if self._train_state.get("mode") == "online" and sec_per_game > 0:
                    self._record_calibrated_speed(dev, sec_per_game)
                return

            if etype == "paused":
                comp_r = int(evt.get("completed_rounds") or self._train_state.get("completed_rounds") or 0)
                total_r = max(1, int(evt.get("total_rounds") or self._train_state.get("total_rounds") or 1))
                elapsed_val = float(evt.get("elapsed_sec") or self._train_state.get("prior_elapsed_sec") or 0.0)
                ckpt_str = str(evt.get("checkpoint") or "")
                ckpt_p = Path(ckpt_str).resolve() if ckpt_str and Path(ckpt_str).is_file() else None
                paused_now = time.time()
                self._train_state["status"] = "paused"
                self._train_state["pause_requested"] = False
                self._train_state["paused_at"] = paused_now
                self._train_state["finished_at"] = None
                self._train_state["started_at"] = None
                self._train_state["elapsed_sec"] = round(elapsed_val, 1)
                self._train_state["prior_elapsed_sec"] = round(elapsed_val, 2)
                self._train_state["completed_rounds"] = comp_r
                self._train_state["round"] = min(total_r, comp_r + 1)
                self._train_state["percent"] = min(99, int(round((comp_r / total_r) * 100)))
                self._train_state["stage"] = 2 if comp_r > 0 else 0
                self._train_state["stage_label"] = "已暂停"
                self._train_state["can_resume"] = bool(evt.get("can_resume", comp_r < total_r))
                if ckpt_p is not None:
                    self._train_state["saved_checkpoint"] = str(ckpt_p)
                    self._train_state["saved_checkpoint_display"] = self._display_path(ckpt_p)
                self._train_state["current_text"] = (
                    f"已暂停（已完成 {comp_r} / {total_r} 轮，权重与优化器断点已保留，可随时恢复）"
                    if comp_r > 0
                    else "已暂停（尚未完成第 1 轮，可随时恢复）"
                )
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
                except Exception:
                    meta = {}
                meta["status"] = "paused"
                meta["paused_at"] = paused_now
                meta["completed_rounds"] = comp_r
                meta["elapsed_sec"] = round(elapsed_val, 2)
                meta["updated_at"] = paused_now
                try:
                    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                except OSError:
                    pass
                self._emit_app_log("SYS", f"[模型训练] 已暂停任务：{self._train_state.get('model_name')}（{comp_r}/{total_r} 轮）")
                return

            if etype == "completed":
                stopped_user = bool(evt.get("stopped_by_user"))
                stopped_budget = bool(evt.get("stopped_by_budget"))
                comp_r = int(evt.get("completed_rounds") or self._train_state.get("completed_rounds") or 0)
                ckpt_str = str(evt.get("checkpoint") or "")
                has_ckpt = bool(ckpt_str and Path(ckpt_str).is_file())
                elapsed_val = float(evt.get("elapsed_sec") or 0.0)
                self._train_state["finished_at"] = time.time()
                self._train_state["started_at"] = None
                self._train_state["pause_requested"] = False
                self._train_state["paused_at"] = None
                self._train_state["elapsed_sec"] = round(elapsed_val, 1)
                self._train_state["prior_elapsed_sec"] = round(elapsed_val, 2)
                self._train_state["stopped_by_user"] = stopped_user
                self._train_state["stopped_by_budget"] = stopped_budget
                self._train_state["completed_rounds"] = comp_r
                self._train_state["can_resume"] = bool(evt.get("can_resume")) if stopped_user else False
                if stopped_user:
                    self._train_state["status"] = "stopped"
                    self._train_state["current_text"] = (
                        f"已停止（已保留前 {comp_r} 轮保存的模型）"
                        if has_ckpt
                        else "已停止（首轮尚未完成，未生成新权重）"
                    )
                else:
                    self._train_state["status"] = "completed"
                    self._train_state["stage"] = 2
                    self._train_state["percent"] = 100
                    self._train_state["current_text"] = (
                        f"已达时间预算，完成 {comp_r} 轮并保存停止"
                        if stopped_budget
                        else f"已完成全部 {comp_r} 轮训练并保存模型"
                    )
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
                except Exception:
                    meta = {}
                meta["status"] = "stopped" if stopped_user else "completed"
                meta["completed_rounds"] = comp_r
                meta["elapsed_sec"] = round(elapsed_val, 2)
                meta["updated_at"] = time.time()
                try:
                    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                except OSError:
                    pass
                return

            if etype == "failed":
                err = str(evt.get("error") or "训练执行失败")
                resume_info = self._inspect_run_resume(run_dir)
                self._train_state["status"] = "failed"
                self._train_state["pause_requested"] = False
                self._train_state["can_resume"] = bool(resume_info and resume_info["can_resume"])
                self._train_state["finished_at"] = time.time()
                self._train_state["error"] = err
                self._train_state["current_text"] = f"训练失败：{err[:80]}"

    def pause_training(self) -> dict[str, Any]:
        with self._lock:
            proc = self._train_proc
            run_id = str(self._train_state.get("run_id") or "")
            if proc is None or self._train_state.get("status") != "running":
                return self.training_status()
            already_requested = bool(self._train_state.get("pause_requested"))
            if run_id:
                pause_flag = self._runs_dir / run_id / "pause.flag"
                try:
                    pause_flag.parent.mkdir(parents=True, exist_ok=True)
                    pause_flag.write_text("pause\n", encoding="utf-8")
                except OSError:
                    pass
            self._train_state["pause_requested"] = True
            self._train_state["current_text"] = "正在暂停训练并保存断点状态（释放计算资源中）…"
            if not already_requested and run_id:
                self._append_train_log_locked(
                    "暂停",
                    "已发送暂停指令，正在保存断点状态并释放 GPU/CPU 资源…",
                    run_dir=self._runs_dir / run_id,
                )

        try:
            proc.wait(timeout=12)
            # Let _watch_train_process drain the final `paused` event & clear _train_proc
            drain_deadline = time.monotonic() + 1.5
            while time.monotonic() < drain_deadline:
                with self._lock:
                    if self._train_proc is not proc:
                        break
                time.sleep(0.03)
        except subprocess.TimeoutExpired:
            # Stage 1/2 update is still finalizing; let worker exit gracefully without killing it.
            pass
        except Exception:
            pass
        return self.training_status()

    def resume_training(self, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        with self._reserve_job_start():
            return self._resume_training(payload or {})

    def _resume_training(self, payload: dict[str, Any]) -> dict[str, Any]:
        raw_run_id = str(payload.get("run_id") or "").strip()
        raw_model_id = str(payload.get("model_id") or "").strip()
        if not raw_run_id and raw_model_id.startswith("run:"):
            raw_run_id = raw_model_id[4:]
        if not raw_run_id:
            with self._lock:
                raw_run_id = str(self._train_state.get("run_id") or "").strip()
        if not raw_run_id:
            raise ValueError("未找到可恢复的训练任务。")

        run_dir = (self._runs_dir / raw_run_id).resolve()
        if run_dir.parent != self._runs_dir.resolve() or not run_dir.is_dir():
            raise ValueError("要恢复的训练目录无效或已删除。")

        info = self._inspect_run_resume(run_dir)
        if info is None or not info["can_resume"]:
            raise ValueError("该训练任务已完成或缺少恢复所需的卡组/权重文件，无法恢复。")

        job_spec = dict(info["job"])
        meta = dict(info["meta"])
        resume_state = dict(info["resume_state"])
        mode = str(job_spec.get("mode") or meta.get("mode") or "online").strip().lower()

        env_info = self.environment_overview()
        if mode == "online" and not env_info["online_ready"]:
            raise ValueError(f"训练环境尚未就绪：{env_info['summary']}。请检查所选引擎和模型。")
        if mode == "offline" and not env_info["offline_ready"]:
            raise ValueError("缺少 PyTorch 或起始模型权重，请先准备环境。")

        extra_minutes = max(0, min(2880, int(payload.get("extra_minutes") or 0)))
        prior_elapsed_sec = float(info["elapsed_sec"])
        budget_minutes = max(2, min(2880, int(info["budget_minutes"] or 30) + extra_minutes))
        if prior_elapsed_sec >= budget_minutes * 60.0 - 60.0:
            budget_minutes = min(2880, max(budget_minutes + 15, int(math.ceil(prior_elapsed_sec / 60.0)) + 15))

        paths = resolve_hearthpilot_paths()
        stop_file = run_dir / "stop.flag"
        pause_file = run_dir / "pause.flag"
        stop_file.unlink(missing_ok=True)
        pause_file.unlink(missing_ok=True)

        job_spec.update({
            "exp_dir": str(Path(paths["exp_dir"]).resolve()),
            "run_dir": str(run_dir.resolve()),
            "dotnet_bin": str(paths.get("dotnet_bin") or job_spec.get("dotnet_bin") or ""),
            "worker_dll": str(Path(paths["worker_dll"]).resolve()),
            "budget_minutes": budget_minutes,
            "stop_file": str(stop_file.resolve()),
            "pause_file": str(pause_file.resolve()),
            "resume": True,
            "resume_state": resume_state,
        })
        job_file = run_dir / "job.json"
        job_file.write_text(json.dumps(job_spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        meta["status"] = "running"
        meta["budget_minutes"] = budget_minutes
        meta["updated_at"] = time.time()
        try:
            (run_dir / "run_meta.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass

        py_exe = _find_python_executable(self._project_root)
        env = dict(os.environ)
        _pkg_srcs = [str(p) for p in sorted((PROJECT_ROOT / "packages").glob("*/src")) if p.is_dir()]
        py_paths = [
            *_pkg_srcs,
            str(ARRIVER_ROOT / "src"),
            str(ARRIVER_ROOT),
            *[p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p],
        ]
        env["PYTHONPATH"] = os.pathsep.join(py_paths)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        proc = subprocess.Popen(
            [
                py_exe,
                "-u",
                "-m",
                "hpc_sim_pilot.training_worker",
                "--job-file",
                str(job_file),
            ],
            cwd=str(self._project_root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

        comp_r = int(info["completed_rounds"])
        total_r = int(info["total_rounds"])
        model_id = str(meta.get("model_id") or f"run:{raw_run_id}")
        display_name = str(meta.get("display_name") or raw_run_id)
        final_pt = run_dir / "final.pt"
        saved_ckpt = str(final_pt.resolve()) if final_pt.is_file() else ""
        pct = min(99, int(round((comp_r / max(1, total_r)) * 100)))

        with self._lock:
            existing_logs = (
                self._train_state["logs"]
                if self._train_state.get("run_id") == raw_run_id and len(self._train_state.get("logs") or ()) > 0
                else self._load_run_log_entries(run_dir)
            )
            self._train_proc = proc
            self._train_state = {
                **self._empty_train_state(),
                "status": "running",
                "run_id": raw_run_id,
                "model_id": model_id,
                "model_name": display_name,
                "mode": mode,
                "device": str(job_spec.get("device") or "auto"),
                "round": min(total_r, comp_r + 1),
                "total_rounds": total_r,
                "completed_rounds": comp_r,
                "percent": pct,
                "stage": 0,
                "stage_label": "读取对局记录" if mode == "offline" else "模拟对局",
                "games_done": 0,
                "games_target": int(job_spec.get("games_per_round") or 0),
                "total_games": int(info["total_games"]),
                "current_text": f"正在从第 {comp_r + 1} / {total_r} 轮恢复训练…",
                "budget_minutes": budget_minutes,
                "started_at": time.time(),
                "finished_at": None,
                "paused_at": None,
                "elapsed_sec": round(prior_elapsed_sec, 1),
                "prior_elapsed_sec": round(prior_elapsed_sec, 2),
                "pause_requested": False,
                "can_resume": False,
                "saved_checkpoint": saved_ckpt,
                "saved_checkpoint_display": self._display_path(final_pt) if saved_ckpt else "",
                "primary_deck_label": str(meta.get("primary_deck_label") or ""),
                "opponent_label": str(meta.get("opponent_label") or ""),
                "start_model_id": str(meta.get("start_model_id") or ""),
                "metrics_history": list(meta.get("metrics_history") or []),
                "logs": existing_logs,
            }
            self._append_train_log_locked(
                "恢复",
                f"已恢复训练任务「{display_name}」（从第 {comp_r + 1} / {total_r} 轮继续 · 已完成 {comp_r} 轮 · 预算 {budget_minutes} 分钟）",
                run_dir=run_dir,
            )

        self._emit_app_log("SYS", f"[模型训练] 已恢复训练任务：{display_name}（第 {comp_r + 1}/{total_r} 轮）")
        threading.Thread(
            target=self._watch_train_process,
            args=(proc, run_dir, model_id, display_name),
            name=f"hp-train-{raw_run_id}",
            daemon=True,
        ).start()
        return self.training_status()

    def stop_training(self) -> dict[str, Any]:
        with self._lock:
            proc = self._train_proc
            run_id = str(self._train_state.get("run_id") or "")
            if proc is None or self._train_state.get("status") != "running":
                return self.training_status()
            if run_id:
                stop_flag = self._runs_dir / run_id / "stop.flag"
                try:
                    stop_flag.parent.mkdir(parents=True, exist_ok=True)
                    stop_flag.write_text("stop\n", encoding="utf-8")
                except OSError:
                    pass
            self._train_state["pause_requested"] = False
            self._train_state["current_text"] = "正在停止训练并清理模拟进程…"

        try:
            proc.terminate()
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
        except Exception:
            pass
        return self.training_status()

    # ------------------------------------------------------------------ Paired Evaluation Lifecycle
    def evaluation_status(self) -> dict[str, Any]:
        with self._lock:
            snap = dict(self._eval_state)
            snap["batch"] = dict(self._eval_batch_info) if self._eval_batch_info else None
            return snap

    def start_evaluation(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._reserve_job_start():
            with self._lock:
                self._eval_queue.clear()
                self._eval_batch_info = None
            return self._start_evaluation(payload)

    def start_curve_batch(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._reserve_job_start():
            model_id = str(payload.get("model_id") or "").strip()
            if not model_id:
                raise ValueError("请选择要采样的训练记录。")
            curve = self.learning_curve(model_id)
            if not curve["can_benchmark"]:
                raise ValueError("缺少本机起始权重或训练卡组记录，无法自动采样基准评测。")
            rounds_by_no = {r["round"]: r for r in curve["rounds"]}
            req_rounds = payload.get("rounds")
            if isinstance(req_rounds, list) and req_rounds:
                target_rounds = []
                for raw_r in req_rounds:
                    try:
                        rno = int(raw_r)
                    except (TypeError, ValueError):
                        continue
                    row = rounds_by_no.get(rno)
                    if row and row.get("model_id") and rno not in target_rounds:
                        target_rounds.append(rno)
            else:
                target_rounds = list(curve.get("pending_sample_rounds") or [])
            if not target_rounds:
                raise ValueError("所有推荐采样节点均已完成 40 局基准评测。")

            queue_items = [
                {
                    "before_model_id": curve["baseline_id"],
                    "after_model_id": rounds_by_no[rno]["model_id"],
                    "scope": "run",
                    "games_per_model": CURVE_GAMES_PER_MODEL,
                    "_batch_round": rno,
                }
                for rno in target_rounds
            ]
            first_item = queue_items[0]
            with self._lock:
                self._eval_queue = deque(queue_items[1:])
                self._eval_batch_info = {
                    "run_model_id": model_id,
                    "total": len(queue_items),
                    "completed": 0,
                    "current_round": first_item["_batch_round"],
                    "rounds": list(target_rounds),
                }
            try:
                return self._start_evaluation(first_item)
            except Exception:
                with self._lock:
                    self._eval_queue.clear()
                    self._eval_batch_info = None
                raise

    def _start_evaluation(self, payload: dict[str, Any]) -> dict[str, Any]:
        env_info = self.environment_overview()
        if not env_info["online_ready"]:
            raise ValueError(f"评测环境尚未就绪：{env_info['summary']}。请先准备环境。")

        before_id = str(payload.get("before_model_id") or "").strip()
        after_id = str(payload.get("after_model_id") or "").strip()
        if not before_id or not after_id:
            raise ValueError("请选择训练前模型和训练后模型。")
        if before_id == after_id:
            raise ValueError("训练前与训练后模型不能相同，请选择两份不同的模型。")

        before_m = self._evaluation_model(before_id)
        after_m = self._evaluation_model(after_id)
        if before_m is None or after_m is None:
            raise ValueError("所选模型不存在或已被移除。")
        if before_m.get("is_official_ensemble") or after_m.get("is_official_ensemble"):
            raise ValueError(
                "离线双模型成对评测用于对比单权重 AutoStoneNet（.pt / .pt2）；官方冠军集成请直接用于实盘与只读推理。"
            )
        if Path(before_m["checkpoint_path"]).resolve() == Path(after_m["checkpoint_path"]).resolve():
            raise ValueError("请选择两份不同的模型进行评测。")

        games_per_model = max(4, min(1000, int(payload.get("games_per_model") or 40)))
        if games_per_model % 2 != 0:
            games_per_model += 1

        scope = str(payload.get("scope") or "pool").strip().lower()
        paths = resolve_hearthpilot_paths()
        decks_file = str(Path(paths["decks_file"]).resolve())
        primary_deck = ""
        primary_deck_label = "内置 52 套标准卡组抽样"
        opponent_label = "内置 52 套标准卡组抽样"
        scope_label = "从内置卡组池抽样"
        pending_eval_decks: Optional[dict[str, str]] = None

        if scope == "run":
            round_match = ROUND_MODEL_ID.fullmatch(after_m["id"])
            run_model_id = round_match.group(1) if round_match else after_m["id"]
            with self._lock:
                models_map = self._sync_discovered_models_locked()
                after_rec = models_map.get(run_model_id) or {}
                run_dir_str = str(after_rec.get("run_dir") or "").strip()
            if run_dir_str and Path(run_dir_str).is_dir():
                r_dir = Path(run_dir_str)
                meta_p = r_dir / "run_meta.json"
                if meta_p.is_file():
                    try:
                        rmeta = json.loads(meta_p.read_text(encoding="utf-8"))
                        primary_deck = str(rmeta.get("primary_deck") or "")
                        primary_deck_label = str(rmeta.get("primary_deck_label") or primary_deck or primary_deck_label)
                        opponent_label = str(rmeta.get("opponent_label") or opponent_label)
                    except Exception:
                        pass
                run_decks = r_dir / "decks.json"
                if run_decks.is_file():
                    decks_file = str(run_decks.resolve())
                scope_label = "沿用训练卡组与对手"
            else:
                scope = "pool"
        elif scope == "deck":
            std_decks_path = Path(paths["decks_file"])
            if not std_decks_path.is_file():
                raise ValueError("未找到内置标准卡组池文件 standard-decks-v3722.json。")
            builtin_map: dict[str, str] = json.loads(std_decks_path.read_text(encoding="utf-8"))
            req_code = str(payload.get("custom_deck_code") or "").strip()
            req_name = str(payload.get("custom_deck_name") or "").strip()
            req_deck = str(payload.get("primary_deck") or "").strip()

            if req_code:
                val = validate_decks(req_code, custom_name=req_name, allow_multiple=False)
                if not val["ok"] or not val["decks"]:
                    raise ValueError(val.get("error") or "评测自定义套牌码校验未通过。")
                p_deck = val["decks"][0]
                primary_deck = str(p_deck["name"]).strip() or "自定义评测卡组"
                primary_code = str(p_deck["code"]).strip()
                pending_eval_decks = {primary_deck: primary_code}
                for b_name, b_code in builtin_map.items():
                    key = f"{b_name} (内置池)" if b_name == primary_deck and b_code != primary_code else b_name
                    if key not in pending_eval_decks:
                        pending_eval_decks[key] = b_code
                primary_deck_label = primary_deck
                opponent_label = f"内置 {len(builtin_map)} 套标准卡组池"
                scope_label = f"定向单卡组评测（{primary_deck}）"
            else:
                if not req_deck:
                    raise ValueError("请选择要定向评测的卡组，或粘贴自定义套牌代码。")
                if req_deck not in builtin_map:
                    raise ValueError(f"当前引擎内置卡组池中不存在「{req_deck}」。")
                primary_deck = req_deck
                primary_deck_label = req_deck
                opponent_label = f"内置 {len(builtin_map)} 套标准卡组池"
                scope_label = f"定向单卡组评测（{req_deck}）"

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        eval_id = f"eval-{stamp}-{uuid.uuid4().hex[:6]}"
        eval_dir = self._evals_dir / eval_id
        eval_dir.mkdir(parents=True, exist_ok=True)
        if pending_eval_decks is not None:
            eval_decks_path = eval_dir / "decks.json"
            eval_decks_path.write_text(
                json.dumps(pending_eval_decks, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            decks_file = str(eval_decks_path.resolve())
        stop_file = eval_dir / "stop.flag"

        hw = env_info["hardware"]
        job_spec = {
            "job_type": "eval",
            "eval_id": eval_id,
            "eval_dir": str(eval_dir.resolve()),
            "exp_dir": str(Path(paths["exp_dir"]).resolve()),
            "dotnet_bin": str(paths.get("dotnet_bin") or ""),
            "worker_dll": str(Path(paths["worker_dll"]).resolve()),
            "device": hw["device"],
            "before_model_id": before_m["id"],
            "before_model_name": before_m["display_name"],
            "before_checkpoint": before_m["checkpoint_path"],
            "after_model_id": after_m["id"],
            "after_model_name": after_m["display_name"],
            "after_checkpoint": after_m["checkpoint_path"],
            "scope": scope,
            "scope_label": scope_label,
            "decks_file": decks_file,
            "suite_digest": sha256(Path(decks_file).read_bytes()).hexdigest() if Path(decks_file).is_file() else "",
            "primary_deck": primary_deck,
            "primary_deck_label": primary_deck_label,
            "opponent_label": opponent_label,
            "games_per_model": games_per_model,
            "first_seed": DEEP_EVAL_FIRST_SEED if games_per_model >= 250 else CURVE_FIRST_SEED,
            "rollout_k": 16,
            "stop_file": str(stop_file.resolve()),
        }
        job_file = eval_dir / "job.json"
        job_file.write_text(json.dumps(job_spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        py_exe = _find_python_executable(self._project_root)
        env = dict(os.environ)
        _pkg_srcs = [str(p) for p in sorted((PROJECT_ROOT / "packages").glob("*/src")) if p.is_dir()]
        py_paths = [
            *_pkg_srcs,
            str(ARRIVER_ROOT / "src"),
            str(ARRIVER_ROOT),
            *[p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p],
        ]
        env["PYTHONPATH"] = os.pathsep.join(py_paths)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        proc = subprocess.Popen(
            [
                py_exe,
                "-u",
                "-m",
                "hpc_sim_pilot.training_worker",
                "--job-file",
                str(job_file),
            ],
            cwd=str(self._project_root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

        with self._lock:
            self._eval_proc = proc
            batch_snap = dict(self._eval_batch_info) if self._eval_batch_info else None
            stage_prefix = (
                f"曲线采样 ({batch_snap['completed'] + 1}/{batch_snap['total']} · 第 {batch_snap['current_round']} 轮)："
                if batch_snap
                else ""
            )
            self._eval_state = {
                "status": "running",
                "eval_id": eval_id,
                "before_model_id": before_m["id"],
                "after_model_id": after_m["id"],
                "scope": scope,
                "games_per_model": games_per_model,
                "games_done": 0,
                "games_total": games_per_model * 2,
                "percent": 0,
                "stage_text": f"{stage_prefix}正在启动配对评测服务…",
                "started_at": time.time(),
                "finished_at": None,
                "error": "",
                "report": self._eval_state.get("report") if batch_snap else None,
                "batch": batch_snap,
            }

        self._emit_app_log(
            "SYS",
            f"[效果评测] 开始配对评测：{before_m['display_name']} vs {after_m['display_name']}（每模型 {games_per_model} 局）",
        )
        threading.Thread(
            target=self._watch_eval_process,
            args=(proc, eval_dir, after_m["id"]),
            name=f"hp-eval-{eval_id}",
            daemon=True,
        ).start()
        return self.evaluation_status()

    def _watch_eval_process(self, proc: subprocess.Popen, eval_dir: Path, after_model_id: str) -> None:
        assert proc.stdout is not None
        last_diagnostic = ""
        for line in bounded_lines(proc.stdout, WORKER_EVENT_MAX_CHARS):
            if not line:
                continue
            if line.startswith(EVENT_PREFIX):
                try:
                    evt = json.loads(line[len(EVENT_PREFIX):])
                except Exception:
                    continue
                self._handle_eval_event(evt, after_model_id)
            else:
                last_diagnostic = bounded_log_text(line)

        rc = proc.wait()
        next_payload: Optional[dict[str, Any]] = None
        with self._lock:
            if self._eval_proc is proc:
                self._eval_proc = None
            cur_status = self._eval_state.get("status")
            if cur_status == "running" and self._eval_queue and rc == 0:
                next_payload = self._eval_queue.popleft()
                if self._eval_batch_info is not None:
                    self._eval_batch_info["current_round"] = next_payload.get("_batch_round")
            elif cur_status == "running":
                self._eval_queue.clear()
                self._eval_batch_info = None
                err = last_diagnostic or f"评测进程退出异常 (code={rc})"
                self._eval_state["status"] = "failed"
                self._eval_state["finished_at"] = time.time()
                self._eval_state["error"] = err
                self._eval_state["stage_text"] = f"评测失败：{err[:80]}"
                self._eval_state["batch"] = None
            else:
                self._eval_queue.clear()
                self._eval_batch_info = None
                self._eval_state["batch"] = None

        if next_payload is not None:
            try:
                self._start_evaluation(next_payload)
            except Exception as exc:
                with self._lock:
                    self._eval_queue.clear()
                    self._eval_batch_info = None
                    self._eval_state["status"] = "failed"
                    self._eval_state["finished_at"] = time.time()
                    self._eval_state["error"] = str(exc)
                    self._eval_state["stage_text"] = f"批量采样失败：{str(exc)[:80]}"
                    self._eval_state["batch"] = None

    def _handle_eval_event(self, evt: dict[str, Any], after_model_id: str) -> None:
        etype = str(evt.get("type") or "")
        with self._lock:
            if etype == "eval_progress":
                done = int(evt.get("games_done") or 0)
                total = max(1, int(evt.get("games_total") or 1))
                self._eval_state["games_done"] = done
                self._eval_state["games_total"] = total
                self._eval_state["percent"] = min(99, int(round((done / total) * 100)))
                stage_text = str(evt.get("stage_text") or "")
                if self._eval_batch_info:
                    b = self._eval_batch_info
                    stage_text = f"曲线采样 ({b['completed'] + 1}/{b['total']} · 第 {b['current_round']} 轮)：{stage_text}"
                self._eval_state["stage_text"] = stage_text
                return

            if etype == "eval_stopped":
                self._eval_queue.clear()
                self._eval_batch_info = None
                self._eval_state["status"] = "stopped"
                self._eval_state["finished_at"] = time.time()
                self._eval_state["stage_text"] = "评测已停止"
                self._eval_state["batch"] = None
                return

            if etype == "eval_completed":
                report = evt.get("report")
                has_more_batch = bool(self._eval_queue)
                if self._eval_batch_info is not None:
                    self._eval_batch_info["completed"] = int(self._eval_batch_info.get("completed") or 0) + 1
                self._eval_state["report"] = report
                if has_more_batch:
                    b = self._eval_batch_info or {}
                    self._eval_state["status"] = "running"
                    self._eval_state["games_done"] = self._eval_state["games_total"]
                    self._eval_state["percent"] = 99
                    self._eval_state["stage_text"] = (
                        f"曲线采样 ({b.get('completed', 0)}/{b.get('total', 0)}) 已完成当前轮，正在进入下一采样点…"
                    )
                    self._eval_state["batch"] = dict(b) if b else None
                else:
                    self._eval_batch_info = None
                    self._eval_state["status"] = "completed"
                    self._eval_state["finished_at"] = time.time()
                    self._eval_state["games_done"] = self._eval_state["games_total"]
                    self._eval_state["percent"] = 100
                    self._eval_state["stage_text"] = "评测完成"
                    self._eval_state["batch"] = None

                # Persist report onto after_model in ModelRegistry and run_meta.json
                # (Never downgrade a higher-sample deep evaluation report on the same baseline & scope!)
                if isinstance(report, dict):
                    models_map = self._sync_discovered_models_locked()
                    rec = models_map.get(after_model_id)
                    if rec is not None:
                        prev_rep = rec.get("eval_report")
                        should_replace = True
                        if (
                            isinstance(prev_rep, dict)
                            and prev_rep.get("before_model_id") == report.get("before_model_id")
                            and prev_rep.get("scope") == report.get("scope")
                            and int(prev_rep.get("valid_games") or 0) > int(report.get("valid_games") or 0)
                        ):
                            should_replace = False
                        if should_replace:
                            rec["eval_report"] = report
                            self._write_index_raw(models_map)
                            run_dir_str = str(rec.get("run_dir") or "").strip()
                            if run_dir_str:
                                meta_p = Path(run_dir_str) / "run_meta.json"
                                if meta_p.is_file():
                                    try:
                                        rmeta = json.loads(meta_p.read_text(encoding="utf-8"))
                                        rmeta["eval_report"] = report
                                        meta_p.write_text(
                                            json.dumps(rmeta, ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8",
                                        )
                                    except Exception:
                                        pass
                    pending_bind = self._pending_auto_bind_eval
                    if pending_bind and pending_bind.get("after_model_id") == after_model_id:
                        self._pending_auto_bind_eval = None
                        raw_after = report.get("after_winrate")
                        if raw_after is None:
                            raw_after = report.get("after_win_rate")
                        raw_before = report.get("before_winrate")
                        if raw_before is None:
                            raw_before = report.get("before_win_rate")
                        after_wr = float(raw_after or 0.0)
                        before_wr = float(raw_before or 0.0)
                        delta_pp = float(report.get("delta_pp") if report.get("delta_pp") is not None else (after_wr - before_wr))
                        valid_games = int(report.get("valid_games") or 0)
                        threshold_wr = float(pending_bind.get("threshold_wr") if pending_bind.get("threshold_wr") is not None else 52.0)
                        b_code = str(pending_bind.get("deck_code") or "")
                        b_name = str(pending_bind.get("deck_name") or "")
                        b_run_dir = Path(str(pending_bind.get("run_dir") or "")) if pending_bind.get("run_dir") else None
                        passed_bind = valid_games > 0 and (
                            (after_wr >= threshold_wr and delta_pp >= 0.0)
                            if threshold_wr > 0.0
                            else True
                        )
                        if passed_bind:
                            try:
                                bound_rec = self._bind_model_to_deck_locked(
                                    after_model_id, b_code, deck_name=b_name, auto_switch=True
                                )
                                summary_txt = (
                                    f"定向配对胜率 {after_wr:.1f}%（底座 {before_wr:.1f}%，{delta_pp:+.1f} pp · 达标 ✓），已自动绑定至「{bound_rec.get('bound_deck_name')}」，实盘开局生效。"
                                )
                                self._train_state["post_bind_phase"] = "bound"
                                self._train_state["post_bind_summary"] = summary_txt
                                self._append_train_log_locked("绑定", summary_txt, run_dir=b_run_dir)
                                self._emit_app_log("SYS", f"[模型绑定] {summary_txt}")
                            except Exception as exc:
                                self._train_state["post_bind_phase"] = "skipped"
                                self._train_state["post_bind_summary"] = f"评测达标但自动绑定失败：{exc}"
                        else:
                            summary_txt = (
                                f"定向配对胜率 {after_wr:.1f}%（底座 {before_wr:.1f}%，{delta_pp:+.1f} pp · 未达自动绑定阈值 {threshold_wr:.0f}%），权重已保存在模型管理，可手动绑定或继续加练。"
                            )
                            self._train_state["post_bind_phase"] = "not_met"
                            self._train_state["post_bind_summary"] = summary_txt
                            self._append_train_log_locked("评测", summary_txt, run_dir=b_run_dir)
                return

            if etype == "failed":
                err = str(evt.get("error") or "评测失败")
                self._eval_queue.clear()
                self._eval_batch_info = None
                self._eval_state["status"] = "failed"
                self._eval_state["finished_at"] = time.time()
                self._eval_state["error"] = err
                self._eval_state["stage_text"] = f"评测失败：{err[:80]}"
                self._eval_state["batch"] = None

    def stop_evaluation(self) -> dict[str, Any]:
        with self._lock:
            self._eval_queue.clear()
            self._eval_batch_info = None
            self._eval_state["batch"] = None
            proc = self._eval_proc
            eval_id = str(self._eval_state.get("eval_id") or "")
            if proc is None or self._eval_state.get("status") != "running":
                return self.evaluation_status()
            if eval_id:
                stop_flag = self._evals_dir / eval_id / "stop.flag"
                try:
                    stop_flag.write_text("stop\n", encoding="utf-8")
                except OSError:
                    pass
            self._eval_state["stage_text"] = "正在停止配对评测…"

        try:
            proc.terminate()
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
        except Exception:
            pass
        return self.evaluation_status()

    def shutdown(self) -> None:
        """Terminate any active training or evaluation child processes cleanly on server shutdown."""
        try:
            self.stop_training()
        except Exception:
            pass
        try:
            self.stop_evaluation()
        except Exception:
            pass

    # ------------------------------------------------------------------ Job History
    @staticmethod
    def _read_job_list_metadata(job_dir: Path) -> dict[str, Any]:
        try:
            data = json.loads((job_dir / JOB_LIST_METADATA).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def update_job_list_record(
        self,
        kind: Literal["training", "evaluation"],
        job_id: str,
        *,
        name: str | None = None,
    ) -> None:
        clean_id = job_id.strip()
        title = name.strip() if name is not None else None
        if title is not None and (not title or len(title) > 64):
            raise ValueError("任务名称须为 1 到 64 个字符。")
        if not clean_id or clean_id in (".", "..") or "/" in clean_id or "\\" in clean_id:
            raise ValueError("任务 ID 无效。")

        if not self._job_start_lock.acquire(blocking=False):
            raise RuntimeError("有任务正在启动，请稍候再操作。")
        try:
            with self._lock:
                is_training = kind == "training"
                root = (self._runs_dir if is_training else self._evals_dir).resolve()
                job_dir = root / clean_id
                if job_dir.resolve() != job_dir or job_dir.parent != root or not job_dir.is_dir():
                    raise ValueError("未找到指定任务。")
                required_files = ("run_meta.json",) if is_training else ("job.json", "eval_report.json")
                if not any((job_dir / filename).is_file() for filename in required_files):
                    raise ValueError("未找到指定任务。")
                proc = self._train_proc if is_training else self._eval_proc
                live = self._train_state if is_training else self._eval_state
                live_id = live.get("run_id" if is_training else "eval_id")
                if live_id and job_dir == root / str(live_id) and (proc is not None or live.get("status") == "running"):
                    raise RuntimeError("任务正在运行，请等它结束后再操作。")

                metadata = self._read_job_list_metadata(job_dir)
                if metadata.get("deleted"):
                    if title is None:
                        return
                    raise ValueError("该任务记录已删除。")
                if title is None:
                    metadata["deleted"] = True
                else:
                    metadata["display_name"] = title
                _atomic_write_json(job_dir / JOB_LIST_METADATA, metadata)
        finally:
            self._job_start_lock.release()

    # ------------------------------------------------------------------ Training Jobs List & Logs
    def list_training_jobs(self) -> list[dict[str, Any]]:
        status_labels = {
            "running": "训练中",
            "paused": "已暂停",
            "completed": "已完成",
            "stopped": "已停止",
            "failed": "失败",
        }
        with self._lock:
            active_state = dict(self._train_state)
            active_proc_running = self._train_proc is not None and self._train_proc.poll() is None

        paths = resolve_hearthpilot_paths()
        active_ckpt = (
            Path(paths["checkpoint"]).resolve()
            if paths.get("checkpoint") and Path(paths["checkpoint"]).exists()
            else None
        )

        jobs: list[dict[str, Any]] = []
        seen_run_ids: set[str] = set()
        if self._runs_dir.is_dir():
            for run_dir in self._runs_dir.iterdir():
                if not run_dir.is_dir():
                    continue
                meta_path = run_dir / "run_meta.json"
                if not meta_path.is_file():
                    continue
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(meta, dict):
                    continue

                run_id = str(meta.get("run_id") or run_dir.name).strip() or run_dir.name
                seen_run_ids.add(run_id)
                job_spec: dict[str, Any] = {}
                job_path = run_dir / "job.json"
                if job_path.is_file():
                    try:
                        raw_job = json.loads(job_path.read_text(encoding="utf-8"))
                        if isinstance(raw_job, dict):
                            job_spec = raw_job
                    except Exception:
                        job_spec = {}

                resume_info = self._inspect_run_resume(run_dir)
                is_live_run = bool(active_state.get("run_id") == run_id)
                is_live_running = is_live_run and (
                    active_proc_running or active_state.get("status") == "running"
                )
                list_metadata = self._read_job_list_metadata(run_dir)
                if list_metadata.get("deleted") and not is_live_running:
                    continue

                mode = str(job_spec.get("mode") or meta.get("mode") or "online").strip().lower()
                device = str(
                    (active_state.get("device") if is_live_run else None)
                    or job_spec.get("device")
                    or meta.get("device")
                    or "auto"
                ).strip().lower()
                planned_rounds = max(
                    1,
                    int(
                        (active_state.get("total_rounds") if is_live_run and active_state.get("total_rounds") else 0)
                        or (resume_info["total_rounds"] if resume_info else 0)
                        or job_spec.get("rounds")
                        or meta.get("rounds")
                        or meta.get("completed_rounds")
                        or 1
                    ),
                )
                completed_rounds = max(
                    0,
                    int(
                        active_state.get("completed_rounds")
                        if is_live_run
                        else (
                            resume_info["completed_rounds"]
                            if resume_info
                            else (meta.get("completed_rounds") or 0)
                        )
                    ),
                )
                games_per_round = int(job_spec.get("games_per_round") or meta.get("games_per_round") or 0)
                total_games = int(
                    active_state.get("total_games")
                    if is_live_run
                    else (
                        resume_info["total_games"]
                        if resume_info
                        else (meta.get("total_games") or 0)
                    )
                )
                budget_minutes = int(
                    (active_state.get("budget_minutes") if is_live_run and active_state.get("budget_minutes") else 0)
                    or (resume_info["budget_minutes"] if resume_info else 0)
                    or job_spec.get("budget_minutes")
                    or meta.get("budget_minutes")
                    or 30
                )
                elapsed_sec = float(
                    active_state.get("elapsed_sec")
                    if is_live_run
                    else (
                        resume_info["elapsed_sec"]
                        if resume_info
                        else (meta.get("elapsed_sec") or 0.0)
                    )
                )

                raw_status = str(
                    (active_state.get("status") if is_live_run else "")
                    or (resume_info["status"] if resume_info else "")
                    or meta.get("status")
                    or ""
                ).strip().lower()
                final_pt = run_dir / "final.pt"
                has_model = final_pt.is_file()
                if is_live_running:
                    status = "running"
                elif raw_status == "running":
                    status = "completed" if (has_model and completed_rounds >= planned_rounds) else "stopped"
                elif raw_status in status_labels:
                    status = raw_status
                elif has_model and completed_rounds >= planned_rounds:
                    status = "completed"
                elif has_model:
                    status = "stopped"
                else:
                    status = "failed"

                if is_live_running:
                    percent = int(active_state.get("percent") or 0)
                elif status == "completed":
                    percent = 100
                else:
                    percent = min(99, int(round((completed_rounds / max(1, planned_rounds)) * 100)))

                history = meta.get("metrics_history") if isinstance(meta.get("metrics_history"), list) else []
                latest_metrics = history[-1] if history and isinstance(history[-1], dict) else None
                eval_rep = meta.get("eval_report") if isinstance(meta.get("eval_report"), dict) else None
                eval_summary = None
                if eval_rep:
                    eval_summary = {
                        "eval_id": str(eval_rep.get("eval_id") or ""),
                        "before_winrate": eval_rep.get("before_winrate"),
                        "after_winrate": eval_rep.get("after_winrate"),
                        "delta_pp": eval_rep.get("delta_pp"),
                        "verdict": str(eval_rep.get("verdict") or "inconclusive"),
                        "verdict_label": str(eval_rep.get("verdict_label") or ""),
                        "valid_games": int(eval_rep.get("valid_games") or 0),
                    }

                model_id = str(meta.get("model_id") or f"run:{run_id}")
                is_active_inference = bool(
                    has_model and active_ckpt is not None and final_pt.resolve() == active_ckpt
                )
                created_at = float(meta.get("created_at") or meta_path.stat().st_mtime)
                updated_at = float(
                    (resume_info["updated_at"] if resume_info and resume_info.get("updated_at") else 0.0)
                    or meta.get("updated_at")
                    or meta_path.stat().st_mtime
                )
                can_resume = bool(not is_live_running and resume_info and resume_info.get("can_resume"))
                pause_requested = bool(is_live_running and active_state.get("pause_requested"))

                jobs.append({
                    "run_id": run_id,
                    "model_id": model_id,
                    "display_name": str(
                        list_metadata.get("display_name")
                        or (active_state.get("model_name") if is_live_run and active_state.get("model_name") else None)
                        or meta.get("display_name")
                        or run_id
                    ),
                    "source": str(meta.get("source") or "trained"),
                    "status": status,
                    "status_label": "等待本轮结束暂停" if pause_requested else status_labels.get(status, status),
                    "pause_requested": pause_requested,
                    "is_live_run": is_live_run,
                    "mode": mode,
                    "mode_label": "离线轨迹训练" if mode == "offline" else "在线自博弈",
                    "device": device,
                    "created_at": created_at,
                    "updated_at": updated_at,
                    "elapsed_sec": round(max(0.0, elapsed_sec), 1),
                    "budget_minutes": budget_minutes,
                    "round": int(active_state.get("round") or completed_rounds) if is_live_run else completed_rounds,
                    "completed_rounds": completed_rounds,
                    "total_rounds": planned_rounds,
                    "games_per_round": games_per_round,
                    "total_games": total_games,
                    "percent": percent,
                    "stage_label": str(active_state.get("stage_label") or "") if is_live_running else "",
                    "current_text": str(active_state.get("current_text") or "") if is_live_running else "",
                    "start_model_id": str(meta.get("start_model_id") or ""),
                    "start_model_name": str(meta.get("start_model_name") or ""),
                    "deck_source": str(meta.get("deck_source") or ("custom" if meta.get("custom_deck_code") else "builtin")),
                    "builtin_target": str(meta.get("builtin_target") or ""),
                    "primary_deck": str(meta.get("primary_deck") or job_spec.get("primary_deck") or ""),
                    "primary_deck_label": str(meta.get("primary_deck_label") or "全池抽样"),
                    "custom_deck_code": str(meta.get("custom_deck_code") or ""),
                    "opponent_mode": str(meta.get("opponent_mode") or "auto"),
                    "opponent_builtin_names": list(meta.get("opponent_builtin_names") or []),
                    "opponent_paste_codes": str(meta.get("opponent_paste_codes") or ""),
                    "opponent_label": str(meta.get("opponent_label") or "自动从内置 52 套卡组池匹配"),
                    "rollout_dir": str(job_spec.get("rollout_dir") or ""),
                    "lr": float(job_spec.get("lr") or 3e-5),
                    "rollout_k": int(job_spec.get("rollout_k") or 16),
                    "update_epochs": int(job_spec.get("update_epochs") or 2),
                    "latest_metrics": latest_metrics,
                    "can_resume": can_resume,
                    "has_model": has_model,
                    "has_logs": (run_dir / "train.log").is_file(),
                    "is_active_inference": is_active_inference,
                    "eval_summary": eval_summary,
                    "error": str(
                        (active_state.get("error") if is_live_run else "")
                        or meta.get("error")
                        or ""
                    ),
                })

        status_rank = {"running": 0, "paused": 1, "stopped": 2, "completed": 3, "failed": 4}
        jobs.sort(key=lambda j: (status_rank.get(j["status"], 9), -float(j["updated_at"]), -float(j["created_at"])))
        return jobs

    def get_training_job_logs(self, run_id: str, limit: int = 300) -> dict[str, Any]:
        clean_id = str(run_id or "").strip()
        if not clean_id:
            raise ValueError("缺少训练任务 ID。")
        run_dir = (self._runs_dir / clean_id).resolve()
        if run_dir.parent != self._runs_dir.resolve() or not run_dir.is_dir():
            raise ValueError("找不到指定的训练任务目录。")
        entries = list(self._load_run_log_entries(run_dir, limit=max(1, min(1000, int(limit or 300)))))
        return {
            "ok": True,
            "run_id": clean_id,
            "lines": entries,
        }

    def list_evaluation_jobs(self) -> list[dict[str, Any]]:
        status_labels = {
            "running": "评测中",
            "completed": "已完成",
            "stopped": "已停止",
            "failed": "失败",
        }
        with self._lock:
            active_eval = dict(self._eval_state)
            active_proc_running = self._eval_proc is not None and self._eval_proc.poll() is None

        jobs: list[dict[str, Any]] = []
        if self._evals_dir.is_dir():
            for eval_dir in self._evals_dir.iterdir():
                if not eval_dir.is_dir():
                    continue
                job_path = eval_dir / "job.json"
                report_path = eval_dir / "eval_report.json"
                if not job_path.is_file() and not report_path.is_file():
                    continue

                job_spec: dict[str, Any] = {}
                if job_path.is_file():
                    try:
                        raw_job = json.loads(job_path.read_text(encoding="utf-8"))
                        if isinstance(raw_job, dict):
                            job_spec = raw_job
                    except Exception:
                        job_spec = {}

                report: Optional[dict[str, Any]] = None
                if report_path.is_file():
                    try:
                        raw_rep = json.loads(report_path.read_text(encoding="utf-8"))
                        if isinstance(raw_rep, dict):
                            report = raw_rep
                    except Exception:
                        report = None

                eval_id = str(
                    (report or {}).get("eval_id")
                    or job_spec.get("eval_id")
                    or eval_dir.name
                ).strip() or eval_dir.name
                is_live_eval = bool(active_eval.get("eval_id") == eval_id)
                is_live_running = is_live_eval and (
                    active_proc_running or active_eval.get("status") == "running"
                )
                list_metadata = self._read_job_list_metadata(eval_dir)
                if list_metadata.get("deleted") and not is_live_running:
                    continue

                games_per_model = int(
                    (report or {}).get("games_per_model")
                    or job_spec.get("games_per_model")
                    or (active_eval.get("games_per_model") if is_live_eval else 0)
                    or 40
                )
                games_total = games_per_model * 2
                has_report = isinstance(report, dict)
                if is_live_running:
                    status = "running"
                    games_done = int(active_eval.get("games_done") or 0)
                    games_total = int(active_eval.get("games_total") or games_total)
                    percent = int(active_eval.get("percent") or 0)
                    stage_text = str(active_eval.get("stage_text") or "正在评测…")
                    err_text = ""
                elif has_report:
                    status = "completed"
                    games_done = games_total
                    percent = 100
                    stage_text = ""
                    err_text = ""
                elif is_live_eval and active_eval.get("status") in ("stopped", "failed"):
                    status = str(active_eval.get("status"))
                    games_done = int(active_eval.get("games_done") or 0)
                    percent = int(active_eval.get("percent") or 0)
                    stage_text = ""
                    err_text = str(active_eval.get("error") or "")
                elif (eval_dir / "stop.flag").is_file():
                    status = "stopped"
                    games_done = 0
                    percent = 0
                    stage_text = ""
                    err_text = ""
                else:
                    status = "failed"
                    games_done = 0
                    percent = 0
                    stage_text = ""
                    err_text = "未生成完整评测报告"

                created_at = float(
                    (report or {}).get("created_at")
                    or (active_eval.get("started_at") if is_live_eval and active_eval.get("started_at") else 0.0)
                    or (report_path.stat().st_mtime if report_path.is_file() else job_path.stat().st_mtime)
                )

                jobs.append({
                    "eval_id": eval_id,
                    "display_name": str(list_metadata.get("display_name") or ""),
                    "status": status,
                    "status_label": status_labels.get(status, status),
                    "is_live_eval": is_live_eval,
                    "created_at": created_at,
                    "before_model_id": str((report or {}).get("before_model_id") or job_spec.get("before_model_id") or ""),
                    "before_model_name": str((report or {}).get("before_model_name") or job_spec.get("before_model_name") or ""),
                    "after_model_id": str((report or {}).get("after_model_id") or job_spec.get("after_model_id") or ""),
                    "after_model_name": str((report or {}).get("after_model_name") or job_spec.get("after_model_name") or ""),
                    "scope": str((report or {}).get("scope") or job_spec.get("scope") or "pool"),
                    "scope_label": str((report or {}).get("scope_label") or job_spec.get("scope_label") or "从内置卡组池抽样"),
                    "primary_deck_label": str((report or {}).get("primary_deck_label") or job_spec.get("primary_deck_label") or "内置卡组池抽样"),
                    "opponent_label": str((report or {}).get("opponent_label") or job_spec.get("opponent_label") or "内置卡组池抽样"),
                    "games_per_model": games_per_model,
                    "games_done": games_done,
                    "games_total": games_total,
                    "percent": percent,
                    "stage_text": stage_text,
                    "device": str((report or {}).get("device") or job_spec.get("device") or "auto"),
                    "first_seed": int((report or {}).get("first_seed") or job_spec.get("first_seed") or 0),
                    "rollout_k": int(job_spec.get("rollout_k") or 16),
                    "elapsed_sec": float((report or {}).get("elapsed_sec") or 0.0),
                    "has_report": has_report,
                    "valid_games": int((report or {}).get("valid_games") or 0),
                    "before_wins": int((report or {}).get("before_wins") or 0),
                    "after_wins": int((report or {}).get("after_wins") or 0),
                    "before_winrate": (report or {}).get("before_winrate"),
                    "after_winrate": (report or {}).get("after_winrate"),
                    "delta_pp": (report or {}).get("delta_pp"),
                    "verdict": str((report or {}).get("verdict") or ""),
                    "verdict_label": str((report or {}).get("verdict_label") or ""),
                    "mcnemar_p": (report or {}).get("mcnemar_p"),
                    "flipped_l_to_w": int((report or {}).get("flipped_l_to_w") or 0),
                    "flipped_w_to_l": int((report or {}).get("flipped_w_to_l") or 0),
                    "first_player": (report or {}).get("first_player"),
                    "second_player": (report or {}).get("second_player"),
                    "avg_decision_ms": (report or {}).get("avg_decision_ms"),
                    "error": err_text,
                })

        status_rank = {"running": 0, "completed": 1, "stopped": 2, "failed": 3}
        jobs.sort(key=lambda j: (status_rank.get(j["status"], 9), -float(j["created_at"])))
        return jobs

    def get_evaluation_report(self, eval_id: str) -> dict[str, Any]:
        clean_id = str(eval_id or "").strip()
        if not clean_id:
            raise ValueError("缺少评测任务 ID。")
        eval_dir = (self._evals_dir / clean_id).resolve()
        if eval_dir.parent != self._evals_dir.resolve() or not eval_dir.is_dir():
            raise ValueError("找不到指定的评测任务目录。")
        report_path = eval_dir / "eval_report.json"
        if not report_path.is_file():
            raise ValueError("该评测任务尚未生成完整评测报告。")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if not isinstance(report, dict):
            raise ValueError("评测报告文件格式无效。")
        return {"ok": True, "eval_id": clean_id, "report": report}

    # ------------------------------------------------------------------ Unified Overview Snapshot
    def full_overview(self) -> dict[str, Any]:
        env_info = self.environment_overview()
        models = self.list_models()
        active_model = next((m for m in models if m["is_active_inference"]), None)
        return {
            "ok": True,
            "environment": env_info,
            "builtin_decks": list_builtin_decks(),
            "models": models,
            "jobs": self.list_training_jobs(),
            "eval_jobs": self.list_evaluation_jobs(),
            "active_inference_model": active_model,
            "official_bundle": self.official_bundle_status(),
            "training": self.training_status(),
            "evaluation": self.evaluation_status(),
            "default_plan": self.recommend_plan(budget_minutes=30, mode="online"),
        }


_SERVICE_SINGLETON: Optional[HearthPilotTrainingService] = None
_SERVICE_LOCK = threading.Lock()


def get_training_service(
    *,
    project_root: Optional[Path] = None,
    log_sink: Optional[Callable[[str, str], None]] = None,
) -> HearthPilotTrainingService:
    global _SERVICE_SINGLETON
    with _SERVICE_LOCK:
        if _SERVICE_SINGLETON is None:
            _SERVICE_SINGLETON = HearthPilotTrainingService(
                project_root=project_root,
                log_sink=log_sink,
            )
        elif log_sink is not None and _SERVICE_SINGLETON._log_sink is None:
            _SERVICE_SINGLETON._log_sink = log_sink
        return _SERVICE_SINGLETON


__all__ = [
    "ALLOWED_EVAL_SIZES",
    "ALLOWED_GAMES_PER_ROUND",
    "HearthPilotTrainingService",
    "OFFICIAL_RECOMMENDED_FILENAME",
    "decode_deckstring",
    "get_training_service",
    "list_builtin_decks",
    "preview_builtin_or_custom_deck",
    "validate_decks",
]
