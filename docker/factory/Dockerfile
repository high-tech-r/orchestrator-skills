# Build from repository root. Operator chooses verified image digest and exact CLI versions.
ARG BASE_IMAGE=node:22-bookworm-slim
FROM ${BASE_IMAGE}
ARG CODEX_VERSION
ARG CLAUDE_VERSION
ARG WORKER_UID=1000
ARG WORKER_GID=1000
RUN printf '%s\n' "$CODEX_VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$' && \
    printf '%s\n' "$CLAUDE_VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$' && \
    apt-get update && apt-get install -y --no-install-recommends python3 git ca-certificates passwd bubblewrap socat && \
    rm -rf /var/lib/apt/lists/* && \
    npm install -g --prefix /usr/local "@openai/codex@$CODEX_VERSION" "@anthropic-ai/claude-code@$CLAUDE_VERSION"
# Numeric identity must match the WSL coordinator's uid/gid for scratch mounts.
RUN test "$WORKER_UID" -gt 0 && test "$WORKER_GID" -gt 0 && \
    (getent group "$WORKER_GID" >/dev/null || groupadd -g "$WORKER_GID" factory) && \
    (if getent passwd "$WORKER_UID" >/dev/null; then usermod -d /home/factory -g "$WORKER_GID" "$(getent passwd "$WORKER_UID" | cut -d: -f1)"; else useradd -u "$WORKER_UID" -g "$WORKER_GID" -d /home/factory factory; fi) && \
    mkdir -p /home/factory/.codex /workspace /exchange /opt/factory && \
    chown "$WORKER_UID:$WORKER_GID" /home/factory /home/factory/.codex /workspace /exchange && chmod 0700 /home/factory /home/factory/.codex
COPY scripts/agent_bridge.py scripts/factory_launcher.py scripts/factory_scheduler.py scripts/factory_worktree.py scripts/factory_common.py scripts/factory_container_worker.py scripts/factory_egress_proxy.py /opt/factory/
# An installed bundle and a strict umask keep files owner-only; the worker is not root.
RUN chmod 0644 /opt/factory/*.py
ENV HOME=/home/factory CODEX_HOME=/home/factory/.codex DISABLE_UPDATES=1 PYTHONDONTWRITEBYTECODE=1
USER ${WORKER_UID}:${WORKER_GID}
WORKDIR /workspace
ENTRYPOINT ["/usr/bin/python3", "/opt/factory/factory_container_worker.py"]
