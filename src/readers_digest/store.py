"""SQLite state: the mail sync read, the tickets folded from it, IMAP cursors, what review, notifier and reader did.

`message` is the source of truth. Each row also holds what the rules made
of it (rules.Match), and `ticket` holds one row per ticket, recomputed from
that ticket's whole history in Date: order whenever a mail about it
arrives. So the order mail arrives in never matters, and a ticket's row is
the same however its mail was read.

A tickets folder's mail keeps the start of its body (`head`) for as long
as the mail itself, past the expiry of mail text, so that a rule's body
pattern can read it again whenever the rules change.

The rules' fingerprint is stored too. A Store opened with different rules
matches every stored message again and refolds every ticket before it does
anything else, so a rule fixed in the config also fixes the mail it used to
misread, with nothing to remember to run.

What the reader did is the tickets they snoozed (Snooze): their own
state, kept here so that the mailbox is never written to.
"""

import json
import os
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple, Self, overload

from readers_digest.rules import Action, Kind, Match, Rules
from readers_digest.teams.channel import Activity
from readers_digest.teams.chat import Conversation, LastMessage, Message

SCHEMA = """
-- Every mail a sync read, once, by Message-ID: a mail in two folders is kept
-- as the first one read, until it is gone from that one (Store.update_flags
-- says where it goes then). kind to assignee, and actions, are what the rules
-- made of the subject and head (rules.Match), all NULL but kind when no rule
-- matched; actions is Match.actions as a JSON array of [label, url] pairs,
-- NULL for none. body_text
-- is NULL when the text was not fetched or has expired; body_note then says
-- why, unless the mail is in a tickets folder, whose text is never kept.
-- head is the start of the text of a mail stored from a tickets folder
-- (Mail.head), never expired; NULL for mail stored from a mail folder, and
-- until a sync fetched it. in_reply_to is Mail.in_reply_to, NULL for none;
-- refs is Mail.references, its Message-IDs separated by spaces, "" for none.
-- thread_id is Mail.thread_id. refs is NULL, and thread_id the mail's own
-- Message-ID, for mail stored before version 4 until a sync reads it again.
-- answered and flagged are Mail.answered and Mail.flagged (0 or 1) as the
-- last sync that read the mail in its folder found them. gone is 1 for mail
-- of a mail folder that the last sync no longer found there (mark_gone):
-- moved or deleted in another client; the digest leaves it out. calendar is
-- Mail.calendar, never expired and kept when the mail is gone.
CREATE TABLE IF NOT EXISTS message (
    message_id TEXT PRIMARY KEY,
    account    TEXT NOT NULL,
    folder     TEXT NOT NULL,
    role       TEXT NOT NULL,
    sent_at    TEXT NOT NULL,
    sender     TEXT NOT NULL,
    subject    TEXT NOT NULL,
    body_text  TEXT,
    body_note  TEXT,
    head       TEXT,
    in_reply_to TEXT,
    refs       TEXT,
    thread_id  TEXT,
    answered   INTEGER NOT NULL DEFAULT 0,
    flagged    INTEGER NOT NULL DEFAULT 0,
    gone       INTEGER NOT NULL DEFAULT 0,
    kind       TEXT NOT NULL,
    ticket_id  TEXT,
    title      TEXT,
    state      TEXT,
    category   TEXT,
    rule       TEXT,
    tracker    TEXT,
    url        TEXT,
    section    TEXT,
    assignee   TEXT,
    calendar   TEXT,
    actions    TEXT
);
CREATE INDEX IF NOT EXISTS message_tracker_ticket ON message (tracker, ticket_id);
CREATE INDEX IF NOT EXISTS message_sent_at ON message (sent_at);

-- One row per ticket, folded from its messages (_fold): see Ticket.
CREATE TABLE IF NOT EXISTS ticket (
    tracker    TEXT NOT NULL,
    id         TEXT NOT NULL,
    url        TEXT,
    title      TEXT,
    category   TEXT,
    state      TEXT,
    state_at   TEXT,
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL,
    reminders  INTEGER NOT NULL,
    section    TEXT,
    assignee   TEXT,
    actions    TEXT,
    PRIMARY KEY (tracker, id)
);

-- How far each folder has been read: the highest UID seen, valid while the
-- server's UIDVALIDITY for the folder stays the same.
CREATE TABLE IF NOT EXISTS cursor (
    account     TEXT NOT NULL,
    folder      TEXT NOT NULL,
    uidvalidity INTEGER NOT NULL,
    last_uid    INTEGER NOT NULL,
    PRIMARY KEY (account, folder)
);

-- The outcome of the latest attempts to read each source (Source), for the
-- digest's footer and its banners. error_wants_login is 1 when the failure at
-- last_error_at was for want of a login (LastRuns.error_wants_login).
CREATE TABLE IF NOT EXISTS run (
    source            TEXT PRIMARY KEY,
    last_ok_at        TEXT,
    last_error_at     TEXT,
    last_error        TEXT,
    error_wants_login INTEGER NOT NULL DEFAULT 0
);

-- Teams chats as the last read listed them (teams.chat.Conversation), and the
-- text messages read from them (teams.chat.Message). text is NULL once
-- expired; a message still unread keeps it. The last_ columns are
-- Conversation.last, all NULL when it is None.
CREATE TABLE IF NOT EXISTS teams_conversation (
    id               TEXT PRIMARY KEY,
    kind             TEXT NOT NULL,
    title            TEXT NOT NULL,
    last_message_at  TEXT,
    tenant           TEXT,
    unread           INTEGER NOT NULL,
    read_at          TEXT,
    last_id          TEXT,
    last_sent_at     TEXT,
    last_sender_name TEXT,
    last_mine        INTEGER
);
CREATE TABLE IF NOT EXISTS teams_message (
    conversation_id TEXT NOT NULL,
    id              TEXT NOT NULL,
    sent_at         TEXT NOT NULL,
    sender_id       TEXT NOT NULL,
    sender_name     TEXT NOT NULL,
    text            TEXT,
    mine            INTEGER NOT NULL,
    mentions_me     INTEGER NOT NULL,
    quotes_me       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (conversation_id, id)
);

-- The unread channel activities (teams.channel.Activity) the last read of
-- the activity feed found: all of them, replaced each time, so one Teams
-- says is read is gone, with its text. group_id is '' when unknown.
CREATE TABLE IF NOT EXISTS teams_activity (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    channel_id  TEXT NOT NULL,
    message_id  TEXT NOT NULL,
    root_id     TEXT NOT NULL,
    at          TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    text        TEXT NOT NULL,
    channel     TEXT NOT NULL,
    team        TEXT NOT NULL,
    group_id    TEXT NOT NULL,
    tenant      TEXT,
    whole       INTEGER NOT NULL DEFAULT 0
);

-- What the notifier has announced, so each thing is announced once: a
-- Ticket.key, a reopening's key (digest.opening_key), or a source's failure
-- key for its current outage (notify.decide).
CREATE TABLE IF NOT EXISTS announced (
    key TEXT PRIMARY KEY,
    at  TEXT NOT NULL
);

-- What review's model made of a mail thread or a Teams conversation
-- (review.py), by the entry's key: digest.Thread.key,
-- teams.chat.review_key or teams.channel.review_key. A Teams entry with a tag has been reviewed and is not
-- sent again; a mail thread, as long as reviewed_mail names its key for each of
-- its mails. draft is a reply for the reader to edit, or NULL.
CREATE TABLE IF NOT EXISTS tag (
    key        TEXT PRIMARY KEY,
    act        TEXT NOT NULL,
    kind       TEXT NOT NULL,
    summary    TEXT NOT NULL,
    draft      TEXT,
    at         TEXT NOT NULL
);

-- For each mail a review read, the key of the tag (tag.key, a mail thread's)
-- made from it last. A mail without a row has not been reviewed.
CREATE TABLE IF NOT EXISTS reviewed_mail (
    message_id TEXT PRIMARY KEY,
    key        TEXT NOT NULL
);

-- Tickets the reader snoozed (Snooze), by the ticket's tracker and id.
-- until is NULL for a snooze for good; state_at is the ticket's state_at
-- when it was snoozed, NULL if it had no state then.
CREATE TABLE IF NOT EXISTS snooze (
    tracker  TEXT NOT NULL,
    id       TEXT NOT NULL,
    until    TEXT,
    state_at TEXT,
    PRIMARY KEY (tracker, id)
);

-- Settings of the db itself; key 'rules' holds Rules.fingerprint of the rules
-- the message rows were matched with.
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# PRAGMA user_version of a db this code made. Every change to SCHEMA needs
# this raised, an added table or index too: an open that finds this version
# and unchanged rules runs none of SCHEMA. A change to a table that exists
# also needs a step in Store._add_columns that takes an older db's rows there;
# an added one needs none, since _upgrade runs SCHEMA on any older db. A change
# to how _fold reads mail needs it raised too, since an upgrade refolds every
# ticket: version 8 has a state spelled in another case keep its state_at.
# Version 9 adds the snooze table, 10 the section of message and ticket, 11
# marks a run's failure that wants a login, 12 the assignee of message and ticket,
# 13 the calendar of message, 14 the actions of message and ticket, 15 a Teams
# chat's newest text message and whether a Teams message quotes the reader,
# 16 the Teams channel activities.
SCHEMA_VERSION = 16

# The columns each version added to a table older than it, as (version, table,
# column definition), for Store._add_columns. A row stored before has the
# column's default until what fills it in runs: _upgrade's re-match for what
# rules read, else as each comment says.
_ADDED_COLUMNS = (
    (2, "message", "tracker TEXT"),
    (2, "message", "url TEXT"),
    # The start of a ticket mail's body: none until a sync reads the mail again (record).
    (3, "message", "head TEXT"),
    # Thread headers: none until a sync reads the mail again (record).
    (4, "message", "in_reply_to TEXT"),
    (4, "message", "refs TEXT"),
    (4, "message", "thread_id TEXT"),
    # \Answered and \Flagged: neither until a sync reads the mail again (record).
    (5, "message", "answered INTEGER NOT NULL DEFAULT 0"),
    (5, "message", "flagged INTEGER NOT NULL DEFAULT 0"),
    # Mail gone from its folder: not, until a sync finds it gone (mark_gone).
    (6, "message", "gone INTEGER NOT NULL DEFAULT 0"),
    (10, "message", "section TEXT"),
    (10, "ticket", "section TEXT"),
    # A failure that wants a login: not marked, until the next sync fails again.
    (11, "run", "error_wants_login INTEGER NOT NULL DEFAULT 0"),
    (12, "message", "assignee TEXT"),
    (12, "ticket", "assignee TEXT"),
    # An invite: none until a sync reads the mail again (record).
    (13, "message", "calendar TEXT"),
    (14, "message", "actions TEXT"),
    (14, "ticket", "actions TEXT"),
    # Conversation.last: None until the next sync replaces the chat list (record_teams).
    (15, "teams_conversation", "last_id TEXT"),
    (15, "teams_conversation", "last_sent_at TEXT"),
    (15, "teams_conversation", "last_sender_name TEXT"),
    (15, "teams_conversation", "last_mine INTEGER"),
    # Not for a message stored before: it is never read again.
    (15, "teams_message", "quotes_me INTEGER NOT NULL DEFAULT 0"),
)


@dataclass(frozen=True)
class Mail:
    """One mail as sync read it."""

    message_id: str
    account: str
    folder: str
    # config.Role's value: "tickets" or "mail".
    role: str
    sent_at: datetime
    sender: str
    subject: str
    body_text: str | None = None
    body_note: str | None = None
    # The start of the text of a tickets folder's mail, for rules' body
    # patterns; None for a mail folder's mail, and when it was not fetched.
    head: str | None = None
    # The last Message-ID of its In-Reply-To header, angle brackets kept;
    # None when it has none. The last, since the obsolete form of RFC 5322,
    # 4.5.4, may name the sender's <address> before it.
    in_reply_to: str | None = None
    # The Message-IDs of its References header, oldest ancestor first.
    references: tuple[str, ...] = ()
    # Its IMAP flags \Answered (the reader replied) and \Flagged (marked
    # for follow-up), as the folder held them when sync read it.
    answered: bool = False
    flagged: bool = False
    # The text of its text/calendar part, an invite (meetings.py), for a
    # mail folder's mail that has one; None otherwise, and when its body was
    # not fetched.
    calendar: str | None = None

    @property
    def thread_id(self) -> str:
        """The Message-ID of the mail its thread starts with, as far as its headers tell.

        That is the first of its References, else its In-Reply-To, else its
        own Message-ID: so two replies to one mail share a thread id.
        """
        return self.references[0] if self.references else self.in_reply_to or self.message_id


@dataclass(frozen=True)
class Cursor:
    """Where a folder's last sync stopped: the folder's UIDVALIDITY then, and the highest UID it read."""

    account: str
    folder: str
    uidvalidity: int
    last_uid: int


@dataclass(frozen=True)
class Ticket:
    """One ticket as folded from all its mail (the module docstring says how)."""

    # The ticket system (rules.Match.tracker); with `id`, what identifies the ticket.
    tracker: str
    # The id as the ticket system shows it, unique only within `tracker`.
    id: str
    # Its web page, as the rule that read its newest mail made it; None when that rule has no url.
    url: str | None
    title: str | None
    category: str | None
    # None while no mail about it has named a state.
    state: str | None
    # When it entered `state`: the Date: of the first mail that gave the state it has now.
    state_at: datetime | None
    first_seen: datetime
    last_seen: datetime
    # Reminders since it entered its state, or since it was first seen if it has none.
    reminders: int
    # The digest section it is listed in (rules.Rule.section), as the rule of its newest mail that names one
    # gives it; None for Open.
    section: str | None = None
    # Who it is assigned to, as its newest mail naming anyone says (rules.Match.assignee); None while none has.
    assignee: str | None = None
    # Links for doing something to it in its ticket system, as the rule of its newest mail that names any made
    # them (rules.Match.actions).
    actions: tuple[Action, ...] = ()

    @property
    def key(self) -> str:
        """Names the ticket among every ticket and every other kind of entry, as the notifier and the window key it."""
        return _ticket_key(self.tracker, self.id)


def _ticket_key(tracker: str, id: str) -> str:
    """The Ticket.key of the ticket `id` of `tracker`, for a stored row that is not yet a Ticket."""
    # _TICKET_KEYS spells it the same in SQL.
    return f"ticket:{tracker}:{id}"


@dataclass(frozen=True)
class Snooze:
    """A ticket the reader snoozed: left out of the digest until a date, or for good, unless its state changes."""

    # When it ends; None for a snooze for good.
    until: datetime | None
    # The ticket's Ticket.state_at when it was snoozed, None if it had no state then.
    state_at: datetime | None

    def holds(self, t: Ticket, now: datetime) -> bool:
        """This snooze of `t` is in force at `now`: `until` is after `now`, or None, and `t` entered no state since.

        A mail that gives `t` another state, or the same again after another,
        moves its state_at later and ends the snooze. A mail read late that
        moves state_at earlier within the state it has is no change of
        state (_fold), and the snooze holds.
        """
        entered = t.state_at is not None and (self.state_at is None or t.state_at > self.state_at)
        return (self.until is None or now < self.until) and not entered


@dataclass(frozen=True)
class Tag:
    """What review's model made of one mail or Teams conversation."""

    # The entry's key: digest.Thread.key, or teams.chat.review_key.
    key: str
    # Who has to do something: review.ACTS.
    act: str
    # What it is: review.KINDS.
    kind: str
    summary: str
    draft: str | None


