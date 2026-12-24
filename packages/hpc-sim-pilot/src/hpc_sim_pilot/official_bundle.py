"""On-demand installer, SHA-256 verifier, and path resolver for the official HearthPilot model bundle.

Design goals
------------
1. **Zero installer bloat**: Desktop installers stay lightweight; the official HearthPilot
   frozen champion ensemble bundle (8 `.pt` weights + tokenizer, verified against upstream's
   baseline manifest) is downloaded on demand into writable `<project_root>/data/models/official_work/`.
2. **Upstream-native loading**: Upstream `exp/v62/v7_manifest.py` resolves relative checkpoint
   paths under `HEARTHPILOT_WORK_ROOT` first (falling back to `<pilot_root>`), so packaged
   read-only `.app` / `.exe` bundles load user-downloaded weights seamlessly with zero patches.
3. **Strict integrity & safety**:
   - Zip-slip path traversal prevention on extraction;
   - Atomic staging-to-live directory swap;
   - Full SHA-256 verification of every checkpoint against the upstream manifest;
   - Clean cancellation and automatic `.part` / staging cleanup on error or abort.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional

OFFICIAL_BUNDLE_MODEL_ID = "official:ensemble"
OFFICIAL_BUNDLE_SENTINEL = "__official_ensemble__"
OFFICIAL_RELEASE_TAG = "V7"
OFFICIAL_ARCHIVE_FILENAME = "hearthpilot-v7-s8-checkpoints.zip"
OFFICIAL_ARCHIVE_SIZE_BYTES = 604_318_315
OFFICIAL_ARCHIVE_URL = (
    f"https://github.com/AmazingAmbudance/HearthPilot/releases/download/"
    f"{OFFICIAL_RELEASE_TAG}/{OFFICIAL_ARCHIVE_FILENAME}"
)
OFFICIAL_BUNDLE_DISPLAY_NAME = "官方 HearthPilot 冠军集成"
OFFICIAL_BUNDLE_SOURCE_LABEL = "官方模型"
_VERIFIED_MARKER_NAME = ".bundle_verified.json"
_LEGACY_VERIFIED_MARKER_NAME = ".v7_verified.json"


def is_official_bundle_spec(raw: Any) -> bool:
    text = str(raw or "").strip()
    return text in (
        OFFICIAL_BUNDLE_SENTINEL,
        OFFICIAL_BUNDLE_MODEL_ID,
        "__v7__",
        "official:v7",
        "v7",
        "V7",
    )


def official_download_urls(mirror: str = "tuna") -> list[str]:
    """Return ordered candidate download URLs for the official HearthPilot weights archive."""
    key = str(mirror or "tuna").strip().lower()
    if key == "official":
        return [
            OFFICIAL_ARCHIVE_URL,
            f"https://ghfast.top/{OFFICIAL_ARCHIVE_URL}",
            f"https://gh-proxy.com/{OFFICIAL_ARCHIVE_URL}",
        ]
    return [
        f"https://ghfast.top/{OFFICIAL_ARCHIVE_URL}",
        f"https://gh-proxy.com/{OFFICIAL_ARCHIVE_URL}",
        OFFICIAL_ARCHIVE_URL,
    ]


def official_work_root_for_project(project_root: Path) -> Path:
    return (Path(project_root).resolve() / "data" / "models" / "official_work").resolve()


def _legacy_work_root_for_project(project_root: Path) -> Path:
    return (Path(project_root).resolve() / "data" / "models" / "v7_work").resolve()


def load_official_manifest(pilot_root: Path) -> Optional[dict[str, Any]]:
    """Load upstream's frozen ensemble manifest from `pilot_root`, or None if unsupported."""
    manifest_file = Path(pilot_root) / "exp" / "v62" / "v7_baseline.json"
    if not manifest_file.is_file():
        return None
    try:
        data = json.loads(manifest_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("checkpoints"), dict) and data["checkpoints"]:
            return data
    except Exception:
        return None
    return None


