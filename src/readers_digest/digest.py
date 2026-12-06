"""State -> Markdown digest: open tickets by state, what is new, stale or closed, new mail, Teams chats unread
or waiting for a reply, and Teams channel posts for the reader.

Reads only the store and the config: no network, no clock. The caller
passes `now` and `since`, so the same state always renders the same text.
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from email.utils import parseaddr
from itertools import pairwise

from readers_digest.config import Config, DigestSettings
from readers_digest.meetings import Meeting, meetings_between
from readers_digest.store import LastRuns, Mail, Snooze, Source, Store, Tag, Ticket
from readers_digest.teams import channel
from readers_digest.teams.channel import ChannelThread
from readers_digest.teams.chat import Message, Unread, Waiting, display_title, link, unread, waiting

# The subjects of unparsed mail the footer lists, newest first.
UNPARSED_SHOWN = 5
# What md escapes: enough that no text renders as a link, an image, emphasis,
# code or HTML. Bare URLs still autolink, but show what they lead to.
MARKDOWN_SPECIAL = re.compile(r"([\\`*_\[\]<>])")
# A Teams message's text shown on one line, before "…".
SAID_WIDTH = 120


@dataclass(frozen=True)
class Thread:
    """Mail of one folder that shares a Mail.thread_id: what the digest, the window and the review list as one."""

    # Oldest first; never empty. Only the mail the caller had: the digest's
    # is sent at or after its `since`.
    mails: tuple[Mail, ...]

    @property
    def latest(self) -> Mail:
        return self.mails[-1]

    @property
    def key(self) -> str:
        """Names the thread, whatever mail it gains: the key of its review tag, and of its row in the window."""
        return f"mail:{self.latest.account}:{self.latest.folder}:{self.latest.thread_id}"

    @property
    def subject(self) -> str:
        """The subject of its oldest mail, which its replies repeat with "Re:" and the like."""
        return self.mails[0].subject

    @property
    def flagged(self) -> bool:
        """The reader flagged any of its mail."""
        return any(m.flagged for m in self.mails)

    @property
    def answered(self) -> bool:
        """The reader answered its latest mail: a mail after their answer makes it unanswered again."""
        return self.latest.answered


def threads(mails: Iterable[Mail]) -> list[Thread]:
    """`mails` as threads, by account, folder and Mail.thread_id; the thread with the newest latest mail first.

    A thread's mails are ordered by sent_at, then Message-ID.
    """
    by_thread: dict[tuple[str, str, str], list[Mail]] = {}
    for m in sorted(mails, key=lambda m: (m.sent_at, m.message_id)):
        by_thread.setdefault((m.account, m.folder, m.thread_id), []).append(m)
    out = [Thread(tuple(ms)) for ms in by_thread.values()]
    return sorted(out, key=lambda x: (x.latest.sent_at, x.key), reverse=True)


def current_tags(store: Store, mail_threads: Iterable[Thread]) -> dict[str, Tag]:
    """The store's tags, by key, less those of `mail_threads` holding mail their tag was not made from.

    A mail thread's tag stands only while every mail of the thread was read
    by the review that made it (Store.reviewed_mail): a mail that arrived
    since, whatever its Date:, or one moved in from another folder, has the
    thread reviewed again, and it shows as not reviewed until then.
    """
    reviewed = store.reviewed_mail()
    stale = {x.key for x in mail_threads if any(reviewed.get(m.message_id) != x.key for m in x.mails)}
    return {k: t for k, t in store.tags().items() if k not in stale}


def thread_tag(store: Store, x: Thread) -> Tag | None:
    """The review's tag of `x`, a thread's mail as the store holds all of it (Store.thread_of: gone mail left out,
    or a gone mail alone), as current_tags would leave it for a digest whose `since` cut the thread where the
    review began reading it.

    So mail before the first one the tag was made from does not count
    against it; mail after it that the review did not read does. None when
    the thread has no tag, or that leaves none.
    """
    reviewed = store.reviewed_mail()
    first = next((i for i, m in enumerate(x.mails) if reviewed.get(m.message_id) == x.key), 0)
    return current_tags(store, [Thread(x.mails[first:])]).get(x.key)


@dataclass(frozen=True)
class Digest:
    """What the digest shows; format_digest renders it, and the window shows the same."""

    now: datetime
    since: datetime
    # Only tickets in focus (in_focus) are in the lists below.
    focus_only: bool
    settings: DigestSettings
    # The meetings of the local day of `now`, from the invites mail brought (meetings.meetings_between).
    meetings: list[Meeting]
    # Open tickets in no section with mail within their category's window_days, grouped by state: the
    # states of DigestSettings.state_order in that order, then the others
    # by name, then None (no mail named one yet). Oldest first in each.
    # States are grouped ignoring case, and named as state_order spells
    # them, or else as the group's oldest ticket does.
    open_by_state: list[tuple[str | None, list[Ticket]]]
    # Each section the rules name (rules.Rule.section), in the order they first name it, empty ones included.
    # Its tickets are in none of the lists here but `snoozed`.
    sections: list["Section"]
    # Open, first seen at or after `since`, oldest first.
    new: list[Ticket]
    # Open, first seen before `since`, that got their current state at or
    # after it; the oldest change first. A new or closed one is not here:
    # `new` and `closed` list it.
    changed: list[Ticket]
    # Open, with no mail for their category's stale_days or more; quietest first.
    stale: list[Ticket]
    # Closed at or after `since`, by when.
    closed: list[Ticket]
    # How many open tickets are left out for having no mail within their category's window_days, snoozed or not.
    hidden: int
    # Open tickets with mail within their category's window_days, left out
    # of every list above because their snooze is in force
    # (store.Snooze.holds), each with it; oldest first.
    snoozed: list[tuple[Ticket, Snooze]]
    # By Ticket.key, when each ticket went from a closed state to an open
    # one by a mail at or after `since` or within its category's
    # window_days of `now`, oldest first; a ticket that did not has no
    # entry. reopened_text counts only those within window_days.
    reopenings: dict[str, list[datetime]]
    # (account, folder, the threads of its unmatched mail sent at or after
    # `since`, as threads() orders them), for every `mail` folder in config
    # order, empty ones included.
    mail: list[tuple[str, str, list[Thread]]]
    # The review's tag of each reviewed mail thread (by Thread.key; see
    # current_tags for when a new mail takes it away) and
    # Teams conversation (by teams.chat.review_key) and channel thread (by teams.channel.review_key).
    tags: dict[str, Tag]
    mail_runs: LastRuns
    # Teams is read at all: its section is shown only then.
    teams_enabled: bool
    teams_runs: LastRuns
    # What Teams marks unread, by conversation, most recent first. Teams'
    # own read marker decides, not `since`.
    teams_unread: list[Unread]
    # 1:1 chats waiting for the reader's reply (teams.chat.waiting), within window_days's default.
    teams_waiting: list[Waiting]
    # A name for each conversation of teams_unread and teams_waiting: its title, or who is in it.
    teams_titles: dict[str, str]
    # Channel threads with posts mentioning the reader or replying in a thread of theirs that Teams marks unread,
    # the latest first; Teams' own read marks decide, not `since`.
    teams_channels: list[ChannelThread]
    # Mail of tickets folders no rule matched: how many, and the newest subjects.
    unparsed: int
    unparsed_subjects: list[str]


@dataclass(frozen=True)
class Section:
    """The tickets of the rules that name one section (rules.Rule.section), listed after Open instead of in it."""

    title: str
    # Open, with mail within their category's window_days and no snooze in force; oldest first.
    open: list[Ticket]
    # Closed at or after Digest.since, by when.
    closed: list[Ticket]


def collect(store: Store, cfg: Config, since: datetime, now: datetime, focus_only: bool = True) -> Digest:
    """The digest of what `store` holds, as of `now`: today's meetings; tickets new, changed or closed, and mail,
    at or after `since`.

    With focus_only, a ticket not in_focus is left out of every list; one
    whose category or assignee is not known yet stays in. An
    open ticket whose snooze holds at `now` is left out of every list too;
    a closed one is listed whether snoozed or not.
    """
    s = cfg.digest
    tickets = [t for t in store.tickets() if not focus_only or in_focus(t, s)]
    snoozes = store.snoozes()
    unclosed = [t for t in tickets if not s.is_closed(t.state)]
    in_window = [t for t in unclosed if now - t.last_seen <= timedelta(days=s.window_days.of(t.category))]
    snoozed = [(t, snoozes[t.key]) for t in in_window if t.key in snoozes and snoozes[t.key].holds(t, now)]
    snoozed_keys = {t.key for t, _ in snoozed}
    open_ = [t for t in in_window if t.key not in snoozed_keys]
    closed = sorted((t for t in tickets if s.is_closed(t.state) and closed_at(t) >= since),
                    key=lambda t: (closed_at(t), t.id, t.tracker))
    sections = [Section(title, [t for t in open_ if t.section == title], [t for t in closed if t.section == title])
                for title in dict.fromkeys(r.section for r in cfg.rules.rules if r.section)]
    open_ = [t for t in open_ if t.section is None]
    closed = [t for t in closed if t.section is None]
    mail_threads = threads(store.mail(since))
    convs, msgs = store.teams() if cfg.teams.enabled else ([], [])
    by_conv: dict[str, list[Message]] = {}
    for m in msgs:
        by_conv.setdefault(m.conversation_id, []).append(m)
    teams_unread = unread(convs, msgs)
    teams_waiting = waiting(convs, msgs, now, timedelta(hours=cfg.teams.reply_after_hours),
                            timedelta(days=s.window_days.default))
    unparsed, subjects = store.unparsed(UNPARSED_SHOWN)
    today = now.astimezone().date()
    return Digest(
        now=now,
        since=since,
        focus_only=focus_only,
        settings=s,
        meetings=meetings_between(store.invites(), midnight(today), midnight(today + timedelta(days=1))),
        open_by_state=_by_state(open_, s.state_order),
        sections=sections,
        new=[t for t in open_ if t.first_seen >= since],
        changed=sorted((t for t in open_ if t.first_seen < since and t.state_at is not None and t.state_at >= since),
                       key=lambda t: (t.state_at, t.id, t.tracker)),
        stale=sorted((t for t in open_ if now - t.last_seen >= timedelta(days=s.stale_days.of(t.category))),
                     key=lambda t: (t.last_seen, t.id, t.tracker)),
        closed=closed,
        hidden=len(unclosed) - len(in_window),
        snoozed=snoozed,
        reopenings=_reopenings(tickets, store.state_history(), s, since, now),
        mail=[(a, f, [x for x in mail_threads if (x.latest.account, x.latest.folder) == (a, f)])
              for a, f in cfg.mailboxes()],
        tags=current_tags(store, mail_threads),
        mail_runs=store.last_runs(Source.MAIL),
        teams_enabled=cfg.teams.enabled,
        teams_runs=store.last_runs(Source.TEAMS),
        teams_unread=teams_unread,
        teams_waiting=teams_waiting,
        teams_titles={c.id: display_title(c, by_conv.get(c.id, []))
                      for c in [u.conversation for u in teams_unread] + [w.conversation for w in teams_waiting]},
        teams_channels=channel.threads(store.teams_activities()) if cfg.teams.enabled else [],
        unparsed=unparsed,
        unparsed_subjects=subjects,
    )


def reopened_text(x: Ticket, d: Digest) -> str | None:
    """How often `x` reopened within its category's window_days (Digest.reopenings), as "reopened 2×"; None if
    it did not."""
    cut = d.now - timedelta(days=d.settings.window_days.of(x.category))
    n = sum(at >= cut for at in d.reopenings.get(x.key, ()))
    return f"reopened {n}×" if n else None


def opening_key(x: Ticket, d: Digest) -> str | None:
    """The key announcing open ticket `x`'s latest opening, if that was at or after d.since; else None.

    A ticket opens when first seen and again each time it reopens
    (Digest.reopenings). Its first opening's key is Ticket.key, as a new
    ticket is announced; a reopening's names when it happened, so each
    is news once.
    """
    times = d.reopenings.get(x.key)
    if times and times[-1] >= d.since:
        return f"{x.key} reopened {times[-1].isoformat()}"
    return x.key if x.first_seen >= d.since else None


def _reopenings(tickets: list[Ticket], history: dict[str, list[tuple[str, datetime]]], s: DigestSettings,
                since: datetime, now: datetime) -> dict[str, list[datetime]]:
    # Closed is decided here, from the config, not when mail is stored (ARCHITECTURE.md, "Decisions at read time").
    out = {}
    for t in tickets:
        cut = min(since, now - timedelta(days=s.window_days.of(t.category)))
        states = history.get(t.key, [])
        times = [at for (before, _), (after, at) in pairwise(states)
                 if at >= cut and s.is_closed(before) and not s.is_closed(after)]
        if times:
            out[t.key] = times
    return out


def stale_heading(s: DigestSettings) -> str:
    """The heading of the stale tickets: it names their days when every category has the same."""
    days = s.stale_days.uniform
    return "Stale" if days is None else f"Stale: no mail for {days} days or more"


def stale_days_shown(x: Ticket, s: DigestSettings) -> str | None:
    """How many days `x` stays quiet before it is stale, as "3 days", when stale_heading does not say; else None."""
    if s.stale_days.uniform is not None:
        return None
    days = s.stale_days.of(x.category)
    return f"{days} day{'' if days == 1 else 's'}"


def _stale_line(x: Ticket, d: Digest) -> str:
    line = f"{_short_line(x, d)} · last mail {age(d.now - x.last_seen)} ago"
    days = stale_days_shown(x, d.settings)
    return line + (f" · stale after {days}" if days else "")


def _footer_line(d: Digest, t: Callable[[datetime], str]) -> str:
    last_ok = t(d.mail_runs.last_ok_at) if d.mail_runs.last_ok_at else "never"
    footer = f"Last successful sync: {last_ok} · Unparsed subjects: {d.unparsed}"
    if d.teams_enabled and d.teams_runs.last_ok_at:
        footer += f" · Last Teams read: {t(d.teams_runs.last_ok_at)}"
    return footer + (f" · {len(d.snoozed)} snoozed" if d.snoozed else "")


def _hidden_line(d: Digest) -> str:
    window = d.settings.window_days.uniform
    return (f"Not shown: {d.hidden} open ticket{'s' if d.hidden != 1 else ''} with no mail "
            + (f"in the last {window} days" if window is not None else "within their category's window"))


def in_focus(t: Ticket, s: DigestSettings) -> bool:
    """`t` may be one the reader works on: each focus set finds its value of `t`, or `t` has none yet.

    The focuses are DigestSettings.focus on the category and focus_assignee on the assignee.
    """
    return all(text is None or focus.search(text) is not None for focus, text in _focuses(t, s))


def focus_known(t: Ticket, s: DigestSettings) -> bool:
    """in_focus(t, s) is not a guess, as far as a popup cares: no focus is set, or `t` has a category.

    An unknown category is a gap in what the rules read, and the ticket
    may well be outside the focus. An unknown assignee is not counted: it
    means nobody is assigned yet, or a rule that reads none (an alert),
    and such a ticket in the category's focus is one to hear about.
    """
    return s.focus is None or t.category is not None


def _focuses(t: Ticket, s: DigestSettings) -> list[tuple[re.Pattern[str], str | None]]:
    # Each focus that is set, with the text of `t` it searches: None when `t` has none yet.
    return [(f, text) for f, text in ((s.focus, t.category), (s.focus_assignee, t.assignee)) if f is not None]


def closed_at(t: Ticket) -> datetime:
    """When a closed ticket closed: the first mail that gave it its closed state."""
    return t.state_at or t.last_seen


def mail_group(x: Thread, tag: Tag | None) -> int:
    """Where mail thread `x`, reviewed as `tag` (None: not yet), is listed.

    0 for the reader to act on: flagged threads, and threads tagged for them
    that they have not answered; 1 the rest, unreviewed included; 2 FYI and
    noise. Group 2 is listed like the others, never only counted: the tag
    comes from a model reading text other people wrote, so a mail could ask
    to be tagged noise, and must not vanish from the digest by doing so.
    """
    if x.flagged:
        return 0
    if tag is None:
        return 1
    if tag.act == "me":
        return 1 if x.answered else 0
    return 2 if tag.act == "nobody" and tag.kind in ("fyi", "noise") else 1


def format_digest(d: Digest, tz: tzinfo | None = None) -> str:
    """`d` as Markdown, times in `tz` (None: the local zone)."""
    def t(dt: datetime) -> str:
        return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M")

    out = [f"# {'Tickets in focus' if d.focus_only else 'All tickets'}, {t(d.now)}", ""]
    out += _banner("Last mail sync", "The data below is from the last successful sync", d.mail_runs, t)
    if d.teams_enabled:
        out += _banner("Last Teams read", "Chats are from the last successful read", d.teams_runs, t)
    # Only when there are any: invites in mail are not the whole calendar, so "None" would be a claim.
    if d.meetings:
        _section(out, "Today", [_meeting_line(m, tz) for m in d.meetings])

    out += _open_lines(d)
    for sec in d.sections:
        out += _section_lines(sec, d, t)

    _section(out, f"New since {t(d.since)}", [_short_line(x, d) for x in d.new])
    _section(out, f"Changed since {t(d.since)}", [_changed_line(x, d, t) for x in d.changed])
    _section(out, stale_heading(d.settings), [_stale_line(x, d) for x in d.stale])
    _section(out, f"Closed since {t(d.since)}", [_short_line(x, d) for x in d.closed])

    for account, folder, in_folder in d.mail:
        groups = [[x for x in in_folder if mail_group(x, d.tags.get(x.key)) == g] for g in range(3)]
        lines = [_mail_line(x, d, t) for x in groups[0] + groups[1]]
        if groups[2]:
            lines += [""] if lines else []
            lines += [f"FYI / noise ({len(groups[2])}):", ""]
            lines += [_mail_line(x, d, t) for x in groups[2]]
        _section(out, f"New mail in {md(account)}/{md(folder)} since {t(d.since)}", lines, len(in_folder))

    # Only once Teams has been read: "None" would be a claim before then.
    if d.teams_enabled and d.teams_runs.last_ok_at:
        _section(out, "Unread in Teams", [_unread_line(u, d, t) for u in d.teams_unread])
        _section(out, "Waiting for your reply in Teams", [_waiting_line(w, d, t) for w in d.teams_waiting])
        _section(out, "In Teams channels", [_channel_line(x, t) for x in d.teams_channels])

    out += ["---", "", _footer_line(d, t)]
    if d.hidden:
        out.append(_hidden_line(d))
    if d.unparsed_subjects:
        out += ["", "Newest unparsed subjects (a rule may be missing; `readers-digest unparsed` groups them all,"
                " `readers-digest match` tries a rule):", ""]
        out += [f"- {md(s) or '(no subject)'}" for s in d.unparsed_subjects]
    out.append("")
    return "\n".join(out)


def previous_working_day(now: datetime, tz: tzinfo | None = None) -> datetime:
    """Midnight starting the working day before `now`'s, in `tz` (None: the local zone): the default `since`.

    Covers yesterday and today, and on a Monday reaches back to Friday.
    """
    d = now.astimezone(tz).date() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return midnight(d, tz)


def midnight(day: date, tz: tzinfo | None = None) -> datetime:
    """The start of `day` in `tz` (None: the local zone), with the offset the zone has then, not today's."""
    start = datetime.combine(day, time(0))
    return start.replace(tzinfo=tz) if tz is not None else start.astimezone()


