"""The OUTER repair loop — spec FR-4.

One iteration = one violation-driven retry. Crop requests are NOT iterations;
they happen inside a single `extract()` call (the inner loop, plan §2). This
module never sees a tool call.

Three bounds, all enforced (NFR-9), because any one alone is insufficient:

  1. `max_iterations` — the for-loop ceiling.
  2. `token_budget_per_document` — checked BEFORE issuing each call. Checked
     after, the ceiling would be advisory: we would already have spent the
     tokens we were trying not to spend.
  3. no-progress detection — halts when nothing *in dispute* moved. Without
     this, a model that edits an unrelated field every round consumes the full
     budget while the actual contradiction sits untouched.

`max_iterations = 0` skips the loop body entirely, giving exact single-pass
behaviour through this same code path (FR-4.7). There is no second
implementation, which is what makes the A/B comparison honest.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

from invoiceaudit.config import Config
from invoiceaudit.diffing import changed_fields
from invoiceaudit.extract.base import ExtractionError, VisionExtractor
from invoiceaudit.fiat import detect_fiat_repair
from invoiceaudit.ingestion import PageImage
from invoiceaudit.models import (
    InvoiceRecord,
    RepairAttempt,
    RepairOutcome,
    Violation,
)
from invoiceaudit.validation import validate


@dataclass
class AgentOutcome:
    """Everything the pipeline needs to route and persist one document."""

    attempts: list[RepairAttempt] = field(default_factory=list)
    final_violations: list[Violation] = field(default_factory=list)
    repair_outcome: RepairOutcome = "not_needed"
    model_used: str = ""
    skips: dict[str, int] = field(default_factory=dict)
    failure_reason: str | None = None

    @property
    def record(self) -> InvoiceRecord | None:
        for attempt in reversed(self.attempts):
            if attempt.record is not None:
                return attempt.record
        return None

    @property
    def iterations_used(self) -> int:
        return max(0, len(self.attempts) - 1)

    @property
    def total_input_tokens(self) -> int:
        return sum(a.input_tokens for a in self.attempts)

    @property
    def total_output_tokens(self) -> int:
        return sum(a.output_tokens for a in self.attempts)

    @property
    def total_latency_ms(self) -> int:
        return sum(a.latency_ms for a in self.attempts)


def _errors(violations: Sequence[Violation]) -> list[Violation]:
    return [v for v in violations if v.severity == "ERROR"]


def _disputed(errors: Sequence[Violation]) -> set[str]:
    """Fields the current ERROR violations implicate.

    Drives no-progress detection: an iteration that changed something, but not
    any of these, has not addressed the contradiction (plan D-4).
    """
    return {field_name for violation in errors for field_name in violation.fields_involved}


def _matches_disputed(changed: Sequence[str], disputed: set[str]) -> bool:
    """Whether any changed path touches a disputed field.

    Compares by prefix because violation `fields_involved` uses coarse names
    (`line_items`) while the diff produces precise paths
    (`line_items[3].amount`). Without prefix matching, a genuine line-item fix
    would be misread as "no progress" and the loop would stop one step early.
    """
    for path in changed:
        for name in disputed:
            if path == name or path.startswith(f"{name}[") or path.startswith(f"{name}."):
                return True
            # And the reverse: a coarse disputed name inside a precise path.
            if name.startswith(path):
                return True
    return False


def run_agent(
    pages: Sequence[PageImage],
    extractor: VisionExtractor,
    seen: frozenset[tuple[str, str]] = frozenset(),
    cfg: Config | None = None,
    today: date | None = None,
) -> AgentOutcome:
    """Extract, validate, and repair within budget. Never raises."""
    config = cfg or Config()
    outcome = AgentOutcome()

    # ---- attempt 0: the initial extraction -------------------------------
    try:
        extraction = extractor.extract(pages)
    except ExtractionError as exc:
        outcome.repair_outcome = "extraction_failed"
        outcome.failure_reason = f"extraction failed: {exc}"
        return outcome

    validation = validate(extraction.record, seen, config.validation, today=today)
    outcome.skips = dict(validation.skips)
    outcome.model_used = extraction.model_used

    outcome.attempts.append(
        RepairAttempt(
            iteration=0,
            record=extraction.record,
            violations=list(validation.violations),
            tool_calls=list(extraction.tool_calls),
            input_tokens=extraction.input_tokens,
            output_tokens=extraction.output_tokens,
            latency_ms=extraction.latency_ms,
            reasoning=extraction.reasoning,
        )
    )

    # Violations that must survive to the final record regardless of what later
    # iterations touch. FR-4.9's flag is the reason this exists: each iteration
    # revalidates from scratch, so without a separate accumulator a flag raised
    # at iteration 1 would silently vanish at iteration 2 (plan D-5).
    sticky: list[Violation] = []
    tokens_spent = extraction.input_tokens + extraction.output_tokens

    # ---- repair iterations -----------------------------------------------
    for iteration in range(1, config.agent.max_iterations + 1):
        errors = _errors(outcome.attempts[-1].violations)
        if not errors:
            break

        # Bound 2: checked BEFORE the call, never after.
        if tokens_spent >= config.agent.token_budget_per_document:
            outcome.repair_outcome = "unrepaired"
            outcome.final_violations = _finalize(outcome, sticky)
            return outcome

        disputed = _disputed(errors)
        previous = outcome.attempts[-1].record
        assert previous is not None  # an attempt with violations always has a record

        try:
            extraction = extractor.extract(pages, violations=errors, previous=previous)
        except ExtractionError:
            # FR-2.6: route on the best record obtained so far rather than
            # discarding a usable earlier attempt.
            outcome.repair_outcome = "unrepaired"
            outcome.final_violations = _finalize(outcome, sticky)
            return outcome

        validation = validate(extraction.record, seen, config.validation, today=today)
        outcome.skips = dict(validation.skips)
        tokens_spent += extraction.input_tokens + extraction.output_tokens

        fiat = detect_fiat_repair(previous, extraction.record, config.validation.amount_tolerance)
        if fiat is not None:
            sticky.append(fiat)

        changed = changed_fields(previous, extraction.record, config.validation.amount_tolerance)
        outcome.attempts.append(
            RepairAttempt(
                iteration=iteration,
                record=extraction.record,
                # What validation said about THIS attempt, plus this attempt's
                # own fiat flag. Earlier iterations' sticky flags are merged in
                # by `_finalize`, not smeared across every later attempt — an
                # attempt's violation list should describe that attempt.
                violations=list(validation.violations) + ([fiat] if fiat is not None else []),
                tool_calls=list(extraction.tool_calls),
                fields_changed=changed,
                suspect_fiat=fiat is not None,
                input_tokens=extraction.input_tokens,
                output_tokens=extraction.output_tokens,
                latency_ms=extraction.latency_ms,
                reasoning=extraction.reasoning,
            )
        )

        # Bound 3: nothing in dispute moved, so another round asks the same
        # question and gets the same answer.
        if not _matches_disputed(changed, disputed):
            outcome.repair_outcome = "no_progress"
            outcome.final_violations = _finalize(outcome, sticky)
            return outcome

    # ---- classify the exit ------------------------------------------------
    final_errors = _errors(outcome.attempts[-1].violations)
    if final_errors:
        outcome.repair_outcome = "unrepaired"
    elif outcome.iterations_used == 0:
        outcome.repair_outcome = "not_needed"
    else:
        outcome.repair_outcome = "repaired"

    outcome.final_violations = _finalize(outcome, sticky)
    return outcome


def _finalize(outcome: AgentOutcome, sticky: Sequence[Violation]) -> list[Violation]:
    """Violations on the final record, plus anything sticky."""
    if not outcome.attempts:
        return list(sticky)

    final = list(outcome.attempts[-1].violations)
    seen_ids = {(v.check_id, v.message) for v in final}
    for violation in sticky:
        if (violation.check_id, violation.message) not in seen_ids:
            final.append(violation)
    return final
