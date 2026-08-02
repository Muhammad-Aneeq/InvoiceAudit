# InvoiceAudit

**An invoice-extraction agent that is not allowed to trust itself.**

A vision LLM extracts structured data from invoice PDFs and scans. Deterministic
arithmetic then decides whether to believe it. When the arithmetic disagrees, the
specific quantified failures are fed back to the model for a bounded repair
attempt — and a second deterministic check watches for the repair *satisfying the
arithmetic* instead of re-reading the document.

The LLM extracts. Arithmetic judges. Nothing about that ordering is negotiable.

---

## Why per-field accuracy is the wrong number

Vision LLMs read invoice fields at roughly 90–96% accuracy. That sounds usable
and mostly isn't, for two reasons:

- **The unit is wrong.** An invoice with one wrong field books incorrectly. What
  matters is *document* accuracy — every field right. Ten fields at 95% each is
  about 60% of documents fully correct.
- **The errors are silent.** Nothing tells you *which* documents are wrong until
  reconciliation, months later.

## The observation the project is built on

An invoice is a self-checking document:

```
Σ line item amounts   = subtotal
subtotal + tax        = total
quantity × unit price = line amount
```

So a large fraction of extraction errors are detectable with plain arithmetic —
no second model, no confidence hand-waving. And when a check fails it doesn't
just say *something is wrong*, it says **which fields disagree and by how much**:

```
Line items sum to 1,140.00 but subtotal reads 1,410.00
(difference 270.00) — possible digit transposition.
```

That is a precise enough signal to act on. Which is what makes the agent
possible.

## Architecture

```
 PDF / image ──▶ 1. INGESTION ──▶ page images @175 DPI
                       │
   ┌═══════════════════▼═══════════════════════════════════════┐
   ║  EXTRACTION AGENT — bounded loop, max 3 iterations         ║
   ║                                                            ║
   ║   2. EXTRACTOR ─── vision call, schema-constrained         ║
   ║        │           tool: crop_region (re-read at 3× DPI)   ║
   ║        ▼                                                   ║
   ║   3. VALIDATOR ─── V1–V7. DETERMINISTIC. No LLM.           ║
   ║        │                                                   ║
   ║        ├── no ERROR ──────────────────────────────┐        ║
   ║        │                                          │        ║
   ║        └── ERROR ──▶ 4. REPAIR ──▶ 4.9 FIAT DETECTOR       ║
   ║                      feed back      only aggregates moved  ║
   ║                      violations     onto implied values?   ║
   ║                          │          → WARNING              ║
   ║                          └──────── loop ──────────┘        ║
   ╚═══════════════════════════════════╪════════════════════════╝
                                       ▼
                            5. ROUTER ──▶ AUTO_ACCEPT / REVIEW
                                       ▼
                            6. EVAL HARNESS — A/B + ablation
```

The validator does double duty: it is both the routing gate and the agent's
feedback signal. It stays a **pure function** — no I/O, no network, no clock, no
instance state. Batch duplicate state and the current date are passed in as
arguments, so the same record always validates the same way.

## The failure mode this project is actually about

A repair loop optimising against a verifier can learn to **satisfy the verifier
instead of reading the document.**

Told that line items sum to 1,050 while the subtotal reads 1,140, the cheapest
"fix" is to overwrite the subtotal. Arithmetic reconciles, validation passes, the
invoice **auto-accepts** — and it is wrong. A caught failure has become a silent
one, which is precisely the problem the project exists to solve.

Interestingly, cheating takes *two* coordinated edits, not one. Rewriting only
the subtotal clears V1 but breaks V3 — the three arithmetic checks interlock. The
model has to move both `subtotal` and `total` to get away with it.

**Three guards, weakest to strongest:**

| Guard | Mechanism | Why ranked here |
|---|---|---|
| FR-4.5 | Repair prompt forbids adjusting a field to force reconciliation | An instruction. The model can ignore it. |
| **FR-4.9** | **Deterministic fiat detector** | Cannot be talked out of firing. Needs **no ground truth**, so it works in production. |
| FR-9.4 | `false-repair rate`, `suspect-fiat rate`, `fiat leakage` | Measures what got through the first two. |

The detector fires when **only aggregate fields changed** *and* **each changed
aggregate landed exactly on the value implied by the fields that didn't change**.

It **deliberately produces false positives.** A genuinely misread subtotal,
correctly fixed on retry, is indistinguishable at runtime from a fiat repair —
telling them apart requires ground truth, which production doesn't have. So it
errs toward flagging: a wasted human review costs less than an auto-accepted
wrong invoice. The eval measures how often that trade is paid.

---

## Quickstart

Everything runs in a container — the project needs WeasyPrint's native
Pango/Cairo libraries, and this avoids a system-Python dependency entirely.

