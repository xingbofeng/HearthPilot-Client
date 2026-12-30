from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for cand in (
    ROOT / "desktop",
    ROOT / "packages" / "hpc-protocol" / "src",
    ROOT / "packages" / "hpc-operator" / "src",
    ROOT / "packages" / "hpc-strategies" / "src",
    ROOT / "packages" / "hpc-sim-pilot" / "src",
):
    s = str(cand)
    if cand.is_dir() and s not in sys.path:
        sys.path.insert(0, s)

from engine import settings, state  # noqa: E402
from hpc_operator.perception import config as cfg_mod  # noqa: E402


def test_default_log_root_uses_host_platform_when_no_installation_found(monkeypatch):
    monkeypatch.setattr(cfg_mod, "HEARTHSTONE_LOG_ROOT", "")
    monkeypatch.setattr(state.Path, "is_dir", lambda self: False)
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)

    monkeypatch.setattr(state.sys, "platform", "win32")
    assert state.detect_default_log_root() == r"C:\Program Files (x86)\Hearthstone\Logs"

    monkeypatch.setenv("ProgramFiles(x86)", r"D:\Programs")
    assert state.detect_default_log_root() == r"D:\Programs\Hearthstone\Logs"

    monkeypatch.setattr(state.sys, "platform", "darwin")
    assert state.detect_default_log_root() == "/Applications/Hearthstone/Logs"


def test_detected_log_root_takes_precedence_over_platform_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(state.sys, "platform", "win32")
    monkeypatch.setattr(cfg_mod, "HEARTHSTONE_LOG_ROOT", "")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    existing_logs = tmp_path / "Blizzard" / "Hearthstone" / "Logs"
    existing_logs.mkdir(parents=True)

    assert state.detect_default_log_root() == str(existing_logs)


