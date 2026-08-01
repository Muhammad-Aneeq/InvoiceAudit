# InvoiceAudit — Project Specification

**Version:** 2.1 — **APPROVED FOR IMPLEMENTATION** (external review, changes CH-1 and CH-2 applied)
**Owner:** Aneeq Khatri
**Purpose of this document:** Source-of-truth specification for building InvoiceAudit with Claude Code. It defines what the system is, what it must do, its architecture, data models, feature requirements, acceptance criteria, and explicit non-goals.

**What changed in v2.0:** extraction becomes an **agent with a deterministic verifier in its loop**. The validator now serves double duty — it is both the routing gate (as in v1.0) and the agent's feedback signal. The evaluation harness gains an A/B comparison against single-pass behaviour, plus a metric that specifically hunts for the failure mode this change introduces. Docker moves from non-goal to in-scope. Functional requirements are renumbered from v1.x.

**What changed in v2.1** (from external review; both changes were required for approval):
- **CH-1 → FR-4.9: deterministic fiat-repair detector.** v2.0 relied on a *prompt instruction* (FR-4.5) as the primary guard against the loop gaming its verifier. A prompt is the weakest class of guard and is inconsistent with the project's own thesis — deterministic checks over LLM promises. FR-4.9 adds a pure, runtime detector for the most likely gaming move, flagging it as a WARNING that routes to human review. This catches the failure mode **without ground truth**, where the false-repair metric (FR-9.4) could only measure it after the fact. Ripple edits: §1.5, FR-9.4, FR-9.5, §8, NFR-3.
- **CH-2 → M4 accept-rate floor.** v2.0's "must not reduce auto-accept precision" gate was satisfiable by a configuration that auto-accepts almost nothing. The A/B table must now report the auto-accept *rate* delta alongside precision.

**Reviewer notes carried forward:** §1.4/§1.5, the A/B design (FR-4.7 — one code path, not two), the three-axis loop bounds (FR-4.3), NFR-9/NFR-10, FR-6.5, `Decimal | None`, the `n/a`-never-100% rule, ground-truth-first generation (FR-8.1), and the non-goals list are explicitly endorsed — **do not "improve" them away.** The crop tool (FR-5) is confirmed in scope; its ablatable design (FR-5.3) is required, and FR-8.4 is its paired dataset requirement.

**Prior versions:** `InvoiceAudit_Specification_v1.1_reviewer_variant.md` holds an independently-written single-retry variant, retained for reference only. Build from this document.

---

## 1. Project Overview

### 1.1 What InvoiceAudit is

InvoiceAudit is a Python-based invoice extraction pipeline that treats LLM output as untrusted until verified. It extracts structured data from invoice PDFs and images using a vision-capable LLM, then verifies every extraction with a deterministic (non-LLM) validation layer based on accounting arithmetic.

When verification fails, the system does not immediately give up. It runs a **bounded repair loop**: the specific, quantified arithmetic failures are fed back to the model, which re-examines the disputed fields — with a crop tool to re-read regions at higher resolution — and produces a corrected extraction. The loop re-verifies after each attempt and terminates on success, on exhausting its budget, or on detecting no progress.

Verified invoices are auto-accepted. Invoices that remain unverified are routed to a human review queue with a specific, human-readable reason and the full repair history. An evaluation harness measures quality over a labeled test set, reporting the agentic path **and** the single-pass baseline side by side, and produces a results report.

### 1.2 The problem it solves

Vision LLMs extract invoice fields at ~90–96% per-field accuracy. However:
- **Per-field accuracy is the wrong metric for automation.** One wrong field means the invoice books incorrectly in an accounting system. The metric that matters is document-level accuracy (every field correct), which is significantly lower.
- **Errors are silent.** Without verification, no one knows WHICH extractions are wrong until reconciliation.
- **A single extraction pass discards information.** When arithmetic proves an extraction is internally inconsistent, that failure identifies *which fields are in dispute and by how much*. Throwing the document straight to a human wastes a signal precise enough to act on.
- Known LLM failure modes on invoices: confusing multiple dates on one page, digit transposition in amounts, tax/total field swaps, missed line items, format errors.

### 1.3 The core insight

An invoice is a self-checking document. Its internal numbers must reconcile:
- Sum of line item amounts = subtotal
- Subtotal + tax = total
- Quantity × unit price = line amount

Therefore extraction correctness can be largely verified with deterministic arithmetic — no second LLM call, no confidence hand-waving. **The LLM extracts; arithmetic decides whether to trust it.**

### 1.4 The agentic insight (new in v2.0)

Most agent architectures fail because they have no verification oracle: the agent cannot reliably tell whether it was wrong, so it either loops without converging or stops confidently at a bad answer. Self-assessment and LLM-judge patterns paper over this with correlated errors — the same model that misread the invoice is asked whether it misread the invoice.

InvoiceAudit has a real oracle. The validator is deterministic, requires no ground truth, costs nothing to run, and emits *quantified* diagnostics naming the exact fields and deltas in dispute. That makes it a usable feedback signal for a repair loop, and it means the agent is never grading its own work — arithmetic grades it.

