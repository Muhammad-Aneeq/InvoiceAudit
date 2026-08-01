"""Ingestion tests — spec FR-1.

Fixtures are generated rather than committed: Pillow can write both PNG and
PDF, so the suite builds its own inputs and stays hermetic.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from invoiceaudit.config import IngestionConfig
from invoiceaudit.ingestion import (
    SUPPORTED_SUFFIXES,
    IngestionError,
    crop_page,
    iter_input_files,
    load_pages,
)


def _make_image(width: int = 850, height: int = 1100, colour: str = "white") -> Image.Image:
    image = Image.new("RGB", (width, height), colour)
    # A dark band so crops are distinguishable from blank output.
    for x in range(width // 4, width // 2):
        for y in range(height // 4, height // 4 + 40):
            image.putpixel((x, y), (10, 10, 10))
    return image


def _write_png(path: Path, **kwargs) -> Path:
    _make_image(**kwargs).save(path, format="PNG")
    return path


def _write_pdf(path: Path, pages: int = 1) -> Path:
    images = [_make_image() for _ in range(pages)]
    images[0].save(path, format="PDF", save_all=True, append_images=images[1:])
    return path


def _dimensions(png_bytes: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(png_bytes)) as image:
        return image.size


@pytest.fixture
def pdf_file(tmp_path: Path) -> Path:
    return _write_pdf(tmp_path / "invoice.pdf")


@pytest.fixture
def png_file(tmp_path: Path) -> Path:
    return _write_png(tmp_path / "invoice.png")


class TestSupportedTypes:
    def test_declared_suffixes_match_fr_1_2(self):
        assert SUPPORTED_SUFFIXES == {".pdf", ".png", ".jpg", ".jpeg", ".webp"}


class TestIterInputFiles:
    def test_single_file(self, png_file: Path):
        assert iter_input_files(png_file) == [png_file]

    def test_directory_returns_supported_files_sorted(self, tmp_path: Path):
        _write_png(tmp_path / "b.png")
        _write_png(tmp_path / "a.png")
        _write_pdf(tmp_path / "c.pdf")
        (tmp_path / "notes.txt").write_text("ignore me")
        found = iter_input_files(tmp_path)
        assert [p.name for p in found] == ["a.png", "b.png", "c.pdf"]

    def test_ordering_is_deterministic(self, tmp_path: Path):
        """V7's duplicate check is order-sensitive, so batch order must be stable."""
        for name in ("z.png", "m.png", "a.png"):
            _write_png(tmp_path / name)
        assert iter_input_files(tmp_path) == iter_input_files(tmp_path)

    def test_missing_path_raises(self, tmp_path: Path):
        with pytest.raises(IngestionError, match="does not exist"):
            iter_input_files(tmp_path / "nope")

    def test_unsupported_single_file_raises(self, tmp_path: Path):
        target = tmp_path / "sheet.xlsx"
        target.write_bytes(b"nope")
        with pytest.raises(IngestionError, match="unsupported file type"):
            iter_input_files(target)

    def test_empty_directory_raises(self, tmp_path: Path):
        (tmp_path / "empty").mkdir()
        with pytest.raises(IngestionError, match="no supported files"):
            iter_input_files(tmp_path / "empty")


class TestLoadPdf:
    def test_single_page(self, pdf_file: Path):
        pages = load_pages(pdf_file)
        assert len(pages) == 1
        page = pages[0]
        assert page.is_pdf is True
        assert page.page_index == 0
        assert page.source == pdf_file
        assert page.png_bytes.startswith(b"\x89PNG")

    def test_multipage_returns_all_pages_together(self, tmp_path: Path):
        """FR-1.4: all pages of one file are one invoice."""
        pages = load_pages(_write_pdf(tmp_path / "multi.pdf", pages=3))
        assert len(pages) == 3
        assert [p.page_index for p in pages] == [0, 1, 2]

    def test_dpi_controls_render_size(self, pdf_file: Path):
        low = load_pages(pdf_file, IngestionConfig(dpi=72))[0]
        high = load_pages(pdf_file, IngestionConfig(dpi=200))[0]
        assert high.width > low.width
        assert high.height > low.height

    def test_reported_dimensions_match_the_bytes(self, pdf_file: Path):
        page = load_pages(pdf_file)[0]
        assert _dimensions(page.png_bytes) == (page.width, page.height)

    def test_corrupt_pdf_raises_ingestion_error(self, tmp_path: Path):
        """FR-1.5: a clear error, never an escaping native exception."""
        broken = tmp_path / "broken.pdf"
        broken.write_bytes(b"%PDF-1.7\nthis is not a real pdf")
        with pytest.raises(IngestionError):
            load_pages(broken)

    def test_empty_file_raises_ingestion_error(self, tmp_path: Path):
        empty = tmp_path / "empty.pdf"
        empty.write_bytes(b"")
        with pytest.raises(IngestionError):
            load_pages(empty)


