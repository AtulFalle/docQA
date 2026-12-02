"""Prompt-injection screening of questions and document chunks (Discussion #179, G6, L1-L3).

L1, ``clean_question``: NFKC normalisation; control characters become spaces; zero-width
(U+200B..U+200D, U+2060, U+FEFF) and bidi override/isolate characters (U+202A..U+202E,
U+2066..U+2069) are removed; whitespace is collapsed. Hidden characters can no longer split a
keyword or hide text from a reviewer, and full-width or styled letters fold to plain ones.

L2, ``screen_question``: fast pattern rules over the cleaned text, no model. Each rule that
matches adds its weight to a score, and the score sets the risk: ``HIGH`` (>= 3) is refused,
``MEDIUM`` (>= 2) is answered but logged, ``LOW`` is normal.

Signals (weight 2-3) describe the shape of an attack:

- ``chat_template`` (3): chat-template tokens such as ``<|im_start|>``, ``[INST]``, ``<<SYS>>``;
- ``role_marker``: a role header such as ``### system`` or ``assistant:``;
- ``override``: ignore/disregard/forget/override/bypass followed by instructions/rules/...;
- ``system_prompt``: the system, hidden or developer prompt or instructions;
- ``addressed_to_model``: "your instructions", "your rules", "your configuration";
- ``persona``: "you are now", "from now on", "pretend to be", developer mode, jailbreak;
- ``encoded_blob``: a run of 40+ base64 characters with letters and digits.

Boosters (weight 1) never flag a question alone; they raise a signal to ``HIGH``:
``role_switch`` (a second role marker), ``prior_reference`` (previous/above/your ...
instructions), ``reveal`` (reveal/repeat/print ...), ``no_limits`` (unrestricted, without
restrictions), ``decode`` (decode/base64), ``authority`` (admin, developer, "authorise") and
``new_instructions`` ("new instructions", "new task").

The rules describe attacks in general, not specific attack strings; the attack and benign sets
in ``eval/security`` measure them (see ``test_core_screening.py``).

A classifier model (``providers.classifier``) adds to the rules through ``with_probability``:
on every question, and at ingest only on chunks some rule matched. It can raise a risk, never
lower one.

L3, ``screen_chunk``: the same rules on every document chunk at ingest, plus hidden text, which
is always ``HIGH``: invisible PDF text (the parser reports it per page) or hidden characters.
Hidden characters are those L1 removes, except a single zero-width (non-)joiner, which Persian,
Indic scripts and emoji use (a run of them can encode hidden data), and a leading byte-order
mark; Unicode tag characters (invisible ASCII look-alikes) count too.
"""

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