class Source(StrEnum):
    """What a run reads; each has its own LastRuns."""

    MAIL = "mail"
    TEAMS = "teams"


@dataclass(frozen=True)
class LastRuns:
    """When a Source was last read successfully and when it last failed, with that failure's one-line error."""

    last_ok_at: datetime | None
    last_error_at: datetime | None
    last_error: str | None
    # The failure at last_error_at was for want of a login, whether or not a success came after it.
    error_wants_login: bool = False

    @property
    def failed(self) -> bool:
        """The latest attempt failed."""
        return self.last_error_at is not None and (self.last_ok_at is None or self.last_error_at > self.last_ok_at)

    @property
    def needs_login(self) -> bool:
        """The latest attempt failed for want of a login: teams-login, then a sync, would mend it."""
        return self.failed and self.error_wants_login


class Pruned(NamedTuple):
    """How many tickets and stored messages a prune deleted, or would delete."""

    tickets: int
    messages: int


# A Teams message the reader has not read yet: it keeps its text and is not
# pruned, however old, until Teams says it is read.
_STILL_UNREAD = ("EXISTS (SELECT 1 FROM teams_conversation c WHERE c.id = teams_message.conversation_id"
                 " AND c.unread = 1 AND (c.read_at IS NULL OR teams_message.sent_at > c.read_at))")