**This is the architectural claim of the project:** a cheap deterministic verifier in the loop beats a second model as a correctness mechanism, and beats a single pass on document accuracy.

### 1.5 The risk this introduces — and the guard against it

A repair loop optimising against a verifier can learn to **satisfy the verifier instead of reading the document**.

Given *"line items sum to 1,140.00 but subtotal reads 1,410.00"*, the lazy repair is to overwrite `subtotal` with 1,140.00. The arithmetic now reconciles, validation passes, the invoice is **auto-accepted** — and it is wrong. The loop has converted a *caught* failure into a *silent* one, which is precisely the problem §1.2 exists to solve.

This makes the agentic path potentially **worse** than single-pass on the metric that matters most. The specification therefore requires three layers of defence, in increasing order of strength:
- a repair prompt that forbids adjusting a field purely to force reconciliation (FR-4.5) — the weakest guard, since it is an instruction the model may ignore;
- a **deterministic fiat-repair detector** that flags reconciliation-by-fiat patterns at runtime and routes them to human review (FR-4.9) — the primary guard, because it needs no ground truth and cannot be talked out of firing;
- a **false-repair rate** metric that measures how often the failure mode survived both guards (FR-9.4), plus a **suspect-fiat rate** that measures the detector's own precision;
- an acceptance criterion that the agentic path must not degrade auto-accept precision *or materially reduce the accept rate* relative to baseline (§9, M4).

Note the escalation this represents: the project's thesis is that deterministic checks beat model promises. Relying on a prompt to prevent verifier-gaming would have contradicted that thesis at the one point where it matters most.

A measured negative result here is a valid and reportable outcome. If the repair loop reduces auto-accept precision, the honest finding is documented and the default configuration reverts to single-pass.

### 1.6 Success definition

- Pipeline runs end-to-end on a labeled test set with a single command, in both agentic and single-pass modes.
- Auto-accepted invoices are ~100% correct on the test set (auto-accept precision remains the headline guarantee).
- Eval report shows field accuracy, document accuracy, auto-accept precision, and catch rate **for both paths side by side**, plus repair yield, false-repair rate, and the cost/latency delta.
- At least one demonstrable "caught failure" (wrong extraction detected and routed with reason) **and** at least one demonstrable "repaired failure" (wrong extraction detected, corrected by the loop, verified correct against ground truth).
- The repair loop's contribution is quantified, whether positive or negative.
- Total scope respects the time box: this is a portfolio/demonstration project, not a product.

---

## 2. Users & Usage Context

- **Primary user (conceptual):** An accounts-payable clerk or finance team processing vendor invoices in mixed formats (clean PDFs, scans, phone photos).
- **Actual user (practical):** The project owner, running it locally via CLI to produce evaluation results and demo material.
- No authentication, multi-tenancy, or deployment infrastructure is required. Local, single-user execution only.

---

## 3. System Architecture

```
 PDF / image ──▶┌──────────────────┐
                │  1. INGESTION     │  PDF → page images; images normalized
                └────────┬─────────┘
                         ▼
       ┌═════════════════════════════════════════════════════┐
       ║  EXTRACTION AGENT  (bounded loop, max N iterations)  ║
       ║                                                     ║
       ║   ┌──────────────────┐                              ║
       ║   │  2. EXTRACTOR     │ Vision-native LLM call       ║
       ║   │                   │ Structured output → schema   ║
       ║   │  tool: crop_region│ Per-field confidence         ║
       ║   └────────┬─────────┘                              ║
       ║            ▼ InvoiceRecord                           ║
       ║   ┌──────────────────┐                              ║
       ║   │  3. VALIDATOR     │ DETERMINISTIC — no LLM       ║
       ║   │                   │ Arithmetic, date, currency,  ║
       ║   └────────┬─────────┘ duplicate checks              ║
       ║            ▼ list[Violation]                         ║
       ║      any ERROR? ──yes──▶┌──────────────────┐         ║
       ║            │            │  4. REPAIR STEP   │────────╝ (loop)
       ║            │            │ quantified        │
       ║            │ no         │ violations → LLM  │
       ║            │            └────────┬─────────┘
       ║            │                     ▼
       ║            │      ┌──────────────────────────────┐
       ║            │      │ 4.9 FIAT DETECTOR             │
       ║            │      │ DETERMINISTIC — no LLM        │
       ║            │      │ only aggregates changed AND   │
       ║            │      │ they equal implied values?    │
       ║            │      │   → WARNING suspect_fiat      │
       ║            │      └──────────────────────────────┘
       ╚════════════╪══════════════════════════════════════════
                    ▼
            ┌──────────────────┐
            │  5. ROUTER        │ AUTO_ACCEPT or REVIEW (+ reasons)
            └────────┬─────────┘
          ┌──────────┴──────────┐
          ▼                     ▼
   AUTO_ACCEPT             REVIEW QUEUE
   (output JSON,           (record + violations + repair
    "ERP-ready")            history + source image)

            ┌──────────────────┐
            │  6. EVAL HARNESS  │ Runs BOTH paths over labeled
            │                   │ dataset; A/B metrics; report
            └──────────────────┘
            ┌──────────────────┐
            │  7. REVIEW UI     │ (Optional) Minimal Streamlit:
            │     (optional)    │ image left, record+violations+
            └──────────────────┘  repair trace right
```

