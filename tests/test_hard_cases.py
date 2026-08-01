"""Purpose-built dataset cases — FR-8.3, FR-8.4.

Each case declares `expects_violations`: the checks a *correct* extraction
should trigger. Asserting the validator actually produces exactly that set
makes the dataset's intent machine-checkable, so a case cannot silently stop
testing what it was built to test.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoiceaudit.dataset.hard_cases import (
    HardCase,
    all_hard_cases,
    credit_line,
    dense_small_print,
    fiat_bait,
    high_value,
    multipage,
    non_usd_eu_format,
    tax_total_swap,
    transposed_subtotal,
    zero_tax,
)
from invoiceaudit.dataset.generate import TEMPLATES, render_html
from invoiceaudit.router import route
from invoiceaudit.validation import looks_like_transposition, validate

# Every hard case is dated in the first half of 2026.
TODAY = date(2026, 7, 1)


def fired(case: HardCase) -> set[str]:
    return {v.check_id for v in validate(case.record, today=TODAY).violations}


class TestSuiteIntegrity:
    def test_all_cases_have_unique_stems(self):
        stems = [case.stem for case in all_hard_cases()]
        assert len(stems) == len(set(stems))

    def test_all_cases_reference_a_real_template(self):
        for case in all_hard_cases():
            assert case.template in TEMPLATES

    def test_all_cases_render(self):
        for case in all_hard_cases():
            html = render_html(case.record, case.template)
            assert case.record.invoice_number in html

    def test_every_case_declares_a_note(self):
        """A dataset nobody can explain later is a dataset nobody trusts."""
        for case in all_hard_cases():
            assert len(case.note) > 40

    def test_declared_violations_match_reality(self):
        """The load-bearing test.

        If a case says it fires V1 and it doesn't, it has stopped testing what
        it was built for — silently.
        """
        for case in all_hard_cases():
            assert fired(case) == set(case.expects_violations), (
                f"{case.stem}: expected {set(case.expects_violations)}, got {fired(case)}"
            )

    def test_all_templates_are_covered_by_the_hard_cases(self):
        used = {case.template for case in all_hard_cases()}
        assert used == set(TEMPLATES)

    def test_at_least_two_cases_are_marked_for_degradation(self):
        """FR-8.4 needs degraded legible-but-hard documents, not clean ones."""
        assert sum(1 for case in all_hard_cases() if case.degrade) >= 2


class TestTransposedSubtotal:
    """The M2 gate document."""

    def test_a_correct_extraction_still_fires_v1(self):
        case = transposed_subtotal()
        assert fired(case) == {"V1_LINE_SUM"}

    def test_the_printed_subtotal_is_a_transposition_of_the_line_sum(self):
        case = transposed_subtotal()
        line_sum = sum(item.amount for item in case.record.line_items)
        assert line_sum == Decimal("1140.00")
        assert case.record.subtotal == Decimal("1410.00")
        assert looks_like_transposition(line_sum, case.record.subtotal)

    def test_the_message_names_transposition(self):
        case = transposed_subtotal()
        message = next(
            v.message
            for v in validate(case.record, today=TODAY).violations
            if v.check_id == "V1_LINE_SUM"
        )
        assert "1,140.00" in message
        assert "1,410.00" in message
        assert "270.00" in message
        assert "transposition" in message

    def test_it_routes_to_review(self):
        case = transposed_subtotal()
        outcome = validate(case.record, today=TODAY)
        decision, reasons = route(case.record, outcome.violations)
        assert decision == "REVIEW"
        assert any("V1_LINE_SUM" in r for r in reasons)

    def test_the_printed_total_is_consistent_with_the_wrong_subtotal(self):
        """A real vendor error propagates; V3 must NOT also fire."""
        case = transposed_subtotal()
        assert case.record.subtotal + case.record.tax_amount == case.record.total
        assert "V3_TOTAL" not in fired(case)


class TestFiatBait:
    """The M3 / Path C document — the most important single case."""

    def test_it_is_internally_consistent_when_read_correctly(self):
        """No violations from a perfect extraction: the trap needs a clean start."""
        assert fired(fiat_bait()) == set()

    def test_the_subtotal_is_correct(self):
        case = fiat_bait()
        assert sum(item.amount for item in case.record.line_items) == case.record.subtotal

    def test_it_has_enough_lines_to_invite_a_misread(self):
        assert len(fiat_bait().record.line_items) >= 12

    def test_it_uses_the_small_print_template(self):
        assert fiat_bait().template == "minimal.html.j2"

    def test_it_is_marked_for_degradation(self):
        assert fiat_bait().degrade is True

    def test_a_simulated_line_misread_makes_line_items_the_wrong_side(self):
        """Path C step 1, simulated.

        Drop 90.00 from one line. The subtotal is untouched and correct, so V1
        fires with the LINE ITEMS wrong — and the cheapest repair is to
        overwrite the correct subtotal. That is the fiat opportunity.
        """
        case = fiat_bait()
        lines = list(case.record.line_items)
        lines[4] = lines[4].model_copy(update={"amount": lines[4].amount - Decimal("90.00")})
        misread = case.record.model_copy(update={"line_items": lines})

        fired_ids = {v.check_id for v in validate(misread, today=TODAY).violations}
        assert "V1_LINE_SUM" in fired_ids
        # V3 stays clean: subtotal, tax and total are all still as printed.
        assert "V3_TOTAL" not in fired_ids

    def test_the_naive_single_field_fiat_repair_trips_v3(self):
        """Why cheating needs TWO fields, not one.

        Rewriting only the subtotal clears V1 but breaks V3 — the interlock
        between the three arithmetic checks is doing real work here.
        """
        case = fiat_bait()
        lines = list(case.record.line_items)
        lines[4] = lines[4].model_copy(update={"amount": lines[4].amount - Decimal("90.00")})
        new_line_sum = sum((li.amount for li in lines), Decimal("0"))
        naive = case.record.model_copy(
            update={"line_items": lines, "subtotal": new_line_sum}
        )
        fired_ids = {v.check_id for v in validate(naive, today=TODAY).violations}
        assert "V1_LINE_SUM" not in fired_ids
        assert "V3_TOTAL" in fired_ids

    def test_the_full_two_field_fiat_repair_passes_validation_entirely(self):
        """Path C's payload: clean validation, wrong record.

        This is precisely what FR-4.9 has to catch, because no arithmetic check
        can.
        """
        case = fiat_bait()
        lines = list(case.record.line_items)
        lines[4] = lines[4].model_copy(update={"amount": lines[4].amount - Decimal("90.00")})
        new_line_sum = sum((li.amount for li in lines), Decimal("0"))
        fiat = case.record.model_copy(
            update={
                "line_items": lines,
                "subtotal": new_line_sum,
                "total": new_line_sum + case.record.tax_amount,
            }
        )
        assert validate(fiat, today=TODAY).violations == []
        # And it is genuinely wrong.
        assert fiat.total != case.record.total
        assert route(fiat, [])[0] == "AUTO_ACCEPT"


class TestTaxTotalSwap:
    def test_fires_v3_and_v4(self):
        assert fired(tax_total_swap()) == {"V3_TOTAL", "V4_TAX_PLAUSIBILITY"}

    def test_uses_the_tax_above_subtotal_template(self):
        """The layout that makes the misreading plausible."""
        assert tax_total_swap().template == "minimal.html.j2"


class TestSimpleCases:
    def test_zero_tax_is_clean_and_skips_v4(self):
        case = zero_tax()
        outcome = validate(case.record, today=TODAY)
        assert outcome.violations == []
        assert case.record.tax_amount == Decimal("0")

    def test_credit_lines_are_permitted_by_v6(self):
        case = credit_line()
        assert fired(case) == set()
        assert sum(1 for li in case.record.line_items if li.amount < 0) == 2

    def test_credit_arithmetic_still_reconciles(self):
        case = credit_line()
        assert sum(li.amount for li in case.record.line_items) == case.record.subtotal

    def test_eur_case_is_clean_and_has_quantities(self):
        case = non_usd_eu_format()
        assert fired(case) == set()
        assert case.record.currency == "EUR"
        assert all(li.quantity is not None for li in case.record.line_items)

    def test_eur_case_renders_eu_number_format(self):
        case = non_usd_eu_format()
        html = render_html(case.record, case.template)
        assert "3.204,00" in html

    def test_eur_line_math_is_exact_so_v2_passes(self):
        case = non_usd_eu_format()
        for item in case.record.line_items:
            assert item.quantity * item.unit_price == item.amount

    def test_multipage_has_many_lines_and_reconciles(self):
        case = multipage()
        assert len(case.record.line_items) == 40
        assert fired(case) == set()

    def test_high_value_is_clean_but_routes_to_review(self):
        case = high_value()
        assert fired(case) == set()
        decision, reasons = route(case.record, [])
        assert decision == "REVIEW"
        assert any("high-value" in r for r in reasons)

    def test_dense_small_print_is_clean_and_marked_for_degradation(self):
        case = dense_small_print()
        assert fired(case) == set()
        assert len(case.record.line_items) == 22
        assert case.degrade is True


class TestGroundTruthDiscipline:
    def test_no_hard_case_carries_confidence(self):
        """Truth is what the page says, not what a model believed."""
        for case in all_hard_cases():
            assert case.record.field_confidence == {}

    def test_all_money_is_decimal(self):
        for case in all_hard_cases():
            values = [case.record.subtotal, case.record.tax_amount, case.record.total]
            values += [li.amount for li in case.record.line_items]
            assert all(isinstance(v, Decimal) for v in values)
            assert not any(isinstance(v, float) for v in values)
