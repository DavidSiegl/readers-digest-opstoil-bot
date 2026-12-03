"""Read new mail from an IMAP account, read-only.

The mailbox is the reader's own, and this tool only looks: it sends
CAPABILITY, STARTTLS, LOGIN, LIST, EXAMINE (never SELECT), UID SEARCH, UID
FETCH of FLAGS, RFC822.SIZE and BODY.PEEK (never BODY, which sets \\Seen),
and LOGOUT.
Nothing it does changes a flag, moves a mail or shows in another client.
"""

import base64
import email
import email.policy
import hashlib
import imaplib
import re
import ssl
import subprocess
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from email.errors import MessageError
from email.message import EmailMessage, Message, MIMEPart
from email.utils import parsedate_to_datetime

from readers_digest.config import Account, Folder, Role, Security, SyncSettings
from readers_digest.store import Cursor, Mail
from readers_digest.text import html_to_text

HEADER_ITEMS = "(FLAGS RFC822.SIZE BODY.PEEK[HEADER.FIELDS (SUBJECT FROM DATE MESSAGE-ID IN-REPLY-TO REFERENCES)])"
BODY_ITEMS = "(BODY.PEEK[])"
FETCH_CHUNK = 200
BODY_CHUNK = 20
# Characters of a tickets folder's mail's text kept as its head (store.Mail.head):
# enough for the lines a ticket system puts first, such as a changed status.
BODY_HEAD_CHARS = 2000
# Characters of a text/calendar part kept as a mail's invite at most; a larger
# one is not kept. Exchange's invites, with an HTML copy of the description,
# stay well below this; a calendar this large is a whole calendar's export,
# not an invite, and would be read again on every digest.
MAX_CALENDAR_CHARS = 256 * 1024

# IMAP dates use English month names whatever the locale, so %b won't do.
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_UID = re.compile(rb"\bUID (\d+)")
_SIZE = re.compile(rb"\bRFC822\.SIZE (\d+)")
_FLAGS = re.compile(rb"\bFLAGS \(([^)]*)\)")
# A msg-id of RFC 5322, 3.6.4, as In-Reply-To and References list them.
_MSG_ID = re.compile(r"<[^<>\s]+>")
# An RFC 2047 Q-encoded word, its text matched as raw bytes so that 8-bit ones are part of it.
_Q_WORD = re.compile(rb"=\?[^?\s]+\?[qQ]\?[^?\s]*\?=")
# A LIST reply (RFC 3501, 7.2.2) up to its mailbox name: the name attributes
# and the hierarchy delimiter, a quoted character or NIL.
_LIST_REPLY = re.compile(rb'\(([^)]*)\) (?:"(?:[^"\\]|\\.)*"|NIL) ', re.IGNORECASE)
# Name attributes of a LIST entry that cannot be examined (RFC 3501, 7.2.2; RFC 5258, 3).
_NOT_SELECTABLE = {b"\\noselect", b"\\nonexistent"}
# What reading a message's parts has raised: besides the expected errors, the
# default policy's header parser has raised IndexError and AttributeError on
# malformed headers. One odd mail must not stop the sync, so it is kept with a
# note instead.
_UNREADABLE = (LookupError, UnicodeError, ValueError, IndexError, AttributeError, MessageError)


class SourceError(Exception):
    """A failure to read mail, attributed to `component`: "password" (the password command) or "IMAP"."""

    def __init__(self, component: str, message: str, login_rejected: bool = False):
        super().__init__(f"{component}: {message}")
        self.component = component
        # The server refused the password. Retrying with the same one only
        # counts towards a lockout: nothing retries it within a run, but
        # the next run does (TODO.md, Open issues).
        self.login_rejected = login_rejected


