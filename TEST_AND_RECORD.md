# TEST_AND_RECORD.md

Hands-on test and recording plan. Everything here is UI-driven except one
allowed terminal step (the eval run) and the backend startup commands.

Verified against the code on 2026-09-11. Line refs are real — check them
yourself where it matters.

---

## READ THIS FIRST — why the config is the degraded one

**Nothing to change. `config.toml` is already set correctly for this session:**

```toml
name = "gpt-5.4-nano"   image_detail = "low"   dpi = 90
```

That looks like a downgrade. It is deliberate, and it is the only configuration
in which your demo exists.

`InvoiceAudit_Launch_Pack.md` §4.3, the money scene, narrates:

> "First pass: the model actually misreads the subtotal slightly — and the
> arithmetic catches it… The agent zooms into the page… re-reads it, and fixes
> its own misread."

That only happens on the degraded config. Measured both ways on the **same
document** (`hard_transposed_subtotal.pdf`), live, today:

| Config | What the repair loop did |
|---|---|
| `gpt-5.6-luna` / high / 175 DPI | Read it perfectly on pass 0. **Zero** field changes, `no_progress`, nothing to repair or zoom into. |
| `gpt-5.4-nano` / low / 90 DPI ← **current** | Misread `1410.80` → V1+V3 fire → 3 crops → corrects to `1410.00`, **V3 clears** → 2 more crops → refuses to touch the rest → `no_progress`. |

Put bluntly: **luna makes the product look good and the agent look pointless.**
The repair loop only visibly earns its place on the degraded config, which is
itself the project's most interesting finding — the loop's value is a function
of how good your extractor is, and you measured where the crossover sits.

**If you want the full-fidelity story too**, switch `config.toml` to
`gpt-5.6-luna` / `high` / `175` and `output_per_mtok = "1.20"` afterwards and
re-shoot §C.2 only, as a "and at full fidelity it's simply correct" coda. Two
assertions in `tests/test_config.py:56-66` pin the committed values, so they'd
need to move with it. **Nano is the session you cannot skip — do it first.**

Everywhere below, where luna would change the expected result, it says so.

---

## A. Orientation

**What it is:** an invoice extraction agent that is not allowed to trust itself —
a vision LLM reads the invoice, then plain deterministic arithmetic decides
whether to believe it, and anything doubtful goes to a human instead of being
silently booked.

### The core loop in 5 steps

1. **Ingest** — every PDF page is rendered to a PNG (`ingestion.py`). No OCR
   anywhere; the model sees pixels.
2. **Extract** — one vision call, schema-constrained via the OpenAI Responses
   API (`responses.parse(text_format=ExtractedInvoice)`). Money crosses the
   boundary as **strings**, never JSON numbers. The model has one tool:
   `crop_region`, which re-renders a region from the PDF source at **3× DPI**.
3. **Validate** — seven checks V1–V7, pure function, **zero LLM calls, zero
   I/O** (`validation.py`). This is the oracle.
4. **Repair (bounded)** — any ERROR violation? Feed the quantified message back
   with the page images, re-extract, re-validate. Bounded by max 3 iterations,
   a 60k token budget, 5 tool calls, and no-progress detection (`agent.py`).
   After each iteration a second deterministic detector (`fiat.py`) checks
   whether the "repair" just moved aggregates onto their implied values.
5. **Route** — ordered: ERROR → confidence < 0.80 → total > 10,000 → WARNING-only
   policy → else `AUTO_ACCEPT` (`router.py:79-168`). Every REVIEW carries a
   reason naming the field or policy.

### Everything MOCKED or STUBBED

I grepped the whole of `src/` for stub/fake/mock/TODO/FIXME. **There is exactly
one mock in the shipped code**, and it is env-gated. That is unusually clean —
don't undersell it.

| What | Where | Off-switch |
|---|---|---|
| **Demo stub extractor** — returns the canonical Northwind record on *every* call | `src/invoiceaudit/api/app.py:52-87`, activated at `app.py:129-130` | **Do not set `INVOICEAUDIT_STUB_EXTRACTOR`.** Unset it entirely. |
| `StubExtractor` class (scripted outcomes, no network) | `src/invoiceaudit/extract/base.py:85-165` | Only reachable via the env var above or by direct injection in tests. Never used by `serve` unless the var is set. |
| Playwright E2E — **always** runs stub mode | `frontend/playwright.config.ts:16` (`env: { INVOICEAUDIT_STUB_EXTRACTOR: '1' }`) | None. By design. Means the E2E suite proves transport + pipeline + validator + router, and proves **nothing** about the model. |
| Offline unit suite (~1,090 tests) fakes the provider at the `VisionExtractor` seam | throughout `tests/` | `uv run pytest -m integration` is the only test that hits the real API. |

**What that means for you:** the stub is the *only* thing standing between you
and real calls, and it is off by default. If you start the server with a plain
`uv run python -m invoiceaudit serve` and your `.env` has a key, every upload is
a real billed vision call.

**Not mocked but unverified:** `review_ui/app.py` (the Streamlit page).
`BUILD_REPORT.md` honest gap #3 says outright: *"It parses; I never got it
serving."* **Do not open it on camera.** The React UI is the demo surface.

**No synthetic-data banner exists in the UI.** I grepped
`frontend/src` + `frontend/index.html` for synthetic/demo/banner/disclaimer —
zero hits. So you cannot satisfy the "synthetic-data banner in frame"
requirement from the UI as built. Your options, in order of honesty:
1. Say it out loud in the voiceover (the Launch Pack script already does).
2. Let the filenames carry it — `synth_006.pdf`, `hard_transposed_subtotal.pdf`
   are visibly not real vendor invoices, and the filename is in the table and
   the detail `<h1>`.
