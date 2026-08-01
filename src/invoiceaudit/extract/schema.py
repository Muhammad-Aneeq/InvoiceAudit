"""LLM-facing extraction schema and the conversion boundary to the domain.

Plan D-1. The domain `InvoiceRecord` cannot double as the model's output
schema, for two reasons that both silently break spec guarantees:

1. A `Decimal` field renders into JSON Schema as a *number*. A JSON number
   arrives through a float, so `subtotal` could reach us as
   1410.0000000000002 before any validation runs — an NFR-2 violation at the
   very first hop, corrupting the ±0.02 arithmetic the project rests on.
   So money crosses the boundary as `str`.

2. `field_confidence: dict[str, float]` is an open mapping. Structured
   outputs require `additionalProperties: false` on every object, so a
   free-form dict is not expressible. Confidence therefore crosses as a
   fixed-key object.

`to_domain()` is the single place where strings become Decimals. Money never
touches a float.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, ConfigDict

from invoiceaudit.models import CONFIDENCE_FIELDS, InvoiceRecord, LineItem


class ExtractionParseError(ValueError):
    """A structurally valid response carried a value we cannot trust.

    Raised rather than coerced. An unparseable amount or an ambiguous date
    must become a REVIEW (FR-2.6), never a silently guessed number — guessing
    is precisely the silent-error failure mode spec §1.2 exists to prevent.
    """


# ---------------------------------------------------------------------------
# LLM-facing models
# ---------------------------------------------------------------------------


class ExtractedLineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str
    quantity: str | None = None
    unit_price: str | None = None
    amount: str


class ExtractedConfidence(BaseModel):
    """Fixed keys — an open dict is not expressible under structured outputs."""

    model_config = ConfigDict(extra="forbid")

    vendor_name: float
    invoice_number: float
    invoice_date: float
    due_date: float
    currency: float
    line_items: float
    subtotal: float
    tax_amount: float
    total: float


class ExtractedInvoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vendor_name: str
    invoice_number: str
    invoice_date: str  # ISO 8601, per the prompt
    due_date: str | None = None
    currency: str
    line_items: list[ExtractedLineItem]
    subtotal: str
    tax_amount: str
    total: str
    field_confidence: ExtractedConfidence
    #: The model's own account of what it changed and why, on a repair pass.
    #: Not part of the domain record — it is trace data (plan D-6, NFR-10).
    #: When the eval finds a false repair, this says whether the model knew it
    #: was fudging, which is the difference between a misread and a fabrication.
    reasoning: str | None = None


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

# Currency symbols, codes and whitespace the model may include despite the
# prompt asking for digits only.
_STRIP_CHARS = re.compile(r"[^\d,.\-()]")
_NBSP = " "
_UNICODE_MINUS = "−"


def parse_money(raw: str | None) -> Decimal | None:
    """Parse a money string to Decimal, or None if the field was absent.

    The prompt instructs the model to emit plain digits with `.` as the
    decimal separator and no grouping (e.g. "1140.00"), so the fast path is
    trivial. Everything below is defensive handling for when it disobeys.

    Separator resolution:
      * both `.` and `,` present  -> the LAST one is the decimal separator.
        This is unambiguous and covers US "1,234.56" and EU "1.234,56".
      * one separator, appearing more than once -> grouping ("1.234.567").
      * a single `,` followed by exactly 3 digits -> grouping ("1,234" = 1234).
      * a single `.` followed by exactly 3 digits -> decimal ("1.234" = 1.234).
      * a single separator followed by 1-2 digits -> decimal ("1234,56").

    The two 3-digit rules are deliberately asymmetric, and it is the one place
    this function can be wrong. `1,234` as an EU 3-decimal value and `1.234`
    as EU grouping are both genuinely ambiguous in isolation. We resolve both
    toward the US reading because the default currency is USD and the model is
    instructed to use `.` as the decimal separator; an EU-grouped `1.234`
    meaning 1234 will parse as 1.234. Documented in the README limitations
    rather than guessed at from currency, which is not reliably available at
    parse time.
    """
    if raw is None:
        return None

    text = raw.strip().replace(_NBSP, "").replace(_UNICODE_MINUS, "-").replace(" ", "")
    if not text:
        return None

    # Accounting negatives: (1,234.56)
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1]

    text = _STRIP_CHARS.sub("", text)

    if text.startswith("-"):
        negative = True
        text = text[1:]
    # A trailing minus ("1234-") also appears in some accounting exports.
    if text.endswith("-"):
        negative = True
        text = text[:-1]

    text = text.replace("(", "").replace(")", "")
    if not text or not any(ch.isdigit() for ch in text):
        raise ExtractionParseError(f"cannot parse money value: {raw!r}")

    has_dot = "." in text
    has_comma = "," in text

    if has_dot and has_comma:
        decimal_sep = "." if text.rfind(".") > text.rfind(",") else ","
        grouping_sep = "," if decimal_sep == "." else "."
        text = text.replace(grouping_sep, "").replace(decimal_sep, ".")
    elif has_comma:
        if text.count(",") > 1:
            text = text.replace(",", "")
        else:
            _, _, tail = text.partition(",")
            text = text.replace(",", "") if len(tail) == 3 else text.replace(",", ".")
    elif has_dot:
        if text.count(".") > 1:
            text = text.replace(".", "")
        # A single dot is already the decimal separator, including the
        # 3-digit case — see the docstring.

    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ExtractionParseError(f"cannot parse money value: {raw!r}") from exc

    return -value if negative else value


def parse_date(raw: str | None) -> date | None:
    """Parse an ISO 8601 date, or None if absent.

    Deliberately strict: only `YYYY-MM-DD` and `YYYY/MM/DD` are accepted.

    We do NOT attempt `03/04/2026`, because US and EU readings give March 4th
    and April 3rd and nothing in the string decides between them. Spec §1.2
    lists date confusion as a known LLM failure mode, so guessing here would
    manufacture exactly the silent error the project is built to catch. An
    ambiguous date raises, which routes the document to REVIEW where a human
    resolves it.
    """
    if raw is None:
        return None

    text = raw.strip()
    if not text:
        return None

    match = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if not match:
        raise ExtractionParseError(
            f"date {raw!r} is not unambiguous ISO 8601 (YYYY-MM-DD); refusing to guess"
        )
    year, month, day = (int(g) for g in match.groups())
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise ExtractionParseError(f"date {raw!r} is not a real calendar date") from exc


# ---------------------------------------------------------------------------
# Boundary
# ---------------------------------------------------------------------------


def to_domain(extracted: ExtractedInvoice) -> InvoiceRecord:
    """Convert the LLM-facing payload into the domain record.

    The one place `str` becomes `Decimal`. Raises ExtractionParseError on any
    value we cannot parse with confidence.
    """
    if not extracted.line_items:
        raise ExtractionParseError("extraction returned no line items")

    line_items: list[LineItem] = []
    for index, item in enumerate(extracted.line_items):
        try:
            amount = parse_money(item.amount)
        except ExtractionParseError as exc:
            raise ExtractionParseError(f"line_items[{index}].amount: {exc}") from exc
        if amount is None:
            raise ExtractionParseError(f"line_items[{index}].amount is required")

        try:
            quantity = parse_money(item.quantity)
            unit_price = parse_money(item.unit_price)
        except ExtractionParseError as exc:
            raise ExtractionParseError(f"line_items[{index}]: {exc}") from exc

        line_items.append(
            LineItem(
                description=item.description,
                quantity=quantity,
                unit_price=unit_price,
                amount=amount,
            )
        )

    def _required(field: str, raw: str) -> Decimal:
        try:
            value = parse_money(raw)
        except ExtractionParseError as exc:
            raise ExtractionParseError(f"{field}: {exc}") from exc
        if value is None:
            raise ExtractionParseError(f"{field} is required but was empty")
        return value

    try:
        invoice_date = parse_date(extracted.invoice_date)
    except ExtractionParseError as exc:
        raise ExtractionParseError(f"invoice_date: {exc}") from exc
    if invoice_date is None:
        raise ExtractionParseError("invoice_date is required but was empty")

    try:
        due_date = parse_date(extracted.due_date)
    except ExtractionParseError as exc:
        raise ExtractionParseError(f"due_date: {exc}") from exc

    confidence = {
        field: float(getattr(extracted.field_confidence, field)) for field in CONFIDENCE_FIELDS
    }

    return InvoiceRecord(
        vendor_name=extracted.vendor_name.strip(),
        invoice_number=extracted.invoice_number.strip(),
        invoice_date=invoice_date,
        due_date=due_date,
        currency=extracted.currency,
        line_items=line_items,
        subtotal=_required("subtotal", extracted.subtotal),
        tax_amount=_required("tax_amount", extracted.tax_amount),
        total=_required("total", extracted.total),
        field_confidence=confidence,
    )
