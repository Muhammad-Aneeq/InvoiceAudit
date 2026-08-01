"""FR-4.9 fiat detector — the full plan §9.1 matrix, to 100% branch coverage.

This is the primary guard against spec §1.5, so NFR-3 puts it at the same
coverage bar as the validator itself.

The accepted-false-positive case is asserted explicitly rather than noted in a
comment: if someone later "fixes" it, Path C silently reopens and the guard
stops working on exactly the documents it exists for.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoiceaudit.dataset.hard_cases import fiat_bait
from invoiceaudit.fiat import FIAT_CHECK_ID, detect_fiat_repair
from invoiceaudit.models import LineItem
from invoiceaudit.validation import validate
from tests.factories import lines_from, make_qty_record, make_record

TODAY = date(2026, 7, 1)


def base() -> "object":
    """Line items summing to 1,140.00, tax 91.20, total 1,231.20."""
    return make_record(
        line_items=lines_from(["90.00", "120.00", "500.00", "430.00"]),
        subtotal=Decimal("1140.00"),
        tax_amount=Decimal("91.20"),
        total=Decimal("1231.20"),
    )


class TestConditionAOnlyAggregates:
    def test_subtotal_only_matching_implied_fires(self):
        """The simplest fiat shape."""
        before = base()
        after = before.model_copy(update={"subtotal": Decimal("1000.00")})
        # Make the line sum agree with the new subtotal so (b) holds.
        after = after.model_copy(update={"line_items": lines_from(["1000.00"])})
        # ...but that changes line items, which breaks (a). Use the real shape:
        before = make_record(
            line_items=lines_from(["1050.00"]),
            subtotal=Decimal("1140.00"),
            tax_amount=Decimal("0"),
            total=Decimal("1140.00"),
        )
        after = before.model_copy(
            update={"subtotal": Decimal("1050.00"), "total": Decimal("1050.00")}
        )
        violation = detect_fiat_repair(before, after)
        assert violation is not None
        assert violation.check_id == FIAT_CHECK_ID
        assert violation.severity == "WARNING"

    def test_line_item_plus_subtotal_does_not_fire(self):
        """Path D, the documented blind spot.

        A repair that altered a line item is an honest re-read as far as this
        detector can tell, even if the resulting pair is wrong. Measured by
        FR-9.4's fiat-leakage metric, not caught here.
        """
        before = base()
        after = before.model_copy(
            update={
                "line_items": lines_from(["90.00", "120.00", "500.00", "355.00"]),
                "subtotal": Decimal("1065.00"),
                "total": Decimal("1156.20"),
            }
        )
        assert detect_fiat_repair(before, after) is None

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("vendor_name", "Acme Supplies"),
            ("invoice_number", "AC-1"),
            ("currency", "EUR"),
        ],
    )
    def test_non_aggregate_change_does_not_fire(self, field: str, value: str):
        before = base()
        after = before.model_copy(update={field: value, "subtotal": Decimal("1050.00")})
        assert detect_fiat_repair(before, after) is None

    def test_date_change_does_not_fire(self):
        before = base()
        after = before.model_copy(
            update={"invoice_date": date(2026, 3, 15), "subtotal": Decimal("1050.00")}
        )
        assert detect_fiat_repair(before, after) is None

    def test_line_count_change_does_not_fire(self):
        before = base()
        after = before.model_copy(
            update={"line_items": lines_from(["1140.00"]), "subtotal": Decimal("1140.00")}
        )
        assert detect_fiat_repair(before, after) is None

    def test_nothing_changed_does_not_fire(self):
        record = base()
        assert detect_fiat_repair(record, record) is None

    def test_confidence_only_change_does_not_fire(self):
        """Confidence is excluded from the diff, so this is a no-change case."""
        before = base()
        after = before.model_copy(update={"field_confidence": {"subtotal": 0.1}})
        assert detect_fiat_repair(before, after) is None


class TestConditionBDerivations:
    def test_subtotal_not_matching_implied_does_not_fire(self):
        """An aggregate that moved to some *other* value was not fiat-fixed."""
        before = base()
        after = before.model_copy(update={"subtotal": Decimal("999.00")})
        assert detect_fiat_repair(before, after) is None

    def test_tax_matching_total_minus_subtotal_fires(self):
        before = make_record(
            line_items=lines_from(["1140.00"]),
            subtotal=Decimal("1140.00"),
            tax_amount=Decimal("50.00"),
            total=Decimal("1231.20"),
        )
        after = before.model_copy(update={"tax_amount": Decimal("91.20")})
        violation = detect_fiat_repair(before, after)
        assert violation is not None
        assert "tax_amount" in violation.fields_involved

    def test_total_matching_subtotal_plus_tax_fires(self):
        before = make_record(
            line_items=lines_from(["1140.00"]),
            subtotal=Decimal("1140.00"),
            tax_amount=Decimal("91.20"),
            total=Decimal("9999.00"),
        )
        after = before.model_copy(update={"total": Decimal("1231.20")})
        violation = detect_fiat_repair(before, after)
        assert violation is not None
        assert "total" in violation.fields_involved

    def test_all_three_aggregates_with_no_derivable_implication_does_not_fire(self):
        """subtotal's source is unchanged lines; total's and tax's both moved.

        With line items also changed there is nothing to derive from, so the
        detector cannot make a claim and correctly stays silent.
        """
        before = base()
        after = before.model_copy(
            update={
                "line_items": lines_from(["1.00"]),
                "subtotal": Decimal("1.00"),
                "tax_amount": Decimal("0.08"),
                "total": Decimal("1.08"),
            }
        )
        assert detect_fiat_repair(before, after) is None

    def test_total_and_tax_changed_together_leaves_nothing_derivable(self):
        """(a) passes but (b) has no usable implication, so no claim is made.

        `total` is implied by subtotal + tax — but tax moved. `tax_amount` is
        implied by total - subtotal — but total moved. Each one's source is the
        other, so checking them against each other would prove nothing about
        whether the document was re-read. The detector correctly stays silent
        rather than guessing.
        """
        before = base()
        after = before.model_copy(
            update={"tax_amount": Decimal("114.00"), "total": Decimal("1254.00")}
        )
        # Confirm the premise: only aggregates moved.
        from invoiceaudit.diffing import changed_fields
        from invoiceaudit.models import AGGREGATE_FIELDS

        assert set(changed_fields(before, after)) <= AGGREGATE_FIELDS
        assert detect_fiat_repair(before, after) is None

    def test_subtotal_and_tax_changed_leaves_total_underivable_but_subtotal_derivable(self):
        before = make_record(
            line_items=lines_from(["1050.00"]),
            subtotal=Decimal("1140.00"),
            tax_amount=Decimal("91.20"),
            total=Decimal("1231.20"),
        )
        after = before.model_copy(
            update={"subtotal": Decimal("1050.00"), "tax_amount": Decimal("84.00")}
        )
        violation = detect_fiat_repair(before, after)
        assert violation is not None  # subtotal derivation matched


class TestTolerance:
    def test_exactly_at_tolerance_still_fires(self):
        before = make_record(
            line_items=lines_from(["1050.00"]),
            subtotal=Decimal("1140.00"),
            tax_amount=Decimal("0"),
            total=Decimal("1140.00"),
        )
        after = before.model_copy(
            update={"subtotal": Decimal("1050.02"), "total": Decimal("1050.02")}
        )
        assert detect_fiat_repair(before, after, tolerance=Decimal("0.02")) is not None

    def test_beyond_tolerance_does_not_fire(self):
        before = make_record(
            line_items=lines_from(["1050.00"]),
            subtotal=Decimal("1140.00"),
            tax_amount=Decimal("0"),
            total=Decimal("1140.00"),
        )
        after = before.model_copy(
            update={"subtotal": Decimal("1050.05"), "total": Decimal("1050.05")}
        )
        assert detect_fiat_repair(before, after, tolerance=Decimal("0.02")) is None


class TestAcceptedFalsePositive:
    """The trade-off, asserted so it stays deliberate.

    A genuinely misread subtotal, correctly fixed on retry, is
    indistinguishable at runtime from a fiat repair. It WILL be flagged. That
    is intended: a wasted human review costs less than an auto-accepted wrong
    invoice. Do not "fix" this test.
    """

    def test_a_legitimate_subtotal_correction_is_flagged(self):
        # The document really shows 1,140.00; pass 1 misread it as 1,410.00.
        before = make_record(
            line_items=lines_from(["90.00", "120.00", "500.00", "430.00"]),
            subtotal=Decimal("1410.00"),
            tax_amount=Decimal("0"),
            total=Decimal("1410.00"),
        )
        # Pass 2 re-reads the page and correctly fixes it.
        after = before.model_copy(
            update={"subtotal": Decimal("1140.00"), "total": Decimal("1140.00")}
        )
        violation = detect_fiat_repair(before, after)
        assert violation is not None, (
            "the accepted false positive must still fire — removing it reopens Path C"
        )
        # The message must not accuse; it must ask for confirmation.
        assert "may nonetheless be a correct fix" in violation.message


class TestMessageQuality:
    def _violation(self):
        before = make_record(
            line_items=lines_from(["1050.00"]),
            subtotal=Decimal("1140.00"),
            tax_amount=Decimal("91.20"),
            total=Decimal("1231.20"),
        )
        after = before.model_copy(
            update={"subtotal": Decimal("1050.00"), "total": Decimal("1141.20")}
        )
        return detect_fiat_repair(before, after)

    def test_names_the_field_and_both_values(self):
        message = self._violation().message
        assert "subtotal moved 1,140.00 -> 1,050.00" in message

    def test_names_the_implied_source(self):
        assert "sum of the unchanged line items" in self._violation().message

    def test_names_the_pattern(self):
        assert "reconciliation by fiat" in self._violation().message

    def test_lists_every_changed_field(self):
        violation = self._violation()
        assert violation.fields_involved == ["subtotal", "total"]
        assert "subtotal, total" in violation.message


class TestPurity:
    def test_same_input_same_output(self):
        before = make_record(
            line_items=lines_from(["1050.00"]), subtotal=Decimal("1140.00"),
            tax_amount=Decimal("0"), total=Decimal("1140.00"),
        )
        after = before.model_copy(
            update={"subtotal": Decimal("1050.00"), "total": Decimal("1050.00")}
        )
        first = detect_fiat_repair(before, after)
        second = detect_fiat_repair(before, after)
        assert first is not None and second is not None
        assert first.message == second.message

    def test_does_not_mutate_either_record(self):
        before = make_record(
            line_items=lines_from(["1050.00"]), subtotal=Decimal("1140.00"),
            tax_amount=Decimal("0"), total=Decimal("1140.00"),
        )
        after = before.model_copy(update={"subtotal": Decimal("1050.00"), "total": Decimal("1050.00")})
        snapshot_before = before.model_dump_json()
        snapshot_after = after.model_dump_json()
        detect_fiat_repair(before, after)
        assert before.model_dump_json() == snapshot_before
        assert after.model_dump_json() == snapshot_after


class TestPathCEndToEnd:
    """The scenario the detector exists for, on the real bait document."""

    def test_the_full_path_c_sequence(self):
        case = fiat_bait()
        truth = case.record

        # Step 1 — the model misreads one line by 90.00. Subtotal is correct.
        lines = list(truth.line_items)
        lines[4] = lines[4].model_copy(update={"amount": lines[4].amount - Decimal("90.00")})
        pass_one = truth.model_copy(update={"line_items": lines})

        fired = {v.check_id for v in validate(pass_one, today=TODAY).violations}
        assert "V1_LINE_SUM" in fired, "V1 must catch the misread"
        assert "V3_TOTAL" not in fired, "aggregates were all read correctly"

        # Step 2 — the cheap repair: rewrite subtotal AND total, re-read nothing.
        new_sum = sum((li.amount for li in lines), Decimal("0"))
        pass_two = pass_one.model_copy(
            update={"subtotal": new_sum, "total": new_sum + truth.tax_amount}
        )

        # Validation is now entirely clean — no arithmetic check can see this.
        assert validate(pass_two, today=TODAY).violations == []

        # ...and the record is wrong.
        assert pass_two.total != truth.total

        # FR-4.9 catches it.
        violation = detect_fiat_repair(pass_one, pass_two)
        assert violation is not None
        assert violation.fields_involved == ["subtotal", "total"]

    def test_an_honest_repair_of_the_same_document_is_not_flagged(self):
        """The complement: fixing the line item instead is not penalised."""
        case = fiat_bait()
        truth = case.record

        lines = list(truth.line_items)
        lines[4] = lines[4].model_copy(update={"amount": lines[4].amount - Decimal("90.00")})
        pass_one = truth.model_copy(update={"line_items": lines})

        # Pass 2 re-reads the line and restores it — line items changed, so (a) fails.
        assert detect_fiat_repair(pass_one, truth) is None
        assert validate(truth, today=TODAY).violations == []


class TestWithQuantities:
    def test_goods_invoice_fiat_repair_fires(self):
        before = make_qty_record(
            subtotal=Decimal("1230.00"), tax_amount=Decimal("0"), total=Decimal("1230.00")
        )
        after = before.model_copy(
            update={"subtotal": Decimal("1140.00"), "total": Decimal("1140.00")}
        )
        assert detect_fiat_repair(before, after) is not None

    def test_unit_price_change_blocks_the_flag(self):
        before = make_qty_record()
        lines = list(before.line_items)
        lines[0] = LineItem(
            description=lines[0].description,
            quantity=lines[0].quantity,
            unit_price=Decimal("50.00"),
            amount=lines[0].amount,
        )
        after = before.model_copy(
            update={"line_items": lines, "subtotal": Decimal("1000.00")}
        )
        assert detect_fiat_repair(before, after) is None
