import html
import json
import os
import sys
import time
from pathlib import Path

from tandem import config


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_steps(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            out.append(record)
    return out


def _fmt_time(value) -> str:
    if isinstance(value, (int, float)):
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(value))
    return str(value or "-")


def _count_steps(run_dir: Path, result: dict) -> int:
    steps = result.get("steps")
    if isinstance(steps, int):
        return steps
    try:
        return sum(1 for line in (run_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines() if line.strip())
    except OSError:
        return 0


def _list_runs(runs_dir: Path) -> int:
    if not runs_dir.is_dir():
        return 0
    dirs = [p for p in runs_dir.iterdir() if p.is_dir()]
    for run_dir in sorted(dirs, key=lambda p: p.name, reverse=True):
        meta = _read_json(run_dir / "meta.json")
        result = _read_json(run_dir / "result.json")
        run_id = meta.get("run_id") or run_dir.name
        started = _fmt_time(meta.get("started"))
        task = meta.get("task") or "-"
        status = result.get("status") or "-"
        count = _count_steps(run_dir, result)
        print(f"{run_id} {started} {task} {status} {count}")
    return 0


def _decision_class(decision: str) -> str:
    value = str(decision).lower()
    if value in ("allow", "deny", "approve"):
        return value
    return "other"


def _render_html(run_id: str, run_dir: Path, out_path: Path, meta: dict, result: dict, steps: list[dict]) -> str:
    esc = lambda value: html.escape(str(value), quote=True)
    out_dir = out_path.parent

    def rel(name: str) -> str:
        return esc(os.path.relpath(run_dir / name, out_dir))

    meta_rows = []
    for key, value in meta.items():
        if key == "started":
            value = _fmt_time(value)
        meta_rows.append(f"<tr><td>{esc(key)}</td><td>{esc(value)}</td></tr>")

    status = result.get("status", "-")
    summary = result.get("summary", "")
    finished = _fmt_time(result.get("finished")) if result.get("finished") else "-"
    result_rows = [
        f"<tr><td>status</td><td>{esc(status)}</td></tr>",
        f"<tr><td>summary</td><td>{esc(summary)}</td></tr>",
        f"<tr><td>steps</td><td>{esc(result.get('steps', len(steps)))}</td></tr>",
        f"<tr><td>finished</td><td>{esc(finished)}</td></tr>",
    ]

    body_rows = []
    for idx, step in enumerate(steps):
        n = step.get("n", idx + 1)
        tool = step.get("tool", "")
        args_value = json.dumps(step.get("args", {}), ensure_ascii=False, sort_keys=True)
        decision = step.get("decision", "")
        category = step.get("category")
        result_text = step.get("result", "")
        duration = step.get("duration_ms", "")
        previews = []
        for label, key in (("pred", "shot_before"), ("po", "shot_after")):
            name = step.get(key)
            if name:
                href = rel(str(name))
                previews.append(
                    f'<a href="{href}"><img src="{href}" alt="{esc(label)} {esc(n)}" loading="lazy"></a>'
                )
        decision_html = f'<span class="decision {_decision_class(decision)}">{esc(decision)}</span>'
        if category:
            decision_html += f' <span class="category">{esc(category)}</span>'
        body_rows.append(
            f'<tr class="step" data-index="{idx}">'
            f'<td>{esc(n)}</td>'
            f'<td>{esc(_fmt_time(step.get("ts")))}</td>'
            f'<td>{esc(tool)}</td>'
            f'<td><code>{esc(args_value)}</code></td>'
            f"<td>{decision_html}</td>"
            f'<td>{esc(duration)} ms</td>'
            f'<td>{esc(result_text)}</td>'
            f'<td class="shots">{"".join(previews) if previews else "-"}</td>'
            f"</tr>"
        )

    return f"""<!DOCTYPE html>
<html lang="sk">
<head>
<meta charset="utf-8">
<title>Replay {esc(run_id)}</title>
<style>
body {{ font-family: sans-serif; margin: 20px; color: #222; }}
table {{ border-collapse: collapse; margin-bottom: 20px; }}
td, th {{ border: 1px solid #ccc; padding: 4px 8px; vertical-align: top; text-align: left; }}
tr.step.active {{ outline: 2px solid #1565c0; background: #e3f2fd; }}
code {{ white-space: pre-wrap; word-break: break-word; }}
.decision {{ font-weight: bold; padding: 1px 5px; border-radius: 3px; }}
.decision.allow {{ background: #c8e6c9; color: #1b5e20; }}
.decision.deny {{ background: #ffcdd2; color: #b71c1c; }}
.decision.approve {{ background: #ffe0b2; color: #e65100; }}
.category {{ color: #555; font-size: 0.9em; }}
.shots img {{ max-width: 160px; max-height: 100px; border: 1px solid #999; margin-right: 4px; }}
</style>
</head>
<body>
<h1>Replay {esc(run_id)}</h1>
<h2>Meta</h2>
<table class="meta">
<tbody>
{"".join(meta_rows)}
</tbody>
</table>
<h2>Výsledok</h2>
<table class="result">
<tbody>
{"".join(result_rows)}
</tbody>
</table>
<h2>Kroky</h2>
<table class="steps">
<thead>
<tr><th>n</th><th>čas</th><th>nástroj</th><th>args</th><th>rozhodnutie</th><th>trvanie</th><th>výsledok</th><th>náhľady</th></tr>
</thead>
<tbody>
{"".join(body_rows)}
</tbody>
</table>
<script>
(function () {{
  var rows = Array.prototype.slice.call(document.querySelectorAll("tr.step"));
  var current = 0;
  function select(index) {{
    if (!rows.length) return;
    if (index < 0) index = 0;
    if (index >= rows.length) index = rows.length - 1;
    rows.forEach(function (row) {{ row.classList.remove("active"); }});
    current = index;
    rows[current].classList.add("active");
    rows[current].scrollIntoView({{ block: "nearest" }});
  }}
  document.addEventListener("keydown", function (event) {{
    if (event.key === "ArrowLeft") {{
      select(current - 1);
      event.preventDefault();
    }} else if (event.key === "ArrowRight") {{
      select(current + 1);
      event.preventDefault();
    }}
  }});
  if (rows.length) select(0);
}})();
</script>
</body>
</html>
"""


def main(argv: list[str]) -> int:
    cfg = config.load()
    runs_dir = config.path(cfg, "runs_dir")
    out_arg = None
    run_id = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--out":
            if i + 1 >= len(argv):
                print("pouzitie: tandem replay [run_id] [--out file.html]")
                return 2
            out_arg = argv[i + 1]
            i += 2
        elif arg.startswith("--out="):
            out_arg = arg.split("=", 1)[1]
            i += 1
        elif arg.startswith("-"):
            print("pouzitie: tandem replay [run_id] [--out file.html]")
            return 2
        elif run_id is None:
            run_id = arg
            i += 1
        else:
            print("pouzitie: tandem replay [run_id] [--out file.html]")
            return 2
    if run_id is None:
        return _list_runs(runs_dir)
    run_dir = runs_dir / run_id
    if not run_dir.is_dir():
        print(f"beh {run_id} neexistuje")
        return 1
    meta = _read_json(run_dir / "meta.json")
    result = _read_json(run_dir / "result.json")
    steps = _read_steps(run_dir / "steps.jsonl")
    out_path = Path(out_arg) if out_arg else run_dir / "replay.html"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    page = _render_html(run_id, run_dir, out_path, meta, result, steps)
    out_path.write_text(page, encoding="utf-8")
    print(out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
