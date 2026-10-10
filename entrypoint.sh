#!/bin/sh
# Swap is provisioned by Fly via swap_size_mb in fly.toml (no manual dd/mkswap here).

# Raise open-file descriptor limit if permitted
ulimit -n 65535 2>/dev/null || true

# Start the web and worker processes under the supervisor (see
# supervisor.py for why this isn't Fly's native process-groups feature).
echo "Starting application..."
exec python supervisor.py
