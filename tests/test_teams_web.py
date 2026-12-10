"""readers_digest.teams.web against a fake Playwright: the wiring of its calls, not the Teams client."""

import importlib
import json
import re
import sys
import types
from contextlib import contextmanager

import pytest
from conftest import at

import readers_digest.teams
from readers_digest.config import TeamsSettings
from readers_digest.store import Source
from readers_digest.teams import commands

CHATS = "https://teams.microsoft.com/api/chatsvc/emea/v1/users/ME/conversations/48:notifications/messages"


@pytest.fixture
def web(monkeypatch):
    """readers_digest.teams.web, imported over a stand-in for playwright.sync_api when Playwright is missing."""
    try:
        importlib.import_module("playwright.sync_api")
    except ImportError:
        fake = types.ModuleType("playwright.sync_api")
        fake.Error = type("Error", (Exception,), {})
        fake.TimeoutError = type("TimeoutError", (fake.Error,), {})
        fake.BrowserContext = fake.Page = object
        fake.sync_playwright = None
        monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
        monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)
    # Later tests must find web as it was before: missing when Playwright is, and then neither in
    # sys.modules nor as the package's `web`, which `from readers_digest.teams import web` reads.
    module = sys.modules.pop("readers_digest.teams.web", None)
    attr = getattr(readers_digest.teams, "web", None)
    yield importlib.import_module("readers_digest.teams.web")
    sys.modules.pop("readers_digest.teams.web", None)
    if hasattr(readers_digest.teams, "web"):
        delattr(readers_digest.teams, "web")
    if module is not None:
        sys.modules["readers_digest.teams.web"] = module
    if attr is not None:
        readers_digest.teams.web = attr


def failing_sync(web, store, tmp_path, monkeypatch, login, error=None) -> bool:
    """Run commands.sync with Teams last logged in at `login` and a read that raises `error`; does the failure
    it records want a login?"""
    def read(db, settings, known, before, seen):
        raise error

    monkeypatch.setattr(web, "last_login", lambda db: login)
    monkeypatch.setattr(web, "read", read)
    assert commands.sync(store, tmp_path / "state.db", TeamsSettings()) != 0
    st = store.last_runs(Source.TEAMS)
    assert st.failed
    return st.needs_login


def test_sync_marks_a_failure_for_want_of_a_login_as_wanting_one(web, store, tmp_path, monkeypatch):
    assert failing_sync(web, store, tmp_path, monkeypatch, None)
    assert failing_sync(web, store, tmp_path, monkeypatch, at(1), web.NotLoggedIn("Microsoft wants the password"))


def test_sync_records_a_profile_it_cannot_read_as_a_teams_failure(web, store, tmp_path, monkeypatch):
    def unreadable(db):
        raise PermissionError(13, "Permission denied", str(db))

    monkeypatch.setattr(web, "last_login", unreadable)
    assert commands.sync(store, tmp_path / "state.db", TeamsSettings()) != 0
    st = store.last_runs(Source.TEAMS)
    assert st.failed and not st.needs_login and st.last_error.startswith("cannot read the Teams profile: ")
    assert "Permission denied" in st.last_error


# datetime.fromtimestamp refuses each of these differently on Linux x86_64:
# ValueError (past year 9999), OSError EOVERFLOW (past what gmtime takes),
# OverflowError (past time_t).
@pytest.mark.parametrize("mtime", [4e11, 1e17, 1e19])
def test_a_login_mark_whose_time_no_datetime_holds_counts_as_no_login(web, store, tmp_path, monkeypatch, mtime):
    mark = web.profile_dir(tmp_path / "state.db") / web.LOGIN_MARK
    mark.parent.mkdir(parents=True)
    mark.write_text("x")
    # The mark's stat is faked rather than its mtime set with os.utime: ext4
    # clamps a timestamp past 2446 to that year, so on the CI agent the file
    # kept a time datetime could hold and the case went untested.
    real_stat = web.Path.stat
    monkeypatch.setattr(
        web.Path,
        "stat",
        lambda p, **kw: types.SimpleNamespace(st_mtime=mtime) if p == mark else real_stat(p, **kw),
    )
    assert web.last_login(tmp_path / "state.db") is None
    assert commands.sync(store, tmp_path / "state.db", TeamsSettings()) != 0
    assert store.last_runs(Source.TEAMS).needs_login


