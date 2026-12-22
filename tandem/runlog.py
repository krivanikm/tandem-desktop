import json
import random
import string
import time
from pathlib import Path

from tandem import config

ALPHABET = string.ascii_lowercase + string.digits
RESULT_MAX = 2000


def new_run_id() -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    suffix = "".join(random.choice(ALPHABET) for _ in range(4))
    return f"{stamp}-{suffix}"


def _redact(value):
    if isinstance(value, dict):
        return {
            key: f"<redacted len={len(str(item))}>" if key in ("text", "value") else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


class RunLog:
    def __init__(self, runs_dir: Path, run_id: str, meta: dict | None = None):
        self.run_id = run_id
        self.dir = Path(runs_dir) / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.meta = {"run_id": run_id, "host": config.host_key(), "started": time.time()}
        meta_path = self.dir / "meta.json"
        if meta_path.exists():
            try:
                existing = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(existing, dict):
                    self.meta.update(existing)
            except (OSError, ValueError):
                pass
        if meta:
            self.meta.update(meta)
        meta_path.write_text(json.dumps(self.meta, ensure_ascii=False, indent=2))
        self.steps = self.dir / "steps.jsonl"
        self.count = 0
        if self.steps.exists():
            self.count = len(self.steps.read_text(encoding="utf-8").splitlines())

    def step(
        self,
        tool: str,
        args: dict,
        decision: str,
        category: str | None,
        result: str,
        duration_ms: int,
        shot_before: bytes | None = None,
        shot_after: bytes | None = None,
    ) -> int:
        self.count += 1
        n = self.count
        safe_args = _redact(args)
        before_name = None
        after_name = None
        if shot_before is not None:
            before_name = f"{n:04d}-before.png"
            (self.dir / before_name).write_bytes(shot_before)
        if shot_after is not None:
            after_name = f"{n:04d}-after.png"
            (self.dir / after_name).write_bytes(shot_after)
        record = {
            "n": n,
            "ts": time.time(),
            "tool": tool,
            "args": safe_args,
            "decision": decision,
            "category": category,
            "result": str(result)[:RESULT_MAX],
            "duration_ms": duration_ms,
            "shot_before": before_name,
            "shot_after": after_name,
        }
        with self.steps.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return n

    def finish(self, status: str, summary: str) -> None:
        result = {
            "run_id": self.run_id,
            "status": status,
            "summary": summary,
            "steps": self.count,
            "finished": time.time(),
        }
        (self.dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
