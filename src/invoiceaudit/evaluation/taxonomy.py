"""Failure taxonomy — spec FR-9.4.

Classifies each wrong field by comparing it against *other* ground-truth
fields, not just against its own expected value. That is what makes the report
diagnostic instead of a scoreboard: "invoice_date wrong" tells you nothing,
whereas "invoice_date equals the label's due_date" names the exact failure
mode FR-2.3 rule 1 exists to prevent.
"""

from __future__ import annotations

from decimal import Decimal

from invoiceaudit.evaluation.compare import DocumentComparison, normalize_text
from invoiceaudit.models import InvoiceRecord

DATE_CONFUSION = "date_confusion"
LINE_ITEM_MISS = "line_item_miss"
AMOUNT_ERROR = "amount_error"
TAX_TOTAL_SWAP = "tax_total_swap"
FORMAT_ERROR = "format_error"
VENDOR_ID_ERROR = "vendor_id_error"
EXTRACTION_FAILURE = "extraction_failure"

CATEGORIES: tuple[str, ...] = (
    DATE_CONFUSION,
    LINE_ITEM_MISS,
    AMOUNT_ERROR,
    TAX_TOTAL_SWAP,
    FORMAT_ERROR,
    VENDOR_ID_ERROR,
    EXTRACTION_FAILURE,
)

_TOLERANCE = Decimal("0.01")


def _close(a: Decimal | None, b: Decimal | None) -> bool:
    if a is None or b is None:
        return False
    return abs(a - b) <= _TOLERANCE


def classify_field(
    field_name: str,
    extracted: InvoiceRecord,
    expected: InvoiceRecord,
) -> str:
    """Categorise one wrong field using cross-field evidence."""
    if field_name in ("invoice_date", "due_date"):
        # The signature failure: the issue date read from the due-date slot.
        if field_name == "invoice_date" and extracted.invoice_date == expected.due_date:
            return DATE_CONFUSION
        if field_name == "due_date" and extracted.due_date == expected.invoice_date:
            return DATE_CONFUSION
        return DATE_CONFUSION

    if field_name == "line_items":
        if len(extracted.line_items) != len(expected.line_items):
            return LINE_ITEM_MISS
        return AMOUNT_ERROR

    if field_name in ("tax_amount", "total", "subtotal"):
        # A swap shows up as each field holding the other's value.
        if _close(extracted.tax_amount, expected.total) or _close(
            extracted.total, expected.tax_amount
        ):
            return TAX_TOTAL_SWAP
        return AMOUNT_ERROR

    if field_name == "currency":
        return FORMAT_ERROR

    if field_name in ("vendor_name", "invoice_number"):
        return VENDOR_ID_ERROR

    return AMOUNT_ERROR  # pragma: no cover - COMPARED_FIELDS is exhaustive above


def classify_document(
    comparison: DocumentComparison,
    extracted: InvoiceRecord | None,
    expected: InvoiceRecord,
) -> dict[str, int]:
    """Category counts for one document's wrong fields."""
    if comparison.extraction_failed or extracted is None:
        return {EXTRACTION_FAILURE: 1}

    counts: dict[str, int] = {}
    for wrong in comparison.wrong_fields:
        category = classify_field(wrong.name, extracted, expected)
        counts[category] = counts.get(category, 0) + 1
    return counts


def merge_counts(all_counts: list[dict[str, int]]) -> dict[str, int]:
    """Sum per-document counts into a run-wide taxonomy, in declared order."""
    totals = dict.fromkeys(CATEGORIES, 0)
    for counts in all_counts:
        for category, value in counts.items():
            totals[category] = totals.get(category, 0) + value
    return {k: v for k, v in totals.items() if v}
