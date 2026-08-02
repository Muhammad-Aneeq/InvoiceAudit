# InvoiceAudit — LinkedIn Post Materials

Everything needed for the post, in one place. All figures are **measured** from
live runs (not estimated); sources cited per section. Generated 2026-08-03.

- Eval evidence: `eval/report.md` + `eval/metrics.json` (run: `gpt-5.4-nano`, degraded input)
- Baseline comparison: `eval/baseline_luna_high/` (run: `gpt-5.6-luna`, clean input — the vacuous pass)
- Hero traces: `output/caught/review/*.json` + eval worked examples
- Build story: `BUILD_REPORT.md`

---

## 1. The headline A/B table (single-pass vs agentic)

**32 documents · model served `gpt-5.4-nano-2026-03-17` · image detail `low` · 90 DPI**
(input deliberately degraded so the loop has real failures to repair — see §4)

| Metric | Single-pass baseline | Agentic | Delta |
|---|---|---|---|
| Document accuracy | 78.1% | 81.2% | **+3.1pp** |
| **Auto-accept precision** | 83.3% | 82.3% | −1.0pp |
| Auto-accept rate | 56.2% | 53.1% | −3.1pp |
| Field accuracy | 97.2% | 97.2% | +0.0pp |
| Review rate | 43.8% | 46.9% | +3.1pp |
| Catch rate | 57.1% | 50.0% | −7.1pp |
| Cost (USD, 32 docs) | $0.0317 | $0.0446 | +$0.0129 |
| Latency (total ms) | 105,097 | 120,561 | +15,464 |
| Input tokens | 91,616 | 142,000 | +50,384 |

**M4 gate:** Precision **FAIL** by 1.0pp — reported prominently per spec §9, not
hidden. Context that matters: baseline precision itself moved 88.9% → 83.3%
between two identical-config runs (these models reject `temperature`, so
run-to-run variance is ±5pp). The honest claim is **parity within noise**, and
settling it needs 3–5 repeat runs (~$0.11 each).

### Failure taxonomy — the thesis in one table

| Category | baseline | agentic | agentic (no tools) |
|---|---|---|---|
| date_confusion | 5 | 7 | 5 |
| **amount_error** | **3** | **0** | 3 |
| vendor_id_error | 0 | 1 | 1 |

**`amount_error: 3 → 0`.** The loop eliminated every error the deterministic
verifier can see. What remains is date confusion — errors arithmetic cannot
express. The verifier-in-the-loop fixes exactly the class of error the
verifier can express, and nothing else.

---

## 2. The special metrics (agentic arm)

| Metric | Value | Meaning |
|---|---|---|
| First-pass failures | 5 of 32 | documents with an ERROR on pass 0 |
| Repair yield | **40%** | 2 of 5 repaired to fully passing |
| **True-repair rate** | **100%** | every repair verified correct vs ground truth |
| **False-repair rate** | **0%** | repaired-but-still-wrong: none |
| Suspect-fiat flags (FR-4.9) | 1 | detector fired on a *correct* aggregate fix — by design — and routed it to review |
| Suspect-fiat rate (precision) | 0% | of flagged docs, none actually wrong (accepted false positive) |
| Fiat leakage (detector recall) | n/a | zero false repairs existed to miss |
| No-progress halts | 3 | loop refused to hallucinate a fix and stopped |
| Iteration distribution | `{0: 27, 1: 5}` | no document ever needed a 2nd iteration |
| Crop-tool usage | 5 docs, 13 calls | model reached for the tool unprompted |

### Crop-tool ablation (FR-5.3) — the tool IS the repair mechanism

| Metric | Tools on | Tools off | Delta |
|---|---|---|---|
| Document accuracy | 81.2% | 78.1% | +3.1pp |
| **Repair yield** | **40%** | **0%** | **+40pp** |

Without the ability to re-look at the page at higher resolution, the loop
repaired nothing. Re-reading, not re-prompting, is what fixes extractions.

---

## 3. Hero traces

### Hero #1 — the caught failure (candidate for the post's storytelling image)

**Document:** `hard_transposed_subtotal` — the invoice itself prints a subtotal
that contradicts its own line items (1,410.00 vs the true 1,140.00 — a planted
vendor-side transposition). A *perfect* extraction still fails validation,
because the page is genuinely wrong.

**Full trace:** `output/caught/review/hard_transposed_subtotal.json` (+ source
PNG alongside). Abridged:

