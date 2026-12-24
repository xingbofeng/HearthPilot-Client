"""Run with the actual bundled interpreter after packaging, before publishing."""
import os
from pathlib import Path
import subprocess
import sys


def offline(event, args):
    if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] not in {"127.0.0.1", "::1"}:
        raise RuntimeError(f"Unexpected network request in desktop smoke test: {args[1]}")


def smoke():
    sys.addaudithook(offline)
    runtime = Path(os.environ["HPC_RUNTIME"]).resolve()
    assert Path(sys.executable).resolve().is_relative_to(runtime)
    import cv2
    import torch
    import skimage
    import numpy
    import env_bootstrap
    from engine import rpc_server
    from hpc_sim_pilot.planner import HearthPilotPlanner, resolve_hearthpilot_paths
    from hpc_sim_pilot.sim_env import HearthstoneSimEnv

    assert rpc_server.dispatch_request("GET", "/api/version")[1] == 200
    assert rpc_server.dispatch_request("POST", "/api/env/install")[1] == 409
    overview, status = rpc_server.dispatch_request("GET", "/api/training/overview")
    assert status == 200, overview.get("error")
    assert overview.get("official_bundle", {}).get("supported") is True, overview.get("official_bundle")
    training = overview["environment"]
    core_ready = {c["key"]: c["ready"] for c in training["components"]}
    for key in ("pytorch", "dotnet", "simulator"):
        assert core_ready.get(key), f"{key} not ready: {training['components']}"
    assert not torch.version.cuda, "The default package must not depend on CUDA"
    if sys.platform == "win32":
        import win32gui
        import pip
        from hpc_strategies.hsbox.ocr.paddle_adapter import PaddleOcrAdapter

        from cuda_runtime import TORCH
        assert torch.__version__.split("+")[0] == TORCH, "Update the optional CUDA wheel alongside the CPU wheel"
        ocr = PaddleOcrAdapter().load()
        assert ocr.model_root.is_relative_to(runtime)
        ocr.engine.ocr(numpy.full((64, 256, 3), 255, dtype=numpy.uint8), cls=False)
    else:
        import Quartz
        import ApplicationServices
    probe = env_bootstrap.probe_environment()
    probe_by_key = {c["key"]: c["ready"] for c in probe["components"]}
    for key in ("op_python", "pilot_python", "dotnet", "experiment_dll"):
        assert probe_by_key.get(key), probe["components"]
    paths = resolve_hearthpilot_paths()
    dotnet = paths["dotnet_bin"]
    assert Path(dotnet).resolve().is_relative_to(runtime)
    assert not subprocess.check_output([dotnet, "--list-sdks"]).strip()
    subprocess.run([dotnet, paths["worker_dll"], "advisor-live-smoke"], cwd=paths["pilot_root"],
                   timeout=90, check=True)
    with HearthstoneSimEnv(auto_build=False) as sim:
        assert sim.list_builtin_decks()
    if paths.get("checkpoint") and Path(paths["checkpoint"]).is_file():
        client = HearthPilotPlanner.start_client(paths, "cpu")
        try:
            assert client.ready_info["status"] == "ready"
        finally:
            client.stop()
    print(f"Bundled runtime OK: Python {sys.version.split()[0]}, torch {torch.__version__}, cv2 {cv2.__version__}")


if __name__ == "__main__":
    smoke()
