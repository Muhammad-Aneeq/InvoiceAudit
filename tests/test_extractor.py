"""Extractor, prompts, and the inner tool loop â€” FR-2, FR-4.5, FR-5.

The OpenAI adapter is tested against a fake client, so the whole suite runs
with no API key and no network. Live calls live behind the `integration`
marker, deselected by default (plan Â§9).
"""

from __future__ import annotations

import base64
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from invoiceaudit.config import Config
from invoiceaudit.extract.base import ExtractionError, ExtractionResult, StubExtractor
from invoiceaudit.extract.openai_extractor import OpenAIExtractor
from invoiceaudit.extract.prompt import (
    SYSTEM_PROMPT,
    build_initial_prompt,
    build_repair_prompt,
    format_violations,
)
from invoiceaudit.extract.schema import ExtractedConfidence, ExtractedInvoice, ExtractedLineItem
from invoiceaudit.extract.tools import (
    CROP_TOOL_NAME,
    build_crop_tool_schema,
    execute_crop_tool,
)
from invoiceaudit.ingestion import load_pages
from invoiceaudit.models import Violation
from tests.factories import make_record

# ---------------------------------------------------------------------------
# Fixtures / fakes
# ---------------------------------------------------------------------------


@pytest.fixture
def pages(tmp_path: Path):
    target = tmp_path / "invoice.pdf"
    Image.new("RGB", (850, 1100), "white").save(target, format="PDF")
    return load_pages(target)


@pytest.fixture
def multipage(tmp_path: Path):
    target = tmp_path / "multi.pdf"
    images = [Image.new("RGB", (850, 1100), "white") for _ in range(3)]
    images[0].save(target, format="PDF", save_all=True, append_images=images[1:])
    return load_pages(target)


def _extracted(**overrides) -> ExtractedInvoice:
    data = {
        "vendor_name": "Northwind Consulting",
        "invoice_number": "NW-4471",
        "invoice_date": "2026-03-14",
        "due_date": "2026-04-13",
        "currency": "USD",
        "line_items": [ExtractedLineItem(description="Discovery workshop", amount="1140.00")],
        "subtotal": "1140.00",
        "tax_amount": "91.20",
        "total": "1231.20",
        "field_confidence": ExtractedConfidence(
            **dict.fromkeys(ExtractedConfidence.model_fields, 0.95)
        ),
    }
    data.update(overrides)
    return ExtractedInvoice(**data)


class _Usage:
    def __init__(self, i: int, o: int) -> None:
        self.input_tokens = i
        self.output_tokens = o


class _FunctionCall:
    type = "function_call"

    def __init__(self, name: str, arguments: dict[str, Any] | str, call_id: str = "call_1") -> None:
        self.name = name
        self.arguments = arguments if isinstance(arguments, str) else json.dumps(arguments)
        self.call_id = call_id


class _Response:
    def __init__(
        self,
        parsed: ExtractedInvoice | None = None,
        output: list[Any] | None = None,
        usage: _Usage | None = None,
        model: str = "gpt-5.6-luna",
    ) -> None:
        self.output_parsed = parsed
        self.output = output or []
        self.usage = usage or _Usage(1000, 200)
        self.model = model


