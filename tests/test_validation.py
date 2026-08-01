"""Validator tests — FR-3, targeting 100% branch coverage.

Reviewer directive 2 makes this the highest-priority coverage target in the
project, because `validate()` is simultaneously the routing gate, the agent's
feedback signal, and the input to FR-4.9. A bug here corrupts three things.

Message content is asserted, not just violation presence: the strings ARE the
feedback the repair step acts on (FR-3.2), so a message that omits the numbers
is a functional defect.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from invoiceaudit.config import ValidationConfig
from invoiceaudit.models import LineItem
from invoiceaudit.pipeline import duplicate_key
from invoiceaudit.validation import (
    CREDIT_KEYWORDS,
    fmt,
    looks_like_transposition,
    validate,
)
from tests.factories import lines_from, make_qty_record, make_record

TODAY = date(2026, 6, 1)


def ids(outcome) -> list[str]:
    return [v.check_id for v in outcome.violations]


def message_for(outcome, check_id: str) -> str:
    return next(v.message for v in outcome.violations if v.check_id == check_id)


class TestCleanRecord:
    def test_canonical_record_is_clean(self, clean_record):
        outcome = validate(clean_record, today=TODAY)
        assert outcome.violations == []
        assert not outcome.has_errors

    def test_goods_record_is_clean(self, qty_record):
        assert validate(qty_record, today=TODAY).violations == []

    def test_services_record_skips_v2_once_per_line(self, clean_record):
        """FR-3.1: absent quantities are not violations, but the skip is counted."""
        outcome = validate(clean_record, today=TODAY)
        assert outcome.skips["V2_LINE_MATH"] == 4

    def test_goods_record_records_no_v2_skips(self, qty_record):
        assert "V2_LINE_MATH" not in validate(qty_record, today=TODAY).skips


class TestPurity:
    """FR-3.3 — structural, not a convention."""

    def test_same_input_same_output(self, clean_record):
        first = validate(clean_record, today=TODAY)
        second = validate(clean_record, today=TODAY)
        assert ids(first) == ids(second)
        assert first.skips == second.skips

    def test_today_is_injectable(self):
        """`date.today()` inside would make output depend on the wall clock."""
        record = make_record(invoice_date=date(2026, 12, 1), due_date=date(2026, 12, 31))
        assert "V5_DATES" in ids(validate(record, today=date(2026, 1, 1)))
        assert "V5_DATES" not in ids(validate(record, today=date(2026, 12, 1)))

    def test_seen_is_an_argument_not_state(self, clean_record):
        key = duplicate_key(clean_record.vendor_name, clean_record.invoice_number)
        assert "V7_DUPLICATE" not in ids(validate(clean_record, today=TODAY))
        assert "V7_DUPLICATE" in ids(validate(clean_record, frozenset({key}), today=TODAY))
        # Calling again with empty state must be clean — no residue.
        assert "V7_DUPLICATE" not in ids(validate(clean_record, today=TODAY))

    def test_validator_does_not_mutate_the_record(self, clean_record):
        before = clean_record.model_dump_json()
        validate(clean_record, today=TODAY)
        assert clean_record.model_dump_json() == before


class TestV1LineSum:
    def test_fires_when_lines_do_not_match_subtotal(self):
        record = make_record(line_items=lines_from(["90.00", "120.00", "500.00", "340.00"]))
        outcome = validate(record, today=TODAY)
        assert "V1_LINE_SUM" in ids(outcome)

    def test_message_quantifies_both_sides_and_the_delta(self):
        """FR-3.2, following the spec's own worked example."""
        record = make_record(
            line_items=lines_from(["90.00", "120.00", "500.00", "430.00"]),
            subtotal=Decimal("1410.00"),
            tax_amount=Decimal("0"),
            total=Decimal("1410.00"),
        )
        message = message_for(validate(record, today=TODAY), "V1_LINE_SUM")
        assert "1,140.00" in message
        assert "1,410.00" in message
        assert "270.00" in message

    def test_transposition_is_diagnosed(self):
        """Gives the repair step somewhere concrete to look."""
        record = make_record(
            line_items=lines_from(["1140.00"]),
            subtotal=Decimal("1410.00"),
            tax_amount=Decimal("0"),
            total=Decimal("1410.00"),
        )
        assert "transposition" in message_for(validate(record, today=TODAY), "V1_LINE_SUM")

    def test_non_transposition_gets_no_false_hint(self):
        record = make_record(
            line_items=lines_from(["1000.00"]),
            subtotal=Decimal("1234.00"),
            tax_amount=Decimal("0"),
            total=Decimal("1234.00"),
        )
        assert "transposition" not in message_for(validate(record, today=TODAY), "V1_LINE_SUM")

    def test_names_the_disputed_fields(self):
        record = make_record(line_items=lines_from(["1.00"]))
        violation = next(v for v in validate(record, today=TODAY).violations if v.check_id == "V1_LINE_SUM")
        assert set(violation.fields_involved) == {"line_items", "subtotal"}

    @pytest.mark.parametrize(
        ("subtotal", "should_fire"),
        [
            ("1140.00", False),  # exact
            ("1140.02", False),  # exactly at tolerance -> inclusive
            ("1139.98", False),  # exactly at tolerance, other direction
            ("1140.03", True),  # just over
            ("1139.97", True),
        ],
    )
    def test_tolerance_boundary_is_inclusive(self, subtotal: str, should_fire: bool):
        """A naive `<` would reject legitimate invoices at exactly 0.02."""
        record = make_record(
            subtotal=Decimal(subtotal),
            tax_amount=Decimal("0"),
            total=Decimal(subtotal),
        )
        assert ("V1_LINE_SUM" in ids(validate(record, today=TODAY))) is should_fire

    def test_single_line_item(self):
        record = make_record(
            line_items=lines_from(["1140.00"]),
            subtotal=Decimal("1140.00"),
            tax_amount=Decimal("0"),
            total=Decimal("1140.00"),
        )
        assert "V1_LINE_SUM" not in ids(validate(record, today=TODAY))

    def test_credit_line_included_in_the_sum(self):
        record = make_record(
            line_items=[
                LineItem(description="Consulting", amount=Decimal("1200.00")),
                LineItem(description="Loyalty discount", amount=Decimal("-60.00")),
            ],
            subtotal=Decimal("1140.00"),
            tax_amount=Decimal("0"),
            total=Decimal("1140.00"),
        )
        assert validate(record, today=TODAY).violations == []


