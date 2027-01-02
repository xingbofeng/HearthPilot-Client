"""MPS-safe advisor bridge wrapper for upstream HearthPilot (`autostone_advisor_bridge.py`).

Why this wrapper exists
-----------------------
Upstream `HearthPilot/exp/v62/gpu_server.py` transfers unpinned numpy-backed CPU tensors
to the device with `non_blocking=True`. On CUDA this is safe because CUDA explicitly calls
`t.pin_memory()` first; on Apple Silicon MPS (`torch 2.11`), however, overwriting the host
batch dict immediately drops the CPU tensor references while the asynchronous MPS blit copy
is still reading host memory, causing a deterministic use-after-free (`index <garbage> out
of bounds`).

Wrapping `torch.Tensor.to` ONLY when transferring to `mps` with `non_blocking=True`
eliminates the use-after-free cleanly while keeping `vendor/HearthPilot/` 100% untouched
and leaving CUDA / CPU code paths completely unchanged.
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


_READER_TABLE_MEM_CACHE: dict[str, Any] = {}


def _resolve_card_cache_dir() -> Path:
    work_root = os.environ.get("HEARTHPILOT_WORK_ROOT", "").strip()
    if work_root:
        cand = Path(work_root).expanduser() / ".hpc_card_cache"
        try:
            cand.mkdir(parents=True, exist_ok=True)
            return cand
        except OSError:
            pass
    fallback = Path(tempfile.gettempdir()) / "hpc_card_cache"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _compute_reader_cache_key(model: Any, cat: Any, dtype_str: str) -> str:
    h = hashlib.sha256()
    h.update(b"v622_reader_v1:")
    h.update(dtype_str.encode("utf-8"))
    h.update(f":cat={cat.size}:".encode("utf-8"))
    # Include catalog card BPE token rows so any tokenizer/card update invalidates automatically.
    rows = getattr(cat, "rows", None)
    if isinstance(rows, (list, tuple)):
        for row in rows:
            if isinstance(row, (list, tuple)):
                h.update(b"|")
                h.update(",".join(str(x) for x in row).encode("ascii"))
    else:
        h.update(str(getattr(cat, "size", 0)).encode("ascii"))
    import torch

    for name, tensor in sorted(model.reader.state_dict().items()):
        t_cpu = tensor.detach().cpu().contiguous()
        h.update(name.encode("utf-8"))
        h.update(str(tuple(t_cpu.shape)).encode("ascii"))
        h.update(str(t_cpu.dtype).encode("ascii"))
        h.update(t_cpu.reshape(-1).view(torch.uint8).numpy().tobytes())
    return h.hexdigest()


def install_fast_card_cache_patch() -> bool:
    """Accelerate upstream `V622Model.build_card_cache` during inference without editing vendor/.

    All 5 V622 checkpoints in the frozen S8 champion ensemble share bit-identical `reader`
    weights. Sharing the encoded `(cat.size+1, n_card_tokens, d_model)` reader table in memory,
    persisting it to disk keyed by SHA-256 of reader weights + catalog tokens + dtype
    (BF16/FP32 safe), and length-sorting cold CPU batches avoids 5x redundant full-catalog
    encoding on every launch (cutting warm startups to seconds on both CPU and CUDA).
    """
    if os.environ.get("HPC_DISABLE_CARD_CACHE", "").strip().lower() in ("1", "true", "yes"):
        return False
    try:
        import torch
        from v62 import model_v2  # type: ignore[import-not-found]
    except Exception:
        return False

    cls = getattr(model_v2, "V622Model", None)
    if cls is None:
        return False
    orig_build = getattr(cls, "build_card_cache", None)
    if orig_build is None or getattr(orig_build, "_hpc_fast_cache_patched", False):
        return bool(orig_build is not None)

    @torch.no_grad()
    def _fast_build_card_cache(self, tokenizer, batch_size=256, allow_train=False):
        if allow_train:
            return orig_build(self, tokenizer, batch_size=batch_size, allow_train=allow_train)
        assert not self.training
        cat = model_v2.catalog(tokenizer)
        if self.card_id_delta is not None:
            assert self.card_id_delta.num_embeddings >= cat.size + 1, (
                "Card ID vocabulary is smaller than the catalog"
            )
        w = self.tok_emb.weight
        expected_shape = (cat.size + 1, *self.reader.card_queries.shape)
        cache_key = _compute_reader_cache_key(self, cat, str(w.dtype))

        table = None
        mem_hit = _READER_TABLE_MEM_CACHE.get(cache_key)
        if mem_hit is not None and tuple(mem_hit.shape) == expected_shape:
            table = mem_hit.to(device=w.device, dtype=w.dtype)

        cache_file: Path | None = None
        if table is None:
            try:
                cache_file = _resolve_card_cache_dir() / f"v62_reader_{cache_key[:24]}.pt"
                if cache_file.is_file():
                    loaded = torch.load(cache_file, map_location="cpu", weights_only=True)
                    if isinstance(loaded, torch.Tensor) and tuple(loaded.shape) == expected_shape:
                        _READER_TABLE_MEM_CACHE[cache_key] = loaded
                        table = loaded.to(device=w.device, dtype=w.dtype)
            except Exception:
                table = None

        if table is None:
            t0 = time.perf_counter()
            prev_threads = torch.get_num_threads()
            changed_threads = False
            if w.device.type == "cpu":
                target_threads = max(resolve_cpu_num_threads(), min(max(2, os.cpu_count() or 4), 8))
                if prev_threads < target_threads:
                    torch.set_num_threads(target_threads)
                    changed_threads = True
            try:
                table = w.new_zeros(*expected_shape)
                rows = getattr(cat, "rows", None)
                if isinstance(rows, (list, tuple)) and len(rows) > cat.size:
                    order = sorted(range(1, cat.size + 1), key=lambda idx: len(rows[idx]))
                    eff_bs = min(batch_size, 128) if w.device.type == "cpu" else batch_size
                    for i in range(0, len(order), eff_bs):
                        chunk = order[i : i + eff_bs]
                        ids, mask = cat.bpe(chunk)
                        out = self.encode_card_bpe(ids.to(w.device), mask.to(w.device))
                        table[torch.tensor(chunk, dtype=torch.long, device=w.device)] = out.to(table.dtype)
                else:
                    for i in range(1, len(table), batch_size):
                        ids, mask = cat.bpe(range(i, min(i + batch_size, len(table))))
                        out = self.encode_card_bpe(ids.to(w.device), mask.to(w.device))
                        table[i : i + batch_size] = out.to(table.dtype)
            finally:
                if changed_threads:
                    torch.set_num_threads(prev_threads)

            cpu_table = table.detach().cpu().contiguous()
            _READER_TABLE_MEM_CACHE[cache_key] = cpu_table
            if cache_file is not None:
                try:
                    tmp_file = cache_file.with_suffix(f".{os.getpid()}.tmp")
                    torch.save(cpu_table, tmp_file)
                    os.replace(tmp_file, cache_file)
                except Exception:
                    pass
            elapsed = time.perf_counter() - t0
            print(
                f"[HPC] Built shared V622 card reader cache ({cat.size} cards, {w.device.type}) in {elapsed:.2f}s",
                file=sys.stderr,
                flush=True,
            )

        self.invalidate_card_cache()
        self._card_cache = table
        self._summary = table.mean(1)
        self._card_cache_sig = (id(tokenizer), cat.size, w.device, w.dtype)
        self._freeze_reader_cache = False
        scale = self.card_scale.to(self._summary.dtype)
        eff_summary = self._summary
        if self.card_id_delta is not None:
            eff_summary = eff_summary + self.card_id_delta.weight[: len(eff_summary)].to(self._summary.dtype)
            eff_summary[0].zero_()
        self._card_scaled = eff_summary * scale
        self._src_scaled = self.src_card_proj(eff_summary) * scale
        self._tgt_scaled = self.tgt_card_proj(eff_summary) * scale
        self._src_scaled[0].zero_()
        self._tgt_scaled[0].zero_()
        self._ptr_cache = {}
        for kind in self.kinds:
            codes = getattr(self, kind + "_codes")
            for prefix in ("", "src_", "tgt_"):
                proj = getattr(self, prefix + kind + "_proj")
                tbl = proj(codes).to(self._summary.dtype).clone()
                tbl[0].zero_()
                self._ptr_cache[kind, prefix] = tbl

    _fast_build_card_cache._hpc_fast_cache_patched = True  # type: ignore[attr-defined]
    cls.build_card_cache = _fast_build_card_cache
    return True


def resolve_cpu_num_threads() -> int:
    """Choose a balanced PyTorch CPU thread count for single-process desktop inference.

    Upstream `autostone_advisor_bridge.py` hard-codes `torch.set_num_threads(1)` on CPU
    (designed for multi-worker self-play), which forces the 8-checkpoint official ensemble's
    5x `build_card_cache()` and inference onto a single core (~5+ minutes cold startup on
    Windows CPU-only / AMD GPU hosts). Using up to half the logical cores (capped at 8)
    avoids OpenMP oversubscription while cutting cold load time dramatically.
    """
    raw = str(os.environ.get("HPC_PILOT_CPU_THREADS") or "").strip()
    if raw:
        try:
            val = int(raw)
            if val >= 1:
                return val
        except ValueError:
            pass
    cpus = os.cpu_count() or 2
    return max(1, min(8, cpus // 2))


def install_cpu_thread_policy_patch() -> int:
    """Lift upstream's single-thread CPU cap for desktop inference unless overridden."""
    target = resolve_cpu_num_threads()
    if target <= 1:
        return 1

    import torch

    orig_set = torch.set_num_threads
    if getattr(orig_set, "_hpc_cpu_threads_patched", False):
        return target

    def _desktop_set_num_threads(threads: int):
        effective = target if int(threads) == 1 else int(threads)
        if effective != int(threads):
            print(
                f"[advisor_bridge] CPU thread policy: using {effective} threads (upstream default was 1)",
                file=sys.stderr,
                flush=True,
            )
        return orig_set(effective)

    _desktop_set_num_threads._hpc_cpu_threads_patched = True  # type: ignore[attr-defined]
    torch.set_num_threads = _desktop_set_num_threads  # type: ignore[method-assign]
    return target


