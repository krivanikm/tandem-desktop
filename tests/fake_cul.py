import asyncio
import base64
import io
import json
import os
import sys

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from PIL import Image

WINDOWS = [
    {"window_id": 1, "wm_class": "editor", "title": "Notes"},
    {"window_id": 2, "pid": 912345, "wm_class": "KeePassXC", "title": "Secret"},
]
TOOLS = {
    "list_windows": {}, "focused_window": {}, "screenshot": {"window_id": "integer"},
    "click": {"x": "integer", "y": "integer", "element_index": "integer"},
    "type_text": {"text": "string"}, "press_key": {"key": "string"},
    "get_app_state": {"window_id": "integer"}, "run_batch": {"steps": "array"},
    "doctor": {}, "list_apps": {}, "get_tree_page": {}, "activate_window": {},
}


async def list_tools(ctx, params):
    tools = []
    for name, props in TOOLS.items():
        tool = types.Tool(
            name=name,
            input_schema={"type": "object", "properties": {k: {"type": v} for k, v in props.items()}},
        )
        if name == "list_windows":
            tool.output_schema = {"type": "object", "required": ["windows"]}
        tools.append(tool)
    return types.ListToolsResult(tools=tools)


def screenshot(cropped):
    size = (40, 30) if cropped else (60, 50)
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, "PNG")
    image = types.ImageContent(data=base64.b64encode(buf.getvalue()).decode(), mime_type="image/png")
    meta = {
        "width": size[0], "height": size[1], "scale": 0.5,
        "coordinate_width": size[0] * 2, "coordinate_height": size[1] * 2,
        "cropped_to_window": cropped,
    }
    return image, meta


async def call_tool(ctx, params):
    name, args = params.name, params.arguments or {}
    if name == "press_key" and args.get("key") == "CRASH":
        os._exit(42)
    if name == "press_key" and args.get("key") == "HANG":
        await asyncio.sleep(30)
    if name == "run_batch":
        raise AssertionError("batch sent to cul")
    if name not in TOOLS or "intent" in args or "approval_id" in args or args.get("key") == "ERROR":
        return types.CallToolResult(is_error=True, content=[types.TextContent(text="cul error")])
    data = {"ok": True, "pid": os.getpid()}
    content = []
    if name == "list_windows":
        data["windows"] = WINDOWS
    elif name == "list_apps":
        data["apps"] = [
            {"name": "editor", "pid": 123}, {"name": "alias", "pid": 912345},
            {"name": "KeePassXC", "pid": 912346},
        ]
        data["accessible_apps"] = [{"name": "alias", "pid": 912346}]
    elif name == "get_tree_page":
        data.update(snapshot_id=args.get("snapshot_id"), nodes=[{"index": 8, "role": "button", "name": "OK"}])
    elif name == "focused_window":
        data["focused_window"] = WINDOWS[1]
    elif name == "screenshot" or args.get("screenshot_after"):
        image, meta = screenshot(bool(args.get("window_id")))
        content.append(image)
        if name == "screenshot":
            data = meta
        else:
            data["screenshot"] = meta
    if name == "get_app_state" or args.get("include_tree"):
        data["snapshot_id"] = "tree-" + str(args.get("window_id", 0))
        data["accessibility_tree"] = [
            {"index": 3, "role": "button", "name": "Send"},
            {"element_index": 4, "role": "password entry", "name": "Code"},
        ]
    content.append(types.TextContent(text=json.dumps(data)))
    return types.CallToolResult(content=content, structured_content=data if name != "screenshot" else None)


async def serve(server):
    async with stdio_server() as streams:
        await server.run(*streams, server.create_initialization_options())


async def run_stdio(coro):
    task = asyncio.create_task(coro)
    while not task.done():
        await asyncio.wait([task], timeout=0.05)
    await task


if __name__ == "__main__":
    assert sys.argv[1:] == ["mcp"]
    server = Server("fake-cul", on_list_tools=list_tools, on_call_tool=call_tool)
    asyncio.run(run_stdio(serve(server)))
