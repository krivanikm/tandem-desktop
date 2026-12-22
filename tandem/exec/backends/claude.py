import json
import shutil
import tempfile
from pathlib import Path

from tandem.exec import common


def mcp_config() -> dict:
    return {"mcpServers": {"tandem": {"command": "tandem", "args": ["gw"]}}}


def build_command(prompt: str, cfg: dict, mcp_path: Path) -> list[str]:
    return [
        "claude",
        "-p",
        prompt,
        "--model",
        cfg["exec"]["claude"]["model"],
        "--tools",
        "",
        "--strict-mcp-config",
        "--mcp-config",
        str(mcp_path),
        "--allowedTools",
        "mcp__tandem__*",
        "--output-format",
        "json",
    ]


def result_text(out: str) -> str:
    try:
        data = json.loads(out)
    except ValueError:
        return out
    if isinstance(data, dict) and isinstance(data.get("result"), str):
        return data["result"]
    return out


def available(cfg: dict) -> bool:
    return shutil.which("claude") is not None


def run(task: str, cfg: dict, env: dict, timeout_s: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="tandem-claude-") as tmp:
        mcp_path = Path(tmp) / "mcp.json"
        mcp_path.write_text(json.dumps(mcp_config()))
        rc, out, err = common.run_process(build_command(task, cfg, mcp_path), cfg, env, timeout_s)
    return common.finish(result_text(out), rc, err, out)