def install_mps_safe_to_patch() -> bool:
    """Force `non_blocking=False` on MPS transfers to avoid PyTorch MPS host-memory UAF."""
    import torch

    mps = getattr(torch.backends, "mps", None)
    if mps is None or not mps.is_available():
        return False

    orig_to = torch.Tensor.to
    if getattr(orig_to, "_hpc_mps_safe_patched", False):
        return True

    def _safe_to(self, *args, **kwargs):
        if kwargs.get("non_blocking"):
            target = kwargs.get("device")
            if target is None and args:
                first = args[0]
                if isinstance(first, (torch.device, str)):
                    target = first
                elif isinstance(first, torch.Tensor):
                    target = first.device
            if target is not None and str(target).startswith("mps"):
                kwargs = dict(kwargs, non_blocking=False)
        return orig_to(self, *args, **kwargs)

    _safe_to._hpc_mps_safe_patched = True  # type: ignore[attr-defined]
    torch.Tensor.to = _safe_to  # type: ignore[method-assign]
    return True


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    exp_dir = Path.cwd().resolve()
    forwarded: list[str] = []
    i = 0
    while i < len(raw_argv):
        if raw_argv[i] == "--exp-dir" and i + 1 < len(raw_argv):
            exp_dir = Path(raw_argv[i + 1]).resolve()
            i += 2
            continue
        forwarded.append(raw_argv[i])
        i += 1

    if str(exp_dir) not in sys.path:
        sys.path.insert(0, str(exp_dir))

    install_mps_safe_to_patch()
    install_cpu_thread_policy_patch()
    install_fast_card_cache_patch()
    import inspect
    import autostone_advisor_bridge  # type: ignore[import-not-found]

    sig = inspect.signature(autostone_advisor_bridge.main)
    accepts_argv = any(
        p.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.VAR_POSITIONAL,
        )
        for p in sig.parameters.values()
    )
    if accepts_argv:
        return int(autostone_advisor_bridge.main(forwarded) or 0)

    prev_argv = sys.argv
    try:
        sys.argv = [str(exp_dir / "autostone_advisor_bridge.py"), *forwarded]
        return int(autostone_advisor_bridge.main() or 0)
    finally:
        sys.argv = prev_argv


if __name__ == "__main__":
    raise SystemExit(main())
