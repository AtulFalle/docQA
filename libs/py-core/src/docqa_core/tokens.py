"""A cheap, conservative token estimate for budgeting prompts (Discussion #179, G5.2).

No tokenizer is loaded: models differ, and the budget only has to be safe. English averages
about four characters per token; three over-counts on purpose so numbers, code and other
scripts still fit the window.
"""

_CHARS_PER_TOKEN = 3


def estimate_tokens(text: str) -> int:
    """An upper-leaning estimate of the tokens in ``text``."""
    return -(-len(text) // _CHARS_PER_TOKEN)