3. Add a caption/lower-third in the edit.

Don't fake a banner for the shot.

---

## B. Setup checklist

### B.1 Start everything

Run each from the repo root, in order.

**1. Confirm the key is present** (`.env` is gitignored, `OPENAI_API_KEY` only):

```bash
uv run python -c "from invoiceaudit.config import load_api_key; k=load_api_key(); print('key loaded, length', len(k))"
```
Expect: `key loaded, length 164` (or similar). If it raises, fix `.env` before
going further.

**2. Build the frontend** — the API serves `frontend/dist`, so a stale or
missing build means no UI at all:

```bash
cd frontend
npm run build
cd ..
```
Expect: `vite build` output ending in `✓ built in …`, and `dist/index.html`
written. If `frontend/dist` is absent, `create_app` skips the mount entirely
(`app.py:269`) and `/` returns 404 with no error message telling you why.

**3. Start the server — REAL MODE:**

```bash
uv run python -m invoiceaudit serve
```
Expect: `Uvicorn running on http://127.0.0.1:8043`. Leave this running.
(Port 8043, not 8000 — 8000 is occupied on this machine.)

**4. Open the UI:** `http://127.0.0.1:8043/`

### B.2 REAL-LLM-ONLY SESSION — kill every mock

There is only one switch, but verify it three ways.

| Mock | Off-switch |
|---|---|
| `_demo_stub` scripted extractor | Do **not** set `INVOICEAUDIT_STUB_EXTRACTOR`. Checked at `app.py:129` for exactly `"1"`. |
| Anything else | Nothing else to disable. |

**Clear it explicitly** in case an earlier E2E run left it in your shell:

```bash
# bash
unset INVOICEAUDIT_STUB_EXTRACTOR && echo "cleared: [${INVOICEAUDIT_STUB_EXTRACTOR}]"
```
```powershell
# PowerShell
Remove-Item Env:INVOICEAUDIT_STUB_EXTRACTOR -ErrorAction SilentlyContinue; "cleared"
```

**Verification step 1 — the health endpoint (do this before uploading anything).**
Open `http://127.0.0.1:8043/api/health` in a browser tab:

```json
{"status":"ok","model":"gpt-5.4-nano","stub_extractor":false}
```
**`"stub_extractor": false` is the gate.** If it says `true`, stop — your
session would be fake.

**Verification step 2 — the sidebar, permanently on screen.** `App.tsx:39-64`
renders a config card in the sidebar footer showing the live **model name,
detail, dpi, max iter, τ**. It is in frame in *every* shot you record. That is
your on-camera proof of configuration.

**Verification step 3 — the served model string, per document.** At the bottom
of any completed detail page, `DetailPage.tsx:285-292` renders
`result.model_used || 'stub'`. Real calls show the **dated served model**, e.g.
`gpt-5.4-nano-2026-03-17`. The stub shows literally `stub-model`. Make sure this
footer is visible in at least one recorded shot.

**Verification step 4 — variance.** Upload the *same* document twice in agentic
mode. Real calls differ in token counts and latency between runs; the stub
returns identical numbers every time (fixed 1,000 in / 200 out).

### B.3 Cost

Measured on nano, not estimated. Two reference points from real runs:

- **Average document:** $0.00139 (the archived 32-document agentic arm,
  $0.04461 / 32).
- **A repair-heavy document:** `hard_transposed_subtotal.pdf` cost **$0.00725**
  on a live run today — 3 iterations and 5 crop calls. ~5× the average, because
  every crop is another round trip carrying another image.

| Activity | Cost |
|---|---|
| Seeding 12 documents (§B.4) | ~$0.03 |
| The full test script §C (~20 uploads incl. retries) | ~$0.05 |
| The eval run, 3 arms × 32 docs (§C.9) | **$0.11** (measured: $0.0317 + $0.0446 + $0.0345) |
| Re-takes, slack | ~$0.05 |
| **Whole session** | **well under $0.50** |

Cost is not a constraint here. Re-shoot freely.

### B.4 Seed impressive demo data

**There is no seed command, and there cannot be one.** The job store is
**in-memory** (`api/store.py:46-53`) — a dict plus an insertion-order list,
created fresh per `create_app`. Nothing is persisted.

Two consequences you must plan around:

- **Seeding = uploading through the UI.** That is fine; it's also real footage.
- **DO NOT RESTART THE SERVER after seeding.** A restart wipes every row *and*
  the V7 duplicate `seen` set (`store.py:53`). If you restart, you re-seed.

**The seed set.** Go to **Upload**, leave the mode on **Agentic**, click the
dropzone, and multi-select these 12 files from `dataset/documents/` in one go
(the file input is `multiple`, `UploadPage.tsx:107`):

```
synth_006.pdf              synth_002.pdf              synth_011.pdf
synth_012.pdf              hard_zero_tax.pdf          hard_credit_line.pdf
hard_non_usd_eur.pdf       hard_fiat_bait.pdf         hard_high_value.pdf
hard_multipage.pdf         hard_tax_total_swap.pdf    hard_transposed_subtotal.pdf
```

Why this mix — it produces a **varied, alive** board rather than a wall of green:

| Expected | Documents | Why |
|---|---|---|
| AUTO-ACCEPT | synth_006, synth_002, synth_011, synth_012, hard_zero_tax, hard_credit_line, hard_non_usd_eur, hard_fiat_bait | all internally consistent and under the 10,000 materiality threshold |
| REVIEW (policy) | hard_high_value (51,840.00), hard_multipage (17,655.00) | both over materiality |
| REVIEW (arithmetic) | hard_tax_total_swap (V3+V4), hard_transposed_subtotal (V1) | the page's own math is wrong |

That's roughly 8 accepted / 4 review, three currencies (USD/EUR/GBP), line
counts from 1 to 40, and both review causes represented.

