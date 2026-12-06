"""Teams chats as the tool keeps them, and which of them are unread. Pure: no browser, no store.

teams.web fetches the Teams web client's own JSON; this turns it into rows.
The shapes are the client's, as it sends them to itself:

- csa `api/v3/teams/users/me`: `chats`, each with `isOneOnOne`, `threadType`
  (chat or meeting), `title`, `members`, `lastMessage` (the newest message, of
  any type, in camelCase: `messageType`, `from` as a bare MRI,
  `imDisplayName`, `composeTime`, `properties`), `isRead` and the read
  position `consumptionHorizon`; and
  `teams` with their channels, which are not read: only 1:1, group and meeting
  chats are.
- chatsvc `users/ME/conversations/<id>/messages`: `messages`, newest first,
  each with `messagetype`, `content` (HTML for RichText/Html), `from` (a URL
  ending in the sender's MRI, `8:orgid:<object id>`), `imdisplayname`,
  `composetime`, `originalarrivaltime` and `properties.mentions` (a JSON string).
  A reply quotes the message it answers in its HTML as a `<blockquote
  itemtype="http://schema.skype.com/Reply">` holding an element with
  `itemprop="mri"` whose `itemid` is the quoted author's MRI.

These are not a published API: Microsoft can change them with any client
release, and the `teams-probe` command records their current shape.

What is unread is Teams' own say, as the reader's Teams client left it: the
tool never marks anything read (teams.web blocks every write).
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import quote

from readers_digest.text import html_to_text

# Only these carry what people wrote; the rest are calls, joins, renames.
TEXT_TYPES = ("Text", "RichText/Html")
# A meeting chat counts only while its last message is this recent: Teams
# stops listing old ones, which can stay unread for good.
MEETING_DAYS = 30
# Deep links into the Teams client, opened in the default browser.
LINK_PREFIX = "https://teams.microsoft.com/l/"


@dataclass(frozen=True)
class LastMessage:
    """A chat's newest text message (one of TEXT_TYPES, not deleted): who wrote it, and when."""

    id: str
    # composeTime when the chat list named it (last_message), arrival when the chat service did (newest_text).
    sent_at: datetime
    sender_name: str
    # Written by the reader.
    mine: bool


@dataclass(frozen=True)
class Conversation:
    """One chat in the reader's chat list, as conversations() read it."""

    id: str
    # "1:1", "group" or "meeting".
    kind: str
    # The chat's title; a 1:1 chat often has none (display_title).
    title: str
    last_message_at: datetime | None
    # The Microsoft tenant it belongs to, for links; None if the list named none.
    tenant: str | None = None
    # Teams' own flag: something in it is unread.
    unread: bool = False
    # The read position: what arrived after it is unread. None when Teams gives none, and then all of it is.
    read_at: datetime | None = None
    # The newest text message, which calls, joins and renames can follow. None when the chat list's newest
    # message is not one, and teams.web did not find it either.
    last: LastMessage | None = None


@dataclass(frozen=True)
class Message:
    """One text message of a chat, as messages() read it."""

    conversation_id: str
    id: str
    # When it arrived, as the read position counts.
    sent_at: datetime
    sender_id: str
    sender_name: str
    text: str
    # Written by the reader.
    mine: bool
    mentions_me: bool
    # Quotes a message of the reader's, as a reply to it does.
    quotes_me: bool = False


@dataclass(frozen=True)
class Waiting:
    """A 1:1 chat whose newest text message, from the other person, the reader has not answered (waiting()).

    Who wrote it and when: conversation.last.
    """

    conversation: Conversation
    # That message's text, "" when it is not stored: never fetched (the chat
    # was read before a sync saw it unread), or expired.
    text: str


@dataclass(frozen=True)
class Unread:
    """A conversation Teams marks unread, with what arrived after the reader's read position."""

    conversation: Conversation
    # Oldest first; never the reader's own.
    messages: tuple[Message, ...]


