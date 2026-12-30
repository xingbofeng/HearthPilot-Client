"""Pure-stdlib MCP JSON-RPC 2.0 stdio server (`hpc mcp`).

Supports both standard MCP `2024-11-05` / `2025-03-26` newline-delimited JSON-RPC 2.0
and legacy `Content-Length` header framing automatically, with strict fd-1 isolation
so stray `print()` calls from child dependencies never corrupt the protocol stream.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys
import threading
from typing import Any, BinaryIO, Optional

from hpc_protocol import PROTOCOL_SCHEMA_VERSION

from .tools import HpcMcpToolset

SUPPORTED_MCP_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")


def _read_mcp_message(in_stream: BinaryIO) -> tuple[Optional[dict[str, Any]], str]:
    """Read next JSON-RPC message; returns `(msg_dict_or_None, framing_mode)`."""
    while True:
        first_line = in_stream.readline()
        if not first_line:
            return None, "jsonl"
        stripped = first_line.strip().lstrip(b"\xef\xbb\xbf")
        if not stripped:
            continue
        if stripped.lower().startswith(b"content-length:"):
            _, _, val = stripped.partition(b":")
            content_len = int(val.strip())
            # Drain remaining HTTP-style headers until blank line
            while True:
                hdr = in_stream.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = in_stream.read(content_len)
            if not body:
                return None, "content-length"
            return json.loads(body.decode("utf-8", errors="replace")), "content-length"

        return json.loads(stripped.decode("utf-8", errors="replace")), "jsonl"


def handle_mcp_jsonrpc_message(
    msg: dict[str, Any],
    toolset: HpcMcpToolset,
) -> Optional[dict[str, Any]]:
    """Process one MCP JSON-RPC 2.0 message; return response dict or `None` for notifications."""
    method = str(msg.get("method") or "")
    has_id = "id" in msg
    req_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if not has_id or method.startswith("notifications/"):
        return None

    if method == "initialize":
        client_ver = str(params.get("protocolVersion") or "").strip()
        negotiated = (
            client_ver
            if client_ver in SUPPORTED_MCP_PROTOCOL_VERSIONS
            else SUPPORTED_MCP_PROTOCOL_VERSIONS[1]
        )
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {"listChanged": False},
                },
                "serverInfo": {
                    "name": "hearthpilot-client-mcp",
                    "version": PROTOCOL_SCHEMA_VERSION,
                },
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": toolset.list_tools()},
        }

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}

    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        result_dict = toolset.call_tool(tool_name, tool_args)
        is_err = not bool(result_dict.get("ok", True))
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(result_dict, ensure_ascii=False, indent=2),
                    }
                ],
                "structuredContent": result_dict,
                "isError": is_err,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_mcp_stdio_server(*, toolset: Optional[HpcMcpToolset] = None) -> int:
    """Run the fd-isolated MCP JSON-RPC 2.0 server over stdin/stdout."""
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    if os.name == "nt":
        try:
            import msvcrt

            msvcrt.setmode(proto_fd, os.O_BINARY)
            msvcrt.setmode(0, os.O_BINARY)
        except OSError:
            pass
    proto_out = os.fdopen(proto_fd, "wb", buffering=0)
    sys.stdout = sys.stderr
    write_lock = threading.Lock()

    fh_sec_raw = os.environ.get("HPC_MCP_FAULTHANDLER_SEC", "").strip()
    if fh_sec_raw:
        try:
            import faulthandler

            fh_sec = float(fh_sec_raw)
            if fh_sec > 0:
                faulthandler.dump_traceback_later(fh_sec, repeat=True, file=sys.stderr)
        except Exception:
            pass

    active_toolset = toolset or HpcMcpToolset()
    pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="hpc-mcp")

    def _write_response(resp: dict[str, Any], framing: str) -> None:
        body = json.dumps(resp, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if framing == "content-length":
            frame = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body
        else:
            frame = body + b"\n"
        with write_lock:
            proto_out.write(frame)
            proto_out.flush()

    def _dispatch(msg: dict[str, Any], framing: str) -> None:
        try:
            resp = handle_mcp_jsonrpc_message(msg, active_toolset)
            if resp is not None:
                _write_response(resp, framing)
        except Exception as exc:
            if "id" in msg:
                _write_response(
                    {
                        "jsonrpc": "2.0",
                        "id": msg.get("id"),
                        "error": {"code": -32603, "message": str(exc)},
                    },
                    framing,
                )

    in_buf = sys.stdin.buffer
    interrupted = False
    try:
        while True:
            try:
                msg, framing = _read_mcp_message(in_buf)
            except json.JSONDecodeError as exc:
                _write_response(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Parse error: {exc}"},
                    },
                    "jsonl",
                )
                continue
            if msg is None:
                break
            if not isinstance(msg, dict):
                continue
            pool.submit(_dispatch, msg, framing)
    except KeyboardInterrupt:
        interrupted = True
    finally:
        pool.shutdown(wait=not interrupted, cancel_futures=interrupted)
    return 0
