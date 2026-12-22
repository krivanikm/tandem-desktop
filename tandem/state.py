import contextlib
import fcntl
import json
import os
import signal
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from tandem import config

MODES = ("idle", "run", "pause", "stop")


@dataclass
class State:
    mode: str = "idle"
    reason: str = ""
    run_id: str | None = None
    backend: str | None = None
    step: int = 0
    app: str = ""
    message: str = ""
    pgid: int | None = None
    updated: float = field(default_factory=time.time)


def state_file(cfg: dict) -> Path:
    return config.path(cfg, "state_dir") / "state.json"


def load(cfg: dict) -> State:
    try:
        data = json.loads(state_file(cfg).read_text())
    except (OSError, ValueError):
        return State()
    known = {k: v for k, v in data.items() if k in State.__dataclass_fields__}
    return State(**known)


def save(cfg: dict, st: State) -> State:
    f = state_file(cfg)
    f.parent.mkdir(parents=True, exist_ok=True)
    st.updated = time.time()
    tmp = f.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(asdict(st)))
    os.replace(tmp, f)
    return st


@contextlib.contextmanager
def locked(cfg: dict):
    path = state_file(cfg).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield load(cfg)


def update(cfg: dict, **changes) -> State:
    if "mode" in changes and changes["mode"] not in MODES:
        raise ValueError(f"unknown mode {changes['mode']}")
    with locked(cfg) as st:
        for k, v in changes.items():
            setattr(st, k, v)
        return save(cfg, st)


def update_if(cfg: dict, when, **changes) -> State | None:
    if "mode" in changes and changes["mode"] not in MODES:
        raise ValueError(f"unknown mode {changes['mode']}")
    with locked(cfg) as st:
        if not when(st):
            return None
        for k, v in changes.items():
            setattr(st, k, v)
        return save(cfg, st)


def stop(cfg: dict, reason: str = "kill switch") -> State:
    st = update(cfg, mode="stop", reason=reason)
    if st.pgid:
        try:
            os.killpg(st.pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    return st


def main(argv: list[str]) -> int:
    cfg = config.load()
    cmd = argv[0] if argv else "status"
    if cmd == "stop":
        stop(cfg, " ".join(argv[1:]) or "kill switch")
    elif cmd == "pause":
        update(cfg, mode="pause", reason=" ".join(argv[1:]) or "manual")
    elif cmd == "resume":
        with locked(cfg) as st:
            if st.mode != "stop":
                st.mode = "run" if st.run_id else "idle"
                st.reason = ""
                save(cfg, st)
    elif cmd == "reset":
        with locked(cfg):
            save(cfg, State())
    elif cmd != "status":
        print("pouzitie: tandem stop|pause|resume|reset|status")
        return 2
    print(json.dumps(asdict(load(cfg)), ensure_ascii=False))
    return 0