def my_mri(object_id: str) -> str:
    """The reader's id as Teams writes it in chats, from their Entra object id."""
    return f"8:orgid:{object_id}"


def conversations(me: dict, mri: str, now: datetime) -> list[Conversation]:
    """The chats in the client's chat list (`me`) that the reader, whose id is `mri`, is in and wants, as of `now`.

    Left out: deleted chats, chats the reader has left (no member entry of
    theirs), muted ones, meeting chats quiet for MEETING_DAYS, and entries
    that are not a chat with an id. Raises ValueError when `me` is not a
    chat list at all, or a chat in it has a field of an unexpected type:
    the client's calls have changed.
    """
    if not isinstance(me, dict):
        raise ValueError(f"the chat list is a {type(me).__name__}, not an object")
    out = []
    # A field of an unexpected type fails on use (.get on a string, .strip
    # on a number): the reply's shape has changed, as for a non-object.
    try:
        for c in me.get("chats") or []:
            if not isinstance(c, dict) or not c.get("id"):
                continue
            if c.get("isConversationDeleted") or c.get("isMuted") is True:
                continue
            # A chat the reader left stays listed, with no member entry of theirs.
            if not any(m.get("mri") == mri for m in c.get("members") or [] if isinstance(m, dict)):
                continue
            kind = "1:1" if c.get("isOneOnOne") else "meeting" if c.get("threadType") == "meeting" else "group"
            last = parse_time((c.get("lastMessage") or {}).get("composeTime"))
            if kind == "meeting" and (last is None or last < now - timedelta(days=MEETING_DAYS)):
                continue
            out.append(Conversation(str(c["id"]), kind, (c.get("title") or "").strip(), last, c.get("tenantId") or None,
                                    c.get("isRead") is False, _horizon(c), last_message(c.get("lastMessage"), mri)))
    except (AttributeError, TypeError) as e:
        raise ValueError(f"the chat list holds a field of an unexpected type: {e}") from None
    return out


def last_message(raw, me: str) -> LastMessage | None:
    """`raw`, a chat list's `lastMessage`, as a LastMessage; `me` is the reader's MRI.

    None unless it is a text message, not deleted, with an id, a sender
    (`from`, a bare MRI) and a time. A field of an unexpected type also
    gives None, never an error: this is an extra the rest of the chat list
    must be readable without.
    """
    if not isinstance(raw, dict) or raw.get("messageType") not in TEXT_TYPES:
        return None
    sender, name, props = raw.get("from"), raw.get("imDisplayName") or "", raw.get("properties") or {}
    if not isinstance(sender, str) or not isinstance(name, str) or not isinstance(props, dict) \
            or props.get("deletetime") or not sender or not raw.get("id"):
        return None
    try:
        sent = parse_time(raw.get("composeTime"))
    except TypeError:
        return None
    return LastMessage(str(raw["id"]), sent, name.strip(), sender == me) if sent else None


def newest_text(msgs: list[Message]) -> LastMessage | None:
    """The newest of `msgs`, text messages of one chat as messages() reads them, as a LastMessage; None if none."""
    m = max(msgs, key=lambda m: (m.sent_at, m.id), default=None)
    return LastMessage(m.id, m.sent_at, m.sender_name, m.mine) if m else None


def messages(conversation_id: str, page: dict, me: str) -> list[Message]:
    """The text messages in one page of a conversation's messages (`page`), oldest first; `me` is the reader's MRI.

    Raises ValueError when `page` is not such a page at all, or a message in
    it has a field of an unexpected type.
    """
    if not isinstance(page, dict):
        raise ValueError(f"the page of messages is a {type(page).__name__}, not an object")
    # A field of an unexpected type fails on use (.get on a string, .strip
    # on a number): the reply's shape has changed, as for a non-object.
    try:
        out = [x for m in page.get("messages") or [] if (x := message(conversation_id, m, me)) is not None]
    except (AttributeError, TypeError) as e:
        raise ValueError(f"the page of messages holds a field of an unexpected type: {e}") from None
    return sorted(out, key=lambda m: (m.sent_at, m.id))


