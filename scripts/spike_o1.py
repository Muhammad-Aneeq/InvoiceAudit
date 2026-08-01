"""Throwaway spike for plan open questions O-1, O-3, O-5.

Run BEFORE trusting the inner tool loop (plan §12). Answers:

  O-1  Does `responses.parse` permit interleaved function-tool calls, so the
       model can crop before committing to structured output? If not, the
       inner loop needs `responses.create` + manual validation.
  O-3  Does the configured model accept `temperature=0`? Reasoning-tier models
       often reject it; FR-9.6 then falls back to pinning the snapshot ID.
  O-5  How many input tokens does one letter page actually cost at
       detail="high", against the ~2,500 estimate the cost model assumes.

Usage:  uv run python scripts/spike_o1.py
"""

from __future__ import annotations

import base64
import io
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from invoiceaudit.config import load_api_key, load_config  # noqa: E402
from invoiceaudit.extract.schema import ExtractedInvoice  # noqa: E402
from invoiceaudit.extract.tools import build_crop_tool_schema  # noqa: E402
from invoiceaudit.ingestion import load_pages  # noqa: E402


def _load_dotenv(path: Path = Path(".env")) -> None:
    """Minimal .env reader so the spike works without extra deps."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


def _data_url(png: bytes) -> str:
    return f"data:image/png;base64,{base64.b64encode(png).decode('ascii')}"


def _pick_document() -> Path:
    """Prefer a real generated invoice; fall back to a blank page."""
    for candidate in (
        Path("dataset/documents/hard_transposed_subtotal.pdf"),
        Path("dataset/documents/synth_000.pdf"),
    ):
        if candidate.exists():
            return candidate

    from PIL import Image

    fallback = Path("output/spike_blank.pdf")
    fallback.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (850, 1100), "white").save(fallback, format="PDF")
    return fallback


def main() -> int:
    _load_dotenv()
    cfg = load_config()
    from openai import OpenAI

    client = OpenAI(api_key=load_api_key(), max_retries=cfg.model.max_retries)
    model = cfg.model.name

    document = _pick_document()
    page = load_pages(document, cfg.ingestion)[0]
    print(f"model    : {model}")
    print(f"document : {document}  ({page.width}x{page.height}px)\n")

    content = [
        {"type": "input_text", "text": "Extract this invoice."},
        {
            "type": "input_image",
            "image_url": _data_url(page.png_bytes),
            "detail": cfg.model.image_detail,
        },
    ]
    base = {
        "model": model,
        "input": [{"role": "user", "content": content}],
        "text_format": ExtractedInvoice,
    }

    # ---------------- O-5 + baseline parse ----------------
    print("--- baseline: responses.parse with an image (no tools) ---")
    try:
        response = client.responses.parse(**base)
        usage = getattr(response, "usage", None)
        in_tok = getattr(usage, "input_tokens", None)
        out_tok = getattr(usage, "output_tokens", None)
        print(f"  OK           : parsed={type(getattr(response, 'output_parsed', None)).__name__}")
        print(f"  O-5 input    : {in_tok} tokens for 1 page at detail={cfg.model.image_detail}")
        print(f"      output   : {out_tok} tokens")
        print(f"      vs plan  : estimate was ~2500 image + ~800 prompt")
        print(f"  model served : {getattr(response, 'model', '?')}")
        parsed = getattr(response, "output_parsed", None)
        if parsed is not None:
            print(f"  sample       : subtotal={parsed.subtotal!r} total={parsed.total!r}")
    except Exception as exc:
        print(f"  FAILED: {type(exc).__name__}: {exc}")
        return 1

    # ---------------- O-1 ----------------
    print("\n--- O-1: responses.parse WITH a function tool ---")
    try:
        tooled = client.responses.parse(**base, tools=[build_crop_tool_schema(1)])
        calls = [
            item
            for item in (getattr(tooled, "output", None) or [])
            if getattr(item, "type", None) == "function_call"
        ]
        print("  ACCEPTED     : parse() did not reject the tools parameter")
        print(f"  tool calls   : {len(calls)}")
        print(f"  parsed       : {type(getattr(tooled, 'output_parsed', None)).__name__}")
        print("  => O-1 RESOLVED: inner tool loop can stay on responses.parse")
    except Exception as exc:
        print(f"  REJECTED: {type(exc).__name__}: {exc}")
        print("  => O-1 ACTION: switch the inner loop to responses.create + manual validation")

    # ---------------- O-3 ----------------
    print("\n--- O-3: temperature=0 ---")
    try:
        client.responses.parse(**base, temperature=0)
        print("  ACCEPTED     : temperature=0 is usable; set it for FR-9.6 reproducibility")
    except Exception as exc:
        print(f"  REJECTED: {type(exc).__name__}: {str(exc)[:180]}")
        print("  => O-3 ACTION: omit temperature; pin reproducibility to the model snapshot ID")

    print("\nSpike complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
