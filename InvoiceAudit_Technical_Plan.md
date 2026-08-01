# InvoiceAudit — Technical Plan

**Version:** 2.0
**Derived from:** `InvoiceAudit_Specification.md` **v2.1 (approved for implementation)**
**Status:** awaiting review — **no code is to be written until this document is reviewed** (reviewer build directive)

This document turns spec v2.1 into build decisions: file layout, module signatures, the loop's exact order of operations, test matrices, and implementation order. Where implementation reality forces a departure from the spec, it is recorded in §3 rather than applied silently.

The spec answers *what and why*. This answers *how*, and is deliberately specific enough that the acceptance criteria in spec §9 can be checked mechanically.

---

## 1. Confirmed Stack

| Layer | Choice | Why |
|---|---|---|
| Runtime | Python 3.12 via `uv python install 3.12` | NFR-1. No system Python on the target machine — `python` is the Microsoft Store stub — so `uv` provisions the interpreter on host and in the image alike. |
| Package manager | `uv` (0.11.23 present) | One lockfile; same tool on Windows host and in container. |
| Models | Pydantic v2 | NFR-1. Three model layers — §5. |
| Vision LLM | OpenAI `gpt-5.6-terra` | Vision-native, 1.05M context, schema-constrained output, $2/$12 per MTok. `gpt-5.6-sol` ($5/$30) configurable for a quality comparison; `gpt-5.6-luna` ($0.20/$1.20) for cheap smoke runs. |
| SDK surface | `client.responses.parse(..., text_format=Model)` → `.output_parsed` | Responses API. Satisfies FR-2.2 ("not free-text JSON parsing") with Pydantic validation at the boundary. |
| Image input | `{"type": "input_image", "image_url": "data:image/png;base64,…", "detail": "high"}` | `detail` accepts `low`/`high`/`original`/`auto`. `high` is required — line-item text is small and this is the field the validator most depends on. |
| PDF → images | `pypdfium2` | Pure wheel, no native deps, arbitrary DPI. Chosen over `pdf2image` (shells out to Poppler). |
| Invoice generation | WeasyPrint + Jinja2 | FR-8.1's 3+ visually distinct templates are cheap in HTML/CSS. Needs Pango/Cairo — hence the container. |
| Degradation | Pillow + numpy | FR-8.2: rasterize, rotate ±2°, JPEG compress, noise. |
| Fuzzy vendor match | `rapidfuzz` | FR-9.3, ratio ≥ 0.9. Pure wheels. |
| CLI | `typer` | The NFR-4 commands with typed args and generated help. |
| Tests | `pytest` + `pytest-cov` | NFR-3. |
| Review UI | `streamlit` | FR-10, M4-optional, isolated. |
| Container | `python:3.12-slim` + Compose + devcontainer | NFR-11. §4. |

Version *floors* go in `pyproject.toml`; `uv lock` produces the exact pins satisfying NFR-7. No hand-written pins in this document — a stale invented pin is worse than the lockfile.

All API shapes above were verified against current OpenAI documentation, not recalled.

---

## 2. Two Nested Loops — read this before anything else

The single most likely source of confusion in this build: **there are two loops, at different levels, with different bounds.**

```
OUTER — repair loop (FR-4.3, agent.py)
│  bounded by: max_iterations (3), token budget, no-progress
│
│  ┌─ INNER — tool loop (FR-5.4, openai_extractor.py)
│  │   bounded by: max_tool_calls (5)
│  │   the model may call crop_region; we execute it, return the
│  │   image, and the model continues until it emits structured output
│  └─
│
└─ each completed inner loop = one RepairAttempt
```

One `extract()` call from the loop's perspective may internally involve several round trips to the API, because the model can request crops before committing to an answer. `RepairAttempt.tool_calls` records those; `RepairAttempt.input_tokens`/`output_tokens` are the **sum across the inner loop**, since that's what the outer token budget must charge against.

Conflating these — e.g. treating a crop request as a repair iteration — would break both bounds and corrupt the trace. `agent.py` never sees a tool call; `openai_extractor.py` never sees a violation-driven retry.

---

## 3. Deviations from Spec v2.1

Five. Each is an implementation necessity, not a preference.

**D-1 — Three model layers, not one.** Spec §4's `InvoiceRecord` is the domain model and stays exactly as written. It cannot also be the LLM output schema, for two reasons that both silently break spec guarantees:

- `Decimal` renders into JSON Schema as a number (or an ambiguous number-or-string union). A JSON number arrives via a float, so `subtotal` could be `1410.0000000000002` before validation ever runs. That violates NFR-2 at the first hop and corrupts the ±0.02 arithmetic the project rests on.
- `field_confidence: dict[str, float]` is an open mapping. Structured outputs require `additionalProperties: false` on every object, so a free-form dict is not expressible.

