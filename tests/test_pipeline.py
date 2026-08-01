"""Pipeline and CLI â€” FR-1.1, FR-1.5, FR-2.6, and the ingest->validate->route wiring.

The M1 staging (everything to REVIEW with a "validation not implemented"
reason) is gone as of P2; these tests assert the real behaviour.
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
from invoiceaudit.extract.base import ExtractionError, ExtractionResult, StubExtractor
from invoiceaudit.ingestion import IngestionError
from invoiceaudit.pipeline import (
    duplicate_key,
    normalize_vendor,
    process_batch,
    process_file,
)
from invoiceaudit.router import SUSPECT_FIAT_CHECK_ID
from tests.factories import FULL_CONFIDENCE, lines_from, make_record

runner = CliRunner()
TODAY = date(2026, 6, 1)


def _pdf(path: Path) -> Path:
    Image.new("RGB", (850, 1100), "white").save(path, format="PDF")
    return path


class TestNormalizeVendor:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Northwind Consulting", "northwind consulting"),
            ("  NORTHWIND   CONSULTING  ", "northwind consulting"),
            ("Northwind\tConsulting", "northwind consulting"),
        ],
    )
    def test_normalizes_case_and_whitespace(self, raw: str, expected: str):
        assert normalize_vendor(raw) == expected

    def test_duplicate_key_is_case_insensitive_on_both_parts(self):
        assert duplicate_key("Northwind", "NW-1") == duplicate_key(" northwind ", "nw-1")


class TestProcessFileHappyPath:
    def test_clean_invoice_is_auto_accepted(self, tmp_path: Path):
        outcome = process_file(
            _pdf(tmp_path / "a.pdf"), StubExtractor([make_record()]), today=TODAY
        )
        assert outcome.result.decision == "AUTO_ACCEPT"
        assert outcome.result.violations == []
        assert outcome.result.decision_reasons == []

    def test_pages_are_returned_for_persistence(self, tmp_path: Path):
        outcome = process_file(
            _pdf(tmp_path / "a.pdf"), StubExtractor([make_record()]), today=TODAY
        )
        assert outcome.pages is not None
        assert len(outcome.pages) == 1

    def test_v2_skips_are_reported(self, tmp_path: Path):
        """FR-3.1: the services invoice skips V2 once per line."""
        outcome = process_file(
            _pdf(tmp_path / "a.pdf"), StubExtractor([make_record()]), today=TODAY
        )
        assert outcome.skips["V2_LINE_MATH"] == 4

    def test_records_tokens_and_decimal_cost(self, tmp_path: Path):
        outcome = process_file(
            _pdf(tmp_path / "a.pdf"),
            StubExtractor(
                [ExtractionResult(record=make_record(), input_tokens=3300, output_tokens=600)]
            ),
            today=TODAY,
        )
        assert outcome.result.total_input_tokens == 3300
        assert outcome.result.estimated_cost_usd == Decimal("0.00138")
        assert isinstance(outcome.result.estimated_cost_usd, Decimal)

    def test_multipage_is_one_invoice(self, tmp_path: Path):
        target = tmp_path / "multi.pdf"
        images = [Image.new("RGB", (850, 1100), "white") for _ in range(3)]
        images[0].save(target, format="PDF", save_all=True, append_images=images[1:])
        stub = StubExtractor([make_record()])
        process_file(target, stub, today=TODAY)
        assert stub.call_count == 1
        assert stub.calls[0]["page_count"] == 3


class TestProcessFileRouting:
    def test_arithmetic_failure_routes_to_review(self, tmp_path: Path):
        bad = make_record(line_items=lines_from(["90.00", "120.00", "500.00", "340.00"]))
        outcome = process_file(_pdf(tmp_path / "a.pdf"), StubExtractor([bad], repeat_last=True), today=TODAY)
        assert outcome.result.decision == "REVIEW"
        assert any(v.check_id == "V1_LINE_SUM" for v in outcome.result.violations)
        # The loop retried, got the same (correct) extraction, and halted on
        # no-progress rather than burning the remaining budget.
        assert outcome.result.repair_outcome == "no_progress"

    def test_review_reason_is_quantified(self, tmp_path: Path):
        bad = make_record(
            line_items=lines_from(["1140.00"]),
            subtotal=Decimal("1410.00"),
            tax_amount=Decimal("0"),
            total=Decimal("1410.00"),
        )
        outcome = process_file(_pdf(tmp_path / "a.pdf"), StubExtractor([bad], repeat_last=True), today=TODAY)
        # reasons[0] is now the repair note, so search all of them.
        reasons = " | ".join(outcome.result.decision_reasons)
        assert "1,140.00" in reasons and "1,410.00" in reasons

    def test_low_confidence_routes_to_review(self, tmp_path: Path):
        shaky = make_record(field_confidence={**FULL_CONFIDENCE, "subtotal": 0.3})
        outcome = process_file(_pdf(tmp_path / "a.pdf"), StubExtractor([shaky]), today=TODAY)
        assert outcome.result.decision == "REVIEW"
        assert any("low confidence on subtotal" in r for r in outcome.result.decision_reasons)

    def test_high_value_routes_to_review(self, tmp_path: Path):
        big = make_record(
            line_items=lines_from(["20000.00"]),
            subtotal=Decimal("20000.00"),
            tax_amount=Decimal("0"),
            total=Decimal("20000.00"),
        )
        outcome = process_file(_pdf(tmp_path / "a.pdf"), StubExtractor([big]), today=TODAY)
        assert outcome.result.decision == "REVIEW"
        assert any("high-value" in r for r in outcome.result.decision_reasons)

    def test_clean_record_reports_not_needed(self, tmp_path: Path):
        outcome = process_file(
            _pdf(tmp_path / "a.pdf"), StubExtractor([make_record()]), today=TODAY
        )
        assert outcome.result.repair_outcome == "not_needed"


class TestProcessFileFailures:
    def test_corrupt_file_becomes_review_not_a_crash(self, tmp_path: Path):
        """FR-1.5."""
        broken = tmp_path / "broken.pdf"
        broken.write_bytes(b"%PDF-1.7 not really")
        outcome = process_file(broken, StubExtractor([]), today=TODAY)
        assert outcome.result.decision == "REVIEW"
        assert outcome.result.record is None
        assert outcome.result.repair_outcome == "extraction_failed"
        assert "could not read file" in outcome.result.decision_reasons[0]
        assert outcome.pages is None

    def test_missing_file_becomes_review(self, tmp_path: Path):
        outcome = process_file(tmp_path / "nope.pdf", StubExtractor([]), today=TODAY)
        assert outcome.result.decision == "REVIEW"

    def test_extraction_failure_becomes_review(self, tmp_path: Path):
        """FR-2.6."""
        outcome = process_file(
            _pdf(tmp_path / "a.pdf"),
            StubExtractor([ExtractionError("503 after retries")]),
            today=TODAY,
        )
        assert outcome.result.decision == "REVIEW"
        assert outcome.result.repair_outcome == "extraction_failed"
        assert "extraction failed" in outcome.result.decision_reasons[0]

    def test_ingestion_errors_do_not_escape(self, tmp_path: Path):
        broken = tmp_path / "broken.png"
        broken.write_bytes(b"\x89PNG garbage")
        try:
            process_file(broken, StubExtractor([]), today=TODAY)
        except IngestionError:  # pragma: no cover
            pytest.fail("IngestionError escaped process_file")


class TestProcessBatch:
    def test_processes_every_file(self, tmp_path: Path):
        for name in ("a.pdf", "b.pdf", "c.pdf"):
            _pdf(tmp_path / name)
        outcomes, _ = process_batch(
            tmp_path, StubExtractor([make_record() for _ in range(3)]), today=TODAY
        )
        assert len(outcomes) == 3

    def test_v7_fires_on_the_second_identical_invoice(self, tmp_path: Path):
        """The batch loop's `seen` set reaching the validator, end to end."""
        _pdf(tmp_path / "a.pdf")
        _pdf(tmp_path / "b.pdf")
        same = make_record(vendor_name="Northwind", invoice_number="NW-1")
        outcomes, _ = process_batch(tmp_path, StubExtractor([same, same]), today=TODAY)

        first_ids = [v.check_id for v in outcomes[0].result.violations]
        second_ids = [v.check_id for v in outcomes[1].result.violations]
        assert "V7_DUPLICATE" not in first_ids
        assert "V7_DUPLICATE" in second_ids
        assert outcomes[1].result.decision == "REVIEW"

    def test_duplicate_detection_ignores_vendor_casing(self, tmp_path: Path):
        _pdf(tmp_path / "a.pdf")
        _pdf(tmp_path / "b.pdf")
        first = make_record(vendor_name="Northwind Consulting", invoice_number="NW-1")
        second = make_record(vendor_name="  NORTHWIND  CONSULTING ", invoice_number="nw-1")
        outcomes, _ = process_batch(tmp_path, StubExtractor([first, second]), today=TODAY)
        assert any(v.check_id == "V7_DUPLICATE" for v in outcomes[1].result.violations)

    def test_skips_are_aggregated_across_the_batch(self, tmp_path: Path):
        _pdf(tmp_path / "a.pdf")
        _pdf(tmp_path / "b.pdf")
        _, skips = process_batch(
            tmp_path, StubExtractor([make_record(), make_record()]), today=TODAY
        )
        assert skips["V2_LINE_MATH"] == 8  # 4 lines x 2 documents

    def test_a_failed_file_does_not_poison_duplicate_state(self, tmp_path: Path):
        _pdf(tmp_path / "a.pdf")
        (tmp_path / "b.pdf").write_bytes(b"broken")
        _pdf(tmp_path / "c.pdf")
        outcomes, _ = process_batch(
            tmp_path, StubExtractor([make_record(), make_record()]), today=TODAY
        )
        assert len(outcomes) == 3
        assert sum(1 for o in outcomes if o.result.record is None) == 1

    def test_empty_directory_raises(self, tmp_path: Path):
        (tmp_path / "empty").mkdir()
        with pytest.raises(IngestionError):
            process_batch(tmp_path / "empty", StubExtractor([]), today=TODAY)


