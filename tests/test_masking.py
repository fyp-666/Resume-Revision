"""Phase 4A: automatic masking of sidebars, footers, photos and QR codes. No network."""

import pymupdf
import pytest

from resume_revision.grading.mock import MockClient
from resume_revision.reader import read_resume
from resume_revision.reader.pii import guess_name, names_from_email, scrub_text
from resume_revision.reader.vision import MaskingError, render_masked_pages

# = SIDEBAR_PRIVATE_AREAS in samples/make_samples.py, plus the printed contact lines
PICTURES = [(440, 40, 530, 130), (440, 420, 500, 480), (440, 500, 503, 563), (420, 600, 580, 620)]
SECRETS = ["marisol", "quintero", "example.org", "246-8101", "q88", "maple", "62704", "demo.dev", "2003"]


class SpyClient(MockClient):
    """Remembers the images that would leave the machine."""

    def generate_json(self, model, prompt, schema, images=None, **kw):
        self.images = images
        return super().generate_json(model, prompt, schema, images=images, **kw)


def _all_black(png: bytes, area, zoom=1.5) -> bool:
    pix = pymupdf.Pixmap(png)
    x0, y0, x1, y1 = (int(v * zoom) for v in area)
    return all(pix.pixel(x, y)[:3] == (0, 0, 0) for x in range(x0 + 1, x1 - 1, 3) for y in range(y0 + 1, y1 - 1, 3))


def test_sidebar_text_has_no_personal_details(samples):
    r = read_resume(samples / "sidebar_photo.pdf")
    dump = r.model_dump_json().lower()
    assert [s for s in SECRETS if s in dump] == []
    assert "ASP.NET" in r.scrubbed_text and "Riverbend Transit" in r.scrubbed_text and len(r.bullets) == 3
    s = r.redactions
    assert s.names and s.addresses and s.handles and s.birth_dates


def test_sidebar_image_masks_text_photo_qr_and_footer(samples):
    path = samples / "sidebar_photo.pdf"
    spy = SpyClient()
    assert read_resume(path, vision=True, client=spy).layout.status == "ok"
    page = pymupdf.open(path)[0]
    printed = [r for s in ["MARISOL", "QUINTERO", "mquintero@example.org", "246-8101", "marisol_q88", "42 Maple Street",
                           "62704", "marisolq-demo.dev", "14 March 2003"] for r in page.search_for(s)]
    assert any(r.y0 > 800 for r in printed)  # the footer is among them
    for area in PICTURES + [tuple(r) for r in printed]:
        assert _all_black(spy.images[0], area), area
    kept = page.search_for("Built Python pipeline")[0]
    assert not _all_black(spy.images[0], kept)


def test_rotated_page_is_still_masked(samples, tmp_path):
    doc = pymupdf.open(samples / "sidebar_photo.pdf")
    doc[0].set_rotation(90)
    doc.save(tmp_path / "r.pdf")
    imgs, _ = render_masked_pages(tmp_path / "r.pdf", ["MARISOL"], None)
    check = pymupdf.open(tmp_path / "r.pdf")
    check[0].remove_rotation()
    for rect in check[0].search_for("MARISOL"):
        assert _all_black(imgs[0], rect)


def test_form_fields_are_not_rendered(samples, tmp_path):
    doc = pymupdf.open(samples / "two_column.pdf")
    w = pymupdf.Widget()
    w.field_name, w.field_type, w.field_value = "n", pymupdf.PDF_WIDGET_TYPE_TEXT, "Secret Name"
    w.rect, w.fill_color = pymupdf.Rect(250, 600, 400, 630), (1, 0, 0)
    doc[0].add_widget(w)
    doc.save(tmp_path / "f.pdf")
    imgs, _ = render_masked_pages(tmp_path / "f.pdf", [], None)
    pix = pymupdf.Pixmap(imgs[0])
    assert pix.pixel(480, 920)[:3] == (255, 255, 255)


def test_not_sent_when_something_cannot_be_covered(samples):
    with pytest.raises(MaskingError):
        render_masked_pages(samples / "two_column.pdf", ["Not On The Page"], None)
    with pytest.raises(MaskingError):  # a page that is one big picture
        render_masked_pages(samples / "image_only.pdf", [], None)


def test_not_sent_when_no_name_was_found(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    for i in range(12):
        page.insert_text((50, 60 + 20 * i), f"built service number {i} for the data platform team")
    doc.save(tmp_path / "n.pdf")
    spy = SpyClient()
    r = read_resume(tmp_path / "n.pdf", vision=True, client=spy)
    assert r.layout.status == "skipped" and "name" in r.layout.reason and not hasattr(spy, "images")


def test_name_sources():
    assert guess_name("EXPERIENCE", "Microsoft Office User") == []
    assert guess_name("x", None, ["WORK EXPERIENCE", "José O'Neil"])[0] == "José O'Neil"
    assert guess_name("x", None, ["Alice", "Skill"]) == ["Alice"]
    assert guess_name("x", None, ["Software Engineer"]) == []
    text = "Built APIs\nDana Whitlock\nMerge Data\n{}@example.com"
    for local in ["dana.whitlock", "danawhitlock92", "dwhitlock", "whitlock_dana"]:
        assert names_from_email(text.format(local)) == ["Dana Whitlock"], local


def test_new_kinds_and_false_alarms():
    r = scrub_text("张三\n微信：zhangsan_88\n地址：上海市浦东新区世纪大道100号\n出生日期：2003-05-14", ["张三"], header_lines=8)
    for secret in ["zhangsan", "世纪大道", "2003", "张三"]:
        assert secret not in r.text
    body = ("Migrated 3 Google Drive folders\nBuilt ASP.NET and Socket.IO services\nUsed @property decorators\n"
            "GitHub: Actions, Pages\nShipped 12 May 2024 release\nASP.NET")
    assert scrub_text("\n" * 8 + body, header_lines=8).text.strip() == body