So: `extract/schema.py` holds the **LLM-facing** schema (money as `str`, confidence as a fixed-key object); `models.py` holds the **domain** models per spec §4; a single `to_domain()` function is the conversion boundary. Money never touches a float. A parse failure there is an extraction failure → REVIEW per FR-2.6.

**D-2 — Config split across two files.** NFR-5 asks for one committed config file plus a gitignored `.env`, which is what this is — recording it because v1.0 of this plan called it a deviation from a since-corrected NFR-5. `config.toml` holds every tunable and is committed; `.env` holds `OPENAI_API_KEY` only. All monetary and tolerance values are **strings in TOML**, parsed to `Decimal` — a bare `0.02` is IEEE-754 and would inject a float via the config file.

**D-3 — Eval package is `evaluation/`, artifact stays `eval/report.md`.** FR-9.5 fixes the report path. Naming the code package `eval/` would collide and shadow the builtin.

**D-4 — `no_progress` compares *disputed* fields, not all fields.** FR-4.3 says "whose disputed fields are unchanged." Implemented as: halt when `fields_changed ∩ disputed_fields == ∅`, where `disputed_fields` is the union of `fields_involved` across the **previous** attempt's ERROR violations. The looser reading (halt only when *nothing* changed) would waste an iteration whenever the model edits an unrelated field while leaving the actual contradiction untouched.

**D-5 — Sticky violations accumulator in the loop.** FR-4.9 requires the `suspect_fiat` flag to persist to the final record even if later iterations change other fields. Since each iteration's violations come from a fresh `validate()` call, the loop must carry a separate `sticky: list[Violation]` accumulator and merge it into the final violation set. Without this the flag is silently lost on any iteration after the one that triggered it — an easy and dangerous bug.

---

## 4. Container Design

**`Dockerfile`** — `python:3.12-slim`, then:

1. `apt-get install --no-install-recommends` the WeasyPrint native set: `libpango-1.0-0`, `libpangoft2-1.0-0`, `libharfbuzz0b`, `libfribidi0`, `libcairo2`, `libgdk-pixbuf-2.0-0`, `shared-mime-info`, plus `fonts-dejavu` and `fonts-liberation`. **The fonts are load-bearing** — a missing font silently changes every template's metrics and makes the dataset irreproducible, which breaks FR-9.6.
2. `COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv` — no pip bootstrap.
3. `COPY pyproject.toml uv.lock` → `uv sync --frozen --no-dev` as its own layer so dependency installs cache independently of source edits.
4. `COPY src/`, install the package.

`pypdfium2`, `Pillow`, `numpy`, `rapidfuzz` all ship manylinux wheels — nothing needed from apt.

**`docker-compose.yml`** — one `app` service. Source bind-mounted at `/workspace` (live edits, no rebuild); `dataset/`, `output/`, and `eval/` bind-mounted so artifacts land on the host. `.env` supplies the key. **Venv at `/opt/venv`, outside the mount**, so a host-side `.venv` can't shadow the container's.

**`.devcontainer/devcontainer.json`** — targets the Compose service, sets the interpreter path, preinstalls Python + Ruff extensions.

Commands (NFR-4):

```bash
docker compose run --rm app python -m invoiceaudit run <path>
docker compose run --rm app python -m invoiceaudit run <path> --no-repair
docker compose run --rm app python -m invoiceaudit generate-dataset
docker compose run --rm app python -m invoiceaudit eval
docker compose run --rm app pytest
```

---

## 5. Repository Layout

```
InvoiceAudit/
├─ pyproject.toml            # deps + ruff/pytest/coverage config
├─ uv.lock
├─ config.toml               # all tunables (committed)
├─ .env.example              # OPENAI_API_KEY= (real .env gitignored)
├─ Dockerfile
├─ docker-compose.yml
├─ .devcontainer/devcontainer.json
├─ LICENSE                   # MIT (NFR-7)
├─ README.md                 # NFR-6, written at M4
├─ src/invoiceaudit/
│  ├─ __main__.py            # typer CLI
│  ├─ config.py              # pydantic-settings: config.toml + .env
│  ├─ models.py              # DOMAIN (spec §4) + ToolCall/RepairAttempt/PipelineResult
│  ├─ ingestion.py           # module 1
│  ├─ extract/
│  │  ├─ base.py             # VisionExtractor protocol (FR-2.5 seam)
│  │  ├─ schema.py           # LLM-FACING schema + to_domain()
│  │  ├─ prompt.py           # initial (FR-2.3) + repair (FR-4.5) prompts
│  │  ├─ tools.py            # crop_region definition + executor (FR-5)
│  │  └─ openai_extractor.py # module 2 + INNER tool loop
│  ├─ validation.py          # module 3 — PURE, single-record, V1–V7
│  ├─ fiat.py                # FR-4.9 — PURE, two-record  ← deliberately separate
│  ├─ diffing.py             # field-path diff between two InvoiceRecords
│  ├─ agent.py               # OUTER repair loop, three bounds, trace assembly
│  ├─ router.py              # module 6
│  ├─ persistence.py         # outputs + run_summary
│  ├─ pipeline.py            # per-file + batch orchestration
│  ├─ dataset/
│  │  ├─ generate.py         # FR-8.1
│  │  ├─ degrade.py          # FR-8.2
│  │  └─ templates/*.html.j2 # ≥3 visually distinct
│  └─ evaluation/
│     ├─ runner.py           # FR-9.2 A/B orchestration
│     ├─ compare.py          # FR-9.3 normalization
│     ├─ metrics.py          # FR-9.4
│     ├─ taxonomy.py         # failure categories
│     └─ report.py           # writes eval/report.md
├─ review_ui/app.py          # module 10 — top-level so nothing can import it
├─ tests/
├─ dataset/{documents,labels}/
├─ output/{accepted,review}/
└─ eval/report.md            # generated
```

