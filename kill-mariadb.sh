#!/usr/bin/env bash
# =============================================================================
# kill-mariadb.sh — Stop/kill a stuck local MariaDB process (macOS/Linux)
# Run this whenever mysqld/mariadbd needs to be forced down, e.g. it won't
# stop cleanly via `brew services stop mariadb` or is blocking port 3306.
# =============================================================================
# Usage:
#   ./kill-mariadb.sh
# =============================================================================
set -uo pipefail

echo "=== Killing MariaDB ==="

# 1 — Try the clean way first, if installed via Homebrew
if command -v brew >/dev/null 2>&1 && brew list --formula 2>/dev/null | grep -qx mariadb; then
    echo "[1/2] Stopping via 'brew services stop mariadb'..."
    brew services stop mariadb >/dev/null 2>&1
fi

# 2 — Force-kill any remaining mysqld/mariadbd processes
PIDS=$(pgrep -f "mysqld|mariadbd" || true)

if [ -z "$PIDS" ]; then
    echo "[2/2] No mysqld/mariadbd process found."
else
    echo "[2/2] Force-killing PID(s): $PIDS"
    kill -9 $PIDS
    echo "      Done."
fi

# 3 — Free port 3306 if anything is still bound to it
PORT_PID=$(lsof -ti tcp:3306 || true)
if [ -n "$PORT_PID" ]; then
    echo "      Port 3306 still in use by PID $PORT_PID, killing it too..."
    kill -9 $PORT_PID
fi

echo "=== MariaDB stopped ==="
