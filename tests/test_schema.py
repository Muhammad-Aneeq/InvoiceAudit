"""LLM-facing schema and the to_domain() boundary — plan D-1, NFR-2.

This is the single most important parsing surface in the project: every
monetary value in the system passes through `parse_money`, and a float or a
wrong magnitude here corrupts every downstream arithmetic check.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest

from invoiceaudit.extract.schema import (
    ExtractedConfidence,
    ExtractedInvoice,
    ExtractedLineItem,
    ExtractionParseError,
    parse_date,
    parse_money,
    to_domain,
)


def _confidence(**overrides: float) -> ExtractedConfidence:
    data = dict.fromkeys(ExtractedConfidence.model_fields, 0.95)
    data.update(overrides)
    return ExtractedConfidence(**data)


def _extracted(**overrides) -> ExtractedInvoice:
    data = {
        "vendor_name": "Northwind Consulting",
        "invoice_number": "NW-4471",
        "invoice_date": "2026-03-14",
        "due_date": "2026-04-13",
        "currency": "USD",
        "line_items": [
            ExtractedLineItem(description="Discovery workshop", amount="90.00"),
            ExtractedLineItem(description="Integration build", amount="120.00"),
            ExtractedLineItem(description="Service retainer", amount="500.00"),
            ExtractedLineItem(description="Data migration", amount="430.00"),
        ],
        "subtotal": "1140.00",
        "tax_amount": "91.20",
        "total": "1231.20",
        "field_confidence": _confidence(),
    }
    data.update(overrides)
    return ExtractedInvoice(**data)


class TestSchemaShape:
    def test_money_fields_are_strings_not_numbers(self):
        """The whole point of D-1: JSON Schema must never see a number here."""
        schema = ExtractedInvoice.model_json_schema()
        for field in ("subtotal", "tax_amount", "total"):
            assert schema["properties"][field]["type"] == "string"

    def test_confidence_is_a_fixed_key_object(self):
        """An open dict is not expressible under additionalProperties: false."""
        schema = ExtractedConfidence.model_json_schema()
        assert schema.get("additionalProperties") is False
        assert set(schema["properties"]) == set(ExtractedConfidence.model_fields)

    def test_every_object_forbids_extra_keys(self):
        for model in (ExtractedInvoice, ExtractedLineItem, ExtractedConfidence):
            assert model.model_json_schema().get("additionalProperties") is False


class TestParseMoneyHappyPath:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("1140.00", "1140.00"),
            ("0", "0"),
            ("0.00", "0.00"),
            ("91.20", "91.20"),
            ("1231.2", "1231.2"),
            ("430", "430"),
        ],
    )
    def test_plain_decimals(self, raw: str, expected: str):
        assert parse_money(raw) == Decimal(expected)

    def test_preserves_scale(self):
        """1140.00 must not collapse to 1140 — scale carries meaning."""
        assert str(parse_money("1140.00")) == "1140.00"

    def test_absent_returns_none(self):
        assert parse_money(None) is None

    def test_empty_string_returns_none(self):
        assert parse_money("   ") is None


class TestParseMoneySeparators:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            # Both separators present — the last one is the decimal separator.
            ("1,234.56", "1234.56"),  # US
            ("1.234,56", "1234.56"),  # EU
            ("1,234,567.89", "1234567.89"),  # US, multiple groups
            ("1.234.567,89", "1234567.89"),  # EU, multiple groups
            # One separator, repeated -> grouping.
            ("1.234.567", "1234567"),
            ("1,234,567", "1234567"),
            # Single comma + exactly 3 digits -> grouping (US reading).
            ("1,234", "1234"),
            # Single separator + 1-2 digits -> decimal.
            ("1234,56", "1234.56"),
            ("1234,5", "1234.5"),
        ],
    )
    def test_separator_resolution(self, raw: str, expected: str):
        assert parse_money(raw) == Decimal(expected)

    def test_single_dot_three_digits_reads_as_decimal(self):
        """Documented asymmetry, asserted so the choice stays deliberate.

        '1.234' is genuinely ambiguous: US 3-decimal-place value, or EU
        grouping meaning 1234. We resolve toward the US reading because the
        prompt asks for '.' as the decimal separator and USD is the default.
        An EU-grouped '1.234' will therefore parse as 1.234 — a known
        limitation carried into the README rather than guessed at.
        """
        assert parse_money("1.234") == Decimal("1.234")

    def test_space_grouping_is_stripped(self):
        assert parse_money("1 234,56") == Decimal("1234.56")

    def test_currency_symbols_are_stripped(self):
        assert parse_money("$1,140.00") == Decimal("1140.00")
        assert parse_money("€1.140,00") == Decimal("1140.00")
        assert parse_money("USD 1140.00") == Decimal("1140.00")


class TestParseMoneyNegatives:
    """V6 allows negatives only on credit lines, but parsing must handle the
    forms an invoice actually uses so the validator gets to make that call."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("-90.00", "-90.00"),
            ("(90.00)", "-90.00"),  # accounting parentheses
            ("(1,234.56)", "-1234.56"),
            ("90.00-", "-90.00"),  # trailing minus
            ("−90.00", "-90.00"),  # U+2212 unicode minus
        ],
    )
    def test_negative_forms(self, raw: str, expected: str):
        assert parse_money(raw) == Decimal(expected)


