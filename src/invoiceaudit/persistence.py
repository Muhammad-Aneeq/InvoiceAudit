"""Outputs and run summary — spec FR-7.

Two hard rules here:

  * `Decimal` serializes as a JSON **string**, never a number. A
    float-serialized total in the "ERP-ready" output would undo the trust
    argument at the very last step (FR-7.1). Pydantic's serializer handles
    this; the summary builds its own JSON, so it converts explicitly.

  * Repair traces are written for **every** document the loop touched,
    including successful repairs (FR-7.4). A repair that worked is as
    informative as one that didn't — and it is the only way to audit a
    suspected fiat repair after the fact.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from invoiceaudit.ingestion import PageImage
from invoiceaudit.models import PipelineResult
from invoiceaudit.router import SUSPECT_FIAT_CHECK_ID

ACCEPTED_DIR = "accepted"
REVIEW_DIR = "review"
SUMMARY_NAME = "run_summary.json"


def write_result(
    result: PipelineResult,
    output_root: Path | str,
    pages: Sequence[PageImage] | None = None,
) -> Path:
    """Write one result to accepted/ or review/ and return the path written.

    Auto-accepted documents get the clean record only — that is what an ERP
    would consume (FR-7.1). Everything else gets the full PipelineResult
    including the repair trace, plus a copy of page 1 so the reviewer can see
    the document without hunting for it (FR-7.2).
    """
    root = Path(output_root)
    stem = Path(result.source_file).stem

    if result.decision == "AUTO_ACCEPT" and result.record is not None:
        destination = root / ACCEPTED_DIR / f"{stem}.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(result.record.model_dump_json(indent=2), encoding="utf-8")
        return destination

    destination = root / REVIEW_DIR / f"{stem}.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(result.model_dump_json(indent=2), encoding="utf-8")

    if pages:
        (destination.parent / f"{stem}.source.png").write_bytes(pages[0].png_bytes)

    return destination


def _percentile(values: Sequence[int], fraction: float) -> int:
    """Nearest-rank percentile. Small-N friendly and dependency-free."""
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def build_run_summary(
    results: Sequence[PipelineResult],
    skips: dict[str, int] | None = None,
) -> dict[str, object]:
    """Assemble the FR-7.3 payload.

    Beyond counts, this is where the agentic behaviour becomes visible: repair
    outcomes, the iteration histogram, tool-call volume and the suspect_fiat
    count. Those four are what turn "the loop ran" into "here is what it did".
    """
    total = len(results)
    accepted = [r for r in results if r.decision == "AUTO_ACCEPT"]
    review = [r for r in results if r.decision == "REVIEW"]

    outcomes: dict[str, int] = {}
    iterations: dict[str, int] = {}
    for result in results:
        outcomes[result.repair_outcome] = outcomes.get(result.repair_outcome, 0) + 1
        key = str(result.iterations_used)
        iterations[key] = iterations.get(key, 0) + 1

    latencies = [r.total_latency_ms for r in results]
    input_tokens = sum(r.total_input_tokens for r in results)
    output_tokens = sum(r.total_output_tokens for r in results)
    cost = sum((r.estimated_cost_usd for r in results), Decimal("0"))

    suspect_fiat = sum(1 for r in results if r.suspect_fiat)
    fiat_violations = sum(
        1
        for r in results
        for v in r.violations
        if v.check_id == SUSPECT_FIAT_CHECK_ID
    )

    return {
        "documents": total,
        "auto_accepted": len(accepted),
        "review": len(review),
        # Rates are reported as None rather than 0.0 for an empty run: a 0%
        # accept rate over zero documents is not a fact about the system.
        "accept_rate": round(len(accepted) / total, 4) if total else None,
        "review_rate": round(len(review) / total, 4) if total else None,
        "repair_outcomes": dict(sorted(outcomes.items())),
        "iteration_histogram": dict(sorted(iterations.items(), key=lambda kv: int(kv[0]))),
        "tool_calls": sum(len(a.tool_calls) for r in results for a in r.attempts),
        "documents_using_tools": sum(
            1 for r in results if any(a.tool_calls for a in r.attempts)
        ),
        "suspect_fiat_documents": suspect_fiat,
        "suspect_fiat_violations": fiat_violations,
        "check_skips": dict(sorted((skips or {}).items())),
        "total_input_tokens": input_tokens,
        "total_output_tokens": output_tokens,
        # Decimal -> string, for the same reason as everywhere else.
        "estimated_cost_usd": str(cost),
        "latency_ms": {
            "p50": _percentile(latencies, 0.50),
            "p95": _percentile(latencies, 0.95),
            "total": sum(latencies),
        },
        "decisions": [
            {
                "source_file": r.source_file,
                "decision": r.decision,
                "repair_outcome": r.repair_outcome,
                "iterations_used": r.iterations_used,
                "suspect_fiat": r.suspect_fiat,
                "reasons": list(r.decision_reasons),
            }
            for r in results
        ],
    }


def write_run_summary(
    results: Sequence[PipelineResult],
    output_root: Path | str,
    skips: dict[str, int] | None = None,
) -> Path:
    root = Path(output_root)
    root.mkdir(parents=True, exist_ok=True)
    destination = root / SUMMARY_NAME
    destination.write_text(
        json.dumps(build_run_summary(results, skips), indent=2), encoding="utf-8"
    )
    return destination
