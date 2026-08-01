"""Minimal review page — spec FR-10.

Lives OUTSIDE `src/invoiceaudit/` so that nothing in modules 1–9 can import it
(FR-10.4), which an architecture test enforces.

Its real job is producing one screenshot: a caught failure, with the repair
trace visible beside the source document. Read-only, per FR-10.3.

    docker compose run --rm -p 8501:8501 app streamlit run review_ui/app.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from invoiceaudit.models import PipelineResult  # noqa: E402
from invoiceaudit.router import SUSPECT_FIAT_CHECK_ID  # noqa: E402

REVIEW_DIR = Path("output/review")

st.set_page_config(page_title="InvoiceAudit — review queue", layout="wide")


def load_results(directory: Path) -> list[PipelineResult]:
    results: list[PipelineResult] = []
    for path in sorted(directory.glob("*.json")):
        try:
            results.append(PipelineResult.model_validate_json(path.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001 - a malformed file must not kill the page
            continue
    return results


def severity_badge(check_id: str, severity: str) -> str:
    if check_id == SUSPECT_FIAT_CHECK_ID:
        return "🚩"
    return "🔴" if severity == "ERROR" else "🟡"


st.title("InvoiceAudit — review queue")
st.caption(
    "Documents the deterministic layer would not auto-accept. "
    "Read-only: this page exists to show *why* a document was held."
)

results = load_results(REVIEW_DIR)

if not results:
    st.info(
        f"No results in `{REVIEW_DIR}`. Run:\n\n"
        "`docker compose run --rm app python -m invoiceaudit run dataset/documents/`"
    )
    st.stop()

flagged = [r for r in results if r.suspect_fiat]

col_a, col_b, col_c = st.columns(3)
col_a.metric("In review", len(results))
col_b.metric("Repaired then held", sum(1 for r in results if r.iterations_used > 0))
col_c.metric("Suspected fiat repair", len(flagged), delta=None)

if flagged:
    st.warning(
        f"**{len(flagged)} document(s) flagged as a suspected fiat repair.** "
        "The agent may have adjusted a total to satisfy the arithmetic rather "
        "than re-reading the page. Check what the invoice actually shows."
    )

labels = [
    f"{'🚩 ' if r.suspect_fiat else ''}{Path(r.source_file).stem}"
    f"  ({r.repair_outcome}, {r.iterations_used} iter)"
    for r in results
]
choice = st.sidebar.radio("Documents", range(len(results)), format_func=lambda i: labels[i])
result = results[choice]
stem = Path(result.source_file).stem

left, right = st.columns([5, 6])

with left:
    st.subheader("Source document")
    image_path = REVIEW_DIR / f"{stem}.source.png"
    if image_path.exists():
        st.image(str(image_path), use_container_width=True)
    else:
        st.caption(f"No source image beside `{stem}.json`.")

with right:
    st.subheader("Why it was held")
    for reason in result.decision_reasons:
        if "FIAT" in reason:
            st.error(reason)
        else:
            st.write(f"- {reason}")

    st.subheader("Violations")
    if not result.violations:
        st.caption("None — held by policy (materiality or confidence).")
    for violation in result.violations:
        st.markdown(
            f"{severity_badge(violation.check_id, violation.severity)} "
            f"**{violation.check_id}** — {violation.message}"
        )

    if result.record is not None:
        record = result.record
        st.subheader("Extracted record")
        st.write(
            f"**{record.vendor_name}** · {record.invoice_number} · "
            f"{record.invoice_date.isoformat()} · {record.currency}"
        )
        st.table(
            [
                {
                    "description": item.description,
                    "qty": str(item.quantity) if item.quantity is not None else "",
                    "unit": str(item.unit_price) if item.unit_price is not None else "",
                    "amount": str(item.amount),
                }
                for item in record.line_items
            ]
        )
        st.write(
            f"subtotal **{record.subtotal}** · tax **{record.tax_amount}** · "
            f"total **{record.total}**"
        )
    else:
        st.error("No record — extraction failed for this document.")

# FR-10.2: the per-iteration history, so a reviewer can see what the agent did.
if len(result.attempts) > 1:
    st.subheader("Repair trace")
    st.caption(
        "Each row is one loop iteration. `fields changed` is the diff against "
        "the previous attempt — this is what the fiat detector examines."
    )
    for attempt in result.attempts:
        heading = f"Iteration {attempt.iteration}"
        if attempt.suspect_fiat:
            heading += "  🚩 flagged as suspected fiat repair"
        with st.expander(heading, expanded=attempt.suspect_fiat):
            st.write(f"**fields changed:** `{attempt.fields_changed or '—'}`")
            if attempt.reasoning:
                st.info(f"Model's account: {attempt.reasoning}")
            if attempt.tool_calls:
                st.write(f"**tool calls:** {len(attempt.tool_calls)}")
                for call in attempt.tool_calls:
                    st.caption(f"`{call.name}` {call.arguments} → {call.result_summary}")
            if attempt.violations:
                for violation in attempt.violations:
                    st.write(
                        f"{severity_badge(violation.check_id, violation.severity)} "
                        f"{violation.check_id}: {violation.message}"
                    )
            else:
                st.success("No violations at this iteration.")
            st.caption(
                f"{attempt.input_tokens:,} in / {attempt.output_tokens:,} out · "
                f"{attempt.latency_ms:,} ms"
            )

with st.sidebar:
    st.divider()
    st.caption(
        f"model `{result.model_used or 'n/a'}` · "
        f"{result.total_input_tokens:,} in / {result.total_output_tokens:,} out · "
        f"${result.estimated_cost_usd}"
    )
    summary_path = REVIEW_DIR.parent / "run_summary.json"
    if summary_path.exists():
        with st.expander("run_summary.json"):
            st.json(json.loads(summary_path.read_text(encoding="utf-8")))
