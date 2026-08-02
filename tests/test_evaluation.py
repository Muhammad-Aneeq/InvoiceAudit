"""Evaluation harness — FR-9.

The metrics tests carry the most weight: `auto_accept_precision` returning
None rather than 1.0 on an empty accepted set, and `fiat_leakage` measuring
detector recall, are the two numbers that decide whether the project's central
claim is reported honestly.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from invoiceaudit.config import Config, EvalConfig
from invoiceaudit.evaluation.compare import (
    COMPARED_FIELDS,
    amounts_match,
    compare_records,
    normalize_text,
    vendor_matches,
)
from invoiceaudit.evaluation.metrics import (
    ArmMetrics,
    DocumentOutcome,
    compute_arm_metrics,
    delta,
)
from invoiceaudit.evaluation.report import build_report, pct, signed_pct
from invoiceaudit.evaluation.runner import (
    AGENTIC,
    BASELINE,
    discover_documents,
    run_evaluation,
    write_raw,
)
from invoiceaudit.evaluation.taxonomy import (
    AMOUNT_ERROR,
    DATE_CONFUSION,
    EXTRACTION_FAILURE,
    LINE_ITEM_MISS,
    TAX_TOTAL_SWAP,
    VENDOR_ID_ERROR,
    classify_document,
    classify_field,
    merge_counts,
)
from invoiceaudit.extract.base import StubExtractor
from invoiceaudit.ingestion import IngestionError
from invoiceaudit.models import PipelineResult, RepairAttempt, Violation
from invoiceaudit.router import SUSPECT_FIAT_CHECK_ID
from tests.factories import lines_from, make_record

TODAY = date(2026, 7, 1)


# ---------------------------------------------------------------------------
# compare
# ---------------------------------------------------------------------------


class TestNormalizeAndVendor:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("  Northwind  Consulting ", "northwind consulting"), ("A\tB", "a b")],
    )
    def test_normalize_text(self, raw: str, expected: str):
        assert normalize_text(raw) == expected

    def test_exact_vendor_match(self):
        assert vendor_matches("Northwind Consulting", "northwind consulting", 0.9)

    def test_near_vendor_match_passes(self):
        """A legal-suffix difference is not an extraction failure."""
        assert vendor_matches("Northwind Consulting Ltd", "Northwind Consulting", 0.85)

    def test_unrelated_vendor_fails(self):
        assert not vendor_matches("Acme Supplies", "Northwind Consulting", 0.9)

    def test_threshold_is_respected(self):
        assert not vendor_matches("Northwind Consulting Limited Group", "Northwind", 0.95)


class TestAmountsMatch:
    def test_exact(self):
        assert amounts_match(Decimal("1.00"), Decimal("1.00"), Decimal("0.01"))

    def test_within_tolerance(self):
        assert amounts_match(Decimal("1.005"), Decimal("1.00"), Decimal("0.01"))

    def test_beyond_tolerance(self):
        assert not amounts_match(Decimal("1.02"), Decimal("1.00"), Decimal("0.01"))

    def test_both_absent(self):
        assert amounts_match(None, None, Decimal("0.01"))

    @pytest.mark.parametrize(
        ("left", "right"), [(None, Decimal("0")), (Decimal("0"), None)]
    )
    def test_absent_versus_zero_is_a_mismatch(self, left, right):
        """FR-3.1's distinction has to survive into eval."""
        assert not amounts_match(left, right, Decimal("0.01"))