### 3.1 Component boundaries

- Modules 1–5 form the runtime pipeline and must be independently testable.
- **Module 3 (Validator) must contain zero LLM calls and remain a pure function.** It is the oracle: both the agent's feedback signal and the routing gate. If it becomes agentic, probabilistic, or stateful, the entire architectural claim collapses. This is the single most important constraint in the document.
- Module 4 (Repair step) is the only component that consumes violations and re-invokes the model. It must not perform validation itself.
- The agent loop is orchestrated in one place, and its control logic (termination, budget enforcement, progress detection) must be unit-testable with a **stubbed extractor and no network access**.
- Module 6 (Eval) imports the pipeline; the pipeline must not depend on the eval code.
- Module 7 is optional and must not be a dependency of anything else.
- Single-pass mode is the same code path with the iteration budget set to zero — **not** a parallel implementation.

---

## 4. Data Models

All monetary values use `decimal.Decimal`. Floats are prohibited in any financial field.

```python
class LineItem(BaseModel):
    description: str
    quantity: Decimal | None             # None = absent on invoice, not zero
    unit_price: Decimal | None           # None = absent on invoice, not zero
    amount: Decimal                      # expected: quantity * unit_price

class InvoiceRecord(BaseModel):
    vendor_name: str
    invoice_number: str
    invoice_date: date                   # the ISSUE date specifically
    due_date: date | None
    currency: str                        # ISO 4217 code, e.g. "USD"
    line_items: list[LineItem]           # min length 1
    subtotal: Decimal
    tax_amount: Decimal                  # 0 if no tax shown
    total: Decimal
    field_confidence: dict[str, float]   # model self-reported, 0.0–1.0

class Violation(BaseModel):
    check_id: str                        # e.g. "V1_LINE_SUM"
    severity: Literal["ERROR", "WARNING"]
    message: str                         # human-readable, specific, includes numbers
    fields_involved: list[str]

class ToolCall(BaseModel):               # NEW in v2.0
    name: str                            # e.g. "crop_region"
    arguments: dict[str, object]
    result_summary: str                  # what came back, for the trace

class RepairAttempt(BaseModel):          # NEW in v2.0
    iteration: int                       # 0 = initial extraction
    record: InvoiceRecord | None         # None if this attempt failed to parse
    violations: list[Violation]          # validator output for THIS attempt
    tool_calls: list[ToolCall]
    fields_changed: list[str]            # vs previous attempt; empty on iteration 0
    suspect_fiat: bool                   # v2.1 — FR-4.9 fired on THIS attempt
    input_tokens: int
    output_tokens: int
    latency_ms: int

class PipelineResult(BaseModel):
    source_file: str
    record: InvoiceRecord | None         # final record; None if extraction failed
    violations: list[Violation]          # violations on the FINAL record
    decision: Literal["AUTO_ACCEPT", "REVIEW"]
    decision_reasons: list[str]
    attempts: list[RepairAttempt]        # NEW — full trace, length >= 1
    iterations_used: int                 # NEW — attempts beyond the initial pass
    repair_outcome: Literal[             # NEW
        "not_needed",                    # clean on first pass
        "repaired",                      # ERRORs cleared by the loop
        "unrepaired",                    # budget exhausted, ERRORs remain
        "no_progress",                   # loop halted: nothing changed
        "extraction_failed",             # never produced a parseable record
    ]
    model_used: str
    total_latency_ms: int
    total_input_tokens: int
    total_output_tokens: int
    estimated_cost_usd: Decimal
```

`attempts` is the audit trail. For an agentic system this is not optional telemetry — without a per-iteration record, a bad repair is undebuggable and the false-repair metric cannot be attributed to a specific step.

---

## 5. Functional Requirements

### FR-1: Ingestion
- **FR-1.1** Accept a single file path or a directory of files via CLI.
- **FR-1.2** Supported inputs: `.pdf`, `.png`, `.jpg`, `.jpeg`, `.webp`.
- **FR-1.3** PDFs are rendered to page images at sufficient resolution for legibility (~150–200 DPI).
- **FR-1.4** Multi-page PDFs: all pages of one file are sent to the extractor as one invoice (multi-invoice files are out of scope).
- **FR-1.5** Unreadable/corrupt files produce a PipelineResult with decision REVIEW, `repair_outcome = "extraction_failed"`, and a clear reason — never a crash.
- **FR-1.6** Page images are retained in memory for the duration of the agent loop so repair iterations and crop calls do not re-render from disk.

