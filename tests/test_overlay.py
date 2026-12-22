import json
import os
import socket
import stat
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from tandem import state
from tandem.live.overlay import OverlayApp, OverlayModel
from tandem.live.overlay_client import OverlayClient


def test_pointer_validation():
    clock = [10.0]
    model = OverlayModel(now=lambda: clock[0])
    assert model.handle({"op": "pointer", "x": 5, "y": 6, "action": "click", "label": "ok"}) == {"ok": True}
    assert model.pointer["x"] == 5
    assert model.pointer["y"] == 6
    assert model.handle({"op": "pointer", "x": "5", "y": 6, "action": "click"})["ok"] is False
    assert model.handle({"op": "pointer", "x": 5, "y": 6, "action": "fly"})["ok"] is False
    assert model.handle({"op": "pointer", "x": 5, "y": 6, "action": "click", "label": 3})["ok"] is False
    assert model.pointer["x"] == 5
    clock[0] = 10.2
    assert model.handle({"op": "pointer", "x": 50, "y": 60, "action": "type", "label": "a"}) == {"ok": True}
    assert model.pointer["from_x"] == 5
    assert model.pointer["from_y"] == 6
    assert model.pointer["x"] == 50


def test_unknown_and_invalid_messages():
    model = OverlayModel(now=lambda: 1.0)
    assert model.handle("nope")["ok"] is False
    assert model.handle({})["ok"] is False
    assert model.handle({"op": "bogus"})["ok"] is False
    assert model.handle({"op": "status", "mode": "flying"})["ok"] is False
    assert model.handle({"op": "status", "mode": "run", "text": 5})["ok"] is False
    assert model.handle({"op": "hide"}) == {"ok": True}
    assert model.hidden is True
    assert model.handle({"op": "show"}) == {"ok": True}
    assert model.hidden is False


def test_annotations_ttl_expiry():
    clock = [0.0]
    model = OverlayModel(now=lambda: clock[0])
    msg = {
        "op": "annotate",
        "id": "a1",
        "shape": "arrow",
        "x": 1,
        "y": 2,
        "x2": 30,
        "y2": 40,
        "color": "#00ff00",
        "ttl_ms": 1000,
    }
    assert model.handle(msg) == {"ok": True}
    assert len(model.annotations()) == 1
    assert model.annotations()[0]["id"] == "a1"
    clock[0] = 0.999
    assert len(model.annotations()) == 1
    clock[0] = 1.0
    assert model.annotations() == []
    assert model.handle({**msg, "ttl_ms": 0})["ok"] is False
    assert model.handle({**msg, "color": "red"})["ok"] is False
    assert model.handle({**msg, "shape": "star"})["ok"] is False
    assert model.handle({**msg, "id": ""})["ok"] is False
    assert model.handle({**msg, "x": "1"})["ok"] is False
    model.handle({**msg, "ttl_ms": 2000})
    assert len(model.annotations()) == 1
    assert model.handle({"op": "clear"}) == {"ok": True}
    assert model.annotations() == []


def test_annotation_replace_and_status():
    clock = [5.0]
    model = OverlayModel(now=lambda: clock[0])
    model.handle({"op": "annotate", "id": "x", "shape": "box", "x": 0, "y": 0, "w": 10, "h": 10, "ttl_ms": 100})
    model.handle({"op": "annotate", "id": "x", "shape": "text", "x": 0, "y": 0, "text": "hi", "ttl_ms": 500})
    anns = model.annotations()
    assert len(anns) == 1
    assert anns[0]["shape"] == "text"
    clock[0] = 5.2
    assert len(model.annotations()) == 1
    assert model.handle({"op": "status", "mode": "pause", "text": "manual"}) == {"ok": True}
    assert model.status == {"mode": "pause", "text": "manual"}
    assert model.handle({"op": "status", "mode": "idle"}) == {"ok": True}
    assert model.status == {"mode": "idle", "text": ""}


