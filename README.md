# Resume Revision & Mock Deep Dive

Resume reviser (Phases 1–4): reads a PDF and masks personal details, grades each bullet with two models, rewrites the
weak ones behind a two-layer fact check, and shows the result on a web page, locally or hosted.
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

## Local API (Phase 4A)

```bash
uv run resume-revision serve --mock       # offline mock models; drop --mock to use Gemini
```

Open http://127.0.0.1:8000/docs to try `/health`, `/analyze`, `/rewrite` and `/feedback`. The server only listens on
this computer. `/rewrite` takes the `grading` object returned by `/analyze`; feedback goes to `outputs/feedback.jsonl`.

If a model is overloaded, too slow or out of quota, the next one in its backup list answers, and OpenAI when all of Gemini
is down and `OPENAI_API_KEY` is set (see `.env.example`). The backup key is only used when the primary key is broken, never to get more quota. Every
call records `model_used`, `key_slot` and `fallback_triggered`. Use `resume-revision --no-fallback <command>` for
benchmarks: it stops at the first failure instead of mixing models.

## Local web page

`start-demo.cmd` starts the backend and the Next.js page in `web/`, then opens http://127.0.0.1:3000. It uses simulated
models; `start-demo.cmd real` uses Gemini. Both servers only listen on this computer.

- **改简历**: upload, masking, scores, verified facts, side-by-side rewrites, blocked attempts, Accept / Edit / Reject.
- **测试 Phase 3**: is the rewritten *content* right? Planted bad rewrites go through the real fact gate and retry flow.
- **测试 Phase 4**: is the *service* reliable? Simulated outages, bad requests, image masking, saved feedback.

The test pages script only the models (`src/resume_revision/demo.py`), so they are repeatable and use no quota.
The exception is the live switch on the Phase 4 page: it calls Gemini and OpenAI with the keys in `.env`.

First-time setup: Node.js 20.9 or newer, either installed or unpacked to `.tools/node`, then `npm install` in `web/`.
After changing code in `web/`, run `npm run build` there, or use `npm run dev`.

## Deployment

1. **Backend on Render** (free plan): New > Blueprint, pick this repository. `render.yaml` holds the settings; Render asks for
   `GEMINI_API_KEY`, `ACCESS_CODE` (at least 8 characters, better long and random) and `WEB_ORIGIN` (the page's URL from step 2).
2. **Page on Vercel**: import this repository, set Root Directory to `web` and `NEXT_PUBLIC_API_URL` to the Render URL.
3. Set `WEB_ORIGIN` on Render to the Vercel URL, without a trailing slash, and redeploy.

Visitors need the access code for anything that calls a real model or shows feedback; the simulated tests are open. The free
backend sleeps when idle, takes up to about a minute to wake, and loses saved feedback each time.

Outputs are named by an anonymous `resume_id` (hash of the PDF), never by the PDF's file name; the terminal log shows which file maps to which ID.
`.env` and `outputs/` are git-ignored. Never commit a real resume or an API key.
