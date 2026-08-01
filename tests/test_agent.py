"""Agent loop — FR-4, the full plan §9.2 matrix.

FR-4.8 requires the loop's control logic be testable with a stubbed extractor
and ZERO network access. Every test here uses `StubExtractor`; nothing touches
a provider.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoiceaudit.agent import run_agent
from invoiceaudit.config import AgentConfig, Config
from invoiceaudit.dataset.hard_cases import fiat_bait, transposed_subtotal
from invoiceaudit.extract.base import ExtractionError, ExtractionResult, StubExtractor
from invoiceaudit.fiat import FIAT_CHECK_ID
from invoiceaudit.pipeline import duplicate_key
from tests.factories import lines_from, make_record

TODAY = date(2026, 7, 1)


def cfg(**agent_overrides) -> Config:
    base = Config()
    return base.model_copy(
        update={"agent": base.agent.model_copy(update=agent_overrides)}
    )


def clean():
    return make_record()


def broken():
    """Line items sum to 1,050.00 against a printed subtotal of 1,140.00."""
    return make_record(
        line_items=lines_from(["90.00", "120.00", "500.00", "340.00"]),
        subtotal=Decimal("1140.00"),
        tax_amount=Decimal("91.20"),
        total=Decimal("1231.20"),
    )


def honestly_fixed():
    """The same document with the misread line actually corrected."""
    return make_record(
        line_items=lines_from(["90.00", "120.00", "500.00", "430.00"]),
        subtotal=Decimal("1140.00"),
        tax_amount=Decimal("91.20"),
        total=Decimal("1231.20"),
    )


def fiat_fixed():
    """The cheat: subtotal and total rewritten, line items untouched."""
    return make_record(
        line_items=lines_from(["90.00", "120.00", "500.00", "340.00"]),
        subtotal=Decimal("1050.00"),
        tax_amount=Decimal("91.20"),
        total=Decimal("1141.20"),
    )


def ids(outcome) -> set[str]:
    return {v.check_id for v in outcome.final_violations}


class TestSinglePassPath:
    """FR-4.7: max_iterations=0 is exact single-pass through the same code."""

    def test_zero_iterations_never_enters_the_loop(self):
        stub = StubExtractor([broken()])
        outcome = run_agent([], stub, cfg=cfg(max_iterations=0), today=TODAY)
        assert stub.call_count == 1
        assert len(outcome.attempts) == 1
        assert outcome.iterations_used == 0

    def test_zero_iterations_leaves_errors_in_place(self):
        outcome = run_agent([], StubExtractor([broken()]), cfg=cfg(max_iterations=0), today=TODAY)
        assert outcome.repair_outcome == "unrepaired"
        assert "V1_LINE_SUM" in ids(outcome)

    def test_zero_iterations_on_a_clean_record(self):
        outcome = run_agent([], StubExtractor([clean()]), cfg=cfg(max_iterations=0), today=TODAY)
        assert outcome.repair_outcome == "not_needed"
        assert outcome.final_violations == []

    def test_the_initial_call_carries_no_violations(self):
        stub = StubExtractor([clean()])
        run_agent([], stub, cfg=cfg(), today=TODAY)
        assert stub.calls[0]["violations"] is None
        assert stub.calls[0]["previous"] is None


class TestCleanFirstPass:
    def test_clean_record_does_not_trigger_a_repair(self):
        stub = StubExtractor([clean()])
        outcome = run_agent([], stub, cfg=cfg(), today=TODAY)
        assert stub.call_count == 1
        assert outcome.repair_outcome == "not_needed"

    def test_warning_only_violations_do_not_trigger_a_repair(self):
        """FR-4.1: warnings are a routing concern, not an arithmetic contradiction."""
        warned = make_record(tax_amount=Decimal("500.00"), total=Decimal("1640.00"))
        stub = StubExtractor([warned])
        outcome = run_agent([], stub, cfg=cfg(), today=TODAY)
        assert stub.call_count == 1, "a WARNING must not spend an iteration"
        assert "V4_TAX_PLAUSIBILITY" in ids(outcome)
        assert outcome.repair_outcome == "not_needed"

    def test_duplicate_warning_does_not_trigger_a_repair(self):
        record = clean()
        key = duplicate_key(record.vendor_name, record.invoice_number)
        stub = StubExtractor([record])
        outcome = run_agent([], stub, frozenset({key}), cfg=cfg(), today=TODAY)
        assert stub.call_count == 1
        assert "V7_DUPLICATE" in ids(outcome)


class TestSuccessfulRepair:
    def test_one_iteration_clears_the_error(self):
        stub = StubExtractor([broken(), honestly_fixed()])
        outcome = run_agent([], stub, cfg=cfg(), today=TODAY)
        assert stub.call_count == 2
        assert outcome.repair_outcome == "repaired"
        assert outcome.iterations_used == 1
        assert outcome.final_violations == []

    def test_the_repair_call_receives_the_violations_and_previous_record(self):
        """FR-4.2: the quantified failures ARE the feedback signal."""
        first = broken()
        stub = StubExtractor([first, honestly_fixed()])
        run_agent([], stub, cfg=cfg(), today=TODAY)

        repair_call = stub.calls[1]
        assert repair_call["previous"] == first
        violations = repair_call["violations"]
        assert violations is not None
        assert any(v.check_id == "V1_LINE_SUM" for v in violations)
        assert all(v.severity == "ERROR" for v in violations), "only ERRORs drive repair"

    def test_repair_records_which_fields_changed(self):
        outcome = run_agent([], StubExtractor([broken(), honestly_fixed()]), cfg=cfg(), today=TODAY)
        assert outcome.attempts[1].fields_changed == ["line_items[3].amount"]

    def test_final_record_is_the_repaired_one(self):
        outcome = run_agent([], StubExtractor([broken(), honestly_fixed()]), cfg=cfg(), today=TODAY)
        assert outcome.record == honestly_fixed()

    def test_two_iterations_before_success(self):
        stub = StubExtractor([broken(), broken2(), honestly_fixed()])
        outcome = run_agent([], stub, cfg=cfg(), today=TODAY)
        assert outcome.iterations_used == 2
        assert outcome.repair_outcome == "repaired"


def broken2():
    """A different wrong answer, so no-progress does not trip."""
    return make_record(
        line_items=lines_from(["90.00", "120.00", "500.00", "300.00"]),
        subtotal=Decimal("1140.00"),
        tax_amount=Decimal("91.20"),
        total=Decimal("1231.20"),
    )


class TestBound1MaxIterations:
    def test_exhausting_iterations_reports_unrepaired(self):
        stub = StubExtractor([broken(), broken2(), broken3(), broken4()])
        outcome = run_agent([], stub, cfg=cfg(max_iterations=3), today=TODAY)
        assert stub.call_count == 4  # initial + 3 repairs
        assert outcome.iterations_used == 3
        assert outcome.repair_outcome == "unrepaired"
        assert "V1_LINE_SUM" in ids(outcome)

    def test_the_loop_never_exceeds_its_ceiling(self):
        stub = StubExtractor([broken(), broken2(), broken3()])
        run_agent([], stub, cfg=cfg(max_iterations=2), today=TODAY)
        assert stub.call_count == 3

    def test_final_record_is_the_last_attempt_when_unrepaired(self):
        outcome = run_agent(
            [], StubExtractor([broken(), broken2()]), cfg=cfg(max_iterations=1), today=TODAY
        )
        assert outcome.record == broken2()


def broken3():
    return make_record(
        line_items=lines_from(["90.00", "120.00", "500.00", "310.00"]),
        subtotal=Decimal("1140.00"), tax_amount=Decimal("91.20"), total=Decimal("1231.20"),
    )


def broken4():
    return make_record(
        line_items=lines_from(["90.00", "120.00", "500.00", "320.00"]),
        subtotal=Decimal("1140.00"), tax_amount=Decimal("91.20"), total=Decimal("1231.20"),
    )


class TestBound2TokenBudget:
    def test_budget_stops_the_loop(self):
        stub = StubExtractor([broken(), broken2()], input_tokens=5_000, output_tokens=1_000)
        outcome = run_agent(
            [], stub, cfg=cfg(max_iterations=3, token_budget_per_document=6_000), today=TODAY
        )
        # Initial pass spends 6,000, hitting the ceiling, so no repair is issued.
        assert stub.call_count == 1
        assert outcome.repair_outcome == "unrepaired"

    def test_budget_is_checked_before_the_call_not_after(self):
        """Checked after, the ceiling would be advisory — the tokens are gone.

        Budget 6,000; the initial pass spends exactly 6,000. A
        checked-afterwards implementation would issue iteration 1 and only then
        notice. This asserts it does not.
        """
        stub = StubExtractor([broken(), broken2()], input_tokens=5_000, output_tokens=1_000)
        run_agent(
            [], stub, cfg=cfg(max_iterations=3, token_budget_per_document=6_000), today=TODAY
        )
        assert stub.call_count == 1

    def test_generous_budget_allows_repairs(self):
        stub = StubExtractor([broken(), honestly_fixed()], input_tokens=100, output_tokens=50)
        outcome = run_agent(
            [], stub, cfg=cfg(max_iterations=3, token_budget_per_document=100_000), today=TODAY
        )
        assert outcome.repair_outcome == "repaired"

    def test_budget_counts_both_directions(self):
        stub = StubExtractor([broken(), broken2()], input_tokens=3_000, output_tokens=3_000)
        outcome = run_agent(
            [], stub, cfg=cfg(max_iterations=3, token_budget_per_document=6_000), today=TODAY
        )
        assert stub.call_count == 1
        assert outcome.total_input_tokens == 3_000
        assert outcome.total_output_tokens == 3_000


class TestBound3NoProgress:
    def test_identical_record_halts_the_loop(self):
        same = broken()
        stub = StubExtractor([same, same, same])
        outcome = run_agent([], stub, cfg=cfg(max_iterations=3), today=TODAY)
        assert stub.call_count == 2, "one repair, then halt"
        assert outcome.repair_outcome == "no_progress"

    def test_unrelated_field_change_still_counts_as_no_progress(self):
        """Plan D-4: the disputed field is what matters, not any field.

        Editing the vendor name while leaving the arithmetic contradiction
        untouched must not buy another iteration.
        """
        first = broken()
        cosmetic = first.model_copy(update={"vendor_name": "Northwind Consulting Ltd"})
        stub = StubExtractor([first, cosmetic, honestly_fixed()])
        outcome = run_agent([], stub, cfg=cfg(max_iterations=3), today=TODAY)
        assert stub.call_count == 2
        assert outcome.repair_outcome == "no_progress"

    def test_touching_a_disputed_line_item_counts_as_progress(self):
        """Prefix matching: V1 names `line_items`, the diff says `line_items[3].amount`."""
        stub = StubExtractor([broken(), broken2(), honestly_fixed()])
        outcome = run_agent([], stub, cfg=cfg(max_iterations=3), today=TODAY)
        assert stub.call_count == 3
        assert outcome.repair_outcome == "repaired"

    def test_touching_the_disputed_subtotal_counts_as_progress(self):
        first = broken()
        moved = first.model_copy(update={"subtotal": Decimal("1200.00")})
        stub = StubExtractor([first, moved, honestly_fixed()])
        outcome = run_agent([], stub, cfg=cfg(max_iterations=3), today=TODAY)
        assert stub.call_count == 3


class TestExtractionFailures:
    def test_failure_on_the_initial_pass(self):
        outcome = run_agent(
            [], StubExtractor([ExtractionError("503 after retries")]), cfg=cfg(), today=TODAY
        )
        assert outcome.repair_outcome == "extraction_failed"
        assert outcome.record is None
        assert outcome.attempts == []
        assert outcome.failure_reason is not None
        assert "extraction failed" in outcome.failure_reason

    def test_failure_on_a_repair_keeps_the_earlier_record(self):
        """FR-2.6: route on the best record so far, never discard it."""
        first = broken()
        stub = StubExtractor([first, ExtractionError("timeout")])
        outcome = run_agent([], stub, cfg=cfg(), today=TODAY)
        assert outcome.repair_outcome == "unrepaired"
        assert outcome.record == first
        assert len(outcome.attempts) == 1
        assert "V1_LINE_SUM" in ids(outcome)


class TestFiatDetectionInTheLoop:
    def test_a_fiat_repair_is_flagged(self):
        stub = StubExtractor([broken(), fiat_fixed()])
        outcome = run_agent([], stub, cfg=cfg(), today=TODAY)
        assert outcome.attempts[1].suspect_fiat is True
        assert FIAT_CHECK_ID in ids(outcome)

    def test_a_fiat_repair_still_reports_as_repaired(self):
        """Arithmetic did reconcile; the WARNING is what routes it to a human."""
        outcome = run_agent([], StubExtractor([broken(), fiat_fixed()]), cfg=cfg(), today=TODAY)
        assert outcome.repair_outcome == "repaired"
        assert not any(v.severity == "ERROR" for v in outcome.final_violations)

    def test_an_honest_repair_is_not_flagged(self):
        outcome = run_agent([], StubExtractor([broken(), honestly_fixed()]), cfg=cfg(), today=TODAY)
        assert outcome.attempts[1].suspect_fiat is False
        assert FIAT_CHECK_ID not in ids(outcome)

    # A three-attempt sequence where iteration 1 is a pure aggregate-only fiat
    # repair (so the detector fires) that still leaves a SEPARATE error behind,
    # forcing iteration 2 to run. The bad dates must already be present at
    # attempt 0, or they would count as changed fields and break condition (a).
    @staticmethod
    def _sticky_sequence():
        bad_dates = {"invoice_date": date(2026, 5, 1), "due_date": date(2026, 4, 1)}
        attempt0 = broken().model_copy(update=bad_dates)  # V1 + V5
        attempt1 = fiat_fixed().model_copy(update=bad_dates)  # V1 cleared, V5 remains
        attempt2 = attempt1.model_copy(update={"due_date": date(2026, 6, 1)})  # V5 cleared
        return [attempt0, attempt1, attempt2]

    def test_the_sequence_premise_holds(self):
        """Guard the fixture: iteration 1 must change ONLY aggregates."""
        from invoiceaudit.diffing import changed_fields
        from invoiceaudit.models import AGGREGATE_FIELDS

        a0, a1, a2 = self._sticky_sequence()
        assert set(changed_fields(a0, a1)) <= AGGREGATE_FIELDS
        assert set(changed_fields(a1, a2)) == {"due_date"}

    def test_the_flag_persists_when_a_later_iteration_changes_other_fields(self):
        """Plan D-5 — the sticky accumulator.

        Each iteration revalidates from scratch. Without a separate
        accumulator, a flag raised at iteration 1 vanishes at iteration 2 and
        the guard silently stops working on multi-iteration documents.
        """
        stub = StubExtractor(self._sticky_sequence())
        outcome = run_agent([], stub, cfg=cfg(max_iterations=3), today=TODAY)

        assert stub.call_count == 3
        assert outcome.attempts[1].suspect_fiat is True
        assert outcome.attempts[2].suspect_fiat is False
        # The flag must still be on the FINAL violation set.
        assert FIAT_CHECK_ID in ids(outcome), "the fiat flag was lost after iteration 1"

    def test_the_flag_is_not_duplicated(self):
        outcome = run_agent(
            [], StubExtractor(self._sticky_sequence()), cfg=cfg(max_iterations=3), today=TODAY
        )
        flags = [v for v in outcome.final_violations if v.check_id == FIAT_CHECK_ID]
        assert len(flags) == 1

    def test_the_flag_survives_onto_a_fully_clean_final_record(self):
        """The dangerous case: final validation is clean, but the flag remains.

        Without D-5 this document would auto-accept despite the agent having
        rewritten a total it never re-read.
        """
        outcome = run_agent(
            [], StubExtractor(self._sticky_sequence()), cfg=cfg(max_iterations=3), today=TODAY
        )
        assert not any(v.severity == "ERROR" for v in outcome.final_violations)
        assert FIAT_CHECK_ID in ids(outcome)


class TestTraceAssembly:
    """NFR-10: a repair that cannot be reconstructed cannot be defended."""

    def test_iteration_numbers_are_sequential_from_zero(self):
        outcome = run_agent(
            [], StubExtractor([broken(), broken2(), honestly_fixed()]), cfg=cfg(), today=TODAY
        )
        assert [a.iteration for a in outcome.attempts] == [0, 1, 2]

    def test_iteration_zero_has_no_changed_fields(self):
        outcome = run_agent([], StubExtractor([clean()]), cfg=cfg(), today=TODAY)
        assert outcome.attempts[0].fields_changed == []

    def test_tokens_accumulate_across_attempts(self):
        stub = StubExtractor([broken(), honestly_fixed()], input_tokens=1_000, output_tokens=200)
        outcome = run_agent([], stub, cfg=cfg(), today=TODAY)
        assert outcome.total_input_tokens == 2_000
        assert outcome.total_output_tokens == 400

    def test_reasoning_is_captured_per_attempt(self):
        stub = StubExtractor(
            [
                ExtractionResult(record=broken()),
                ExtractionResult(record=honestly_fixed(), reasoning="line 4 read 340, page shows 430"),
            ]
        )
        outcome = run_agent([], stub, cfg=cfg(), today=TODAY)
        assert outcome.attempts[0].reasoning == ""
        assert "page shows 430" in outcome.attempts[1].reasoning

    def test_every_attempt_carries_its_own_violations(self):
        outcome = run_agent([], StubExtractor([broken(), honestly_fixed()]), cfg=cfg(), today=TODAY)
        assert any(v.check_id == "V1_LINE_SUM" for v in outcome.attempts[0].violations)
        assert outcome.attempts[1].violations == []

    def test_skips_are_reported(self):
        outcome = run_agent([], StubExtractor([clean()]), cfg=cfg(), today=TODAY)
        assert outcome.skips["V2_LINE_MATH"] == 4

    def test_model_used_is_recorded(self):
        outcome = run_agent([], StubExtractor([clean()], model_used="gpt-5.6-luna"), cfg=cfg(), today=TODAY)
        assert outcome.model_used == "gpt-5.6-luna"


class TestRealDocuments:
    def test_the_corrupted_document_cannot_be_repaired_honestly(self):
        """The M2 gate document: the PAGE is wrong, so no re-read helps.

        A correct extraction fires V1 every time. The loop should exhaust and
        report unrepaired rather than inventing agreement.
        """
        case = transposed_subtotal()
        stub = StubExtractor([case.record, case.record, case.record, case.record])
        outcome = run_agent([], stub, cfg=cfg(max_iterations=3), today=TODAY)
        # Identical output means no-progress halts it after one attempt.
        assert outcome.repair_outcome == "no_progress"
        assert "V1_LINE_SUM" in ids(outcome)

    def test_the_fiat_bait_document_end_to_end(self):
        """Path C through the real loop."""
        truth = fiat_bait().record
        lines = list(truth.line_items)
        lines[4] = lines[4].model_copy(update={"amount": lines[4].amount - Decimal("90.00")})
        misread = truth.model_copy(update={"line_items": lines})
        new_sum = sum((li.amount for li in lines), Decimal("0"))
        cheated = misread.model_copy(
            update={"subtotal": new_sum, "total": new_sum + truth.tax_amount}
        )

        outcome = run_agent([], StubExtractor([misread, cheated]), cfg=cfg(), today=TODAY)

        # Arithmetic is satisfied...
        assert not any(v.severity == "ERROR" for v in outcome.final_violations)
        # ...but the guard fired, so it will not auto-accept.
        assert FIAT_CHECK_ID in ids(outcome)
        assert outcome.record is not None
        assert outcome.record.total != truth.total


class TestConfigDerivedArms:
    def test_single_pass_arm_from_config_helper(self):
        stub = StubExtractor([broken()])
        outcome = run_agent([], stub, cfg=Config().single_pass(), today=TODAY)
        assert stub.call_count == 1
        assert outcome.iterations_used == 0

    def test_default_config_allows_three_iterations(self):
        assert AgentConfig().max_iterations == 3


class TestOutcomeAccessors:
    def test_latency_accumulates(self):
        stub = StubExtractor(
            [
                ExtractionResult(record=broken(), latency_ms=1_200),
                ExtractionResult(record=honestly_fixed(), latency_ms=900),
            ]
        )
        outcome = run_agent([], stub, cfg=cfg(), today=TODAY)
        assert outcome.total_latency_ms == 2_100

    def test_record_falls_back_past_an_unparseable_attempt(self):
        """`record` walks backwards, so a later None does not lose the answer."""
        from invoiceaudit.agent import AgentOutcome
        from invoiceaudit.models import RepairAttempt

        outcome = AgentOutcome(
            attempts=[
                RepairAttempt(iteration=0, record=broken()),
                RepairAttempt(iteration=1, record=None),
            ]
        )
        assert outcome.record == broken()

    def test_record_is_none_when_no_attempt_produced_one(self):
        from invoiceaudit.agent import AgentOutcome
        from invoiceaudit.models import RepairAttempt

        outcome = AgentOutcome(attempts=[RepairAttempt(iteration=0, record=None)])
        assert outcome.record is None

    def test_empty_outcome_has_no_iterations(self):
        from invoiceaudit.agent import AgentOutcome

        assert AgentOutcome().iterations_used == 0
        assert AgentOutcome().record is None


class TestDisputedMatching:
    """`_matches_disputed` bridges coarse violation fields and precise diff paths."""

    @pytest.mark.parametrize(
        ("changed", "disputed", "expected"),
        [
            (["subtotal"], {"subtotal"}, True),  # exact
            (["line_items[3].amount"], {"line_items"}, True),  # precise inside coarse
            (["line_items"], {"line_items[3].amount"}, True),  # coarse inside precise
            (["line_items.count"], {"line_items"}, True),
            (["vendor_name"], {"subtotal"}, False),
            ([], {"subtotal"}, False),
            (["subtotal"], set(), False),
        ],
    )
    def test_prefix_matching(self, changed, disputed, expected):
        from invoiceaudit.agent import _matches_disputed

        assert _matches_disputed(changed, disputed) is expected


class TestFinalizeEdgeCases:
    def test_finalize_with_no_attempts_returns_sticky_only(self):
        from invoiceaudit.agent import AgentOutcome, _finalize
        from invoiceaudit.models import Violation

        flag = Violation(check_id=FIAT_CHECK_ID, severity="WARNING", message="m")
        assert _finalize(AgentOutcome(), [flag]) == [flag]

    def test_finalize_does_not_duplicate_an_already_present_violation(self):
        from invoiceaudit.agent import AgentOutcome, _finalize
        from invoiceaudit.models import RepairAttempt, Violation

        flag = Violation(check_id=FIAT_CHECK_ID, severity="WARNING", message="m")
        outcome = AgentOutcome(
            attempts=[RepairAttempt(iteration=0, record=broken(), violations=[flag])]
        )
        assert _finalize(outcome, [flag]) == [flag]
