"""Synthetic invoice generation — spec FR-8.1.

The load-bearing property: **ground truth is computed first, in Decimal, and
the document is rendered from it.** There is no step that reads back what we
rendered, so a label cannot drift from its document. If this were reversed —
render, then parse to build the label — the dataset would inherit exactly the
extraction errors it exists to measure.

WeasyPrint is imported lazily inside the render call so this module (and its
tests) work on a host without Pango/Cairo. Rendering itself happens in the
container.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from invoiceaudit.models import InvoiceRecord, LineItem

TEMPLATE_DIR = Path(__file__).parent / "templates"

#: Three templates, distinct in the ways that break extractors rather than
#: merely in colour (FR-8.1):
#:   modern      — right-aligned totals block, generous whitespace
#:   traditional — fully ruled grid, totals as FOOTER ROWS inside the line table
#:   minimal     — 7.8pt line table, and TAX PRINTED ABOVE SUBTOTAL
TEMPLATES: tuple[str, ...] = (
    "modern.html.j2",
    "traditional.html.j2",
    "minimal.html.j2",
)

CENTS = Decimal("0.01")

VENDOR_WORDS = [
    "Northwind",
    "Acme",
    "Ridgeline",
    "Calder",
    "Beacon",
    "Halcyon",
    "Meridian",
    "Ironwood",
    "Sable",
    "Windrow",
    "Fairhaven",
    "Duskwater",
]
VENDOR_SUFFIXES = ["Consulting", "Supplies", "Logistics", "Partners", "Industries", "Group"]

SERVICE_LINES = [
    "Discovery workshop",
    "Integration build",
    "Service retainer",
    "Data migration",
    "Platform licence",
    "Onboarding support",
    "Quarterly review",
    "Custom reporting",
    "Security audit",
    "Training session",
]
GOODS_LINES = [
    "Widget A",
    "Widget B",
    "Bracket assembly",
    "Cable harness",
    "Mounting kit",
    "Filter cartridge",
    "Drive belt",
    "Sensor module",
]

CURRENCIES = ["USD", "USD", "USD", "EUR", "GBP"]  # weighted toward USD


def money(value: Decimal | int | str) -> Decimal:
    """Round to cents, half-up — the convention printed invoices use."""
    return Decimal(value).quantize(CENTS, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class GeneratedInvoice:
    """A document and its label, produced together."""

    stem: str
    record: InvoiceRecord
    template: str
    document_path: Path
    label_path: Path


def _vendor(rng: random.Random) -> str:
    return f"{rng.choice(VENDOR_WORDS)} {rng.choice(VENDOR_SUFFIXES)}"


def _invoice_number(rng: random.Random, vendor: str) -> str:
    prefix = "".join(word[0] for word in vendor.split()[:2]).upper()
    return f"{prefix}-{rng.randint(1000, 9999)}"


def build_record(rng: random.Random, *, with_quantities: bool | None = None) -> InvoiceRecord:
    """Build a fully consistent record. Arithmetic is exact by construction.

    `with_quantities=False` produces a services invoice with no per-line
    quantity or unit price — the FR-3.1 case V2 must skip, and a shape real
    invoices genuinely use.
    """
    if with_quantities is None:
        with_quantities = rng.random() < 0.5

    vendor = _vendor(rng)
    line_count = rng.randint(2, 6)
    pool = GOODS_LINES if with_quantities else SERVICE_LINES
    descriptions = rng.sample(pool, k=min(line_count, len(pool)))

    line_items: list[LineItem] = []
    for description in descriptions:
        if with_quantities:
            quantity = Decimal(rng.randint(1, 12))
            unit_price = money(Decimal(rng.randint(500, 40_000)) / 100)
            line_items.append(
                LineItem(
                    description=description,
                    quantity=quantity,
                    unit_price=unit_price,
                    # Exact: amount IS quantity * unit_price, so V2 passes.
                    amount=money(quantity * unit_price),
                )
            )
        else:
            line_items.append(
                LineItem(
                    description=description,
                    amount=money(Decimal(rng.randint(5_000, 250_000)) / 100),
                )
            )

    subtotal = money(sum((item.amount for item in line_items), Decimal("0")))
    tax_rate = Decimal(rng.choice(["0", "0.05", "0.07", "0.08", "0.10", "0.20"]))
    tax_amount = money(subtotal * tax_rate)
    total = money(subtotal + tax_amount)

    issued = date(2026, 1, 1) + timedelta(days=rng.randint(0, 150))
    due = issued + timedelta(days=rng.choice([14, 30, 45, 60]))

    return InvoiceRecord(
        vendor_name=vendor,
        invoice_number=_invoice_number(rng, vendor),
        invoice_date=issued,
        due_date=due,
        currency=rng.choice(CURRENCIES),
        line_items=line_items,
        subtotal=subtotal,
        tax_amount=tax_amount,
        total=total,
        # Ground truth carries no confidence: it is what the document says,
        # not what a model thought. An empty dict here keeps label comparison
        # honest — the eval compares values, never confidences.
        field_confidence={},
    )


def _environment() -> Environment:
    return Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        autoescape=True,
        undefined=StrictUndefined,  # a typo'd variable fails loudly
        trim_blocks=True,
        lstrip_blocks=True,
    )


def _format_amount(value: Decimal, currency: str) -> str:
    """Render for display only. Never read back — the label is authoritative."""
    quantized = money(value)
    if currency == "EUR":
        # EU convention: 1.234,56 — exercises the parser's other branch.
        whole, _, fraction = f"{quantized:.2f}".partition(".")
        grouped = f"{int(whole):,}".replace(",", ".")
        return f"{grouped},{fraction}"
    return f"{quantized:,.2f}"


def render_html(record: InvoiceRecord, template_name: str) -> str:
    template = _environment().get_template(template_name)
    symbol = {"USD": "$", "EUR": "€", "GBP": "£"}.get(record.currency, "")
    return template.render(
        record=record,
        currency_symbol=symbol,
        fmt=lambda v: _format_amount(v, record.currency),
        fmt_qty=lambda v: f"{v.normalize():f}" if v is not None else "",
        has_quantities=any(item.quantity is not None for item in record.line_items),
    )


def render_pdf(record: InvoiceRecord, template_name: str, destination: Path) -> Path:
    """Render to PDF. Requires WeasyPrint's native libraries (run in-container)."""
    try:
        from weasyprint import HTML
    except (ImportError, OSError) as exc:  # OSError = missing Pango/Cairo
        raise RuntimeError(
            "WeasyPrint is unavailable (needs Pango/Cairo). Run dataset "
            "generation in the container: "
            "docker compose run --rm app python -m invoiceaudit generate-dataset"
        ) from exc

    destination.parent.mkdir(parents=True, exist_ok=True)
    HTML(string=render_html(record, template_name)).write_pdf(destination)
    return destination