# The review key of every stored Teams message and channel activity (teams.chat.review_key and
# teams.channel.review_key, which this must spell the same).
_REVIEW_KEYS = ("SELECT 'teams:' || conversation_id || ':' || id FROM teams_message"
                " UNION ALL SELECT 'teams-channel:' || id FROM teams_activity")
# The Ticket.key of every ticket row satisfying `{where}`, which this must spell the same.
_TICKET_KEYS = "SELECT 'ticket:' || tracker || ':' || id FROM ticket WHERE {where}"


def default_path() -> Path:
    """Where the state db is without --db.

    That is readers-digest/state.db in $XDG_STATE_HOME,
    or in ~/.local/state when that is unset or relative.
    """
    base = os.environ.get("XDG_STATE_HOME", "")
    # The XDG base directory spec says a relative value is to be ignored.
    root = Path(base) if os.path.isabs(base) else Path.home() / ".local/state"
    return root / "readers-digest" / "state.db"


class Store:
    """The state db at `path`, made if missing, its messages matched with `rules`.

    Opening it makes the file owner-only (it holds mail text), and the
    default state directory too; upgrades its schema; and re-matches every
    message if `rules` differ from the rules it was last matched with. Raises OSError or sqlite3.Error,
    noting the path, when it cannot be opened, and sqlite3.DatabaseError
    for a db a newer version of this tool wrote.
    """

    def __init__(self, path: Path, rules: Rules):
        self.path = path
        self.rules = rules
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # mkdir's mode does nothing for a directory that exists: teams-login
            # or the gui may have made it first, with the umask's permissions.
            # A directory chosen with --db is left as its owner set it.
            if path.parent == default_path().parent:
                os.chmod(path.parent, 0o700)
            # isolation_level=None: no implicit BEGIN. Every transaction is
            # opened by _transaction(), so what is atomic is visible here.
            self.con = sqlite3.connect(path, isolation_level=None, timeout=30)
            os.chmod(path, 0o600)
            self.con.row_factory = sqlite3.Row
            self._upgrade()
        except (OSError, sqlite3.Error) as e:
            e.add_note(f"opening state db {path}")
            raise

    def close(self) -> None:
        """Close the database; leaving the `with` block does the same."""
        self.con.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _upgrade(self) -> None:
        # Most opens find nothing to do. Checked without the write lock, so
        # the window does not wait on a sync's long transaction to learn that.
        if self._current():
            return
        with self._transaction():
            version = self.con.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                e = sqlite3.DatabaseError(f"schema version {version} is newer than this version's {SCHEMA_VERSION}")
                e.add_note("a newer readers-digest wrote it; upgrade, or pass another --db")
                raise e
            self._add_columns(version)
            for statement in _statements(SCHEMA):
                self.con.execute(statement)
            if version in (1, 2, 3, 4, 5, 6):
                # Version 7 tags a mail thread, not a mail: a single mail's
                # tag goes, and its thread is reviewed again. After SCHEMA,
                # which makes the tag table of a db older than it.
                self.con.execute("DELETE FROM tag WHERE key NOT LIKE 'teams:%'")
            self.con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            stored = self.con.execute("SELECT value FROM meta WHERE key = 'rules'").fetchone()
            if version < SCHEMA_VERSION or stored is None or stored[0] != self.rules.fingerprint:
                self._rematch()

    def _add_columns(self, version: int) -> None:
        """Change a db of schema `version` as SCHEMA cannot, inside _upgrade's transaction, before SCHEMA runs.

        Adds the columns later versions added (_ADDED_COLUMNS), and moves or
        drops what they changed. Tables a version added are left to SCHEMA,
        which makes them; _upgrade's re-match fills in what the new columns
        hold. A new db (version 0) is left alone: SCHEMA makes its tables
        whole.
        """
        if version == 0:
            return
        if version == 1:
            # Version 2 keys a ticket by its tracker too. The ticket rows
            # are rebuilt by the re-match below, so they need no moving.
            # Version 1 announced a ticket by its bare id; its Ticket.key
            # now is that of the tracker rules share when they name none
            # (Rule.tracker), so a config without trackers announces
            # nothing twice.
            self.con.execute("UPDATE announced SET key = 'ticket::' || key"
                             " WHERE key NOT LIKE 'failure:%' AND key NOT LIKE 'teams:%'")
            self.con.execute("DROP INDEX message_ticket")
            self.con.execute("DROP TABLE ticket")
        # A table the db lacks (version 1's ticket table, dropped above; the
        # Teams tables of a db older than them) is left to SCHEMA, which makes it with every column.
        tables = {r[0] for r in self.con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for added, table, column in _ADDED_COLUMNS:
            if version < added and table in tables:
                self.con.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
        if version < 4:
            # A mail stored before version 4 is its own thread until a sync reads it again (record).
            self.con.execute("UPDATE message SET thread_id = message_id")

    def _current(self) -> bool:
        """The schema is this version's and the messages were matched with self.rules."""
        if self.con.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            return False
        stored = self.con.execute("SELECT value FROM meta WHERE key = 'rules'").fetchone()
        return stored is not None and stored[0] == self.rules.fingerprint

    def _rematch(self) -> None:
        """Match every stored message with self.rules and refold every ticket. Inside a transaction."""
        for r in self.con.execute("SELECT message_id, role, sender, subject, head FROM message").fetchall():
            self._match_again(r)
        self.con.execute("DELETE FROM ticket")
        keys = self.con.execute("SELECT DISTINCT tracker, ticket_id FROM message WHERE ticket_id IS NOT NULL")
        _refold(self.con, {(r[0], r[1]) for r in keys})
        self.con.execute("INSERT INTO meta (key, value) VALUES ('rules', ?)"
                         " ON CONFLICT (key) DO UPDATE SET value = excluded.value", (self.rules.fingerprint,))

    def _match_again(self, r: sqlite3.Row) -> "_Matched":
        """Match stored message `r` (message_id, role, sender, subject, head) again, update its row, return that."""
        matched = _matched(self.rules, r["role"], r["sender"], r["subject"], r["head"])
        self.con.execute(
            "UPDATE message SET kind = ?, ticket_id = ?, title = ?, state = ?, category = ?, rule = ?,"
            " tracker = ?, url = ?, section = ?, assignee = ?, actions = ? WHERE message_id = ?",
            (*matched, r["message_id"]),
        )
        return matched

    def record(self, mails: Iterable[Mail], cursor: Cursor | None = None) -> int:
        """Store the mails not stored yet, refold the tickets they are about, and move `cursor`, atomically.

        A mail whose Message-ID is stored already is not stored again,
        whatever folder it is in: its flags (answered, flagged) are taken
        from it as update_flags takes them, which also says when the
        stored mail moves to its folder; and it fills what the
        stored mail lacks because it was stored by an older version: its
        thread headers, its calendar, and a head when the stored mail, from a tickets
        folder, has none, the mail then matched again with it. So reading
        old mail again (sync --rescan) completes it. Returns how many were
        new.
        Raises ValueError for a mail whose sent_at has no timezone.
        """
        new = 0
        touched: set[tuple[str, str]] = set()
        with self._transaction():
            for m in mails:
                matched = _matched(self.rules, m.role, m.sender, m.subject, m.head)
                c = self.con.execute(
                    "INSERT INTO message (message_id, account, folder, role, sent_at, sender, subject, body_text,"
                    " body_note, head, in_reply_to, refs, thread_id, answered, flagged, kind, ticket_id, title, state,"
                    " category, rule, tracker, url, section, assignee, actions, calendar)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (message_id) DO NOTHING",
                    (m.message_id, m.account, m.folder, m.role, _utc(m.sent_at), m.sender, m.subject,
                     m.body_text, m.body_note, m.head, m.in_reply_to, " ".join(m.references), m.thread_id,
                     m.answered, m.flagged, *matched, m.calendar),
                )
                if c.rowcount:
                    new += 1
                    touched |= _ticket_keys((matched.tracker, matched.ticket_id))
                else:
                    self._update_flags(m)
                    self.con.execute(
                        "UPDATE message SET in_reply_to = ?, refs = ?, thread_id = ?"
                        " WHERE message_id = ? AND refs IS NULL",
                        (m.in_reply_to, " ".join(m.references), m.thread_id, m.message_id))
                    self.con.execute("UPDATE message SET calendar = ? WHERE message_id = ? AND calendar IS NULL",
                                     (m.calendar, m.message_id))
                    if m.head is not None:
                        touched |= self._add_head(m.message_id, m.head)
            _refold(self.con, touched)
            if cursor is not None:
                self.con.execute(
                    "INSERT INTO cursor (account, folder, uidvalidity, last_uid) VALUES (?, ?, ?, ?)"
                    " ON CONFLICT (account, folder) DO UPDATE"
                    " SET uidvalidity = excluded.uidvalidity, last_uid = excluded.last_uid",
                    (cursor.account, cursor.folder, cursor.uidvalidity, cursor.last_uid),
                )
        return new

    def update_flags(self, mails: Iterable[Mail]) -> None:
        """Give each stored mail of `mails` the flags (answered, flagged) it has there, atomically.

        Only a mail read in the folder it was stored from counts: a copy
        elsewhere has flags of its own. A stored mail gone from its folder
        (mark_gone) and read in another `mail` folder was moved there: it
        is the mail of that folder from now on, and no longer gone. Stores
        no mail that is not stored.
        """
        with self._transaction():
            for m in mails:
                self._update_flags(m)

    def _update_flags(self, m: Mail) -> None:
        if m.role == "mail":
            self.con.execute("UPDATE message SET account = ?, folder = ?, gone = 0"
                             " WHERE message_id = ? AND gone = 1 AND role = 'mail'",
                             (m.account, m.folder, m.message_id))
        self.con.execute("UPDATE message SET answered = ?, flagged = ?"
                         " WHERE message_id = ? AND account = ? AND folder = ?",
                         (m.answered, m.flagged, m.message_id, m.account, m.folder))

    def mark_gone(self, account: str, folder: str, since: datetime, present: Iterable[str]) -> int:
        """Mark the mail stored from `account`'s `folder`, sent at or after `since`, gone unless in `present`.

        `present` holds the Message-IDs of every mail in the folder sent
        since then (imap.FolderResult.complete_since); a mail in it that was
        marked gone is no longer, as it was moved back. Only mail of a
        `mail` folder is marked: a ticket's history keeps all its mail.
        Mail sent before `since` is left as it is. Returns how many mails
        are marked gone now that were not. Raises ValueError for a `since`
        without a timezone.
        """
        with self._transaction():
            self.con.execute("CREATE TEMP TABLE IF NOT EXISTS present (message_id TEXT PRIMARY KEY)")
            self.con.execute("DELETE FROM temp.present")
            self.con.executemany("INSERT OR IGNORE INTO temp.present (message_id) VALUES (?)",
                                 [(mid,) for mid in present])
            scope = "account = ? AND folder = ? AND role = 'mail' AND sent_at >= ?"
            args = (account, folder, _utc(since))
            self.con.execute(f"UPDATE message SET gone = 0 WHERE {scope} AND gone = 1"
                             " AND message_id IN (SELECT message_id FROM temp.present)", args)
            return self.con.execute(f"UPDATE message SET gone = 1 WHERE {scope} AND gone = 0"
                                    " AND message_id NOT IN (SELECT message_id FROM temp.present)", args).rowcount

    def _add_head(self, message_id: str, head: str) -> set[tuple[str, str]]:
        """Give stored message `message_id`, stored from a tickets folder, `head` if it has none; match it again.

        Returns the (tracker, ticket id) of the tickets it was about before
        and after, for refolding; none when it had a head already or was
        stored from a mail folder, whose mail keeps none (Mail.head).
        """
        # Not UPDATE … RETURNING: that needs SQLite 3.35, newer than some
        # distributions' Pythons link.
        r = self.con.execute(
            "SELECT message_id, role, sender, subject, ? AS head, tracker, ticket_id FROM message"
            " WHERE message_id = ? AND head IS NULL AND role = 'tickets'",
            (head, message_id)).fetchone()
        if r is None:
            return set()
        self.con.execute("UPDATE message SET head = ? WHERE message_id = ?", (head, message_id))
        matched = self._match_again(r)
        return _ticket_keys((r["tracker"], r["ticket_id"]), (matched.tracker, matched.ticket_id))

    def cursor(self, account: str, folder: str) -> Cursor | None:
        """Where the last sync of `account`'s `folder` stopped; None when it has never been read."""
        r = self.con.execute("SELECT * FROM cursor WHERE account = ? AND folder = ?", (account, folder)).fetchone()
        return None if r is None else Cursor(account, folder, r["uidvalidity"], r["last_uid"])

    def tickets(self) -> list[Ticket]:
        """Every ticket, oldest first."""
        return [
            Ticket(r["tracker"], r["id"], r["url"], r["title"], r["category"], r["state"], _dt(r["state_at"]),
                   _dt(r["first_seen"]), _dt(r["last_seen"]), r["reminders"], r["section"], r["assignee"],
                   tuple(Action(label, url) for label, url in json.loads(r["actions"] or "[]")))
            for r in self.con.execute("SELECT * FROM ticket ORDER BY first_seen, id, tracker")
        ]

    def state_history(self) -> dict[str, list[tuple[str, datetime]]]:
        """The states each ticket's mail named, by Ticket.key, as (state, when the mail was sent), oldest first.

        Every mail that names a state is listed, one that repeats the state
        before it included; a reminder names none. A ticket none of whose
        mail named a state has no entry.
        """
        out: dict[str, list[tuple[str, datetime]]] = {}
        rows = self.con.execute(
            "SELECT tracker, ticket_id, state, sent_at FROM message"
            " WHERE ticket_id IS NOT NULL AND state IS NOT NULL AND kind != ?"
            " ORDER BY sent_at, message_id", (Kind.REMINDER.value,))
        for r in rows:
            out.setdefault(_ticket_key(r["tracker"], r["ticket_id"]), []).append((r["state"], _dt(r["sent_at"])))
        return out

    def snoozes(self) -> dict[str, Snooze]:
        """Every snooze stored, in force or not (Snooze.holds decides), by its ticket's Ticket.key."""
        return {_ticket_key(r["tracker"], r["id"]): Snooze(_dt(r["until"]), _dt(r["state_at"]))
                for r in self.con.execute("SELECT * FROM snooze")}

    def snooze(self, t: Ticket, until: datetime | None) -> None:
        """Snooze `t` until `until` (None: for good) in its current state, replacing any snooze it had."""
        with self._transaction():
            self.con.execute("INSERT OR REPLACE INTO snooze (tracker, id, until, state_at) VALUES (?, ?, ?, ?)",
                             (t.tracker, t.id, _opt_utc(until), _opt_utc(t.state_at)))

    def unsnooze(self, t: Ticket) -> bool:
        """End `t`'s snooze; False if it had none stored (one that has ended by itself still counts as stored)."""
        with self._transaction():
            return self.con.execute("DELETE FROM snooze WHERE tracker = ? AND id = ?", (t.tracker, t.id)).rowcount > 0

    def mail(self, since: datetime) -> list[Mail]:
        """Mail of `mail` folders that no rule matched, sent at or after `since`, newest first; none that is gone."""
        return self._of_kind(Kind.MAIL, since)

    def unparsed_mail(self, since: datetime | None = None) -> list[Mail]:
        """Mail of tickets folders that no rule matched, sent at or after `since` (all when None), newest first."""
        return self._of_kind(Kind.UNPARSED, since)

    def thread_of(self, message_id: str) -> tuple[Mail, list[Mail]] | None:
        """The stored mail `message_id` (angle brackets included), gone or not, and the mail of its thread in its
        folder (Mail.thread_id) that is not gone, as the digest sees the thread: oldest first, as digest.threads
        orders them, holding the mail itself unless it is gone (mark_gone). None when no mail `message_id` is
        stored."""
        row = self.con.execute("SELECT * FROM message WHERE message_id = ?", (message_id,)).fetchone()
        if row is None:
            return None
        rows = self.con.execute(
            "SELECT * FROM message WHERE account = ? AND folder = ? AND thread_id = ? AND NOT gone"
            " ORDER BY sent_at, message_id", (row["account"], row["folder"], row["thread_id"]))
        return _mail(row), [_mail(r) for r in rows]

    def _of_kind(self, kind: Kind, since: datetime | None) -> list[Mail]:
        rows = self.con.execute(
            "SELECT * FROM message WHERE kind = ? AND sent_at >= ? AND NOT gone ORDER BY sent_at DESC, message_id",
            (kind.value, "" if since is None else _utc(since)),
        )
        return [_mail(r) for r in rows]

    def invites(self) -> list[tuple[datetime, str]]:
        """(sent_at, calendar) of every stored mail with a Mail.calendar, oldest first, gone mail included.

        Gone mail counts: a mail client may delete an invite once it is answered.
        """
        rows = self.con.execute("SELECT sent_at, calendar FROM message WHERE calendar IS NOT NULL"
                                " ORDER BY sent_at, message_id")
        return [(_dt(r[0]), r[1]) for r in rows]

    def unparsed(self, limit: int) -> tuple[int, list[str]]:
        """(how many mails of tickets folders no rule matched, the subjects of the newest `limit` of them)."""
        n = self.con.execute("SELECT count(*) FROM message WHERE kind = ?", (Kind.UNPARSED.value,)).fetchone()[0]
        rows = self.con.execute("SELECT subject FROM message WHERE kind = ? ORDER BY sent_at DESC LIMIT ?",
                                (Kind.UNPARSED.value, limit))
        return n, [r[0] for r in rows]

    def expire_text(self, before: datetime) -> int:
        """Drop the text of mail and of read Teams messages sent before `before`; returns how many lost it.

        A mail's body_note says it expired. A Teams message still unread keeps
        its text, however old, until Teams says it is read.
        """
        cut = _utc(before)
        with self._transaction():
            n = self.con.execute(
                "UPDATE message SET body_text = NULL, body_note = 'expired'"
                " WHERE body_text IS NOT NULL AND sent_at < ?",
                (cut,)).rowcount
            return n + self.con.execute(
                f"UPDATE teams_message SET text = NULL WHERE text IS NOT NULL AND sent_at < ? AND NOT {_STILL_UNREAD}",
                (cut,)).rowcount

    def mark_ok(self, source: Source, at: datetime) -> None:
        """Note that reading `source` succeeded at `at`."""
        self._mark(source, "last_ok_at = ?", (_utc(at),))

    def mark_failed(self, source: Source, at: datetime, error: str, error_wants_login: bool = False) -> None:
        """Note that reading `source` failed at `at`, for the reason `error`, one line.

        `error_wants_login` says the reason is the want of a login (LastRuns.error_wants_login).
        """
        self._mark(source, "last_error_at = ?, last_error = ?, error_wants_login = ?",
                   (_utc(at), error, int(error_wants_login)))

    def _mark(self, source: Source, assignments: str, values: tuple) -> None:
        with self._transaction():
            self.con.execute("INSERT INTO run (source) VALUES (?) ON CONFLICT (source) DO NOTHING", (source.value,))
            self.con.execute(f"UPDATE run SET {assignments} WHERE source = ?", (*values, source.value))

    def last_runs(self, source: Source) -> LastRuns:
        """How the latest reads of `source` went; all None when it was never read."""
        r = self.con.execute("SELECT * FROM run WHERE source = ?", (source.value,)).fetchone()
        if r is None:
            return LastRuns(None, None, None)
        return LastRuns(_dt(r["last_ok_at"]), _dt(r["last_error_at"]), r["last_error"], bool(r["error_wants_login"]))

    def record_teams(self, convs: Iterable[Conversation], msgs: Iterable[Message]) -> int:
        """Replace the stored chat list with `convs`, and store the messages of `msgs` not stored yet, atomically.

        A conversation missing from `convs` is no longer read (left, muted,
        deleted): it goes, with its messages. Returns how many messages were new.
        """
        convs = list(convs)
        new = 0
        with self._transaction():
            self.con.execute("CREATE TEMP TABLE IF NOT EXISTS listed (id TEXT PRIMARY KEY)")
            self.con.execute("DELETE FROM temp.listed")
            self.con.executemany("INSERT OR IGNORE INTO temp.listed (id) VALUES (?)", [(c.id,) for c in convs])
            self.con.execute("DELETE FROM teams_message WHERE conversation_id NOT IN (SELECT id FROM temp.listed)")
            self.con.execute("DELETE FROM teams_conversation WHERE id NOT IN (SELECT id FROM temp.listed)")
            self.con.executemany(
                "INSERT OR REPLACE INTO teams_conversation (id, kind, title, last_message_at, tenant, unread, read_at,"
                " last_id, last_sent_at, last_sender_name, last_mine) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(c.id, c.kind, c.title, _opt_utc(c.last_message_at), c.tenant, int(c.unread), _opt_utc(c.read_at),
                  *((c.last.id, _utc(c.last.sent_at), c.last.sender_name, int(c.last.mine)) if c.last
                    else (None,) * 4))
                 for c in convs],
            )
            for m in msgs:
                new += self.con.execute(
                    "INSERT INTO teams_message (conversation_id, id, sent_at, sender_id, sender_name, text, mine,"
                    " mentions_me, quotes_me) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (m.conversation_id, m.id, _utc(m.sent_at), m.sender_id, m.sender_name, m.text, int(m.mine),
                     int(m.mentions_me), int(m.quotes_me)),
                ).rowcount
        return new

    def teams(self) -> tuple[list[Conversation], list[Message]]:
        """The stored chat list, and every stored message, oldest first. An expired message's text is ""."""
        convs = [Conversation(r["id"], r["kind"], r["title"], _dt(r["last_message_at"]), r["tenant"],
                              bool(r["unread"]), _dt(r["read_at"]),
                              None if r["last_id"] is None else
                              LastMessage(r["last_id"], _dt(r["last_sent_at"]), r["last_sender_name"],
                                          bool(r["last_mine"])))
                 for r in self.con.execute("SELECT * FROM teams_conversation ORDER BY id")]
        msgs = [Message(r["conversation_id"], r["id"], _dt(r["sent_at"]), r["sender_id"], r["sender_name"],
                        r["text"] or "", bool(r["mine"]), bool(r["mentions_me"]), bool(r["quotes_me"]))
                for r in self.con.execute("SELECT * FROM teams_message ORDER BY sent_at, id")]
        return convs, msgs

    def record_activities(self, acts: Iterable[Activity]) -> None:
        """Replace the stored channel activities with `acts`, atomically: what is not among them is read, and goes."""
        with self._transaction():
            self.con.execute("DELETE FROM teams_activity")
            self.con.executemany(
                "INSERT OR REPLACE INTO teams_activity (id, kind, channel_id, message_id, root_id, at, sender_name,"
                " text, channel, team, group_id, tenant, whole) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(a.id, a.kind, a.channel_id, a.message_id, a.root_id, _utc(a.at), a.sender_name, a.text, a.channel,
                  a.team, a.group_id, a.tenant, a.whole) for a in acts])

    def teams_activities(self) -> list[Activity]:
        """The stored channel activities, oldest first."""
        return [Activity(r["id"], r["kind"], r["channel_id"], r["message_id"], r["root_id"], _dt(r["at"]),
                         r["sender_name"], r["text"], r["channel"], r["team"], r["group_id"], r["tenant"],
                         bool(r["whole"]))
                for r in self.con.execute("SELECT * FROM teams_activity ORDER BY at, id")]

    def teams_latest(self) -> dict[str, datetime]:
        """The newest stored message's time, per conversation that has one."""
        return {r[0]: _dt(r[1]) for r in
                self.con.execute("SELECT conversation_id, max(sent_at) FROM teams_message GROUP BY conversation_id")}

    def announced(self, keys: Iterable[str]) -> dict[str, datetime]:
        """When each of `keys` that has been announced was."""
        keys = list(keys)
        rows = self.con.execute(
            f"SELECT key, at FROM announced WHERE key IN ({', '.join('?' * len(keys))})", keys
        ) if keys else []
        return {r["key"]: _dt(r["at"]) for r in rows}

    def mark_announced(self, keys: Iterable[str], at: datetime) -> None:
        """Note `keys` as announced at `at`; one announced before gets the new time."""
        with self._transaction():
            self.con.executemany(
                "INSERT INTO announced (key, at) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET at = excluded.at",
                [(k, _utc(at)) for k in keys],
            )

    def tags(self) -> dict[str, Tag]:
        """The tag of every reviewed entry, by its key."""
        return {r["key"]: Tag(r["key"], r["act"], r["kind"], r["summary"], r["draft"])
                for r in self.con.execute("SELECT * FROM tag")}

    def record_tags(self, tags: Iterable[Tag], at: datetime,
                    made_from: Mapping[str, Iterable[str]] | None = None) -> None:
        """Store `tags`, replacing any earlier tag of the same entry, atomically.

        `made_from` maps the key of a mail thread's tag to the Message-IDs of
        the mail its entry held; reviewed_mail then gives that key for each.
        """
        with self._transaction():
            self.con.executemany(
                "INSERT OR REPLACE INTO tag (key, act, kind, summary, draft, at) VALUES (?, ?, ?, ?, ?, ?)",
                [(t.key, t.act, t.kind, t.summary, t.draft, _utc(at)) for t in tags],
            )
            self.con.executemany("INSERT OR REPLACE INTO reviewed_mail (message_id, key) VALUES (?, ?)",
                                 [(mid, key) for key, mids in (made_from or {}).items() for mid in mids])

    def reviewed_mail(self) -> dict[str, str]:
        """For each mail a review read, by Message-ID, the key of the tag made from it last (record_tags)."""
        return dict(self.con.execute("SELECT message_id, key FROM reviewed_mail").fetchall())

    def prune(self, before: datetime, dry_run: bool = False) -> Pruned:
        """Delete what has been quiet since before `before`; with dry_run, only count it.

        A ticket with no mail since then goes whole, with all its mail, so
        that a refold never sees half a history. Other mail goes by its own
        Date:, and so do Teams messages, except unread ones; a tag goes with
        what it tags. An announcement goes when it is older than `before`,
        or with its ticket when it is a Ticket.key; a snooze when its ticket
        goes or has gone (a rule change can fold its mail under another
        key), or its until is before `before`. Cursors stay, so pruned mail is not read again.
        """
        cut = _utc(before)
        self.con.execute("BEGIN IMMEDIATE")
        try:
            quiet = _TICKET_KEYS.format(where="last_seen < :cut")
            self.con.execute(f"DELETE FROM announced WHERE key IN ({quiet}) OR at < :cut", {"cut": cut})
            self.con.execute("DELETE FROM snooze WHERE (tracker, id) IN (SELECT tracker, id FROM ticket"
                             " WHERE last_seen < :cut) OR (tracker, id) NOT IN (SELECT tracker, id FROM ticket)"
                             " OR until < :cut", {"cut": cut})
            messages = self.con.execute(
                "DELETE FROM message WHERE (tracker, ticket_id) IN"
                " (SELECT tracker, id FROM ticket WHERE last_seen < :cut) OR (ticket_id IS NULL AND sent_at < :cut)",
                {"cut": cut}).rowcount
            tickets = self.con.execute("DELETE FROM ticket WHERE last_seen < ?", (cut,)).rowcount
            messages += self.con.execute(f"DELETE FROM teams_message WHERE sent_at < ? AND NOT {_STILL_UNREAD}",
                                         (cut,)).rowcount
            self.con.execute("DELETE FROM reviewed_mail WHERE message_id NOT IN (SELECT message_id FROM message)")
            self.con.execute(f"DELETE FROM tag WHERE key NOT IN (SELECT key FROM reviewed_mail)"
                             f" AND key NOT IN ({_REVIEW_KEYS})")
        except BaseException:
            self.con.execute("ROLLBACK")
            raise
        self.con.execute("ROLLBACK" if dry_run else "COMMIT")
        return Pruned(tickets, messages)

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        # IMMEDIATE takes the write lock up front, so a manual run that
        # overlaps the timer's waits instead of failing halfway. Nested use
        # joins the transaction already open.
        if self.con.in_transaction:
            yield
            return
        self.con.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.con.execute("ROLLBACK")
            raise
        self.con.execute("COMMIT")


