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

import sys
from pathlib import Path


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
    import autostone_advisor_bridge  # type: ignore[import-not-found]

    return int(autostone_advisor_bridge.main(forwarded) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