class TestV2LineMath:
    def test_fires_on_a_bad_line(self):
        record = make_qty_record()
        record = record.model_copy(
            update={
                "line_items": [
                    LineItem(
                        description="Widget A",
                        quantity=Decimal("2"),
                        unit_price=Decimal("45.00"),
                        amount=Decimal("100.00"),  # should be 90.00
                    )
                ],
                "subtotal": Decimal("100.00"),
                "tax_amount": Decimal("0"),
                "total": Decimal("100.00"),
            }
        )
        outcome = validate(record, today=TODAY)
        assert "V2_LINE_MATH" in ids(outcome)

    def test_message_shows_the_arithmetic(self):
        record = make_record(
            line_items=[
                LineItem(
                    description="Widget C",
                    quantity=Decimal("3"),
                    unit_price=Decimal("143.00"),
                    amount=Decimal("340.00"),
                )
            ],
            subtotal=Decimal("340.00"),
            tax_amount=Decimal("0"),
            total=Decimal("340.00"),
        )
        message = message_for(validate(record, today=TODAY), "V2_LINE_MATH")
        assert "Widget C" in message
        assert "143.00" in message
        assert "429.00" in message
        assert "340.00" in message

    def test_line_number_is_one_based_in_the_message(self):
        record = make_record(
            line_items=[
                LineItem(description="ok", quantity=Decimal("1"), unit_price=Decimal("10.00"), amount=Decimal("10.00")),
                LineItem(description="bad", quantity=Decimal("1"), unit_price=Decimal("10.00"), amount=Decimal("99.00")),
            ],
            subtotal=Decimal("109.00"),
            tax_amount=Decimal("0"),
            total=Decimal("109.00"),
        )
        assert "Line 2" in message_for(validate(record, today=TODAY), "V2_LINE_MATH")

    def test_fields_involved_are_indexed(self):
        record = make_record(
            line_items=[
                LineItem(description="a", quantity=Decimal("1"), unit_price=Decimal("1.00"), amount=Decimal("5.00"))
            ],
            subtotal=Decimal("5.00"),
            tax_amount=Decimal("0"),
            total=Decimal("5.00"),
        )
        violation = next(v for v in validate(record, today=TODAY).violations if v.check_id == "V2_LINE_MATH")
        assert "line_items[0].amount" in violation.fields_involved

    @pytest.mark.parametrize(
        ("quantity", "unit_price"),
        [(None, Decimal("45.00")), (Decimal("2"), None), (None, None)],
    )
    def test_skips_when_a_factor_is_absent(self, quantity, unit_price):
        """FR-3.1: absent is not zero."""
        record = make_record(
            line_items=[
                LineItem(
                    description="x", quantity=quantity, unit_price=unit_price, amount=Decimal("90.00")
                )
            ],
            subtotal=Decimal("90.00"),
            tax_amount=Decimal("0"),
            total=Decimal("90.00"),
        )
        outcome = validate(record, today=TODAY)
        assert "V2_LINE_MATH" not in ids(outcome)
        assert outcome.skips["V2_LINE_MATH"] == 1

    def test_zero_quantity_is_checked_not_skipped(self):
        """A printed zero quantity is real data, unlike an absent one."""
        record = make_record(
            line_items=[
                LineItem(
                    description="x",
                    quantity=Decimal("0"),
                    unit_price=Decimal("45.00"),
                    amount=Decimal("90.00"),
                )
            ],
            subtotal=Decimal("90.00"),
            tax_amount=Decimal("0"),
            total=Decimal("90.00"),
        )
        outcome = validate(record, today=TODAY)
        assert "V2_LINE_MATH" in ids(outcome)
        assert "V2_LINE_MATH" not in outcome.skips

    def test_rounding_within_tolerance_passes(self):
        """3 x 143.33 = 429.99, printed as 430.00 — a real invoice's rounding."""
        record = make_record(
            line_items=[
                LineItem(
                    description="x",
                    quantity=Decimal("3"),
                    unit_price=Decimal("143.33"),
                    amount=Decimal("430.00"),
                )
            ],
            subtotal=Decimal("430.00"),
            tax_amount=Decimal("0"),
            total=Decimal("430.00"),
        )
        assert "V2_LINE_MATH" not in ids(validate(record, today=TODAY))

    def test_multiple_bad_lines_each_reported(self):
        record = make_record(
            line_items=[
                LineItem(description="a", quantity=Decimal("1"), unit_price=Decimal("1.00"), amount=Decimal("9.00")),
                LineItem(description="b", quantity=Decimal("1"), unit_price=Decimal("1.00"), amount=Decimal("9.00")),
            ],
            subtotal=Decimal("18.00"),
            tax_amount=Decimal("0"),
            total=Decimal("18.00"),
        )
        assert ids(validate(record, today=TODAY)).count("V2_LINE_MATH") == 2


