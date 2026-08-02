"""The extractor seam — spec FR-2.5.

`VisionExtractor` is the interface the pipeline depends on, so a second
provider can be added without touching the loop, the validator, or the router.

`StubExtractor` lives here rather than in the test tree because FR-4.8
requires the agent loop's control logic be unit-testable with a stubbed
extractor and **zero network access**. Making the stub part of the package
means the loop's contract is exercised against the same interface a real
provider implements.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from typing import TYPE_CHECKING

from invoiceaudit.ingestion import PageImage
from invoiceaudit.models import InvoiceRecord, ToolCall

if TYPE_CHECKING:
    from invoiceaudit.config import Config


class ExtractionError(Exception):
    """The provider could not produce a usable record.

    Covers transport failure after retries, a refusal, and a response that
    parsed structurally but carried values we will not trust. All three route
    to REVIEW (FR-2.6) rather than crashing the batch.
    """


@dataclass(frozen=True)
class ExtractionResult:
    """One completed pass of the *inner* loop.

    Token counts are summed across every round trip the inner tool loop made,
    because that total is what the outer loop's budget must charge against
    (plan §2). A crop request is not a repair iteration.
    """

    record: InvoiceRecord
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    model_used: str = ""
    #: Model's stated diagnosis on a repair pass (plan D-6). Trace data only.
    reasoning: str = ""


@runtime_checkable
class VisionExtractor(Protocol):
    def extract(
        self,
        pages: Sequence[PageImage],
        violations: Sequence[object] | None = None,
        previous: InvoiceRecord | None = None,
    ) -> ExtractionResult:
        """Extract a record from `pages`.

        `violations` and `previous` are None on the initial pass. When present,
        this is a repair iteration: the violations are the quantified failures
        to correct, and `previous` is the record that produced them.
        """
        ...

    def with_config(self, cfg: Config) -> VisionExtractor:
        """Return an extractor bound to `cfg` instead of the one it holds.

        The eval runner varies config per arm (single-pass, no-tools ablation)
        while reusing one provider connection. Tool availability is decided
        *inside* the extractor from its own config, so an arm that only swaps
        the config passed to `run_agent` would silently keep tools enabled —
        the ablation arm would measure nothing. Rebinding is therefore part of
        the seam's contract, not an implementation nicety.
        """
        ...


class StubExtractor:
    """Scripted extractor for testing the loop without a network.

    Give it a sequence of outcomes — an `InvoiceRecord`, an `ExtractionResult`,
    or an exception to raise — and it returns them in order, recording the
    arguments it was called with so tests can assert on what the loop sent.
    """

    def __init__(
        self,
        outcomes: Sequence[InvoiceRecord | ExtractionResult | BaseException],
        *,
        input_tokens: int = 1_000,
        output_tokens: int = 200,
        model_used: str = "stub-model",
        repeat_last: bool = False,
    ) -> None:
        """`repeat_last=True` keeps returning the final scripted outcome.

        Models a document the agent cannot honestly repair — e.g. one whose
        printed subtotal is genuinely wrong, where every re-read yields the same
        (correct) extraction. Without this a test would have to guess how many
        iterations the loop will spend before no-progress detection halts it.
        """
        self._outcomes = list(outcomes)
        self._input_tokens = input_tokens
        self._output_tokens = output_tokens
        self._model_used = model_used
        self._repeat_last = repeat_last
        self.calls: list[dict[str, object]] = []

    @property
    def call_count(self) -> int:
        return len(self.calls)

    def with_config(self, cfg: Config) -> StubExtractor:
        """Scripted outcomes are config-independent; rebinding is a no-op.

        The runner still calls this once per arm, so tests that need to see
        which configs the runner bound should subclass and record `cfg`.
        """
        return self

    def extract(
        self,
        pages: Sequence[PageImage],
        violations: Sequence[object] | None = None,
        previous: InvoiceRecord | None = None,
    ) -> ExtractionResult:
        self.calls.append(
            {
                "page_count": len(pages),
                "violations": list(violations) if violations is not None else None,
                "previous": previous,
            }
        )

        if not self._outcomes:
            raise AssertionError(
                f"StubExtractor exhausted: the loop called extract() "
                f"{self.call_count} times but only "
                f"{self.call_count - 1} outcomes were scripted"
            )

        # Keep the last outcome in place when repeating, so the loop's own
        # termination logic decides when to stop rather than the stub.
        outcome = (
            self._outcomes[0]
            if self._repeat_last and len(self._outcomes) == 1
            else self._outcomes.pop(0)
        )
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, ExtractionResult):
            return outcome
        return ExtractionResult(
            record=outcome,
            input_tokens=self._input_tokens,
            output_tokens=self._output_tokens,
            model_used=self._model_used,
        )
