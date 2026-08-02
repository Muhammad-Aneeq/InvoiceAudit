"""FastAPI application factory — the HTTP face of the pipeline.

Everything financial crosses this boundary exactly as it leaves the domain
models: `model_dump(mode="json")` serializes every `Decimal` as a string
(NFR-2), so no JSON number ever carries money. The API adds transport and a
job store; it adds no business logic — extraction, validation, repair and
routing all happen inside `pipeline.process_file`, same as the CLI.

Extractor injection mirrors the eval runner: tests pass a `StubExtractor`
and never touch the network; the live app builds an `OpenAIExtractor`
lazily on the first upload so importing this module needs no API key.
Setting INVOICEAUDIT_STUB_EXTRACTOR=1 serves the canonical Northwind record
from a stub — free demo/E2E mode, no key and no spend.
"""

from __future__ import annotations

import os
import tempfile
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from invoiceaudit.api.store import Job, JobMode, JobStore
from invoiceaudit.config import Config, load_config
from invoiceaudit.extract.base import StubExtractor, VisionExtractor
from invoiceaudit.ingestion import SUPPORTED_SUFFIXES
from invoiceaudit.models import InvoiceRecord, LineItem
from invoiceaudit.pipeline import process_file

#: Dev origin for the Vite frontend. The built frontend is served same-origin
#: from this app, so CORS matters only during `npm run dev`.
DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # generous for multi-page scans

FRONTEND_DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"


def _default_config() -> Config:
    path = Path("config.toml")
    return load_config(path) if path.exists() else Config()


def _demo_stub() -> StubExtractor:
    """Scripted extractor for INVOICEAUDIT_STUB_EXTRACTOR=1 (demo/E2E mode).

    Returns the canonical Northwind record on every call: the first upload
    auto-accepts, a re-upload trips V7 — which demonstrates duplicate
    detection in a demo without costing anything.
    """
    lines = [
        ("Discovery workshop", "90.00"),
        ("Integration build", "120.00"),
        ("Service retainer", "500.00"),
        ("Data migration", "430.00"),
    ]
    record = InvoiceRecord(
        vendor_name="Northwind Consulting",
        invoice_number="NW-4471",
        invoice_date=date(2026, 3, 14),
        due_date=date(2026, 4, 13),
        currency="USD",
        line_items=[LineItem(description=d, amount=Decimal(a)) for d, a in lines],
        subtotal=Decimal("1140.00"),
        tax_amount=Decimal("91.20"),
        total=Decimal("1231.20"),
        field_confidence={
            "vendor_name": 0.99,
            "invoice_number": 0.98,
            "invoice_date": 0.97,
            "due_date": 0.95,
            "currency": 0.99,
            "line_items": 0.94,
            "subtotal": 0.96,
            "tax_amount": 0.96,
            "total": 0.97,
        },
    )
    return StubExtractor([record], repeat_last=True)


def _job_summary(job: Job) -> dict[str, Any]:
    """The list-view row: enough to render a table, nothing heavy."""
    summary: dict[str, Any] = {
        "id": job.id,
        "filename": job.filename,
        "mode": job.mode,
        "status": job.status,
        "submitted_at": job.submitted_at,
        "error": job.error,
        "decision": None,
        "vendor_name": None,
        "invoice_number": None,
        "total": None,
        "currency": None,
        "page_count": len(job.page_pngs),
    }
    if job.result is not None:
        summary["decision"] = job.result.decision
        record = job.result.record
        if record is not None:
            summary["vendor_name"] = record.vendor_name
            summary["invoice_number"] = record.invoice_number
            summary["total"] = str(record.total)  # Decimal -> string, never a float
            summary["currency"] = record.currency
    return summary


