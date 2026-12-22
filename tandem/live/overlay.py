import json
import math
import os
import re
import socket
import time
from pathlib import Path

from tandem import config, state

SHAPES = ("arrow", "box", "circle", "text")
ACTIONS = ("click", "drag", "type", "key", "scroll")
MODES = ("idle", "run", "pause", "stop")
MODE_COLORS = {
    "idle": None,
    "run": "#2f81f7",
    "pause": "#f5c518",
    "stop": "#e5484d",
}
MODE_LABELS = {
    "run": "RUN",
    "pause": "PAUZA",
    "stop": "STOP",
    "idle": "IDLE",
}
POINTER_TTL_S = 10.0
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
MAX_CLIENT_LINE_BYTES = 1024 * 1024


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class OverlayModel:
    def __init__(self, now=time.monotonic):
        self.now = now
        self.hidden = False
        self.pointer = None
        self.status = {"mode": "idle", "text": ""}
        self._annotations = {}

    def _ok(self):
        return {"ok": True}

    def _err(self, error):
        return {"ok": False, "error": error}

    def handle(self, msg):
        if not isinstance(msg, dict):
            return self._err("message must be an object")
        op = msg.get("op")
        if not isinstance(op, str):
            return self._err("missing op")
        if op == "hide":
            self.hidden = True
            return self._ok()
        if op == "show":
            self.hidden = False
            return self._ok()
        if op == "pointer":
            return self._handle_pointer(msg)
        if op == "annotate":
            return self._handle_annotate(msg)
        if op == "clear":
            self._annotations.clear()
            self.pointer = None
            return self._ok()
        if op == "status":
            return self._handle_status(msg)
        return self._err(f"unknown op {op}")

    def _handle_pointer(self, msg):
        x = msg.get("x")
        y = msg.get("y")
        if not _is_int(x) or not _is_int(y):
            return self._err("pointer x,y must be ints")
        action = msg.get("action")
        if action not in ACTIONS:
            return self._err("invalid action")
        label = msg.get("label", "")
        if not isinstance(label, str):
            return self._err("label must be string")
        ts = self.now()
        prev = self.pointer
        from_x = prev["x"] if prev else x
        from_y = prev["y"] if prev else y
        self.pointer = {
            "x": x,
            "y": y,
            "from_x": from_x,
            "from_y": from_y,
            "action": action,
            "label": label,
            "ts": ts,
        }
        return self._ok()

    def _handle_annotate(self, msg):
        ann_id = msg.get("id")
        if not isinstance(ann_id, str) or not ann_id:
            return self._err("id must be non-empty string")
        shape = msg.get("shape")
        if shape not in SHAPES:
            return self._err("invalid shape")
        coords = {}
        for key in ("x", "y", "x2", "y2", "w", "h"):
            value = msg.get(key, 0)
            if not _is_int(value):
                return self._err(f"{key} must be int")
            coords[key] = value
        text = msg.get("text", "")
        if not isinstance(text, str):
            return self._err("text must be string")
        color = msg.get("color", "#ff3b30")
        if not isinstance(color, str) or not COLOR_RE.match(color):
            return self._err("color must be #rrggbb")
        ttl_ms = msg.get("ttl_ms", 3000)
        if not _is_num(ttl_ms) or ttl_ms <= 0:
            return self._err("ttl_ms must be positive")
        now = self.now()
        self._annotations[ann_id] = {
            "id": ann_id,
            "shape": shape,
            **coords,
            "text": text,
            "color": color,
            "ttl_ms": ttl_ms,
            "created": now,
            "expires": now + ttl_ms / 1000.0,
        }
        return self._ok()

    def _handle_status(self, msg):
        mode = msg.get("mode")
        if mode not in MODES:
            return self._err("invalid mode")
        text = msg.get("text", "")
        if not isinstance(text, str):
            return self._err("text must be string")
        self.status = {"mode": mode, "text": text}
        if mode in ("idle", "stop"):
            self.pointer = None
        return self._ok()

    def active_pointer(self):
        if self.pointer is not None and self.now() - self.pointer["ts"] > POINTER_TTL_S:
            self.pointer = None
        return self.pointer

    def active_annotations(self):
        now = self.now()
        for key in list(self._annotations):
            if self._annotations[key]["expires"] <= now:
                del self._annotations[key]
        return list(self._annotations.values())

    def annotations(self):
        return self.active_annotations()


