# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Current state

**Built and tested.** All four milestones (M1–M4) landed; ~1,100 tests pass; 100% branch coverage on every decision-making module (`validation`, `router`, `agent`, `fiat`, `diffing`, `persistence`, `pipeline`). Two live eval runs exist: `gpt-5.6-luna` at high detail (all metrics vacuous — model too strong for the synthetic set) and `gpt-5.4-nano` at low detail / 90 DPI (real repairs, real findings; see `eval/report.md` and `BUILD_REPORT.md`).

Beyond the spec, a **FastAPI backend (`src/invoiceaudit/api/`) and React frontend (`frontend/`)** were added on explicit user direction — a second recorded non-goal override, like Docker (D-1). The API imports the pipeline, never the reverse. `INVOICEAUDIT_STUB_EXTRACTOR=1` serves scripted extractions (no key, no spend) for demos and E2E.

Documents:

- **`InvoiceAudit_Specification.md` — v2.1, externally reviewed and APPROVED FOR IMPLEMENTATION.** The source of truth. Its header lists sections the reviewer explicitly endorsed — do not "improve" those away.
- `InvoiceAudit_Technical_Plan.md` — v2.0, derived from spec v2.1; §12 records live findings (O-1/O-3/O-5 resolved).
- `BUILD_REPORT.md` — per-phase account of what was built, bugs hit, and honest gaps.
- `InvoiceAudit_Specification_v1.1_reviewer_variant.md` — reference only; do not build from it.

## The architecture in one paragraph

Extraction is **agentic**: a bounded repair loop where the *deterministic validator is the oracle*. Extract â†’ validate â†’ if any ERROR violation, feed the quantified violation messages back with the page images and a `crop_region` tool â†’ re-validate â†’ repeat, bounded on three axes (max iterations, per-document token budget, no-progress detection). The validator is the agent's feedback signal **and** the routing gate. Single-pass mode is the same code path with iterations set to 0, and it's the measured eval baseline.

The claim being demonstrated: a cheap deterministic verifier in the loop beats a second model as a correctness mechanism. Which is why **LLM-as-judge is the #1 non-goal** â€” a model verifying the model reintroduces correlated errors and destroys the thesis. Same reason there's no agent framework: the loop is ~40 lines and hand-rolling it shows the mechanism instead of hiding it.

## The failure mode to design against

**The loop can satisfy the verifier without reading the document.** Told "line items sum to 1,140 but subtotal reads 1,410," the lazy repair is to overwrite `subtotal` with 1,140 â€” arithmetic now reconciles, validation passes, the invoice is auto-accepted, and it's wrong. That converts a *caught* failure into a *silent* one, which is the exact problem the project exists to solve.

Three guards, all mandatory, in increasing order of strength:

1. **FR-4.5** â€” the repair prompt forbids adjusting a field purely to force reconciliation. Weakest guard; it's an instruction the model can ignore.
2. **FR-4.9 â€” the deterministic fiat detector.** The primary guard. After each repair iteration, compare against the *immediately preceding* attempt: if **only** aggregate fields (`subtotal`/`tax_amount`/`total`) changed **and** each changed aggregate equals the value implied by the fields that didn't change, flag `R1_SUSPECT_FIAT` as a WARNING â†’ routes to REVIEW. Pure function of (previous, current, tolerance) â€” **not part of the validator**, which stays single-record. Persists once fired. Deliberately produces false positives (a genuinely misread subtotal, correctly fixed, also trips it) â€” accepted, because a wasted review costs less than an auto-accepted wrong invoice.
3. **FR-9.4** â€” eval measures **false-repair rate** (repaired but still wrong), **suspect-fiat rate** (detector precision), and **fiat leakage** (false repairs the detector missed â€” its recall on the cases that matter).

M4 gates on both directions: agentic must not lower auto-accept precision below baseline, **and** must not hold precision by refusing to accept anything (accept-rate delta >10pp is a reportable finding). FR-4.9 pushes against that second criterion by design, so read them together.

## Stack (confirmed â€” don't re-litigate)

Python 3.12 via `uv` · Pydantic v2 · OpenAI Responses API (model set in `config.toml`; currently `gpt-5.4-nano` for the degradation experiment, previously `gpt-5.6-luna`) · `pypdfium2` for PDF→image · WeasyPrint + Jinja2 for dataset generation · `rapidfuzz` · `typer` · `pytest` · Docker Compose + devcontainer · **FastAPI + uvicorn** (API) · **React + Vite + TypeScript, Playwright** (frontend, Node on host).