def test_sync_marks_any_other_failure_as_wanting_no_login(web, store, tmp_path, monkeypatch):
    assert not failing_sync(web, store, tmp_path, monkeypatch, at(1), web.TeamsError("Teams did not load"))
    assert not failing_sync(web, store, tmp_path, monkeypatch, at(1), OSError("profile locked"))


class Context:
    """A browser context that only takes event handlers, for the test to fire."""

    def __init__(self):
        self.handlers = {}

    def on(self, event, fn):
        self.handlers[event] = fn


def ns(**kw):
    return types.SimpleNamespace(**kw)


def traffic(web, ctx, settings, seen):
    # What the client does on loading: a write to the chat service the route blocks, so it never gets a
    # reply; a sign-in write that goes through; a chat-service read, whose reply is not JSON.
    for method, url in (("PUT", CHATS + "/properties"), ("POST", "https://login.microsoftonline.com/x/token"),
                        ("GET", CHATS)):
        ctx.handlers["request"](ns(method=method, url=url))
    request = ns(method="POST", headers={})
    ctx.handlers["response"](ns(url="https://login.microsoftonline.com/x/token", status=200, request=request,
                                json=lambda: {"access_token": "secret"}))

    def not_json():
        raise ValueError("not JSON")

    ctx.handlers["response"](ns(url=CHATS, status=204, request=ns(method="GET", headers={"accept": "*/*"}),
                                json=not_json))
    assert seen()
    return ns(wait_for_timeout=lambda ms: None)


def test_probe_records_every_write_and_the_chat_calls_replies(web, monkeypatch, tmp_path, capsys):
    ctx = Context()

    @contextmanager
    def browser(db, settings, headed=False):
        yield ctx

    monkeypatch.setattr(web, "browser", browser)
    monkeypatch.setattr(web, "_open", lambda c, settings, seen: traffic(web, c, settings, seen))
    db = tmp_path / "state.db"
    assert commands.profile_command("teams-probe", db, TeamsSettings()) == 0
    out = tmp_path / "teams-probe.json"
    assert capsys.readouterr().out == (f"teams-probe: 1 chat and channel calls and 2 writes recorded in {out}"
                                       " (shapes only, no content)\n")
    recorded = json.loads(out.read_text())
    assert recorded["writes"] == [{"method": "PUT", "url": CHATS + "/properties"},
                                  {"method": "POST", "url": "https://login.microsoftonline.com/x/token"}]
    assert recorded["calls"] == [{"method": "GET", "url": CHATS, "status": 204, "request_headers": ["accept"],
                                  "body": None}]
    assert "secret" not in out.read_text()


def test_the_reader_lets_only_reads_through_to_the_chat_service(web):
    done = []
    for method in ("GET", "HEAD", "OPTIONS", "PUT", "POST"):
        web._read_only(ns(request=ns(method=method), continue_=lambda m=method: done.append((m, "continue")),
                          abort=lambda m=method: done.append((m, "abort"))))
    assert done == [("GET", "continue"), ("HEAD", "continue"), ("OPTIONS", "continue"), ("PUT", "abort"),
                    ("POST", "abort")]
    assert re.match(web.CHATSVC, CHATS)


class Service:
    """A browser context whose requests get `replies` in turn, each a (status, JSON) pair or an exception to raise,
    and record their URLs."""

    def __init__(self, *replies):
        self.replies, self.urls = list(replies), []
        self.request = self

    def get(self, url, headers, timeout):
        self.urls.append(url)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        code, body = reply
        return ns(ok=code == 200, status=code, json=lambda: body)


def text(mid, sender="8:orgid:bob", kind="Text", when="2026-11-05T10:00:00Z", **kw) -> dict:
    """A message of a page of messages, as the chat service sends it."""
    return {"id": mid, "messagetype": kind, "content": "hi", "from": f"https://x/contacts/{sender}",
            "imdisplayname": "Bob", "originalarrivaltime": when, **kw}