class TestCompareRecords:
    def test_identical_records_are_fully_correct(self):
        comparison = compare_records("s", make_record(), make_record())
        assert comparison.fully_correct
        assert comparison.correct_fields == comparison.total_fields
        assert comparison.total_fields == len(COMPARED_FIELDS)

    def test_a_single_wrong_field_breaks_document_accuracy(self):
        comparison = compare_records("s", make_record(total=Decimal("9.99")), make_record())
        assert not comparison.fully_correct
        assert [f.name for f in comparison.wrong_fields] == ["total"]

    def test_extraction_failure_counts_every_field_wrong(self):
        """Dropping failed documents would silently inflate field accuracy."""
        comparison = compare_records("s", None, make_record())
        assert comparison.extraction_failed
        assert comparison.correct_fields == 0
        assert comparison.total_fields == len(COMPARED_FIELDS)
        assert not comparison.fully_correct

    def test_line_count_mismatch_is_caught(self):
        got = make_record(line_items=lines_from(["1140.00"]))
        comparison = compare_records("s", got, make_record())
        assert not any(f.name == "line_items" and f.correct for f in comparison.fields)

    def test_reordered_lines_are_a_mismatch(self):
        """FR-2.3 wants one entry per printed line, in order."""
        reordered = make_record(
            line_items=lines_from(["430.00", "120.00", "500.00", "90.00"])
        )
        comparison = compare_records("s", reordered, make_record())
        assert not any(f.name == "line_items" and f.correct for f in comparison.fields)

    def test_absent_due_date_matches_absent(self):
        comparison = compare_records("s", make_record(due_date=None), make_record(due_date=None))
        assert comparison.fully_correct

    def test_due_date_present_versus_absent_is_wrong(self):
        comparison = compare_records("s", make_record(), make_record(due_date=None))
        assert not comparison.fully_correct

    def test_currency_case_is_ignored(self):
        comparison = compare_records("s", make_record(currency="usd"), make_record())
        assert comparison.fully_correct

    def test_tolerance_is_configurable(self):
        loose = EvalConfig(comparison_tolerance=Decimal("1.00"))
        got = make_record(total=Decimal("1231.70"))
        assert compare_records("s", got, make_record(), loose).fully_correct

    def test_quantity_mismatch_is_caught(self):
        from tests.factories import make_qty_record

        got = make_qty_record()
        lines = list(got.line_items)
        lines[0] = lines[0].model_copy(update={"quantity": Decimal("99")})
        assert not compare_records(
            "s", got.model_copy(update={"line_items": lines}), make_qty_record()
        ).fully_correct


# ---------------------------------------------------------------------------
# taxonomy
# ---------------------------------------------------------------------------


class TestTaxonomy:
    def test_invoice_date_equal_to_due_date_is_date_confusion(self):
        """The signature FR-2.3 rule-1 failure."""
        expected = make_record()
        got = make_record(invoice_date=expected.due_date)
        assert classify_field("invoice_date", got, expected) == DATE_CONFUSION

    def test_any_date_error_is_date_confusion(self):
        got = make_record(invoice_date=date(2020, 1, 1))
        assert classify_field("invoice_date", got, make_record()) == DATE_CONFUSION

    def test_due_date_holding_the_issue_date(self):
        expected = make_record()
        got = make_record(due_date=expected.invoice_date)
        assert classify_field("due_date", got, expected) == DATE_CONFUSION

    def test_missing_line_is_line_item_miss(self):
        got = make_record(line_items=lines_from(["90.00"]))
        assert classify_field("line_items", got, make_record()) == LINE_ITEM_MISS

    def test_same_count_wrong_amount_is_amount_error(self):
        got = make_record(line_items=lines_from(["90.00", "120.00", "500.00", "999.00"]))
        assert classify_field("line_items", got, make_record()) == AMOUNT_ERROR

    def test_tax_holding_the_total_is_a_swap(self):
        expected = make_record()
        got = make_record(tax_amount=expected.total, total=expected.tax_amount)
        assert classify_field("tax_amount", got, expected) == TAX_TOTAL_SWAP

    def test_plain_wrong_total_is_an_amount_error(self):
        got = make_record(total=Decimal("9999.00"))
        assert classify_field("total", got, make_record()) == AMOUNT_ERROR

    def test_currency_is_a_format_error(self):
        assert classify_field("currency", make_record(currency="XYZ"), make_record()) == "format_error"

    @pytest.mark.parametrize("field_name", ["vendor_name", "invoice_number"])
    def test_identity_fields(self, field_name: str):
        assert classify_field(field_name, make_record(), make_record()) == VENDOR_ID_ERROR

    def test_extraction_failure_dominates(self):
        comparison = compare_records("s", None, make_record())
        assert classify_document(comparison, None, make_record()) == {EXTRACTION_FAILURE: 1}

    def test_merge_counts_sums_and_drops_empties(self):
        merged = merge_counts([{AMOUNT_ERROR: 2}, {AMOUNT_ERROR: 1, DATE_CONFUSION: 3}])
        assert merged == {DATE_CONFUSION: 3, AMOUNT_ERROR: 3}

    def test_merge_counts_on_empty_input(self):
        assert merge_counts([]) == {}


# ---------------------------------------------------------------------------
# metrics
# ---------------------------------------------------------------------------


