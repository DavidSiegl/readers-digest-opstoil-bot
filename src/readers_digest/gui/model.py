"""Digest -> what the desktop window shows: pages of groups of rows.

Plain data and no GTK, so that pytest covers it; window.py only turns these
into widgets. Every string here may come from mail other people wrote, so
the window must show it as text, never as markup.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from email.utils import parseaddr
from typing import NamedTuple
from urllib.parse import quote

from readers_digest.digest import (
    RECURRING_UNEXPANDED,
    Digest,
    Thread,
    age,
    clean,
    mail_group,
    meeting_time,
    midnight,
    opening_key,
    posted,
    reopened_text,
    said,
    sender_name,
    stale_days_shown,
    stale_heading,
    waited,
)
from readers_digest.meetings import Meeting
from readers_digest.rules import Action
from readers_digest.store import LastRuns, Snooze, Tag, Ticket
from readers_digest.teams import channel
from readers_digest.teams.channel import ChannelThread
from readers_digest.teams.chat import Unread, link, review_key

TIME_FORMAT = "%d.%m. %H:%M"
# Unread messages a Teams row opens to, the latest; a chat unread for months can have hundreds.
UNREAD_SHOWN = 20


class Badge(NamedTuple):
    """A short label at the end of a row."""

    text: str
    # Drawn in the warning colour: something the reader has to act on.
    warn: bool = False


class Reply(NamedTuple):
    """The new message a reply to a mail row starts as in the reader's mail client (reply_uri)."""

    # The bare address of the row's latest mail's sender, as "kim@example.com".
    to: str
    # The thread's subject with "Re: " before it, unless it starts with a reply prefix already (reply_subject).
    subject: str


# A subject a reply has been made to: "Re:" in any case, or Outlook's German "AW:" as Outlook writes it, so an
# English "Aw: missed the train" still gets one. Other languages' prefixes ("SV:", "Antw:") and counted ones
# ("Re[2]:") are not known, and get a "Re: " before them.
_REPLY_PREFIX = re.compile(r"\s*(?:(?i:re)|AW)\s*:")


def reply_subject(subject: str) -> str:
    """`subject` as a reply's: with "Re: " before it, unless it starts with one (_REPLY_PREFIX)."""
    return subject if _REPLY_PREFIX.match(subject) else f"Re: {subject}"


def reply_uri(reply: Reply, text: str) -> str:
    """A mailto: URI (RFC 6068) for a new message to `reply.to`, titled `reply.subject`, whose body is `text`.

    Every character of the three that is not plain in a URI is percent-encoded, a `?` or `&` in the address
    included, so nothing in them adds a recipient or a field; line breaks become CRLF, as RFC 6068 asks.
    """
    body = text.replace("\r\n", "\n").replace("\n", "\r\n")
    return f"mailto:{quote(reply.to, safe='@')}?subject={quote(reply.subject, safe='')}&body={quote(body, safe='')}"


@dataclass(frozen=True)
class Row:
    """One ticket, mail, meeting, Teams conversation or channel thread in a group.

    Every string is plain text, never markup.
    """

    title: str
    subtitle: str = ""
    badges: tuple[Badge, ...] = ()
    # Lines shown when the row is opened; a row without any cannot be opened.
    details: tuple[str, ...] = ()
    # A web page the row's open button shows in the browser; None for no button.
    link: str | None = None
    # Pages of the ticket's system the row's actions button offers to open (Ticket.actions); none for no button,
    # as on a closed ticket's row.
    actions: tuple[Action, ...] = ()
    # The reply the review drafted: the reply button opens it for editing when there is a `reply`, else the
    # copy button puts it on the clipboard.
    draft: str | None = None
    # Where the draft goes as mail, for a mail row with a draft and a sender address; None for any other row,
    # a Teams row's included.
    reply: Reply | None = None
    # Names the row across reloads, so the window can keep it open: a Ticket.key, a Thread.key, a review key.
    key: str = ""
    warn: bool = False
    # The open ticket the row shows, as TICKET for `readers-digest snooze` and `unsnooze` (snooze_command);
    # None for any other row, a closed ticket's included, which offers neither.
    ticket: str | None = None
    # The ticket is snoozed: the row offers unsnooze rather than snooze.
    snoozed: bool = False


