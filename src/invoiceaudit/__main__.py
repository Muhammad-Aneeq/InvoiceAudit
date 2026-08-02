"""CLI — spec NFR-4.

    python -m invoiceaudit run <path> [--no-repair]
    python -m invoiceaudit generate-dataset
    python -m invoiceaudit eval

`--no-repair` sets the iteration budget to zero, which is exact single-pass
behaviour through the same code path (FR-4.7) — never a second
implementation.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer

from invoiceaudit.config import Config, ConfigError, load_config
from invoiceaudit.ingestion import IngestionError
from invoiceaudit.persistence import write_result, write_run_summary

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Invoice extraction with a deterministic verifier in the agent loop.",
)


def _load(config_path: Path | None) -> Config:
    try:
        return load_config(config_path)
    except ConfigError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc


@app.command()
def run(
    path: Annotated[Path, typer.Argument(help="Invoice file or directory of invoices.")],
    no_repair: Annotated[
        bool,
        typer.Option("--no-repair", help="Single-pass baseline: zero repair iterations."),
    ] = False,
    config_path: Annotated[
        Path | None, typer.Option("--config", help="Path to config.toml.")
    ] = None,
    output_dir: Annotated[
        Path | None, typer.Option("--output", help="Where to write results (default: output/).")
    ] = None,
) -> None:
    """Run the pipeline over a file or directory."""
    cfg = _load(config_path)
    if no_repair:
        cfg = cfg.single_pass()

    from invoiceaudit.extract.openai_extractor import OpenAIExtractor
    from invoiceaudit.pipeline import process_batch

    try:
        extractor = OpenAIExtractor(cfg)
    except ConfigError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    try:
        outcomes, skips = process_batch(path, extractor, cfg)
    except IngestionError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    destination = output_dir or Path("output")
    results = [outcome.result for outcome in outcomes]

    for outcome in outcomes:
        result = outcome.result
        write_result(result, destination, outcome.pages)

        stem = Path(result.source_file).stem
        accepted = result.decision == "AUTO_ACCEPT"
        marker = "ACCEPT" if accepted else "REVIEW"
        colour = typer.colors.GREEN if accepted else typer.colors.YELLOW
        if result.suspect_fiat:
            marker, colour = "FIAT?", typer.colors.RED

        typer.secho(f"{marker:>6}  {stem}", fg=colour, nl=False)
        typer.echo(f"  — {result.decision_reasons[0]}" if result.decision_reasons else "")

    write_run_summary(results, destination, skips)

    accepted_count = sum(1 for r in results if r.decision == "AUTO_ACCEPT")
    flagged = sum(1 for r in results if r.suspect_fiat)
    typer.echo(
        f"\n{len(results)} document(s): {accepted_count} accepted, "
        f"{len(results) - accepted_count} to review"
        + (f", {flagged} flagged as suspected fiat repair" if flagged else "")
    )


@app.command(name="generate-dataset")
def generate_dataset(
    count: Annotated[int, typer.Option("--count", help="Clean invoices to generate.")] = 10,
    degraded: Annotated[int, typer.Option("--degraded", help="Degraded copies to make.")] = 2,
    seed: Annotated[int, typer.Option("--seed", help="RNG seed, for reproducibility.")] = 20260401,
    out_dir: Annotated[
        Path | None, typer.Option("--out", help="Dataset root (default: dataset/).")
    ] = None,
) -> None:
    """Generate synthetic invoices with ground-truth labels (FR-8.1, FR-8.2)."""
    from invoiceaudit.dataset.degrade import degrade_documents, degrade_hard_cases
    from invoiceaudit.dataset.generate import generate_dataset as run_generate
    from invoiceaudit.dataset.generate import generate_hard_cases

    root = out_dir or Path("dataset")
    created = run_generate(root, count=count, seed=seed)
    typer.secho(f"Generated {len(created)} randomized invoice(s) with labels.", fg=typer.colors.GREEN)

    hard = generate_hard_cases(root)
    typer.secho(
        f"Generated {len(hard)} purpose-built hard case(s) — see {root / 'hard_cases.json'}.",
        fg=typer.colors.GREEN,
    )

    if degraded:
        scans = degrade_documents(root, count=degraded, seed=seed)
        typer.secho(f"Degraded {len(scans)} randomized invoice(s).", fg=typer.colors.GREEN)

    hard_scans = degrade_hard_cases(root, seed=seed)
    if hard_scans:
        typer.secho(
            f"Degraded {len(hard_scans)} hard case(s) marked for degradation.",
            fg=typer.colors.GREEN,
        )

    total = len(created) + len(hard) + len(scans if degraded else []) + len(hard_scans)
    typer.echo(
        f"\n{total} document(s) total"
        f"\ndocuments: {root / 'documents'}\nlabels:    {root / 'labels'}"
    )


@app.command(name="eval")
def evaluate(
    config_path: Annotated[
        Path | None, typer.Option("--config", help="Path to config.toml.")
    ] = None,
    dataset_dir: Annotated[
        Path | None, typer.Option("--dataset", help="Dataset root (default: dataset/).")
    ] = None,
) -> None:
    """Run the A/B evaluation and write eval/report.md (FR-9)."""
    cfg = _load(config_path)

    from invoiceaudit.evaluation.report import write_report
    from invoiceaudit.evaluation.runner import run_evaluation, write_raw

    try:
        extractor = OpenAIExtractorFactory(cfg)
    except ConfigError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    root = dataset_dir or Path("dataset")
    typer.echo(f"Evaluating {root} with {cfg.model.name} …")

    try:
        result = run_evaluation(root, extractor, cfg)
    except IngestionError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    report_path = write_report(result, Path("eval") / "report.md")
    raw_path = write_raw(result, Path("eval") / "metrics.json")

    for name, arm in result.arms.items():
        metrics = arm.metrics
        typer.echo(
            f"  {name:<16} doc-acc={_fmt_pct(metrics.document_accuracy)} "
            f"precision={_fmt_pct(metrics.auto_accept_precision)} "
            f"accept-rate={_fmt_pct(metrics.auto_accept_rate)} "
            f"cost=${metrics.estimated_cost_usd}"
        )

    typer.secho(f"\nreport: {report_path}\nmetrics: {raw_path}", fg=typer.colors.GREEN)


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Bind address.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port for the HTTP API.")] = 8043,
    config_path: Annotated[
        Path | None, typer.Option("--config", help="Path to config.toml.")
    ] = None,
) -> None:
    """Serve the HTTP API (and the built frontend, if frontend/dist exists).

    Set INVOICEAUDIT_STUB_EXTRACTOR=1 to serve scripted extractions with no
    API key and no spend — demo and E2E mode.
    """
    import uvicorn

    from invoiceaudit.api import create_app

    cfg = _load(config_path)
    uvicorn.run(create_app(cfg=cfg), host=host, port=port)


def _fmt_pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def OpenAIExtractorFactory(cfg: Config):  # noqa: N802 - factory indirection for tests
    """Build the real extractor. Isolated so tests can patch one symbol."""
    from invoiceaudit.extract.openai_extractor import OpenAIExtractor

    return OpenAIExtractor(cfg)


def main() -> None:
    app()


if __name__ == "__main__":
    sys.exit(main())  # pragma: no cover
