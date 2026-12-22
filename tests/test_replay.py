from tandem import replay, runlog


def _cfg(tmp_path):
    return {"paths": {"runs_dir": str(tmp_path)}}


def test_replay_renders_html_and_escapes(tmp_path, monkeypatch):
    monkeypatch.setattr(replay.config, "load", lambda: _cfg(tmp_path))
    rl = runlog.RunLog(tmp_path, "run-1", {"task": "demo úloha"})
    rl.step(
        "screenshot",
        {"window_id": 7, "note": "<script>alert(1)</script>"},
        "allow",
        None,
        "vysledok <b>ok</b>",
        42,
        shot_before=b"before-bytes",
        shot_after=b"after-bytes",
    )
    rl.step(
        "click",
        {"x": 10, "y": 20},
        "deny",
        "hidden",
        "odmietnute",
        5,
    )
    rl.step(
        "type_text",
        {"text": "tajne"},
        "approve",
        "auth",
        "schvalene",
        3,
    )
    rl.finish("done", "hotovo <&>")
    assert replay.main(["run-1"]) == 0
    page = (tmp_path / "run-1" / "replay.html").read_text(encoding="utf-8")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<script>alert(1)</script>" not in page
    assert "vysledok &lt;b&gt;ok&lt;/b&gt;" in page
    assert "hotovo &lt;&amp;&gt;" in page
    assert 'href="0001-before.png"' in page
    assert 'src="0001-after.png"' in page
    assert page.count('class="step"') == 3
    assert "allow" in page and "deny" in page and "approve" in page
    assert "ArrowLeft" in page and "ArrowRight" in page


def test_replay_out_relative_links(tmp_path, monkeypatch):
    monkeypatch.setattr(replay.config, "load", lambda: _cfg(tmp_path))
    rl = runlog.RunLog(tmp_path, "run-2", {"task": "iny"})
    rl.step("screenshot", {}, "allow", None, "ok", 1, shot_before=b"x")
    rl.finish("done", "ok")
    out = tmp_path / "out" / "page.html"
    assert replay.main(["run-2", "--out", str(out)]) == 0
    assert out.exists()
    page = out.read_text(encoding="utf-8")
    assert 'src="../run-2/0001-before.png"' in page


def test_replay_lists_runs(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(replay.config, "load", lambda: _cfg(tmp_path))
    rl1 = runlog.RunLog(tmp_path, "run-a", {"task": "prva"})
    rl1.step("screenshot", {}, "allow", None, "ok", 1)
    rl1.step("click", {}, "allow", None, "ok", 2)
    rl1.finish("done", "hotovo")
    rl2 = runlog.RunLog(tmp_path, "run-b", {"task": "druha"})
    rl2.finish("stuck", "zaseknute")
    assert replay.main([]) == 0
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 2
    assert "run-a" in out and "prva" in out and "done" in out
    assert "run-b" in out and "druha" in out and "stuck" in out
    line_a = next(line for line in lines if "run-a" in line)
    assert line_a.split()[-1] == "2"
