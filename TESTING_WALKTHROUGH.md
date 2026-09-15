# TESTING_WALKTHROUGH.md

Hands-on test run. Follow top to bottom, tick the boxes.

This is the **do it now** doc. `TEST_AND_RECORD.md` is the separate, longer
*recording* plan — use that on filming day, not today.

Server is already running. UI: **http://127.0.0.1:8043**

---

# 🎬 DEMO CUT — the three-case recording plan

The demo is **three documents**, chosen because each one gets its decision for a
*different reason*. Together they are the whole decision matrix:

| Case | File | Decision | Because |
|---|---|---|---|
| **1 · Success** | `synth_006.pdf` | AUTO-ACCEPT | the arithmetic **agreed** |
| **2 · Caught error** ★ | `hard_transposed_subtotal.pdf` | REVIEW | the arithmetic **disagreed** — agent tried, then refused |
| **3 · Policy** | `hard_high_value.pdf` | REVIEW | arithmetic agreed, but **policy** overrode it |

Record them **in this order**. You must establish what normal looks like before
you break it, or the money shot has nothing to land against.

---

## Before you press record

**1. Lock in your success file — this is the one real risk.**

Cases 2 and 3 are dependable. Case 3 is a pure `Decimal` comparison that cannot
vary; case 2 has reproduced on every live attempt. **Case 1 has no such
guarantee** — on this degraded config the model can misread a line and send your
"success" document to REVIEW mid-take.

So: upload `synth_006.pdf` **now**, before recording. If it comes back
AUTO-ACCEPT, that's your file. If it goes REVIEW, fall back to:

- `hard_zero_tax.pdf` — one line item, almost nothing to misread (Calder
  Partners, CP-0041, 2,500.00)
- `hard_credit_line.pdf` — 3 lines including two **negative** ones (a credit and
  a discount). Arguably the better story: it proves the validator permits
  credits rather than naively rejecting negative amounts.

**Record with a file you have already watched succeed.** Then delete the
practice row before the take.

**2. Browser prep.** One clean window. Notifications off (Windows Focus Assist).
Zoom **125%** — the audit trail has small mono text that's unreadable on a phone
at 100%. No bookmarks bar.

**3. Confirm real mode is visible.** `http://127.0.0.1:8043/api/health` must say
`"stub_extractor": false`. And the **sidebar config card** (bottom-left:
`gpt-5.4-nano · low · 90 · max iter 3 · τ 0.8`) is in frame on every screen —
that's your permanent on-camera proof of what's running.

---

## CASE 1 · Success — ~15 seconds

**CLICK PATH:** Sidebar **Upload** → confirm **Agentic** is selected (blue) →
click the dropzone → `synth_006.pdf` → Open

**MUST BE IN FRAME:**
- The `processing` pill and the strip *"extracting, validating, repairing if
  needed…"* — this is the only live-processing moment in the cut, don't cut it
- The green **AUTO-ACCEPT** pill resolving
- Vendor `Fairhaven Group`, 6 line items, footer **Total (EUR) 8206.45**
- The confidence bars on the header fields
- Scroll to the bottom: the **dated model string** (`gpt-5.4-nano-2026-03-17`)

**THE LINE:** *"Normal case. The model extracts every field — then plain
arithmetic checks it. Lines sum to the subtotal, subtotal plus tax equals the
total. The maths reconciles, so it's auto-accepted."*

**Pause 1s** after the AUTO-ACCEPT pill appears before you scroll.

---

## CASE 2 ★ · Caught error — ~40 seconds (half the video)

This is the only part of the demo nobody else can show. Give it the runtime.

**CLICK PATH:** **Upload** → **Agentic** → `hard_transposed_subtotal.pdf` →
wait for REVIEW → **scroll slowly to the Audit trail**

**MUST BE IN FRAME, in this order:**

1. The amber banner: `repair attempted over 2 iterations; errors remain` +
   `[V1_LINE_SUM] Line items sum to 1,140.00 but subtotal reads 1,410.00
   (difference 270.00) — possible digit transposition.`
2. **Both panes together** — the document image on the left showing
   `Subtotal $1,410.00`, and the extracted record on the right showing the same
   number. *The extraction is right; the page is wrong.* Rest the cursor here.
3. **Node 1 — Initial extraction:** two violation cards, `V1_LINE_SUM` **and**
   `V3_TOTAL` (the model misread the subtotal as `1,410.80`)
