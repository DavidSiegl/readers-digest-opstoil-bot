"""Teams channel posts that mention the reader or reply in a thread of theirs, from the activity feed. Pure.

teams.web fetches the Teams web client's own JSON; this turns it into
Activity rows. Channels are not read one by one: the feed already names what
in them concerns the reader. The shapes, as public sources give them
(docs/research/teams-activity-feed.md; no probe of a real tenant has
checked them yet):

- chatsvc `users/ME/conversations/48:notifications` (the feed itself, no
  `/messages`): `properties.consumptionHorizonBookmark`, "<a>;<ms>;<c>",
  where Mark all as read put it; an item at or before it is read.
- its `/messages`: newest first, each a chat-service message with empty
  `content`, its time in ms as `version` (else `id`), `properties.isread`
  (a boolean, "true"/"false", or absent for unread) and
  `properties.activity`, an object or the same object as a JSON string:
  `activityType` (`mention` with any `activitySubtype`, `reply`,
  `replyToReply`, and kinds not read here), `activityId`,
  `activityTimestamp`, `sourceThreadId` (a channel is `19:…@thread.tacv2`),
  `sourceThreadType` (`topic` or `space` for a channel), `sourceMessageId`,
  `sourceReplyChainId` (the thread's root post; may be missing), `sourceUserId`,
  `sourceUserImDisplayName`, `sourceThreadTopic` and `messagePreview`. Ids
  can be numbers or strings.
- csa `api/v3/teams/users/me`: `teams`, each with `displayName`,
  `teamSiteInformation.groupId` and `channels` (`id`, `displayName`).

Which of `reply` and `replyToReply` is "a reply to your post" is not
settled, so both count as replies.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote, urlencode

from readers_digest.teams.chat import LINK_PREFIX, parse_time
from readers_digest.text import html_to_text

# The activity feed's conversation on the chat service.
FEED = "48:notifications"
# activityType -> Activity.kind, for the kinds read; every other kind (reactions, chats, calls, apps) is skipped.
# A mention whose activitySubtype is not one of PERSONAL is a GROUP_MENTION instead.
KINDS = {"mention": "mention", "reply": "reply", "replyToReply": "reply"}
# activitySubtypes of a mention of the reader by name; "" when the item gives none.
PERSONAL = ("person", "")
# The kind of a mention of a team, channel, tag or everyone the reader is among.
GROUP_MENTION = "group-mention"
# sourceThreadType of a channel; a chat's is "chat".
CHANNEL_TYPES = ("topic", "space")
CHANNEL_SUFFIX = "@thread.tacv2"


@dataclass(frozen=True)
class Channel:
    """A channel the reader's teams list (csa) names: what links and headings need besides its id."""

    name: str
    team: str
    # The team's Microsoft 365 group id, which a link to a post carries; "" when the list gives none.
    group_id: str


@dataclass(frozen=True)
class Activity:
    """An unread channel post that mentions the reader ("mention") or a group of theirs (GROUP_MENTION), or replies
    in a thread of theirs ("reply")."""

    # The feed item's activityId, else its message id: unique within the feed.
    id: str
    # "mention", GROUP_MENTION or "reply" (KINDS).
    kind: str
    # The channel's conversation id ("19:…@thread.tacv2").
    channel_id: str
    # The post itself, and the root post of its thread (the same for a root post).
    message_id: str
    root_id: str
    # When the post was made, UTC: the activity's own time, else when its feed item arrived.
    at: datetime
    # Who made the post, as Teams displays them; "" when the item does not say.
    sender_name: str
    # The post's text: the feed's preview, cut by the service, unless `whole`.
    text: str
    # The channel's and its team's names, "" when neither the teams list nor the item gives one.
    channel: str
    team: str
    # Channel.group_id; "" when unknown.
    group_id: str
    # The Microsoft tenant, for links; None when unknown.
    tenant: str | None = None
    # True when teams.web has fetched the post and `text` is all of it (or the
    # post had no text and the preview stands for it); False while `text` is
    # the preview, so the post is still to be fetched.
    whole: bool = False


