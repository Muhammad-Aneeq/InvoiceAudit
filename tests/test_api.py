"""HTTP API — module 8.

Every test runs against `create_app` with a `StubExtractor`: no network, no
key, no spend. `TestClient` executes FastAPI background tasks synchronously
after the response, so an upload's processing has finished by the time the
next request is made — no polling needed.
"""

from __future__ import annotations

import io
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from invoiceaudit.api import create_app
from invoiceaudit.config import Config
from invoiceaudit.extract.base import ExtractionError, StubExtractor
from tests.factories import make_record

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (850, 1100), "white").save(buf, format="PNG")
    return buf.getvalue()


def _upload(client: TestClient, filename: str = "invoice.png", mode: str | None = None):
    params = {"mode": mode} if mode else {}
    return client.post(
        "/api/invoices",
        params=params,
        files={"file": (filename, _png_bytes(), "image/png")},
    )


def _client(outcomes=None, **stub_kwargs) -> TestClient:
    stub = StubExtractor(outcomes if outcomes is not None else [make_record()], **stub_kwargs)
    return TestClient(create_app(extractor=stub, cfg=Config()))


# ---------------------------------------------------------------------------
# health & config
# ---------------------------------------------------------------------------


class TestHealthAndConfig:
    def test_health_reports_ok_and_model(self):
        client = _client()
        payload = client.get("/api/health").json()
        assert payload["status"] == "ok"
        assert payload["model"] == "gpt-5.6-luna"  # Config() class default
        assert payload["stub_extractor"] is True

    def test_config_returns_money_values_as_strings(self):
        """NFR-2 on the wire: tolerances and thresholds are strings."""
        payload = _client().get("/api/config").json()
        assert payload["materiality_threshold"] == "10000.00"
        assert payload["amount_tolerance"] == "0.02"
        assert isinstance(payload["confidence_threshold"], float)  # probability, not money

    def test_config_never_leaks_a_key(self):
        payload = _client().get("/api/config").json()
        assert not any("key" in k.lower() for k in payload)
        assert not any("sk-" in str(v) for v in payload.values())


# ---------------------------------------------------------------------------
# upload & processing
# ---------------------------------------------------------------------------


class TestUpload:
    def test_accepts_a_clean_invoice_end_to_end(self):
        client = _client()
        created = _upload(client)
        assert created.status_code == 202
        job_id = created.json()["id"]

        detail = client.get(f"/api/invoices/{job_id}").json()
        assert detail["status"] == "done"
        assert detail["decision"] == "AUTO_ACCEPT"
        assert detail["vendor_name"] == "Northwind Consulting"

    def test_rejects_unsupported_file_type(self):
        client = _client()
        response = client.post(
            "/api/invoices", files={"file": ("notes.txt", b"hello", "text/plain")}
        )
        assert response.status_code == 415
        assert ".pdf" in response.json()["detail"]

    def test_rejects_empty_file(self):
        client = _client()
        response = client.post(
            "/api/invoices", files={"file": ("empty.png", b"", "image/png")}
        )
        assert response.status_code == 400

    def test_rejects_unknown_mode(self):
        client = _client()
        response = client.post(
            "/api/invoices",
            params={"mode": "turbo"},
            files={"file": ("invoice.png", _png_bytes(), "image/png")},
        )
        assert response.status_code == 422

    def test_corrupt_file_routes_to_review_not_failure(self):
        """FR-1.5: bad input becomes a REVIEW decision, never an exception."""
        client = _client()
        response = client.post(
            "/api/invoices", files={"file": ("broken.png", b"not a png at all", "image/png")}
        )
        job_id = response.json()["id"]
        detail = client.get(f"/api/invoices/{job_id}").json()
        assert detail["status"] == "done"  # the pipeline absorbed it
        assert detail["decision"] == "REVIEW"
        assert any("could not read" in r for r in detail["result"]["decision_reasons"])

    def test_extraction_failure_routes_to_review(self):
        client = _client([ExtractionError("provider unavailable")])
        job_id = _upload(client).json()["id"]
        detail = client.get(f"/api/invoices/{job_id}").json()
        assert detail["decision"] == "REVIEW"
        assert detail["result"]["repair_outcome"] == "extraction_failed"


class TestModes:
    """`mode=single` must be FR-4.7's zero-iteration path, not a new one."""

    def _outcomes(self):
        # First read has a wrong line amount (V1 fires); the re-read fixes the
        # line — a non-aggregate change, so the fiat detector stays quiet.
        bad_lines = [li.model_copy(update={"amount": Decimal("60.00")}) for li in [make_record().line_items[0]]] + list(make_record().line_items[1:])
        bad = make_record(line_items=bad_lines)
        return [bad, make_record()]

    def test_agentic_mode_repairs_and_accepts(self):
        client = _client(self._outcomes())
        job_id = _upload(client, mode="agentic").json()["id"]
        detail = client.get(f"/api/invoices/{job_id}").json()
        assert detail["decision"] == "AUTO_ACCEPT"
        assert detail["result"]["iterations_used"] == 1
        assert detail["result"]["repair_outcome"] == "repaired"

    def test_single_mode_never_repairs(self):
        client = _client(self._outcomes())
        job_id = _upload(client, mode="single").json()["id"]
        detail = client.get(f"/api/invoices/{job_id}").json()
        assert detail["decision"] == "REVIEW"
        assert detail["result"]["iterations_used"] == 0
        assert any("V1" in v["check_id"] for v in detail["result"]["violations"])