**Why `fiat.py` is not in `validation.py`.** FR-4.9's detector takes *two* records; every FR-3 check takes one. Spec §3.1 requires the validator stay single-record and pure. Physical separation makes that structural rather than a convention someone erodes later. `fiat.py` has the same purity constraints but a different signature, and it is **not** invoked by `validate()`.

Spec §3.1's dependency rules are enforced structurally: `evaluation/` imports `pipeline`, never the reverse; `review_ui/` sits outside the package so modules 1–9 cannot reach it. `tests/test_architecture.py` asserts both directions so a refactor can't quietly break them.

---

## 6. Data Models

### 6.1 Domain (`models.py`) — spec §4 verbatim

`LineItem`, `InvoiceRecord`, `Violation`, `ToolCall`, `RepairAttempt`, `PipelineResult` exactly as specified, including `suspect_fiat: bool` on `RepairAttempt`.

Two notes:
- `quantity` and `unit_price` are `Decimal | None`. FR-3.1 requires distinguishing *absent* from *zero* — otherwise V2 flags every quantity-less line as `0 × price ≠ amount`.
- `currency` validated against a bundled ISO 4217 set (V6).

### 6.2 LLM-facing (`extract/schema.py`)

```python
class ExtractedLineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str
    quantity: str | None          # digits as written: "2", "1.5"
    unit_price: str | None
    amount: str

class ExtractedConfidence(BaseModel):   # fixed keys — an open dict is not expressible
    model_config = ConfigDict(extra="forbid")
    vendor_name: float
    invoice_number: float
    invoice_date: float
    due_date: float
    currency: float
    line_items: float
    subtotal: float
    tax_amount: float
    total: float

class ExtractedInvoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vendor_name: str
    invoice_number: str
    invoice_date: str             # ISO 8601, instructed in prompt
    due_date: str | None
    currency: str
    line_items: list[ExtractedLineItem]
    subtotal: str
    tax_amount: str
    total: str
    field_confidence: ExtractedConfidence
```

`to_domain(extracted) -> InvoiceRecord` raises `ExtractionParseError` on unparseable amounts or dates. Money parsing handles US (`1,234.56`) and EU (`1.234,56`) per spec non-goal #11, decided by a last-separator heuristic and unit-tested independently.

### 6.3 Field paths (`diffing.py`)

FR-4.9 condition (a) needs to know whether any non-aggregate field changed, so the diff must produce stable field paths:

```python
AGGREGATE_FIELDS = frozenset({"subtotal", "tax_amount", "total"})

def changed_fields(before: InvoiceRecord, after: InvoiceRecord,
                   tolerance: Decimal) -> list[str]:
    """Stable dotted/indexed paths, e.g.
       "subtotal", "invoice_date", "line_items[3].amount", "line_items.count"
    """
```