def create_app(
    extractor: VisionExtractor | None = None,
    cfg: Config | None = None,
) -> FastAPI:
    config = cfg or _default_config()
    store = JobStore()
    upload_root = Path(tempfile.gettempdir()) / "invoiceaudit_api" / uuid.uuid4().hex[:8]

    app = FastAPI(title="InvoiceAudit API", docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.state.store = store
    app.state.config = config
    app.state.extractor = extractor
    if extractor is None and os.environ.get("INVOICEAUDIT_STUB_EXTRACTOR") == "1":
        app.state.extractor = _demo_stub()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=DEV_ORIGINS,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _extractor() -> VisionExtractor:
        """Build the live extractor on first use, not at import/startup."""
        if app.state.extractor is None:
            from invoiceaudit.extract.openai_extractor import OpenAIExtractor

            app.state.extractor = OpenAIExtractor(config)
        return app.state.extractor

    def _process(job_id: str, path: Path, mode: JobMode) -> None:
        store.mark_processing(job_id)
        try:
            job_cfg = config.single_pass() if mode == "single" else config
            outcome = process_file(
                path, _extractor(), job_cfg, seen=store.snapshot_seen()
            )
            pngs = [p.png_bytes for p in outcome.pages] if outcome.pages else []
            store.complete(job_id, outcome.result, pngs)
        except Exception as exc:  # pipeline shouldn't raise (FR-1.5); belt-and-braces
            store.fail(job_id, f"{type(exc).__name__}: {exc}")

    # -- endpoints -----------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "model": config.model.name,
            "stub_extractor": isinstance(app.state.extractor, StubExtractor),
        }

    @app.get("/api/config")
    def config_view() -> dict[str, Any]:
        """Safe, read-only subset. Money values are strings (NFR-2); no key."""
        return {
            "model": config.model.name,
            "image_detail": config.model.image_detail,
            "dpi": config.ingestion.dpi,
            "max_iterations": config.agent.max_iterations,
            "tools_enabled": config.agent.tools_enabled,
            "confidence_threshold": config.router.confidence_threshold,
            "materiality_threshold": str(config.router.materiality_threshold),
            "amount_tolerance": str(config.validation.amount_tolerance),
        }

    @app.post("/api/invoices", status_code=202)
    async def upload(
        background: BackgroundTasks,
        file: UploadFile = File(...),
        mode: JobMode = Query(default="agentic"),
    ) -> dict[str, Any]:
        filename = Path(file.filename or "upload").name
        suffix = Path(filename).suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            raise HTTPException(
                status_code=415,
                detail=f"unsupported file type {suffix!r}; "
                f"supported: {', '.join(sorted(SUPPORTED_SUFFIXES))}",
            )

        payload = await file.read()
        if not payload:
            raise HTTPException(status_code=400, detail="uploaded file is empty")
        if len(payload) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="file exceeds 25 MB limit")

        job = store.create(filename, mode)
        target_dir = upload_root / job.id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / filename
        target.write_bytes(payload)

        background.add_task(_process, job.id, target, mode)
        return {"id": job.id, "status": job.status}

    @app.get("/api/invoices")
    def list_invoices() -> list[dict[str, Any]]:
        return [_job_summary(job) for job in store.list()]

    @app.get("/api/invoices/{job_id}")
    def invoice_detail(job_id: str) -> dict[str, Any]:
        job = store.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"no invoice job {job_id!r}")
        detail = _job_summary(job)
        # Full trace for the UI: record, violations, decision reasons, and the
        # per-iteration RepairAttempt audit trail (NFR-10) — Decimals as strings.
        detail["result"] = (
            job.result.model_dump(mode="json") if job.result is not None else None
        )
        return detail

    @app.get("/api/invoices/{job_id}/pages/{index}")
    def page_image(job_id: str, index: int) -> Response:
        job = store.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"no invoice job {job_id!r}")
        if not 0 <= index < len(job.page_pngs):
            raise HTTPException(
                status_code=404,
                detail=f"page {index} out of range; job has {len(job.page_pngs)} page(s)",
            )
        return Response(content=job.page_pngs[index], media_type="image/png")

    @app.delete("/api/invoices/{job_id}", status_code=204)
    def delete_invoice(job_id: str) -> Response:
        if not store.delete(job_id):
            raise HTTPException(status_code=404, detail=f"no invoice job {job_id!r}")
        return Response(status_code=204)

    @app.get("/api/stats")
    def stats() -> dict[str, Any]:
        jobs = store.list()
        done = [j for j in jobs if j.status == "done" and j.result is not None]
        cost = sum(
            (j.result.estimated_cost_usd for j in done if j.result.estimated_cost_usd),
            Decimal("0"),
        )
        return {
            "total": len(jobs),
            "processing": sum(1 for j in jobs if j.status in ("queued", "processing")),
            "failed": sum(1 for j in jobs if j.status == "failed"),
            "auto_accepted": sum(1 for j in done if j.result.decision == "AUTO_ACCEPT"),
            "review": sum(1 for j in done if j.result.decision == "REVIEW"),
            "estimated_cost_usd": str(cost),  # Decimal -> string on the wire
        }

    # Built frontend, when present (npm run build); dev uses Vite's proxy.
    # The catch-all is a SPA fallback: /invoices/<id> must serve index.html on
    # a hard refresh, not 404. Declared routes win over the catch-all, and
    # unknown /api/* paths still 404 rather than returning HTML.
    if FRONTEND_DIST.is_dir():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path.startswith("api"):
                raise HTTPException(status_code=404)
            candidate = FRONTEND_DIST / path
            if path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(FRONTEND_DIST / "index.html")

    return app
