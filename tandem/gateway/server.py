import asyncio
import os
import sys
import time

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from tandem import config, i3tools, state
from tandem.approvals import Approvals
from tandem.gateway.cul_client import CulClient
from tandem.gateway.results import elements, filter_windows, json_text, mask_images, objects, payload, text_of
from tandem.guard import MUTATING_TOOLS, POINTS, WINDOW_SELECTORS, Context, Decision, Guard
from tandem.live.overlay_client import OverlayClient
from tandem.runlog import RunLog, new_run_id

MUTATIONS = MUTATING_TOOLS | {"run_batch"}
INTEGER = {"type": "integer"}
STRING = {"type": "string"}


def local_tool(name, description, properties, *required):
    return types.Tool(
        name=name, description=description,
        input_schema={
            "type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False,
        },
    )


LOCAL_TOOLS = [
    local_tool("i3_workspaces", "List i3 workspaces.", {}),
    local_tool(
        "i3_move_to_workspace", "Move a window to an i3 workspace.",
        {"window_id": INTEGER, "workspace": STRING}, "window_id", "workspace",
    ),
    local_tool(
        "i3_layout", "Change an i3 window layout or focus.",
        {"window_id": INTEGER, "op": {"type": "string", "enum": sorted(i3tools.LAYOUT_OPS)}},
        "window_id", "op",
    ),
    local_tool(
        "annotate", "Draw a temporary annotation in desktop pixels.",
        {
            "id": STRING, "shape": {"type": "string", "enum": ["arrow", "box", "circle", "text"]},
            **{k: INTEGER for k in ("x", "y", "x2", "y2", "w", "h", "ttl_ms")},
            "text": STRING, "color": STRING,
        },
        "shape", "x", "y",
    ),
]

CUL_WINDOW_TOOLS = {"get_app_state"} | (MUTATING_TOOLS - {tool.name for tool in LOCAL_TOOLS})


def absolute_points(args, ctx):
    if not args.get("relative"):
        return args
    window = next((w for w in ctx.windows if w.id == args.get("window_id")), None)
    if window is None or type(args.get("window_id")) is not int:
        raise GatewayError("DENIED(tool): relative vyžaduje window_id okna zo zoznamu.")
    left, top, width, height = window.bounds
    out = {k: v for k, v in args.items() if k != "relative"}
    for x, y in POINTS:
        if args.get(x) is None and args.get(y) is None:
            continue
        if type(args.get(x)) is not int or type(args.get(y)) is not int:
            raise GatewayError(f"DENIED(tool): Neplatný bod {x}, {y}.")
        if not (0 <= args[x] < width and 0 <= args[y] < height):
            raise GatewayError("DENIED(tool): Relatívny bod je mimo okna.")
        out[x], out[y] = left + args[x], top + args[y]
    return out


class GatewayError(Exception):
    pass


class Content(list[types.ContentBlock]):
    def __init__(self, result: types.CallToolResult, shot: bytes | None):
        super().__init__(result.content)
        self.structured = result.structured_content
        self.shot = shot


class ToolError(GatewayError):
    pass


class BatchError(GatewayError):
    def __init__(self, step, error, results, images):
        super().__init__(f"{error} (step={step})")
        self.data = {"ok": False, "step": step, "error": str(error), "results": results}
        self.images = images


