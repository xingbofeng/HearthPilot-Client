import os
from pathlib import Path
import sys

import pytest

import env_bootstrap as bootstrap
from hpc_sim_pilot import planner, sim_env, training_service


def test_probe_does_not_require_development_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap, "_pilot_root", lambda root: tmp_path)
    (tmp_path / "requirements.txt").write_text("torch>=2.3\nnumpy>=1.24\npytest>=8\n")
    assert bootstrap._parse_pilot_required_imports(tmp_path) == ["torch", "numpy"]


def test_packaged_training_and_probe_ignore_old_venv(tmp_path, monkeypatch):
    monkeypatch.setenv("HPC_RUNTIME", str(tmp_path / "runtime"))
    old = tmp_path / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python3")
    old.parent.mkdir(parents=True)
    old.touch()
    assert training_service._find_python_executable(tmp_path) == sys.executable
    assert bootstrap.find_venv_python(tmp_path) == Path(sys.executable)


def test_packaged_worker_does_not_replace_explicit_fork(tmp_path, monkeypatch):
    monkeypatch.setenv("HPC_RUNTIME", str(tmp_path))
    monkeypatch.setattr(planner.config, "hearthpilot_settings", lambda: {})
    assert planner.resolve_hearthpilot_paths()["worker_dll"] == tmp_path / "experiment/Experiment.dll"
    fork = tmp_path / "fork"
    worker = planner.resolve_hearthpilot_paths(pilot_root=fork)["worker_dll"]
    assert worker == fork / "exp/bin/Release/net10.0/Experiment.dll"


def test_bundled_sim_host_never_rebuilds(tmp_path, monkeypatch):
    monkeypatch.setenv("HPC_RUNTIME", str(tmp_path))
    monkeypatch.setattr(sim_env, "check_and_rebuild_dotnet_project", lambda **kw: pytest.fail("rebuild"))
    assert not sim_env.ensure_sim_host_built().rebuild_ok
    dll = tmp_path / "simhost/HpcSimHost.dll"
    dll.parent.mkdir()
    dll.touch()
    assert sim_env.ensure_sim_host_built().rebuild_ok
    assert sim_env.resolve_sim_host_paths()[1] == dll


def test_packaged_runtime_refuses_online_bootstrap(tmp_path, monkeypatch):
    monkeypatch.setenv("HPC_RUNTIME", str(tmp_path))
    monkeypatch.setattr(bootstrap, "_install_uv_if_missing", lambda **kw: pytest.fail("download"))
    with pytest.raises(RuntimeError, match="内置"):
        bootstrap.run_bootstrap_install(project_root=tmp_path)


def test_cuda_failure_keeps_cpu_and_never_installs_in_application(tmp_path, monkeypatch):
    from cuda_runtime import install, activate

    commands = []
    def failed(cmd, **kw):
        commands.append(cmd)
        return 1

    monkeypatch.setenv("PYTHONPATH", "sdk")
    with pytest.raises(RuntimeError):
        install(tmp_path, failed, lambda line: None)
    assert commands[0][0] == sys.executable
    assert Path(commands[0][commands[0].index("--target") + 1]).is_relative_to(tmp_path)
    assert not activate(tmp_path)
    assert os.environ["PYTHONPATH"] == "sdk"


def test_cuda_becomes_available_only_after_child_validation(tmp_path, monkeypatch):
    import cuda_runtime

    def install_wheel(cmd, **kw):
        path = Path(cmd[cmd.index("--target") + 1]) / "torch"
        path.mkdir(parents=True)
        (path / "__init__.py").touch()
        return 0

    monkeypatch.setenv("PYTHONPATH", "sdk")
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(cuda_runtime, "_usable", lambda target: False)
    with pytest.raises(RuntimeError):
        cuda_runtime.install(tmp_path, install_wheel, lambda line: None)
    monkeypatch.setattr(cuda_runtime, "_usable", lambda target: True)
    assert not cuda_runtime.activate(tmp_path)
    assert cuda_runtime.install(tmp_path, install_wheel, lambda line: None)
    assert os.environ["PYTHONPATH"] == "sdk"
    assert cuda_runtime.activate(tmp_path)
    assert Path(sys.path[0]).is_relative_to(tmp_path)
    assert os.environ["PYTHONPATH"].endswith(os.pathsep + "sdk")