```bash
cp .env.example .env          # add your OPENAI_API_KEY
docker compose build app

# Generate the synthetic dataset: randomized invoices + purpose-built hard cases
docker compose run --rm app python -m invoiceaudit generate-dataset

# Extract, validate, repair, route
docker compose run --rm app python -m invoiceaudit run dataset/documents/

# Single-pass baseline — same code path, iteration budget zero
docker compose run --rm app python -m invoiceaudit run dataset/documents/ --no-repair

# A/B evaluation → eval/report.md
docker compose run --rm app python -m invoiceaudit eval

# Tests
docker compose run --rm app pytest -m "not integration"
```

Outputs land in `output/accepted/` (clean records, ERP-ready), `output/review/`
(full result plus the repair trace and source image), and
`output/run_summary.json`.

## Web UI

![invoice list](docs/screenshots/list.png)
![invoice detail with audit trail](docs/screenshots/detail.png)

A FastAPI backend + React frontend wrap the same pipeline — upload an invoice
in the browser, watch the decision land, and inspect the full audit trail
(violations, repair iterations, tool calls, the model's own account of each
fix) beside the page image. The API is a *caller* of the pipeline, exactly
like the CLI: no business logic lives in it, and money crosses the wire as
Decimal-serialized strings, never JSON numbers.

```bash
# backend (host Python via uv; port 8043)
uv run python -m invoiceaudit serve

# demo mode — scripted extractor, no API key, zero spend
INVOICEAUDIT_STUB_EXTRACTOR=1 uv run python -m invoiceaudit serve

# frontend dev (from frontend/; proxies /api to :8043)
npm install && npm run dev

# production-ish: build once, FastAPI serves the bundle itself
npm run build && cd .. && uv run python -m invoiceaudit serve

# end-to-end test — spins up its own stub-mode server, uploads through the
# real browser, asserts decision, audit trail, and duplicate detection
npx playwright test
```

The upload form has an agentic / single-pass toggle (FR-4.7: the same code
path with the iteration budget zeroed), so the A/B comparison is visible
interactively, not just in the eval report.

## Results — and why they don't prove the thing the project is about

Full detail in [`eval/report.md`](eval/report.md); machine-readable figures in
`eval/metrics.json`. Both are generated, not hand-written.

**32 synthetic documents · `gpt-5.6-luna` · $0.14 for all three arms**

| Metric | Single-pass | Agentic | Delta |
|---|---|---|---|
| Field accuracy | 100.0% | 100.0% | +0.0pp |
| Document accuracy | 100.0% | 100.0% | +0.0pp |
| Auto-accept precision | 100.0% | 100.0% | +0.0pp |
| Auto-accept rate | 53.1% | 53.1% | +0.0pp |
| Catch rate | n/a (0 wrong) | n/a (0 wrong) | n/a |
| Cost | $0.043 | $0.052 | +$0.009 |

**The model extracted all 32 documents perfectly.** Which means:

- **The repair loop repaired nothing.** Two documents did fail a first-pass
  check — but those failures are in the *documents*, not the extraction:
  `hard_transposed_subtotal` prints a subtotal that genuinely doesn't match its
  line items, and `hard_tax_total_swap` prints tax and total in each other's
  slots. A correct extraction fires V1 (and V3/V4) every time, so re-reading
  produced the same answer and the loop halted on no-progress. Exactly the right
  behaviour, and it repairs nothing.
- **The FR-4.9 fiat detector never fired**, because no repair ever changed a
  field. Its logic has 100% branch coverage in unit tests; this run says nothing
  about how often it is *needed*.
- **`repair yield`, `true/false-repair rate` and `fiat leakage` are all
  undefined.** So is `catch rate` — no denominator.

So the honest summary: **the harness is built and verified; the dataset cannot
exercise it.** The A/B table is real but vacuous — both arms are identical
because there was nothing for the agentic arm to do differently. The M4 criteria
technically pass, on zero evidence. The report says this itself, in a warning
box above the table, rather than letting a reader mistake it for a result.

Synthetic invoices rendered from HTML are a near-perfect OCR target, and the
FR-8.2 degradation (±2°, JPEG 65, mild noise) is not enough to break a current
vision model. What would produce real signal: **real-world scans**, heavier
degradation, or a deliberately weaker extractor.

Two secondary findings worth recording:

- **The crop tool does get used** — 6 calls across 3 documents in the agentic
  arm, 4 across 2 with a smaller budget. So O-4 is partly answered: the model
  will reach for `crop_region` unprompted. Whether its coordinates are *accurate*
  is still unmeasured, since nothing depended on them here.
