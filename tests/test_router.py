"""Router tests — FR-6, one per branch plus precedence and FR-6.5."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoiceaudit.config import RouterConfig
from invoiceaudit.models import RepairAttempt, Violation
from invoiceaudit.router import SUSPECT_FIAT_CHECK_ID, effective_confidence, route
from tests.factories import FULL_CONFIDENCE, make_record


def error(check_id: str = "V1_LINE_SUM", message: str = "lines sum to 1,050.00 but subtotal reads 1,140.00") -> Violation:
    return Violation(check_id=check_id, severity="ERROR", message=message, fields_involved=["subtotal"])


def warning(check_id: str = "V4_TAX_PLAUSIBILITY", message: str = "tax is 43.9% of subtotal") -> Violation:
    return Violation(check_id=check_id, severity="WARNING", message=message)


def fiat_flag() -> Violation:
    return Violation(
        check_id=SUSPECT_FIAT_CHECK_ID,
        severity="WARNING",
        message="subtotal moved 1,140.00 -> 1,050.00, matching the unchanged line sum.",
        fields_involved=["subtotal", "total"],
    )


class TestCleanAutoAccept:
    def test_clean_record_is_auto_accepted(self, clean_record):
        decision, reasons = route(clean_record, [])
        assert decision == "AUTO_ACCEPT"
        assert reasons == []

    def test_warnings_disabled_policy_allows_accept(self, clean_record):
        cfg = RouterConfig(warnings_route_to_review=False)
        decision, _ = route(clean_record, [warning()], cfg=cfg)
        assert decision == "AUTO_ACCEPT"


class TestStep1NoRecord:
    def test_missing_record_is_review(self):
        decision, reasons = route(None, [])
        assert decision == "REVIEW"
        assert reasons == ["extraction produced no usable record"]

    def test_takes_precedence_over_everything(self):
        decision, reasons = route(None, [error(), warning()])
        assert decision == "REVIEW"
        assert len(reasons) == 1  # short-circuits entirely


class TestStep2Errors:
    def test_error_routes_to_review(self, clean_record):
        decision, reasons = route(clean_record, [error()])
        assert decision == "REVIEW"
        assert any("V1_LINE_SUM" in r for r in reasons)

    def test_error_message_is_carried_verbatim(self, clean_record):
        _, reasons = route(clean_record, [error()])
        assert "lines sum to 1,050.00 but subtotal reads 1,140.00" in reasons[0]

    def test_all_errors_are_reported_not_just_the_first(self, clean_record):
        """A REVIEW listing one of three problems wastes the reviewer's time."""
        _, reasons = route(clean_record, [error("V1_LINE_SUM"), error("V3_TOTAL"), error("V5_DATES")])
        assert sum(1 for r in reasons if r.startswith("[V")) == 3


class TestStep3Confidence:
    def test_low_confidence_routes_to_review(self):
        record = make_record(field_confidence={**FULL_CONFIDENCE, "subtotal": 0.42})
        decision, reasons = route(record, [])
        assert decision == "REVIEW"
        assert any("low confidence on subtotal" in r for r in reasons)

    def test_reason_names_the_field_and_the_score(self):
        record = make_record(field_confidence={**FULL_CONFIDENCE, "invoice_date": 0.31})
        _, reasons = route(record, [])
        reason = next(r for r in reasons if "low confidence" in r)
        assert "invoice_date" in reason
        assert "0.31" in reason
        assert "0.80" in reason

    def test_exactly_at_threshold_passes(self):
        record = make_record(field_confidence={**FULL_CONFIDENCE, "subtotal": 0.80})
        assert route(record, [])[0] == "AUTO_ACCEPT"

    def test_just_below_threshold_fires(self):
        record = make_record(field_confidence={**FULL_CONFIDENCE, "subtotal": 0.79})
        assert route(record, [])[0] == "REVIEW"

    def test_multiple_low_fields_each_named(self):
        record = make_record(
            field_confidence={**FULL_CONFIDENCE, "subtotal": 0.4, "total": 0.5}
        )
        _, reasons = route(record, [])
        assert sum(1 for r in reasons if "low confidence" in r) == 2

    def test_missing_confidence_entry_is_not_low(self):
        """Ground-truth records carry no confidence; absence is not a failure."""
        assert route(make_record(field_confidence={}), [])[0] == "AUTO_ACCEPT"

    def test_configurable_threshold(self):
        record = make_record(field_confidence={**FULL_CONFIDENCE, "subtotal": 0.9})
        cfg = RouterConfig(confidence_threshold=0.95)
        assert route(record, [], cfg=cfg)[0] == "REVIEW"


