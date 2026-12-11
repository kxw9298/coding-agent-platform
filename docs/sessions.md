# Sessions

A pull request can wait hours or days for review. Keeping a sandbox alive
that long wastes money and holds a slot in the team's concurrency cap. So
sandboxes are thrown away after every run, and the session is saved instead.

## What a session is

The Claude Agent SDK writes each conversation to a transcript file under
`$CLAUDE_CONFIG_DIR/projects/<project-key>/<session-id>.jsonl`. Passing
`resume=<session-id>` continues that conversation with its full history, so
the agent remembers what it changed and why.

In the sandbox, `CLAUDE_CONFIG_DIR` is `/workspace/.claude-state`, inside
sandboxd's root, so the worker can read and write transcripts through the
sandboxd file API.

## Lifecycle

```mermaid
stateDiagram-v2
  [*] --> Running: Jira label → run 1
  Running --> Saved: PR opened, transcript saved
  Saved --> Resumed: /agent comment → run n
  Resumed --> Saved: pushed to PR branch, transcript saved
  Saved --> Expired: GCS lifecycle rule (30 days)
  Running --> [*]: failed or no changes (nothing saved)
```

| Step | What happens |
| --- | --- |
| Run ends with a PR | The runner copies the transcript to `.platform/out/transcript.jsonl`. The worker uploads it to GCS and writes a Firestore record keyed by `repo#pr` with the session id, branch and transcript URI. |
| `/agent` comment arrives | The worker looks up `repo#pr`, downloads the transcript, and writes it to `.platform/in/transcript.jsonl` in a new sandbox. The runner places it under the project key for `/workspace/repo` and passes `resume`. |
| Session not found | The runner starts a new session and adds a warning to the result. The agent reads the PR diff to catch up (the review skill tells it how). |
| PR merged or closed | New `/agent` comments are rejected. Transcripts expire by lifecycle rule. |

The code changes themselves are never part of the session: they are
committed on the PR branch. A new sandbox clones the branch, and dependencies
come back quickly from Artifactory. Only scratch files are lost.

## Why not keep the sandbox alive

Agent Sandbox can suspend a sandbox (delete the pod, keep its persistent
volumes) and resume it later. That keeps scratch files and build caches, at
the cost of a persistent disk per open PR and more state to garbage-collect.
For PR follow-ups, cloning plus a restored transcript is simpler and almost
as fast. Suspend and resume is the better fit if the platform later adds
interactive sessions where a user chats with a running agent.

## Within a run

Inside one run, the SDK keeps the conversation in memory and on local disk.
If a run fails halfway (a node preemption, a timeout), nothing is pushed and
the requester is told. They trigger it again, and it starts fresh. A
mid-run checkpoint (for example LangGraph-style) is not needed while runs
are about 15 minutes. Revisit if runs get much longer.

## Failure modes

| Failure | Behavior |
| --- | --- |
| Worker crashes mid-run | The message's lease lapses and Pub/Sub redelivers it. The claim's shutdown timer deletes the old sandbox. If the old claim still exists, the new attempt adopts it, finds the run lock, and stops. **Gap:** that message is then acknowledged, so the run is never reported. Fix: write a heartbeat into the lock file and let a new attempt take over a lock older than a few minutes. |
| Spot node preempted | The runner command fails. The worker reports the run as failed, releases the claim and revokes credentials. A run is never retried automatically once the agent has started, because it has already spent tokens and may have pushed. The requester triggers it again. |
| Sandbox cannot be claimed or prepared | Nothing has run yet, so the worker raises a retryable error and Pub/Sub redelivers with backoff (5 attempts, then the dead-letter topic). |
| Run hits `MAX_RUN_SECONDS` | sandboxd kills the runner (exit 124). The worker reports `timed_out`. Nothing is pushed. |
| Transcript upload fails | Logged. The PR is still reported. The next `/agent` comment starts a fresh session. |
| Engineer pushes to the agent's branch | The next run clones the branch as it is now. The agent's memory may be out of date, so the review skill tells it to diff against the base branch first. |
| Duplicate webhook delivery | Same task id, same run id, same claim name. The second copy adopts the claim, cannot take the lock, and does nothing. |