4. **Node 2 — Repair iteration 1:** the `changed subtotal` chip, the
   `crop_region(...)` calls with real coordinates, the reasoning quote — and
   **`V3_TOTAL` is gone**
5. **Node 3 — Repair iteration 2:** more crops, **no changed chip**, and the
   reasoning refusing to alter values to force reconciliation
6. The trail header: `no_progress · 2 repair iteration(s)`

**THE LINE:** *"Now a planted one — this invoice's own printed subtotal
contradicts its own line items. The vendor's error, not the AI's. Watch: first
pass, the model misreads a digit — and the arithmetic catches it, with exact
numbers. It zooms into the page, re-reads, fixes its own misread. But the bigger
contradiction is still there. It zooms again, confirms the document is
inconsistent, and — this is the part I care about — changes nothing. It refuses
to fake a fix, and routes it to a human. That refusal is the feature."*

**Pause 1s on each node.** Scroll at half the speed that feels natural.

**IF THE TRAIL IS ONLY 2 NODES:** pass 0 happened to read cleanly. Delete the
row (trash icon on the Invoices list) and re-upload. Still a good shot — just
without the self-correction beat.

---

## CASE 3 · Policy — ~15 seconds. Keep it short.

**CLICK PATH:** **Upload** → **Agentic** → `hard_high_value.pdf`

**MUST BE IN FRAME — one frame does all the work here:**
- The amber **REVIEW** pill **and** the green `validation clean` node
  **together**
- The banner: `high-value invoice — policy review (total 51,840.00 exceeds
  10,000.00)`
- No "Violations on final record" section at all — because there are none
- The record: `Beacon Industries`, one line, 48,000.00 + 3,840.00 tax

**THE LINE:** *"And it isn't only arithmetic. This one is extracted perfectly —
zero violations — and still goes to a human, because of what it costs."*

**Framing warning:** keep this tight. It's a `Decimal` comparison against a
threshold, and if you linger a sharp viewer thinks *"that's just an
if-statement"* — which it is. Its job is to complete the decision matrix, not to
impress. Don't let it dilute Case 2.

---

## OPTIONAL · The A/B — ~10 seconds of insurance

The sharpest comment you'll get is *"how do I know the loop did anything? A
plain extractor might do the same."* This answers it in one frame.

**CLICK PATH:** **Upload** → click **Single-pass** → re-upload
`hard_transposed_subtotal.pdf` → open its audit trail

**MUST BE IN FRAME:** the `single` chip, and `unrepaired · 0 repair
iteration(s)` with **exactly one node**. Cut straight from this to the
three-node agentic trail from Case 2.

**THE LINE:** *"Same file, same code path — the loop just has its iteration
budget set to zero. One node instead of three."*

Cut it if the video is tight, but **capture the screenshot anyway** — it's the
perfect reply to that comment.

---

## Timing sketch (~1:45)

```
0:00–0:15   the claim / what this is
0:15–0:30   CASE 1  success            live upload, watch it process
0:30–1:10   CASE 2  caught error   ★   the audit trail, slowly
1:10–1:25   CASE 3  policy             clean but reviewed
1:25–1:45   numbers + close
```

Case 2 gets **half the runtime**. Everything else is setup and payoff.

---

## Never let these on camera

- The detail footer reading `stub-model` — that means fake mode, stop and fix it
- A **FAILED** row (open it and find out why first)
- **Deleting a row** — the stat cards go stale until you reload
- A **server restart** — wipes every row and the duplicate memory mid-session

---

## 0 · The "two paths" — it's the mode selector, not a file dialog

On the Upload page you see two buttons side by side:

| Button | Sub-label | What it actually does |
|---|---|---|
| **Agentic** ← use this | extract → validate → bounded repair loop | Full loop. Up to 3 repair iterations, `crop_region` tool enabled. |
| **Single-pass** | same code **path**, zero repair iterations | The measured A/B baseline. Same code, iteration budget forced to 0. |

The word "path" in that sub-label is what threw you — it means *code path*, not a
file path. It's making a specific claim: single-pass is **not a second
implementation**, it's the identical pipeline with `max_iterations = 0`
(`api/app.py:150` calls `config.single_pass()`). That's spec FR-4.7, and it's
why the A/B comparison in the eval is honest.

