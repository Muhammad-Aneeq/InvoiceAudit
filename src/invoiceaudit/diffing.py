"""Field-level diffing between two InvoiceRecords.

Feeds two consumers with different needs, both of which depend on the *exact*
set of changed paths:

  * FR-4.9's fiat detector, whose condition (a) is
    `set(changed) <= AGGREGATE_FIELDS`. A single spurious path in that set
    silently disables the guard.
  * FR-4.3's no-progress detection, which halts the loop when nothing in
    dispute moved.

Two deliberate decisions:

  * Money is compared **within tolerance**, so a 0.001 rounding wobble is not
    reported as a change. Otherwise a repair that touched nothing meaningful
    would look like progress and consume the whole iteration budget.
  * `field_confidence` is **excluded entirely**. Confidence shifting is not a
    value change, and including it would defeat FR-4.9 condition (a) on every
    repair — the model almost always reports slightly different confidence.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from invoiceaudit.models import InvoiceRecord, LineItem

#: Compared with `==` rather than a tolerance.
_SCALAR_FIELDS: tuple[str, ...] = (
    "vendor_name",
    "invoice_number",
    "invoice_date",
    "due_date",
    "currency",
)

#: Compared within tolerance.
_MONEY_FIELDS: tuple[str, ...] = ("subtotal", "tax_amount", "total")

#: Per-line money fields, any of which may be None (FR-3.1).
_LINE_MONEY_FIELDS: tuple[str, ...] = ("quantity", "unit_price", "amount")

#: Emitted when the number of line items differs, since per-index comparison
#: is meaningless once the lists are different lengths.
LINE_COUNT_PATH = "line_items.count"


def _money_differs(
    before: Decimal | None, after: Decimal | None, tolerance: Decimal
) -> bool:
    """Tolerance-aware comparison that also handles absent-vs-present.

    None -> value (or the reverse) is always a change: FR-3.1 makes absent
    genuinely different from any number, including zero.
    """
    if before is None and after is None:
        return False
    if before is None or after is None:
        return True
    return abs(after - before) > tolerance


def _scalar_differs(before: object, after: object) -> bool:
    if isinstance(before, date) and isinstance(after, date):
        return before != after
    return before != after


def changed_fields(
    before: InvoiceRecord,
    after: InvoiceRecord,
    tolerance: Decimal = Decimal("0.02"),
) -> list[str]:
    """Stable, sorted field paths that differ between two records.

    Paths look like: "subtotal", "invoice_date", "line_items[3].amount",
    "line_items.count".
    """
    changed: list[str] = []

    for name in _SCALAR_FIELDS:
        if _scalar_differs(getattr(before, name), getattr(after, name)):
            changed.append(name)

    for name in _MONEY_FIELDS:
        if _money_differs(getattr(before, name), getattr(after, name), tolerance):
            changed.append(name)

    if len(before.line_items) != len(after.line_items):
        changed.append(LINE_COUNT_PATH)
    else:
        for index, (old, new) in enumerate(zip(before.line_items, after.line_items, strict=True)):
            changed.extend(_line_changes(index, old, new, tolerance))

    return sorted(changed)


def _line_changes(
    index: int, before: LineItem, after: LineItem, tolerance: Decimal
) -> list[str]:
    changed: list[str] = []
    if before.description != after.description:
        changed.append(f"line_items[{index}].description")
    for name in _LINE_MONEY_FIELDS:
        if _money_differs(getattr(before, name), getattr(after, name), tolerance):
            changed.append(f"line_items[{index}].{name}")
    return changed


def touches_line_items(changed: list[str] | set[str]) -> bool:
    """Whether any changed path refers to line-item data.

    FR-4.9 condition (a) needs this: a repair that altered a line item is an
    honest re-read, not reconciliation by fiat.
    """
    return any(path.startswith("line_items") for path in changed)
