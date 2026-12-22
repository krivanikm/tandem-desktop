import asyncio
import io
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from tandem import config, state
from tandem.exec import common, runner
from tandem.exec.backends import claude, codex, local, opencode

PID = 4321


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("TANDEM_CONFIG", str(tmp_path / "none.toml"))
    c = config.load(host="default")
    c["paths"]["state_dir"] = str(tmp_path / "state")
    monkeypatch.setattr(runner, "load_usage", lambda: None)
    monkeypatch.setattr(runner.config, "load", lambda: c)
    kills = []
    monkeypatch.setattr(common, "kill_group", lambda pid, sig=signal.SIGTERM: kills.append((pid, sig)))
    c["kills"] = kills
    return c


def only(monkeypatch, *names):
    for name, mod in {"codex": codex, "opencode": opencode, "claude": claude, "local": local}.items():
        monkeypatch.setattr(mod, "available", lambda c, ok=name in names: ok)


class Proc:
    def __init__(self, rc=0, out="", err="", timeouts=0, on_communicate=None):
        self.pid = PID
        self.returncode = rc
        self.out, self.err = out, err
        self.timeouts = timeouts
        self.on_communicate = on_communicate
        self.calls = 0

    def communicate(self, input=None, timeout=None):
        self.calls += 1
        self.input = input
        if self.on_communicate:
            self.on_communicate()
        if self.timeouts:
            self.timeouts -= 1
            raise subprocess.TimeoutExpired("fake", timeout)
        return self.out, self.err


def fake_popen(monkeypatch, procs: dict, launched: list):
    def popen(argv, **kwargs):
        launched.append(argv[0])
        return procs[argv[0]]

    monkeypatch.setattr(common.subprocess, "Popen", popen)


def result(status="done", summary="ok", raw="", approval=None, quota=False):
    return {"status": status, "summary": summary, "approval": approval, "raw": raw, "quota": quota}


def test_codex_command_is_argv_list(cfg):
    argv = codex.build_command("PROMPT", cfg)
    assert argv[:3] == ["codex", "exec", "--skip-git-repo-check"]
    assert argv[argv.index("-m") + 1] == cfg["exec"]["codex"]["model"]
    assert "model_reasoning_effort=low" in argv
    assert 'mcp_servers.tandem.args=["gw"]' in argv
    assert "--disable" in argv and argv[-1] == "PROMPT"


def test_codex_ignores_user_config_so_other_mcp_servers_stay_hidden(cfg):
    argv = codex.build_command("PROMPT", cfg)
    assert "--ignore-user-config" in argv
    assert [a for a in argv if a.startswith("mcp_servers.")] == [
        'mcp_servers.tandem.command="tandem"',
        'mcp_servers.tandem.args=["gw"]',
        'mcp_servers.tandem.default_tools_approval_mode="approve"',
    ]


def test_opencode_command_is_argv_list(cfg):
    argv = opencode.build_command("PROMPT", cfg)
    assert argv == [
        "opencode", "run", "--agent", "terra", "-m", "openai/gpt-6.1-terra", "--variant", "low", "PROMPT",
    ]


@pytest.mark.parametrize("agents, expected", [("terra (subagent)\n", True), ("terra\n", True), ("terraform\n", False)])
def test_opencode_checks_agent_list(cfg, monkeypatch, tmp_path, agents, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(opencode.shutil, "which", lambda name: "/bin/opencode")

    def agent_list(argv, **kwargs):
        assert argv == ["opencode", "agent", "list"]
        return subprocess.CompletedProcess(argv, 0, stdout=agents)

    monkeypatch.setattr(opencode.subprocess, "run", agent_list)
    assert opencode.available(cfg) is expected
    if not expected:
        monkeypatch.setattr(opencode, "run", lambda *a: pytest.fail("chýba terra"))
        res = runner.execute(cfg, "T", None, "opencode", None)
        assert res["status"] == "error" and "terra" in res["summary"]
        cfg["exec"]["order"] = ["opencode", "claude"]
        monkeypatch.setattr(claude, "run", lambda *a: result())
        assert runner.execute(cfg, "T", None, "auto", None)["backend"] == "claude"


def test_opencode_installed_agent_definition(cfg, monkeypatch, tmp_path):
    monkeypatch.setattr(opencode.shutil, "which", lambda name: "/bin/opencode")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    agent = tmp_path / "opencode/agents/terra.md"
    agent.parent.mkdir(parents=True)
    agent.write_text("Terra")
    assert opencode.available(cfg)


def test_claude_command_uses_temp_mcp_config(cfg, tmp_path):
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps(claude.mcp_config()))
    argv = claude.build_command("PROMPT", cfg, mcp)
    assert argv[:3] == ["claude", "-p", "PROMPT"]
    assert argv[argv.index("--mcp-config") + 1] == str(mcp)
    assert argv[argv.index("--allowedTools") + 1] == "mcp__tandem__*"
    assert argv[argv.index("--output-format") + 1] == "json"
    assert json.loads(mcp.read_text())["mcpServers"]["tandem"]["args"] == ["gw"]


