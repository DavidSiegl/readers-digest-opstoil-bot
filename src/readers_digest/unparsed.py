"""Unparsed ticket mail grouped, and a rule suggested per group, for writing the rules it lacks. Pure, no I/O.

A ticket system writes its subjects from a few fixed templates, so the
subjects one sender's template made start with the same words and differ
after them, where the id and title go. Grouping each sender's subjects by
the longest word-prefix each shares with another of them puts one template
in one group, its fixed words as the prefix.
"""

import json
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import groupby, pairwise

from readers_digest.config import PATTERN_FLAGS
from readers_digest.digest import clean
from readers_digest.rules import Rule, Rules, address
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


@dataclass(frozen=True)
class Suggestion:
    """A [[rule]] for one Group's template: only a starting point, to paste into the config and try with `match`."""

    # The [[rule]] table as TOML, ending in a newline, headed by a comment
    # with `matched`; rule_for() says what its patterns are.
    toml: str
    # How many of the group's subjects the rule matches, as the config would
    # load it. Counted on the subjects as the group shows them (digest.clean),
    # which differ from the stored ones only in whitespace, which the rule's
    # \s+ matches either way, and in control characters.
    matched: int


def rule_for(g: Group, name: str) -> Suggestion | None:
    """A rule named `name` reading the subjects of `g`, built from its newest subject; None when that has no id.

    The ticket id is the first Jira-style key (OPS-12, ABC2-7) after the
    prefix, else the first key in the prefix, else the first run of digits
    after the prefix, else the first in the prefix. The subject pattern is
    the text before the id (the prefix, when the id follows it) as a literal,
    anything up to the id, the id as `ticket`, then the spaces and closing
    punctuation after it as a literal and the rest, if any, as `title`. A
    space in a literal is \\s+, as a stored subject may be folded with a tab.
    The sender pattern is the group's address, left out when it has none.
    No state or category: those are left to the reader.
    """
    example = g.subjects[0]
    ident = next((found for pattern in (_KEY, _DIGITS) for start in (len(g.prefix), 0)
                  if (found := pattern.search(example, start))), None)
    if ident is None:
        return None
    literal = g.prefix if ident.start() >= len(g.prefix) else example[:ident.start()]
    skip = ".*?" if ident.start() > len(literal) else ""
    ticket = _KEY.pattern if ident.re is _KEY else _DIGITS.pattern
    rest = example[ident.end():]
    glue = rest[:len(rest) - len(rest.lstrip(_GLUE))]
    title = "(?P<title>.+)" if rest[len(glue):] else ""
    subject = f"^{_literal(literal)}{skip}(?P<ticket>{ticket}){_literal(glue)}{title}"
    sender = f"^{_literal(g.sender)}$" if g.sender else None
    rule = Rule(name, re.compile(subject, PATTERN_FLAGS), re.compile(sender, PATTERN_FLAGS) if sender else None)
    rules = Rules([rule])
    matched = sum(rules.match(s, g.sender) is not None for s in g.subjects)
    lines = [f"# matches {matched} of {len(g.subjects)}", "[[rule]]", f"name = {_toml(name)}",
             f"subject = {_toml(subject)}"]
    if sender:
        lines.append(f"sender = {_toml(sender)}")
    return Suggestion("".join(line + "\n" for line in lines), matched)


def format_groups(groups: list[Group], examples: int, suggest: bool = False) -> str:
    """`groups`, in group()'s order, as plain-text lines: per sender its mail count, then per group its size,
    prefix and its first `examples` subjects. Ends in a newline unless `groups` is empty.

    `suggest` adds each group's rule_for() after its subjects, named
    suggested-1, suggested-2, … in this order, or a line saying there is none.
    """
    lines = []
    numbered = iter(range(1, len(groups) + 1))
    for sender, it in groupby(groups, key=lambda g: g.sender):
        of_sender = list(it)
        n = sum(len(g.subjects) for g in of_sender)
        lines.append(f"{sender or '(no sender)'}: {n} mail{'s' if n != 1 else ''}")
        for g in of_sender:
            lines.append(f"  {len(g.subjects)}  {g.prefix or '(no subject)'}")
            lines += [f"       {s or '(no subject)'}" for s in g.subjects[:examples]]
            if suggest:
                rule = rule_for(g, f"suggested-{next(numbered)}")
                toml = rule.toml.splitlines() if rule else ["(no ticket id to read: no rule suggested)"]
                lines += [f"       {line}" for line in toml]
    return "".join(line + "\n" for line in lines)


# What rule_for() takes for a ticket id: a Jira-style key, else a run of digits.
_KEY = re.compile(r"\b[A-Z][A-Z0-9]*-\d+\b")
_DIGITS = re.compile(r"\d+")
# What rule_for() takes, after the id, as template text rather than the
# title's start: spaces, separators and closing brackets. Never an opening
# bracket or "#", which start titles ("[P1] Disk full").
_GLUE = " )]}>:-–—.,;|/"


def _literal(s: str) -> str:
    """A pattern matching `s`, escaping only what a regular expression gives a meaning, each run of spaces as \\s+."""
    return re.sub(r" +", r"\\s+", re.sub(r"([\\.^$*+?{}\[\]()|])", r"\\\1", s))


def _toml(s: str) -> str:
    """`s` as a TOML string: a literal one, backslashes as they are, unless it holds a quote."""
    # ensure_ascii would write a character outside the BMP as a surrogate
    # pair, which TOML rejects.
    return f"'{s}'" if "'" not in s else json.dumps(s, ensure_ascii=False)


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
