#!/usr/bin/env bash
# Runs as root at image build time
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
    python3.12 \
    python3.12-venv \
    python3.12-dev \
    build-essential \
    git \
    jq \
    shellcheck
rm -rf /var/lib/apt/lists/*

if getent group docker >/dev/null && id bits >/dev/null 2>&1; then
    usermod -aG docker bits
fi

install -d /opt/doghome/devcontainer/features/system-tests/lifecycle
install -m 0755 lifecycle/postCreate.sh /opt/doghome/devcontainer/features/system-tests/lifecycle/postCreate.sh