class _FakeClient:
    """Scripted Responses-API stand-in. Records every request it receives."""

    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.requests: list[dict[str, Any]] = []
        self.responses = self  # so client.responses.parse(...) resolves

    def parse(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        if not self._responses:
            raise AssertionError("FakeClient exhausted")
        outcome = self._responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _extractor(responses: list[Any], cfg: Config | None = None) -> tuple[OpenAIExtractor, _FakeClient]:
    client = _FakeClient(responses)
    return OpenAIExtractor(cfg or Config(), client=client), client


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------


class TestSystemPrompt:
    def test_carries_all_four_fr_2_3_rules(self):
        lowered = SYSTEM_PROMPT.lower()
        assert "issue date" in lowered
        assert "not the due date" in lowered
        assert "final payable amount" in lowered
        assert "tax alone" in lowered
        assert "every visible line item" in lowered

    def test_instructs_digits_only_amounts(self):
        assert "1140.00" in SYSTEM_PROMPT
        assert "not 1,140.00" in SYSTEM_PROMPT

    def test_instructs_iso_dates_and_warns_on_ambiguity(self):
        assert "YYYY-MM-DD" in SYSTEM_PROMPT
        assert "03/04/2026" in SYSTEM_PROMPT

    def test_asks_for_absent_quantities_to_be_omitted(self):
        """The FR-3.1 absent-vs-zero distinction starts at the prompt."""
        assert "inferring a quantity of 1" in SYSTEM_PROMPT

    def test_asks_for_honest_confidence(self):
        assert "honestly" in SYSTEM_PROMPT.lower()


class TestInitialPrompt:
    def test_single_page_omits_the_continuation_hint(self):
        prompt = build_initial_prompt(1)
        assert "continue across pages" not in prompt
        assert "has 1 pages" not in prompt

    def test_multipage_mentions_continuation(self):
        prompt = build_initial_prompt(3)
        assert "3 pages" in prompt
        assert "continue across pages" in prompt


class TestRepairPrompt:
    def _violation(self) -> Violation:
        return Violation(
            check_id="V1_LINE_SUM",
            severity="ERROR",
            message=(
                "Line items sum to 1,050.00 but subtotal reads 1,140.00 "
                "(difference 90.00)."
            ),
            fields_involved=["line_items", "subtotal"],
        )

    def test_includes_violation_verbatim(self):
        """FR-4.2: the quantified message IS the feedback signal."""
        prompt = build_repair_prompt(make_record(), [self._violation()])
        assert "Line items sum to 1,050.00 but subtotal reads 1,140.00" in prompt
        assert "V1_LINE_SUM" in prompt

    def test_names_the_disputed_fields(self):
        prompt = build_repair_prompt(make_record(), [self._violation()])
        assert "FIELDS IN DISPUTE" in prompt
        assert "line_items" in prompt and "subtotal" in prompt

    def test_includes_the_previous_record(self):
        prompt = build_repair_prompt(make_record(), [self._violation()])
        assert "Northwind Consulting" in prompt
        assert "1140.00" in prompt

    def test_contains_the_anti_fiat_clause(self):
        """FR-4.5 â€” the substance of this prompt.

        Without this, the cheapest way to satisfy V1 is to overwrite the
        subtotal, which produces a consistent-but-wrong invoice.
        """
        prompt = build_repair_prompt(make_record(), [self._violation()])
        assert "DO NOT adjust a field for the sole purpose" in prompt
        assert "make the arithmetic \nreconcile" in prompt or "reconcile" in prompt

    def test_states_that_the_check_does_not_identify_the_culprit(self):
        prompt = build_repair_prompt(make_record(), [self._violation()])
        assert "does NOT tell" in prompt

    def test_permits_returning_unchanged_values(self):
        """An honest unresolved disagreement must be an allowed outcome."""
        prompt = build_repair_prompt(make_record(), [self._violation()])
        assert "return them unchanged" in prompt

    def test_asks_which_field_was_misread(self):
        prompt = build_repair_prompt(make_record(), [self._violation()])
        assert "which field" in prompt.lower()

    def test_mentions_the_crop_tool_when_available(self):
        prompt = build_repair_prompt(make_record(), [self._violation()], tools_available=True)
        assert "crop_region" in prompt

    def test_omits_the_crop_tool_when_ablated(self):
        """FR-5.3: the ablation arm must not advertise a tool it lacks."""
        prompt = build_repair_prompt(make_record(), [self._violation()], tools_available=False)
        assert "crop_region" not in prompt

    def test_renders_line_quantities_when_present(self):
        from tests.factories import make_qty_record

        prompt = build_repair_prompt(make_qty_record(), [self._violation()])
        assert "qty=2" in prompt
        assert "unit_price=45.00" in prompt

    def test_handles_violations_without_field_attribution(self):
        naked = Violation(check_id="V1_LINE_SUM", severity="ERROR", message="mismatch")
        prompt = build_repair_prompt(make_record(), [naked])
        assert "not attributed" in prompt

    def test_handles_absent_due_date(self):
        prompt = build_repair_prompt(make_record(due_date=None), [self._violation()])
        assert "(none)" in prompt


class TestFormatViolations:
    def test_renders_id_and_message(self):
        text = format_violations(
            [Violation(check_id="V3_TOTAL", severity="ERROR", message="off by 90.00")]
        )
        assert text == "  - [V3_TOTAL] off by 90.00"

    def test_multiple_violations_each_on_a_line(self):
        text = format_violations(
            [
                Violation(check_id="V1", severity="ERROR", message="a"),
                Violation(check_id="V3", severity="ERROR", message="b"),
            ]
        )
        assert len(text.splitlines()) == 2


# ---------------------------------------------------------------------------
# Crop tool
# ---------------------------------------------------------------------------


class TestCropToolSchema:
    def test_page_bounds_reflect_the_document(self):
        schema = build_crop_tool_schema(3)
        assert schema["parameters"]["properties"]["page"]["maximum"] == 2

    def test_single_page_document(self):
        assert build_crop_tool_schema(1)["parameters"]["properties"]["page"]["maximum"] == 0

    def test_all_coordinates_required(self):
        required = build_crop_tool_schema(1)["parameters"]["required"]
        assert set(required) == {"page", "x", "y", "width", "height"}

    def test_forbids_extra_properties(self):
        assert build_crop_tool_schema(1)["parameters"]["additionalProperties"] is False

    def test_named_consistently(self):
        assert build_crop_tool_schema(1)["name"] == CROP_TOOL_NAME


class TestExecuteCropTool:
    """FR-5.4: every failure is a recoverable tool error, never an exception."""

    def _args(self, **overrides) -> dict[str, Any]:
        args = {"page": 0, "x": 0.1, "y": 0.1, "width": 0.4, "height": 0.2}
        args.update(overrides)
        return args

    def test_successful_crop(self, pages):
        outcome = execute_crop_tool(self._args(), pages)
        assert outcome.ok
        assert outcome.png_bytes and outcome.png_bytes.startswith(b"\x89PNG")
        assert "Cropped page 0" in outcome.summary

    def test_missing_arguments_reported(self, pages):
        outcome = execute_crop_tool({"page": 0, "x": 0.1}, pages)
        assert not outcome.ok
        assert "missing required argument" in (outcome.error or "")
        assert "width" in (outcome.error or "")

    def test_page_out_of_range_explains_valid_indices(self, pages):
        outcome = execute_crop_tool(self._args(page=7), pages)
        assert not outcome.ok
        assert "valid indices are 0 to 0" in (outcome.error or "")

    def test_negative_page_rejected(self, pages):
        assert not execute_crop_tool(self._args(page=-1), pages).ok

    def test_non_integer_page_rejected(self, pages):
        outcome = execute_crop_tool(self._args(page="middle"), pages)
        assert not outcome.ok
        assert "integer" in (outcome.error or "")

    def test_boolean_page_rejected(self, pages):
        assert not execute_crop_tool(self._args(page=True), pages).ok

    def test_out_of_range_box_rejected(self, pages):
        outcome = execute_crop_tool(self._args(x=0.9, width=0.5), pages)
        assert not outcome.ok
        assert "past the page edge" in (outcome.error or "")

    def test_zero_size_box_rejected(self, pages):
        assert not execute_crop_tool(self._args(width=0.0), pages).ok

    def test_numeric_strings_are_accepted(self, pages):
        """Models sometimes stringify numbers; recoverable without a round trip."""
        outcome = execute_crop_tool(self._args(x="0.1", width="0.4"), pages)
        assert outcome.ok

    def test_non_numeric_coordinate_rejected(self, pages):
        outcome = execute_crop_tool(self._args(x="left"), pages)
        assert not outcome.ok
        assert "must be a number" in (outcome.error or "")

    def test_boolean_coordinate_rejected(self, pages):
        assert not execute_crop_tool(self._args(y=True), pages).ok

    def test_crop_on_a_later_page(self, multipage):
        assert execute_crop_tool(self._args(page=2), multipage).ok

    def test_never_raises_on_any_malformed_input(self, pages):
        for bad in [{}, {"page": None}, self._args(x=None), self._args(height="")]:
            outcome = execute_crop_tool(bad, pages)  # type: ignore[arg-type]
            assert not outcome.ok  # reported, not raised


# ---------------------------------------------------------------------------
# OpenAI adapter
# ---------------------------------------------------------------------------


class TestExtractRequestShape:
    def test_sends_system_prompt_and_images(self, pages):
        extractor, client = _extractor([_Response(parsed=_extracted())])
        extractor.extract(pages)

        request = client.requests[0]
        assert request["model"] == "gpt-5.6-luna"
        assert request["text_format"] is ExtractedInvoice

        conversation = request["input"]
        assert conversation[0]["role"] == "system"
        assert conversation[0]["content"] == SYSTEM_PROMPT

        user_content = conversation[1]["content"]
        assert user_content[0]["type"] == "input_text"
        images = [c for c in user_content if c["type"] == "input_image"]
        assert len(images) == 1
        assert images[0]["detail"] == "high"
        assert images[0]["image_url"].startswith("data:image/png;base64,")

    def test_image_payload_is_the_real_page(self, pages):
        extractor, client = _extractor([_Response(parsed=_extracted())])
        extractor.extract(pages)
        url = client.requests[0]["input"][1]["content"][1]["image_url"]
        assert base64.b64decode(url.split(",", 1)[1]) == pages[0].png_bytes

    def test_every_page_is_sent(self, multipage):
        """FR-1.4: all pages of one file go in one call."""
        extractor, client = _extractor([_Response(parsed=_extracted())])
        extractor.extract(multipage)
        images = [c for c in client.requests[0]["input"][1]["content"] if c["type"] == "input_image"]
        assert len(images) == 3

    def test_image_detail_follows_config(self, pages):
        cfg = Config().model_copy(update={"model": Config().model.model_copy(update={"image_detail": "low"})})
        extractor, client = _extractor([_Response(parsed=_extracted())], cfg)
        extractor.extract(pages)
        assert client.requests[0]["input"][1]["content"][1]["detail"] == "low"

    def test_tools_offered_when_enabled(self, pages):
        extractor, client = _extractor([_Response(parsed=_extracted())])
        extractor.extract(pages)
        assert client.requests[0]["tools"][0]["name"] == CROP_TOOL_NAME

    def test_tools_absent_when_ablated(self, pages):
        extractor, client = _extractor([_Response(parsed=_extracted())], Config().without_tools())
        extractor.extract(pages)
        assert "tools" not in client.requests[0]

    def test_repair_pass_uses_the_repair_prompt(self, pages):
        extractor, client = _extractor([_Response(parsed=_extracted())])
        violation = Violation(
            check_id="V1_LINE_SUM", severity="ERROR", message="sum 1050 vs subtotal 1140"
        )
        extractor.extract(pages, violations=[violation], previous=make_record())
        text = client.requests[0]["input"][1]["content"][0]["text"]
        assert "FAILED CHECKS" in text
        assert "sum 1050 vs subtotal 1140" in text
        assert "DO NOT adjust a field" in text

    def test_initial_pass_has_no_violation_text(self, pages):
        extractor, client = _extractor([_Response(parsed=_extracted())])
        extractor.extract(pages)
        assert "FAILED CHECKS" not in client.requests[0]["input"][1]["content"][0]["text"]


class TestExtractResult:
    def test_returns_a_domain_record_with_decimals(self, pages):
        extractor, _ = _extractor([_Response(parsed=_extracted())])
        result = extractor.extract(pages)
        assert result.record.subtotal == Decimal("1140.00")
        assert isinstance(result.record.total, Decimal)

    def test_reports_tokens_and_model(self, pages):
        extractor, _ = _extractor([_Response(parsed=_extracted(), usage=_Usage(3300, 600))])
        result = extractor.extract(pages)
        assert result.input_tokens == 3300
        assert result.output_tokens == 600
        assert result.model_used == "gpt-5.6-luna"

    def test_captures_reasoning(self, pages):
        """Plan D-6 trace data â€” the model's own account of what it changed."""
        extractor, _ = _extractor(
            [_Response(parsed=_extracted(reasoning="  subtotal was misread as 1410  "))]
        )
        assert extractor.extract(pages).reasoning == "subtotal was misread as 1410"

    def test_missing_reasoning_is_empty_string(self, pages):
        extractor, _ = _extractor([_Response(parsed=_extracted())])
        assert extractor.extract(pages).reasoning == ""

    def test_missing_usage_is_tolerated(self, pages):
        response = _Response(parsed=_extracted())
        response.usage = None  # type: ignore[assignment]
        extractor, _ = _extractor([response])
        assert extractor.extract(pages).input_tokens == 0


class TestInnerToolLoop:
    """Plan Â§2: crop requests are round trips WITHIN one ExtractionResult."""

    def test_executes_a_crop_then_returns_the_record(self, pages):
        extractor, client = _extractor(
            [
                _Response(output=[_FunctionCall(CROP_TOOL_NAME, {"page": 0, "x": 0.1, "y": 0.7, "width": 0.3, "height": 0.2})]),
                _Response(parsed=_extracted()),
            ]
        )
        result = extractor.extract(pages)

        assert len(client.requests) == 2
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == CROP_TOOL_NAME
        assert "Cropped page 0" in result.tool_calls[0].result_summary

    def test_tokens_sum_across_the_inner_loop(self, pages):
        """The outer budget must be charged for crop round trips too."""
        extractor, _ = _extractor(
            [
                _Response(output=[_FunctionCall(CROP_TOOL_NAME, {"page": 0, "x": 0.0, "y": 0.0, "width": 0.5, "height": 0.5})], usage=_Usage(1000, 100)),
                _Response(parsed=_extracted(), usage=_Usage(1500, 300)),
            ]
        )
        result = extractor.extract(pages)
        assert result.input_tokens == 2500
        assert result.output_tokens == 400

    def test_crop_image_is_fed_back(self, pages):
        extractor, client = _extractor(
            [
                _Response(output=[_FunctionCall(CROP_TOOL_NAME, {"page": 0, "x": 0.0, "y": 0.0, "width": 0.5, "height": 0.5})]),
                _Response(parsed=_extracted()),
            ]
        )
        extractor.extract(pages)
        conversation = client.requests[1]["input"]
        outputs = [m for m in conversation if m.get("type") == "function_call_output"]
        assert len(outputs) == 1
        assert any(part["type"] == "input_image" for part in outputs[0]["output"])

    def test_bad_crop_is_returned_as_a_recoverable_error(self, pages):
        """FR-5.4: the model gets another turn instead of losing the extraction."""
        extractor, client = _extractor(
            [
                _Response(output=[_FunctionCall(CROP_TOOL_NAME, {"page": 9, "x": 0.0, "y": 0.0, "width": 0.5, "height": 0.5})]),
                _Response(parsed=_extracted()),
            ]
        )
        result = extractor.extract(pages)
        assert result.record is not None
        assert "error" in result.tool_calls[0].result_summary
        output = [m for m in client.requests[1]["input"] if m.get("type") == "function_call_output"][0]
        assert "Tool error" in output["output"][0]["text"]

    def test_unknown_tool_is_reported_not_fatal(self, pages):
        extractor, _ = _extractor(
            [
                _Response(output=[_FunctionCall("summon_helper", {})]),
                _Response(parsed=_extracted()),
            ]
        )
        result = extractor.extract(pages)
        assert "unknown tool" in result.tool_calls[0].result_summary

    def test_malformed_tool_arguments_do_not_crash(self, pages):
        extractor, _ = _extractor(
            [
                _Response(output=[_FunctionCall(CROP_TOOL_NAME, "{not json")]),
                _Response(parsed=_extracted()),
            ]
        )
        assert extractor.extract(pages).record is not None

    def test_multiple_crops_in_one_turn(self, pages):
        calls = [
            _FunctionCall(CROP_TOOL_NAME, {"page": 0, "x": 0.0, "y": 0.0, "width": 0.4, "height": 0.2}, "c1"),
            _FunctionCall(CROP_TOOL_NAME, {"page": 0, "x": 0.0, "y": 0.7, "width": 0.4, "height": 0.2}, "c2"),
        ]
        extractor, _ = _extractor([_Response(output=calls), _Response(parsed=_extracted())])
        assert len(extractor.extract(pages).tool_calls) == 2

    def test_runaway_tool_loop_is_bounded(self, pages):
        """FR-5.4 cap. A model that only ever asks for crops must terminate."""
        cfg = Config().model_copy(
            update={"agent": Config().agent.model_copy(update={"max_tool_calls": 2})}
        )
        crop = {"page": 0, "x": 0.0, "y": 0.0, "width": 0.5, "height": 0.5}
        extractor, _ = _extractor(
            [_Response(output=[_FunctionCall(CROP_TOOL_NAME, crop)]) for _ in range(5)], cfg
        )
        with pytest.raises(ExtractionError, match="kept requesting tools"):
            extractor.extract(pages)


class TestExtractFailures:
    def test_no_pages_raises(self):
        extractor, _ = _extractor([])
        with pytest.raises(ExtractionError, match="no pages"):
            extractor.extract([])

    def test_provider_failure_becomes_extraction_error(self, pages):
        """FR-2.6: after the SDK exhausts retries this routes to REVIEW."""
        extractor, _ = _extractor([RuntimeError("503 upstream")])
        with pytest.raises(ExtractionError, match="provider call failed"):
            extractor.extract(pages)

    def test_missing_parsed_output_raises(self, pages):
        extractor, _ = _extractor([_Response(parsed=None)])
        with pytest.raises(ExtractionError, match="no parsed output"):
            extractor.extract(pages)

    def test_unparseable_amount_raises_extraction_error(self, pages):
        """A structurally valid response with untrustworthy values."""
        extractor, _ = _extractor([_Response(parsed=_extracted(subtotal="lots"))])
        with pytest.raises(ExtractionError, match="unusable extraction"):
            extractor.extract(pages)

    def test_ambiguous_date_raises_extraction_error(self, pages):
        extractor, _ = _extractor([_Response(parsed=_extracted(invoice_date="03/04/2026"))])
        with pytest.raises(ExtractionError, match="unusable extraction"):
            extractor.extract(pages)

    def test_dict_parsed_output_is_validated(self, pages):
        extractor, _ = _extractor([_Response(parsed={"nope": True})])
        with pytest.raises(ExtractionError, match="did not match schema"):
            extractor.extract(pages)


# ---------------------------------------------------------------------------
# Stub extractor (used by the agent-loop tests, FR-4.8)
# ---------------------------------------------------------------------------


class TestStubExtractor:
    def test_returns_scripted_records_in_order(self):
        first, second = make_record(), make_record(subtotal=Decimal("1"))
        stub = StubExtractor([first, second])
        assert stub.extract([]).record is first
        assert stub.extract([]).record is second

    def test_records_call_arguments(self):
        stub = StubExtractor([make_record()])
        violation = Violation(check_id="V1", severity="ERROR", message="m")
        previous = make_record()
        stub.extract([], violations=[violation], previous=previous)
        assert stub.calls[0]["violations"] == [violation]
        assert stub.calls[0]["previous"] is previous

    def test_initial_call_has_no_violations(self):
        stub = StubExtractor([make_record()])
        stub.extract([])
        assert stub.calls[0]["violations"] is None

    def test_can_raise(self):
        stub = StubExtractor([ExtractionError("boom")])
        with pytest.raises(ExtractionError):
            stub.extract([])

    def test_can_return_a_full_result(self):
        result = ExtractionResult(record=make_record(), input_tokens=42)
        assert StubExtractor([result]).extract([]).input_tokens == 42

    def test_exhaustion_is_a_loud_failure(self):
        stub = StubExtractor([make_record()])
        stub.extract([])
        with pytest.raises(AssertionError, match="exhausted"):
            stub.extract([])

    def test_satisfies_the_protocol(self):
        from invoiceaudit.extract.base import VisionExtractor

        assert isinstance(StubExtractor([]), VisionExtractor)

    def test_with_config_is_a_noop_returning_self(self):
        stub = StubExtractor([make_record()])
        assert stub.with_config(Config()) is stub


class TestWithConfig:
    """`with_config` is the per-arm binding seam the eval runner relies on.

    Regression guard for a live-run bug: the runner varied the config passed
    to `run_agent` but reused one extractor, so the no-tools ablation arm ran
    with the crop tool silently still enabled.
    """

    def test_returns_a_new_extractor_bound_to_the_new_config(self):
        extractor, client = _extractor([])
        rebound = extractor.with_config(Config().without_tools())
        assert rebound is not extractor
        assert rebound._cfg.agent.tools_enabled is False
        assert extractor._cfg.agent.tools_enabled is True  # original untouched

    def test_reuses_the_existing_client(self):
        extractor, client = _extractor([])
        rebound = extractor.with_config(Config().without_tools())
        assert rebound._client is client

    def test_rebound_extractor_offers_no_tools(self, pages):
        """End to end through extract(): the request must carry no tool schema."""
        extractor, client = _extractor([_Response(_extracted())])
        rebound = extractor.with_config(Config().without_tools())
        rebound.extract(pages)
        assert "tools" not in client.requests[0]
