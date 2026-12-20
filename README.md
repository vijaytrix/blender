# Blender

Blender projects, assets, and a live **AGY MCP** bridge so Antigravity (`agy`) can inspect, modify, and render scenes directly inside an open Blender window.

## Components
- `addon/agy_blender_bridge.py`: Blender add-on that opens a local TCP server (`127.0.0.1:9876`) and executes `bpy` commands on Blender's main thread with live 3D Viewport redraws.
- `mcp/blender_mcp.py`: Zero-dependency Python 3.9+ stdio MCP server registered globally in `~/.gemini/config/mcp_config.json`.

## Setup in Blender (One-Time)
1. Open **Blender** → **Edit** → **Preferences** → **Add-ons** → **Install from Disk...**
2. Select `addon/agy_blender_bridge.py` and enable **Development: AGY Blender Bridge**.
3. In the 3D Viewport, press `N` to open the sidebar, switch to the **AGY MCP** tab, and click **Start AGY MCP Server**.