def _banner(what: str, data_from: str, st: LastRuns, t: Callable[[datetime], str]) -> list[str]:
    if not st.failed:
        return []
    return [f"> **{what} failed** at {t(st.last_error_at)}: {md(st.last_error or '')}",
            f"> {data_from}, {t(st.last_ok_at)}." if st.last_ok_at else "> None has succeeded yet.", ""]


def _by_state(tickets: list[Ticket], order: tuple[str, ...]) -> list[tuple[str | None, list[Ticket]]]:
    # States that differ only in case are one group: rules match subjects
    # case-insensitively, and two ticket systems may spell a state apart.
    named = {o.casefold(): o for o in order}
    groups: dict[str | None, list[Ticket]] = {}
    names: dict[str | None, str | None] = {}
    for x in sorted(tickets, key=lambda x: (x.first_seen, x.id, x.tracker)):
        key = x.state.casefold() if x.state is not None else None
        groups.setdefault(key, []).append(x)
        names.setdefault(key, named.get(key, x.state))
    folded = list(named)

    def rank(key: str | None) -> tuple:
        if key is None:
            return (2, 0, "")
        if key in named:
            return (0, folded.index(key), "")
        return (1, 0, key)

    return [(names[k], groups[k]) for k in sorted(groups, key=rank)]