def _outcome(
    stem: str,
    *,
    decision: str = "AUTO_ACCEPT",
    correct: bool = True,
    first_pass_errors: bool = False,
    iterations: int = 0,
    final_errors: bool = False,
    fiat: bool = False,
    repair_outcome: str = "not_needed",
    tool_calls: int = 0,
    tokens: tuple[int, int] = (1000, 200),
    cost: str = "0.00038",
) -> DocumentOutcome:
    from invoiceaudit.models import ToolCall

    first_violations = (
        [Violation(check_id="V1_LINE_SUM", severity="ERROR", message="m")]
        if first_pass_errors
        else []
    )
    final_violations = (
        [Violation(check_id="V1_LINE_SUM", severity="ERROR", message="m")]
        if final_errors
        else []
    )
    if fiat:
        final_violations = final_violations + [
            Violation(check_id=SUSPECT_FIAT_CHECK_ID, severity="WARNING", message="f")
        ]

    attempts = [
        RepairAttempt(
            iteration=0,
            record=make_record(),
            violations=first_violations,
            tool_calls=[ToolCall(name="crop_region") for _ in range(tool_calls)],
        )
    ]
    for i in range(1, iterations + 1):
        attempts.append(RepairAttempt(iteration=i, record=make_record()))

    result = PipelineResult(
        source_file=f"{stem}.pdf",
        record=make_record(),
        violations=final_violations,
        decision=decision,  # type: ignore[arg-type]
        attempts=attempts,
        iterations_used=iterations,
        repair_outcome=repair_outcome,  # type: ignore[arg-type]
        total_input_tokens=tokens[0],
        total_output_tokens=tokens[1],
        estimated_cost_usd=Decimal(cost),
    )
    expected = make_record() if correct else make_record(total=Decimal("1.00"))
    comparison = compare_records(stem, make_record(), expected)
    return DocumentOutcome(stem=stem, result=result, comparison=comparison)


class TestAutoAcceptPrecision:
    """The single most misleading number this project could publish."""

    def test_none_not_one_when_nothing_accepted(self):
        metrics = compute_arm_metrics(
            BASELINE, [_outcome("a", decision="REVIEW"), _outcome("b", decision="REVIEW")]
        )
        assert metrics.auto_accepted == 0
        assert metrics.auto_accept_precision is None, "0 accepted is not 100% precision"

    def test_perfect_precision_when_all_accepted_are_correct(self):
        metrics = compute_arm_metrics(AGENTIC, [_outcome("a"), _outcome("b")])
        assert metrics.auto_accept_precision == 1.0

    def test_precision_drops_when_a_wrong_document_is_accepted(self):
        metrics = compute_arm_metrics(
            AGENTIC, [_outcome("a"), _outcome("b", correct=False)]
        )
        assert metrics.auto_accept_precision == 0.5

    def test_a_wrong_document_held_for_review_does_not_hurt_precision(self):
        metrics = compute_arm_metrics(
            AGENTIC, [_outcome("a"), _outcome("b", correct=False, decision="REVIEW")]
        )
        assert metrics.auto_accept_precision == 1.0


class TestAcceptRateAndCatchRate:
    def test_accept_rate(self):
        metrics = compute_arm_metrics(
            AGENTIC, [_outcome("a"), _outcome("b"), _outcome("c", decision="REVIEW")]
        )
        assert metrics.auto_accept_rate == pytest.approx(0.6667, abs=1e-4)

    def test_catch_rate_counts_wrong_documents_held_back(self):
        metrics = compute_arm_metrics(
            AGENTIC,
            [
                _outcome("a", correct=False, decision="REVIEW"),  # caught
                _outcome("b", correct=False),  # missed
                _outcome("c"),  # correct, irrelevant
            ],
        )
        assert metrics.documents_with_errors == 2
        assert metrics.catch_rate == 0.5

    def test_catch_rate_is_none_with_no_errors(self):
        assert compute_arm_metrics(AGENTIC, [_outcome("a")]).catch_rate is None

    def test_empty_arm_reports_none_everywhere(self):
        metrics = compute_arm_metrics(BASELINE, [])
        assert metrics.document_accuracy is None
        assert metrics.field_accuracy is None
        assert metrics.auto_accept_rate is None
        assert metrics.mean_iterations is None