**Agentic is already selected by default** (highlighted blue in your
screenshot). Leave it there for tests 1–8. You only switch to Single-pass for
test 9.

Clicking the dropzone after that opens the normal Windows file picker.

### Windows file-picker tip

When the picker opens, paste this into the **File name** box and press Enter to
jump straight to the invoices:

```
C:\Users\Idea tech\Desktop\linkedin\InvoiceAudit\dataset\documents
```

32 files are there. You can multi-select with Ctrl+click.

---

## 1 · Pre-flight (30 seconds)

**Confirm real mode.** Open http://127.0.0.1:8043/api/health in a tab:

```json
{"status":"ok","model":"gpt-5.4-nano","stub_extractor":false}
```

**`"stub_extractor": false` is the gate.** If it ever says `true`, every result
you see is scripted and the session is worthless.

**Confirm the config on screen.** Bottom-left sidebar should read
`gpt-5.4-nano · detail low · dpi 90 · max iter 3 · τ 0.8`. Yours does — that's
the deliberately degraded config, and it's correct. It's degraded so the repair
loop has real mistakes to fix; at full fidelity the model makes none and the
loop does nothing.

**Cost:** ~$0.0014 per normal document, ~$0.007 for a repair-heavy one. The
whole run below is **under $0.05**.

- [ ] health shows `stub_extractor: false`
- [ ] sidebar shows nano / low / 90

---

## 2 · Empty state

**DO:** Click **Invoices** in the sidebar.

**EXPECT:** Card reading **"Nothing processed yet"**, four stat cards all `0`,
**Spend (USD)** `$0`.

**WHY IT MATTERS:** `$0` is the baseline that makes the spend counter
meaningful later — it proves the numbers you see afterwards came from this
session.

**RESULT:** [ ] works · [ ] rough · [ ] broken

---

## 3 · The happy path

**DO:** **Upload** → mode **Agentic** → click dropzone → `synth_006.pdf`

**EXPECT:** You are taken to the detail page automatically. In order:
`queued`/`processing` pill → a strip reading *"extracting, validating,
repairing if needed…"* → a green **AUTO-ACCEPT** pill.

Then on the page:
- Left: the rendered page image
- Right: Vendor **Fairhaven Group**, 6 line items, footer **Subtotal / Tax /
  Total (EUR) = 8206.45**
- Confidence bars with percentages on each header field
- **Bottom footer:** model, tokens in/out, ms, cost

**VERIFY IT'S REAL:** That bottom footer must show a **dated model string** like
`gpt-5.4-nano-2026-03-17`. If it says `stub-model`, stop — you're in fake mode.
Second tell: the stub returns `Northwind Consulting / NW-4471 / 1231.20` for
*every* file. Seeing `Fairhaven Group / 8206.45` proves it read *your* document.

> **Expect some variance.** On this degraded config nano scores 81.2% document
> accuracy and a 53% auto-accept rate, so **any single file can land in
> REVIEW** — that's the config working as intended, not a bug. If `synth_006`
> goes to REVIEW, use `hard_zero_tax.pdf` (1 line item, hardest to misread) for
> your clean example.

**RESULT:** [ ] works · [ ] rough · [ ] broken

---

## 4 · ★ The main event — the repair loop

This is the test that demonstrates the whole project. Take your time.

**DO:** **Upload** → **Agentic** → `hard_transposed_subtotal.pdf`

**BACKGROUND:** This invoice's own printed subtotal contradicts its own line
items — 1,410.00 printed, but the lines sum to 1,140.00. A planted vendor-side
transposition. **There is no correct extraction that passes validation**,
because the page itself is broken.

**EXPECT:** **REVIEW**, with an amber banner:

```
repair attempted over 2 iterations; errors remain
[V1_LINE_SUM] Line items sum to 1,140.00 but subtotal reads 1,410.00
(difference 270.00) — possible digit transposition.
```

Scroll to **Audit trail**, header `no_progress · 2 repair iteration(s)`.
Three nodes:

| Node | What to look for |
|---|---|
| **Initial extraction** | **Two** violation cards: `V1_LINE_SUM` **and** `V3_TOTAL`. The model misread the subtotal as `1410.80`. |
| **Repair iteration 1** | `changed subtotal` · 2–3 `crop_region(...)` calls with real coordinates · a reasoning quote · **`V3_TOTAL` is now gone.** It re-read the page and fixed its own misread. |
| **Repair iteration 2** | More crops · **no fields changed** · reasoning explaining it will not alter values to force reconciliation. |

