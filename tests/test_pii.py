from resume_revision.reader.pii import classify_uri, guess_name, scrub_text


def test_scrubs_email_phone_urls():
    raw = "Jane Doe\njane.doe@example.com | +1 (555) 123-4567 | linkedin.com/in/jane | https://github.com/jane"
    r = scrub_text(raw, guess_name(raw))
    for secret in ["jane.doe@", "555", "linkedin.com", "github.com", "Jane", "Doe"]:
        assert secret.lower() not in r.text.lower()
    assert r.summary.emails == 1 and r.summary.phones == 1 and r.summary.urls == 2
    assert r.summary.names >= 1


def test_cn_mobile_and_cjk_name():
    raw = "张三\n电话：138 1234 5678  邮箱 zhangsan@example.cn"
    r = scrub_text(raw, guess_name(raw))
    assert "138" not in r.text and "张三" not in r.text and "zhangsan" not in r.text


def test_dates_and_metrics_are_not_phones():
    raw = "Engineer 2019 - 2023\nReduced latency by 40% for 12,000 users"
    r = scrub_text(raw)
    assert r.text == raw and r.summary.phones == 0


def test_metadata_author_used_for_name():
    r = scrub_text("EXPERIENCE\nWorked with Bob Smith on data", guess_name("EXPERIENCE", "Bob Smith"))
    assert "Bob" not in r.text


def test_classify_uri():
    assert classify_uri("mailto:a@b.co") == ("email", True)
    assert classify_uri("https://www.linkedin.com/in/x")[0] == "linkedin"
    assert classify_uri("https://github.com/x/repo") == ("github", True)


def test_name_skips_title_lines_and_accepts_initials():
    assert guess_name("Accounting Resume Example\nFirst Name Last Name\ncity, state")[0] == "First Name Last Name"
    assert guess_name("A.N. ALUM\n123 Infinity Avenue")[0] == "A.N. ALUM"
    assert guess_name("Last Updated on 21st January 2015\nJane Q Doe\njane@x.com")[0] == "Jane Q Doe"


def test_parts_never_match_inside_placeholder():
    raw = "First Name Last Name\nPrepared tax returns"
    assert "[[NAME]]" not in scrub_text(raw, guess_name(raw)).text


def test_phone_with_bracketed_country_code():
    r = scrub_text("tel:(+82) 10-9030-1843 | x")
    assert "9030" not in r.text and r.summary.phones == 1


def test_bare_domains_only_in_header():
    raw = "Jane Doe\njanedoe-demo.dev | fb.co/jd\nEXPERIENCE\nBuilt ASP.NET services for example.org clients"
    r = scrub_text(raw, guess_name(raw), header_lines=2)
    assert "janedoe-demo.dev" not in r.text and "fb.co/jd" not in r.text
    assert "ASP.NET" in r.text and "example.org" in r.text  # body untouched


def test_link_display_literals():
    from resume_revision.reader.pii import display_variants

    assert display_variants("https://www.janedoe.dev/") == ["www.janedoe.dev", "janedoe.dev"]
    r = scrub_text("portfolio: janedoe.dev", literals=display_variants("https://janedoe.dev"))
    assert "janedoe" not in r.text
