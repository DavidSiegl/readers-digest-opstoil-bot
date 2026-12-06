"""The digest and one mail as JSON, for scripts and status bars: the shape of `show --json` and `mail --json`.

Rules every object here keeps, for a script to rely on:

- A time is ISO 8601 with its offset, to the second, in the zone the
  caller gives (the local zone by default).
- A field that can be absent is present and null, never left out.
- VERSION stays while fields are only added; renaming or removing a field,
  or changing what one means, raises it.
- Keys are the ones the window, the notifier and review use (Ticket.key,
  Thread.key, teams.chat.review_key, teams.channel.review_key), and a waiting chat's is review_key's
  form naming the message waited on.

README's "JSON for scripts" shows the shape by example.
"""

import json
import re
from datetime import datetime, tzinfo

from readers_digest.config import Role
from readers_digest.digest import Digest, Thread
from readers_digest.meetings import Meeting
from readers_digest.store import LastRuns, Mail, Tag, Ticket
from readers_digest.teams import channel
from readers_digest.teams.channel import Activity, ChannelThread
from readers_digest.teams.chat import Message, Unread, Waiting, review_key

VERSION = 1


def digest(d: Digest, tz: tzinfo | None = None) -> dict:
    """`d` as the object `show --json` prints, times in `tz` (None: the local zone).

    `tickets` is flat: each ticket the digest shows, once, with the lists
    the Markdown puts it under as fields (new, changed, stale, closed,
    snoozed). `teams`, `teams_waiting` and `teams_channels`, and
    `sources.teams`, are null when Teams is off.
    """
    def t(dt: datetime | None) -> str | None:
        return _time(dt, tz)

    teams = d.teams_enabled
    return {
        "version": VERSION,
        "generated_at": t(d.now),
        "since": t(d.since),
        "focus_only": d.focus_only,
        "sources": {"mail": _source(d.mail_runs, tz), "teams": _source(d.teams_runs, tz) if teams else None},
        "meetings": [_meeting(m, tz) for m in d.meetings],
        "tickets": _tickets(d, tz),
        "hidden": d.hidden,
        "mail": [_thread(x, d.tags.get(x.key), tz) for _, _, xs in d.mail for x in xs],
        "teams": [_unread(u, d, tz) for u in d.teams_unread] if teams else None,
        "teams_waiting": [_waiting(w, d, tz) for w in d.teams_waiting] if teams else None,
        "teams_channels": [_channel_thread(x, d, tz) for x in d.teams_channels] if teams else None,
        "unparsed": {"count": d.unparsed, "subjects": list(d.unparsed_subjects)},
    }


def mail(m: Mail, gone: bool, thread_key: str, tag: Tag | None, tz: tzinfo | None = None) -> dict:
    """`m` whole, as the object `mail --json` prints: its headers, its text, whether it is `gone` from its folder
    (Store.mark_gone), and `tag`, the review's tag of its thread, whose key is `thread_key`; times in `tz` (None:
    the local zone).

    `mail.text` is the kept text; when it is null, `mail.text_note` says why
    (text_note).
    """
    return {"version": VERSION,
            "mail": _mail(m, tz) | {"text": m.body_text, "text_note": text_note(m), "gone": gone},
            "thread_key": thread_key, "tag": _tag(tag)}


def dumps(obj: dict) -> str:
    """`obj` as indented JSON, non-ASCII text as itself but C1 controls and DEL escaped as \\u00XX (json.dumps
    escapes the C0 ones), so that printing it sends no escape sequence someone else wrote to a terminal
    (digest.clean)."""
    return _C1.sub(lambda c: f"\\u{ord(c[0]):04x}", json.dumps(obj, ensure_ascii=False, indent=2))


# The characters json.dumps leaves raw with ensure_ascii=False that a terminal may act on. They occur only inside
# strings, where \u00XX means the same.
_C1 = re.compile("[\x7f-\x9f]")


def text_note(m: Mail) -> str | None:
    """Why `m` has no text, in words: the store's body_note, or that a tickets folder's text is never kept;
    None when it has text."""
    if m.body_text is not None:
        return None
    return m.body_note or ("not kept for a tickets folder" if m.role == Role.TICKETS else "not fetched")


def _time(dt: datetime | None, tz: tzinfo | None) -> str | None:
    return None if dt is None else dt.astimezone(tz).isoformat(timespec="seconds")


def _source(r: LastRuns, tz: tzinfo | None) -> dict:
    return {"last_ok_at": _time(r.last_ok_at, tz), "failed": r.failed, "error": r.last_error if r.failed else None,
            "needs_login": r.needs_login}


