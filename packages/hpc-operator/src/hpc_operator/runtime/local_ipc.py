"""Portless owner-only local IPC (`AF_UNIX` `0600` on macOS / Named Pipe on Windows).

Allows external `hpc mcp` stdio processes (launched by Claude Code, Codex, Cursor, or
Antigravity) to communicate with a running Electron desktop engine (`rpc_server.py`)
with ZERO TCP/UDP network ports bound.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from hpc_protocol import ProtocolActionError

from hpc_operator.paths import resolve_runtime_dir

MAX_IPC_FRAME_BYTES = 8 * 1024 * 1024


def resolve_private_ipc_endpoint(runtime_dir: Optional[Path] = None) -> tuple[str, str]:
    """Return `(family, address)` for owner-only local IPC without exceeding macOS 104-byte `sun_path`."""
    rt = (Path(runtime_dir) if runtime_dir is not None else resolve_runtime_dir()).resolve()
    ws_hash = hashlib.sha256(str(rt).encode("utf-8")).hexdigest()[:16]

    if os.name == "nt":
        user = (os.environ.get("USERNAME") or "user").strip()
        user_tag = hashlib.sha256(user.encode("utf-8")).hexdigest()[:10]
        pipe_name = rf"\\.\pipe\hpc-engine-{user_tag}-{ws_hash}"
        return "AF_PIPE", pipe_name

    uid = os.getuid()
    posix_tmp = Path("/tmp").resolve() if Path("/tmp").is_dir() else Path(tempfile.gettempdir()).resolve()
    base_dir = posix_tmp / f"hpc-ipc-{uid}"
    base_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = base_dir.lstat()
    if stat.S_ISLNK(st.st_mode) or st.st_uid != uid:
        raise PermissionError(f"不安全的本地 IPC 目录归属或符号链接: {base_dir}")
    os.chmod(base_dir, 0o700)
    sock_path = base_dir / f"eng-{ws_hash}.sock"
    return "AF_UNIX", str(sock_path)


class LocalEngineIpcServer:
    """Background private IPC listener multiplexing onto `rpc_server.dispatch_request`."""

    def __init__(
        self,
        dispatcher: Callable[[str, str, Optional[dict[str, Any]], Optional[dict[str, Any]]], tuple[dict[str, Any], int]],
        *,
        runtime_dir: Optional[Path] = None,
    ) -> None:
        self._dispatcher = dispatcher
        self._runtime_dir = runtime_dir
        self.family, self.address = resolve_private_ipc_endpoint(runtime_dir)
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._unix_sock: Optional[socket.socket] = None
        self._pipe_listener: Any = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        if self.family == "AF_UNIX":
            self._start_unix()
        else:
            self._start_windows_pipe()

    def _start_unix(self) -> None:
        sock_file = Path(self.address)
        if sock_file.exists():
            # Probe whether another live engine owns this socket before unlinking
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            probe.settimeout(0.3)
            try:
                probe.connect(self.address)
                probe.close()
                # Another live engine already listening for this workspace
                return
            except OSError:
                try:
                    probe.close()
                except Exception:
                    pass
                try:
                    sock_file.unlink(missing_ok=True)
                except OSError:
                    pass

        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)
        try:
            srv.bind(self.address)
        finally:
            os.umask(old_umask)
        os.chmod(self.address, 0o600)
        srv.listen(16)
        srv.settimeout(0.5)
        self._unix_sock = srv
        self._thread = threading.Thread(
            target=self._unix_accept_loop,
            name="hpc-local-ipc-unix",
            daemon=True,
        )
        self._thread.start()

    def _unix_accept_loop(self) -> None:
        srv = self._unix_sock
        if srv is None:
            return
        while not self._stop_event.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(
                target=self._handle_unix_client,
                args=(conn,),
                name="hpc-local-ipc-conn",
                daemon=True,
            ).start()

    def _handle_unix_client(self, conn: socket.socket) -> None:
        conn.settimeout(30.0)
        try:
            buf = bytearray()
            while len(buf) <= MAX_IPC_FRAME_BYTES:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                nl_idx = buf.find(b"\n")
                if nl_idx >= 0:
                    raw_line = bytes(buf[:nl_idx]).decode("utf-8", errors="replace").strip()
                    resp = self._process_raw_request(raw_line)
                    payload = (json.dumps(resp, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                    conn.sendall(payload)
                    break
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _start_windows_pipe(self) -> None:
        from multiprocessing.connection import Listener

        self._pipe_listener = Listener(self.address, family="AF_PIPE")
        self._thread = threading.Thread(
            target=self._pipe_accept_loop,
            name="hpc-local-ipc-pipe",
            daemon=True,
        )
        self._thread.start()

    def _pipe_accept_loop(self) -> None:
        listener = self._pipe_listener
        if listener is None:
            return
        while not self._stop_event.is_set():
            try:
                conn = listener.accept()
            except (OSError, EOFError, ValueError):
                break
            if self._stop_event.is_set():
                try:
                    conn.close()
                except Exception:
                    pass
                break
            threading.Thread(
                target=self._handle_pipe_client,
                args=(conn,),
                name="hpc-local-ipc-pipe-conn",
                daemon=True,
            ).start()

    def _handle_pipe_client(self, conn: Any) -> None:
        try:
            if not conn.poll(5.0):
                return
            raw_bytes = conn.recv_bytes(MAX_IPC_FRAME_BYTES)
            raw_line = raw_bytes.decode("utf-8", errors="replace").strip()
            if not raw_line:
                return
            resp = self._process_raw_request(raw_line)
            out_bytes = json.dumps(resp, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            conn.send_bytes(out_bytes)
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _process_raw_request(self, raw_line: str) -> dict[str, Any]:
        req_id: Any = None
        try:
            req = json.loads(raw_line)
            if not isinstance(req, dict):
                return {"id": None, "ok": False, "status": 400, "data": {"ok": False, "error": "Invalid frame"}}
            req_id = req.get("id")
            data, status = self._dispatcher(
                str(req.get("method") or "GET"),
                str(req.get("path") or ""),
                req.get("query") if isinstance(req.get("query"), dict) else None,
                req.get("body") if isinstance(req.get("body"), dict) else None,
            )
            return {"id": req_id, "ok": int(status) < 400, "status": int(status), "data": data}
        except Exception as exc:
            return {
                "id": req_id,
                "ok": False,
                "status": 500,
                "data": {"ok": False, "error_code": "PLUGIN_ERROR", "error": str(exc)},
            }

    def close(self) -> None:
        self._stop_event.set()
        if self._unix_sock is not None:
            try:
                self._unix_sock.close()
            except Exception:
                pass
            self._unix_sock = None
            try:
                Path(self.address).unlink(missing_ok=True)
            except OSError:
                pass
        if self._pipe_listener is not None:
            listener = self._pipe_listener
            self._pipe_listener = None
            thread = self._thread
            # Unblock PipeListener.accept() waiting in ConnectNamedPipe on Windows so no
            # zombie pipe handle lingers after close().
            if thread is not None and thread.is_alive():
                def _wake_pipe() -> None:
                    try:
                        conn = _connect_windows_pipe_bounded(self.address, timeout_sec=0.4)
                        if conn is not None:
                            conn.close()
                    except Exception:
                        pass

                wake_t = threading.Thread(target=_wake_pipe, name="hpc-local-ipc-wake", daemon=True)
                wake_t.start()
                thread.join(timeout=1.5)
                wake_t.join(timeout=0.5)
            try:
                listener.close()
            except Exception:
                pass


def _connect_windows_pipe_bounded(address: str, *, timeout_sec: float = 1.5) -> Any:
    """Connect to a Windows Named Pipe with a strict wall-clock deadline (never blocking 20s)."""
    import _winapi
    from multiprocessing.connection import PipeConnection

    deadline = time.monotonic() + max(0.1, float(timeout_sec))
    while True:
        rem_ms = int(max(50.0, min(300.0, (deadline - time.monotonic()) * 1000.0)))
        try:
            _winapi.WaitNamedPipe(address, rem_ms)
            h = _winapi.CreateFile(
                address,
                _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
                0,
                _winapi.NULL,
                _winapi.OPEN_EXISTING,
                _winapi.FILE_FLAG_OVERLAPPED,
                _winapi.NULL,
            )
            _winapi.SetNamedPipeHandleState(h, _winapi.PIPE_READMODE_MESSAGE, None, None)
            return PipeConnection(h)
        except OSError as exc:
            err = getattr(exc, "winerror", 0)
            if err in (_winapi.ERROR_SEM_TIMEOUT, _winapi.ERROR_PIPE_BUSY) and time.monotonic() < deadline:
                time.sleep(0.02)
                continue
            return None


class LocalEngineIpcClient:
    """Client used by `hpc mcp` to talk to a live desktop engine if running."""

    def __init__(self, *, runtime_dir: Optional[Path] = None) -> None:
        self._runtime_dir = runtime_dir
        self.family, self.address = resolve_private_ipc_endpoint(runtime_dir)

    def request_optional(
        self,
        method: str,
        path: str,
        *,
        query: Optional[dict[str, Any]] = None,
        body: Optional[dict[str, Any]] = None,
        timeout_sec: float = 5.0,
    ) -> Optional[dict[str, Any]]:
        """Send one IPC request; return `None` if the desktop engine is offline."""
        frame = {
            "id": "ipc-1",
            "method": method.upper(),
            "path": path,
            "query": query or {},
            "body": body or {},
        }
        if self.family == "AF_UNIX":
            sock_path = Path(self.address)
            if not sock_path.exists():
                return None
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(max(0.2, float(timeout_sec)))
            try:
                sock.connect(self.address)
                raw = (json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                sock.sendall(raw)
                buf = bytearray()
                while len(buf) <= MAX_IPC_FRAME_BYTES:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    nl = buf.find(b"\n")
                    if nl >= 0:
                        return json.loads(bytes(buf[:nl]).decode("utf-8", errors="replace"))
                if buf:
                    return json.loads(bytes(buf).decode("utf-8", errors="replace"))
                return None
            except (FileNotFoundError, ConnectionRefusedError, socket.timeout, OSError):
                return None
            finally:
                try:
                    sock.close()
                except Exception:
                    pass
        else:
            conn = _connect_windows_pipe_bounded(self.address, timeout_sec=min(float(timeout_sec), 2.0))
            if conn is None:
                return None
            try:
                raw = json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                conn.send_bytes(raw)
                if not conn.poll(max(0.2, float(timeout_sec))):
                    return None
                resp_bytes = conn.recv_bytes(MAX_IPC_FRAME_BYTES)
                return json.loads(resp_bytes.decode("utf-8", errors="replace"))
            except (OSError, EOFError):
                return None
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

    def request_online(
        self,
        method: str,
        path: str,
        *,
        query: Optional[dict[str, Any]] = None,
        body: Optional[dict[str, Any]] = None,
        timeout_sec: float = 5.0,
    ) -> dict[str, Any]:
        """Send one IPC request to a required live desktop engine, raising `ENGINE_OFFLINE` if absent."""
        resp = self.request_optional(
            method,
            path,
            query=query,
            body=body,
            timeout_sec=timeout_sec,
        )
        if resp is None:
            raise ProtocolActionError(
                "ENGINE_OFFLINE",
                "桌面客户端未运行（本地私有 IPC 通道未就绪），请先启动 HearthPilot-Client 桌面端。",
            )
        data = resp.get("data")
        if isinstance(data, dict):
            if not data.get("ok", True) and data.get("error_code"):
                code = str(data["error_code"])
                err_msg = str(data.get("error") or code)
                extra = {k: v for k, v in data.items() if k not in ("ok", "error_code", "error")}
                raise ProtocolActionError(code, err_msg, details=extra)  # type: ignore[arg-type]
            return data
        return {"ok": bool(resp.get("ok")), "data": data}
