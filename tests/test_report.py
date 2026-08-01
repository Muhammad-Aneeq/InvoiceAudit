"""Report rendering — FR-9.5, with the M4 verdict logic under test.

`report.py` is where measured numbers become published claims, so the branches
that decide PASS / FAIL / REPORTABLE FINDING are exercised directly rather than
left to whatever the live run happens to produce.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoiceaudit.evaluation.metrics import ArmMetrics
from invoiceaudit.evaluation.report import (
    ACCEPT_RATE_ALERT,
    build_report,
    pct,
    signed_pct,
)
from invoiceaudit.evaluation.runner import AGENTIC, AGENTIC_NOTOOLS, BASELINE, ArmResult, EvalResult
from invoiceaudit.models import PipelineResult, RepairAttempt, ToolCall, Violation
from invoiceaudit.router import SUSPECT_FIAT_CHECK_ID
from tests.factories import make_record


def arm(
    name: str,
    *,
    documents: int = 10,
    accepted: int = 8,
    accepted_correct: int = 8,
    fully_correct: int = 8,
    repaired: int = 0,
    true_repairs: int = 0,
    false_repairs: int = 0,
    first_pass_failures: int = 0,
    flagged: int = 0,
    flagged_wrong: int = 0,
    leaked: int = 0,
    tool_calls: int = 0,
    cost: str = "0.01",
) -> ArmMetrics:
    return ArmMetrics(
        arm=name,
        documents=documents,
        correct_fields=fully_correct * 9,
        total_fields=documents * 9,
        documents_fully_correct=fully_correct,
        auto_accepted=accepted,
        accepted_and_correct=accepted_correct,
        reviewed=documents - accepted,
        documents_with_errors=documents - fully_correct,
        errored_and_reviewed=documents - fully_correct,
        first_pass_failures=first_pass_failures,
        repaired=repaired,
        true_repairs=true_repairs,
        false_repairs=false_repairs,
        flagged_fiat=flagged,
        flagged_and_wrong=flagged_wrong,
        leaked_false_repairs=leaked,
        tool_calls=tool_calls,
        documents_using_tools=1 if tool_calls else 0,
        iteration_histogram={"0": documents - repaired, "1": repaired} if repaired else {"0": documents},
        estimated_cost_usd=Decimal(cost),
        total_input_tokens=documents * 3300,
        total_output_tokens=documents * 340,
        total_latency_ms=documents * 1500,
    )


def result(**arms: ArmMetrics) -> EvalResult:
    out = EvalResult(document_count=10, model_used="gpt-5.6-luna")
    for name, metrics in arms.items():
        out.arms[name] = ArmResult(arm=name, metrics=metrics, taxonomy={})
    out.reproducibility = {
        "configured_model": "gpt-5.6-luna",
        "temperature": "not supported by this model; omitted",
    }
    return out


class TestM4PrecisionVerdict:
    def test_pass_when_precision_holds(self):
        text = build_report(
            result(
                baseline=arm(BASELINE, accepted=8, accepted_correct=8),
                agentic=arm(AGENTIC, accepted=8, accepted_correct=8),
            )
        )
        assert "**Precision: PASS**" in text

    def test_fail_when_precision_regresses(self):
        """The finding the reviewer's CH-2 and spec §9 both care about."""
        text = build_report(
            result(
                baseline=arm(BASELINE, accepted=8, accepted_correct=8),
                agentic=arm(AGENTIC, accepted=8, accepted_correct=6, fully_correct=6),
            )
        )
        assert "**Precision: FAIL**" in text
        assert "--no-repair" in text, "a regression must name the remedy"

    def test_inconclusive_when_nothing_was_accepted(self):
        text = build_report(
            result(
                baseline=arm(BASELINE, accepted=0, accepted_correct=0),
                agentic=arm(AGENTIC, accepted=0, accepted_correct=0),
            )
        )
        assert "INCONCLUSIVE" in text
        # And precision must never print as a percentage here.
        assert "n/a (0 accepted)" in text


class TestM4AcceptRateVerdict:
    def test_pass_within_the_guideline(self):
        text = build_report(
            result(
                baseline=arm(BASELINE, accepted=8),
                agentic=arm(AGENTIC, accepted=7, accepted_correct=7, fully_correct=8),
            )
        )
        assert "**Accept rate: PASS**" in text

    def test_reportable_finding_beyond_the_guideline(self):
        """CH-2: precision held by refusing to accept is not an improvement."""
        text = build_report(
            result(
                baseline=arm(BASELINE, accepted=9, accepted_correct=9, fully_correct=9),
                agentic=arm(AGENTIC, accepted=2, accepted_correct=2, fully_correct=9),
            )
        )
        assert "REPORTABLE FINDING" in text
        assert "refusing to accept" in text

    def test_the_guideline_is_ten_percentage_points(self):
        assert ACCEPT_RATE_ALERT == 0.10

    def test_inconclusive_with_no_documents(self):
        text = build_report(
            result(
                baseline=arm(BASELINE, documents=0, accepted=0, accepted_correct=0, fully_correct=0),
                agentic=arm(AGENTIC, documents=0, accepted=0, accepted_correct=0, fully_correct=0),
            )
        )
        assert "INCONCLUSIVE" in text


