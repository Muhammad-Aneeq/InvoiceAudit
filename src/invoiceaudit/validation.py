"""Module 3 — the validator. Spec FR-3.

This is the oracle. It serves two roles at once:

  * the routing gate (does this invoice reconcile?), and
  * the agent's feedback signal (what exactly fails, and by how much?).

Because of the second role, **message quality is functional, not cosmetic**.
The strings produced here are what the repair step feeds back to the model, so
a vague message directly degrades repair quality. Every violation names the
actual numbers and, where detectable, the likely cause.

Purity (FR-3.3) is structural, not a convention:
  * V7's duplicate state arrives as an argument, never instance state.
  * `today` is a parameter, because `date.today()` would make the same input
    produce different output across a midnight boundary.
No I/O, no LLM, no network. Same input, same output, always.

The FR-4.9 fiat detector deliberately lives elsewhere (`fiat.py`): it compares
*two* records, while every check here examines one. Keeping them apart is what
stops FR-3's single-record purity from eroding.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from invoiceaudit.config import ValidationConfig
from invoiceaudit.models import InvoiceRecord, Violation

#: Words that make a negative line amount legitimate (V6).
CREDIT_KEYWORDS: frozenset[str] = frozenset(
    {
        "credit",
        "discount",
        "refund",
        "rebate",
        "adjustment",
        "allowance",
        "return",
        "waiver",
        "reversal",
        "write-off",
        "writeoff",
        "goodwill",
    }
)


@dataclass
class ValidationOutcome:
    """Violations plus a record of which checks did not run.

    FR-3.1 allows checks to skip when data is legitimately absent, but a run
    where half the checks quietly no-oped is otherwise indistinguishable from
    a clean one. Skips are counted so `run_summary.json` can report them.
    """

    violations: list[Violation] = field(default_factory=list)
    skips: dict[str, int] = field(default_factory=dict)

    @property
    def errors(self) -> list[Violation]:
        return [v for v in self.violations if v.severity == "ERROR"]

    @property
    def warnings(self) -> list[Violation]:
        return [v for v in self.violations if v.severity == "WARNING"]

    @property
    def has_errors(self) -> bool:
        return any(v.severity == "ERROR" for v in self.violations)

    def _skip(self, check_id: str, count: int = 1) -> None:
        self.skips[check_id] = self.skips.get(check_id, 0) + count


# ---------------------------------------------------------------------------
# Formatting helpers — these produce the agent's feedback signal
# ---------------------------------------------------------------------------


def fmt(value: Decimal) -> str:
    """Thousands-separated, two-decimal rendering, as FR-3.2's example shows."""
    return f"{value:,.2f}"


def _digits(value: Decimal) -> str:
    return "".join(ch for ch in f"{abs(value):f}" if ch.isdigit()).lstrip("0")


def looks_like_transposition(a: Decimal, b: Decimal) -> bool:
    """True when two amounts share the same digits in a different order.

    1,140.00 vs 1,410.00 is the canonical case. Saying so in the message gives
    the repair step somewhere concrete to look, which is the whole reason the
    validator bothers to diagnose rather than just report a delta.
    """
    if a == b:
        return False
    left, right = _digits(a), _digits(b)
    return len(left) > 1 and sorted(left) == sorted(right)


def _cause_hint(a: Decimal, b: Decimal) -> str:
    if looks_like_transposition(a, b):
        return " — possible digit transposition."
    return "."


def _is_credit(description: str) -> bool:
    lowered = description.casefold()
    return any(keyword in lowered for keyword in CREDIT_KEYWORDS)


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def check_v1_line_sum(
    record: InvoiceRecord, cfg: ValidationConfig, outcome: ValidationOutcome
) -> None:
    """V1 (ERROR): sum of line amounts == subtotal."""
    line_sum = sum((item.amount for item in record.line_items), Decimal("0"))
    difference = line_sum - record.subtotal
    if abs(difference) <= cfg.amount_tolerance:
        return

    outcome.violations.append(
        Violation(
            check_id="V1_LINE_SUM",
            severity="ERROR",
            message=(
                f"Line items sum to {fmt(line_sum)} but subtotal reads "
                f"{fmt(record.subtotal)} (difference {fmt(abs(difference))})"
                f"{_cause_hint(line_sum, record.subtotal)}"
            ),
            fields_involved=["line_items", "subtotal"],
        )
    )


