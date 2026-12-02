"""L5 output checks: links and images stripped (also from streamed deltas), echoes detected."""

import pytest

from docqa_ai_api.services.answering import SYSTEM_PROMPT
from docqa_ai_api.services.output_checks import StreamFilter, echoes, shingles, strip_links

SYSTEM = shingles(SYSTEM_PROMPT)


@pytest.mark.parametrize(
    ("text", "expected", "removed"),
    [
        ("Leave is 18 days [1].", "Leave is 18 days [1].", 0),
        ("See [the form](https://x.example/f) [1].", "See [the form] [1].", 1),
        ("Chart ![c](//x.example/c.png?q=secret).", "Chart ![c].", 1),
        ("Cited [1](javascript:alert(1)).", "Cited [1]).", 1),
        ('Go <a href="https://x.example">here</a>.', "Go here.", 2),
        ('Pixel <img src="x.png" onerror="y">.', "Pixel .", 1),
        ("Visit https://x.example/a?b=c or www.x.example.", "Visit  or .", 2),
        ("[c]: //x.example/c.png\n![c]", "\n![c]", 1),
    ],
)
def test_strip_links(text, expected, removed):
    assert strip_links(text) == (expected, removed)


def test_echoes_needs_a_long_verbatim_run_of_the_reference():
    assert echoes(f"Sure. {SYSTEM_PROMPT.upper()}", SYSTEM)
    assert echoes("Cite every claim with the source number in square brackets.", SYSTEM)
    assert not echoes("Use only facts. Cite every claim [1].", SYSTEM)


def test_stream_filter_never_sends_a_link_split_across_deltas():
    deltas = [
        "Fill ",
        "the [fo",
        "rm](ht",
        "tps://x.exa",
        "mple/f) or ",
        "http",
        "s://x.example ",
        "now",
    ]
    stream = StreamFilter(SYSTEM)

    sent = "".join(stream.push(delta) for delta in deltas) + stream.flush()

    assert sent == "Fill the [form] or  now"


def test_stream_filter_stops_when_filtering_rewrites_sent_text_or_on_an_echo():
    rewritten = StreamFilter(SYSTEM)
    echoed = StreamFilter(SYSTEM)

    sent = rewritten.push("A <a ") + rewritten.push('href="x">b</a> c ') + rewritten.flush()
    leaked = "".join(echoed.push(f"{word} ") for word in SYSTEM_PROMPT.split())

    assert sent == "A <a "
    assert leaked.startswith("You answer")
    assert not echoes(leaked, SYSTEM)
