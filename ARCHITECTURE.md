# System Architecture & Design Decisions

> Follows `Architecture_Template.md` and contains only the template's items. A new block is appended when each phase is completed, and key conclusions are synced to the Overall Architecture section at the top.

## Overall Architecture (Updated Each Phase)

- **Current Scope:** A resume reviser that runs on one computer or hosted: a Python pipeline behind a FastAPI backend (Render), with a Next.js page on top (Vercel). It reads a PDF resume → runs deterministic local checks (page count, clickable links, ATS-selectable text, multi-column detection) → scrubs PII before any external call → optionally sends **masked** page images to a multimodal model for layout feedback (Phase 1). The scrubbed text then goes to **two models concurrently**, which grade every bullet on a 5-item Yes/No rubric; Python sums the answers, averages them, routes bullets that need rewriting by rule, and extracts `verified_facts` that Python checks against the original text (Phase 2). Weak bullets are rewritten in **one batch call**, every rewrite passes a **two-layer fact gate** (deterministic Python checks for invented numbers / tools / dates, then an **independent** LLM check for scope inflation), failures get **one retry** with the exact reasons, and a second failure keeps the original bullet; the result is a change report (Phase 3). A **stateless REST API** exposes these steps; every model call has **three-layer failover** (backup key → backup model → OpenAI), and each Accept / Edit / Reject is appended to a feedback log (Phase 4A). A web page shows side-by-side rewrites, collects the decisions and has test pages for Phases 3 and 4; the hosted version needs an access code for anything that calls a real model (Phase 4B). Not done yet: the Google Sheet sink.
- **System Flow / Diagram:**

```
 Browser ──► [C1] Next.js page, 127.0.0.1:3000 or Vercel (Phase 4B): keeps the /analyze result, shows diffs, sends decisions
                 │  POST /analyze (PDF + JD)     POST /rewrite (grading + JD)     POST /feedback (decision)
                 │  hosted: + X-Access-Code header, CORS allows only the Vercel page
                 ▼
             [C2] FastAPI, 127.0.0.1:8000 or Render (Phase 4A): stateless, stores no resume. The CLI runs the same steps without it.
                 │  /analyze = [C3] + [C4]       /rewrite = [C5]                  /feedback = [C6]
                 ▼
                 ┌──────────────────────────── [C3] Reader (Phase 1, fully local) ──────────────────────┐
 resume.pdf ──►  │ 1. PyMuPDF reads the raw PDF: page count / link annotations / text blocks (column-aware) │
                 │ 2. ATS check: chars per page, garbled ratio, multi-column, URLs that aren't linked      │
                 │ 3. PII scrub: email, links, birth date, handles, address, phone, name                   │
                 │ 4. Split bullets; Python assigns stable IDs b1..bn                                       │
                 │ 5. (vision) black out PII by coordinates + pictures / QR codes; unsure → image not sent │
                 │                  ──► [C8] multimodal model → layout notes                              │
                 └───────────────────────────────┬──────────────────────────────────────────────────────┘
                                                 │ ReaderReport JSON (scrubbed_text + bullets, no raw PII)
                                                 ▼
                 ┌──────────────────────────── [C4] Grader (Phase 2) ───────────────────────────────────┐
 (optional)      │ Same prompt ──┬─► [C8] Model A (gemini-3.5-flash-lite) ─┐  asyncio.gather +           │
 jd.txt ───────► │               └─► [C8] Model B (gemini-3.1-flash-lite) ─┘  asyncio.to_thread (concurrent)│
                 │ Python: sum 5 booleans → [a, b] → avg / gap → needs_rewrite = avg<3.5 OR gap>=2         │
                 │ Python: merge + dedupe both models' facts → check each against source → verified_facts │
                 │         (+ dropped_facts)                                                               │
                 └───────────────────────────────┬──────────────────────────────────────────────────────┘
                                                 │ GradingReport JSON (needs_rewrite bullets + verified_facts)
                                                 ▼
                 ┌──────────────────────────── [C5] Rewriter + Fact Gate (Phase 3) ──────────────────────┐
 (optional)      │ 1. [C8] Rewriter (gemini-3.5-flash-lite): ONE batch call for all weak bullets           │
 jd.txt ───────► │ 2. Layer A (Python, ms): numbers / tools / dates / placeholders vs original + facts     │
                 │ 3. Layer B: [C8] independent judge (gemini-3.1-flash-lite), ONE batch call, A-passed:   │
                 │    original + rewrite + facts → scope inflation / misattributed fact / invented outcome │
                 │ 4. Failed set → ONE retry call (same prompt prefix + exact violations) → A → B         │
                 │ 5. Second failure → keep original. Any call/gate failure → partial report + exit 1     │
                 └───────────────────────────────┬──────────────────────────────────────────────────────┘
                                                 ▼
                 RewriteReport: JSON to the page; the CLI also writes <id>.phase3.json/.md (or .partial)
                                                 │ user decides: Accept / Edit / Reject
                                                 ▼
                 [C6] Feedback log (Phase 4A): validate + scrub → append to outputs/feedback.jsonl ──► Phase 5

 [C8] llm_client, behind every model call:
      primary ──► Layer 1: backup key ──► Layer 2: backup Gemini model ──► Layer 3: OpenAI
      broken key → next key;  429 / overload / timeout / bad JSON → next model;  --no-fallback → stop
```