class TestRepairMetrics:
    def test_repair_yield(self):
        metrics = compute_arm_metrics(
            AGENTIC,
            [
                _outcome("a", first_pass_errors=True, iterations=1, repair_outcome="repaired"),
                _outcome(
                    "b", first_pass_errors=True, iterations=1, final_errors=True,
                    decision="REVIEW", repair_outcome="unrepaired",
                ),
            ],
        )
        assert metrics.first_pass_failures == 2
        assert metrics.repaired == 1
        assert metrics.repair_yield == 0.5

    def test_true_and_false_repair_split(self):
        metrics = compute_arm_metrics(
            AGENTIC,
            [
                _outcome("good", first_pass_errors=True, iterations=1, repair_outcome="repaired"),
                _outcome(
                    "bad", first_pass_errors=True, iterations=1, correct=False,
                    repair_outcome="repaired",
                ),
            ],
        )
        assert metrics.repaired == 2
        assert metrics.true_repairs == 1
        assert metrics.false_repairs == 1
        assert metrics.true_repair_rate == 0.5
        assert metrics.false_repair_rate == 0.5

    def test_a_clean_first_pass_is_not_a_repair(self):
        metrics = compute_arm_metrics(AGENTIC, [_outcome("a")])
        assert metrics.repaired == 0
        assert metrics.repair_yield is None

    def test_zero_iterations_cannot_be_a_repair(self):
        """The baseline arm must never report repairs."""
        metrics = compute_arm_metrics(
            BASELINE,
            [_outcome("a", first_pass_errors=True, final_errors=True, decision="REVIEW")],
        )
        assert metrics.repaired == 0


class TestFiatLeakage:
    """Detector recall — the number that says whether the guard works."""

    def test_leakage_is_zero_when_every_false_repair_is_flagged(self):
        metrics = compute_arm_metrics(
            AGENTIC,
            [
                _outcome(
                    "bad", first_pass_errors=True, iterations=1, correct=False,
                    fiat=True, decision="REVIEW", repair_outcome="repaired",
                )
            ],
        )
        assert metrics.false_repairs == 1
        assert metrics.leaked_false_repairs == 0
        assert metrics.fiat_leakage == 0.0

    def test_leakage_catches_an_unflagged_false_repair(self):
        metrics = compute_arm_metrics(
            AGENTIC,
            [
                _outcome(
                    "leaked", first_pass_errors=True, iterations=1, correct=False,
                    fiat=False, repair_outcome="repaired",
                )
            ],
        )
        assert metrics.false_repairs == 1
        assert metrics.leaked_false_repairs == 1
        assert metrics.fiat_leakage == 1.0

    def test_leakage_is_none_with_no_false_repairs(self):
        metrics = compute_arm_metrics(AGENTIC, [_outcome("a")])
        assert metrics.fiat_leakage is None

    def test_suspect_fiat_rate_is_detector_precision(self):
        metrics = compute_arm_metrics(
            AGENTIC,
            [
                _outcome("truecatch", correct=False, fiat=True, decision="REVIEW"),
                _outcome("falsepos", correct=True, fiat=True, decision="REVIEW"),
            ],
        )
        assert metrics.flagged_fiat == 2
        assert metrics.flagged_and_wrong == 1
        assert metrics.suspect_fiat_rate == 0.5

    def test_precision_and_recall_are_independent(self):
        """A detector can look perfect on precision while missing everything."""
        metrics = compute_arm_metrics(
            AGENTIC,
            [
                # One flagged and genuinely wrong -> precision 1.0
                _outcome(
                    "flagged", first_pass_errors=True, iterations=1, correct=False,
                    fiat=True, decision="REVIEW", repair_outcome="repaired",
                ),
                # Three false repairs it missed entirely -> leakage 0.75
                *[
                    _outcome(
                        f"missed{i}", first_pass_errors=True, iterations=1,
                        correct=False, fiat=False, repair_outcome="repaired",
                    )
                    for i in range(3)
                ],
            ],
        )
        assert metrics.suspect_fiat_rate == 1.0
        assert metrics.fiat_leakage == 0.75


