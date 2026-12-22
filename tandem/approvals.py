import hashlib
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path
from typing import Callable

from tandem import config

ID_RE = re.compile(r"[a-z0-9]{8}")
ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
VOLATILE = {"approval_id", "intent", "screenshot_after", "include_tree"}


def action_hash(tool: str, args: dict) -> str:
    cleaned = {k: v for k, v in args.items() if k not in VOLATILE}
    blob = json.dumps(
        {"tool": tool, "args": cleaned},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def valid_id(approval_id: str) -> bool:
    return isinstance(approval_id, str) and ID_RE.fullmatch(approval_id) is not None


class Approvals:
    def __init__(
        self,
        directory: Path,
        ttl_s: float = 600,
        now: Callable[[], float] = time.time,
    ):
        self.directory = Path(directory)
        self.pending_dir = self.directory / "pending"
        self.approved_dir = self.directory / "approved"
        self.ttl_s = ttl_s
        self.now = now

    def _write(self, path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False))
        os.replace(tmp, path)

    def _read(self, path: Path) -> dict | None:
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None

    def _new_id(self) -> str:
        while True:
            candidate = "".join(secrets.choice(ALPHABET) for _ in range(8))
            if not (self.pending_dir / f"{candidate}.json").exists() and not (
                self.approved_dir / f"{candidate}.json"
            ).exists():
                return candidate

    def request(self, tool: str, args: dict, reason: str, category: str | None) -> str:
        approval_id = self._new_id()
        summary_src = reason or f"{tool} {json.dumps(args, sort_keys=True, ensure_ascii=False)}"
        record = {
            "id": approval_id,
            "hash": action_hash(tool, args),
            "tool": tool,
            "summary": summary_src[:200],
            "reason": reason,
            "category": category,
            "created": self.now(),
        }
        self._write(self.pending_dir / f"{approval_id}.json", record)
        return approval_id

    def approve(self, approval_id: str) -> bool:
        if not valid_id(approval_id):
            return False
        src = self.pending_dir / f"{approval_id}.json"
        record = self._read(src)
        if record is None:
            return False
        if record.get("created", 0) + self.ttl_s <= self.now():
            return False
        self.approved_dir.mkdir(parents=True, exist_ok=True)
        os.replace(src, self.approved_dir / f"{approval_id}.json")
        return True

    def consume(self, approval_id: str, tool: str, args: dict) -> bool:
        if not valid_id(approval_id):
            return False
        path = self.approved_dir / f"{approval_id}.json"
        record = self._read(path)
        if record is None:
            return False
        if record.get("created", 0) + self.ttl_s <= self.now():
            return False
        if record.get("hash") != action_hash(tool, args):
            return False
        try:
            path.unlink()
        except OSError:
            return False
        return True

    def pending(self) -> list[dict]:
        if not self.pending_dir.is_dir():
            return []
        out = []
        for path in sorted(self.pending_dir.glob("*.json")):
            record = self._read(path)
            if isinstance(record, dict):
                out.append(record)
        out.sort(key=lambda r: r.get("created", 0))
        return out


def main(argv: list[str]) -> int:
    cfg = config.load()
    ttl = cfg.get("guard", {}).get("approval_ttl_s", 600)
    ap = Approvals(config.path(cfg, "state_dir") / "approvals", ttl_s=ttl)
    if argv:
        ok = ap.approve(argv[0])
        print(f"schvalene {argv[0]}" if ok else f"nezname alebo vyprsane {argv[0]}")
        return 0 if ok else 1
    for record in ap.pending():
        print(
            f"{record.get('id')} {record.get('category') or '-'} "
            f"{record.get('tool')} {record.get('summary', '')}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