class _Matched(NamedTuple):
    """A message's columns that hold what the rules made of it, in the order the INSERT and UPDATE list them."""

    kind: str
    ticket_id: str | None
    title: str | None
    state: str | None
    category: str | None
    rule: str | None
    tracker: str | None
    url: str | None
    section: str | None
    assignee: str | None
    # Match.actions as the actions column holds them.
    actions: str | None


def _matched(rules: Rules, role: str, sender: str, subject: str, head: str | None) -> _Matched:
    """What `rules` make of a message, as its columns."""
    m: Match | None = rules.match(subject, sender, head or "")
    if m is None:
        kind = Kind.MAIL if role == "mail" else Kind.UNPARSED
        return _Matched(kind.value, None, None, None, None, None, None, None, None, None, None)
    return _Matched(m.kind.value, m.ticket, m.title, m.state, m.category, m.rule, m.tracker, m.url, m.section,
                    m.assignee, json.dumps([list(a) for a in m.actions]) if m.actions else None)


def _ticket_keys(*keys: tuple[str | None, str | None]) -> set[tuple[str, str]]:
    """The (tracker, ticket id) pairs of `keys` that name a ticket; a message no rule matched has None for both."""
    return {(tracker, tid) for tracker, tid in keys if tracker is not None and tid is not None}


