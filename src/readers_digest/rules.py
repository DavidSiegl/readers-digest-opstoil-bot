"""Subject rules: which mail is about a ticket, which ticket, and what it says about it. Pure, no I/O.

Ticket systems write their notification subjects from a fixed template, so
a regular expression per template reads them exactly, and no language
model is needed. A rule's pattern names its parts with groups:

    (?P<ticket>…)    required: the ticket's id; with the rule's tracker, what a ticket is keyed by
    (?P<title>…)     the ticket's title
    (?P<state>…)     its state after this mail ("Open", "Resolved", …)
    (?P<category>…)  its queue, component or type: what the digest's focus filters on
    (?P<assignee>…)  who it is assigned to: what the digest's focus_assignee filters on

A rule's optional `body` pattern reads the start of the mail's body, for
systems that say a ticket's new state there rather than in the subject. Its
groups `title`, `state`, `category` and `assignee` fill in what the subject's groups
did not give, and a rule still matches when it does not match: the body
only adds. A rule gives a fixed `state` or `category` for a template that
names neither, used when its subject did not give it; never for a group its
body pattern reads, since a mail whose body says nothing would then undo
what an earlier body said. Any other named group of
the subject, such as a repository, can fill in the rule's `url` and its
`actions`: links to the ticket system's own page for doing something to the
ticket (taking it, replying), each with a label. Rules are
tried in the order the config lists them; the first that matches wins.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from email.utils import getaddresses, parseaddr
from enum import StrEnum
from string import Formatter
from typing import NamedTuple
from urllib.parse import quote

# Raised whenever a change to match() itself, address() included, could change
# its answer for some mail, so a store matches its mail again (Rules.fingerprint).
MATCHER_VERSION = 2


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


class Action(NamedTuple):
    """A link to a ticket system's page for doing something to one ticket."""

    # What the link is called, as the config names it: "Take", "Reply".
    label: str
    # In a Rule, a template as Rule.url is; in a Match, filled in.
    url: str


@dataclass(frozen=True)
class Rule:
    """One notification template."""

    name: str
    subject: re.Pattern[str]
    # Matched against the sender's address too when set; None matches any sender.
    sender: re.Pattern[str] | None = None
    # UPDATE or REMINDER.
    kind: Kind = Kind.UPDATE
    # Used when `subject` has no group of that name, or the group did not take
    # part in the match. Never set together with a `body` group of that name.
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
    # Searched in the start of the mail's body for the groups title, state,
    # category and assignee, at least one of which it names; None reads only the subject.
    # Only mail read from a tickets folder has its body's start kept (store.Mail.head).
    body: re.Pattern[str] | None = None
    # The digest section its tickets are listed in instead of Open (digest.Section); None for Open.
    section: str | None = None
    # Its tickets' actions, in the order they are offered.
    actions: tuple[Action, ...] = ()


@dataclass(frozen=True)
class Match:
    """What a rule read from one mail's subject and the start of its body."""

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
    # The rule's section (Rule.section).
    section: str | None = None
    # As the tracker names them, in the mail's words; None when neither subject nor body did.
    assignee: str | None = None
    # The rule's actions filled in from this subject, as `url` is; one is left out when `url` would be None.
    actions: tuple[Action, ...] = ()


class Rules:
    """The configured rules, in order."""

    def __init__(self, rules: tuple[Rule, ...] | list[Rule]):
        """Check `rules`, tried in this order by match().

        Raises ValueError for a rule whose subject pattern has no `ticket`
        group, whose kind is neither UPDATE nor REMINDER, whose tracker
        contains ":", whose body pattern names none of the groups title,
        state, category and assignee or names one the rule also fixes, whose url or
        action's url is not a format string of plain {name} fields, {ticket}
        among them, each naming a group of the subject pattern, or that has an
        action with a blank label.
        """
        for r in rules:
            _check_rule(r)
        self.rules = tuple(rules)

    def match(self, subject: str, sender: str = "", head: str = "") -> Match | None:
        """What the first rule matching `subject` and `sender` reads from them and `head`; None if none does.

        `sender` is a From: header as the mail has it ("Name <addr>") or a
        bare address; a rule's sender pattern sees only address(sender).
        `head` is the start of the mail's body as plain text, "" when it is
        not known; it never decides whether a rule matches.
        """
        addr = address(sender)
        for r in self.rules:
            if r.sender is not None and not r.sender.search(addr):
                continue
            m = r.subject.search(subject)
            if m is None or not m["ticket"]:
                continue
            found = (m, r.body.search(head) if r.body is not None else None)
            return Match(r.name, r.kind, r.tracker, m["ticket"].strip(), _first(found, "title"),
                         _first(found, "state") or r.state, _first(found, "category") or r.category, _url(r.url, m),
                         r.section, _first(found, "assignee"),
                         tuple(Action(a.label, url) for a in r.actions if (url := _url(a.url, m)) is not None))
        return None

    @property
    def fingerprint(self) -> str:
        """Changes whenever a change to the rules or to match() (MATCHER_VERSION) could change its answer for a mail."""
        each = [[r.name, r.subject.pattern, r.subject.flags, r.sender and r.sender.pattern,
                 r.sender and r.sender.flags, r.kind, r.state, r.category, r.url, r.tracker,
                 r.body and r.body.pattern, r.body and r.body.flags, r.section, r.actions]
                for r in self.rules]
        return hashlib.sha256(json.dumps([MATCHER_VERSION, each]).encode()).hexdigest()


