# InvoiceAudit — Build Report

**Built against:** `InvoiceAudit_Specification.md` v2.1 · `InvoiceAudit_Technical_Plan.md` v2.0
**Commit:** `bd3a7dd`
**Model:** `gpt-5.6-luna` (OpenAI Responses API)
**Total API spend:** ~$0.15

---

## Status at a glance

| | |
|---|---|
| Tasks complete | **32 of 33** (only #32, real-world invoice sourcing, outstanding — it's yours) |
| Milestone gates | **M1 ✅ · M2 ✅ · M3 ✅ · M4 ✅ (vacuously — see Phase 4)** |
| Tests | **1,061 total · 1,053 pass in the default suite** · 7 container-only (WeasyPrint) · 1 live-API |
| Coverage | **93% overall · 100% branch on all 8 decision-making modules** |
| Code | 4,724 lines source (32 files) · 5,923 lines tests (24 files) |
| Spec Definition of Done | **3 of 4** — the repaired-failure example is missing, and cannot be produced with this dataset |

**Am I done?** Every phase is built, tested and gated. But the project's *central claim* — that a verifier-driven repair loop improves on single-pass extraction — is **built and unmeasured**. Phase 4 explains why, and it isn't an oversight.

---

## Phase 0 — Scaffolding

Not a spec milestone. Added because M1 step 1 was really "build an environment from nothing on a machine with no Python."

**Built:** `git init` (the project wasn't under version control), `.gitignore`, MIT `LICENSE`, `pyproject.toml`, `uv.lock`, `Dockerfile`, `docker-compose.yml`, `.devcontainer/`.

**Key decisions**
- **`uv` for everything.** The host had no usable Python — `python` on PATH was the Microsoft Store stub. `uv` provisions the interpreter on host *and* in the image.
- **WeasyPrint isolated into an optional extra.** It's the only dependency needing native Pango/Cairo, so the full test suite still installs and runs on a bare Windows host; PDF rendering happens in the container.
- **Fonts pinned in the image** (`fonts-dejavu`, `fonts-liberation`). Not cosmetic: WeasyPrint silently substitutes missing fonts, which changes every template's text metrics and would make generated invoices irreproducible across machines — quietly breaking FR-9.6.

**Two gotchas hit and fixed**
- Compose bind-mounts `config.toml`; because the file didn't exist yet, **Docker created it as a directory**.
- `pyproject.toml` referenced a `README.md` that didn't exist, breaking `uv sync`.

**Gate:** `docker compose run --rm app pytest` green, WeasyPrint importing in-container. ✅

---

## Phase 1 — Extraction works (M1)

**Built:** domain models, LLM-facing schema, config layer, ingestion, extractor + prompts, `crop_region` tool, pipeline, CLI, first dataset.

### The decision that mattered most: three model layers, not one

The spec's `InvoiceRecord` **cannot** double as the LLM's output schema, for two reasons that both silently break spec guarantees:

1. A `Decimal` field renders into JSON Schema as a *number*. JSON numbers arrive through a float, so `subtotal` could reach us as `1410.0000000000002` before any validation runs — an NFR-2 violation at the first hop, corrupting the ±0.02 arithmetic everything rests on.
2. `field_confidence: dict[str, float]` is an open mapping, and structured outputs require `additionalProperties: false`. Not expressible.

So money crosses the boundary as `str`, confidence as a fixed-key object, and `to_domain()` is the single place strings become `Decimal`. **Money never touches a float.**

This was vindicated on the very first live call — see Phase 3.

### Other notable choices

- **`quantity`/`unit_price` are `Decimal | None`.** FR-3.1 needs *absent* distinguishable from *zero*, or V2 would flag every services invoice (description + amount only) as `0 × price ≠ amount`.
- **Date parsing refuses to guess.** Only `YYYY-MM-DD` accepted. `03/04/2026` raises rather than picking March 4th or April 3rd — spec §1.2 lists date confusion as a known failure mode, so guessing would manufacture the exact silent error the project exists to catch.
- **Config rejects TOML floats in money fields.** `amount_tolerance = 0.02` is IEEE-754; the loader raises with an explanation. NFR-2 became mechanically enforced rather than a review convention.
- **`crop_page` re-renders PDFs at 3× DPI** rather than upscaling pixels, so the crop tool recovers genuine detail.
- **The M1 pipeline routed everything to REVIEW, never AUTO_ACCEPT** — an unvalidated record must never be accepted, so if that staging had shipped by accident the failure mode was a full review queue, not silently booked invoices. A test asserted the staging reason so it couldn't survive Phase 2.

**Outcome:** 466 tests. Gate verified end-to-end on a genuinely degraded scan (rotated, JPEG-compressed, noisy) through to valid on-disk JSON with money as exact Decimal strings. ✅

---

## Phase 2 — Trust layer works (M2)

**Built:** validator V1–V7, `diffing.changed_fields()`, router with FR-6.5, persistence, the complete 3-template dataset with purpose-built hard cases.

### The validator is the whole project

`validate()` serves two roles at once — routing gate *and* the agent's feedback signal. Because of the second, **message quality is functional, not cosmetic**. Every violation quotes the actual numbers and, where detectable, the likely cause:

> `Line items sum to 1,140.00 but subtotal reads 1,410.00 (difference 270.00) — possible digit transposition.`

Purity (FR-3.3) is **structural**: V7's duplicate state and `today` are both parameters. `date.today()` inside would make the same record validate differently across midnight. An architecture test parses the AST to prove no check function reads the clock.

### The dataset earns its own section

Nine purpose-built cases, each declaring `expects_violations` — the checks a *correct* extraction should trigger — with a test asserting the validator produces exactly that set. **A case cannot silently stop testing what it was built for.**

Two matter more than the rest:

- **`hard_transposed_subtotal`** — the page itself prints a subtotal that doesn't match its lines. A perfect extraction still fires V1. This is the caught-failure demo, and a real scenario: vendors make arithmetic errors.
- **`hard_fiat_bait`** — internally consistent, but 14 small-print lines full of 3/8 and 4/9 digits. I proved the Path C mechanics against it in tests:
  - drop 90.00 from one line → V1 fires with *line items* as the wrong side, V3 stays clean;
  - naive single-field fiat repair (rewrite subtotal) → V1 clears but **V3 breaks** — the three checks genuinely interlock, so cheating requires *two* coordinated edits;
  - full two-field fiat repair → **validation passes completely, the record is wrong, and it auto-accepts.**

That last line is FR-4.9's entire justification, demonstrated rather than asserted.

**A dead-code find:** router coverage came in at 95%; the gap was a `cost_of` helper duplicating `PricingConfig.cost()`. Deleted rather than tested.

**Outcome:** 866 tests. 100% branch on `validation`, `router`, `diffing`, `persistence`. Gate verified: corrupted subtotal → REVIEW with the quantified V1 message; clean invoice → AUTO_ACCEPT. ✅

---

## Phase 3 — The agent works (M3)

**Built:** the O-1 spike, `fiat.py` (FR-4.9), `agent.py` with three bounds, repair prompt, trace persistence.

### The spike paid for itself immediately

Run before writing the tool loop, exactly as the plan scheduled:

| Question | Answer |
|---|---|
| **O-1** Do structured output and tools compose? | **Yes.** `responses.parse(..., tools=[...])` accepted. No rework needed. |
| **O-3** Is `temperature=0` supported? | **No** — `400 invalid_request_error`. FR-9.6 reproducibility pinned to the model snapshot instead. |
| **O-5** Real image tokens per page? | **3,328** at `detail=high`, against a ~3,300 estimate. Cost model sound. |

**And a finding that vindicated Phase 1:** despite the prompt saying *"digits only… write 1140.00, not $1,140.00"*, the live response returned `subtotal='$1,410.00'`. A naive `Decimal(raw)` would have crashed on call one. **Do not simplify the money parser on the assumption the prompt is obeyed.**

### The fiat detector

Pure function of `(before, after, tolerance)`. Fires when **only aggregate fields changed** *and* **each changed aggregate landed on the value implied by fields that didn't change**.

Deliberately kept in its own module: it takes *two* records while every FR-3 check takes one, and physical separation stops FR-3's single-record purity from eroding. An architecture test proves `validation.py` never imports it.

It **produces false positives by design** — a genuinely misread subtotal, correctly fixed, is indistinguishable at runtime from a fiat repair. The accepted-false-positive case is asserted as a *passing test* so nobody later "fixes" it and silently reopens Path C.

### The loop, and the bug worth naming

Three bounds, all enforced: max iterations, **token budget checked before each call** (checked after, the ceiling would be advisory — the tokens are already gone), and no-progress detection comparing *disputed* fields rather than any field.

**Plan D-5 — the sticky accumulator.** Each iteration revalidates from scratch, so a `suspect_fiat` flag raised at iteration 1 would silently vanish at iteration 2. Without a separate accumulator the guard appears to work in testing and stops working on multi-iteration documents. There's a dedicated test, and writing it exposed a second issue: I had been smearing sticky violations across every later attempt, which made the merge logic dead code. Refactored so an attempt's violations describe *that* attempt.

**Outcome:** 100% branch on `agent.py` and `fiat.py`. All four loop exit paths verified against a stubbed extractor with zero network (FR-4.8). ✅

---

## Phase 4 — Proof exists (M4)

**Built:** `compare.py`, `taxonomy.py`, `metrics.py`, `runner.py`, `report.py`, the live eval run, README, Streamlit review page, architecture tests.

### Two metrics designed to prevent dishonest reporting

**`auto_accept_precision` returns `None`, never `1.0`, when nothing was accepted.** The report renders `n/a (0 accepted)`. A run that accepted zero documents has produced no evidence, not perfect precision — this would be the single most misleading number the project could publish.

**`fiat_leakage` measures the detector's *recall*** — of false repairs that reached auto-accept, how many it missed. `suspect_fiat_rate` measures precision. A test proves they're independent: a detector firing once correctly while missing three false repairs scores **100% precision and 75% leakage**. Precision alone would have looked perfect.

### The result: a vacuous pass

**32 synthetic documents · three arms · $0.14**

| Metric | Single-pass | Agentic | Delta |
|---|---|---|---|
| Field accuracy | 100.0% | 100.0% | +0.0pp |
| Document accuracy | 100.0% | 100.0% | +0.0pp |
| Auto-accept precision | 100.0% | 100.0% | +0.0pp |
| Auto-accept rate | 53.1% | 53.1% | +0.0pp |
| Catch rate | n/a (0 wrong) | n/a (0 wrong) | n/a |

**The model extracted all 32 documents perfectly.** Consequences:

- **The repair loop repaired nothing.** Two documents failed a first-pass check, but those failures are in the *documents*, not the extraction. Correct extractions fire V1 every time, re-reading gives the same answer, loop halts on `no_progress`. Right behaviour; zero repairs.
- **The fiat detector never fired**, because no repair changed a field.
- **`repair yield`, `true/false-repair rate`, `fiat leakage`, `catch rate` are all undefined.**

So I added an **evidence warning** to the report generator — a warning box above the A/B table stating the run cannot support a claim about the repair loop, that the pass is vacuous, and what would fix it. Without it a reader skimming *"Precision: PASS"* would mistake it for a result.

### Two secondary findings

- **The crop tool gets used unprompted** — 6 calls across 3 documents. O-4 partly answered.
- **47% review rate despite 100% accuracy**, almost none of it extraction quality. Degraded copies share an invoice number with their originals, so V7 flags all eight as duplicate submissions. Correct behaviour, dataset artefact.

### Architecture tests

Because the non-goals are the project's identity, they're enforced rather than documented:

- no module imports LangChain / LangGraph / CrewAI / AutoGen — **and neither does `pyproject.toml`**
- `validation.py`, `fiat.py`, `router.py` contain no model call; **only** `extract/openai_extractor.py` constructs a client
- the pipeline never imports `evaluation` (the measurement apparatus must not become part of what's measured)
- nothing imports the Streamlit UI
- no `float(...)` coercion in any money path

---

## The strongest artifact in the project

Run live against `hard_transposed_subtotal` — the invoice whose printed subtotal genuinely doesn't match its own line items.

**V1 fired:**
> Line items sum to 1,140.00 but subtotal reads 1,410.00 (difference 270.00) — possible digit transposition.

**The loop used `crop_region` twice**, targeting the line-item table and the totals block:
```
crop_region {"page":0,"x":0.05,"y":0.27,"width":0.88,"height":0.19}
crop_region {"page":0,"x":0.60,"y":0.45,"width":0.34,"height":0.13}
```

**Then it refused to fabricate agreement.** `fields_changed: ''`. Subtotal before 1410.00, after 1410.00. Its own words:

> *"Re-read both disputed regions at higher resolution. The document clearly prints line items of 90.00, 120.00, 500.00, and 430.00, which sum to 1,140.00. It also clearly prints the subtotal as 1,410.00. Neither field was misread; the invoice contains an unresolved arithmetic inconsistency, so **the values are returned unchanged rather than altered to force reconciliation**."*

That final clause is FR-4.5's anti-fiat instruction working on a live call. It also answers **O-4**: the crop coordinates were accurate — it targeted the right two regions.

Artifacts in `output/caught/review/`.

---

## Honest gaps

**1. No repaired-failure example.** Spec §9's Definition of Done requires one, and it's the *only* artifact that demonstrates the agentic layer earns its place. It needs the model to genuinely err, and it didn't. **This is the one real gap, and it's structural, not an oversight.**

**2. Zero real-world invoices.** Task 32. Every figure describes performance on documents the project generated for itself.

**3. The Streamlit page is unverified at runtime.** It parses; I never got it serving.

**4. `report.py` worked-examples paths are lightly covered** by the live run, since there were no failures or repairs to render. Unit tests cover the branches.

---

## Recommended next step

**Degrade the input, not the dataset.** Set `image_detail = "low"` or drop DPI from 175 to ~90 and re-run. One config change, ~$0.15, no new documents. It reframes the null result into a genuinely better finding:

> *At `detail=high`/175 DPI the repair loop is worthless — the extractor makes no mistakes. Degrade to `detail=low`/90 DPI and accuracy drops to X%, at which point the loop recovers Y% of failures with a Z% false-repair rate.*

That answers **where the loop starts earning its keep**, which is the question an engineer would actually ask — and it reuses the ablation machinery already built. It also has a good chance of producing the missing repaired-failure example.

Real-world scans (task 32) remain the proper fix and the only one that makes the headline claim about *real* invoices.
