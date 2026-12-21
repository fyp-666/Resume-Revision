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

Outputs are named by an anonymous `resume_id` (hash of the PDF), never by the PDF's file name; the terminal log shows which file maps to which ID.
`.env` and `outputs/` are git-ignored. Never commit a real resume or an API key.