def _meeting(m: Meeting, tz: tzinfo | None) -> dict:
    return {"start": _time(m.start, tz), "end": _time(m.end, tz), "summary": m.summary, "organizer": m.organizer,
            "join_url": m.join_url, "all_day": m.all_day, "unexpanded": m.unexpanded}


def _tickets(d: Digest, tz: tzinfo | None) -> list[dict]:
    """Every ticket `d` lists: open by state, then each section's, then closed, then snoozed.

    Those lists are disjoint (Digest), so each ticket is here once; new,
    changed and stale are subsets of the open ones.
    """
    new, changed, stale = ({x.key for x in xs} for xs in (d.new, d.changed, d.stale))
    closed = d.closed + [x for sec in d.sections for x in sec.closed]
    snoozes = {x.key: s for x, s in d.snoozed}
    shown = [x for _, xs in d.open_by_state for x in xs] + [x for sec in d.sections for x in sec.open]
    shown += closed + [x for x, _ in d.snoozed]
    closed_keys = {x.key for x in closed}
    return [_ticket(x, tz) | {
        "new": x.key in new, "changed": x.key in changed, "stale": x.key in stale, "closed": x.key in closed_keys,
        "reopened_at": [_time(at, tz) for at in d.reopenings.get(x.key, [])],
        "snoozed": None if (s := snoozes.get(x.key)) is None else {"until": _time(s.until, tz)}}
        for x in shown]


def _ticket(x: Ticket, tz: tzinfo | None) -> dict:
    return {"key": x.key, "tracker": x.tracker, "id": x.id, "title": x.title, "url": x.url, "category": x.category,
            "state": x.state, "state_at": _time(x.state_at, tz), "first_seen": _time(x.first_seen, tz),
            "last_seen": _time(x.last_seen, tz), "reminders": x.reminders, "section": x.section,
            "assignee": x.assignee, "actions": [{"label": a.label, "url": a.url} for a in x.actions]}


def _tag(tag: Tag | None) -> dict | None:
    return None if tag is None else {"act": tag.act, "kind": tag.kind, "summary": tag.summary, "draft": tag.draft}


def _mail(m: Mail, tz: tzinfo | None) -> dict:
    return {"message_id": m.message_id, "account": m.account, "folder": m.folder, "sent_at": _time(m.sent_at, tz),
            "sender": m.sender, "subject": m.subject, "answered": m.answered, "flagged": m.flagged}


def _thread(x: Thread, tag: Tag | None, tz: tzinfo | None) -> dict:
    return {"key": x.key, "account": x.latest.account, "folder": x.latest.folder, "subject": x.subject,
            "latest_at": _time(x.latest.sent_at, tz), "flagged": x.flagged, "answered": x.answered,
            "mails": [_mail(m, tz) for m in x.mails], "tag": _tag(tag)}


def _message(m: Message, tz: tzinfo | None) -> dict:
    return {"id": m.id, "sent_at": _time(m.sent_at, tz), "sender": m.sender_name, "text": m.text,
            "mentions_me": m.mentions_me, "quotes_me": m.quotes_me}


def _unread(u: Unread, d: Digest, tz: tzinfo | None) -> dict:
    c, key = u.conversation, review_key(u)
    return {"key": key, "id": c.id, "kind": c.kind, "title": d.teams_titles.get(c.id, c.title),
            "messages": [_message(m, tz) for m in u.messages], "tag": _tag(d.tags.get(key))}


def _waiting(w: Waiting, d: Digest, tz: tzinfo | None) -> dict:
    c, last = w.conversation, w.conversation.last
    assert last is not None, "teams.chat.waiting lists only chats with one"
    return {"key": f"teams:{c.id}:{last.id}", "id": c.id, "title": d.teams_titles.get(c.id, c.title),
            "sender": last.sender_name, "sent_at": _time(last.sent_at, tz), "text": w.text or None}


def _channel_thread(x: ChannelThread, d: Digest, tz: tzinfo | None) -> dict:
    key, last = channel.review_key(x), x.activities[-1]
    return {"key": key, "channel_id": last.channel_id, "root_id": last.root_id, "team": last.team or None,
            "channel": last.channel or None, "link": channel.link(last),
            "activities": [_activity(a, tz) for a in x.activities], "tag": _tag(d.tags.get(key))}


def _activity(a: Activity, tz: tzinfo | None) -> dict:
    return {"id": a.id, "kind": a.kind, "message_id": a.message_id, "at": _time(a.at, tz), "sender": a.sender_name,
            "text": a.text}