def supports_official_bundle(pilot_root: Path) -> bool:
    """Return True iff `pilot_root` contains the official ensemble manifest, loader, and bridge."""
    root = Path(pilot_root)
    if load_official_manifest(root) is None:
        return False
    if not (root / "exp" / "v62" / "v7_manifest.py").is_file():
        return False
    bridge = root / "exp" / "autostone_advisor_bridge.py"
    if not bridge.is_file():
        return False
    try:
        return "--v7" in bridge.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def _sha256_file(path: Path, cancel_event: Optional[threading.Event] = None) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("已取消官方模型权重校验")
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _read_verified_marker(bundle_dir: Path) -> dict[str, dict[str, Any]]:
    for name in (_VERIFIED_MARKER_NAME, _LEGACY_VERIFIED_MARKER_NAME):
        marker = bundle_dir / name
        if not marker.is_file():
            continue
        try:
            raw = json.loads(marker.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("files"), dict):
                return raw["files"]
        except Exception:
            pass
    return {}


def _write_verified_marker(bundle_dir: Path, files_meta: dict[str, dict[str, Any]]) -> None:
    marker = bundle_dir / _VERIFIED_MARKER_NAME
    tmp = bundle_dir / f"{_VERIFIED_MARKER_NAME}.tmp"
    payload = {
        "version": 1,
        "release": OFFICIAL_RELEASE_TAG,
        "verified_at": time.time(),
        "files": files_meta,
    }
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(marker)


def inspect_official_bundle(
    project_root: Path,
    pilot_root: Path,
    *,
    verify_sha256: bool = False,
    cancel_event: Optional[threading.Event] = None,
) -> dict[str, Any]:
    """Inspect whether the official HearthPilot ensemble checkpoints are installed and verified."""
    p_root = Path(pilot_root).resolve()
    proj_root = Path(project_root).resolve()
    manifest = load_official_manifest(p_root)
    supported = supports_official_bundle(p_root)
    managed_work_root = official_work_root_for_project(proj_root)

    if not supported or manifest is None:
        return {
            "supported": False,
            "installed": False,
            "ready": False,
            "work_root": str(managed_work_root),
            "checkpoints_dir": str(managed_work_root / "checkpoints" / "v7"),
            "tokenizer_path": "",
            "base_checkpoint_path": "",
            "missing_files": [],
            "corrupt_files": [],
            "model_count": 0,
            "expected_count": 0,
            "total_bytes": 0,
            "size_mb": 0.0,
            "archive_size_mb": round(OFFICIAL_ARCHIVE_SIZE_BYTES / (1024 * 1024), 1),
            "version_label": "S8 Champion",
        }

    ckpts: dict[str, dict[str, Any]] = manifest["checkpoints"]
    expected_count = len(ckpts)

    # Search writable managed dirs first, then pilot_root itself (manual unzip)
    candidate_roots: list[Path] = [managed_work_root]
    legacy_root = _legacy_work_root_for_project(proj_root)
    if legacy_root not in candidate_roots:
        candidate_roots.append(legacy_root)
    if p_root not in candidate_roots:
        candidate_roots.append(p_root)
    env_work = os.environ.get("HEARTHPILOT_WORK_ROOT", "").strip()
    if env_work:
        try:
            ew = Path(env_work).expanduser().resolve()
            if ew not in candidate_roots:
                candidate_roots.insert(0, ew)
        except OSError:
            pass

    best_result: Optional[dict[str, Any]] = None
    for work_root in candidate_roots:
        bundle_dir = work_root / "checkpoints" / "v7"
        marker_files = _read_verified_marker(bundle_dir)
        missing: list[str] = []
        corrupt: list[str] = []
        present_count = 0
        total_bytes = 0
        verified_meta: dict[str, dict[str, Any]] = {}
        all_marker_valid = True

        for _key, entry in ckpts.items():
            rel_str = str(entry.get("path") or "").strip()
            expected_sha = str(entry.get("sha256") or "").strip().lower()
            fpath = (work_root / rel_str).resolve()
            if not fpath.is_file():
                missing.append(rel_str)
                all_marker_valid = False
                continue
            try:
                st = fpath.stat()
            except OSError:
                missing.append(rel_str)
                all_marker_valid = False
                continue
            if st.st_size <= 0:
                corrupt.append(rel_str)
                all_marker_valid = False
                continue
            present_count += 1
            total_bytes += st.st_size

            cached = marker_files.get(rel_str)
            marker_matches = (
                isinstance(cached, dict)
                and cached.get("size") == st.st_size
                and cached.get("mtime_ns") == st.st_mtime_ns
                and str(cached.get("sha256") or "").lower() == expected_sha
            )
            if verify_sha256:
                actual_sha = _sha256_file(fpath, cancel_event=cancel_event)
                if expected_sha and actual_sha.lower() != expected_sha:
                    corrupt.append(rel_str)
                    all_marker_valid = False
                    continue
                verified_meta[rel_str] = {
                    "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                    "sha256": actual_sha.lower(),
                }
            elif marker_matches:
                verified_meta[rel_str] = dict(cached)
            else:
                all_marker_valid = False

        tokenizer_path = bundle_dir / "tokenizer.json"
        if tokenizer_path.is_file():
            try:
                total_bytes += tokenizer_path.stat().st_size
            except OSError:
                pass

        base_rel = str((ckpts.get("base") or {}).get("path") or "checkpoints/v7/base/best.pt")
        base_path = (work_root / base_rel).resolve()
        installed = present_count == expected_count and not missing and not corrupt
        # Fast polls check presence & non-empty files; download & activation run verify_sha256=True.
        ready = installed
        if installed and verify_sha256 and verified_meta and len(verified_meta) == expected_count:
            try:
                _write_verified_marker(bundle_dir, verified_meta)
            except OSError:
                pass

        res = {
            "supported": True,
            "installed": installed,
            "ready": ready,
            "verified": bool(installed and (verify_sha256 or all_marker_valid)),
            "work_root": str(work_root),
            "checkpoints_dir": str(bundle_dir),
            "tokenizer_path": str(tokenizer_path) if tokenizer_path.is_file() else "",
            "base_checkpoint_path": str(base_path) if base_path.is_file() else "",
            "missing_files": missing,
            "corrupt_files": corrupt,
            "model_count": present_count,
            "expected_count": expected_count,
            "total_bytes": total_bytes,
            "size_mb": round(total_bytes / (1024 * 1024), 1),
            "archive_size_mb": round(OFFICIAL_ARCHIVE_SIZE_BYTES / (1024 * 1024), 1),
            "version_label": "S8 Champion",
        }
        if ready:
            return res
        if best_result is None or present_count > best_result["model_count"]:
            best_result = res

    assert best_result is not None
    return best_result


