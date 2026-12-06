"""readers_digest.teams.channel: the activity feed's channel mentions and replies.

The feed items here are built from docs/research/teams-activity-feed.md (public sources, 2026-12-06), not
captured from a tenant: check them against the first teams-probe of a real one.
"""

import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from readers_digest.teams import channel
from readers_digest.teams.channel import Activity, Channel, ChannelThread

ME = "8:orgid:me"
CHAN = "19:deploys@thread.tacv2"
# 2026-12-01 09:00:00 UTC in ms, the feed's item times.
T0 = 1_796_115_600_000


def ms(t: int) -> datetime:
    return datetime.fromtimestamp(t / 1000, UTC)


def item(kind="mention", sub="person", n=0, isread="false", wrap=dict, **activity) -> dict:
    """A 48:notifications message for an activity `n` minutes after T0; `wrap` gives `properties.activity` as an
    object (dict) or JSON text (json.dumps); `activity` overrides its fields, None removing one."""
    t = T0 + n * 60_000
    act = {"activityId": 900 + n, "activityType": kind, "activitySubtype": sub,
           "activityTimestamp": ms(t).isoformat().replace("+00:00", "Z"), "sourceThreadId": CHAN,
           "sourceThreadType": "topic", "sourceThreadTopic": "Deployments", "sourceMessageId": t,
           "sourceReplyChainId": T0, "sourceUserId": "8:orgid:ada", "sourceUserImDisplayName": "Ada Example",
           "targetUserId": ME, "messagePreview": "can you check the rollout?",
           "messagePreviewTemplateOption": "hasText"}
    act = {k: v for k, v in {**act, **activity}.items() if v is not None}
    props = {"activity": wrap(act)} | ({} if isread is None else {"isread": isread})
    return {"id": str(t), "version": str(t), "messagetype": "Text", "content": "", "conversationid": channel.FEED,
            "properties": props}


NAMES = {CHAN: Channel("Deployments", "Platform", "group-1")}


def acts(*items, before=None, names=NAMES) -> list[Activity]:
    return channel.activities({"messages": list(items)}, ME, names, "tenant-1", before)


def test_a_channel_mention_is_read_with_its_channels_names_and_the_tenant():
    [a] = acts(item())
    assert a == Activity("900", "mention", CHAN, str(T0), str(T0), ms(T0), "Ada Example",
                         "can you check the rollout?", "Deployments", "Platform", "group-1", "tenant-1")


@pytest.mark.parametrize("kind", [["mention"], {"type": "mention"}, 7])
def test_an_item_whose_kind_is_not_a_string_is_left_out(kind):
    assert acts(item(kind)) == []


@pytest.mark.parametrize("kind, sub, want", [
    ("mention", "person", "mention"), ("mention", None, "mention"), ("mention", "team", "group-mention"),
    ("mention", "channel", "group-mention"), ("mention", "tag", "group-mention"),
    ("mention", "everyone", "group-mention"), ("reply", "", "reply"), ("replyToReply", "", "reply")])
def test_every_mention_and_both_reply_kinds_count_and_a_groups_mention_is_told_apart(kind, sub, want):
    [a] = acts(item(kind, sub, wrap=json.dumps))
    assert a.kind == want


def test_what_the_sender_did_names_a_groups_mention_as_such():
    assert [channel.did(a) for a in acts(item(n=0), item("mention", "team", n=1), item("reply", "", n=2))] == [
        "mentioned you", "mentioned a group of yours", "replied"]


@pytest.mark.parametrize("kind, sub", [("reaction", "like"), ("mentionInChat", "person"), ("reactionInChat", "sad"),
                                       ("replyInChat", ""), ("follow", "channelNewMessage"), ("call", "missedCall")])
def test_other_kinds_are_left_out(kind, sub):
    assert acts(item(kind, sub)) == []


@pytest.mark.parametrize("isread, unread", [(None, True), (False, True), ("false", True), (True, False),
                                            ("true", False), ("TRUE", False)])
def test_an_item_is_read_when_isread_says_so_in_any_of_its_forms(isread, unread):
    assert bool(acts(item(isread=isread))) is unread


def test_an_item_at_or_before_mark_all_as_read_is_read():
    before = channel.read_before({"properties": {"consumptionHorizonBookmark": f"0;{T0 + 60_000};0"}})
    assert before == ms(T0 + 60_000)
    assert [a.id for a in acts(item(n=0), item(n=1), item(n=2), before=before)] == ["902"]