def test_the_newest_text_message_of_a_chat_is_looked_for_in_one_short_page(web):
    from readers_digest.teams.chat import Conversation, LastMessage
    c, me = Conversation("19:a@x", "1:1", "", at(5)), "8:orgid:me"
    ctx = Service((200, {"messages": [text("10", kind="Event/Call", when="2026-11-05T11:00:00Z"),
                                      text("11", properties={"deletetime": "1"}), text("9")]}),
                  (200, {"messages": [text("12", kind="Event/Call")]}), (500, None), (200, []),
                  web.PlaywrightTimeout("Timeout 30000ms exceeded"), web.PlaywrightError("Target closed"))
    assert web._last(ctx, "https://chats", {}, c, me) == LastMessage("9", at(5), "Bob", False)
    assert ctx.urls[0].startswith("https://chats/users/ME/conversations/19%3Aa%40x/messages?") \
        and ctx.urls[0].endswith(f"&pageSize={web.LAST_PAGE_SIZE}")
    assert web._last(ctx, "https://chats", {}, c, me) is None
    with pytest.raises(web.TeamsError, match="500"):
        web._last(ctx, "https://chats", {}, c, me)
    with pytest.raises(web.TeamsError, match="not an object"):
        web._last(ctx, "https://chats", {}, c, me)
    with pytest.raises(web.TeamsError, match="did not answer: Timeout"):
        web._last(ctx, "https://chats", {}, c, me)
    # A closed browser fails the whole read, not one chat.
    with pytest.raises(web.PlaywrightError, match="Target closed"):
        web._last(ctx, "https://chats", {}, c, me)


def test_a_1to1_chats_newest_text_comes_from_this_read_then_from_before_then_from_the_chat_service(web):
    from readers_digest.teams.chat import Conversation, LastMessage, Message
    stored, now, me = LastMessage("1", at(4), "Bob", False), at(6), "8:orgid:me"
    listed = Conversation("l", "1:1", "", at(5), last=LastMessage("2", at(5), "Bob", False))
    a = Conversation("a", "1:1", "", at(5))
    ctx, skipped = Service((200, {"messages": [text("9")]}), (500, None), (200, {"messages": []})), []

    def with_last(c, fetched=(), before=None):
        return web._with_last(ctx, "https://chats", {}, c, me, now, list(fetched), before, skipped)

    # Named by the chat list, or not a 1:1 chat: as it is.
    for c in (listed, Conversation("g", "group", "", at(5))):
        assert with_last(c) is c
    # Fetched by this read: the newest of those, asked of no one.
    fetched = [Message("a", "7", at(5, 9), "8:orgid:bob", "Bob", "hi", False, False),
               Message("a", "8", at(5, 11), me, "Me", "ok", True, False)]
    assert with_last(a, fetched).last == LastMessage("8", at(5, 11), "Me", True)
    # Stored, and the chat has had no message since; or too old, or with no time, to ask about.
    assert with_last(a, before=Conversation("a", "1:1", "", at(5), last=stored)).last == stored
    assert with_last(Conversation("o", "1:1", "", now - web.timedelta(days=31))).last is None
    assert with_last(Conversation("q", "1:1", "", None)).last is None
    assert ctx.urls == []
    # A message since what was stored: asked; a failed ask keeps what was stored.
    before = Conversation("a", "1:1", "", at(4), last=stored)
    assert with_last(a, before=before).last == LastMessage("9", at(5), "Bob", False)
    assert with_last(a, before=before).last == stored
    # No text among the newest messages asked for: what was stored stays.
    assert with_last(a, before=before).last == stored
    assert skipped == ["1:1 a, its newest text message: the chat service answered 500"]


def feed_item(n, isread="false") -> dict:
    """An activity feed item: a channel mention, post id 100 + n, at the epoch plus n seconds."""
    return {"id": str(n * 1000), "properties": {"isread": isread, "activity": {
        "activityId": n, "activityType": "mention", "activitySubtype": "person",
        "sourceThreadId": "19:c@thread.tacv2", "sourceThreadType": "topic", "sourceMessageId": 100 + n,
        "sourceReplyChainId": 100, "sourceUserId": "8:orgid:ada", "sourceUserImDisplayName": "Ada",
        "messagePreview": f"preview {n}"}}}


