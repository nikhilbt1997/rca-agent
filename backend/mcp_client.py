"""
MCP filesystem client.
We run @modelcontextprotocol/server-filesystem as a subprocess
and communicate over stdio to fetch reference docs.

This gives us real MCP integration — the agent calls get_doc()
which goes through the MCP protocol to read files from docs/.
"""
import asyncio
import json
import subprocess
import sys
from pathlib import Path

DOCS_DIR = str(Path(__file__).parent.parent / "docs")

# Cache so we don't relaunch the process per call
_mcp_process: subprocess.Popen | None = None
_request_id = 0


def _next_id() -> int:
    global _request_id
    _request_id += 1
    return _request_id


def _send(proc: subprocess.Popen, payload: dict) -> dict:
    """Send a JSON-RPC message and read the response."""
    line = json.dumps(payload) + "\n"
    proc.stdin.write(line.encode())
    proc.stdin.flush()
    # Read lines until we get a result or error (skip notifications)
    while True:
        raw = proc.stdout.readline()
        if not raw:
            raise RuntimeError("MCP process closed stdout")
        try:
            msg = json.loads(raw.decode())
        except json.JSONDecodeError:
            continue
        if "id" in msg and msg["id"] == payload.get("id"):
            return msg


def _get_or_start_process() -> subprocess.Popen:
    global _mcp_process
    if _mcp_process is None or _mcp_process.poll() is not None:
        _mcp_process = subprocess.Popen(
            ["npx", "-y", "@modelcontextprotocol/server-filesystem", DOCS_DIR],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        # MCP initialize handshake
        req_id = _next_id()
        _send(_mcp_process, {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "rca-agent", "version": "1.0.0"},
            },
        })
        # Send initialized notification
        _mcp_process.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode() + b"\n"
        )
        _mcp_process.stdin.flush()
    return _mcp_process


def get_doc(filename: str) -> str:
    """
    Fetch a doc from the MCP filesystem server.
    filename: one of 'rca_logic.md', 'schema.md', 'or2a.md'
    Returns file contents as string.
    """
    try:
        proc = _get_or_start_process()
        req_id = _next_id()
        resp = _send(proc, {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {
                "name": "read_file",
                "arguments": {"path": f"{DOCS_DIR}/{filename}"},
            },
        })
        if "error" in resp:
            return f"[MCP Error] {resp['error']}"
        # Response content is a list of content blocks
        content_blocks = resp.get("result", {}).get("content", [])
        texts = [b["text"] for b in content_blocks if b.get("type") == "text"]
        return "\n".join(texts) if texts else "[MCP] No content returned"
    except Exception as e:
        # Graceful fallback: read file directly if MCP fails
        fallback_path = Path(DOCS_DIR) / filename
        if fallback_path.exists():
            return fallback_path.read_text()
        return f"[Doc unavailable: {e}]"


def list_docs() -> list[str]:
    """List available docs via MCP."""
    try:
        proc = _get_or_start_process()
        req_id = _next_id()
        resp = _send(proc, {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {
                "name": "list_directory",
                "arguments": {"path": DOCS_DIR},
            },
        })
        if "error" in resp:
            return []
        content_blocks = resp.get("result", {}).get("content", [])
        texts = [b["text"] for b in content_blocks if b.get("type") == "text"]
        return texts
    except Exception:
        return [f.name for f in Path(DOCS_DIR).iterdir()]
