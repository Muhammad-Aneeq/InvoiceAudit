"""In-memory job store for the API.

The store owns the V7 duplicate `seen` set for exactly the same reason the
batch loop in `pipeline.py` does: the validator receives it as an argument
and stays a pure function (FR-3.3). One store = one submission session; a
restart forgets what it has seen, which is acceptable for a demo surface and
documented in the README.

Page PNGs are kept in memory next to the result so the UI can show the
document beside the extraction. Synthetic invoices are ~100-300 KB/page, so
even a long demo session stays comfortably small.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

from invoiceaudit.models import PipelineResult
from invoiceaudit.pipeline import duplicate_key

JobStatus = Literal["queued", "processing", "done", "failed"]

#: Upload modes map straight onto FR-4.7: "single" is the same code path with
#: max_iterations forced to 0, not a second implementation.
JobMode = Literal["agentic", "single"]


@dataclass
class Job:
    """One uploaded document and everything the UI needs to render it."""

    id: str
    filename: str
    mode: JobMode
    status: JobStatus = "queued"
    submitted_at: str = ""
    result: PipelineResult | None = None
    error: str | None = None
    page_pngs: list[bytes] = field(default_factory=list)


class JobStore:
    """Thread-safe: uploads are processed on worker threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []  # insertion order; list() returns newest first
        self._seen: set[tuple[str, str]] = set()

    def create(self, filename: str, mode: JobMode) -> Job:
        job = Job(
            id=uuid.uuid4().hex[:12],
            filename=filename,
            mode=mode,
            submitted_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        with self._lock:
            self._jobs[job.id] = job
            self._order.append(job.id)
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self) -> list[Job]:
        with self._lock:
            return [self._jobs[i] for i in reversed(self._order)]

    def delete(self, job_id: str) -> bool:
        with self._lock:
            if job_id not in self._jobs:
                return False
            del self._jobs[job_id]
            self._order.remove(job_id)
            return True

    def snapshot_seen(self) -> frozenset[tuple[str, str]]:
        """Immutable view for the validator — never hand out the live set."""
        with self._lock:
            return frozenset(self._seen)

    def mark_processing(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.status = "processing"

    def complete(self, job_id: str, result: PipelineResult, page_pngs: list[bytes]) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:  # deleted mid-flight; drop the result
                return
            job.status = "done"
            job.result = result
            job.page_pngs = page_pngs
            if result.record is not None:
                self._seen.add(
                    duplicate_key(result.record.vendor_name, result.record.invoice_number)
                )

    def fail(self, job_id: str, error: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.status = "failed"
                job.error = error