def _ticket(x: Ticket) -> str:
    # Angle brackets: the URL may hold characters that end a plain link.
    return f"[{md(x.id)}](<{x.url}>)" if x.url else md(x.id)


def _open_line(x: Ticket, d: Digest) -> str:
    parts = [_ticket(x), md(x.title or "") or "(no title)", _category(x), f"open {age(d.now - x.first_seen)}"]
    if x.reminders:
        parts.append(f"{'⚠ ' if x.reminders >= 2 else ''}{x.reminders} reminder{'s' if x.reminders > 1 else ''}")
    return "- " + " · ".join(parts + _reopened_part(x, d) + _action_links(x, d))


def _action_links(x: Ticket, d: Digest) -> list[str]:
    # A closed ticket has nothing left to take or resolve.
    if d.settings.is_closed(x.state):
        return []
    return [f"[{md(a.label)}](<{a.url}>)" for a in x.actions]


def _open_lines(d: Digest) -> list[str]:
    n_open = sum(len(ts) for _, ts in d.open_by_state)
    out = [f"## Open ({n_open})", ""]
    if not d.open_by_state:
        out += ["None.", ""]
    for state, ts in d.open_by_state:
        out += [f"### {md(state) if state else 'State unknown'} ({len(ts)})", ""]
        out += [_open_line(x, d) for x in ts]
        out.append("")
    return out


