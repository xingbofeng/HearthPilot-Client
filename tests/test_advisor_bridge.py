from __future__ import annotations

import sys
import types
from pathlib import Path

from hpc_sim_pilot import advisor_bridge


def test_advisor_bridge_forwards_argv_to_zero_arg_upstream_main(monkeypatch, tmp_path: Path):
    seen: list[list[str]] = []

    def fake_main():
        seen.append(list(sys.argv))
        return 0

    fake_mod = types.ModuleType("autostone_advisor_bridge")
    fake_mod.main = fake_main
    monkeypatch.setitem(sys.modules, "autostone_advisor_bridge", fake_mod)
    monkeypatch.setattr(advisor_bridge, "install_mps_safe_to_patch", lambda: False)

    rc = advisor_bridge.main(["--exp-dir", str(tmp_path), "--ckpt", "a.pt", "--device", "cpu"])
    assert rc == 0
    assert seen == [[str(tmp_path / "autostone_advisor_bridge.py"), "--ckpt", "a.pt", "--device", "cpu"]]


def test_advisor_bridge_forwards_argv_to_one_arg_upstream_main(monkeypatch, tmp_path: Path):
    seen: list[list[str]] = []

    def fake_main(argv=None):
        seen.append(list(argv or []))
        return 0

    fake_mod = types.ModuleType("autostone_advisor_bridge")
    fake_mod.main = fake_main
    monkeypatch.setitem(sys.modules, "autostone_advisor_bridge", fake_mod)
    monkeypatch.setattr(advisor_bridge, "install_mps_safe_to_patch", lambda: False)

    rc = advisor_bridge.main(["--exp-dir", str(tmp_path), "--v7", "--device", "cuda"])
    assert rc == 0
    assert seen == [["--v7", "--device", "cuda"]]