def test_local_run_passes_job_via_stdin(cfg, monkeypatch):
    seen = {}
    proc = Proc(out=json.dumps(result()))

    def popen(argv, **kwargs):
        seen.update(argv=argv, stdin=kwargs["stdin"])
        return proc

    monkeypatch.setattr(common.subprocess, "Popen", popen)
    res = local.run("TASK", cfg, {}, 30)
    assert seen["argv"] == [sys.executable, "-m", "tandem.exec.backends.local"]
    assert seen["stdin"] == subprocess.PIPE
    job = json.loads(proc.input)
    assert job["cfg"].pop("kills") == []
    assert job == {"task": "TASK", "cfg": {k: v for k, v in cfg.items() if k != "kills"}, "timeout_s": 30}
    assert res["status"] == "done"


@pytest.mark.parametrize(
    "text, status, approval_id",
    [
        ('Hotovo.\n{"status": "done", "summary": "ok", "approval": null}', "done", None),
        ('Pokus {"x": 1} ...\n{"status": "stuck", "summary": "s", "approval": null}', "stuck", None),
        (
            '{"status": "needs_approval", "summary": "čakám", "approval": {"id": "ab12cd34", "category": "send", "reason": "r"}}',
            "needs_approval",
            "ab12cd34",
        ),
        ('{"status": "weird", "summary": "x", "approval": null}', "error", None),
    ],
)
def test_parse_result(text, status, approval_id):
    res = common.parse_result(text)
    assert res["status"] == status
    assert (res["approval"] or {}).get("id") == approval_id


def test_parse_rejects_text_after_json():
    assert common.parse_result('{"status": "done", "summary": "ok", "approval": null}\nDíky') is None


def test_parse_rejects_json_after_text_on_same_line():
    assert common.parse_result('text {"status": "done", "summary": "ok", "approval": null}') is None


def test_parse_rejects_text_line_with_status_marker():
    assert common.parse_result('text {"status":"done"}') is None


def test_parse_missing_summary_or_approval_is_error():
    res = common.parse_result('{"status": "done", "approval": null}')
    assert res["status"] == "error"
    res = common.parse_result('{"status": "done", "summary": "ok"}')
    assert res["status"] == "error"


def test_parse_accepts_closing_code_fence():
    res = common.parse_result('Hotovo\n```json\n{"status": "done", "summary": "ok", "approval": null}\n```')
    assert res["status"] == "done"


def test_parse_needs_approval_without_id_is_error():
    res = common.parse_result('{"status": "needs_approval", "summary": "x", "approval": {"category": "send"}}')
    assert res["status"] == "error" and res["approval"] is None


def test_parse_needs_approval_without_object_is_error():
    res = common.parse_result('{"status": "needs_approval", "summary": "x"}')
    assert res["status"] == "error"


def test_parse_without_json_returns_none():
    assert common.parse_result("žiadny JSON") is None


def test_finish_nonzero_exit_is_error_even_with_valid_json():
    res = common.finish('{"status": "done", "summary": "ok", "approval": null}', 1, "boom")
    assert res["status"] == "error" and res["summary"] == "boom"


def test_finish_quota_from_stderr_on_nonzero_exit():
    res = common.finish("", 1, "Error: usage limit reached")
    assert res["status"] == "error" and res["quota"] is True


def test_finish_quota_word_in_agent_text_is_not_quota():
    res = common.finish("file quota.txt not found", 0, "")
    assert res["status"] == "error" and res["quota"] is False


def test_finish_quota_in_error_status_summary():
    res = common.finish('{"status": "error", "summary": "HTTP Error 429: Too Many Requests", "approval": null}', 0, "")
    assert res["quota"] is True


def test_finish_plain_error_has_no_quota():
    res = common.finish('{"status": "stuck", "summary": "rate limit v appke", "approval": null}', 0, "")
    assert res["status"] == "stuck" and res["quota"] is False