### FR-2: Extraction
- **FR-2.1** Vision-native extraction: page images are sent directly to a vision-capable LLM. No OCR pre-processing step.
- **FR-2.2** Output is constrained to the InvoiceRecord schema using the provider's structured-output / tool-calling mechanism (not free-text JSON parsing).
- **FR-2.3** The extraction prompt must include explicit disambiguation rules for known failure modes, at minimum:
  - invoice_date is the ISSUE date, not the due date, delivery date, or payment date
  - total is the final payable amount including tax
  - tax_amount is the tax alone, never the total
  - every visible line item must be captured; do not summarize multiple lines into one
- **FR-2.4** The model must return per-field confidence (0–1) in the same structured call.
- **FR-2.5** Model and API key are configurable via environment variables / config file. Implemented behind a thin interface so a second provider can be added without touching the pipeline.
- **FR-2.6** API failures retry with backoff (max 3). Persistent failure on the initial pass yields decision REVIEW with reason "extraction failed"; persistent failure on a repair iteration ends the loop and routes on the best record obtained so far.

### FR-3: Validation (deterministic — the oracle)
Each check returns pass or a Violation with a specific message including the actual numbers involved.

- **V1 (ERROR) Line-sum check:** Σ line_items[].amount == subtotal, within tolerance (±0.02 in currency units, to absorb rounding).
- **V2 (ERROR) Line-math check:** for each line, quantity × unit_price == amount within tolerance. Skip lines where quantity or unit_price was not present on the invoice (see FR-3.1).
- **V3 (ERROR) Total check:** subtotal + tax_amount == total within tolerance.
- **V4 (WARNING) Tax-plausibility check:** tax_amount is between 0% and 30% of subtotal. Outside range suggests tax/total swap. Skipped when subtotal is zero.
- **V5 (ERROR) Date-sanity check:** invoice_date ≤ due_date (when due_date present); invoice_date within [2000-01-01, today + 30 days].
- **V6 (ERROR) Format check:** currency is a valid ISO 4217 code; all amounts ≥ 0 except line items explicitly marked as credits (negative allowed only if description indicates credit/discount/refund).
- **V7 (WARNING) Duplicate check:** (vendor_name normalized + invoice_number) not already seen in the current run/batch.
- **FR-3.1** The validator must tolerate legitimately absent data (e.g., some invoices show no per-line quantity). Absent ≠ violation; checks skip gracefully and record the skip. Skip counts are reported per run.
- **FR-3.2** Violation messages must be specific and quantified. Example: `"Line items sum to 1,140.00 but subtotal reads 1,410.00 (difference 270.00) — possible digit transposition."` These messages are consumed by the repair step, so vagueness here directly degrades repair quality.
- **FR-3.3** The validator is pure: same input → same output, no I/O, no LLM, no instance state. Duplicate-check state is passed in as an argument. Fully covered by unit tests including edge cases (rounding boundaries, zero tax, single line item, credit lines).
- **FR-3.4** The validator is invoked once per agent iteration and once on the final record. It must be cheap enough that this is free — no network, no filesystem.

### FR-4: Repair loop (the agent) — NEW in v2.0
- **FR-4.1** After each extraction, the record is validated. If there are **no ERROR violations**, the loop exits immediately with `repair_outcome = "not_needed"` (iteration 0) or `"repaired"` (later iterations). WARNING-only violations do **not** trigger repair — they are a routing concern, not an arithmetic contradiction.
- **FR-4.2** If ERROR violations exist and budget remains, a repair iteration is issued containing: the original page images, the current record, the **full quantified violation messages**, and the fields those violations implicate.
- **FR-4.3** The loop is **bounded on three independent axes**, all configurable:
  1. **Max iterations** (default 3 repair attempts beyond the initial pass).
  2. **Max total tokens per document** — a hard ceiling that aborts the loop when crossed.
  3. **No-progress detection** — if an iteration produces a record whose disputed fields are unchanged from the previous attempt, halt with `repair_outcome = "no_progress"` rather than spending the remaining budget re-asking the same question.