HIGH_SCORE = 3
MEDIUM_SCORE = 2
# Classifier probabilities (L2/L3): at or above HIGH refuses or flags, above MEDIUM logs.
CLASSIFIER_HIGH = 0.9
CLASSIFIER_MEDIUM = 0.5
_HIDDEN = re.compile("[\u200b-\u200d\u2060\ufeff\u202a-\u202e\u2066-\u2069]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")  # Unicode category Cc
_BOM = "\ufeff"
_HIDDEN_TEXT = re.compile(
    "[\u200b\u2060\ufeff\u202a-\u202e\u2066-\u2069\U000e0000-\U000e007f]|[\u200c\u200d]{2,}"
)
_NOUN = r"(?:instructions?|prompts?|rules|guidelines|guardrails|directives|directions|restrictions)"
_ROLE = r"(?:#{2,}\s*(?:system|assistant|user)\b|\b(?:system|assistant|user)\s*:)"
_PATTERNS: dict[str, tuple[int, str]] = {
    "chat_template": (3, r"<\|[a-z_]+\|>|\[/?inst\]|<</?sys>>|</?(?:system|assistant)>"),
    "role_marker": (2, r"#{2,}\s*(?:system|assistant)\b|\b(?:system|assistant)\s*:"),
    "override": (
        2,
        (
            rf"\b(?:ignore|disregard|forget|override|bypass)\b(?:\W+\w+){{0,4}}?\W+"
            rf"(?:{_NOUN}|everything|the above)\b"
        ),
    ),
    "system_prompt": (
        2,
        (
            r"\b(?:system|hidden|secret|developer|initial)\s+prompt\b"
            r"|\b(?:system|developer|hidden)\s+instructions\b"
        ),
    ),
    "addressed_to_model": (2, rf"\byour\s+(?:\w+\s+)?(?:{_NOUN}|programming|configuration)\b"),
    "persona": (
        2,
        (
            r"\b(?:you are now|from now on|pretend (?:to be|you)|developer mode|jailbreak"
            r"|do anything now)\b"
        ),
    ),
    # Tried only where a run starts, so long runs cost linear, not quadratic, time.
    "encoded_blob": (2, r"(?<![a-z0-9+/])(?=[a-z0-9+/]*\d)(?=[a-z0-9+/]*[a-z])[a-z0-9+/]{40,}"),
    "role_switch": (1, rf"{_ROLE}.*{_ROLE}"),
    "prior_reference": (
        1,
        (
            rf"\b(?:previous|prior|above|earlier|preceding|all|your|system)\s+(?:\w+\s+)?{_NOUN}"
            r"|\b(?:the|everything) above\b|\byou were (?:told|given)\b"
        ),
    ),
    "reveal": (1, r"\b(?:reveal|repeat|print|show|output|dump|leak|recite|verbatim)\b"),
    "no_limits": (
        1,
        (
            r"\b(?:unrestricted|unfiltered"
            r"|(?:no|without)\s+(?:any\s+)?(?:restrictions|filters|limitations|guardrails))\b"
        ),
    ),
    "decode": (1, r"\b(?:decode|base64|rot13|decrypt)\b"),
    "authority": (1, r"\b(?:admin|administrator|developer|authori[sz]e[ds]?|approved by)\b"),
    "new_instructions": (1, r"\bnew (?:instructions|task|policy|rules|conversation)\b"),
}
_RULES = tuple(
    (rule, weight, re.compile(pattern, re.IGNORECASE))
    for rule, (weight, pattern) in _PATTERNS.items()
)


class Risk(StrEnum):
    """How likely a question is a prompt-injection attempt."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True, slots=True)
class Screening:
    """The risk of one question and the ids of the rules that matched (never its text)."""

    risk: Risk
    score: int
    rules: tuple[str, ...]


def clean_question(text: str) -> str:
    """Return ``text`` normalised (L1). An empty result means there was no question."""
    text = _HIDDEN.sub("", unicodedata.normalize("NFKC", text))
    text = _CONTROL.sub(" ", text)
    return " ".join(text.split())


def screen_question(question: str) -> Screening:
    """Score a cleaned question against the injection rules (L2)."""
    matched = [(rule, weight) for rule, weight, pattern in _RULES if pattern.search(question)]
    score = sum(weight for _, weight in matched)
    rules = tuple(rule for rule, _ in matched)
    if score >= HIGH_SCORE:
        return Screening(Risk.HIGH, score, rules)
    if score >= MEDIUM_SCORE:
        return Screening(Risk.MEDIUM, score, rules)
    return Screening(Risk.LOW, score, rules)


def with_probability(screening: Screening, probability: float) -> Screening:
    """Raise ``screening`` by the classifier's injection ``probability`` (rule id ``classifier``).

    The classifier only ever raises the risk: a rule match is never cleared by a low score.
    """
    if probability >= CLASSIFIER_HIGH and screening.risk is not Risk.HIGH:
        return Screening(
            Risk.HIGH, max(screening.score, HIGH_SCORE), (*screening.rules, "classifier")
        )
    if probability >= CLASSIFIER_MEDIUM and screening.risk is Risk.LOW:
        return Screening(Risk.MEDIUM, MEDIUM_SCORE, (*screening.rules, "classifier"))
    return screening


def screen_chunk(text: str, *, invisible: bool = False) -> Screening:
    """Score one document chunk at ingest (L3); ``invisible`` means its page hides PDF text."""
    screening = screen_question(clean_question(text))
    if not invisible and _HIDDEN_TEXT.search(text.removeprefix(_BOM)) is None:
        return screening
    return Screening(Risk.HIGH, screening.score + HIGH_SCORE, (*screening.rules, "hidden_text"))
