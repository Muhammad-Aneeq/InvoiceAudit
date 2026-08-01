"""Record builders shared across the suite.

The canonical record is the Northwind services invoice used throughout the
spec discussion: four lines with no per-line quantities (so V2 skips), a
subtotal matching the line sum, and 8% tax. Arithmetic tests perturb copies
of it rather than hand-building records, so a change to the reference invoice
propagates everywhere at once.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from invoiceaudit.models import InvoiceRecord, LineItem

# Northwind Consulting NW-4471
#   90.00 + 120.00 + 500.00 + 430.00 = 1,140.00 subtotal
#   1,140.00 + 91.20 tax             = 1,231.20 total
CANONICAL_LINES: list[tuple[str, str]] = [
    ("Discovery workshop", "90.00"),
    ("Integration build", "120.00"),
    ("Service retainer", "500.00"),
    ("Data migration", "430.00"),
]

FULL_CONFIDENCE: dict[str, float] = {
    "vendor_name": 0.99,
    "invoice_number": 0.98,
    "invoice_date": 0.97,
    "due_date": 0.95,
    "currency": 0.99,
    "line_items": 0.94,
    "subtotal": 0.96,
    "tax_amount": 0.96,
    "total": 0.97,
}


def make_record(**overrides: Any) -> InvoiceRecord:
    """Build a fully valid InvoiceRecord, overriding any field by keyword."""
    data: dict[str, Any] = {
        "vendor_name": "Northwind Consulting",
        "invoice_number": "NW-4471",
        "invoice_date": date(2026, 3, 14),
        "due_date": date(2026, 4, 13),
        "currency": "USD",
        "line_items": [
            LineItem(description=desc, amount=Decimal(amt)) for desc, amt in CANONICAL_LINES
        ],
        "subtotal": Decimal("1140.00"),
        "tax_amount": Decimal("91.20"),
        "total": Decimal("1231.20"),
        "field_confidence": dict(FULL_CONFIDENCE),
    }
    data.update(overrides)
    return InvoiceRecord(**data)


def make_qty_record(**overrides: Any) -> InvoiceRecord:
    """A goods invoice carrying quantity and unit price, so V2 actually runs."""
    lines = [
        LineItem(
            description="Widget A",
            quantity=Decimal("2"),
            unit_price=Decimal("45.00"),
            amount=Decimal("90.00"),
        ),
        LineItem(
            description="Widget B",
            quantity=Decimal("10"),
            unit_price=Decimal("12.00"),
            amount=Decimal("120.00"),
        ),
        LineItem(
            description="Service fee",
            quantity=Decimal("1"),
            unit_price=Decimal("500.00"),
            amount=Decimal("500.00"),
        ),
        LineItem(
            description="Widget C",
            quantity=Decimal("2"),
            unit_price=Decimal("215.00"),
            amount=Decimal("430.00"),
        ),
    ]
    return make_record(line_items=lines, **overrides)


def lines_from(amounts: list[str]) -> list[LineItem]:
    """Quick line-item list from amount strings, for arithmetic-focused tests."""
    return [
        LineItem(description=f"Item {i + 1}", amount=Decimal(a)) for i, a in enumerate(amounts)
    ]
