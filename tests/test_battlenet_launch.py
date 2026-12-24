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
