"""Config layer — plan §8, NFR-2, NFR-5, NFR-9.

The load-bearing test here is `TestNoFloatsInMoneyFields`: it makes NFR-2
mechanically enforced at config-load time instead of a review convention.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from invoiceaudit.config import (
    Config,
    ConfigError,
    PricingConfig,
    load_api_key,
    load_config,
)

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.toml"


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(body, encoding="utf-8")
    return path


class TestDefaults:
    def test_all_sections_have_defaults(self):
        cfg = Config()
        assert cfg.validation.amount_tolerance == Decimal("0.02")
        assert cfg.eval.comparison_tolerance == Decimal("0.01")
        assert cfg.router.confidence_threshold == 0.80
        assert cfg.router.materiality_threshold == Decimal("10000.00")
        assert cfg.agent.max_iterations == 3
        assert cfg.agent.token_budget_per_document == 60_000

    def test_missing_file_falls_back_to_defaults(self, tmp_path: Path):
        assert load_config(tmp_path / "nope.toml") == Config()

    def test_the_two_tolerances_are_different_values(self):
        """Guards against someone "tidying" them into one setting.

        ±0.02 absorbs the invoice's own rounding; ±0.01 measures extraction
        fidelity against ground truth. Different jobs (plan §7.8).
        """
        cfg = Config()
        assert cfg.validation.amount_tolerance != cfg.eval.comparison_tolerance


class TestRepoConfigLoads:
    def test_committed_config_is_valid(self):
        """The shipped config.toml must actually parse."""
        cfg = load_config(REPO_CONFIG)
        # Degradation experiment: weak model + low detail + 90 DPI, to induce
        # the misreads the repair loop exists to fix. The full-fidelity luna
        # baseline is archived in eval/baseline_luna_high/.
        assert cfg.model.name == "gpt-5.4-nano"
        assert cfg.model.image_detail == "low"
        assert cfg.ingestion.dpi == 90
        assert cfg.validation.date_min == date(2000, 1, 1)
        assert cfg.pricing.input_per_mtok == Decimal("0.20")

    def test_pricing_matches_the_configured_model(self):
        """A stale rate silently misreports every cost figure we publish."""
        expected = {
            "gpt-5.4-nano": (Decimal("0.20"), Decimal("1.25")),
            "gpt-5.6-luna": (Decimal("0.20"), Decimal("1.20")),
            "gpt-5.6-terra": (Decimal("2.00"), Decimal("12.00")),
            "gpt-5.6-sol": (Decimal("5.00"), Decimal("30.00")),
        }
        cfg = load_config(REPO_CONFIG)
        assert cfg.model.name in expected, f"unknown model {cfg.model.name}"
        assert (cfg.pricing.input_per_mtok, cfg.pricing.output_per_mtok) == expected[
            cfg.model.name
        ]

    def test_committed_money_values_are_exact_decimals(self):
        cfg = load_config(REPO_CONFIG)
        # Exact, not 0.020000000000000000416...
        assert str(cfg.validation.amount_tolerance) == "0.02"
        assert str(cfg.router.materiality_threshold) == "10000.00"


class TestNoFloatsInMoneyFields:
    """NFR-2, enforced at load time."""

    @pytest.mark.parametrize(
        ("section", "key"),
        [
            ("validation", "amount_tolerance"),
            ("validation", "tax_rate_max"),
            ("router", "materiality_threshold"),
            ("pricing", "input_per_mtok"),
            ("pricing", "output_per_mtok"),
            ("eval", "comparison_tolerance"),
        ],
    )
    def test_bare_float_is_rejected(self, tmp_path: Path, section: str, key: str):
        path = _write(tmp_path, f"[{section}]\n{key} = 0.02\n")
        with pytest.raises(ConfigError, match="quoted string"):
            load_config(path)

    def test_the_error_explains_the_fix(self, tmp_path: Path):
        path = _write(tmp_path, "[validation]\namount_tolerance = 0.02\n")
        with pytest.raises(ConfigError) as exc:
            load_config(path)
        assert "NFR-2" in str(exc.value)

    def test_quoted_string_is_accepted(self, tmp_path: Path):
        path = _write(tmp_path, '[validation]\namount_tolerance = "0.05"\n')
        assert load_config(path).validation.amount_tolerance == Decimal("0.05")

    def test_integer_is_accepted(self, tmp_path: Path):
        path = _write(tmp_path, '[router]\nmateriality_threshold = 5000\n')
        assert load_config(path).router.materiality_threshold == Decimal("5000")

    def test_boolean_is_rejected(self, tmp_path: Path):
        path = _write(tmp_path, "[validation]\namount_tolerance = true\n")
        with pytest.raises(ConfigError):
            load_config(path)

    def test_nonsense_string_is_rejected(self, tmp_path: Path):
        path = _write(tmp_path, '[validation]\namount_tolerance = "two cents"\n')
        with pytest.raises(ConfigError):
            load_config(path)

    def test_decimal_string_precision_survives(self, tmp_path: Path):
        """The whole reason for the rule."""
        path = _write(tmp_path, '[validation]\namount_tolerance = "0.02"\n')
        loaded = load_config(path).validation.amount_tolerance
        assert loaded == Decimal("0.02")
        assert loaded != Decimal(0.02)  # what a TOML float would have given


class TestValidationFailures:
    def test_malformed_toml_raises_config_error(self, tmp_path: Path):
        path = _write(tmp_path, "[model\nname = 'x'\n")
        with pytest.raises(ConfigError, match="not valid TOML"):
            load_config(path)

    def test_unknown_key_is_rejected(self, tmp_path: Path):
        """extra="forbid" catches typos rather than silently ignoring them."""
        path = _write(tmp_path, "[agent]\nmax_iteration = 5\n")
        with pytest.raises(ConfigError):
            load_config(path)

    def test_unknown_section_is_rejected(self, tmp_path: Path):
        path = _write(tmp_path, "[agnet]\nmax_iterations = 5\n")
        with pytest.raises(ConfigError):
            load_config(path)

    def test_negative_iterations_rejected(self, tmp_path: Path):
        path = _write(tmp_path, "[agent]\nmax_iterations = -1\n")
        with pytest.raises(ConfigError):
            load_config(path)

    def test_zero_token_budget_rejected(self, tmp_path: Path):
        """NFR-9: a zero budget would make every repair impossible silently."""
        path = _write(tmp_path, "[agent]\ntoken_budget_per_document = 0\n")
        with pytest.raises(ConfigError):
            load_config(path)

    @pytest.mark.parametrize("value", [-0.1, 1.1])
    def test_confidence_threshold_must_be_a_probability(self, tmp_path: Path, value: float):
        path = _write(tmp_path, f"[router]\nconfidence_threshold = {value}\n")
        with pytest.raises(ConfigError):
            load_config(path)

    def test_bad_image_detail_rejected(self, tmp_path: Path):
        path = _write(tmp_path, '[model]\nimage_detail = "medium"\n')
        with pytest.raises(ConfigError):
            load_config(path)


class TestArmDerivation:
    """FR-4.7 / FR-5.3: arms are derived from one config, not hand-built."""

    def test_single_pass_zeroes_iterations_only(self):
        cfg = Config()
        baseline = cfg.single_pass()
        assert baseline.agent.max_iterations == 0
        assert baseline.agent.tools_enabled == cfg.agent.tools_enabled
        assert baseline.validation == cfg.validation
        assert baseline.router == cfg.router

    def test_without_tools_disables_tools_only(self):
        cfg = Config()
        ablation = cfg.without_tools()
        assert ablation.agent.tools_enabled is False
        assert ablation.agent.max_iterations == cfg.agent.max_iterations

    def test_derivation_does_not_mutate_the_original(self):
        cfg = Config()
        cfg.single_pass()
        cfg.without_tools()
        assert cfg.agent.max_iterations == 3
        assert cfg.agent.tools_enabled is True

    def test_config_is_frozen(self):
        with pytest.raises(Exception):
            Config().agent.max_iterations = 9  # type: ignore[misc]


class TestPricing:
    def test_cost_is_exact_decimal_arithmetic(self):
        pricing = PricingConfig(input_per_mtok="2.00", output_per_mtok="12.00")
        # 3,300 in + 600 out => 0.0066 + 0.0072
        assert pricing.cost(3_300, 600) == Decimal("0.0138")

    def test_zero_tokens_costs_nothing(self):
        assert PricingConfig().cost(0, 0) == Decimal("0")

    def test_cost_returns_decimal_not_float(self):
        assert isinstance(PricingConfig().cost(1000, 100), Decimal)


class TestApiKey:
    def test_reads_from_env(self):
        assert load_api_key({"OPENAI_API_KEY": "sk-test"}) == "sk-test"

    def test_strips_whitespace(self):
        assert load_api_key({"OPENAI_API_KEY": "  sk-test \n"}) == "sk-test"

    @pytest.mark.parametrize("env", [{}, {"OPENAI_API_KEY": ""}, {"OPENAI_API_KEY": "   "}])
    def test_missing_key_raises_actionable_error(self, env: dict[str, str]):
        with pytest.raises(ConfigError, match=".env"):
            load_api_key(env)

    def test_key_is_not_part_of_config(self):
        """A dumped or logged Config must never be able to leak the secret."""
        assert "OPENAI_API_KEY" not in Config().model_dump_json()
        assert not any("key" in f.lower() for f in Config.model_fields)