def test_codex_result_from_agent_message(cfg, monkeypatch, tmp_path):
    out = "\n".join([
        json.dumps({"type": "item.completed", "item": {"type": "command_execution", "text": "x"}}),
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": 'Hotovo\n{"status": "done", "summary": "A", "approval": null}'}}),
    ])
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex/config.toml").write_text('[mcp_servers.other]\ncommand="other"')
    dirs = []

    def popen(argv, **kwargs):
        cwd = Path(kwargs["cwd"])
        assert not cwd.is_relative_to(tmp_path) and not list(cwd.iterdir())
        dirs.append(cwd)
        return Proc(out=out)

    monkeypatch.setattr(common.subprocess, "Popen", popen)
    res = codex.run("T", cfg, {}, 10)
    assert not dirs[0].exists()
    assert res["status"] == "done" and res["summary"] == "A"


def test_claude_result_text(cfg, monkeypatch):
    out = json.dumps({"result": '{"status": "stuck", "summary": "S", "approval": null}'})
    monkeypatch.setattr(common, "run_process", lambda argv, c, env, t: (0, out, ""))
    res = claude.run("T", cfg, {}, 10)
    assert res["status"] == "stuck" and res["summary"] == "S"


@pytest.mark.parametrize(
    "text, quota",
    [
        ("HTTP Error 429: Too Many Requests", True),
        ("You have reached your usage limit", True),
        ("Rate limit exceeded", True),
        ("Prompt limit reached for today", True),
        ("file quota.txt not found", False),
        ("bežná chyba", False),
    ],
)
def test_quota_detection(text, quota):
    assert common.is_quota_error(text) is quota


def test_prompt_uses_configured_max_failures(cfg):
    assert "3 consecutive" in common.prompt_text(cfg)


def test_build_prompt_contains_done_condition(cfg):
    prompt = runner.build_prompt("otvor poznámky", "je vidno okno", cfg)
    assert "Task: otvor poznámky" in prompt and "Done when: je vidno okno" in prompt


def test_load_usage_parses_output(monkeypatch):
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/bin/ai-usage")
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout='{"codex": {"limited": true}}'))
    usage = runner.load_usage()
    assert runner.limited(usage, "codex") and not runner.limited(usage, "opencode")


def test_load_usage_none_without_binary(monkeypatch):
    monkeypatch.setattr(runner.shutil, "which", lambda name: None)
    assert runner.load_usage() is None


@pytest.mark.parametrize("failure", [
    Proc(rc=1, err="Error: usage limit reached"),
    Proc(out='{"type":"error","message":"quota exceeded"}'),
    Proc(err="rate limit reached"),
])
def test_auto_falls_back_on_quota_with_mocked_subprocess(cfg, monkeypatch, failure):
    only(monkeypatch, "codex", "opencode")
    launched = []
    procs = {
        "codex": failure,
        "opencode": Proc(out='log\n{"status": "done", "summary": "hotovo", "approval": null}'),
    }
    fake_popen(monkeypatch, procs, launched)
    res = runner.execute(cfg, "T", None, "auto", None)
    assert launched == ["codex", "opencode"]
    assert res["status"] == "done" and res["backend"] == "opencode"


def test_auto_falls_back_on_http_429(cfg, monkeypatch):
    only(monkeypatch, "local", "claude")
    monkeypatch.setattr(local, "run", lambda *a: result("error", "HTTP Error 429: Too Many Requests", "HTTP Error 429", quota=True))
    monkeypatch.setattr(claude, "run", lambda *a: result("done", "z claude"))
    monkeypatch.setitem(cfg["exec"], "order", ["local", "claude"])
    res = runner.execute(cfg, "T", None, "auto", None)
    assert res["status"] == "done" and res["backend"] == "claude"


def test_auto_does_not_fall_back_on_quota_word_in_agent_text(cfg, monkeypatch):
    only(monkeypatch, "codex", "opencode")
    launched = []
    agent = {"type": "item.completed", "item": {"type": "agent_message", "text": "file quota.txt not found"}}
    fake_popen(monkeypatch, {"codex": Proc(out=json.dumps(agent))}, launched)
    res = runner.execute(cfg, "T", None, "auto", None)
    assert launched == ["codex"] and res["status"] == "error" and res["backend"] == "codex"


def test_no_second_run_while_first_backend_group_is_alive(cfg, monkeypatch):
    only(monkeypatch, "codex")
    state.update(cfg, mode="run", pgid=PID, run_id="prvy", step=17)
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: None)
    monkeypatch.setattr(codex, "run", lambda *a: pytest.fail("druhý beh nemal bežať"))
    res = runner.execute(cfg, "T", None, "codex", None)
    assert res["status"] == "error" and res["summary"] == "busy" and res["actions"] == 0
    assert state.load(cfg).pgid == PID and state.load(cfg).run_id == "prvy"