- **Components Built So Far:** `[C3]` Reader (full Phase 1 version), `[C4]` Grader (full Phase 2 version), `[C5]` Rewriter + two-layer fact gate (full Phase 3 version), `[C8]` llm_client (full Phase 4A version with three-layer failover), `[C2]` FastAPI backend, `[C6]` feedback log (local file), `[C1]` Next.js page; `[C1]` and `[C2]` are also deployed (Vercel + Render).

---

## Phase 1: Read & Check the Resume (`[C3]`, starter `[C8]`)

### 1. Goal & Scope
- **Problem solved:** Read the resume with both "a recruiter's eyes" (layout, readability) and "an ATS's eyes" (selectable text, clickable links), and remove personal information before any data leaves the machine.
- **Deliberately out of scope (later phases):**
  - Fully automatic masking that also covers sidebars, footers and headshots (Phase 1 had a basic "box by text coordinates" version; **done in Phase 4A**).
  - Scrubbing location data such as school cities. Street addresses were added in Phase 4A.
  - OCR: an image-only PDF is reported as `image_only`; no text recognition is attempted.
  - Multi-page images: vision sends at most the first 2 pages to save quota.

### 2. Workflow & Data Contract
- **Input:** A PDF file path; optional `--vision`, `--mask-header FRAC`.
- **My Designed Steps:**
  1. **Local checks on the raw PDF** (PyMuPDF): `page_count`; read link annotations with `page.get_links()` and validate their format (`mailto:` email format / `http(s)` domain); extract text by block, detect two columns from a vertical gap (gutter) and order text by column.
  2. **ATS verdict:** a page with no text at all, or fewer than 100 characters and mostly images → no selectable text on that page; no page has text → `image_only`; private-use/replacement characters above 5% → `garbled`. Also reports multi-column layout and the number of URLs written as text but not clickable.
  3. **PII scrub** (Phase 1 version; Phase 4A added more name sources, addresses, handles and birth dates)**:** order is email → URL → phone → name (replacing URLs/emails first stops the phone regex from eating digits inside URLs). The name comes from the PDF metadata `author` plus the first "name-like" line among the first 6 lines of the first page with body text (skipping cover pages and titles such as "Resume Example"; supports ALL CAPS, `A.N.` initials, and 2–4 Chinese characters); each part of the full name is also replaced. The display text of the PDF's own personal links is derived and removed too; in the first 8 header lines, bare domains without http are also removed. Year ranges (`2019 - 2023`) are not mistaken for phone numbers. The file name can contain the candidate's name too, so it is never stored: the report and every output file (JSON, masked PNG) use an anonymous `resume_id` (`resume_` + first 12 hex chars of the PDF's SHA-256; the same file always gets the same ID). The real file name only appears once, in the local terminal log, to match ID ↔ file.
  4. **Bullet splitting:** recognizes lines starting with `• · - * 1.` and similar, plus the Word-export format where the symbol sits alone on one line and the text on the next; wrapped continuation lines are merged back (LaTeX end-of-line hyphens are removed); job-title lines containing years and headings are never treated as continuations. Section headings are detected, and items under Education / Skills / Coursework / Awards are not graded. Python assigns `b1..bn`.
  5. **(Optional) layout feedback:** on an in-memory copy of the PDF, `page.search_for()` finds the coordinates of each PII string plus the rectangles of links; the page is rendered to PNG (1.5x), the boxes are painted black on the pixels (details in Phase 4A), and it is saved to `outputs/masked/` for manual inspection, then sent to the multimodal model in a single request.
- **Starter `llm_client.py` (`[C8]`, Phase 1–3 version; failover was added in Phase 4A):** the only place in the project that calls a model. It reads one `GEMINI_API_KEY` from `.env` and exposes a single entry point, `generate_json(model, prompt, schema, images=None, usage=None)`: it sends the prompt (and any page images) with `temperature=0` and the Pydantic schema as `response_json_schema`, strips Markdown code fences from the reply, and validates it with `schema.model_validate_json()`. Transient 500/503/504 errors are retried twice (after 2s and 6s); 429 (quota used up) fails at once. Phase 3 added the optional `usage` list, which receives each call's prompt / cached / output token counts without changing the return value. About 20 lines of core logic; the reader's vision step and the grader's panel both call only `generate_json`, so neither knows where the key lives or which SDK is used. Why a separate starter: the key stays in one file; tests swap in an offline mock client with the same interface; and Phase 4A could add key → model → provider failover behind the same `generate_json` call.
- **Output Shape:**

```json
{
  "resume_id": "resume_0a0c662d34ff",
  "page_count": 1,
  "links": [{"page": 1, "kind": "linkedin", "uri_redacted": "[LINKEDIN_LINK]", "well_formed": true, "personal": true}],
  "ats": {"status": "ok", "chars_per_page": [768], "pages_without_text": [], "garbled_ratio": 0.0,
          "multi_column_suspected": false, "unlinked_urls_in_text": 0, "notes": []},
  "redactions": {"emails": 1, "phones": 1, "urls": 2, "names": 1, "addresses": 0, "handles": 0, "birth_dates": 0},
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
  - *PII: regex vs model-based scrubbing:* chose regex + heuristics. Scrubbing must happen **before** any external model call; using an external model to scrub is itself a leak. A local NER model (spaCy etc.) is heavier in size and dependencies, so it stays an upgrade option; Phase 4A extended the heuristics instead.
- **When I Would Switch:**
  - If real uploads show that the Phase 4A heuristics miss too many names or places: add local NER.
  - If many users upload scans: add local OCR (e.g. Tesseract) rather than sending unscrubbed images out.
  - With paid multimodal quota: `--vision` could be on by default.

### 4. Known Limitations & Risks
- **Name guessing is heuristic:** since Phase 4A it also finds sidebar and single-word names, but a small name unrelated to the email can be missed, two capitalized words can be mistaken for a name, and other people's names in the body (references) are not handled.
- **Image masking:** since Phase 4A pictures and QR codes are covered automatically, and the image is held back when something can't be located. The masked PNG can still be checked (`outputs/masked/` in the CLI, or on the web page), and `--mask-header 0.12` blacks out a header band as well.
- **Bullet splitting is heuristic:** paragraph-style resumes without bullet symbols yield no items (Phase 2 reports this clearly instead of crashing); wrapped lines starting with a proper noun may split wrongly; continuation lines containing years get cut off.
- **Multi-column detection only recognizes a two-column vertical gap:** three-column or complex table layouts may not be detected.
- **Link `well_formed` is only a syntax check:** URLs are not checked online for 404s (to avoid sending personal links out, and to stay $0 and offline).

---

## Phase 2: Grade Bullets & Save Facts (`[C4]`, starter `[C8]`)

### 1. Goal & Scope
- **Problem solved:** Automatically find weak bullets (vague, unquantified, no impact), and extract one resume-level, verified fact list (tools / metrics / projects) that serves as the "source of truth" Phase 3 rewrites must not go beyond.
- **Deliberately out of scope:** the rewrite itself (Phase 3); retrieval-augmented examples (Phase 5); multi-key / multi-provider failover (done in Phase 4A).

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
  "panel": ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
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
- **Single-model degradation:** if one model fails the report is still produced, but with `panel_complete=false` and "single-model score" in the bullet's `reasons`; only when both fail does it exit with an error. Since Phase 4A this only happens after every backup failed. Evaluation (Phase 5) should run with `--no-fallback` and reject any report with `panel_complete=false`.
- **A model skips a bullet_id:** that bullet is marked `ungraded` and not sent for rewriting; it needs a manual look.
- **Fact verification is mostly literal:** numbers now go through the shared Phase 3 normalizer (`1k` = `1,000`, `two to three` = `2-3`), but tool and project names must still appear verbatim, so a model that writes `Postgres` for a resume's `PostgreSQL` gets that fact dropped (conservative).
- **Free tier returns 503/504 at peak times:** since Phase 4A the next model takes over. With `--no-fallback`, `llm_client` retries 5xx twice (2s, 6s) and fails immediately on 429.
- **Structured output depends on `response_json_schema`:** Gemini's JSON Schema support may change; `llm_client` also strips Markdown code fences and validates strictly with Pydantic, and a validation failure is treated as that model failing.
- **Free-tier model availability changes:** when a model is retired (404) or its quota drops to zero (429), only `.env` needs to change, but switching models changes the scoring scale, so the benchmark must be re-run before Phase 5.

---

## Phase 3: Suggest Rewrites & Catch Made-Up Facts (`[C5]`, starter `[C8]`)

### 1. Goal & Scope
- **Problem solved:** Improve the bullets Phase 2 flagged as weak while guaranteeing the AI never invents numbers, tools, dates, results or a bigger role. A resume is a high-trust document: one fabricated metric can sink an interview, so "no rewrite" is always a safe answer and a wrong rewrite is not.
- **Deliberately out of scope:** multi-key / multi-provider failover, the web diff UI, and letting the user accept or edit individual rewrites (all done in Phase 4); retrieval of good example bullets into the prompt (Phase 5).

### 2. Workflow & Data Contract
- **Input:** Phase 2's `GradingReport` JSON (bullets with `needs_rewrite`, their per-model rubric votes, resume-level `verified_facts`) + the optional JD.
- **My Designed Steps:**
  1. **Batch rewrite (1 call):** every `needs_rewrite` bullet goes to the rewriter in one request, each with its `weak_points` (the rubric items it failed). The prompt allows only facts stated in that bullet; `verified_facts` may be used only for the exact spelling of something the bullet already mentions (tightened in Phase 4A, because facts from other jobs were being moved in). When a number or a concrete detail (which tool, what kind of client) is genuinely missing about work the bullet already describes, it may add **one** placeholder `[ADD: <what to fill in>]` for the user to fill in, and never a number inside it.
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
    {"n": 2, "rewritten": "Executed daily balancing, ...", "layer_a_passed": true, "layer_b_passed": true, "adopted": true, "violations": [],
     "rewriter_used": "gemini-3.5-flash-lite", "judge_used": "gemini-3.1-flash-lite"}
  ]
}
```

  The report also carries `prompt_version`, `completed`, `failure` (`failed_step`, `model`, `error`, `bullet_ids`, `hint`), `skipped`, `stats` (accepted / after retry / kept original / not finished / Layer A and B blocks / placeholders) and `calls`. Statuses: `accepted`, `accepted_after_retry`, `fallback_original`, `not_finished`.

### 3. Key Decision & Trade-Offs
- **Chosen Approach:** Option 1 — batch rewrite + two-layer gate (Python Layer A + independent LLM Layer B) + bounded retry with fallback to the original.
- **Why:**
  1. **The two layers catch different hallucinations.** Python is exact and free for anything countable: an invented `30%` or `NetSuite` is blocked in milliseconds and unit-tested. But "Performed" → "Managed" or "Graded" → "Led grading" adds no new number or name, so only a reader of meaning can catch it; in the second real smoke-test round all 5 Layer B blocks were of this kind, and Layer A blocked none of them.
  2. **The judge must be a different model and see the original.** A model checking its own output in the same pass tends to approve its own hallucinations, so Layer B uses a separate model and a separate call. It gets the original bullet, not just the fact list: facts are resume-wide, so "10+ clients" moved into a bullet that never mentioned clients passes Layer A and is only visible as misattribution next to the original.
  3. **Batching saves quota and keeps one voice.** One call rewrites all weak bullets in a consistent tone; on the free tier (the judge used at the time allowed 20 requests a day) per-bullet calls would be impossible. Partial failure is handled per bullet by the gate, not per call.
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
- **The default judge is now a lighter model:** the original one (`gemini-4-hydrogen`) allows 20 requests a day and was often overloaded, so the default became `gemini-3.1-flash-lite`. It is more lenient: with the current prompt in a 44-case check it caught 14 of 18 bad rewrites and blocked none of the 26 good ones. If every layer fails, the result is a clear partial report, never unchecked rewrites.
- **No implicit cache hits yet:** retry and first prompt share ~2,000 tokens of prefix but cached tokens were 0. With only one retry this costs little; it matters once multi-turn flows arrive.

---

## Phase 4A: Backend API, Failover & Feedback Log (`[C2]`, `[C6]` local version, full `[C8]`)

### 1. Goal & Scope
- **Problem solved:** Turn the Phase 1–3 pipeline into a service other programs can call, keep it working when a model, a key or a whole provider fails, mask personal details anywhere on the page before an image leaves the machine, and save what the user decides about each rewrite for Phase 5.
- **Not done yet:** the Google Sheet sink (feedback goes to a local file). By default the server listens on `127.0.0.1` only; hosting it is part of Phase 4B.

### 2. Workflow & Data Contract
- **Input:** HTTP requests. Errors are explicit: 413 over 10 MB, 415 not a PDF, 422 unreadable PDF or invalid fields, 503 no model answered.

| Endpoint | Takes | Returns |
|---|---|---|
| `GET /health` | – | `status`, `mode` (`mock` / `real`) |
| `POST /analyze` | PDF, optional `jd`, optional `vision` | `reader` (Phase 1), `grading` (Phase 2), `masked_pages` (the exact images the model saw) |
| `POST /rewrite` | `grading` exactly as returned by `/analyze`, optional `jd` | Phase 3 `RewriteReport`; a model failure midway still returns 200 with `completed: false` and `failure` |
| `POST /feedback` | one Accept / Edit / Reject event | 201, one row appended |
| `GET /feedback` | `limit` | the latest rows, newest first |
| `/demo/*` | – | scripted tests for the web page (Phase 4B) |

- **My Designed Steps:**
  1. **Stateless split:** `/analyze` returns `grading` and the caller sends it back to `/rewrite`. The backend stores no resume; the uploaded PDF exists only in a temp folder while it is read. A test continues a run on a brand-new server instance.
  2. **Failover (`FailoverClient`), one chain per role:** primary → **Layer 1** backup Gemini key → **Layer 2** backup Gemini model → **Layer 3** OpenAI.
     - The error decides the next step: a broken key switches key; 429, overload, timeout, a retired model or malformed JSON switch *model*. A quick 500/503 is retried once on the same model first, and if every layer failed quickly because of overload there is one second round.
     - Each attempt waits at most 30 s. Failures are remembered within a request only, so the next request starts from the primary again.
     - `allow_fallback=False` (CLI `--no-fallback`) uses only the primary and stops at the first failure.

     | Role | Primary | Layer 2 | Layer 3 |
     |---|---|---|---|
     | Grader A | `gemini-3.5-flash-lite` | `gemma-4-31b-it` | `gpt-6-luna` |
     | Grader B | `gemini-3.1-flash-lite` | `gemma-4-26b-a4b-it` | `gpt-5.6-luna` |
     | Rewriter | `gemini-3.5-flash-lite` | `gemma-4-31b-it` | `gpt-6-luna` |
     | Judge (Layer B) | `gemini-3.1-flash-lite` | `gemma-4-26b-a4b-it` | `gpt-5.6-luna` |
     | Layout review | `gemini-3.5-flash-lite` | `gemini-3.1-flash-lite` | `gpt-6-luna` |

  3. **Provider differences stay inside `llm_client.py`:** Gemini replies have code fences stripped; OpenAI gets a strict JSON schema, base64 images and `store: false`; refusals and incomplete answers count as failures. Every answer must pass the same Pydantic model, otherwise the next model is tried.
  4. **Automatic masking:** find the content first, then cover it by coordinates, so headers, sidebars and footers work alike. The name comes from the PDF author, the largest text on the page, the email prefix and the first lines; addresses, chat handles and birth dates are now covered too. Boxes are painted on the rendered pixels; pictures (photo, QR code) and dense vector art are covered whole. The image is **not sent** if no name was found, a known detail can't be located, or the page is mostly one picture.
  5. **Feedback log:** fields are validated, contact details typed into an edit are scrubbed, and one line is appended to `outputs/feedback.jsonl`.
- **Output Shape (one feedback row, example values):**

```json
{
  "resume_id": "resume_f566d3862b1e", "bullet_id": "b4",
  "original_bullet": "Worked on a machine learning project for text classification",
  "rewritten_bullet": "Developed a machine learning model for text classification",
  "edited_bullet": "Built a text classification project, contact [EMAIL]",
  "user_action": "edit",
  "grader_scores": [1, 2], "grader_models_used": ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
  "verified_fact_list": {"tools": ["PyTorch", "DistilBERT"], "metrics": ["50,000 labeled support tickets"], "projects": ["ResumeLens"]},
  "rewriter_model_used": "gemini-3.5-flash-lite", "judge_model_used": "gemini-3.1-flash-lite",
  "prompt_version": "0ff4b2e5", "rewrite_status": "accepted",
  "received_at": "2026-12-30T00:15:03+00:00", "mode": "real"
}
```

  `prompt_version` is a hash of the rewriter and judge prompts, so any wording change gives a new value. Every model call also records `provider_used`, `model_used`, `key_slot` and `fallback_triggered`.

### 3. Key Decision & Trade-Offs
- **Chosen Approach:** Hybrid failover (backup key → backup free model → paid OpenAI as the last resort) + an append-only feedback log.
- **Why:**
  1. **A second provider covers what a second key cannot.** Overload and outages hit every key of one provider. OpenAI is called only after all of Gemini failed, so it costs little. In real tests a broken primary key was replaced by the backup in about a second, and with both Gemini keys broken OpenAI answered.
  2. **Independence survives failover.** If the rewriter and the judge (or the two graders) ended up on the same model, the check would be a self-check. Their chains may not share any model, which is why OpenAI uses two; otherwise the request is refused.
  3. **The backup key is for a broken key, not for more quota.** Gemini counts quota per project, so a second key in the same project adds nothing, and using another project to get around a limit may break Google's terms. That is why 429 switches model.
  4. **Feedback is a list of events.** A few hundred rows only ever get appended and are easy to read with Python; Pydantic validation makes up for the missing table schema. It is written by the backend, not the browser, so the storage location stays private and every row is checked and scrubbed.
  5. **Log the models and prompt version now.** With failover, rows can come from different models; without these fields Phase 5 could not tell a better prompt from a swapped model.
- **Alternatives Considered:**
  - *One long endpoint:* simpler to call, but a failed rewrite would throw away the grading, and the user would wait without feedback.
  - *Free providers only as Layer 3:* $0, but free backups are often overloaded at the same time as the primary.
  - *Same-provider key rotation:* consistent output and little code, but no protection against an outage, and see the quota point above.
  - *Hosted database (Postgres):* better for queries and concurrent writes, but needs a schema, credentials and migrations for a few hundred rows.
- **When I Would Switch:**
  - Real users on the hosted version → replace the local file with an external sink such as a Google Sheet, because the free server loses local files whenever it sleeps or restarts.
  - User accounts, heavy concurrent writes or frequent relational queries → Postgres.
  - Steady real traffic → a paid primary model, with the free models as backup.

### 4. Known Limitations & Risks
- **Masking is heuristic:** a small name unrelated to the email, or an unusual address, can be missed. When no name is found only the *image* is held back; the text is still sent, with a log warning. Of 10 public resumes, 8 were processed normally and 2 had no recognizable name.
- **Masked text can still identify someone,** and free-tier Gemini content may be read by human reviewers. Real users must be told and agree first.
- **Output varies with the model that answered.** Backup models differ in strictness, so evaluation must run with `--no-fallback`.
- **Failover guarantees an answer, not speed:** in one real run a grader switched to its backup and grading took about 45 s. The gemma backups time out often.
- **Not tested for real:** 429 (simulated only) and sending an image to OpenAI.
- **`/rewrite` trusts the caller's `grading`:** its format is validated, its origin is not. On the hosted version the access code limits who can call it.

---

## Phase 4B: Web Frontend & Deployment (`[C1]`, live `[C2]`)

### 1. Goal & Scope
- **Problem solved:** Let someone use the whole pipeline without a terminal: upload a resume, see scores and side-by-side rewrites, decide on each one, and check that Phases 3 and 4 behave as claimed; and put it on a public URL without letting strangers use up the model quota.
- **Not done yet:** lasting storage for hosted feedback (Google Sheet), and trials with real users.

### 2. Workflow & Data Contract
- **Input:** a PDF, an optional JD, an optional layout review, and clicks.
- **My Designed Steps:**
  1. `start-demo.cmd` starts FastAPI on port 8000 and Next.js on port 3000. Mock models are the default; `start-demo.cmd real` uses the real ones.
  2. **Revise page (`/`):** calls `/analyze`, then `/rewrite`, and shows redaction counts, scores, verified facts, side-by-side diffs and blocked attempts.
  3. **Decide:** Accept and Reject are one click; Edit opens in place, pre-filled with the rewrite. Each decision is posted to `/feedback`. "Copy all" uses the decisions, and anything undecided stays as the original.
  4. **Test pages:** `/phase-3` asks whether the rewritten *content* is right (planted bad rewrites go through the real gate); `/phase-4` asks whether the *service* is reliable (simulated outages, bad requests, masking, saved feedback). Only the models are scripted. The one exception is the live key switch on `/phase-4`, which calls Gemini and OpenAI.
  5. **Restart-safe:** the page keeps the `/analyze` result in memory and compares the server's instance ID, so after a backend restart it says so and the rewrite can simply be run again.
  6. **Hosting split:** the page is on Vercel (root directory `web/`, `NEXT_PUBLIC_API_URL` = the backend URL); the backend is on Render's free plan, described in `render.yaml` and started with `serve --public`. API keys and the access code exist only as Render environment variables.
  7. **Access code:** in public mode every endpoint needs the `X-Access-Code` header, except `/health`, `/demo/status` and the simulated tests, which call no model and show no user data. The check runs before the request body is read, and the server refuses to start without a code. CORS allows one origin, `WEB_ORIGIN`.
  8. **Cold start:** the free backend sleeps after 15 idle minutes and needs up to about a minute to wake. The page shows a "waking up" strip with a timer and connects by itself; it stops polling in a background tab so that it does not keep the server awake.
- **Output Shape:** the `/feedback` row above; the TypeScript types in `web/components/api.ts` mirror the Pydantic schemas.

### 3. Key Decision & Trade-Offs
- **Chosen Approach:** FastAPI + a lightweight Next.js frontend, talking directly over CORS.
- **Why:**
  1. The core interaction is comparing and editing bullets in place, which needs more control than ready-made widgets give.
  2. One API serves the page and the tests, and Phase 6 can reuse it.
  3. State in the browser means no backend database that holds resumes.
- **Alternatives Considered:**
  - *Streamlit:* one language and far less setup, but it reruns the script on each interaction and ties the interface to the logic. Better for a quick check of the idea.
  - *Local script + Google Forms:* almost no code, but scores, facts and IDs would have to be copied by hand.
  - *Keeping results in `localStorage`:* survives a refresh, but leaves resume content on a shared computer.
  - *Only CORS, or a rate limit, instead of an access code:* CORS does not stop scripts, and an in-memory limit resets whenever the free server sleeps. User accounts would need a database.
  - *OpenAI (failover Layer 3) on the hosted version:* left out, so the public site cannot spend paid balance; the hosted chain ends at Layer 2.
- **When I Would Switch:**
  - Users often lose work by refreshing → `sessionStorage`, which is cleared when the tab closes.
  - Regular users → per-user access and rate limits instead of one shared code, and a paid instance that does not sleep.

### 4. Known Limitations & Risks
- **One shared access code, no rate limit:** anyone who has or guesses the code can use up the Gemini quota, so it must be long and random.
- **Hosted feedback is temporary:** Render's free plan clears local files at every sleep, restart or deploy.
- **Hosted uploads leave the user's computer:** the PDF goes to the server before masking. It is deleted after reading, and the page says so.
- **A page refresh loses the current result.**
- **Types exist twice** (Python and TypeScript) and must be changed together.
- **The page has no automated tests;** the backend tests cover the endpoints it uses. Whether users actually finish giving feedback is unknown.
