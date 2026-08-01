"""The `crop_region` tool — spec FR-5.

Coordinates are fractions of the page (0.0-1.0) so the model never needs to
know pixel dimensions, which vary with DPI and downscaling (FR-5.1).

Every failure here returns a *recoverable tool error* rather than raising
(FR-5.4). A model that asks for an out-of-range box should be told so and get
another turn; an exception would throw away the whole extraction over a
mistake the model could have fixed itself.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from invoiceaudit.config import IngestionConfig
from invoiceaudit.ingestion import PageImage, crop_page

CROP_TOOL_NAME = "crop_region"

_REQUIRED_ARGS = ("page", "x", "y", "width", "height")


def build_crop_tool_schema(page_count: int) -> dict[str, Any]:
    """Responses-API function-tool definition."""
    last_page = max(0, page_count - 1)
    return {
        "type": "function",
        "name": CROP_TOOL_NAME,
        "description": (
            "Re-read a rectangular region of a page at higher resolution. Use "
            "this when a value is small, dense, or you are unsure you read it "
            "correctly — for example a totals block or one line of a line-item "
            "table. Coordinates are fractions of the page: (0,0) is the "
            "top-left corner, (1,1) the bottom-right. Crop tightly around the "
            "region of interest; a full-page crop gains you nothing."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "page": {
                    "type": "integer",
                    "description": f"Zero-based page index (0 to {last_page}).",
                    "minimum": 0,
                    "maximum": last_page,
                },
                "x": {
                    "type": "number",
                    "description": "Left edge as a fraction of page width (0.0-1.0).",
                },
                "y": {
                    "type": "number",
                    "description": "Top edge as a fraction of page height (0.0-1.0).",
                },
                "width": {
                    "type": "number",
                    "description": "Region width as a fraction of page width (0.0-1.0).",
                },
                "height": {
                    "type": "number",
                    "description": "Region height as a fraction of page height (0.0-1.0).",
                },
            },
            "required": list(_REQUIRED_ARGS),
            "additionalProperties": False,
        },
    }


@dataclass(frozen=True)
class CropOutcome:
    """Result of a crop request. Exactly one of png_bytes / error is set."""

    png_bytes: bytes | None
    summary: str
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


def _coerce_number(name: str, value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number between 0.0 and 1.0, got {value!r}")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError as exc:
            raise ValueError(f"{name} must be a number, got {value!r}") from exc
    raise ValueError(f"{name} must be a number, got {value!r}")


def execute_crop_tool(
    arguments: dict[str, Any],
    pages: Sequence[PageImage],
    cfg: IngestionConfig | None = None,
) -> CropOutcome:
    """Run one crop request. Never raises — errors come back as CropOutcome."""
    missing = [key for key in _REQUIRED_ARGS if key not in arguments]
    if missing:
        return CropOutcome(
            None,
            f"error: missing argument(s) {', '.join(missing)}",
            error=f"missing required argument(s): {', '.join(missing)}",
        )

    raw_page = arguments["page"]
    if isinstance(raw_page, bool) or not isinstance(raw_page, (int, float, str)):
        return CropOutcome(None, "error: bad page index", error=f"page must be an integer, got {raw_page!r}")
    try:
        page_index = int(raw_page)
    except (TypeError, ValueError):
        return CropOutcome(
            None, "error: bad page index", error=f"page must be an integer, got {raw_page!r}"
        )

    if not 0 <= page_index < len(pages):
        return CropOutcome(
            None,
            f"error: page {page_index} out of range",
            error=(
                f"page {page_index} does not exist; this invoice has "
                f"{len(pages)} page(s), so valid indices are 0 to {len(pages) - 1}"
            ),
        )

    try:
        box = {name: _coerce_number(name, arguments[name]) for name in ("x", "y", "width", "height")}
    except ValueError as exc:
        return CropOutcome(None, f"error: {exc}", error=str(exc))

    page = pages[page_index]
    try:
        png_bytes = crop_page(
            page, box["x"], box["y"], box["width"], box["height"], cfg=cfg
        )
    except ValueError as exc:
        return CropOutcome(None, f"error: {exc}", error=str(exc))

    summary = (
        f"Cropped page {page_index} region "
        f"x={box['x']:.3f} y={box['y']:.3f} "
        f"w={box['width']:.3f} h={box['height']:.3f} "
        f"({len(png_bytes)} bytes, re-rendered at higher resolution)"
    )
    return CropOutcome(png_bytes, summary)
