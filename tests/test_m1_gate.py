"""GATE M1 â€” spec Â§9: "`run` command outputs valid InvoiceRecord JSON for a
scanned image."

What this proves and what it does not:

  PROVEN here â€” the full path from a genuinely degraded scan (rotated,
  JPEG-compressed, noisy) through ingestion, the extractor seam, the pipeline,
  and out to valid on-disk JSON with money as exact Decimal strings.

  PROVEN only under `-m integration` â€” that the real model returns a usable
  record from that image (task P1.6). Everywhere else the provider is faked at
  the `VisionExtractor` seam, so everything except the model itself is
  exercised with no key and no spend.

The degraded fixture is built with Pillow + pypdfium2 + numpy only, so this
gate runs on the host without WeasyPrint.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image
from typer.testing import CliRunner

from invoiceaudit.__main__ import app
from invoiceaudit.dataset.degrade import degrade_pdf
from invoiceaudit.extract.base import ExtractionResult
from invoiceaudit.ingestion import load_pages
from invoiceaudit.models import InvoiceRecord
from tests.factories import make_record

runner = CliRunner()


@pytest.fixture
def scanned_invoice(tmp_path: Path) -> Path:
    """A real degraded scan: rotated, JPEG-compressed, noisy.

    The page is BLANK. That is deliberate and sufficient here: every test using
    this fixture fakes the provider at the `VisionExtractor` seam, so what is
    under test is ingestion + pipeline + serialisation, not reading. Keeping it
    Pillow-only is what lets this gate run on the host without WeasyPrint.

    The live test must NOT use this — see `scanned_real_invoice`.
    """
    source = tmp_path / "clean.pdf"
    Image.new("RGB", (850, 1100), "white").save(source, format="PDF")
    return degrade_pdf(source, tmp_path / "invoice_scan.jpg", seed=1)


@pytest.fixture
def scanned_real_invoice(tmp_path: Path) -> tuple[Path, dict]:
    """A degraded scan of a document that actually has an invoice on it.

    Returns the scan and its ground-truth label.

    `scanned_invoice` cannot serve the live test: a blank page has no line
    items, so a correct extractor raises `ExtractionError` and the test fails
    while the code is behaving exactly as specified. Worse, the test would only
    pass against a model that HALLUCINATES an invoice onto an empty page —
    precisely the behaviour this project exists to prevent.

    Real documents need WeasyPrint (`generate-dataset`) and are gitignored, so
    skip rather than fail when they are absent. This test already requires a
    live API key; requiring a generated dataset is the same kind of
    precondition.
    """
    documents = Path("dataset/documents")
    labels = Path("dataset/labels")
    candidates = sorted(documents.glob("synth_*.pdf"))
    if not candidates:
        pytest.skip(
            "no generated dataset; run `generate-dataset` (needs WeasyPrint) first"
        )

    source = candidates[0]
    label_path = labels / f"{source.stem}.json"
    if not label_path.exists():
        pytest.skip(f"dataset document {source.name} has no matching label")

    scan = degrade_pdf(source, tmp_path / "invoice_scan.jpg", seed=1)
    return scan, json.loads(label_path.read_text(encoding="utf-8"))


class TestM1Gate:
    def test_a_degraded_scan_is_ingestible(self, scanned_invoice: Path):
        pages = load_pages(scanned_invoice)
        assert len(pages) == 1
        assert pages[0].png_bytes.startswith(b"\x89PNG")
        assert pages[0].is_pdf is False

    def test_run_emits_valid_invoicerecord_json_for_a_scanned_image(
        self, scanned_invoice: Path, tmp_path: Path, monkeypatch
    ):
        """The gate itself."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-not-used-provider-is-faked")

        expected = make_record()

        class _FakeExtractor:
            def __init__(self, *args, **kwargs) -> None:
                self.seen_pages = 0

            def extract(self, pages, violations=None, previous=None):
                self.seen_pages = len(pages)
                return ExtractionResult(
                    record=expected,
                    input_tokens=3300,
                    output_tokens=600,
                    latency_ms=1234,
                    model_used="gpt-5.6-luna",
                )

        monkeypatch.setattr(
            "invoiceaudit.extract.openai_extractor.OpenAIExtractor", _FakeExtractor
        )

        out = tmp_path / "out"
        result = runner.invoke(app, ["run", str(scanned_invoice), "--output", str(out)])
        assert result.exit_code == 0, result.output

        # The canonical record is arithmetically clean, so as of P2 it is
        # auto-accepted rather than parked in review.
        payload_path = out / "accepted" / "invoice_scan.json"
        assert payload_path.exists(), "no accepted record JSON was written"

        # The record round-trips back into the domain model â€” i.e. it is a
        # valid InvoiceRecord, not merely valid JSON.
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
        assert InvoiceRecord.model_validate(payload) == expected

        # NFR-2 at the output boundary: money is an exact string, never a float.
        assert payload["subtotal"] == "1140.00"
        assert payload["total"] == "1231.20"
        assert isinstance(payload["line_items"][0]["amount"], str)
        assert not isinstance(payload["subtotal"], float)

        # Cost was computed with Decimal arithmetic and recorded in the summary.
        # Expected value derives from the shipped config's rates so the gate
        # doesn't break every time the configured model (and pricing) changes;
        # what it pins is exact-Decimal cost math, not a particular rate card.
        from invoiceaudit.config import load_config

        pricing = load_config(Path("config.toml")).pricing
        summary = json.loads((out / "run_summary.json").read_text(encoding="utf-8"))
        assert summary["estimated_cost_usd"] == str(pricing.cost(3300, 600))
        assert summary["auto_accepted"] == 1

    def test_no_float_appears_anywhere_in_the_money_paths(
        self, scanned_invoice: Path, tmp_path: Path, monkeypatch
    ):
        """NFR-2 float guard, at the level of the serialized artifact."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-not-used")

        class _FakeExtractor:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def extract(self, pages, violations=None, previous=None):
                return ExtractionResult(record=make_record(), input_tokens=1, output_tokens=1)

        monkeypatch.setattr(
            "invoiceaudit.extract.openai_extractor.OpenAIExtractor", _FakeExtractor
        )

        out = tmp_path / "out"
        runner.invoke(app, ["run", str(scanned_invoice), "--output", str(out)])
        record = json.loads((out / "accepted" / "invoice_scan.json").read_text(encoding="utf-8"))
        summary = json.loads((out / "run_summary.json").read_text(encoding="utf-8"))

        money_values = [
            record["subtotal"],
            record["tax_amount"],
            record["total"],
            summary["estimated_cost_usd"],
            *[li["amount"] for li in record["line_items"]],
        ]
        assert all(isinstance(v, str) for v in money_values), money_values

        # And the values survive as exact Decimals.
        assert Decimal(record["subtotal"]) == Decimal("1140.00")

    def test_batch_over_a_directory_of_scans(self, tmp_path: Path, monkeypatch):
        """FR-1.1: a directory argument."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-not-used")

        source = tmp_path / "clean.pdf"
        Image.new("RGB", (850, 1100), "white").save(source, format="PDF")
        inbox = tmp_path / "inbox"
        inbox.mkdir()
        for index in range(3):
            degrade_pdf(source, inbox / f"scan_{index}.jpg", seed=index)

        class _FakeExtractor:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def extract(self, pages, violations=None, previous=None):
                return ExtractionResult(record=make_record(), input_tokens=100, output_tokens=50)

        monkeypatch.setattr(
            "invoiceaudit.extract.openai_extractor.OpenAIExtractor", _FakeExtractor
        )

        out = tmp_path / "out"
        result = runner.invoke(app, ["run", str(inbox), "--output", str(out)])
        assert result.exit_code == 0, result.output

        summary = json.loads((out / "run_summary.json").read_text(encoding="utf-8"))
        assert summary["documents"] == 3

        # All three scans carry the same vendor + invoice number, so V7 fires on
        # the second and third: one accepted, two held as suspected duplicates.
        assert summary["auto_accepted"] == 1
        assert summary["review"] == 2
        assert len(list((out / "accepted").glob("*.json"))) == 1
        assert len(list((out / "review").glob("*.json"))) == 2


