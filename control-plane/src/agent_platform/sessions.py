"""Agent sessions that outlive their sandbox.

A run that opens a PR saves the agent's transcript. When a reviewer comments
``/agent ...`` hours later, a fresh sandbox restores that transcript and the
agent resumes the same session, so it remembers why it made its changes.
Nothing sits idle while a PR waits for review.

* ``SessionStore``: small record keyed by repo and PR number (Firestore).
* ``TranscriptStore``: the transcript itself (GCS, with a lifecycle rule).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Protocol


@dataclass
class SessionRecord:
    repo: str
    pr_number: int
    session_id: str
    branch: str
    transcript_uri: str
    team: str
    last_run_id: str
    updated_at: str = ""

    def __post_init__(self) -> None:
        if not self.updated_at:
            self.updated_at = datetime.now(UTC).isoformat()


class SessionStore(Protocol):
    def get(self, repo: str, pr_number: int) -> SessionRecord | None: ...

    def put(self, record: SessionRecord) -> None: ...


class TranscriptStore(Protocol):
    def save(self, session_id: str, data: bytes) -> str: ...

    def load(self, uri: str) -> bytes: ...


def _doc_id(repo: str, pr_number: int) -> str:
    return f"{repo.replace('/', '__')}__{pr_number}"


class InMemorySessionStore:
    def __init__(self) -> None:
        self.records: dict[str, SessionRecord] = {}

    def get(self, repo: str, pr_number: int) -> SessionRecord | None:
        return self.records.get(_doc_id(repo, pr_number))

    def put(self, record: SessionRecord) -> None:
        self.records[_doc_id(record.repo, record.pr_number)] = record


class InMemoryTranscriptStore:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    def save(self, session_id: str, data: bytes) -> str:
        uri = f"mem://transcripts/{session_id}.jsonl"
        self.blobs[uri] = data
        return uri

    def load(self, uri: str) -> bytes:
        return self.blobs[uri]


class FirestoreSessionStore:
    def __init__(self, collection: str, database: str = "(default)"):
        from google.cloud import firestore

        self._col = firestore.Client(database=database).collection(collection)

    def get(self, repo: str, pr_number: int) -> SessionRecord | None:
        snap = self._col.document(_doc_id(repo, pr_number)).get()
        return SessionRecord(**snap.to_dict()) if snap.exists else None

    def put(self, record: SessionRecord) -> None:
        self._col.document(_doc_id(record.repo, record.pr_number)).set(asdict(record))


class GcsTranscriptStore:
    def __init__(self, bucket: str, prefix: str = "transcripts/"):
        from google.cloud import storage

        self._bucket = storage.Client().bucket(bucket)
        self._name = bucket
        self._prefix = prefix

    def save(self, session_id: str, data: bytes) -> str:
        blob = self._bucket.blob(f"{self._prefix}{session_id}.jsonl")
        blob.upload_from_string(data, content_type="application/x-ndjson")
        return f"gs://{self._name}/{blob.name}"

    def load(self, uri: str) -> bytes:
        name = uri.removeprefix(f"gs://{self._name}/")
        return self._bucket.blob(name).download_as_bytes()