class TestV3Total:
    def test_fires_when_total_does_not_reconcile(self):
        record = make_record(total=Decimal("1300.00"))
        assert "V3_TOTAL" in ids(validate(record, today=TODAY))

    def test_message_shows_all_three_numbers(self):
        message = message_for(validate(make_record(total=Decimal("1300.00")), today=TODAY), "V3_TOTAL")
        assert "1,140.00" in message
        assert "91.20" in message
        assert "1,231.20" in message
        assert "1,300.00" in message

    def test_zero_tax_reconciles(self):
        record = make_record(tax_amount=Decimal("0"), total=Decimal("1140.00"))
        assert "V3_TOTAL" not in ids(validate(record, today=TODAY))

    @pytest.mark.parametrize(
        ("total", "should_fire"),
        [("1231.20", False), ("1231.22", False), ("1231.23", True), ("1231.18", False), ("1231.17", True)],
    )
    def test_tolerance_boundary(self, total: str, should_fire: bool):
        record = make_record(total=Decimal(total))
        assert ("V3_TOTAL" in ids(validate(record, today=TODAY))) is should_fire

    def test_the_path_c_fiat_state_passes_validation(self):
        """The exact record a fiat repair produces must validate cleanly.

        This is why FR-4.9 has to exist: arithmetic alone cannot tell this
        apart from a correct invoice.
        """
        record = make_record(
            line_items=lines_from(["90.00", "120.00", "500.00", "340.00"]),
            subtotal=Decimal("1050.00"),
            tax_amount=Decimal("91.20"),
            total=Decimal("1141.20"),
        )
        assert validate(record, today=TODAY).violations == []