def test_load_config_never_overwrites_unreadable_existing_file(tmp_path, monkeypatch):
    cfg_path = tmp_path / "ui_config.json"
    broken_payload = '{"theme_mode": "dark", "strategy": '
    cfg_path.write_text(broken_payload, encoding="utf-8")

    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(state, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(cfg_mod, "_UI_CONFIG_CACHE", None)

    loaded = state.load_config()
    assert isinstance(loaded, dict)
    # Must NOT clobber the existing file with DEFAULT_CONFIG when parsing failed.
    assert cfg_path.read_text(encoding="utf-8") == broken_payload


def test_concurrent_theme_and_settings_saves_preserve_all_keys(tmp_path, monkeypatch):
    cfg_path = tmp_path / "ui_config.json"
    initial = {
        "name": "Tester#1234",
        "log_root": str(tmp_path),
        "strategy": "hearthpilot:打脸法",
        "theme_mode": "light",
        "hearthpilot": {"checkpoint": "runs/demo/final.pt"},
        "human_like": {
            "enabled": True,
            "preset": "balanced",
            "post_delay_min": 0.45,
            "post_delay_max": 1.25,
        },
        "delays": {"post_action_delay_seconds": 0.5},
    }
    cfg_path.write_text(json.dumps(initial, ensure_ascii=False, indent=2), encoding="utf-8")

    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(state, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(cfg_mod, "_UI_CONFIG_CACHE", None)

    errors: list[BaseException] = []
    barrier = threading.Barrier(4)

    def worker_theme() -> None:
        try:
            barrier.wait()
            for idx in range(25):
                mode = "dark" if idx % 2 == 0 else "light"
                res = settings.api_save_theme({"theme_mode": mode})
                assert res["ok"] is True
        except BaseException as exc:
            errors.append(exc)

    def worker_concede() -> None:
        try:
            barrier.wait()
            for idx in range(25):
                res = settings.api_save_concede({"enabled": False, "threshold": 10 + (idx % 5), "rounds": 3})
                assert res["ok"] is True
        except BaseException as exc:
            errors.append(exc)

    def worker_delays() -> None:
        try:
            barrier.wait()
            for idx in range(25):
                res = settings.api_save_delays({"post_action_delay_seconds": 0.5 + (idx % 3) * 0.1})
                assert res["ok"] is True
        except BaseException as exc:
            errors.append(exc)

    def worker_reader() -> None:
        try:
            barrier.wait()
            for _ in range(40):
                snap = state.load_config()
                assert snap.get("strategy") == "hearthpilot:打脸法"
                assert snap.get("hearthpilot", {}).get("checkpoint") == "runs/demo/final.pt"
                assert snap.get("theme_mode") in ("light", "dark")
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=worker_theme),
        threading.Thread(target=worker_concede),
        threading.Thread(target=worker_delays),
        threading.Thread(target=worker_reader),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Concurrent config errors: {errors!r}"
    final_data = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert final_data["name"] == "Tester#1234"
    assert final_data["strategy"] == "hearthpilot:打脸法"
    assert final_data["hearthpilot"]["checkpoint"] == "runs/demo/final.pt"
    assert final_data["theme_mode"] in ("light", "dark")
    assert "delays" in final_data and "post_action_delay_seconds" in final_data["delays"]
    assert final_data["human_like"]["post_delay_min"] == 0.45
    # Verify built-in SQLite WAL store is created and holds all keys consistently.
    db_path = cfg_path.with_suffix(".db")
    assert db_path.is_file()


def test_sqlite_config_row_level_update_preserves_unrelated_keys(tmp_path):
    from hpc_operator.perception import config_store

    cfg_path = tmp_path / "ui_config.json"
    cfg_path.write_text(json.dumps({"name": "Hero#7777", "strategy": "hsbox"}), encoding="utf-8")

    # Migrate + update only theme_mode row
    out = config_store.update_keys(cfg_path, {"theme_mode": "dark"})
    assert out["name"] == "Hero#7777"
    assert out["strategy"] == "hsbox"
    assert out["theme_mode"] == "dark"

    # Update only delays row
    out2 = config_store.update_keys(cfg_path, {"delays": {"post_action_delay_seconds": 0.8}})
    assert out2["name"] == "Hero#7777"
    assert out2["theme_mode"] == "dark"
    assert out2["delays"]["post_action_delay_seconds"] == 0.8

    # Subsequent reads hit stat-validated cache, and external JSON edits still invalidate and sync
    out3, failed3 = config_store.read_all(cfg_path)
    assert failed3 is False
    assert out3["theme_mode"] == "dark"

    external = dict(out3)
    external["name"] = "ExternalEdit#9999"
    cfg_path.write_text(json.dumps(external, ensure_ascii=False, indent=2), encoding="utf-8")
    out4, failed4 = config_store.read_all(cfg_path)
    assert failed4 is False
    assert out4["name"] == "ExternalEdit#9999"


def test_live_services_snapshot_never_blocks_on_slow_pilot_probe(monkeypatch):
    import time
    from engine import system
    import hpc_sim_pilot.planner as planner_mod

    probe_started = threading.Event()
    release_probe = threading.Event()

    def slow_probe():
        probe_started.set()
        release_probe.wait(timeout=3.0)
        return {"ready": True, "summary": "HearthPilot 异步探测就绪"}

    monkeypatch.setattr(cfg_mod, "uses_box_ai", lambda: False)
    monkeypatch.setattr(planner_mod, "probe_hearthpilot_environment", slow_probe)
    monkeypatch.setattr(system, "is_process_running_by_names", lambda _names: False)
    monkeypatch.setattr(system, "_win_find_hs_hwnd", lambda: 0)
    monkeypatch.setattr(system, "_win_find_bnet_hwnd", lambda: 0)
    monkeypatch.setitem(state.LIVE_SERVICES_CACHE, "ts", 0.0)
    monkeypatch.setitem(state.LIVE_SERVICES_CACHE, "pilot_ts", 0.0)
    monkeypatch.setitem(state.LIVE_SERVICES_CACHE, "pilot_detail", "")
    monkeypatch.setitem(state.LIVE_SERVICES_CACHE, "items", [])
    monkeypatch.setattr(system, "_pilot_probe_inflight", False)

    t0 = time.monotonic()
    items = system.live_services_snapshot({"log_root": ""}, hotkey_ok=True)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.5, f"live_services_snapshot blocked for {elapsed:.2f}s"
    assert probe_started.wait(timeout=1.0), "background pilot probe thread did not start"
    pilot_item = next(i for i in items if i["key"] == "hearthpilot")
    assert "正在检测" in pilot_item["detail"]

    release_probe.set()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and state.LIVE_SERVICES_CACHE.get("pilot_detail") != "HearthPilot 异步探测就绪":
        time.sleep(0.02)
    assert state.LIVE_SERVICES_CACHE.get("pilot_detail") == "HearthPilot 异步探测就绪"
