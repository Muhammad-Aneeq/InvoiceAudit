"""GATE M2 â€” spec Â§9.

Acceptance: "an invoice with a deliberately corrupted subtotal is routed to
REVIEW with a quantified V1 message; a clean invoice is AUTO_ACCEPTed."

Both halves run fully offline. The provider is faked at the `VisionExtractor`
seam and returns the hard case's ground-truth record verbatim â€” i.e. a
PERFECT extraction. The point of the corrupted-subtotal document is that a
perfect extraction still fails V1, because the document itself does not add
up. That is the caught-failure demo, and it is also a real scenario: vendors
make arithmetic errors.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image
from typer.testing import CliRunner

from invoiceaudit.__main__ import app
from invoiceaudit.dataset.hard_cases import (
    credit_line,
    high_value,
    tax_total_swap,
    transposed_subtotal,
    zero_tax,
)
from invoiceaudit.extract.base import ExtractionResult, StubExtractor
from invoiceaudit.models import InvoiceRecord
from invoiceaudit.pipeline import process_file
from tests.factories import make_record

runner = CliRunner()
TODAY = date(2026, 7, 1)


def _pdf(path: Path) -> Path:
    Image.new("RGB", (850, 1100), "white").save(path, format="PDF")
    return path


def _fake_extractor_returning(record: InvoiceRecord):
    class _Fake:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def extract(self, pages, violations=None, previous=None):
            return ExtractionResult(
                record=record, input_tokens=3300, output_tokens=600, model_used="fake"
            )

    return _Fake


class TestM2GateCorruptedSubtotal:
    """Half one of the gate."""

    def test_routes_to_review_with_a_quantified_v1_message(self, tmp_path: Path):
        case = transposed_subtotal()
        outcome = process_file(
            _pdf(tmp_path / "corrupt.pdf"),
            StubExtractor([case.record], repeat_last=True),
            seen=frozenset(),
            today=TODAY,
        )
        result = outcome.result

        assert result.decision == "REVIEW"

        v1 = next(v for v in result.violations if v.check_id == "V1_LINE_SUM")
        assert v1.severity == "ERROR"
        # Quantified per FR-3.2: both figures, the delta, and the likely cause.
        assert "1,140.00" in v1.message
        assert "1,410.00" in v1.message
        assert "270.00" in v1.message
        assert "transposition" in v1.message

        # FR-6.3: the reason reaches the human, not just the violation list.
        assert any("V1_LINE_SUM" in reason for reason in result.decision_reasons)
        assert any("270.00" in reason for reason in result.decision_reasons)

    def test_only_v1_fires(self, tmp_path: Path):
        """The vendor's error propagated consistently, so V3 must stay quiet."""
        case = transposed_subtotal()
        outcome = process_file(
            _pdf(tmp_path / "corrupt.pdf"), StubExtractor([case.record], repeat_last=True), today=TODAY
        )
        assert {v.check_id for v in outcome.result.violations} == {"V1_LINE_SUM"}

    def test_written_to_review_with_the_source_image(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-not-used")
        monkeypatch.setattr(
            "invoiceaudit.extract.openai_extractor.OpenAIExtractor",
            _fake_extractor_returning(transposed_subtotal().record),
        )

        inbox = tmp_path / "in"
        inbox.mkdir()
        _pdf(inbox / "corrupt.pdf")
        out = tmp_path / "out"

        result = runner.invoke(app, ["run", str(inbox), "--output", str(out)])
        assert result.exit_code == 0, result.output
        assert "REVIEW" in result.output

        payload = json.loads((out / "review" / "corrupt.json").read_text(encoding="utf-8"))
        assert payload["decision"] == "REVIEW"
        assert payload["violations"][0]["check_id"] == "V1_LINE_SUM"
        assert (out / "review" / "corrupt.source.png").exists()
        assert not (out / "accepted").exists() or not list((out / "accepted").glob("*.json"))


class TestM2GateCleanInvoice:
    """Half two of the gate."""

    def test_clean_invoice_is_auto_accepted(self, tmp_path: Path):
        outcome = process_file(
            _pdf(tmp_path / "clean.pdf"), StubExtractor([make_record()]), today=TODAY
        )
        assert outcome.result.decision == "AUTO_ACCEPT"
        assert outcome.result.violations == []
        assert outcome.result.decision_reasons == []

    def test_accepted_record_is_erp_ready(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-not-used")
        monkeypatch.setattr(
            "invoiceaudit.extract.openai_extractor.OpenAIExtractor",
            _fake_extractor_returning(make_record()),
        )

        inbox = tmp_path / "in"
        inbox.mkdir()
        _pdf(inbox / "clean.pdf")
        out = tmp_path / "out"

        result = runner.invoke(app, ["run", str(inbox), "--output", str(out)])
        assert result.exit_code == 0, result.output
        assert "ACCEPT" in result.output

        payload = json.loads((out / "accepted" / "clean.json").read_text(encoding="utf-8"))
        # The record alone, money as exact strings.
        assert "decision" not in payload
        assert payload["subtotal"] == "1140.00"
        assert Decimal(payload["total"]) == Decimal("1231.20")

    @pytest.mark.parametrize("case_factory", [zero_tax, credit_line])
    def test_other_clean_hard_cases_are_also_accepted(self, tmp_path: Path, case_factory):
        """Zero tax and credit lines must not be false positives."""
        case = case_factory()
        outcome = process_file(
            _pdf(tmp_path / "c.pdf"), StubExtractor([case.record]), today=TODAY
        )
        assert outcome.result.decision == "AUTO_ACCEPT", outcome.result.decision_reasons


class TestM2GatePolicyRouting:
    """Documents that are arithmetically clean but still must not auto-accept."""

    def test_high_value_is_held_for_policy_review(self, tmp_path: Path):
        case = high_value()
        outcome = process_file(
            _pdf(tmp_path / "big.pdf"), StubExtractor([case.record]), today=TODAY
        )
        assert outcome.result.decision == "REVIEW"
        assert outcome.result.violations == []  # nothing wrong, just large
        assert any("high-value" in r for r in outcome.result.decision_reasons)

    def test_tax_total_swap_is_caught(self, tmp_path: Path):
        case = tax_total_swap()
        outcome = process_file(
            _pdf(tmp_path / "swap.pdf"), StubExtractor([case.record], repeat_last=True), today=TODAY
        )
        fired = {v.check_id for v in outcome.result.violations}
        assert fired == {"V3_TOTAL", "V4_TAX_PLAUSIBILITY"}
        assert outcome.result.decision == "REVIEW"
        assert any("tax/total swap" in r for r in outcome.result.decision_reasons)


class TestM2GateBatchSummary:
    def test_a_mixed_batch_reports_the_right_split(self, tmp_path: Path, monkeypatch):
        """End to end: clean accepted, corrupted held, summary reflects both."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-not-used")

        corrupt = transposed_subtotal().record
        clean = make_record()

        class _Fake:
            """Clean on the first call; corrupt thereafter.

            The CLI builds one extractor for the whole batch, and the corrupt
            document is retried by the loop, so a pop-from-list fake would run
            dry. Call-index keying survives however many iterations the loop
            decides to spend.
            """

            def __init__(self, *args, **kwargs) -> None:
                self.calls = 0

            def extract(self, pages, violations=None, previous=None):
                self.calls += 1
                record = clean if self.calls == 1 else corrupt
                return ExtractionResult(record=record, input_tokens=3300, output_tokens=600)

        monkeypatch.setattr("invoiceaudit.extract.openai_extractor.OpenAIExtractor", _Fake)

        inbox = tmp_path / "in"
        inbox.mkdir()
        _pdf(inbox / "a_clean.pdf")
        _pdf(inbox / "b_corrupt.pdf")
        out = tmp_path / "out"

        result = runner.invoke(app, ["run", str(inbox), "--output", str(out)])
        assert result.exit_code == 0, result.output

        summary = json.loads((out / "run_summary.json").read_text(encoding="utf-8"))
        assert summary["documents"] == 2
        assert summary["auto_accepted"] == 1
        assert summary["review"] == 1
        assert summary["accept_rate"] == 0.5
        assert summary["repair_outcomes"] == {"no_progress": 1, "not_needed": 1}
        assert summary["suspect_fiat_documents"] == 0
        # FR-3.1: skips are visible, so a quietly no-oping run is detectable.
        assert summary["check_skips"]["V2_LINE_MATH"] == 8
        # Every REVIEW carries a reason (FR-6.3).
        review_entry = next(d for d in summary["decisions"] if d["decision"] == "REVIEW")
        assert review_entry["reasons"]