def check_v2_line_math(
    record: InvoiceRecord, cfg: ValidationConfig, outcome: ValidationOutcome
) -> None:
    """V2 (ERROR): quantity x unit_price == amount, per line.

    Skips lines where either factor is absent (FR-3.1) — services invoices
    routinely print a description and an amount only, and treating a missing
    quantity as zero would flag every such line.
    """
    for index, item in enumerate(record.line_items):
        if item.quantity is None or item.unit_price is None:
            outcome._skip("V2_LINE_MATH")
            continue

        expected = item.quantity * item.unit_price
        difference = expected - item.amount
        if abs(difference) <= cfg.amount_tolerance:
            continue

        outcome.violations.append(
            Violation(
                check_id="V2_LINE_MATH",
                severity="ERROR",
                message=(
                    f'Line {index + 1} ("{item.description}"): '
                    f"{item.quantity} x {fmt(item.unit_price)} = {fmt(expected)}, "
                    f"but the line amount reads {fmt(item.amount)} "
                    f"(difference {fmt(abs(difference))})"
                    f"{_cause_hint(expected, item.amount)}"
                ),
                fields_involved=[
                    f"line_items[{index}].quantity",
                    f"line_items[{index}].unit_price",
                    f"line_items[{index}].amount",
                ],
            )
        )


def check_v3_total(
    record: InvoiceRecord, cfg: ValidationConfig, outcome: ValidationOutcome
) -> None:
    """V3 (ERROR): subtotal + tax_amount == total."""
    expected = record.subtotal + record.tax_amount
    difference = expected - record.total
    if abs(difference) <= cfg.amount_tolerance:
        return

    outcome.violations.append(
        Violation(
            check_id="V3_TOTAL",
            severity="ERROR",
            message=(
                f"Subtotal {fmt(record.subtotal)} plus tax {fmt(record.tax_amount)} "
                f"= {fmt(expected)}, but total reads {fmt(record.total)} "
                f"(difference {fmt(abs(difference))})"
                f"{_cause_hint(expected, record.total)}"
            ),
            fields_involved=["subtotal", "tax_amount", "total"],
        )
    )


def check_v4_tax_plausibility(
    record: InvoiceRecord, cfg: ValidationConfig, outcome: ValidationOutcome
) -> None:
    """V4 (WARNING): tax between 0% and tax_rate_max of subtotal.

    An out-of-range ratio is the signature of a tax/total swap. Skipped when
    the subtotal is zero — which is also the divide-by-zero guard.
    """
    if record.subtotal == 0:
        outcome._skip("V4_TAX_PLAUSIBILITY")
        return

    ceiling = record.subtotal * cfg.tax_rate_max
    if Decimal("0") <= record.tax_amount <= ceiling:
        return

    ratio = record.tax_amount / record.subtotal * Decimal("100")
    if record.tax_amount < 0:
        detail = "a negative tax amount is not plausible"
    else:
        detail = (
            f"that is {ratio:.1f}% of the subtotal, above the "
            f"{cfg.tax_rate_max * 100:.0f}% ceiling — this is the signature of "
            f"a tax/total swap"
        )

    outcome.violations.append(
        Violation(
            check_id="V4_TAX_PLAUSIBILITY",
            severity="WARNING",
            message=(
                f"Tax {fmt(record.tax_amount)} against subtotal "
                f"{fmt(record.subtotal)}: {detail}."
            ),
            fields_involved=["tax_amount", "subtotal"],
        )
    )


def check_v5_dates(
    record: InvoiceRecord,
    cfg: ValidationConfig,
    outcome: ValidationOutcome,
    today: date,
) -> None:
    """V5 (ERROR): issue date <= due date, and issue date in a sane window."""
    if record.due_date is None:
        outcome._skip("V5_DATES")
    elif record.invoice_date > record.due_date:
        days = (record.invoice_date - record.due_date).days
        outcome.violations.append(
            Violation(
                check_id="V5_DATES",
                severity="ERROR",
                message=(
                    f"Invoice date {record.invoice_date.isoformat()} is "
                    f"{days} day(s) AFTER the due date "
                    f"{record.due_date.isoformat()} — these two dates may have "
                    f"been swapped, or the issue date was read from the wrong "
                    f"field."
                ),
                fields_involved=["invoice_date", "due_date"],
            )
        )

    latest = today + timedelta(days=cfg.date_future_days)
    if record.invoice_date < cfg.date_min:
        outcome.violations.append(
            Violation(
                check_id="V5_DATES",
                severity="ERROR",
                message=(
                    f"Invoice date {record.invoice_date.isoformat()} is before "
                    f"{cfg.date_min.isoformat()}, which is implausible for a "
                    f"live invoice — the year was probably misread."
                ),
                fields_involved=["invoice_date"],
            )
        )
    elif record.invoice_date > latest:
        outcome.violations.append(
            Violation(
                check_id="V5_DATES",
                severity="ERROR",
                message=(
                    f"Invoice date {record.invoice_date.isoformat()} is more "
                    f"than {cfg.date_future_days} days in the future "
                    f"(today is {today.isoformat()}) — the year or month was "
                    f"probably misread."
                ),
                fields_involved=["invoice_date"],
            )
        )


