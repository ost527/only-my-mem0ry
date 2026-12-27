#!/bin/bash
# only-my-mem0ry installer (macOS).
# Sets up: a python venv + deps, and an ON-DEMAND launchd backend agent.
#
# Lifecycle: your MCP client launches a lightweight stdio proxy
# (server/mem0_proxy.py) which auto-starts this shared backend and keeps it warm
# while the client is open; the backend idle-exits when the last client closes.
# No menu-bar app, no manual toggle.
#
# Settings: an environment variable given now, else the installed plist, else the default,
# so running it again keeps your settings. E.g.: MEM0_MCP_PORT=8800 MEM0_IDLE_TIMEOUT=900 ./install.sh
set -euo pipefail
REPO="$(cd "$(dirname "$0")" && pwd)"

LA="$HOME/Library/LaunchAgents"
SERVER_LABEL="com.only-my-mem0ry.server"

echo "==> only-my-mem0ry installer"
echo "    repo:        $REPO"
echo "    mode:        direct store (no LLM); agent-driven memory"

# ---- prerequisites ----
candidates=(python3 python3.13 python3.12 python3.11 python3.10)
if [[ -n "${PYTHON:-}" ]]; then candidates=("$PYTHON"); fi
for candidate in "${candidates[@]}"; do
  if PY_MINOR=$("$candidate" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null); then
    case "$PY_MINOR" in
      3.10|3.11|3.12|3.13) PYTHON="$candidate"; break ;;
    esac
  fi
  PY_MINOR=""
done
if [[ -z "$PY_MINOR" ]]; then
  echo "ERROR: install Python 3.13, then run PYTHON=/path/to/python3.13 ./install.sh (supported: 3.10–3.13)." >&2
  exit 1
fi
# Pin the base executable before moving .venv can change PATH resolution.
if ! BASE=$("$PYTHON" -c '
import sys
from pathlib import Path
base = Path(sys._base_executable).resolve(strict=True)
if base.is_relative_to(Path(sys.argv[1]).resolve()):
    sys.exit(1)
print(base)
' "$REPO/.venv" 2>/dev/null) || [[ "$BASE" != /* ]] ||
   ! "$BASE" -c 'import sys; sys.exit(sys.prefix != sys.base_prefix or
        "%d.%d" % sys.version_info[:2] != sys.argv[1])' "$PY_MINOR" 2>/dev/null; then
  echo "ERROR: cannot verify base Python $PY_MINOR outside .venv. Set PYTHON=/path/to/python3.13 and retry." >&2
  exit 1
fi
PYTHON="$BASE"
echo "    Python:      $PYTHON ($PY_MINOR)"

# ---- settings: decided (and refused, if the installed plist is unreadable) before any change ----
PLIST="$LA/$SERVER_LABEL.plist"
echo "==> settings:"
"$PYTHON" "$REPO/launchd/plist_settings.py" check "$REPO" "$PLIST"

mkdir -p "$HOME/Library/Logs" "$LA"

"$PYTHON" "$REPO/launchd/install.py" "$REPO" "$PLIST" "$PYTHON"

CLIENT="$("$PYTHON" "$REPO/launchd/plist_settings.py" client "$REPO" "$PLIST")"
cat <<EOF

==> Done. The backend is registered as an on-demand launchd agent (starts OFF).

Add this MCP server to your client config
(e.g. ~/.kiro/settings/mcp.json, Claude Desktop, Cursor, ...):

$CLIENT

How it runs: launching your IDE/CLI spawns the proxy, which auto-starts the
shared backend; closing the last client lets the backend idle-exit (MEM0_IDLE_TIMEOUT
above) and free its RAM. Multiple clients safely share the one backend. No toggle.

Memories are embedded locally and stored verbatim — no LLM, no API key.

Recommended: make agents recall/save WITHOUT being told. Server instructions
and tool descriptions already push for this, but for maximum reliability paste
the rules snippet from README.md ("Getting agents to use memory proactively")
into your agent's always-on rules file (AGENTS.md / CLAUDE.md / .cursorrules).
EOF
