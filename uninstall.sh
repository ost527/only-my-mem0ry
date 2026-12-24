#!/bin/bash
# Remove the launchd backend agent. Keeps your stored memories/venv/logs.
set -uo pipefail
REPO="$(cd "$(dirname "$0")" && pwd)"
LA="$HOME/Library/LaunchAgents"
PLIST="$LA/com.only-my-mem0ry.server.plist"
DATA_DIR="$HOME/.only-my-mem0ry"
if [ -f "$PLIST" ] && command -v python3 >/dev/null; then
  CHROMA_PATH="$(python3 -c 'import plistlib,sys; d=plistlib.load(open(sys.argv[1],"rb")); print((d.get("EnvironmentVariables") or {}).get("MEM0_CHROMA_PATH", ""))' "$PLIST" 2>/dev/null || true)"
  [ -z "$CHROMA_PATH" ] || DATA_DIR="$(dirname "$CHROMA_PATH")"
fi

launchctl unload "$PLIST" 2>/dev/null || true
rm -f "$PLIST"

# Legacy cleanup: remove the old menu-bar toggle agent + app if present
# (versions before the automatic stdio-proxy lifecycle).
launchctl unload "$LA/com.mem0mcp.toggle.plist" 2>/dev/null || true
rm -f "$LA/com.mem0mcp.toggle.plist"
rm -rf "$HOME/Applications/mem0 toggle.app"

# The launchd backend was unloaded above. Per-client proxies belong to their MCP clients and
# close with them; do not use name-based pkill here because it can kill an unrelated server,
# editor or shell command that merely mentions the script name.

cat <<EOF
Uninstalled: launchd backend agent (com.only-my-mem0ry.server) + any legacy menu-bar toggle.

Kept on purpose (delete manually if you want a full wipe):
  - venv:  $REPO/.venv (and any $REPO/.venv.bak.*)
  - data:  $DATA_DIR  (memories, metadata, history, core mirror and exports)
  - launchd backups:  $LA/com.only-my-mem0ry.server.plist.bak.*
  - logs:  ~/Library/Logs/only-my-mem0ry.log
  - the "only-my-mem0ry" entry in your MCP client config
EOF
