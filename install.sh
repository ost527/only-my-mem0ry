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
command -v python3 >/dev/null || { echo "ERROR: python3 not found (need Python 3.10+)"; exit 1; }
PY_MINOR="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
python3 -c 'import sys; raise SystemExit(sys.version_info < (3, 10))' || {
  echo "ERROR: Python $PY_MINOR is too old; install Python 3.10+ and run this installer again."
  exit 1
}

# ---- settings: decided (and refused, if the installed plist is unreadable) before any change ----
PLIST="$LA/$SERVER_LABEL.plist"
echo "==> settings:"
python3 "$REPO/launchd/plist_settings.py" check "$REPO" "$PLIST"

mkdir -p "$HOME/Library/Logs" "$LA"

# ---- python venv + deps ----
echo "==> creating venv + installing deps (downloads torch etc; may take several minutes)..."
if [ -e "$REPO/.venv" ]; then
  VENV_MINOR="$("$REPO/.venv/bin/python3" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)"
  if [ "$VENV_MINOR" != "$PY_MINOR" ]; then
    VENV_BACKUP="$REPO/.venv.bak.$(date +%Y%m%d-%H%M%S)-$$"
    mv "$REPO/.venv" "$VENV_BACKUP"
    echo "    existing Python ${VENV_MINOR:-unknown} venv moved to: $VENV_BACKUP"
  fi
fi
python3 -m venv "$REPO/.venv"
"$REPO/.venv/bin/python3" -m pip install -q -U pip
"$REPO/.venv/bin/python3" -m pip install -q -r "$REPO/requirements.txt"

# ---- render + load the on-demand backend launchd agent ----
echo "==> installing on-demand launchd backend agent..."
python3 "$REPO/launchd/plist_settings.py" write "$REPO" "$PLIST"

launchctl unload "$PLIST" 2>/dev/null || true
launchctl load -w "$PLIST"   # registers it; RunAtLoad=false so it stays OFF until a client needs it

CLIENT="$(python3 "$REPO/launchd/plist_settings.py" client "$REPO" "$PLIST")"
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
