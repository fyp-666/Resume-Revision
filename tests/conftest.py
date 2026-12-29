import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def samples(tmp_path_factory):
    """Build the dummy sample PDFs fresh into a temp dir."""
    spec = importlib.util.spec_from_file_location("make_samples", ROOT / "samples" / "make_samples.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    d = tmp_path_factory.mktemp("samples")
    mod.single_column(d / "sample_resume.pdf")
    mod.two_column(d / "two_column.pdf")
    mod.sidebar_photo(d / "sidebar_photo.pdf")
    mod.image_only(d / "sample_resume.pdf", d / "image_only.pdf")
    return d
