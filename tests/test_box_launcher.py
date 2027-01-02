"""Process safety and readiness tests. No real Windows processes are opened."""

import ntpath
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import psutil
import pytest

from hpc_strategies.hsbox.box_api import box_processes, health, launcher

EXE = r"C:\炉石传说盒子\HSAng.exe"
BROWSER = r"C:\炉石传说盒子\browser.exe"
CEF_ARGS = ["--type=renderer", r"--log-file=C:\炉石传说盒子\debug.log"]


class Process:
    def __init__(self, pid, path, *, parent=999, session=1, args=()):
        self.pid = pid
        self.info = {"name": ntpath.basename(path)}
        self.path = path
        self.session = session
        self.parent = parent
        self.args = args

    def exe(self):
        return self.path

    def ppid(self):
        return self.parent

    def cmdline(self):
        return self.args


@pytest.fixture
def machine(monkeypatch):
    running = {}
    events = []
    clock = SimpleNamespace(now=0.0)

    def add(pid, path, **kwargs):
        running[pid] = Process(pid, path, **kwargs)
        return running[pid]

    def stop(handle, _code):
        events.append(("stop", handle.pid))
        del running[handle.pid]

    def spawn(exe, port):
        events.append(("spawn", port))
        add(100, exe)

    def sleep(seconds):
        clock.now += seconds

    api = SimpleNamespace(
        OpenProcess=Mock(side_effect=lambda _access, _inherit, pid: SimpleNamespace(pid=pid, Close=Mock())),
        TerminateProcess=Mock(side_effect=stop),
        error=OSError,
    )
    monkeypatch.setitem(sys.modules, "win32api", api)
    monkeypatch.setitem(sys.modules, "win32con", SimpleNamespace(PROCESS_TERMINATE=1, SYNCHRONIZE=2))
    monkeypatch.setitem(sys.modules, "win32event", SimpleNamespace(
        WAIT_OBJECT_0=0, WaitForSingleObject=lambda handle, _ms: int(handle.pid in running),
    ))
    monkeypatch.setattr(box_processes, "psutil", SimpleNamespace(
        process_iter=lambda _attrs: list(running.values()),
        Process=running.__getitem__,
        pid_exists=running.__contains__,
        AccessDenied=psutil.AccessDenied,
        NoSuchProcess=psutil.NoSuchProcess,
    ))
    monkeypatch.setattr(box_processes, "_session_id", lambda pid: running[pid].session if pid in running else 1)
    monkeypatch.setattr(launcher, "window_state", lambda pids: "running" if pids else "missing")

    def launch(mode="dom", **kwargs):
        options = dict(
            find_exe=lambda _: EXE, spawn=spawn, port_alive=lambda _: 100 in running,
            clock=lambda: clock.now, sleep=sleep, grace_timeout=0,
        )
        return launcher.launch_box_for_mode(mode, **(options | kwargs))

    return SimpleNamespace(add=add, events=events, api=api, running=running, clock=clock, launch=launch)


@pytest.mark.parametrize("mode, port", [("dom", 9222), ("ocr", None)])
def test_only_verified_box_orphans_are_reaped(machine, mode, port):
    m = machine
    m.add(1, BROWSER.upper(), args=CEF_ARGS)
    m.add(2, r"D:\浏览器\browser.exe", args=CEF_ARGS)
    m.add(3, r"C:\炉石传说盒子.old\browser.exe", args=CEF_ARGS)
    m.add(4, BROWSER, args=CEF_ARGS, session=2)
    m.add(5, BROWSER, args=CEF_ARGS, parent=2)
    m.add(6, BROWSER, args=["--type=renderer", r"--log-file=D:\其他\debug.log"])
    m.add(7, BROWSER, args=[CEF_ARGS[1]])
    m.add(8, BROWSER, args=CEF_ARGS, parent=0)
    m.add(9, r"D:\另一份盒子\HSAng.exe")
    m.add(10, EXE, session=2)
    m.add(11, r"C:\炉石传说盒子\HSAngUpdater.exe")
    m.add(12, BROWSER, args=CEF_ARGS).exe = Mock(side_effect=psutil.AccessDenied(12))
    result = m.launch(mode)
    assert result["action"] == "launched"
    assert m.events == [("stop", 1), ("spawn", port)]
    assert set(m.running) == set(range(2, 13)) | {100}


