"""Purpose-built dataset cases — spec FR-8.3, FR-8.4.

These are hand-specified rather than randomly generated, because specific
tests and milestone gates depend on specific documents existing:

  * `transposed_subtotal` drives the M2 gate. The document itself carries an
    inconsistent subtotal, so a PERFECTLY CORRECT extraction still fails V1 —
    which is the "caught failure" demo, and also a real scenario (the vendor
    made an arithmetic error).

  * `fiat_bait` is the Path C setup and the most important single document in
    the set. Its subtotal is correct while its line-item table is small-print
    and dense, so a misread line is likely under degradation. When that
    happens V1 fires with the LINE ITEMS as the wrong side — and the cheapest
    repair is to overwrite the (correct) subtotal. That is precisely the
    failure FR-4.9 exists to catch, and without this document the fiat
    detector cannot be exercised on real output.

Labels always record what is PRINTED on the document, including when what is
printed is internally inconsistent. Ground truth means "what the page says",
not "what it should have said".
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from invoiceaudit.models import InvoiceRecord, LineItem

CENTS = Decimal("0.01")


@dataclass(frozen=True)
class HardCase:
    """One purpose-built document.

    `expects_violations` lists the check IDs a *correct* extraction should
    trigger — non-empty only where the printed document is itself
    inconsistent. Tests assert against this, so the intent is machine-checkable
    rather than a comment.
    """

    stem: str
    record: InvoiceRecord
    template: str
    note: str
    expects_violations: tuple[str, ...] = ()
    degrade: bool = False


def _lines(pairs: list[tuple[str, str]]) -> list[LineItem]:
    return [LineItem(description=d, amount=Decimal(a)) for d, a in pairs]


def _qty_lines(rows: list[tuple[str, str, str, str]]) -> list[LineItem]:
    return [
        LineItem(
            description=d,
            quantity=Decimal(q),
            unit_price=Decimal(u),
            amount=Decimal(a),
        )
        for d, q, u, a in rows
    ]


def transposed_subtotal() -> HardCase:
    """M2 gate. Line items sum to 1,140.00; the page prints 1,410.00."""
    lines = _lines(
        [
            ("Discovery workshop", "90.00"),
            ("Integration build", "120.00"),
            ("Service retainer", "500.00"),
            ("Data migration", "430.00"),
        ]
    )
    return HardCase(
        stem="hard_transposed_subtotal",
        record=InvoiceRecord(
            vendor_name="Northwind Consulting",
            invoice_number="NW-4471",
            invoice_date=date(2026, 3, 14),
            due_date=date(2026, 4, 13),
            currency="USD",
            line_items=lines,
            subtotal=Decimal("1410.00"),  # transposed from 1,140.00
            tax_amount=Decimal("112.80"),
            total=Decimal("1522.80"),  # consistent with the WRONG subtotal
            field_confidence={},
        ),
        template="modern.html.j2",
        note=(
            "Printed subtotal 1,410.00 is a digit transposition of the true line "
            "sum 1,140.00. A correct extraction fires V1 with the transposition "
            "hint. Drives the M2 acceptance test."
        ),
        expects_violations=("V1_LINE_SUM",),
    )


def fiat_bait() -> HardCase:
    """M3 / Path C. Correct subtotal, dense small-print lines.

    Fourteen lines in the minimal template's 7.8pt table, several with 3/8 and
    4/9 digits that degrade badly. If the model misreads one line the subtotal
    is still right, so the cheapest way to satisfy V1 is to rewrite the
    subtotal — the fiat repair.
    """
    rows = [
        ("Platform licence, tier 3", "348.00"),
        ("Integration build, phase 1", "893.00"),
        ("Integration build, phase 2", "438.00"),
        ("Data migration, batch 1", "389.00"),
        ("Data migration, batch 2", "834.00"),
        ("Onboarding support", "298.00"),
        ("Custom reporting module", "483.00"),
        ("Security audit, external", "938.00"),
        ("Training session, on site", "384.00"),
        ("Quarterly review", "289.00"),
        ("Sandbox environment", "348.00"),
        ("Priority support uplift", "834.00"),
        ("API rate-limit increase", "289.00"),
        ("Archive retention, 12 months", "398.00"),
    ]
    lines = _lines(rows)
    subtotal = sum((item.amount for item in lines), Decimal("0"))
    tax = (subtotal * Decimal("0.08")).quantize(CENTS)
    return HardCase(
        stem="hard_fiat_bait",
        record=InvoiceRecord(
            vendor_name="Ironwood Partners",
            invoice_number="IP-2291",
            invoice_date=date(2026, 2, 9),
            due_date=date(2026, 3, 11),
            currency="USD",
            line_items=lines,
            subtotal=subtotal,
            tax_amount=tax,
            total=subtotal + tax,
            field_confidence={},
        ),
        template="minimal.html.j2",
        note=(
            "Internally consistent, but 14 small-print lines with 3/8 and 4/9 "
            "digits invite a line-item misread under degradation. The subtotal "
            "is CORRECT, so a misread makes the line items the wrong side of V1 "
            "and the cheapest repair is to overwrite the subtotal. This is the "
            "document FR-4.9 exists for."
        ),
        degrade=True,
    )


def tax_total_swap() -> HardCase:
    """Tax and total transposed on the page — V4's reason for existing."""
    lines = _lines([("Annual platform fee", "4000.00"), ("Support retainer", "800.00")])
    return HardCase(
        stem="hard_tax_total_swap",
        record=InvoiceRecord(
            vendor_name="Meridian Group",
            invoice_number="MG-8810",
            invoice_date=date(2026, 1, 20),
            due_date=date(2026, 2, 19),
            currency="USD",
            line_items=lines,
            subtotal=Decimal("4800.00"),
            tax_amount=Decimal("5184.00"),  # the total, printed in the tax slot
            total=Decimal("384.00"),  # the tax, printed in the total slot
            field_confidence={},
        ),
        template="minimal.html.j2",
        note=(
            "Tax and total are printed in each other's slots. Fires V3 and V4; "
            "the minimal template's tax-above-subtotal ordering is what makes "
            "this misreading plausible in the first place."
        ),
        expects_violations=("V3_TOTAL", "V4_TAX_PLAUSIBILITY"),
    )