@dataclass(frozen=True)
class ChannelThread:
    """The unread activities of one channel thread (the same channel_id and root_id), oldest first."""

    activities: tuple[Activity, ...]


def channels(me: dict) -> dict[str, Channel]:
    """Every channel of the client's teams list (`me`, csa `api/v3/teams/users/me`), by id.

    Lenient: an entry of an unexpected shape is skipped, never an error,
    since names are an extra the activities can be shown without.
    """
    out = {}
    teams = me.get("teams") if isinstance(me, dict) else None
    for t in teams if isinstance(teams, list) else []:
        if not isinstance(t, dict):
            continue
        site = t.get("teamSiteInformation")
        group = site.get("groupId") if isinstance(site, dict) else None
        team = _str(t.get("displayName"))
        chans = t.get("channels")
        for c in chans if isinstance(chans, list) else []:
            if isinstance(c, dict) and isinstance(c.get("id"), str):
                out[c["id"]] = Channel(_str(c.get("displayName")), team, _str(group))
    return out


def read_before(feed: dict) -> datetime | None:
    """Where Mark all as read left the feed (`feed`, the 48:notifications conversation): an item at or before it
    is read. None when it gives none, or one that does not parse."""
    props = feed.get("properties") if isinstance(feed, dict) else None
    raw = props.get("consumptionHorizonBookmark") if isinstance(props, dict) else None
    if not isinstance(raw, str):
        return None
    # "0;<ms>;0" as the client writes it; else the first part is the time.
    parts = raw.split(";")
    return _ms(parts[1] if len(parts) > 1 and parts[0] == "0" else parts[0])


def oldest(page: dict) -> datetime | None:
    """When the oldest item of one page of the feed's messages (`page`, one activities() accepted) arrived, as
    read_before() is compared with; None when no item says. Every item counts, of any kind, read or not."""
    times = [t for m in page.get("messages") or [] if isinstance(m, dict)
             if (t := _ms(m.get("version")) or _ms(m.get("id"))) is not None]
    return min(times, default=None)


def activities(page: dict, me: str, names: dict[str, Channel], tenant: str | None,
               before: datetime | None) -> list[Activity]:
    """The unread channel mentions and replies in one page of the feed's messages (`page`), oldest first.

    `me` is the reader's MRI: what they did themselves is left out. `names`
    is channels()' answer, `tenant` the reader's tenant, and `before` the
    feed's read_before(). Left out too: items that are read, deleted, or of
    another kind, and items of an unexpected shape, which an item of a kind
    not read here may well be. Raises ValueError when `page` is not a page of
    messages at all.
    """
    if not isinstance(page, dict) or not isinstance(page.get("messages") or [], list):
        raise ValueError(f"the activity feed's page is not a page of messages: {type(page).__name__}")
    out = [a for m in page.get("messages") or [] if (a := _activity(m, me, names, tenant, before)) is not None]
    return sorted(out, key=lambda a: (a.at, a.id))


def _activity(m, me: str, names: dict[str, Channel], tenant: str | None, before: datetime | None) -> Activity | None:
    """`m`, one item of the feed, as an Activity; None unless it is an unread channel mention or reply."""
    props = m.get("properties") if isinstance(m, dict) else None
    if not isinstance(props, dict) or props.get("deletetime") or _read(props.get("isread")):
        return None
    act = _object(props.get("activity"))
    if not _someone_elses_channel_post(act, me):
        return None
    channel_id, message_id = act["sourceThreadId"], _id(act["sourceMessageId"])
    arrived = _ms(m.get("version")) or _ms(m.get("id"))
    if before is not None and arrived is not None and arrived <= before:
        return None
    at = _when(act.get("activityTimestamp")) or arrived or _when(m.get("originalarrivaltime"))
    if at is None:
        return None
    named = names.get(channel_id)
    return Activity(
        _id(act.get("activityId")) or message_id, _kind(act), channel_id, message_id,
        _id(act.get("sourceReplyChainId")) or message_id, at, _str(act.get("sourceUserImDisplayName")).strip(),
        _preview(act.get("messagePreview")), named.name if named else _str(act.get("sourceThreadTopic")),
        named.team if named else "", named.group_id if named else "", tenant)