def test_cuda_installer_reports_raw_download_and_restarts_progress_on_fallback(tmp_path, monkeypatch):
    import cuda_runtime

    monkeypatch.setattr(cuda_runtime, "probe_nvidia_gpu_details", lambda: {})
    monkeypatch.setattr(cuda_runtime, "_usable", lambda _: True)
    monkeypatch.setattr(cuda_runtime, "_reset_windows_acl", lambda _: None)
    progress = []
    logs = []
    attempts = 0

    def install_wheel(cmd, *, emit, **_):
        nonlocal attempts
        attempts += 1
        assert cmd[cmd.index("--progress-bar") + 1] == "raw"
        emit("Progress 512 of 1024")
        if attempts == 1:
            return 1
        emit("Progress 1024 of 1024")
        emit("Installing collected packages: torch")
        Path(cmd[cmd.index("--target") + 1]).mkdir()
        return 0

    assert cuda_runtime.install(tmp_path, install_wheel, logs.append, progress=lambda *update: progress.append(update))
    assert progress == [
        ("preparing", None, None),
        ("downloading", None, None),
        ("downloading", 512, 1024),
        ("downloading", None, None),
        ("downloading", 512, 1024),
        ("downloading", 1024, 1024),
        ("installing", None, None),
        ("verifying", None, None),
    ]
    assert not any(line.startswith("Progress ") for line in logs)


def test_packaged_windows_wheels_only_install_one_cv2():
    from build_runtime import requirements
    text = requirements(True)
    assert "opencv-contrib-python==" in text
    assert "opencv-python==" not in text and "opencv-python-headless==" not in text
    assert "pytest==" not in text and "torch==" in text
    assert "paddleocr==" in text and "--hash=sha256:" in text
    assert "-e " not in text


def test_package_rejects_modified_model(tmp_path):
    from build_runtime import verified
    file = tmp_path / "model.pt"
    file.write_bytes(b"wrong weights")
    with pytest.raises(ValueError, match="SHA-256"):
        verified(file, "0" * 64)


def test_ocr_only_extracts_expected_regular_files(tmp_path):
    from build_runtime import unpack_ocr
    import io
    import tarfile
    archive = tmp_path / "ocr.tar"
    with tarfile.open(archive, "w") as tar:
        for name in ["../evil", "model/inference.pdmodel", "model/inference.pdiparams"]:
            entry = tarfile.TarInfo(name)
            entry.size = 2
            tar.addfile(entry, io.BytesIO(b"OK"))
    unpack_ocr(archive, tmp_path / "target")
    assert (tmp_path / "target/inference.pdmodel").read_bytes() == b"OK"
    assert not (tmp_path / "evil").exists()


def test_windows_runtime_requires_complete_x64_vc_redist(tmp_path, monkeypatch):
    from build_runtime import bundle_vc_runtime
    dest = tmp_path / "python"
    dest.mkdir()
    redist = tmp_path / "VC" / "Redist"
    monkeypatch.setenv("VCToolsRedistDir", str(redist))
    crt = redist / "x64" / "Microsoft.VC145.CRT"
    crt.mkdir(parents=True)
    for name in ("msvcp140", "msvcp140_atomic_wait", "vcruntime140", "vcruntime140_1"):
        (crt / f"{name}.dll").touch()
    with pytest.raises(RuntimeError, match=r"VC\+\+"):
        bundle_vc_runtime(dest)
    (crt / "vcruntime140_threads.dll").touch()
    bundle_vc_runtime(dest)
    assert (dest / "vcruntime140_threads.dll").is_file()


def test_bundled_engine_prefers_private_dotnet_over_old_config(tmp_path, monkeypatch):
    old = tmp_path / "dotnet-old"
    old.touch()
    monkeypatch.setenv("HPC_RUNTIME", str(tmp_path))
    monkeypatch.setattr(planner.config, "hearthpilot_settings", lambda: {"dotnet_bin": str(old)})
    exe = "dotnet.exe" if os.name == "nt" else "dotnet"
    bundled = tmp_path / "dotnet" / exe
    bundled.parent.mkdir()
    bundled.touch()
    assert Path(planner.resolve_hearthpilot_paths()["dotnet_bin"]) == bundled


def test_custom_source_build_uses_external_sdk(tmp_path, monkeypatch):
    from hpc_sim_pilot import custom_pilot
    from subprocess import CompletedProcess

    runtime = tmp_path / "runtime"
    bundled = runtime / "dotnet"
    sdk = tmp_path / "sdk"
    exe = "dotnet.exe" if os.name == "nt" else "dotnet"
    for folder in (bundled, sdk):
        folder.mkdir(parents=True)
        (folder / exe).touch(mode=0o755)
    monkeypatch.setenv("HPC_RUNTIME", str(runtime))
    monkeypatch.setenv("DOTNET_ROOT", str(bundled))
    monkeypatch.setenv("PATH", os.pathsep.join((str(bundled), str(sdk))))
    (tmp_path / "exp").mkdir()
    (tmp_path / "exp/Experiment.csproj").touch()

    def run(cmd, **kwargs):
        assert Path(cmd[0]) == sdk / exe
        assert kwargs["env"]["DOTNET_ROOT"] == str(sdk)
        dll = tmp_path / "exp/bin/Release/net10.0/Experiment.dll"
        dll.parent.mkdir(parents=True)
        dll.touch()
        return CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(custom_pilot.subprocess, "run", run)
    custom_pilot.build_pilot_worker_dll(tmp_path)