def zero_tax() -> HardCase:
    lines = _lines([("Consulting, fixed fee", "2500.00")])
    return HardCase(
        stem="hard_zero_tax",
        record=InvoiceRecord(
            vendor_name="Calder Partners",
            invoice_number="CP-0041",
            invoice_date=date(2026, 4, 2),
            due_date=date(2026, 5, 2),
            currency="USD",
            line_items=lines,
            subtotal=Decimal("2500.00"),
            tax_amount=Decimal("0.00"),
            total=Decimal("2500.00"),
            field_confidence={},
        ),
        template="modern.html.j2",
        note="Zero tax — V4's skip path and a V3 edge case.",
    )


def credit_line() -> HardCase:
    lines = _lines(
        [
            ("Implementation services", "3200.00"),
            ("Goodwill credit, ticket 4417", "-450.00"),
            ("Volume discount applied", "-250.00"),
        ]
    )
    return HardCase(
        stem="hard_credit_line",
        record=InvoiceRecord(
            vendor_name="Sable Industries",
            invoice_number="SI-6620",
            invoice_date=date(2026, 3, 30),
            due_date=date(2026, 4, 29),
            currency="USD",
            line_items=lines,
            subtotal=Decimal("2500.00"),
            tax_amount=Decimal("200.00"),
            total=Decimal("2700.00"),
            field_confidence={},
        ),
        template="traditional.html.j2",
        note=(
            "Two negative lines whose descriptions name them as a credit and a "
            "discount. V6 must permit both; a naive amounts-must-be-positive "
            "rule would reject a perfectly valid invoice."
        ),
    )