def _extract_bundle_archive_safe(
    archive_path: Path,
    work_root: Path,
    *,
    cancel_event: Optional[threading.Event] = None,
    emit: Optional[Callable[[str], None]] = None,
) -> Path:
    """Safely extract `checkpoints/v7/...` from zip archive into `<work_root>/checkpoints/v7` atomically."""
    checkpoints_root = work_root / "checkpoints"
    checkpoints_root.mkdir(parents=True, exist_ok=True)
    staging = checkpoints_root / f".bundle_staging_{os.getpid()}_{int(time.time() * 1000)}"
    target = checkpoints_root / "v7"
    backup = checkpoints_root / f".bundle_old_{os.getpid()}_{int(time.time() * 1000)}"

    try:
        staging.mkdir(parents=True, exist_ok=True)
        extracted_files = 0
        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("已取消官方权重解压")
                norm_name = info.filename.replace("\\", "/").lstrip("/")
                if not norm_name or norm_name.endswith("/"):
                    continue
                parts = [p for p in norm_name.split("/") if p and p != "."]
                if ".." in parts:
                    raise RuntimeError(f"压缩包包含非法路径：{info.filename}")
                if len(parts) >= 3 and parts[0] == "checkpoints" and parts[1] == "v7":
                    rel_parts = parts[2:]
                elif len(parts) >= 2 and parts[0] == "v7":
                    rel_parts = parts[1:]
                else:
                    continue
                dest = (staging / Path(*rel_parts)).resolve()
                if not dest.is_relative_to(staging.resolve()):
                    raise RuntimeError(f"压缩包路径越界：{info.filename}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, dest.open("wb") as dst:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise RuntimeError("已取消官方权重解压")
                        buf = src.read(262_144)
                        if not buf:
                            break
                        dst.write(buf)
                extracted_files += 1

        if extracted_files == 0:
            raise RuntimeError("压缩包中未找到有效的官方模型权重目录")
        if emit:
            emit(f"已解压 {extracted_files} 个模型与词表文件，准备切换目录并校验 SHA-256…")

        if target.exists():
            target.rename(backup)
        try:
            staging.rename(target)
        except Exception:
            if backup.exists() and not target.exists():
                backup.rename(target)
            raise
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        return target
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def download_and_install_official_bundle(
    project_root: Path,
    pilot_root: Path,
    *,
    mirror: str = "tuna",
    urls_override: Optional[list[str]] = None,
    cancel_event: Optional[threading.Event] = None,
    emit: Optional[Callable[[str], None]] = None,
    progress: Optional[Callable[[str, Optional[int], Optional[int], Optional[float]], None]] = None,
) -> dict[str, Any]:
    """Download, extract, and SHA-256-verify the official HearthPilot champion bundle."""
    p_root = Path(pilot_root).resolve()
    proj_root = Path(project_root).resolve()
    if not supports_official_bundle(p_root):
        raise RuntimeError("当前启用的 HearthPilot 引擎版本不支持官方冠军集成权重，请先切回内置官方引擎。")

    work_root = official_work_root_for_project(proj_root)
    work_root.mkdir(parents=True, exist_ok=True)
    part_path = work_root / f".{OFFICIAL_ARCHIVE_FILENAME}.part"
    urls = list(urls_override) if urls_override else official_download_urls(mirror)

    def _log(msg: str) -> None:
        if emit:
            emit(msg)

    def _prog(phase: str, dl: Optional[int], total: Optional[int], speed: Optional[float] = None) -> None:
        if progress:
            progress(phase, dl, total, speed)

    _prog("preparing", 0, OFFICIAL_ARCHIVE_SIZE_BYTES, None)
    last_err: Optional[Exception] = None
    downloaded_ok = False

    try:
        for idx, url in enumerate(urls, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("已取消官方模型权重下载")
            _log(f"正在下载官方 HearthPilot 冠军权重包（线路 {idx}/{len(urls)}）：{url}")
            try:
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "HearthPilot-Client/1.2.0"},
                )
                with urllib.request.urlopen(req, timeout=60) as resp:
                    cl_hdr = resp.headers.get("Content-Length")
                    total_bytes = int(cl_hdr) if cl_hdr and cl_hdr.isdigit() else OFFICIAL_ARCHIVE_SIZE_BYTES
                    downloaded = 0
                    started = time.monotonic()
                    last_report = 0.0
                    _prog("downloading", 0, total_bytes, 0.0)
                    with part_path.open("wb") as fh:
                        while True:
                            if cancel_event is not None and cancel_event.is_set():
                                raise RuntimeError("已取消官方模型权重下载")
                            chunk = resp.read(262_144)
                            if not chunk:
                                break
                            fh.write(chunk)
                            downloaded += len(chunk)
                            now = time.monotonic()
                            if now - last_report >= 0.25 or downloaded >= total_bytes:
                                elapsed = max(0.05, now - started)
                                _prog("downloading", downloaded, total_bytes, downloaded / elapsed)
                                last_report = now
                downloaded_ok = True
                _log(f"下载完成（{downloaded / (1024 * 1024):.1f} MB），开始安全解压…")
                break
            except Exception as exc:
                last_err = exc
                try:
                    if part_path.exists():
                        part_path.unlink()
                except OSError:
                    pass
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("已取消官方模型权重下载") from exc
                _log(f"线路 {idx} 下载失败：{exc}，尝试切换备用线路…")

        if not downloaded_ok:
            raise RuntimeError(f"所有线路下载官方权重包均失败：{last_err or '网络不可达'}")

        _prog("extracting", None, None, None)
        _extract_bundle_archive_safe(part_path, work_root, cancel_event=cancel_event, emit=_log)

        _prog("verifying", None, None, None)
        _log("正在按官方清单逐一校验全部 8 份权重文件的 SHA-256 摘要…")
        info = inspect_official_bundle(proj_root, p_root, verify_sha256=True, cancel_event=cancel_event)
        if not info.get("ready"):
            bad = ", ".join(info.get("missing_files", []) + info.get("corrupt_files", []))
            raise RuntimeError(f"官方权重完整性校验未通过：{bad or '文件缺失或损坏'}")
        _log(f"官方 HearthPilot 冠军集成全部 {info['expected_count']} 份权重 SHA-256 校验通过（共 {info['size_mb']:.1f} MB）。")
        return info
    finally:
        try:
            if part_path.exists():
                part_path.unlink()
        except OSError:
            pass


def remove_official_bundle(project_root: Path) -> bool:
    """Delete downloaded managed official ensemble checkpoints to reclaim disk space."""
    removed = False
    for work_root in (
        official_work_root_for_project(project_root),
        _legacy_work_root_for_project(project_root),
    ):
        target = work_root / "checkpoints" / "v7"
        if target.exists():
            shutil.rmtree(target, ignore_errors=False)
            removed = True
    return removed
