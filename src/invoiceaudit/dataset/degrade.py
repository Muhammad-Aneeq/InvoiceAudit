"""Degradation — spec FR-8.2.

Turns clean synthetic PDFs into plausible "scanned" versions: rasterize,
rotate slightly, JPEG-compress, add sensor noise.

The label is copied unchanged. That is the point of degrading a *generated*
document rather than a found one — the ground truth is still exactly known
even though the image is now hard to read, so a failure here is unambiguously
an extraction failure.
"""

from __future__ import annotations

import io
import random
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from PIL import Image

DEFAULT_DPI = 200
SCAN_SUFFIX = "_scan"


def _render_first_page(pdf_path: Path, dpi: int) -> Image.Image:
    document = pdfium.PdfDocument(pdf_path)
    try:
        return document[0].render(scale=dpi / 72).to_pil().convert("RGB")
    finally:
        document.close()


def _rotate(image: Image.Image, degrees: float) -> Image.Image:
    # expand=False keeps page dimensions; white fill so the corners look like
    # paper against a scanner bed rather than black voids.
    return image.rotate(degrees, resample=Image.BICUBIC, expand=False, fillcolor=(255, 255, 255))


def _add_noise(image: Image.Image, sigma: float, rng: random.Random) -> Image.Image:
    array = np.asarray(image, dtype=np.int16)
    generator = np.random.default_rng(rng.randrange(2**32))
    noise = generator.normal(0.0, sigma, array.shape)
    noisy = np.clip(array + noise, 0, 255).astype(np.uint8)
    return Image.fromarray(noisy, mode="RGB")


def _jpeg_roundtrip(image: Image.Image, quality: int) -> Image.Image:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    buffer.seek(0)
    with Image.open(buffer) as reopened:
        reopened.load()
        return reopened.convert("RGB")


def degrade_pdf(
    pdf_path: Path,
    destination: Path,
    seed: int = 0,
    dpi: int = DEFAULT_DPI,
) -> Path:
    """Write a degraded JPEG of `pdf_path`'s first page to `destination`."""
    rng = random.Random(seed)

    image = _render_first_page(pdf_path, dpi)
    image = _rotate(image, rng.uniform(-2.0, 2.0))  # FR-8.2: +/- 2 degrees
    image = _add_noise(image, sigma=rng.uniform(3.0, 7.0), rng=rng)
    image = _jpeg_roundtrip(image, quality=rng.randint(55, 72))

    destination.parent.mkdir(parents=True, exist_ok=True)
    image.save(destination, format="JPEG", quality=rng.randint(60, 75))
    return destination


def degrade_documents(
    root: Path | str,
    count: int = 2,
    seed: int = 20260401,
) -> list[Path]:
    """Degrade the first `count` synthetic PDFs, copying their labels across."""
    root_path = Path(root)
    documents = root_path / "documents"
    labels = root_path / "labels"

    candidates = sorted(p for p in documents.glob("synth_*.pdf"))
    if not candidates:
        return []

    produced: list[Path] = []
    for index, pdf_path in enumerate(candidates[:count]):
        stem = f"{pdf_path.stem}{SCAN_SUFFIX}"
        produced.append(
            degrade_pdf(pdf_path, documents / f"{stem}.jpg", seed=seed + index)
        )

        _copy_label(labels, pdf_path.stem, stem)

    return produced


def degrade_hard_cases(root: Path | str, seed: int = 20260401) -> list[Path]:
    """Degrade only the hard cases flagged `degrade=True`.

    Those are the FR-8.4 legible-but-hard documents (dense small print). They
    matter degraded rather than clean: a crisp 300-DPI render of small text is
    easy, and the crop tool only earns its place when the text is marginal.
    """
    from invoiceaudit.dataset.hard_cases import all_hard_cases

    root_path = Path(root)
    documents = root_path / "documents"
    labels = root_path / "labels"

    produced: list[Path] = []
    for index, case in enumerate(c for c in all_hard_cases() if c.degrade):
        source = documents / f"{case.stem}.pdf"
        if not source.exists():
            continue
        stem = f"{case.stem}{SCAN_SUFFIX}"
        produced.append(degrade_pdf(source, documents / f"{stem}.jpg", seed=seed + 500 + index))
        _copy_label(labels, case.stem, stem)

    return produced


def _copy_label(labels: Path, source_stem: str, target_stem: str) -> None:
    """Copy a label verbatim.

    The document got harder to read; the truth did not change. That is exactly
    what makes a degraded-document failure attributable to extraction rather
    than to the label.
    """
    source = labels / f"{source_stem}.json"
    if source.exists():
        (labels / f"{target_stem}.json").write_text(
            source.read_text(encoding="utf-8"), encoding="utf-8"
        )