class TestAggregates:
    def test_iteration_histogram_and_mean(self):
        metrics = compute_arm_metrics(
            AGENTIC,
            [_outcome("a", iterations=0), _outcome("b", iterations=2), _outcome("c", iterations=1)],
        )
        assert metrics.iteration_histogram == {"0": 1, "1": 1, "2": 1}
        assert metrics.mean_iterations == 1.0

    def test_tool_usage(self):
        metrics = compute_arm_metrics(
            AGENTIC, [_outcome("a", tool_calls=2), _outcome("b", tool_calls=0)]
        )
        assert metrics.tool_calls == 2
        assert metrics.documents_using_tools == 1

    def test_tokens_and_cost_accumulate(self):
        metrics = compute_arm_metrics(
            AGENTIC,
            [_outcome("a", tokens=(3000, 500), cost="0.001"), _outcome("b", tokens=(1000, 100), cost="0.0005")],
        )
        assert metrics.total_input_tokens == 4000
        assert metrics.estimated_cost_usd == Decimal("0.0015")

    def test_no_progress_is_counted(self):
        metrics = compute_arm_metrics(
            AGENTIC,
            [_outcome("a", first_pass_errors=True, iterations=1, final_errors=True,
                      decision="REVIEW", repair_outcome="no_progress")],
        )
        assert metrics.no_progress == 1

    def test_to_dict_serializes_cost_as_a_string(self):
        payload = compute_arm_metrics(AGENTIC, [_outcome("a")]).to_dict()
        assert isinstance(payload["estimated_cost_usd"], str)


class TestDelta:
    def test_signed_difference(self):
        assert delta(0.9, 0.8) == pytest.approx(0.1)
        assert delta(0.8, 0.9) == pytest.approx(-0.1)

    @pytest.mark.parametrize(("a", "b"), [(None, 0.5), (0.5, None), (None, None)])
    def test_none_propagates(self, a, b):
        assert delta(a, b) is None


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------


def _dataset(tmp_path: Path, count: int = 3) -> Path:
    from PIL import Image

    root = tmp_path / "ds"
    (root / "documents").mkdir(parents=True)
    (root / "labels").mkdir(parents=True)
    for index in range(count):
        stem = f"doc_{index}"
        Image.new("RGB", (850, 1100), "white").save(
            root / "documents" / f"{stem}.pdf", format="PDF"
        )
        record = make_record(invoice_number=f"NW-{index}")
        (root / "labels" / f"{stem}.json").write_text(
            record.model_dump_json(indent=2), encoding="utf-8"
        )
    return root


class TestDiscoverDocuments:
    def test_pairs_documents_with_labels(self, tmp_path: Path):
        found = discover_documents(_dataset(tmp_path, 3))
        assert [d.stem for d in found] == ["doc_0", "doc_1", "doc_2"]

    def test_unlabelled_documents_are_skipped(self, tmp_path: Path):
        from PIL import Image

        root = _dataset(tmp_path, 2)
        Image.new("RGB", (850, 1100), "white").save(
            root / "documents" / "orphan.pdf", format="PDF"
        )
        assert len(discover_documents(root)) == 2

    def test_missing_documents_directory_raises(self, tmp_path: Path):
        with pytest.raises(IngestionError, match="no documents directory"):
            discover_documents(tmp_path / "nothing")

    def test_no_labelled_documents_raises(self, tmp_path: Path):
        (tmp_path / "documents").mkdir()
        (tmp_path / "labels").mkdir()
        with pytest.raises(IngestionError, match="no labelled documents"):
            discover_documents(tmp_path)


