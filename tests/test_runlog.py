import json
import re

from tandem import config, runlog


def test_new_run_id_format():
    rid = runlog.new_run_id()
    assert re.fullmatch(r"\d{8}-\d{6}-[a-z0-9]{4}", rid)


def test_runlog_meta_and_finish(tmp_path):
    rl = runlog.RunLog(tmp_path, "r1", {"task": "demo"})
    meta = json.loads((tmp_path / "r1" / "meta.json").read_text())
    assert meta["run_id"] == "r1"
    assert meta["host"] == config.host_key()
    assert "started" in meta
    assert meta["task"] == "demo"
    rl.finish("done", "hotovo")
    res = json.loads((tmp_path / "r1" / "result.json").read_text())
    assert res["status"] == "done"
    assert res["summary"] == "hotovo"


def test_runlog_step_writes_files_and_line(tmp_path):
    rl = runlog.RunLog(tmp_path, "r2")
    n = rl.step(
        "screenshot",
        {"window_id": 7},
        "allow",
        None,
        "x" * 2500,
        42,
        shot_before=b"before-bytes",
        shot_after=b"after-bytes",
    )
    assert n == 1
    d = tmp_path / "r2"
    assert (d / "0001-before.png").read_bytes() == b"before-bytes"
    assert (d / "0001-after.png").read_bytes() == b"after-bytes"
    lines = (d / "steps.jsonl").read_text().splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["n"] == 1
    assert rec["tool"] == "screenshot"
    assert rec["args"] == {"window_id": 7}
    assert rec["decision"] == "allow"
    assert rec["category"] is None
    assert len(rec["result"]) == 2000
    assert rec["duration_ms"] == 42
    assert rec["shot_before"] == "0001-before.png"
    assert rec["shot_after"] == "0001-after.png"
    assert "ts" in rec


def test_runlog_auth_redacts_text_and_value(tmp_path):
    rl = runlog.RunLog(tmp_path, "r3")
    rl.step(
        "type_text",
        {"text": "tajne", "value": "heslo", "window_id": 3},
        "approve",
        "auth",
        "sent",
        5,
    )
    rec = json.loads((tmp_path / "r3" / "steps.jsonl").read_text().splitlines()[0])
    assert rec["args"]["text"] == "<redacted len=5>"
    assert rec["args"]["value"] == "<redacted len=5>"
    assert rec["args"]["window_id"] == 3
    assert rec["shot_before"] is None
    assert rec["shot_after"] is None


def test_runlog_non_auth_redacts_text(tmp_path):
    rl = runlog.RunLog(tmp_path, "r4")
    rl.step("type_text", {"text": "ahoj", "value": "v"}, "allow", None, "ok", 1)
    rec = json.loads((tmp_path / "r4" / "steps.jsonl").read_text().splitlines()[0])
    assert rec["args"]["text"] == "<redacted len=4>"
    assert rec["args"]["value"] == "<redacted len=1>"


def test_runlog_auth_redacts_batch_steps(tmp_path):
    rl = runlog.RunLog(tmp_path, "r5")
    rl.step(
        "run_batch",
        {"steps": [{"tool": "type_text", "args": {"text": "tajne", "value": "heslo"}}]},
        "approve",
        "auth",
        "ok",
        1,
    )
    rec = json.loads((tmp_path / "r5" / "steps.jsonl").read_text().splitlines()[0])
    step_args = rec["args"]["steps"][0]["args"]
    assert step_args["text"] == "<redacted len=5>"
    assert step_args["value"] == "<redacted len=5>"


def test_runlog_existing_meta_and_continues_numbering(tmp_path):
    rl = runlog.RunLog(tmp_path, "r6", {"task": "demo"})
    rl.step("screenshot", {}, "allow", None, "ok", 1)
    rl2 = runlog.RunLog(tmp_path, "r6")
    meta = json.loads((tmp_path / "r6" / "meta.json").read_text())
    assert meta["task"] == "demo"
    n = rl2.step("click", {"x": 1}, "allow", None, "ok", 2)
    assert n == 2
    assert (tmp_path / "r6" / "0002-before.png").exists() is False
    lines = (tmp_path / "r6" / "steps.jsonl").read_text().splitlines()
    assert [json.loads(line)["n"] for line in lines] == [1, 2]


def test_nested_redaction_survives_replay(tmp_path, monkeypatch):
    from tandem import replay

    monkeypatch.setattr(replay.config, "load", lambda: {"paths": {"runs_dir": str(tmp_path)}})
    rl = runlog.RunLog(tmp_path, "replay")
    args = {"steps": [{"args": {"text": "secret", "value": "private"}}]}
    rl.step("run_batch", args, "deny", "tool", "denied", 1)
    assert args["steps"][0]["args"]["text"] == "secret"
    assert replay.main(["replay"]) == 0
    page = (rl.dir / "replay.html").read_text()
    assert "&lt;redacted len=6&gt;" in page and "&lt;redacted len=7&gt;" in page
    assert "secret" not in page and "private" not in page
