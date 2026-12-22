import asyncio
import base64
import io
import json
import sys
import time
from pathlib import Path

import pytest
from mcp import ClientSession, ConnectionClosedError, types
from mcp.client.stdio import StdioServerParameters, stdio_client
from PIL import Image

from tandem import config, i3tools, state
from tandem.gateway.cul_client import CulClient
from tandem.gateway.server import BatchError, Gateway, GatewayError
from tandem.guard import Window

FAKE = Path(__file__).with_name("fake_cul.py").resolve()
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def gateway(tmp_path, monkeypatch):
    cfg = config.load(host="test", extra=tmp_path / "empty.toml")
    cfg["paths"].update(
        state_dir=str(tmp_path / "state"), runs_dir=str(tmp_path / "runs"),
        overlay_socket=str(tmp_path / "overlay.sock"),
    )
    cfg["live"].update(pause_wait_s=0.2, post_action_screenshot=False)
    monkeypatch.setenv("TANDEM_RUN_ID", "test-run")
    windows = [
        Window(2, "KeePassXC", "Secret", (40, 30, 20, 10)),
        Window(1, "editor", "Notes", (20, 10, 80, 60), focused=True),
    ]
    monkeypatch.setattr(i3tools, "visible_windows", lambda: windows)
    async with CulClient(FAKE) as cul:
        yield Gateway(cfg, cul)


def logs(gateway):
    return [json.loads(line) for line in gateway.log.steps.read_text().splitlines()]


def png(content):
    image = next(c for c in content if isinstance(c, types.ImageContent))
    return base64.b64decode(image.data)


async def test_hidden_and_denied_batch(gateway):
    with pytest.raises(GatewayError, match=r"DENIED\(hidden\)"):
        await gateway.handle("click", {"window_id": 2})
    with pytest.raises(GatewayError, match=r"DENIED\(hidden\)"):
        await gateway.handle("screenshot", {"window_id": 2})
    with pytest.raises(GatewayError, match=r"DENIED\(tool\)"):
        await gateway.handle("run_batch", {"steps": [
            {"tool": "type_text", "args": {"text": "hello"}},
            {"sleep_ms": 5}, {"tool": "doctor", "args": {}},
        ]})
    assert gateway.pending_text == {1: "hello"}
    with pytest.raises(GatewayError, match=r"DENIED\(tool\)"):
        await gateway.handle("run_batch", {"steps": [
            {"tool": "screenshot", "args": {"screenshot_file_path": "/unused"}},
        ]})
    assert [r["decision"] for r in logs(gateway)] == ["deny", "deny", "allow", "allow", "deny", "deny"]


async def test_mask_and_log(gateway, monkeypatch, tmp_path):
    messages = []
    monkeypatch.setattr(gateway.overlay, "send", messages.append)
    for args, point in [({}, (20, 15)), ({"window_id": 1}, (10, 10))]:
        image = png(await gateway.handle("screenshot", args))
        with Image.open(io.BytesIO(image)) as shot:
            x, y = point
            assert shot.getpixel(point) == (0, 0, 0)
            assert shot.getpixel((x + 9, y + 4)) == (0, 0, 0)
            assert shot.getpixel((x - 1, y)) == (255, 255, 255)
        row = logs(gateway)[-1]
        assert row["tool"] == "screenshot" and row["decision"] == "allow"
        assert (tmp_path / "runs/test-run" / row["shot_after"]).read_bytes() == image
    assert [m["op"] for m in messages] == ["hide", "show"] * 2
    assert state.load(gateway.cfg).step == 2


async def test_post_action_and_overlay_failure(gateway, monkeypatch):
    messages = []

    def notify(msg):
        messages.append(msg)
        raise OSError("no overlay")

    monkeypatch.setattr(gateway.overlay, "send", notify)
    gateway.cfg["live"]["post_action_screenshot"] = True
    for extra, point in [({}, (20, 15)), ({"screenshot_after": True}, (10, 10))]:
        content = await gateway.handle("click", {"x": 22, "y": 17, **extra})
        with Image.open(io.BytesIO(png(content))) as shot:
            assert shot.getpixel(point) == (0, 0, 0)
    assert [m["op"] for m in messages] == ["pointer", "hide", "show"] * 2
    assert messages[0]["x"] == 22 and messages[0]["y"] == 17


