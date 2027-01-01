#!/bin/sh
set -e

# Ensure required storage directories exist under /app/data
mkdir -p /app/data/temp /app/data/completed

# If running as root (standard Docker container startup), fix permissions on /app/data
# and drop privileges to the unprivileged 'sonora' user.
if [ "$(id -u)" = "0" ]; then
    # Fix ownership strictly on /app/data (do not modify unrelated system files)
    chown -R sonora:sonora /app/data
    chmod 750 /app/data
    exec gosu sonora "$@"
fi

# If already running as unprivileged user (e.g., rootless Docker or explicit --user),
# execute command directly.
exec "$@"