def _section_lines(sec: "Section", d: Digest, t: Callable[[datetime], str]) -> list[str]:
    out = [f"## {md(sec.title)} ({len(sec.open)})", ""]
    if not sec.open and not sec.closed:
        return out + ["None.", ""]
    if sec.open:
        out += [_open_line(x, d) for x in sec.open] + [""]
    if sec.closed:
        out += [f"### Closed since {t(d.since)} ({len(sec.closed)})", ""]
        out += [_short_line(x, d) for x in sec.closed] + [""]
    return out


def _short_line(x: Ticket, d: Digest) -> str:
    return _state_line(x, d, md(x.state or "") or "state unknown")


def _state_line(x: Ticket, d: Digest, state: str) -> str:
    # A ticket's line for the lists other than Open, `state` saying its state.
    parts = [_ticket(x), md(x.title or "") or "(no title)", _category(x), state]
    return "- " + " · ".join(parts + _reopened_part(x, d) + _action_links(x, d))


def _reopened_part(x: Ticket, d: Digest) -> list[str]:
    text = reopened_text(x, d)
    return [text] if text else []


def _changed_line(x: Ticket, d: Digest, t: Callable[[datetime], str]) -> str:
    assert x.state_at is not None, "Digest.changed holds only tickets with a state_at"
    return _state_line(x, d, f"{md(x.state or '') or 'state unknown'} since {t(x.state_at)}")


