"""Unit tests for the official HearthPilot champion bundle download, verification, MPS bridge, and RPC routes."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from hpc_sim_pilot.official_bundle import (
    OFFICIAL_ARCHIVE_FILENAME,
    OFFICIAL_BUNDLE_MODEL_ID,
    OFFICIAL_BUNDLE_SENTINEL,
    download_and_install_official_bundle,
    inspect_official_bundle,
    is_official_bundle_spec,
    official_download_urls,
    official_work_root_for_project,
    remove_official_bundle,
    supports_official_bundle,
)
from hpc_sim_pilot.planner import DEFAULT_PILOT_ROOT, HearthPilotPlanner, resolve_hearthpilot_paths
from hpc_sim_pilot.training_service import HearthPilotTrainingService


def _make_fake_pilot_and_zip(tmp_path: Path) -> tuple[Path, Path, dict[str, bytes]]:
    """Build a synthetic pilot_root with upstream manifest and matching archive zip."""
    pilot_root = tmp_path / "pilot"
    exp_dir = pilot_root / "exp"
    v62_dir = exp_dir / "v62"
    (pilot_root / "checkpoints").mkdir(parents=True)
    v62_dir.mkdir(parents=True)
    (pilot_root / "client").mkdir(parents=True)
    (exp_dir / "bin" / "Release" / "net10.0").mkdir(parents=True)

    (exp_dir / "autostone_advisor_bridge.py").write_text("# supports --v7 flag\n", encoding="utf-8")
    (v62_dir / "v7_manifest.py").write_text("# official manifest loader\n", encoding="utf-8")
    (exp_dir / "bin" / "Release" / "net10.0" / "Experiment.dll").write_bytes(b"dll")
    (exp_dir / "standard-decks-v3722.json").write_text("{}", encoding="utf-8")

    files_data = {
        "checkpoints/v7/base/best.pt": b"base-weight-payload-001",
        "checkpoints/v7/value/best.pt": b"value-weight-payload-002",
        "checkpoints/v7/extra/best.pt": b"extra-weight-payload-003",
    }
    manifest = {
        "ckpt": "base",
        "checkpoints": {
            "base": {
                "path": "checkpoints/v7/base/best.pt",
                "sha256": hashlib.sha256(files_data["checkpoints/v7/base/best.pt"]).hexdigest(),
            },
            "value": {
                "path": "checkpoints/v7/value/best.pt",
                "sha256": hashlib.sha256(files_data["checkpoints/v7/value/best.pt"]).hexdigest(),
            },
            "extra": {
                "path": "checkpoints/v7/extra/best.pt",
                "sha256": hashlib.sha256(files_data["checkpoints/v7/extra/best.pt"]).hexdigest(),
            },
        },
    }
    (v62_dir / "v7_baseline.json").write_text(json.dumps(manifest), encoding="utf-8")

    zip_path = tmp_path / "official.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        for rel, data in files_data.items():
            zf.writestr(rel, data)
        zf.writestr("checkpoints/v7/tokenizer.json", json.dumps({"vocab": ["a", "b"]}))
    return pilot_root, zip_path, files_data


def test_real_submodule_supports_official_bundle():
    assert supports_official_bundle(DEFAULT_PILOT_ROOT) is True
    assert is_official_bundle_spec(OFFICIAL_BUNDLE_SENTINEL) is True
    assert is_official_bundle_spec(OFFICIAL_BUNDLE_MODEL_ID) is True
    assert is_official_bundle_spec("custom.pt") is False
    assert official_download_urls("official")[0].startswith("https://github.com/")
    assert official_download_urls("tuna")[0].startswith("https://ghfast.top/")


def test_download_verify_corrupt_and_remove_official_bundle(tmp_path: Path):
    project_root = tmp_path / "proj"
    project_root.mkdir()
    pilot_root, zip_path, _ = _make_fake_pilot_and_zip(tmp_path)

    before = inspect_official_bundle(project_root, pilot_root, verify_sha256=False)
    assert before["supported"] is True
    assert before["ready"] is False
    assert len(before["missing_files"]) == 3

    phases: list[str] = []
    info = download_and_install_official_bundle(
        project_root,
        pilot_root,
        urls_override=[zip_path.as_uri()],
        progress=lambda ph, _dl, _tot, _spd: phases.append(ph),
    )
    assert info["ready"] is True
    assert info["verified"] is True
    assert info["model_count"] == 3
    assert info["expected_count"] == 3
    assert Path(info["tokenizer_path"]).is_file()
    assert "downloading" in phases and "extracting" in phases and "verifying" in phases

    fast = inspect_official_bundle(project_root, pilot_root, verify_sha256=False)
    assert fast["ready"] is True
    assert fast["verified"] is True

    base_pt = Path(info["base_checkpoint_path"])
    base_pt.write_bytes(b"tampered-corrupt-bytes")
    corrupt = inspect_official_bundle(project_root, pilot_root, verify_sha256=True)
    assert corrupt["ready"] is False
    assert "checkpoints/v7/base/best.pt" in corrupt["corrupt_files"]

    assert remove_official_bundle(project_root) is True
    assert remove_official_bundle(project_root) is False
    after_rm = inspect_official_bundle(project_root, pilot_root, verify_sha256=False)
    assert after_rm["ready"] is False


def test_official_bundle_zip_slip_rejected(tmp_path: Path):
    project_root = tmp_path / "proj"
    project_root.mkdir()
    pilot_root, _, _ = _make_fake_pilot_and_zip(tmp_path)

    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("checkpoints/v7/../../escape.txt", b"pwned")

    with pytest.raises(RuntimeError, match="非法路径"):
        download_and_install_official_bundle(
            project_root,
            pilot_root,
            urls_override=[evil_zip.as_uri()],
        )
    assert not (tmp_path / "escape.txt").exists()


def test_official_bundle_cancel_aborts_cleanly(tmp_path: Path):
    project_root = tmp_path / "proj"
    project_root.mkdir()
    pilot_root, zip_path, _ = _make_fake_pilot_and_zip(tmp_path)
    cancel = threading.Event()
    cancel.set()

    with pytest.raises(RuntimeError, match="已取消"):
        download_and_install_official_bundle(
            project_root,
            pilot_root,
            urls_override=[zip_path.as_uri()],
            cancel_event=cancel,
        )
    part_file = official_work_root_for_project(project_root) / f".{OFFICIAL_ARCHIVE_FILENAME}.part"
    assert not part_file.exists()


def test_planner_defaults_to_official_bundle_and_uses_mps_safe_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    project_root = tmp_path / "proj"
    project_root.mkdir()
    pilot_root, zip_path, _ = _make_fake_pilot_and_zip(tmp_path)

    monkeypatch.setattr("hpc_sim_pilot.planner.PROJECT_ROOT", project_root)
    monkeypatch.setattr("hpc_sim_pilot.planner.DEFAULT_PILOT_ROOT", pilot_root)
    monkeypatch.delenv("HEARTHPILOT_WORK_ROOT", raising=False)
    monkeypatch.delenv("HPC_RUNTIME", raising=False)

    # Before installation, default path reports bundle not ready
    pre = resolve_hearthpilot_paths(pilot_root=pilot_root, checkpoint="")
    assert pre["model_mode"] == "ensemble"
    assert pre["official_bundle_supported"] is True
    assert pre["official_bundle_ready"] is False

    # Install official bundle and resolve with empty checkpoint (default)
    download_and_install_official_bundle(project_root, pilot_root, urls_override=[zip_path.as_uri()])
    paths = resolve_hearthpilot_paths(pilot_root=pilot_root, checkpoint="")
    assert paths["model_mode"] == "ensemble"
    assert paths["official_bundle_ready"] is True
    assert paths["bundle_work_root"] == official_work_root_for_project(project_root)
    assert paths["bundle_tokenizer"] is not None and paths["bundle_tokenizer"].is_file()

    captured_cfg: dict = {}

    class FakeDecisionClient:
        def __init__(self, cfg, client_dir):
            captured_cfg["cfg"] = cfg
            captured_cfg["client_dir"] = client_dir
            self.ready_info = {"status": "ready", "device": "cpu"}

        def start(self):
            captured_cfg["started"] = True
            captured_cfg["work_root_env"] = os.environ.get("HEARTHPILOT_WORK_ROOT")

    fake_mod = MagicMock(DecisionClient=FakeDecisionClient)
    with patch.dict("sys.modules", {"decision_client": fake_mod}):
        client = HearthPilotPlanner.start_client(paths, device_override="cpu")
        assert client is not None

    cmd = captured_cfg["cfg"]["backend_command"]
    assert cmd[1].endswith("advisor_bridge.py")
    assert "--v7" in cmd
    assert "--ckpt" not in cmd
    assert "--tokenizer" in cmd
    assert captured_cfg["work_root_env"] == str(official_work_root_for_project(project_root))


def test_training_service_official_bundle_lifecycle_and_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    project_root = tmp_path / "proj"
    project_root.mkdir()
    pilot_root, zip_path, _ = _make_fake_pilot_and_zip(tmp_path)
    custom_pt = tmp_path / "custom.pt"
    custom_pt.write_bytes(b"custom-ckpt" * 200)

    saved_hp: dict[str, str] = {"pilot_root": str(pilot_root), "checkpoint": str(custom_pt)}

    monkeypatch.setattr("hpc_sim_pilot.planner.PROJECT_ROOT", project_root)
    monkeypatch.setattr("hpc_sim_pilot.planner.DEFAULT_PILOT_ROOT", pilot_root)
    monkeypatch.setattr("hpc_sim_pilot.training_service.PROJECT_ROOT", project_root)
    monkeypatch.setattr("hpc_sim_pilot.training_service.DEFAULT_PILOT_ROOT", pilot_root)
    monkeypatch.delenv("HEARTHPILOT_WORK_ROOT", raising=False)
    monkeypatch.delenv("HEARTHPILOT_CHECKPOINT", raising=False)
    monkeypatch.delenv("HPC_RUNTIME", raising=False)
    monkeypatch.setattr("hpc_operator.perception.config.hearthpilot_settings", lambda: {
        "pilot_root": saved_hp["pilot_root"],
        "checkpoint": saved_hp["checkpoint"],
        "device": "cpu",
        "dotnet_bin": "",
        "deck_file": "",
        "ev_rerank_top": 4,
        "ev_prior_lambda": 0.002,
    })

    def _save_hp(patch_dict: dict):
        saved_hp.update({k: str(v) for k, v in patch_dict.items()})
        return dict(saved_hp)

    monkeypatch.setattr("hpc_operator.perception.config.save_hearthpilot_settings", _save_hp)

    svc = HearthPilotTrainingService(project_root=project_root)

    st0 = svc.official_bundle_status()
    assert st0["supported"] is True and st0["ready"] is False and st0["is_active"] is False
    assert all(m["id"] != OFFICIAL_BUNDLE_MODEL_ID for m in svc.list_models())

    download_and_install_official_bundle(project_root, pilot_root, urls_override=[zip_path.as_uri()])
    models = svc.list_models()
    official_item = next((m for m in models if m["id"] == OFFICIAL_BUNDLE_MODEL_ID), None)
    assert official_item is not None
    assert official_item["is_official_ensemble"] is True
    assert official_item["trainable"] is False
    assert official_item["is_active_inference"] is False

    # Idle activation verifies SHA-256 and saves immediately without blocking on 8-model CPU spin-up
    with patch.object(HearthPilotPlanner, "start_client") as mock_start:
        act = svc.activate_inference_model(OFFICIAL_BUNDLE_MODEL_ID)
    assert act["ok"] is True
    assert saved_hp["checkpoint"] == OFFICIAL_BUNDLE_SENTINEL
    assert not mock_start.called
    assert act["official_bundle"]["is_active"] is True
    assert [m["id"] for m in act["models"] if m["is_active_inference"]] == [OFFICIAL_BUNDLE_MODEL_ID]

    with pytest.raises(RuntimeError, match="正在用于推理"):
        svc.delete_model(OFFICIAL_BUNDLE_MODEL_ID)
    with pytest.raises(ValueError, match="不支持重命名"):
        svc.rename_model(OFFICIAL_BUNDLE_MODEL_ID, "custom")
    with pytest.raises(ValueError, match="不支持导出"):
        svc.export_weight_file(OFFICIAL_BUNDLE_MODEL_ID)

    # Switch to custom checkpoint so official bundle can be deleted
    saved_hp["checkpoint"] = str(custom_pt)
    deleted = svc.delete_model(OFFICIAL_BUNDLE_MODEL_ID)
    assert deleted["ok"] is True
    assert deleted["official_bundle"]["ready"] is False
    assert all(m["id"] != OFFICIAL_BUNDLE_MODEL_ID for m in deleted["models"])


def test_rpc_official_bundle_routes():
    import sys

    desktop_dir = str(Path(__file__).resolve().parents[1] / "desktop")
    if desktop_dir not in sys.path:
        sys.path.insert(0, desktop_dir)
    from engine import rpc_server

    body, code = rpc_server.dispatch_request("GET", "/api/models/official/status")
    assert code == 200
    assert body["ok"] is True
    assert body["supported"] is True
    assert body["model_id"] == OFFICIAL_BUNDLE_MODEL_ID

    cancel_body, cancel_code = rpc_server.dispatch_request("POST", "/api/models/official/cancel")
    assert cancel_code == 200
    assert cancel_body["ok"] is True
    assert cancel_body["status"]["supported"] is True


def test_advisor_bridge_mps_safe_to_patch():
    import numpy as np
    import torch
    from hpc_sim_pilot.advisor_bridge import install_mps_safe_to_patch

    if not (getattr(torch.backends, "mps", None) and torch.backends.mps.is_available()):
        pytest.skip("MPS not available on this host")

    assert install_mps_safe_to_patch() is True
    tbl = torch.zeros((11128, 64), device="mps", dtype=torch.float32)
    for _ in range(40):
        tables = np.zeros((3, 8, 64), dtype=np.int32)
        tables[:, :, :8] = 5
        batch = {
            "card_gid": torch.from_numpy(tables[0]),
            "src_gid": torch.from_numpy(tables[1]),
            "tgt_gid": torch.from_numpy(tables[2]),
        }
        batch = {k: t.to("mps", non_blocking=True) for k, t in batch.items()}
        _trash = [np.full((3, 8, 64), -1506447333, dtype=np.int32) for _ in range(4)]
        out = tbl[batch["card_gid"]] + tbl[batch["src_gid"]] + tbl[batch["tgt_gid"]]
        assert float(out.sum().item()) == 0.0


def test_fast_card_cache_patch_shares_memory_persists_disk_and_restores_threads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """V622 card reader cache must share memory across identical readers, persist to disk,
    restore CPU threads cleanly, and handle CUDA BF16 tensors without NumPy dtype errors."""
    import sys
    import types
    import torch
    import torch.nn as nn
    from hpc_sim_pilot import advisor_bridge

    class _FakeCatalog:
        def __init__(self) -> None:
            self.rows = [[], [1, 2, 3, 4, 5], [1, 2], [1, 2, 3]]
            self.size = 3

        def bpe(self, indices):
            idxs = list(indices)
            max_len = max(len(self.rows[i]) for i in idxs)
            ids = torch.zeros((len(idxs), max_len), dtype=torch.long)
            mask = torch.zeros((len(idxs), max_len), dtype=torch.bool)
            for r, i in enumerate(idxs):
                row = self.rows[i]
                ids[r, : len(row)] = torch.tensor(row, dtype=torch.long)
                mask[r, : len(row)] = True
            return ids, mask

    encode_calls = [0]

    class _FakeReader(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.tok_emb = nn.Embedding(10, 4)
            nn.init.constant_(self.tok_emb.weight, 0.5)
            self.card_queries = nn.Parameter(torch.ones(1, 4))

        def forward(self, ids, mask):
            encode_calls[0] += 1
            embs = self.tok_emb(ids) * mask.unsqueeze(-1).to(self.tok_emb.weight.dtype)
            return embs.sum(dim=1, keepdim=True)

    class _FakeV622Model(nn.Module):
        kinds = ("ent",)

        def __init__(self) -> None:
            super().__init__()
            self.reader = _FakeReader()
            self.card_scale = nn.Parameter(torch.tensor(0.25))
            self.card_id_delta = None
            self.src_card_proj = nn.Linear(4, 4, bias=False)
            self.tgt_card_proj = nn.Linear(4, 4, bias=False)
            self.ent_codes = nn.Parameter(torch.ones(3, 4))
            self.ent_proj = nn.Linear(4, 4, bias=False)
            self.src_ent_proj = nn.Linear(4, 4, bias=False)
            self.tgt_ent_proj = nn.Linear(4, 4, bias=False)
            self._card_cache = None
            self._summary = None
            self._card_cache_sig = None
            self._freeze_reader_cache = False
            self._card_scaled = None
            self._src_scaled = None
            self._tgt_scaled = None
            self._ptr_cache = None

        @property
        def tok_emb(self):
            return self.reader.tok_emb

        def encode_card_bpe(self, ids, mask):
            return self.reader(ids, mask)

        def invalidate_card_cache(self):
            self._card_cache = None

        def build_card_cache(self, tokenizer, batch_size=256, allow_train=False):
            raise AssertionError("Original unpatched build_card_cache should not run in inference mode")

    fake_cat = _FakeCatalog()
    fake_model_v2 = types.ModuleType("v62.model_v2")
    fake_model_v2.V622Model = _FakeV622Model
    fake_model_v2.catalog = lambda _tok: fake_cat
    fake_v62 = types.ModuleType("v62")
    fake_v62.model_v2 = fake_model_v2

    monkeypatch.setitem(sys.modules, "v62", fake_v62)
    monkeypatch.setitem(sys.modules, "v62.model_v2", fake_model_v2)
    monkeypatch.setenv("HEARTHPILOT_WORK_ROOT", str(tmp_path))
    monkeypatch.delenv("HPC_DISABLE_CARD_CACHE", raising=False)
    advisor_bridge._READER_TABLE_MEM_CACHE.clear()

    prev_threads = torch.get_num_threads()
    torch.set_num_threads(1)
    before_threads = torch.get_num_threads()
    try:
        assert advisor_bridge.install_fast_card_cache_patch() is True

        m1 = _FakeV622Model().eval()
        m2 = _FakeV622Model().eval()
        # 1) Cold build computes once and writes shared 1-file disk cache
        m1.build_card_cache(object())
        assert encode_calls[0] >= 1
        assert torch.get_num_threads() == before_threads
        cache_files = list((tmp_path / ".hpc_card_cache").glob("v62_reader_*.pt"))
        assert len(cache_files) == 1

        # 2) Second model with identical reader hits L1 memory cache with 0 encode calls
        calls_after_m1 = encode_calls[0]
        m2.build_card_cache(object())
        assert encode_calls[0] == calls_after_m1
        assert torch.equal(m1._card_cache, m2._card_cache)

        # 3) Clearing L1 memory cache simulates a fresh process -> hits L2 disk cache
        advisor_bridge._READER_TABLE_MEM_CACHE.clear()
        m3 = _FakeV622Model().eval()
        m3.build_card_cache(object())
        assert encode_calls[0] == calls_after_m1
        assert torch.equal(m1._card_cache, m3._card_cache)

        # 4) CUDA BF16 models (torch.bfloat16) must hash and populate cleanly
        m_bf16 = _FakeV622Model().to(torch.bfloat16).eval()
        m_bf16.build_card_cache(object())
        assert m_bf16._card_cache.dtype == torch.bfloat16
        assert len(list((tmp_path / ".hpc_card_cache").glob("v62_reader_*.pt"))) == 2
    finally:
        torch.set_num_threads(prev_threads)
        advisor_bridge._READER_TABLE_MEM_CACHE.clear()