class TestHeadlineTable:
    def test_requires_both_arms(self):
        text = build_report(result(agentic=arm(AGENTIC)))
        assert "A/B table unavailable" in text

    def test_includes_every_required_row(self):
        text = build_report(result(baseline=arm(BASELINE), agentic=arm(AGENTIC)))
        for row in (
            "Document accuracy",
            "Auto-accept precision",
            "Auto-accept rate",
            "Field accuracy",
            "Review rate",
            "Catch rate",
            "Cost (USD)",
            "Input tokens",
        ):
            assert row in text

    def test_cost_delta_is_shown(self):
        text = build_report(
            result(baseline=arm(BASELINE, cost="0.01"), agentic=arm(AGENTIC, cost="0.03"))
        )
        assert "+$0.02" in text


class TestAgenticSection:
    def test_repair_metrics_are_rendered(self):
        text = build_report(
            result(
                baseline=arm(BASELINE),
                agentic=arm(
                    AGENTIC, first_pass_failures=4, repaired=3, true_repairs=2,
                    false_repairs=1, flagged=1, flagged_wrong=1, tool_calls=5,
                ),
            )
        )
        assert "Repair yield" in text
        assert "True-repair rate" in text
        assert "False-repair rate" in text
        assert "Fiat leakage (recall)" in text
        assert "No-progress halts" in text

    def test_leakage_reads_na_when_there_are_no_false_repairs(self):
        text = build_report(
            result(baseline=arm(BASELINE), agentic=arm(AGENTIC, repaired=2, true_repairs=2))
        )
        assert "n/a (0 false repairs)" in text


class TestAblationSection:
    def test_rendered_when_the_arm_is_present(self):
        out = result(baseline=arm(BASELINE), agentic=arm(AGENTIC, tool_calls=6))
        out.arms[AGENTIC_NOTOOLS] = ArmResult(
            arm=AGENTIC_NOTOOLS, metrics=arm(AGENTIC_NOTOOLS, tool_calls=0), taxonomy={}
        )
        text = build_report(out)
        assert "Crop-tool ablation" in text
        assert "Tools off" in text

    def test_absent_when_the_arm_was_not_run(self):
        text = build_report(result(baseline=arm(BASELINE), agentic=arm(AGENTIC)))
        assert "Crop-tool ablation" not in text


class TestTaxonomyTable:
    def test_renders_categories_across_arms(self):
        out = result(baseline=arm(BASELINE), agentic=arm(AGENTIC))
        out.arms[BASELINE].taxonomy = {"amount_error": 3, "date_confusion": 1}
        out.arms[AGENTIC].taxonomy = {"amount_error": 1}
        text = build_report(out)
        assert "amount_error" in text
        assert "date_confusion" in text

    def test_states_when_there_are_no_errors(self):
        text = build_report(result(baseline=arm(BASELINE), agentic=arm(AGENTIC)))
        assert "No field errors in any arm" in text


class TestWorkedExamples:
    def _outcome(self, stem: str, *, correct: bool, accepted: bool, iterations: int,
                 fiat: bool = False, reasoning: str = "") -> object:
        from invoiceaudit.evaluation.compare import compare_records
        from invoiceaudit.evaluation.metrics import DocumentOutcome

        violations = (
            [Violation(check_id=SUSPECT_FIAT_CHECK_ID, severity="WARNING", message="fiat msg")]
            if fiat
            else []
        )
        attempts = [
            RepairAttempt(
                iteration=0,
                record=make_record(),
                violations=[Violation(check_id="V1_LINE_SUM", severity="ERROR", message="m")],
                tool_calls=[ToolCall(name="crop_region")],
            )
        ]
        for i in range(1, iterations + 1):
            attempts.append(
                RepairAttempt(
                    iteration=i, record=make_record(),
                    fields_changed=["subtotal"], reasoning=reasoning,
                )
            )
        res = PipelineResult(
            source_file=f"{stem}.pdf",
            record=make_record(),
            violations=violations,
            decision="AUTO_ACCEPT" if accepted else "REVIEW",
            attempts=attempts,
            iterations_used=iterations,
            repair_outcome="repaired" if iterations else "not_needed",
        )
        expected = make_record() if correct else make_record(total=Decimal("1.00"))
        return DocumentOutcome(stem=stem, result=res, comparison=compare_records(stem, make_record(), expected))

    def _with(self, outcomes) -> str:
        out = result(baseline=arm(BASELINE), agentic=arm(AGENTIC))
        out.arms[AGENTIC].outcomes = outcomes
        return build_report(out)

    def test_failures_table_names_expected_and_got(self):
        text = self._with([self._outcome("bad_doc", correct=False, accepted=False, iterations=0)])
        assert "bad_doc" in text
        assert "| Field | Expected | Got |" in text

    def test_an_accepted_wrong_document_is_flagged_as_not_caught(self):
        text = self._with([self._outcome("leaked", correct=False, accepted=True, iterations=0)])
        assert "NOT caught" in text

    def test_a_caught_document_says_so(self):
        text = self._with([self._outcome("held", correct=False, accepted=False, iterations=0)])
        assert "caught (routed to review)" in text

    def test_repairs_section_reports_the_changed_field(self):
        text = self._with([self._outcome("fixed", correct=True, accepted=True, iterations=1)])
        assert "Most interesting repairs" in text
        assert "subtotal" in text

    def test_model_reasoning_is_quoted_when_present(self):
        text = self._with(
            [self._outcome("fixed", correct=True, accepted=True, iterations=1,
                           reasoning="subtotal was misread as 1410")]
        )
        assert "Model's account" in text
        assert "misread as 1410" in text

    def test_false_repair_section_appears_and_marks_leakage(self):
        text = self._with([self._outcome("cheat", correct=False, accepted=True, iterations=1)])
        assert "False repairs" in text
        assert "LEAKED" in text

    def test_false_repair_marked_flagged_when_detected(self):
        text = self._with(
            [self._outcome("cheat", correct=False, accepted=False, iterations=1, fiat=True)]
        )
        assert "flagged by FR-4.9" in text

    def test_fiat_flag_section_distinguishes_catch_from_false_positive(self):
        text = self._with(
            [
                self._outcome("truecatch", correct=False, accepted=False, iterations=1, fiat=True),
                self._outcome("falsepos", correct=True, accepted=False, iterations=1, fiat=True),
            ]
        )
        assert "TRUE CATCH" in text
        assert "FALSE POSITIVE" in text

    def test_empty_sections_state_so(self):
        text = self._with([self._outcome("fine", correct=True, accepted=True, iterations=0)])
        assert "No incorrect documents" in text
        assert "repaired no documents" in text


