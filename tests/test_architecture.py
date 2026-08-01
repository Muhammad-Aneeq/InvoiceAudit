"""Architectural invariants — spec §3.1.

These are the constraints that keep the project's central claim intact. They
are enforced by tests because a comment saying "do not import this" survives
exactly as long as the next person who needs a shortcut.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "invoiceaudit"
REPO = Path(__file__).resolve().parents[1]


def imports_of(module_path: Path) -> set[str]:
    """Every module this file imports, by dotted name."""
    tree = ast.parse(module_path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def package_modules() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


class TestPipelineDoesNotDependOnEval:
    """Spec §3.1: module 5 (eval) imports the pipeline, never the reverse.

    A pipeline that imported the eval harness would make the measurement
    apparatus part of the thing being measured.
    """

    # `__main__.py` is the CLI entry point; wiring the eval harness together is
    # its job. The constraint is that the *pipeline* must not depend on eval —
    # the measurement apparatus must not become part of what is measured.
    RUNTIME_MODULES = [
        p
        for p in package_modules()
        if "evaluation" not in p.parts and "dataset" not in p.parts and p.name != "__main__.py"
    ]

    @pytest.mark.parametrize("module", RUNTIME_MODULES, ids=lambda p: p.name)
    def test_runtime_modules_never_import_evaluation(self, module: Path):
        offenders = {name for name in imports_of(module) if "evaluation" in name}
        assert not offenders, f"{module.name} imports {offenders}"

    def test_the_pipeline_specifically_is_clean(self):
        """Named explicitly, since this is the invariant that matters."""
        for name in ("pipeline.py", "agent.py", "validation.py", "router.py", "fiat.py"):
            assert not any("evaluation" in i for i in imports_of(SRC / name)), name

    def test_the_evaluation_package_does_import_the_pipeline(self):
        """The dependency must exist in the correct direction."""
        runner = SRC / "evaluation" / "runner.py"
        assert any("invoiceaudit.pipeline" in name for name in imports_of(runner))


class TestNothingImportsTheReviewUi:
    """FR-10.4: nothing in modules 1-9 may depend on the optional UI.

    Enforced structurally by keeping `review_ui/` outside the package, and
    checked here so a future import cannot quietly create the dependency.
    """

    @pytest.mark.parametrize("module", package_modules(), ids=lambda p: p.name)
    def test_no_package_module_imports_review_ui(self, module: Path):
        offenders = {
            name for name in imports_of(module) if "review_ui" in name or "streamlit" in name
        }
        assert not offenders, f"{module.name} imports {offenders}"

    def test_review_ui_lives_outside_the_package(self):
        assert not (SRC / "review_ui").exists()


class TestValidatorPurity:
    """FR-3.3 / spec §3.1: the oracle must stay deterministic and side-effect free.

    If the validator becomes probabilistic or stateful, the architectural claim
    collapses — so the imports that would enable that are barred.
    """

    FORBIDDEN = ("openai", "requests", "httpx", "random", "urllib")

    def test_validation_imports_nothing_that_could_break_purity(self):
        found = imports_of(SRC / "validation.py")
        for banned in self.FORBIDDEN:
            assert not any(name.startswith(banned) for name in found), (
                f"validation.py imports {banned}"
            )

    def test_validation_does_not_import_the_extractor(self):
        found = imports_of(SRC / "validation.py")
        assert not any("extract" in name for name in found)

    def test_validation_does_not_read_the_clock_in_a_check(self):
        """`today` is a parameter precisely so output cannot depend on wall time.

        Checked via the AST rather than by string search: the module docstring
        legitimately *mentions* `date.today()` to explain why it is avoided, and
        `validate()` itself defaults the parameter from it. What must never
        happen is a CHECK function reading the clock, because that would make
        the same record validate differently across midnight.
        """
        tree = ast.parse((SRC / "validation.py").read_text(encoding="utf-8"))
        offenders: list[str] = []

        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef) or not node.name.startswith("check_"):
                continue
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Attribute)
                    and inner.func.attr == "today"
                ):
                    offenders.append(node.name)

        assert not offenders, f"check functions reading the clock: {offenders}"

    def test_every_check_receives_time_as_data(self):
        """A check that needs the date must take it, not fetch it."""
        tree = ast.parse((SRC / "validation.py").read_text(encoding="utf-8"))
        dated = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "check_v5_dates"
        ]
        assert dated, "V5 not found"
        assert "today" in {arg.arg for arg in dated[0].args.args}

    def test_fiat_detector_is_equally_pure(self):
        found = imports_of(SRC / "fiat.py")
        for banned in (*self.FORBIDDEN, "openai"):
            assert not any(name.startswith(banned) for name in found)


class TestFiatDetectorIsSeparateFromTheValidator:
    """Plan §7.4: two records vs one. Physical separation stops FR-3's
    single-record purity constraint from quietly widening."""

    def test_validation_does_not_import_the_fiat_detector(self):
        assert not any("fiat" in name for name in imports_of(SRC / "validation.py"))

    def test_validate_does_not_call_the_detector(self):
        source = (SRC / "validation.py").read_text(encoding="utf-8")
        assert "detect_fiat_repair" not in source

    def test_the_agent_owns_the_detector_call(self):
        assert any("fiat" in name for name in imports_of(SRC / "agent.py"))


class TestNoAgentFramework:
    """Spec non-goal #2: the loop is hand-rolled, deliberately.

    Guarding this in a test rather than a comment because "we could just add
    LangGraph here" is the single most likely unplanned drift in the project.
    """

    FRAMEWORKS = ("langchain", "langgraph", "crewai", "autogen", "llama_index", "haystack")

    @pytest.mark.parametrize("module", package_modules(), ids=lambda p: p.name)
    def test_no_module_imports_an_agent_framework(self, module: Path):
        found = {name.lower() for name in imports_of(module)}
        offenders = {n for n in found if any(f in n for f in self.FRAMEWORKS)}
        assert not offenders, f"{module.name} imports {offenders}"

    def test_no_framework_is_declared_as_a_dependency(self):
        manifest = (REPO / "pyproject.toml").read_text(encoding="utf-8").lower()
        for framework in self.FRAMEWORKS:
            assert framework not in manifest


class TestNoLlmJudge:
    """Spec non-goal #1: arithmetic is the oracle. No second model verifies the first."""

    def test_the_validator_makes_no_model_call(self):
        source = (SRC / "validation.py").read_text(encoding="utf-8")
        for marker in ("responses.parse", "chat.completions", "OpenAI("):
            assert marker not in source

    def test_the_fiat_detector_makes_no_model_call(self):
        source = (SRC / "fiat.py").read_text(encoding="utf-8")
        for marker in ("responses.parse", "chat.completions", "OpenAI("):
            assert marker not in source

    def test_the_router_makes_no_model_call(self):
        source = (SRC / "router.py").read_text(encoding="utf-8")
        for marker in ("responses.parse", "chat.completions", "OpenAI("):
            assert marker not in source

    def test_only_the_openai_adapter_constructs_a_client(self):
        constructing = [
            module.relative_to(SRC).as_posix()
            for module in package_modules()
            if "OpenAI(" in module.read_text(encoding="utf-8")
        ]
        assert constructing == ["extract/openai_extractor.py"], constructing


class TestNoFloatsInFinancialPaths:
    """NFR-2, at the source level.

    Catches the specific mistake of writing `float(...)` around money, which a
    runtime test only finds if that code path happens to execute.
    """

    MONEY_MODULES = ("validation.py", "fiat.py", "diffing.py", "models.py", "router.py")

    @pytest.mark.parametrize("name", MONEY_MODULES)
    def test_no_float_coercion_of_money(self, name: str):
        source = (SRC / name).read_text(encoding="utf-8")
        # `float(...)` is legitimate for confidence scores only, which live in
        # models.py's confidence dict and router.py's threshold comparison.
        offenders = [
            line.strip()
            for line in source.splitlines()
            if "float(" in line
            and not any(token in line for token in ("confidence", "#", '"""'))
        ]
        assert not offenders, f"{name}: {offenders}"