class TestParseMoneyFailures:
    @pytest.mark.parametrize("raw", ["abc", "n/a", "--", "$", "(   )", "."])
    def test_unparseable_raises(self, raw: str):
        """Raise, never coerce to zero. A silent 0 would corrupt V1/V3."""
        with pytest.raises(ExtractionParseError):
            parse_money(raw)


class TestParseDate:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("2026-03-14", date(2026, 3, 14)),
            ("2026/03/14", date(2026, 3, 14)),
            ("2026-3-4", date(2026, 3, 4)),
        ],
    )
    def test_iso_forms(self, raw: str, expected: date):
        assert parse_date(raw) == expected

    def test_absent_returns_none(self):
        assert parse_date(None) is None
        assert parse_date("  ") is None

    @pytest.mark.parametrize("raw", ["03/04/2026", "14-03-2026", "Mar 14 2026", "20260314"])
    def test_ambiguous_formats_refuse_to_guess(self, raw: str):
        """Spec §1.2 lists date confusion as a known failure mode.

        Guessing between 03/04 readings would manufacture exactly the silent
        error the project exists to catch, so these route to REVIEW instead.
        """
        with pytest.raises(ExtractionParseError):
            parse_date(raw)

    def test_impossible_date_raises(self):
        with pytest.raises(ExtractionParseError):
            parse_date("2026-02-30")


class TestToDomain:
    def test_converts_the_canonical_invoice(self):
        record = to_domain(_extracted())
        assert record.subtotal == Decimal("1140.00")
        assert record.tax_amount == Decimal("91.20")
        assert record.total == Decimal("1231.20")
        assert record.invoice_date == date(2026, 3, 14)
        assert record.due_date == date(2026, 4, 13)
        assert len(record.line_items) == 4

    def test_all_money_is_decimal_never_float(self):
        record = to_domain(_extracted())
        values = [record.subtotal, record.tax_amount, record.total]
        values += [li.amount for li in record.line_items]
        assert all(isinstance(v, Decimal) for v in values)
        assert not any(isinstance(v, float) for v in values)

    def test_confidence_flattens_to_dict(self):
        record = to_domain(_extracted(field_confidence=_confidence(subtotal=0.42)))
        assert record.field_confidence["subtotal"] == 0.42
        assert set(record.field_confidence) == set(ExtractedConfidence.model_fields)

    def test_absent_line_quantities_stay_none(self):
        """FR-3.1: the services-invoice case V2 must skip."""
        record = to_domain(_extracted())
        assert all(li.quantity is None and li.unit_price is None for li in record.line_items)

    def test_present_line_quantities_are_parsed(self):
        record = to_domain(
            _extracted(
                line_items=[
                    ExtractedLineItem(
                        description="Widget A", quantity="2", unit_price="45.00", amount="90.00"
                    )
                ]
            )
        )
        assert record.line_items[0].quantity == Decimal("2")
        assert record.line_items[0].unit_price == Decimal("45.00")

    def test_absent_due_date_is_none(self):
        assert to_domain(_extracted(due_date=None)).due_date is None

    def test_currency_is_normalized(self):
        assert to_domain(_extracted(currency="usd")).currency == "USD"

    def test_invalid_currency_survives_to_reach_v6(self):
        """Must not raise — V6 turns this into a routable violation."""
        record = to_domain(_extracted(currency="XYZ"))
        assert record.currency == "XYZ"
        assert record.currency_is_valid is False

    def test_whitespace_is_trimmed_from_identifiers(self):
        record = to_domain(_extracted(vendor_name="  Northwind  ", invoice_number=" NW-1 "))
        assert record.vendor_name == "Northwind"
        assert record.invoice_number == "NW-1"