def _monitor(x, y, width, height):
    geometry = SimpleNamespace(x=x, y=y, width=width, height=height)
    return SimpleNamespace(get_geometry=lambda: geometry)


@pytest.fixture
def build_app(monkeypatch):
    def build(monitors=(), primary=None):
        display = Mock(spec=["get_n_monitors", "get_monitor", "get_primary_monitor", "sync"])
        display.get_n_monitors.return_value = len(monitors)
        display.get_monitor.side_effect = monitors
        display.get_primary_monitor.return_value = primary
        gtk = SimpleNamespace(
            Window=Mock(side_effect=lambda **kwargs: Mock()),
            WindowType=SimpleNamespace(POPUP=1),
        )
        gdk = SimpleNamespace(
            Display=SimpleNamespace(get_default=lambda: display),
            Screen=SimpleNamespace(get_default=lambda: None),
            WindowTypeHint=SimpleNamespace(NOTIFICATION=1),
        )
        glib = SimpleNamespace(IO_IN=1, IO_HUP=2, IO_ERR=4, io_add_watch=Mock())
        monkeypatch.setitem(sys.modules, "gi", SimpleNamespace(require_version=Mock()))
        monkeypatch.setitem(sys.modules, "gi.repository", SimpleNamespace(Gtk=gtk, Gdk=gdk, GLib=glib))
        monkeypatch.setitem(sys.modules, "cairo", SimpleNamespace(Region=Mock()))
        return OverlayApp({}, OverlayModel())

    return build


@pytest.mark.parametrize("primary_index", [None, 1])
def test_build_windows_uses_gtk3_monitors_and_click_through_popups(build_app, primary_index):
    rects = [(-1920, 0, 1920, 1080), (0, 0, 2560, 1440)]
    monitors = [_monitor(*rect) for rect in rects]
    primary = monitors[primary_index] if primary_index is not None else None
    app = build_app(monitors, primary)
    display = app.Gdk.Display.get_default()

    display.get_n_monitors.assert_called_once_with()
    assert display.get_monitor.call_args_list == [call(0), call(1)]
    assert app.Gtk.Window.call_args_list == [call(type=app.Gtk.WindowType.POPUP)] * 2
    assert [rect for _, rect in app.windows] == rects
    assert app.primary == rects[primary_index if primary_index is not None else 0]
    for window, (x, y, width, height) in app.windows:
        window.move.assert_called_once_with(x, y)
        window.set_default_size.assert_called_once_with(width, height)
        assert window.method_calls[-2:] == [
            call.input_shape_combine_region(app.cairo.Region.return_value),
            call.show_all(),
        ]


def test_handle_message_maps_windows_and_syncs_display(build_app):
    app = build_app([_monitor(0, 0, 1920, 1080)])
    window, _ = app.windows[0]
    display = app.Gdk.Display.get_default()
    window.show_all.reset_mock()

    assert app.handle_message(None)["ok"] is False
    assert app.handle_message({"op": "status", "mode": "run", "text": "socket"}) == {"ok": True}
    assert app.model.status == {"mode": "run", "text": "socket"}
    window.hide.assert_not_called()
    window.show_all.assert_not_called()
    display.sync.assert_not_called()

    assert app.handle_message({"op": "hide"}) == {"ok": True}
    assert app.model.hidden is True
    window.hide.assert_called_once_with()
    display.sync.assert_called_once_with()

    assert app.handle_message({"op": "show"}) == {"ok": True}
    assert app.model.hidden is False
    window.show_all.assert_called_once_with()
    assert display.sync.call_count == 2


def test_poll_state_preserves_socket_status_until_mode_or_text_changes(build_app, monkeypatch):
    loaded = state.State(mode="run", message="state file")
    monkeypatch.setattr(state, "load", lambda cfg: loaded)
    app = build_app()

    assert app._poll_state() is True
    assert app.model.status == {"mode": "run", "text": "state file"}
    assert app.handle_message({"op": "status", "mode": "pause", "text": "socket"}) == {"ok": True}
    loaded.step += 1
    assert app._poll_state() is True
    assert app.model.status == {"mode": "pause", "text": "socket"}

    loaded.message = "updated"
    assert app._poll_state() is True
    assert app.model.status == {"mode": "run", "text": "updated"}
    loaded.mode = "stop"
    assert app._poll_state() is True
    assert app.model.status == {"mode": "stop", "text": "updated"}