def _someone_elses_channel_post(act: dict, me: str) -> bool:
    """Whether `act`, an item's activity, is a mention or reply of a kind read here, about a post in a channel that
    is still there, by someone other than `me`; when true, its activityType, sourceThreadId (a str) and
    sourceMessageId (an id) are there."""
    channel_id = act.get("sourceThreadId")
    kind = act.get("activityType")
    return isinstance(kind, str) and kind in KINDS and isinstance(channel_id, str) \
        and bool(_id(act.get("sourceMessageId"))) and act.get("sourceUserId") != me \
        and act.get("messagePreviewTemplateOption") != "deleted" \
        and (act.get("sourceThreadType") in CHANNEL_TYPES or channel_id.endswith(CHANNEL_SUFFIX))


def _kind(act: dict) -> str:
    """The Activity.kind of `act`, an activity _someone_elses_channel_post() accepted (see KINDS)."""
    kind = KINDS[act["activityType"]]
    return GROUP_MENTION if kind == "mention" and _str(act.get("activitySubtype")) not in PERSONAL else kind


def threads(acts: list[Activity]) -> list[ChannelThread]:
    """`acts` by thread, the thread with the latest activity first."""
    by: dict[tuple[str, str], list[Activity]] = {}
    for a in acts:
        by.setdefault((a.channel_id, a.root_id), []).append(a)
    out = [ChannelThread(tuple(sorted(xs, key=lambda a: (a.at, a.id)))) for xs in by.values()]
    return sorted(out, key=lambda x: (x.activities[-1].at, x.activities[-1].id), reverse=True)


def review_key(x: ChannelThread) -> str:
    """The key review marks a channel thread reviewed by, and stores its tag under.

    It names the latest activity, so a newer one makes a new key and the
    thread is reviewed again. store._REVIEW_KEYS spells it the same.
    """
    return f"teams-channel:{x.activities[-1].id}"


def place(a: Activity) -> str:
    """Where `a` was posted, as "Team › Channel", or what of that is known."""
    return " › ".join(n for n in (a.team, a.channel) if n) or "a Teams channel"


def did(a: Activity) -> str:
    """What `a`'s sender did, after their name: "mentioned you", "mentioned a group of yours" or "replied"."""
    return {"mention": "mentioned you", GROUP_MENTION: "mentioned a group of yours"}.get(a.kind, "replied")


def link(a: Activity) -> str:
    """Where Teams opens the post of `a`, in its thread, in the form Microsoft documents for a channel message
    (https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/build-and-test/deep-link-teams)."""
    query = {"tenantId": a.tenant, "groupId": a.group_id, "parentMessageId": a.root_id, "teamName": a.team,
             "channelName": a.channel, "createdTime": a.message_id}
    url = f"{LINK_PREFIX}message/{quote(a.channel_id, safe='')}/{quote(a.message_id, safe='')}"
    return f"{url}?{urlencode({k: v for k, v in query.items() if v}, quote_via=quote)}"


def _read(raw) -> bool:
    # A boolean, or "true"/"false" once the item was opened; absent for a new one.
    return raw is True or (isinstance(raw, str) and raw.lower() == "true")


def _object(raw) -> dict:
    # An object, or the same object as JSON text; {} for anything else.
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _id(raw) -> str:
    # Ids come as JSON numbers (epoch-ms sized, exact in a double) or strings; "" for anything else.
    if isinstance(raw, bool):
        return ""
    if isinstance(raw, int) or (isinstance(raw, float) and raw.is_integer()):
        return str(int(raw))
    return raw if isinstance(raw, str) else ""


def _ms(raw) -> datetime | None:
    # Milliseconds since the epoch, as a number or digits; None for anything else.
    try:
        return datetime.fromtimestamp(int(_id(raw)) / 1000, UTC)
    except (ValueError, OverflowError, OSError):
        return None


def _when(raw) -> datetime | None:
    return parse_time(raw) if isinstance(raw, str) else None


def _str(raw) -> str:
    return raw if isinstance(raw, str) else ""


def _preview(raw) -> str:
    # The service may send the preview as HTML.
    text = _str(raw)
    return html_to_text(text).strip() if "<" in text else text.strip()

