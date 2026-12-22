import json
import os
import shutil
import tempfile
from pathlib import Path

from tandem.exec import common

FORWARD_ENV = (
    "DISPLAY",
    "XAUTHORITY",
    "I3SOCK",
    "SWAYSOCK",
    "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR",
    "XDG_SESSION_TYPE",
    "DBUS_SESSION_BUS_ADDRESS",
    "TANDEM_RUN_ID",
    "TANDEM_CUL_BIN",
    "TANDEM_HOST",
    "TANDEM_CONFIG",
)

BUILTIN_FEATURES = ("shell_tool", "unified_exec", "computer_use", "browser_use", "in_app_browser", "apps", "plugins")


def mcp_env(env: dict | None) -> str:
    items = [f"{k}={json.dumps(env[k])}" for k in FORWARD_ENV if env and env.get(k)]
    return "mcp_servers.tandem.env={" + ", ".join(items) + "}"


def build_command(prompt: str, cfg: dict, env: dict | None = None) -> list[str]:
    codex = cfg["exec"]["codex"]
    argv = [
        "codex",
        "exec",
        "--skip-git-repo-check",
        "--json",
        "--ignore-user-config",
        "--sandbox",
        "read-only",
        "-m",
        codex["model"],
        "-c",
        f"model_reasoning_effort={codex['effort']}",
        "-c",
        'mcp_servers.tandem.command="tandem"',
        "-c",
        'mcp_servers.tandem.args=["gw"]',
        "-c",
        'mcp_servers.tandem.default_tools_approval_mode="approve"',
    ]
    if codex.get("service_tier"):
        argv += ["-c", f"service_tier={json.dumps(codex['service_tier'])}"]
    if env:
        argv += ["-c", mcp_env(env)]
    for feature in BUILTIN_FEATURES:
        argv += ["--disable", feature]
    return [*argv, prompt]


def agent_text(out: str) -> str:
    texts = []
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        item = event.get("item") if isinstance(event, dict) else None
        if isinstance(item, dict) and item.get("type") == "agent_message":
            texts.append(str(item.get("text", "")))
    return "\n".join(texts)


def available(cfg: dict) -> bool:
    return shutil.which("codex") is not None


def isolated_home(root: str, env: dict) -> dict:
    source = Path(env.get("CODEX_HOME") or Path(env.get("HOME", "~")).expanduser() / ".codex")
    home = Path(root) / "codex-home"
    home.mkdir(mode=0o700)
    auth = source / "auth.json"
    if auth.is_file():
        os.symlink(auth, home / "auth.json")
    return {**env, "CODEX_HOME": str(home)}


def run(task: str, cfg: dict, env: dict, timeout_s: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="tandem-codex-", dir="/tmp") as root:
        cwd = Path(root) / "work"
        cwd.mkdir()
        env = isolated_home(root, env)
        rc, out, err = common.run_process(build_command(task, cfg, env), cfg, env, timeout_s, cwd=str(cwd))
    return common.finish(agent_text(out), rc, err, out)