def test_server_binds_with_private_permissions(build_app, tmp_path, monkeypatch):
    app = build_app()
    path = tmp_path / "private" / "overlay.sock"
    chmod = os.chmod
    bound_modes = []

    def record_chmod(target, mode):
        bound_modes.append(stat.S_IMODE(path.stat().st_mode))
        chmod(target, mode)

    monkeypatch.setattr(os, "chmod", record_chmod)
    old_umask = os.umask(0o022)
    try:
        app.start_server(path)
    finally:
        restored_umask = os.umask(old_umask)

    with app.server_socket:
        assert restored_umask == 0o022
        assert bound_modes == [0o600]
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize("overflow", [b"x", b"x\n"])
def test_server_closes_client_for_line_over_1_mib(build_app, overflow):
    app = build_app()
    conn = Mock(spec=socket.socket)
    app.clients[conn] = b""
    conn.recv.return_value = b'{"op":"status","mode":"run","text":"socket"}\n'
    assert app._on_client(3, app.GLib.IO_IN, conn) is True
    conn.sendall.assert_called_once_with(b'{"ok": true}\n')
    assert app.model.status == {"mode": "run", "text": "socket"}

    conn.recv.return_value = b"x" * 65536
    for _ in range(16):
        assert app._on_client(3, app.GLib.IO_IN, conn) is True
    assert len(app.clients[conn]) == 1024 * 1024
    conn.close.assert_not_called()

    conn.recv.return_value = overflow
    assert app._on_client(3, app.GLib.IO_IN, conn) is False
    assert conn not in app.clients
    conn.close.assert_called_once_with()


def _fake_server(path, response):
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen(1)
    received = []

    def worker():
        try:
            conn, _ = srv.accept()
            with conn:
                data = b""
                while b"\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                received.append(json.loads(data.split(b"\n", 1)[0].decode()))
                conn.sendall((json.dumps(response) + "\n").encode())
        finally:
            srv.close()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return thread, received


def test_client_send_against_fake_server(tmp_path):
    path = tmp_path / "overlay.sock"
    thread, received = _fake_server(path, {"ok": True})
    client = OverlayClient(path)
    assert client.send({"op": "pointer", "x": 1, "y": 2, "action": "click", "label": "k"}) is True
    thread.join(timeout=2)
    assert received == [{"op": "pointer", "x": 1, "y": 2, "action": "click", "label": "k"}]


def test_client_returns_false_when_not_running(tmp_path):
    client = OverlayClient(tmp_path / "missing.sock")
    assert client.send({"op": "hide"}) is False


def test_client_returns_false_on_error_response(tmp_path):
    path = tmp_path / "overlay.sock"
    thread, _ = _fake_server(path, {"ok": False, "error": "bad"})
    client = OverlayClient(path)
    assert client.send({"op": "bogus"}) is False
    thread.join(timeout=2)


def test_client_never_raises_on_bad_msg(tmp_path):
    client = OverlayClient(tmp_path / "missing.sock")
    assert client.send(object()) is False


def test_pointer_cleared_when_run_ends_or_goes_stale():
    clock = [1.0]
    model = OverlayModel(now=lambda: clock[0])
    model.handle({"op": "pointer", "x": 10, "y": 10, "action": "key", "label": "Enter"})
    model.handle({"op": "status", "mode": "run", "text": ""})
    assert model.active_pointer() is not None
    model.handle({"op": "status", "mode": "idle", "text": ""})
    assert model.active_pointer() is None
    model.handle({"op": "pointer", "x": 10, "y": 10, "action": "key", "label": "Enter"})
    clock[0] += 11
    assert model.active_pointer() is None
