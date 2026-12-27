# System Architecture & Design Decisions

> Follows `Architecture_Template.md` and contains only the template's items. A new block is appended when each phase is completed, and key conclusions are synced to the Overall Architecture section at the top.

## Overall Architecture (Updated Each Phase)

- **Current Scope:** A locally run Python pipeline. It reads a PDF resume → runs deterministic local checks (page count, clickable links, ATS-selectable text, multi-column detection) → scrubs PII before any external call → optionally sends **masked** page images to a multimodal model for layout feedback (Phase 1). The scrubbed text then goes to **two models concurrently**, which grade every bullet on a 5-item Yes/No rubric; Python sums the answers, averages them, routes bullets that need rewriting by rule, and extracts `verified_facts` that Python checks against the original text (Phase 2). Weak bullets are rewritten in **one batch call**, every rewrite passes a **two-layer fact gate** (deterministic Python checks for invented numbers / tools / dates, then an **independent** LLM check for scope inflation), failures get **one retry** with the exact reasons, and a second failure keeps the original bullet; the result is a JSON + Markdown change report (Phase 3). There is no web API, frontend or deployment yet.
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
                                                 │ GradingReport JSON (needs_rewrite bullets + verified_facts)
                                                 ▼
                 ┌──────────────────────────── [C5] Rewriter + Fact Gate (Phase 3) ──────────────────────┐
 (optional)      │ 1. [C8] Rewriter (gemini-3.5-flash-lite): ONE batch call for all weak bullets           │
 jd.txt ───────► │ 2. Layer A (Python, ms): numbers / tools / dates / placeholders vs original + facts     │
                 │ 3. Layer B: [C8] independent judge (gemini-4-hydrogen), ONE batch call, A-passed only:  │
                 │    original + rewrite + facts → scope inflation / misattributed fact / invented outcome │
                 │ 4. Failed set → ONE retry call (same prompt prefix + exact violations) → A → B         │
                 │ 5. Second failure → keep original. Any call/gate failure → partial report + exit 1     │
                 └───────────────────────────────┬──────────────────────────────────────────────────────┘
                                                 ▼
                 RewriteReport: <id>.phase3.json + <id>.phase3.md  (or <id>.phase3.partial.json/.md)