- **FR-4.4** Every iteration is recorded as a `RepairAttempt`, including tool calls, changed fields, tokens, and latency. The trace is persisted for every document routed to REVIEW and for every document the loop modified.
- **FR-4.5** **The repair prompt must forbid satisfying the arithmetic by fiat.** It must instruct the model to re-read the source region and correct the misread value — explicitly *not* to adjust one field solely so the totals reconcile, and to state which field it believes was misread and why. This is the primary mitigation for §1.5.
- **FR-4.6** If the budget is exhausted with ERROR violations remaining, the loop returns the **final** attempt's record with `repair_outcome = "unrepaired"`, and routing proceeds normally (which will send it to REVIEW). The system must never silently discard repair history when giving up.
- **FR-4.7** Setting max iterations to 0 produces exact single-pass behaviour, via the same code path. This is the eval baseline and the `--no-repair` CLI flag.
- **FR-4.8** The loop's control logic must be unit-testable with a stubbed extractor: termination on clean validation, termination on max iterations, termination on token budget, termination on no-progress, correct trace assembly, and FR-4.9 detection triggering — all with no network access.
- **FR-4.9 Fiat-repair detection (deterministic guard for §1.5).** After any repair iteration, the attempt is compared against the **immediately preceding** attempt. If BOTH conditions hold:

  **(a)** the set of changed fields consists ONLY of aggregate fields (`subtotal`, `tax_amount`, and/or `total`) — no line-item field, date, vendor, currency, or invoice number changed; and

  **(b)** each changed aggregate whose implied value is *derivable from fields that did not change* equals that implied value within validation tolerance, and at least one such derivation was possible.

  The derivations are:
  - `subtotal` ← `Σ line_items[].amount` (derivable iff line items unchanged)
  - `total` ← `subtotal + tax_amount` (derivable iff both unchanged)
  - `tax_amount` ← `total − subtotal` (derivable iff both unchanged)

  then the repair is flagged `suspect_fiat` as a **WARNING-severity Violation** (`check_id = "R1_SUSPECT_FIAT"`) attached to the final record. Under the default warning policy this routes the document to REVIEW. The message is quantified like every other violation: which field changed, from what value to what value, and which implied value it matched.

  Notes on scope and semantics:
  - The check_id uses an `R`-prefix, not the validator's `V`-series, because this is a **repair-time** check over *two* records. FR-3's checks are single-record and must stay that way (FR-3.3, §3.1).
  - The detector is a **pure function of (previous attempt, current attempt, tolerance)** — same constraints as FR-3.3: no I/O, no LLM, no state. It is not part of the validator and must not be merged into it.
  - Once triggered on any iteration, the flag persists to the final record even if later iterations change other fields. A document that gamed its verifier once has earned human review.
  - It is covered by unit tests including the **false-positive case**: an aggregate that was genuinely misread on the first pass and legitimately corrected on retry *will* trigger the flag. This is accepted and intentional — the cost is one human review, versus the cost of auto-accepting a wrong invoice. FR-9.4 quantifies how often this happens so the trade is measured, not assumed.

### FR-5: Tool use — `crop_region` — NEW in v2.0
- **FR-5.1** The model is given one client-executed tool: `crop_region(page: int, x: float, y: float, width: float, height: float) -> image`, with coordinates as fractions of page dimensions (0.0–1.0) so the model needs no knowledge of pixel sizes.
- **FR-5.2** The tool returns the requested region re-rendered at higher effective resolution than the full-page image, enabling the model to re-read small text (line-item tables, totals blocks) that whole-page rendering degrades.
- **FR-5.3** Tool availability is configurable and independently ablatable, so the eval can measure the crop tool's contribution separately from the repair loop's.
- **FR-5.4** Tool calls are bounded per document (default max 5) and counted against the document's token budget. Out-of-range or malformed coordinates return a tool error the model can recover from — never an exception that ends the run.
- **FR-5.5** Every tool call is recorded in the `RepairAttempt.tool_calls` trace.

### FR-6: Routing
- **FR-6.1** Decision logic, applied to the **final** record and its violations, in order:
  1. Extraction never produced a parseable record → REVIEW
  2. Any ERROR violation → REVIEW
  3. Any field_confidence below threshold τ (default 0.80) → REVIEW, reason names the field
  4. total > materiality threshold M (default 10,000.00) → REVIEW, reason "high-value invoice — policy review"
  5. WARNING violations only → configurable: default REVIEW
  6. Otherwise → AUTO_ACCEPT
- **FR-6.2** τ, M, and warning-handling are configurable in one config file.
- **FR-6.3** Every REVIEW decision carries at least one human-readable reason.
- **FR-6.4** When a record was repaired, the decision reasons must note it (e.g. `"repaired over 2 iterations; V1 cleared"`), so a human reviewer knows the record was modified after initial extraction. When FR-4.9 fired, the reason must say so explicitly and name the suspected field — a reviewer looking at a `suspect_fiat` document needs to know they are checking *whether the agent invented a number*, which is a different task from checking a normal extraction.
- **FR-6.5** Confidence values are taken from the **final** attempt. A repair iteration that raises its own confidence must not thereby launder a low-confidence field past τ — if any attempt reported a field below τ and that field's value did not change, the lowest observed confidence governs.

### FR-7: Outputs & Persistence
- **FR-7.1** Auto-accepted invoices: clean InvoiceRecord JSON written to `output/accepted/` (one file per invoice). Decimal serializes as a JSON string, never a number.
- **FR-7.2** Review-routed invoices: PipelineResult JSON (record + violations + reasons + full repair trace) written to `output/review/`, alongside a copy/reference to the source image.
- **FR-7.3** A batch run produces `output/run_summary.json`: counts, accept rate, review rate, per-file decisions, per-check skip counts, **repair-outcome distribution, iteration histogram, tool-call counts**, token usage, total cost estimate, and latency stats.
- **FR-7.4** Repair traces are written for every document the loop touched, including successful repairs — a repair that worked is as informative as one that didn't.

