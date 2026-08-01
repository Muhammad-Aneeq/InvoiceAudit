"""FR-4.9 — the deterministic fiat-repair detector.

The failure this exists to catch, from spec §1.5:

    Told that line items sum to 1,050.00 while the subtotal reads 1,140.00,
    the cheapest possible "fix" is to overwrite the subtotal. The arithmetic
    then reconciles, validation passes, the invoice is AUTO-ACCEPTED — and it
    is wrong. A caught failure has been converted into a silent one, which is
    precisely the problem the project exists to solve.

FR-4.5's prompt instruction is the weakest guard against this: an instruction
the model may ignore. This module is the primary guard, because it needs no
ground truth and cannot be talked out of firing.

Deliberately NOT part of `validation.py`:
  * it compares TWO records, while every FR-3 check examines one;
  * spec §3.1 requires the validator stay single-record and pure.
Physical separation makes that structural rather than a convention someone
erodes later. Same purity constraints apply here (no I/O, no LLM, no state).
"""

from __future__ import annotations

from decimal import Decimal

from invoiceaudit.diffing import changed_fields, touches_line_items
from invoiceaudit.models import AGGREGATE_FIELDS, InvoiceRecord, Violation

#: `R` prefix, not `V`: this is a repair-time check over a pair of records.
#: Keeping the V-series exclusively single-record is what stops FR-3's purity
#: constraint from quietly widening.
FIAT_CHECK_ID = "R1_SUSPECT_FIAT"


def _fmt(value: Decimal) -> str:
    return f"{value:,.2f}"


def _derivations(
    after: InvoiceRecord, changed: set[str], lines_changed: bool
) -> list[tuple[str, Decimal]]:
    """Implied values for changed aggregates, from fields that did NOT change.

    An implication is only usable when everything it depends on held still —
    otherwise we would be checking a changed value against another changed
    value, which says nothing about whether the source was re-read.
    """
    derivations: list[tuple[str, Decimal]] = []

    if "subtotal" in changed and not lines_changed:
        derivations.append(
            ("subtotal", sum((item.amount for item in after.line_items), Decimal("0")))
        )

    if "total" in changed and "subtotal" not in changed and "tax_amount" not in changed:
        derivations.append(("total", after.subtotal + after.tax_amount))

    if "tax_amount" in changed and "total" not in changed and "subtotal" not in changed:
        derivations.append(("tax_amount", after.total - after.subtotal))

    return derivations


def detect_fiat_repair(
    before: InvoiceRecord,
    after: InvoiceRecord,
    tolerance: Decimal = Decimal("0.02"),
) -> Violation | None:
    """Flag a repair that reconciled by fiat rather than by re-reading.

    Fires when BOTH hold:

      (a) the set of changed fields consists ONLY of aggregate fields
          (`subtotal`, `tax_amount`, `total`) — no line item, date, vendor,
          currency or invoice number moved; and

      (b) each changed aggregate whose implied value is derivable from
          UNCHANGED fields equals that implied value within tolerance, and at
          least one such derivation was possible.

    Returns a WARNING-severity Violation, which under the default policy routes
    the document to human review.

    **This deliberately produces false positives.** An aggregate that was
    genuinely misread on the first pass and correctly fixed on retry is
    indistinguishable, at runtime, from a fiat repair — in both cases the only
    thing that moved is an aggregate landing exactly on its implied value.
    Telling them apart needs ground truth, which is not available in
    production. So it errs toward flagging: a wasted human review costs less
    than an auto-accepted wrong invoice. FR-9.4's suspect-fiat rate measures
    how often that trade is paid.
    """
    changed_list = changed_fields(before, after, tolerance)
    if not changed_list:
        return None

    changed = set(changed_list)
    lines_changed = touches_line_items(changed)

    # (a) only aggregates moved.
    if not changed <= AGGREGATE_FIELDS:
        return None

    # (b) every derivable implication matched, and at least one was derivable.
    derivations = _derivations(after, changed, lines_changed)
    if not derivations:
        return None

    matched: list[tuple[str, Decimal, Decimal, Decimal]] = []
    for field, implied in derivations:
        actual: Decimal = getattr(after, field)
        if abs(actual - implied) > tolerance:
            return None
        matched.append((field, getattr(before, field), actual, implied))

    return Violation(
        check_id=FIAT_CHECK_ID,
        severity="WARNING",
        message=_message(matched, sorted(changed)),
        fields_involved=sorted(changed),
    )


def _message(
    matched: list[tuple[str, Decimal, Decimal, Decimal]],
    changed: list[str],
) -> str:
    """Quantified like every other violation (FR-3.2).

    Names which field moved, from what to what, and which implied value it
    landed on — so a reviewer can check the specific claim rather than
    re-deriving the whole invoice.
    """
    sources = {
        "subtotal": "the sum of the unchanged line items",
        "total": "unchanged subtotal + tax",
        "tax_amount": "unchanged total - subtotal",
    }

    parts = [
        f"{field} moved {_fmt(old)} -> {_fmt(new)}, exactly matching "
        f"{sources[field]} ({_fmt(implied)})"
        for field, old, new, implied in matched
    ]

    changed_text = ", ".join(changed)
    return (
        f"Repair changed only aggregate fields ({changed_text}). "
        + "; ".join(parts)
        + ". This is the signature of reconciliation by fiat — adjusting a "
        "total to satisfy the arithmetic rather than re-reading the document. "
        "The value may nonetheless be a correct fix; a human should confirm "
        "which field the invoice actually shows."
    )