@dataclass(frozen=True)
class FolderResult:
    """What one sync read from one folder."""

    account: str
    folder: str
    # New and overlapping mail, oldest UID first; the store drops what it has already.
    mails: list[Mail]
    # Where the folder's next sync starts; None when the folder had nothing to move it to.
    cursor: Cursor | None
    # The folder was read from backfill_days back: its first sync, or its UIDVALIDITY changed.
    backfilled: bool
    # One line per mail that could not be read and was left out.
    skipped: list[str] = field(default_factory=list)
    # Why the folder could not be read, or None when it was: then mails is
    # empty and cursor None, so its cursor stays where it was.
    failure: str | None = None
    # Older mail of a `mail` folder, read for its flags alone (fetch's
    # flags_since): headers and flags, no text. Not to be stored as new
    # mail (Store.update_flags), oldest UID first.
    flags_only: list[Mail] = field(default_factory=list)
    # For a `mail` folder, every mail still in it, not marked \\Deleted, and
    # sent (its Date) at or after this time is in mails or flags_only, or
    # skipped; so one stored from the folder since then that is in neither
    # has left it, unless its headers no longer parse. None for a
    # `tickets` folder, whose mail is never marked gone, and on failure.
    complete_since: datetime | None = None


def read_password(command: tuple[str, ...], run: Callable = subprocess.run) -> str:
    """The first line of what `command` prints, never empty; raises SourceError("password", …).

    `command` runs without a shell. The password then travels only into
    LOGIN: never into argv, the environment, a log or the state db.
    """
    try:
        p = run(list(command), capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SourceError("password", f"cannot run {command[0]}: {e}") from e
    if p.returncode != 0:
        detail = (p.stderr or "").strip().splitlines()
        raise SourceError("password", f"{command[0]} exited {p.returncode}: {detail[0] if detail else ''}".rstrip(": "))
    lines = p.stdout.splitlines()
    if not lines or not lines[0]:
        raise SourceError("password", f"{command[0]} printed nothing on its first line")
    return lines[0]


def fetch(
    account: Account,
    password: str,
    cursors: Mapping[str, Cursor | None],
    today: date,
    flags_since: date,
    settings: SyncSettings,
    *,
    connect: Callable[[Account, float], imaplib.IMAP4] | None = None,
) -> list[FolderResult]:
    """Read the mail of every folder of `account` that is new since its cursor, in one session.

    `cursors` maps a folder name to where its last sync stopped; a folder
    without a usable one reads the last backfill_days. Every sync also
    re-reads the last overlap_days. Of a `mail` folder's mail since
    `flags_since` (the oldest date the digest lists) that is older than
    that, only headers and flags are read, into flags_only, so that the
    flags (Mail.answered, Mail.flagged) of what the digest lists are
    current without fetching its text again; and since every mail of the
    folder in that reach is read, its result's complete_since tells which
    stored mail has left the folder. The text of a `mail` folder's mail is
    fetched only within retention_days and under max_body_bytes; otherwise
    its body_note says why not. Of a `tickets` folder's mail, the start of
    the text is kept as its head, however old, if under max_body_bytes. A
    folder the server refuses or answers oddly gets a result with its
    failure, and the others are still read.
    Raises SourceError as session() does, and "IMAP" when the connection
    breaks while reading. `connect` stands in for opening the connection
    in tests.
    """
    out = []
    with session(account, password, settings.timeout_s, connect=connect) as m:
        for f in account.folders:
            try:
                out.append(_fetch_folder(m, account, f, cursors.get(f.name), today, flags_since, settings))
            except (OSError, imaplib.IMAP4.abort) as e:
                raise SourceError("IMAP", f"reading {account.name}: {e}") from e
            except (SourceError, imaplib.IMAP4.error) as e:
                out.append(FolderResult(account.name, f.name, [], None, False, failure=str(e)))
    return out


@contextmanager
def session(
    account: Account,
    password: str,
    timeout: float,
    *,
    connect: Callable[[Account, float], imaplib.IMAP4] | None = None,
) -> Iterator[imaplib.IMAP4]:
    """A connection to `account`'s server, logged in, and logged out when the block ends, however it ends.

    TLS is as account.security says, with the system's CA certificates and
    host name checks. Entering raises SourceError: "IMAP" when there is no
    connection or no TLS, or for a rejected LOGIN (then with login_rejected
    set; session never retries it); "password" for a password LOGIN cannot send.
    An error the block raises passes through; a failed LOGOUT is ignored.
    """
    try:
        m = (connect or _connect)(account, timeout)
    except (OSError, imaplib.IMAP4.error) as e:
        raise SourceError("IMAP", f"cannot connect to {account.host}:{account.port}: {e}") from e
    try:
        _login(m, account, password)
        yield m
    finally:
        # The work is done or has failed already: a lost LOGOUT changes neither.
        with suppress(OSError, imaplib.IMAP4.error):
            m.logout()


@dataclass(frozen=True)
class FolderSurvey:
    """What survey() found of an account's folders."""

    # Every folder LIST shows that can be examined, named as a mail client
    # shows it, in the server's order.
    listed: list[str]
    # Each of the account's configured folders the server would not EXAMINE,
    # with the failure; a folder not in it opens, as sync opens it.
    refused: dict[str, str]


def survey(
    account: Account,
    password: str,
    timeout: float,
    *,
    connect: Callable[[Account, float], imaplib.IMAP4] | None = None,
) -> FolderSurvey:
    """Whether each of `account`'s folders opens, and which folders the server has, in one session.

    Each configured folder is EXAMINEd as sync does, so whatever sync can
    open passes, whether or not LIST shows it (shared folders, names whose
    case the server ignores). Raises SourceError as session() does, and
    "IMAP" when the server refuses LIST or the connection breaks. `connect`
    stands in for opening the connection in tests.
    """
    refused = {}
    with session(account, password, timeout, connect=connect) as m:
        try:
            for f in account.folders:
                try:
                    _examine(m, f)
                except imaplib.IMAP4.abort:
                    raise
                except (SourceError, imaplib.IMAP4.error) as e:
                    refused[f.name] = str(e)
            typ, replies = m.list()
        except (OSError, imaplib.IMAP4.error) as e:
            raise SourceError("IMAP", f"reading {account.name}'s folders: {e}") from e
        require_ok(typ, replies, f"LIST at {account.host}")
    listed = [name for line in replies if line is not None and (name := _listed(line)) is not None]
    return FolderSurvey(listed, refused)


def _listed(line: bytes | tuple[bytes, bytes]) -> str | None:
    """The mailbox name of one entry of imaplib's LIST data; None if it cannot be examined or does not parse.

    imaplib gives an entry whose name came as a literal as a pair: the line
    up to the literal, and the literal.
    """
    head, literal = line if isinstance(line, tuple) else (line, None)
    m = _LIST_REPLY.match(head)
    if m is None or _NOT_SELECTABLE & set(m[1].lower().split()):
        return None
    raw = head[m.end():]
    if literal is not None:
        name = literal
    elif raw.startswith(b'"') and raw.endswith(b'"') and len(raw) > 1:
        name = re.sub(rb"\\(.)", rb"\1", raw[1:-1])
    else:
        name = raw
    return unquote_utf7(name.decode("ascii", errors="replace"))


def _connect(a: Account, timeout: float) -> imaplib.IMAP4:
    """A connection to `a`'s server with TLS as `a` asks, not logged in; raises OSError or IMAP4.error."""
    if a.security is Security.SSL:
        return imaplib.IMAP4_SSL(a.host, a.port, ssl_context=ssl.create_default_context(), timeout=timeout)
    m = imaplib.IMAP4(a.host, a.port, timeout=timeout)
    if a.security is Security.STARTTLS:
        try:
            m.starttls(ssl.create_default_context())
        except BaseException:
            m.shutdown()
            raise
    return m


def _login(m: imaplib.IMAP4, a: Account, password: str) -> None:
    """session's LOGIN; raises SourceError as session says."""
    # imaplib sends LOGIN arguments as ASCII. Checked here because its
    # UnicodeEncodeError would quote the offending character of the password.
    if not a.user.isascii():
        raise SourceError("IMAP", f"{a.name}: the user {a.user!r} is not ASCII, which IMAP LOGIN cannot send")
    if not password.isascii():
        raise SourceError("password", f"{a.name}: the password is not ASCII, which IMAP LOGIN cannot send")
    try:
        m.login(a.user, password)
    except (OSError, imaplib.IMAP4.error) as e:
        raise SourceError("IMAP", f"LOGIN as {a.user} at {a.host} rejected: {e}",
                          login_rejected=True) from e


def _fetch_folder(m: imaplib.IMAP4, a: Account, f: Folder, cursor: Cursor | None, today: date,
                  flags_since: date, s: SyncSettings) -> FolderResult:
    uidvalidity = _examine(m, f)
    backfilled = cursor is None or cursor.uidvalidity != uidvalidity
    uids, flags_uids, complete_since = _to_read(m, f, None if backfilled else cursor, today, flags_since, s)

    # Headers of every mail, and which bodies to fetch. A ticket mail's head
    # is kept however old the mail, since a rule change re-reads it.
    keep_text_from = None
    if f.role is Role.MAIL:
        keep_text_from = datetime.combine(today - timedelta(days=s.retention_days), time(0), UTC)
    mails: dict[int, Mail] = {}
    flags_only = []
    want = []
    skipped = []
    for uid, raw, meta in _fetch(m, sorted(uids | flags_uids), HEADER_ITEMS, FETCH_CHUNK, f"UID FETCH in {f.name}"):
        mail, why = _headers(raw, meta, a.name, f)
        if mail is None:
            skipped.append(f"{a.name}/{f.name} UID {uid}: {why}")
            continue
        if uid in flags_uids:
            flags_only.append(mail)
            continue
        size = _SIZE.search(meta)
        no_body = _why_no_body(mail, int(size[1]) if size else None, keep_text_from, s)
        if f.role is Role.MAIL:
            mail = replace(mail, body_note=no_body)
        if no_body is None:
            want.append(uid)
        mails[uid] = mail
    mails |= _with_bodies(m, f, {uid: mails[uid] for uid in want}, s)

    last = max(uids, default=None)
    if not backfilled:
        last = max(cursor.last_uid, last or 0)
    new_cursor = None if last is None else Cursor(a.name, f.name, uidvalidity, last)
    return FolderResult(a.name, f.name, [mails[u] for u in sorted(mails)], new_cursor, backfilled, skipped,
                        flags_only=flags_only, complete_since=complete_since)


def _examine(m: imaplib.IMAP4, f: Folder) -> int:
    """Open folder `f` read-only on `m` (EXAMINE) and return its UIDVALIDITY; raises SourceError when it cannot."""
    typ, reply = m.select(quote_mailbox(f.name), readonly=True)  # readonly sends EXAMINE
    require_ok(typ, reply, f"EXAMINE {f.name}")
    _, v = m.response("UIDVALIDITY")
    try:
        return int(v[0])
    except (TypeError, ValueError, IndexError) as e:
        raise SourceError("IMAP", f"EXAMINE {f.name}: no usable UIDVALIDITY in {v!r}") from e


def _to_read(m: imaplib.IMAP4, f: Folder, cursor: Cursor | None, today: date, flags_since: date,
             s: SyncSettings) -> tuple[set[int], set[int], datetime | None]:
    """(The UIDs of the mail this sync reads of folder `f`, which `m` has open; those it reads only the flags of;
    FolderResult.complete_since.)

    As fetch says. `cursor` is None for a folder read from backfill_days
    back, else where its last sync stopped, of the folder's current
    UIDVALIDITY. Raises SourceError as _search does.
    """
    if cursor is None:
        since = today - timedelta(days=s.backfill_days)
        return _search(m, f, *_since(f, since)), set(), _complete_since(f, since)
    # "n:*" always matches the highest UID, even one below n, so filter.
    newer = {u for u in _search(m, f, "UID", f"{cursor.last_uid + 1}:*") if u > cursor.last_uid}
    again = today - timedelta(days=s.overlap_days)
    uids = newer | _search(m, f, *_since(f, again))
    # The digest lists from flags_since's local midnight, as early as 10:00
    # UTC the day before (UTC+14); complete_since is noon UTC of the day
    # searched from, so two days before flags_since keeps it no later.
    flags_from = flags_since - timedelta(days=2)
    if f.role is not Role.MAIL or flags_from >= again:
        return uids, set(), _complete_since(f, again)
    return uids, _search(m, f, *_since(f, flags_from)) - uids, _complete_since(f, flags_from)


def _since(f: Folder, d: date) -> tuple[str, ...]:
    """The SEARCH criteria for the mail of folder `f` that _to_read reads from date `d` on.

    That is mail that arrived on or after `d` (SINCE); of a mail folder,
    also mail whose Date header names `d` or later (SENTSINCE), so that
    what FolderResult.complete_since says holds of mail whose Date is
    long after its arrival.
    """
    if f.role is not Role.MAIL:
        return ("SINCE", _imap_date(d))
    return ("OR", "SINCE", _imap_date(d), "SENTSINCE", _imap_date(d))


def _complete_since(f: Folder, searched_from: date) -> datetime | None:
    """FolderResult.complete_since of folder `f` when its earliest _since search was from `searched_from`."""
    if f.role is not Role.MAIL:
        return None
    # SENTSINCE compares the date of the Date header in the sender's zone
    # (RFC 3501, 6.4.4), as far as 12 hours behind UTC: a Date from noon
    # UTC on is on `searched_from` or later in every such zone.
    return datetime.combine(searched_from, time(12), UTC)


def _with_bodies(m: imaplib.IMAP4, f: Folder, mails: dict[int, Mail], s: SyncSettings) -> dict[int, Mail]:
    """`mails`, by UID, each with the text of its body fetched from folder `f`, which `m` has open.

    A mail folder's mail gets body_text, cut at max_body_chars, or a
    body_note saying why it has none, and its calendar when it is an
    invite; a tickets folder's mail gets the first BODY_HEAD_CHARS
    characters as its head, or stays without one.
    Raises SourceError as require_ok does.
    """
    out = dict(mails)
    for uid, raw, _ in _fetch(m, sorted(mails), BODY_ITEMS, BODY_CHUNK, f"UID FETCH body in {f.name}"):
        if uid in out:
            out[uid] = _with_text(out[uid], f.role, *_body(raw), s.max_body_chars)
    if f.role is Role.MAIL:
        for uid, mail in out.items():
            if mail.body_text is None and mail.body_note is None:
                out[uid] = replace(mail, body_note="body missing from FETCH reply")
    return out


def _with_text(mail: Mail, role: Role, text: str | None, note: str | None, calendar: str | None,
               max_chars: int) -> Mail:
    """`mail` of a folder with `role` given what _body read of it: `text`, or None and the `note` why, and `calendar`.

    As _with_bodies says: body_text cut at `max_chars`, body_note and
    calendar for a mail folder's mail, head for a tickets folder's.
    """
    if role is Role.TICKETS:
        return mail if not text else replace(mail, head=head(text))
    if text is not None and len(text) > max_chars:
        text = text[:max_chars] + "\n[truncated]"
    return replace(mail, body_text=text, body_note=note, calendar=calendar)


def _fetch(m: imaplib.IMAP4, uids: list[int], items: str, chunk: int, what: str) -> Iterator[tuple[int, bytes, bytes]]:
    """UID FETCH `items` of `uids` in the open folder, `chunk` UIDs a command, as _fetched_literals gives them.

    Raises SourceError naming `what` for a command the server does not answer OK.
    """
    for i in range(0, len(uids), chunk):
        typ, reply = m.uid("FETCH", ",".join(map(str, uids[i : i + chunk])), items)
        require_ok(typ, reply, what)
        yield from _fetched_literals(reply)


def head(text: str) -> str:
    """The head kept of a tickets folder's mail (store.Mail.head) whose body has the plain text `text`.

    That is its first BODY_HEAD_CHARS characters, with line ends made "\\n"
    and surrounding white space removed first.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()[:BODY_HEAD_CHARS]


def _why_no_body(mail: Mail, size: int | None, keep_text_from: datetime | None, s: SyncSettings) -> str | None:
    """Why the text of `mail`, of `size` bytes, is not fetched; None when it is.

    `keep_text_from` is the oldest Date: whose text is fetched; None for no limit.
    """
    if keep_text_from is not None and mail.sent_at < keep_text_from:
        return f"older than {s.retention_days} days"
    if size is None:
        return "size unknown"
    if size > s.max_body_bytes:
        return f"too large: {size} bytes"
    return None


def _search(m: imaplib.IMAP4, f: Folder, *criteria: str) -> set[int]:
    """The UIDs of the mail matching the SEARCH `criteria` in folder `f`, which `m` has open.

    Of a mail folder, mail marked \\Deleted is left out: another client
    has deleted it, though not yet expunged it. Raises SourceError when
    the server refuses the search or answers oddly.
    """
    if f.role is Role.MAIL:
        criteria = ("NOT", "DELETED", *criteria)
    typ, data = m.uid("SEARCH", *criteria)
    require_ok(typ, data, f"UID SEARCH {' '.join(criteria)} in {f.name}")
    try:
        return {int(x) for x in b" ".join(d for d in data if d).split()}
    except ValueError as e:
        raise SourceError("IMAP", f"UID SEARCH in {f.name}: unexpected reply {data!r}") from e


def _fetched_literals(data: list) -> list[tuple[int, bytes, bytes]]:
    """Pull (uid, literal, attributes) out of imaplib's FETCH reply.

    A server may put UID and RFC822.SIZE before or after the literal, so the
    attributes are the text on both sides of it.
    """
    out = []
    for i, item in enumerate(data):
        if not isinstance(item, tuple):
            continue
        meta = item[0]
        if i + 1 < len(data) and isinstance(data[i + 1], bytes):
            meta += b" " + data[i + 1]
        m = _UID.search(meta)
        if not m:
            raise SourceError("IMAP", f"UID FETCH: reply without UID: {item[0]!r}")
        out.append((int(m[1]), item[1], meta))
    return out


def _headers(raw: bytes, meta: bytes, account: str, f: Folder) -> tuple[Mail | None, str]:
    """The mail that header fields `raw` and FETCH attributes `meta` (its FLAGS) describe, without text.

    Returns (it, "") or, when it cannot be read, (None, why).
    """
    msg = email.message_from_bytes(raw, policy=_RAW_HEADERS)
    subject = _decode(msg.get("Subject", ""))
    sender = _decode(msg.get("From", ""))
    date = _decode(msg.get("Date", ""))
    try:
        sent_at = parsedate_to_datetime(date)
    except (TypeError, ValueError):
        return None, f"unparsable Date {date!r}"
    if sent_at.tzinfo is None:
        # "-0000" means the zone is unknown; UTC is the least wrong reading.
        sent_at = sent_at.replace(tzinfo=UTC)
    # The bare <id>, as its replies' In-Reply-To and References name it; text
    # with none (a Message-ID without brackets) is kept as it is.
    message_id = _decode(msg.get("Message-ID", "")).strip()
    message_id = next(iter(_MSG_ID.findall(message_id)), message_id)
    if not message_id:
        # Stable across runs and across UID renumbering, so dedup still works.
        h = hashlib.sha256(f"{sent_at.isoformat()}\0{sender}\0{subject}".encode()).hexdigest()
        message_id = f"<{h[:32]}@no-message-id.invalid>"
    in_reply_to = _MSG_ID.findall(_decode(msg.get("In-Reply-To", "")))
    references = tuple(_MSG_ID.findall(_decode(msg.get("References", ""))))
    flags = _FLAGS.search(meta)
    names = flags[1].lower().split() if flags else []
    return Mail(message_id, account, f.name, f.role.value, sent_at, sender, subject,
                in_reply_to=in_reply_to[-1] if in_reply_to else None, references=references,
                answered=b"\\answered" in names, flagged=b"\\flagged" in names), ""


def _body(raw: bytes) -> tuple[str | None, str | None, str | None]:
    """(text, or None and why not, the invite) of a whole message.

    The text is its text/plain part, or else its HTML part as text; the
    invite is the text of its first text/calendar part outside attached
    messages, None when it has none, it cannot be read or it is over
    MAX_CALENDAR_CHARS. Other attachments are never kept.
    """
    try:
        # The parser reads each part's headers as it goes, so a malformed one raises here (_UNREADABLE).
        msg = email.message_from_bytes(raw, policy=email.policy.default)
    except _UNREADABLE as e:
        return None, f"unreadable body: {type(e).__name__}: {e}", None
    calendar = _calendar(msg)
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is None:
            return None, "no text part", calendar
        text = _part_text(part)
    except _UNREADABLE as e:
        return None, f"unreadable body: {type(e).__name__}: {e}", calendar
    # Mail on the wire uses CRLF, and get_content() keeps it.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if part.get_content_subtype() == "html":
        text = html_to_text(text)
    return text.strip(), None, calendar


def _calendar(msg: EmailMessage) -> str | None:
    # The invite of `msg`, as _body says.
    try:
        text = next((_part_text(p) for p in _own_parts(msg) if p.get_content_type() == "text/calendar"), None)
    except _UNREADABLE:
        return None
    return text if text is not None and len(text) <= MAX_CALENDAR_CHARS else None


def _own_parts(part: MIMEPart) -> Iterator[MIMEPart]:
    # `part` and the parts inside it, depth first, but not those of an attached message (message/rfc822),
    # which iter_parts does not enter: an invite forwarded for information is not the reader's own.
    yield part
    for p in part.iter_parts():
        yield from _own_parts(p)


def _part_text(part: Message) -> str:
    try:
        return part.get_content()
    except (LookupError, UnicodeError):
        # An unknown or wrong charset: keep the text with replacement marks
        # rather than lose the mail.
        payload = part.get_payload(decode=True) or b""
        return payload.decode("utf-8", errors="replace")


class _RawHeaders(email.policy.Compat32):
    """compat32, except that a header is fetched as the str it was parsed into.

    compat32 would wrap a header holding raw 8-bit bytes in a Header; here
    those bytes stay in the str as surrogate escapes, for _decode to read.
    """

    def header_fetch_parse(self, name: str, value: str) -> str:
        return value


_RAW_HEADERS = _RawHeaders()


def _decode(header: str) -> str:
    """A header's text, folding removed: RFC 2047 words decoded in their charset, other 8-bit bytes read as UTF-8.

    `header` is a header as _RAW_HEADERS fetches it. Never raises: invalid
    UTF-8 becomes U+FFFD, and a word that does not decode cleanly comes out
    as email.policy.default's header parser leaves it: as literal text,
    partly decoded, or not at all.
    """
    b = header.encode("ascii", "surrogateescape")
    # RFC 2047 forbids 8-bit bytes in an encoded word, but mailers send them.
    # Written as =XX, they decode with the word in its own charset.
    b = _Q_WORD.sub(lambda w: re.sub(rb"[\x80-\xff]", lambda c: b"=%02X" % c[0][0], w[0]), b)
    unfolded = re.sub(r"\r?\n", "", b.decode("utf-8", errors="replace"))
    return str(email.policy.default.header_factory("unstructured", unfolded))


def require_ok(typ: str, data: list, what: str) -> None:
    """Raise SourceError("IMAP", …) naming `what` unless an imaplib command's (typ, data) answer is OK."""
    if typ != "OK":
        detail = b" ".join(d for d in data if isinstance(d, bytes)).decode(errors="replace")
        raise SourceError("IMAP", f"{what}: {typ} {detail}".rstrip())


def _imap_date(d: date) -> str:
    return f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"


def unquote_utf7(name: str) -> str:
    """`name` in IMAP's modified UTF-7 (RFC 3501, 5.1.3) as a mail client shows it; quote_mailbox's inverse.

    A shift that does not decode is left as it is.
    """
    def decode(m: re.Match) -> str:
        if not m[1]:
            return "&"
        b64 = m[1].replace(",", "/")
        try:
            return base64.b64decode(b64 + "=" * (-len(b64) % 4)).decode("utf-16-be")
        except (ValueError, UnicodeDecodeError):
            return m[0]

    return re.sub(r"&([A-Za-z0-9+,]*)-", decode, name)


def quote_mailbox(mailbox: str) -> str:
    """`mailbox`, a name as a mail client shows it, as the IMAP quoted string EXAMINE takes.

    Encoded in IMAP's modified UTF-7 (RFC 3501, 5.1.3), so any name can be
    sent: imaplib sends arguments as ASCII.
    """
    def encode(m: re.Match) -> str:
        if m[0] == "&":
            return "&-"
        b64 = base64.b64encode(m[0].encode("utf-16-be")).decode().rstrip("=").replace("/", ",")
        return f"&{b64}-"

    utf7 = re.sub(r"&|[^\x20-\x7e]+", encode, mailbox)
    return '"' + utf7.replace("\\", "\\\\").replace('"', '\\"') + '"'
