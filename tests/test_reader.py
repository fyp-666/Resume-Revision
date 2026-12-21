import json

from resume_revision.grading.mock import MockClient
from resume_revision.reader import read_resume


def test_single_column_report(samples):
    r = read_resume(samples / "sample_resume.pdf")
    assert r.page_count == 1
    # links are checked on the RAW pdf, before stripping → still detected
    assert {l.kind for l in r.links} == {"email", "linkedin", "github"}
    assert all(l.well_formed for l in r.links)
    assert r.ats.status == "ok" and not r.ats.multi_column_suspected
    assert [b.bullet_id for b in r.bullets][:3] == ["b1", "b2", "b3"]
    assert len(r.bullets) == 8
    # wrapped bullet lines are joined; the next job title is NOT swallowed
    b3 = r.bullets[2].text
    assert b3.endswith("from 9 per week to 1")
    assert r.layout.status == "skipped"


def test_no_pii_anywhere_in_report(samples):
    dump = read_resume(samples / "sample_resume.pdf").model_dump_json().lower()
    for secret in ["jane", "doe", "example.com", "555", "123-4567", "janedoe"]:
        assert secret not in dump, secret


def test_two_column_detected_and_ordered(samples):
    r = read_resume(samples / "two_column.pdf")
    assert r.ats.multi_column_suspected
    # sidebar is read as one unit instead of interleaving with experience lines
    t = r.scrubbed_text
    assert t.index("SKILLS") < t.index("EDUCATION") < t.index("EXPERIENCE")
    assert len(r.bullets) == 3
    assert r.ats.unlinked_urls_in_text == 1  # email in sidebar is plain text, not a link


def test_image_only_pdf(samples):
    r = read_resume(samples / "image_only.pdf", vision=True, client=MockClient())
    assert r.ats.status == "image_only" and r.bullets == []
    # cannot locate PII on an image → refuse to send it without a header mask
    assert r.layout.status == "skipped" and "image-only" in r.layout.reason


def test_vision_masks_and_degrades(samples, tmp_path):
    ok = read_resume(samples / "sample_resume.pdf", vision=True, client=MockClient(), out_dir=tmp_path)
    assert ok.layout.status == "ok" and len(ok.layout.masked_image_paths) == 1
    failed = read_resume(samples / "sample_resume.pdf", vision=True, client=MockClient(fail=True), out_dir=tmp_path)
    assert failed.layout.status == "failed" and "TimeoutError" in failed.layout.reason
    assert failed.bullets  # text pipeline unaffected by a vision failure
    json.loads(failed.model_dump_json())


def test_outputs_use_anonymous_id_not_file_name(samples, tmp_path):
    import shutil

    named = tmp_path / "Jane_Doe_Resume.pdf"
    shutil.copy(samples / "sample_resume.pdf", named)
    r = read_resume(named, vision=True, client=MockClient(), out_dir=tmp_path / "masked")
    other = read_resume(samples / "sample_resume.pdf")
    assert r.resume_id.startswith("resume_") and len(r.resume_id) == 19
    assert r.resume_id == other.resume_id  # same bytes → same ID, whatever the file is called
    dump = r.model_dump_json().lower()
    assert "jane" not in dump and "doe" not in dump
    assert all("jane" not in p.lower() and r.resume_id in p for p in r.layout.masked_image_paths)
