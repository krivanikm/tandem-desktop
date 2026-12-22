import dataclasses
import sys
import types

import pytest

from tandem import i3tools


def _ensure_guard(monkeypatch):
    try:
        from tandem.guard import Window
        return Window
    except ImportError:
        mod = types.ModuleType("tandem.guard")

        @dataclasses.dataclass
        class Window:
            id: int
            wm_class: str
            title: str
            bounds: tuple[int, int, int, int]
            visible: bool = True
            focused: bool = False
            workspace: str | None = None

        mod.Window = Window
        monkeypatch.setitem(sys.modules, "tandem.guard", mod)
        return Window


class Rect:
    def __init__(self, x, y, w, h):
        self.x = x
        self.y = y
        self.width = w
        self.height = h


class Con:
    def __init__(self, type="con", name=None, parent=None, **kw):
        self.type = type
        self.name = name
        self.parent = parent
        self.nodes = []
        self.floating_nodes = []
        self.window = None
        self.window_class = None
        self.focused = False
        self.floating = False
        self.rect = Rect(0, 0, 100, 100)
        for k, v in kw.items():
            setattr(self, k, v)

    def add(self, child, floating=False):
        child.parent = self
        if floating:
            self.floating_nodes.append(child)
        else:
            self.nodes.append(child)
        return child


class WS:
    def __init__(self, name, visible=True, focused=False, urgent=False, output="eDP-1"):
        self.name = name
        self.visible = visible
        self.focused = focused
        self.urgent = urgent
        self.output = output


class Reply:
    def __init__(self, success=True):
        self.success = success


class FakeConn:
    def __init__(self, tree, ws_list):
        self.tree = tree
        self.ws_list = ws_list
        self.commands = []

    def get_tree(self):
        return self.tree

    def get_workspaces(self):
        return self.ws_list

    def command(self, command):
        self.commands.append(command)
        return [Reply(True)]


def make_tree():
    root = Con(type="root")
    out = root.add(Con(type="output"))
    ws1 = out.add(Con(type="workspace", name="1"))
    ws2 = out.add(Con(type="workspace", name="2"))
    ws3 = out.add(Con(type="workspace", name="3"))

    tiled1 = ws1.add(Con(type="con"))
    a = tiled1.add(
        Con(
            window=101,
            name="Terminál",
            window_class="kitty",
            rect=Rect(0, 0, 1920, 1080),
            focused=False,
        )
    )
    b = tiled1.add(
        Con(
            window=102,
            name="Prehliadač",
            window_class="firefox",
            rect=Rect(0, 0, 1920, 1080),
            focused=True,
        )
    )
    c = ws1.add(
        Con(
            window=103,
            name="Plávajúce",
            window_class="mpv",
            rect=Rect(100, 100, 640, 480),
            floating="user_on",
        ),
        floating=True,
    )
    d = ws2.add(
        Con(
            window=201,
            name="Neviditeľné",
            window_class="code",
            rect=Rect(0, 0, 1920, 1080),
        )
    )
    e = ws3.add(
        Con(
            window=301,
            name="Iné viditeľné",
            window_class="gimp",
            rect=Rect(10, 20, 800, 600),
        )
    )
    empty = Con(type="workspace", name="__i3_scratch")
    out.add(empty)
    ws_list = [
        WS("1", visible=True, focused=True),
        WS("2", visible=False),
        WS("3", visible=True),
        WS("__i3_scratch", visible=False),
    ]
    return FakeConn(root, ws_list), [a, b, c, d, e]


def test_visible_windows_flags_and_mapping(monkeypatch):
    Window = _ensure_guard(monkeypatch)
    conn, _ = make_tree()
    wins = i3tools.visible_windows(conn=conn)
    assert all(isinstance(w, Window) for w in wins)
    by_id = {w.id: w for w in wins}
    assert set(by_id) == {101, 102, 103, 201, 301}
    assert by_id[101].bounds == (0, 0, 1920, 1080)
    assert by_id[101].wm_class == "kitty"
    assert by_id[101].title == "Terminál"
    assert by_id[101].visible is True
    assert by_id[102].focused is True
    assert by_id[103].visible is True
    assert by_id[201].visible is False
    assert by_id[301].visible is True
    assert by_id[101].workspace == "1"
    assert by_id[201].workspace == "2"


def test_visible_windows_order_floating_focused_rest(monkeypatch):
    _ensure_guard(monkeypatch)
    conn, _ = make_tree()
    wins = i3tools.visible_windows(conn=conn)
    ids = [w.id for w in wins]
    assert ids[:2] == [103, 102]
    assert set(ids[2:]) == {101, 201, 301}
    assert ids[2:] == [101, 201, 301]


