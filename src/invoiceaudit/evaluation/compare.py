"""Field comparison against ground truth — spec FR-9.3.

Two tolerances exist in this project and they are NOT interchangeable:

  * `ValidationConfig.amount_tolerance` (±0.02) absorbs the *invoice's own*
    rounding when checking internal consistency.
  * `EvalConfig.comparison_tolerance` (±0.01) measures *extraction fidelity*
    against a label we generated ourselves and therefore know exactly.

Using the looser one here would let a real extraction error hide inside the
allowance made for a vendor's rounding.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from rapidfuzz import fuzz

from invoiceaudit.config import EvalConfig
from invoiceaudit.models import InvoiceRecord

#: The fields compared for document accuracy. `field_confidence` is excluded —
#: it is the model's self-report, not a property of the invoice.
COMPARED_FIELDS: tuple[str, ...] = (
    "vendor_name",
    "invoice_number",
    "invoice_date",
    "due_date",
    "currency",
    "line_items",
    "subtotal",
    "tax_amount",
    "total",
)

_WHITESPACE = re.compile(r"\s+")


def normalize_text(value: str) -> str:
    """Casefold and collapse whitespace (FR-9.3)."""
    return _WHITESPACE.sub(" ", value).strip().casefold()


def vendor_matches(extracted: str, expected: str, threshold: float) -> bool:
    """Fuzzy vendor comparison.

    Vendors legitimately render as "Northwind Consulting", "Northwind
    Consulting Ltd", "NORTHWIND CONSULTING" — an exact match would score those
    as extraction failures when the extraction was fine. `threshold` is the
    ratio floor (FR-9.3 suggests 0.9).
    """
    left, right = normalize_text(extracted), normalize_text(expected)
    if left == right:
        return True
    return (fuzz.ratio(left, right) / 100.0) >= threshold


def amounts_match(
    extracted: Decimal | None, expected: Decimal | None, tolerance: Decimal
) -> bool:
    """Tolerance-aware money comparison that treats absent as distinct."""
    if extracted is None and expected is None:
        return True
    if extracted is None or expected is None:
        return False
    return abs(extracted - expected) <= tolerance


@dataclass
class FieldComparison:
    name: str
    correct: bool
    extracted: str = ""
    expected: str = ""


@dataclass
class DocumentComparison:
    """Per-field verdicts for one document, plus the derived roll-ups."""

    stem: str
    fields: list[FieldComparison] = field(default_factory=list)
    extraction_failed: bool = False

    @property
    def correct_fields(self) -> int:
        return sum(1 for f in self.fields if f.correct)

    @property
    def total_fields(self) -> int:
        return len(self.fields)

    @property
    def fully_correct(self) -> bool:
        """Document accuracy: EVERY field right.

        A document that never produced a record is not correct — otherwise a
        total extraction failure would score as a pass by vacuous truth.
        """
        if self.extraction_failed or not self.fields:
            return False
        return all(f.correct for f in self.fields)

    @property
    def wrong_fields(self) -> list[FieldComparison]:
        return [f for f in self.fields if not f.correct]


def _describe_lines(record: InvoiceRecord) -> str:
    return " | ".join(f"{li.description}={li.amount}" for li in record.line_items)


def _compare_line_items(
    extracted: InvoiceRecord, expected: InvoiceRecord, tolerance: Decimal
) -> bool:
    """Line items match when count, order, descriptions and amounts all match.

    Order matters: FR-2.3 requires one entry per printed line, so a reordered
    list means the model restructured the invoice rather than transcribing it.
    """
    if len(extracted.line_items) != len(expected.line_items):
        return False
    for got, want in zip(extracted.line_items, expected.line_items, strict=True):
        if normalize_text(got.description) != normalize_text(want.description):
            return False
        if not amounts_match(got.amount, want.amount, tolerance):
            return False
        if not amounts_match(got.quantity, want.quantity, tolerance):
            return False
        if not amounts_match(got.unit_price, want.unit_price, tolerance):
            return False
    return True


def compare_records(
    stem: str,
    extracted: InvoiceRecord | None,
    expected: InvoiceRecord,
    cfg: EvalConfig | None = None,
) -> DocumentComparison:
    """Compare one extraction against its label, field by field."""
    config = cfg or EvalConfig()
    comparison = DocumentComparison(stem=stem)

    if extracted is None:
        # Every field counts as wrong, so field accuracy is not quietly
        # inflated by simply dropping failed documents from the denominator.
        comparison.extraction_failed = True
        comparison.fields = [
            FieldComparison(name=name, correct=False, extracted="(no record)", expected="")
            for name in COMPARED_FIELDS
        ]
        return comparison

    tolerance = config.comparison_tolerance

    checks: list[FieldComparison] = [
        FieldComparison(
            "vendor_name",
            vendor_matches(extracted.vendor_name, expected.vendor_name, config.vendor_fuzzy_threshold),
            extracted.vendor_name,
            expected.vendor_name,
        ),
        FieldComparison(
            "invoice_number",
            normalize_text(extracted.invoice_number) == normalize_text(expected.invoice_number),
            extracted.invoice_number,
            expected.invoice_number,
        ),
        FieldComparison(
            "invoice_date",
            extracted.invoice_date == expected.invoice_date,
            extracted.invoice_date.isoformat(),
            expected.invoice_date.isoformat(),
        ),
        FieldComparison(
            "due_date",
            extracted.due_date == expected.due_date,
            extracted.due_date.isoformat() if extracted.due_date else "(none)",
            expected.due_date.isoformat() if expected.due_date else "(none)",
        ),
        FieldComparison(
            "currency",
            extracted.currency.upper() == expected.currency.upper(),
            extracted.currency,
            expected.currency,
        ),
        FieldComparison(
            "line_items",
            _compare_line_items(extracted, expected, tolerance),
            _describe_lines(extracted),
            _describe_lines(expected),
        ),
        FieldComparison(
            "subtotal",
            amounts_match(extracted.subtotal, expected.subtotal, tolerance),
            str(extracted.subtotal),
            str(expected.subtotal),
        ),
        FieldComparison(
            "tax_amount",
            amounts_match(extracted.tax_amount, expected.tax_amount, tolerance),
            str(extracted.tax_amount),
            str(expected.tax_amount),
        ),
        FieldComparison(
            "total",
            amounts_match(extracted.total, expected.total, tolerance),
            str(extracted.total),
            str(expected.total),
        ),
    ]

    comparison.fields = checks
    return comparison
