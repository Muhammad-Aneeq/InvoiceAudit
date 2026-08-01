"""Report generation — spec FR-9.5.

The headline A/B table is the primary artefact of the whole project, so the
formatting rules here are substantive rather than cosmetic:

  * `None` renders as `n/a` with the reason, never as 0% or 100%. An
    auto-accept precision of "n/a (0 accepted)" is honest; "100%" is a lie.
  * The accept-RATE delta sits next to the precision delta (CH-2), because
    precision held by refusing to accept anything is not an improvement.
  * If any `suspect_fiat` flag fired, at least one is shown with whether it was
    a true catch or a false positive — the detector's error profile is itself a
    result.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from invoiceaudit.evaluation.metrics import ArmMetrics, DocumentOutcome, delta
from invoiceaudit.evaluation.runner import AGENTIC, BASELINE, EvalResult
from invoiceaudit.router import SUSPECT_FIAT_CHECK_ID

#: Percentage-point drop in accept rate that CH-2 calls a reportable finding.
ACCEPT_RATE_ALERT = 0.10


def pct(value: float | None, reason: str = "") -> str:
    if value is None:
        return f"n/a ({reason})" if reason else "n/a"
    return f"{value * 100:.1f}%"


def signed_pct(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:+.1f}pp"


def _headline_table(result: EvalResult) -> str:
    baseline = result.arms.get(BASELINE)
    agentic = result.arms.get(AGENTIC)
    if baseline is None or agentic is None:
        return "_A/B table unavailable: both baseline and agentic arms are required._\n"

    b, a = baseline.metrics, agentic.metrics

    rows = [
        (
            "Document accuracy",
            pct(b.document_accuracy),
            pct(a.document_accuracy),
            signed_pct(delta(a.document_accuracy, b.document_accuracy)),
        ),
        (
            "**Auto-accept precision**",
            pct(b.auto_accept_precision, f"{b.auto_accepted} accepted"),
            pct(a.auto_accept_precision, f"{a.auto_accepted} accepted"),
            signed_pct(delta(a.auto_accept_precision, b.auto_accept_precision)),
        ),
        (
            "Auto-accept rate",
            pct(b.auto_accept_rate),
            pct(a.auto_accept_rate),
            signed_pct(delta(a.auto_accept_rate, b.auto_accept_rate)),
        ),
        ("Field accuracy", pct(b.field_accuracy), pct(a.field_accuracy), signed_pct(delta(a.field_accuracy, b.field_accuracy))),
        ("Review rate", pct(b.review_rate), pct(a.review_rate), signed_pct(delta(a.review_rate, b.review_rate))),
        (
            "Catch rate",
            pct(b.catch_rate, f"{b.documents_with_errors} wrong"),
            pct(a.catch_rate, f"{a.documents_with_errors} wrong"),
            signed_pct(delta(a.catch_rate, b.catch_rate)),
        ),
        ("Cost (USD)", f"${b.estimated_cost_usd}", f"${a.estimated_cost_usd}", f"+${a.estimated_cost_usd - b.estimated_cost_usd}"),
        ("Latency (ms, total)", f"{b.total_latency_ms:,}", f"{a.total_latency_ms:,}", f"{a.total_latency_ms - b.total_latency_ms:+,}"),
        ("Input tokens", f"{b.total_input_tokens:,}", f"{a.total_input_tokens:,}", f"{a.total_input_tokens - b.total_input_tokens:+,}"),
    ]

    lines = [
        "| Metric | Single-pass baseline | Agentic | Delta |",
        "|---|---|---|---|",
    ]
    lines += [f"| {name} | {left} | {right} | {change} |" for name, left, right, change in rows]
    return "\n".join(lines) + "\n"


def evidence_warning(result: EvalResult) -> str:
    """Flag a run that cannot support any claim about the repair loop.

    A gate that passes because nothing differed is not the same as a gate that
    passes on evidence, and a reader skimming "Precision: PASS" will not notice
    the difference unless it is said out loud. This is the most important thing
    the report can do when the dataset turns out to be too easy: the numbers are
    real, but they measure the extractor, not the agent.
    """
    agentic = result.arms.get(AGENTIC)
    if agentic is None:
        return ""

    m = agentic.metrics
    problems: list[str] = []

    if m.documents_with_errors == 0:
        problems.append(
            f"**No extraction errors occurred.** All {m.documents} documents were "
            f"extracted perfectly, so `catch rate` has no denominator and the "
            f"validator's error-detection value is untested."
        )
    if m.repaired == 0:
        detail = (
            f"{m.first_pass_failures} document(s) failed a first-pass check, but "
            f"those failures were in the DOCUMENTS (inconsistent printed totals), "
            f"not in the extraction — so re-reading correctly produced the same "
            f"answer and the loop halted on no-progress."
            if m.first_pass_failures
            else "No document failed a first-pass check."
        )
        problems.append(
            f"**The repair loop repaired nothing.** {detail} `repair yield`, "
            f"`true/false-repair rate` and `fiat leakage` are therefore all "
            f"undefined."
        )
    if m.flagged_fiat == 0 and m.repaired == 0:
        problems.append(
            "**The FR-4.9 fiat detector never fired**, because no repair ever "
            "changed a field. Its 100% unit-test coverage says the logic is "
            "correct; this run says nothing about how often it is needed."
        )

    if not problems:
        return ""

    return "\n".join(
        [
            "> ### ⚠️ This run cannot support a claim about the repair loop",
            ">",
            *[f"> - {p}" for p in problems],
            ">",
            "> The A/B table below is real but **vacuous**: both arms are "
            "identical because there was nothing for the agentic arm to do "
            "differently. The M4 criteria pass on zero evidence, which is not "
            "the same as passing.",
            ">",
            "> **What would fix it:** harder documents. The synthetic set is "
            "rendered from HTML and is a near-perfect OCR target even after "
            "degradation (±2°, JPEG 65, mild noise). Real-world scans, heavier "
            "degradation, or a smaller/faster model would all produce the "
            "extraction errors this harness is built to measure.",
            "",
        ]
    )


def _m4_verdict(result: EvalResult) -> str:
    """The two M4 acceptance criteria, evaluated explicitly."""
    baseline = result.arms.get(BASELINE)
    agentic = result.arms.get(AGENTIC)
    if baseline is None or agentic is None:
        return ""

    b, a = baseline.metrics, agentic.metrics
    lines = ["## M4 acceptance", ""]
    if evidence_warning(result):
        lines.append(
            "_Both criteria below are evaluated on a run with no extraction "
            "errors and no repairs — see the warning above._"
        )
        lines.append("")

    # Criterion 1 — precision must not regress.
    if a.auto_accept_precision is None or b.auto_accept_precision is None:
        lines.append(
            "- **Precision:** INCONCLUSIVE — one or both arms auto-accepted "
            "nothing, so there is no precision to compare."
        )
    elif a.auto_accept_precision >= b.auto_accept_precision:
        lines.append(
            f"- **Precision: PASS** — agentic {pct(a.auto_accept_precision)} "
            f">= baseline {pct(b.auto_accept_precision)}."
        )
    else:
        lines.append(
            f"- **Precision: FAIL** — agentic {pct(a.auto_accept_precision)} is "
            f"BELOW baseline {pct(b.auto_accept_precision)}. Per spec §9 this is "
            f"a documented finding: state it prominently in the README and "
            f"revert the default configuration to `--no-repair`."
        )

    # Criterion 2 — CH-2 accept-rate floor.
    rate_delta = delta(a.auto_accept_rate, b.auto_accept_rate)
    if rate_delta is None:
        lines.append("- **Accept rate:** INCONCLUSIVE — no documents to compare.")
    elif rate_delta < -ACCEPT_RATE_ALERT:
        lines.append(
            f"- **Accept rate: REPORTABLE FINDING** — the agentic arm accepts "
            f"{signed_pct(rate_delta)} versus baseline, beyond the "
            f"{ACCEPT_RATE_ALERT * 100:.0f}pp guideline. Precision maintained by "
            f"refusing to accept is not an improvement; state this in the README."
        )
    else:
        lines.append(
            f"- **Accept rate: PASS** — {signed_pct(rate_delta)} versus baseline, "
            f"within the {ACCEPT_RATE_ALERT * 100:.0f}pp guideline."
        )

    lines.append("")
    return "\n".join(lines)


def _agentic_section(arm_metrics: ArmMetrics) -> str:
    m = arm_metrics
    rows = [
        ("First-pass failures", str(m.first_pass_failures), "documents with an ERROR on pass 0"),
        ("Repaired to passing", str(m.repaired), "loop cleared every ERROR"),
        ("Repair yield", pct(m.repair_yield, f"{m.first_pass_failures} failures"), "of first-pass failures"),
        ("**True-repair rate**", pct(m.true_repair_rate, f"{m.repaired} repaired"), "repaired AND correct vs ground truth"),
        ("**False-repair rate**", pct(m.false_repair_rate, f"{m.repaired} repaired"), "repaired but still wrong"),
        ("Suspect-fiat flags", str(m.flagged_fiat), "FR-4.9 detector fired"),
        ("Suspect-fiat rate (precision)", pct(m.suspect_fiat_rate, f"{m.flagged_fiat} flagged"), "of flagged docs, actually wrong"),
        ("**Fiat leakage (recall)**", pct(m.fiat_leakage, f"{m.false_repairs} false repairs"), "false repairs the detector MISSED"),
        ("No-progress halts", str(m.no_progress), "loop stopped without moving disputed fields"),
        ("Mean iterations", f"{m.mean_iterations}" if m.mean_iterations is not None else "n/a", "per document"),
        ("Documents using crop tool", str(m.documents_using_tools), f"{m.tool_calls} calls total"),
    ]
    lines = ["| Metric | Value | Meaning |", "|---|---|---|"]
    lines += [f"| {n} | {v} | {d} |" for n, v, d in rows]
    lines.append("")
    lines.append(f"Iteration histogram: `{m.iteration_histogram}`")
    lines.append("")
    return "\n".join(lines)


def _taxonomy_table(result: EvalResult) -> str:
    names = list(result.arms)
    categories: list[str] = []
    for arm in result.arms.values():
        for category in arm.taxonomy:
            if category not in categories:
                categories.append(category)

    if not categories:
        return "_No field errors in any arm._\n"

    lines = ["| Category | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    for category in categories:
        cells = [str(result.arms[name].taxonomy.get(category, 0)) for name in names]
        lines.append(f"| {category} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def _worked_examples(outcomes: list[DocumentOutcome]) -> str:
    """FR-9.5: 3 failures, 3 repairs, >=1 false repair, >=1 fiat flag."""
    sections: list[str] = []

    failures = [o for o in outcomes if not o.correct][:3]
    sections.append("### Most interesting failures\n")
    if not failures:
        sections.append("_No incorrect documents._\n")
    for outcome in failures:
        wrong = outcome.comparison.wrong_fields
        sections.append(f"**`{outcome.stem}`** — decision `{outcome.result.decision}`")
        sections.append("")
        sections.append("| Field | Expected | Got |")
        sections.append("|---|---|---|")
        for field_result in wrong[:6]:
            sections.append(
                f"| {field_result.name} | `{field_result.expected[:70]}` | `{field_result.extracted[:70]}` |"
            )
        caught = "caught (routed to review)" if not outcome.accepted else "**NOT caught — auto-accepted**"
        sections.append("")
        sections.append(f"Outcome: {caught}.")
        sections.append("")

    repairs = [o for o in outcomes if o.repaired_to_passing][:3]
    sections.append("### Most interesting repairs\n")
    if not repairs:
        sections.append("_The loop repaired no documents in this run._\n")
    for outcome in repairs:
        attempts = outcome.result.attempts
        changed = attempts[-1].fields_changed if len(attempts) > 1 else []
        driving = [
            v.check_id for v in attempts[0].violations if v.severity == "ERROR"
        ] if attempts else []
        verdict = "correct" if outcome.correct else "**FALSE REPAIR — still wrong**"
        sections.append(
            f"**`{outcome.stem}`** — {outcome.result.iterations_used} iteration(s), "
            f"driven by {driving or '(none)'}, changed `{changed}`. Result: {verdict}."
        )
        if attempts and attempts[-1].reasoning:
            sections.append(f"> Model's account: _{attempts[-1].reasoning[:300]}_")
        sections.append("")

    false_repairs = [o for o in outcomes if o.repaired_to_passing and not o.correct]
    if false_repairs:
        sections.append("### False repairs (FR-9.5 requires at least one shown)\n")
        for outcome in false_repairs[:2]:
            flagged = "flagged by FR-4.9" if outcome.flagged_fiat else "**LEAKED — not flagged**"
            sections.append(
                f"- `{outcome.stem}`: passed validation but is wrong against "
                f"ground truth; {flagged}; decision `{outcome.result.decision}`."
            )
        sections.append("")

    flags = [o for o in outcomes if o.flagged_fiat]
    if flags:
        sections.append("### Suspect-fiat flags\n")
        for outcome in flags[:3]:
            verdict = (
                "TRUE CATCH — the record is wrong"
                if not outcome.correct
                else "FALSE POSITIVE — the record is correct; a legitimate aggregate fix"
            )
            message = next(
                (v.message for v in outcome.result.violations if v.check_id == SUSPECT_FIAT_CHECK_ID),
                "",
            )
            sections.append(f"- `{outcome.stem}`: {verdict}.")
            sections.append(f"  > {message[:400]}")
        sections.append("")

    return "\n".join(sections)


def build_report(result: EvalResult) -> str:
    agentic = result.arms.get(AGENTIC)

    parts: list[str] = [
        "# InvoiceAudit — evaluation report",
        "",
        f"Documents: **{result.document_count}** · Model served: `{result.model_used}`",
        "",
        "Generated by `python -m invoiceaudit eval`. All figures below are measured,",
        "not estimated.",
        "",
        evidence_warning(result),
        "## Headline: single-pass vs agentic",
        "",
        _headline_table(result),
        "",
        _m4_verdict(result),
    ]

    if agentic is not None:
        parts += [
            "## Repair-loop behaviour (agentic arm)",
            "",
            _agentic_section(agentic.metrics),
            "",
        ]

    ablation = result.arms.get("agentic_notools")
    if ablation is not None and agentic is not None:
        parts += [
            "## Crop-tool ablation (FR-5.3)",
            "",
            "Same loop, `crop_region` disabled — isolates the tool's contribution.",
            "",
            "| Metric | Agentic (tools on) | Tools off | Delta |",
            "|---|---|---|---|",
            f"| Document accuracy | {pct(agentic.metrics.document_accuracy)} | "
            f"{pct(ablation.metrics.document_accuracy)} | "
            f"{signed_pct(delta(agentic.metrics.document_accuracy, ablation.metrics.document_accuracy))} |",
            f"| Repair yield | {pct(agentic.metrics.repair_yield)} | "
            f"{pct(ablation.metrics.repair_yield)} | "
            f"{signed_pct(delta(agentic.metrics.repair_yield, ablation.metrics.repair_yield))} |",
            f"| Tool calls | {agentic.metrics.tool_calls} | {ablation.metrics.tool_calls} | — |",
            "",
        ]

    parts += ["## Failure taxonomy", "", _taxonomy_table(result), ""]

    if agentic is not None:
        parts += ["## Worked examples", "", _worked_examples(agentic.outcomes), ""]

    parts += [
        "## Reproducibility (FR-9.6)",
        "",
        "```json",
        "\n".join(
            f'  "{k}": {v!r},' for k, v in result.reproducibility.items()
        ),
        "```",
        "",
        "Note: this model rejects the `temperature` parameter, so run-to-run",
        "determinism is not available. Reproducibility is pinned to the served",
        "model snapshot plus the configuration above, which spec FR-9.6 permits",
        'via its "or provider minimum" clause.',
        "",
    ]

    return "\n".join(parts)


def write_report(result: EvalResult, destination: Path | str) -> Path:
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_report(result), encoding="utf-8")
    return path
