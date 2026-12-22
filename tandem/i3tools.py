import re

import i3ipc

LAYOUT_OPS = {
    "splith",
    "splitv",
    "tabbed",
    "stacking",
    "toggle split",
    "floating toggle",
    "fullscreen toggle",
    "move left",
    "move right",
    "move up",
    "move down",
    "focus",
}

_WORKSPACE_RE = re.compile(r"[\w :.-]{1,32}")

_LAYOUT_SUBCMDS = {"splith", "splitv", "tabbed", "stacking", "toggle split"}


def _connection(conn):
    return conn if conn is not None else i3ipc.Connection()


def _walk(con, visible=True, fullscreen=0):
    if getattr(con, "type", None) in ("con", "floating_con"):
        mode = getattr(con, "fullscreen_mode", 0)
        if mode:
            fullscreen = max(fullscreen, mode)
            visible = True
    yield con, visible, fullscreen
    focus = {cid: i for i, cid in enumerate(getattr(con, "focus", None) or [])}

    def rank(child):
        return focus.get(getattr(child, "id", None), len(focus) + (not getattr(child, "focused", False)))

    for child in sorted(getattr(con, "floating_nodes", None) or [], key=rank):
        yield from _walk(child, visible, fullscreen)
    single = getattr(con, "layout", None) in ("tabbed", "stacked", "stacking")
    for i, child in enumerate(sorted(getattr(con, "nodes", None) or [], key=rank)):
        yield from _walk(child, visible and (not single or i == 0), fullscreen)


def _workspace_name(con):
    cur = con
    while cur is not None:
        if getattr(cur, "type", None) == "workspace":
            return getattr(cur, "name", None)
        cur = getattr(cur, "parent", None)
    return None


def _is_floating(con):
    cur = con
    while cur is not None:
        kind = getattr(cur, "type", None)
        if kind == "floating_con":
            return True
        if kind in ("workspace", "output", "root"):
            break
        value = getattr(cur, "floating", False)
        if isinstance(value, bool):
            if value:
                return True
        elif isinstance(value, str) and value and value not in ("auto_off", "user_off"):
            return True
        cur = getattr(cur, "parent", None)
    return False


def visible_windows(conn=None) -> list:
    from tandem.guard import Window

    connection = _connection(conn)
    vis = {ws.name: bool(ws.visible) for ws in connection.get_workspaces()}
    tree = connection.get_tree()
    result = []
    fullscreen_workspaces = set()
    global_fullscreen = False
    for con, shown, fullscreen in _walk(tree):
        wid = getattr(con, "window", None)
        if not wid:
            continue
        ws_name = _workspace_name(con)
        if fullscreen:
            fullscreen_workspaces.add(ws_name)
            if fullscreen == 2:
                global_fullscreen = True
        rect = con.rect
        bounds = (int(rect.x), int(rect.y), int(rect.width), int(rect.height))
        wm_class = getattr(con, "window_class", None) or getattr(con, "app_id", None) or ""
        title = getattr(con, "name", None) or getattr(con, "window_title", None) or ""
        focused = bool(getattr(con, "focused", False))
        floating = _is_floating(con)
        visible = shown and vis.get(ws_name, False)
        result.append(
            (
                not floating,
                fullscreen,
                Window(
                    id=int(wid),
                    wm_class=wm_class,
                    title=title,
                    bounds=bounds,
                    visible=visible,
                    focused=focused,
                    workspace=ws_name,
                ),
            )
        )
    result.sort(key=lambda item: item[0])
    windows = []
    for _, fullscreen, window in result:
        if global_fullscreen:
            window.visible = window.visible and fullscreen == 2
        elif window.workspace in fullscreen_workspaces and not fullscreen:
            window.visible = False
        windows.append(window)
    return windows


def workspaces(conn=None) -> list[dict]:
    connection = _connection(conn)
    out = []
    for ws in connection.get_workspaces():
        out.append(
            {
                "name": ws.name,
                "visible": bool(ws.visible),
                "focused": bool(getattr(ws, "focused", False)),
                "urgent": bool(getattr(ws, "urgent", False)),
                "output": getattr(ws, "output", None),
            }
        )
    return out


def _validate_workspace(workspace: str) -> str:
    if not isinstance(workspace, str) or not _WORKSPACE_RE.fullmatch(workspace):
        raise ValueError(f"invalid workspace name: {workspace!r}")
    return workspace


def _validate_op(op: str) -> str:
    if op not in LAYOUT_OPS:
        raise ValueError(f"invalid layout op: {op!r}")
    return op


def _window_id(window_id: int) -> int:
    if isinstance(window_id, bool) or not isinstance(window_id, int):
        raise ValueError(f"invalid window id: {window_id!r}")
    return window_id


def _command_result(connection, command: str, extra: dict) -> dict:
    replies = connection.command(command)
    if isinstance(replies, list):
        ok = all(bool(getattr(reply, "success", False)) for reply in replies)
    elif replies is None:
        ok = True
    else:
        ok = bool(getattr(replies, "success", replies))
    return {"ok": ok, "command": command, **extra}


def move_to_workspace(window_id: int, workspace: str, conn=None) -> dict:
    wid = _window_id(window_id)
    ws = _validate_workspace(workspace)
    command = f'[id={wid}] move container to workspace "{ws}"'
    return _command_result(_connection(conn), command, {"window_id": wid, "workspace": ws})


def layout(window_id: int, op: str, conn=None) -> dict:
    wid = _window_id(window_id)
    checked = _validate_op(op)
    command = f"[id={wid}] layout {checked}" if checked in _LAYOUT_SUBCMDS else f"[id={wid}] {checked}"
    return _command_result(_connection(conn), command, {"window_id": wid, "op": checked})
