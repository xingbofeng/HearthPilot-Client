"""Build a native, relocatable desktop runtime inside a fresh electron-builder output."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / ".local-tools"
SIM = Path("packages/hpc-sim-pilot")
PILOT = SIM / "vendor/HearthPilot"
WINDOWS = sys.platform == "win32"
PYTHON = "3.12.13"
OCR = {
    "det_ch_ppocrv4": ("PP-OCRv4/chinese/ch_PP-OCRv4_det_infer.tar",
                       "5f7217e0a89612e2f80d62f3c99a8bf5f7ae9cdc1ffd706be7dde07765627edf"),
    "rec_ch_ppocrv4": ("PP-OCRv4/chinese/ch_PP-OCRv4_rec_infer.tar",
                       "830ea228e20c2b30c4db9666066c48512f67a63f5b1a32d0d33dc9170040ce7d"),
    "cls_ch_mobile_v2": ("dygraph_v2.0/ch/ch_ppocr_mobile_v2.0_cls_infer.tar",
                         "507352585040d035da3b1e6374694ad679a850acb0a36a8d0d47984176357717"),
}


def verified(file: Path, expected: str) -> Path:
    with file.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"SHA-256 mismatch for {file}")
    return file


def model(url: str, digest: str) -> Path:
    target = TOOLS / "model-cache" / url.rsplit("/", 1)[1]
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            download = Path(tmp) / target.name
            with urllib.request.urlopen(url, timeout=120) as src, download.open("wb") as out:
                shutil.copyfileobj(src, out)
            verified(download, digest).replace(target)
    return verified(target, digest)


def unpack_ocr(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True)
    with tarfile.open(archive) as source:
        for name in ("inference.pdmodel", "inference.pdiparams"):
            member, = [m for m in source if m.isfile() and Path(m.name).name == name]
            with source.extractfile(member) as stream, (dest / name).open("wb") as out:
                shutil.copyfileobj(stream, out)


def requirements(windows: bool) -> str:
    # uv.lock supplies the full transitive graph. Paddle and albumentations request
    # three overlapping cv2 distributions. Materialize just the contrib wheel.
    cmd = ["uv", "export", "--frozen", "--no-dev", "--no-emit-workspace", "--no-annotate", "--no-header"]
    if windows:
        cmd += ["--group", "pilot", "--no-emit-package", "opencv-python", "--no-emit-package", "opencv-python-headless"]
    else:
        cmd += ["--no-emit-package", "torch", "--no-emit-package", "opencv-python-headless"]
    text = subprocess.check_output(cmd, cwd=ROOT, text=True)
    if not windows:
        # The development wheels require macOS 14/15. Ship wheels targeting Ventura.
        text += (
            "torch==2.11.0 --hash=sha256:4b5866312ee6e52ea625cd211dcb97d6a2cdc1131a5f15cc0d87eec948f6dd34\n"
            "opencv-python-headless==4.14.0.94 --hash=sha256:bc7db37dc234f7bb3190a158fd9dd750357246fc7d8adb23698843ef721a993b\n"
        )
    return text


def bundle_vc_runtime(dest: Path) -> None:
    """Put the VS redistributable next to python.exe for PyTorch and Paddle."""
    override = os.getenv("VCToolsRedistDir")
    if override:
        roots = [Path(override)]
    else:
        vswhere = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
        locations = subprocess.check_output(
            [str(vswhere), "-products", "*", "-property", "installationPath", "-utf8"], encoding="utf-8",
        ).splitlines()
        roots = [v for loc in locations for v in (Path(loc) / "VC/Redist/MSVC").glob("14.*")]
    required = {"msvcp140.dll", "msvcp140_atomic_wait.dll", "vcruntime140.dll",
                "vcruntime140_1.dll", "vcruntime140_threads.dll"}
    for root in sorted(roots, reverse=True):
        for crt in root.glob("x64/Microsoft.VC*.CRT"):
            files = list(crt.glob("*.dll"))
            if required.issubset({f.name.lower() for f in files}):
                for file in files:
                    shutil.copy2(file, dest / file.name)
                return
    raise RuntimeError("Missing x64 VC++ CRT. Point VCToolsRedistDir at the VS 2026 Redist/MSVC/<version> directory.")


def _win_long_path(p: Path) -> str:
    s = str(p.resolve())
    if WINDOWS and not s.startswith("\\\\?\\"):
        return "\\\\?\\" + s
    return s


def bundle_python(dest: Path) -> None:
    cache = TOOLS / "managed-python"
    env = dict(os.environ, UV_PYTHON_INSTALL_DIR=str(cache))
    subprocess.run(["uv", "python", "install", PYTHON, "--no-bin", "--no-registry"], env=env, check=True)
    python = Path(subprocess.check_output(
        ["uv", "python", "find", "--system", "--managed-python", "--no-project", PYTHON], env=env, text=True,
    ).strip()).resolve()
    home = python.parent if WINDOWS else python.parent.parent
    if not home.is_relative_to(cache.resolve()):
        raise RuntimeError(f"Expected an isolated uv-managed Python under {cache}, got {home}")
    shutil.copytree(
        _win_long_path(home),
        _win_long_path(dest),
        symlinks=not WINDOWS,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    site = dest / ("Lib" if WINDOWS else "lib/python3.12") / "site-packages"
    if WINDOWS:
        bundle_vc_runtime(dest)
        if not (site / "pip").is_dir():
            subprocess.run([str(dest / "python.exe"), "-I", "-m", "ensurepip"], check=True)
    with tempfile.TemporaryDirectory() as tmp:
        req = Path(tmp) / "requirements.txt"
        req.write_text(requirements(WINDOWS), encoding="utf-8")
        args = ["uv", "pip", "install", "--target", str(site), "--python", str(python),
                "--link-mode", "copy", "--require-hashes", "--no-deps", "--only-binary", ":all:", "-r", str(req)]
        if not WINDOWS:
            env["MACOSX_DEPLOYMENT_TARGET"] = "13.0"
            args += ["--python-platform", "aarch64-apple-darwin"]
        subprocess.run(args, env=env, cwd=ROOT, check=True)


def bundle_dotnet(runtime: Path) -> None:
    exe = "dotnet.exe" if WINDOWS else "dotnet"
    cli = shutil.which("dotnet") or str(Path.home() / ".dotnet" / exe)
    installed = subprocess.check_output([cli, "--list-runtimes"], text=True)
    versions = re.findall(r"Microsoft\.NETCore\.App (10\.0\.\d+) \[(.+?)\]", installed)
    if not versions:
        raise RuntimeError("Packaging requires .NET 10 SDK and runtime")
    version, shared = max(versions, key=lambda pair: int(pair[0].split(".")[-1]))
    home = Path(shared).parents[1]
    dest = runtime / "dotnet"
    dest.mkdir()
    for name in (exe, "LICENSE.txt", "ThirdPartyNotices.txt"):
        shutil.copy2(home / name, dest / name)
    for subdir in ("host/fxr", "shared/Microsoft.NETCore.App"):
        shutil.copytree(home / subdir / version, dest / subdir / version)
    for name, project in (("experiment", PILOT / "exp/Experiment.csproj"), ("simhost", SIM / "dotnet/HpcSimHost.csproj")):
        subprocess.run([cli, "publish", str(ROOT / project), "-c", "Release", "--self-contained", "false",
                        "-p:UseAppHost=false", "-p:DebugType=None", "-o", str(runtime / name)],
                       cwd=ROOT, check=True)


def build(resources: Path) -> None:
    if (sys.platform, platform.machine().lower()) not in {("win32", "amd64"), ("darwin", "arm64")}:
        raise RuntimeError("Use a native macOS arm64 or Windows x64 builder")
    runtime = resources / "runtime"
    runtime.mkdir()
    bundle_python(runtime / "python")
    bundle_dotnet(runtime)
    if WINDOWS:
        for folder, (url, digest) in OCR.items():
            unpack_ocr(model("https://paddleocr.bj.bcebos.com/" + url, digest), runtime / "ocr" / folder)
    shutil.copy2(ROOT / "LICENSE", runtime / "LICENSE")


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve())
