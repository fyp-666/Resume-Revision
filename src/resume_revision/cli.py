"""Command line entry point.

    uv run resume-revision read  samples/sample_resume.pdf [--vision] [-o outputs/p1.json]
    uv run resume-revision grade outputs/p1.json [--jd jd.txt] [--mock] [-o outputs/p2.json]
    uv run resume-revision run   samples/sample_resume.pdf [--jd jd.txt] [--vision] [--mock]
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .config import load_settings
from .schemas import ReaderReport


def _client(mock: bool, delay: float = 0.0, strict: bool = False):
    if mock:
        from .grading.mock import MockClient

        return MockClient(delay_s=delay, strict=strict)
    from .llm_client import GeminiClient

    return GeminiClient()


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
            client = _client(args.mock)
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
        members = [PanelMember("mock-a", _client(True, args.mock_delay)),
                   PanelMember("mock-b-strict", _client(True, args.mock_delay * 1.5, strict=True))]
    else:
        c = _client(False)  # one key, two models
        members = [PanelMember(settings.grader_model_a, c), PanelMember(settings.grader_model_b, c)]
    return grade_resume(report, members, jd)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="resume-revision", description="Resume Revision — Phase 1 + 2")
    ap.add_argument("-v", "--verbose", action="store_true", help="debug logs")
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

    p_run = sub.add_parser("run", help="Phase 1 + 2 end to end")
    read_opts(p_run)
    grade_opts(p_run)
    p_run.add_argument("-o", "--out-dir", default="outputs")

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpx2", "httpcore", "google_genai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    settings = load_settings()

    try:
        if args.cmd == "read":
            _emit(_read(args, settings), args.out)
        elif args.cmd == "grade":
            report = ReaderReport.model_validate_json(Path(args.report).read_text(encoding="utf-8"))
            _emit(_grade(report, args, settings), args.out)
        else:
            report = _read(args, settings)
            stem = Path(args.pdf).stem
            _emit(report, f"{args.out_dir}/{stem}.phase1.json")
            _emit(_grade(report, args, settings), f"{args.out_dir}/{stem}.phase2.json")
    except (ValueError, RuntimeError, FileNotFoundError) as e:
        logging.error("%s", e)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
