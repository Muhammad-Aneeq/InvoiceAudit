"""Persistence and run summary — spec FR-7."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image

from invoiceaudit.ingestion import load_pages
from invoiceaudit.models import PipelineResult, RepairAttempt, ToolCall, Violation
from invoiceaudit.persistence import (
    build_run_summary,
    write_result,
    write_run_summary,
)
from invoiceaudit.router import SUSPECT_FIAT_CHECK_ID
from tests.factories import make_record


def _result(**overrides) -> PipelineResult:
    data = {
        "source_file": "dataset/documents/inv_001.pdf",
        "record": make_record(),
        "decision": "AUTO_ACCEPT",
    }
    data.update(overrides)
    return PipelineResult(**data)


@pytest.fixture
def pages(tmp_path: Path):
    target = tmp_path / "src.pdf"
    Image.new("RGB", (850, 1100), "white").save(target, format="PDF")
    return load_pages(target)


class TestWriteAccepted:
    def test_writes_the_clean_record_only(self, tmp_path: Path):
        """FR-7.1: an ERP consumes the record, not our internal result."""
        path = write_result(_result(), tmp_path)
        assert path == tmp_path / "accepted" / "inv_001.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert "vendor_name" in payload
        assert "decision" not in payload
        assert "attempts" not in payload

    def test_money_is_a_string_in_the_erp_ready_output(self, tmp_path: Path):
        """The last place a float could undo the whole trust argument."""
        payload = json.loads(write_result(_result(), tmp_path).read_text(encoding="utf-8"))
        assert payload["subtotal"] == "1140.00"
        assert isinstance(payload["total"], str)
        assert not isinstance(payload["subtotal"], float)

    def test_no_source_image_beside_an_accepted_record(self, tmp_path: Path, pages):
        write_result(_result(), tmp_path, pages)
        assert not list((tmp_path / "accepted").glob("*.png"))


class TestWriteReview:
    def test_writes_the_full_result(self, tmp_path: Path):
        """FR-7.2: violations, reasons and the trace all travel together."""
        result = _result(
            decision="REVIEW",
            decision_reasons=["[V1_LINE_SUM] lines sum to 1,050.00"],
            violations=[Violation(check_id="V1_LINE_SUM", severity="ERROR", message="m")],
            attempts=[RepairAttempt(iteration=0, record=make_record())],
        )
        path = write_result(result, tmp_path)
        assert path == tmp_path / "review" / "inv_001.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["decision"] == "REVIEW"
        assert payload["violations"][0]["check_id"] == "V1_LINE_SUM"
        assert len(payload["attempts"]) == 1

    def test_copies_page_one_beside_the_result(self, tmp_path: Path, pages):
        write_result(_result(decision="REVIEW"), tmp_path, pages)
        image = tmp_path / "review" / "inv_001.source.png"
        assert image.exists()
        assert image.read_bytes() == pages[0].png_bytes

    def test_works_without_pages(self, tmp_path: Path):
        assert write_result(_result(decision="REVIEW"), tmp_path).exists()

    def test_a_none_record_goes_to_review(self, tmp_path: Path):
        result = _result(record=None, decision="REVIEW", repair_outcome="extraction_failed")
        assert write_result(result, tmp_path).parent.name == "review"

    def test_auto_accept_without_a_record_still_goes_to_review(self, tmp_path: Path):
        """Defensive: an AUTO_ACCEPT with no record must not vanish."""
        result = _result(record=None, decision="AUTO_ACCEPT")
        assert write_result(result, tmp_path).parent.name == "review"

    def test_full_repair_trace_survives_the_round_trip(self, tmp_path: Path):
        """FR-7.4 / NFR-10: the audit trail is the point."""
        result = _result(
            decision="REVIEW",
            iterations_used=2,
            repair_outcome="repaired",
            attempts=[
                RepairAttempt(iteration=0, record=make_record(), input_tokens=1000),
                RepairAttempt(
                    iteration=1,
                    record=make_record(subtotal=Decimal("1050.00")),
                    fields_changed=["subtotal", "total"],
                    suspect_fiat=True,
                    reasoning="adjusted subtotal to match line items",
                    tool_calls=[ToolCall(name="crop_region", result_summary="cropped")],
                ),
            ],
        )
        payload = json.loads(write_result(result, tmp_path).read_text(encoding="utf-8"))
        restored = PipelineResult.model_validate(payload)
        assert restored.attempts[1].suspect_fiat is True
        assert restored.attempts[1].fields_changed == ["subtotal", "total"]
        assert restored.attempts[1].reasoning == "adjusted subtotal to match line items"
        assert restored.attempts[1].tool_calls[0].name == "crop_region"


class TestBuildRunSummary:
    def test_counts_and_rates(self):
        results = [_result(), _result(), _result(decision="REVIEW")]
        summary = build_run_summary(results)
        assert summary["documents"] == 3
        assert summary["auto_accepted"] == 2
        assert summary["review"] == 1
        assert summary["accept_rate"] == pytest.approx(0.6667, abs=1e-4)
        assert summary["review_rate"] == pytest.approx(0.3333, abs=1e-4)

    def test_empty_run_reports_none_not_zero(self):
        """A 0% accept rate over zero documents is not a fact about the system."""
        summary = build_run_summary([])
        assert summary["documents"] == 0
        assert summary["accept_rate"] is None
        assert summary["review_rate"] is None

    def test_repair_outcome_distribution(self):
        results = [
            _result(repair_outcome="not_needed"),
            _result(repair_outcome="repaired"),
            _result(repair_outcome="repaired"),
            _result(repair_outcome="unrepaired"),
        ]
        assert build_run_summary(results)["repair_outcomes"] == {
            "not_needed": 1,
            "repaired": 2,
            "unrepaired": 1,
        }

    def test_iteration_histogram_is_numerically_ordered(self):
        results = [_result(iterations_used=n) for n in (3, 0, 1, 0, 2)]
        histogram = build_run_summary(results)["iteration_histogram"]
        assert list(histogram.keys()) == ["0", "1", "2", "3"]
        assert histogram["0"] == 2

    def test_tool_call_counts(self):
        with_tools = _result(
            attempts=[
                RepairAttempt(
                    iteration=0,
                    record=make_record(),
                    tool_calls=[ToolCall(name="crop_region"), ToolCall(name="crop_region")],
                )
            ]
        )
        summary = build_run_summary([with_tools, _result()])
        assert summary["tool_calls"] == 2
        assert summary["documents_using_tools"] == 1

    def test_suspect_fiat_is_counted_per_document_and_per_violation(self):
        flagged = _result(
            decision="REVIEW",
            attempts=[
                RepairAttempt(iteration=0, record=make_record()),
                RepairAttempt(iteration=1, record=make_record(), suspect_fiat=True),
            ],
            violations=[
                Violation(check_id=SUSPECT_FIAT_CHECK_ID, severity="WARNING", message="m")
            ],
        )
        summary = build_run_summary([flagged, _result()])
        assert summary["suspect_fiat_documents"] == 1
        assert summary["suspect_fiat_violations"] == 1

    def test_skip_counts_are_carried_through(self):
        """FR-3.1: a run where checks quietly no-oped must be distinguishable."""
        summary = build_run_summary([_result()], skips={"V2_LINE_MATH": 12, "V5_DATES": 1})
        assert summary["check_skips"] == {"V2_LINE_MATH": 12, "V5_DATES": 1}

    def test_tokens_and_cost(self):
        results = [
            _result(total_input_tokens=3300, total_output_tokens=600, estimated_cost_usd=Decimal("0.0138")),
            _result(total_input_tokens=1000, total_output_tokens=200, estimated_cost_usd=Decimal("0.0044")),
        ]
        summary = build_run_summary(results)
        assert summary["total_input_tokens"] == 4300
        assert summary["total_output_tokens"] == 800
        assert summary["estimated_cost_usd"] == "0.0182"

    def test_cost_is_a_string_not_a_float(self):
        summary = build_run_summary([_result(estimated_cost_usd=Decimal("0.0138"))])
        assert isinstance(summary["estimated_cost_usd"], str)

    def test_latency_percentiles(self):
        results = [_result(total_latency_ms=ms) for ms in (100, 200, 300, 400, 5000)]
        latency = build_run_summary(results)["latency_ms"]
        assert latency["p50"] == 300
        assert latency["p95"] == 5000
        assert latency["total"] == 6000

    def test_latency_on_an_empty_run(self):
        latency = build_run_summary([])["latency_ms"]
        assert latency == {"p50": 0, "p95": 0, "total": 0}

    def test_single_document_percentiles(self):
        latency = build_run_summary([_result(total_latency_ms=42)])["latency_ms"]
        assert latency["p50"] == 42
        assert latency["p95"] == 42

    def test_per_file_decisions(self):
        results = [
            _result(source_file="a.pdf", decision="REVIEW", decision_reasons=["r1", "r2"]),
            _result(source_file="b.pdf"),
        ]
        decisions = build_run_summary(results)["decisions"]
        assert decisions[0]["source_file"] == "a.pdf"
        assert decisions[0]["reasons"] == ["r1", "r2"]
        assert decisions[1]["decision"] == "AUTO_ACCEPT"


class TestWriteRunSummary:
    def test_writes_valid_json(self, tmp_path: Path):
        path = write_run_summary([_result()], tmp_path)
        assert path == tmp_path / "run_summary.json"
        assert json.loads(path.read_text(encoding="utf-8"))["documents"] == 1

    def test_creates_the_directory(self, tmp_path: Path):
        assert write_run_summary([], tmp_path / "deep" / "nested").exists()

    def test_no_float_anywhere_in_the_summary(self, tmp_path: Path):
        """Rates are legitimately floats; money must not be."""
        path = write_run_summary(
            [_result(estimated_cost_usd=Decimal("0.0138"))], tmp_path
        )
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(payload["estimated_cost_usd"], str)
