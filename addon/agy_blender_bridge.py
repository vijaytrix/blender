"""Blender add-on exposing a local TCP bridge for live AGY MCP control."""

from __future__ import annotations

import contextlib
import io
import json
import os
import queue
import socket
import threading
import traceback
from typing import Any

import bpy

bl_info = {
    "name": "AGY Blender Bridge",
    "author": "vijaytrix",
    "version": (1, 0, 0),
    "blender": (4, 0, 0),
    "location": "View3D > Sidebar (N) > AGY MCP",
    "description": "Local TCP bridge allowing Antigravity (agy) MCP to control the open Blender session live.",
    "category": "Development",
}

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = int(os.environ.get("AGY_BLENDER_PORT", "9876"))


class _BridgeState:
    server_socket: socket.socket | None = None
    server_thread: threading.Thread | None = None
    running: bool = False
    port: int = DEFAULT_PORT
    cmd_queue: queue.Queue[tuple[dict[str, Any], queue.Queue[dict[str, Any]]]] = queue.Queue()
    last_error: str = ""


_STATE = _BridgeState()


def _recv_line(conn: socket.socket) -> bytes:
    chunks: list[bytes] = []
    while True:
        data = conn.recv(65536)
        if not data:
            break
        nl = data.find(b"\n")
        if nl != -1:
            chunks.append(data[:nl])
            break
        chunks.append(data)
    return b"".join(chunks)


def _handle_client(conn: socket.socket) -> None:
    try:
        raw = _recv_line(conn)
        if not raw:
            return
        req = json.loads(raw.decode("utf-8"))
        resp_q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        _STATE.cmd_queue.put((req, resp_q))
        resp = resp_q.get(timeout=300)
        conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
    except Exception as exc:
        err = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        with contextlib.suppress(Exception):
            conn.sendall((json.dumps(err) + "\n").encode("utf-8"))
    finally:
        with contextlib.suppress(Exception):
            conn.close()


def _server_loop(srv: socket.socket) -> None:
    while _STATE.running:
        try:
            conn, _ = srv.accept()
        except OSError:
            break
        threading.Thread(target=_handle_client, args=(conn,), daemon=True).start()


def _redraw_viewports() -> None:
    if bpy.context.view_layer:
        bpy.context.view_layer.update()
    wm = bpy.context.window_manager
    if not wm:
        return
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def _cmd_get_scene_info(_params: dict[str, Any]) -> dict[str, Any]:
    scene = bpy.context.scene
    objects = []
    for obj in scene.objects:
        objects.append(
            {
                "name": obj.name,
                "type": obj.type,
                "location": [round(v, 4) for v in obj.location],
                "rotation_euler": [round(v, 4) for v in obj.rotation_euler],
                "scale": [round(v, 4) for v in obj.scale],
                "visible": obj.visible_get(),
            }
        )
    return {
        "blender_version": bpy.app.version_string,
        "filepath": bpy.data.filepath or "(unsaved)",
        "scene": scene.name,
        "frame_current": scene.frame_current,
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "render_engine": scene.render.engine,
        "resolution": [scene.render.resolution_x, scene.render.resolution_y],
        "active_camera": scene.camera.name if scene.camera else None,
        "objects": objects,
        "materials": [m.name for m in bpy.data.materials],
    }


def _cmd_execute_code(params: dict[str, Any]) -> dict[str, Any]:
    code = params.get("code", "")
    if not isinstance(code, str) or not code.strip():
        raise ValueError("'code' must be a non-empty string")

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    namespace: dict[str, Any] = {"bpy": bpy, "__name__": "__agy_live__"}
    with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
        exec(compile(code, "<agy_mcp>", "exec"), namespace)

    _redraw_viewports()
    return {
        "stdout": stdout_buf.getvalue(),
        "stderr": stderr_buf.getvalue(),
    }


def _cmd_render_scene(params: dict[str, Any]) -> dict[str, Any]:
    scene = bpy.context.scene
    output_path = params.get("output_path")
    if not output_path:
        raise ValueError("'output_path' is required")
    output_path = os.path.abspath(os.path.expanduser(output_path))
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    prev_filepath = scene.render.filepath
    prev_engine = scene.render.engine
    prev_res_x = scene.render.resolution_x
    prev_res_y = scene.render.resolution_y
    prev_pct = scene.render.resolution_percentage

    try:
        scene.render.filepath = output_path
        if params.get("engine"):
            scene.render.engine = params["engine"]
        if params.get("resolution_x"):
            scene.render.resolution_x = int(params["resolution_x"])
        if params.get("resolution_y"):
            scene.render.resolution_y = int(params["resolution_y"])
        scene.render.resolution_percentage = 100

        if params.get("samples") and hasattr(scene, "cycles"):
            scene.cycles.samples = int(params["samples"])

        if params.get("frame") is not None:
            scene.frame_set(int(params["frame"]))

        animation = bool(params.get("animation", False))
        bpy.ops.render.render(animation=animation, write_still=not animation)
    finally:
        scene.render.filepath = prev_filepath
        scene.render.engine = prev_engine
        scene.render.resolution_x = prev_res_x
        scene.render.resolution_y = prev_res_y
        scene.render.resolution_percentage = prev_pct

    return {"output_path": output_path, "animation": bool(params.get("animation", False))}


