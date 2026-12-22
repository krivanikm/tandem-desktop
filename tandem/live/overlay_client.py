import json
import socket
from pathlib import Path


class OverlayClient:
    def __init__(self, path):
        self.path = Path(path)

    def send(self, msg, timeout=0.3):
        sock = None
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect(str(self.path))
            payload = json.dumps(msg, ensure_ascii=False).encode("utf-8") + b"\n"
            sock.sendall(payload)
            buf = b""
            while b"\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
            if b"\n" not in buf:
                return False
            line = buf.split(b"\n", 1)[0]
            data = json.loads(line.decode("utf-8"))
            return bool(isinstance(data, dict) and data.get("ok") is True)
        except Exception:
            return False
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