**The four REVIEW rows are deterministic** — two on materiality (pure `Decimal`
comparison) and two on the documents' own broken arithmetic. **The eight
AUTO-ACCEPT rows are not**: at nano's 53% accept rate, expect 1–3 of them to
land in REVIEW instead with a V1/V3 violation. That still looks alive — it just
shifts the balance amber. If you end up with fewer than 5 green rows, upload
`synth_012.pdf`, `synth_005.pdf` and `synth_008.pdf` (2–4 line items each, low
misread risk) to top it back up.

Multi-file upload navigates to `/` (`UploadPage.tsx:28`), where rows appear as
`queued` → `processing` → decided. Under nano expect **~1.5–4 minutes** for all
12; each is a real call and `hard_multipage` is 40 lines across pages.

**Polling gotcha:** the list auto-refreshes every 1,500 ms **only while at least
one row is queued or processing** (`ListPage.tsx:53-55`), and the effect has `[]`
deps so it never restarts. Once everything settles, polling stops. If you upload
from a second tab, the first tab will look frozen — **press F5**. Not a bug,
but it will confuse you on camera.

### B.5 Browser prep (before recording)

- **One clean Chrome window.** No other tabs visible, no bookmarks bar, no
  extension icons if avoidable.
- **Notifications off** — Windows: Settings → System → Notifications → off, or
  Focus Assist on. A Slack toast mid-money-shot means a re-shoot.
- **Zoom 100–125%.** The audit trail carries small mono text (token counts, tool
  args, `check_id` codes). 125% is safer; below 100% the trail is unreadable on
  a phone. Ctrl+0 resets, Ctrl+Plus steps up.
- **Hide the URL if you like** but `127.0.0.1:8043` reads as "runs locally,"
  which is fine and honest.
- **Seed data loaded first** (§B.4), server **not** restarted since.
- **Light/dark:** the app ships one theme; don't fight it.

### B.6 ⏺ START THE SCREEN RECORDER NOW

**Before the first test.** Raw footage is reusable and re-shooting a lucky LLM
run is sometimes impossible — the nano misread in §D-1 is stochastic. Record the
whole testing session at full resolution and cut later. Disk is cheaper than
another take.

---

## C. The test script

Work through in order. Fill in the RESULT boxes as you go.

---

### Flow 1 — The happy path

#### C.1 Empty state

**WHAT:** With a freshly started server and nothing uploaded, open
`http://127.0.0.1:8043/`.

**EXPECT:** The Invoices page with an empty-state card: a document icon,
heading **"Nothing processed yet"**, the line "Upload an invoice and watch the
pipeline extract, verify, and decide.", and a primary **"Upload an invoice"**
button (`ListPage.tsx:91-101`). Four stat cards above it all read `0`, and
**Spend (USD)** reads `$0`.

**VERIFY:** Stat cards come from `/api/stats`, which counts real jobs. `$0`
spend confirms nothing has been processed yet — and it's the baseline that makes
the spend number later meaningful.

**RESULT:** [ ] works · [ ] rough · [ ] broken · [ ] mocked

**RECORD?** **Yes** — 3 seconds, and it's the "before" that makes the seeded
board land. Make sure the **sidebar config card** (model/detail/dpi/max iter/τ)
is in frame.

---

#### C.2 Upload a clean invoice, agentic mode