class Gateway:
    def __init__(self, cfg: dict, cul: CulClient):
        self.cfg = cfg
        self.cul = cul
        self.guard = Guard(cfg["guard"])
        self.approvals = Approvals(
            config.path(cfg, "state_dir") / "approvals",
            ttl_s=cfg["guard"].get("approval_ttl_s", 600),
        )
        self.overlay = OverlayClient(config.path(cfg, "overlay_socket"))
        run_id = os.environ.get("TANDEM_RUN_ID") or f"adhoc-{new_run_id()}"
        self.log = RunLog(config.path(cfg, "runs_dir"), run_id)
        self.elements = {}
        self.pending_text = {}
        self.max_actions = int(cfg["exec"]["max_actions"]) if os.environ.get("TANDEM_RUN_ID") else 0
        self.actions = 0
        self._lock = asyncio.Lock()

    async def list_tools(self) -> list[types.Tool]:
        denied = self.cfg["guard"].get("denied_tools", ())
        tools = []
        for tool in [*await self.cul.list_tools(), *LOCAL_TOOLS]:
            if tool.name in denied:
                continue
            if tool.name in MUTATIONS:
                tool = tool.model_copy(deep=True)
                tool.input_schema.setdefault("properties", {}).update(
                    intent={"type": "string", "description": "Briefly describe the intended action."},
                    approval_id={"type": "string", "description": "Single-use Tandem approval ID."},
                )
            tools.append(tool)
        return tools

    async def _wait(self):
        deadline = time.monotonic() + self.cfg["live"]["pause_wait_s"]
        while True:
            st = state.load(self.cfg)
            if st.mode == "stop":
                raise GatewayError(f"STOPPED: {st.reason}")
            if st.mode != "pause":
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise GatewayError(f"PAUSED: {st.reason}")
            await asyncio.sleep(min(remaining, 0.05))

    def _check(self, tool, args, ctx):
        if any(item.get("screenshot_file_path") is not None for item in objects(args)):
            return Decision("deny", "Snímky musia prejsť maskovaním v gateway.", "tool")
        return self.guard.check(tool, args, ctx)

    def _authorize(self, tool, args, decision, batch_approval=None, snapshot=None):
        if decision.action == "deny":
            raise GatewayError(f"DENIED({decision.category}): {decision.reason}")
        if decision.action == "approve":
            bound = dict(args)
            if decision.target:
                bound["window_id"] = decision.target.id
                if snapshot and snapshot[0] == decision.target.id:
                    bound["snapshot_id"] = snapshot[1]
            for aid in (args.get("approval_id"), batch_approval):
                if aid and self.approvals.consume(aid, tool, bound):
                    return
            aid = self.approvals.request(tool, bound, decision.reason, decision.category)
            raise GatewayError(
                f"NEEDS_APPROVAL id={aid} category={decision.category}: {decision.reason}"
            )

    def _notify(self, op, **fields):
        if not self.cfg["live"].get("overlay", True):
            return False
        try:
            return self.overlay.send({**fields, "op": op})
        except Exception:
            return False

    def _pointer(self, tool, args, target):
        left, top, width, height = target.bounds if target else (0, 0, 0, 0)
        x = args.get("x", args.get("start_x"))
        y = args.get("y", args.get("start_y"))
        if x is None or y is None:
            x, y = left + width // 2, top + height // 2
        action = {"type_text": "type", "set_value": "type", "press_key": "key"}.get(tool, tool)
        if action not in {"click", "type", "key", "drag", "scroll"}:
            action = "click"
        self._notify("pointer", x=int(x), y=int(y), action=action, label=args.get("intent") or tool)

    async def _invoke(self, tool, args):
        if tool == "i3_workspaces":
            value = i3tools.workspaces()
        elif tool == "i3_move_to_workspace":
            value = i3tools.move_to_workspace(args["window_id"], args["workspace"])
        elif tool == "i3_layout":
            value = i3tools.layout(args["window_id"], args["op"])
        elif tool == "annotate":
            value = {"ok": self._notify("annotate", **args)}
        else:
            capture = (
                tool == "screenshot" or args.get("screenshot_after")
                or (tool == "get_app_state" and args.get("include_screenshot") is not False)
            )
            if capture:
                self._notify("hide")
            try:
                return await self.cul.call_tool(tool, args)
            finally:
                if capture:
                    self._notify("show")
        return types.CallToolResult(content=[json_text(value)])

    def _context(self):
        windows = i3tools.visible_windows()
        for wid in self.pending_text.keys() - {w.id for w in windows}:
            del self.pending_text[wid]
        return Context(windows, self.elements, self.pending_text)

    def _remember_text(self, tool, args, wid):
        text = self.pending_text.get(wid, "")
        if tool == "click" or self.guard._is_enter(tool, args):
            text = ""
        elif tool == "type_text" and isinstance(args.get("text"), str):
            text = (text + args["text"]).replace("\r", "\n").rsplit("\n", 1)[-1]
        elif tool == "press_key" and isinstance(args.get("key"), str):
            parts = self.guard._key_parts(args["key"])
            key = parts[-1]
            if len(parts) == 1 and key.casefold() == "backspace":
                text = text[:-1]
            elif len(parts) == 1 and key.casefold() == "space":
                text += " "
            elif len(parts) == 1 and len(key) == 1 and key.isprintable():
                text += key
            elif len(parts) == 2 and parts[0].casefold() == "shift" and len(key) == 1 and key.isalpha():
                text += key.upper()
        else:
            return
        if text:
            self.pending_text[wid] = text
        else:
            self.pending_text.pop(wid, None)

    def _remember(self, tool, args, target, data):
        if target:
            self._remember_text(tool, args, target.id)
        if tool not in {"get_app_state", "get_tree_page"} and not (
            tool in MUTATING_TOOLS and args.get("include_tree")
        ):
            return
        data = data if isinstance(data, dict) else {}
        snapshot = data.get("snapshot_id")
        window = data.get("window_context") or {}
        if data.get("tree_scoped") is False or (
            window.get("window_id") is not None and window["window_id"] != target.id
        ):
            self.elements.clear()
            raise GatewayError("DENIED(hidden): Neoverený cieľ stromu.")
        if target and isinstance(snapshot, str) and snapshot:
            key = (target.id, snapshot)
            if tool == "get_tree_page":
                if key not in self.elements:
                    raise GatewayError("DENIED(tool): Neznámy snapshot, najprv get_app_state.")
                self.elements[key].update(elements(data.get("nodes")))
            else:
                self.elements[key] = elements(data.get("accessibility_tree"))
        elif tool == "get_tree_page":
            raise GatewayError("DENIED(tool): Chýba snapshot, najprv get_app_state.")

    async def _execute(self, tool, args, ctx, decision):
        cleaned = {k: v for k, v in args.items() if k not in ("intent", "approval_id")}
        if (
            decision.target and tool in CUL_WINDOW_TOOLS
            and not any(args.get(k) is not None for k in WINDOW_SELECTORS)
        ):
            cleaned["window_id"] = decision.target.id
        if cleaned.get("coordinate_space") in ("desktop", "screen"):
            del cleaned["coordinate_space"]
        if tool == "get_tree_page" or args.get("element_index") is not None:
            cleaned["snapshot_id"] = ctx.snapshot[1]
        if tool == "get_app_state" or (tool in MUTATING_TOOLS and args.get("include_tree")):
            self.elements.clear()
        if tool in MUTATING_TOOLS:
            self._pointer(tool, args, decision.target)
        result = await self._invoke(tool, cleaned)
        if result.is_error:
            raise ToolError(text_of(result.content) or f"{tool} failed")
        data = payload(result)
        if tool in {"list_windows", "focused_window", "list_apps"}:
            windows = None
            if tool == "list_apps":
                await self._wait()
                check = self._check("list_windows", {}, ctx)
                self._authorize("list_windows", {}, check)
                listing = await self._invoke("list_windows", {})
                windows = payload(listing)
                if isinstance(windows, dict):
                    windows = windows.get("windows")
                if listing.is_error or not isinstance(windows, list):
                    raise GatewayError("DENIED(hidden): Nedostupný zoznam okien.")
            data = filter_windows(data, self.guard, ctx, windows)
            result.content = [json_text(data)]
            result.structured_content = data if isinstance(data, dict) else None
        elif result.structured_content is not None and not text_of(result.content):
            result.content.append(json_text(data))
        failed = isinstance(data, dict) and data.get("ok") is False
        if not failed:
            self._remember(tool, args, decision.target, data)
        if failed and tool != "annotate":
            raise ToolError(text_of(result.content) or f"{tool} failed")

        rects = decision.mask
        if tool in MUTATING_TOOLS and any(isinstance(c, types.ImageContent) for c in result.content):
            ctx = self._context()
            rects = rects + [w.bounds for w in ctx.windows if w.visible and self.guard.is_hidden(w)]
        shot = mask_images(result, data, rects, decision.target, ctx.windows)
        content = Content(result, shot)
        if tool in MUTATING_TOOLS and self.cfg["live"]["post_action_screenshot"] and shot is None:
            await self._wait()
            ctx = self._context()
            check = self._check("screenshot", {}, ctx)
            self._authorize("screenshot", {}, check)
            try:
                after = await self._execute("screenshot", {}, ctx, check)
            except Exception as exc:
                raise GatewayError(f"{tool} completed, post-action screenshot failed: {exc}") from exc
            content.extend(after)
            content.shot = after.shot
        return content

    async def _sleep(self, milliseconds):
        deadline = time.monotonic() + milliseconds / 1000
        while (remaining := deadline - time.monotonic()) > 0:
            await asyncio.sleep(min(remaining, 0.05))
            await self._wait()

    async def _step(self, tool, args, delay=0, batch_approval=None):
        start = time.monotonic()
        decision = Decision("error")
        summary = "cancelled"
        shot = None
        try:
            await self._wait()
            if delay:
                await self._sleep(delay)
            if tool is None:
                await self._sleep(args["sleep_ms"])
                decision = Decision("allow")
                summary = "ok"
                return None
            ctx = self._context()
            args = absolute_points(args, ctx)
            decision = self._check(tool, args, ctx)
            self._authorize(tool, args, decision, batch_approval, ctx.snapshot)
            if tool in MUTATING_TOOLS and self.max_actions:
                if self.actions >= self.max_actions:
                    raise GatewayError(f"STOPPED: Limit {self.max_actions} akcií behu je vyčerpaný.")
                self.actions += 1
            content = await self._execute(tool, args, ctx, decision)
            summary = text_of(content)
            shot = content.shot
            return content
        except Exception as exc:
            summary = str(exc)
            raise
        finally:
            duration = int((time.monotonic() - start) * 1000)
            self.log.step(
                tool or "sleep_ms", args, decision.action, decision.category, summary, duration, shot_after=shot
            )
            state.update(self.cfg, step=state.load(self.cfg).step + 1)

    async def _batch(self, args):
        self._authorize("run_batch", args, self.guard.check("run_batch", args, Context([])))
        results, images = [], []
        for i, step in enumerate(args["steps"]):
            tool = step.get("tool")
            params = dict(step.get("args") or {}) if tool else {"sleep_ms": step["sleep_ms"]}
            if tool in MUTATING_TOOLS and "intent" in args:
                params.setdefault("intent", args["intent"])
            try:
                content = await self._step(
                    tool, params, delay=args.get("delay_ms") if i else 0,
                    batch_approval=args.get("approval_id"),
                )
            except ToolError as exc:
                if args.get("stop_on_error") is not False:
                    raise BatchError(i, exc, results, images) from exc
                results.append({"step": i, "tool": tool, "ok": False, "error": str(exc)})
                continue
            except Exception as exc:
                raise BatchError(i, exc, results, images) from exc
            row = {"step": i, "ok": True, "tool": tool or "sleep_ms"}
            if content is not None:
                row["result"] = content.structured if content.structured is not None else text_of(content)
                images.extend(c for c in content if isinstance(c, types.ImageContent))
                images = images[-2:]
            results.append(row)
        data = {"ok": all(row["ok"] for row in results), "results": results}
        return Content(types.CallToolResult(content=[json_text(data), *images], structured_content=data), None)

    async def handle(self, tool: str, args: dict) -> Content:
        async with self._lock:
            if tool == "run_batch":
                return await self._batch(args)
            return await self._step(tool, args)


def create_server(gateway: Gateway) -> Server:
    async def list_tools(ctx, params):
        return types.ListToolsResult(tools=await gateway.list_tools())

    async def call_tool(ctx, params):
        try:
            content = await gateway.handle(params.name, params.arguments or {})
            return types.CallToolResult(content=content, structured_content=content.structured)
        except BatchError as exc:
            return types.CallToolResult(
                is_error=True, structured_content=exc.data,
                content=[types.TextContent(text=str(exc)), json_text(exc.data), *exc.images],
            )
        except Exception as exc:
            return types.CallToolResult(
                is_error=True, content=[types.TextContent(text=str(exc) or type(exc).__name__)]
            )

    return Server("tandem", on_list_tools=list_tools, on_call_tool=call_tool)


async def serve(cfg):
    cul_bin = os.environ.get("TANDEM_CUL_BIN") or config.path(cfg, "cul_bin")
    async with CulClient(cul_bin) as cul, stdio_server() as streams:
        server = create_server(Gateway(cfg, cul))
        await server.run(*streams, server.create_initialization_options())


def main(argv: list[str]) -> int:
    asyncio.run(serve(config.load()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