class TestV4TaxPlausibility:
    def test_fires_above_the_ceiling(self):
        record = make_record(tax_amount=Decimal("500.00"), total=Decimal("1640.00"))
        outcome = validate(record, today=TODAY)
        assert "V4_TAX_PLAUSIBILITY" in ids(outcome)
        violation = next(v for v in outcome.violations if v.check_id == "V4_TAX_PLAUSIBILITY")
        assert violation.severity == "WARNING"

    def test_message_names_the_swap_signature(self):
        record = make_record(tax_amount=Decimal("500.00"), total=Decimal("1640.00"))
        message = message_for(validate(record, today=TODAY), "V4_TAX_PLAUSIBILITY")
        assert "tax/total swap" in message
        assert "43.9%" in message

    def test_negative_tax_is_reported_distinctly(self):
        record = make_record(tax_amount=Decimal("-91.20"), total=Decimal("1048.80"))
        message = message_for(validate(record, today=TODAY), "V4_TAX_PLAUSIBILITY")
        assert "negative tax" in message

    def test_zero_tax_is_plausible(self):
        record = make_record(tax_amount=Decimal("0"), total=Decimal("1140.00"))
        assert "V4_TAX_PLAUSIBILITY" not in ids(validate(record, today=TODAY))

    def test_exactly_at_the_ceiling_passes(self):
        record = make_record(tax_amount=Decimal("342.00"), total=Decimal("1482.00"))
        assert "V4_TAX_PLAUSIBILITY" not in ids(validate(record, today=TODAY))

    def test_zero_subtotal_skips_and_does_not_divide_by_zero(self):
        record = make_record(
            line_items=lines_from(["0.00"]),
            subtotal=Decimal("0"),
            tax_amount=Decimal("0"),
            total=Decimal("0"),
        )
        outcome = validate(record, today=TODAY)
        assert "V4_TAX_PLAUSIBILITY" not in ids(outcome)
        assert outcome.skips["V4_TAX_PLAUSIBILITY"] == 1

    def test_configurable_ceiling(self):
        record = make_record(tax_amount=Decimal("114.00"), total=Decimal("1254.00"))
        strict = ValidationConfig(tax_rate_max=Decimal("0.05"))
        assert "V4_TAX_PLAUSIBILITY" in ids(validate(record, cfg=strict, today=TODAY))