```

- **Components Built So Far:** `[C3]` Reader (full Phase 1 version), `[C4]` Grader (full Phase 2 version), `[C5]` Rewriter + two-layer fact gate (full Phase 3 version), `[C8]` llm_client (single-key starter version; upgraded to three-layer failover in Phase 4A).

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
  3. **PII scrub:** order is email → URL → phone → name (replacing URLs/emails first stops the phone regex from eating digits inside URLs). The name comes from the PDF metadata `author` plus the first "name-like" line among the first 6 lines of the first page with body text (skipping cover pages and titles such as "Resume Example"; supports ALL CAPS, `A.N.` initials, and 2–4 Chinese characters); each part of the full name is also replaced. The display text of the PDF's own personal links is derived and removed too; in the first 8 header lines, bare domains without http are also removed. Year ranges (`2019 - 2023`) are not mistaken for phone numbers. The file name can contain the candidate's name too, so it is never stored: the report and every output file (JSON, masked PNG) use an anonymous `resume_id` (`resume_` + first 12 hex chars of the PDF's SHA-256; the same file always gets the same ID). The real file name only appears once, in the local terminal log, to match ID ↔ file.
  4. **Bullet splitting:** recognizes lines starting with `• · - * 1.` and similar, plus the Word-export format where the symbol sits alone on one line and the text on the next; wrapped continuation lines are merged back (LaTeX end-of-line hyphens are removed); job-title lines containing years and headings are never treated as continuations. Section headings are detected, and items under Education / Skills / Coursework / Awards are not graded. Python assigns `b1..bn`.
  5. **(Optional) layout feedback:** on an in-memory copy of the PDF, `page.search_for()` finds the coordinates of each PII string plus the rectangles of personal links; redact annotations are added and applied, the page is rendered to PNG (1.5x) and saved to `outputs/masked/` for manual inspection, then sent to the multimodal model in a single request.
- **Starter `llm_client.py` (`[C8]`):** the only place in the project that calls a model. It reads one `GEMINI_API_KEY` from `.env` and exposes a single entry point, `generate_json(model, prompt, schema, images=None, usage=None)`: it sends the prompt (and any page images) with `temperature=0` and the Pydantic schema as `response_json_schema`, strips Markdown code fences from the reply, and validates it with `schema.model_validate_json()`. Transient 500/503/504 errors are retried twice (after 2s and 6s); 429 (quota used up) fails at once. Phase 3 added the optional `usage` list, which receives each call's prompt / cached / output token counts without changing the return value. About 20 lines of core logic; the reader's vision step and the grader's panel both call only `generate_json`, so neither knows where the key lives or which SDK is used. Why a separate starter: the key stays in one file; tests swap in an offline mock client with the same interface; and Phase 4A can upgrade it to key → model → provider failover without touching the reader or the grader.
- **Output Shape:**

```json
{
  "resume_id": "resume_0a0c662d34ff",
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
  "resume_id": "resume_0a0c662d34ff",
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
- **Fact verification is mostly literal:** numbers now go through the shared Phase 3 normalizer (`1k` = `1,000`, `two to three` = `2-3`), but tool and project names must still appear verbatim, so a model that writes `Postgres` for a resume's `PostgreSQL` gets that fact dropped (conservative).
- **Free tier returns 503/504 at peak times:** `llm_client` retries 5xx twice (2s, 6s); 429 means quota is used up and fails immediately without retrying.
- **Structured output depends on `response_json_schema`:** Gemini's JSON Schema support may change; `llm_client` also strips Markdown code fences and validates strictly with Pydantic, and a validation failure is treated as that model failing.
- **Free-tier model availability changes:** when a model is retired (404) or its quota drops to zero (429), only `.env` needs to change, but switching models changes the scoring scale, so the benchmark must be re-run before Phase 5.

---

## Phase 3: Suggest Rewrites & Catch Made-Up Facts (`[C5]`, starter `[C8]`)

### 1. Goal & Scope
- **Problem solved:** Improve the bullets Phase 2 flagged as weak while guaranteeing the AI never invents numbers, tools, dates, results or a bigger role. A resume is a high-trust document: one fabricated metric can sink an interview, so "no rewrite" is always a safe answer and a wrong rewrite is not.
- **Deliberately out of scope:** multi-key / multi-provider failover (Phase 4A); the web diff UI (Phase 4B); retrieval of good example bullets into the prompt (Phase 5); letting the user accept or edit individual rewrites (Phase 4).

### 2. Workflow & Data Contract
- **Input:** Phase 2's `GradingReport` JSON (bullets with `needs_rewrite`, their per-model rubric votes, resume-level `verified_facts`) + the optional JD.
- **My Designed Steps:**
  1. **Batch rewrite (1 call):** every `needs_rewrite` bullet goes to the rewriter in one request, each with its `weak_points` (the rubric items it failed). The prompt allows only facts from that bullet or `verified_facts`; when a number or a concrete detail (which tool, what kind of client) is genuinely missing about work the bullet already describes, it may add **one** placeholder `[ADD: <what to fill in>]` for the user to fill in, and never a number inside it.
  2. **Layer A, deterministic Python (milliseconds):** every number in the rewrite is normalized (`1,000` = `1k`, `doubled` = `2x`, `2-3` = `two to three`, `$1.2M` = `$1,200,000`; units must match, so `20%` ≠ `20 clients`) and must exist in the original bullet or `verified_facts`; dates are checked separately and only against the original bullet; capitalized / CamelCase / symbol tokens are treated as names and must match the original or the fact list through a synonym map (`Postgres` = `PostgreSQL`, `MS Excel` = `Excel`); placeholders are only recognized and skipped, except that a number written inside one (`[ADD: 30%]`) is blocked as an invented number; Phase 1 PII placeholders may not be added; an empty or unchanged rewrite fails.
  3. **Layer B, independent LLM (1 call):** only bullets that passed A are sent, all in one request, to a **different** model with the original bullet, the rewrite and the fact list. It fails pairs for verb upgrade, ownership or scale inflation, invented outcome, a fact moved from elsewhere in the resume, a new tool, changed meaning, or placeholder misuse (a placeholder that asks for an outcome the original never mentions, does not fit the original, replaces existing content, or appears more than once), quoting the exact words. When unsure it fails. Rewording the same work more professionally ("shared results" → "presented findings"), plural/singular changes and word order are explicitly not issues; only a claim of more ownership, scope, seniority or results is.
  4. **Bounded retry (≤1 call):** all failed bullets are retried together. The retry prompt is the first prompt byte-for-byte plus a `RETRY` block with each previous rewrite and the exact violation texts, then Layer A and Layer B run again (≤1 more call). A second failure keeps the original bullet. Hard cap: 4 model calls per resume, 2 attempts per bullet.
  5. **Report:** `<id>.phase3.json` for programs plus `<id>.phase3.md` for people. Blocked attempts stay in the report as "NOT ADOPTED" with their reasons. If any model call fails (after `llm_client`'s own retries) or Layer A throws, the run stops and writes `<id>.phase3.partial.json/.md` instead; its first lines say which step and model failed and why, finished bullets keep their result, unfinished ones keep the original text, and the CLI exits non-zero.
- **Prompt layout:** stable text first so follow-up calls share a prefix: fixed rules and examples → this resume's facts and JD → all bullets → (retry only) the RETRY block; the judge uses fixed rules → facts → pairs. Each `CallRecord` stores prompt / cached tokens and the shared-prefix length.
- **Output Shape (one bullet):**

```json
{
  "bullet_id": "b7",
  "original": "Performed daily balancing, accounts payables, and outstanding receivables utilizing SilverLake internal software program",
  "final": "Executed daily balancing, accounts payables, and outstanding receivables using SilverLake internal software program",
  "status": "accepted_after_retry",
  "placeholders": [],
  "attempts": [
    {"n": 1, "rewritten": "Managed daily balancing, accounts payable, and outstanding receivables using SilverLake internal software",
     "layer_a_passed": true, "layer_b_passed": false, "adopted": false,
     "violations": [{"layer": "B", "kind": "scope_inflation", "scope_type": "verb_upgrade", "span": "Managed",
                     "detail": "Layer B (verb_upgrade): 'Managed' vs original 'Performed': ... upgrades the role to oversight"}]},
    {"n": 2, "rewritten": "Executed daily balancing, ...", "layer_a_passed": true, "layer_b_passed": true, "adopted": true, "violations": []}
  ]
}
```

  The report also carries `completed`, `failure` (`failed_step`, `model`, `error`, `bullet_ids`, `hint`), `skipped`, `stats` (accepted / after retry / kept original / not finished / Layer A and B blocks / placeholders) and `calls`. Statuses: `accepted`, `accepted_after_retry`, `fallback_original`, `not_finished`.

### 3. Key Decision & Trade-Offs
- **Chosen Approach:** Option 1 — batch rewrite + two-layer gate (Python Layer A + independent LLM Layer B) + bounded retry with fallback to the original.
- **Why:**
  1. **The two layers catch different hallucinations.** Python is exact and free for anything countable: an invented `30%` or `NetSuite` is blocked in milliseconds and unit-tested. But "Performed" → "Managed" or "Graded" → "Led grading" adds no new number or name, so only a reader of meaning can catch it; in the second real smoke-test round all 5 Layer B blocks were of this kind, and Layer A blocked none of them.
  2. **The judge must be a different model and see the original.** A model checking its own output in the same pass tends to approve its own hallucinations, so Layer B uses a separate model and a separate call. It gets the original bullet, not just the fact list: facts are resume-wide, so "10+ clients" moved into a bullet that never mentioned clients passes Layer A and is only visible as misattribution next to the original.
  3. **Batching saves quota and keeps one voice.** One call rewrites all weak bullets in a consistent tone; on the free tier (the judge model allows 20 requests a day) per-bullet calls would be impossible. Partial failure is handled per bullet by the gate, not per call.
  4. **One retry, then the original.** The retry sees the exact violation text, which fixed all 3 Layer B blocks on the UMass smoke test; a hard cap of one retry rules out loops and a fallback to the user's own words is always truthful.
  5. **Normalization prevents false alarms:** strict string matching would reject `1,000` → `1k` or `Postgres` → `PostgreSQL`, so numbers are compared as values with units and names through a synonym map. In 3 real resumes, Layer A produced 1 false alarm (a possessive `AI's`), fixed and covered by a test.
- **Alternatives Considered:**
  - *Python fact check only:* zero extra calls and fully deterministic, but misses verb and scope inflation, which was the most common real failure.
  - *Single-shot self-check in the rewrite prompt:* least code, but self-confirmation bias makes it a weak guarantee for a resume.
  - *Per-bullet rewrite:* isolates failures, but multiplies calls by the number of bullets and makes tone inconsistent.
  - *Free-form placeholders such as "[X%]":* led the model to wrap vague outcomes ("improving [ADD: system reliability]"); the prompt now says most bullets need no number, which cut placeholders from 10 to 1 on the same resume. A keyword rule in Layer A for "does this placeholder ask for a number" proved brittle (`[ADD: revenue source]` passed because it contains "revenue"), so that judgment moved to Layer B; Layer A only blocks a number hidden inside a placeholder. Placeholders may now ask for a number or a concrete detail, since their purpose is to make a vague description quantified or specific.
- **When I Would Switch:**
  - If judge quota or latency becomes the bottleneck → Python-only mode with a clear "not scope-checked" label (Option 2 is the documented fallback).
  - With paid quota and long resumes → per-section batches, so one bad answer doesn't force a retry of the whole batch.
  - When retries or multi-turn editing grow long enough to pass the provider's caching threshold → explicit context caching; for now the prefix layout is kept and cached tokens are logged.

### 4. Known Limitations & Risks
- **Name detection is heuristic:** lower-case tools not in the small built-in list (and names that look like ordinary words) slip past Layer A; Layer B's `new_tool` check is the backstop.
- **Layer B is an LLM:** it can be too strict (e.g. "Implemented" vs "Applied" judged a meaning change), which raises the fallback rate, or miss inflation; its verdicts are logged with quoted spans so they can be reviewed.
- **Facts are resume-wide:** Layer A allows any verified fact in any bullet; whether a fact belongs to this bullet is left to Layer B.
- **Free-tier limits:** the default judge (`gemini-4-hydrogen`) allows 20 requests a day and often answers 503/504 at peak; a resume needs 1 (Phase 2) + up to 2 (Phase 3) of them. Failures produce a clear partial report rather than unchecked rewrites; Phase 4A failover should route Layer B to another *independent* model, never to the rewriter.
- **No implicit cache hits yet:** retry and first prompt share ~2,000 tokens of prefix but cached tokens were 0. With only one retry this costs little; it matters once multi-turn flows arrive.
