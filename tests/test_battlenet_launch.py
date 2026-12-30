from pathlib import Path

from hpc_operator.guardian import hs_restart


def test_launch_battlenet_uses_resolved_executable():
    opened = []
    fake_exe = Path(r"C:\Program Files (x86)\Battle.net\Battle.net Launcher.exe")
    res = hs_restart.launch_battlenet(
        find_exe=lambda _lr: fake_exe,
        opener=lambda p: opened.append(p),
    )
    assert res["ok"] is True
    assert opened == [str(fake_exe)]


def test_launch_battlenet_reports_clear_error_when_missing():
    res = hs_restart.launch_battlenet(find_exe=lambda _lr: None)
    assert res["ok"] is False
    assert "战网" in res["error"]


def test_launch_hearthstone_direct_passes_wtcg_exec_flag(monkeypatch):
    monkeypatch.setattr(hs_restart, "_IS_MACOS", False)
    spawned = []
    fake_exe = Path(r"C:\Program Files (x86)\Battle.net\Battle.net Launcher.exe")
    res = hs_restart.launch_hearthstone_direct(
        find_exe=lambda _lr: fake_exe,
        spawner=lambda cmd: spawned.append(cmd),
    )
    assert res["ok"] is True
    assert spawned == [[str(fake_exe), "--exec=launch WTCG"]]


def test_launch_hearthstone_direct_falls_back_to_protocol_when_exe_missing(monkeypatch):
    monkeypatch.setattr(hs_restart, "_IS_MACOS", False)
    opened = []
    res = hs_restart.launch_hearthstone_direct(
        find_exe=lambda _lr: None,
        opener=lambda target: opened.append(target),
    )
    assert res["ok"] is True
    assert opened == ["battlenet://WTCG"]


def test_launch_hearthstone_direct_macos_invokes_battlenet_exec_flag(monkeypatch):
    monkeypatch.setattr(hs_restart, "_IS_MACOS", True)
    spawned = []
    fake_app = Path("/Applications/Battle.net.app")
    res = hs_restart.launch_hearthstone_direct(
        find_exe=lambda _lr: fake_app,
        spawner=lambda cmd: spawned.append(cmd),
    )
    assert res["ok"] is True
    assert spawned == [[str(fake_app / "Contents" / "MacOS" / "Battle.net"), "--exec=launch WTCG"]]


def test_launch_hearthstone_direct_macos_falls_back_to_open_url_when_bnet_missing(monkeypatch):
    monkeypatch.setattr(hs_restart, "_IS_MACOS", True)
    spawned = []
    res = hs_restart.launch_hearthstone_direct(
        find_exe=lambda _lr: None,
        spawner=lambda cmd: spawned.append(cmd),
    )
    assert res["ok"] is True
    assert spawned == [["open", "battlenet://WTCG"]]


def test_followup_launch_retriggers_hearthstone_after_cold_battlenet_becomes_ready():
    """When Battle.net cold-starts and drops the initial `--exec=launch WTCG`, follow-up auto-retriggers once Battle.net is ready."""
    clock = [0.0]
    bnet_ready = [False]
    hs_running = [False]
    retried_calls: list[tuple[str, bool]] = []

    def fake_sleep(dt: float) -> None:
        clock[0] += dt
        # Battle.net finishes booting at t=4s
        if clock[0] >= 4.0:
            bnet_ready[0] = True

    def fake_direct(log_root: str, *, prefer_client_exe: bool = False) -> dict:
        retried_calls.append((log_root, prefer_client_exe))
        # Second dispatch once Battle.net is warm successfully starts Hearthstone!
        hs_running[0] = True
        return {"ok": True}

    res = hs_restart.followup_launch_hearthstone_when_battlenet_ready(
        log_root="C:/HS/Logs",
        is_hs_running=lambda: hs_running[0],
        hs_window_ready=lambda: False,
        bnet_window_ready=lambda: bnet_ready[0],
        launch_direct=fake_direct,
        timeout=30.0,
        settle_after_bnet=2.0,
        retry_interval=5.0,
        max_retries=3,
        poll_interval=1.0,
        sleeper=fake_sleep,
        monotonic=lambda: clock[0],
    )
    assert res["ok"] is True
    assert res["retries"] == 1
    assert retried_calls == [("C:/HS/Logs", True)]