async def test_approval_and_elements(gateway):
    await gateway.handle("get_app_state", {})
    assert gateway.elements[(1, "tree-1")][3] == {"role": "button", "name": "Send"}
    args = {"element_index": 3, "intent": "confirm"}
    with pytest.raises(GatewayError, match=r"NEEDS_APPROVAL id=\w{8} category=send") as exc:
        await gateway.handle("click", args)
    aid = gateway.approvals.pending()[0]["id"]
    assert aid in str(exc.value)
    assert gateway.approvals.approve(aid)
    args["approval_id"] = aid
    assert json.loads((await gateway.handle("click", args))[0].text)["ok"]
    with pytest.raises(GatewayError, match="NEEDS_APPROVAL"):
        await gateway.handle("click", args)
    gateway.elements.clear()
    await gateway.handle("click", {"include_tree": True})
    with pytest.raises(GatewayError, match="category=auth"):
        await gateway.handle("type_text", {"element_index": 4, "text": "private"})
    assert logs(gateway)[-1]["args"]["text"] == "<redacted len=7>"


async def test_pending_enter(gateway):
    await gateway.handle("type_text", {"text": "se"})
    with pytest.raises(GatewayError, match="category=send"):
        await gateway.handle("type_text", {"text": "nd"})
    aid = gateway.approvals.pending()[0]["id"]
    assert gateway.approvals.approve(aid)
    await gateway.handle("type_text", {"text": "nd", "approval_id": aid})
    assert gateway.pending_text == {1: "send"}
    args = {"key": "ctrl+Return"}
    with pytest.raises(GatewayError, match="category=send"):
        await gateway.handle("press_key", args)
    aid = gateway.approvals.pending()[0]["id"]
    assert gateway.approvals.approve(aid)
    await gateway.handle("press_key", {**args, "approval_id": aid})
    assert not gateway.pending_text
    await gateway.handle("run_batch", {"steps": [
        {"tool": "type_text", "args": {"text": "hello", "window_id": 1}},
        {"sleep_ms": 1},
        {"tool": "type_text", "args": {"text": " world"}},
    ]})
    assert gateway.pending_text == {1: "hello world"}


async def test_stop_and_pause(gateway):
    state.stop(gateway.cfg, "manual")
    with pytest.raises(GatewayError, match="STOPPED: manual"):
        await gateway.handle("click", {})
    state.update(gateway.cfg, mode="pause", reason="user_input")
    start = time.monotonic()
    with pytest.raises(GatewayError, match="PAUSED: user_input"):
        await gateway.handle("click", {})
    assert time.monotonic() - start >= 0.19
    assert state.load(gateway.cfg).step == 2
    assert logs(gateway)[1]["result"] == "PAUSED: user_input"


async def test_i3_and_annotate(gateway, monkeypatch):
    monkeypatch.setattr(i3tools, "workspaces", lambda: [{"name": "dev"}])
    monkeypatch.setattr(i3tools, "layout", lambda wid, op: {"op": op})
    monkeypatch.setattr(i3tools, "move_to_workspace", lambda wid, ws: {"workspace": ws})
    messages = []
    monkeypatch.setattr(gateway.overlay, "send", messages.append)
    assert "dev" in (await gateway.handle("i3_workspaces", {}))[0].text
    assert "focus" in (await gateway.handle("i3_layout", {"window_id": 1, "op": "focus"}))[0].text
    moved = await gateway.handle("i3_move_to_workspace", {"window_id": 1, "workspace": "web"})
    assert "web" in moved[0].text
    await gateway.handle("annotate", {"x": 3, "y": 5, "shape": "box"})
    assert messages[-1] == {"op": "annotate", "x": 3, "y": 5, "shape": "box"}


async def test_cul_restart():
    async with CulClient(FAKE) as cul:
        before = await cul.call_tool("list_windows", {})
        with pytest.raises(ConnectionClosedError):
            await cul.call_tool("press_key", {"key": "CRASH"})
        after = await asyncio.wait_for(cul.call_tool("list_windows", {}), 10)
        assert before.structured_content["pid"] != after.structured_content["pid"]


