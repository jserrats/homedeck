#!/usr/bin/env bash
#
# Deploy the published HomeDeck image to production.
#
# Override the defaults when deploying to another host:
#   HOMEDECK_DEPLOY_HOST=071 HOMEDECK_DEPLOY_DIR=/home/jserrats/homedeck \
#     scripts/deploy.sh

set -euo pipefail

host="${HOMEDECK_DEPLOY_HOST:-071}"
remote_dir="${HOMEDECK_DEPLOY_DIR:-/home/jserrats/homedeck}"

echo "Deploying HomeDeck to ${host}:${remote_dir}"
ssh "$host" bash -s -- "$remote_dir" <<'REMOTE'
set -euo pipefail
cd "$1"
sudo -n docker compose pull
sudo -n docker compose up -d --remove-orphans
sudo -n docker compose ps
REMOTE