def test_workspaces(monkeypatch):
    _ensure_guard(monkeypatch)
    conn, _ = make_tree()
    ws = i3tools.workspaces(conn=conn)
    assert ws == [
        {"name": "1", "visible": True, "focused": True, "urgent": False, "output": "eDP-1"},
        {"name": "2", "visible": False, "focused": False, "urgent": False, "output": "eDP-1"},
        {"name": "3", "visible": True, "focused": False, "urgent": False, "output": "eDP-1"},
        {"name": "__i3_scratch", "visible": False, "focused": False, "urgent": False, "output": "eDP-1"},
    ]


def test_move_to_workspace_command(monkeypatch):
    _ensure_guard(monkeypatch)
    conn, _ = make_tree()
    res = i3tools.move_to_workspace(102, "2: web", conn=conn)
    assert conn.commands == ['[id=102] move container to workspace "2: web"']
    assert res == {
        "ok": True,
        "command": '[id=102] move container to workspace "2: web"',
        "window_id": 102,
        "workspace": "2: web",
    }


@pytest.mark.parametrize(
    "name",
    ["1; exec rm -rf /", "2\nexec rm", "x" * 33, "", "ws|cat", "$(id)", "a/b"],
)
def test_move_to_workspace_rejects_injection(monkeypatch, name):
    _ensure_guard(monkeypatch)
    conn, _ = make_tree()
    with pytest.raises(ValueError):
        i3tools.move_to_workspace(101, name, conn=conn)
    assert conn.commands == []


def test_layout_accepts_all_ops(monkeypatch):
    _ensure_guard(monkeypatch)
    conn, _ = make_tree()
    for op in i3tools.LAYOUT_OPS:
        conn.commands.clear()
        res = i3tools.layout(101, op, conn=conn)
        expected = f"[id=101] layout {op}" if op in {"splith", "splitv", "tabbed", "stacking", "toggle split"} else f"[id=101] {op}"
        assert conn.commands == [expected]
        assert res["ok"] is True
        assert res["window_id"] == 101
        assert res["op"] == op


@pytest.mark.parametrize("op", ["kill", "exec rm -rf /", "splith; exec id", "", "move"])
def test_layout_rejects_unknown_op(monkeypatch, op):
    _ensure_guard(monkeypatch)
    conn, _ = make_tree()
    with pytest.raises(ValueError):
        i3tools.layout(101, op, conn=conn)
    assert conn.commands == []


@pytest.mark.parametrize("layout", ["tabbed", "stacked", "stacking"])
def test_tab_visibility_and_floating_focus_order(layout):
    from tandem.guard import Context, Guard

    ws = Con(type="workspace", name="1", focus=[10, 30, 20])
    tabs = ws.add(Con(id=10, layout=layout, focus=[12, 11]))
    tabs.add(Con(id=11)).add(Con(window=101))
    tabs.add(Con(id=12, window=102, focused=True))
    ws.add(Con(id=20, type="floating_con"), floating=True).add(Con(window=103))
    top = ws.add(Con(id=30, type="floating_con"), floating=True)
    top.add(Con(window=104, window_class="KeePassXC"))
    wins = i3tools.visible_windows(FakeConn(ws, [WS("1")]))
    assert [(w.id, w.visible) for w in wins] == [(104, True), (103, True), (102, True), (101, False)]
    guard = Guard({"hidden_wm_classes": ["keepassxc"]})
    assert guard.check("click", {"x": 1, "y": 2}, Context(wins)).action == "deny"


@pytest.mark.parametrize("mode,visible", [(1, {102, 301}), (2, {102})])
def test_fullscreen_blocks_click_through_floating_window(mode, visible):
    from tandem.guard import Context, Guard

    conn, (_, fullscreen, _, _, other) = make_tree()
    fullscreen.fullscreen_mode = mode
    fullscreen.window_class = "KeePassXC"
    other.fullscreen_mode = 1
    wins = i3tools.visible_windows(conn)
    assert {w.id for w in wins if w.visible} == visible
    guard = Guard({"hidden_wm_classes": ["keepassxc"]})
    decision = guard.check("click", {"x": 150, "y": 150}, Context(wins))
    assert decision.action == "deny" and decision.target.id == 102


def test_fullscreen_container_keeps_visible_descendants():
    conn, (first, _, _, _, _) = make_tree()
    first.parent.fullscreen_mode = 1
    assert {w.id for w in i3tools.visible_windows(conn) if w.visible} == {101, 102, 301}