async def test_gateway_stdio(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f'[paths]\nstate_dir="{tmp_path}/state"\nruns_dir="{tmp_path}/runs"\n'
        f'overlay_socket="{tmp_path}/overlay"\n[live]\npost_action_screenshot=false\n'
    )
    command = (
        "import asyncio; from fake_cul import run_stdio; "
        "from tandem import config, i3tools; from tandem.gateway.server import serve; "
        "from tandem.guard import Window; "
        "i3tools.visible_windows = lambda: [Window(1, 'editor', 'Notes', (0, 0, 80, 60), focused=True)]; "
        "asyncio.run(run_stdio(serve(config.load())))"
    )
    params = StdioServerParameters(
        command=sys.executable, args=["-c", command],
        env={"TANDEM_CUL_BIN": str(FAKE), "TANDEM_CONFIG": str(cfg), "PYTHONPATH": ".:tests"},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert "doctor" not in tools
        assert {"annotate", "i3_layout", "i3_workspaces", "i3_move_to_workspace"} <= tools.keys()
        assert "intent" not in tools["screenshot"].input_schema["properties"]
        for name in ("click", "run_batch", "annotate"):
            assert {"intent", "approval_id"} <= tools[name].input_schema["properties"].keys()
        error = await client.call_tool("press_key", {"key": "ERROR"})
        assert error.is_error and error.content[0].text == "cul error"
        denied = await client.call_tool("run_batch", {"steps": [{"tool": "doctor"}]})
        assert denied.is_error and denied.content[0].text.startswith("DENIED(tool)")
        assert denied.structured_content["step"] == 0
        windows = await client.call_tool("list_windows", {})
        assert not windows.is_error
        assert json.loads(windows.content[0].text) == windows.structured_content
        assert [w["window_id"] for w in windows.structured_content["windows"]] == [1]
        focused = await client.call_tool("focused_window", {})
        assert focused.structured_content["focused_window"] is None
        assert "Secret" not in focused.content[0].text


async def test_batch_refreshes_context_and_logs_partial_results(gateway, monkeypatch):
    windows = i3tools.visible_windows()
    messages = []
    monkeypatch.setattr(gateway.overlay, "send", messages.append)
    call = gateway.cul.call_tool

    async def switch_focus(name, args):
        result = await call(name, args)
        windows[0].focused, windows[1].focused = True, False
        return result

    monkeypatch.setattr(gateway.cul, "call_tool", switch_focus)
    with pytest.raises(BatchError, match=r"DENIED\(hidden\)") as caught:
        await gateway.handle("run_batch", {"stop_on_error": False, "steps": [
            {"tool": "type_text", "args": {"text": "first"}},
            {"tool": "press_key", "args": {"key": "Return"}},
            {"tool": "list_windows"},
        ]})
    assert caught.value.data["step"] == 1
    assert caught.value.data["results"][0]["result"]["ok"]
    assert [row["tool"] for row in logs(gateway)] == ["type_text", "press_key"]
    assert gateway.pending_text == {1: "first"}
    assert [m["op"] for m in messages] == ["pointer"]


async def test_batch_approval_matches_only_one_step(gateway):
    args = {"text": "send\n"}
    aid = gateway.approvals.request("type_text", {**args, "window_id": 1}, "test", "send")
    assert gateway.approvals.approve(aid)
    with pytest.raises(BatchError, match="NEEDS_APPROVAL") as caught:
        await gateway.handle("run_batch", {"approval_id": aid, "steps": [
            {"tool": "type_text", "args": {"text": "delete\n"}},
        ]})
    assert caught.value.data["step"] == 0
    with pytest.raises(BatchError, match="NEEDS_APPROVAL") as caught:
        await gateway.handle("run_batch", {"approval_id": aid, "steps": [
            {"tool": "list_windows"}, {"tool": "type_text", "args": args},
            {"tool": "type_text", "args": args}, {"tool": "list_windows"},
        ]})
    assert caught.value.data["step"] == 2
    assert len(caught.value.data["results"]) == 2
    assert aid not in gateway.log.steps.read_text()
    assert not gateway.pending_text


async def test_stop_interrupts_sleep(gateway):
    task = asyncio.create_task(gateway.handle("run_batch", {"steps": [
        {"sleep_ms": 30000}, {"tool": "press_key", "args": {"key": "a"}},
    ]}))
    await asyncio.sleep(0.02)
    state.stop(gateway.cfg, "manual")
    with pytest.raises(BatchError, match="STOPPED: manual"):
        await asyncio.wait_for(task, 1)
    assert [row["tool"] for row in logs(gateway)] == ["sleep_ms"]


async def test_pause_between_steps(gateway, monkeypatch):
    call = gateway.cul.call_tool

    async def pause(name, args):
        result = await call(name, args)
        state.update(gateway.cfg, mode="pause", reason="manual")
        return result

    monkeypatch.setattr(gateway.cul, "call_tool", pause)
    with pytest.raises(BatchError, match="PAUSED: manual") as caught:
        await gateway.handle("run_batch", {"steps": [{"tool": "list_windows"}, {"tool": "click"}]})
    assert caught.value.data["step"] == 1


async def test_hidden_apps_and_pids(gateway):
    for tool in ("list_apps", "list_windows"):
        content = await gateway.handle(tool, {})
        assert json.loads(content[0].text) == content.structured
        for secret in ("KeePassXC", "Secret", "912345", "912346", "alias"):
            assert secret not in content[0].text
        assert "editor" in content[0].text


async def test_snapshot_page_and_batch_replacement(gateway):
    windows = i3tools.visible_windows()
    windows.append(Window(5, "editor", "Other", (200, 200, 40, 40)))
    await gateway.handle("get_app_state", {})
    await gateway.handle("get_tree_page", {"snapshot_id": "tree-1"})
    await gateway.handle("click", {"element_index": 8})
    with pytest.raises(BatchError, match="najprv get_app_state") as caught:
        await gateway.handle("run_batch", {"steps": [
            {"tool": "get_app_state", "args": {"window_id": 5}},
            {"tool": "click", "args": {"window_id": 1, "element_index": 3, "snapshot_id": "tree-1"}},
        ]})
    assert caught.value.data["step"] == 1
    assert set(gateway.elements) == {(5, "tree-5")}


async def test_pending_reset(gateway):
    for tool, args in [
        ("type_text", {"text": "\r"}), ("type_text", {"text": "\n"}),
        ("click", {"x": 22, "y": 17}),
    ]:
        await gateway.handle("type_text", {"text": "su"})
        await gateway.handle(tool, args)
        assert not gateway.pending_text


async def test_key_by_key_submission(gateway):
    for key in ["Shift+s", "e", "x", "BackSpace", "Ctrl+C", "n", "d", "space", "1"]:
        await gateway.handle("press_key", {"key": key})
    assert gateway.pending_text == {1: "Send 1"}
    for key in ["Enter", "KP_Enter", "Ctrl+Return"]:
        with pytest.raises(GatewayError, match="category=send"):
            await gateway.handle("press_key", {"key": key})
    assert gateway.pending_text == {1: "Send 1"}


async def test_pending_survives_focus_activation_and_unrelated_click(gateway):
    windows = i3tools.visible_windows()
    editor = windows[1]
    other = Window(3, "editor", "Other", (200, 200, 80, 60))
    windows.append(other)
    await gateway.handle("type_text", {"text": "su"})
    await gateway.handle("activate_window", {"window_id": 3})
    editor.focused, other.focused = False, True
    await gateway.handle("press_key", {"key": "x"})
    assert gateway.pending_text == {1: "su", 3: "x"}
    await gateway.handle("click", {"x": 220, "y": 220})
    assert gateway.pending_text == {1: "su"}
    editor.focused, other.focused = True, False
    with pytest.raises(GatewayError, match="category=system"):
        await gateway.handle("type_text", {"text": "do"})
    windows.remove(editor)
    await gateway.handle("list_windows", {})
    assert not gateway.pending_text


async def test_approval_cannot_follow_focus(gateway):
    windows = i3tools.visible_windows()
    windows.append(Window(3, "editor", "Other", (200, 200, 80, 60)))
    args = {"text": "send"}
    with pytest.raises(GatewayError, match="NEEDS_APPROVAL"):
        await gateway.handle("type_text", args)
    aid = gateway.approvals.pending()[0]["id"]
    assert gateway.approvals.approve(aid)
    windows[1].focused, windows[2].focused = False, True
    with pytest.raises(GatewayError, match="NEEDS_APPROVAL"):
        await gateway.handle("type_text", {**args, "approval_id": aid})
    assert not gateway.pending_text
    windows[1].focused, windows[2].focused = True, False
    await gateway.handle("type_text", {**args, "approval_id": aid})
    assert gateway.pending_text == {1: "send"}


async def test_approval_cannot_follow_implicit_snapshot(gateway):
    await gateway.handle("get_app_state", {})
    args = {"element_index": 3}
    with pytest.raises(GatewayError, match="NEEDS_APPROVAL"):
        await gateway.handle("click", args)
    aid = gateway.approvals.pending()[0]["id"]
    assert gateway.approvals.approve(aid)
    gateway.elements[(1, "new")] = gateway.elements.pop((1, "tree-1"))
    with pytest.raises(GatewayError, match="NEEDS_APPROVAL"):
        await gateway.handle("click", {**args, "approval_id": aid})


async def test_mutations_pin_checked_window_before_focus_change(gateway, monkeypatch):
    windows = i3tools.visible_windows()
    windows.append(Window(3, "editor", "Other", (200, 200, 80, 60)))
    calls = []

    async def invoke(name, args):
        windows[0].focused, windows[1].focused = True, False
        calls.append((name, args))
        return types.CallToolResult(content=[])

    monkeypatch.setattr(gateway.cul, "call_tool", invoke)
    gateway.elements[(1, "tree")] = {1: {"name": "OK", "role": "button"}}
    for tool, args, wid in [
        ("press_key", {"key": "a"}, 1),
        ("type_text", {"text": "hello", "window_id": None}, 1),
        ("activate_window", {}, 1),
        ("move_window", {"x": 210, "y": 210}, 1),
        ("resize_window", {"width": 20, "height": 20}, 1),
        ("set_value", {"element_index": 1, "value": "ok"}, 1),
        ("perform_action", {"element_index": 1, "action": "click"}, 1),
        ("click", {"x": 210, "y": 210}, 3),
        ("scroll", {"x": 210, "y": 210, "direction": "down"}, 3),
        ("drag", {"start_x": 210, "start_y": 210, "end_x": 220, "end_y": 220}, 3),
    ]:
        windows[0].focused, windows[1].focused = False, True
        await gateway.handle(tool, args)
        assert calls[-1][0] == tool and calls[-1][1]["window_id"] == wid
    windows[0].focused, windows[1].focused = False, True
    await gateway.handle("press_key", {"title": "Notes", "key": "b"})
    assert calls[-1] == ("press_key", {"title": "Notes", "key": "b"})
    windows[0].focused, windows[1].focused = True, False
    with pytest.raises(GatewayError, match="hidden"):
        await gateway.handle("press_key", {"title": "Notes", "key": "c"})


async def test_client_ping_failure_and_timeout(monkeypatch):
    async def broken_ping():
        raise BrokenPipeError("gone")

    async with CulClient(FAKE) as cul:
        first = await cul.call_tool("list_windows", {})
        monkeypatch.setattr(cul._session, "send_ping", broken_ping)
        second = await cul.call_tool("press_key", {"key": "a"})
        assert first.structured_content["pid"] != second.structured_content["pid"]
        cul.timeout_s = 0.1
        with pytest.raises(TimeoutError, match="cul timeout"):
            await asyncio.wait_for(cul.call_tool("press_key", {"key": "HANG"}), 10)
        cul.timeout_s = 60
        third = await asyncio.wait_for(cul.call_tool("list_windows", {}), 10)
        assert second.structured_content["pid"] != third.structured_content["pid"]


async def test_batch_continues_only_after_tool_error(gateway):
    with pytest.raises(BatchError, match=r"DENIED\(hidden\)") as caught:
        await gateway.handle("run_batch", {"stop_on_error": False, "steps": [
            {"tool": "press_key", "args": {"key": "ERROR"}},
            {"tool": "screenshot", "args": {"full_screen": True}},
            {"tool": "click", "args": {"window_id": 1, "x": 42, "y": 32}},
        ]})
    assert caught.value.data["step"] == 2
    assert [r["ok"] for r in caught.value.data["results"]] == [False, True]
    with Image.open(io.BytesIO(png(caught.value.images))) as shot:
        assert shot.getpixel((20, 15)) == (0, 0, 0)


async def test_relative_points_become_absolute_and_are_checked(gateway, monkeypatch):
    calls = []

    async def invoke(name, args):
        calls.append((name, args))
        return types.CallToolResult(content=[])

    monkeypatch.setattr(gateway.cul, "call_tool", invoke)
    await gateway.handle("click", {"window_id": 1, "x": 5, "y": 5, "relative": True})
    assert calls[-1] == ("click", {"window_id": 1, "x": 25, "y": 15})
    with pytest.raises(GatewayError, match="hidden"):
        await gateway.handle("click", {"window_id": 1, "x": 25, "y": 25, "relative": True})
    with pytest.raises(GatewayError, match="mimo okna"):
        await gateway.handle("click", {"window_id": 1, "x": 500, "y": 5, "relative": True})
    with pytest.raises(GatewayError, match="window_id"):
        await gateway.handle("click", {"x": 5, "y": 5, "relative": True})
    assert len(calls) == 1


async def test_max_actions_stops_run(gateway, monkeypatch):
    async def invoke(name, args):
        return types.CallToolResult(content=[])

    monkeypatch.setattr(gateway.cul, "call_tool", invoke)
    gateway.max_actions = 2
    for _ in range(2):
        await gateway.handle("click", {"window_id": 1, "x": 25, "y": 15})
    await gateway.handle("list_windows", {})
    with pytest.raises(GatewayError, match="STOPPED"):
        await gateway.handle("click", {"window_id": 1, "x": 25, "y": 15})