def test_ownership_between_backends_and_run_actions(cfg, monkeypatch):
    only(monkeypatch, "codex", "claude")
    cfg["exec"]["order"] = ["codex", "claude"]
    fake_popen(monkeypatch, {"codex": Proc(out="rate limit")}, [])

    def available(c):
        first = state.update(c, step=7)
        assert first.pgid is None
        other = runner.execute(c, "other", None, "local", None)
        assert other["status"] == "error" and other["summary"] == "busy"
        assert other["actions"] == 0 and state.load(c) == first
        return True

    monkeypatch.setattr(claude, "available", available)
    monkeypatch.setattr(claude, "run", lambda *a: result())
    res = runner.execute(cfg, "T", None, "auto", None)
    assert res["status"] == "done" and res["actions"] == 7
    with runner.ownership(cfg) as acquired:
        assert acquired


@pytest.mark.parametrize("operation", ["set", "clear", "end"])
def test_stop_is_serialized_with_exec_state_changes(cfg, monkeypatch, operation):
    state.update(cfg, mode="run", run_id="first", step=5)
    killed = []
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: killed.append(pgid))
    waiting = Event()
    flock = state.fcntl.flock

    def wait_for_lock(fd, flags):
        waiting.set()
        return flock(fd, flags)

    with ThreadPoolExecutor(max_workers=2) as pool:
        with common.locked_state(cfg):
            monkeypatch.setattr(state.fcntl, "flock", wait_for_lock)
            stopping = pool.submit(state.stop, cfg, "ručne")
            assert waiting.wait(2)
            time.sleep(0.05)
            assert not stopping.done()
            if operation == "end":
                other = pool.submit(runner.end_run, cfg, "first")
            else:
                other = pool.submit(common.set_pgid, cfg, "first", PID if operation == "set" else None)
        stopping.result(timeout=2)
        other.result(timeout=2)
    st = state.load(cfg)
    assert st.mode == "stop" and st.reason == "ručne" and st.step == 5
    assert set(killed) <= {PID}


def test_resume_does_not_clear_stop(cfg, monkeypatch):
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: None)
    state.update(cfg, mode="run", run_id="first")
    state.stop(cfg, "ručne")
    monkeypatch.setattr(config, "load", lambda: cfg)
    assert state.main(["resume"]) == 0
    assert state.load(cfg).mode == "stop"
    assert state.main(["reset"]) == 0
    assert state.load(cfg).mode == "idle"


def test_report_uses_final_snapshot(cfg, monkeypatch):
    only(monkeypatch, "codex")
    finish = runner.end_run

    def run(*args):
        state.update(cfg, step=8)
        return result()

    def finish_and_reset(c, run_id):
        st = finish(c, run_id)
        state.save(c, state.State())
        return st

    monkeypatch.setattr(codex, "run", run)
    monkeypatch.setattr(runner, "end_run", finish_and_reset)
    assert runner.execute(cfg, "T", None, "codex", None)["actions"] == 8


def test_keyboard_interrupt_during_backend_ends_run_as_stopped(cfg, monkeypatch):
    only(monkeypatch, "codex")

    def interrupted(*a):
        raise KeyboardInterrupt

    monkeypatch.setattr(codex, "run", interrupted)
    res = runner.execute(cfg, "T", None, "codex", None)
    assert res["status"] == "stopped" and "Ctrl+C" in res["summary"]
    after = state.load(cfg)
    assert after.mode == "idle" and after.pgid is None


def test_keyboard_interrupt_terminates_backend_group(cfg, monkeypatch):
    raised = []

    def interrupt_once():
        if not raised:
            raised.append(1)
            raise KeyboardInterrupt

    proc = Proc(out="o", on_communicate=interrupt_once)
    fake_popen(monkeypatch, {"x": proc}, [])
    with pytest.raises(KeyboardInterrupt):
        common.run_process(["x"], cfg, {}, 5)
    assert cfg["kills"] == [(PID, signal.SIGTERM), (PID, signal.SIGKILL)]
    assert state.load(cfg).pgid is None


def test_auto_skips_backend_limited_by_usage(cfg, monkeypatch):
    only(monkeypatch, "codex", "opencode")
    monkeypatch.setattr(runner, "load_usage", lambda: {"codex": {"limited": True}})
    monkeypatch.setattr(codex, "run", lambda *a: pytest.fail("codex nemal bežať"))
    monkeypatch.setattr(opencode, "run", lambda *a: result("done", "ok"))
    res = runner.execute(cfg, "T", None, "auto", None)
    assert res["backend"] == "opencode" and res["status"] == "done"


