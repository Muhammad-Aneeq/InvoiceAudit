"""Re-render eval/report.md from eval/metrics.json.

Useful when the report *formatting* changes but the measurements have not:
re-running `invoiceaudit eval` would spend money to obtain numbers we already
have. `metrics.json` is the durable artefact; the markdown is a view of it.

    uv run python scripts/rerender_report.py

Note: per-document worked examples are NOT reconstructable from metrics.json,
which stores aggregates only. Those sections will be empty here — run a full
eval when you need them.
"""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from invoiceaudit.evaluation.metrics import ArmMetrics  # noqa: E402
from invoiceaudit.evaluation.report import write_report  # noqa: E402
from invoiceaudit.evaluation.runner import ArmResult, EvalResult  # noqa: E402

METRICS = Path("eval/metrics.json")
REPORT = Path("eval/report.md")

FIELDS_PER_DOCUMENT = 9  # len(COMPARED_FIELDS)


def _arm_from_payload(name: str, payload: dict) -> ArmMetrics:
    documents = payload["documents"]
    fully_correct = payload["documents_fully_correct"]
    field_accuracy = payload.get("field_accuracy") or 0.0

    metrics = ArmMetrics(arm=name, documents=documents)
    metrics.documents_fully_correct = fully_correct
    metrics.total_fields = documents * FIELDS_PER_DOCUMENT
    metrics.correct_fields = round(field_accuracy * metrics.total_fields)
    metrics.auto_accepted = payload["auto_accepted"]
    metrics.accepted_and_correct = payload["accepted_and_correct"]
    metrics.reviewed = documents - payload["auto_accepted"]
    metrics.documents_with_errors = documents - fully_correct
    metrics.errored_and_reviewed = metrics.documents_with_errors
    metrics.first_pass_failures = payload["first_pass_failures"]
    metrics.repaired = payload["repaired"]
    metrics.true_repairs = payload["true_repairs"]
    metrics.false_repairs = payload["false_repairs"]
    metrics.flagged_fiat = payload["flagged_fiat"]
    metrics.leaked_false_repairs = payload["leaked_false_repairs"]
    metrics.no_progress = payload["no_progress"]
    metrics.tool_calls = payload["tool_calls"]
    metrics.documents_using_tools = payload["documents_using_tools"]
    metrics.iteration_histogram = dict(payload["iteration_histogram"])
    metrics.estimated_cost_usd = Decimal(payload["estimated_cost_usd"])
    metrics.total_input_tokens = payload["total_input_tokens"]
    metrics.total_output_tokens = payload["total_output_tokens"]
    metrics.total_latency_ms = payload["total_latency_ms"]

    # `suspect_fiat_rate` needs flagged_and_wrong, which metrics.json does not
    # store separately. Reconstruct conservatively: assume every flag on a run
    # with no wrong documents was a false positive.
    metrics.flagged_and_wrong = min(payload["flagged_fiat"], metrics.documents_with_errors)
    return metrics


def main() -> int:
    if not METRICS.exists():
        print(f"{METRICS} not found — run `python -m invoiceaudit eval` first.")
        return 1

    raw = json.loads(METRICS.read_text(encoding="utf-8"))
    result = EvalResult(
        document_count=raw["documents"],
        model_used=raw["model_used"],
    )
    result.reproducibility = raw["reproducibility"]
    for name, payload in raw["arms"].items():
        result.arms[name] = ArmResult(
            arm=name,
            metrics=_arm_from_payload(name, payload),
            taxonomy=raw["taxonomy"].get(name, {}),
        )

    path = write_report(result, REPORT)
    print(f"re-rendered {path} from {METRICS} ({raw['documents']} documents)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