`python` on this machine is the Microsoft Store stub, but **`uv run` works on the host** and is the fastest loop for tests and the API server. Only WeasyPrint (dataset generation) genuinely needs the container. Port 8000 is occupied on this machine — the API defaults to **8043**.

## Commands (per NFR-4 — implement these, don't invent others)

```bash
# host (fast loop)
uv run pytest                                    # full suite, no network needed
uv run pytest tests/test_validation.py -q        # single module
uv run python -m invoiceaudit serve              # HTTP API on :8043 (+ frontend/dist if built)
INVOICEAUDIT_STUB_EXTRACTOR=1 uv run python -m invoiceaudit serve   # demo/E2E mode, no key, no spend

# container (needed for WeasyPrint / dataset generation)
docker compose run --rm app python -m invoiceaudit run <path>              # agentic (default)
docker compose run --rm app python -m invoiceaudit run <path> --no-repair  # single-pass baseline
docker compose run --rm app python -m invoiceaudit generate-dataset        # PDFs + labels
docker compose run --rm app python -m invoiceaudit eval                    # 3 arms -> eval/report.md
docker compose run --rm app pytest

# frontend (from frontend/)
npm run dev            # Vite dev server on :5173, proxies /api -> :8043
npm run build          # typecheck + build to frontend/dist (served by the API)
npx playwright test    # E2E: launches its own stub-mode server on :8043
```

Config is split (plan D-2): `config.toml` holds tunables (model, Ï„ default 0.80, materiality M default 10,000.00, tolerances, warning policy) and is committed; `.env` holds `OPENAI_API_KEY` only and is gitignored. **Monetary and tolerance values are strings in TOML** â€” a bare `0.02` is an IEEE-754 float and injects one into the financial path via the config file.

## Architecture

Five-stage pipeline, plus an optional UI. The design point is that the LLM's output is untrusted until deterministic arithmetic verifies it.

```
ingestion -> extractor -> validator -> router -> outputs
                                                   ^
                              eval harness imports the pipeline
                              HTTP API (module 8) imports the pipeline
                              React frontend talks ONLY to the API
```

1. **Ingestion** â€” PDF pages rendered to images at ~150â€“200 DPI (pypdfium2 or pdf2image); `.pdf/.png/.jpg/.jpeg/.webp`. All pages of one file = one invoice. Corrupt input must yield a `PipelineResult` with decision `REVIEW`, never an exception escaping the pipeline.
2. **Extractor** â€” vision-native LLM call, **no OCR step**. Schema-constrained via the provider's structured-output/tool-calling mechanism, not free-text JSON parsing. Returns per-field confidence in the same call. Behind a thin provider interface so a second provider needs no pipeline changes. Retry with backoff (max 3), then `REVIEW` with reason "extraction failed".
3. **Validator** â€” checks V1â€“V7 (line-sum, line-math, total, tax plausibility, date sanity, format, duplicate). See spec Â§FR-3 for severities and exact semantics.
4. **Router** â€” ordered decision logic (spec FR-4.1): ERROR violation â†’ confidence < Ï„ â†’ total > M â†’ WARNING-only policy â†’ else `AUTO_ACCEPT`.
5. **Eval harness** â€” normalizes before comparing (datesâ†’ISO, amountsâ†’Decimal Â±0.01, strings case/whitespace-insensitive, vendor names fuzzy â‰¥0.9) and reports field accuracy, document accuracy, auto-accept precision, review rate, catch rate, and a failure taxonomy.

### Dependency rules

- Modules 1â€“4 are independently testable; the pipeline must not import the eval code (module 5 imports the pipeline, never the reverse).
- The **validator contains zero LLM calls and zero I/O** â€” pure function, same input â†’ same output, unit-testable from plain fixtures. This is the core of the project; treat any I/O or model call added here as a defect.
- Nothing in modules 1â€“5 may depend on the optional Streamlit UI.
- **The HTTP API (`invoiceaudit/api/`) is a caller of the pipeline, exactly like the CLI.** Nothing in modules 1â€“5 imports it (tested in `test_api.py`). It adds transport and a job store, never business logic; the store owns the V7 `seen` set the same way the batch loop does. Money leaves the API as `model_dump(mode="json")` â€” Decimal-as-string on the wire, and the frontend renders those strings verbatim (never parses money into a JS number).
- The eval runner binds per-arm configs INTO the extractor via `with_config()` â€” tool availability is decided inside the extractor from the config it holds, so swapping only the config passed to `run_agent` silently breaks the ablation arm (live bug, fixed; regression tests exist).

## Non-negotiable implementation rules

