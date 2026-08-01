"""Metrics — spec FR-9.4.

Two definitions carry more weight than the rest and are worth reading closely:

`auto_accept_precision` is **None, never 1.0, when nothing was accepted.** A
run that auto-accepted zero documents has not achieved perfect precision; it
has produced no evidence. Printing 100% there would be the single most
misleading number this project could publish.

`fiat_leakage` is the FR-4.9 detector's **recall on the cases that matter** —
of the false repairs that slipped through to auto-accept, how many the detector
failed to flag. `suspect_fiat_rate` measures its precision. Precision without
recall says nothing about whether the guard works: a detector that fires once,
correctly, and misses everything else would look excellent on precision alone.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from invoiceaudit.evaluation.compare import DocumentComparison
from invoiceaudit.models import PipelineResult
from invoiceaudit.router import SUSPECT_FIAT_CHECK_ID


def _rate(numerator: int, denominator: int) -> float | None:
    """Rate, or None when the denominator is zero.

    None means "no evidence", which is a different statement from 0.0 and must
    not be collapsed into it.
    """
    if denominator == 0:
        return None
    return round(numerator / denominator, 4)


@dataclass
class DocumentOutcome:
    """One document under one arm: what the pipeline did, and whether it was right."""

    stem: str
    result: PipelineResult
    comparison: DocumentComparison

    @property
    def accepted(self) -> bool:
        return self.result.decision == "AUTO_ACCEPT"

    @property
    def correct(self) -> bool:
        return self.comparison.fully_correct

    @property
    def had_first_pass_error(self) -> bool:
        """Whether the initial extraction failed at least one ERROR check."""
        if not self.result.attempts:
            return True  # extraction never produced a record
        return any(v.severity == "ERROR" for v in self.result.attempts[0].violations)

    @property
    def repaired_to_passing(self) -> bool:
        """Loop drove an initially-failing document to a clean arithmetic state."""
        if not self.had_first_pass_error:
            return False
        if self.result.iterations_used == 0:
            return False
        return not any(v.severity == "ERROR" for v in self.result.violations)

    @property
    def flagged_fiat(self) -> bool:
        return any(v.check_id == SUSPECT_FIAT_CHECK_ID for v in self.result.violations)


@dataclass
class ArmMetrics:
    """Metrics for one arm (baseline / agentic / agentic-no-tools)."""

    arm: str
    documents: int = 0

    # Shared metrics, reported for every arm.
    correct_fields: int = 0
    total_fields: int = 0
    documents_fully_correct: int = 0
    auto_accepted: int = 0
    accepted_and_correct: int = 0
    reviewed: int = 0
    documents_with_errors: int = 0
    errored_and_reviewed: int = 0

    # Agentic-only.
    first_pass_failures: int = 0
    repaired: int = 0
    true_repairs: int = 0
    false_repairs: int = 0
    flagged_fiat: int = 0
    flagged_and_wrong: int = 0
    leaked_false_repairs: int = 0
    no_progress: int = 0
    documents_using_tools: int = 0
    tool_calls: int = 0
    iteration_histogram: dict[str, int] = field(default_factory=dict)

    total_input_tokens: int = 0
    total_output_tokens: int = 0
    estimated_cost_usd: Decimal = Decimal("0")
    total_latency_ms: int = 0

    # -- derived ------------------------------------------------------------

    @property
    def field_accuracy(self) -> float | None:
        return _rate(self.correct_fields, self.total_fields)

    @property
    def document_accuracy(self) -> float | None:
        """The number that exposes the per-field-accuracy illusion."""
        return _rate(self.documents_fully_correct, self.documents)

    @property
    def auto_accept_precision(self) -> float | None:
        """THE headline guarantee. None when nothing was accepted."""
        return _rate(self.accepted_and_correct, self.auto_accepted)

    @property
    def auto_accept_rate(self) -> float | None:
        """CH-2: precision held by accepting nothing is not an improvement."""
        return _rate(self.auto_accepted, self.documents)

    @property
    def review_rate(self) -> float | None:
        return _rate(self.reviewed, self.documents)

    @property
    def catch_rate(self) -> float | None:
        """Of documents with an extraction error, how many were held back."""
        return _rate(self.errored_and_reviewed, self.documents_with_errors)

    @property
    def repair_yield(self) -> float | None:
        return _rate(self.repaired, self.first_pass_failures)

    @property
    def true_repair_rate(self) -> float | None:
        return _rate(self.true_repairs, self.repaired)

    @property
    def false_repair_rate(self) -> float | None:
        return _rate(self.false_repairs, self.repaired)

    @property
    def suspect_fiat_rate(self) -> float | None:
        """Detector precision: of flagged documents, how many were really wrong."""
        return _rate(self.flagged_and_wrong, self.flagged_fiat)

    @property
    def fiat_leakage(self) -> float | None:
        """Detector recall on the cases that matter. Lower is better."""
        return _rate(self.leaked_false_repairs, self.false_repairs)

    @property
    def mean_iterations(self) -> float | None:
        if not self.documents:
            return None
        total = sum(int(k) * v for k, v in self.iteration_histogram.items())
        return round(total / self.documents, 4)

    def to_dict(self) -> dict[str, object]:
        return {
            "arm": self.arm,
            "documents": self.documents,
            "field_accuracy": self.field_accuracy,
            "document_accuracy": self.document_accuracy,
            "auto_accept_precision": self.auto_accept_precision,
            "auto_accept_rate": self.auto_accept_rate,
            "review_rate": self.review_rate,
            "catch_rate": self.catch_rate,
            "auto_accepted": self.auto_accepted,
            "accepted_and_correct": self.accepted_and_correct,
            "documents_fully_correct": self.documents_fully_correct,
            "first_pass_failures": self.first_pass_failures,
            "repaired": self.repaired,
            "repair_yield": self.repair_yield,
            "true_repairs": self.true_repairs,
            "true_repair_rate": self.true_repair_rate,
            "false_repairs": self.false_repairs,
            "false_repair_rate": self.false_repair_rate,
            "flagged_fiat": self.flagged_fiat,
            "suspect_fiat_rate": self.suspect_fiat_rate,
            "leaked_false_repairs": self.leaked_false_repairs,
            "fiat_leakage": self.fiat_leakage,
            "no_progress": self.no_progress,
            "documents_using_tools": self.documents_using_tools,
            "tool_calls": self.tool_calls,
            "iteration_histogram": dict(sorted(self.iteration_histogram.items(), key=lambda kv: int(kv[0]))),
            "mean_iterations": self.mean_iterations,
            "total_input_tokens": self.total_input_tokens,
            "total_output_tokens": self.total_output_tokens,
            "estimated_cost_usd": str(self.estimated_cost_usd),
            "total_latency_ms": self.total_latency_ms,
        }


def compute_arm_metrics(arm: str, outcomes: list[DocumentOutcome]) -> ArmMetrics:
    metrics = ArmMetrics(arm=arm, documents=len(outcomes))

    for outcome in outcomes:
        result, comparison = outcome.result, outcome.comparison

        metrics.correct_fields += comparison.correct_fields
        metrics.total_fields += comparison.total_fields
        if outcome.correct:
            metrics.documents_fully_correct += 1

        if outcome.accepted:
            metrics.auto_accepted += 1
            if outcome.correct:
                metrics.accepted_and_correct += 1
        else:
            metrics.reviewed += 1

        # Catch rate is about *extraction* errors, i.e. wrongness against
        # ground truth — not about which checks happened to fire.
        if not outcome.correct:
            metrics.documents_with_errors += 1
            if not outcome.accepted:
                metrics.errored_and_reviewed += 1

        if outcome.had_first_pass_error:
            metrics.first_pass_failures += 1

        if outcome.repaired_to_passing:
            metrics.repaired += 1
            if outcome.correct:
                metrics.true_repairs += 1
            else:
                metrics.false_repairs += 1
                # Leakage counts false repairs the detector did NOT flag.
                if not outcome.flagged_fiat:
                    metrics.leaked_false_repairs += 1

        if outcome.flagged_fiat:
            metrics.flagged_fiat += 1
            if not outcome.correct:
                metrics.flagged_and_wrong += 1

        if result.repair_outcome == "no_progress":
            metrics.no_progress += 1

        calls = sum(len(a.tool_calls) for a in result.attempts)
        metrics.tool_calls += calls
        if calls:
            metrics.documents_using_tools += 1

        key = str(result.iterations_used)
        metrics.iteration_histogram[key] = metrics.iteration_histogram.get(key, 0) + 1

        metrics.total_input_tokens += result.total_input_tokens
        metrics.total_output_tokens += result.total_output_tokens
        metrics.estimated_cost_usd += result.estimated_cost_usd
        metrics.total_latency_ms += result.total_latency_ms

    return metrics


def delta(agentic: float | None, baseline: float | None) -> float | None:
    """Signed difference, or None if either side has no evidence."""
    if agentic is None or baseline is None:
        return None
    return round(agentic - baseline, 4)
