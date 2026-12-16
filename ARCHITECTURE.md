# System Architecture & Design Decisions

> Follows `Architecture_Template.md` and contains only the template's items. A new block is appended when each phase is completed, and key conclusions are synced to the Overall Architecture section at the top.

## Overall Architecture (Updated Each Phase)

- **Current Scope:** A locally run Python pipeline. It reads a PDF resume → runs deterministic local checks (page count, clickable links, ATS-selectable text, multi-column detection) → scrubs PII before any external call → optionally sends **masked** page images to a multimodal model for layout feedback (Phase 1). The scrubbed text then goes to **two models concurrently**, which grade every bullet on a 5-item Yes/No rubric; Python sums the answers, averages them, routes bullets that need rewriting by rule, and extracts `verified_facts` that Python checks against the original text (Phase 2). There is no web API, frontend or deployment yet.
- **System Flow / Diagram:**

```
                 ┌──────────────────────────── [C3] Reader (Phase 1, fully local) ──────────────────────┐
 resume.pdf ──►  │ 1. PyMuPDF reads the raw PDF: page count / link annotations / text blocks (column-aware) │
                 │ 2. ATS check: chars per page, garbled ratio, multi-column, URLs that aren't linked      │
                 │ 3. PII scrub: email → links → phone → name (regex + first line / metadata name guess)   │
                 │ 4. Split bullets; Python assigns stable IDs b1..bn                                       │
                 │ 5. (--vision) black-box PII + personal links by coordinates → PNG saved locally         │
                 │                  ──► [C8] multimodal model → layout notes                              │
                 └───────────────────────────────┬──────────────────────────────────────────────────────┘
                                                 │ ReaderReport JSON (scrubbed_text + bullets, no raw PII)
                                                 ▼
                 ┌──────────────────────────── [C4] Grader (Phase 2) ───────────────────────────────────┐
 (optional)      │ Same prompt ──┬─► [C8] Model A (gemini-3.5-flash-lite) ─┐  asyncio.gather +           │
 jd.txt ───────► │               └─► [C8] Model B (gemini-4-hydrogen)    ─┘  asyncio.to_thread (concurrent)│
                 │ Python: sum 5 booleans → [a, b] → avg / gap → needs_rewrite = avg<3.5 OR gap>=2         │
                 │ Python: merge + dedupe both models' facts → check each against source → verified_facts │
                 │         (+ dropped_facts)                                                               │
                 └───────────────────────────────┬──────────────────────────────────────────────────────┘
                                                 ▼
                         GradingReport JSON  ──► (Phase 3: rewrite only bullets with needs_rewrite)
```

- **Components Built So Far:** `[C3]` Reader (full Phase 1 version), `[C4]` Grader (full Phase 2 version), `[C8]` llm_client (single-key starter version; upgraded to three-layer failover in Phase 4A).

---

## Phase 1: Read & Check the Resume (`[C3]`, starter `[C8]`)

