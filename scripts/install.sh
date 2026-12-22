#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCK="$ROOT/vendor.lock"
BIN_DIR="${HOME}/.local/share/tandem-desktop/bin"
BIN="$BIN_DIR/computer-use-linux"

if ! command -v uv >/dev/null 2>&1; then
  echo "Chyba: uv nie je nainštalovaný." >&2
  exit 1
fi

read_lock() {
  local key="$1"
  sed -nE "s/^[[:space:]]*${key}[[:space:]]*=[[:space:]]*\"([^\"]*)\".*/\1/p" "$LOCK"
}

VERSION="$(read_lock version)"
ASSET="$(read_lock asset)"
SHA256="$(read_lock sha256)"
REPO="$(read_lock repo)"

if [[ -z "$VERSION" || -z "$ASSET" || -z "$REPO" || ! "$SHA256" =~ ^[0-9a-fA-F]{64}$ ]]; then
  echo "Chyba: vendor.lock musí obsahovať version, asset, repo a platný sha256." >&2
  exit 1
fi

URL="https://github.com/${REPO}/releases/download/v${VERSION}/${ASSET}"
mkdir -p "$BIN_DIR"
TMP="$(mktemp "$BIN_DIR/.computer-use-linux.XXXXXX")"
trap 'rm -f "$TMP"' EXIT

echo "Sťahujem computer-use-linux v${VERSION} z ${URL}"
curl -fL --retry 3 --output "$TMP" "$URL"

ACTUAL="$(sha256sum "$TMP" | awk '{print $1}')"
if [[ "$ACTUAL" != "${SHA256,,}" ]]; then
  echo "Chyba: kontrolný súčet sha256 nesedí. Očakávaný ${SHA256}, vypočítaný ${ACTUAL}." >&2
  exit 1
fi

chmod u+x "$TMP"
mv -fT "$TMP" "$BIN"
trap - EXIT
echo "Binárka je pripravená v $BIN"

cd "$ROOT"
uv venv --system-site-packages --python /usr/bin/python3 .venv
uv pip install -e . --python .venv/bin/python

cat <<EOF

Aktivuj $ROOT/.venv/bin/activate v termináli, z ktorého spustíš plánovač.
V OpenCode pridaj integrations/opencode/terra.md do .opencode/agents/
a zlúč integrations/opencode/mcp.json (mcp.servers) do projektového opencode.json.
V Claude Code zlúč integrations/claude/mcp.json do projektového .mcp.json.
Skill z integrations/skill/SKILL.md vlož do skills/tandem/ pod .opencode alebo .claude.
Do konfigurácie i3 môžeš pridať:
bindsym \$mod+Escape exec --no-startup-id $ROOT/.venv/bin/tandem stop
EOF