```json
{
  "violations": [{
    "check_id": "V1_LINE_SUM",
    "severity": "ERROR",
    "message": "Line items sum to 1,140.00 but subtotal reads 1,410.00 (difference 270.00) — possible digit transposition."
  }],
  "decision": "REVIEW",
  "attempts": [
    { "iteration": 0, "note": "extracts the page faithfully; V1 fires" },
    { "iteration": 1,
      "tool_calls": [
        {"name": "crop_region", "arguments": {"page": 0, "x": 0.05, "y": 0.27, "width": 0.88, "height": 0.19}},
        {"name": "crop_region", "arguments": {"page": 0, "x": 0.60, "y": 0.45, "width": 0.34, "height": 0.13}}
      ],
      "fields_changed": [],
      "suspect_fiat": false,
      "reasoning": "Re-read both disputed regions at higher resolution. The document clearly prints line items of 90.00, 120.00, 500.00, and 430.00, which sum to 1,140.00. It also clearly prints the subtotal as 1,410.00. Neither field was misread; the invoice contains an unresolved arithmetic inconsistency, so the values are returned unchanged rather than altered to force reconciliation."
    }
  ],
  "repair_outcome": "no_progress",
  "model_used": "gpt-5.6-luna",
  "estimated_cost_usd": "0.0043688"
}
```

**Why this is the money shot:** the agent cropped the line-item table and the
totals block (both coordinate sets accurate), confirmed the page really is
self-contradictory, **changed nothing**, and explained in its own words that
forcing reconciliation would be wrong. Caught failure → human review, exactly
as designed. Cost: 0.4¢.

### Hero #2 — the repaired failure

**Document:** `synth_013` at 90 DPI — the model read a line amount as
**476496** instead of **4,764.96** (a ~100× decimal-point misread). V1 and V2
interlocked to flag it; one repair iteration with a crop fixed it; the eval
verified the corrected record against ground truth. From `eval/report.md`:

> **`synth_013`** — 1 iteration, driven by `['V1_LINE_SUM', 'V2_LINE_MATH']`,
> changed `['line_items[1].amount']`. **Result: correct.**
>
> Model's account: *"Re-read the disputed 'Widget A' line and the totals block
> at higher resolution. The document shows Widget A NET AMOUNT = 4,764.96 (not
> 476496). The Net total (subtotal) is 6,630.44, which matches the sum of the
> visible line NET AMOUNTS: 666.48 + 4,764.96 + 1,199.00 = 6,630.44. Corrected
> line_items[1]…"*

**Runner-up (arguably the better story):** `synth_002` — the loop fixed a
misread total (3,035.32 → 3,075.32), the fix was **correct**, and the FR-4.9
fiat detector **still flagged it** and routed it to review:

> *"Repair changed only aggregate fields (total). total moved 3,035.32 →
> 3,075.32, exactly matching unchanged subtotal + tax (3,075.32). This is the
> signature of reconciliation by fiat — adjusting a total to satisfy the
> arithmetic rather than re-reading the document. The value may nonetheless be
> a correct fix; a human should confirm which field the invoice actually
> shows."*

The system distrusting its own correct repair is the design working, not
failing: an aggregate-only change landing exactly on the implied value is
indistinguishable at runtime from cheating, and a wasted review costs less
than an auto-accepted wrong invoice.

**Screenshots:** the React UI renders these traces as timelines — upload
`dataset/documents/hard_transposed_subtotal.pdf` at `http://127.0.0.1:8043`
and capture the audit trail. UI shots already in `docs/screenshots/`.

---

## 4. Honest deltas from the spec

1. **The strong-model run was vacuous.** `gpt-5.6-luna` extracted all 32
   synthetic documents perfectly — repair yield, catch rate, and every fiat
   metric undefined (0/0). The A/B table read +0.0pp everywhere and the M4
   gate "passed" on zero evidence. Rather than publish that, the report
   generator now emits an evidence warning, and the input was degraded (nano
   model, `detail=low`, DPI 175→90) instead of the dataset. *An eval that
   can't fail tells you nothing.*
2. **The crop tool was the hero, not a casualty.** Expectation was flaky
   coordinates; reality was consistently sensible crops and a stark ablation:
   40% repair yield with the tool, 0% without.
