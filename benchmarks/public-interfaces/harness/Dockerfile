# Isolated environment for one benchmark run: the agent (Claude Code CLI), python and the repository's
# requirements (lint-imports, mypy). Only the run's tree is mounted, at /work.
FROM python:3.12-slim

ARG CLAUDE_CODE_VERSION
RUN apt-get update \
    && apt-get install -y --no-install-recommends nodejs npm git ripgrep ca-certificates build-essential \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}"

COPY requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt
ENV PATH=/opt/venv/bin:$PATH

# Clean, non-root HOME (Claude Code refuses to skip permissions as root). The harness mounts a fresh
# settings file and the token file at run time.
RUN useradd --create-home --uid 1000 bench
USER bench
WORKDIR /work
