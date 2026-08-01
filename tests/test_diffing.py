"""Field diffing — the prerequisite for FR-4.9 condition (a) and FR-4.3.

A spurious path in the changed set silently disables the fiat detector, so the
exclusions here (confidence, sub-tolerance money wobble) are load-bearing.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoiceaudit.diffing import LINE_COUNT_PATH, changed_fields, touches_line_items
from invoiceaudit.models import AGGREGATE_FIELDS, LineItem
from tests.factories import lines_from, make_qty_record, make_record


class TestNoChange:
    def test_identical_records_have_no_changes(self, clean_record):
        assert changed_fields(clean_record, clean_record) == []

    def test_equal_but_distinct_records_have_no_changes(self):
        assert changed_fields(make_record(), make_record()) == []

    def test_confidence_change_alone_is_not_a_change(self):
        """Load-bearing exclusion.

        The model reports slightly different confidence on nearly every pass.
        If that counted, FR-4.9 condition (a) would fail on every repair and
        the fiat detector would never fire.
        """
        before = make_record(field_confidence={"subtotal": 0.99})
        after = make_record(field_confidence={"subtotal": 0.42})
        assert changed_fields(before, after) == []

    def test_empty_confidence_versus_populated_is_not_a_change(self):
        assert changed_fields(make_record(field_confidence={}), make_record()) == []


class TestScalarFields:
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("vendor_name", "Acme Supplies"),
            ("invoice_number", "AC-9999"),
            ("currency", "EUR"),
        ],
    )
    def test_scalar_change_is_reported(self, field: str, value: str):
        assert changed_fields(make_record(), make_record(**{field: value})) == [field]

    def test_invoice_date_change(self):
        after = make_record(invoice_date=date(2026, 3, 15))
        assert changed_fields(make_record(), after) == ["invoice_date"]

    def test_due_date_becoming_absent_is_a_change(self):
        assert changed_fields(make_record(), make_record(due_date=None)) == ["due_date"]

    def test_due_date_appearing_is_a_change(self):
        before = make_record(due_date=None)
        assert changed_fields(before, make_record()) == ["due_date"]


class TestAggregateFields:
    @pytest.mark.parametrize("field", sorted(AGGREGATE_FIELDS))
    def test_each_aggregate_change_is_reported(self, field: str):
        after = make_record(**{field: Decimal("9999.00")})
        assert changed_fields(make_record(), after) == [field]

    def test_the_path_c_change_set_is_exactly_two_aggregates(self):
        """The fiat repair from spec §1.5: subtotal and total moved, nothing else."""
        before = make_record(
            line_items=lines_from(["90.00", "120.00", "500.00", "340.00"]),
            subtotal=Decimal("1140.00"),
            tax_amount=Decimal("91.20"),
            total=Decimal("1231.20"),
        )
        after = before.model_copy(
            update={"subtotal": Decimal("1050.00"), "total": Decimal("1141.20")}
        )
        changed = changed_fields(before, after)
        assert changed == ["subtotal", "total"]
        # Condition (a) of FR-4.9 must hold on exactly this set.
        assert set(changed) <= AGGREGATE_FIELDS


class TestMoneyTolerance:
    def test_sub_tolerance_wobble_is_not_a_change(self):
        """Otherwise a no-op repair looks like progress and burns the budget."""
        after = make_record(subtotal=Decimal("1140.01"))
        assert changed_fields(make_record(), after, tolerance=Decimal("0.02")) == []

    def test_exactly_at_tolerance_is_not_a_change(self):
        after = make_record(subtotal=Decimal("1140.02"))
        assert changed_fields(make_record(), after, tolerance=Decimal("0.02")) == []

    def test_just_over_tolerance_is_a_change(self):
        after = make_record(subtotal=Decimal("1140.03"))
        assert changed_fields(make_record(), after, tolerance=Decimal("0.02")) == ["subtotal"]

    def test_zero_tolerance_reports_any_difference(self):
        after = make_record(subtotal=Decimal("1140.01"))
        assert changed_fields(make_record(), after, tolerance=Decimal("0")) == ["subtotal"]

    def test_trailing_zero_difference_is_not_a_change(self):
        """1140.00 and 1140.0 are the same amount despite differing scale."""
        after = make_record(subtotal=Decimal("1140.0"))
        assert changed_fields(make_record(), after) == []


class TestLineItems:
    def test_amount_change_is_indexed(self):
        before = make_record(line_items=lines_from(["90.00", "120.00"]), subtotal=Decimal("210.00"))
        after = before.model_copy(
            update={"line_items": lines_from(["90.00", "999.00"])}
        )
        assert changed_fields(before, after) == ["line_items[1].amount"]

    def test_description_change_is_reported(self):
        before = make_record()
        lines = list(before.line_items)
        lines[0] = LineItem(description="Renamed", amount=lines[0].amount)
        after = before.model_copy(update={"line_items": lines})
        assert changed_fields(before, after) == ["line_items[0].description"]

    def test_added_line_reports_count_not_indices(self):
        before = make_record(line_items=lines_from(["90.00"]), subtotal=Decimal("90.00"))
        after = make_record(line_items=lines_from(["90.00", "120.00"]), subtotal=Decimal("210.00"))
        changed = changed_fields(before, after)
        assert LINE_COUNT_PATH in changed
        assert not any("line_items[" in path for path in changed)

    def test_removed_line_reports_count(self):
        before = make_record(line_items=lines_from(["90.00", "120.00"]), subtotal=Decimal("210.00"))
        after = make_record(line_items=lines_from(["90.00"]), subtotal=Decimal("90.00"))
        assert LINE_COUNT_PATH in changed_fields(before, after)

    def test_quantity_appearing_is_a_change(self):
        """FR-3.1: absent is genuinely different from a number, including zero."""
        before = make_record(line_items=[LineItem(description="x", amount=Decimal("90.00"))])
        after = make_record(
            line_items=[
                LineItem(
                    description="x",
                    quantity=Decimal("2"),
                    unit_price=Decimal("45.00"),
                    amount=Decimal("90.00"),
                )
            ]
        )
        changed = changed_fields(before, after)
        assert "line_items[0].quantity" in changed
        assert "line_items[0].unit_price" in changed

    def test_quantity_disappearing_is_a_change(self):
        before = make_qty_record()
        after = before.model_copy(
            update={
                "line_items": [
                    LineItem(description=li.description, amount=li.amount)
                    for li in before.line_items
                ]
            }
        )
        assert "line_items[0].quantity" in changed_fields(before, after)

    def test_absent_to_zero_is_a_change(self):
        before = make_record(line_items=[LineItem(description="x", amount=Decimal("1.00"))])
        after = make_record(
            line_items=[
                LineItem(description="x", quantity=Decimal("0"), amount=Decimal("1.00"))
            ]
        )
        assert "line_items[0].quantity" in changed_fields(before, after)

    def test_unit_price_change_is_reported(self):
        before = make_qty_record()
        lines = list(before.line_items)
        lines[0] = LineItem(
            description=lines[0].description,
            quantity=lines[0].quantity,
            unit_price=Decimal("99.00"),
            amount=lines[0].amount,
        )
        after = before.model_copy(update={"line_items": lines})
        assert changed_fields(before, after) == ["line_items[0].unit_price"]


class TestOrderingAndStability:
    def test_paths_are_sorted(self):
        before = make_record()
        after = make_record(
            vendor_name="Acme", subtotal=Decimal("1.00"), currency="EUR", total=Decimal("2.00")
        )
        changed = changed_fields(before, after)
        assert changed == sorted(changed)

    def test_result_is_deterministic(self):
        before, after = make_record(), make_record(subtotal=Decimal("5.00"))
        assert changed_fields(before, after) == changed_fields(before, after)

    def test_no_duplicate_paths(self):
        before = make_record()
        after = make_record(subtotal=Decimal("1.00"), total=Decimal("2.00"))
        changed = changed_fields(before, after)
        assert len(changed) == len(set(changed))


class TestTouchesLineItems:
    @pytest.mark.parametrize(
        ("changed", "expected"),
        [
            (["subtotal", "total"], False),
            (["line_items[0].amount"], True),
            ([LINE_COUNT_PATH], True),
            (["line_items[3].description", "subtotal"], True),
            ([], False),
            (["vendor_name"], False),
        ],
    )
    def test_detects_line_item_paths(self, changed, expected: bool):
        assert touches_line_items(changed) is expected

    def test_accepts_a_set(self):
        assert touches_line_items({"line_items[1].amount"}) is True