def write_label(record: InvoiceRecord, destination: Path) -> Path:
    """Write ground truth. Money serializes as strings, so the label is exact."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(record.model_dump_json(indent=2), encoding="utf-8")
    return destination


def generate_dataset(
    root: Path | str,
    count: int = 10,
    seed: int = 20260401,
    templates: tuple[str, ...] = TEMPLATES,
) -> list[GeneratedInvoice]:
    """Generate `count` invoices with labels under `root`.

    Seeded, so FR-9.6 reproducibility holds: the same seed yields byte-identical
    labels and the same documents.
    """
    root_path = Path(root)
    documents = root_path / "documents"
    labels = root_path / "labels"
    rng = random.Random(seed)

    created: list[GeneratedInvoice] = []
    for index in range(count):
        record = build_record(rng)
        template = templates[index % len(templates)]
        stem = f"synth_{index:03d}"

        document_path = render_pdf(record, template, documents / f"{stem}.pdf")
        label_path = write_label(record, labels / f"{stem}.json")

        created.append(
            GeneratedInvoice(
                stem=stem,
                record=record,
                template=template,
                document_path=document_path,
                label_path=label_path,
            )
        )

    manifest = root_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "seed": seed,
                "count": len(created),
                "documents": [
                    {"stem": item.stem, "template": item.template} for item in created
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return created


def generate_hard_cases(root: Path | str) -> list[GeneratedInvoice]:
    """Render the purpose-built FR-8.3 / FR-8.4 cases.

    Separate from `generate_dataset` because these are hand-specified, not
    seeded — specific milestone gates depend on specific documents existing,
    so they must not shift when the RNG seed changes.
    """
    from invoiceaudit.dataset.hard_cases import all_hard_cases

    root_path = Path(root)
    documents = root_path / "documents"
    labels = root_path / "labels"

    created: list[GeneratedInvoice] = []
    notes: list[dict[str, object]] = []

    for case in all_hard_cases():
        document_path = render_pdf(case.record, case.template, documents / f"{case.stem}.pdf")
        label_path = write_label(case.record, labels / f"{case.stem}.json")
        created.append(
            GeneratedInvoice(
                stem=case.stem,
                record=case.record,
                template=case.template,
                document_path=document_path,
                label_path=label_path,
            )
        )
        notes.append(
            {
                "stem": case.stem,
                "template": case.template,
                "note": case.note,
                "expects_violations": list(case.expects_violations),
                "degrade": case.degrade,
            }
        )

    # The notes file is documentation for a human reading the dataset later:
    # without it, "why does this invoice not add up?" has no answer.
    (root_path / "hard_cases.json").write_text(
        json.dumps({"cases": notes}, indent=2), encoding="utf-8"
    )
    return created
