"""High-threshold, non-blocking runtime prose advisories for script-writing tools.

Only flags clear mechanical outliers (repeated 5-grams copied from earlier in the script, heavy
"not X, but Y" antithesis clustering, or dense LLM stock-word clusters) on substantial insertions,
so ordinary writing stays free and unstiffened.
"""

import re
from collections import Counter

from storyline.workspace.text_edit import paragraphs

ADVISORY_MIN_WORDS = 150
REPEATED_NGRAM_SIZE = 5
REPEATED_NGRAM_THRESHOLD = 2
ANTITHESIS_COUNT_THRESHOLD = 3
ANTITHESIS_PER_1K_THRESHOLD = 5.0
STOCK_WORD_DISTINCT_THRESHOLD = 3

PROSE_ADVISORY_ENABLED = True
"""Can be toggled off in A/B evaluations to measure the effect of runtime advisories."""

_WORD = re.compile(r"[a-z]+(?:'[a-z]+)?")
_CONTRACTION = re.compile(r"(?:n't|'[a-z]+)$")
_NOT_X_BUT_Y = re.compile(r"\bnot [^.!?]{3,60} but\b", re.IGNORECASE)
_STOCK_WORDS = frozenset(
    {
        "lighthouse",
        "mara",
        "elias",
        "elara",
        "elian",
        "mira",
        "keeper",
        "clockmaker",
        "ozone",
        "tapestry",
        "symphony",
        "kaleidoscope",
        "labyrinth",
        "whispering",
        "unspoken",
        "palpable",
    }
)


def prose_advisory(new_text: str, *, earlier_script: str = "") -> str | None:
    """Return a concise, non-blocking advisory when ``new_text`` trips high-threshold mechanical outliers."""
    if not PROSE_ADVISORY_ENABLED:
        return None
    tokens = _words(new_text)
    if len(tokens) < ADVISORY_MIN_WORDS:
        return None
    notes: list[str] = []
    repeated = _repeated_5grams(new_text, earlier_script)
    if len(repeated) >= REPEATED_NGRAM_THRESHOLD:
        sample = "; ".join(f'"{phrase}"' for phrase in repeated[:3])
        notes.append(f"phrases repeated verbatim from earlier in script.md ({sample})")
    antithesis_hits = len(_NOT_X_BUT_Y.findall(new_text))
    antithesis_rate = antithesis_hits / len(tokens) * 1000
    if antithesis_hits >= ANTITHESIS_COUNT_THRESHOLD and antithesis_rate >= ANTITHESIS_PER_1K_THRESHOLD:
        notes.append(f'{antithesis_hits} "not X, but Y" constructions in one passage')
    stock_counts = Counter(token for token in tokens if token in _STOCK_WORDS)
    if len(stock_counts) >= STOCK_WORD_DISTINCT_THRESHOLD:
        named = ", ".join(sorted(stock_counts)[:5])
        notes.append(f"clustered stock words ({named})")
    if not notes:
        return None
    return f"Advisory (ignore if intentional; revise with edit_script if accidental): {'; '.join(notes)}."


def _words(text: str) -> list[str]:
    return [_CONTRACTION.sub("", match.group(0)) for match in _WORD.finditer(text.lower())]


def _repeated_5grams(new_text: str, earlier_script: str) -> list[str]:
    if not earlier_script.strip():
        return []
    earlier_ngrams: set[tuple[str, ...]] = set()
    for paragraph in paragraphs(earlier_script):
        tokens = _words(paragraph.text)
        earlier_ngrams.update(tuple(tokens[i : i + REPEATED_NGRAM_SIZE]) for i in range(len(tokens) - REPEATED_NGRAM_SIZE + 1))
    if not earlier_ngrams:
        return []
    seen: list[str] = []
    added: set[tuple[str, ...]] = set()
    for paragraph in paragraphs(new_text):
        tokens = _words(paragraph.text)
        for index in range(len(tokens) - REPEATED_NGRAM_SIZE + 1):
            gram = tuple(tokens[index : index + REPEATED_NGRAM_SIZE])
            if gram in earlier_ngrams and gram not in added:
                added.add(gram)
                seen.append(" ".join(gram))
    return seen
