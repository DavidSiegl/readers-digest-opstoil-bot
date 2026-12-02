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


# A run of digit groups that may hold phone numbers: digits joined by
# single separators (one of " .-", or a slash or parenthesis with or
# without a space on each side), with a leading + or ( kept. Each group is
# taken whole (\d++) and every repeat needs a separator, so a run costs
# linear time to find. A letter beside a run does not cut it short: HTML
# flattened to text gives "Tel+49 30 1234567" and "030 1234567Fax".
_RUN = re.compile(r"(?<![\d+])[+(]?\d++(?:(?:[ .-]| ?/ ?| ?\( ?| ?\) ?)\d++)*")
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
    to 15 digits, and has at least 7. Where another span took a number's
    start, the rest of that number is masked as well. A later group where a number does
    start ends the one before only when the groups up to the next such
    group would take that one past 15 digits: 020 7946 0958 stays one
    number, and 030 123 45 67 / 030 123 45 68 is two, but
    020 7946 0958 2026 11 30 is split before 0958 as if it were two. A
    start with fewer than 7 digits is cut there too and masked on its own,
    as it may be an area code (0228 12 0171 2345678 masks 0228 12 and
    0171 2345678 apart), unless it began with a +. So a date or a count
    right after a number may be masked with it, and a time such as
    0900-1730 may pass for a number; a date such as 02/12/2026, a version
    or an id starting 00 never starts one.
    """

    def finditer(self, text: str, /) -> Iterator[re.Match[str]]:
        for run in _RUN.finditer(text):
            for s, e in _numbers(text, run):
                # s < e always, so _SPAN matches; the check is for the type.
                if (m := _SPAN.fullmatch(text, s, e)) is not None:
                    yield m


def _numbers(text: str, run: re.Match[str]) -> Iterator[tuple[int, int]]:
    """The (start, end) in `text` of each phone number in `run`, a match of _RUN, as _Phones describes them."""
    groups = [g.span() for g in _GROUP.finditer(text, run.start(), run.end())]
    plus_led = text[run.start()] == "+"
    opens = _opens([text[s:e] for s, e in groups], plus_led)
    last_of = _last_groups([e - s for s, e in groups], opens, plus_led)
    for i, last in _taken(last_of):
        yield _widened(text, groups[i][0], groups[last][1])


def _opens(digits: list[str], plus_led: bool) -> list[bool]:
    """For each digit group of a run, given as its digits, whether a number can start at it.

    `plus_led`: the run starts with +.
    """
    sizes = [len(d) for d in digits]

    def can_open(k: int) -> bool:
        g = digits[k]
        if k == 0 and plus_led:
            return True
        if len(g) >= 3 and g[0] == "0" and g[1] != "0":
            return True
        return sizes[k:k + 3] == [3, 3, 4] and g[0] in "23456789"

    return [can_open(k) for k in range(len(digits))]


def _last_groups(sizes: list[int], opens: list[bool], plus_led: bool) -> list[int | None]:
    """For each group of a run, the last group of the span masked from it on, or None where no span starts there.

    `sizes` are the groups' digit counts, `opens` what _opens gave for them.
    A span is a number, or a short start cut before a later one. Filled
    from the right, as where a number ends depends on whether one starts
    after it.
    """
    count = len(sizes)
    # The digits from each group to the next group that could start a
    # number (or the run's end).
    upto_next = [0] * count
    for k in reversed(range(count)):
        upto_next[k] = sizes[k] + (upto_next[k + 1] if k + 1 < count and not opens[k + 1] else 0)

    last_of: list[int | None] = [None] * count
    for i in reversed(range(count)):
        if opens[i]:
            last_of[i] = _last_group(i, sizes, upto_next, last_of, plus_start=i == 0 and plus_led)
    return last_of


def _last_group(i: int, sizes: list[int], upto_next: list[int], last_of: list[int | None],
                plus_start: bool) -> int | None:
    """The last group of the span starting at group `i`, or None if the groups from `i` hold too few digits.

    `last_of` must be filled for the groups after `i`; `plus_start`: `i`
    opens with a +. The scan stops within 16 groups, so filling `last_of`
    stays linear.
    """
    last, n = None, 0
    for k in range(i, len(sizes)):
        # A + makes i a number's start for sure, so a later start does
        # not cut it short; any other short start is cut, and masked.
        cut = k > i and last_of[k] is not None and n + upto_next[k] > _MAX_DIGITS
        if cut and (n >= _MIN_DIGITS or not plus_start):
            return k - 1
        if n + sizes[k] > _MAX_DIGITS:
            break
        n += sizes[k]
        if n >= _MIN_DIGITS:
            last = k
    return last


def _taken(last_of: list[int | None]) -> Iterator[tuple[int, int]]:
    """The (first, last) groups of each span masked, left to right, given _last_groups' `last_of`.

    Each span starts at the group after the one before. A span can swallow
    the start of a number that ends past it; `reach`, the last group of
    any span begun at a group taken so far, makes the rest of such a
    number a span of its own, up to the next start.
    """
    i, reach = 0, -1
    while i < len(last_of):
        last = last_of[i]
        if last is None:
            if i > reach:
                i += 1
                continue
            last = i
            while last < reach and last_of[last + 1] is None:
                last += 1
        reach = max([reach, *(e for e in last_of[i:last + 1] if e is not None)])
        yield i, last
        i = last + 1


def _widened(text: str, s: int, e: int) -> tuple[int, int]:
    """The span text[s:e] of a number's digit groups, widened to a + or parentheses around it that belong to it."""
    if s > 0 and text[s - 1] in "+(":
        s -= 1
    if e < len(text) and text[e] == ")":
        e += 1
    # A parenthesis the number does not close or open stays outside it.
    if text[s] == "(" and ")" not in text[s:e]:
        s += 1
    if text[e - 1] == ")" and text.count(")", s, e) > text.count("(", s, e):
        e -= 1
    return s, e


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
