"""Pipeline orchestration — per-file and per-batch.

Shape: ingest -> agent (extract / validate / repair, bounded) -> route -> persist.

The pipeline deliberately knows nothing about iterations, budgets or the fiat
detector. It hands pages to `run_agent`, receives a trace, and routes on the
final record. That keeps the loop's three bounds in exactly one place
(`agent.py`) rather than spread across orchestration.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path

from invoiceaudit.agent import run_agent
from invoiceaudit.config import Config
from invoiceaudit.extract.base import VisionExtractor
from invoiceaudit.ingestion import IngestionError, PageImage, iter_input_files, load_pages
from invoiceaudit.models import PipelineResult
from invoiceaudit.router import route


def normalize_vendor(name: str) -> str:
    """Vendor key for V7's duplicate check.

    Lives here because the batch loop owns the `seen` set that the validator
    receives as an argument — that ownership is what keeps FR-3.3 purity.
    """
    return " ".join(name.strip().casefold().split())


def duplicate_key(record_vendor: str, invoice_number: str) -> tuple[str, str]:
    return normalize_vendor(record_vendor), invoice_number.strip().casefold()


class FileOutcome:
    """A processed file plus the artefacts the caller needs to persist it."""

    __slots__ = ("result", "pages", "skips")

    def __init__(
        self,
        result: PipelineResult,
        pages: Sequence[PageImage] | None,
        skips: dict[str, int],
    ) -> None:
        self.result = result
        self.pages = pages
        self.skips = skips


def process_file(
    path: Path | str,
    extractor: VisionExtractor,
    cfg: Config | None = None,
    seen: frozenset[tuple[str, str]] = frozenset(),
    today: date | None = None,
) -> FileOutcome:
    """Run one file end to end. Never raises for a bad input (FR-1.5)."""
    config = cfg or Config()
    resolved = Path(path)

    try:
        pages: Sequence[PageImage] = load_pages(resolved, config.ingestion)
    except IngestionError as exc:
        return FileOutcome(_failed(resolved, f"could not read file: {exc}"), None, {})

    # The agent owns extraction, validation and the bounded repair loop.
    # With max_iterations=0 this is exactly a single pass (FR-4.7).
    agent = run_agent(pages, extractor, seen, config, today=today)

    if agent.repair_outcome == "extraction_failed":
        return FileOutcome(
            _failed(resolved, agent.failure_reason or "extraction failed"), pages, agent.skips
        )

    decision, reasons = route(
        agent.record, agent.final_violations, agent.attempts, config.router
    )

    result = PipelineResult(
        source_file=str(resolved),
        record=agent.record,
        violations=list(agent.final_violations),
        decision=decision,
        decision_reasons=reasons,
        attempts=list(agent.attempts),
        iterations_used=agent.iterations_used,
        repair_outcome=agent.repair_outcome,
        model_used=agent.model_used,
        total_latency_ms=agent.total_latency_ms,
        total_input_tokens=agent.total_input_tokens,
        total_output_tokens=agent.total_output_tokens,
        estimated_cost_usd=config.pricing.cost(
            agent.total_input_tokens, agent.total_output_tokens
        ),
    )
    return FileOutcome(result, pages, agent.skips)


def process_batch(
    path: Path | str,
    extractor: VisionExtractor,
    cfg: Config | None = None,
    today: date | None = None,
) -> tuple[list[FileOutcome], dict[str, int]]:
    """Run every input under `path`, accumulating V7 duplicate state.

    Returns the per-file outcomes and the run-wide skip totals. The batch loop
    owns `seen` so the validator can stay a pure function (FR-3.3).
    """
    config = cfg or Config()
    files = iter_input_files(path)

    seen: set[tuple[str, str]] = set()
    outcomes: list[FileOutcome] = []
    skips: dict[str, int] = {}

    for file_path in files:
        outcome = process_file(file_path, extractor, config, frozenset(seen), today=today)
        outcomes.append(outcome)

        for check_id, count in outcome.skips.items():
            skips[check_id] = skips.get(check_id, 0) + count

        record = outcome.result.record
        if record is not None:
            seen.add(duplicate_key(record.vendor_name, record.invoice_number))

    return outcomes, skips


def _failed(path: Path, reason: str) -> PipelineResult:
    return PipelineResult(
        source_file=str(path),
        record=None,
        violations=[],
        decision="REVIEW",
        decision_reasons=[reason],
        attempts=[],
        iterations_used=0,
        repair_outcome="extraction_failed",
    )