def message(conversation_id: str, m, me: str) -> Message | None:
    """`m`, one message of conversation `conversation_id` as the chat service gives it (one entry of a page of
    messages, or one message fetched alone), as a Message; `me` is the reader's MRI. None unless it is a text
    message with text, a time and an id, not deleted. Raises AttributeError or TypeError on a field of an
    unexpected type."""
    if not isinstance(m, dict):
        return None
    props = m.get("properties") or {}
    if m.get("messagetype") not in TEXT_TYPES or props.get("deletetime"):
        return None
    content = m.get("content") or ""
    html = m.get("messagetype") == "RichText/Html"
    text = (html_to_text(content) if html else content).strip()
    # Arrival, as the read position counts it; composetime can be earlier.
    sent = parse_time(m.get("originalarrivaltime") or m.get("composetime"))
    if not text or sent is None or not m.get("id"):
        return None
    sender = (m.get("from") or "").rsplit("/", 1)[-1]
    return Message(conversation_id, str(m["id"]), sent, sender, (m.get("imdisplayname") or "").strip(), text,
                   sender == me, me in _mentioned(props.get("mentions")), html and me in _quoted(content))


def backward_link(page: dict) -> str:
    """The URL of the page of older messages that `page`, one page of a conversation's messages, names; "" if none."""
    meta = page.get("_metadata")
    url = meta.get("backwardLink") if isinstance(meta, dict) else None
    return url if isinstance(url, str) else ""


def oldest_arrival(page: dict) -> datetime | None:
    """When the oldest message of one page of a conversation's messages (`page`) arrived, of any type.

    Calls, joins and renames count, unlike in messages(): a page of them
    still says how far back the page reaches. None when no message in it
    has a readable time; a time string that does not parse is ignored.
    `page` is a page messages() accepted. Raises ValueError when a message's
    time is of an unexpected type, which messages() does not see for the
    messages it skips (other types, deleted ones).
    """
    try:
        times = [t for m in page.get("messages") or [] if isinstance(m, dict)
                 if (t := parse_time(m.get("originalarrivaltime") or m.get("composetime"))) is not None]
    except TypeError as e:
        raise ValueError(f"the page of messages holds a time of an unexpected type: {e}") from None
    return min(times, default=None)


def unread(convs: list[Conversation], msgs: list[Message]) -> list[Unread]:
    """The unread conversations of `convs` that have unread text messages in `msgs`, the most recent first."""
    by_conv: dict[str, list[Message]] = {}
    for m in msgs:
        by_conv.setdefault(m.conversation_id, []).append(m)
    out = []
    for c in convs:
        if not c.unread:
            continue
        news = (m for m in by_conv.get(c.id, []) if not m.mine and (c.read_at is None or m.sent_at > c.read_at))
        ms = tuple(sorted(news, key=lambda m: (m.sent_at, m.id)))
        if ms:
            out.append(Unread(c, ms))
    return sorted(out, key=lambda u: u.messages[-1].sent_at, reverse=True)


def waiting(convs: list[Conversation], msgs: list[Message], now: datetime, after: timedelta,
            within: timedelta) -> list[Waiting]:
    """The 1:1 chats of `convs` waiting for the reader's reply as of `now`, the longest waiting first.

    One is waiting when its newest text message (Conversation.last) is the
    other person's and arrived more than `after` and less than `within`
    before `now`, read or not; a call after it does not count as an answer.
    A chat unread() lists is left out: it is listed there. `msgs` are the
    stored messages, for the text.
    """
    listed = {u.conversation.id for u in unread(convs, msgs)}
    stored = {(m.conversation_id, m.id): m.text for m in msgs}
    found = [(last, c) for c in convs if c.kind == "1:1" and c.id not in listed and (last := c.last) is not None
             and not last.mine and now - within < last.sent_at < now - after]
    return [Waiting(c, stored.get((c.id, last.id), ""))
            for last, c in sorted(found, key=lambda x: (x[0].sent_at, x[1].id))]


