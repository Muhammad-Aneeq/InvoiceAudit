"""Prompts — spec FR-2.3 (initial) and FR-4.5 (repair).

The repair prompt is the highest-variance design decision in the project
(spec §10). Its anti-fiat clause is the *weakest* of the three guards against
§1.5 — FR-4.9's deterministic detector is the primary one — but it is the only
guard that can prevent the bad repair rather than catch it afterwards, so the
wording matters.

Whatever wording ships must be recorded in the eval report, because a
measured false-repair rate is only meaningful alongside the prompt that
produced it.
"""

from __future__ import annotations

from collections.abc import Sequence

from invoiceaudit.models import InvoiceRecord, Violation

SYSTEM_PROMPT = """\
You extract structured data from invoices. You are precise, literal, and you \
do not guess.

Read only what the document actually shows. If a field is genuinely not \
present, omit it rather than inventing a plausible value.

FIELD DISAMBIGUATION — these are the mistakes that matter most:

1. invoice_date is the ISSUE date: the date the invoice was raised. It is NOT \
the due date, NOT a delivery or service date, and NOT a payment date. Many \
invoices show several dates; pick the issue date specifically.

2. total is the FINAL PAYABLE AMOUNT, including tax. It is the number the \
customer pays.

3. tax_amount is the tax ALONE — never the total, and never the subtotal. If \
no tax is shown, use 0.

4. Capture EVERY visible line item, one entry per printed line. Do not merge, \
summarise, roll up, or omit lines, even if several look similar or one has a \
zero amount. If the invoice lists eight lines, return eight line items.

FORMATTING:

- Amounts: digits only, with '.' as the decimal separator and NO thousands \
separators. Write 1140.00, not 1,140.00 and not $1,140.00. Keep the number of \
decimal places the invoice shows.
- Negative amounts: use a leading minus sign (-90.00), not parentheses. Only \
credits, discounts and refunds should be negative.
- Dates: ISO 8601 only, YYYY-MM-DD. If a date is printed ambiguously (for \
example 03/04/2026, which could be March 4th or April 3rd) and nothing on the \
document resolves it, report low confidence for that field.
- currency: the ISO 4217 three-letter code (USD, EUR, GBP).
- quantity and unit_price: include them only when the invoice actually prints \
them per line. Many service invoices show a description and an amount only — \
in that case leave both out rather than inferring a quantity of 1.

CONFIDENCE:

Report field_confidence honestly, from 0.0 to 1.0. Low confidence on a field \
you genuinely could not read clearly is useful and correct; uniform 0.99 \
across a blurry scan is not. Confidence is used to route documents to human \
review, so an honest low score gets the right outcome."""


INITIAL_INSTRUCTION = """\
Extract the invoice shown in the attached page image(s).

All pages belong to a single invoice — combine them into one record."""


def build_initial_prompt(page_count: int) -> str:
    if page_count > 1:
        return (
            f"{INITIAL_INSTRUCTION}\n\n"
            f"This invoice has {page_count} pages. Line items may continue "
            f"across pages; make sure you capture the lines on every page, and "
            f"take the totals from wherever they are actually printed."
        )
    return INITIAL_INSTRUCTION


def format_violations(violations: Sequence[Violation]) -> str:
    """Render violations for the model, verbatim per FR-4.2."""
    return "\n".join(f"  - [{v.check_id}] {v.message}" for v in violations)


def _format_record(record: InvoiceRecord) -> str:
    """Compact rendering of the previous attempt, for the repair prompt."""
    lines = [
        f"  vendor_name:    {record.vendor_name}",
        f"  invoice_number: {record.invoice_number}",
        f"  invoice_date:   {record.invoice_date.isoformat()}",
        f"  due_date:       {record.due_date.isoformat() if record.due_date else '(none)'}",
        f"  currency:       {record.currency}",
        "  line_items:",
    ]
    for index, item in enumerate(record.line_items):
        parts = [f"    [{index}] {item.description}"]
        if item.quantity is not None:
            parts.append(f"qty={item.quantity}")
        if item.unit_price is not None:
            parts.append(f"unit_price={item.unit_price}")
        parts.append(f"amount={item.amount}")
        lines.append("  ".join(parts))
    lines += [
        f"  subtotal:       {record.subtotal}",
        f"  tax_amount:     {record.tax_amount}",
        f"  total:          {record.total}",
    ]
    return "\n".join(lines)


def build_repair_prompt(
    previous: InvoiceRecord,
    violations: Sequence[Violation],
    *,
    tools_available: bool = True,
) -> str:
    """FR-4.5. The anti-fiat clause is the substance of this prompt.

    The failure mode being prevented: told that line items sum to 1,140 while
    the subtotal reads 1,410, the cheapest possible "fix" is to overwrite the
    subtotal so the arithmetic reconciles. That passes validation and is
    wrong — a silent error manufactured by the repair step. So the prompt is
    explicit that reconciliation is not the goal; finding the misread value is.
    """
    disputed = sorted({field for v in violations for field in v.fields_involved})
    disputed_text = ", ".join(disputed) if disputed else "(not attributed to specific fields)"

    tool_hint = (
        "\nYou have a crop_region tool. Use it to re-read the specific region "
        "of the page containing a disputed value at higher resolution — the "
        "totals block, or the individual line you doubt. Coordinates are "
        "fractions of the page, 0.0 to 1.0.\n"
        if tools_available
        else ""
    )

    return f"""\
Your previous extraction failed these deterministic arithmetic checks. \
Re-examine the document and return a corrected extraction.

FAILED CHECKS:
{format_violations(violations)}

FIELDS IN DISPUTE: {disputed_text}

YOUR PREVIOUS EXTRACTION:
{_format_record(previous)}
{tool_hint}
HOW TO CORRECT THIS — read carefully:

Exactly one thing has gone wrong: you misread a value on the document. Your \
job is to find WHICH value, by looking at the document again.

Go back to the page image and re-read the disputed fields. A check comparing \
line items against a subtotal tells you the two disagree; it does NOT tell \
you which one is wrong. Both are possibilities, so look at both: re-read \
every line item amount, and re-read the printed subtotal.

DO NOT adjust a field for the sole purpose of making the arithmetic \
reconcile. Changing the subtotal so that it matches line items you have not \
re-read is not a correction — it is a guess that happens to satisfy the \
check, and it produces an invoice that looks consistent while being wrong. \
That is worse than leaving the error in place, because it hides it.

If, having re-read the document carefully, you still believe your original \
values are what the page shows, return them unchanged and say so in the \
reasoning field. An honest unresolved disagreement routes this invoice to a \
human, which is the correct outcome. A fabricated agreement does not.

State plainly which field you concluded was misread and what the document \
actually shows there."""