class TestFormattingHelpers:
    def test_pct_none_with_and_without_reason(self):
        assert pct(None) == "n/a"
        assert pct(None, "0 accepted") == "n/a (0 accepted)"

    def test_pct_rounds_to_one_decimal(self):
        assert pct(0.12345) == "12.3%"

    @pytest.mark.parametrize(("value", "expected"), [(0.1, "+10.0pp"), (-0.1, "-10.0pp"), (0.0, "+0.0pp")])
    def test_signed_pct(self, value: float, expected: str):
        assert signed_pct(value) == expected


class TestEvidenceWarning:
    """A vacuous pass must announce itself."""

    def test_fires_when_nothing_went_wrong_and_nothing_was_repaired(self):
        text = build_report(
            result(
                baseline=arm(BASELINE, documents=32, accepted=17, accepted_correct=17, fully_correct=32),
                agentic=arm(AGENTIC, documents=32, accepted=17, accepted_correct=17, fully_correct=32),
            )
        )
        assert "cannot support a claim about the repair loop" in text
        assert "vacuous" in text
        assert "No extraction errors occurred" in text
        assert "repaired nothing" in text
        assert "never fired" in text

    def test_explains_document_level_failures_are_not_extraction_failures(self):
        text = build_report(
            result(
                baseline=arm(BASELINE, documents=32, accepted=17, accepted_correct=17, fully_correct=32),
                agentic=arm(
                    AGENTIC, documents=32, accepted=17, accepted_correct=17,
                    fully_correct=32, first_pass_failures=2,
                ),
            )
        )
        assert "inconsistent printed totals" in text

    def test_names_the_remedy(self):
        text = build_report(
            result(
                baseline=arm(BASELINE, documents=32, accepted=17, accepted_correct=17, fully_correct=32),
                agentic=arm(AGENTIC, documents=32, accepted=17, accepted_correct=17, fully_correct=32),
            )
        )
        assert "harder documents" in text

    def test_the_m4_section_is_qualified_when_the_warning_fires(self):
        text = build_report(
            result(
                baseline=arm(BASELINE, documents=32, accepted=17, accepted_correct=17, fully_correct=32),
                agentic=arm(AGENTIC, documents=32, accepted=17, accepted_correct=17, fully_correct=32),
            )
        )
        assert "no extraction \nerrors" in text or "no extraction errors" in text

    def test_absent_when_the_run_has_real_signal(self):
        text = build_report(
            result(
                baseline=arm(BASELINE, documents=32, accepted=17, accepted_correct=17, fully_correct=24),
                agentic=arm(
                    AGENTIC, documents=32, accepted=20, accepted_correct=20, fully_correct=28,
                    first_pass_failures=8, repaired=6, true_repairs=5, false_repairs=1,
                    flagged=1, flagged_wrong=1,
                ),
            )
        )
        assert "cannot support a claim" not in text


class TestReproducibilityBlock:
    def test_records_the_temperature_caveat(self):
        """O-3: this model rejects `temperature`, so FR-9.6 pins the snapshot."""
        text = build_report(result(baseline=arm(BASELINE), agentic=arm(AGENTIC)))
        assert "Reproducibility (FR-9.6)" in text
        assert "not supported" in text
        assert "or provider minimum" in text