# The groups of a body pattern that Rules.match reads.
_BODY_GROUPS = {"title", "state", "category", "assignee"}


def address(sender: str) -> str:
    """The address in `sender`, a From: header ("Name <addr>") or a bare address, lower-case.

    A header naming several different addresses, or none that either
    parser below can read, gives the whole header, stripped and
    lower-case, so no one of several decides alone.
    """
    # getaddresses first: parseaddr finds nothing in an unquoted
    # "Bot, Tracker <…>", which getaddresses splits at the comma into parts
    # of which only one has an @. getaddresses in turn finds nothing in a
    # comment holding a comma, "bot@x (Bot, Tracker)", which parseaddr reads.
    addresses = {a.lower() for _, a in getaddresses([sender]) if "@" in a}
    if len(addresses) == 1:
        return addresses.pop()
    if not addresses and "@" in (one := parseaddr(sender)[1]):
        return one.lower()
    return sender.strip().lower()


def _check_rule(r: Rule) -> None:
    """Raise ValueError unless rule `r` is as Rules() requires of each rule."""
    if "ticket" not in r.subject.groupindex:
        raise ValueError(f"rule {r.name!r}: subject pattern has no (?P<ticket>…) group")
    if r.kind not in (Kind.UPDATE, Kind.REMINDER):
        raise ValueError(f"rule {r.name!r}: kind must be update or reminder, not {r.kind}")
    if ":" in r.tracker:
        raise ValueError(f"rule {r.name!r}: tracker {r.tracker!r} must not contain ':'")
    if r.body is not None:
        _check_body(r.name, r.body, r.state, r.category)
    if r.url is not None:
        _check_url(f"rule {r.name!r}", r.url, r.subject)
    for a in r.actions:
        if not a.label.strip():
            raise ValueError(f"rule {r.name!r}: action label must not be blank")
        _check_url(f"rule {r.name!r}: action {a.label!r}", a.url, r.subject)


def _check_body(rule: str, body: re.Pattern[str], state: str | None, category: str | None) -> None:
    """Raise ValueError unless `body` is as Rules() requires of the body pattern of the rule named `rule`.

    `state` and `category` are that rule's fixed values.
    """
    if not _BODY_GROUPS & body.groupindex.keys():
        raise ValueError(f"rule {rule!r}: body pattern names none of the groups {', '.join(sorted(_BODY_GROUPS))}")
    for name, fixed in (("state", state), ("category", category)):
        if fixed is not None and name in body.groupindex:
            raise ValueError(f"rule {rule!r}: a fixed {name} cannot go with a body pattern that reads"
                             f" one: a mail whose body names no {name} would set it")


def _check_url(where: str, url: str, subject: re.Pattern[str]) -> None:
    """Raise ValueError, its message starting with `where`, unless `url` is as Rules() requires of a url.

    `subject` is the subject pattern of the url's rule.
    """
    try:
        fields = list(Formatter().parse(url))
    except ValueError as e:
        raise ValueError(f"{where}: url {url!r}: {e}") from None
    names = set()
    for _, name, spec, conversion in fields:
        if name is None:
            continue
        if name not in subject.groupindex:
            raise ValueError(f"{where}: url field {{{name}}} is not a group of the subject pattern")
        if spec or conversion:
            raise ValueError(f"{where}: url field {{{name}}} must be a plain {{name}},"
                             " with no conversion or format spec")
        names.add(name)
    if "ticket" not in names:
        raise ValueError(f"{where}: url must contain {{ticket}}")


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


def _first(found: tuple[re.Match[str] | None, ...], name: str) -> str | None:
    """The group `name` of the first match of `found` that gives it, as _group reads it; None when none does."""
    return next((g for m in found if m is not None and (g := _group(m, name)) is not None), None)


def _group(m: re.Match[str], name: str) -> str | None:
    if name not in m.re.groupindex or m[name] is None:
        return None
    # Subjects arrive folded and padded; an empty group counts as absent.
    return " ".join(m[name].split()) or None
