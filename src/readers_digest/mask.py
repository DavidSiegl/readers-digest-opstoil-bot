"""Private values in text for a language model, replaced by placeholders, and put back in what it writes.

`[review] mask` and `mask_patterns` name what to mask; review.ask masks
each batch before the prompt is built and restores the tags' summaries and
drafts, so the values stay on this machine and the reader still sees them.
"""

import re
from collections.abc import Iterator, Sequence
from itertools import accumulate
from typing import Protocol


class Finder(Protocol):
    """What finds the values of one kind: a compiled re.Pattern is one.

    finditer gives its matches in order and without overlaps.
    """

    def finditer(self, text: str, /) -> Iterator[re.Match[str]]: ...


# A run of digit groups that may hold phone numbers: digits joined by
# single separators (one of " .-", or a slash or parenthesis with or
# without a space on each side), with a leading + or ( kept. Each group is
# taken whole (\d++) and every repeat needs a separator, so a run costs
# linear time to find, and a group touching a letter ends it.
_RUN = re.compile(r"(?<![\w+])[+(]?\d++(?:(?:[ .-]| ?/ ?| ?\( ?| ?\) ?)\d++)*(?!\w)")
_GROUP = re.compile(r"\d+")
# A Match for a span of text, since a Finder gives matches: _SPAN.fullmatch(text, start, end).
_SPAN = re.compile(r"(?s:.+)")
# The fewest digits a number needs to be masked, and the most it may have (E.164's limit).
_MIN_DIGITS, _MAX_DIGITS = 7, 15


class _Phones:
    """Finds phone numbers, erring towards masking: no part of a number in a run reaches the model.

    A number starts with a + (international: +49 30 1234567,
    +49 (0)30 / 1234567, +1 (555) 123-4567), with a group of 3 digits or
    more of a trunk 0 and an area code not starting with 0 (030 1234567,
    0171 / 1234567, (0221) 12 34 56), or as a North American 3-3-4
    (555-123-4567). It takes as many of the groups that follow as keep it
    to 15 digits, and has at least 7. It ends early only where a second
    number of 7 digits or more starts. So a date or a count right after a
    number may be masked with it; a date (02/12/2026), a time, a version
    or an id starting 00 never starts one.
    """

    def finditer(self, text: str, /) -> Iterator[re.Match[str]]:
        for run in _RUN.finditer(text):
            yield from (_SPAN.fullmatch(text, s, e) for s, e in _numbers(text, run))


def _numbers(text: str, run: re.Match[str]) -> Iterator[tuple[int, int]]:
    """The (start, end) in `text` of each phone number in `run`, a match of _RUN, as _Phones describes them."""
    groups = [g.span() for g in _GROUP.finditer(text, run.start(), run.end())]
    sizes = [e - s for s, e in groups]
    # The digits from each group to the run's end.
    rest = list(accumulate(reversed(sizes)))[::-1]

    def starts(k: int) -> bool:
        g = text[groups[k][0]:groups[k][1]]
        if k == 0 and text[run.start()] == "+":
            return True
        if len(g) >= 3 and g[0] == "0" and g[1] != "0":
            return True
        return sizes[k:k + 3] == [3, 3, 4] and g[0] in "23456789"

    i = 0
    while i < len(groups):
        # The last group of the number starting at group i, if one does.
        last, n = None, 0
        if starts(i):
            for k in range(i, len(groups)):
                if k > i and n >= _MIN_DIGITS and starts(k) and rest[k] >= _MIN_DIGITS:
                    break
                if n + sizes[k] > _MAX_DIGITS:
                    break
                n += sizes[k]
                if n >= _MIN_DIGITS:
                    last = k
        if last is None:
            i += 1
            continue
        s, e = groups[i][0], groups[last][1]
        if s > run.start() and text[s - 1] in "+(":
            s -= 1
        if e < run.end() and text[e] == ")":
            e += 1
        yield s, e
        i = last + 1


# The built-in kinds `[review] mask` may name, by that name, in the order
# they are applied: an email address may hold a phone number, so it is
# masked whole before the phone finder sees it.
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
