import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from conftest import at

from readers_digest.store import Tag
from readers_digest.teams.chat import (
    MEETING_DAYS,
    Conversation,
    LastMessage,
    Message,
    backward_link,
    conversations,
    display_title,
    last_message,
    link,
    messages,
    my_mri,
    newest_text,
    oldest_arrival,
    review_key,
    to_me,
    unread,
    waiting,
)
from readers_digest.teams.shape import Recording, skeleton, url_pattern

ME = my_mri("00000000-aaaa")
BOB = "8:orgid:11111111-bbbb"


def chat(cid="19:c1@thread.v2", members=(ME, BOB), **kw) -> dict:
    return {"id": cid, "members": [{"mri": m} for m in members], "title": "", "isRead": False,
            "lastMessage": {"composeTime": "2026-11-05T10:00:00.000Z"}, **kw}


def raw(mid, when="2026-11-05T10:00:00.1234567Z", content="hi", kind="Text", sender=BOB, **kw) -> dict:
    return {"id": mid, "messagetype": kind, "content": content, "from": f"https://example.com/v1/users/ME/contacts/{sender}",
            "imdisplayname": " Bob Example ", "originalarrivaltime": when, **kw}


def conv(cid="c1", kind="group", unread_=True, read_at=None, title="") -> Conversation:
    return Conversation(cid, kind, title, at(5), None, unread_, read_at)


def msg(cid, mid, day, mine=False, mentions=False, name="Bob") -> Message:
    return Message(cid, mid, at(day), ME if mine else BOB, name, "hi", mine, mentions)


def test_conversations_keep_the_chats_the_reader_is_in_and_wants():
    me = {"chats": [
        chat("one", isOneOnOne=True, tenantId="t-1", consumptionHorizon={"originalArrivalTime": "1793872800000"}),
        chat("group", title=" Ops ", isRead=True),
        chat("left", members=(BOB,)),
        chat("muted", isMuted=True),
        chat("deleted", isConversationDeleted=True),
        chat("old-meeting", threadType="meeting", lastMessage={"composeTime": "2026-09-01T10:00:00Z"}),
        chat("meeting", threadType="meeting"),
    ]}
    got = {c.id: c for c in conversations(me, ME, at(6))}
    assert list(got) == ["one", "group", "meeting"]
    assert (got["one"].kind, got["one"].tenant, got["one"].unread) == ("1:1", "t-1", True)
    assert got["one"].read_at == datetime.fromtimestamp(1793872800, UTC)
    assert (got["group"].kind, got["group"].title, got["group"].unread, got["group"].read_at) == ("group", "Ops", False,
                                                                                                  None)
    assert got["meeting"].last_message_at == at(5)


def test_a_meeting_chat_counts_until_it_has_been_quiet_for_meeting_days():
    me = {"chats": [chat("m", threadType="meeting")]}
    assert conversations(me, ME, at(5) + timedelta(days=MEETING_DAYS - 1))
    assert not conversations(me, ME, at(5) + timedelta(days=MEETING_DAYS + 1))


def test_messages_keep_text_oldest_first_and_mark_mine_and_mentions():
    data = {"messages": [
        raw("3", "2026-11-05T12:00:00Z", "<p>Fish &amp; chips?</p><p>At <b>12</b></p>", "RichText/Html",
            properties={"mentions": json.dumps([{"mri": ME, "mentionType": "person"}])}),
        raw("2", "2026-11-05T11:00:00Z", "mine", sender=ME),
        raw("1", "2026-11-05T10:00:00.1234567Z", "plain"),
        raw("x", content="call ended", kind="Event/Call"),
        raw("d", content="gone", properties={"deletetime": "1793872800000"}),
        raw("e", content="<p> </p>", kind="RichText/Html"),
    ]}
    got = messages("c1", data, ME)
    assert [m.id for m in got] == ["1", "2", "3"]
    first, second, third = got
    assert (first.text, first.sender_id, first.sender_name, first.mine) == ("plain", BOB, "Bob Example", False)
    assert first.sent_at == datetime(2026, 11, 5, 10, 0, 0, 123456, UTC)
    assert second.mine and not second.mentions_me
    assert third.text == "Fish & chips?\n\nAt 12" and third.mentions_me