class TestV5Dates:
    def test_issue_after_due_fires(self):
        record = make_record(invoice_date=date(2026, 5, 1), due_date=date(2026, 4, 1))
        outcome = validate(record, today=TODAY)
        assert "V5_DATES" in ids(outcome)
        assert "swapped" in message_for(outcome, "V5_DATES")

    def test_message_reports_the_gap(self):
        record = make_record(invoice_date=date(2026, 5, 1), due_date=date(2026, 4, 1))
        assert "30 day(s)" in message_for(validate(record, today=TODAY), "V5_DATES")

    def test_same_day_is_allowed(self):
        record = make_record(invoice_date=date(2026, 4, 1), due_date=date(2026, 4, 1))
        assert "V5_DATES" not in ids(validate(record, today=TODAY))

    def test_absent_due_date_skips_that_half(self):
        record = make_record(due_date=None)
        outcome = validate(record, today=TODAY)
        assert "V5_DATES" not in ids(outcome)
        assert outcome.skips["V5_DATES"] == 1

    def test_date_before_the_window_fires(self):
        record = make_record(invoice_date=date(1999, 1, 1), due_date=date(1999, 2, 1))
        assert "year was probably misread" in message_for(validate(record, today=TODAY), "V5_DATES")

    def test_date_too_far_in_the_future_fires(self):
        far = TODAY + timedelta(days=90)
        record = make_record(invoice_date=far, due_date=far + timedelta(days=30))
        assert "in the future" in message_for(validate(record, today=TODAY), "V5_DATES")

    def test_exactly_at_the_future_boundary_passes(self):
        edge = TODAY + timedelta(days=30)
        record = make_record(invoice_date=edge, due_date=edge + timedelta(days=30))
        assert "V5_DATES" not in ids(validate(record, today=TODAY))

    def test_one_day_past_the_boundary_fires(self):
        edge = TODAY + timedelta(days=31)
        record = make_record(invoice_date=edge, due_date=edge + timedelta(days=30))
        assert "V5_DATES" in ids(validate(record, today=TODAY))

    def test_exactly_at_date_min_passes(self):
        record = make_record(invoice_date=date(2000, 1, 1), due_date=date(2000, 2, 1))
        assert "V5_DATES" not in ids(validate(record, today=TODAY))

    def test_both_date_failures_can_fire_together(self):
        record = make_record(invoice_date=date(1998, 5, 1), due_date=date(1998, 4, 1))
        assert ids(validate(record, today=TODAY)).count("V5_DATES") == 2


class TestV6Format:
    def test_invalid_currency_fires(self):
        record = make_record(currency="XYZ")
        outcome = validate(record, today=TODAY)
        assert "V6_FORMAT" in ids(outcome)
        assert "ISO 4217" in message_for(outcome, "V6_FORMAT")

    @pytest.mark.parametrize("code", ["USD", "EUR", "GBP", "JPY", "INR", "AED"])
    def test_valid_currencies_pass(self, code: str):
        assert "V6_FORMAT" not in ids(validate(make_record(currency=code), today=TODAY))

    def test_unexplained_negative_line_fires(self):
        record = make_record(
            line_items=[LineItem(description="Consulting work", amount=Decimal("-90.00"))],
            subtotal=Decimal("-90.00"),
            tax_amount=Decimal("0"),
            total=Decimal("-90.00"),
        )
        outcome = validate(record, today=TODAY)
        assert "V6_FORMAT" in ids(outcome)

    @pytest.mark.parametrize("keyword", sorted(CREDIT_KEYWORDS))
    def test_every_credit_keyword_permits_a_negative(self, keyword: str):
        record = make_record(
            line_items=[
                LineItem(description="Consulting", amount=Decimal("1200.00")),
                LineItem(description=f"Applied {keyword}", amount=Decimal("-60.00")),
            ],
            subtotal=Decimal("1140.00"),
            tax_amount=Decimal("0"),
            total=Decimal("1140.00"),
        )
        assert "V6_FORMAT" not in ids(validate(record, today=TODAY))

    def test_credit_keyword_matching_is_case_insensitive(self):
        record = make_record(
            line_items=[
                LineItem(description="Consulting", amount=Decimal("1200.00")),
                LineItem(description="LOYALTY DISCOUNT", amount=Decimal("-60.00")),
            ],
            subtotal=Decimal("1140.00"),
            tax_amount=Decimal("0"),
            total=Decimal("1140.00"),
        )
        assert "V6_FORMAT" not in ids(validate(record, today=TODAY))

    @pytest.mark.parametrize("field", ["subtotal", "tax_amount", "total"])
    def test_negative_aggregates_fire(self, field: str):
        record = make_record(**{field: Decimal("-1.00")})
        messages = [
            v.message for v in validate(record, today=TODAY).violations if v.check_id == "V6_FORMAT"
        ]
        assert any("negative" in m for m in messages)

    def test_zero_amounts_are_allowed(self):
        record = make_record(
            line_items=[
                LineItem(description="Included item", amount=Decimal("0.00")),
                LineItem(description="Consulting", amount=Decimal("1140.00")),
            ]
        )
        assert "V6_FORMAT" not in ids(validate(record, today=TODAY))