class TestRunEvaluation:
    def test_runs_both_arms(self, tmp_path: Path):
        root = _dataset(tmp_path, 2)
        records = [make_record(invoice_number=f"NW-{i}") for i in range(2)]
        stub = StubExtractor(records * 4, repeat_last=True)
        result = run_evaluation(
            root, stub, Config().model_copy(update={"eval": EvalConfig(run_tool_ablation=False)}),
            today=TODAY,
        )
        assert set(result.arms) == {BASELINE, AGENTIC}
        assert result.document_count == 2

    def test_ablation_arm_is_added_when_configured(self, tmp_path: Path):
        root = _dataset(tmp_path, 1)
        stub = StubExtractor([make_record(invoice_number="NW-0")], repeat_last=True)
        result = run_evaluation(root, stub, Config(), today=TODAY)
        assert "agentic_notools" in result.arms

    def test_arm_configs_are_bound_into_the_extractor(self, tmp_path: Path):
        """Each arm's config must reach the extractor, not just `run_agent`.

        Regression guard: tool availability is decided inside the extractor
        from the config IT holds, so a runner that only varied the config
        passed to `run_agent` left the no-tools ablation arm running with
        tools silently enabled (found on a live run — the ablation measured
        nothing but sampling noise).
        """

        class _RecordingStub(StubExtractor):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.bound_configs: list[Config] = []

            def with_config(self, cfg: Config) -> "StubExtractor":
                self.bound_configs.append(cfg)
                return self

        root = _dataset(tmp_path, 1)
        stub = _RecordingStub([make_record(invoice_number="NW-0")], repeat_last=True)
        run_evaluation(root, stub, Config(), today=TODAY)

        assert len(stub.bound_configs) == 3  # baseline, agentic, notools
        baseline_cfg, agentic_cfg, notools_cfg = stub.bound_configs
        assert baseline_cfg.agent.max_iterations == 0  # FR-4.7 single-pass
        assert agentic_cfg.agent.tools_enabled is True
        assert notools_cfg.agent.tools_enabled is False  # FR-5.3 ablation

    def test_each_arm_gets_its_own_duplicate_state(self, tmp_path: Path):
        """Sharing `seen` would make arm 2 report arm 1's documents as dupes."""
        root = _dataset(tmp_path, 2)
        stub = StubExtractor(
            [make_record(invoice_number=f"NW-{i}") for i in range(2)] * 4, repeat_last=True
        )
        result = run_evaluation(
            root, stub, Config().model_copy(update={"eval": EvalConfig(run_tool_ablation=False)}),
            today=TODAY,
        )
        for arm in result.arms.values():
            flagged = [
                o for o in arm.outcomes
                if any(v.check_id == "V7_DUPLICATE" for v in o.result.violations)
            ]
            assert not flagged, f"{arm.arm} saw phantom duplicates"

    def test_reproducibility_block_is_recorded(self, tmp_path: Path):
        root = _dataset(tmp_path, 1)
        stub = StubExtractor([make_record(invoice_number="NW-0")], repeat_last=True)
        result = run_evaluation(root, stub, Config(), today=TODAY)
        repro = result.reproducibility
        assert repro["configured_model"] == "gpt-5.6-luna"
        assert "not supported" in str(repro["temperature"])
        assert repro["max_iterations"] == 3

    def test_write_raw_produces_valid_json(self, tmp_path: Path):
        root = _dataset(tmp_path, 1)
        stub = StubExtractor([make_record(invoice_number="NW-0")], repeat_last=True)
        result = run_evaluation(root, stub, Config(), today=TODAY)
        path = write_raw(result, tmp_path / "metrics.json")
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["documents"] == 1
        assert BASELINE in payload["arms"]


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------


class TestFormatting:
    def test_none_renders_as_na_with_a_reason(self):
        assert pct(None, "0 accepted") == "n/a (0 accepted)"

    def test_none_never_renders_as_a_percentage(self):
        assert "%" not in pct(None)

    def test_percentage_formatting(self):
        assert pct(0.9567) == "95.7%"

    def test_signed_delta_formatting(self):
        assert signed_pct(0.05) == "+5.0pp"
        assert signed_pct(-0.05) == "-5.0pp"
        assert signed_pct(None) == "n/a"


class TestBuildReport:
    def _result(self, tmp_path: Path, records=None):
        root = _dataset(tmp_path, 2)
        supplied = records or [make_record(invoice_number=f"NW-{i}") for i in range(2)]
        stub = StubExtractor(supplied * 4, repeat_last=True)
        return run_evaluation(
            root, stub, Config().model_copy(update={"eval": EvalConfig(run_tool_ablation=False)}),
            today=TODAY,
        )

    def test_report_contains_the_headline_table(self, tmp_path: Path):
        text = build_report(self._result(tmp_path))
        assert "Single-pass baseline" in text
        assert "Auto-accept precision" in text
        assert "Auto-accept rate" in text

    def test_report_states_the_m4_verdict(self, tmp_path: Path):
        text = build_report(self._result(tmp_path))
        assert "M4 acceptance" in text
        assert "Precision:" in text
        assert "Accept rate:" in text

    def test_report_includes_the_fiat_metrics(self, tmp_path: Path):
        text = build_report(self._result(tmp_path))
        assert "Fiat leakage" in text
        assert "False-repair rate" in text

    def test_report_records_reproducibility_and_the_temperature_caveat(self, tmp_path: Path):
        text = build_report(self._result(tmp_path))
        assert "Reproducibility" in text
        assert "temperature" in text

    def test_report_is_valid_markdown_headings(self, tmp_path: Path):
        text = build_report(self._result(tmp_path))
        assert text.startswith("# InvoiceAudit")
        assert text.count("\n## ") >= 4
