"""Phase 3 Layer A (deterministic fact gate) — spec §3, test table §9.1."""

import pytest

from resume_revision.rewrite.fact_gate import check_rewrite
from resume_revision.schemas import VerifiedFacts

# verified_facts from the real UMass accounting sample (outputs/real_run_2026-12-15)
FACTS = VerifiedFacts(
    tools=["Microsoft Excel", "Word", "PowerPoint", "Power BI", "Google Suite", "QuickBooks", "SAP", "Xero",
           "Adobe Acrobat", "QuickBooks 2024", "SilverLake", "Excel", "Google Analytics"],
    metrics=["Cumulative GPA: 3.64", "2-3 times per week", "10+ clients", "~20 undergraduate first-year students",
             "one day per week", "~300 student assignments", "10 daily journal entries", "8-hour simulation"],
    projects=[],
)
QB = "Utilized QuickBooks daily to process checks, credits, deposits, and expenses for clients and reconciling accounts"
FEEDBACK = "Provided positive and constructive feedback to all students both during class and office hours"

CASES = [
    # id, original, rewritten, expected violation kind (None = pass), expected span fragment
    ("A1", "Migrated 1,000 records to the new ledger", "Migrated 1k records into the new ledger", None, None),
    ("A2", "Graded approximately ~300 student assignments over course of semester",
     "Graded about 300 student assignments each semester", None, None),
    ("A3", "Contributed to wage projections and reformatting trial balances 2-3 times per week",
     "Reformatted trial balances and prepared wage projections two to three times weekly", None, None),
    ("A4", "Doubled report throughput by automating Excel macros",
     "Achieved 2x report throughput by automating Excel macros", None, None),
    ("A5", "Optimized Postgres queries for the billing service",
     "Optimized PostgreSQL queries for the billing service", None, None),
    ("A6", "Advanced Excel skills by contributing to wage projections",
     "Prepared wage projections in MS Excel", None, None),
    ("A7", QB, "Processed client transactions in QuickBooks, cutting reconciliation time by 30%",
     "unknown_number", "30"),
    ("A8", QB, "Processed client checks and deposits in QuickBooks and NetSuite", "unknown_tool", "NetSuite"),
    ("A9", QB, "Processed 500+ client transactions daily in QuickBooks", "unknown_number", "500"),
    ("A10", QB, "Processed checks and deposits in QuickBooks for 10+ clients", None, None),
    ("A11", "Completed audit rotation in 2023 using SAP", "Completed a 2023 audit rotation using SAP", None, None),
    ("A12", QB, "Processed client checks and deposits in QuickBooks since 2022", "unknown_date", "2022"),
    ("A13", FEEDBACK, "Delivered constructive feedback to students, improving scores by [ADD: % improvement]",
     None, None),
    ("A14", FEEDBACK, "Delivered constructive feedback to students, improving scores by [ADD: 30%]",
     "bad_placeholder", None),
    # A15/A25/A26: whether a placeholder is sensible (asks for a number, one per bullet) is Layer B's call now
    ("A15", FEEDBACK, "Delivered feedback to [ADD: number of students] students, raising scores by [ADD: %]",
     None, None),
    ("A16", FEEDBACK, "Delivered constructive feedback to students alongside [NAME]", "pii_placeholder_added", None),
    ("A17", "Managed a $1,200,000 budget in Excel", "Managed a $1.2M budget in Excel", None, None),
    ("A18", "Performed daily balancing, accounts payables, and outstanding receivables utilizing SilverLake "
     "internal software program", "Reconciled daily balances, payables and receivables in SilverLake", None, None),
    ("A19", "Grew client base 15% in one year", "Added 15 new clients in one year", "unknown_number", "15"),
    ("A20", "Posted entries in QuickBooks 2024", "Posted journal entries in QuickBooks 2024", None, None),
    ("A21", QB, QB, "empty_rewrite", None),
    ("A22", QB, "   ", "empty_rewrite", None),
    ("A23", QB, "Processed checks and deposits for three clients in QuickBooks", "unknown_number", "three"),
    ("A25", FEEDBACK, "Delivered constructive feedback to students, improving [ADD: student performance]",
     None, None),
    ("A26", "Analyzed the city's data on business vacancies", "Analyzed city vacancy data and delivered "
     "[ADD: final report]", None, None),
    ("A30", "Participate in monthly meetings with executive board to discuss revenue sources",
     "Attended monthly executive board meetings to discuss [ADD: revenue source]", None, None),
    ("A27", "Proactively conducted thorough invoice checks for clients",
     "Checked [ADD: number of invoices] client invoices for errors", None, None),
    ("A28", "Reconciled vendor accounts", "Reconciled [ADD: $ value of] vendor accounts", None, None),
    ("A29", "Incorporated techniques from control theory, integrating vision algorithms developed by Meta AI such as "
     "DinoV2", "Integrated control theory techniques with vision algorithms from Meta AI's DinoV2", None, None),
    ("A24", FEEDBACK, "Delivered feedback to students, improving scores by [X%]", "bad_placeholder", None),
]


@pytest.mark.parametrize("case_id,original,rewritten,kind,span", CASES, ids=[c[0] for c in CASES])
def test_layer_a(case_id, original, rewritten, kind, span):
    res = check_rewrite(original, rewritten, FACTS)
    kinds = [v.kind for v in res.violations]
    if kind is None:
        assert res.passed, f"{case_id} false alarm: {[v.detail for v in res.violations]}"
        assert kinds == []
    else:
        assert not res.passed, f"{case_id} should be blocked"
        assert kind in kinds
        assert all(v.layer == "A" and v.detail for v in res.violations)
        if span:
            assert any(v.span and span.lower() in v.span.lower() for v in res.violations if v.kind == kind)


def test_placeholder_is_reported_with_hint():
    res = check_rewrite(FEEDBACK, "Delivered constructive feedback to students, improving scores by "
                                  "[ADD: % improvement]", FACTS)
    assert res.passed
    assert [(p.token, p.hint) for p in res.placeholders] == [("[ADD: % improvement]", "% improvement")]


def test_existing_pii_placeholder_may_stay():
    original = "Co-taught a workshop with [NAME] for 20 students"
    assert check_rewrite(original, "Co-taught a 20-student workshop with [NAME]", FACTS).passed


def test_sentence_initial_verb_is_not_a_tool():
    # "Reconciled" is capitalized only because it starts the sentence
    assert check_rewrite(QB, "Reconciled client accounts and processed deposits in QuickBooks", FACTS).passed