@pytest.mark.parametrize("feed, want", [
    ({"properties": {"consumptionHorizonBookmark": f"{T0};5;7"}}, ms(T0)),
    ({"properties": {"consumptionHorizonBookmark": "garbage"}}, None),
    ({"properties": {"consumptionHorizonBookmark": 5}}, None),
    ({"properties": {}}, None),
    ({}, None),
    ([], None),
])
def test_read_before_takes_the_bookmarks_time_or_none(feed, want):
    assert channel.read_before(feed) == want


def test_deleted_own_chat_and_shapeless_items_are_left_out():
    assert acts(
        item(n=1, messagePreviewTemplateOption="deleted"),
        {**item(n=2), "properties": {**item(n=2)["properties"], "deletetime": "1"}},
        item(n=3, sourceUserId=ME),
        item(n=4, sourceThreadId="19:abc@thread.v2", sourceThreadType="chat"),
        item(n=5, sourceMessageId=None),
        {"id": "1", "properties": {"isread": "false"}},
        {"id": "1", "properties": {"activity": "{not json"}},
        {"id": "1", "properties": "x"},
        "not an item",
    ) == []


def test_a_channel_is_known_by_its_id_when_the_thread_type_is_missing_and_space_counts():
    assert len(acts(item(n=1, sourceThreadType=None), item(n=2, sourceThreadType="space"))) == 2


def test_ids_come_as_numbers_or_strings_and_a_missing_root_is_the_post_itself():
    [a] = acts(item(activityId="77", sourceMessageId=float(T0 + 5), sourceReplyChainId=None))
    assert (a.id, a.message_id, a.root_id) == ("77", str(T0 + 5), str(T0 + 5))


def test_without_the_teams_list_the_item_names_the_channel_and_an_html_preview_is_text():
    [a] = acts(item(messagePreview="<p>see <b>this</b></p>"), names={})
    assert (a.channel, a.team, a.group_id, a.text) == ("Deployments", "", "", "see this")
    assert channel.place(a) == "Deployments"
    assert channel.place(Activity("1", "reply", CHAN, "1", "1", ms(T0), "", "", "", "", "")) == "a Teams channel"


def test_the_activities_come_oldest_first():
    assert [a.id for a in acts(item(n=3), item(n=1), item(n=2))] == ["901", "902", "903"]


@pytest.mark.parametrize("page", ["x", [], {"messages": "x"}])
def test_a_page_that_is_no_page_of_messages_is_an_error(page):
    with pytest.raises(ValueError, match="not a page of messages"):
        channel.activities(page, ME, {}, None, None)


def test_channels_reads_the_teams_list_and_skips_what_it_cannot():
    me = {"teams": [
        {"displayName": "Platform", "teamSiteInformation": {"groupId": "g1"},
         "channels": [{"id": "19:a@thread.tacv2", "displayName": "General"}, {"id": 5}, "x"]},
        {"displayName": 7, "channels": [{"id": "19:b@thread.tacv2"}]},
        {"channels": "x"}, "x"]}
    assert channel.channels(me) == {"19:a@thread.tacv2": Channel("General", "Platform", "g1"),
                                    "19:b@thread.tacv2": Channel("", "", "")}
    assert channel.channels({"teams": "x"}) == channel.channels([]) == {}


def test_threads_group_by_channel_and_root_the_latest_first_and_the_key_names_the_latest():
    a1, b1, a2 = acts(item(n=1), item(n=3), item(n=2, sourceReplyChainId=T0 + 99))
    xs = channel.threads([a2, b1, a1])
    assert xs == [ChannelThread((a1, a2)), ChannelThread((b1,))]
    assert channel.review_key(xs[0]) == "teams-channel:903"


def test_the_link_opens_the_post_in_its_thread_as_microsoft_documents_it():
    [a] = acts(item(n=1))
    url = urlsplit(channel.link(a))
    assert url.path == f"/l/message/19%3Adeploys%40thread.tacv2/{T0 + 60_000}"
    assert parse_qs(url.query) == {"tenantId": ["tenant-1"], "groupId": ["group-1"], "parentMessageId": [str(T0)],
                                   "teamName": ["Platform"], "channelName": ["Deployments"],
                                   "createdTime": [str(T0 + 60_000)]}
    [bare] = acts(item(n=1), names={})
    assert "groupId" not in channel.link(bare) and "teamName" not in channel.link(bare)