def quote_of(author: str, inner: str = "") -> str:
    """A quoted reply's blockquote as the Teams web client writes it, quoting `author`'s message."""
    return (f'<blockquote itemscope="" itemtype="http://schema.skype.com/Reply" itemid="1700000000000">'
            f'<strong itemprop="mri" itemid="{author}">Someone</strong>'
            f'<span itemprop="time" itemid="1700000000000"></span><p itemprop="preview">Lunch?</p>{inner}'
            f'</blockquote>')


def test_a_reply_quoting_the_readers_message_is_marked_and_counts_as_to_them():
    got = messages("c1", {"messages": [
        raw("1", content=quote_of(ME) + "<p>Yes, at 12</p>", kind="RichText/Html"),
        raw("2", content=quote_of(BOB) + "<p>Sure</p>", kind="RichText/Html"),
        raw("3", content=f'<blockquote><strong itemprop="mri" itemid="{ME}">Me</strong></blockquote>',
            kind="RichText/Html"),
        raw("4", content=quote_of(BOB, quote_of(ME)) + "<p>Nested</p>", kind="RichText/Html"),
        raw("5", content=quote_of(ME), kind="Text"),
        raw("6", content=quote_of(BOB) + f'<p><span itemprop="mri" itemid="{ME}">after</span></p>',
            kind="RichText/Html"),
    ]}, ME)
    assert {m.id: m.quotes_me for m in got} == {"1": True, "2": False, "3": False, "4": True, "5": False,
                                                "6": False}
    assert got[0].text == "Someone\nLunch?\n\nYes, at 12"
    group = conv()
    assert to_me(group, got[0]) and not to_me(group, got[1])
    assert not to_me(group, replace(got[0], mine=True))


def test_messages_tolerate_a_mentions_field_that_is_not_json():
    [m] = messages("c1", {"messages": [raw("1", properties={"mentions": "{oops"})]}, ME)
    assert not m.mentions_me


def test_unread_takes_others_messages_after_the_read_position_most_recent_chat_first():
    convs = [conv("a", read_at=at(2)), conv("b"), conv("read", unread_=False), conv("caught-up", read_at=at(9))]
    msgs = [msg("a", "a1", 1), msg("a", "a3", 3), msg("a", "a4", 4, mine=True), msg("b", "b2", 2),
            msg("read", "r1", 6), msg("caught-up", "c1", 8)]
    got = unread(convs, msgs)
    assert [(u.conversation.id, [m.id for m in u.messages]) for u in got] == [("a", ["a3"]), ("b", ["b2"])]


def test_conversations_keep_the_newest_text_message_the_chat_list_names():
    last = {"id": "1700", "messageType": "RichText/Html", "from": BOB, "imDisplayName": " Bob ",
            "composeTime": "2026-11-05T10:00:00Z"}
    me = {"chats": [chat("bob", lastMessage=last), chat("mine", lastMessage={**last, "from": ME}),
                    chat("call", lastMessage={**last, "messageType": "Event/Call"}),
                    chat("deleted", lastMessage={**last, "properties": {"deletetime": "1700"}}),
                    chat("nobody", lastMessage={**last, "from": None})]}
    got = {c.id: c.last for c in conversations(me, ME, at(6))}
    assert got == {"bob": LastMessage("1700", at(5), "Bob", False), "mine": LastMessage("1700", at(5), "Bob", True),
                   "call": None, "deleted": None, "nobody": None}


def test_a_newest_message_of_an_unexpected_shape_leaves_the_rest_of_the_chat_list_readable():
    last = {"id": "1", "messageType": "Text", "from": BOB, "composeTime": "2026-11-05T10:00:00Z"}
    for odd in ({"from": 7}, {"imDisplayName": ["Bob"]}, {"properties": "x"}):
        [c] = conversations({"chats": [chat("c", lastMessage={**last, **odd})]}, ME, at(6))
        assert c.last is None
    # The chat list's own last_message_at fails on this one first, as before teams/01.
    assert last_message({**last, "composeTime": 1700}, ME) is None
    assert last_message("not an object", ME) is None


