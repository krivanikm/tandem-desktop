import os
import re
import shutil
import subprocess
from pathlib import Path

from tandem.exec import common

UNAVAILABLE = "OpenCode nie je dostupný alebo sa nepodarilo overiť agenta terra"


def build_command(prompt: str, cfg: dict) -> list[str]:
    opencode = cfg["exec"]["opencode"]
    return [
        "opencode",
        "run",
        "--agent",
        opencode["agent"],
        "-m",
        opencode["model"],
        "--variant",
        opencode["variant"],
        prompt,
    ]


def available(cfg: dict) -> bool:
    if cfg["exec"]["opencode"]["agent"] != "terra" or not shutil.which("opencode"):
        return False
    roots = [Path.cwd() / ".opencode", Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser() / "opencode"]
    if os.environ.get("OPENCODE_CONFIG_DIR"):
        roots.append(Path(os.environ["OPENCODE_CONFIG_DIR"]))
    if any((root / folder / "terra.md").is_file() for root in roots for folder in ("agents", "agent")):
        return True
    try:
        agents = subprocess.run(
            ["opencode", "agent", "list"], capture_output=True, text=True, timeout=5, env={**os.environ, "NO_COLOR": "1"}
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return False
    return agents.returncode == 0 and bool(re.search(r"^terra(?: \((?:primary|subagent|all)\))?$", agents.stdout, re.M))


def run(task: str, cfg: dict, env: dict, timeout_s: int) -> dict:
    rc, out, err = common.run_process(build_command(task, cfg), cfg, env, timeout_s)
    return common.finish(out, rc, err)
