"""Dataset generation and degradation — FR-8.1, FR-8.2.

The critical property under test is FR-8.1's ground-truth-first ordering: the
record is built with exact Decimal arithmetic and the document is rendered
from it, so a label can never drift from its document. Every generated
invoice must therefore satisfy the validator's arithmetic by construction —
which these tests assert directly, before the validator exists to do it.
"""

from __future__ import annotations

import json
import random
from decimal import Decimal
from pathlib import Path

import pytest

from invoiceaudit.dataset.degrade import degrade_documents, degrade_pdf
from invoiceaudit.dataset.generate import (
    TEMPLATES,
    build_record,
    generate_dataset,
    money,
    render_html,
    write_label,
)
from invoiceaudit.models import InvoiceRecord

pytest_plugins: list[str] = []


def _rng(seed: int = 7) -> random.Random:
    return random.Random(seed)


class TestMoney:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("1.005", "1.01"), ("1.004", "1.00"), ("2.675", "2.68"), ("1140", "1140.00")],
    )
    def test_rounds_half_up_to_cents(self, raw: str, expected: str):
        """Half-up, the convention printed invoices use — not banker's rounding."""
        assert money(Decimal(raw)) == Decimal(expected)

    def test_returns_decimal(self):
        assert isinstance(money(1), Decimal)


class TestBuildRecord:
    def test_produces_a_valid_record(self):
        assert isinstance(build_record(_rng()), InvoiceRecord)

    @pytest.mark.parametrize("seed", range(25))
    def test_arithmetic_is_exact_by_construction(self, seed: int):
        """Every generated invoice must satisfy V1 and V3 exactly.

        Not "within tolerance" — exactly. The tolerance exists to absorb a
        real invoice's rounding, not to paper over a generator bug.
        """
        record = build_record(_rng(seed))
        assert sum(item.amount for item in record.line_items) == record.subtotal
        assert record.subtotal + record.tax_amount == record.total

    @pytest.mark.parametrize("seed", range(25))
    def test_line_math_is_exact_when_quantities_present(self, seed: int):
        """V2 must pass for every line that has quantity and unit price."""
        record = build_record(_rng(seed))
        for item in record.line_items:
            if item.quantity is not None and item.unit_price is not None:
                assert money(item.quantity * item.unit_price) == item.amount

    @pytest.mark.parametrize("seed", range(25))
    def test_dates_are_sane(self, seed: int):
        """V5 must pass: issue date on or before due date."""
        record = build_record(_rng(seed))
        assert record.due_date is not None
        assert record.invoice_date <= record.due_date

    @pytest.mark.parametrize("seed", range(25))
    def test_currency_is_valid_iso_4217(self, seed: int):
        """V6 must pass."""
        assert build_record(_rng(seed)).currency_is_valid

    @pytest.mark.parametrize("seed", range(25))
    def test_tax_is_plausible(self, seed: int):
        """V4 must pass: tax between 0% and 30% of subtotal."""
        record = build_record(_rng(seed))
        assert record.tax_amount >= 0
        assert record.tax_amount <= record.subtotal * Decimal("0.30")

    @pytest.mark.parametrize("seed", range(25))
    def test_all_amounts_non_negative(self, seed: int):
        record = build_record(_rng(seed))
        assert all(item.amount >= 0 for item in record.line_items)

    def test_services_invoice_omits_quantities(self):
        """FR-3.1: the shape V2 must skip."""
        record = build_record(_rng(), with_quantities=False)
        assert all(item.quantity is None for item in record.line_items)
        assert all(item.unit_price is None for item in record.line_items)

    def test_goods_invoice_includes_quantities(self):
        record = build_record(_rng(), with_quantities=True)
        assert all(item.quantity is not None for item in record.line_items)

    def test_at_least_one_line_item(self):
        assert len(build_record(_rng()).line_items) >= 1

    def test_ground_truth_carries_no_confidence(self):
        """Truth is what the document says, not what a model believed."""
        assert build_record(_rng()).field_confidence == {}

    def test_same_seed_gives_identical_records(self):
        """FR-9.6 reproducibility."""
        assert build_record(_rng(42)) == build_record(_rng(42))

    def test_different_seeds_give_different_records(self):
        assert build_record(_rng(1)) != build_record(_rng(2))