def test_non_quota_error_does_not_fall_back(cfg, monkeypatch):
    only(monkeypatch, "codex", "opencode")
    monkeypatch.setattr(codex, "run", lambda *a: result("error", "zlyhal", "zlyhal"))
    monkeypatch.setattr(opencode, "run", lambda *a: pytest.fail("nemal sa prepnúť"))
    res = runner.execute(cfg, "T", None, "auto", None)
    assert res["status"] == "error" and res["backend"] == "codex"


def test_state_before_and_after_run(cfg, monkeypatch):
    only(monkeypatch, "codex")
    seen = {}

    def fake(task, c, env, timeout_s):
        seen.update(state.load(c).__dict__)
        return result("done", "ok")

    monkeypatch.setattr(codex, "run", fake)
    assert state.load(cfg).mode == "idle"
    res = runner.execute(cfg, "T", None, "codex", None)
    assert seen["mode"] == "run" and seen["backend"] == "codex" and seen["run_id"] == res["run_id"]
    assert seen["pgid"] is None
    after = state.load(cfg)
    assert after.mode == "idle" and after.pgid is None


def test_pgid_recorded_while_process_runs(cfg, monkeypatch):
    seen = {}
    agent = {"type": "item.completed", "item": {"type": "agent_message", "text": '{"status": "done", "summary": "ok", "approval": null}'}}
    proc = Proc(out=json.dumps(agent), on_communicate=lambda: seen.update(pgid=state.load(cfg).pgid))
    fake_popen(monkeypatch, {"codex": proc}, [])
    only(monkeypatch, "codex")
    res = runner.execute(cfg, "T", None, "codex", None)
    assert seen["pgid"] == PID
    assert res["status"] == "done"
    assert state.load(cfg).pgid is None


def test_stop_during_run_returns_stopped(cfg, monkeypatch):
    only(monkeypatch, "codex")
    proc = Proc(rc=-15, err="", on_communicate=lambda: state.update(cfg, mode="stop", reason="test"))
    fake_popen(monkeypatch, {"codex": proc}, [])
    res = runner.execute(cfg, "T", None, "codex", None)
    assert res["status"] == "stopped" and res["summary"] == "test"
    assert state.load(cfg).mode == "stop"


def test_stop_during_run_in_fake_backend_returns_stopped(cfg, monkeypatch):
    only(monkeypatch, "codex")
    monkeypatch.setattr(codex, "run", lambda *a: (state.update(cfg, mode="stop", reason="ručne"), result("error", "x"))[1])
    res = runner.execute(cfg, "T", None, "codex", None)
    assert res["status"] == "stopped" and res["summary"] == "ručne"
    assert state.load(cfg).mode == "stop"


def test_stop_during_usage_check_does_not_start_backend(cfg, monkeypatch):
    only(monkeypatch, "codex")

    def usage():
        state.update(cfg, mode="stop", reason="počas ai-usage")
        return {}

    monkeypatch.setattr(runner, "load_usage", usage)
    monkeypatch.setattr(codex, "run", lambda *a: pytest.fail("backend nemal bežať"))
    res = runner.execute(cfg, "T", None, "auto", None)
    assert res["status"] == "stopped"
    assert state.load(cfg).mode == "stop"


def test_stopped_state_refuses_new_run(cfg, monkeypatch):
    only(monkeypatch, "codex")
    state.update(cfg, mode="stop", reason="kill", step=16)
    monkeypatch.setattr(codex, "run", lambda *a: pytest.fail("nemal bežať"))
    res = runner.execute(cfg, "T", None, "codex", None)
    assert res["status"] == "stopped" and res["summary"] == "kill"
    assert res["actions"] == 0


def test_exception_in_backend_leaves_state_idle(cfg, monkeypatch):
    only(monkeypatch, "codex")

    def boom(*a):
        raise RuntimeError("pád")

    monkeypatch.setattr(codex, "run", boom)
    res = runner.execute(cfg, "T", None, "codex", None)
    assert res["status"] == "error" and res["summary"] == "pád"
    assert state.load(cfg).mode == "idle"


def test_no_available_backend_is_error(cfg, monkeypatch):
    only(monkeypatch)
    res = runner.execute(cfg, "T", None, "auto", None)
    assert res["status"] == "error" and "Žiadny dostupný" in res["summary"]