### 1. Goal & Scope
- **Problem solved:** Read the resume with both "a recruiter's eyes" (layout, readability) and "an ATS's eyes" (selectable text, clickable links), and remove personal information before any data leaves the machine.
- **Deliberately out of scope (later phases):**
  - Fully automatic coordinate-level masking that also covers sidebars, footers and headshots (the spec puts this in Phase 4A; a basic "box by text coordinates" version exists now).
  - Scrubbing location data such as addresses or school cities (regex can't cover it; see Risks).
  - OCR: an image-only PDF is reported as `image_only`; no text recognition is attempted.
  - Multi-page images: vision sends at most the first 2 pages to save quota.

### 2. Workflow & Data Contract
- **Input:** A PDF file path; optional `--vision`, `--mask-header FRAC`.
- **My Designed Steps:**
  1. **Local checks on the raw PDF** (PyMuPDF): `page_count`; read link annotations with `page.get_links()` and validate their format (`mailto:` email format / `http(s)` domain); extract text by block, detect two columns from a vertical gap (gutter) and order text by column.
  2. **ATS verdict:** a page with no text at all, or fewer than 100 characters and mostly images → no selectable text on that page; no page has text → `image_only`; private-use/replacement characters above 5% → `garbled`. Also reports multi-column layout and the number of URLs written as text but not clickable.
  3. **PII scrub:** order is email → URL → phone → name (replacing URLs/emails first stops the phone regex from eating digits inside URLs). The name comes from the PDF metadata `author` plus the first "name-like" line among the first 6 lines of the first page with body text (skipping cover pages and titles such as "Resume Example"; supports ALL CAPS, `A.N.` initials, and 2–4 Chinese characters); each part of the full name is also replaced. The display text of the PDF's own personal links is derived and removed too; in the first 8 header lines, bare domains without http are also removed. Year ranges (`2019 - 2023`) are not mistaken for phone numbers.
  4. **Bullet splitting:** recognizes lines starting with `• · - * 1.` and similar, plus the Word-export format where the symbol sits alone on one line and the text on the next; wrapped continuation lines are merged back (LaTeX end-of-line hyphens are removed); job-title lines containing years and headings are never treated as continuations. Section headings are detected, and items under Education / Skills / Coursework / Awards are not graded. Python assigns `b1..bn`.
  5. **(Optional) layout feedback:** on an in-memory copy of the PDF, `page.search_for()` finds the coordinates of each PII string plus the rectangles of personal links; redact annotations are added and applied, the page is rendered to PNG (1.5x) and saved to `outputs/masked/` for manual inspection, then sent to the multimodal model in a single request.
- **Starter `llm_client.py` (`[C8]`):** the only place in the project that calls a model. It reads one `GEMINI_API_KEY` from `.env` and exposes a single entry point, `generate_json(model, prompt, schema, images=None)`: it sends the prompt (and any page images) with `temperature=0` and the Pydantic schema as `response_json_schema`, strips Markdown code fences from the reply, and validates it with `schema.model_validate_json()`. Transient 500/503/504 errors are retried twice (after 2s and 6s); 429 (quota used up) fails at once. About 20 lines of core logic; the reader's vision step and the grader's panel both call only `generate_json`, so neither knows where the key lives or which SDK is used. Why a separate starter: the key stays in one file; tests swap in an offline mock client with the same interface; and Phase 4A can upgrade it to key → model → provider failover without touching the reader or the grader.
- **Output Shape:**

```json
{
  "source_file": "sample_resume.pdf",
  "page_count": 1,
  "links": [{"page": 1, "kind": "linkedin", "uri_redacted": "[LINKEDIN_LINK]", "well_formed": true, "personal": true}],
  "ats": {"status": "ok", "chars_per_page": [768], "pages_without_text": [], "garbled_ratio": 0.0,
          "multi_column_suspected": false, "unlinked_urls_in_text": 0, "notes": []},
  "redactions": {"emails": 1, "phones": 1, "urls": 2, "names": 1},
  "scrubbed_text": "[NAME]\n[EMAIL]  |  [PHONE]  |  [URL] ...",
  "bullets": [{"bullet_id": "b1", "text": "Built Redis caching layer in FastAPI reducing API latency by 40% ...", "page": 1, "section": "experience"}],
  "layout": {"status": "skipped", "reason": "vision disabled (run with --vision)", "masked_image_paths": []}
}
```

### 3. Key Decision & Trade-Offs
- **Chosen Approach:** Option 1 — Lightweight Hybrid (deterministic local Python checks + optional multimodal layout feedback).
- **Why:**
  1. Page count, whether links are clickable, and whether text is selectable are 100% accurate and $0 in Python. A vision model can't see invisible failures such as "a Canva image-only PDF is blank to an ATS", and it can't verify hyperlinks.
  2. Layout (white space, density, hierarchy) is invisible to plain text parsing, so an optional vision path is kept.
  3. Vision is optional and degrades gracefully, so running out of free quota doesn't block later phases.
- **Alternatives Considered:**
  - *Pure Multimodal Vision:* least code, but blind to ATS failures and links, and occasionally misreads small numbers (18% vs 13%), which are exactly the facts Phases 2/3 depend on.
  - *Pure Python Parsing:* fast and exact, but blind to layout; multi-column resumes come out in the wrong reading order. I mitigate this with a very light gutter check rather than a complex set of coordinate rules.
  - *PII: regex vs model-based scrubbing:* chose regex + heuristics. Scrubbing must happen **before** any external model call; using an external model to scrub is itself a leak. A local NER model (spaCy etc.) is heavier in size and dependencies, so it is kept as a Phase 4A upgrade option.
- **When I Would Switch:**
  - With real user uploads (Phase 4A): add local NER for names/places, and automatic coordinate masking of sidebars, footers and headshots.
  - If many users upload scans: add local OCR (e.g. Tesseract) rather than sending unscrubbed images out.
  - With paid multimodal quota: `--vision` could be on by default.

### 4. Known Limitations & Risks
- **Name guessing is heuristic:** it only looks at metadata and the first few lines of page one. A sidebar resume with a single-word name (e.g. "Alice") is missed, and two capitalized words like "United Kingdom" can be mistaken for a name; names inside logo images and other people's names in the body (references) are also missed. Addresses are not handled.
- **Image masking depends on text coordinates:** headshots, QR codes and contact details inside images are not masked automatically, so the PNG is always saved locally first. **Look at it before sending**, or use `--mask-header 0.12` to black out a header band as well.
- **Bullet splitting is heuristic:** paragraph-style resumes without bullet symbols yield no items (Phase 2 reports this clearly instead of crashing); wrapped lines starting with a proper noun may split wrongly; continuation lines containing years get cut off.
- **Multi-column detection only recognizes a two-column vertical gap:** three-column or complex table layouts may not be detected.
- **Link `well_formed` is only a syntax check:** URLs are not checked online for 404s (to avoid sending personal links out, and to stay $0 and offline).

---

## Phase 2: Grade Bullets & Save Facts (`[C4]`, starter `[C8]`)

### 1. Goal & Scope
- **Problem solved:** Automatically find weak bullets (vague, unquantified, no impact), and extract one resume-level, verified fact list (tools / metrics / projects) that serves as the "source of truth" Phase 3 rewrites must not go beyond.
- **Deliberately out of scope:** the rewrite itself (Phase 3); retrieval-augmented examples (Phase 5); multi-key / multi-provider failover (Phase 4A).

### 2. Workflow & Data Contract
- **Input:** Phase 1's `ReaderReport` JSON (only `scrubbed_text` and `bullets` are used) + optional JD text.
- **My Designed Steps:**
  1. Build **one shared** prompt: the 5-item Yes/No rubric (strong verb / quantified / specific tool or method / impact / concise; item 3 is industry-neutral, so financial statement analysis, QuickBooks and Python all count) + the bullets with IDs (JSON) + the full text (wrapped in `<<< >>>` and declared as data, not instructions, to reduce prompt injection from the resume). The JD is only used for the optional `jd_relevant` field and does not affect scores.
  2. **One request per model** (rubric grading and fact extraction combined, to save quota). The synchronous SDK calls are wrapped with `asyncio.to_thread` and run concurrently with `asyncio.gather`; each call's start/end time relative to t0 is recorded.
  3. Python sums: each model's 5 booleans → a 0–5 score; `avg = mean(scores)`, `gap = max - min`.
  4. Routing rule: `needs_rewrite = avg < 3.5 OR gap >= 2`, with the trigger written in `reasons`.
  5. Facts: merge and dedupe both models' results → tools/projects must appear in the source text as whole words; every number in a metric must appear in the source (`50,000` and `50000` count as the same number); anything that fails goes to `dropped_facts` with a reason.
- **Output Shape:**

```json
{
  "panel": ["gemini-3.5-flash-lite", "gemini-4-hydrogen"],
  "routing_rule": "needs_rewrite = avg_score < 3.5 OR score_gap >= 2",
  "panel_complete": true,
  "bullets": [
    {"bullet_id": "b1", "text": "Built Redis caching layer ...", "scores": [4, 4], "avg_score": 4.0, "score_gap": 0,
     "needs_rewrite": false, "reasons": [], "votes": [{"model": "...", "score": 4, "answers": {"action_verb": true, "...": "..."}}]},
    {"bullet_id": "b2", "text": "...", "scores": [3, 5], "avg_score": 4.0, "score_gap": 2,
     "needs_rewrite": true, "reasons": ["models disagree (gap 2 >= 2)"]}
  ],
  "verified_facts": {"tools": ["Redis", "FastAPI"], "metrics": ["40% latency reduction"], "projects": ["ResumeLens"]},
  "dropped_facts": [{"category": "tools", "value": "Kafka", "reason": "not found in resume text"}],
  "timing": {"wall_clock_s": 1.50, "sum_of_calls_s": 2.50, "max_call_s": 1.50, "concurrent": true, "calls": ["..."]},
  "jd_provided": false
}
```

### 3. Key Decision & Trade-Offs
- **Chosen Approach:** Option 1 — fixed two-model panel (concurrent) + 5-item Yes/No rubric (summed in Python).
- **Why:**
  1. **Less single-model bias:** different model families have different blind spots (favoring buzzword stuffing / undervaluing infrastructure work), and disagreement is itself a signal that the bullet is ambiguous.
  2. **Yes/No is more stable and easier to debug than a direct 1–5 score:** narrow questions are answered more consistently, and every point traces back to a specific item (Phase 3 can turn it straight into a rewrite hint such as "missing quantification").
  3. **Concurrency doesn't double the wait:** total time ≈ `max(A, B)` rather than `A + B`, which the logs and the `timing.concurrent` field prove directly.
- **Why rewrite on large disagreement too:** `[3, 5]` averages 4.0 and would pass an average-only rule, but opposite opinions mean the bullet reads ambiguously. Rewriting is cheap; missing a weak bullet costs more.
- **Why `verified_facts` lives at the resume level, not inside each bullet:** a rewrite of one bullet may legitimately cite facts from elsewhere in the resume (e.g. tools listed under Skills); each fact is stored once, avoiding duplication and inconsistency; Phase 3's fact gate only needs to check against one list.
- **Why Python verifies the facts:** if a model wrote "Kafka" into the list as a fact, Phase 3's gate would let through a rewrite that invents Kafka. The mock model plants exactly this hallucination, and the tests prove it gets dropped.
- **Alternatives Considered:**
  - *Single model:* half the latency and quota, but no second opinion; worth considering only on a tight budget or for very low latency.
  - *Quota rotation:* stretches free quota, but resumes A and B could be graded by models of different strictness, which breaks the Phase 5 benchmark; not used for grading or evaluation.
  - *One request per bullet:* requests = bullets × 2, which free quota can't sustain; all bullets are graded in one request.
- **When I Would Switch:**
  - If one model's free quota clearly becomes the bottleneck (the panel is limited by the lower-quota model) and paying isn't an option → fall back to a single model, flag it clearly in the report, and re-run the benchmark.
  - With stable paid quota → consider a 3-model panel taking the median.

### 4. Known Limitations & Risks
- **Quota bottleneck:** 2 requests per resume (+1 with vision), limited by the lower-quota model in the panel. Development and tests default to `--mock`; the real API is only run before demos.
- **Single-model degradation:** if one model fails the report is still produced, but with `panel_complete=false` and "single-model score" in the bullet's `reasons`; only when both fail does it exit with an error. In evaluation (Phase 5) this should fail outright instead (matching `allow_fallback=False` in the spec).
- **A model skips a bullet_id:** that bullet is marked `ungraded` and not sent for rewriting; it needs a manual look.
- **Fact verification is literal matching:** synonyms like `Postgres` vs `PostgreSQL` or "doubled" vs "2x" get dropped (conservative). The normalization / synonym table the Phase 3 spec requires will be added then and reused here.
- **Free tier returns 503/504 at peak times:** `llm_client` retries 5xx twice (2s, 6s); 429 means quota is used up and fails immediately without retrying.
- **Structured output depends on `response_json_schema`:** Gemini's JSON Schema support may change; `llm_client` also strips Markdown code fences and validates strictly with Pydantic, and a validation failure is treated as that model failing.
- **Free-tier model availability changes:** when a model is retired (404) or its quota drops to zero (429), only `.env` needs to change, but switching models changes the scoring scale, so the benchmark must be re-run before Phase 5.
