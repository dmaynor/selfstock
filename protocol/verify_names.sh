#!/bin/sh
# Name-addressing verification on a host without Docker.
#
# Creates a private mount namespace, bind-mounts a hosts file that
# maps the compose service names (licensing, server) to 127.0.0.1 —
# the local stand-in for Docker's embedded DNS — and runs
# demo_names.py inside it. All services in the demo address each
# other by NAME, never by IP or localhost.
set -e
cd "$(dirname "$0")/.."
HOSTS=$(mktemp)
printf '127.0.0.1 localhost licensing server monitor\n' > "$HOSTS"
cp "$HOSTS" /tmp/lantern-hosts
unshare -rm sh -c 'mount --bind /tmp/lantern-hosts /etc/hosts && python3 protocol/demo_names.py'