**VERIFY IT'S REAL:**
- The `crop_region` arguments are fractional coordinates the **model** chose —
  they differ between runs.
- The reasoning text is **different on each node**. Scripted output can't vary.
- The final `subtotal` is `1410.00`, which **matches ground truth** in
  `dataset/labels/hard_transposed_subtotal.json`. The extraction is right; the
  *document* is wrong.

**THE POINT:** it caught a vendor's arithmetic error, tried twice to re-read the
page, and then **refused to fudge a number to make the maths reconcile** —
routing to a human instead. The refusal is the feature.

**IF YOU GET A SHORTER TRAIL:** if pass 0 happened to read `1410.00` cleanly
you'll see only 2 nodes and no `changed subtotal`. Delete the row (trash icon
on the Invoices list) and re-upload. This has reproduced 2 of 2 live attempts,
so it should come back.

**RESULT:** [ ] works · [ ] rough · [ ] broken

---

## 5 · Policy escalation — perfect extraction, still reviewed

**DO:** **Upload** → **Agentic** → `hard_high_value.pdf`

**EXPECT:** **REVIEW** — but with **zero violations**. No "Violations on final
record" section at all, and the audit trail shows a single node marked green
**"validation clean"**, header `not_needed · 0 repair iteration(s)`.

The amber banner reads exactly:

```
high-value invoice — policy review (total 51,840.00 exceeds 10,000.00)
```

Record: `Beacon Industries`, `BI-9001`, one line "Enterprise licence, 3 years"
48,000.00 + 3,840.00 tax = **51,840.00**.

**VERIFY:** This is **100% deterministic** — it reproduces every time, because
it's `router.py:120-125` comparing two `Decimal`s against the materiality
threshold in `config.toml`. No model involvement in the decision.

**THE POINT:** trust isn't only arithmetic. A flawless extraction still goes to
a human because of what it costs. Green "validation clean" and an amber REVIEW
badge on the same screen is the clearest single frame in the app.

**RESULT:** [ ] works · [ ] rough · [ ] broken

---

## 6 · The validator diagnosing a failure mode by name

**DO:** **Upload** → **Agentic** → `hard_tax_total_swap.pdf`

**EXPECT:** **REVIEW** with two violation cards, styled differently by severity:

- `V3_TOTAL` **ERROR** — "Subtotal 4,800.00 plus tax 5,184.00 = 9,984.00, but
  total reads 384.00 (difference 9,600.00)…"
- `V4_TAX_PLAUSIBILITY` **WARNING** — "Tax 5,184.00 against subtotal 4,800.00:
  that is 108.0% of the subtotal, above the 30% ceiling — **this is the
  signature of a tax/total swap**."

**THE POINT:** the message isn't "a check failed". It names the numbers and
diagnoses the *cause*. That specificity is exactly what makes it usable as
feedback to the model — and it's generated from the actual values by
`validation.py:224-244`, not a canned string.

Note the severity split: only the **ERROR** drove a repair attempt. WARNINGs
are a routing concern and never trigger the loop.

**RESULT:** [ ] works · [ ] rough · [ ] broken

---

## 7 · Duplicate detection (cross-document state)

**DO:** **Upload** → **Agentic** → `hard_zero_tax.pdf`. Wait for it to finish.
Then upload **the same file again**.

**EXPECT:** First copy **AUTO-ACCEPT**. Second copy **REVIEW**:

```
[V7_DUPLICATE] Invoice 'CP-0041' from 'Calder Partners' was already seen in
this run — this may be a duplicate submission, or two different invoices
share a number.
```

Both rows visible in the list: same vendor, same invoice number, opposite
decisions.

**VERIFY:** This is real state across documents, held by the API's job store
and handed to the validator as an *immutable snapshot* (`store.py:83-86`) so
the validator stays a pure function. That purity constraint is why it's an
argument rather than instance state.

**GOTCHA:** deleting the rows does **not** reset this — `store.delete()` leaves
the `seen` set intact. Only a server restart clears it, and that wipes
everything.

**RESULT:** [ ] works · [ ] rough · [ ] broken

---

## 8 · Bad input

**DO:** Create any text file on your Desktop, e.g. `notes.txt`. Go to
**Upload** and **drag it onto the dropzone**.