def _mail_line(x: Thread, d: Digest, t: Callable[[datetime], str]) -> str:
    tag, latest = d.tags.get(x.key), x.latest
    line = (f"- {t(latest.sent_at)} · {_tag_text(tag)}{md(sender_name(latest.sender))}"
            f" · {md(x.subject) or '(no subject)'}")
    if len(x.mails) > 1:
        line += f" · {len(x.mails)} mails"
    return line + (f"\n  - {md(tag.summary)}" if tag and tag.summary else "")


def _tag_text(tag: Tag | None) -> str:
    return f"[{md(tag.act)} · {md(tag.kind)}] · " if tag else ""


def _unread_line(u: Unread, d: Digest, t: Callable[[datetime], str]) -> str:
    c, last = u.conversation, u.messages[-1]
    title = md(d.teams_titles.get(c.id, c.title))
    return (f"- [{title}](<{link(c)}>) ({c.kind}) · {len(u.messages)} unread · {t(last.sent_at)} · "
            f"{md(said(last))}")


def _waiting_line(w: Waiting, d: Digest, t: Callable[[datetime], str]) -> str:
    c = w.conversation
    return f"- [{md(d.teams_titles.get(c.id, c.title))}](<{link(c)}>) · {md(waited(w, t))}"


def _channel_line(x: ChannelThread, t: Callable[[datetime], str]) -> str:
    last = x.activities[-1]
    n = len(x.activities)
    return (f"- [{md(channel.place(last))}](<{channel.link(last)}>)"
            + (f" · {n} unread" if n > 1 else "") + f" · {t(last.at)} · {md(posted(last))}")


