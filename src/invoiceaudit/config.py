"""Configuration — plan §8, NFR-5, D-2.

Two sources, deliberately split:
  * `config.toml`  — every tunable, committed to the repo.
  * `.env`         — OPENAI_API_KEY only, gitignored.

A single file would mean either committing a secret or turning every tunable
into an env var. NFR-7 ("no API keys committed") wins over NFR-5's letter.

Monetary and tolerance values are **strings** in TOML and are rejected if
written as bare floats. TOML floats are IEEE-754, so `amount_tolerance = 0.02`
would inject a float into the financial path through the config file — the
exact NFR-2 violation this project is about. That rule is enforced here rather
than left to review.
"""

from __future__ import annotations

import os
import tomllib
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

DEFAULT_CONFIG_PATH = Path("config.toml")


class ConfigError(ValueError):
    """Configuration is missing, malformed, or violates NFR-2."""


def _decimal_from_string(value: Any) -> Any:
    """Coerce to Decimal, refusing floats.

    Accepting a float here would defeat the purpose: `Decimal(0.02)` is
    0.0200000000000000004163336342344337026588618755340576171875, and every
    downstream tolerance comparison would inherit that error.
    """
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):  # bool is an int subclass; never valid money
        raise ValueError("expected a quoted decimal string, got a boolean")
    if isinstance(value, float):
        raise ValueError(
            f"got a TOML float ({value!r}); write it as a quoted string "
            f'(e.g. "{value}") so it parses as an exact Decimal (NFR-2)'
        )
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        try:
            return Decimal(value.strip())
        except InvalidOperation as exc:
            raise ValueError(f"not a valid decimal: {value!r}") from exc
    raise ValueError(f"cannot interpret {value!r} as a decimal")


#: A Decimal that must be written as a string (or int) in TOML, never a float.
StrictDecimal = Annotated[Decimal, BeforeValidator(_decimal_from_string)]


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ModelConfig(_Section):
    provider: Literal["openai"] = "openai"
    name: str = "gpt-5.6-luna"
    image_detail: Literal["low", "high", "original", "auto"] = "high"
    max_retries: int = Field(default=3, ge=0)


class IngestionConfig(_Section):
    dpi: int = Field(default=175, ge=72, le=600)
    max_image_edge: int = Field(default=2400, ge=512)


class ValidationConfig(_Section):
    #: V1-V3 arithmetic tolerance, absorbing the invoice's own rounding.
    #: Distinct from EvalConfig.comparison_tolerance and NOT interchangeable.
    amount_tolerance: StrictDecimal = Decimal("0.02")
    tax_rate_max: StrictDecimal = Decimal("0.30")
    date_min: date = date(2000, 1, 1)
    date_future_days: int = Field(default=30, ge=0)


class AgentConfig(_Section):
    #: 0 gives exact single-pass behaviour through the same code path (FR-4.7).
    max_iterations: int = Field(default=3, ge=0)
    #: Hard per-document ceiling (NFR-9). Checked before each call, never after.
    token_budget_per_document: int = Field(default=60_000, gt=0)
    tools_enabled: bool = True
    max_tool_calls: int = Field(default=5, ge=0)


class RouterConfig(_Section):
    #: τ. A probability, not money — genuinely a float, and compared against
    #: the model's float confidences.
    confidence_threshold: float = Field(default=0.80, ge=0.0, le=1.0)
    #: M. Money, so Decimal.
    materiality_threshold: StrictDecimal = Decimal("10000.00")
    warnings_route_to_review: bool = True


class PricingConfig(_Section):
    """Per-million-token rates, for the FR-7.3 cost estimate.

    Defaults track the configured model. Keep these in step with
    `ModelConfig.name` — a stale rate silently misreports every cost figure in
    `run_summary.json` and the eval report.
    """

    input_per_mtok: StrictDecimal = Decimal("0.20")
    output_per_mtok: StrictDecimal = Decimal("1.20")

    def cost(self, input_tokens: int, output_tokens: int) -> Decimal:
        million = Decimal(1_000_000)
        return (
            Decimal(input_tokens) * self.input_per_mtok / million
            + Decimal(output_tokens) * self.output_per_mtok / million
        )


class EvalConfig(_Section):
    #: Fidelity-against-ground-truth tolerance. Tighter than the arithmetic
    #: tolerance because it measures a different thing (plan §7.8).
    comparison_tolerance: StrictDecimal = Decimal("0.01")
    vendor_fuzzy_threshold: float = Field(default=0.9, ge=0.0, le=1.0)
    run_tool_ablation: bool = True


class Config(_Section):
    model: ModelConfig = ModelConfig()
    ingestion: IngestionConfig = IngestionConfig()
    validation: ValidationConfig = ValidationConfig()
    agent: AgentConfig = AgentConfig()
    router: RouterConfig = RouterConfig()
    pricing: PricingConfig = PricingConfig()
    eval: EvalConfig = EvalConfig()

    def single_pass(self) -> Config:
        """This config with the repair loop disabled — the eval baseline arm.

        FR-4.7: the baseline is the same code path with the iteration budget
        at zero, never a second implementation.
        """
        return self.model_copy(update={"agent": self.agent.model_copy(update={"max_iterations": 0})})

    def without_tools(self) -> Config:
        """This config with crop_region disabled — the FR-5.3 ablation arm."""
        return self.model_copy(
            update={"agent": self.agent.model_copy(update={"tools_enabled": False})}
        )


def load_config(path: Path | str | None = None) -> Config:
    """Load config.toml. Missing file is fine — every field has a default."""
    resolved = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    if not resolved.exists():
        return Config()

    try:
        raw = tomllib.loads(resolved.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{resolved} is not valid TOML: {exc}") from exc

    try:
        return Config(**raw)
    except Exception as exc:  # pydantic ValidationError, message is the value
        raise ConfigError(f"{resolved} is invalid:\n{exc}") from exc


DEFAULT_ENV_PATH = Path(".env")


def load_dotenv(path: Path | str | None = None) -> dict[str, str]:
    """Read a `.env` file into os.environ without overwriting existing values.

    Deliberately hand-rolled rather than pulling in python-dotenv: the format
    we need is `KEY=value` and nothing more, and this keeps the dependency list
    to what the project actually uses.

    Existing environment variables win, so an explicitly exported key still
    beats a stale file — and Docker Compose's `env_file` handling stays
    authoritative inside the container.
    """
    resolved = Path(path) if path is not None else DEFAULT_ENV_PATH
    loaded: dict[str, str] = {}
    if not resolved.exists():
        return loaded

    for raw in resolved.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if not key:
            continue
        loaded[key] = value
        os.environ.setdefault(key, value)
    return loaded


def load_api_key(env: dict[str, str] | None = None) -> str:
    """Read OPENAI_API_KEY, raising a clear error when it is absent.

    Reads `.env` first when no explicit mapping is supplied, because that is
    the file `.env.example` tells the user to create. Without this the
    documented workflow silently fails outside Docker.

    Not part of Config: keeping the secret out of the config object means a
    dumped or logged Config can never leak it.
    """
    if env is None:
        load_dotenv()
        source: dict[str, str] = dict(os.environ)
    else:
        source = env

    key = (source.get("OPENAI_API_KEY") or "").strip()
    if not key:
        raise ConfigError(
            "OPENAI_API_KEY is not set. Copy .env.example to .env and fill it in, "
            "or export the variable in your shell."
        )
    return key
