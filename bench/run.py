from __future__ import annotations

import argparse
import json
import math
import platform
import re
import statistics
import subprocess
import sys
import time
import tomllib
from datetime import date
from pathlib import Path

from tandem import config

BENCH_DIR = Path(__file__).resolve().parent
TASKS_FILE = BENCH_DIR / "tasks.toml"
RESULTS_DIR = BENCH_DIR / "results"


def load_tasks(path: Path | str = TASKS_FILE) -> list[dict]:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    return list(data.get("tasks", []))


def durations_from_steps(path: Path | str) -> list[float]:
    durations: list[float] = []
    p = Path(path)
    if not p.exists():
        return durations
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        value = row.get("duration_ms") if isinstance(row, dict) else None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            durations.append(float(value))
    return durations


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    xs = sorted(float(v) for v in values)
    index = max(0, min(len(xs) - 1, math.ceil(p / 100 * len(xs)) - 1))
    return xs[index]


def action_stats(durations: list[float]) -> dict:
    if not durations:
        return {"actions": 0, "median_ms": 0.0, "p90_ms": 0.0, "sum_ms": 0.0}
    return {
        "actions": len(durations),
        "median_ms": float(statistics.median(durations)),
        "p90_ms": percentile(durations, 90),
        "sum_ms": float(sum(durations)),
    }


def parse_exec_output(text: str) -> dict:
    raw = text.strip()
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    for line in reversed(raw.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return {}


def exec_command(task: dict, backend: str | None = None) -> list[str]:
    cmd = ["tandem", "exec", "--json", "--task", str(task["task"])]
    if task.get("done"):
        cmd += ["--done", str(task["done"])]
    if backend:
        cmd += ["--backend", backend]
    return cmd


def run_shell(command: str):
    return subprocess.run(command, shell=True, capture_output=True, text=True)


def run_task(task: dict, backend: str | None = None, runs_dir: Path | str | None = None) -> dict:
    started = time.monotonic()
    proc = subprocess.run(exec_command(task, backend), capture_output=True, text=True)
    elapsed = time.monotonic() - started
    output = parse_exec_output(proc.stdout or "")
    run_id = str(output.get("run_id") or "")
    status = str(output.get("status") or ("error" if proc.returncode else "done"))
    seconds = output.get("seconds")
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        seconds = elapsed
    durations: list[float] = []
    if run_id and runs_dir is not None:
        durations = durations_from_steps(Path(runs_dir) / run_id / "steps.jsonl")
    stats = action_stats(durations)
    return {
        "id": str(task["id"]),
        "status": status,
        "success": False,
        "actions": stats["actions"],
        "median_ms": stats["median_ms"],
        "p90_ms": stats["p90_ms"],
        "total_s": float(seconds),
        "run_id": run_id,
    }


def check_task(task: dict) -> bool:
    command = task.get("check")
    if not command:
        return False
    return run_shell(str(command)).returncode == 0


def render_markdown(results: list[dict], day: str, host: str) -> str:
    lines = [
        f"# Tandem benchmark {day} ({host})",
        "",
        "| Úloha | Stav | Úspech | Akcie | Medián (ms) | p90 (ms) | Čas (s) |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for r in results:
        success = "áno" if r.get("success") else "nie"
        lines.append(
            "| {} | {} | {} | {} | {:.1f} | {:.1f} | {:.2f} |".format(
                r.get("id", ""),
                r.get("status", ""),
                success,
                int(r.get("actions", 0)),
                float(r.get("median_ms", 0.0)),
                float(r.get("p90_ms", 0.0)),
                float(r.get("total_s", 0.0)),
            )
        )
    passed = sum(1 for r in results if r.get("success"))
    lines.append("")
    lines.append(f"Úspešnosť: {passed}/{len(results)}")
    return "\n".join(lines) + "\n"


def safe_host(host: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", host).strip("_") or "host"


def write_results(
    results: list[dict],
    day: str,
    host: str,
    results_dir: Path | str = RESULTS_DIR,
) -> Path:
    directory = Path(results_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{day}-{safe_host(host)}.md"
    path.write_text(render_markdown(results, day, host), encoding="utf-8")
    return path


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="tandem bench")
    parser.add_argument("--backend")
    parser.add_argument("--task")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    tasks = load_tasks()
    if args.task:
        tasks = [t for t in tasks if t.get("id") == args.task]
        if not tasks:
            print(f"neznáma úloha: {args.task}", file=sys.stderr)
            return 2
    if args.dry_run:
        for t in tasks:
            print(f"{t['id']}: {' '.join(exec_command(t, args.backend))}")
            if t.get("setup"):
                print(f"setup: {str(t['setup']).strip()}")
            if t.get("check"):
                print(f"check: {str(t['check']).strip()}")
        return 0
    cfg = config.load()
    runs_dir = config.path(cfg, "runs_dir")
    host = str(cfg.get("host") or platform.node())
    results: list[dict] = []
    for t in tasks:
        if t.get("setup"):
            setup_proc = run_shell(str(t["setup"]))
            if setup_proc.returncode != 0:
                results.append(
                    {
                        "id": str(t["id"]),
                        "status": "setup_error",
                        "success": False,
                        "actions": 0,
                        "median_ms": 0.0,
                        "p90_ms": 0.0,
                        "total_s": 0.0,
                        "run_id": "",
                    }
                )
                continue
        result = run_task(t, backend=args.backend, runs_dir=runs_dir)
        result["success"] = check_task(t)
        results.append(result)
    out = write_results(results, date.today().isoformat(), host)
    print(out)
    return 0 if results and all(r.get("success") for r in results) else 1