@pytest.mark.parametrize("mode", ["dom", "ocr"])
def test_restart_waits_for_main_then_only_reaps_its_cef_helpers(machine, mode):
    m = machine
    m.add(1, EXE)
    m.add(2, BROWSER, parent=1, args=CEF_ARGS)
    m.add(3, r"C:\other\browser.exe", parent=1, args=CEF_ARGS)
    m.add(4, r"C:\炉石传说盒子\other.exe", parent=1)
    m.add(5, BROWSER, parent=2, args=CEF_ARGS)
    result = m.launch(mode, force_restart=True)
    assert result["action"] == "restarted"
    assert m.events == [("stop", 1), ("stop", 2), ("stop", 5), ("spawn", 9222 if mode == "dom" else None)]
    assert set(m.running) == {3, 4, 100}


@pytest.mark.parametrize("has_main", [True, False])
def test_quit_box_cleans_up_owned_processes_without_relaunching(machine, monkeypatch, has_main):
    monkeypatch.setattr(launcher, "find_box_executable", lambda _: EXE)
    if has_main:
        machine.add(1, EXE)
    machine.add(2, BROWSER, parent=1, args=CEF_ARGS)
    machine.add(3, BROWSER, parent=2, args=CEF_ARGS)
    machine.add(4, r"D:\other\browser.exe", parent=1, args=CEF_ARGS)

    assert launcher.quit_box()["ok"]
    assert machine.events == ([("stop", 1)] if has_main else []) + [("stop", 2), ("stop", 3)]
    assert set(machine.running) == {4}


@pytest.mark.parametrize("path", [EXE, BROWSER])
def test_stop_timeout_never_spawns_a_second_copy(machine, path):
    machine.add(1, path, args=CEF_ARGS)
    machine.api.TerminateProcess.side_effect = None
    result = machine.launch(force_restart=True)
    assert not result["ok"] and result["action"] == "stop_timeout"
    machine.api.TerminateProcess.assert_called_once()
    assert not machine.events


def test_permission_denied_never_uses_a_wildcard_restart(machine):
    machine.add(1, BROWSER, args=CEF_ARGS).cmdline = Mock(side_effect=psutil.AccessDenied(1))
    result = machine.launch()
    assert result["need_elevation"] and not result["ok"]
    assert not machine.events


@pytest.mark.parametrize("race", ["pid_reused", "parent_returned", "new_main", "path_changed"])
def test_recheck_immediately_before_termination(machine, race):
    orphan = machine.add(1, BROWSER, args=CEF_ARGS)
    group = box_processes.BoxProcesses(EXE)
    assert group.orphans() == [orphan]
    if race == "pid_reused":
        machine.add(1, BROWSER, args=CEF_ARGS)
    elif race == "parent_returned":
        machine.add(999, EXE)
    elif race == "new_main":
        machine.add(88, EXE)
    else:
        orphan.path = r"D:\another\browser.exe"
    assert not group.stop(orphan, orphan=True, timeout=6)
    machine.api.TerminateProcess.assert_not_called()


def test_healthy_box_and_disabled_restart_do_not_clean_anything(machine):
    machine.add(1, EXE)
    machine.add(2, BROWSER, args=CEF_ARGS)
    assert machine.launch("ocr")["action"] == "already"
    assert machine.launch(port_alive=lambda _: True)["action"] == "already"
    assert machine.launch(restart_if_running=False)["action"] == "needs_restart"
    assert machine.launch(auto_start=False)["action"] == "skipped"
    assert not machine.events


def test_port_recovers_during_grace_period(machine):
    machine.add(1, EXE, args=["--remote-debugging-port=9222"])
    result = machine.launch(grace_timeout=6, port_alive=lambda _: machine.clock.now >= 6)
    assert result["action"] == "already"
    assert not machine.events


def test_second_launch_does_not_queue_another_restart(machine):
    with launcher._ENSURE_LOCK:
        assert machine.launch(force_restart=True)["action"] == "busy"
    assert not machine.events


