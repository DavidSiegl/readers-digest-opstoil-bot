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
    def read(db, settings, known):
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


def test_after_the_web_tests_web_is_as_before():
    # Runs after the tests above, in file order: Playwright missing here means web is not importable.
    try:
        importlib.import_module("playwright.sync_api")
    except ImportError:
        assert "readers_digest.teams.web" not in sys.modules
        assert not hasattr(readers_digest.teams, "web")