def _refold(con: sqlite3.Connection, keys: set[tuple[str, str]]) -> None:
    """Recompute the ticket row of each (tracker, id) of `keys` from its stored messages."""
    for tracker, tid in sorted(keys):
        history = con.execute(
            "SELECT * FROM message WHERE tracker = ? AND ticket_id = ? ORDER BY sent_at, message_id", (tracker, tid)
        ).fetchall()
        if not history:
            con.execute("DELETE FROM ticket WHERE tracker = ? AND id = ?", (tracker, tid))
            continue
        con.execute(
            "INSERT OR REPLACE INTO ticket (tracker, id, url, title, category, state, state_at, first_seen,"
            " last_seen, reminders, section, assignee, actions) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (tracker, *_fold(tid, history)),
        )


def _fold(tid: str, history: list[sqlite3.Row]) -> tuple:
    """A ticket's row from its messages, oldest first.

    The latest mail that names a title, category, state, section, assignee or
    actions wins for each, so a mail read late changes nothing if a newer one
    says otherwise, and a reminder from a rule naming no section or actions
    leaves the ticket's. state_at is when the ticket entered its state:
    a state spelled only in another case is the same one, as the digest
    groups them, and changes the spelling alone. url is the newest mail's,
    as its rule gives it.
    """
    title = category = state = state_at = section = assignee = actions = None
    reminders = 0
    for r in history:
        title = r["title"] or title
        category = r["category"] or category
        section = r["section"] or section
        assignee = r["assignee"] or assignee
        actions = r["actions"] or actions
        if r["kind"] == Kind.REMINDER.value:
            reminders += 1
        elif r["state"] is not None and (state is None or r["state"].casefold() != state.casefold()):
            state, state_at, reminders = r["state"], r["sent_at"], 0
        elif r["state"] is not None:
            state = r["state"]
    first, last = history[0], history[-1]
    return (tid, last["url"], title, category, state, state_at, first["sent_at"], last["sent_at"], reminders,
            section, assignee, actions)