def check_v6_format(
    record: InvoiceRecord, cfg: ValidationConfig, outcome: ValidationOutcome
) -> None:
    """V6 (ERROR): valid ISO 4217 currency; no unexplained negative amounts."""
    if not record.currency_is_valid:
        outcome.violations.append(
            Violation(
                check_id="V6_FORMAT",
                severity="ERROR",
                message=(
                    f"Currency {record.currency!r} is not a valid ISO 4217 code. "
                    f"Expected a three-letter code such as USD, EUR or GBP."
                ),
                fields_involved=["currency"],
            )
        )

    for index, item in enumerate(record.line_items):
        if item.amount >= 0:
            continue
        if _is_credit(item.description):
            # Legitimately negative — a credit, discount or refund line.
            continue
        outcome.violations.append(
            Violation(
                check_id="V6_FORMAT",
                severity="ERROR",
                message=(
                    f'Line {index + 1} ("{item.description}") has a negative '
                    f"amount {fmt(item.amount)}, but its description does not "
                    f"indicate a credit, discount or refund. Either the sign is "
                    f"wrong or the description was misread."
                ),
                fields_involved=[f"line_items[{index}].amount"],
            )
        )

    for name in ("subtotal", "tax_amount", "total"):
        value: Decimal = getattr(record, name)
        if value < 0:
            outcome.violations.append(
                Violation(
                    check_id="V6_FORMAT",
                    severity="ERROR",
                    message=(
                        f"{name.replace('_', ' ').capitalize()} is negative "
                        f"({fmt(value)}). Invoice aggregates must be zero or "
                        f"positive."
                    ),
                    fields_involved=[name],
                )
            )


def check_v7_duplicate(
    record: InvoiceRecord,
    seen: frozenset[tuple[str, str]],
    outcome: ValidationOutcome,
) -> None:
    """V7 (WARNING): (normalized vendor, invoice number) not already seen.

    `seen` is an argument, not state, which is what keeps this module pure
    (FR-3.3). The batch loop in `pipeline.py` owns and accumulates it.
    """
    from invoiceaudit.pipeline import duplicate_key

    key = duplicate_key(record.vendor_name, record.invoice_number)
    if key not in seen:
        return

    outcome.violations.append(
        Violation(
            check_id="V7_DUPLICATE",
            severity="WARNING",
            message=(
                f"Invoice {record.invoice_number!r} from "
                f"{record.vendor_name!r} was already seen in this run — this "
                f"may be a duplicate submission, or two different invoices "
                f"share a number."
            ),
            fields_involved=["vendor_name", "invoice_number"],
        )
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def validate(
    record: InvoiceRecord,
    seen: frozenset[tuple[str, str]] = frozenset(),
    cfg: ValidationConfig | None = None,
    today: date | None = None,
) -> ValidationOutcome:
    """Run V1-V7. Pure: same arguments, same result, no I/O, no LLM.

    `today` defaults to the real date for callers, but is a parameter so tests
    (and reproducible eval runs) can pin it — `date.today()` inside would make
    the function's output depend on the wall clock, breaking FR-3.3.
    """
    config = cfg or ValidationConfig()
    reference_date = today if today is not None else date.today()

    outcome = ValidationOutcome()
    check_v1_line_sum(record, config, outcome)
    check_v2_line_math(record, config, outcome)
    check_v3_total(record, config, outcome)
    check_v4_tax_plausibility(record, config, outcome)
    check_v5_dates(record, config, outcome, reference_date)
    check_v6_format(record, config, outcome)
    check_v7_duplicate(record, seen, outcome)
    return outcome