def test_the_feed_is_read_from_mark_all_as_read_on_and_each_new_post_fetched_whole(web):
    from readers_digest.teams.channel import Activity, Channel
    me, base = "8:orgid:me", "https://chats"
    feed = f"{base}/users/ME/conversations/48%3Anotifications"
    seen = {"3": Activity("3", "mention", "19:c@thread.tacv2", "103", "100", at(1), "Ada", "stored text", "", "", "",
                          whole=True)}
    ctx = Service((200, {"properties": {"consumptionHorizonBookmark": "0;1500;0"}}),
                  (200, {"messages": [feed_item(4), feed_item(3), feed_item(2, "true"), feed_item(1)],
                         "_metadata": {"backwardLink": f"{base}/older"}}),
                  (500, None))
    skipped = []
    acts = web._activities(ctx, base, {}, me, {"19:c@thread.tacv2": Channel("Ops", "Platform", "g")}, "t", seen,
                           skipped)
    # 1 is before Mark all as read, 2 is read; 3 keeps its stored text; 4's post fails, so its preview stays.
    assert [(a.id, a.text, a.channel, a.tenant) for a in acts] == [("3", "stored text", "Ops", "t"),
                                                                    ("4", "preview 4", "Ops", "t")]
    assert ctx.urls[0] == feed
    assert ctx.urls[1].startswith(feed + "/messages?") and "startTime=1" in ctx.urls[1]
    # Page 1 reaches back past Mark all as read, so no older page is asked for.
    assert ctx.urls[2:] == [f"{base}/users/ME/conversations/19%3Ac%40thread.tacv2/messages/104"]
    assert skipped == ["the post 104 in Platform › Ops: the chat service answered 500"]


def test_a_full_page_newer_than_mark_all_as_read_is_followed_by_the_next(web, monkeypatch):
    base = "https://chats"
    monkeypatch.setattr(web, "PAGE_SIZE", 2)
    ctx = Service((200, {"properties": {"consumptionHorizonBookmark": "0;500;0"}}),
                  (200, {"messages": [feed_item(4, "true"), feed_item(3, "true")],
                         "_metadata": {"backwardLink": f"{base}/older"}}),
                  (200, {"messages": [feed_item(2, "true")], "_metadata": {"backwardLink": f"{base}/oldest"}}))
    assert web._activities(ctx, base, {}, "8:orgid:me", {}, None, {}, []) == []
    assert ctx.urls[2:] == [f"{base}/older"]


def test_a_post_whose_fetch_failed_is_fetched_again_on_the_next_read(web):
    from readers_digest.teams.channel import Activity
    base = "https://chats"
    seen = {"4": Activity("4", "mention", "19:c@thread.tacv2", "104", "100", at(1), "Ada", "preview 4", "", "", "")}
    ctx = Service((200, {}), (200, {"messages": [feed_item(4)]}), (200, text("104", content="whole post")))
    [a] = web._activities(ctx, base, {}, "8:orgid:me", {}, None, seen, [])
    assert (a.text, a.whole) == ("whole post", True)


def test_a_post_fetched_whole_replaces_the_preview(web):
    me, base = "8:orgid:me", "https://chats"
    ctx = Service((200, {}), (200, {"messages": [feed_item(4)]}), (200, text("104", content="whole post")))
    [a] = web._activities(ctx, base, {}, me, {}, None, {}, [])
    assert a.text == "whole post"


def test_a_feed_that_cannot_be_read_gives_none_and_says_why(web):
    skipped = []
    assert web._activities(Service((404, None)), "https://chats", {}, "8:orgid:me", {}, None, {}, skipped) is None
    assert web._activities(Service((200, {}), (200, {"messages": "x"})), "https://chats", {}, "8:orgid:me", {},
                           None, {}, skipped) is None
    assert skipped == ["the activity feed: the chat service answered 404",
                       "the activity feed: the activity feed's page is not a page of messages: dict"]


def test_the_token_gives_the_reader_and_the_tenant(web):
    import base64
    claims = base64.urlsafe_b64encode(json.dumps({"oid": "o", "tid": "t"}).encode()).decode().rstrip("=")
    assert web._reader(f"Bearer h.{claims}.s") == ("o", "t")
    no_tid = base64.urlsafe_b64encode(b'{"oid": "o", "tid": ""}').decode()
    assert web._reader(f"Bearer h.{no_tid}.s") == ("o", None)
    no_oid = base64.urlsafe_b64encode(b'{"tid": "t"}').decode()
    for bad in ("Bearer nodots", f"Bearer h.{no_oid}.s"):
        with pytest.raises(web.TeamsError, match="names no user"):
            web._reader(bad)


def test_after_the_web_tests_web_is_as_before():
    # Runs after the tests above, in file order: Playwright missing here means web is not importable.
    try:
        importlib.import_module("playwright.sync_api")
    except ImportError:
        assert "readers_digest.teams.web" not in sys.modules
        assert not hasattr(readers_digest.teams, "web")
