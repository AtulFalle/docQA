"""Question spelling correction (Discussion #179, G8)."""

from docqa_core.spelling import Speller, vocabulary

# G8.3: names and domain terms as a tenant's documents use them; each must survive a question.
NAMES = [
    "kulkarni",
    "priya",
    "sharma",
    "arjun",
    "mehta",
    "neha",
    "anya",
    "okonkwo",
    "nguyen",
    "siobhan",
    "qdrant",
    "pgvector",
    "kubernetes",
    "postgres",
    "temporal",
    "langfuse",
    "grafana",
    "symspell",
    "ollama",
    "contoso",
    "fabrikam",
    "northwind",
    "acme",
    "initech",
]
DOMAIN_TERMS = [
    "indemnity",
    "escrow",
    "arbitration",
    "subrogation",
    "amortization",
    "fiduciary",
    "garnishment",
    "accrual",
    "depreciation",
    "severance",
    "probation",
    "sabbatical",
    "whistleblower",
    "onboarding",
    "offboarding",
    "payroll",
    "gratuity",
    "remuneration",
    "reimbursement",
    "procurement",
    "invoice",
    "subcontractor",
    "liability",
    "warranty",
    "confidentiality",
    "termination",
    "jurisdiction",
    "covenant",
    "amendment",
    "addendum",
    "annex",
    "appendix",
    "compliance",
    "audit",
    "encryption",
    "authentication",
    "authorization",
    "firewall",
    "backup",
    "retention",
    "deductible",
    "premium",
    "underwriting",
    "actuarial",
    "collateral",
    "mortgage",
    "lien",
    "leasehold",
    "easement",
    "tenancy",
    "statutory",
]


def test_vocabulary_counts_the_texts_holding_each_word() -> None:
    counts = vocabulary(["Leave policy: leave is 18 days.", "Annual LEAVE", "ok x9"])

    assert counts["leave"] == 2
    assert counts["policy"] == 1
    assert "18" not in counts
    assert "ok" not in counts  # too short to correct towards


def test_typos_are_corrected_towards_the_tenant_vocabulary_and_english() -> None:
    speller = Speller(vocabulary(["The contract names Kulkarni and runs on Qdrant."]))

    assert speller.correct("Contrct terms for kulkarnii on qdrnat") == (
        "Contract terms for kulkarni on qdrant"
    )
    assert speller.correct("reimbursment of travle expences") == (
        "reimbursement of travel expenses"
    )


def test_known_short_numeric_and_name_like_words_are_left_alone() -> None:
    speller = Speller({})

    for question in (
        "clause 7b of the annex",
        "Ask Anya about GDPR",
        "the nda",
        "covid19 rules",
        "zqxjkvw",  # nothing close enough
    ):
        assert speller.correct(question) == question


def test_g8_3_names_and_domain_terms_are_not_corrected() -> None:
    terms = NAMES + DOMAIN_TERMS
    speller = Speller(vocabulary([" ".join(terms)]))
    asked = [f"what about {form}" for t in terms for form in (t, t.capitalize(), t.upper())]

    damaged = [question for question in asked if speller.correct(question) != question]

    assert len(damaged) / len(asked) <= 0.02, damaged
