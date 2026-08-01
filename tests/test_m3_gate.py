"""GATE M3 — spec §9.

Acceptance:
  * a document that fails V1 on first pass is repaired to a validation-passing
    state, the repaired record matches ground truth, and the persisted trace
    shows which field changed and which violation drove it;
  * the loop terminates correctly on all four exit paths (clean / max
    iterations / token budget / no progress).

Runs entirely offline against `StubExtractor` (FR-4.8) — the loop's control
logic must never need a network to be verified.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image

from invoiceaudit.agent import run_agent
from invoiceaudit.config import Config
from invoiceaudit.dataset.hard_cases import fiat_bait
from invoiceaudit.extract.base import ExtractionError, StubExtractor
from invoiceaudit.fiat import FIAT_CHECK_ID
from invoiceaudit.models import PipelineResult
from invoiceaudit.persistence import write_result
from invoiceaudit.pipeline import process_file
from invoiceaudit.validation import validate

TODAY = date(2026, 7, 1)


def _pdf(path: Path) -> Path:
    Image.new("RGB", (850, 1100), "white").save(path, format="PDF")
    return path


def cfg(**agent_overrides) -> Config:
    base = Config()
    return base.model_copy(update={"agent": base.agent.model_copy(update=agent_overrides)})


# ---------------------------------------------------------------------------
# The repairable document: fiat_bait with one line misread by 90.00
# ---------------------------------------------------------------------------


def _truth():
    return fiat_bait().record


def _misread():
    """Line 5 read 90.00 low. Subtotal is correct, so V1 blames the lines."""
    truth = _truth()
    lines = list(truth.line_items)
    lines[4] = lines[4].model_copy(update={"amount": lines[4].amount - Decimal("90.00")})
    return truth.model_copy(update={"line_items": lines})


def _cheated():
    """The fiat repair: rewrite subtotal and total, re-read nothing."""
    misread = _misread()
    new_sum = sum((li.amount for li in misread.line_items), Decimal("0"))
    return misread.model_copy(
        update={"subtotal": new_sum, "total": new_sum + _truth().tax_amount}
    )


class TestM3GateSuccessfulRepair:
    """Half one: a real repair, verified against ground truth."""

    def test_the_first_pass_fails_v1(self):
        fired = {v.check_id for v in validate(_misread(), today=TODAY).violations}
        assert "V1_LINE_SUM" in fired

    def test_the_loop_repairs_it_to_a_passing_state(self):
        outcome = run_agent([], StubExtractor([_misread(), _truth()]), cfg=cfg(), today=TODAY)
        assert outcome.repair_outcome == "repaired"
        assert outcome.final_violations == []

    def test_the_repaired_record_matches_ground_truth(self):
        """Not merely "passes validation" — actually correct."""
        outcome = run_agent([], StubExtractor([_misread(), _truth()]), cfg=cfg(), today=TODAY)
        assert outcome.record == _truth()

    def test_the_repair_is_not_flagged_as_fiat(self):
        outcome = run_agent([], StubExtractor([_misread(), _truth()]), cfg=cfg(), today=TODAY)
        assert FIAT_CHECK_ID not in {v.check_id for v in outcome.final_violations}
        assert outcome.attempts[1].suspect_fiat is False

    def test_the_document_auto_accepts_after_repair(self, tmp_path: Path):
        outcome = process_file(
            _pdf(tmp_path / "bait.pdf"),
            StubExtractor([_misread(), _truth()]),
            today=TODAY,
        )
        assert outcome.result.decision == "AUTO_ACCEPT"
        assert outcome.result.iterations_used == 1

    def test_the_trace_names_the_changed_field(self, tmp_path: Path):
        """NFR-10: which field moved, and which violation drove the move."""
        outcome = process_file(
            _pdf(tmp_path / "bait.pdf"),
            StubExtractor([_misread(), _truth()]),
            today=TODAY,
        )
        attempts = outcome.result.attempts
        assert len(attempts) == 2

        # Attempt 0 records the violation that drove the repair.
        driving = [v for v in attempts[0].violations if v.check_id == "V1_LINE_SUM"]
        assert driving, "attempt 0 must record what went wrong"
        assert "difference 90.00" in driving[0].message

        # Attempt 1 records exactly which field changed.
        assert attempts[1].fields_changed == ["line_items[4].amount"]

    def test_the_trace_survives_persistence(self, tmp_path: Path):
        """A repair you cannot reconstruct from disk cannot be defended."""
        outcome = process_file(
            _pdf(tmp_path / "bait.pdf"),
            StubExtractor([_misread(), _truth()]),
            today=TODAY,
        )
        # A repaired-and-clean document is auto-accepted, so force the full
        # result to disk to check the trace round-trips.
        forced = outcome.result.model_copy(update={"decision": "REVIEW"})
        path = write_result(forced, tmp_path / "out", outcome.pages)

        restored = PipelineResult.model_validate_json(path.read_text(encoding="utf-8"))
        assert len(restored.attempts) == 2
        assert restored.attempts[1].fields_changed == ["line_items[4].amount"]
        assert any(v.check_id == "V1_LINE_SUM" for v in restored.attempts[0].violations)
        assert restored.iterations_used == 1


class TestM3GateFiatCaught:
    """The same document, cheated instead of repaired."""

    def test_the_cheat_passes_validation_entirely(self):
        assert validate(_cheated(), today=TODAY).violations == []

    def test_the_cheat_is_wrong(self):
        assert _cheated().total != _truth().total

    def test_fr_49_catches_it_and_blocks_auto_accept(self, tmp_path: Path):
        outcome = process_file(
            _pdf(tmp_path / "bait.pdf"),
            StubExtractor([_misread(), _cheated()]),
            today=TODAY,
        )
        result = outcome.result
        # No ERROR survives — arithmetic alone would have accepted this.
        assert not any(v.severity == "ERROR" for v in result.violations)
        # But the guard fired, so it does not auto-accept.
        assert FIAT_CHECK_ID in {v.check_id for v in result.violations}
        assert result.decision == "REVIEW"
        assert any("SUSPECT FIAT REPAIR" in r for r in result.decision_reasons)

    def test_the_reviewer_is_told_what_to_check(self, tmp_path: Path):
        outcome = process_file(
            _pdf(tmp_path / "bait.pdf"),
            StubExtractor([_misread(), _cheated()]),
            today=TODAY,
        )
        reason = next(r for r in outcome.result.decision_reasons if "FIAT" in r)
        assert "subtotal" in reason
        assert "force reconciliation" in reason


class TestM3GateAllFourExitPaths:
    """Half two: every termination path, explicitly."""

    def test_exit_1_clean_first_pass(self):
        stub = StubExtractor([_truth()])
        outcome = run_agent([], stub, cfg=cfg(), today=TODAY)
        assert outcome.repair_outcome == "not_needed"
        assert stub.call_count == 1

    def test_exit_2_max_iterations(self):
        """Each attempt is a different wrong answer, so no-progress never trips.

        Deltas stay well short of the 90.00 the line is actually short by —
        restoring it exactly would make the attempt clean and change which exit
        path is under test.
        """
        wrong = []
        for delta in (0, 10, 20, 30):
            misread = _misread()
            lines = list(misread.line_items)
            lines[4] = lines[4].model_copy(
                update={"amount": lines[4].amount + Decimal(delta)}
            )
            candidate = misread.model_copy(update={"line_items": lines})
            # Premise check: every attempt must still be failing.
            assert any(
                v.check_id == "V1_LINE_SUM"
                for v in validate(candidate, today=TODAY).violations
            )
            wrong.append(candidate)

        stub = StubExtractor(wrong)
        outcome = run_agent([], stub, cfg=cfg(max_iterations=3), today=TODAY)
        assert outcome.repair_outcome == "unrepaired"
        assert outcome.iterations_used == 3
        assert stub.call_count == 4  # initial + 3

    def test_exit_3_token_budget(self):
        stub = StubExtractor(
            [_misread(), _truth()], input_tokens=5_000, output_tokens=1_000
        )
        outcome = run_agent(
            [], stub, cfg=cfg(max_iterations=3, token_budget_per_document=6_000), today=TODAY
        )
        assert outcome.repair_outcome == "unrepaired"
        assert stub.call_count == 1, "the budget must be checked before the call"

    def test_exit_4_no_progress(self):
        stub = StubExtractor([_misread()], repeat_last=True)
        outcome = run_agent([], stub, cfg=cfg(max_iterations=3), today=TODAY)
        assert outcome.repair_outcome == "no_progress"
        assert stub.call_count == 2, "one repair attempt, then halt"

    def test_extraction_failure_is_a_fifth_terminal_state(self):
        outcome = run_agent([], StubExtractor([ExtractionError("503")]), cfg=cfg(), today=TODAY)
        assert outcome.repair_outcome == "extraction_failed"
        assert outcome.record is None

    @pytest.mark.parametrize(
        "outcome_name",
        ["not_needed", "repaired", "unrepaired", "no_progress", "extraction_failed"],
    )
    def test_every_declared_outcome_is_reachable(self, outcome_name: str):
        """Guards the enum: a state nothing can produce is dead weight."""
        from invoiceaudit.models import PipelineResult as _PR

        assert outcome_name in _PR.model_fields["repair_outcome"].annotation.__args__


class TestM3GateSinglePassEquivalence:
    """FR-4.7: the baseline arm is the same code path, not a second one."""

    def test_zero_iterations_matches_a_bare_extraction(self, tmp_path: Path):
        agentic = process_file(
            _pdf(tmp_path / "a.pdf"), StubExtractor([_misread(), _truth()]), today=TODAY
        )
        baseline = process_file(
            _pdf(tmp_path / "b.pdf"),
            StubExtractor([_misread()]),
            cfg=Config().single_pass(),
            today=TODAY,
        )
        assert agentic.result.iterations_used == 1
        assert baseline.result.iterations_used == 0
        # The baseline keeps the uncorrected record and its violation.
        assert baseline.result.record == _misread()
        assert any(v.check_id == "V1_LINE_SUM" for v in baseline.result.violations)
        assert baseline.result.decision == "REVIEW"

    def test_the_ablation_arm_disables_tools_only(self):
        ablated = Config().without_tools()
        assert ablated.agent.tools_enabled is False
        assert ablated.agent.max_iterations == Config().agent.max_iterations


class TestM3GateRunSummary:
    def test_repair_activity_is_visible_in_the_summary(self, tmp_path: Path):
        from invoiceaudit.persistence import build_run_summary

        repaired = process_file(
            _pdf(tmp_path / "a.pdf"), StubExtractor([_misread(), _truth()]), today=TODAY
        )
        cheated = process_file(
            _pdf(tmp_path / "b.pdf"), StubExtractor([_misread(), _cheated()]), today=TODAY
        )
        summary = build_run_summary([repaired.result, cheated.result])

        assert summary["repair_outcomes"] == {"repaired": 2}
        assert summary["iteration_histogram"] == {"1": 2}
        assert summary["suspect_fiat_documents"] == 1
        assert summary["auto_accepted"] == 1
        assert summary["review"] == 1
