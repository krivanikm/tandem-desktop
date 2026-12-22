import io
import json

from tandem import config, state
from tandem.live.bar import main, render


class S:
    def __init__(self, mode="idle", reason="", run_id=None, backend=None, step=0, app="", message=""):
        self.mode = mode
        self.reason = reason
        self.run_id = run_id
        self.backend = backend
        self.step = step
        self.app = app
        self.message = message


def test_render_idle():
    assert render(S(mode="idle")) == ""


def test_render_run():
    st = S(mode="run", backend="terra", step=4, app="Firefox")
    assert render(st) == "▶ terra · krok 4 · Firefox"


def test_render_pause():
    st = S(mode="pause", reason="user_input")
    assert render(st) == "⏸ pauza: user_input"


def test_render_stop():
    st = S(mode="stop", reason="kill switch")
    assert render(st) == "■ stop"


def test_main_prints_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TANDEM_CONFIG", str(tmp_path / "none.toml"))
    cfg = config.load(host="default")
    cfg["paths"]["state_dir"] = str(tmp_path / "st")
    monkeypatch.setattr(config, "load", lambda host=None, extra=None: cfg)
    state.update(cfg, mode="run", run_id="r1", backend="terra", step=2, app="Kitty")
    rc = main([])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip() == "▶ terra · krok 2 · Kitty"


def test_main_idle_empty(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TANDEM_CONFIG", str(tmp_path / "none.toml"))
    cfg = config.load(host="default")
    cfg["paths"]["state_dir"] = str(tmp_path / "st")
    monkeypatch.setattr(config, "load", lambda host=None, extra=None: cfg)
    state.save(cfg, state.State())
    rc = main([])
    out = capsys.readouterr().out
    assert rc == 0
    assert out == ""


def test_wrap_prepends_block_and_passes_through(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TANDEM_CONFIG", str(tmp_path / "none.toml"))
    cfg = config.load(host="default")
    cfg["paths"]["state_dir"] = str(tmp_path / "st")
    monkeypatch.setattr(config, "load", lambda host=None, extra=None: cfg)
    state.update(cfg, mode="pause", reason="user_input")

    sample = io.StringIO(
        '{"version":1}\n'
        '[\n'
        '[{"name":"time","full_text":"12:00"}],\n'
        ',[{"name":"time","full_text":"12:01"}]\n'
    )
    monkeypatch.setattr("sys.stdin", sample)
    rc = main(["--i3status-wrap"])
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert rc == 0
    assert lines[0] == '{"version":1}'
    assert lines[1] == '['
    first = json.loads(lines[2].rstrip(","))
    assert first[0]["name"] == "tandem"
    assert first[0]["full_text"] == "⏸ pauza: user_input"
    assert first[0]["color"] == "#e6b800"
    assert first[1]["name"] == "time"
    assert lines[2].endswith(",")
    second = json.loads(lines[3][1:])
    assert lines[3].startswith(",")
    assert second[0]["name"] == "tandem"
    assert second[1]["full_text"] == "12:01"


def test_wrap_idle_no_block(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TANDEM_CONFIG", str(tmp_path / "none.toml"))
    cfg = config.load(host="default")
    cfg["paths"]["state_dir"] = str(tmp_path / "st")
    monkeypatch.setattr(config, "load", lambda host=None, extra=None: cfg)
    state.save(cfg, state.State())

    sample = io.StringIO('{"version":1}\n[\n[{"name":"time","full_text":"12:00"}]\n')
    monkeypatch.setattr("sys.stdin", sample)
    rc = main(["--i3status-wrap"])
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert rc == 0
    assert json.loads(lines[2]) == [{"name": "time", "full_text": "12:00"}]


def test_wrap_parse_error_passthrough(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TANDEM_CONFIG", str(tmp_path / "none.toml"))
    cfg = config.load(host="default")
    cfg["paths"]["state_dir"] = str(tmp_path / "st")
    monkeypatch.setattr(config, "load", lambda host=None, extra=None: cfg)
    state.update(cfg, mode="run", backend="terra", step=1)

    bad = "not json\n"
    sample = io.StringIO('{"version":1}\n[\n' + bad)
    monkeypatch.setattr("sys.stdin", sample)
    rc = main(["--i3status-wrap"])
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert rc == 0
    assert lines[2] == "not json"