def test_needs_approval_passes_id(cfg, monkeypatch):
    only(monkeypatch, "codex")
    approval = {"id": "ab12cd34", "category": "send", "reason": "odoslanie"}
    monkeypatch.setattr(codex, "run", lambda *a: result("needs_approval", "čakám", approval=approval))
    res = runner.execute(cfg, "T", None, "codex", None)
    assert res["status"] == "needs_approval" and res["approval"]["id"] == "ab12cd34"


def test_main_json_output(cfg, monkeypatch, capsys):
    only(monkeypatch, "codex")
    monkeypatch.setattr(codex, "run", lambda *a: result("done", "hotovo"))
    assert runner.main(["--task", "T", "--backend", "codex", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "done" and out["backend"] == "codex" and out["summary"] == "hotovo"
    assert set(out) == {"status", "summary", "run_id", "backend", "approval", "actions", "seconds"}


def test_run_process_records_pgid_and_clears_it(cfg, monkeypatch):
    seen = {}
    proc = Proc(out="o", err="e", on_communicate=lambda: seen.update(pgid=state.load(cfg).pgid))
    fake_popen(monkeypatch, {"x": proc}, [])
    assert common.run_process(["x"], cfg, {}, 5) == (0, "o", "e")
    assert seen["pgid"] == PID and state.load(cfg).pgid is None


def test_run_process_pgid_write_failure_kills_group(cfg, monkeypatch):
    proc = Proc(out="o")
    fake_popen(monkeypatch, {"x": proc}, [])

    def failing(c, st):
        raise OSError("disk plný")

    monkeypatch.setattr(common.state, "save", failing)
    rc, out, err = common.run_process(["x"], cfg, {}, 5)
    assert rc == 1 and "disk plný" in err
    assert cfg["kills"] == [(PID, signal.SIGKILL)]
    assert proc.calls == 1


def test_run_process_stop_before_start_kills_group(cfg, monkeypatch):
    state.update(cfg, mode="stop", reason="rýchlo")
    proc = Proc(out="o")
    fake_popen(monkeypatch, {"x": proc}, [])
    common.run_process(["x"], cfg, {}, 5)
    assert cfg["kills"] == [(PID, signal.SIGTERM), (PID, signal.SIGKILL)]


def test_run_process_timeout_terminates_group(cfg, monkeypatch):
    proc = Proc(out="", err="", timeouts=1)
    fake_popen(monkeypatch, {"x": proc}, [])
    rc, _, err = common.run_process(["x"], cfg, {}, 1)
    assert rc == -1 and "timeout" in err
    assert cfg["kills"][0] == (PID, signal.SIGTERM)


def test_run_process_missing_binary(cfg, monkeypatch):
    def missing(argv, **kwargs):
        raise FileNotFoundError("nič")

    monkeypatch.setattr(common.subprocess, "Popen", missing)
    rc, _, err = common.run_process(["x"], cfg, {}, 5)
    assert rc == 127 and "nič" in err


def test_picture_is_data_url():
    content = SimpleNamespace(mimeType="image/png", data="AAA")
    assert local.picture(content) == {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}}


def test_openai_tools_schema():
    tools = [SimpleNamespace(name="click", description=None, inputSchema=None)]
    fn = local.openai_tools(tools)[0]["function"]
    assert fn["name"] == "click" and fn["parameters"] == {"type": "object", "properties": {}}


def tool_reply(*calls):
    return {"choices": [{"message": {"content": "", "tool_calls": [
        {"id": f"c{i}", "function": {"name": name, "arguments": json.dumps(args)}} for i, (name, args) in enumerate(calls)
    ]}}]}


def text_reply(text):
    return {"choices": [{"message": {"content": text}}]}


def run_loop(cfg, monkeypatch, replies, call, max_actions=60):
    seq = iter(replies)

    async def inline(fn, *args):
        return fn(*args)

    monkeypatch.setattr(asyncio, "to_thread", inline)
    monkeypatch.setattr(local, "chat", lambda lc, messages, tools, t: next(seq))
    cfg["exec"]["max_actions"] = max_actions
    tools = [SimpleNamespace(name="click", description="", inputSchema=None)]
    return asyncio.run(local.loop("T", cfg, tools, call, time.monotonic() + 30))


def test_local_loop_calls_tool_then_finishes(cfg, monkeypatch):
    calls = []

    async def call(name, args):
        calls.append((name, args))
        return "klik ok", [], False

    res = run_loop(cfg, monkeypatch, [
        tool_reply(("click", {"x": 1})),
        text_reply('{"status": "done", "summary": "hotovo", "approval": null}'),
    ], call)
    assert calls == [("click", {"x": 1})]
    assert res["status"] == "done"


def test_local_denied_in_batch_stops_immediately(cfg, monkeypatch):
    calls = []

    async def call(name, args):
        calls.append(name)
        return "DENIED(hidden): skryté okno", [], True

    res = run_loop(cfg, monkeypatch, [tool_reply(("click", {}), ("click", {}))], call)
    assert calls == ["click"]
    assert res["status"] == "stuck" and "DENIED" in res["summary"]


def test_local_needs_approval_in_batch_returns_approval(cfg, monkeypatch):
    calls = []

    async def call(name, args):
        calls.append(name)
        return "NEEDS_APPROVAL id=ab12cd34 category=send: Odoslanie správy", [], False

    res = run_loop(cfg, monkeypatch, [tool_reply(("click", {}), ("click", {}))], call)
    assert calls == ["click"]
    assert res["status"] == "needs_approval"
    assert res["approval"] == {"id": "ab12cd34", "category": "send", "reason": "Odoslanie správy"}


def test_local_needs_approval_without_id_is_error(cfg, monkeypatch):
    async def call(name, args):
        return "NEEDS_APPROVAL category=send: bez id", [], False

    res = run_loop(cfg, monkeypatch, [tool_reply(("click", {}))], call)
    assert res["status"] == "error" and res["approval"] is None


def test_local_stop_between_steps(cfg, monkeypatch):
    async def call(name, args):
        state.update(cfg, mode="stop", reason="ručne")
        return "ok", [], False

    res = run_loop(cfg, monkeypatch, [tool_reply(("click", {})), tool_reply(("click", {}))], call)
    assert res["status"] == "stopped" and res["summary"] == "ručne"


@pytest.mark.parametrize("mode, status", [("stop", "stopped"), ("pause", "stuck")])
def test_local_state_change_in_batch(cfg, monkeypatch, mode, status):
    calls = []

    async def call(name, args):
        calls.append(name)
        state.update(cfg, mode=mode, reason="ručne")
        return "ok", [], False

    replies = [tool_reply(("click", {}), ("click", {}), ("click", {}))]
    if mode == "pause":
        replies.append(tool_reply(("click", {})))
    res = run_loop(cfg, monkeypatch, replies, call)
    assert calls == ["click"]
    assert res["status"] == status and "ručne" in res["summary"]


def test_local_max_actions_counts_each_call(cfg, monkeypatch):
    calls = []

    async def call(name, args):
        calls.append(name)
        return "ok", [], False

    res = run_loop(cfg, monkeypatch, [tool_reply(("click", {}), ("click", {}), ("click", {}))], call, max_actions=2)
    assert len(calls) == 2 and res["status"] == "stuck"


def test_local_paused_skips_rest_of_batch(cfg, monkeypatch):
    calls = []

    async def call(name, args):
        calls.append(name)
        return "PAUSED: pozastavené", [], True

    res = run_loop(cfg, monkeypatch, [tool_reply(("click", {}), ("click", {})), tool_reply(("click", {}))], call)
    assert calls == ["click", "click"]
    assert res["status"] == "stuck" and res["summary"].startswith("PAUSED")


def test_local_paused_once_then_retry_succeeds(cfg, monkeypatch):
    results = iter([("PAUSED: čakanie", [], True), ("ok", [], False)])

    async def call(name, args):
        return next(results)

    res = run_loop(cfg, monkeypatch, [
        tool_reply(("click", {}), ("click", {})),
        tool_reply(("click", {})),
        text_reply('{"status": "done", "summary": "hotovo", "approval": null}'),
    ], call)
    assert res["status"] == "done"


def test_local_consecutive_failures_are_stuck(cfg, monkeypatch):
    calls = []

    async def call(name, args):
        calls.append(name)
        return "chyba nástroja", [], True

    res = run_loop(cfg, monkeypatch, [tool_reply(("click", {}), ("click", {}), ("click", {}), ("click", {}))], call)
    assert len(calls) == 3
    assert res["status"] == "stuck" and "po sebe idúcich zlyhaní" in res["summary"]


def test_local_success_resets_failure_count(cfg, monkeypatch):
    results = iter([("chyba", [], True), ("ok", [], False), ("chyba", [], True), ("ok", [], False)])

    async def call(name, args):
        return next(results)

    res = run_loop(cfg, monkeypatch, [
        tool_reply(("click", {}), ("click", {}), ("click", {}), ("click", {})),
        text_reply('{"status": "done", "summary": "hotovo", "approval": null}'),
    ], call)
    assert res["status"] == "done"


def test_local_nudges_then_error(cfg, monkeypatch):
    async def call(name, args):
        return "", [], False

    res = run_loop(cfg, monkeypatch, [text_reply("nič")] * 5, call)
    assert res["status"] == "error" and "formáte" in res["summary"]


def test_local_bad_json_arguments_are_reported_to_model(cfg, monkeypatch):
    async def call(name, args):
        pytest.fail("nemal volať nástroj")

    reply = {"choices": [{"message": {"content": "", "tool_calls": [
        {"id": "c0", "function": {"name": "click", "arguments": "{nie json"}}
    ]}}]}
    res = run_loop(cfg, monkeypatch, [reply, text_reply('{"status": "stuck", "summary": "s", "approval": null}')], call)
    assert res["status"] == "stuck"


def test_local_child_prints_result(cfg, monkeypatch, capsys):
    async def fake_session(task, c, env, deadline):
        return {"status": "done", "summary": "ok", "approval": None}

    monkeypatch.setattr(local, "session", fake_session)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"task": "T", "cfg": cfg, "timeout_s": 5})))
    assert local.main([]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "done"


def test_local_child_http_429_is_error_with_quota_text(cfg, monkeypatch, capsys):
    async def fake_session(task, c, env, deadline):
        raise urllib.error.HTTPError("u", 429, "Too Many Requests", None, None)

    monkeypatch.setattr(local, "session", fake_session)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"task": "T", "cfg": cfg, "timeout_s": 5})))
    local.main([])
    out = capsys.readouterr().out
    assert json.loads(out)["status"] == "error"
    assert common.is_quota_error(out)