### FR-8: Dataset & Ground Truth
- **FR-8.1** A generator script produces synthetic invoices as PDFs with randomized vendors, line items, tax rates, currencies, and layouts (minimum 3 visually distinct templates) — AND writes the ground-truth InvoiceRecord JSON alongside each. Ground truth is computed first and rendered from, so labels cannot drift from documents.
- **FR-8.2** A degradation script converts a subset of synthetic PDFs into "scanned" versions: rasterize, slight rotation (±2°), JPEG compression, mild noise.
- **FR-8.3** The labeled dataset (target 30–50 documents) mixes: ~15 clean synthetic, ~10 degraded synthetic, ~10–15 real-world public samples with hand-written ground truth, and 3–5 deliberately hard cases (multiple dates on page, credit line item, zero tax, multi-page, non-USD currency).
- **FR-8.4** The dataset must include documents that are **legible but hard** — small-print line-item tables, dense totals blocks — because these are what exercise the crop tool. A dataset that is only clean-or-destroyed cannot demonstrate FR-5.
- **FR-8.5** Dataset layout: `dataset/{documents,labels}/` with matching filenames.

### FR-9: Evaluation Harness
- **FR-9.1** A single command runs the full pipeline over the dataset and compares against labels.
- **FR-9.2** The harness runs **both paths on the same dataset**: single-pass baseline (max iterations 0) and agentic (default budget). Both columns appear in the report. A third ablation — repair loop with the crop tool disabled — is optional but supported by FR-5.3.
- **FR-9.3** Comparison normalizes before judging: dates → ISO, amounts → Decimal comparison within 0.01, strings → case/whitespace-insensitive, vendor names → fuzzy match threshold (ratio ≥ 0.9).
- **FR-9.4** Metrics computed and reported.

  **Per path:**
  - **Field accuracy:** correct fields / total fields, overall and per-field-type
  - **Document accuracy:** documents with ALL fields correct / total documents
  - **Auto-accept precision:** of AUTO_ACCEPT documents, fraction fully correct (headline metric; target ≈ 1.0). Reported as `n/a` with the count when zero documents are auto-accepted — never as 100%.
  - **Review rate:** fraction routed to REVIEW
  - **Catch rate:** of documents with ≥1 extraction error, fraction routed to REVIEW (validator effectiveness)
  - **Failure taxonomy:** error counts by category (date confusion, line-item miss, amount error, tax/total swap, format, vendor/id error)

  **Agentic path only:**
  - **Repair yield:** of documents with ≥1 ERROR violation on the initial pass, the fraction the loop drove to a validation-passing state
  - **False-repair rate:** of documents the loop repaired to a passing state, the fraction that are **still wrong against ground truth**. This is the §1.5 outcome metric. It must be reported prominently, not buried.
  - **True-repair rate:** the complement — repaired *and* actually correct
  - **Suspect-fiat rate (FR-4.9 detector performance):** the fraction of repaired documents flagged `suspect_fiat`, and — of those flagged — the fraction that were **actually wrong** versus **false positives** (a legitimate aggregate correction). This quantifies the detector's precision and the human-review cost it imposes. Requires ground truth, so it is an eval-only metric.
  - **Fiat leakage:** of documents that were false repairs (wrong after repair, still auto-accepted), the fraction that FR-4.9 **failed** to flag. This is the detector's recall on the cases that matter, and it is the number that says whether the guard actually works.
  - **Iteration distribution:** how many documents needed 0/1/2/3 attempts
  - **Tool-call rate:** documents using `crop_region`, and mean calls per document
  - **No-progress rate:** documents where the loop halted without changing the disputed fields
  - **Cost and latency delta** vs baseline, per document and per run

  **Headline A/B table:** the two paths' document accuracy, auto-accept precision, review rate, cost, and latency in one table, with the delta column. This table is the primary artifact of the project.

- **FR-9.5** Report emitted as markdown (`eval/report.md`) with the A/B summary table, per-category breakdown, and worked examples: the 3 most interesting failures (source file, expected vs got, whether caught) **and** the 3 most interesting repairs (initial record, violation that fired, what changed, whether the repair was correct). At least one false repair must be shown if any occurred, and **at least one `suspect_fiat` flag must be shown if any fired** — including whether it was a true catch or a false positive, since the detector's error profile is itself a result.
- **FR-9.6** Eval runs are reproducible: fixed dataset, recorded model version and snapshot ID, temperature 0 (or provider minimum), recorded loop configuration (max iterations, token budget, tool enablement).

### FR-10: Review UI (OPTIONAL — build last, only if time remains)
- **FR-10.1** Single-page Streamlit app reading `output/review/`: source image on the left, extracted record and violations on the right, per-invoice.
- **FR-10.2** Where a repair trace exists, show the per-iteration history so a reviewer can see what the agent changed and why.
- **FR-10.3** Read-only is acceptable; accept/correct buttons are a nice-to-have.
- **FR-10.4** Nothing in modules 1–6 may depend on this module.