Rules: scalars compared directly (money within `tolerance`, so a 0.001 rounding wobble isn't a "change"); a differing line count emits `line_items.count`; otherwise per-index per-field comparison. `field_confidence` is **excluded** — confidence shifting is not a value change and must not defeat condition (a).

Condition (a) then reduces to `set(changed) <= AGGREGATE_FIELDS`.

---

## 7. Module Designs

### 7.1 Ingestion (`ingestion.py`)

```python
def load_pages(path: Path, cfg: IngestionConfig) -> list[PageImage]
```

`PageImage` wraps PNG bytes plus width/height — the crop tool needs dimensions to convert fractional coordinates to pixels. `.pdf` → pypdfium2 at configured DPI (default 175, FR-1.3 range 150–200). Raster inputs → Pillow, EXIF rotation applied, RGB, downscaled if a phone photo exceeds `max_image_edge`.

Pages are held in memory for the whole loop (FR-1.6) — repair iterations and crops must not re-render. `IngestionError` on corrupt input; `pipeline.py` converts it to `PipelineResult(record=None, decision="REVIEW", repair_outcome="extraction_failed")` (FR-1.5).

### 7.2 Extractor (`extract/`)

```python
class VisionExtractor(Protocol):
    def extract(
        self,
        pages: list[PageImage],
        violations: list[Violation] | None = None,   # None ⇒ initial pass
        previous: InvoiceRecord | None = None,       # for the repair prompt
        tools_enabled: bool = True,                  # FR-5.3 ablation
    ) -> ExtractionResult: ...
```

```python
@dataclass
class ExtractionResult:
    record: InvoiceRecord
    tool_calls: list[ToolCall]
    input_tokens: int      # summed across the inner tool loop
    output_tokens: int
    latency_ms: int
    model_used: str
```

`OpenAIExtractor` implements the **inner tool loop**: issue `responses.parse` with the page images, the prompt, and (if enabled) the `crop_region` tool. If the response requests a tool call, execute it, append the resulting image, and re-issue — up to `max_tool_calls` (default 5, FR-5.4). Terminate when the model emits structured output. Retries use the SDK's `max_retries=3` (FR-2.6).

**Prompts (`prompt.py`)** — two of them:

*Initial* carries all four FR-2.3 disambiguation rules (issue date not due/delivery/payment; total includes tax; `tax_amount` is tax alone; capture every line, never summarize), plus: digits only for amounts, ISO 8601 dates, honest per-field confidence.

*Repair* (FR-4.5) carries the verbatim violation messages and — critically — **the anti-fiat instruction**: correct the value that was *misread*, never adjust a field solely so the totals reconcile, and state which field you believe was misread and why. Spec §10 flags this as the highest-variance design decision in the project; the exact wording is an M3 deliverable to be iterated against the hard cases and recorded in the report.

**`crop_region` (`tools.py`)** — `crop_region(page: int, x: float, y: float, width: float, height: float)`, coordinates as fractions 0.0–1.0 so the model needs no pixel knowledge. Returns the region re-rendered at higher effective resolution. Out-of-range or malformed coordinates return a **tool error the model can recover from**, never an exception (FR-5.4).

### 7.3 Validator (`validation.py`) — the oracle

```python
def validate(record: InvoiceRecord,
             seen: frozenset[tuple[str, str]],
             cfg: ValidationConfig) -> ValidationOutcome
```

`ValidationOutcome` carries `violations: list[Violation]` and `skips: dict[str, int]` (FR-3.1 requires skips be recorded, not silently dropped — a run where half the checks no-oped is otherwise indistinguishable from a clean one).

Pure by construction: V7's duplicate state arrives as an argument, so the same input always yields the same output with no I/O and no LLM (FR-3.3). The batch loop in `pipeline.py` owns and accumulates `seen`.

| ID | Sev | Check | Skip |
|---|---|---|---|
| V1 | ERROR | Σ line amounts == subtotal ±0.02 | never |
| V2 | ERROR | qty × unit_price == amount ±0.02, per line | line skipped if either is `None` |
| V3 | ERROR | subtotal + tax == total ±0.02 | never |
| V4 | WARNING | 0 ≤ tax ≤ 0.30 × subtotal | skipped if subtotal == 0 (also the div-by-zero guard) |
| V5 | ERROR | invoice_date ≤ due_date; date in [2000-01-01, today+30d] | due-date half skipped if `None` |
| V6 | ERROR | valid ISO 4217; amounts ≥ 0 except credit lines | credit keywords allow negatives |
| V7 | WARNING | (normalized vendor, invoice_number) not in `seen` | never |

Messages are quantified per FR-3.2, following the spec's own V1 example — both figures, the difference, and a likely cause (transposition when the delta's digits are a permutation of the correct value's). **These strings are the agent's feedback signal**, so vagueness here directly degrades repair quality; that makes message quality a functional concern, not cosmetics.

Tolerance is `Decimal("0.02")`, comparison `abs(a - b) <= tol`.

### 7.4 Fiat detector (`fiat.py`) — FR-4.9

```python
def detect_fiat_repair(
    before: InvoiceRecord,
    after: InvoiceRecord,
    cfg: ValidationConfig,
) -> Violation | None
```

Pure function of its three arguments. Not called by `validate()`.

```
changed = changed_fields(before, after, cfg.amount_tolerance)

# (a) only aggregates moved
if not changed or not set(changed) <= AGGREGATE_FIELDS:
    return None

# (b) every derivable implication matched, and at least one was derivable
derivations = []
if "subtotal" in changed and no line-item path in changed:
    derivations.append(("subtotal", sum(after.line_items[].amount)))
if "total" in changed and "subtotal" not in changed and "tax_amount" not in changed:
    derivations.append(("total", after.subtotal + after.tax_amount))
if "tax_amount" in changed and "total" not in changed and "subtotal" not in changed:
    derivations.append(("tax_amount", after.total - after.subtotal))

if not derivations:
    return None
if not all(abs(getattr(after, f) - implied) <= tol for f, implied in derivations):
    return None

return Violation(check_id="R1_SUSPECT_FIAT", severity="WARNING", ...)
```

Note the derivability guards mirror spec FR-4.9 exactly: an implication is only usable when the fields it depends on did **not** change. In the Path C case (`subtotal` and `total` both changed), only `subtotal` is derivable — and it matching is sufficient, because at least one derivation was possible and every derivable one matched.

`R`-prefix on the `check_id`, not `V` — this is a repair-time check over two records, and the V-series must remain single-record.

The message is quantified like any other violation: which field moved, from what to what, and which implied value it landed on.

### 7.5 Agent loop (`agent.py`) — the outer loop

```python
def run_agent(
    pages: list[PageImage],
    extractor: VisionExtractor,
    seen: frozenset[tuple[str, str]],
    cfg: Config,
) -> AgentOutcome
```

`AgentOutcome` carries `attempts`, `final_violations`, `repair_outcome`, `iterations_used`, and token/latency totals.

**Exact order of operations** — this ordering is load-bearing:

```
1. attempt 0: extract(pages) → validate → build RepairAttempt(iteration=0)
   on ExtractionParseError/ExtractionError → outcome "extraction_failed", return

2. sticky: list[Violation] = []          # D-5

3. for i in 1..cfg.max_iterations:
     a. errors = ERROR violations of attempts[-1]
        if not errors:                    → outcome "not_needed" (i==1) / "repaired"; break
     b. if tokens_spent >= cfg.token_budget:  → outcome "unrepaired"; break
        (checked BEFORE issuing the call, never after — otherwise the ceiling
         is advisory rather than enforced)
     c. disputed = union(v.fields_involved for v in errors)
     d. prev = attempts[-1].record
        result = extract(pages, violations=errors, previous=prev)
        on error → outcome "unrepaired"; break   (FR-2.6: route on best so far)
     e. violations = validate(result.record, seen, cfg).violations
     f. if fiat := detect_fiat_repair(prev, result.record, cfg):
             sticky.append(fiat)
     g. attempt = RepairAttempt(i, result.record, violations + sticky,
                                fields_changed=changed_fields(prev, result.record),
                                suspect_fiat=fiat is not None, ...)
        attempts.append(attempt)
     h. if not (set(attempt.fields_changed) & disputed):   → outcome "no_progress"; break   (D-4)
   else:                                                    → outcome "unrepaired"

4. final_violations = validate(attempts[-1].record).violations + sticky
```

`max_iterations = 0` skips step 3 entirely, producing exact single-pass behaviour through the same code path (FR-4.7). There is no separate baseline implementation.

Three termination axes, all enforced (NFR-9): the `for` bound, the pre-call budget check at (b), and the no-progress check at (h).

### 7.6 Router (`router.py`)

```python
def route(record: InvoiceRecord | None,
          violations: list[Violation],
          attempts: list[RepairAttempt],
          cfg: RouterConfig) -> tuple[Decision, list[str]]
```

FR-6.1 order exactly: `record is None` → ERROR present → confidence below τ → total > M → WARNING policy → AUTO_ACCEPT. Short-circuits on first match but **accumulates all applicable reasons** — a REVIEW listing one of three problems makes the reviewer's job harder for nothing.

**FR-6.5 confidence governance.** The effective confidence for field `F` is the *minimum* confidence reported across all attempts whose record held `F` at its final value. This prevents a repair iteration from raising its own confidence on an unchanged field and laundering it past τ. Implemented as a small helper over `attempts`, unit-tested directly.

**FR-6.4 reasons.** When repaired, the reasons say so with the iteration count. When `suspect_fiat` fired, the reason says so **and names the suspected field** — a reviewer on a fiat flag is checking whether the agent invented a number, which is a different task from checking a transcription.

### 7.7 Persistence (`persistence.py`)

- `output/accepted/<stem>.json` — clean `InvoiceRecord`, ERP-ready (FR-7.1). **`Decimal` serializes as a JSON string, never a number** — a float in the ERP-ready output undoes the trust argument at the last step.
- `output/review/<stem>.json` — full `PipelineResult` incl. the complete `attempts` trace, plus `<stem>.source.png` (FR-7.2).
- Traces written for **every** document the loop touched, including successful repairs (FR-7.4) — a repair that worked is as informative as one that didn't.
- `output/run_summary.json` (FR-7.3) — counts, accept/review rates, per-file decisions, per-check skip counts, repair-outcome distribution, iteration histogram, tool-call counts, `suspect_fiat` count, tokens, cost, latency p50/p95.

### 7.8 Eval harness (`evaluation/`)

`runner.py` implements FR-9.2: for each document, run the pipeline **two or three times**:

| Run | Config | Purpose |
|---|---|---|
| `baseline` | `max_iterations=0` | Single-pass A/B arm |
| `agentic` | default budget, tools on | The headline arm |
| `agentic_notools` | default budget, `tools_enabled=False` | FR-5.3 crop-tool ablation (optional) |

Two correctness requirements here:

- **Ingestion is cached per document**, not re-rendered per arm. Rendering three times is wasted work and risks arm-to-arm divergence if anything in rendering is nondeterministic.
- **Each arm gets its own `seen` set.** V7 is batch-stateful; sharing state across arms would make arm 2 report duplicates of arm 1's documents.

`compare.py` (FR-9.3) normalizes before judging: dates → ISO, amounts → `Decimal` within **0.01**, strings → casefold + whitespace-collapse, vendors → `rapidfuzz` ≥ 0.9. Note the two distinct tolerances: **±0.02 for internal arithmetic** (absorbing the invoice's own rounding) and **±0.01 for comparison against ground truth** (extraction fidelity). Not interchangeable.

`metrics.py` (FR-9.4). Per arm: field accuracy, document accuracy, auto-accept precision, **auto-accept rate** (CH-2), review rate, catch rate. Agentic only: repair yield, true-repair rate, false-repair rate, suspect-fiat rate, **fiat leakage**, iteration distribution, tool-call rate, no-progress rate, cost/latency delta.

Two definitions to pin down in code, not prose:

- **Auto-accept precision is `None`, not `1.0`, when zero documents were accepted.** The report renders `n/a (0 auto-accepted)`. A silent 100% here would be the single most misleading number the project could publish.
- **Fiat leakage** = |false repairs NOT flagged by FR-4.9| / |false repairs|. This is the detector's recall on the cases that matter. Suspect-fiat rate is its precision; both are needed, and leakage is the one that says whether the guard works.

`taxonomy.py` classifies each wrong field by comparing against *other* ground-truth fields — an `invoice_date` equal to the label's `due_date` is date confusion, not a generic error. That's what makes the report diagnostic rather than a scoreboard.

`report.py` writes `eval/report.md`: the **headline A/B table** (document accuracy, auto-accept precision, auto-accept rate, review rate, cost, latency, with deltas), per-category breakdown, and worked examples — 3 failures, 3 repairs, ≥1 false repair if any occurred, ≥1 `suspect_fiat` if any fired with whether it was a true catch or false positive (FR-9.5).

### 7.9 Dataset (`dataset/`)

`generate.py`: Jinja2 → HTML → WeasyPrint → PDF, writing the ground-truth JSON alongside. **Ground truth is computed first in `Decimal`, then rendered from** — no OCR-of-our-own-output, no label drift (FR-8.1).

Three templates, differing in the ways that actually break extractors: clean modern with right-aligned totals; dense traditional with ruled borders and footer totals; minimal sans-serif with **tax above subtotal**.

**FR-8.4 is a first-class requirement, not a nice-to-have:** the set must include *legible but hard* documents — small-print line-item tables, dense totals blocks. Without them the crop tool cannot be exercised and FR-5's contribution is unmeasurable, which makes the ablation arm meaningless.

Composition per FR-8.3, plus purpose-built cases:
- a **transposed-subtotal** document (drives the M2 acceptance test and the Path B honest repair)
- a **misread-line-item** document where the subtotal is correct (the Path C fiat opportunity — the single most important document in the set)
- a services invoice with **no per-line quantities** (V2 skip path)
- zero tax, credit line, multi-page, non-USD

`degrade.py` (FR-8.2): rasterize, rotate ±2°, JPEG ~65, mild Gaussian noise.

---

## 8. Configuration

```toml
[model]
provider = "openai"
name = "gpt-5.6-terra"
image_detail = "high"
max_retries = 3

[ingestion]
dpi = 175
max_image_edge = 2400

[validation]
amount_tolerance = "0.02"           # string → Decimal
tax_rate_max = "0.30"
date_min = "2000-01-01"
date_future_days = 30

[agent]
max_iterations = 3                  # 0 ⇒ single-pass (FR-4.7)
token_budget_per_document = 60000   # NFR-9 hard ceiling
tools_enabled = true
max_tool_calls = 5                  # FR-5.4

[router]
confidence_threshold = "0.80"       # τ
materiality_threshold = "10000.00"  # M
warnings_route_to_review = true

[eval]
comparison_tolerance = "0.01"
vendor_fuzzy_threshold = 0.9
run_tool_ablation = true
```

Every monetary/tolerance value is a **string**, parsed to `Decimal` by `config.py`. TOML floats are IEEE-754; `amount_tolerance = 0.02` would be an NFR-2 violation delivered through the config file.

---

## 9. Testing Strategy

| Target | Approach | Bar |
|---|---|---|
| Validator | Pure unit tests, hand-built fixtures | **100% branch** (NFR-3) |
| **Fiat detector** | Pure unit tests, record pairs | **100% branch** (NFR-3 — it's the primary §1.5 guard) |
| Loop control | Stubbed extractor, **zero network** | Every termination path (FR-4.8) |
| `diffing.changed_fields` | Unit | full branch |
| Router incl. FR-6.5 | Unit, one per FR-6.1 branch + precedence | full branch |
| `to_domain` money/date parsing | Unit — the NFR-2 boundary | full branch |
| Eval compare/normalize | Unit incl. US/EU forms, fuzzy edges | full branch |
| Metrics | Unit, incl. the zero-accepted `None` case and leakage arithmetic | full branch |
| Ingestion | Fixture PDF + image; corrupt file asserts REVIEW not raise | happy + corrupt |
| Extractor | Integration behind a marker — default suite needs no API key | smoke |
| Architecture | Import-direction assertions | 1 test |

### 9.1 Fiat detector matrix (FR-4.9)

| Case | changed | Expect |
|---|---|---|
| subtotal only, == Σ unchanged lines | `{subtotal}` | **FLAG** |
| subtotal only, ≠ implied | `{subtotal}` | no flag |
| subtotal + total, subtotal == Σ lines | `{subtotal, total}` | **FLAG** (Path C) |
| line item + subtotal together | `{line_items[3].amount, subtotal}` | no flag — (a) fails (Path D blind spot) |
| tax_amount only, == total − subtotal | `{tax_amount}` | **FLAG** |
| all three aggregates, none derivable | `{subtotal, tax_amount, total}` | no flag — no derivation possible |
| nothing changed | `{}` | no flag |
| vendor_name only | `{vendor_name}` | no flag |
| confidence changed, values identical | `{}` | no flag — confidence excluded from diff |
| implied differs by exactly 0.02 | `{subtotal}` | **FLAG** (boundary inclusive) |
| implied differs by 0.03 | `{subtotal}` | no flag |
| **legitimate subtotal correction** | `{subtotal}` | **FLAG — accepted false positive**, asserted explicitly so the behaviour is intentional and documented |

### 9.2 Loop control matrix (FR-4.8)

| Case | Expect |
|---|---|
| `max_iterations=0` | 1 attempt, repair branch never entered, `not_needed` or `unrepaired` |
| Clean first pass | 1 attempt, `not_needed` |
| Clean after 1 repair | 2 attempts, `repaired` |
| Never clean, hits max | `max_iterations+1` attempts, `unrepaired` |
| Budget exhausted before iteration 2 | `unrepaired`, **iteration 2 never issued** |
| Disputed fields unchanged | `no_progress` (D-4) |
| Unrelated field changed, disputed untouched | `no_progress` — not a free iteration |
| Extractor raises on iteration 0 | `extraction_failed`, record `None` |
| Extractor raises on iteration 1 | `unrepaired`, routes on attempt 0's record |
| Fiat fires at iteration 1, iteration 2 changes other fields | flag **present in final violations** (D-5) |
| WARNING-only violations on first pass | no repair issued (FR-4.1) |

### 9.3 Validator edge cases (FR-3.3)

Rounding boundaries (delta exactly at tolerance, just over), zero tax, single line item, credit lines with negative amounts, absent quantity, absent unit price, absent due date, `subtotal == 0` (V4 skip + div-by-zero guard), and a **float guard** — a test asserting no financial field on any model is a `float` instance after a full pipeline run, which makes NFR-2 mechanically checkable rather than a review convention.

---

## 10. Implementation Order

**M1 — Extraction works (single-pass only; do not build the loop early)**
1. `pyproject.toml`, `uv.lock`, Dockerfile, Compose, devcontainer — `pytest` green in-container
2. `models.py` + `extract/schema.py` + `to_domain()` with parsing tests
3. `config.py`, `config.toml`, `.env.example`
4. `ingestion.py` + tests
5. `prompt.py` (initial only), `extract/base.py`, `openai_extractor.py` **without tools**
6. Minimal `pipeline.py` + `__main__.py run`
7. `dataset/generate.py` far enough for 10 invoices; degrade 2
   → **Gate:** `run` emits valid `InvoiceRecord` JSON for a scanned image

**M2 — Trust layer works**
8. `validation.py` V1–V7 + full suite to 100% branch
9. `diffing.py` + tests
10. `router.py` (incl. FR-6.5) + branch tests
11. `persistence.py` + `run_summary.json`
12. Finish `generate.py` (3 templates) + `degrade.py`; assemble the labeled set including the purpose-built cases from §7.9
    → **Gate:** corrupted subtotal → REVIEW with quantified V1 message; clean → AUTO_ACCEPT

**M3 — Agent works**
13. `fiat.py` + the full §9.1 matrix — **before** the loop, so the loop can be tested against a working detector
14. `agent.py` with all three bounds + the full §9.2 matrix against a stubbed extractor
15. `extract/tools.py` `crop_region` + inner tool loop in `openai_extractor.py`
16. Repair prompt (FR-4.5), iterated against the hard cases; record the wording used
17. Trace persistence
    → **Gate:** a V1-failing document repairs to passing, matches ground truth, trace shows the changed field and driving violation; all four exit paths verified

**M4 — Proof exists**
18. `evaluation/` — runner (A/B + ablation), compare, metrics, taxonomy, report
19. Run over ≥30 docs; capture caught-failure, repaired-failure, and `suspect_fiat` examples
20. `README.md` (NFR-6), `LICENSE`, `.gitignore`
21. *Optional:* `review_ui/app.py`
    → **Gate:** report has the A/B table; agentic doesn't lower auto-accept precision below baseline **and** doesn't hold precision by refusing to accept (>10pp rate drop is a reportable finding)

Ordering note on step 13: building the detector before the loop inverts the obvious sequence deliberately. The loop's most subtle test (D-5 flag persistence) needs a real detector, and the detector is pure so it's testable in isolation with no loop at all.

---

## 11. Cost Model

Per call: ~2,500 image tokens per page at `detail="high"`, ~800 prompt, ~600 output. A repair call re-sends the images (~2,500) plus violations and prior record (~500).

Assuming ~30% of documents need repair at ~1.4 iterations each → ~1.42 calls/document.

| Arm | 50 docs |
|---|---|
| baseline (`max_iterations=0`) | ~$0.69 |
| agentic | ~$0.98 |
| agentic, tools off (ablation) | ~$0.98 |
| **Full eval, all three arms** | **~$2.65** |

Inside NFR-8's single-digit USD with room for several iterations. These are estimates from published rates and an assumed image-token count — real figures come from `run_summary.json` after the first full run, and the report cites measured numbers, not these.

---

## 12. Open Questions

**O-1, O-3 and O-5 were resolved by a live spike** (`scripts/spike_o1.py`, run against `gpt-5.6-luna`). Findings recorded here rather than left as assumptions.

- **O-1 — RESOLVED: structured output and tools DO compose.** `responses.parse(..., text_format=ExtractedInvoice, tools=[...])` is accepted; the tools parameter is not rejected. The inner tool loop stays on `responses.parse` as designed in §7.2 — no switch to `responses.create` needed.
- **O-3 — RESOLVED: `temperature` is NOT supported.** `gpt-5.6-luna` returns `400 invalid_request_error: Unsupported parameter: 'temperature' is not supported with this model`. The extractor never sets it, so no code change. **FR-9.6 reproducibility is therefore pinned to the recorded model snapshot ID**, which the spec's "or provider minimum" clause explicitly permits. The eval report must state this.
- **O-5 — RESOLVED: 3,328 input tokens** for one letter page at `detail="high"`, against an estimated ~3,300 (≈2,500 image + ~800 prompt). Output measured at 342 tokens versus 600 estimated. §11's model is sound; if anything the output side is conservative.
- **NEW FINDING — the model ignores the digits-only formatting instruction.** Despite the system prompt explicitly saying *"digits only… write 1140.00, not 1,140.00 and not $1,140.00"*, the live response returned `subtotal='$1,410.00'` and `total='$1,522.80'`. This vindicates D-1's defensive `parse_money`: a naive `Decimal(raw)` would have raised `InvalidOperation` on the very first real call. **Do not "simplify" the money parser on the assumption the prompt is obeyed.** Carry this into the README limitations section — it is a concrete example of why the trust-nothing posture is not paranoia.
- **O-2 — Prompt caching across repair iterations.** Every iteration re-sends the same page images. If the provider caches on a stable prefix, ordering images first and violations last could cut repair cost. Still unmeasured; would revise §11 downward.
- **O-4 — Crop-tool coordinate reliability.** Still unproven. The spike showed zero tool calls on a clean single-pass extraction, which is expected (nothing was in dispute) but means targeting accuracy is untested. The FR-5.3 ablation arm exists precisely so this is answerable; if the model cannot reliably target a totals block, ablate per spec §10 and report it as a measured outcome.
- **O-6 — Real-world sample sourcing** (FR-8.3). Not blocked by any code. Public-domain/CC-licensed only. Spec §10 pre-approves reducing to ~5 with disclosure if the time box binds.

---

## 13. Build Directives Honoured

The reviewer's four directives, and where each is discharged:

1. **Milestone order, verify before proceeding** — §10, with an explicit gate per milestone matching spec §9. M1 is single-pass only; the loop is not built until M3.
2. **Validator is highest-priority for coverage** — §9 sets 100% branch for both `validation.py` and `fiat.py`, and §7.3/§7.4 keep both pure with the detector physically separated so FR-3's single-record purity can't erode.
3. **Loop control unit-tested with a stubbed extractor, zero network** — §9.2, twelve cases including fiat-flag persistence and trace assembly.
4. **Respect the non-goals** — no LLM-as-judge anywhere; the loop is a hand-rolled `for` with three bounds (§7.5); no framework dependency in §1. Spec §7 is to be consulted before any addition to this plan.