def posted(a: channel.Activity) -> str:
    """`a` on one line: who, what they did, and what they wrote, cut as said() cuts."""
    return _said(f"{clean(a.sender_name) or 'someone'} ({channel.did(a)})", a.text or "(no text)")


def said(m: Message) -> str:
    """`m` on one line: who, and what they wrote, cut at SAID_WIDTH."""
    return _said(m.sender_name, clean(m.text) or "(text expired)")


def waited(w: Waiting, t: Callable[[datetime], str]) -> str:
    """When the message `w` waits on was sent, by `t`, and who wrote it with its stored text cut as said() does,
    on one line."""
    last = w.conversation.last
    assert last is not None, "teams.chat.waiting lists only chats with one"
    return f"{t(last.sent_at)} · " + (_said(last.sender_name, w.text) if w.text
                                       else clean(last.sender_name) or "someone")


def _said(name: str, text: str) -> str:
    text = clean(text)
    if len(text) > SAID_WIDTH:
        text = text[:SAID_WIDTH] + "…"
    return f"{clean(name) or 'someone'}: {text}"


def sender_name(sender: str) -> str:
    """The display name of a From: header, or its address when it has none, on one line."""
    name, addr = parseaddr(sender)
    return clean(name or addr or sender) or "(no sender)"


def meeting_time(m: Meeting, tz: tzinfo | None = None) -> str:
    """When `m` takes place, as "09:00–09:30" in `tz` (None: the local zone), or "All day"."""
    if m.all_day:
        return "All day"
    return f"{m.start.astimezone(tz):%H:%M}–{m.end.astimezone(tz):%H:%M}"