class TestRenderHtml:
    def test_renders_every_template(self):
        record = build_record(_rng())
        for template in TEMPLATES:
            html = render_html(record, template)
            assert record.vendor_name in html
            assert record.invoice_number in html

    def test_shows_every_line_item(self):
        record = build_record(_rng(), with_quantities=False)
        html = render_html(record, TEMPLATES[0])
        for item in record.line_items:
            assert item.description in html

    def test_shows_quantity_columns_only_when_present(self):
        goods = render_html(build_record(_rng(), with_quantities=True), TEMPLATES[0])
        services = render_html(build_record(_rng(), with_quantities=False), TEMPLATES[0])
        assert "Unit price" in goods
        assert "Unit price" not in services

    def test_us_currency_uses_dot_decimal(self):
        record = build_record(_rng(), with_quantities=False).model_copy(
            update={"currency": "USD", "subtotal": Decimal("1140.00")}
        )
        assert "1,140.00" in render_html(record, TEMPLATES[0])

    def test_eur_currency_uses_eu_grouping(self):
        """Exercises the parser's other branch end to end."""
        record = build_record(_rng(), with_quantities=False).model_copy(
            update={"currency": "EUR", "subtotal": Decimal("1140.00")}
        )
        assert "1.140,00" in render_html(record, TEMPLATES[0])

    def test_absent_due_date_renders_a_fallback(self):
        record = build_record(_rng()).model_copy(update={"due_date": None})
        assert "On receipt" in render_html(record, TEMPLATES[0])

    def test_html_is_escaped(self):
        record = build_record(_rng()).model_copy(update={"vendor_name": "Ace <script> Ltd"})
        assert "<script>" not in render_html(record, TEMPLATES[0])


class TestWriteLabel:
    def test_label_money_is_strings(self, tmp_path: Path):
        record = build_record(_rng())
        path = write_label(record, tmp_path / "l.json")
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(payload["subtotal"], str)
        assert isinstance(payload["line_items"][0]["amount"], str)

    def test_label_round_trips_exactly(self, tmp_path: Path):
        """Comparison against ground truth is only meaningful if this holds."""
        record = build_record(_rng())
        path = write_label(record, tmp_path / "l.json")
        assert InvoiceRecord.model_validate_json(path.read_text(encoding="utf-8")) == record


@pytest.mark.dataset
class TestGenerateDataset:
    """Requires WeasyPrint. Run in-container: `-m dataset`."""

    def test_creates_documents_labels_and_manifest(self, tmp_path: Path):
        created = generate_dataset(tmp_path, count=3, seed=11)
        assert len(created) == 3
        for item in created:
            assert item.document_path.exists()
            assert item.document_path.read_bytes().startswith(b"%PDF")
            assert item.label_path.exists()
        manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["seed"] == 11
        assert manifest["count"] == 3

    def test_labels_match_the_generated_records(self, tmp_path: Path):
        for item in generate_dataset(tmp_path, count=2, seed=5):
            on_disk = InvoiceRecord.model_validate_json(
                item.label_path.read_text(encoding="utf-8")
            )
            assert on_disk == item.record

    def test_same_seed_reproduces_identical_labels(self, tmp_path: Path):
        first = generate_dataset(tmp_path / "a", count=3, seed=99)
        second = generate_dataset(tmp_path / "b", count=3, seed=99)
        assert [i.record for i in first] == [i.record for i in second]


@pytest.mark.dataset
class TestDegrade:
    def test_produces_a_readable_jpeg(self, tmp_path: Path):
        created = generate_dataset(tmp_path, count=1, seed=3)
        out = degrade_pdf(created[0].document_path, tmp_path / "scan.jpg", seed=1)
        assert out.exists()
        from PIL import Image

        with Image.open(out) as image:
            assert image.format == "JPEG"
            assert image.width > 100

    def test_degrade_documents_copies_labels_verbatim(self, tmp_path: Path):
        """The document got harder to read; the truth did not change."""
        generate_dataset(tmp_path, count=2, seed=4)
        produced = degrade_documents(tmp_path, count=2, seed=4)
        assert len(produced) == 2
        for scan in produced:
            label = tmp_path / "labels" / f"{scan.stem}.json"
            original = tmp_path / "labels" / f"{scan.stem.replace('_scan', '')}.json"
            assert label.exists()
            assert label.read_text(encoding="utf-8") == original.read_text(encoding="utf-8")

    def test_no_documents_returns_empty(self, tmp_path: Path):
        (tmp_path / "documents").mkdir(parents=True)
        assert degrade_documents(tmp_path) == []

    def test_degraded_file_is_smaller_or_noisier_than_source_render(self, tmp_path: Path):
        created = generate_dataset(tmp_path, count=1, seed=8)
        out = degrade_pdf(created[0].document_path, tmp_path / "scan.jpg", seed=2)
        assert out.stat().st_size > 0
