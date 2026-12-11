"""Task queue between the webhook API and the workers.

The API only validates and enqueues, so it answers webhooks in milliseconds
(GitHub gives up after 10 seconds). Pub/Sub absorbs bursts, retries failed
runs with backoff, and moves poison messages to a dead-letter topic.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Protocol

from .errors import RetryableError
from .models import Task

log = logging.getLogger(__name__)


class TaskQueue(Protocol):
    def publish(self, task: Task) -> None: ...


class InMemoryQueue:
    """For local runs and tests."""

    def __init__(self) -> None:
        self.tasks: list[Task] = []

    def publish(self, task: Task) -> None:
        self.tasks.append(task)


class PubSubQueue:
    def __init__(self, topic: str, subscription: str | None = None):
        from google.cloud import pubsub_v1  # imported lazily: optional dependency

        self._pubsub = pubsub_v1
        self._topic = topic
        self._subscription = subscription
        self._publisher = pubsub_v1.PublisherClient()

    def publish(self, task: Task) -> None:
        future = self._publisher.publish(
            self._topic,
            task.to_json().encode(),
            task_id=task.task_id,
            task_type=task.task_type.value,
            repo=task.repo,
        )
        future.result(timeout=10)

    def consume(self, handler: Callable[[Task], object], *, max_concurrent: int) -> None:
        """Block forever, running ``handler`` for each message.

        Runs take minutes, so flow control caps in-flight messages at the
        worker's concurrency and the client keeps extending each lease until
        ``max_lease_duration``. Exactly-once delivery is enabled on the
        subscription (see Terraform), and the worker is idempotent on top of
        that: a redelivered task adopts the same sandbox claim.
        """
        import signal
        from concurrent.futures import ThreadPoolExecutor

        if not self._subscription:
            raise RuntimeError("PUBSUB_SUBSCRIPTION is not set")

        subscriber = self._pubsub.SubscriberClient()
        flow = self._pubsub.types.FlowControl(max_messages=max_concurrent, max_lease_duration=7200)
        executor = ThreadPoolExecutor(max_workers=max_concurrent)
        scheduler = self._pubsub.subscriber.scheduler.ThreadScheduler(executor)

        def callback(message: Any) -> None:
            try:
                task = Task.from_json(message.data)
            except Exception:
                log.exception("dropping malformed message %s", message.message_id)
                message.ack()
                return
            try:
                handler(task)
                message.ack()
            except RetryableError as exc:
                log.warning("retrying task %s: %s", task.task_id, exc)
                message.nack()
            except Exception:
                log.exception("unexpected failure on task %s; will retry", task.task_id)
                message.nack()

        future = subscriber.subscribe(
            self._subscription, callback, flow_control=flow, scheduler=scheduler
        )

        # On SIGTERM (a rollout or scale-down), stop pulling new messages but let
        # in-flight runs finish. The Deployment's termination grace period is set
        # longer than MAX_RUN_SECONDS for this. If a lease lapses meanwhile and
        # the message is redelivered, the run lock makes the second copy a no-op.
        def stop(signum: int, frame: object) -> None:
            log.info("SIGTERM: draining %s", self._subscription)
            future.cancel()

        signal.signal(signal.SIGTERM, stop)
        with subscriber:
            try:
                future.result()
            except Exception:  # cancelled, or the stream failed
                log.info("stopped pulling from %s", self._subscription)
        executor.shutdown(wait=True)
