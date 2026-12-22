import json
import os
import re
import signal
import subprocess
from pathlib import Path

from tandem import state

STATUSES = ("done", "stuck", "needs_approval", "stopped", "error")
QUOTA_RE = re.compile(
    r"\b429\b|too many requests|(?:usage|rate)[ -]limit\b|(?:usage|rate)_limit_(?:exceeded|reached)|limit reached|"
    r"quota[ _-](?:exceeded|exhausted|reached)|insufficient[ _-]quota|exceeded (?:your )?(?:current )?quota",
    re.IGNORECASE,
)
PROMPT = Path(__file__).with_name("prompt.md")
GRACE_S = 5
FENCE = "```"


locked_state = state.locked


def set_pgid(cfg: dict, run_id: str | None, pgid: int | None) -> state.State:
    with locked_state(cfg) as st:
        if run_id is not None and st.run_id != run_id:
            raise RuntimeError("Beh už nevlastní stav")
        if st.mode == "stop" and pgid is not None:
            return st
        st.pgid = pgid
        return state.save(cfg, st)


def prompt_text(cfg: dict) -> str:
    return PROMPT.read_text().strip().replace("{max_failures}", str(cfg["exec"]["max_failures"]))


def outcome(status: str, summary: str, approval: dict | None = None) -> dict:
    return {"status": status, "summary": summary, "approval": approval}


def approval_of(obj: dict) -> dict | None:
    approval = obj.get("approval")
    if not isinstance(approval, dict) or not str(approval.get("id") or "").strip():
        return None
    return {
        "id": str(approval["id"]).strip(),
        "category": str(approval.get("category") or ""),
        "reason": str(approval.get("reason") or ""),
    }


def parse_result(text: str) -> dict | None:
    lines = [line.strip() for line in text.splitlines() if line.strip() not in ("", FENCE)]
    if not lines or not lines[-1].startswith("{"):
        return None
    try:
        obj = json.loads(lines[-1])
    except ValueError:
        return None
    if not isinstance(obj, dict) or "status" not in obj:
        return None
    if "summary" not in obj or "approval" not in obj:
        return outcome("error", "Výsledok nemá summary alebo approval")
    status = obj["status"] if obj["status"] in STATUSES else "error"
    summary = str(obj["summary"] or "")
    approval = approval_of(obj)
    if status == "needs_approval" and approval is None:
        return outcome("error", f"needs_approval bez approval.id: {summary}")
    return outcome(status, summary, approval if status == "needs_approval" else None)


def is_quota_error(text: str) -> bool:
    return QUOTA_RE.search(text) is not None


def finish(text: str, rc: int, err: str, log: str = "") -> dict:
    res = parse_result(text) if rc == 0 else None
    raw = f"{text}\n{log}\n{err}"
    if res is None:
        res = outcome("error", (err.strip() or text.strip() or log.strip())[-300:] or f"exit {rc}")
        evidence = raw
    else:
        evidence = res["summary"] if res["status"] == "error" else ""
    res["quota"] = is_quota_error(evidence)
    res["raw"] = raw
    return res


def kill_group(pid: int, sig: int = signal.SIGTERM) -> None:
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def reap(proc: subprocess.Popen) -> None:
    try:
        proc.communicate(timeout=GRACE_S)
    except subprocess.TimeoutExpired:
        kill_group(proc.pid, signal.SIGKILL)


def collect(proc: subprocess.Popen, timeout_s: int, stdin: str | None) -> tuple[int, str, str]:
    try:
        out, err = proc.communicate(input=stdin, timeout=timeout_s)
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        kill_group(proc.pid)
    try:
        out, err = proc.communicate(timeout=GRACE_S)
    except subprocess.TimeoutExpired:
        kill_group(proc.pid, signal.SIGKILL)
        try:
            out, err = proc.communicate(timeout=GRACE_S)
        except subprocess.TimeoutExpired:
            out, err = "", ""
    return -1, out, f"{err}\ntimeout po {timeout_s} s"


def run_process(
    argv: list[str], cfg: dict, env: dict, timeout_s: int, *, cwd: str | None = None, stdin: str | None = None
) -> tuple[int, str, str]:
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            env=env,
            start_new_session=True,
        )
    except OSError as exc:
        return 127, "", str(exc)
    try:
        st = set_pgid(cfg, env.get("TANDEM_RUN_ID"), proc.pid)
    except Exception as exc:
        kill_group(proc.pid, signal.SIGKILL)
        reap(proc)
        return 1, "", f"zápis pgid zlyhal: {exc}"
    try:
        if st.mode == "stop" or state.load(cfg).mode == "stop":
            kill_group(proc.pid)
        return collect(proc, timeout_s, stdin)
    except BaseException:
        kill_group(proc.pid)
        reap(proc)
        raise
    finally:
        kill_group(proc.pid, signal.SIGKILL)
        set_pgid(cfg, env.get("TANDEM_RUN_ID"), None)
