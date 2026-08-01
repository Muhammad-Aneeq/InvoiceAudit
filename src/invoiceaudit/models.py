"""Domain models — spec §4.

Every monetary value is a `Decimal` and serializes to JSON as a **string**
(NFR-2). A float anywhere in a financial path is a defect, including at the
JSON boundary: a float-serialized total in the "ERP-ready" output would undo
the project's trust argument at the very last step.

These are the *domain* models. The schema handed to the LLM is deliberately
different — see `extract/schema.py` and plan D-1.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, field_validator

from invoiceaudit.currencies import ISO_4217

# Decimal in Python, string in JSON. `when_used="json"` keeps `model_dump()`
# returning real Decimals for internal use while `model_dump_json()` emits
# strings.
Money = Annotated[Decimal, PlainSerializer(str, return_type=str, when_used="json")]

Decision = Literal["AUTO_ACCEPT", "REVIEW"]
Severity = Literal["ERROR", "WARNING"]
RepairOutcome = Literal[
    "not_needed",  # clean on the first pass
    "repaired",  # ERRORs cleared by the loop
    "unrepaired",  # budget exhausted, ERRORs remain
    "no_progress",  # loop halted: disputed fields unchanged
    "extraction_failed",  # never produced a parseable record
]

# Fields FR-4.9 treats as aggregates. Defined here because both the fiat
# detector and the diffing helper need the same definition, and a divergence
# between them would silently break condition (a).
AGGREGATE_FIELDS: frozenset[str] = frozenset({"subtotal", "tax_amount", "total"})

CONFIDENCE_FIELDS: tuple[str, ...] = (
    "vendor_name",
    "invoice_number",
    "invoice_date",
    "due_date",
    "currency",
    "line_items",
    "subtotal",
    "tax_amount",
    "total",
)


class LineItem(BaseModel):
    """One line on the invoice.

    `quantity` and `unit_price` are optional because many invoices — services
    invoices especially — show a description and an amount only. FR-3.1
    requires *absent* be distinguishable from *zero*: if these were
    non-optional and defaulted to 0, V2 would flag every quantity-less line as
    `0 × price != amount`.
    """

    model_config = ConfigDict(extra="forbid")

    description: str
    quantity: Money | None = None
    unit_price: Money | None = None
    amount: Money  # expected: quantity * unit_price, when both are present


class InvoiceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vendor_name: str
    invoice_number: str
    invoice_date: date  # the ISSUE date specifically
    due_date: date | None = None
    currency: str  # ISO 4217, e.g. "USD"
    line_items: list[LineItem] = Field(min_length=1)
    subtotal: Money
    tax_amount: Money  # 0 if no tax shown
    total: Money
    field_confidence: dict[str, float] = Field(default_factory=dict)

    @field_validator("currency")
    @classmethod
    def _normalize_currency(cls, v: str) -> str:
        # Uppercase here so V6 checks a canonical form; V6 itself decides
        # whether an unknown code is a violation, rather than this raising —
        # a bad currency must surface as a routable Violation, not a parse
        # error that loses the whole record.
        return v.strip().upper()

    @property
    def currency_is_valid(self) -> bool:
        return self.currency in ISO_4217


class Violation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check_id: str  # "V1_LINE_SUM", or "R1_SUSPECT_FIAT" for repair-time checks
    severity: Severity
    message: str  # human-readable, specific, quantified (FR-3.2)
    fields_involved: list[str] = Field(default_factory=list)


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    arguments: dict[str, object] = Field(default_factory=dict)
    result_summary: str = ""


class RepairAttempt(BaseModel):
    """One pass of the outer loop. Iteration 0 is the initial extraction.

    This is the audit trail NFR-10 requires. For an agentic system a
    per-iteration record is not optional telemetry: without it a bad repair
    cannot be attributed to a step, and the false-repair metric cannot be
    traced back to what actually changed.
    """

    model_config = ConfigDict(extra="forbid")

    iteration: int
    record: InvoiceRecord | None  # None if this attempt failed to parse
    violations: list[Violation] = Field(default_factory=list)
    tool_calls: list[ToolCall] = Field(default_factory=list)
    fields_changed: list[str] = Field(default_factory=list)  # vs previous attempt
    suspect_fiat: bool = False  # FR-4.9 fired on THIS attempt
    #: The model's own account of what it corrected (plan D-6). Empty on the
    #: initial pass. Trace data only — never used for routing, since it is
    #: model self-report and the whole thesis is that arithmetic judges.
    reasoning: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0


class PipelineResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_file: str
    record: InvoiceRecord | None
    violations: list[Violation] = Field(default_factory=list)  # on the FINAL record
    decision: Decision
    decision_reasons: list[str] = Field(default_factory=list)
    attempts: list[RepairAttempt] = Field(default_factory=list)
    iterations_used: int = 0  # attempts beyond the initial pass
    repair_outcome: RepairOutcome = "not_needed"
    model_used: str = ""
    total_latency_ms: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    estimated_cost_usd: Money = Decimal("0")

    @property
    def suspect_fiat(self) -> bool:
        """Whether FR-4.9 fired at any point during this document's repair."""
        return any(a.suspect_fiat for a in self.attempts)
