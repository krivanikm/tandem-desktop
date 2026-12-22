import json
import os
import subprocess

from bench import run


def test_load_tasks():
    tasks = run.load_tasks()
    assert [t["id"] for t in tasks] == ["weather", "sort-downloads", "move-window"]
    by_id = {t["id"]: t for t in tasks}
    weather = by_id["weather"]
    assert "Firefox" in weather["task"] and "Bratislave" in weather["task"]
    assert "i3-msg -t get_tree" in weather["check"] and "jq" in weather["check"]
    assert "Bratislava" in weather["check"] and "firefox" in weather["check"]
    sort = by_id["sort-downloads"]
    assert "setup" in sort and "tandem-bench" in sort["setup"]
    assert sort["setup"].count("> ") >= 6
    assert "tandem-bench" in sort["check"]
    for folder in ("Obrazky", "Dokumenty", "Archivy", "Zvuk"):
        assert folder in sort["check"]
    move = by_id["move-window"]
    assert "workspace 2" in move["task"] and "terminál" in move["task"]
    assert "i3-msg -t get_tree" in move["check"] and "jq" in move["check"]


def test_sort_downloads_setup_only_touches_target(tmp_path):
    tasks = {t["id"]: t for t in run.load_tasks()}
    setup = tasks["sort-downloads"]["setup"]
    downloads = tmp_path / "Stiahnuté"
    downloads.mkdir()
    sentinel = downloads / "cudzi.txt"
    sentinel.write_text("ponechať")
    other = tmp_path / "ine"
    other.mkdir()
    other_sentinel = other / "subor.txt"
    other_sentinel.write_text("tiež ponechať")
    env = {**os.environ, "HOME": str(tmp_path)}
    subprocess.run(setup, shell=True, check=True, env=env)
    target = downloads / "tandem-bench"
    files = sorted(p.name for p in target.iterdir() if p.is_file())
    assert files == ["balik.zip", "foto.jpg", "pesnicka.mp3", "poznamka.txt", "sken.png", "sprava.pdf"]
    assert sentinel.read_text() == "ponechať"
    assert other_sentinel.read_text() == "tiež ponechať"


def test_stats_from_sample_steps(tmp_path):
    steps = tmp_path / "steps.jsonl"
    rows = [
        {"n": 1, "tool": "screenshot", "duration_ms": 100},
        {"n": 2, "tool": "click", "duration_ms": 300},
        {"n": 3, "tool": "type_text", "duration_ms": 200},
        {"n": 4, "tool": "press_key", "duration_ms": 400},
        {"n": 5, "tool": "screenshot", "duration_ms": 500},
    ]
    steps.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    durations = run.durations_from_steps(steps)
    stats = run.action_stats(durations)
    assert stats["actions"] == 5
    assert stats["median_ms"] == 300.0
    assert stats["p90_ms"] == 500.0
    assert stats["sum_ms"] == 1500.0
    assert run.action_stats([]) == {"actions": 0, "median_ms": 0.0, "p90_ms": 0.0, "sum_ms": 0.0}
    assert run.durations_from_steps(tmp_path / "missing.jsonl") == []


def test_run_task_reads_exec_json_and_steps(tmp_path):
    runs_dir = tmp_path / "runs"
    run_dir = runs_dir / "rid-1"
    run_dir.mkdir(parents=True)
    (run_dir / "steps.jsonl").write_text(
        json.dumps({"n": 1, "duration_ms": 100})
        + "\n"
        + json.dumps({"n": 2, "duration_ms": 200})
        + "\n"
        + json.dumps({"n": 3, "duration_ms": 600})
        + "\n",
        encoding="utf-8",
    )
    payload = {"status": "done", "summary": "ok", "run_id": "rid-1", "backend": "codex", "actions": 3, "seconds": 12.5}
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    original = run.subprocess.run
    run.subprocess.run = fake_run
    try:
        task = {"id": "weather", "task": "nájdi počasie", "done": "hotovo"}
        result = run.run_task(task, backend="codex", runs_dir=runs_dir)
    finally:
        run.subprocess.run = original
    assert captured["cmd"] == [
        "tandem",
        "exec",
        "--json",
        "--task",
        "nájdi počasie",
        "--done",
        "hotovo",
        "--backend",
        "codex",
    ]
    assert result["id"] == "weather"
    assert result["status"] == "done"
    assert result["actions"] == 3
    assert result["median_ms"] == 200.0
    assert result["p90_ms"] == 600.0
    assert result["total_s"] == 12.5
    assert result["run_id"] == "rid-1"


def test_render_and_write_markdown(tmp_path):
    results = [
        {
            "id": "weather",
            "status": "done",
            "success": True,
            "actions": 7,
            "median_ms": 123.4,
            "p90_ms": 456.7,
            "total_s": 12.34,
        },
        {
            "id": "move-window",
            "status": "stuck",
            "success": False,
            "actions": 2,
            "median_ms": 50.0,
            "p90_ms": 80.0,
            "total_s": 3.5,
        },
    ]
    md = run.render_markdown(results, "2026-12-22", "p50")
    assert md.startswith("# Tandem benchmark 2026-12-22 (p50)\n")
    assert "| Úloha | Stav | Úspech | Akcie | Medián (ms) | p90 (ms) | Čas (s) |" in md
    assert "| weather | done | áno | 7 | 123.4 | 456.7 | 12.34 |" in md
    assert "| move-window | stuck | nie | 2 | 50.0 | 80.0 | 3.50 |" in md
    assert "Úspešnosť: 1/2" in md
    path = run.write_results(results, "2026-12-22", "p50", results_dir=tmp_path)
    assert path.name == "2026-12-22-p50.md"
    assert path.read_text(encoding="utf-8") == md


def test_dry_run_runs_nothing(monkeypatch, capsys):
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(args)
        raise AssertionError("počas --dry-run sa nesmie spustiť subprocess")

    monkeypatch.setattr(run.subprocess, "run", forbidden)
    monkeypatch.setattr(run, "run_shell", forbidden)
    monkeypatch.setattr(run, "run_task", forbidden)
    monkeypatch.setattr(run, "check_task", forbidden)
    rc = run.main(["--dry-run", "--task", "weather", "--backend", "codex"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "weather" in out
    assert "tandem exec --json --task" in out
    assert "--backend codex" in out
    assert "check:" in out
    assert calls == []


def test_dry_run_unknown_task(monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        raise AssertionError("nesmie sa spustiť")

    monkeypatch.setattr(run.subprocess, "run", forbidden)
    rc = run.main(["--dry-run", "--task", "neexistuje"])
    assert rc == 2
    assert "neznáma úloha" in capsys.readouterr().err
