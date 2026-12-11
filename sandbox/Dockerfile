# Execution environment for one agent run.
#
# Built FROM the sandboxd runtime image ("topology A" in the agent-sandbox
# docs): sandboxd is the container's main process, the control plane talks to
# it over the pod network, and every command the agent runs executes in this
# image. Only tools baked in here are available to the agent.
#
# Pin SANDBOXD_IMAGE to the agent-sandbox release that matches the client
# version in control-plane/pyproject.toml (v1.0.14 or later).
ARG SANDBOXD_IMAGE=us-central1-docker.pkg.dev/k8s-staging-images/agent-sandbox/sandboxd:latest-main
FROM ${SANDBOXD_IMAGE}

USER root

# Base tools the agent and the runner need. Language toolchains go in stack
# images built FROM this one (sandbox-python, sandbox-java, sandbox-node...),
# selected per repo in the catalog. See docs/operations.md.
RUN apt-get update \
  && apt-get install -y --no-install-recommends \
       ca-certificates curl git jq ripgrep \
       python3 python3-venv python3-pip \
  && rm -rf /var/lib/apt/lists/*

# Claude Agent SDK. The wheel bundles the Claude Code CLI, so no Node.js is
# needed. Pin the version and bump it deliberately.
ARG CLAUDE_AGENT_SDK_VERSION=0.2.192
RUN python3 -m venv /opt/platform/venv \
  && /opt/platform/venv/bin/pip install --no-cache-dir "claude-agent-sdk==${CLAUDE_AGENT_SDK_VERSION}"

# Platform code and policy. Owned by root and read-only to the agent (UID 1000).
COPY runner/ /opt/platform/runner/
COPY plugin/ /opt/platform/plugin/
COPY config/managed-settings.json /etc/claude-code/managed-settings.json
RUN chmod -R a-w /opt/platform /etc/claude-code \
  && chmod 0755 /opt/platform/runner/run_agent.py

ENV PATH=/opt/platform/venv/bin:${PATH} \
    CLAUDE_CONFIG_DIR=/workspace/.claude-state \
    IS_SANDBOX=1 \
    DISABLE_AUTOUPDATER=1

USER 1000
WORKDIR /workspace
# ENTRYPOINT is inherited from the sandboxd image; the SandboxTemplate passes its flags.
