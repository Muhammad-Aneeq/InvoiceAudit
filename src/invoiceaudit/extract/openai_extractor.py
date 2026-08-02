"""OpenAI adapter — module 2, plus the INNER tool loop (plan §2).

Two loops exist in this system and conflating them breaks both bounds:

  * The OUTER loop lives in `agent.py`. One iteration = one violation-driven
    retry, bounded by max_iterations / token budget / no-progress.
  * The INNER loop lives here. The model may request `crop_region` several
    times before it commits to an answer; each request is a round trip, and
    all of them together are ONE `ExtractionResult` with summed tokens.

`agent.py` never sees a tool call. This module never sees a repair decision.
"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Sequence
from typing import Any

from invoiceaudit.config import Config
from invoiceaudit.extract.base import ExtractionError, ExtractionResult
from invoiceaudit.extract.prompt import (
    SYSTEM_PROMPT,
    build_initial_prompt,
    build_repair_prompt,
)
from invoiceaudit.extract.schema import (
    ExtractedInvoice,
    ExtractionParseError,
    to_domain,
)
from invoiceaudit.extract.tools import (
    CROP_TOOL_NAME,
    build_crop_tool_schema,
    execute_crop_tool,
)
from invoiceaudit.ingestion import PageImage
from invoiceaudit.models import InvoiceRecord, ToolCall, Violation


def _data_url(png_bytes: bytes) -> str:
    return f"data:image/png;base64,{base64.b64encode(png_bytes).decode('ascii')}"


class OpenAIExtractor:
    """Vision-native extraction via the Responses API.

    Uses `client.responses.parse(text_format=ExtractedInvoice)` so the payload
    is schema-constrained and Pydantic-validated at the boundary, satisfying
    FR-2.2's "not free-text JSON parsing".
    """

    def __init__(self, cfg: Config, client: Any | None = None, api_key: str | None = None) -> None:
        self._cfg = cfg
        self._client = client if client is not None else self._build_client(cfg, api_key)

    def with_config(self, cfg: Config) -> OpenAIExtractor:
        """Rebind to `cfg`, reusing the existing client connection.

        `extract()` reads tool availability and image detail from `self._cfg`,
        so per-arm eval configs must be bound here — passing them only to
        `run_agent` leaves this extractor on the config it was built with.
        """
        return OpenAIExtractor(cfg, client=self._client)

    @staticmethod
    def _build_client(cfg: Config, api_key: str | None) -> Any:
        from openai import OpenAI  # imported lazily so tests need no key

        from invoiceaudit.config import load_api_key

        return OpenAI(
            api_key=api_key or load_api_key(),
            max_retries=cfg.model.max_retries,  # FR-2.6 backoff
        )

    # -- public API ---------------------------------------------------------

    def extract(
        self,
        pages: Sequence[PageImage],
        violations: Sequence[Violation] | None = None,
        previous: InvoiceRecord | None = None,
    ) -> ExtractionResult:
        if not pages:
            raise ExtractionError("no pages to extract from")

        is_repair = violations is not None and previous is not None
        tools_on = self._cfg.agent.tools_enabled

        if is_repair:
            instruction = build_repair_prompt(
                previous,  # type: ignore[arg-type]
                violations,  # type: ignore[arg-type]
                tools_available=tools_on,
            )
        else:
            instruction = build_initial_prompt(len(pages))

        content: list[dict[str, Any]] = [{"type": "input_text", "text": instruction}]
        for page in pages:
            content.append(
                {
                    "type": "input_image",
                    "image_url": _data_url(page.png_bytes),
                    "detail": self._cfg.model.image_detail,
                }
            )

        conversation: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ]

        tool_schema = [build_crop_tool_schema(len(pages))] if tools_on else None

        started = time.monotonic()
        tool_calls: list[ToolCall] = []
        input_tokens = 0
        output_tokens = 0

        # INNER LOOP. Bounded by max_tool_calls (FR-5.4); +1 because the final
        # turn produces the answer rather than another tool call.
        for _ in range(self._cfg.agent.max_tool_calls + 1):
            response = self._call(conversation, tool_schema)
            usage_in, usage_out = _usage(response)
            input_tokens += usage_in
            output_tokens += usage_out

            requests = _pending_tool_calls(response)
            if not requests:
                parsed = _parsed_invoice(response)
                try:
                    record = to_domain(parsed)
                except ExtractionParseError as exc:
                    raise ExtractionError(f"unusable extraction: {exc}") from exc

                return ExtractionResult(
                    record=record,
                    tool_calls=tool_calls,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    model_used=getattr(response, "model", self._cfg.model.name),
                    reasoning=(parsed.reasoning or "").strip(),
                )

            # Execute each requested crop and feed the image back.
            conversation.extend(_assistant_turn(response))
            for request in requests:
                record_call, message = self._run_tool(request, pages)
                tool_calls.append(record_call)
                conversation.append(message)

        raise ExtractionError(
            f"model kept requesting tools after {self._cfg.agent.max_tool_calls} "
            f"calls without returning a record"
        )

    # -- internals ----------------------------------------------------------

    def _call(self, conversation: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> Any:
        kwargs: dict[str, Any] = {
            "model": self._cfg.model.name,
            "input": conversation,
            "text_format": ExtractedInvoice,
        }
        if tools:
            kwargs["tools"] = tools

        try:
            return self._client.responses.parse(**kwargs)
        except Exception as exc:  # SDK has already exhausted max_retries
            raise ExtractionError(f"provider call failed: {exc}") from exc

    def _run_tool(
        self, request: dict[str, Any], pages: Sequence[PageImage]
    ) -> tuple[ToolCall, dict[str, Any]]:
        name = request.get("name", "")
        call_id = request.get("call_id", "")
        raw_args = request.get("arguments") or "{}"

        try:
            arguments = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
        except json.JSONDecodeError:
            arguments = {}

        if name != CROP_TOOL_NAME:
            # Unknown tool: report it back as an error the model can recover
            # from, rather than failing the whole extraction (FR-5.4).
            return (
                ToolCall(name=name, arguments=arguments, result_summary=f"error: unknown tool {name}"),
                _tool_error(call_id, f"unknown tool {name!r}"),
            )

        outcome = execute_crop_tool(arguments, pages, self._cfg.ingestion)
        call = ToolCall(name=name, arguments=arguments, result_summary=outcome.summary)

        if outcome.error is not None:
            return call, _tool_error(call_id, outcome.error)

        return call, {
            "type": "function_call_output",
            "call_id": call_id,
            "output": [
                {"type": "input_text", "text": outcome.summary},
                {
                    "type": "input_image",
                    "image_url": _data_url(outcome.png_bytes or b""),
                    "detail": "high",
                },
            ],
        }


# ---------------------------------------------------------------------------
# Response shape helpers
#
# Kept as free functions operating defensively on the response object so the
# adapter can be unit-tested against a fake client, and so a minor SDK shape
# change surfaces in one place.
# ---------------------------------------------------------------------------


def _usage(response: Any) -> tuple[int, int]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0, 0
    return int(getattr(usage, "input_tokens", 0) or 0), int(
        getattr(usage, "output_tokens", 0) or 0
    )


def _pending_tool_calls(response: Any) -> list[dict[str, Any]]:
    """Extract function-call requests from a response, if any."""
    calls: list[dict[str, Any]] = []
    for item in getattr(response, "output", None) or []:
        if getattr(item, "type", None) != "function_call":
            continue
        calls.append(
            {
                "name": getattr(item, "name", ""),
                "call_id": getattr(item, "call_id", "") or getattr(item, "id", ""),
                "arguments": getattr(item, "arguments", "{}"),
            }
        )
    return calls


def _assistant_turn(response: Any) -> list[dict[str, Any]]:
    """The assistant items to echo back so the tool result has an anchor."""
    turn: list[dict[str, Any]] = []
    for item in getattr(response, "output", None) or []:
        if getattr(item, "type", None) == "function_call":
            turn.append(
                {
                    "type": "function_call",
                    "call_id": getattr(item, "call_id", "") or getattr(item, "id", ""),
                    "name": getattr(item, "name", ""),
                    "arguments": getattr(item, "arguments", "{}"),
                }
            )
    return turn


def _tool_error(call_id: str, message: str) -> dict[str, Any]:
    """A tool failure the model can react to — never an exception (FR-5.4)."""
    return {
        "type": "function_call_output",
        "call_id": call_id,
        "output": [{"type": "input_text", "text": f"Tool error: {message}"}],
    }


def _parsed_invoice(response: Any) -> ExtractedInvoice:
    parsed = getattr(response, "output_parsed", None)
    if isinstance(parsed, ExtractedInvoice):
        return parsed
    if parsed is None:
        refusal = getattr(response, "refusal", None) or getattr(response, "status", "")
        raise ExtractionError(
            f"provider returned no parsed output (status={refusal!r})"
        )
    # Structured output guarantees the shape, but validate rather than trust.
    try:
        return ExtractedInvoice.model_validate(parsed)
    except Exception as exc:
        raise ExtractionError(f"provider output did not match schema: {exc}") from exc
