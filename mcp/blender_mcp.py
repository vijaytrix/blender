#!/usr/bin/env python3
"""Zero-dependency stdio MCP server for live Blender GUI control."""

from __future__ import annotations

import json
import os
import socket
import sys
from typing import Any

BLENDER_HOST = os.environ.get("BLENDER_HOST", "127.0.0.1")
BLENDER_PORT = int(os.environ.get("BLENDER_PORT", "9876"))
PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_scene_info",
        "description": "Inspect the currently open Blender scene (objects, transforms, cameras, materials, render settings).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "execute_blender_code",
        "description": "Execute Blender Python (bpy) code directly inside the open Blender window so changes appear live in the 3D viewport.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "Python code using bpy to run inside the open Blender session.",
                }
            },
            "required": ["code"],
            "additionalProperties": False,
        },
    },
    {
        "name": "render_scene",
        "description": "Render the currently open Blender scene to an image or animation file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_path": {
                    "type": "string",
                    "description": "Output file path (e.g. /path/to/render.png).",
                },
                "engine": {
                    "type": "string",
                    "description": "Optional render engine (e.g. CYCLES, BLENDER_EEVEE_NEXT).",
                },
                "resolution_x": {"type": "integer", "description": "Optional output width in pixels."},
                "resolution_y": {"type": "integer", "description": "Optional output height in pixels."},
                "samples": {"type": "integer", "description": "Optional Cycles sample count."},
                "frame": {"type": "integer", "description": "Optional frame number to render."},
                "animation": {"type": "boolean", "description": "Render full frame range as animation."},
            },
            "required": ["output_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "save_blend",
        "description": "Save the currently open Blender scene to a .blend file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "filepath": {
                    "type": "string",
                    "description": "Target .blend file path (optional if already saved).",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "export_scene",
        "description": "Export the currently open Blender scene to .glb, .gltf, .obj, .fbx, or .usdz/.usd.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "filepath": {
                    "type": "string",
                    "description": "Output file path with extension (.glb, .gltf, .obj, .fbx, .usd, .usdz).",
                }
            },
            "required": ["filepath"],
            "additionalProperties": False,
        },
    },
]

_TOOL_TO_ACTION = {
    "get_scene_info": "get_scene_info",
    "execute_blender_code": "execute_code",
    "render_scene": "render_scene",
    "save_blend": "save_blend",
    "export_scene": "export_scene",
}


def _send_to_blender(action: str, params: dict[str, Any]) -> dict[str, Any]:
    payload = json.dumps({"action": action, "params": params}) + "\n"
    try:
        with socket.create_connection((BLENDER_HOST, BLENDER_PORT), timeout=300) as sock:
            sock.sendall(payload.encode("utf-8"))
            chunks: list[bytes] = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                nl = data.find(b"\n")
                if nl != -1:
                    chunks.append(data[:nl])
                    break
                chunks.append(data)
    except OSError as exc:
        raise RuntimeError(
            f"Could not connect to Blender at {BLENDER_HOST}:{BLENDER_PORT} ({exc}). "
            "Open Blender, press N in the 3D Viewport, open the 'AGY MCP' tab, and click 'Start AGY MCP Server'."
        ) from exc

    raw = b"".join(chunks).decode("utf-8")
    if not raw:
        raise RuntimeError("Empty response from Blender bridge")
    return json.loads(raw)


def _write_response(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def _handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "notifications/initialized":
        return None
    if req_id is None:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "blender-live-mcp", "version": "1.0.0"},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments") or {}
        action = _TOOL_TO_ACTION.get(tool_name)
        if not action:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
            }
        try:
            resp = _send_to_blender(action, arguments)
            is_error = not resp.get("ok", False)
            body = resp.get("result") if not is_error else resp
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(body, indent=2)}],
                    "isError": is_error,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            _write_response(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
            )
            continue

        resp = _handle_request(req)
        if resp is not None:
            _write_response(resp)


if __name__ == "__main__":
    main()