def test_followup_launch_skips_retry_when_hearthstone_already_started():
    """If warm Battle.net already launched Hearthstone on the first click, follow-up exits with 0 retries."""
    clock = [0.0]
    retried_calls: list[str] = []

    def fake_sleep(dt: float) -> None:
        clock[0] += dt

    res = hs_restart.followup_launch_hearthstone_when_battlenet_ready(
        log_root="C:/HS/Logs",
        is_hs_running=lambda: clock[0] >= 3.0,
        hs_window_ready=lambda: False,
        bnet_window_ready=lambda: True,
        launch_direct=lambda lr, **_kw: retried_calls.append(lr) or {"ok": True},
        timeout=20.0,
        settle_after_bnet=2.5,
        warm_grace=6.0,
        poll_interval=1.0,
        sleeper=fake_sleep,
        monotonic=lambda: clock[0],
    )
    assert res["ok"] is True
    assert res["retries"] == 0
    assert retried_calls == []


def test_followup_launch_fallback_and_alternates_client_and_launcher(tmp_path, monkeypatch):
    """When Battle.net stays in tray (no matching hwnd), fallback triggers retries alternating client/launcher exe."""
    monkeypatch.setattr(hs_restart, "_IS_MACOS", False)
    clock = [0.0]
    hs_running = [False]
    retried_calls: list[tuple[str, bool]] = []

    def fake_sleep(dt: float) -> None:
        clock[0] += dt

    def fake_direct(log_root: str, *, prefer_client_exe: bool = False) -> dict:
        retried_calls.append((log_root, prefer_client_exe))
        if len(retried_calls) >= 2:
            hs_running[0] = True
        return {"ok": True}

    res = hs_restart.followup_launch_hearthstone_when_battlenet_ready(
        log_root="C:/HS/Logs",
        is_hs_running=lambda: hs_running[0],
        hs_window_ready=lambda: False,
        bnet_window_ready=lambda: False,
        launch_direct=fake_direct,
        timeout=35.0,
        bnet_ready_fallback=10.0,
        retry_interval=5.0,
        max_retries=3,
        poll_interval=1.0,
        sleeper=fake_sleep,
        monotonic=lambda: clock[0],
    )
    assert res["ok"] is True
    assert res["retries"] == 2
    assert retried_calls == [("C:/HS/Logs", True), ("C:/HS/Logs", False)]


def test_launch_hearthstone_direct_prefers_client_exe_when_requested(tmp_path, monkeypatch):
    monkeypatch.setattr(hs_restart, "_IS_MACOS", False)
    launcher = tmp_path / "Battle.net Launcher.exe"
    client = tmp_path / "Battle.net.exe"
    launcher.write_bytes(b"")
    client.write_bytes(b"")
    spawned = []
    res = hs_restart.launch_hearthstone_direct(
        find_exe=lambda _lr: launcher,
        spawner=lambda cmd: spawned.append(cmd),
        prefer_client_exe=True,
    )
    assert res["ok"] is True
    assert spawned == [[str(client), "--exec=launch WTCG"]]


def test_followup_launch_default_probe_does_not_raise_name_error(monkeypatch):
    """Calling followup_launch_hearthstone_when_battlenet_ready without custom is_hs_running must use _process_running."""
    monkeypatch.setattr(hs_restart, "_process_running", lambda: True)
    res = hs_restart.followup_launch_hearthstone_when_battlenet_ready(
        log_root="C:/HS/Logs",
        hs_window_ready=lambda: False,
        bnet_window_ready=lambda: True,
        timeout=5.0,
        poll_interval=0.1,
    )
    assert res["ok"] is True
    assert res["retries"] == 0