class TestV7Duplicate:
    def test_fires_on_a_repeat(self, clean_record):
        key = duplicate_key(clean_record.vendor_name, clean_record.invoice_number)
        outcome = validate(clean_record, frozenset({key}), today=TODAY)
        assert "V7_DUPLICATE" in ids(outcome)
        assert next(v for v in outcome.violations if v.check_id == "V7_DUPLICATE").severity == "WARNING"

    def test_message_names_both_parts(self, clean_record):
        key = duplicate_key(clean_record.vendor_name, clean_record.invoice_number)
        message = message_for(validate(clean_record, frozenset({key}), today=TODAY), "V7_DUPLICATE")
        assert "NW-4471" in message
        assert "Northwind Consulting" in message

    def test_vendor_case_and_spacing_do_not_defeat_it(self, clean_record):
        key = duplicate_key("  NORTHWIND   CONSULTING ", "nw-4471")
        assert "V7_DUPLICATE" in ids(validate(clean_record, frozenset({key}), today=TODAY))

    def test_different_invoice_number_is_not_a_duplicate(self, clean_record):
        key = duplicate_key(clean_record.vendor_name, "OTHER-1")
        assert "V7_DUPLICATE" not in ids(validate(clean_record, frozenset({key}), today=TODAY))

    def test_different_vendor_is_not_a_duplicate(self, clean_record):
        key = duplicate_key("Acme Supplies", clean_record.invoice_number)
        assert "V7_DUPLICATE" not in ids(validate(clean_record, frozenset({key}), today=TODAY))


class TestMultipleViolations:
    def test_independent_checks_all_fire(self):
        record = make_record(
            line_items=lines_from(["100.00"]),
            subtotal=Decimal("1140.00"),
            tax_amount=Decimal("900.00"),
            total=Decimal("5000.00"),
            currency="ZZZ",
            invoice_date=date(2026, 5, 1),
            due_date=date(2026, 4, 1),
        )
        fired = set(ids(validate(record, today=TODAY)))
        assert {"V1_LINE_SUM", "V3_TOTAL", "V4_TAX_PLAUSIBILITY", "V5_DATES", "V6_FORMAT"} <= fired

    def test_errors_and_warnings_are_partitioned(self):
        record = make_record(tax_amount=Decimal("900.00"), total=Decimal("2040.00"))
        outcome = validate(record, today=TODAY)
        assert all(v.severity == "ERROR" for v in outcome.errors)
        assert all(v.severity == "WARNING" for v in outcome.warnings)
        assert len(outcome.errors) + len(outcome.warnings) == len(outcome.violations)

    def test_has_errors_reflects_only_errors(self):
        warning_only = make_record(tax_amount=Decimal("500.00"), total=Decimal("1640.00"))
        outcome = validate(warning_only, today=TODAY)
        assert outcome.warnings
        assert not outcome.has_errors


class TestHelpers:
    @pytest.mark.parametrize(
        ("a", "b", "expected"),
        [
            ("1140.00", "1410.00", True),
            ("1050.00", "1500.00", True),
            ("1140.00", "1140.00", False),  # identical
            ("1000.00", "1234.00", False),
            ("9.00", "90.00", False),  # differing digit counts after strip
        ],
    )
    def test_transposition_detection(self, a: str, b: str, expected: bool):
        assert looks_like_transposition(Decimal(a), Decimal(b)) is expected

    def test_fmt_uses_thousands_separators(self):
        assert fmt(Decimal("1140")) == "1,140.00"
        assert fmt(Decimal("1234567.891")) == "1,234,567.89"


class TestNoFloatsInValidation:
    """NFR-2: the validator must never introduce a float."""

    def test_tolerance_comparisons_stay_decimal(self, clean_record):
        cfg = ValidationConfig()
        assert isinstance(cfg.amount_tolerance, Decimal)
        assert isinstance(cfg.tax_rate_max, Decimal)

    def test_a_float_tolerance_cannot_be_configured(self):
        with pytest.raises(Exception):
            ValidationConfig(amount_tolerance=0.02)  # type: ignore[arg-type]
