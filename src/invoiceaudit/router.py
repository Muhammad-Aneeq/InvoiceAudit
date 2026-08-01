"""Module 6 — routing. Spec FR-6.

Applies FR-6.1's ordered decision logic. Short-circuits on the first match for
the *decision*, but keeps accumulating reasons: a REVIEW listing one of three
problems makes the human reviewer's job harder for no benefit.

FR-6.5 is the subtle part. A repair iteration reports its own confidence, and
a model that "fixes" nothing but claims 0.99 on a field it previously rated
0.40 would launder that field past the threshold. So the effective confidence
for a field is the **minimum** observed across every attempt that held the
field at its final value.
"""

from __future__ import annotations

from collections.abc import Sequence

from invoiceaudit.config import RouterConfig
from invoiceaudit.models import (
    CONFIDENCE_FIELDS,
    Decision,
    InvoiceRecord,
    RepairAttempt,
    Violation,
)

SUSPECT_FIAT_CHECK_ID = "R1_SUSPECT_FIAT"


def effective_confidence(
    record: InvoiceRecord,
    attempts: Sequence[RepairAttempt],
) -> dict[str, float]:
    """FR-6.5: the lowest confidence observed while a field held its final value.

    Rationale: if the model rated `subtotal` at 0.40 on the first pass, then
    "repaired" without changing `subtotal` and rated it 0.99, the value is
    exactly as uncertain as it always was. Only a field whose value actually
    changed earns a fresh confidence score.
    """
    baseline = dict(record.field_confidence)
    if not attempts:
        return baseline

    lowest: dict[str, float] = {}
    for field in CONFIDENCE_FIELDS:
        final_value = _field_value(record, field)
        observed: list[float] = []

        for attempt in attempts:
            if attempt.record is None:
                continue
            if _field_value(attempt.record, field) != final_value:
                # A different value was on the table; its confidence describes
                # a value we are no longer reporting.
                continue
            if field in attempt.record.field_confidence:
                observed.append(attempt.record.field_confidence[field])

        if field in baseline:
            observed.append(baseline[field])
        if observed:
            lowest[field] = min(observed)

    return lowest or baseline


def _field_value(record: InvoiceRecord, field: str) -> object:
    """Comparable representation of a confidence-bearing field.

    `line_items` has no single scalar value, so it is represented by the tuple
    of its amounts — enough to tell whether the lines changed.
    """
    if field == "line_items":
        return tuple(item.amount for item in record.line_items)
    return getattr(record, field, None)


def route(
    record: InvoiceRecord | None,
    violations: Sequence[Violation],
    attempts: Sequence[RepairAttempt] = (),
    cfg: RouterConfig | None = None,
) -> tuple[Decision, list[str]]:
    """Return the decision and every applicable human-readable reason.

    Order is exactly FR-6.1:
      1. no parseable record        -> REVIEW
      2. any ERROR violation        -> REVIEW
      3. confidence below tau       -> REVIEW (reason names the field)
      4. total above materiality M  -> REVIEW
      5. WARNING violations only    -> REVIEW under the default policy
      6. otherwise                  -> AUTO_ACCEPT
    """
    config = cfg or RouterConfig()
    reasons: list[str] = []

    # 1. Extraction never produced a record.
    if record is None:
        return "REVIEW", ["extraction produced no usable record"]

    errors = [v for v in violations if v.severity == "ERROR"]
    warnings = [v for v in violations if v.severity == "WARNING"]

    # 2. Arithmetic contradictions.
    for violation in errors:
        reasons.append(f"[{violation.check_id}] {violation.message}")

    # 3. Low confidence — the reason must name the field (FR-6.1.3).
    confidence = effective_confidence(record, attempts)
    for field in CONFIDENCE_FIELDS:
        score = confidence.get(field)
        if score is not None and score < config.confidence_threshold:
            reasons.append(
                f"low confidence on {field}: {score:.2f} "
                f"(below threshold {config.confidence_threshold:.2f})"
            )

    # 4. Materiality policy.
    if record.total > config.materiality_threshold:
        reasons.append(
            f"high-value invoice — policy review "
            f"(total {record.total:,.2f} exceeds "
            f"{config.materiality_threshold:,.2f})"
        )

    # 5. Warnings, including FR-4.9's suspect_fiat flag.
    fiat_flags = [v for v in warnings if v.check_id == SUSPECT_FIAT_CHECK_ID]
    other_warnings = [v for v in warnings if v.check_id != SUSPECT_FIAT_CHECK_ID]

    for violation in fiat_flags:
        # FR-6.4: name it explicitly. A reviewer on a fiat flag is checking
        # whether the agent invented a number, which is a different task from
        # checking a transcription.
        fields = ", ".join(violation.fields_involved) or "aggregate fields"
        reasons.append(
            f"SUSPECT FIAT REPAIR ({fields}) — the repair may have adjusted "
            f"a value to force reconciliation rather than re-reading it. "
            f"{violation.message}"
        )
    for violation in other_warnings:
        reasons.append(f"[{violation.check_id}] {violation.message}")

    # FR-6.4: note that the record was modified after initial extraction.
    repair_note = _repair_note(attempts, errors, fiat_flags)
    if repair_note:
        reasons.insert(0, repair_note)

    decision: Decision
    if errors:
        decision = "REVIEW"
    elif any(reason.startswith("low confidence on ") for reason in reasons):
        decision = "REVIEW"
    elif record.total > config.materiality_threshold:
        decision = "REVIEW"
    elif warnings and config.warnings_route_to_review:
        decision = "REVIEW"
    else:
        decision = "AUTO_ACCEPT"

    if decision == "REVIEW" and not reasons:  # pragma: no cover
        # Unreachable by construction: every branch above that sets REVIEW also
        # appends a reason. Kept because FR-6.3 is absolute — a silent REVIEW
        # is a defect, and this guarantees the invariant survives a future
        # edit that adds a REVIEW path and forgets the reason.
        reasons.append("routed to review by policy")

    return decision, reasons


def _repair_note(
    attempts: Sequence[RepairAttempt],
    errors: Sequence[Violation],
    fiat_flags: Sequence[Violation],
) -> str | None:
    iterations = max(0, len(attempts) - 1)
    if iterations == 0:
        return None

    plural = "s" if iterations != 1 else ""
    # "was repaired ... errors remain" reads as a contradiction, so the verb
    # follows the actual outcome rather than the fact that iterations happened.
    if fiat_flags:
        return (
            f"record was modified over {iterations} repair iteration{plural}; "
            f"flagged as a suspected fiat repair"
        )
    if errors:
        return (
            f"repair attempted over {iterations} iteration{plural}; errors remain"
        )
    return f"record was repaired over {iterations} iteration{plural}; arithmetic now reconciles"
