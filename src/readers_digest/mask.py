"""Private values in text for a language model, replaced by placeholders, and put back in what it writes.

`[review] mask` and `mask_patterns` name what to mask; review.ask masks
each batch before the prompt is built and restores the tags' summaries and
drafts, so the values stay on this machine and the reader still sees them.
"""

import re
from collections.abc import Sequence

# The built-in kinds `[review] mask` may name, by that name. Each errs
# towards missing a value rather than masking something the model needs:
# a ticket number, a date, a time or a version is never a phone number.
PATTERNS: dict[str, re.Pattern[str]] = {
    "email": re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)+"),
    # International (+49 30 1234567, +1 (555) 123-4567), national with a
    # trunk 0 and an area code of 2 to 5 digits not starting with 0
    # (030 1234567, (0221) 12 34 56), and North American (555-123-4567,
    # (555) 123-4567), each with at least 7 digits. A date such as
    # 02/12/2026 has a 2-digit first group, so it never passes for a
    # national number; an id that starts 00 never does either.
    "phone": re.compile(
        r"(?<![\w+])"
        r"(?=(?:[ ./()+-]{0,3}\d){7})"
        r"(?:\+[1-9]\d{0,2}(?:[ ./-]?(?:\(0\)|\(\d{1,5}\)))?(?:[ ./-]?\d+)+"
        r"|(?:\(0[1-9]\d{1,4}\)|0[1-9]\d{1,4})(?:[ /-]?\d{2,})+"
        r"|(?:\(\d{3}\) ?|\d{3}[-.])\d{3}[-. ]\d{4})"
        r"(?![\w-])"
    ),
}

# What a pattern of `[review] mask_patterns` names its values in a placeholder.
PATTERN_KIND = "private"

# A placeholder: ⟦email 1⟧. The brackets are not those review.unfenced
# writes, so a fence look-alike in a mail never reads as a placeholder.
_PLACEHOLDER = re.compile(r"⟦\w+ \d+⟧")
# Splits text into the stretches between placeholders (even indexes) and the placeholders (odd ones).
_BETWEEN_PLACEHOLDERS = re.compile(f"({_PLACEHOLDER.pattern})")


class Masker:
    """The masking of one prompt: each distinct value gets one placeholder, kept until the answer is restored.

    Placeholders are numbered per kind in the order their values are first
    met, across every mask() call on this Masker.
    """

    def __init__(self, masks: Sequence[tuple[str, re.Pattern[str]]]):
        """`masks`: (kind, pattern) pairs, applied in order; a value an earlier pattern masked is not masked again."""
        self._masks = tuple(masks)
        # Placeholder -> the value it stands for, and back.
        self._values: dict[str, str] = {}
        self._placeholders: dict[tuple[str, str], str] = {}

    def mask(self, text: str) -> str:
        """`text` with every value a pattern finds replaced by its placeholder.

        ⟦ and ⟧ already in `text` become [ and ], so that only placeholders
        this Masker wrote can be restored.
        """
        text = text.replace("⟦", "[").replace("⟧", "]")
        for kind, pattern in self._masks:
            # Each placeholder already written is kept out of the next
            # pattern's reach: a pattern may match "email" or a digit.
            parts = _BETWEEN_PLACEHOLDERS.split(text)
            text = "".join(p if i % 2 else pattern.sub(lambda m, kind=kind: self._placeholder(kind, m[0]), p)
                           for i, p in enumerate(parts))
        return text

    def restore(self, text: str) -> str:
        """`text` with each placeholder this Masker wrote replaced by its value; any other ⟦…⟧ is left as it is."""
        return _PLACEHOLDER.sub(lambda m: self._values.get(m[0], m[0]), text)

    def _placeholder(self, kind: str, value: str) -> str:
        if (kind, value) not in self._placeholders:
            n = sum(1 for k, _ in self._placeholders if k == kind) + 1
            p = f"⟦{kind} {n}⟧"
            self._placeholders[kind, value] = p
            self._values[p] = value
        return self._placeholders[kind, value]