def to_me(c: Conversation, m: Message) -> bool:
    """Written to the reader: in a 1:1 chat, mentioning them or quoting them, and not by them."""
    return not m.mine and (c.kind == "1:1" or m.mentions_me or m.quotes_me)


def review_key(u: Unread) -> str:
    """The key review marks an unread conversation reviewed by, and stores its tag under.

    It names the latest unread message, so a newer one makes a new key and
    the conversation is reviewed again. store._REVIEW_KEYS spells it the same.
    """
    return f"teams:{u.conversation.id}:{u.messages[-1].id}"


def link(c: Conversation) -> str:
    """Where Teams opens the chat, in the form Teams' own notification mails use."""
    url = f"{LINK_PREFIX}chat/{quote(c.id, safe='')}/conversations"
    return url + (f"?tenantId={quote(c.tenant, safe='')}" if c.tenant else "")


def display_title(c: Conversation, msgs: list[Message] | tuple[Message, ...]) -> str:
    """The chat's title, or for an untitled one the other people in it, by their latest messages in `msgs` or
    else the writer of its newest text (Conversation.last)."""
    if c.title:
        return c.title
    names: list[str] = []
    for m in sorted(msgs, key=lambda m: m.sent_at, reverse=True):
        if not m.mine and m.sender_name and m.sender_name not in names:
            names.append(m.sender_name)
    if not names and c.last is not None and not c.last.mine and c.last.sender_name:
        names.append(c.last.sender_name)
    return ", ".join(names[:3]) or ("1:1 chat" if c.kind == "1:1" else "untitled chat")


def _horizon(c: dict) -> datetime | None:
    # {"originalArrivalTime": <ms>, "timeStamp": <ms>, "clientMessageId": …}
    ms = (c.get("consumptionHorizon") or {}).get("originalArrivalTime")
    try:
        return datetime.fromtimestamp(int(ms) / 1000, UTC) if ms else None
    except (TypeError, ValueError, OverflowError):
        return None


def _mentioned(raw) -> set[str]:
    # A JSON string of [{"mri": …, "mentionType": "person", …}]; "[]" without.
    try:
        items = json.loads(raw) if isinstance(raw, str) else raw or []
    except ValueError:
        return set()
    return {i["mri"] for i in items if isinstance(i, dict) and isinstance(i.get("mri"), str)}


# The itemtype of a quoted reply's blockquote.
_REPLY = "http://schema.skype.com/Reply"


class _Quotes(HTMLParser):
    """Collects the MRIs of the authors that quoted replies in a message's HTML name (`authors`)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.authors: set[str] = set()
        # For each blockquote the parser is inside, outermost first, whether it is a quoted reply.
        self.open: list[bool] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "blockquote":
            self.open.append(a.get("itemtype") == _REPLY)
        elif any(self.open) and a.get("itemprop") == "mri" and a.get("itemid"):
            self.authors.add(a["itemid"])

    def handle_endtag(self, tag):
        if tag == "blockquote" and self.open:
            self.open.pop()


def _quoted(html: str) -> set[str]:
    """The MRIs of the authors whose messages `html`, a RichText/Html message's content, quotes in reply."""
    p = _Quotes()
    p.feed(html)
    p.close()
    return p.authors


def parse_time(s: str | None) -> datetime | None:
    """`s`, a time as Teams writes it ("2026-10-05T09:12:00.1234567Z"), in UTC when it names no zone; None when it is
    empty or does not parse. Raises TypeError when `s` is not a string."""
    if not s:
        return None
    try:
        # "2026-10-05T09:12:00.1234567Z": fromisoformat takes the Z and cuts the seventh decimal.
        t = datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)
