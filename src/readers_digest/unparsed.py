"""Unparsed ticket mail grouped for writing the rules it lacks. Pure, no I/O.

A ticket system writes its subjects from a few fixed templates, so the
subjects one sender's template made start with the same words and differ
after them, where the id and title go. Grouping each sender's subjects by
the longest word-prefix each shares with another of them puts one template
in one group, its fixed words as the prefix.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import groupby, pairwise

from readers_digest.digest import clean
from readers_digest.rules import address
from readers_digest.store import Mail


@dataclass(frozen=True)
class Group:
    """Unparsed mail of one sender whose subjects start with the same words."""

    # The sender's address, lower-case (rules.address).
    sender: str
    # The words the subjects start with: the longest that each shares with
    # another of the sender's subjects. A subject sharing not even its first
    # word with another is a group of its own, its whole subject the prefix.
    prefix: str
    # Every subject in the group, newest first, each on one line (digest.clean).
    subjects: tuple[str, ...]


def group(mails: Iterable[Mail]) -> list[Group]:
    """`mails` grouped by sender, then by subject prefix (see Group).

    The senders with the most mail come first, and within a sender the
    largest groups; ties go by address, then by prefix.
    """
    by_sender: dict[str, list[str]] = defaultdict(list)
    for m in sorted(mails, key=lambda m: m.sent_at, reverse=True):
        by_sender[address(m.sender)].append(clean(m.subject))
    out = []
    for sender, subjects in sorted(by_sender.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        # Over distinct subjects: a ticket system resends one subject on
        # every update, and copies share all their words with each other.
        distinct = list(dict.fromkeys(subjects))
        prefix = dict(zip(distinct, _prefixes(distinct), strict=True))
        groups: dict[str, list[str]] = defaultdict(list)
        for subject in subjects:
            groups[prefix[subject]].append(subject)
        ranked = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        out += [Group(sender, p, tuple(ss)) for p, ss in ranked]
    return out


def format_groups(groups: list[Group], examples: int) -> str:
    """`groups`, in group()'s order, as plain-text lines: per sender its mail count, then per group its size,
    prefix and its first `examples` subjects. Ends in a newline unless `groups` is empty."""
    lines = []
    for sender, it in groupby(groups, key=lambda g: g.sender):
        of_sender = list(it)
        n = sum(len(g.subjects) for g in of_sender)
        lines.append(f"{sender or '(no sender)'}: {n} mail{'s' if n != 1 else ''}")
        for g in of_sender:
            lines.append(f"  {len(g.subjects)}  {g.prefix or '(no subject)'}")
            lines += [f"       {s or '(no subject)'}" for s in g.subjects[:examples]]
    return "".join(line + "\n" for line in lines)


def _prefixes(subjects: list[str]) -> list[str]:
    """Each subject's longest word-prefix that another of `subjects` starts with too; the whole subject if none.

    `subjects` holds no subject twice.
    """
    words = [s.split() for s in subjects]
    shared = [0] * len(words)
    # In word order, the subject sharing the longest prefix with a given one
    # is next to it, so comparing neighbours finds every subject's longest.
    order = sorted(range(len(words)), key=lambda i: words[i])
    for a, b in pairwise(order):
        n = _common(words[a], words[b])
        shared[a], shared[b] = max(shared[a], n), max(shared[b], n)
    return [" ".join(w[:n]) if n else s for s, w, n in zip(subjects, words, shared, strict=True)]


def _common(a: list[str], b: list[str]) -> int:
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return n
