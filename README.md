# Resume Revision & Mock Deep Dive

Stage 1 pipeline, Phase 1 (PDF reader + PII scrub) and Phase 2 (2-model grading panel + verified facts).
Design notes: [ARCHITECTURE.md](ARCHITECTURE.md).

## Quick start (Windows PowerShell / macOS / Linux)

```bash
uv sync                                   # create .venv and install deps
uv run python samples/make_samples.py     # (re)generate dummy sample PDFs
uv run pytest -q                          # offline tests, no API key needed

# real models: copy .env.example to .env and set GEMINI_API_KEY, then
uv run resume-revision read  samples/sample_resume.pdf -o outputs/p1.json
uv run resume-revision grade outputs/p1.json --jd samples/sample_jd.txt -o outputs/p2.json
uv run resume-revision run   samples/two_column.pdf --vision
```

## Local API (Phase 4A, in progress)

```bash
uv run resume-revision serve --mock       # offline mock models; drop --mock to use Gemini
```

Open http://127.0.0.1:8000/docs to try `/health`, `/analyze`, `/rewrite` and `/feedback`. The server only listens on
this computer. `/rewrite` takes the `grading` object returned by `/analyze`; feedback goes to `outputs/feedback.jsonl`.

If a model is overloaded, too slow or out of quota, the next one in its backup list answers (see `.env.example`); every
call records `model_used`, `key_slot` and `fallback_triggered`. Use `resume-revision --no-fallback <command>` for
benchmarks: it stops at the first failure instead of mixing models.

Outputs are named by an anonymous `resume_id` (hash of the PDF), never by the PDF's file name; the terminal log shows which file maps to which ID.
`.env` and `outputs/` are git-ignored. Never commit a real resume or an API key.