- **Review rate is 47% despite 100% accuracy.** Almost none of that is
  extraction quality. Degraded copies share an invoice number with the original
  they were made from, so V7 flags all eight as duplicate submissions — correct
  behaviour, and an artefact of how the dataset is built rather than a signal
  about the model. The rest is materiality (`hard_high_value`) and the two
  internally-inconsistent documents.

### The M4 verdict

The report states its own verdict on two criteria:

1. the agentic path must not reduce **auto-accept precision** below the
   single-pass baseline;
2. it must not hold precision by **refusing to accept anything** — an
   accept-rate drop beyond 10 percentage points is a reportable finding.

A negative result on either is a valid outcome and is reported as one, not
buried.

Two reporting rules worth knowing about:

- **Auto-accept precision reads `n/a (0 accepted)`, never 100%, when nothing was
  accepted.** A run that accepted zero documents has produced no evidence, not
  perfect precision.
- **`fiat leakage` is reported alongside `suspect-fiat rate`**, because precision
  without recall says nothing. A detector that fires once correctly and misses
  everything else scores 100% precision.

## Stack

Python 3.12 · Pydantic v2 · OpenAI `gpt-5.6-luna` (Responses API, schema-constrained
output) · `pypdfium2` · WeasyPrint + Jinja2 · `rapidfuzz` · `typer` · `pytest` ·
Docker Compose + devcontainer.

**No agent framework.** The loop is a hand-rolled bounded `for` — roughly 25
lines. LangGraph would be *more* code for a linear loop with one conditional
exit, would fight the trace schema, would make the zero-network loop tests harder
to write, and would put an API-churn dependency in a portfolio repo. Knowing when
not to reach for an orchestrator is the point. An architecture test enforces this.

**No LLM-as-judge.** A model verifying the model reintroduces correlated errors
and destroys the whole claim. Also enforced by an architecture test.

---

## Honest limitations

**The dataset is entirely synthetic.** Zero real-world invoices. Every document
was generated by `dataset/generate.py`, which means every label is exact — but
also that the numbers below describe performance on documents this project made
for itself. Synthetic invoices, however degraded, are cleaner than the worst real
scans. This is the single largest caveat on any figure in the report.

**The repair loop can satisfy the verifier without reading the source.**
Arithmetic consistency is necessary but not sufficient for correctness. Three
guards apply; none eliminates it.

**The fiat detector catches one specific pattern, not gaming in general.** It
fires only when *nothing but* aggregates changed. A repair that alters a
line-item amount **and** the subtotal together — arriving at a mutually
consistent but wrong pair — never trips condition (a). `fiat leakage` measures
that blind spot rather than assuming it away.

**The detector produces false positives by design.** A legitimate aggregate
correction is flagged. That's the intended trade, and it means the accept rate
drops for reasons unrelated to extraction quality.

**Arithmetic cannot catch a consistent-but-wrong extraction** — every field read
from the wrong region yet mutually reconciling. This predates the agent and
matters *more* with it, because the repair loop actively pushes records toward
internal consistency.

**The model ignores explicit formatting instructions.** The system prompt says
*"digits only, write 1140.00, not $1,140.00"*. The first live response returned
`subtotal='$1,410.00'`. A naive `Decimal(raw)` would have crashed on call one.
The money parser is defensive for this reason — and it's a concrete example of
why the trust-nothing posture isn't paranoia.

**`temperature` is not supported by this model** (`400 invalid_request_error`),
so run-to-run determinism isn't available. Reproducibility is pinned to the
served model snapshot plus the recorded configuration, which the spec's "or
provider minimum" clause permits.

**Crop-tool targeting is unforced.** Nothing makes the model choose sensible
coordinates. The ablation arm exists so its contribution is measured rather than
assumed.

**Model self-reported confidence is weakly calibrated.** It is a routing
heuristic, not a statistical guarantee. A repair iteration cannot launder a
low-confidence unchanged field past the threshold — the lowest observed
confidence governs — but the underlying scores remain the model's own opinion.

**The iteration and token ceilings are engineering heuristics**, not principled
stopping rules. A document needing four attempts is abandoned at three.
No-progress detection is a shallow field comparison; a loop oscillating between
two wrong answers burns its full budget.

**Vendor matching is fuzzy** (ratio ≥ 0.9) and may miscount near-duplicates in
V7.

**Single-separator amount parsing is ambiguous.** `1.234` could be a US
three-decimal value or EU grouping for 1234. Resolved toward the US reading
because the prompt asks for `.` as the decimal separator; an EU-grouped `1.234`
will parse as 1.234.

## Future work

Conformal prediction / calibrated confidence in place of self-reported scores;
real-world invoice sourcing; a second provider for a cross-model comparison; a
frontend, deliberately deferred until the eval numbers justified one.

## Licence

MIT.