def _hex_rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


class OverlayApp:
    def __init__(self, cfg, model):
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk, GLib, Gtk
        import cairo
        self.cfg = cfg
        self.model = model
        self.Gtk = Gtk
        self.Gdk = Gdk
        self.GLib = GLib
        self.cairo = cairo
        self.windows = []
        self.server_socket = None
        self.clients = {}
        self.server_path = None
        self.primary = (0, 0, 1, 1)
        self._last_polled_status = None
        self._build_windows()

    def _build_windows(self):
        Gtk = self.Gtk
        Gdk = self.Gdk
        display = Gdk.Display.get_default()
        if display is None:
            return
        screen = Gdk.Screen.get_default()
        visual = screen.get_rgba_visual() if screen else None
        primary = display.get_primary_monitor()
        for index in range(display.get_n_monitors()):
            monitor = display.get_monitor(index)
            geo = monitor.get_geometry()
            win = Gtk.Window(type=Gtk.WindowType.POPUP)
            win.set_decorated(False)
            win.set_skip_taskbar_hint(True)
            win.set_skip_pager_hint(True)
            win.set_keep_above(True)
            win.set_accept_focus(False)
            win.set_focus_on_map(False)
            win.set_app_paintable(True)
            try:
                win.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
            except Exception:
                pass
            if visual is not None:
                try:
                    win.set_visual(visual)
                except Exception:
                    pass
            win.move(geo.x, geo.y)
            win.set_default_size(geo.width, geo.height)
            win.set_size_request(geo.width, geo.height)
            rect = (geo.x, geo.y, geo.width, geo.height)
            win.connect("draw", self._on_draw, rect)
            win.input_shape_combine_region(self.cairo.Region())
            win.show_all()
            self.windows.append((win, rect))
            if index == 0 or monitor == primary:
                self.primary = rect

    def _rounded_rect(self, cr, x, y, w, h, r):
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def _draw_pointer(self, cr, pointer, now):
        r = self.model
        progress = (now - pointer["ts"]) / 0.15
        if progress < 0:
            progress = 0.0
        if progress > 1:
            progress = 1.0
        eased = 1 - (1 - progress) ** 3
        cx = pointer["from_x"] + (pointer["x"] - pointer["from_x"]) * eased
        cy = pointer["from_y"] + (pointer["y"] - pointer["from_y"]) * eased
        elapsed = now - pointer["ts"]
        if pointer["action"] == "click" and 0 <= elapsed <= 0.45:
            t = elapsed / 0.45
            radius = 10 + t * 42
            cr.set_source_rgba(1, 0.25, 0.25, 1 - t)
            cr.set_line_width(3)
            cr.arc(cx, cy, radius, 0, 2 * math.pi)
            cr.stroke()
        cr.set_source_rgba(0, 0, 0, 0.75)
        cr.arc(cx, cy, 12, 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgba(1, 1, 1, 0.95)
        cr.set_line_width(2.5)
        cr.arc(cx, cy, 12, 0, 2 * math.pi)
        cr.stroke()
        action_colors = {
            "click": (1, 0.3, 0.3, 1),
            "drag": (0.3, 0.8, 1, 1),
            "type": (0.5, 1, 0.5, 1),
            "key": (1, 0.8, 0.3, 1),
            "scroll": (0.8, 0.5, 1, 1),
        }
        col = action_colors.get(pointer["action"], (1, 1, 1, 1))
        cr.set_source_rgba(*col)
        cr.arc(cx, cy, 5, 0, 2 * math.pi)
        cr.fill()
        label = pointer.get("label", "")
        if label:
            cr.select_font_face("Sans", self.cairo.FONT_SLANT_NORMAL, self.cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(12)
            ext = cr.text_extents(label)
            lw = ext.width + 14
            lh = 24
            lx = cx + 18
            ly = cy + 18
            cr.set_source_rgba(0.08, 0.08, 0.1, 0.88)
            self._rounded_rect(cr, lx, ly, lw, lh, 6)
            cr.fill()
            cr.set_source_rgba(1, 1, 1, 0.95)
            cr.move_to(lx + 7, ly + 17)
            cr.show_text(label)

    def _draw_annotations(self, cr):
        for ann in self.model.active_annotations():
            r, g, b = _hex_rgb(ann["color"])
            shape = ann["shape"]
            x = ann["x"]
            y = ann["y"]
            x2 = ann["x2"]
            y2 = ann["y2"]
            w = ann["w"]
            h = ann["h"]
            cr.set_source_rgba(r, g, b, 1)
            if shape == "arrow":
                cr.set_line_width(4)
                cr.move_to(x, y)
                cr.line_to(x2, y2)
                cr.stroke()
                angle = math.atan2(y2 - y, x2 - x)
                length = 16
                for delta in (math.pi * 0.82, -math.pi * 0.82):
                    cr.move_to(x2, y2)
                    cr.line_to(x2 + length * math.cos(angle + delta), y2 + length * math.sin(angle + delta))
                cr.stroke()
            elif shape == "box":
                cr.set_source_rgba(r, g, b, 0.14)
                cr.rectangle(x, y, w, h)
                cr.fill()
                cr.set_source_rgba(r, g, b, 1)
                cr.set_line_width(3)
                cr.rectangle(x, y, w, h)
                cr.stroke()
            elif shape == "circle":
                cx = x + w / 2.0
                cy = y + h / 2.0
                rx = abs(w) / 2.0
                ry = abs(h) / 2.0
                if rx > 0 and ry > 0:
                    cr.save()
                    cr.translate(cx, cy)
                    cr.scale(rx, ry)
                    cr.arc(0, 0, 1, 0, 2 * math.pi)
                    cr.restore()
                    cr.set_source_rgba(r, g, b, 0.14)
                    cr.fill_preserve()
                    cr.set_source_rgba(r, g, b, 1)
                    cr.set_line_width(3)
                    cr.stroke()
            elif shape == "text":
                text = ann["text"]
                if text:
                    cr.select_font_face("Sans", self.cairo.FONT_SLANT_NORMAL, self.cairo.FONT_WEIGHT_BOLD)
                    cr.set_font_size(15)
                    ext = cr.text_extents(text)
                    bw = ext.width + 16
                    bh = 26
                    cr.set_source_rgba(r, g, b, 0.88)
                    self._rounded_rect(cr, x - 4, y - 19, bw, bh, 6)
                    cr.fill()
                    cr.set_source_rgba(1, 1, 1, 0.98)
                    cr.move_to(x + 4, y)
                    cr.show_text(text)

    def _on_draw(self, widget, cr, rect):
        cairo = self.cairo
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        if self.model.hidden:
            return False
        ox, oy, ow, oh = rect
        cr.save()
        cr.translate(-ox, -oy)
        mode = self.model.status.get("mode", "idle")
        color = MODE_COLORS.get(mode)
        if color is not None:
            r, g, b = _hex_rgb(color)
            cr.set_source_rgba(r, g, b, 0.95)
            cr.set_line_width(3)
            cr.rectangle(ox + 1.5, oy + 1.5, ow - 3, oh - 3)
            cr.stroke()
        self._draw_annotations(cr)
        pointer = self.model.active_pointer()
        if pointer is not None:
            self._draw_pointer(cr, pointer, self.model.now())
        if mode != "idle":
            px, py, pw, ph = self.primary
            label = MODE_LABELS.get(mode, mode.upper())
            text = self.model.status.get("text", "")
            full = f"{label} · {text}" if text else label
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(12)
            ext = cr.text_extents(full)
            pill_w = ext.width + 24
            pill_h = 26
            mx = px + pw - pill_w - 14
            my = py + 14
            r, g, b = _hex_rgb(color)
            cr.set_source_rgba(r, g, b, 0.88)
            self._rounded_rect(cr, mx, my, pill_w, pill_h, 13)
            cr.fill()
            cr.set_source_rgba(1, 1, 1, 0.98)
            cr.move_to(mx + 12, my + 18)
            cr.show_text(full)
        cr.restore()
        return False

    def _tick(self):
        if not self.model.hidden:
            for win, _ in self.windows:
                win.queue_draw()
        return True

    def _poll_state(self):
        try:
            st = state.load(self.cfg)
        except Exception:
            return True
        mode = st.mode if st.mode in MODES else "idle"
        text = st.message or st.reason or st.app or ""
        status = (mode, text)
        if status != self._last_polled_status:
            self._last_polled_status = status
            self.model.handle({"op": "status", "mode": mode, "text": text})
        return True

    def _set_mapped(self, mapped):
        for win, _ in self.windows:
            if mapped:
                win.show_all()
            else:
                win.hide()
        try:
            display = self.Gdk.Display.get_default()
            if display is not None:
                display.sync()
        except Exception:
            pass

    def handle_message(self, msg):
        op = msg.get("op") if isinstance(msg, dict) else None
        result = self.model.handle(msg)
        if result.get("ok") and op == "hide":
            self._set_mapped(False)
        elif result.get("ok") and op == "show":
            self._set_mapped(True)
        return result

    def start_server(self, path):
        self.server_path = Path(path)
        self.server_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            if self.server_path.exists():
                self.server_path.unlink()
        except OSError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)
        try:
            srv.bind(str(self.server_path))
        finally:
            os.umask(old_umask)
        os.chmod(self.server_path, 0o600)
        srv.listen(8)
        srv.setblocking(False)
        self.server_socket = srv
        self.GLib.io_add_watch(srv.fileno(), self.GLib.IO_IN | self.GLib.IO_HUP | self.GLib.IO_ERR, self._on_accept)

    def _on_accept(self, fd, cond):
        try:
            while True:
                conn, _ = self.server_socket.accept()
                conn.setblocking(False)
                self.clients[conn] = b""
                self.GLib.io_add_watch(
                    conn.fileno(),
                    self.GLib.IO_IN | self.GLib.IO_HUP | self.GLib.IO_ERR,
                    self._on_client,
                    conn,
                )
        except BlockingIOError:
            pass
        except OSError:
            pass
        return True

    def _close_client(self, conn):
        self.clients.pop(conn, None)
        try:
            conn.close()
        except OSError:
            pass

    def _on_client(self, fd, cond, conn):
        if conn not in self.clients:
            return False
        try:
            data = conn.recv(65536)
        except BlockingIOError:
            return True
        except OSError:
            self._close_client(conn)
            return False
        if not data:
            self._close_client(conn)
            return False
        buf = self.clients[conn] + data
        while True:
            line, newline, remainder = buf.partition(b"\n")
            if len(line) > MAX_CLIENT_LINE_BYTES:
                self._close_client(conn)
                return False
            if not newline:
                self.clients[conn] = buf
                return True
            buf = remainder
            if not line.strip():
                continue
            try:
                msg = json.loads(line.decode("utf-8"))
                result = self.handle_message(msg)
            except Exception as exc:
                result = {"ok": False, "error": str(exc)}
            try:
                payload = json.dumps(result, ensure_ascii=False).encode("utf-8") + b"\n"
                conn.sendall(payload)
            except OSError:
                self._close_client(conn)
                return False

    def run(self):
        GLib = self.GLib
        loop = GLib.MainLoop()
        import signal as _signal

        def _quit(*_args):
            loop.quit()
            return False

        try:
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, _signal.SIGINT, _quit)
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, _signal.SIGTERM, _quit)
        except Exception:
            pass
        self._poll_state()
        GLib.timeout_add(16, self._tick)
        GLib.timeout_add(200, self._poll_state)
        try:
            loop.run()
        finally:
            for conn in list(self.clients):
                self._close_client(conn)
            if self.server_socket is not None:
                try:
                    self.server_socket.close()
                except OSError:
                    pass
            if self.server_path is not None:
                try:
                    self.server_path.unlink()
                except OSError:
                    pass
        return 0


def main(argv):
    cfg = config.load()
    sock_path = config.path(cfg, "overlay_socket")
    model = OverlayModel()
    app = OverlayApp(cfg, model)
    app.start_server(sock_path)
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main([]))