def test_local_unavailable_when_server_down(cfg, monkeypatch):
    def down(*a, **k):
        raise urllib.error.URLError("spojenie odmietnuté")

    monkeypatch.setattr(local.urllib.request, "urlopen", down)
    assert local.available(cfg) is False


def test_quota_fallback_skipped_after_actions(cfg, monkeypatch):
    only(monkeypatch, "codex", "claude")
    cfg["exec"]["order"] = ["codex", "claude"]

    def acted(*a):
        state.update(cfg, step=3)
        return {**result("error", "rate limit"), "quota": True}

    monkeypatch.setattr(codex, "run", acted)
    monkeypatch.setattr(claude, "run", lambda *a: pytest.fail("fallback po akciách"))
    res = runner.execute(cfg, "T", None, "auto", None)
    assert res["backend"] == "codex" and res["status"] == "error" and res["actions"] == 3


def test_group_killed_after_normal_exit(cfg, monkeypatch):
    killed = []
    monkeypatch.setattr(common, "kill_group", lambda pid, sig=signal.SIGTERM: killed.append((pid, sig)))
    state.update(cfg, mode="run", run_id="r1")
    rc, out, _ = common.run_process([sys.executable, "-c", "print('ok')"], cfg, {**os.environ, "TANDEM_RUN_ID": "r1"}, 10)
    assert rc == 0 and out.strip() == "ok"
    assert killed and killed[-1][1] == signal.SIGKILL
    assert state.load(cfg).pgid is None