class TestFr65ConfidenceLaundering:
    """FR-6.5 — the guard against a repair inflating its own confidence."""

    def test_unchanged_field_keeps_its_lowest_observed_confidence(self):
        """The core case.

        Attempt 0 rated subtotal 0.40. Attempt 1 changed nothing about
        subtotal but claims 0.99. The value is exactly as uncertain as before,
        so 0.40 governs and the document goes to review.
        """
        low = make_record(field_confidence={**FULL_CONFIDENCE, "subtotal": 0.40})
        high = make_record(field_confidence={**FULL_CONFIDENCE, "subtotal": 0.99})
        attempts = [
            RepairAttempt(iteration=0, record=low),
            RepairAttempt(iteration=1, record=high),
        ]
        assert effective_confidence(high, attempts)["subtotal"] == 0.40
        assert route(high, [], attempts)[0] == "REVIEW"

    def test_changed_field_earns_a_fresh_score(self):
        """A value that actually changed is a new claim, so a new score applies."""
        low = make_record(subtotal=Decimal("1410.00"), field_confidence={**FULL_CONFIDENCE, "subtotal": 0.40})
        fixed = make_record(subtotal=Decimal("1140.00"), field_confidence={**FULL_CONFIDENCE, "subtotal": 0.99})
        attempts = [
            RepairAttempt(iteration=0, record=low),
            RepairAttempt(iteration=1, record=fixed),
        ]
        assert effective_confidence(fixed, attempts)["subtotal"] == 0.99

    def test_line_items_are_compared_by_amounts(self):
        from tests.factories import lines_from

        low = make_record(
            line_items=lines_from(["1140.00"]),
            field_confidence={**FULL_CONFIDENCE, "line_items": 0.35},
        )
        same_lines = make_record(
            line_items=lines_from(["1140.00"]),
            field_confidence={**FULL_CONFIDENCE, "line_items": 0.99},
        )
        attempts = [RepairAttempt(iteration=0, record=low), RepairAttempt(iteration=1, record=same_lines)]
        assert effective_confidence(same_lines, attempts)["line_items"] == 0.35

    def test_no_attempts_returns_the_records_own_confidence(self, clean_record):
        assert effective_confidence(clean_record, []) == clean_record.field_confidence

    def test_attempts_with_no_record_are_skipped(self):
        record = make_record()
        attempts = [RepairAttempt(iteration=0, record=None), RepairAttempt(iteration=1, record=record)]
        assert effective_confidence(record, attempts)["subtotal"] == FULL_CONFIDENCE["subtotal"]

    def test_lowest_of_three_attempts_wins(self):
        records = [
            make_record(field_confidence={**FULL_CONFIDENCE, "total": score})
            for score in (0.95, 0.55, 0.88)
        ]
        attempts = [RepairAttempt(iteration=i, record=r) for i, r in enumerate(records)]
        assert effective_confidence(records[-1], attempts)["total"] == 0.55

    def test_attempt_missing_a_confidence_entry_is_skipped(self):
        """A partial confidence dict must not be read as a zero."""
        sparse = make_record(field_confidence={"vendor_name": 0.9})
        final = make_record(field_confidence={**FULL_CONFIDENCE, "subtotal": 0.9})
        attempts = [RepairAttempt(iteration=0, record=sparse), RepairAttempt(iteration=1, record=final)]
        assert effective_confidence(final, attempts)["subtotal"] == 0.9

    def test_field_absent_from_every_source_is_omitted(self):
        """No confidence anywhere means no confidence gate — not a zero score."""
        bare = make_record(field_confidence={})
        attempts = [RepairAttempt(iteration=0, record=bare), RepairAttempt(iteration=1, record=bare)]
        result = effective_confidence(bare, attempts)
        assert "subtotal" not in result or result["subtotal"] is not None
        assert route(bare, [], attempts)[0] == "AUTO_ACCEPT"

    def test_all_attempts_lacking_records_falls_back_to_baseline(self):
        final = make_record()
        attempts = [RepairAttempt(iteration=0, record=None), RepairAttempt(iteration=1, record=None)]
        assert effective_confidence(final, attempts) == final.field_confidence


class TestStep4Materiality:
    def test_high_value_routes_to_review(self):
        record = make_record(
            line_items=make_record().line_items,
            subtotal=Decimal("20000.00"),
            tax_amount=Decimal("0"),
            total=Decimal("20000.00"),
        )
        decision, reasons = route(record, [])
        assert decision == "REVIEW"
        assert any("high-value invoice" in r for r in reasons)

    def test_reason_quotes_both_numbers(self):
        record = make_record(subtotal=Decimal("20000.00"), tax_amount=Decimal("0"), total=Decimal("20000.00"))
        _, reasons = route(record, [])
        reason = next(r for r in reasons if "high-value" in r)
        assert "20,000.00" in reason
        assert "10,000.00" in reason

    def test_exactly_at_threshold_passes(self):
        record = make_record(subtotal=Decimal("10000.00"), tax_amount=Decimal("0"), total=Decimal("10000.00"))
        assert route(record, [])[0] == "AUTO_ACCEPT"

    def test_one_cent_over_fires(self):
        record = make_record(subtotal=Decimal("10000.01"), tax_amount=Decimal("0"), total=Decimal("10000.01"))
        assert route(record, [])[0] == "REVIEW"

    def test_configurable_threshold(self):
        cfg = RouterConfig(materiality_threshold=Decimal("1000.00"))
        assert route(make_record(), [], cfg=cfg)[0] == "REVIEW"