---

## 6. Non-Functional Requirements

- **NFR-1** Language/runtime: Python 3.12+. Pydantic v2 for all models.
- **NFR-2** All financial arithmetic in Decimal; float usage in financial paths fails code review. This includes config values, JSON serialization, and the LLM output boundary.
- **NFR-3** Unit tests required for: validator (every check, edge cases), **agent loop control logic (every termination path, with a stubbed extractor and no network)**, **the FR-4.9 fiat detector (both trigger conditions, each derivation, the persistence rule, and the accepted false-positive case)**, router logic, eval comparison/normalization functions. Target: validator at 100% branch coverage; the fiat detector likewise, since it is the primary guard against §1.5. Extractor covered by integration tests only.
- **NFR-4** One-command setup and one-command runs:
  - `python -m invoiceaudit run <path>` (agentic, default)
  - `python -m invoiceaudit run <path> --no-repair` (single-pass baseline)
  - `python -m invoiceaudit generate-dataset`
  - `python -m invoiceaudit eval` (runs both paths, writes the A/B report)
- **NFR-5** Configuration in one committed config file (`config.toml`) covering model name, τ, M, tolerances, warning policy, max iterations, token budget, tool enablement and limits. Secrets (API key) live in a gitignored `.env` — never in the committed config.
- **NFR-6** README with: project story (the verifier-in-the-loop thesis), architecture diagram, quickstart, A/B eval results table, honest limitations section.
- **NFR-7** Repo hygiene: MIT license, .gitignore, no API keys committed, pinned dependencies.
- **NFR-8** Cost guard: a full eval run over 50 documents **across both paths** should stay in single-digit USD. Every run reports token usage and estimated cost per path.
- **NFR-9** **The agent loop must never be unbounded.** Iteration count, per-document token budget, and tool-call count all have hard configured ceilings, and crossing any of them terminates the loop cleanly with a recorded outcome. An agent that can spend without limit is a defect regardless of output quality.
- **NFR-10** **The loop must be fully traceable.** Every iteration's input violations, output record, changed fields, tool calls, and token cost are recorded and persisted. A repair that cannot be reconstructed after the fact cannot be debugged or defended.
- **NFR-11** Docker: the project runs in a container (Compose + devcontainer). This exists because the target machine has no system Python and the PDF-generation stack needs native libraries — it is a development-environment decision, not deployment.

---

## 7. Explicit Non-Goals (Out of Scope)

These are deliberately excluded. Do not build them:

1. **LLM-as-judge or any second model verifying the first.** Arithmetic is the oracle. A model-based verifier reintroduces correlated errors and destroys the central claim of §1.4. This is the most important non-goal in v2.0.
2. **Agent frameworks** (LangChain, LangGraph, CrewAI, AutoGen, or similar). The loop is a bounded while-loop over a validator; hand-rolling it is ~40 lines, keeps the control flow legible, and demonstrates the mechanism rather than hiding it behind an abstraction.
3. **Multi-agent negotiation** between an extractor and a reviewer agent. Stretch goal at best; conflicts with non-goal 1 as specified.
4. **Model escalation** (routing to a stronger model after failed repairs). Deferred — a reasonable v3 feature, out of scope now.
5. **Reinforcement learning, fine-tuning, or training on repair traces.** Traces are for debugging and evaluation only.
6. **Unbounded or self-directed agent behaviour** — no self-modifying prompts, no agent-chosen tool acquisition, no open-ended planning. The loop does exactly one thing.
7. ERP/QuickBooks/Xero integration (belongs to the SettleClear product, not this demo).
8. OCR fallback pipelines or OCR+LLM hybrid modes.
9. Conformal prediction / calibrated confidence (acknowledged in README as future work).
10. Authentication, multi-user support, deployment, CI/CD. *(Docker is now in scope per NFR-11, for local development only — this does not reopen the rest of this item.)*
11. Handling every currency/locale formatting variant (support: US/EU number formats, ISO currencies).
12. Multi-invoice-per-file splitting.
13. Polished UI beyond the minimal Streamlit page.
14. A second/third model provider comparison (stretch goal ONLY if all core requirements are complete).

---

## 8. Known Limitations (to be documented honestly in README)

