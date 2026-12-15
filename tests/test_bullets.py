from resume_revision.reader.bullets import split_bullets


def _texts(text):
    return [(b.text, b.section) for b in split_bullets([(1, text)])]


def test_glyph_on_its_own_line_word_export():
    text = "EXPERIENCE\nPwC\n• \nPrepared individual tax returns for clients through CCH software\n•\nReconciled 40 client accounts every month"
    assert [t for t, _ in _texts(text)] == [
        "Prepared individual tax returns for clients through CCH software",
        "Reconciled 40 client accounts every month",
    ]


def test_education_and_skills_bullets_are_not_graded():
    text = ("EDUCATION\n• BS in Biological Engineering, GPA: 4.9/5\nRelevant Experience\n"
            "• Built a cell-sorting pipeline in Python for 3 labs\nSKILLS & TECHNICAL TOOLS\n• Python, SQL, Excel and more")
    out = _texts(text)
    assert out == [("Built a cell-sorting pipeline in Python for 3 labs", "experience")]


def test_dehyphenation():
    text = "PROJECTS\n• Designed a recommen-\ndation engine serving 2k users"
    assert _texts(text)[0][0] == "Designed a recommendation engine serving 2k users"
