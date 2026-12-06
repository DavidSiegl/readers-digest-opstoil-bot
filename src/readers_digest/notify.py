"""One-line desktop notification after a timer run.

Announces new open tickets in focus, a section's tickets each time they
open or reopen, Teams messages written to the reader, Teams channel threads
that mention them or reply to them, and a failing source
once per outage, so a server that is down all day does
not raise a popup on every run. What has been announced is kept in the store.
"""

import html
import subprocess
from collections.abc import Callable
from datetime import datetime
from functools import partial

from readers_digest.config import Config
from readers_digest.digest import Digest, clean, collect, focus_known, opening_key
from readers_digest.store import Source, Store, Ticket
from readers_digest.teams import channel
from readers_digest.teams.chat import review_key, to_me

# Before a source's name, the key announcing its current outage.
FAILURE = "failure:"
# Ids a popup names before "and N more"; the full list is in digest.md.
MAX_IDS = 3


class NotifyError(Exception):
    """notify-send could not be run, or failed."""


def decide(store: Store, cfg: Config, since: datetime, now: datetime) -> tuple[str | None, list[str]]:
    """What to announce: (one line or None, the keys to mark announced once it is sent).

    Only tickets first seen at or after `since` are candidates, so a backfill
    of old mail does not announce weeks of history; a section's ticket is
    also one when it reopened then (digest.opening_key). A Teams
    conversation is announced again when a newer message to the reader
    arrives in it, and a channel thread when a newer activity does.
    """
    parts, keys = [], []
    for source in Source:
        st = store.last_runs(source)
        key = FAILURE + source.value
        prev = store.announced([key]).get(key)
        # Announced already, unless a success came after that.
        if st.failed and (prev is None or (st.last_ok_at is not None and prev <= st.last_ok_at)):
            parts.append(f"{source.value} failed: {st.last_error}")
            keys.append(key)

    d = collect(store, cfg, since, now)
    # Only tickets known to be in focus (focus_known): one of unknown category is in the digest, not worth a popup.
    known = [t for t in d.new if focus_known(t, cfg.digest)]
    # (what N of them are called, the keys announcing them with their names), in the order the line names them.
    news: list[tuple[Callable[[int], str], dict[str, str]]] = [(_new_tickets, {t.key: t.id for t in known})]
    news += [(partial(_opened, sec.title), _openings(sec.open, d, cfg)) for sec in d.sections]
    news.append((_chats, {review_key(u): d.teams_titles[u.conversation.id] for u in d.teams_unread
                          if any(to_me(u.conversation, m) for m in u.messages)}))
    news.append((_channels, {channel.review_key(x): channel.place(x.activities[-1]) for x in d.teams_channels}))
    seen = store.announced([k for _, names in news for k in names])
    for what, names in news:
        names = {k: v for k, v in names.items() if k not in seen}
        if names:
            parts.append(_list(list(names.values()), what(len(names))))
            keys += names
    return ("; ".join(parts) or None), keys


def _new_tickets(n: int) -> str:
    return f"{n} new ticket{'s' if n > 1 else ''}"


def _opened(section: str, n: int) -> str:
    return f"{section}: {n} opened"


def _chats(n: int) -> str:
    return f"Teams: {n} chat{'s' if n > 1 else ''} for you"


def _channels(n: int) -> str:
    return f"Teams: {n} channel thread{'s' if n > 1 else ''} for you"


def _openings(tickets: list[Ticket], d: Digest, cfg: Config) -> dict[str, str]:
    # Each of `tickets` in focus that opened or reopened since d.since, by the key announcing it, with its id.
    out = {}
    for t in tickets:
        key = opening_key(t, d)
        if key is not None and focus_known(t, cfg.digest):
            out[key] = t.id
    return out


def _list(names: list[str], what: str) -> str:
    # Two threads of one channel have one name: it is shown once.
    names = list(dict.fromkeys(names))
    shown = ", ".join(names[:MAX_IDS])
    more = f" and {len(names) - MAX_IDS} more" if len(names) > MAX_IDS else ""
    return f"{what} ({shown}{more})"


def send(line: str, run: Callable = subprocess.run) -> None:
    """Show `line` as a desktop notification, on one line and as plain text; raises NotifyError."""
    # Notification servers read the body as markup, and `line` quotes chat
    # titles and server errors.
    body = html.escape(clean(line), quote=False)
    try:
        p = run(["notify-send", "--app-name=readers-digest", "readers-digest", body], capture_output=True, text=True,
                timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise NotifyError(f"cannot run notify-send: {e}") from e
    if p.returncode != 0:
        detail = (p.stderr or "").strip().splitlines()
        raise NotifyError(f"notify-send exited {p.returncode}: {detail[0] if detail else ''}".rstrip(": "))