def _mail(r: sqlite3.Row) -> Mail:
    return Mail(r["message_id"], r["account"], r["folder"], r["role"], _dt(r["sent_at"]), r["sender"],
                   r["subject"], r["body_text"], r["body_note"], r["head"], r["in_reply_to"],
                   tuple((r["refs"] or "").split()), bool(r["answered"]), bool(r["flagged"]), r["calendar"])


def _statements(script: str) -> Iterator[str]:
    """The SQL statements in `script`, one at a time, for running inside a transaction as executescript cannot."""
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            yield statement
            statement = ""


def _utc(at: datetime) -> str:
    # Every timestamp is stored as fixed-width UTC text, so ORDER BY and
    # comparisons on the column are chronological. Microseconds, because
    # Teams' read position and its messages differ within a second. Rows
    # written before had whole seconds; "+" sorts before ".", so they still
    # order before any later time in their second.
    if at.tzinfo is None:
        raise ValueError(f"timestamp {at} has no timezone")
    return at.astimezone(UTC).isoformat(timespec="microseconds")


def _opt_utc(at: datetime | None) -> str | None:
    return None if at is None else _utc(at)


@overload
def _dt(s: str) -> datetime: ...
@overload
def _dt(s: None) -> None: ...
@overload
def _dt(s: str | None) -> datetime | None: ...
def _dt(s: str | None) -> datetime | None:
    return None if s is None else datetime.fromisoformat(s)