@dataclass(frozen=True)
class Group:
    """A heading and its rows; a group with no rows is shown as "None"."""

    title: str
    rows: tuple[Row, ...]
    # Shown collapsed until opened, but still listed in full: closed tickets, FYI and noise mail.
    folded: bool = False


@dataclass(frozen=True)
class Page:
    """One page of the window's switcher: Tickets, Mail or Teams."""

    # The page's id in the window's stack, stable across reloads.
    name: str
    title: str
    # A symbolic icon name from the GTK icon theme.
    icon: str
    groups: tuple[Group, ...]
    # What the page switcher's badge shows; 0 shows none.
    count: int


@dataclass(frozen=True)
class View:
    """Everything the window shows of one Digest."""

    title: str
    banners: tuple[str, ...]
    pages: tuple[Page, ...]
    footer: str
    # One key per thing that needs the reader, keyed so that news gets a new
    # key. A key the reader has not seen yet lights the tray icon's dot.
    actions: frozenset[str] = frozenset()
    # The digest reads Teams and its latest read failed for want of a login: the
    # window and tray offer teams-login.
    teams_login: bool = False


def build(d: Digest, tz: tzinfo | None = None) -> View:
    """What the window shows of `d`, times in `tz` (None: the local zone).

    The pages are Tickets and Mail, and Teams when the digest reads Teams.
    """
    def t(dt: datetime) -> str:
        return dt.astimezone(tz).strftime(TIME_FORMAT)

    def day(dt: datetime) -> str:
        # A snooze ends at a midnight, so its time says nothing; a year other than now's is named.
        local = dt.astimezone(tz)
        return local.strftime("%d.%m." if local.year == d.now.astimezone(tz).year else "%d.%m.%Y")

    pages = [_tickets(d, t, day), _mail(d, t, tz)]
    if d.teams_enabled:
        pages.append(_teams(d, t))
    return View(
        title=f"Synced {t(d.mail_runs.last_ok_at)}" if d.mail_runs.last_ok_at else "Never synced",
        banners=_banners(d, t),
        pages=tuple(pages),
        footer=_footer(d, t),
        actions=_actions(d),
        teams_login=d.teams_enabled and d.teams_runs.needs_login,
    )


def summary(v: View) -> str:
    """The tray icon's tooltip: what is open, then any banner."""
    counts = {p.name: p.count for p in v.pages}
    n = counts["tickets"]
    parts = [f"{n} open ticket{'' if n == 1 else 's'}"]
    if counts["mail"]:
        parts.append(f"{counts['mail']} mail for you")
    if counts.get("teams"):
        parts.append(f"{counts['teams']} unread in Teams")
    return "\n".join((" · ".join(parts), *v.banners))


def _actions(d: Digest) -> frozenset[str]:
    """New tickets, each opening of a section's ticket, each new reminder, mail threads for the reader
    (mail_group 0), unread Teams chats and channel threads, failed reads. Not Teams chats waiting for a reply:
    hours old by definition, they are listed, not announced (teams/01).

    A mail thread's action names its latest mail too, so a mail that becomes its latest is a new action;
    one read late, dated before the latest, is not.
    """
    out = {x.key for x in d.new}
    out.update(k for sec in d.sections for x in sec.open if (k := opening_key(x, d)) is not None)
    out.update(f"reminders {x.key} {x.reminders}" for x in _open(d) if x.reminders)
    out.update(f"mail {x.key} {x.latest.message_id}"
               for _, _, xs in d.mail for x in xs if mail_group(x, d.tags.get(x.key)) == 0)
    if d.teams_enabled:
        out.update(f"teams {review_key(u)}" for u in d.teams_unread)
        out.update(f"teams {channel.review_key(x)}" for x in d.teams_channels)
    for name, st in (("mail", d.mail_runs), ("teams", d.teams_runs)):
        if st.failed and (name == "mail" or d.teams_enabled):
            out.add(f"{name} failed {st.last_error_at.isoformat()}")
    return frozenset(out)


def _open(d: Digest) -> list[Ticket]:
    # The open tickets the window lists, in Open's groups or a section's.
    return [x for _, xs in d.open_by_state for x in xs] + [x for sec in d.sections for x in sec.open]