class TestDuplicates:
    def test_store_owns_v7_state_across_uploads(self):
        """Same invoice twice: first accepts, second is flagged V7_DUPLICATE."""
        client = _client([make_record(), make_record()])
        first = _upload(client).json()["id"]
        second = _upload(client).json()["id"]

        assert client.get(f"/api/invoices/{first}").json()["decision"] == "AUTO_ACCEPT"
        detail = client.get(f"/api/invoices/{second}").json()
        assert detail["decision"] == "REVIEW"
        assert any(
            v["check_id"] == "V7_DUPLICATE" for v in detail["result"]["violations"]
        )


# ---------------------------------------------------------------------------
# results & artifacts
# ---------------------------------------------------------------------------


class TestResults:
    def test_list_is_newest_first_with_summaries(self):
        client = _client([make_record(), make_record(invoice_number="NW-9999")])
        _upload(client, filename="a.png")
        _upload(client, filename="b.png")
        rows = client.get("/api/invoices").json()
        assert [r["filename"] for r in rows] == ["b.png", "a.png"]
        assert rows[1]["decision"] == "AUTO_ACCEPT"

    def test_money_is_a_string_on_the_wire_everywhere(self):
        """NFR-2 at the HTTP boundary: no JSON number ever carries money."""
        client = _client()
        job_id = _upload(client).json()["id"]
        detail = client.get(f"/api/invoices/{job_id}").json()

        record = detail["result"]["record"]
        assert record["subtotal"] == "1140.00"
        assert record["total"] == "1231.20"
        assert all(isinstance(li["amount"], str) for li in record["line_items"])
        assert isinstance(detail["total"], str)  # summary row too

    def test_detail_carries_the_audit_trail(self):
        """NFR-10: attempts, reasons and violations must reach the UI."""
        client = _client()
        job_id = _upload(client).json()["id"]
        result = client.get(f"/api/invoices/{job_id}").json()["result"]
        assert "attempts" in result
        assert "decision_reasons" in result  # empty is fine for AUTO_ACCEPT

    def test_every_review_reaches_the_ui_with_a_reason(self):
        """Spec FR-6: a REVIEW without a human-readable reason is a defect."""
        client = _client([make_record(), make_record()])
        _upload(client)
        job_id = _upload(client).json()["id"]  # duplicate -> REVIEW
        result = client.get(f"/api/invoices/{job_id}").json()["result"]
        assert result["decision"] == "REVIEW"
        assert result["decision_reasons"], "REVIEW arrived at the UI with no reason"

    def test_page_image_roundtrip(self):
        client = _client()
        job_id = _upload(client).json()["id"]
        response = client.get(f"/api/invoices/{job_id}/pages/0")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.content[:8] == b"\x89PNG\r\n\x1a\n"

    def test_page_index_out_of_range_is_404(self):
        client = _client()
        job_id = _upload(client).json()["id"]
        assert client.get(f"/api/invoices/{job_id}/pages/9").status_code == 404

    def test_unknown_job_is_404_everywhere(self):
        client = _client()
        assert client.get("/api/invoices/nope").status_code == 404
        assert client.get("/api/invoices/nope/pages/0").status_code == 404
        assert client.delete("/api/invoices/nope").status_code == 404

    def test_delete_removes_the_job(self):
        client = _client()
        job_id = _upload(client).json()["id"]
        assert client.delete(f"/api/invoices/{job_id}").status_code == 204
        assert client.get(f"/api/invoices/{job_id}").status_code == 404
        assert client.get("/api/invoices").json() == []


class TestStats:
    def test_counts_and_decimal_cost(self):
        client = _client([make_record(), make_record()])
        _upload(client)
        _upload(client)  # duplicate -> REVIEW
        stats = client.get("/api/stats").json()
        assert stats["total"] == 2
        assert stats["auto_accepted"] == 1
        assert stats["review"] == 1
        assert stats["failed"] == 0
        Decimal(stats["estimated_cost_usd"])  # parses as exact Decimal


# ---------------------------------------------------------------------------
# architecture: the API is a caller of the pipeline, never a dependency
# ---------------------------------------------------------------------------


class TestArchitecture:
    def test_pipeline_never_imports_the_api(self):
        src = Path(__file__).resolve().parents[1] / "src" / "invoiceaudit"
        for module in ["pipeline.py", "agent.py", "validation.py", "router.py", "fiat.py"]:
            text = (src / module).read_text(encoding="utf-8")
            assert "invoiceaudit.api" not in text, f"{module} must not import the API"

    def test_stub_env_flag_builds_a_stub(self, monkeypatch):
        monkeypatch.setenv("INVOICEAUDIT_STUB_EXTRACTOR", "1")
        client = TestClient(create_app(cfg=Config()))
        assert client.get("/api/health").json()["stub_extractor"] is True