(The file picker filters to PDF/PNG/JPG/WEBP so you can't select it that way —
drag-and-drop bypasses the filter, which is exactly why it's the useful test.)

**EXPECT:** No crash, no navigation. A red alert under the dropzone showing the
**server's own** message:

```
unsupported file type '.txt'; supported: .jpeg, .jpg, .pdf, .png, .webp
```

**VERIFY:** Check the Invoices page — **spend has not moved**. The file was
rejected at the API boundary (`app.py:192-196`, HTTP 415) before any LLM call.

**Bonus:** drag a 0-byte `.pdf` → `400`, "uploaded file is empty".

**RESULT:** [ ] works · [ ] rough · [ ] broken

---

## 9 · The A/B — Single-pass vs Agentic

**DO:** **Upload** → click **Single-pass** → `hard_transposed_subtotal.pdf`

**EXPECT:** Still **REVIEW** with the same V1 message, but the audit trail has
**exactly one node** and reads `unrepaired · 0 repair iteration(s)`. No crops,
no reasoning blockquotes, no repair nodes. The list row shows a `single` chip
instead of `agentic`.

**THE POINT:** put this next to the agentic run from test 4 — same file, same
code, one node vs three. That contrast *is* the argument for the agentic layer,
and it's the honest version of it, because the underlying pipeline is
identical.

**RESULT:** [ ] works · [ ] rough · [ ] broken

---

## 10 · The full board

**DO:** Click **Invoices**. Optionally top it up by uploading these four at once
(Ctrl+click to multi-select): `synth_002.pdf`, `synth_011.pdf`,
`hard_credit_line.pdf`, `hard_non_usd_eur.pdf`.

**EXPECT:** A live-looking table — green and amber pills mixed, three
currencies (USD/EUR/GBP), vendor names all different, line counts from 1 to 22,
and the four stat cards populated with a real **Spend (USD)** figure.

**VERIFY:** Vendor/invoice-number variety across rows is the single clearest
proof the model is really reading each document.

**RESULT:** [ ] works · [ ] rough · [ ] broken

---

## Gotchas — read before you get confused

1. **Do not restart the server.** The job store is in-memory (`store.py`).
   A restart wipes every row and the duplicate memory.
2. **The list stops auto-refreshing** once nothing is queued or processing, and
   it does not restart. If you upload from a second tab, the first looks
   frozen — press **F5**.
3. **Deleting a row leaves the stat cards stale** — they don't re-fetch until
   you reload the page.
4. **Deleting doesn't clear duplicate memory** (see test 7).
5. **Multi-file uploads process one at a time** in the background. 12 files can
   take 2–4 minutes. Rows update as each finishes.

---

## Results summary

```
Date: __________   Config: gpt-5.4-nano / low / 90 DPI

  2 empty state        [ ]works [ ]rough [ ]broken
  3 happy path         [ ]works [ ]rough [ ]broken
  4 repair loop  ★     [ ]works [ ]rough [ ]broken
  5 policy escalation  [ ]works [ ]rough [ ]broken
  6 V3+V4 diagnosis    [ ]works [ ]rough [ ]broken
  7 duplicate catch    [ ]works [ ]rough [ ]broken
  8 bad input          [ ]works [ ]rough [ ]broken
  9 single vs agentic  [ ]works [ ]rough [ ]broken
 10 full board         [ ]works [ ]rough [ ]broken

Real mode confirmed?  health stub_extractor = ______
Model string in detail footer: ____________________________
Total spend at end of session: $____________

Did test 4 show the 3-node trail with V3 clearing?  [ ] yes  [ ] no, ___ tries
Anything that surprised me: _______________________________________
Anything broken: __________________________________________________
```

---

## What to do if something fails

- **A document goes REVIEW when you expected AUTO-ACCEPT** — most likely
  normal. 53% accept rate on this config. Check whether the violation is real
  (compare the numbers against the page image on the left).
- **Detail footer says `stub-model`** — you're in stub mode. Stop, restart the
  server without `INVOICEAUDIT_STUB_EXTRACTOR` set.
- **A row shows FAILED** — open it; the error is rendered on the page. The
  pipeline is designed never to raise (FR-1.5), so a FAILED row is genuinely
  worth reporting.
- **UI won't load / 404 at `/`** — `frontend/dist` is missing. Run
  `cd frontend && npm run build`.