# What the digest says of a Meeting.unexpanded.
RECURRING_UNEXPANDED = "recurring, check your calendar"


def _meeting_line(m: Meeting, tz: tzinfo | None) -> str:
    parts = [f"{meeting_time(m, tz)} {md(m.summary) or '(no title)'}"]
    parts += [md(m.organizer)] if m.organizer else []
    parts += [RECURRING_UNEXPANDED] if m.unexpanded else []
    parts += [f"[join](<{m.join_url}>)"] if m.join_url else []
    return "- " + " · ".join(parts)


def _section(out: list[str], heading: str, lines: list[str], count: int | None = None) -> None:
    out += [f"## {heading} ({len(lines) if count is None else count})", ""]
    out += lines or ["None."]
    out.append("")


def _category(x: Ticket) -> str:
    return md(x.category) if x.category else "unknown category"


def age(delta: timedelta) -> str:
    """`delta` as a short age: whole hours below a day ("5h"), else whole days ("3d")."""
    hours = int(delta.total_seconds() // 3600)
    return f"{hours}h" if hours < 24 else f"{hours // 24}d"


def clean(s: str) -> str:
    """`s` on one line, runs of whitespace and control characters collapsed to one space.

    Subjects, names and messages are written by other people: nothing in
    one may break the one-item-per-line layout, nor reach a terminal as an
    escape sequence (ESC, BEL and the other C0 and C1 controls).
    """
    return " ".join(s.translate(_CONTROLS).split())


def clean_text(s: str) -> str:
    """`s` with its lines kept and every other control character removed, for text someone else wrote (a mail's
    body, a draft quoting it) on its way to a terminal: see clean. Line breaks become "\\n"; tabs stay."""
    return "\n".join(s.splitlines()).translate(_TEXT_CONTROLS)


# Every C0 and C1 control character, and DEL, mapped to a space.
_CONTROLS = dict.fromkeys([*range(0x20), *range(0x7F, 0xA0)], " ")
# The same less newline and tab, mapped to nothing.
_TEXT_CONTROLS = dict.fromkeys(set(_CONTROLS) - {ord("\n"), ord("\t")})


def md(s: str) -> str:
    """`s` cleaned (see clean), with the characters that start a Markdown link, emphasis, code or HTML escaped.

    For text other people wrote on its way into a Markdown file: none of it
    may render as a link or markup that reads as the tool's own.
    """
    return MARKDOWN_SPECIAL.sub(r"\\\1", clean(s))
