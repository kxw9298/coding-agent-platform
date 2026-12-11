"""Control plane for the coding agent platform.

The control plane turns triggers (a Jira label, a ``/agent`` PR comment) into
agent runs. Each run gets its own short-lived sandbox and short-lived,
narrowly scoped credentials. See ``docs/architecture.md``.
"""

__version__ = "0.1.0"