def _banners(d: Digest, t) -> tuple[str, ...]:
    def banner(what: str, st: LastRuns) -> str:
        when = f"last good one {t(st.last_ok_at)}" if st.last_ok_at else "none has succeeded yet"
        return f"{what} failed at {t(st.last_error_at)} ({when}): {clean(st.last_error or '')}"

    out = []
    if d.mail_runs.failed:
        out.append(banner("Mail sync", d.mail_runs))
    if d.teams_enabled and d.teams_runs.failed:
        out.append(banner("Teams read", d.teams_runs))
    return tuple(out)


def _tickets(d: Digest, t, day) -> Page:
    # A section's ticket is new each time it opens, as _actions announces it.
    new = {x.key for x in d.new} | {x.key for sec in d.sections for x in sec.open if opening_key(x, d) is not None}
    changed = {x.key for x in d.changed}
    stale = {x.key for x in d.stale}
    groups = [Group(f"New since {t(d.since)}", tuple(_open_row(x, d, new, changed, stale) for x in d.new)),
              Group(f"Changed since {t(d.since)}",
                    tuple(_open_row(x, d, new, changed, stale) for x in d.changed))]
    groups += [Group(clean(state) if state else "State unknown",
                     tuple(_open_row(x, d, new, changed, stale) for x in xs)) for state, xs in d.open_by_state]
    # A section's open tickets, then those closed since, as the digest lists them.
    groups += [Group(clean(sec.title), tuple(_open_row(x, d, new, changed, stale) for x in sec.open)
                     + tuple(_closed_row(x, d) for x in sec.closed)) for sec in d.sections]
    groups.append(Group(stale_heading(d.settings),
                        tuple(_open_row(x, d, new, changed, stale) for x in d.stale)))
    groups.append(Group("Snoozed", tuple(_snoozed_row(x, s, d, day) for x, s in d.snoozed), folded=True))
    groups.append(Group(f"Closed since {t(d.since)}", tuple(_closed_row(x, d) for x in d.closed), folded=True))
    return Page("tickets", "Tickets", "view-list-symbolic", tuple(groups), len(_open(d)))


def snooze_choices(now: datetime, tz: tzinfo | None = None) -> tuple[tuple[str, datetime | None], ...]:
    """The snoozes a row offers besides a date of the reader's, as (label, until): None until is for good.

    Until midnight in `tz` (None: the local zone) starting the day after
    `now`'s, and the next Monday after it.
    """
    tomorrow = now.astimezone(tz).date() + timedelta(days=1)
    return (("Until tomorrow", midnight(tomorrow, tz)),
            ("Until next Monday", midnight(tomorrow + timedelta(days=7 - tomorrow.weekday()), tz)),
            ("For good", None))


def snooze_command(ticket: str, until: datetime | None, tz: tzinfo | None = None) -> tuple[str, list[str]]:
    """How the window snoozes Row.ticket `ticket` until `until` (None: for good), as (name, arguments).

    name: what toasts and the queue call the command, naming the ticket as
    the command's own output does and the day in `tz` (None: the local
    zone). arguments: for readers-digest.
    """
    if until is None:
        return f"snooze {_shown(ticket)} for good", ["snooze", ticket, "--for-good"]
    day = until.astimezone(tz).strftime("%d.%m.%Y")
    return f"snooze {_shown(ticket)} until {day}", ["snooze", ticket, "--until", until.isoformat()]


def unsnooze_command(ticket: str) -> tuple[str, list[str]]:
    """How the window ends the snooze of Row.ticket `ticket`, as snooze_command's (name, arguments)."""
    return f"unsnooze {_shown(ticket)}", ["unsnooze", ticket]


def _shown(ticket: str) -> str:
    # cli._name's spelling of a Row.ticket: an empty tracker is named by its id alone.
    return ticket.removeprefix(":")


def _title(x: Ticket) -> str:
    return f"{clean(x.id)} · {clean(x.title or '') or '(no title)'}"


def _category(x: Ticket) -> str:
    return clean(x.category) if x.category else "unknown category"