class TestToDomainFailures:
    def test_empty_line_items_raises(self):
        with pytest.raises(ExtractionParseError, match="no line items"):
            to_domain(_extracted(line_items=[]))

    def test_bad_line_amount_names_the_index(self):
        bad = _extracted(
            line_items=[
                ExtractedLineItem(description="ok", amount="90.00"),
                ExtractedLineItem(description="bad", amount="???"),
            ]
        )
        with pytest.raises(ExtractionParseError, match=r"line_items\[1\]\.amount"):
            to_domain(bad)

    def test_bad_line_quantity_names_the_index(self):
        bad = _extracted(
            line_items=[ExtractedLineItem(description="x", quantity="two", amount="90.00")]
        )
        with pytest.raises(ExtractionParseError, match=r"line_items\[0\]"):
            to_domain(bad)

    @pytest.mark.parametrize("field", ["subtotal", "tax_amount", "total"])
    def test_bad_aggregate_names_the_field(self, field: str):
        with pytest.raises(ExtractionParseError, match=field):
            to_domain(_extracted(**{field: "not a number"}))

    @pytest.mark.parametrize("field", ["subtotal", "tax_amount", "total"])
    def test_empty_aggregate_is_required(self, field: str):
        with pytest.raises(ExtractionParseError, match="required"):
            to_domain(_extracted(**{field: ""}))

    def test_empty_line_amount_is_required(self):
        bad = _extracted(line_items=[ExtractedLineItem(description="x", amount="")])
        with pytest.raises(ExtractionParseError, match="required"):
            to_domain(bad)

    def test_ambiguous_invoice_date_raises(self):
        with pytest.raises(ExtractionParseError, match="invoice_date"):
            to_domain(_extracted(invoice_date="03/04/2026"))

    def test_empty_invoice_date_raises(self):
        with pytest.raises(ExtractionParseError, match="invoice_date"):
            to_domain(_extracted(invoice_date=""))

    def test_ambiguous_due_date_raises(self):
        with pytest.raises(ExtractionParseError, match="due_date"):
            to_domain(_extracted(due_date="03/04/2026"))


class TestRealisticMalformedResponses:
    """End-to-end: a model that ignores the digits-only instruction entirely."""

    def test_grouped_and_symbolled_response_still_converts(self):
        record = to_domain(
            _extracted(
                line_items=[
                    ExtractedLineItem(description="a", amount="$1,000.00"),
                    ExtractedLineItem(description="b", amount="$140.00"),
                ],
                subtotal="$1,140.00",
                tax_amount="$91.20",
                total="$1,231.20",
            )
        )
        assert record.subtotal == Decimal("1140.00")
        assert record.total == Decimal("1231.20")
        assert sum(li.amount for li in record.line_items) == Decimal("1140.00")

    def test_eu_formatted_response_converts(self):
        record = to_domain(
            _extracted(
                currency="EUR",
                line_items=[ExtractedLineItem(description="a", amount="1.140,00")],
                subtotal="1.140,00",
                tax_amount="91,20",
                total="1.231,20",
            )
        )
        assert record.subtotal == Decimal("1140.00")
        assert record.tax_amount == Decimal("91.20")
        assert record.total == Decimal("1231.20")

    def test_converted_record_serializes_money_as_strings(self):
        payload = json.loads(to_domain(_extracted()).model_dump_json())
        assert payload["subtotal"] == "1140.00"
        assert isinstance(payload["total"], str)