class TestM1GateLive:
    """The half of the gate that needs a real provider (task P1.6)."""

    @pytest.mark.integration
    def test_live_extraction_from_a_scanned_image(
        self, scanned_real_invoice: tuple[Path, dict]
    ):
        """Deselected by default. Run with:
            pytest -m integration
        after setting OPENAI_API_KEY. Closes O-3 and O-5.
        """
        from invoiceaudit.config import load_config
        from invoiceaudit.extract.openai_extractor import OpenAIExtractor

        scan, label = scanned_real_invoice

        cfg = load_config()
        extractor = OpenAIExtractor(cfg)
        result = extractor.extract(load_pages(scan, cfg.ingestion))

        record = result.record
        assert isinstance(record, InvoiceRecord)
        assert record.line_items, "a real invoice must yield line items"

        # Money must survive the boundary as exact Decimal, never a float.
        assert isinstance(record.total, Decimal)
        assert isinstance(record.subtotal, Decimal)
        assert record.total > 0
        assert all(isinstance(item.amount, Decimal) for item in record.line_items)

        # Deliberately NOT asserted: that the values match ground truth. This
        # test answers "does the provider return a usable record" (O-3), and
        # the committed config is sometimes a DEGRADED one (low detail / 90 DPI)
        # chosen precisely to induce misreads. Accuracy against labels is the
        # eval harness's job, measured over 32 documents with a tolerance —
        # asserting it on one live call would make this test a flaky proxy for
        # model quality. Printed instead, so a run still tells you what it saw.
        print(
            f"\nO-3 extracted vs label: "
            f"total {record.total} vs {label['total']}, "
            f"lines {len(record.line_items)} vs {len(label['line_items'])}"
        )

        # O-5: record the measured image-token cost against the ~2,500 estimate.
        assert result.input_tokens > 0
        print(f"O-5 measured input tokens for one page: {result.input_tokens}")
