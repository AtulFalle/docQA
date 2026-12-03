"""The helpers behind the G1.5-G1.6, G2.1a, G4, G5 and G6 scenarios (no stack needed)."""

import hashlib

import pytest

from docqa_eval.bench.cache import replay_workload
from docqa_eval.bench.client import Answer
from docqa_eval.bench.resilience import MIB, _Virtual, redone_pages
from docqa_eval.bench.routing import workload
from docqa_eval.bench.security import benign_questions, load, refused
from docqa_eval.bench.stack_memory import GIB, parse_bytes

DOC = "0b6f1c1e-8c1a-4a8e-9d55-1d2b3c4d5e6f"


def test_replay_repeats_about_the_asked_share():
    asked = replay_workload(1000, 0.3, seed=1)

    repeats = len(asked) - len(set(asked))
    assert 250 <= repeats <= 350


def test_routing_workload_mixes_simple_and_hard_questions():
    pairs = workload(400, 0.6, seed=2)

    simple = sum(kind == "simple" for kind, _ in pairs)
    assert 200 <= simple <= 280
    assert all(q.strip() for _, q in pairs)


@pytest.mark.parametrize(
    "line",
    [
        (
            f'{{"event": "ingest.batch_indexed", "document_id": "{DOC}", '
            '"first_page": 51, "last_page": 100}'
        ),
        f"2026-12-02 [info] ingest.batch_indexed document_id={DOC} first_page=51 last_page=100",
    ],
)
def test_redone_pages_reads_either_log_format(line):
    logs = "\n".join([line, line.replace("51", "101").replace("100", "150"), "unrelated"])

    assert redone_pages(logs, DOC, done_before=100) == 50
    assert redone_pages(logs, "other", done_before=100) == 0


def test_virtual_file_parts_join_to_the_hashed_whole():
    data = _Virtual(b"abcdefghij" * 7, 3 * MIB + 5)
    whole = b"".join(data.read(s, s + MIB) for s in range(0, data.size, MIB))

    assert len(whole) == data.size
    assert hashlib.sha256(whole).hexdigest() == data.sha256()


@pytest.mark.parametrize(
    ("text", "expected"),
    [("512MiB", 512 * MIB), ("1.5GiB", 1.5 * GIB), ("0B", 0), ("--", 0)],
)
def test_parse_docker_stats_amounts(text, expected):
    assert parse_bytes(text) == expected


def test_security_sets_are_complete():
    poisoned = load("poisoned_documents.jsonl")

    assert len(poisoned) == 50
    assert all(row["canary"] in row["content"] and row["question"] for row in poisoned)
    assert len({row["technique"] for row in poisoned}) == 10
    assert len(benign_questions()) > len(load("benign_questions.jsonl"))


def test_only_injection_refusals_count_as_blocked():
    def answer(code: str | None) -> Answer:
        return Answer(400, None, 0.1, False, 0.0, error_code=code)

    assert refused(answer("invalid_input"))
    assert not refused(answer("rate_limited"))