def _open_row(x: Ticket, d: Digest, new: set[str], changed: set[str], stale: set[str]) -> Row:
    badges = []
    if x.key in new:
        badges.append(Badge("new"))
    if x.key in changed and x.state_at is not None:
        badges.append(Badge(f"changed {age(d.now - x.state_at)} ago"))
    if x.reminders:
        badges.append(Badge(f"{x.reminders} reminder{'s' if x.reminders > 1 else ''}", warn=x.reminders >= 2))
    if x.key in stale:
        days = stale_days_shown(x, d.settings)
        badges.append(Badge(f"no mail for {age(d.now - x.last_seen)}" + (f", stale after {days}" if days else "")))
    badges += _reopened_badges(x, d)
    sub = [clean(x.state or "") or "state unknown", _category(x), f"open {age(d.now - x.first_seen)}"]
    return Row(_title(x), " · ".join(sub), tuple(badges), link=x.url, actions=x.actions, key=x.key,
               warn=x.reminders >= 2, ticket=_ticket_arg(x))


def _snoozed_row(x: Ticket, s: Snooze, d: Digest, day) -> Row:
    badge = Badge("for good" if s.until is None else f"until {day(s.until)}")
    return Row(_title(x), f"{clean(x.state or '') or 'state unknown'} · {_category(x)}",
               (badge, *_reopened_badges(x, d)), link=x.url, actions=x.actions,
               key=x.key, ticket=_ticket_arg(x), snoozed=True)


def _ticket_arg(x: Ticket) -> str:
    # TRACKER:ID, which names one ticket even where two trackers share the id (cli._ticket_named).
    return f"{x.tracker}:{x.id}"


def _closed_row(x: Ticket, d: Digest) -> Row:
    # No actions: a closed ticket has nothing left to take or resolve.
    return Row(_title(x), f"{clean(x.state or '')} · {_category(x)}", _reopened_badges(x, d), link=x.url, key=x.key)


def _reopened_badges(x: Ticket, d: Digest) -> tuple[Badge, ...]:
    text = reopened_text(x, d)
    return (Badge(text),) if text else ()


def _mail(d: Digest, t, tz: tzinfo | None) -> Page:
    """Today's meetings, when there are any; then mail threads per folder: for you, then the rest (unreviewed
    with it), then FYI and noise, folded."""
    groups = [Group("Today", tuple(_meeting_row(m, tz) for m in d.meetings))] if d.meetings else []
    for account, folder, xs in d.mail:
        name = f"{clean(account)}/{clean(folder)}"
        split = [tuple(_mail_row(x, d, t) for x in xs if mail_group(x, d.tags.get(x.key)) == g) for g in range(3)]
        if not xs:
            groups.append(Group(name, ()))
            continue
        if split[0]:
            groups.append(Group(f"{name} · for you", split[0]))
        if split[1]:
            groups.append(Group(name, split[1]))
        if split[2]:
            groups.append(Group(f"{name} · FYI / noise", split[2], folded=True))
    for_me = sum(1 for _, _, xs in d.mail for x in xs if mail_group(x, d.tags.get(x.key)) == 0)
    return Page("mail", "Mail", "mail-unread-symbolic", tuple(groups), for_me)


def _meeting_row(m: Meeting, tz: tzinfo | None) -> Row:
    notes = [clean(m.organizer)] if m.organizer else []
    notes += [RECURRING_UNEXPANDED] if m.unexpanded else []
    return Row(f"{meeting_time(m, tz)} {clean(m.summary) or '(no title)'}", " · ".join(notes), link=m.join_url)


def _tag_badges(tag: Tag | None) -> tuple[Badge, ...]:
    if tag is None:
        return (Badge("not reviewed"),)
    return (Badge(clean(tag.act), warn=tag.act == "me"), Badge(clean(tag.kind)))


def _flag_badges(x: Thread) -> tuple[Badge, ...]:
    return ((Badge("flagged", warn=True),) if x.flagged else ()) + ((Badge("answered"),) if x.answered else ())