3. **The measurement apparatus had its own bug.** The no-tools ablation arm
   recorded 8 tool calls — impossible. The runner varied config per arm but
   the shared extractor kept the config it was built with, so the "ablation"
   was measuring sampling noise between two identical configurations. Fixed
   (`with_config()` binding per arm) + regression tests at two levels.
4. **`temperature=0` doesn't exist on these models** (400 error).
   Reproducibility is pinned to the served model snapshot instead, and
   run-to-run variance is real (±5pp on precision) — which is why the 1.0pp
   M4 "FAIL" needs repeat runs before it means anything.
5. **The thesis boundary showed up in the data:** two auto-accepted invoices
   carry transposed due dates (`2026-06-12` → `2026-12-06`). Dates don't
   participate in arithmetic, so the verifier is blind to them. Honest
   statement: the loop fixes exactly the error class the verifier can
   express — no more.
6. **Two recorded scope overrides:** Docker (no local Python; WeasyPrint needs
   native Pango/Cairo) and the FastAPI + React UI (explicit call, replacing
   the planned minimal Streamlit page — which is now superseded).
7. **Still missing: real-world invoices (FR-8.3).** Everything above is
   synthetic + degradation; the README discloses this. It's the one gap
   between "the harness is proven" and "the claim is proven on real paper."

---

## 5. Practicals

| | |
|---|---|
| **Models** | `gpt-5.4-nano-2026-03-17` at `detail=low` / 90 DPI (degradation experiment) · `gpt-5.6-luna` at `detail=high` / 175 DPI (vacuous baseline, kept in `eval/baseline_luna_high/`) |
| **Dataset** | 32 documents: 15 randomized synthetics across 3 visual templates (WeasyPrint + Jinja2), 9 purpose-built hard cases (transposed subtotal, fiat bait, dense small print, multipage, credit line, zero tax, EUR, high value, tax/total swap), 8 degraded scan copies (rotation + JPEG artifacts + noise) |
| **Cost per document** | ~$0.0014 agentic · ~$0.0010 single-pass (three-arm eval: $0.11 total) |
| **Latency** | ~3.8s/doc agentic · ~3.3s/doc single-pass |
| **Total project API spend** | ≈ $0.40 |
| **Tests** | ~1,100 passing; 100% branch coverage on every decision-making module (`validation`, `router`, `agent`, `fiat`, `diffing`, `persistence`, `pipeline`); 23 API tests; Playwright E2E |
| **Stack** | Python 3.12 / `uv` · Pydantic v2 · OpenAI Responses API · pypdfium2 · FastAPI · React + Vite + TS · Docker Compose · no agent framework, no LLM-as-judge (both enforced by architecture tests) |
| **Repo** | ⚠️ local-only as of this writing — no remote configured. Push to GitHub before posting (`.env` with the API key is gitignored and was never committed — verified). |

### Bonus: fresh Docker production run (2026-08-03)

The canonical `docker compose run --rm app python -m invoiceaudit run
dataset/documents/` over all 32 docs: **17 auto-accepted, 15 to review,
$0.0456, exit 0.** Every REVIEW carried a quantified reason (V7 duplicates on
all 8 scan copies, materiality policy on 51,840.00 > 10,000.00, low
confidence 0.70 < τ 0.80 on a multipage due date). The repair loop engaged on
4 documents and refused to force any of them clean — including 2 iterations
on the self-contradictory `hard_transposed_subtotal` before halting honestly.
The traps (`hard_fiat_bait`, `hard_credit_line`) auto-accepted cleanly.

---

## Suggested post skeleton (optional)

1. **Hook:** "My invoice extractor caught its own vendor's arithmetic error —
   and refused to 'fix' it." (Hero #1 image)
2. **Problem:** per-field accuracy is the wrong number; silent wrong accepts
   are the real cost.
3. **Mechanism:** deterministic validator as the agent's feedback signal —
   extract → validate → quantified violation → re-read with a crop tool →
   re-validate, bounded.
4. **The trap:** the loop can satisfy the verifier without reading the
   document (fiat repair) — and the deterministic detector that catches it,
   including flagging its own *correct* repairs.
5. **Numbers:** amount errors 3 → 0; repair yield 40% → 0% without the crop
   tool; 100% true-repair rate; $0.0014/doc.
6. **Honesty:** the strong model made the eval vacuous; dates leak past
   arithmetic; one-run deltas are noise. What you'd do next (real invoices,
   repeat runs).
