"""Module 1 — ingestion. Spec FR-1.

Turns a PDF or a photo into normalized page images. Pages are returned
together and held in memory for the whole agent loop (FR-1.6): repair
iterations and crop calls must never re-render from disk, both for speed and
because a second render is a chance for the images to differ.

`PageImage` keeps a reference back to its source so `crop_page` can re-render
a region at genuinely higher resolution for a PDF, rather than upscaling
pixels that were already thrown away. That is what makes FR-5's crop tool
worth having.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageOps, UnidentifiedImageError

from invoiceaudit.config import IngestionConfig

SUPPORTED_SUFFIXES: frozenset[str] = frozenset({".pdf", ".png", ".jpg", ".jpeg", ".webp"})

PDF_POINTS_PER_INCH = 72


class IngestionError(Exception):
    """Input could not be read.

    Callers convert this into a REVIEW result with a clear reason — never a
    crash (FR-1.5). An unreadable invoice is an expected outcome of a batch
    run, not an exceptional one.
    """


@dataclass(frozen=True)
class PageImage:
    """One rendered page, plus what is needed to re-render a region of it."""

    png_bytes: bytes
    width: int
    height: int
    page_index: int
    source: Path
    is_pdf: bool

    @property
    def size_bytes(self) -> int:
        return len(self.png_bytes)


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def iter_input_files(path: Path | str) -> list[Path]:
    """Resolve a CLI argument into a sorted list of input files (FR-1.1).

    A directory yields its supported files, non-recursively and sorted so a
    batch run is deterministic — which matters because V7's duplicate check is
    order-sensitive.
    """
    resolved = Path(path)
    if not resolved.exists():
        raise IngestionError(f"path does not exist: {resolved}")

    if resolved.is_file():
        if resolved.suffix.lower() not in SUPPORTED_SUFFIXES:
            raise IngestionError(
                f"unsupported file type {resolved.suffix!r}; "
                f"supported: {', '.join(sorted(SUPPORTED_SUFFIXES))}"
            )
        return [resolved]

    files = sorted(p for p in resolved.iterdir() if p.suffix.lower() in SUPPORTED_SUFFIXES)
    if not files:
        raise IngestionError(f"no supported files found in {resolved}")
    return files


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def load_pages(path: Path | str, cfg: IngestionConfig | None = None) -> list[PageImage]:
    """Render every page of one input file to a normalized PNG.

    All pages of a file belong to one invoice (FR-1.4).
    """
    config = cfg or IngestionConfig()
    resolved = Path(path)

    if not resolved.exists():
        raise IngestionError(f"path does not exist: {resolved}")
    if resolved.is_dir():
        raise IngestionError(f"expected a file, got a directory: {resolved}")

    suffix = resolved.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise IngestionError(f"unsupported file type {suffix!r}: {resolved}")

    if suffix == ".pdf":
        return _load_pdf(resolved, config)
    return _load_raster(resolved, config)


def _load_pdf(path: Path, cfg: IngestionConfig) -> list[PageImage]:
    scale = cfg.dpi / PDF_POINTS_PER_INCH
    try:
        document = pdfium.PdfDocument(path)
    except Exception as exc:  # pypdfium2 raises a variety of native errors
        raise IngestionError(f"cannot open PDF {path.name}: {exc}") from exc

    try:
        page_count = len(document)
        if page_count == 0:
            raise IngestionError(f"PDF {path.name} has no pages")

        pages: list[PageImage] = []
        for index in range(page_count):
            try:
                bitmap = document[index].render(scale=scale)
                image = bitmap.to_pil()
            except Exception as exc:
                raise IngestionError(
                    f"cannot render page {index + 1} of {path.name}: {exc}"
                ) from exc
            pages.append(_finalize(image, cfg, index, path, is_pdf=True))
        return pages
    finally:
        document.close()


def _load_raster(path: Path, cfg: IngestionConfig) -> list[PageImage]:
    try:
        with Image.open(path) as image:
            image.load()
            # Phone photos carry orientation in EXIF; without this a sideways
            # invoice reaches the model sideways.
            normalized = ImageOps.exif_transpose(image)
            return [_finalize(normalized, cfg, 0, path, is_pdf=False)]
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise IngestionError(f"cannot read image {path.name}: {exc}") from exc


def _finalize(
    image: Image.Image, cfg: IngestionConfig, page_index: int, source: Path, *, is_pdf: bool
) -> PageImage:
    prepared = image.convert("RGB")
    prepared = _downscale(prepared, cfg.max_image_edge)
    buffer = io.BytesIO()
    prepared.save(buffer, format="PNG", optimize=True)
    return PageImage(
        png_bytes=buffer.getvalue(),
        width=prepared.width,
        height=prepared.height,
        page_index=page_index,
        source=source,
        is_pdf=is_pdf,
    )


def _downscale(image: Image.Image, max_edge: int) -> Image.Image:
    longest = max(image.width, image.height)
    if longest <= max_edge:
        return image
    ratio = max_edge / longest
    return image.resize(
        (max(1, round(image.width * ratio)), max(1, round(image.height * ratio))),
        Image.LANCZOS,
    )


# ---------------------------------------------------------------------------
# Cropping (used by the FR-5 crop_region tool)
# ---------------------------------------------------------------------------


def crop_page(
    page: PageImage,
    x: float,
    y: float,
    width: float,
    height: float,
    cfg: IngestionConfig | None = None,
    zoom: float = 3.0,
) -> bytes:
    """Return a PNG of a fractional region of `page`, at higher resolution.

    Coordinates are fractions of the page (0.0-1.0) so the model never needs
    to know pixel dimensions.

    For a PDF the region is re-rendered from source at `zoom` times the normal
    DPI, so this genuinely recovers detail. For a raster input there is no
    extra detail to recover, so the region is cropped from the original file
    at full resolution and upscaled only if it would otherwise be tiny.

    Raises ValueError on an out-of-range or degenerate box; the tool layer
    turns that into a recoverable tool error rather than an exception (FR-5.4).
    """
    config = cfg or IngestionConfig()

    for name, value in (("x", x), ("y", y), ("width", width), ("height", height)):
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f"{name} must be a number between 0.0 and 1.0, got {value!r}")
        if not 0.0 <= float(value) <= 1.0:
            raise ValueError(f"{name} must be between 0.0 and 1.0, got {value}")
    if width <= 0 or height <= 0:
        raise ValueError("width and height must be greater than 0")
    if x + width > 1.0 + 1e-9 or y + height > 1.0 + 1e-9:
        raise ValueError(
            f"region extends past the page edge: x+width={x + width:.3f}, "
            f"y+height={y + height:.3f} (both must be <= 1.0)"
        )

    if page.is_pdf:
        source_image = _render_pdf_page(page, config.dpi * zoom)
    else:
        source_image = _open_raster_full(page)

    left = int(x * source_image.width)
    top = int(y * source_image.height)
    right = max(left + 1, int((x + width) * source_image.width))
    bottom = max(top + 1, int((y + height) * source_image.height))

    region = source_image.crop((left, top, right, bottom))
    if not page.is_pdf:
        region = _upscale_small(region, zoom, config.max_image_edge)

    buffer = io.BytesIO()
    region.convert("RGB").save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _render_pdf_page(page: PageImage, dpi: float) -> Image.Image:
    try:
        document = pdfium.PdfDocument(page.source)
    except Exception as exc:
        raise ValueError(f"cannot reopen {page.source.name} to crop: {exc}") from exc
    try:
        return document[page.page_index].render(scale=dpi / PDF_POINTS_PER_INCH).to_pil()
    except Exception as exc:
        raise ValueError(f"cannot re-render page {page.page_index + 1} to crop: {exc}") from exc
    finally:
        document.close()


def _open_raster_full(page: PageImage) -> Image.Image:
    try:
        with Image.open(page.source) as image:
            image.load()
            return ImageOps.exif_transpose(image).convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError(f"cannot reopen {page.source.name} to crop: {exc}") from exc


def _upscale_small(region: Image.Image, zoom: float, max_edge: int) -> Image.Image:
    """Upscale a raster crop so small text is legible, capped at max_edge."""
    longest = max(region.width, region.height)
    if longest >= max_edge:
        return region
    factor = min(zoom, max_edge / max(1, longest))
    if factor <= 1.0:
        return region
    return region.resize(
        (max(1, round(region.width * factor)), max(1, round(region.height * factor))),
        Image.LANCZOS,
    )