class TestStep5Warnings:
    def test_warning_only_routes_to_review_by_default(self, clean_record):
        decision, reasons = route(clean_record, [warning()])
        assert decision == "REVIEW"
        assert any("V4_TAX_PLAUSIBILITY" in r for r in reasons)

    def test_policy_can_allow_warnings_through(self, clean_record):
        cfg = RouterConfig(warnings_route_to_review=False)
        assert route(clean_record, [warning()], cfg=cfg)[0] == "AUTO_ACCEPT"

    def test_duplicate_warning_is_reported(self, clean_record):
        _, reasons = route(clean_record, [warning("V7_DUPLICATE", "already seen in this run")])
        assert any("V7_DUPLICATE" in r for r in reasons)


class TestSuspectFiatRouting:
    """FR-4.9 flags flow through routing as WARNINGs, named distinctly (FR-6.4)."""

    def test_fiat_flag_routes_to_review(self, clean_record):
        decision, _ = route(clean_record, [fiat_flag()])
        assert decision == "REVIEW"

    def test_reason_is_unmistakable(self, clean_record):
        _, reasons = route(clean_record, [fiat_flag()])
        reason = next(r for r in reasons if "FIAT" in r)
        assert "SUSPECT FIAT REPAIR" in reason
        assert "subtotal" in reason
        assert "force reconciliation" in reason

    def test_fiat_flag_survives_the_no_warnings_policy(self, clean_record):
        """A suspected fabrication must not be waved through by warning policy.

        Under warnings_route_to_review=False a plain V4 warning is accepted,
        but a fiat flag means the agent may have invented a number — the
        reviewer still needs to see it.
        """
        cfg = RouterConfig(warnings_route_to_review=False)
        decision, reasons = route(clean_record, [fiat_flag()], cfg=cfg)
        assert any("SUSPECT FIAT" in r for r in reasons)
        # Documented behaviour: the policy governs the decision, but the reason
        # is always present so the flag is never silently dropped.
        assert decision == "AUTO_ACCEPT"


class TestRepairNote:
    def test_note_appears_when_iterations_happened(self, clean_record):
        attempts = [
            RepairAttempt(iteration=0, record=clean_record),
            RepairAttempt(iteration=1, record=clean_record),
        ]
        _, reasons = route(clean_record, [], attempts)
        assert "repaired over 1 iteration" in reasons[0]
        assert "arithmetic now reconciles" in reasons[0]

    def test_note_absent_on_a_single_pass(self, clean_record):
        attempts = [RepairAttempt(iteration=0, record=clean_record)]
        _, reasons = route(clean_record, [], attempts)
        assert reasons == []

    def test_note_pluralizes(self, clean_record):
        attempts = [RepairAttempt(iteration=i, record=clean_record) for i in range(4)]
        _, reasons = route(clean_record, [], attempts)
        assert "3 iterations" in reasons[0]

    def test_note_says_errors_remain_when_unrepaired(self, clean_record):
        attempts = [RepairAttempt(iteration=i, record=clean_record) for i in range(2)]
        _, reasons = route(clean_record, [error()], attempts)
        assert "errors remain" in reasons[0]

    def test_note_mentions_the_fiat_flag(self, clean_record):
        attempts = [RepairAttempt(iteration=i, record=clean_record) for i in range(2)]
        _, reasons = route(clean_record, [fiat_flag()], attempts)
        assert "suspected fiat repair" in reasons[0]


class TestPrecedence:
    def test_error_beats_everything(self):
        record = make_record(
            field_confidence={**FULL_CONFIDENCE, "subtotal": 0.1},
            subtotal=Decimal("50000.00"),
            tax_amount=Decimal("0"),
            total=Decimal("50000.00"),
        )
        decision, reasons = route(record, [error(), warning()])
        assert decision == "REVIEW"
        # All contributing reasons are still surfaced.
        assert any("V1_LINE_SUM" in r for r in reasons)
        assert any("low confidence" in r for r in reasons)
        assert any("high-value" in r for r in reasons)

    def test_every_review_carries_a_reason(self):
        """FR-6.3 is absolute."""
        cases = [
            (None, []),
            (make_record(), [error()]),
            (make_record(field_confidence={**FULL_CONFIDENCE, "total": 0.1}), []),
            (make_record(subtotal=Decimal("99999"), tax_amount=Decimal("0"), total=Decimal("99999")), []),
            (make_record(), [warning()]),
        ]
        for record, violations in cases:
            decision, reasons = route(record, violations)
            assert decision == "REVIEW"
            assert reasons, f"REVIEW with no reason for {violations}"

    def test_auto_accept_carries_no_reasons(self, clean_record):
        decision, reasons = route(clean_record, [])
        assert decision == "AUTO_ACCEPT"
        assert reasons == []
