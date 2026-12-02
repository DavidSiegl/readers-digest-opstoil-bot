"""Private values in text for a language model, replaced by placeholders, and put back in what it writes.

`[review] mask` and `mask_patterns` name what to mask; review.ask masks
each batch before the prompt is built and restores the tags' summaries and
drafts, so the values stay on this machine and the reader still sees them.
"""

import re
from collections.abc import Iterator, Sequence
from typing import Protocol


class Finder(Protocol):
    """What finds the values of one kind: a compiled re.Pattern is one.

    finditer gives its matches in order and without overlaps.
    """

    def finditer(self, text: str, /) -> Iterator[re.Match[str]]: ...


# A phone number's digits after its prefix: short groups (1 to 4 digits;
# 2 to 4 in a national number), each after a separator, then at most one
# long group of 5 digits or more, which is the subscriber number and ends
# it but for a direct-dial extension (-0, -99). So a date, a count or
# "24/7" after a number is not taken as part of it, unless the number was
# written all in short groups. A separator is one of " .-" (" -" in a
# national number), or a slash with or without a space on each side.
def _tail(short: str, sep: str) -> str:
    long = r"\d{5,}(?:-\d{1,5})?"
    return rf"(?:\d{{{short}}}(?:{sep}\d{{{short}}})*(?:{sep}{long})?|{long})"


_SEP, _NATIONAL_SEP = r"(?:[ .-]| ?/ ?)", r"(?:[ -]| ?/ ?)"

# A phone number's shapes: international (+49 30 1234567,
# +49 (0)30 / 1234567, +1 (555) 123-4567), national with a trunk 0 and an
# area code of 2 to 5 digits not starting with 0 (030 1234567,
# 0171 / 1234567, (0221) 12 34 56), and North American (555-123-4567,
# (555) 123-4567). A date such as 02/12/2026 has a 2-digit first group,
# so it never passes for a national number; an id that starts 00 never
# does either. Every repeat needs a separator before its digits, so a
# long run of digits is split in a bounded number of ways and a failed
# match costs linear time, not exponential.
_PHONE = re.compile(
    r"(?<![\w+])"
    rf"(?:\+[1-9]\d{{0,2}}{_SEP}?(?:(?:\(0\)|\(\d{{1,5}}\)){_SEP}?)?{_tail('1,4', _SEP)}"
    rf"|(?:\(0[1-9]\d{{1,4}}\)|0[1-9]\d{{1,4}}){_NATIONAL_SEP}?{_tail('2,4', _NATIONAL_SEP)}"
    r"|(?:\(\d{3}\) ?|\d{3}[-.])\d{3}[-. ]\d{4})"
    r"(?![\w-])"
)


class _Phones:
    """Finds phone numbers: the shapes _PHONE matches, with 7 to 15 digits (E.164's most)."""

    def finditer(self, text: str, /) -> Iterator[re.Match[str]]:
        at = 0
        while m := _PHONE.search(text, at):
            if 7 <= sum(c.isdigit() for c in m[0]) <= 15:
                yield m
                at = m.end()
            else:
                # A number may start inside a match that is not one.
                at = m.start() + 1


# The built-in kinds `[review] mask` may name, by that name, in the order
# they are applied: an email address may hold a phone number, so it is
# masked whole before the phone finder sees it. Each errs towards missing
# a value rather than masking something the model needs: a ticket number,
# a date, a time or a version is never a phone number.
PATTERNS: dict[str, Finder] = {
    "email": re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)+"),
    "phone": _Phones(),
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

    def __init__(self, masks: Sequence[tuple[str, Finder]]):
        """`masks`: (kind, finder) pairs, applied in order; a value an earlier finder masked is not masked again.

        An empty match masks nothing, so a pattern such as \\b is harmless.
        """
        self._masks = tuple(masks)
        # Placeholder -> the value it stands for, and back.
        self._values: dict[str, str] = {}
        self._placeholders: dict[tuple[str, str], str] = {}

    def mask(self, text: str) -> str:
        """`text` with every value a finder finds replaced by its placeholder.

        ⟦ and ⟧ already in `text` become [ and ], also with no masks, so
        that only placeholders this Masker wrote can be restored.
        """
        text = text.replace("⟦", "[").replace("⟧", "]")
        for kind, finder in self._masks:
            # Each placeholder already written is kept out of the next
            # finder's reach: a pattern may match "email" or a digit.
            parts = _BETWEEN_PLACEHOLDERS.split(text)
            text = "".join(p if i % 2 else self._replace(kind, finder, p) for i, p in enumerate(parts))
        return text

    def restore(self, text: str) -> str:
        """`text` with each placeholder this Masker wrote replaced by its value; any other ⟦…⟧ is left as it is."""
        return _PLACEHOLDER.sub(lambda m: self._values.get(m[0], m[0]), text)

    def _replace(self, kind: str, finder: Finder, text: str) -> str:
        out, at = [], 0
        for m in finder.finditer(text):
            if m[0]:
                out += [text[at:m.start()], self._placeholder(kind, m[0])]
                at = m.end()
        return "".join(out) + text[at:]

    def _placeholder(self, kind: str, value: str) -> str:
        if (kind, value) not in self._placeholders:
            n = sum(1 for k, _ in self._placeholders if k == kind) + 1
            p = f"⟦{kind} {n}⟧"
            self._placeholders[kind, value] = p
            self._values[p] = value
        return self._placeholders[kind, value]
