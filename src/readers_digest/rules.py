"""Subject rules: which mail is about a ticket, which ticket, and what it says about it. Pure, no I/O.

Ticket systems write their notification subjects from a fixed template, so
a regular expression per template reads them exactly, and no language
model is needed. A rule's pattern names its parts with groups:

    (?P<ticket>…)    required: the ticket's id; with the rule's tracker, what a ticket is keyed by
    (?P<title>…)     the ticket's title
    (?P<state>…)     its state after this mail ("Open", "Resolved", …)
    (?P<category>…)  its queue, component or type: what the digest's focus filters on

A rule gives a fixed `state` or `category` for a template that names
neither. Any other named group, such as a repository, can fill in the rule's
`url`. Rules are tried in the order the config lists them; the first that
matches wins.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from email.utils import parseaddr
from enum import StrEnum
from string import Formatter
from urllib.parse import quote


class Kind(StrEnum):
    """What a stored mail is to the digest. The store keeps it per mail and folds tickets from it."""

    # A ticket's notification: activity, and its state if the rule reads one.
    UPDATE = "update"
    # A nag about a ticket ("2nd reminder: …"): counted, never changes the state.
    REMINDER = "reminder"
    # Mail in a `mail` folder that no rule matched: listed as new mail.
    MAIL = "mail"
    # Mail in a `tickets` folder that no rule matched: counted in the digest's
    # footer, so a template the rules do not know yet shows up instead of vanishing.
    UNPARSED = "unparsed"


@dataclass(frozen=True)
class Rule:
    """One notification template."""

    name: str
    subject: re.Pattern[str]
    # Matched against the sender's address too when set; None matches any sender.
    sender: re.Pattern[str] | None = None
    # UPDATE or REMINDER.
    kind: Kind = Kind.UPDATE
    # Used when `subject` has no group of that name, or the group did not take part in the match.
    state: str | None = None
    category: str | None = None
    # The ticket's web page, a str.format template whose fields are groups of
    # `subject`, {ticket} among them; None for no link.
    url: str | None = None
    # The ticket system the rule reads, which with the ticket's id keys a
    # ticket, so rules of one system share it. "" is the tracker of every rule
    # that names none, so a config written before trackers existed folds its
    # tickets as it did then. Never contains ":" (Ticket.key relies on that).
    tracker: str = ""


@dataclass(frozen=True)
class Match:
    """What a rule read from one subject."""

    rule: str
    kind: Kind
    # The rule's tracker (Rule.tracker).
    tracker: str
    ticket: str
    title: str | None
    state: str | None
    category: str | None
    # The rule's url filled in from this subject; None when the rule has no
    # url, or one of its fields is a group that matched nothing in this subject.
    url: str | None


class Rules:
    """The configured rules, in order."""

    def __init__(self, rules: tuple[Rule, ...] | list[Rule]):
        """Check `rules`, tried in this order by match().

        Raises ValueError for a rule whose subject pattern has no `ticket`
        group, whose kind is neither UPDATE nor REMINDER, whose tracker
        contains ":", or whose url is not
        a format string of plain {name} fields, {ticket} among them, each
        naming a group of the subject pattern.
        """
        for r in rules:
            if "ticket" not in r.subject.groupindex:
                raise ValueError(f"rule {r.name!r}: subject pattern has no (?P<ticket>…) group")
            if r.kind not in (Kind.UPDATE, Kind.REMINDER):
                raise ValueError(f"rule {r.name!r}: kind must be update or reminder, not {r.kind}")
            if ":" in r.tracker:
                raise ValueError(f"rule {r.name!r}: tracker {r.tracker!r} must not contain ':'")
            if r.url is not None:
                _check_url(r.name, r.url, r.subject)
        self.rules = tuple(rules)

    def match(self, subject: str, sender: str = "") -> Match | None:
        """What the first rule matching `subject` and `sender` reads from it; None if none does.

        `sender` is a From: header as the mail has it ("Name <addr>") or a
        bare address; a rule's sender pattern sees only address(sender).
        """
        addr = address(sender)
        for r in self.rules:
            if r.sender is not None and not r.sender.search(addr):
                continue
            m = r.subject.search(subject)
            if m is None or not m["ticket"]:
                continue
            return Match(r.name, r.kind, r.tracker, m["ticket"].strip(), _group(m, "title"),
                         _group(m, "state") or r.state, _group(m, "category") or r.category, _url(r.url, m))
        return None

    @property
    def fingerprint(self) -> str:
        """Changes whenever a change to the rules could change what match() returns for some mail."""
        parts = [[r.name, r.subject.pattern, r.subject.flags, r.sender and r.sender.pattern,
                  r.sender and r.sender.flags, r.kind, r.state, r.category, r.url, r.tracker]
                 for r in self.rules]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def address(sender: str) -> str:
    """The address in `sender`, a From: header ("Name <addr>") or a bare address, lower-case.

    A header in which parseaddr finds no address gives the whole header, stripped and lower-case.
    """
    return parseaddr(sender)[1].lower() or sender.strip().lower()


def _check_url(rule: str, url: str, subject: re.Pattern[str]) -> None:
    """Raise ValueError unless `url` is as Rules() requires of the url of the rule named `rule`."""
    try:
        fields = list(Formatter().parse(url))
    except ValueError as e:
        raise ValueError(f"rule {rule!r}: url {url!r}: {e}") from None
    names = set()
    for _, name, spec, conversion in fields:
        if name is None:
            continue
        if name not in subject.groupindex:
            raise ValueError(f"rule {rule!r}: url field {{{name}}} is not a group of the subject pattern")
        if spec or conversion:
            raise ValueError(f"rule {rule!r}: url field {{{name}}} must be a plain {{name}},"
                             " with no conversion or format spec")
        names.add(name)
    if "ticket" not in names:
        raise ValueError(f"rule {rule!r}: url must contain {{ticket}}")


def _url(template: str | None, m: re.Match[str]) -> str | None:
    if template is None:
        return None
    # Each group comes from a subject someone else wrote, so it is
    # percent-encoded: it can fill in one path segment or query value, never
    # change the rest of the URL.
    values = {k: quote((v or "").strip(), safe="") for k, v in m.groupdict().items()}
    fields = {name for _, name, _, _ in Formatter().parse(template) if name is not None}
    # An empty field would build a link to the wrong page, as in https://t.example//3.
    if not all(values[f] for f in fields):
        return None
    return template.format_map(values)


def _group(m: re.Match[str], name: str) -> str | None:
    if name not in m.re.groupindex or m[name] is None:
        return None
    # Subjects arrive folded and padded; an empty group counts as absent.
    return " ".join(m[name].split()) or None