def _cmd_save_blend(params: dict[str, Any]) -> dict[str, Any]:
    filepath = params.get("filepath") or bpy.data.filepath
    if not filepath:
        raise ValueError("'filepath' is required for an unsaved scene")
    filepath = os.path.abspath(os.path.expanduser(filepath))
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=filepath)
    return {"filepath": filepath}


def _cmd_export_scene(params: dict[str, Any]) -> dict[str, Any]:
    filepath = params.get("filepath")
    if not filepath:
        raise ValueError("'filepath' is required")
    filepath = os.path.abspath(os.path.expanduser(filepath))
    os.makedirs(os.path.dirname(filepath), exist_ok=True)

    ext = os.path.splitext(filepath)[1].lower()
    if ext in {".glb", ".gltf"}:
        fmt = "GLB" if ext == ".glb" else "GLTF_SEPARATE"
        bpy.ops.export_scene.gltf(filepath=filepath, export_format=fmt)
    elif ext == ".obj":
        bpy.ops.wm.obj_export(filepath=filepath)
    elif ext == ".fbx":
        bpy.ops.export_scene.fbx(filepath=filepath)
    elif ext in {".usd", ".usda", ".usdc", ".usdz"}:
        bpy.ops.wm.usd_export(filepath=filepath)
    else:
        raise ValueError(f"Unsupported export extension: {ext}")

    return {"filepath": filepath, "format": ext.lstrip(".")}


_HANDLERS = {
    "ping": lambda _p: {"status": "ok", "blender_version": bpy.app.version_string},
    "get_scene_info": _cmd_get_scene_info,
    "execute_code": _cmd_execute_code,
    "render_scene": _cmd_render_scene,
    "save_blend": _cmd_save_blend,
    "export_scene": _cmd_export_scene,
}


def _process_queue() -> float | None:
    if not _STATE.running:
        return None
    while not _STATE.cmd_queue.empty():
        req, resp_q = _STATE.cmd_queue.get_nowait()
        action = req.get("action", "")
        params = req.get("params") or {}
        try:
            handler = _HANDLERS.get(action)
            if handler is None:
                raise ValueError(f"Unknown action: {action}")
            result = handler(params)
            resp_q.put({"ok": True, "result": result})
        except Exception as exc:
            resp_q.put(
                {
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "traceback": traceback.format_exc(),
                }
            )
    return 0.05


def start_bridge(port: int = DEFAULT_PORT) -> None:
    if _STATE.running:
        return
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((DEFAULT_HOST, port))
    srv.listen(8)

    _STATE.server_socket = srv
    _STATE.port = port
    _STATE.running = True
    _STATE.last_error = ""
    _STATE.server_thread = threading.Thread(target=_server_loop, args=(srv,), daemon=True)
    _STATE.server_thread.start()
    bpy.app.timers.register(_process_queue, first_interval=0.05)


def stop_bridge() -> None:
    _STATE.running = False
    if bpy.app.timers.is_registered(_process_queue):
        with contextlib.suppress(Exception):
            bpy.app.timers.unregister(_process_queue)
    if _STATE.server_socket is not None:
        with contextlib.suppress(Exception):
            _STATE.server_socket.close()
        _STATE.server_socket = None
    _STATE.server_thread = None


class AGY_OT_StartBridge(bpy.types.Operator):
    bl_idname = "agy.start_bridge"
    bl_label = "Start AGY MCP Server"
    bl_description = "Start the local TCP server so Antigravity (agy) can control this Blender window"

    def execute(self, context: bpy.types.Context) -> set[str]:
        try:
            start_bridge(context.scene.agy_mcp_port)
        except Exception as exc:
            _STATE.last_error = str(exc)
            self.report({"ERROR"}, f"Failed to start AGY bridge: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


class AGY_OT_StopBridge(bpy.types.Operator):
    bl_idname = "agy.stop_bridge"
    bl_label = "Stop AGY MCP Server"
    bl_description = "Stop the local AGY MCP TCP server"

    def execute(self, context: bpy.types.Context) -> set[str]:
        stop_bridge()
        return {"FINISHED"}


class AGY_PT_BridgePanel(bpy.types.Panel):
    bl_label = "AGY MCP"
    bl_idname = "AGY_PT_bridge_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "AGY MCP"

    def draw(self, context: bpy.types.Context) -> None:
        layout = self.layout
        scene = context.scene
        layout.prop(scene, "agy_mcp_port")
        if _STATE.running:
            layout.label(text=f"Status: Listening on {DEFAULT_HOST}:{_STATE.port}", icon="CHECKMARK")
            layout.operator("agy.stop_bridge", icon="CANCEL")
        else:
            layout.label(text="Status: Stopped", icon="PAUSE")
            layout.operator("agy.start_bridge", icon="PLAY")
        if _STATE.last_error:
            layout.label(text=_STATE.last_error, icon="ERROR")


_CLASSES = (
    AGY_OT_StartBridge,
    AGY_OT_StopBridge,
    AGY_PT_BridgePanel,
)


def register() -> None:
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.agy_mcp_port = bpy.props.IntProperty(
        name="Port",
        default=DEFAULT_PORT,
        min=1024,
        max=65535,
    )


def unregister() -> None:
    stop_bridge()
    if hasattr(bpy.types.Scene, "agy_mcp_port"):
        del bpy.types.Scene.agy_mcp_port
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