**WHAT:** Click **Upload** in the sidebar. Confirm the **Agentic** segment is
selected (it's the default, `UploadPage.tsx:10`) — it reads
"extract → validate → bounded repair loop". Click the dropzone, choose
`dataset/documents/synth_006.pdf`.

**EXPECT:** Dropzone shows "Uploading…", then you land on
`/invoices/<id>` automatically (single file → detail page,
`UploadPage.tsx:28`). A **`queued`/`processing`** pill appears next to the
filename, with a progress strip reading
**"extracting, validating, repairing if needed…"** and a spinner. After ~5–20 s
it resolves to a green **AUTO-ACCEPT** pill.

Then: left pane **Document** shows the rendered page image; right pane
**Extracted record** shows Vendor `Fairhaven Group`, a 6-line table, and a
footer `Subtotal / Tax / Total (EUR)` totalling **8206.45**. Each header field
has a confidence bar with a percentage.

**Honest caveat on the degraded config:** nano at low/90 scores 81.2% document
accuracy and a 53% auto-accept rate over the 32-document set, so **any given
file can land in REVIEW** — that's the config doing its job. If `synth_006`
goes to REVIEW, don't fight it: try `synth_002.pdf`, `synth_011.pdf`, or
`hard_zero_tax.pdf` (1 line item, hardest to misread) for the happy-path shot.
Note also that the most common nano error is *date confusion*, which no
arithmetic check can catch — so a document can AUTO-ACCEPT with a wrong
`invoice_date`. That's a real limitation of the whole approach, it's in the
eval taxonomy, and it's worth saying out loud rather than hoping nobody asks.

**VERIFY:**
- Bottom `run-meta` footer shows a **dated model string**
  (`gpt-5.4-nano-2026-03-17`), not `stub-model`.
- Token counts are non-round (real usage), and latency is hundreds-to-thousands
  of ms.
- The stub would have shown vendor **Northwind Consulting / NW-4471 / 1231.20**
  no matter which file you uploaded. Seeing `Fairhaven Group` and `8206.45`
  means the model actually read *your* document.

**RESULT:** [ ] works · [ ] rough · [ ] broken · [ ] mocked

**RECORD?** **Yes.** The live `processing → AUTO-ACCEPT` transition is the
cleanest "it's really running" moment in the app. Must be visible: the progress
strip, then the AUTO-ACCEPT pill, then the totals footer, then the model string
in the footer.

---

#### C.3 The decision list

**WHAT:** After seeding (§B.4), click **Invoices** in the sidebar.

**EXPECT:** Four stat cards — **Accepted** (green, ~8), **Review** (amber, ~4),
**Running** (blue, 0 once settled), **Spend (USD)** (~$0.03). Below, a table:
File | Vendor | Invoice # | Total | Mode | Decision, with green `AUTO-ACCEPT`
and amber `REVIEW` pills, and a trash icon per row. Under the heading:
**"every decision below was made by deterministic arithmetic, not model
confidence."**

**VERIFY:** Vendor names and invoice numbers differ per row (Fairhaven,
Beacon, Meridian, Northwind, Duskwater, Sable…). Under the stub every single
row would read `Northwind Consulting / NW-4471 / 1231.20`. **Row variety is the
proof.** Spend > $0 and rising across the session.

**RESULT:** [ ] works · [ ] rough · [ ] broken · [ ] mocked

**RECORD?** **Yes** — this is your hero/static shot. Needs: all four stat
cards, a mix of green and amber pills, the subtitle line, and three currencies
visible in the Total column.

---

### Flow 2 — The core value: caught failures

#### C.4 Caught arithmetic failure + the repair loop ★

**WHAT:** From the Invoices list, click the **`hard_transposed_subtotal.pdf`**
row.

**EXPECT (nano):** Amber **REVIEW** pill. An amber alert box at the top with
two lines:

```
repair attempted over 2 iterations; errors remain
[V1_LINE_SUM] Line items sum to 1,140.00 but subtotal reads 1,410.00
(difference 270.00) — possible digit transposition.
```

Then an **Audit trail** timeline (`DetailPage.tsx:269-283`) headed
`no_progress · 2 repair iteration(s)`, with three nodes:

- **Initial extraction** — violation cards for `V1_LINE_SUM` **and** `V3_TOTAL`
  (the model misread the subtotal as `1410.80`, so *two* checks fire)
- **Repair iteration 1** — `changed subtotal`, two `crop_region(...)` tool-call
  lines with the crop args, a reasoning blockquote, and now only `V1_LINE_SUM`
  remains. **`V3_TOTAL` is gone — the model fixed its own misread.**
- **Repair iteration 2** — three more `crop_region` calls, **no** fields
  changed, and a reasoning blockquote where it declines to change anything.

**EXPECT (luna):** Same REVIEW and same V1 message, but only *two* nodes,
`no_progress · 1 repair iteration`, no field changes, and a reasoning line
along the lines of *"I could not identify a misread value; the document itself
contains an unresolved 270.00 arithmetic discrepancy. Values are therefore
returned unchanged rather than adjusted to force reconciliation."* Still a great
shot — just not a *repair*.

**VERIFY:**
- The `crop_region` tool-call lines show **real fractional coordinates** in the
  args. Those came from the model, not the code.
- The reasoning blockquotes are **different text on each iteration**. Scripted
  output could not vary.
- Cross-check honesty: the extracted `subtotal` (1410.00) **matches** the
  ground-truth label `dataset/labels/hard_transposed_subtotal.json`. The
  *document* is wrong, not the extraction. This is the "caught failure, not an
  AI mistake" point.
- **Reproducibility — good, but not guaranteed.** This sequence has now been
  produced **twice independently** on nano (the archived eval run, and a fresh
  live run on 2026-09-11), both times with the same shape: `1410.80` misread on
  pass 0 → V1+V3 → crop → `1410.00` → V3 clears → hold firm → `no_progress`.
  What varies between runs is the **number of crops per iteration** (3 then 2
  in one run, 2 then 3 in the other) and the exact wording of the reasoning. So
  expect the shape to hold; don't expect the details to match this document
  word for word. If pass 0 happens to read `1410.00` cleanly you get the
  luna-shaped two-node trail — delete the row and re-upload to try again.

**RESULT:** [ ] works · [ ] rough · [ ] broken · [ ] mocked

**RECORD?** **YES — this is money shot #1.** See §D-1 for the exact
choreography.

---

#### C.5 Policy escalation on a perfectly-read invoice ★

**WHAT:** From the list, click **`hard_high_value.pdf`**.

**EXPECT:** Amber **REVIEW** pill. **Zero violations** — no "Violations on
final record" section at all. Audit trail reads `not_needed · 0 repair
iteration(s)` with a single **Initial extraction** node marked
**"validation clean"** in green. And yet the amber alert says exactly:

```
high-value invoice — policy review (total 51,840.00 exceeds 10,000.00)
```

Record: `Beacon Industries`, `BI-9001`, one line item
"Enterprise licence, 3 years" 48,000.00, tax 3,840.00, total **51,840.00**.

**VERIFY:** This is **deterministic** — it will reproduce every single time,
because it's `router.py:120-125` comparing a `Decimal` against the configured
materiality threshold (`10000.00` in `config.toml`, shown as `M` in the router
and visible in `/api/config`). Nothing probabilistic involved. Confirm the
sidebar τ card and this number tell a consistent story.

**RESULT:** [ ] works · [ ] rough · [ ] broken · [ ] mocked

**RECORD?** **Yes — money shot #2 candidate.** It makes the point that the
system routes on *policy*, not just arithmetic: a flawless extraction still
goes to a human because of what it costs. Must be visible: the green
"validation clean" node **and** the amber REVIEW pill in the same frame. That
juxtaposition is the whole idea.

---

#### C.6 The validator naming the failure mode

**WHAT:** From the list, click **`hard_tax_total_swap.pdf`**.

**EXPECT:** **REVIEW**, with two violation cards on the final record:

- `V3_TOTAL` **ERROR** — "Subtotal 4,800.00 plus tax 5,184.00 = 9,984.00, but
  total reads 384.00 (difference 9,600.00)…"
- `V4_TAX_PLAUSIBILITY` **WARNING** — "Tax 5,184.00 against subtotal 4,800.00:
  that is 108.0% of the subtotal, above the 30% ceiling — **this is the
  signature of a tax/total swap**."

**VERIFY:** That V4 message is generated by `validation.py:224-244` from the
actual numbers — the validator *diagnoses the failure mode by name*. Note the
severity difference rendered in the UI: ERROR vs WARNING styling on the two
cards. Only the ERROR drove repair; WARNINGs never trigger repair (FR-4.1).

**RESULT:** [ ] works · [ ] rough · [ ] broken · [ ] mocked

**RECORD?** **Yes, briefly** — 5 seconds of the two violation cards. Great
B-roll for the "the message is specific enough to act on" beat. Zoom so the
"signature of a tax/total swap" phrase is legible.

---

#### C.7 Duplicate detection (deliberately triggered via UI)

**WHAT:** Go to **Upload**, agentic mode, and upload
`dataset/documents/hard_zero_tax.pdf` **a second time** (it's already in the
seed set from §B.4).

**EXPECT:** It processes, then routes to **REVIEW** with:

```
[V7_DUPLICATE] Invoice 'CP-0041' from 'Calder Partners' was already seen in
this run — this may be a duplicate submission, or two different invoices
share a number.
```

The first copy stays **AUTO-ACCEPT**; the second is **REVIEW**. Both rows
visible in the list with the same vendor and invoice number, different
decisions.

**VERIFY:** This is real cross-document state, not a per-file check. The API's
job store owns the `seen` set (`store.py:53`, handed to the validator as an
immutable snapshot at `store.py:83-86`) precisely so the validator stays a pure
function. Note V7 is a **WARNING**, and it routes to REVIEW only because
`warnings_route_to_review = true` in `config.toml`.

**Gotcha:** `store.delete()` (`store.py:75-81`) removes the job but **does
not** remove its key from `_seen`. So you cannot reset this demo by deleting
rows — you'd have to restart the server, which wipes everything. Do this test
*after* the ones that need the seeded board.

**RESULT:** [ ] works · [ ] rough · [ ] broken · [ ] mocked

**RECORD?** **Yes** — the two same-vendor rows with opposite decisions side by
side in the list is a clean, instantly-readable shot.

---

### Flow 3 — Edge cases via the UI

#### C.8 Bad input: unsupported file type

**WHAT:** Go to **Upload**. The file *picker* filters to
`.pdf,.png,.jpg,.jpeg,.webp` (`UploadPage.tsx:7`) so you can't choose a `.txt`
through it — **so drag and drop instead**, which bypasses the `accept`
attribute. Create any text file (e.g. `notes.txt` on your Desktop) and drag it
onto the dropzone.

**EXPECT:** No crash, no navigation. A red alert appears below the dropzone
(`UploadPage.tsx:113`) with the **backend's own message**:

```
unsupported file type '.txt'; supported: .jpeg, .jpg, .pdf, .png, .webp
```

**VERIFY:** That string is built at `api/app.py:192-196` (HTTP 415) and
surfaced through `api.ts:3-15`, which unwraps FastAPI's `detail` field. So the
UI is showing a genuine server rejection, not client-side validation. **No LLM
call was made** — spend on the Invoices page does not move.

Second edge case worth 10 seconds: drag a **0-byte** `.pdf` → `400`,
"uploaded file is empty" (`app.py:200`).

**RESULT:** [ ] works · [ ] rough · [ ] broken · [ ] mocked

**RECORD?** **Optional / short.** Good for a "it fails politely" beat, but it's
not a headline. If you include it, keep it to 4 seconds.

---

#### C.9 The eval run — the one allowed terminal step

**WHAT:** Leave the server running in its own terminal. In a **second**
terminal, from the repo root:

```bash
uv run python -m invoiceaudit eval
```

This does **not** need Docker — only `generate-dataset` needs WeasyPrint, and
the 32-document dataset already exists. It runs three arms × 32 documents.

**EXPECT:** `Evaluating dataset with gpt-5.4-nano …`, then several minutes of
work, then three summary lines and a green path footer:

```
  baseline         doc-acc=…% precision=…% accept-rate=…% cost=$…
  agentic          doc-acc=…% precision=…% accept-rate=…% cost=$…
  agentic_notools  doc-acc=…% precision=…% accept-rate=…% cost=$…

report: eval/report.md
metrics: eval/metrics.json
```

**⚠ It overwrites `eval/report.md` and `eval/metrics.json`.** Both prior runs
are already archived (`eval/baseline_luna_high/`, `eval/degraded_nano_low/`), so
nothing is at risk — but don't add a third run without archiving it too.

**WRITE DOWN VERBATIM** (these go straight into §F and the video):

From the three terminal lines: `doc-acc`, `precision`, `accept-rate`, `cost` for
each of **baseline**, **agentic**, **agentic_notools**.

Then open `eval/report.md` and copy verbatim:
- the **headline table** — single-pass vs agentic, all rows incl. the deltas
- the **M4 acceptance** verdicts (PASS/FAIL for precision and accept rate)
- the **repair-loop table** — first-pass failures, repaired, repair yield,
  **true-repair rate**, **false-repair rate**, suspect-fiat flags, **fiat
  leakage**, no-progress halts, mean iterations, documents using crop tool
- the **crop-tool ablation table** — especially `repair yield: X% → 0.0%`
- the **failure taxonomy** counts per arm (the `amount_error` row is the one
  the Launch Pack script quotes as "three to zero")

**VERIFY:** The `reproducibility` block in `eval/metrics.json` records
`model_served` (dated), `image_detail`, `dpi`, and every threshold. That block
is how you prove afterwards which config produced which numbers.

**RESULT:** [ ] works · [ ] rough · [ ] broken · [ ] mocked

**RECORD?** **Yes — one terminal shot.** Worth exactly one clip: the three
summary lines plus the `report:` / `metrics:` footer. Use a large terminal font
(18pt+), dark background, and capture the final frame with all three arms
visible at once. Don't record the multi-minute middle — cut to the result.

---

#### C.10 Multi-page handling

**WHAT:** From the list, click **`hard_multipage.pdf`**.

**EXPECT:** REVIEW (17,655.00 is over materiality). The Document pane shows a
**pager** — numbered page buttons under the image (`DetailPage.tsx:177-185`).
Click through pages 2, 3. The Extracted record lists **40** line items
("Managed service, site 01…40") with totals taken from the last page.

**VERIFY:** All pages of one file = one invoice (FR-1.4). 40 lines means the
"capture EVERY visible line item, never summarize" instruction held under real
pressure. Count them on screen if you want the proof.

**RESULT:** [ ] works · [ ] rough · [ ] broken · [ ] mocked

**RECORD?** **Optional.** Nice competence signal (pager + 40 rows) but it isn't
the thesis. 5 seconds if you use it.

---

#### C.11 Single-pass vs agentic A/B, in the UI

**WHAT:** Go to **Upload**, click the **Single-pass** segment (reads "same code
path, zero repair iterations"), and upload
`dataset/documents/hard_transposed_subtotal.pdf`.

**EXPECT:** REVIEW, and an audit trail with **exactly one node** (Initial
extraction) and header `unrepaired · 0 repair iteration(s)`. No `crop_region`
calls, no reasoning blockquotes, no repair nodes. The list row shows mode chip
`single` instead of `agentic`.

**VERIFY:** This is FR-4.7 — the *same* code path with the iteration budget
forced to zero (`api/app.py:150`, `config.single_pass()`), not a second
implementation. Put this row next to the agentic run of the same file from §C.4
in the list: identical file, different mode chip, visibly different trail depth.

**RESULT:** [ ] works · [ ] rough · [ ] broken · [ ] mocked

**RECORD?** **Yes, if you want the A/B on camera** — the side-by-side of one
node vs three nodes for the same document is the most honest possible argument
for the agentic layer. Capture both detail pages back to back.

---

#### C.12 Deep-link refresh (SPA fallback)

**WHAT:** On any detail page (`/invoices/<id>`), press **F5**.

**EXPECT:** The page reloads correctly — not a 404.

**VERIFY:** `app.py:272-279` serves `index.html` for unknown non-`/api` paths.
Cheap to check, and it would be embarrassing on camera.

**RESULT:** [ ] works · [ ] rough · [ ] broken · [ ] mocked

**RECORD?** No.

---

### Known rough edges (found by reading, not bugs to fix now)

None of these block you; all are avoidable on camera.

1. **Deleting a row doesn't refresh the stat cards.** `ListPage.tsx:136-141`
   updates the table but never re-fetches `/api/stats`, so counts go stale until
   reload. → **Don't delete rows on camera.**
2. **Delete doesn't clear the duplicate memory** (`store.py:75-81` leaves
   `_seen` intact). → See §C.7.
3. **The list stops polling once everything settles** and never restarts
   (`[]` deps, `ListPage.tsx:65`). → F5 after uploading from another tab.
4. **A server restart wipes everything** — in-memory store by design
   (`store.py:1-12`). → Don't restart mid-session.
5. **`review_ui/app.py` (Streamlit) is unverified at runtime** per
   `BUILD_REPORT.md` gap #3. → Don't open it.
6. **No synthetic-data banner in the UI.** → Disclose in voiceover or caption.

I found **no quickstart bug that would block you.** The two things that would
have — a missing `frontend/dist`, and a stale `INVOICEAUDIT_STUB_EXTRACTOR` in
the shell — are both covered in §B.1 and §B.2.

---

## D. The two demo moments

### MONEY SHOT candidates, ranked

#### 🥇 #1 — "It fixes its own misread, then refuses to fake the rest"

**Requires the nano config.** This is the single best 30 seconds in the project,
it's what your Launch Pack script already narrates, and it has reproduced
**2 out of 2** live attempts on nano.

**Reproduce:**
1. Upload `hard_transposed_subtotal.pdf` in **Agentic** mode.
2. Land on the detail page; wait for **REVIEW**.
3. Confirm the trail has three nodes with `V1 + V3` on node 1 and only `V1` on
   node 2. If pass 0 read cleanly instead, delete the row and retry.
4. Scroll the audit trail **slowly**, top to bottom, ~1s pause per node.

**On screen, in order:**
- The amber alert: *"repair attempted over 2 iterations; errors remain"* + the
  quantified V1 message with **1,140.00 / 1,410.00 / difference 270.00**
- Node 1 **Initial extraction** → two violation cards (`V1_LINE_SUM`,
  `V3_TOTAL`)
- Node 2 **Repair iteration 1** → `changed subtotal`, two `crop_region(...)`
  lines with real coordinates, the reasoning blockquote, and **only V1 left**
- Node 3 **Repair iteration 2** → three more crops, **nothing changed**, and
  the model saying in its own words that it will not adjust values to force
  reconciliation
- Trail header: `no_progress · 2 repair iteration(s)`
- Footer: dated model string + token counts

**Why it wins:** it shows the agent being *competent* (fixing a real misread by
zooming in) and *honest* (refusing to fix what isn't fixable) in one continuous
scroll. Nobody else's demo has the second half.

#### 🥈 #2 — "Perfect extraction. Still goes to a human."

**Works on any config — fully deterministic.**

**Reproduce:** click `hard_high_value.pdf` from the list.

**On screen:** the green **"validation clean"** node and the amber **REVIEW**
pill in the *same frame*, with the alert reading
`high-value invoice — policy review (total 51,840.00 exceeds 10,000.00)`, and
the record showing a single clean 48,000.00 line item.

**Why it's strong:** 20 seconds, zero luck required, and it makes the point that
trustworthiness is policy plus arithmetic — not just "the math checked out."
Use this as your safety shot if #1 won't reproduce.

#### 🥉 #3 — "Same file. Same code path. One node vs three."

**Reproduce:** §C.11 — the single-pass and agentic runs of
`hard_transposed_subtotal.pdf`, shown back to back, with the `single` / `agentic`
mode chips visible.

**Why it's third:** the most intellectually honest argument in the project, but
it needs narration to land. Great as the second half of a longer cut, weak as a
standalone 20-second clip.

### HONESTY MOMENT

**The input:** `dataset/documents/hard_transposed_subtotal.pdf`, agentic mode.

This document's **printed subtotal (1,410.00) contradicts its own line items
(sum 1,140.00)**. There is no correct extraction that satisfies V1 — the
document itself is broken. A vendor arithmetic error, not an AI error.

**What the system must visibly do:**
1. **Not** silently rewrite the subtotal to 1,140.00 to make the arithmetic
   reconcile. (That's the fiat failure — it would auto-accept a wrong invoice.)
2. Show `no_progress` as the `repair_outcome` in the audit-trail header.
3. Show a final node where **`fields changed` is absent** and the reasoning
   blockquote says, in the model's own words, that it is returning values
   unchanged rather than forcing reconciliation.
4. Route to **REVIEW** with the exact numbers in the reason.

**The line to land on:** the extracted subtotal (1,410.00) *matches ground
truth*. The system was right, the document was wrong, and it said "human" instead
of "accepted." **The refusal is the feature.**

**One honest caveat, and don't dodge it if asked:** the `SUSPECT FIAT` pill
(`DetailPage.tsx:43-50`) has fired **exactly once on real output ever** — in the
nano eval's agentic arm, recorded as one flag in
`eval/degraded_nano_low/metrics.json`, and it was a false positive
(`suspect-fiat rate (precision) 0.0%`). No saved artifact in `output/` shows it.
**Do not build a demo moment around that pill; it is not reproducible on
demand.** Its logic has 100% branch coverage in unit tests, which is a claim
about the code, not about live frequency. If someone asks whether the fiat
detector has caught a real fiat repair: the answer is no, because the model
hasn't produced one — say that.

---

## E. Recording shot list

Capture in this order, **after** the testing pass is done and you know what
works. Pause ~1s after every meaningful click.

Board state required: seeded per §B.4, server not restarted, zoom 125%, sidebar
config card visible in every frame.

### Static screenshot targets (4–6)

| # | Screen | State to set up first | Must be in frame |
|---|---|---|---|
| S1 | **Invoices dashboard** | full seeded board, all settled | all 4 stat cards (Accepted / Review / Running / **Spend $**), green+amber pill mix, the "deterministic arithmetic, not model confidence" subtitle, 3 currencies in Total |
| S2 | **Detail — AUTO-ACCEPT** | open `synth_006.pdf` | green AUTO-ACCEPT pill, page image, confidence bars with percentages, totals footer `8206.45 EUR`, `validation clean` node, **dated model string in the footer** |
| S3 | **Detail — audit trail** | open `hard_transposed_subtotal.pdf`, scroll to the trail | all three nodes, `no_progress · 2 repair iteration(s)`, the `crop_region(...)` lines, at least one reasoning blockquote |
| S4 | **Detail — policy escalation** | open `hard_high_value.pdf` | amber REVIEW pill **and** green `validation clean` in one frame, the `51,840.00 exceeds 10,000.00` alert |
| S5 | **Upload page** | mode set to Agentic | both mode segments with their sublabels, the dropzone, the PDF/PNG/JPG/WEBP chips |
| S6 | **Empty state** | fresh server, nothing uploaded | "Nothing processed yet", all stats `0`, `$0` spend |

S1 and S3 are the two you cannot skip.

### Sequences

| # | Sequence | Setup | Actions (slowly) | Must be visible |
|---|---|---|---|---|
| V1 | **Happy path, live** | Upload page, Agentic | click dropzone → pick `synth_006.pdf` → wait → let it resolve on the detail page | "Uploading…", the `processing` pill + **"extracting, validating, repairing if needed…"** strip, then AUTO-ACCEPT, then scroll to the totals footer |
| V2 | **MONEY SHOT #1** | per §D-1, trail confirmed | scroll the audit trail top→bottom, ~1s per node, cursor resting on each element as you narrate | every item listed in §D-1 |
| V3 | **MONEY SHOT #2** | list loaded | click the `hard_high_value.pdf` row → pause → let the clean node and REVIEW pill sit in frame 3s | §D-2 items |
| V4 | **Duplicate catch** | after §C.7 | Invoices list, cursor over the two `Calder Partners / CP-0041` rows | same vendor + invoice number, opposite decision pills |
| V5 | **A/B single vs agentic** | both runs of `hard_transposed_subtotal.pdf` exist | open the `single` one, pause 2s, back, open the `agentic` one, pause 2s | mode chips, and one node vs three |
| V6 | **Evals terminal** | §C.9 finished | cut straight to the final frame | all three arm lines + `report:` / `metrics:` footer, 18pt+ font |
| V7 | **Graceful rejection** | Upload page | drag `notes.txt` onto the dropzone | the red `unsupported file type '.txt'; supported: …` alert |

**Synthetic-data disclosure:** there is no banner to capture (§A). Make sure at
least one shot clearly shows the `synth_*.pdf` / `hard_*.pdf` filenames — S1 and
S3 both do — and state it in the voiceover.

---

## F. Results template

Fill this in and hand it to your content assistant.

```
INVOICEAUDIT — TEST SESSION RESULTS
Date: ____________   Config: model ____________  detail ______  dpi ______

── OVERALL VERDICT ──────────────────────────────────────────
[ ] ships as-is   [ ] ships with disclosure   [ ] needs fixes first

One-line summary: _________________________________________________


── REAL vs MOCKED ───────────────────────────────────────────
/api/health showed "stub_extractor": ______   (must be false)
Model string in detail footer: ____________________________
  (dated = real; "stub-model" = fake session, redo it)
Token counts varied between runs of the same file?  [ ] yes  [ ] no
Anything that turned out to be fake: ______________________________


── EVAL NUMBERS (verbatim from the terminal) ────────────────
baseline         doc-acc ______  precision ______  accept ______  cost $______
agentic          doc-acc ______  precision ______  accept ______  cost $______
agentic_notools  doc-acc ______  precision ______  accept ______  cost $______

From eval/report.md:
  M4 precision verdict:   [ ] PASS  [ ] FAIL     value: ______
  M4 accept-rate verdict: [ ] PASS  [ ] FAIL     delta: ______
  First-pass failures ______   repaired ______   repair yield ______
  TRUE-repair rate ______      FALSE-repair rate ______
  Suspect-fiat flags ______    Fiat leakage ______
  No-progress halts ______     Docs using crop tool ______
  Ablation: repair yield with tools ______ → without ______
  Taxonomy amount_error: baseline ______ → agentic ______


── TEST RESULTS ROLL-UP ─────────────────────────────────────
C.1 empty state        [ ]works [ ]rough [ ]broken [ ]mocked
C.2 clean upload       [ ]works [ ]rough [ ]broken [ ]mocked
C.3 decision list      [ ]works [ ]rough [ ]broken [ ]mocked
C.4 repair loop  ★     [ ]works [ ]rough [ ]broken [ ]mocked
C.5 policy escalation  [ ]works [ ]rough [ ]broken [ ]mocked
C.6 V3+V4 diagnosis    [ ]works [ ]rough [ ]broken [ ]mocked
C.7 duplicate catch    [ ]works [ ]rough [ ]broken [ ]mocked
C.8 bad input          [ ]works [ ]rough [ ]broken [ ]mocked
C.9 eval run           [ ]works [ ]rough [ ]broken [ ]mocked
C.10 multipage         [ ]works [ ]rough [ ]broken [ ]mocked
C.11 single vs agentic [ ]works [ ]rough [ ]broken [ ]mocked
C.12 deep-link refresh [ ]works [ ]rough [ ]broken [ ]mocked


── MONEY SHOT ───────────────────────────────────────────────
Winner: [ ] #1 repair-then-refuse  [ ] #2 policy escalation  [ ] #3 A/B
Why it won: _______________________________________________________
Did #1 reproduce?  [ ] first try  [ ] took ___ tries  [ ] never


── HONESTY MOMENT ───────────────────────────────────────────
Input used: hard_transposed_subtotal.pdf
Did it refuse to fudge the subtotal?        [ ] yes  [ ] no
repair_outcome shown: ____________________
Final-node reasoning quote (verbatim, for subtitles):
__________________________________________________________________
__________________________________________________________________


── BROKEN / UGLY LIST ───────────────────────────────────────
MUST-FIX before showing anyone:
  1. ______________________________________________________
  2. ______________________________________________________
FINE TO DISCLOSE (say it, don't hide it):
  1. ______________________________________________________
  2. ______________________________________________________


── ONE THING THAT SURPRISED ME ──────────────────────────────
__________________________________________________________________


── ONE TRUE BUILD STORY (pick one) ──────────────────────────
[ ] A. The sticky-accumulator bug (plan D-5, BUILD_REPORT "The loop, and the
       bug worth naming"). Each iteration revalidates from scratch, so a
       suspect_fiat flag raised at iteration 1 silently vanished at iteration 2
       — the guard passed testing and would have stopped working on exactly the
       multi-iteration documents it existed for. Writing the test exposed a
       second bug underneath it.

[ ] B. The ablation that measured nothing (commit 93a5da5, "fix ablation config
       binding"). Tool availability is decided inside the extractor from the
       config it holds, so swapping only the config passed to run_agent left
       tools enabled — the no-tools arm was silently measuring the tools-on
       arm. Found live. `with_config()` is now part of the interface contract.

[ ] C. The blank-page test (found 2026-09-11). The only live integration test
       asserted a real extraction from a PIL-generated white page. It could
       only pass against a model that hallucinates an invoice onto an empty
       page — the exact behaviour the project exists to prevent. A correct
       extractor failed it.

Your version, in one sentence: _____________________________________
__________________________________________________________________


── GUT CALL ─────────────────────────────────────────────────
Show a hiring manager today?   [ ] yes   [ ] no   [ ] after fixes
If after fixes, the blocking one: _________________________________
```

---

## Appendix — quick command reference

```bash
# real-mode server (the demo surface)
uv run python -m invoiceaudit serve                  # http://127.0.0.1:8043

# build the UI first, or there is no UI
cd frontend && npm run build && cd ..

# offline suite — no key, no spend
uv run pytest

# the one live test
uv run pytest -m integration -s

# the eval (overwrites eval/report.md + metrics.json)
uv run python -m invoiceaudit eval

# proof of real mode
#   http://127.0.0.1:8043/api/health   -> "stub_extractor": false
#   http://127.0.0.1:8043/api/config   -> live model/dpi/thresholds
```

**Never set `INVOICEAUDIT_STUB_EXTRACTOR=1` during this session.** It is the
only mock, and it fakes the entire thing.
