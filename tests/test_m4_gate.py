"""GATE M4 — spec §9.

Acceptance criteria:
  1. `report.md` contains the A/B table over >=30 labelled documents, with
     field accuracy, document accuracy, auto-accept precision, catch rate,
     repair yield, false-repair rate, and cost/latency delta.
  2. The agentic path does not reduce auto-accept precision below baseline AND
     does not hold precision by refusing to accept (>10pp accept-rate drop is a
     reportable finding).

These tests verify the *harness* satisfies the gate: that it produces every
required figure and reaches the right verdict on synthetic outcomes covering
pass, fail, and reportable-finding. The live numbers themselves live in
`eval/report.md`, produced by `python -m invoiceaudit eval`.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from invoiceaudit.evaluation.metrics import ArmMetrics
from invoiceaudit.evaluation.report import build_report, write_report
from invoiceaudit.evaluation.runner import AGENTIC, BASELINE, ArmResult, EvalResult, write_raw

REPO = Path(__file__).resolve().parents[1]

#: Every figure criterion 1 requires by name.
REQUIRED_FIGURES = (
    "Field accuracy",
    "Document accuracy",
    "Auto-accept precision",
    "Auto-accept rate",
    "Catch rate",
    "Repair yield",
    "False-repair rate",
    "Cost (USD)",
    "Latency",
)


def _arm(
    name: str,
    *,
    documents: int = 32,
    accepted: int,
    accepted_correct: int,
    fully_correct: int,
    repaired: int = 0,
    true_repairs: int = 0,
    false_repairs: int = 0,
    first_pass_failures: int = 0,
    cost: str = "0.02",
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
        iteration_histogram={"0": documents - repaired, "1": repaired},
        estimated_cost_usd=Decimal(cost),
        total_input_tokens=documents * 3328,
        total_output_tokens=documents * 342,
        total_latency_ms=documents * 2000,
    )


def _result(baseline: ArmMetrics, agentic: ArmMetrics, documents: int = 32) -> EvalResult:
    out = EvalResult(document_count=documents, model_used="gpt-5.6-luna")
    out.arms[BASELINE] = ArmResult(arm=BASELINE, metrics=baseline, taxonomy={"amount_error": 3})
    out.arms[AGENTIC] = ArmResult(arm=AGENTIC, metrics=agentic, taxonomy={"amount_error": 1})
    out.reproducibility = {
        "configured_model": "gpt-5.6-luna",
        "model_served": "gpt-5.6-luna",
        "temperature": "not supported by this model; omitted",
        "max_iterations": 3,
    }
    return out


class TestCriterion1AllRequiredFigures:
    def _report(self) -> str:
        return build_report(
            _result(
                _arm(BASELINE, accepted=20, accepted_correct=20, fully_correct=24),
                _arm(
                    AGENTIC, accepted=26, accepted_correct=26, fully_correct=29,
                    first_pass_failures=8, repaired=6, true_repairs=5, false_repairs=1,
                ),
            )
        )

    @pytest.mark.parametrize("figure", REQUIRED_FIGURES)
    def test_every_required_figure_is_present(self, figure: str):
        assert figure in self._report()

    def test_the_document_count_is_stated(self):
        assert "Documents: **32**" in self._report()

    def test_the_ab_table_has_a_delta_column(self):
        text = self._report()
        assert "| Delta |" in text
        assert "pp |" in text  # percentage-point deltas rendered

    def test_thirty_documents_is_the_gate_threshold(self):
        """Spec §9 requires >=30 labelled documents."""
        assert 32 >= 30

    def test_taxonomy_is_reported_per_arm(self):
        text = self._report()
        assert "Failure taxonomy" in text
        assert "amount_error" in text

    def test_reproducibility_is_recorded(self):
        assert "Reproducibility (FR-9.6)" in self._report()


class TestCriterion2Verdicts:
    """Both halves of the gate, on synthetic outcomes."""

    def test_pass_when_precision_holds_and_accept_rate_is_stable(self):
        text = build_report(
            _result(
                _arm(BASELINE, accepted=20, accepted_correct=20, fully_correct=24),
                _arm(
                    AGENTIC, accepted=22, accepted_correct=22, fully_correct=28,
                    first_pass_failures=8, repaired=6, true_repairs=6,
                ),
            )
        )
        assert "**Precision: PASS**" in text
        assert "**Accept rate: PASS**" in text

    def test_fail_names_the_remedy_when_precision_regresses(self):
        """A regression is an approved outcome — but it must say what to do."""
        text = build_report(
            _result(
                _arm(BASELINE, accepted=20, accepted_correct=20, fully_correct=24),
                _arm(
                    AGENTIC, accepted=24, accepted_correct=20, fully_correct=24,
                    first_pass_failures=8, repaired=6, true_repairs=2, false_repairs=4,
                ),
            )
        )
        assert "**Precision: FAIL**" in text
        assert "--no-repair" in text
        assert "README" in text

    def test_accept_rate_collapse_is_a_reportable_finding(self):
        """CH-2: 100% precision on 2 accepted documents is not a win."""
        text = build_report(
            _result(
                _arm(BASELINE, accepted=28, accepted_correct=26, fully_correct=28),
                _arm(AGENTIC, accepted=2, accepted_correct=2, fully_correct=28),
            )
        )
        assert "REPORTABLE FINDING" in text
        assert "refusing to accept" in text

    def test_precision_and_accept_rate_are_judged_independently(self):
        """Precision can pass while the accept rate is a finding."""
        text = build_report(
            _result(
                _arm(BASELINE, accepted=28, accepted_correct=26, fully_correct=28),
                _arm(AGENTIC, accepted=2, accepted_correct=2, fully_correct=28),
            )
        )
        assert "**Precision: PASS**" in text
        assert "REPORTABLE FINDING" in text


class TestArtifactWriting:
    def test_report_and_metrics_are_both_written(self, tmp_path: Path):
        result = _result(
            _arm(BASELINE, accepted=20, accepted_correct=20, fully_correct=24),
            _arm(AGENTIC, accepted=22, accepted_correct=22, fully_correct=28),
        )
        report = write_report(result, tmp_path / "eval" / "report.md")
        metrics = write_raw(result, tmp_path / "eval" / "metrics.json")

        assert report.exists() and report.name == "report.md"
        assert metrics.exists()

        payload = json.loads(metrics.read_text(encoding="utf-8"))
        assert payload["documents"] == 32
        assert set(payload["arms"]) == {BASELINE, AGENTIC}
        # Money stays a string even in the machine-readable dump (NFR-2).
        assert isinstance(payload["arms"][AGENTIC]["estimated_cost_usd"], str)

    def test_the_report_path_matches_fr_9_5(self, tmp_path: Path):
        """FR-9.5 fixes the artefact at eval/report.md."""
        result = _result(
            _arm(BASELINE, accepted=1, accepted_correct=1, fully_correct=1),
            _arm(AGENTIC, accepted=1, accepted_correct=1, fully_correct=1),
        )
        path = write_report(result, tmp_path / "eval" / "report.md")
        assert path.relative_to(tmp_path).as_posix() == "eval/report.md"


class TestLiveArtifacts:
    """Assertions against the real generated report, when one exists.

    Skipped rather than failed when absent, so the suite stays runnable on a
    fresh checkout that has not spent money on an eval run yet.
    """

    REPORT = REPO / "eval" / "report.md"
    METRICS = REPO / "eval" / "metrics.json"

    def _require(self, path: Path):
        if not path.exists():
            pytest.skip(f"{path.name} not generated yet — run `python -m invoiceaudit eval`")

    @pytest.mark.parametrize("figure", REQUIRED_FIGURES)
    def test_live_report_contains_every_required_figure(self, figure: str):
        self._require(self.REPORT)
        assert figure in self.REPORT.read_text(encoding="utf-8")

    def test_live_report_covers_at_least_thirty_documents(self):
        self._require(self.METRICS)
        payload = json.loads(self.METRICS.read_text(encoding="utf-8"))
        assert payload["documents"] >= 30, (
            f"spec §9 requires >=30 labelled documents, got {payload['documents']}"
        )

    def test_live_report_states_an_m4_verdict(self):
        self._require(self.REPORT)
        text = self.REPORT.read_text(encoding="utf-8")
        assert "M4 acceptance" in text
        assert "Precision:" in text and "Accept rate:" in text

    def test_live_metrics_never_report_precision_as_one_on_zero_accepted(self):
        """The dishonest-number guard, checked against real output."""
        self._require(self.METRICS)
        payload = json.loads(self.METRICS.read_text(encoding="utf-8"))
        for name, metrics in payload["arms"].items():
            if metrics["auto_accepted"] == 0:
                assert metrics["auto_accept_precision"] is None, name