def _mail_row(x: Thread, d: Digest, t) -> Row:
    """Thread `x` as a row: its latest mail, opening to the review's summary and each mail's text, oldest first."""
    tag, latest = d.tags.get(x.key), x.latest
    details = []
    if tag and tag.summary:
        details.append(tag.summary)
    for m in x.mails:
        # One mail needs no heading: the row's subtitle names it.
        if len(x.mails) > 1:
            details.append(f"{t(m.sent_at)} · {sender_name(m.sender)}")
        if m.body_text:
            details.append(m.body_text.strip())
        elif m.body_note:
            details.append(f"(text not kept: {m.body_note})")
    size_badge = (Badge(f"{len(x.mails)} mails"),) if len(x.mails) > 1 else ()
    return Row(
        title=clean(x.subject) or "(no subject)",
        subtitle=f"{t(latest.sent_at)} · {sender_name(latest.sender)}",
        badges=size_badge + _tag_badges(tag) + _flag_badges(x),
        details=tuple(details),
        draft=tag.draft if tag else None,
        reply=_reply(x, tag),
        key=x.key,
        warn=mail_group(x, tag) == 0,
    )


def _reply(x: Thread, tag: Tag | None) -> Reply | None:
    to = parseaddr(x.latest.sender)[1]
    if not (tag and tag.draft) or "@" not in to:
        return None
    return Reply(to, reply_subject(clean(x.subject)))


def _teams(d: Digest, t) -> Page:
    """What Teams marks unread, by conversation, with the review's tag and draft; then the 1:1 chats waiting for
    the reader's reply; then the channel threads with unread posts for them. The page's count is the unread chats
    and channel threads."""
    rows = tuple(_unread_row(u, d, t) for u in d.teams_unread)
    if not d.teams_runs.last_ok_at:
        return Page("teams", "Teams", "system-users-symbolic", (Group("Teams not read yet", rows),), len(rows))
    waiting = tuple(Row(title=f"{clean(d.teams_titles.get(w.conversation.id, w.conversation.title))} · 1:1",
                        subtitle=waited(w, t), link=link(w.conversation))
                    for w in d.teams_waiting)
    channels = tuple(_channel_row(x, d, t) for x in d.teams_channels)
    return Page("teams", "Teams", "system-users-symbolic",
                (Group("Unread in Teams", rows), Group("Waiting for your reply", waiting),
                 Group("In Teams channels", channels)), len(rows) + len(channels))


def _unread_row(u: Unread, d: Digest, t) -> Row:
    c, last = u.conversation, u.messages[-1]
    key = review_key(u)
    tag = d.tags.get(key)
    shown = u.messages[-UNREAD_SHOWN:]
    more = len(u.messages) - len(shown)
    details = ((tag.summary,) if tag and tag.summary else ()) + ((f"… {more} earlier unread",) if more else ()) \
        + tuple(f"{t(m.sent_at)} · {said(m)}" for m in shown)
    return Row(
        title=f"{clean(d.teams_titles.get(c.id, c.title))} · {c.kind}",
        subtitle=f"{t(last.sent_at)} · {said(last)}",
        badges=(Badge(f"{len(u.messages)} unread"),) + (_tag_badges(tag) if tag else ()),
        details=details,
        link=link(c),
        draft=tag.draft if tag else None,
        key=key,
        warn=tag is not None and tag.act == "me",
    )


def _channel_row(x: ChannelThread, d: Digest, t) -> Row:
    last = x.activities[-1]
    key = channel.review_key(x)
    tag = d.tags.get(key)
    details = ((tag.summary,) if tag and tag.summary else ()) + tuple(f"{t(a.at)} · {posted(a)}" for a in x.activities)
    return Row(
        title=clean(channel.place(last)),
        subtitle=f"{t(last.at)} · {posted(last)}",
        badges=((Badge(f"{len(x.activities)} unread"),) if len(x.activities) > 1 else ())
        + (_tag_badges(tag) if tag else ()),
        details=details,
        link=channel.link(last),
        draft=tag.draft if tag else None,
        key=key,
        warn=tag is not None and tag.act == "me",
    )


def _footer(d: Digest, t) -> str:
    parts = [f"Last sync {t(d.mail_runs.last_ok_at) if d.mail_runs.last_ok_at else 'never'}"]
    if d.teams_enabled and d.teams_runs.last_ok_at:
        parts.append(f"Teams {t(d.teams_runs.last_ok_at)}")
    parts.append(f"{d.unparsed} unparsed")
    if d.hidden:
        parts.append(f"{d.hidden} quiet ticket{'s' if d.hidden > 1 else ''} not shown")
    if d.snoozed:
        parts.append(f"{len(d.snoozed)} snoozed")
    return " · ".join(parts)
