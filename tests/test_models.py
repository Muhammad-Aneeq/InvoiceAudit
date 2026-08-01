"""Domain model tests — spec §4, NFR-2."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from invoiceaudit.models import (
    AGGREGATE_FIELDS,
    InvoiceRecord,
    LineItem,
    PipelineResult,
    RepairAttempt,
)
from tests.conftest import make_record


class TestLineItem:
    def test_quantity_and_unit_price_are_optional(self):
        """FR-3.1: a services invoice shows description + amount only."""
        item = LineItem(description="Consulting", amount=Decimal("500.00"))
        assert item.quantity is None
        assert item.unit_price is None

    def test_absent_is_distinguishable_from_zero(self):
        """The distinction V2's skip logic depends on."""
        absent = LineItem(description="x", amount=Decimal("1"))
        zero = LineItem(description="x", quantity=Decimal("0"), amount=Decimal("1"))
        assert absent.quantity is None
        assert zero.quantity == Decimal("0")
        assert absent.quantity != zero.quantity

    def test_amount_is_required(self):
        with pytest.raises(ValidationError):
            LineItem(description="x")

    def test_rejects_unknown_fields(self):
        with pytest.raises(ValidationError):
            LineItem(description="x", amount=Decimal("1"), sneaky="value")


class TestInvoiceRecord:
    def test_canonical_record_is_valid(self, clean_record: InvoiceRecord):
        assert clean_record.subtotal == Decimal("1140.00")
        assert clean_record.total == Decimal("1231.20")
        assert len(clean_record.line_items) == 4

    def test_line_items_must_be_non_empty(self):
        with pytest.raises(ValidationError):
            make_record(line_items=[])

    def test_currency_is_normalized_to_upper(self):
        assert make_record(currency=" usd ").currency == "USD"

    def test_invalid_currency_is_accepted_but_flagged(self):
        """A bad currency must reach V6 as a routable violation.

        If the model raised here, the whole record would be lost to a parse
        error instead of producing a REVIEW with a specific reason.
        """
        record = make_record(currency="XYZ")
        assert record.currency == "XYZ"
        assert record.currency_is_valid is False

    def test_valid_currency_passes_the_check(self, clean_record: InvoiceRecord):
        assert clean_record.currency_is_valid is True

    def test_due_date_may_be_absent(self):
        assert make_record(due_date=None).due_date is None


class TestMoneySerialization:
    """NFR-2 at the JSON boundary.

    A float-serialized total in the ERP-ready output would undo the trust
    argument at the last step, so this is a hard requirement rather than a
    formatting preference.
    """

    def test_decimals_serialize_as_json_strings(self, clean_record: InvoiceRecord):
        payload = json.loads(clean_record.model_dump_json())
        assert payload["subtotal"] == "1140.00"
        assert payload["total"] == "1231.20"
        assert isinstance(payload["subtotal"], str)
        assert isinstance(payload["line_items"][0]["amount"], str)

    def test_no_float_survives_a_json_round_trip(self, clean_record: InvoiceRecord):
        """The float guard, at model level (full-pipeline version in test_nfr2)."""
        payload = json.loads(clean_record.model_dump_json())
        money_paths = [
            payload["subtotal"],
            payload["tax_amount"],
            payload["total"],
            *[li["amount"] for li in payload["line_items"]],
        ]
        assert not any(isinstance(v, float) for v in money_paths)

    def test_python_side_stays_decimal(self, clean_record: InvoiceRecord):
        dumped = clean_record.model_dump()
        assert isinstance(dumped["subtotal"], Decimal)

    def test_round_trip_preserves_exact_value(self, clean_record: InvoiceRecord):
        restored = InvoiceRecord.model_validate_json(clean_record.model_dump_json())
        assert restored.total == clean_record.total
        assert restored == clean_record

    def test_trailing_zeros_are_preserved(self):
        """1140.00 must not become 1140 — scale carries meaning in money."""
        payload = json.loads(make_record(subtotal=Decimal("1140.00")).model_dump_json())
        assert payload["subtotal"] == "1140.00"


class TestAggregateFields:
    def test_aggregate_set_is_exactly_the_three_fr_49_fields(self):
        """A divergence here would silently break FR-4.9 condition (a)."""
        assert AGGREGATE_FIELDS == {"subtotal", "tax_amount", "total"}

    def test_aggregates_are_real_record_fields(self):
        assert AGGREGATE_FIELDS <= set(InvoiceRecord.model_fields)


class TestPipelineResult:
    def _result(self, **overrides) -> PipelineResult:
        data = {
            "source_file": "inv.pdf",
            "record": make_record(),
            "decision": "AUTO_ACCEPT",
        }
        data.update(overrides)
        return PipelineResult(**data)

    def test_defaults_are_sane(self):
        result = self._result()
        assert result.iterations_used == 0
        assert result.repair_outcome == "not_needed"
        assert result.attempts == []

    def test_suspect_fiat_is_false_with_no_attempts(self):
        assert self._result().suspect_fiat is False

    def test_suspect_fiat_reflects_any_attempt(self):
        result = self._result(
            attempts=[
                RepairAttempt(iteration=0, record=make_record()),
                RepairAttempt(iteration=1, record=make_record(), suspect_fiat=True),
                RepairAttempt(iteration=2, record=make_record()),
            ]
        )
        # Must be True even though the LAST attempt did not itself trip the
        # detector — FR-4.9 requires the flag persist once fired.
        assert result.suspect_fiat is True

    def test_record_may_be_none_on_extraction_failure(self):
        result = self._result(record=None, decision="REVIEW", repair_outcome="extraction_failed")
        assert result.record is None

    def test_cost_serializes_as_string(self):
        result = self._result(estimated_cost_usd=Decimal("0.0138"))
        assert json.loads(result.model_dump_json())["estimated_cost_usd"] == "0.0138"


class TestRepairAttempt:
    def test_iteration_zero_has_no_changed_fields(self):
        attempt = RepairAttempt(iteration=0, record=make_record())
        assert attempt.fields_changed == []
        assert attempt.suspect_fiat is False

    def test_failed_parse_is_representable(self):
        attempt = RepairAttempt(iteration=1, record=None)
        assert attempt.record is None

    def test_dates_serialize_as_iso(self):
        record = make_record(invoice_date=date(2026, 3, 14))
        assert json.loads(record.model_dump_json())["invoice_date"] == "2026-03-14"
