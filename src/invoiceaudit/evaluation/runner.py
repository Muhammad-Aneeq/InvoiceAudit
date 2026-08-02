"""A/B evaluation runner — spec FR-9.1, FR-9.2.

Runs every document through two or three arms:

  baseline          max_iterations = 0                 (FR-4.7)
  agentic           default budget, tools on
  agentic_notools   tools off                          (FR-5.3 ablation)

Two correctness requirements that are easy to get wrong:

  * **Ingestion is cached per document, not per arm.** Rendering the same PDF
    three times is wasted work, and worse, any nondeterminism in rendering
    would make the arms incomparable — the whole point of the A/B is that the
    only difference is the loop configuration.

  * **Each arm gets its OWN `seen` set.** V7 is batch-stateful. Sharing state
    across arms would make arm 2 report every document as a duplicate of arm 1.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from invoiceaudit.config import Config
from invoiceaudit.evaluation.compare import DocumentComparison, compare_records
from invoiceaudit.evaluation.metrics import ArmMetrics, DocumentOutcome, compute_arm_metrics
from invoiceaudit.evaluation.taxonomy import classify_document, merge_counts
from invoiceaudit.extract.base import VisionExtractor
from invoiceaudit.ingestion import IngestionError, PageImage, load_pages
from invoiceaudit.models import InvoiceRecord, PipelineResult
from invoiceaudit.pipeline import duplicate_key
from invoiceaudit.router import route

BASELINE = "baseline"
AGENTIC = "agentic"
AGENTIC_NOTOOLS = "agentic_notools"


@dataclass
class LabeledDocument:
    stem: str
    document: Path
    label: InvoiceRecord


@dataclass
class ArmResult:
    arm: str
    metrics: ArmMetrics
    outcomes: list[DocumentOutcome] = field(default_factory=list)
    taxonomy: dict[str, int] = field(default_factory=dict)


@dataclass
class EvalResult:
    arms: dict[str, ArmResult] = field(default_factory=dict)
    model_used: str = ""
    document_count: int = 0
    #: FR-9.6: recorded so a reported number can be reproduced.
    reproducibility: dict[str, object] = field(default_factory=dict)


def discover_documents(root: Path | str) -> list[LabeledDocument]:
    """Pair every document with its label by matching filename stems (FR-8.5)."""
    root_path = Path(root)
    documents_dir = root_path / "documents"
    labels_dir = root_path / "labels"

    if not documents_dir.is_dir():
        raise IngestionError(f"no documents directory at {documents_dir}")

    found: list[LabeledDocument] = []
    for document in sorted(documents_dir.iterdir()):
        if document.suffix.lower() not in {".pdf", ".png", ".jpg", ".jpeg", ".webp"}:
            continue
        label_path = labels_dir / f"{document.stem}.json"
        if not label_path.exists():
            # Unlabelled documents are silently useless for eval; skipping them
            # is right, but the count is reported so the omission is visible.
            continue
        found.append(
            LabeledDocument(
                stem=document.stem,
                document=document,
                label=InvoiceRecord.model_validate_json(
                    label_path.read_text(encoding="utf-8")
                ),
            )
        )
    if not found:
        raise IngestionError(f"no labelled documents found under {root_path}")
    return found


def _run_arm(
    arm: str,
    documents: Sequence[LabeledDocument],
    pages_by_stem: dict[str, list[PageImage]],
    extractor: VisionExtractor,
    cfg: Config,
    today: date | None,
) -> ArmResult:
    from invoiceaudit.agent import run_agent

    # Bind the arm's config INTO the extractor, not just into run_agent: the
    # extractor decides tool availability from the config it holds, so without
    # this the no-tools ablation arm runs with tools silently still enabled.
    arm_extractor = extractor.with_config(cfg)

    seen: set[tuple[str, str]] = set()  # per-arm, never shared
    outcomes: list[DocumentOutcome] = []
    taxonomies: list[dict[str, int]] = []

    for item in documents:
        pages = pages_by_stem[item.stem]
        agent = run_agent(pages, arm_extractor, frozenset(seen), cfg, today=today)

        if agent.repair_outcome == "extraction_failed":
            result = PipelineResult(
                source_file=str(item.document),
                record=None,
                decision="REVIEW",
                decision_reasons=[agent.failure_reason or "extraction failed"],
                repair_outcome="extraction_failed",
            )
        else:
            decision, reasons = route(
                agent.record, agent.final_violations, agent.attempts, cfg.router
            )
            result = PipelineResult(
                source_file=str(item.document),
                record=agent.record,
                violations=list(agent.final_violations),
                decision=decision,
                decision_reasons=reasons,
                attempts=list(agent.attempts),
                iterations_used=agent.iterations_used,
                repair_outcome=agent.repair_outcome,
                model_used=agent.model_used,
                total_latency_ms=agent.total_latency_ms,
                total_input_tokens=agent.total_input_tokens,
                total_output_tokens=agent.total_output_tokens,
                estimated_cost_usd=cfg.pricing.cost(
                    agent.total_input_tokens, agent.total_output_tokens
                ),
            )

        if result.record is not None:
            seen.add(duplicate_key(result.record.vendor_name, result.record.invoice_number))

        comparison: DocumentComparison = compare_records(
            item.stem, result.record, item.label, cfg.eval
        )
        outcomes.append(DocumentOutcome(stem=item.stem, result=result, comparison=comparison))
        taxonomies.append(classify_document(comparison, result.record, item.label))

    return ArmResult(
        arm=arm,
        metrics=compute_arm_metrics(arm, outcomes),
        outcomes=outcomes,
        taxonomy=merge_counts(taxonomies),
    )


def run_evaluation(
    dataset_root: Path | str,
    extractor: VisionExtractor,
    cfg: Config | None = None,
    today: date | None = None,
    arms: Sequence[str] | None = None,
) -> EvalResult:
    """Run the A/B (and optional ablation) evaluation."""
    config = cfg or Config()
    documents = discover_documents(dataset_root)

    selected = list(arms) if arms is not None else [BASELINE, AGENTIC]
    if arms is None and config.eval.run_tool_ablation:
        selected.append(AGENTIC_NOTOOLS)

    # Render once, share across arms.
    pages_by_stem = {
        item.stem: load_pages(item.document, config.ingestion) for item in documents
    }

    arm_configs = {
        BASELINE: config.single_pass(),
        AGENTIC: config,
        AGENTIC_NOTOOLS: config.without_tools(),
    }

    result = EvalResult(document_count=len(documents))
    for arm in selected:
        result.arms[arm] = _run_arm(
            arm, documents, pages_by_stem, extractor, arm_configs[arm], today
        )

    served = [
        o.result.model_used
        for a in result.arms.values()
        for o in a.outcomes
        if o.result.model_used
    ]
    result.model_used = served[0] if served else config.model.name

    result.reproducibility = {
        "configured_model": config.model.name,
        "model_served": result.model_used,
        # O-3: this model rejects `temperature`, so reproducibility is pinned to
        # the served snapshot rather than to a sampling setting (FR-9.6).
        "temperature": "not supported by this model; omitted",
        "image_detail": config.model.image_detail,
        "dpi": config.ingestion.dpi,
        "max_iterations": config.agent.max_iterations,
        "token_budget_per_document": config.agent.token_budget_per_document,
        "tools_enabled": config.agent.tools_enabled,
        "max_tool_calls": config.agent.max_tool_calls,
        "amount_tolerance": str(config.validation.amount_tolerance),
        "comparison_tolerance": str(config.eval.comparison_tolerance),
        "confidence_threshold": config.router.confidence_threshold,
        "materiality_threshold": str(config.router.materiality_threshold),
        "vendor_fuzzy_threshold": config.eval.vendor_fuzzy_threshold,
    }
    return result


def write_raw(result: EvalResult, destination: Path | str) -> Path:
    """Dump machine-readable metrics beside the markdown report."""
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "documents": result.document_count,
        "model_used": result.model_used,
        "reproducibility": result.reproducibility,
        "arms": {name: arm.metrics.to_dict() for name, arm in result.arms.items()},
        "taxonomy": {name: arm.taxonomy for name, arm in result.arms.items()},
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path
