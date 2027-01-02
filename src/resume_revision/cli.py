"""Command line entry point.

    uv run resume-revision read  samples/sample_resume.pdf [--vision] [-o outputs/p1.json]
    uv run resume-revision grade outputs/p1.json [--jd jd.txt] [--mock] [-o outputs/p2.json]
    uv run resume-revision run   samples/sample_resume.pdf [--jd jd.txt] [--vision] [--mock] [--rewrite]
    uv run resume-revision rewrite outputs/p2.json [--jd jd.txt] [--mock [--plant SCENARIO]] [-o outputs/p3.json]
    uv run resume-revision serve [--mock] [--port 8000] [--public]
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from .config import load_settings
from .schemas import GradingReport, ReaderReport


def _mock_client(delay: float = 0.0, strict: bool = False):
    from .grading.mock import MockClient

    return MockClient(delay_s=delay, strict=strict)


def _real_clients(args, settings):
    from .llm_client import build_clients

    return build_clients(settings, allow_fallback=not args.no_fallback)


def _emit(model, out: str | None) -> None:
    text = model.model_dump_json(indent=2)
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text, encoding="utf-8")
        print(f"wrote {out}", file=sys.stderr)
    else:
        print(text)


def _read(args, settings) -> ReaderReport:
    from .reader import read_resume

    client = None
    if args.vision:
        if args.mock or settings.has_api_key:
            client = _mock_client() if args.mock else _real_clients(args, settings)["vision"]
        else:
            logging.warning("--vision requested but GEMINI_API_KEY is missing: layout review will be skipped")
    return read_resume(
        args.pdf, vision=args.vision, client=client,
        vision_model="mock-vision" if args.mock else settings.vision_model,
        out_dir=args.image_dir, mask_header=args.mask_header,
    )


def _grade(report: ReaderReport, args, settings):
    from .grading import PanelMember, grade_resume

    jd = Path(args.jd).read_text(encoding="utf-8") if args.jd else None
    if args.mock:
        members = [PanelMember("mock-a", _mock_client(args.mock_delay)),
                   PanelMember("mock-b-strict", _mock_client(args.mock_delay * 1.5, strict=True))]
    else:
        c = _real_clients(args, settings)
        members = [PanelMember(settings.grader_model_a, c["grader_a"]), PanelMember(settings.grader_model_b, c["grader_b"])]
    return grade_resume(report, members, jd)


def _rewrite(grading: GradingReport, args, settings, out: str) -> int:
    """Phase 3. Writes <out> + .md when complete, or .partial.json/.md (and exits 1) when a step failed."""
    from .rewrite import ModelRole, rewrite_resume
    from .rewrite.report import output_paths, render_markdown, summary_table

    jd = Path(args.jd).read_text(encoding="utf-8") if args.jd else None
    if args.mock:
        from .rewrite.mock import MockRewriteClient

        c = MockRewriteClient(plant=getattr(args, "plant", None))
        roles = ModelRole("mock-rewriter", c), ModelRole("mock-judge", c)
    else:
        c = _real_clients(args, settings)
        roles = ModelRole(settings.rewriter_model, c["rewriter"]), ModelRole(settings.judge_model, c["judge"])
    report = rewrite_resume(grading, *roles, jd=jd)
    json_path, md_path = output_paths(out, report.completed)
    _emit(report, str(json_path))
    md_path.write_text(render_markdown(report), encoding="utf-8")
    print(f"wrote {md_path}", file=sys.stderr)
    print(summary_table(report), file=sys.stderr)
    if not report.completed:
        f = report.failure
        logging.error("Phase 3 INCOMPLETE: stopped at step '%s' (%s): %s. Partial report: %s. %s",
                      f.failed_step, f.model or "local Layer A", f.error, md_path, f.hint)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="resume-revision", description="Resume Revision — Phases 1-4A")
    ap.add_argument("-v", "--verbose", action="store_true", help="debug logs")
    ap.add_argument("--no-fallback", action="store_true",
                    help="primary key and models only (for benchmarks); goes before the command")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def read_opts(p):
        p.add_argument("pdf", help="path to a PDF resume")
        p.add_argument("--vision", action="store_true", help="send masked page image(s) for layout review (uses quota)")
        p.add_argument("--mask-header", type=float, default=0.0, metavar="FRAC",
                       help="also black out the top FRAC of each page before vision (e.g. 0.12)")
        p.add_argument("--image-dir", default="outputs/masked", help="where masked PNGs are saved for inspection")

    def grade_opts(p):
        p.add_argument("--jd", help="optional job description .txt")
        p.add_argument("--mock", action="store_true", help="offline mock models (no API key, no quota)")
        p.add_argument("--mock-delay", type=float, default=1.0, help="simulated latency for --mock (seconds)")

    p_read = sub.add_parser("read", help="Phase 1: PDF → PII-scrubbed JSON report")
    read_opts(p_read)
    p_read.add_argument("--mock", action="store_true", help="mock vision model")
    p_read.add_argument("-o", "--out")

    p_grade = sub.add_parser("grade", help="Phase 2: Phase-1 JSON → graded bullets + verified_facts")
    p_grade.add_argument("report", help="Phase 1 JSON file")
    grade_opts(p_grade)
    p_grade.add_argument("-o", "--out")

    p_rw = sub.add_parser("rewrite", help="Phase 3: Phase-2 JSON → rewrites checked by Layer A + Layer B")
    p_rw.add_argument("report", help="Phase 2 JSON file")
    p_rw.add_argument("--jd", help="optional job description .txt")
    p_rw.add_argument("--mock", action="store_true", help="offline mock rewriter/judge (no API key, no quota)")
    p_rw.add_argument("--plant", choices=["fake_metric", "scope", "format", "fix_on_retry", "judge_down"],
                      help="with --mock: script a demo scenario on the first bullet")
    p_rw.add_argument("-o", "--out", help="output JSON (default outputs/<resume_id>.phase3.json)")

    p_run = sub.add_parser("run", help="Phase 1 + 2 (+ 3 with --rewrite) end to end")
    read_opts(p_run)
    grade_opts(p_run)
    p_run.add_argument("--rewrite", action="store_true", help="also run Phase 3")
    p_run.add_argument("-o", "--out-dir", default="outputs")

    p_srv = sub.add_parser("serve", help="Phase 4A: REST API on this computer only (docs at /docs)")
    p_srv.add_argument("--mock", action="store_true", help="offline mock models (no API key, no quota)")
    p_srv.add_argument("--port", type=int, default=8000)
    p_srv.add_argument("--public", action="store_true",
                       help="for hosting: reachable from outside; reads PORT, ACCESS_CODE and WEB_ORIGIN from the environment")

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpx2", "httpcore", "google_genai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if args.cmd == "serve":
        import uvicorn

        from .api import create_app

        host, port, extra = "127.0.0.1", args.port, {}
        if args.public:
            code = os.getenv("ACCESS_CODE", "").strip()
            if len(code) < 8:  # without it anyone could use up the model quota
                ap.error("--public needs ACCESS_CODE with at least 8 characters")
            host, port = "0.0.0.0", int(os.getenv("PORT") or args.port)
            extra = {"access_code": code, "web_origin": os.getenv("WEB_ORIGIN", "").strip()}
        uvicorn.run(create_app(mock=args.mock, allow_fallback=not args.no_fallback, **extra), host=host, port=port)
        return 0
    settings = load_settings()

    try:
        if args.cmd == "read":
            _emit(_read(args, settings), args.out)
        elif args.cmd == "grade":
            report = ReaderReport.model_validate_json(Path(args.report).read_text(encoding="utf-8"))
            _emit(_grade(report, args, settings), args.out)
        elif args.cmd == "rewrite":
            if args.plant and not args.mock:
                raise ValueError("--plant only works with --mock")
            grading = GradingReport.model_validate_json(Path(args.report).read_text(encoding="utf-8"))
            return _rewrite(grading, args, settings, args.out or f"outputs/{grading.resume_id}.phase3.json")
        else:
            report = _read(args, settings)
            # Output files are named by the anonymous ID, never by the (possibly named) PDF file.
            _emit(report, f"{args.out_dir}/{report.resume_id}.phase1.json")
            grading = _grade(report, args, settings)
            _emit(grading, f"{args.out_dir}/{report.resume_id}.phase2.json")
            if args.rewrite:
                return _rewrite(grading, args, settings, f"{args.out_dir}/{report.resume_id}.phase3.json")
    except (ValueError, RuntimeError, FileNotFoundError) as e:
        logging.error("%s", e)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
