import argparse
import contextlib
import fcntl
import importlib
import json
import os
import secrets
import shutil
import subprocess
import time
from datetime import datetime

from tandem import config, state
from tandem.exec import common

BACKENDS = ("codex", "opencode", "claude", "local")
DEFAULT_TIMEOUT_S = 900
USAGE_TIMEOUT_S = 20
LOCK_NAME = "exec.lock"


def new_run_id() -> str:
    return f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


@contextlib.contextmanager
def ownership(cfg: dict):
    path = config.path(cfg, "state_dir") / LOCK_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def busy(st: state.State) -> bool:
    return st.mode in ("run", "pause") and bool(st.pgid) and alive(st.pgid)


def build_prompt(task: str, done: str | None, cfg: dict) -> str:
    goal = f"Task: {task}"
    if done:
        goal += f"\nDone when: {done}"
    return f"{common.prompt_text(cfg)}\n\n{goal}"


def load_usage() -> dict | None:
    exe = shutil.which("ai-usage")
    if exe is None:
        return None
    try:
        out = subprocess.run([exe, "--json"], capture_output=True, text=True, timeout=USAGE_TIMEOUT_S).stdout
        data = json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def limited(usage: dict | None, name: str) -> bool:
    entry = usage.get(name) if usage else None
    return isinstance(entry, dict) and bool(entry.get("limited"))


def candidates(cfg: dict, backend: str) -> list[str]:
    if backend != "auto":
        return [backend]
    return [name for name in cfg["exec"]["order"] if name in BACKENDS]


def dispatch(name: str, prompt: str, cfg: dict, env: dict, timeout_s: int) -> dict:
    mod = importlib.import_module(f"tandem.exec.backends.{name}")
    try:
        return mod.run(prompt, cfg, env, timeout_s)
    except Exception as exc:
        return {**common.outcome("error", str(exc)[:300]), "quota": common.is_quota_error(str(exc)), "raw": str(exc)}


def attempt(cfg: dict, names: list[str], usage: dict | None, prompt: str, env: dict, timeout_s: int) -> tuple[str | None, dict | None]:
    used, res = None, None
    for name in names:
        if state.load(cfg).mode == "stop":
            break
        mod = importlib.import_module(f"tandem.exec.backends.{name}")
        if limited(usage, name):
            continue
        if not mod.available(cfg):
            if res is None and hasattr(mod, "UNAVAILABLE"):
                res = common.outcome("error", f"Žiadny dostupný vykonávateľ. {mod.UNAVAILABLE}")
            continue
        with common.locked_state(cfg) as st:
            if st.mode == "stop" or st.run_id != env["TANDEM_RUN_ID"]:
                break
            if st.backend != name:
                st.backend = name
                state.save(cfg, st)
            steps_before = st.step
        used = name
        res = dispatch(name, prompt, cfg, env, timeout_s)
        if not (res["status"] == "error" and res.get("quota")):
            break
        if state.load(cfg).step != steps_before:
            break
    return used, res


def end_run(cfg: dict, run_id: str) -> state.State:
    with common.locked_state(cfg) as st:
        if st.run_id != run_id:
            return state.State(mode="stop", reason=st.reason or "Beh už nevlastní stav")
        st.pgid = None
        if st.mode != "stop":
            st.mode = "idle"
        return state.save(cfg, st)


def report(status: str, summary: str, run_id: str, backend: str, approval: dict | None, started: float, actions: int = 0) -> dict:
    return {
        "status": status,
        "summary": summary,
        "run_id": run_id,
        "backend": backend,
        "approval": approval,
        "actions": actions,
        "seconds": round(time.monotonic() - started, 2),
    }


def execute(cfg: dict, task: str, done: str | None, backend: str, effort: str | None) -> dict:
    started = time.monotonic()
    run_id = new_run_id()
    if effort:
        cfg = config.merge(cfg, {"exec": {"codex": {"effort": effort}}})
    with ownership(cfg) as acquired:
        if not acquired:
            return report("error", "busy", run_id, backend, None, started)
        with common.locked_state(cfg) as st:
            if st.mode == "stop":
                return report("stopped", st.reason, run_id, backend, None, started)
            if busy(st):
                return report("error", "busy", run_id, backend, None, started)
            state.save(cfg, state.State(mode="run", run_id=run_id, backend=backend))
        return run_owned(cfg, task, done, backend, run_id, started)


def run_owned(cfg: dict, task: str, done: str | None, backend: str, run_id: str, started: float) -> dict:
    used, res = None, None
    try:
        env = {**os.environ, "TANDEM_RUN_ID": run_id}
        prompt = build_prompt(task, done, cfg)
        timeout_s = int(cfg["exec"].get("timeout_s", DEFAULT_TIMEOUT_S))
        usage = load_usage() if backend == "auto" else None
        used, res = attempt(cfg, candidates(cfg, backend), usage, prompt, env, timeout_s)
    except KeyboardInterrupt:
        res = common.outcome("stopped", "prerušené (Ctrl+C)")
    except Exception as exc:
        res = common.outcome("error", str(exc)[:300])
    finally:
        st = end_run(cfg, run_id)

    if st.mode == "stop":
        status, summary, approval = "stopped", st.reason, None
    elif res is None:
        status, summary, approval = "error", f"Žiadny dostupný vykonávateľ ({backend})", None
    else:
        status, summary = res["status"], res["summary"]
        approval = res["approval"] if status == "needs_approval" else None
    return report(status, summary, run_id, used or backend, approval, started, st.step)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tandem exec")
    p.add_argument("--task", required=True)
    p.add_argument("--done")
    p.add_argument("--backend", default="auto", choices=("auto", *BACKENDS))
    p.add_argument("--effort")
    p.add_argument("--json", action="store_true")
    return p


def main(argv: list[str]) -> int:
    args = parser().parse_args(argv)
    cfg = config.load()
    res = execute(cfg, args.task, args.done, args.backend, args.effort)
    if args.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(f"{res['status']}: {res['summary']} (akcií: {res['actions']}, {res['seconds']} s)")
    return 0 if res["status"] == "done" else 1