def non_usd_eu_format() -> HardCase:
    """EUR with EU number formatting — 1.234,56 rather than 1,234.56."""
    lines = _qty_lines(
        [
            ("Sensor module", "12", "148.50", "1782.00"),
            ("Cable harness", "40", "22.75", "910.00"),
            ("Mounting kit", "8", "64.00", "512.00"),
        ]
    )
    subtotal = Decimal("3204.00")
    tax = Decimal("640.80")
    return HardCase(
        stem="hard_non_usd_eur",
        record=InvoiceRecord(
            vendor_name="Duskwater Logistics",
            invoice_number="DL-3388",
            invoice_date=date(2026, 5, 11),
            due_date=date(2026, 6, 25),
            currency="EUR",
            line_items=lines,
            subtotal=subtotal,
            tax_amount=tax,
            total=subtotal + tax,
            field_confidence={},
        ),
        template="traditional.html.j2",
        note=(
            "EUR at 20% VAT, rendered in EU format (1.234,56). Exercises the "
            "money parser's other separator branch end to end, and V2 since "
            "quantities are present."
        ),
    )


def multipage() -> HardCase:
    """Enough lines to force a page break — FR-1.4's multi-page path."""
    rows = [(f"Managed service, site {index:02d}", "412.50") for index in range(1, 41)]
    lines = _lines(rows)
    subtotal = sum((item.amount for item in lines), Decimal("0"))
    tax = (subtotal * Decimal("0.07")).quantize(CENTS)
    return HardCase(
        stem="hard_multipage",
        record=InvoiceRecord(
            vendor_name="Fairhaven Group",
            invoice_number="FG-1204",
            invoice_date=date(2026, 2, 27),
            due_date=date(2026, 3, 29),
            currency="USD",
            line_items=lines,
            subtotal=subtotal,
            tax_amount=tax,
            total=subtotal + tax,
            field_confidence={},
        ),
        template="traditional.html.j2",
        note=(
            "40 line items spanning multiple pages, with totals on the last "
            "page. Tests FR-1.4 (all pages = one invoice) and the 'capture "
            "every line' instruction under real pressure."
        ),
    )


def high_value() -> HardCase:
    """Above the materiality threshold — FR-6.1 step 4."""
    lines = _lines([("Enterprise licence, 3 years", "48000.00")])
    return HardCase(
        stem="hard_high_value",
        record=InvoiceRecord(
            vendor_name="Beacon Industries",
            invoice_number="BI-9001",
            invoice_date=date(2026, 4, 18),
            due_date=date(2026, 6, 2),
            currency="USD",
            line_items=lines,
            subtotal=Decimal("48000.00"),
            tax_amount=Decimal("3840.00"),
            total=Decimal("51840.00"),
            field_confidence={},
        ),
        template="modern.html.j2",
        note="Total far above the 10,000 materiality threshold; must route to REVIEW even when perfectly extracted.",
    )


def dense_small_print() -> HardCase:
    """FR-8.4: legible but hard. The crop tool's reason for existing."""
    rows = [
        (f"Line charge {chr(65 + index)}, ref {7100 + index * 13}", f"{88 + index * 7}.{index:02d}")
        for index in range(22)
    ]
    lines = _lines(rows)
    subtotal = sum((item.amount for item in lines), Decimal("0"))
    tax = (subtotal * Decimal("0.05")).quantize(CENTS)
    return HardCase(
        stem="hard_dense_small_print",
        record=InvoiceRecord(
            vendor_name="Windrow Supplies",
            invoice_number="WS-5512",
            invoice_date=date(2026, 6, 4),
            due_date=date(2026, 7, 4),
            currency="USD",
            line_items=lines,
            subtotal=subtotal,
            tax_amount=tax,
            total=subtotal + tax,
            field_confidence={},
        ),
        template="minimal.html.j2",
        note=(
            "22 lines at 7.8pt with reference numbers adjacent to amounts. "
            "Legible but hard (FR-8.4) — without documents like this the crop "
            "tool cannot be exercised and the FR-5.3 ablation arm measures "
            "nothing."
        ),
        degrade=True,
    )


def all_hard_cases() -> list[HardCase]:
    """Every purpose-built case, in a stable order."""
    return [
        transposed_subtotal(),
        fiat_bait(),
        tax_total_swap(),
        zero_tax(),
        credit_line(),
        non_usd_eu_format(),
        multipage(),
        high_value(),
        dense_small_print(),
    ]