def test_codex_forwards_display_env_to_gateway(cfg):
    argv = codex.build_command("PROMPT", cfg, {"DISPLAY": ":0", "I3SOCK": "/run/i3", "TANDEM_RUN_ID": "r1", "SECRET": "x"})
    env_arg = next(a for a in argv if a.startswith("mcp_servers.tandem.env="))
    assert 'DISPLAY=":0"' in env_arg and 'I3SOCK="/run/i3"' in env_arg and 'TANDEM_RUN_ID="r1"' in env_arg
    assert "SECRET" not in env_arg


def test_codex_service_tier_optional(cfg):
    cfg["exec"]["codex"]["service_tier"] = ""
    assert not any(a.startswith("service_tier=") for a in codex.build_command("P", cfg))
    cfg["exec"]["codex"]["service_tier"] = "fast"
    assert 'service_tier="fast"' in codex.build_command("P", cfg)


def test_codex_isolated_home_has_only_auth(tmp_path):
    source = tmp_path / "codex"
    source.mkdir()
    (source / "auth.json").write_text("{}")
    (source / "AGENTS.md").write_text("private")
    root = tmp_path / "run"
    root.mkdir()
    env = codex.isolated_home(str(root), {"CODEX_HOME": str(source), "DISPLAY": ":0"})
    home = Path(env["CODEX_HOME"])
    assert env["DISPLAY"] == ":0" and home.parent == root
    assert sorted(p.name for p in home.iterdir()) == ["auth.json"]