def test_newest_text_is_the_latest_of_a_chats_text_messages():
    assert newest_text([msg("c1", "2", 3, mine=True), msg("c1", "1", 2)]) == LastMessage("2", at(3), "Bob", True)
    assert newest_text([]) is None


def one(cid="c1", day=5, mine=False, unread_=False, hour=10) -> Conversation:
    """A 1:1 chat whose newest text message was sent on `day` at `hour`, and a call an hour after it."""
    last = LastMessage(f"{cid}-last", at(day, hour), "Bob", mine)
    return Conversation(cid, "1:1", "", at(day, hour) + timedelta(hours=1), None, unread_, None, last)


def test_waiting_lists_unanswered_1to1_texts_between_the_two_bounds_longest_waiting_first():
    convs = [one("new", day=9, hour=7), one("old", day=1), one("waiting", day=6), one("longer", day=4),
             one("answered", day=5, mine=True),
             Conversation("unknown", "1:1", "", at(5), None, False), replace(one("group"), kind="group")]
    got = waiting(convs, [msg("waiting", "waiting-last", 6)], at(9), timedelta(hours=4), timedelta(days=7))
    assert [(w.conversation.id, w.text) for w in got] == [("longer", ""), ("waiting", "hi")]


def test_waiting_leaves_a_chat_with_unread_messages_to_unread():
    c = one("c1", unread_=True)
    assert waiting([c], [msg("c1", "c1-last", 5)], at(9), timedelta(hours=4), timedelta(days=7)) == []
    # Unread by its flag, but nothing new to list there: it is waiting.
    assert [w.conversation.id for w in waiting([c], [], at(9), timedelta(hours=4), timedelta(days=7))] == ["c1"]


def test_to_me_is_a_1to1_chat_or_a_mention_never_my_own():
    assert to_me(conv(kind="1:1"), msg("c1", "1", 1))
    assert to_me(conv(), msg("c1", "1", 1, mentions=True))
    assert not to_me(conv(), msg("c1", "1", 1))
    assert not to_me(conv(kind="1:1"), msg("c1", "1", 1, mine=True))


def test_review_key_names_the_latest_unread_message():
    [u] = unread([conv("c1")], [msg("c1", "1", 1), msg("c1", "2", 2)])
    assert review_key(u) == "teams:c1:2"


def test_review_key_is_the_key_the_store_keeps_teams_tags_under(store):
    c = conv("19:c1@thread.v2")
    store.record_teams([c], [msg(c.id, "1700000000001", 1)])
    [u] = unread(*store.teams())
    store.record_tags([Tag(review_key(u), "me", "fyi", "", None), Tag("teams:gone:1", "me", "fyi", "", None)], at(2))
    store.prune(at(1))  # keeps every stored message, so only tags of no stored entry go
    assert set(store.tags()) == {review_key(u)}


def test_link_opens_the_chat_with_its_tenant():
    c = Conversation("19:c1@thread.v2", "group", "", None, "t 1")
    assert link(c) == "https://teams.microsoft.com/l/chat/19%3Ac1%40thread.v2/conversations?tenantId=t%201"
    assert link(Conversation("c1", "group", "", None)) == "https://teams.microsoft.com/l/chat/c1/conversations"


def test_display_title_names_the_others_by_their_latest_message():
    assert display_title(conv(title="Ops"), []) == "Ops"
    ms = [msg("c1", "1", 1, name="Ann"), msg("c1", "2", 2, name="Bob"), msg("c1", "3", 3, mine=True, name="Me")]
    assert display_title(conv(), ms) == "Bob, Ann"
    assert display_title(conv(kind="1:1"), []) == "1:1 chat"