class TestCli:
    def test_help_lists_the_nfr4_commands(self):
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        for command in ("run", "generate-dataset", "eval"):
            assert command in result.stdout

    def test_run_help_documents_no_repair(self):
        result = runner.invoke(app, ["run", "--help"])
        assert result.exit_code == 0
        assert "--no-repair" in result.stdout

    def test_run_without_api_key_exits_cleanly(self, tmp_path: Path, monkeypatch):
        # chdir into tmp so `.env` is not discoverable — load_api_key reads it,
        # so clearing the env var alone no longer simulates "no key".
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        result = runner.invoke(app, ["run", str(_pdf(tmp_path / "a.pdf"))])
        assert result.exit_code == 2
        assert "OPENAI_API_KEY" in result.output

    def test_run_with_bad_config_exits_cleanly(self, tmp_path: Path):
        config = tmp_path / "config.toml"
        config.write_text("[validation]\namount_tolerance = 0.02\n", encoding="utf-8")
        result = runner.invoke(
            app, ["run", str(_pdf(tmp_path / "a.pdf")), "--config", str(config)]
        )
        assert result.exit_code == 2
        assert "NFR-2" in result.output

    def test_eval_help_documents_its_options(self):
        result = runner.invoke(app, ["eval", "--help"])
        assert result.exit_code == 0
        assert "--dataset" in result.stdout

    def test_eval_without_api_key_exits_cleanly(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        result = runner.invoke(app, ["eval", "--dataset", str(tmp_path)])
        assert result.exit_code == 2
        assert "OPENAI_API_KEY" in result.output

    def test_eval_on_a_missing_dataset_exits_cleanly(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-not-used")
        monkeypatch.setattr(
            "invoiceaudit.__main__.OpenAIExtractorFactory",
            lambda cfg: StubExtractor([]),
        )
        result = runner.invoke(app, ["eval", "--dataset", str(tmp_path / "nope")])
        assert result.exit_code == 2
        assert "documents directory" in result.output


def _fake_extractor(record_factory):
    class _Fake:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def extract(self, pages, violations=None, previous=None):
            return ExtractionResult(
                record=record_factory(), input_tokens=3300, output_tokens=600,
                model_used="fake-model",
            )

    return _Fake


class TestCliRunEndToEnd:
    def test_clean_invoice_is_written_to_accepted(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-not-used")
        monkeypatch.setattr(
            "invoiceaudit.extract.openai_extractor.OpenAIExtractor",
            _fake_extractor(make_record),
        )

        invoices = tmp_path / "in"
        invoices.mkdir()
        _pdf(invoices / "inv_001.pdf")
        out = tmp_path / "out"

        result = runner.invoke(app, ["run", str(invoices), "--output", str(out)])
        assert result.exit_code == 0, result.output
        assert "ACCEPT" in result.output

        accepted = out / "accepted" / "inv_001.json"
        assert accepted.exists()
        payload = json.loads(accepted.read_text(encoding="utf-8"))
        # ERP-ready: the record only, money as exact strings.
        assert payload["subtotal"] == "1140.00"
        assert "decision" not in payload

    def test_failing_invoice_goes_to_review_with_source_image(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-not-used")

        def bad():
            return make_record(line_items=lines_from(["90.00", "120.00", "500.00", "340.00"]))

        monkeypatch.setattr(
            "invoiceaudit.extract.openai_extractor.OpenAIExtractor", _fake_extractor(bad)
        )

        invoices = tmp_path / "in"
        invoices.mkdir()
        _pdf(invoices / "inv_002.pdf")
        out = tmp_path / "out"

        result = runner.invoke(app, ["run", str(invoices), "--output", str(out)])
        assert result.exit_code == 0, result.output
        assert "REVIEW" in result.output

        review = out / "review" / "inv_002.json"
        assert review.exists()
        assert (out / "review" / "inv_002.source.png").exists()

        payload = json.loads(review.read_text(encoding="utf-8"))
        assert payload["decision"] == "REVIEW"
        assert payload["violations"][0]["check_id"] == "V1_LINE_SUM"

    def test_run_summary_carries_the_fr73_payload(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-not-used")
        monkeypatch.setattr(
            "invoiceaudit.extract.openai_extractor.OpenAIExtractor",
            _fake_extractor(make_record),
        )

        invoices = tmp_path / "in"
        invoices.mkdir()
        for index in range(3):
            _pdf(invoices / f"inv_{index}.pdf")
        out = tmp_path / "out"

        runner.invoke(app, ["run", str(invoices), "--output", str(out)])
        summary = json.loads((out / "run_summary.json").read_text(encoding="utf-8"))

        assert summary["documents"] == 3
        # Same vendor+number three times, so V7 fires on documents 2 and 3.
        assert summary["auto_accepted"] == 1
        assert summary["review"] == 2
        assert summary["check_skips"]["V2_LINE_MATH"] == 12
        assert summary["repair_outcomes"] == {"not_needed": 3}
        assert summary["suspect_fiat_documents"] == 0
        assert isinstance(summary["estimated_cost_usd"], str)
        assert summary["latency_ms"]["p50"] >= 0

    def test_no_repair_flag_is_accepted(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-not-used")
        monkeypatch.setattr(
            "invoiceaudit.extract.openai_extractor.OpenAIExtractor",
            _fake_extractor(make_record),
        )
        result = runner.invoke(
            app,
            ["run", str(_pdf(tmp_path / "a.pdf")), "--no-repair", "--output", str(tmp_path / "o")],
        )
        assert result.exit_code == 0, result.output


class TestFiatMarkerInCli:
    def test_suspect_fiat_is_surfaced_distinctly(self, tmp_path: Path, monkeypatch):
        """A suspected fabrication must be visually distinct in the run output."""
        from invoiceaudit.models import RepairAttempt, Violation
        from invoiceaudit.persistence import write_result
        from invoiceaudit.models import PipelineResult

        result = PipelineResult(
            source_file="inv_x.pdf",
            record=make_record(),
            violations=[
                Violation(check_id=SUSPECT_FIAT_CHECK_ID, severity="WARNING", message="m")
            ],
            decision="REVIEW",
            decision_reasons=["SUSPECT FIAT REPAIR"],
            attempts=[
                RepairAttempt(iteration=0, record=make_record()),
                RepairAttempt(iteration=1, record=make_record(), suspect_fiat=True),
            ],
        )
        assert result.suspect_fiat is True
        assert write_result(result, tmp_path).parent.name == "review"
