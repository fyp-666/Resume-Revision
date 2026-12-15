"""Download the public sample resumes used for real-format testing.

    uv run python samples/fetch_external.py

Files go to samples/external/ (git-ignored: they belong to their publishers,
so we keep only this list of links in the repo). All are published as
templates or career-center samples with fictional or placeholder people.
"""

import urllib.request
from pathlib import Path

OUT = Path(__file__).parent / "external"
UC = "https://cdn.uconnectlabs.com/wp-content/uploads/sites/123/2025/05"
SOURCES = {
    # name: (url, why it is in the set)
    "UNLV-Accounting.pdf": ("https://www.unlv.edu/sites/default/files/media/document/2026-11/Business-Accounting-Resume.pdf",
                            "accounting, Word export, glyph+text on one line, placeholder name"),
    "UMass-CorporateAccounting.pdf": ("https://cdn.success.isenberg.umass.edu/wp-content/uploads/sites/115/2023/07/"
                                      "Corporate-Accounting-Resume-Sample-updated-SU25.pdf",
                                      "accounting, Word export, bullet glyph alone on its own line"),
    "UCI-MFIN-Finance.pdf": ("https://career.uci.edu/wp-content/uploads/2021/05/Merage-MFIN-Sample-Resume.pdf",
                             "finance master's, Adobe export"),
    "MITCAPD-Alum-1.pdf": (f"{UC}/MITCAPD-Alum-1.pdf", "career changer: finance -> health tech, 2 pages + cover page"),
    "MITCAPD-Undergraduate.pdf": (f"{UC}/MITCAPD-Undergraduate.pdf", "biology / pharma consulting, cover page"),
    "MastersResume_PublicDevelopment-1.pdf": (f"{UC}/MastersResume_PublicDevelopment-1.pdf", "real estate / public development"),
    "MITCAPD-PhDIII.pdf": (f"{UC}/MITCAPD-PhDIII.pdf", "PhD -> consulting, paragraph style (no bullets)"),
    "UG-Resume-with-Projects-1.pdf": (f"{UC}/UG-Resume-with-Projects-1.pdf", "CS undergrad, Google-Docs style"),
    "AltaCV_sample.pdf": ("https://raw.githubusercontent.com/liantze/AltaCV/main/sample.pdf",
                          "LaTeX two-column template, lorem-ipsum content"),
    "twenty.pdf": ("https://raw.githubusercontent.com/spagnuolocarmine/TwentySecondsCurriculumVitae-LaTex/master/"
                   "Twenty-Seconds_cv.pdf", "LaTeX sidebar CV, fictional person, no bullets"),
}

if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for name, (url, why) in SOURCES.items():
        dest = OUT / name
        if dest.exists():
            print(f"skip  {name}")
            continue
        try:
            urllib.request.urlretrieve(url, dest)
            print(f"ok    {name}  ({why})")
        except Exception as e:  # a career-center page may move; the rest still download
            print(f"FAIL  {name}: {e}")