def test_display_title_of_a_chat_with_no_stored_messages_names_the_writer_of_its_newest_text():
    assert display_title(one("c1"), []) == "Bob"
    assert display_title(one("c1", mine=True), []) == "1:1 chat"


def test_skeleton_keeps_structure_and_hides_text():
    v = {"messagetype": "RichText/Html", "content": "Hi Bob, 42!", "n": 7, "ok": True, "none": None,
         "items": [{"title": "x1"}, {"title": "y2"}], "empty": []}
    assert skeleton(v) == {"messagetype": "RichText/Html", "content": "aa aaa, 99!", "n": "int", "ok": True,
                           "none": None, "items": {"<list>": 2, "first": {"title": "a9"}}, "empty": []}


def test_skeleton_cuts_long_text_and_deep_nesting():
    assert skeleton("x" * 100) == "a" * 80 + "…"
    deep: dict = {}
    d = deep
    for _ in range(12):
        d["k"] = {}
        d = d["k"]
    s, depth = skeleton(deep), 0
    while isinstance(s, dict):
        s, depth = s["k"], depth + 1
    assert s == "dict" and depth == 9


def test_url_pattern_hides_ids_and_query_values():
    url = ("https://teams.example.com/api/chatsvc/emea/v1/users/ME/conversations/19%3Aabc%40thread.v2/messages"
           "?view=msnp24Equivalent&pageSize=200")
    assert url_pattern(url) == ("https://teams.example.com/api/chatsvc/emea/v1/users/ME/conversations/{id}/messages"
                                "?view=…&pageSize=…")
    assert url_pattern("https://example.com/api/users/12345678-aaaa-bbbb") == "https://example.com/api/users/{id}"
    assert url_pattern("https://example.com/api/v3/teams/users/me") == "https://example.com/api/v3/teams/users/me"


def test_url_pattern_names_a_kind_of_conversation_but_not_a_persons():
    base = "https://teams.example.com/api/chatsvc/emea/v1/users/ME/conversations/"
    assert url_pattern(base + "48:notifications/messages") == base + "48:notifications/messages"
    assert url_pattern(base + "48%3Anotifications/messages") == base + "48%3Anotifications/messages"
    assert url_pattern(base + "8:orgid:0000-aaaa/messages") == base + "{id}/messages"
    assert url_pattern(base + "48:calllogs9/messages") == base + "{id}/messages"
    assert url_pattern(base + "48%3anotifications/messages") == base + "48%3anotifications/messages"
    assert url_pattern(base + "8%3aorgid%3aalice/messages") == base + "{id}/messages"


@pytest.mark.parametrize("url, pattern", [
    ("https://login.microsoftonline.com/contoso.onmicrosoft.com/oauth2/v2.0/token",
     "https://login.microsoftonline.com/{id}/oauth2/v2.0/token"),
    ("https://x.example/api/mt/emea/beta/users/alice@contoso.com/properties",
     "https://x.example/api/mt/emea/beta/users/{id}/properties"),
    ("https://x.example/api/v1/devices/A1B2C3D4-AAAA-BBBB-CCCC-DDDDEEEEFFFF", "https://x.example/api/v1/devices/{id}"),
    ("https://x.example/api/v1/devices/a1b2c3d4e5f60718a1b2c3d4e5f60718", "https://x.example/api/v1/devices/{id}"),
    ("https://x.example/api/v1/", "https://x.example/api/v1/"),
])
def test_url_pattern_keeps_only_words_that_name_a_kind_of_call(url, pattern):
    assert url_pattern(url) == pattern