- **The repair loop can satisfy the verifier without reading the source.** Arithmetic consistency is necessary but not sufficient for correctness, and a repair step optimising against it can manufacture consistency. Three guards apply (FR-4.5 prompting, FR-4.9 deterministic detection, FR-9.4 measurement), but none eliminates it. This is the primary risk the project introduces and the honest headline caveat.
- **The FR-4.9 detector catches one specific gaming pattern, not gaming in general.** It fires when *only* aggregates changed and they landed exactly on their arithmetically-implied values. A repair that alters a line-item amount *and* the subtotal together — arriving at a mutually consistent but wrong pair — changes a non-aggregate field and therefore does not trigger condition (a). The "fiat leakage" metric (FR-9.4) measures this blind spot directly rather than assuming it away.
- **The detector deliberately produces false positives.** A genuinely misread subtotal, correctly fixed on retry, is indistinguishable at runtime from a fiat repair and will be flagged. This is the intended trade — a wasted human review costs less than an auto-accepted wrong invoice — but it means the accept rate drops for reasons unrelated to extraction quality, which is exactly why CH-2's accept-rate floor exists.
- **Arithmetic validation cannot catch a consistent-but-wrong extraction** (e.g. all fields read from the wrong invoice region yet mutually consistent). This limitation predates v2.0 but matters *more* now, because the repair loop actively pushes records toward internal consistency. Document accuracy in the eval quantifies the residual risk.
- Model self-reported confidence is weakly calibrated; it is a routing heuristic, not a statistical guarantee.
- The iteration and token ceilings are engineering heuristics, not principled stopping rules. A document needing four attempts is abandoned at three.
- No-progress detection is a shallow field-comparison heuristic; a loop that oscillates between two wrong answers will burn its full budget.
- Vendor-name matching is fuzzy and may miscount near-duplicates in V7.
- Synthetic invoices, however degraded, are cleaner than the worst real-world scans.
- The crop tool depends on the model choosing sensible coordinates. There is no mechanism forcing it to look in the right place.

---

## 9. Milestones & Acceptance Criteria

**M1 — Extraction works (Evening 1)**
- Schema, ingestion, extractor implemented; structured output returned for 10 synthetic invoices including 2 degraded scans. Single-pass only; no loop yet.
- ✅ Accept: `run` command outputs valid InvoiceRecord JSON for a scanned image.

**M2 — Trust layer works (Evening 2)**
- Validator V1–V7 implemented with unit tests; router implemented; dataset generator + degradation script done; full labeled dataset assembled.
- ✅ Accept: an invoice with a deliberately corrupted subtotal is routed to REVIEW with a quantified V1 message; a clean invoice is AUTO_ACCEPTed.

**M3 — Agent works (Evening 3)**
- Repair loop with all three budget axes; `crop_region` tool; full trace persistence; loop-control unit tests against a stubbed extractor.
- ✅ Accept: a document that fails V1 on first pass is repaired to a validation-passing state, the repaired record matches ground truth, and the persisted trace shows which field changed and which violation drove it. Loop terminates correctly on all four exit paths (clean / max iterations / token budget / no progress).

**M4 — Proof exists (Evening 4)**
- Eval harness with A/B across both paths; all FR-9.4 metrics including false-repair rate; report; README.
- ✅ Accept: `eval` produces `report.md` containing the A/B table (single-pass vs agentic) over ≥30 labeled documents, with field accuracy, document accuracy, auto-accept precision, catch rate, repair yield, false-repair rate, and cost/latency delta.
- ✅ Accept: **the agentic path does not reduce auto-accept precision below the single-pass baseline.** If it does, that is a documented finding, the README reports it prominently, and the default configuration reverts to `--no-repair`.
- ✅ Accept (CH-2, accept-rate floor): **the A/B table reports the auto-accept RATE delta alongside the precision comparison.** If the agentic path holds precision but materially reduces the auto-accept rate relative to baseline (guideline: **>10 percentage points**), that is a reportable finding to be stated prominently in the README. Precision maintained by refusing to accept anything is not an improvement — and note FR-4.9 pushes directly against this criterion by design, since every flag it raises removes a document from the accepted set. The two must be read together.

**Definition of Done:** M4 acceptance passes + at least one screenshot-worthy caught-failure example + at least one screenshot-worthy repaired-failure example + README limitations section written. Anything unfinished beyond this is cut, not extended.

---

## 10. Open Questions

- **temperature=0 support.** Current reasoning-tier models may reject the parameter. If rejected, fall back to provider default and pin reproducibility to the recorded model snapshot ID (FR-9.6 permits "or provider minimum").
- **Repair prompt formulation is the highest-variance design decision in the project.** FR-4.5's instruction not to force reconciliation is the difference between a useful loop and a false-repair machine. Expect to iterate on this against the hard cases, and record which formulation was measured.
- **Crop-tool coordinate accuracy is unproven** at the target render DPI. If the model cannot reliably locate a totals block, FR-5 gets ablated out and the loop ships repair-only — a legitimate measured outcome, not a failure.
- **Real-world sample sourcing** (FR-8.3) is the most time-expensive task in the plan. If the time box binds, reduce to ~5 and state the shortfall in the README rather than backfilling with synthetic documents — a 90%-synthetic dataset supports a materially weaker claim.
- **A React + FastAPI frontend was considered and deliberately deferred, not rejected.** Decision: ship FR-10's Streamlit page first, because its job is to produce the caught-failure screenshot for publication, and revisit a real frontend *after* the M4 eval report exists. Rationale: the project's asset is the measured result, a frontend improves that claim by nothing, and building one first risks investing 2–4 evenings in a UI for a repair loop that M4 might show doesn't work. Non-goal #13 stands until the eval numbers are in. Do not treat this as an invitation to add a frontend mid-build.
