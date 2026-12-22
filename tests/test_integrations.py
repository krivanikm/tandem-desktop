import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_json_files_are_valid():
    for rel in ("integrations/opencode/mcp.json", "integrations/claude/mcp.json"):
        data = json.loads((ROOT / rel).read_text())
        assert isinstance(data, dict)


def test_opencode_mcp_fragment():
    data = json.loads((ROOT / "integrations/opencode/mcp.json").read_text())
    tandem = data["mcp"]["servers"]["tandem"]
    assert tandem["type"] == "local"
    assert tandem["command"] == ["tandem", "gw"]
    assert tandem["codemode"] is False
    assert "enabled" not in tandem


def test_claude_mcp_config():
    data = json.loads((ROOT / "integrations/claude/mcp.json").read_text())
    tandem = data["mcpServers"]["tandem"]
    assert tandem["command"] == "tandem"
    assert tandem["args"] == ["gw"]


def test_terra_agent_frontmatter():
    text = (ROOT / "integrations/opencode/terra.md").read_text()
    assert text.startswith("---\n")
    frontmatter = text.split("---", 2)[1]
    assert re.search(r"^description:\s*\S", frontmatter, re.MULTILINE)
    assert re.search(r"^mode:\s*subagent\s*$", frontmatter, re.MULTILINE)
    assert re.search(r"^model:\s*openai/gpt-6\.1-terra#low\s*$", frontmatter, re.MULTILINE)
    assert re.search(r"^permissions:\s*$", frontmatter, re.MULTILINE)
    assert not re.search(r"^(tools|permission|variant):", frontmatter, re.MULTILINE)
    rules = re.findall(r'action:\s*"([^"]+)"\s*\n\s*resource:\s*"\*"\s*\n\s*effect:\s*(\w+)', frontmatter)
    assert rules == [("*", "deny"), ("tandem_*", "allow")]
    body = text.split("---", 2)[2]
    assert '"status"' in body and '"summary"' in body and '"approval"' in body


def test_skill_mentions_required_workflow():
    text = (ROOT / "integrations/skill/SKILL.md").read_text().lower()
    for needle in (
        "tandem exec --json",
        "--task",
        "--done",
        "needs_approval",
        "tandem approve",
        "terra",
        "sociálne siete",
        "$mod+escape",
    ):
        assert needle in text


def test_readme_exists_and_documents_agents():
    readme = ROOT / "integrations/README.md"
    assert readme.exists()
    text = readme.read_text()
    assert "OpenCode" in text
    assert "Claude Code" in text
    assert "/home/" not in text
    assert "~/.config" in text


def test_install_script_syntax():
    script = ROOT / "scripts/install.sh"
    assert script.exists()
    result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    text = script.read_text()
    assert "set -euo pipefail" in text
    assert "uv venv --system-site-packages" in text
    assert "sha256" in text