def test_a_recording_lists_every_write_on_any_host_and_keeps_only_chat_replies_whole():
    rec = Recording(re.compile(r"^https://teams\.example\.com/api/chatsvc/"))
    chats = "https://teams.example.com/api/chatsvc/emea/v1/users/ME/conversations/48:notifications/messages?x=1"
    for method, url in [("GET", chats), ("PUT", chats + "&y=2"), ("POST", "https://login.example.com/oauth2/token"),
                        ("OPTIONS", "https://telemetry.example.com/collect"), ("HEAD", chats)]:
        rec.request(method, url)
    rec.response("GET", chats, 200, {"authorization": "Bearer secret"}, lambda: {"messages": [{"content": "Hi"}]})
    rec.response("POST", "https://login.example.com/oauth2/token", 200, {}, lambda: {"access_token": "secret"})
    rec.response("GET", chats, 500, {}, lambda: None)
    assert rec.writes == [
        {"method": "PUT", "url": "https://teams.example.com/api/chatsvc/emea/v1/users/ME/conversations/"
                                 "48:notifications/messages?x=…&y=…"},
        {"method": "POST", "url": "https://login.example.com/oauth2/token"}]
    assert rec.calls == [
        {"method": "GET", "url": url_pattern(chats), "status": 200, "request_headers": ["authorization"],
         "body": {"messages": {"<list>": 1, "first": {"content": "aa"}}}},
        {"method": "GET", "url": url_pattern(chats), "status": 500, "request_headers": [], "body": None}]
    assert "secret" not in rec.json()
    assert json.loads(rec.json()) == {"calls": rec.calls, "writes": rec.writes}


def test_oldest_arrival_counts_every_event_not_only_text():
    page = {"messages": [raw("3", "2026-11-05T12:00:00Z"), raw("2", "2026-11-05T11:00:00Z", kind="Event/Call"),
                         raw("1", "2026-11-05T09:00:00Z", kind="ThreadActivity/AddMember")]}
    assert messages("c1", page, ME)[0].sent_at == datetime(2026, 11, 5, 12, tzinfo=UTC)
    assert oldest_arrival(page) == datetime(2026, 11, 5, 9, tzinfo=UTC)
    assert oldest_arrival({"messages": []}) is None
    assert oldest_arrival({}) is None


def test_conversations_skip_a_chat_entry_without_an_id():
    me = {"chats": [chat(), {k: v for k, v in chat(cid="x").items() if k != "id"}, "not a chat"]}
    assert [c.id for c in conversations(me, ME, at(5))] == ["19:c1@thread.v2"]


def test_a_reply_that_is_not_a_chat_list_or_a_page_is_refused():
    with pytest.raises(ValueError):
        conversations([], ME, at(5))
    with pytest.raises(ValueError):
        messages("c1", [], ME)
    assert messages("c1", {"messages": ["junk", raw("1")]}, ME)[0].id == "1"


@pytest.mark.parametrize("odd", [{"lastMessage": "x"}, {"consumptionHorizon": 5}, {"title": 3},
                                 {"lastMessage": {"composeTime": 7}}])
def test_a_chat_with_a_field_of_an_unexpected_type_is_refused_as_a_value_error(odd):
    with pytest.raises(ValueError, match="unexpected"):
        conversations({"chats": [chat(**odd)]}, ME, at(5))


@pytest.mark.parametrize("odd", [{"properties": "x"}, {"from": 3}, {"content": ["x"]}, {"imdisplayname": 1}])
def test_a_message_with_a_field_of_an_unexpected_type_is_refused_as_a_value_error(odd):
    with pytest.raises(ValueError, match="unexpected"):
        messages("c1", {"messages": [raw("1", **odd)]}, ME)


def test_a_call_with_an_arrival_time_of_an_unexpected_type_is_refused_as_a_value_error():
    # messages() skips the call before reading its time; oldest_arrival() reads it.
    page = {"messages": [raw("1"), raw("2", 1730000000000, kind="Event/Call")]}
    assert [m.id for m in messages("c1", page, ME)] == ["1"]
    with pytest.raises(ValueError, match="unexpected"):
        oldest_arrival(page)


def test_backward_link_is_the_older_page_or_empty_whatever_the_metadata_holds():
    assert backward_link({"_metadata": {"backwardLink": "https://x/older"}}) == "https://x/older"
    for odd in [{}, {"_metadata": "x"}, {"_metadata": {"backwardLink": 3}}, {"_metadata": None}]:
        assert backward_link(odd) == ""