- **`decimal.Decimal` for every monetary value.** A float anywhere in a financial path is a review failure â€” including intermediate arithmetic in the validator, eval comparisons, TOML config values, and JSON output (serialize `Decimal` as a string, never a number).
- **Two model layers, not one** (plan D-3). `models.py` holds the spec's domain `InvoiceRecord` with `Decimal`. `extract/schema.py` holds the LLM-facing schema where **money fields are `str`** and confidence is a fixed-key object â€” because a `Decimal` in a JSON Schema becomes a float on the way in, and structured outputs can't express an open `dict[str, float]`. `to_domain()` is the single conversion boundary. Do not collapse these into one model.
- **Violation messages must be specific and quantified**, naming the actual numbers and a likely cause, e.g. `"Line items sum to 1,140.00 but subtotal reads 1,410.00 (difference 270.00) â€” possible digit transposition."` A message that merely says a check failed is not acceptable.
- **Absent data is not a violation.** Invoices legitimately omit per-line quantity or unit price; those checks skip gracefully and record the skip.
- **Every `REVIEW` decision carries at least one human-readable reason** naming the offending field or policy.
- Tolerance for arithmetic checks is Â±0.02 currency units (V1â€“V3); eval comparison tolerance is Â±0.01. These are **not** interchangeable â€” Â±0.02 absorbs the invoice's own rounding, Â±0.01 measures extraction fidelity against ground truth.
- **The validator's duplicate-check state (V7) is passed in as an argument**, never held on an instance â€” that's what keeps the module pure per FR-3.3. The batch loop in `pipeline.py` owns the `seen` set.
- **The validator stays pure, deterministic, and LLM-free â€” no exceptions.** It's the oracle for both the repair loop and routing. Making it probabilistic or stateful collapses the whole architectural claim. It's called once per iteration, so it must also stay cheap (no network, no filesystem).
- **The loop is never unbounded** (NFR-9). Three independent hard ceilings â€” max iterations (default 3), per-document token budget, and tool calls (default 5) â€” plus no-progress detection. Crossing any terminates cleanly with a recorded `repair_outcome`.
- **Every iteration is traced** (NFR-10). `RepairAttempt` records input violations, output record, changed fields, tool calls, and tokens; `PipelineResult.attempts` is the audit trail. A repair you can't reconstruct can't be debugged or defended.
- **Loop control logic is unit-tested with a stubbed extractor and no network** (FR-4.8) â€” all four exit paths: clean validation, max iterations, token budget, no progress.
- **WARNING-only violations never trigger repair** (FR-4.1). They're a routing concern; only ERROR violations are arithmetic contradictions worth re-asking about.
- **Single-pass is the same code path with iterations set to 0** (FR-4.7), not a second implementation.
- Eval runs are reproducible: fixed dataset, recorded model version, temperature 0.
- The extraction prompt must carry explicit disambiguation for the known failure modes (issue date vs due/delivery/payment date; total includes tax; `tax_amount` is tax alone; capture every visible line item, never summarize).

## Data models

`LineItem`, `InvoiceRecord`, `Violation`, `PipelineResult` are specified field-for-field in spec Â§4. Implement them as written rather than reshaping them â€” the eval harness and outputs assume that shape. Outputs: `output/accepted/` (clean `InvoiceRecord` JSON), `output/review/` (full `PipelineResult` + source image reference), `output/run_summary.json` (counts, rates, per-file decisions, token/cost and latency stats). Dataset lives at `dataset/{documents,labels}/` with matching filenames.

## Testing expectations

Validator: every check plus edge cases (rounding boundaries, zero tax, single line item, credit lines), target 100% branch coverage. Router logic and eval normalization/comparison also unit-tested. The extractor may be covered by integration tests only.

## Scope discipline

This is a time-boxed portfolio project (three evenings, M1â€“M3 in spec Â§9), not a product. Spec Â§7 lists explicit non-goals â€” do not build them: ERP/QuickBooks/Xero integration, OCR fallback or hybrid modes, fine-tuning, conformal/calibrated confidence, auth or multi-user or deployment or CI/CD, exhaustive currency/locale handling, multi-invoice-per-file splitting, UI beyond the minimal Streamlit page, or a multi-provider comparison (stretch only after all core requirements land). Unfinished work past the Definition of Done is cut, not extended.

**Docker is the one non-goal that was overridden** (plan D-1), because there's no local Python and WeasyPrint needs native Pango/Cairo. That override does not reopen the rest of that item â€” still no auth, no deployment, no CI/CD.

The headline guarantee is **auto-accept precision â‰ˆ 1.0** â€” of the invoices the system accepts without review, essentially all are fully correct. When trading off, protect that number over review rate or throughput.