class TestLoadRaster:
    def test_png(self, png_file: Path):
        pages = load_pages(png_file)
        assert len(pages) == 1
        assert pages[0].is_pdf is False

    def test_jpeg(self, tmp_path: Path):
        target = tmp_path / "photo.jpg"
        _make_image().save(target, format="JPEG", quality=80)
        assert len(load_pages(target)) == 1

    def test_webp(self, tmp_path: Path):
        target = tmp_path / "photo.webp"
        _make_image().save(target, format="WEBP")
        assert len(load_pages(target)) == 1

    def test_large_photo_is_downscaled(self, tmp_path: Path):
        target = tmp_path / "huge.png"
        _write_png(target, width=6000, height=4000)
        page = load_pages(target, IngestionConfig(max_image_edge=1200))[0]
        assert max(page.width, page.height) == 1200

    def test_small_image_is_not_upscaled(self, tmp_path: Path):
        target = tmp_path / "small.png"
        _write_png(target, width=400, height=500)
        page = load_pages(target, IngestionConfig(max_image_edge=2400))[0]
        assert (page.width, page.height) == (400, 500)

    def test_palette_image_is_converted_to_rgb(self, tmp_path: Path):
        target = tmp_path / "palette.png"
        _make_image().convert("P").save(target, format="PNG")
        page = load_pages(target)[0]
        with Image.open(io.BytesIO(page.png_bytes)) as image:
            assert image.mode == "RGB"

    def test_corrupt_image_raises_ingestion_error(self, tmp_path: Path):
        broken = tmp_path / "broken.png"
        broken.write_bytes(b"\x89PNG\r\n\x1a\n garbage")
        with pytest.raises(IngestionError, match="cannot read image"):
            load_pages(broken)


class TestLoadPagesErrors:
    def test_missing_file(self, tmp_path: Path):
        with pytest.raises(IngestionError, match="does not exist"):
            load_pages(tmp_path / "nope.pdf")

    def test_directory_argument(self, tmp_path: Path):
        with pytest.raises(IngestionError, match="expected a file"):
            load_pages(tmp_path)

    def test_unsupported_suffix(self, tmp_path: Path):
        target = tmp_path / "doc.docx"
        target.write_bytes(b"x")
        with pytest.raises(IngestionError, match="unsupported file type"):
            load_pages(target)


class TestCropPage:
    def test_crop_returns_a_valid_png(self, pdf_file: Path):
        page = load_pages(pdf_file)[0]
        crop = crop_page(page, 0.25, 0.25, 0.25, 0.1)
        assert crop.startswith(b"\x89PNG")
        assert _dimensions(crop)[0] > 0

    def test_pdf_crop_recovers_real_resolution(self, pdf_file: Path):
        """The reason crop_page re-renders instead of upscaling.

        A quarter-width region rendered at 3x zoom must be wider in pixels
        than a quarter of the base-DPI page, i.e. genuinely more detail.
        """
        page = load_pages(pdf_file)[0]
        crop_width = _dimensions(crop_page(page, 0.0, 0.0, 0.25, 0.25, zoom=3.0))[0]
        assert crop_width > page.width * 0.25

    def test_raster_crop_works_without_a_pdf_source(self, png_file: Path):
        page = load_pages(png_file)[0]
        assert crop_page(page, 0.1, 0.1, 0.5, 0.2).startswith(b"\x89PNG")

    def test_full_page_crop_is_allowed(self, pdf_file: Path):
        page = load_pages(pdf_file)[0]
        assert crop_page(page, 0.0, 0.0, 1.0, 1.0)

    def test_crop_of_a_later_page(self, tmp_path: Path):
        pages = load_pages(_write_pdf(tmp_path / "multi.pdf", pages=2))
        assert crop_page(pages[1], 0.0, 0.0, 0.5, 0.5)

    @pytest.mark.parametrize(
        ("x", "y", "w", "h"),
        [
            (-0.1, 0.0, 0.5, 0.5),  # negative origin
            (0.0, -0.1, 0.5, 0.5),
            (1.5, 0.0, 0.2, 0.2),  # origin past the page
            (0.0, 0.0, 0.0, 0.5),  # zero width
            (0.0, 0.0, 0.5, 0.0),  # zero height
            (0.8, 0.0, 0.5, 0.5),  # x + width > 1
            (0.0, 0.8, 0.5, 0.5),  # y + height > 1
        ],
    )
    def test_invalid_boxes_raise_value_error(self, pdf_file: Path, x, y, w, h):
        """FR-5.4: the tool layer turns these into recoverable tool errors."""
        page = load_pages(pdf_file)[0]
        with pytest.raises(ValueError):
            crop_page(page, x, y, w, h)

    def test_non_numeric_coordinates_raise(self, pdf_file: Path):
        page = load_pages(pdf_file)[0]
        with pytest.raises(ValueError, match="must be a number"):
            crop_page(page, "middle", 0.0, 0.5, 0.5)  # type: ignore[arg-type]

    def test_boolean_coordinates_are_rejected(self, pdf_file: Path):
        """True would otherwise sneak through as 1.0."""
        page = load_pages(pdf_file)[0]
        with pytest.raises(ValueError, match="must be a number"):
            crop_page(page, True, 0.0, 0.5, 0.5)  # type: ignore[arg-type]

    def test_missing_source_file_raises_value_error(self, pdf_file: Path):
        page = load_pages(pdf_file)[0]
        pdf_file.unlink()
        with pytest.raises(ValueError, match="cannot reopen"):
            crop_page(page, 0.0, 0.0, 0.5, 0.5)


class TestPageImage:
    def test_size_bytes(self, png_file: Path):
        page = load_pages(png_file)[0]
        assert page.size_bytes == len(page.png_bytes)

    def test_is_frozen(self, png_file: Path):
        page = load_pages(png_file)[0]
        with pytest.raises(Exception):
            page.width = 1  # type: ignore[misc]
