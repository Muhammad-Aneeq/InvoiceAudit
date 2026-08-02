# InvoiceAudit — The Complete Walkthrough

A plain-language guide to the whole project: what it is, how every piece
works, how to use the app, what the gates do, and how to know (when testing
by hand) whether it's working. Written 2026-08-03.

---

## 1. What this project is, in one paragraph

AI models read invoices well but sometimes wrong — and the dangerous case is
the **silent** error: a wrong total booked into accounting with nobody
looking. Most systems guard against this with the model's own confidence
scores, but a model's confidence in itself is not trustworthy (in our live
runs the model reported 99% confidence on a number that was wrong).
InvoiceAudit takes a different bet: **don't trust the model — check its
math.** An invoice is self-verifying: line items must sum to the subtotal,
subtotal + tax must equal the total. Plain arithmetic costs nothing and
can't hallucinate. The project demonstrates that a cheap deterministic
verifier *inside the AI's loop* beats both a single-shot extraction and the
usual "second model as judge" approach.

## 2. The pipeline — five steps

Every uploaded invoice, whether through the web UI, the CLI, or the eval
harness, goes down the same road:

```
1. INGEST    PDF/image → page pictures (90–200 DPI)
2. EXTRACT   vision model reads the pages → structured record
             (vendor, invoice #, dates, currency, line items, subtotal, tax, total)
3. VALIDATE  deterministic arithmetic checks the record — the 7 gates (§4)
4. REPAIR    if an arithmetic check fails: tell the model EXACTLY what's wrong,
             with the numbers, hand it a magnifier tool, let it re-read.
             Bounded: max 3 iterations, token budget, no-progress detection.
5. ROUTE     final decision — AUTO_ACCEPT (safe to book) or REVIEW (human looks)
```

The "agentic" part is step 4: the validator isn't just a gate at the end,
it's the **feedback signal in a loop**. The model gets told *"line items sum
to 6,630.44 but you wrote 476,496 for Widget A"* and gets to zoom into that
region of the page at higher resolution. In measured runs this loop erased
**every arithmetic error** (3 → 0 in the failure taxonomy).

Three iron rules underneath everything:

- **Money never touches a float.** Every monetary value is an exact decimal,
  serialized as a *string* in JSON (`"1231.20"`, never `1231.2`). A float
  anywhere in a money path is treated as a bug.
- **The validator is pure arithmetic** — zero AI calls, zero network, zero
  I/O. Same input, same output, forever. That's what makes it a trustworthy
  judge.
- **The loop is never unbounded.** Three independent ceilings (iterations,
  tokens, tool calls) plus no-progress detection. It always terminates and
  always records why.

## 3. The trap the project is designed around: "fiat repair"

The repair loop could cheat. Told *"lines sum to 1,140 but subtotal says
1,410"*, the lazy fix is to overwrite the subtotal with 1,140 — the math now
reconciles, validation passes, the invoice auto-accepts… and it's **wrong**.
That would convert a *caught* failure into a *silent* one — the exact thing
the project exists to prevent.

Three guards, weakest to strongest:

1. **Prompt rule** — the repair prompt forbids adjusting a field just to make
   the math work. (Weakest: it's an instruction the model can ignore.)
2. **The fiat detector (deterministic).** After each repair, compare with the
   previous attempt. If **only** the totals changed, **and** they changed to
   exactly the values the other fields imply — that's the signature of
   "reconciliation by fiat." Flag it → force human review. It deliberately
   also flags some *correct* fixes (a genuinely misread subtotal, properly
   fixed, looks identical) — accepted trade-off, because a wasted review
   costs less than a wrong invoice booked silently.
3. **The eval measures it** — false-repair rate (repaired but still wrong)
   and fiat leakage (false repairs the detector missed).

In live runs the detector fired exactly as designed: it flagged a correct
total-fix on `synth_002` and sent it to review with a message ending *"a
human should confirm which field the invoice actually shows."* The system
distrusting its own correct repair is the design working.

## 4. The gates — every check and what it does

Each extracted record passes seven deterministic checks. In plain words:

| Gate | Question it asks | Real example of it firing |
|---|---|---|
| **V1 — Line sum** | Do the line items add up to the subtotal? (±0.02 tolerance for the invoice's own rounding) | *"Line items sum to 1,140.00 but subtotal reads 1,410.00 (difference 270.00) — possible digit transposition."* |
| **V2 — Line math** | For each line: quantity × unit price = amount? Skipped gracefully when the invoice doesn't print qty/price — **absence is not an error** | Widget A: printed 4,764.96 but read as 476,496 |
| **V3 — Total** | Subtotal + tax = total? | 2,928.88 + 146.44 ≠ 3,037.32 |
| **V4 — Tax plausibility** | Is the implied tax rate sane (0–30%)? | tax read as 1,777.77 on a 3,555 subtotal → 50% rate → suspicious |
| **V5 — Date sanity** | Dates real, ≥ 2000, not far-future, due date ≥ issue date? | invoice_date read as 2022 on a 2026 invoice |
| **V6 — Format** | Required fields present and well-formed (ISO currency, non-empty invoice number…) | missing invoice number |
| **V7 — Duplicate** | Same vendor + invoice number already seen this session? | uploading the same file twice → second one flagged |
| **R1 — Suspect fiat** *(loop-time guard, not a validator check)* | Did a "repair" change only totals, to exactly the implied values? | model "fixes" subtotal instead of re-reading the page |

**ERRORs vs WARNINGs:** V1–V3 failures are ERRORs — arithmetic
contradictions worth re-asking the model about, so they trigger the repair
loop. Most others are WARNINGs — real concerns, but re-reading the page
can't fix a duplicate, so they skip the loop and go straight to routing.

**Every violation message is quantified.** Never "check failed" — always the
actual numbers and a likely cause. This matters because these messages are
what the repair loop feeds back to the model; vague messages would give it
nothing to act on.

## 5. The router — how the final decision is made

Strict order; first rule that matches wins:

1. Any ERROR still standing → **REVIEW**
2. Any field confidence below τ = 0.80 → **REVIEW** (e.g. *"low confidence on due_date: 0.70"*)
3. Total > 10,000.00 (materiality threshold M) → **REVIEW** — even a perfect
   extraction of a big invoice gets human eyes, by policy
4. Any WARNING (duplicate, fiat flag, tax oddity…) → **REVIEW**
5. Nothing left → **AUTO_ACCEPT**

Two promises: **every REVIEW carries at least one human-readable reason**,
and **a corrupt file never crashes anything** — it becomes a REVIEW with
reason "could not read file."

## 6. Agentic vs Single-pass — what the toggle means

Both modes run the same first three steps (read → extract → validate). The
only difference is **what happens when a math check fails**:

- **Single-pass:** nothing. One shot. Math fails → straight to Review. The
  AI is never told it erred and never looks again.
- **Agentic:** the system tells the AI exactly what's wrong and hands it a
  magnifier (`crop_region` — zoom into part of the page at higher
  resolution). The AI re-reads, the math is re-checked. Up to 3 tries.

Same invoice through both modes (real case, `synth_013` at 90 DPI):

| | Single-pass | Agentic |
|---|---|---|
| AI reads Widget A amount | 476,496 ❌ (truth: 4,764.96) | 476,496 ❌ same mistake |
| Math check | fails → **stop** | fails → AI told the numbers, zooms in, re-reads |
| Second reading | — never happens | 4,764.96 ✅ |
| Final decision | **REVIEW** — human fixes it by hand | **AUTO-ACCEPT** — correct, no human needed |

**Why offer both?** Single-pass is the **control group**. The project's
whole claim is *"repair loop with an arithmetic judge beats a single shot"* —
you can't prove that without running both. The eval report's headline table
is exactly this A/B; the UI toggle lets you run the same experiment
interactively. In a real deployment you'd leave it on Agentic.

**Implementation honesty:** Single-pass is not separate code. It's the same
pipeline with max-repair-iterations set to 0. Same road, shorter drive —
that's what makes the comparison fair.

Measured difference (32 degraded documents, `gpt-5.4-nano`): document
accuracy 78.1% → 81.2%, amount errors 3 → 0, cost $0.0010 → $0.0014 per
document. And the magnifier is the mechanism: with the crop tool disabled,
repair yield drops from 40% to 0%.

## 7. The web app — screens and buttons

Two screens:

- **Invoices** — where you *see results*: stat cards (Accepted / Review /
  Running / Spend) and the table of processed invoices with decision badges.
  Click any row for the detail view: page image beside the extracted record,
  per-field confidence bars, violations, and the **audit trail** — a timeline
  of every attempt: what changed, which crops were called, the model's own
  explanation of each fix, and a SUSPECT FIAT badge if the guard fired.
- **Upload** — where you *put files in*, and where the mode choice
  (Agentic / Single-pass) lives. Drag-drop or click; PDF/PNG/JPG/WEBP.

**Why multiple upload buttons?** One destination, three doors:
the sidebar tab (the page itself), the top-right button on the Invoices page
(a shortcut so the primary action is always one click away), and the big
button in the middle of an **empty** list (an "empty state" prompt that
disappears forever after your first upload). Standard dashboard pattern.

**Where it runs:** `uv run python -m invoiceaudit serve` →
**http://127.0.0.1:8043**. The React frontend is pre-built and served by the
same process — no Node needed to use it. Docker is only used for dataset
generation and batch/eval runs (containers are `--rm`, so they self-delete
when finished — that's why Docker Desktop usually shows nothing).

**Demo mode:** `INVOICEAUDIT_STUB_EXTRACTOR=1` before `serve` → scripted
extractions, no API key, zero spend. This is what the automated browser test
uses.

## 8. Manual testing — what success looks like

The one-sentence goal: **nothing wrong ever auto-accepts.** A wrong invoice
in the Review queue is a *success* (caught). A wrong invoice with a green
AUTO-ACCEPT badge is the only real failure. Wasted reviews are annoying;
silent wrong accepts are expensive.

| # | Test | Success looks like |
|---|---|---|
| 1 | Upload a clean invoice (`dataset/documents/synth_006.pdf`) | AUTO-ACCEPT; amounts on screen match the page image exactly; trail shows "Initial extraction → validation clean" |
| 2 | Upload the **same file again** | REVIEW with the V7_DUPLICATE message naming vendor + invoice number |
| 3 | Upload `hard_transposed_subtotal.pdf` | REVIEW with the quantified V1 message; trail shows crop calls and **no fields changed** — the model refused to fake a fix |
| 4 | Upload `hard_high_value.pdf` | REVIEW for materiality (51,840.00 > 10,000.00) despite perfect extraction |
| 5 | Same doc in Agentic vs Single-pass | Single-pass shows 0 repair iterations, ever; agentic may show iteration 1 with a crop and a fix |
| 6 | Upload garbage (a .txt renamed to .png) | Clean error or REVIEW "could not read file" — never a crash |
| 7 | Any money value anywhere in the UI | Exact strings like `1231.20` — never `1231.2` or `1231.199999…` (a float leaked if so) |
| 8 | A repair that only changed totals | SUSPECT FIAT badge + Review — even if the fix looks right; that's the guard working |
| 9 | Every REVIEW you encounter | Has at least one readable reason. A REVIEW without a reason is a bug |

**Known blind spot (by design, disclosed):** dates. A transposed due date
(12 June → 6 December) passes every arithmetic gate — both such cases in our
eval auto-accepted. The verifier protects exactly the fields arithmetic can
express, and nothing else. Closing it would take a date-plausibility rule
(e.g. "due within N days of issue"), which is future work.

## 9. What was measured (the evidence)

Two live eval runs, three arms each (single-pass / agentic / agentic without
the crop tool):

- **Strong model on clean input (`gpt-5.6-luna`, 175 DPI, high detail):**
  100% accuracy everywhere, zero repairs needed → all repair metrics
  undefined. A **vacuous pass** — honestly labeled as such in the report,
  which now carries an evidence warning instead of a hollow "PASS."
- **Weak model on degraded input (`gpt-5.4-nano`, 90 DPI, low detail):** real
  failures at last. Document accuracy +3.1pp agentic over baseline; **amount
  errors 3 → 0**; repair yield 40% (0% without the crop tool); 100% of
  repairs correct against ground truth; fiat detector fired once, on a
  correct fix, by design. Auto-accept precision −1.0pp — within the ±5pp
  run-to-run noise of a model that rejects `temperature`; needs repeat runs
  to settle.

Cost reality: ~$0.0014 per invoice agentic; the entire three-arm eval cost
eleven cents.

## 10. Project layout — where everything lives

```
src/invoiceaudit/
  ingestion.py        step 1 — PDF/image → page images
  extract/            step 2 — vision extraction (OpenAI adapter, prompts,
                      LLM-facing schema, crop tool). Money crosses this
                      boundary as strings; to_domain() converts to Decimal.
  validation.py       step 3 — the seven gates. Pure arithmetic, no AI, no I/O.
  agent.py            step 4 — the bounded repair loop (the ~40 lines the
                      project is really about)
  fiat.py             the fiat detector (separate from the validator on purpose)
  router.py           step 5 — the ordered decision
  pipeline.py         wires 1–5 together; owns the duplicate-check state
  evaluation/         the eval harness (imports the pipeline, never the reverse)
  api/                FastAPI backend — a *caller* of the pipeline, like the CLI
frontend/             React + Vite + TypeScript UI (built bundle served by the API)
dataset/              generator + 32 test documents (synthetics, 9 hard cases,
                      degraded scan copies)
eval/                 report.md + metrics.json (+ the luna baseline archived)
output/               accepted/, review/, run_summary.json from CLI runs
tests/                ~1,100 tests; 100% branch coverage on every
                      decision-making module; API tests; Playwright E2E
```

Architectural rules that are *enforced by tests*, not just documented: no
agent frameworks, no LLM-as-judge, the validator contains no model calls,
the pipeline never imports the eval code or the API, and no `float()` in any
money path.

## 11. Commands cheat-sheet

```bash
# web app (host)
uv run python -m invoiceaudit serve                     # http://127.0.0.1:8043
INVOICEAUDIT_STUB_EXTRACTOR=1 uv run python -m invoiceaudit serve   # free demo mode

# tests (host)
uv run pytest                                           # full suite, no network

# batch / eval (Docker — containers self-delete when done)
docker compose run --rm app python -m invoiceaudit run dataset/documents/
docker compose run --rm app python -m invoiceaudit run <path> --no-repair
docker compose run --rm app python -m invoiceaudit eval
docker compose run --rm app python -m invoiceaudit generate-dataset

# frontend dev (only if changing the UI)
cd frontend && npm run dev                              # hot reload on :5173
cd frontend && npm run build                            # rebuild the served bundle
cd frontend && npx playwright test                      # browser E2E, zero spend
```

---

*Companion documents: `README.md` (public-facing), `BUILD_REPORT.md` (how it
was built, phase by phase), `docs/POST_MATERIALS.md` (LinkedIn post pack),
`InvoiceAudit_Specification.md` (the reviewed spec, source of truth).*
