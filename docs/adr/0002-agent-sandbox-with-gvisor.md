# ADR 0002: One Agent Sandbox per run, on gVisor, from a warm pool

**Status:** accepted

## Context

Each run executes code the agent wrote or downloaded, in repositories with
untrusted content. We need strong isolation, fast start, and scale to zero.

## Decision

- Use the `kubernetes-sigs/agent-sandbox` controller. The worker creates one
  `SandboxClaim` per run, served from a `SandboxWarmPool`, and deletes it at
  the end. The claim also has a shutdown timer as a safety net.
- Run sandboxes with `runtimeClassName: gvisor` on a dedicated GKE Sandbox
  node pool that autoscales from zero on Spot VMs.
- Build the sandbox image on `sandboxd` and talk to it directly on the pod
  IP from the worker. That gives per-command environment variables (for
  credentials), file upload and download, and command time limits, without
  the sandbox router's proxy timeout.

## Consequences

- Kernel-level isolation close to a VM, with container start times.
  The warm pool hides scheduling and image pull time.
- Credentials are passed per command, so they are never stored in the claim
  spec (and in etcd), and the warm pool is still used.
- gVisor has some syscall and performance overhead for heavy builds.
  Acceptable for typical unit test runs; heavy builds may need bigger nodes.
- We depend on a young project whose client API still changes. The client
  is pinned (v1.0.14) and wrapped in `sandbox.py` so churn stays in one file.

## Alternatives

- **Plain Kubernetes Jobs with gVisor.** Simple, but no warm pool, no claim
  adoption for idempotency, and we would build file transfer and exec
  ourselves.
- **Kata Containers or Firecracker microVMs.** Stronger isolation with a
  real guest kernel; more operational work on GKE. Agent Sandbox supports
  Kata, so this stays an option without changing the platform.
- **A VM per run.** Strongest isolation, but slow to start and expensive.
