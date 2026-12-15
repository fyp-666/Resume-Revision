"""Generate dummy sample resumes (fake contact info only) for demos and tests.

    uv run python samples/make_samples.py

Creates:
  sample_resume.pdf  — single column, clickable contact links, mixed-quality bullets
  two_column.pdf     — sidebar layout (tests column-aware reading order)
  image_only.pdf     — scanned/Canva-style: looks fine, zero selectable text
  sample_jd.txt      — a short job description for `grade --jd`
"""

from pathlib import Path

import pymupdf

HERE = Path(__file__).parent
FONT = "helv"
BOLD = "hebo"


def _write(page, x, y, text, size=10, font=FONT):
    page.insert_text((x, y), text, fontsize=size, fontname=font)
    return y + size * 1.45


def _bullets(page, x, y, lines, width_chars=95):
    for line in lines:
        words, cur, first = line.split(), "", True
        for w in words:
            if len(cur) + len(w) + 1 > width_chars:
                y = _write(page, x if first else x + 10, y, ("• " if first else "") + cur)
                cur, first = w, False
            else:
                cur = f"{cur} {w}".strip()
        y = _write(page, x if first else x + 10, y, ("• " if first else "") + cur)
    return y + 4


EXPERIENCE = [
    ("SOFTWARE ENGINEER INTERN, Acme Analytics", "Jun 2024 - Aug 2024", [
        "Built Redis caching layer in FastAPI reducing API latency by 40% for 12k daily users",
        "Helped with testing of the backend services",
        "Migrated 30 cron jobs from a legacy VM to Airflow DAGs, cutting failed nightly runs from 9 per week to 1",
    ]),
    ("RESEARCH ASSISTANT, University Data Lab", "Sep 2023 - May 2024", [
        "Worked on a machine learning project for text classification",
        "Fine-tuned a DistilBERT model in PyTorch on 50,000 labeled support tickets, raising macro-F1 from 0.71 to 0.83",
        "Responsible for various data cleaning tasks",
    ]),
]
PROJECTS = [
    ("PROJECTS", "", [
        "ResumeLens: Streamlit app that parses PDF resumes with PyMuPDF and flags missing keywords for 200+ classmates",
        "Did a personal website",
    ]),
]


def single_column(path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page()  # A4-ish default (595 x 842)
    doc.set_metadata({"author": "Jane Doe", "title": "Resume"})
    y = _write(page, 50, 60, "Jane Doe", 20, BOLD)
    contact = "jane.doe@example.com  |  +1 (555) 123-4567  |  linkedin.com/in/janedoe-demo  |  github.com/janedoe-demo"
    _write(page, 50, y + 2, contact, 9)
    # clickable links over the contact line
    for text, uri in [
        ("jane.doe@example.com", "mailto:jane.doe@example.com"),
        ("linkedin.com/in/janedoe-demo", "https://www.linkedin.com/in/janedoe-demo"),
        ("github.com/janedoe-demo", "https://github.com/janedoe-demo"),
    ]:
        for r in page.search_for(text):
            page.insert_link({"kind": pymupdf.LINK_URI, "from": r, "uri": uri})
    y += 30
    y = _write(page, 50, y, "EXPERIENCE", 12, BOLD)
    for title, dates, lines in EXPERIENCE + PROJECTS:
        if dates:
            _write(page, 50, y, title, 10, BOLD)
            y = _write(page, 430, y, dates, 10)
        else:
            y = _write(page, 50, y + 6, title, 12, BOLD)
        y = _bullets(page, 55, y, lines)
    y = _write(page, 50, y + 6, "SKILLS", 12, BOLD)
    _write(page, 55, y, "Python, SQL, FastAPI, Redis, PyTorch, Airflow, Docker, Git", 10)
    doc.save(path)


def two_column(path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    doc.set_metadata({"author": "Alex Chen"})
    page.draw_rect(pymupdf.Rect(0, 0, 180, 842), color=None, fill=(0.93, 0.95, 0.98))
    y = _write(page, 20, 60, "Alex Chen", 18, BOLD)
    for line in ["alex.chen@example.org", "(555) 987-6543", "www.alexchen-demo.dev", "", "SKILLS", "Go, Kubernetes, gRPC",
                 "PostgreSQL, Terraform", "", "EDUCATION", "B.S. Computer Science", "State University, 2025"]:
        y = _write(page, 20, y, line, 9, BOLD if line.isupper() and line else FONT)
    for r in page.search_for("www.alexchen-demo.dev"):
        page.insert_link({"kind": pymupdf.LINK_URI, "from": r, "uri": "https://www.alexchen-demo.dev"})
    y = _write(page, 200, 60, "EXPERIENCE", 12, BOLD)
    _write(page, 200, y, "BACKEND INTERN, Cloudy Inc.", 10, BOLD)
    y = _write(page, 470, y, "2024 - 2025", 9)
    y = _bullets(page, 205, y, [
        "Designed gRPC rate limiter in Go handling 8,000 requests per second with p99 under 15 ms",
        "Participated in team meetings and code reviews",
        "Wrote Terraform modules that cut staging environment setup time from 2 days to 3 hours",
    ], width_chars=62)
    doc.save(path)


def image_only(src: Path, path: Path) -> None:
    pix = pymupdf.open(src)[0].get_pixmap(matrix=pymupdf.Matrix(2, 2))
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(page.rect, pixmap=pix)
    doc.save(path)


SAMPLE_JD = """Backend Software Engineer Intern
We are looking for an intern to build Python services with FastAPI and PostgreSQL,
improve API latency with caching (Redis), and maintain data pipelines in Airflow.
Experience with Docker and CI is a plus.
"""


if __name__ == "__main__":
    (HERE / "sample_jd.txt").write_text(SAMPLE_JD, encoding="utf-8")
    single_column(HERE / "sample_resume.pdf")
    two_column(HERE / "two_column.pdf")
    image_only(HERE / "sample_resume.pdf", HERE / "image_only.pdf")
    print("wrote samples to", HERE)
