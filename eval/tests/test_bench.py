"""Benchmark harness pieces that need no running stack."""

import io

import pytest
from pypdf import PdfReader

from docqa_eval.bench.corpus import make_pdf
from docqa_eval.bench.large_docs import Ingested, goals
from docqa_eval.bench.results import GoalResult
from docqa_eval.bench.sampler import parse_memory_stat


def test_generated_pdfs_have_the_requested_pages_and_extractable_text() -> None:
    reader = PdfReader(io.BytesIO(make_pdf(12, tag="run-42")))

    assert len(reader.pages) == 12
    first = reader.pages[0].extract_text()
    assert "Benchmark document run-42" in first
    assert len(first.split()) > 300


def test_the_tag_makes_each_run_unique_and_the_seed_makes_it_repeatable() -> None:
    assert make_pdf(3, tag="a") == make_pdf(3, tag="a")
    assert make_pdf(3, tag="a") != make_pdf(3, tag="b")


def test_cgroup_memory_stat_gives_process_and_total_memory() -> None:
    stat = "anon 104857600\nfile 52428800\nkernel 1048576\n"
    assert parse_memory_stat(stat) == (100.0, 150.0)
    with pytest.raises(ValueError, match="anon"):
        parse_memory_stat("file 1\n")


def test_goal_status_follows_the_target() -> None:
    assert GoalResult("G", "m", 5, "ms", "<=", 10).status == "pass"
    assert GoalResult("G", "m", 11, "ms", "<=", 10).status == "fail"
    assert GoalResult("G", "m", None, "ms", "<=", 10).status == "error"


def test_large_document_goals() -> None:
    small = Ingested(
        pages=100, status="succeeded", seconds=6, peak_anon_mib=400, peak_total_mib=500
    )
    large = Ingested(
        pages=5000, status="succeeded", seconds=120, peak_anon_mib=460, peak_total_mib=560
    )

    by_goal = {r.goal: r for r in goals(small, large)}

    assert by_goal["G1.1"].status == "pass"
    assert (by_goal["G1.2a"].value, by_goal["G1.2a"].status) == (560, "pass")
    assert (by_goal["G1.2b"].value, by_goal["G1.2b"].status) == (1.15, "pass")
    assert (by_goal["G1.3"].value, by_goal["G1.3"].status) == (2500.0, "pass")


def test_a_failed_large_ingest_fails_g1_1_and_has_no_throughput() -> None:
    small = Ingested(
        pages=100, status="succeeded", seconds=6, peak_anon_mib=400, peak_total_mib=500
    )
    large = Ingested(pages=5000, status="failed", seconds=30, peak_anon_mib=900, peak_total_mib=999)

    by_goal = {r.goal: r for r in goals(small, large)}

    assert by_goal["G1.1"].status == "fail"
    assert by_goal["G1.3"].status == "error"


def test_transport_resets_are_reported_apart_from_application_errors() -> None:
    from docqa_eval.bench.client import Answer
    from docqa_eval.bench.query_latency import LoadResult

    answers = [
        Answer(200, 0.01, 0.02, True, 0.0),
        Answer(500, 0.01, 0.02, False, 0.0),
        Answer(200, 0.01, 0.02, False, 0.0),
        Answer(0, None, 0.02, False, 0.0),
    ]
    result = LoadResult(answers, started=0.0, ended=1.0)
    assert (result.errors, result.transport_errors) == (2, 1)