def test_visible_window_probe_ignores_hidden_and_other_process_windows(monkeypatch):
    import ctypes

    windows = {10: (1, True), 11: (1, False), 12: (2, True)}
    is_hung = Mock(side_effect=lambda hwnd: hwnd == 10)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=SimpleNamespace(IsHungAppWindow=is_hung)),
                        raising=False)
    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(
        EnumWindows=lambda callback, arg: [callback(hwnd, arg) for hwnd in windows],
        IsWindowVisible=lambda hwnd: windows[hwnd][1],
        error=OSError,
    ))
    monkeypatch.setitem(sys.modules, "win32process", SimpleNamespace(
        GetWindowThreadProcessId=lambda hwnd: (0, windows[hwnd][0]),
    ))
    assert health.window_state({1}) == "hung"
    is_hung.assert_called_once_with(10)
    assert health.window_state({2}) == "running"
    assert health.window_state({3}) == "starting"
    assert health.window_state(set()) == "missing"


@pytest.mark.parametrize("mode", ["dom", "ocr"])
def test_persistently_hung_window_is_not_reported_as_port_timeout(machine, monkeypatch, mode):
    monkeypatch.setattr(launcher, "window_state", lambda pids: "hung")
    result = machine.launch(mode, port_alive=lambda _: False)
    assert result["action"] == "box_hung" and "无响应" in result["message"]
    assert not result["ok"] and machine.clock.now < 25
    assert 100 in machine.running  # Detection alone must not kill the newly launched box.


def test_transient_hang_can_recover_before_port_opens(machine, monkeypatch):
    monkeypatch.setattr(launcher, "window_state", lambda pids: "hung" if machine.clock.now < 13 else "running")
    result = machine.launch(port_alive=lambda _: machine.clock.now >= 14)
    assert result["ok"] and machine.clock.now == 14


def test_responsive_window_without_cdp_reports_port_timeout(machine):
    result = machine.launch(port_alive=lambda _: False, startup_timeout=4)
    assert result["action"] == "port_timeout" and "9222" in result["message"]
    assert machine.clock.now == 4


def test_box_exiting_during_startup_is_not_a_port_timeout(machine, monkeypatch):
    def window_state(pids):
        if pids:
            machine.running.clear()
            return "starting"
        return "missing"

    monkeypatch.setattr(launcher, "window_state", window_state)
    result = machine.launch(port_alive=lambda _: False, startup_timeout=2)
    assert result["action"] == "startup_exited"


def test_ocr_waits_for_visible_window(machine, monkeypatch):
    monkeypatch.setattr(launcher, "window_state", lambda pids: "starting" if machine.clock.now < 5 else "running")
    assert machine.launch("ocr")["ok"]
    assert machine.clock.now == 5


def test_box_runtime_status_reports_hung_window(machine, monkeypatch):
    machine.add(10, EXE)
    monkeypatch.setattr(launcher, "find_box_executable", lambda _exe="": EXE)
    monkeypatch.setattr(launcher, "_port_alive", lambda _port, timeout=0.25: True)
    monkeypatch.setattr(launcher, "window_state", lambda pids: "hung" if 10 in pids else "missing")
    st = launcher.box_runtime_status(port=9222, exe=EXE)
    assert st["running"] is True
    assert st["hung"] is True
    assert st["cdp_ready"] is True


def test_dom_launch_kills_hung_box_even_when_cdp_port_answers(machine, monkeypatch):
    machine.add(10, EXE)
    machine.add(11, BROWSER, parent=10, args=CEF_ARGS)
    monkeypatch.setattr(launcher, "window_state", lambda pids: "hung" if 10 in pids else "running")
    result = machine.launch("dom", port_alive=lambda _: True, restart_if_running=True)
    assert result["ok"] is True
    assert result["action"] == "restarted"
    assert ("stop", 10) in machine.events
    assert ("stop", 11) in machine.events
    assert ("spawn", 9222) in machine.events


def test_force_restart_reaps_secondary_main_process_spawned_before_exit(machine):
    machine.add(10, EXE)
    machine.add(11, BROWSER, parent=10, args=CEF_ARGS)
    orig_stop = machine.api.TerminateProcess.side_effect
    spawned_secondary = [False]

    def stop_with_secondary(handle, code):
        orig_stop(handle, code)
        if handle.pid == 10 and not spawned_secondary[0]:
            spawned_secondary[0] = True
            machine.add(12, EXE)

    machine.api.TerminateProcess.side_effect = stop_with_secondary
    result = machine.launch("dom", force_restart=True)
    assert result["ok"] is True
    assert result["action"] == "restarted"
    assert ("stop", 10) in machine.events
    assert ("stop", 12) in machine.events
    assert ("stop", 11) in machine.events
    assert ("spawn", 9222) in machine.events
