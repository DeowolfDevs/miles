"""`miles mcp` — Miles's tools as an MCP server over stdio, for CLI brains.

Minimal JSON-RPC: initialize, tools/list, tools/call, ping.
"""

import json
import sys

from . import config, tools

PROTOCOL = "2025-06-18"


def _send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def _result(id_, result):
    _send({"jsonrpc": "2.0", "id": id_, "result": result})


def _error(id_, code, message):
    _send({"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}})


def serve():
    brain_type = config.load()["brain"].get("type", "")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            _error(None, -32700, "parse error")
            continue
        method, id_ = msg.get("method"), msg.get("id")
        if id_ is None:
            continue  # notifications need no answer
        if method == "initialize":
            requested = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL
            _result(id_, {"protocolVersion": requested, "capabilities": {"tools": {}},
                          "serverInfo": {"name": "miles", "version": __import__("miles").__version__}})
        elif method == "ping":
            _result(id_, {})
        elif method == "tools/list":
            _result(id_, {"tools": [{"name": t["name"], "description": t["description"], "inputSchema": t["schema"]}
                                    for t in tools.available(brain_type)]})
        elif method == "tools/call":
            p = msg.get("params") or {}
            text = tools.call(p.get("name", ""), p.get("arguments") or {})
            _result(id_, {"content": [{"type": "text", "text": text}], "isError": False})
        else:
            _error(id_, -32601, f"method not found: {method}")
