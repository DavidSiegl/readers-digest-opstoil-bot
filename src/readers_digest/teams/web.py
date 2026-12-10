"""Teams chats, and the channel posts the activity feed names, read through a Chromium profile of the tool's own.

Needs the `teams` extra. Channels are not read one by one: only the posts
the feed says mention the reader or reply in a thread of theirs.

The profile lives next to the state db and is used for nothing but Teams:
the reader's own browser profile is never touched, and Playwright drives
this one over a pipe, with no debugging port. The reader logs in once,
headed, with whatever Microsoft asks for (`readers-digest teams-login`);
later runs reuse the profile's session headless.

Reading only: every write to the chat service is blocked (_read_only), so
nothing here posts, reacts or marks a message read. Only that service: the
client's other calls (presence, sign-in, telemetry) go through, since the
client cannot load without some of them.

A headless start may land on Microsoft's account picker, or on "Stay signed
in?". The picker is answered by clicking TeamsSettings.account, and the
question with its Yes. Anything more (a password, MFA, a federated sign-in)
stops the run with NotLoggedIn: this tool never types a password into a page.
"""

import base64
import json
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import BrowserContext, Page, sync_playwright
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from readers_digest import write_private
from readers_digest.config import TeamsSettings
from readers_digest.teams import channel, chat
from readers_digest.teams.channel import Activity
from readers_digest.teams.chat import Conversation, Message
from readers_digest.teams.shape import READS, Recording

__all__ = ["PlaywrightError", "NotLoggedIn", "TeamsError", "last_login", "login", "probe", "profile_dir", "read"]

TEAMS_URL = "https://teams.microsoft.com/v2/"
LOGIN_HOST = "login.microsoftonline.com"
# Teams' start can go through the account picker before the client loads.
OPEN_WAIT_S = 120
# A login page that is neither the picker nor "stay signed in" this long is
# asking for something only the reader can give.
LOGIN_PAGE_WAIT_S = 15
# The Yes button of Microsoft's "Stay signed in?" page, in any language.
STAY_SIGNED_IN_BUTTON = "#idSIButton9"
_STAY_SIGNED_IN = re.compile(r"stay signed in|angemeldet bleiben|rester connecté|mantener la sesión", re.IGNORECASE)
PAGE_TIMEOUT_MS = 90_000
# How long teams-login waits for the reader to log in, in the headed window.
LOGIN_WAIT_S = 600
# A conversation's messages come newest first, in pages. Beyond MAX_PAGES
# pages of unread messages, the oldest are not fetched.
PAGE_SIZE = 200
MAX_PAGES = 5
# A 1:1 chat whose newest text message is known neither from the chat list
# nor from before is asked for it if the chat has been active within this many
# days: longer than [digest] window_days is likely to be, which bounds how far
# back a chat can wait for a reply (chat.waiting). It is looked for in the
# newest LAST_PAGE_SIZE messages, of any type.
LAST_SENDER_DAYS = 30
LAST_PAGE_SIZE = 20
REQUEST_TIMEOUT_MS = 30_000
# Pages of the activity feed read, newest first; its unread items are recent ones.
FEED_PAGES = 3
# The view the client asks for, which includes the messages' properties (mentions among them).
MESSAGES_VIEW = "msnp24Equivalent|supportsMessageProperties"
# The client's list of chats and teams with their channels.
ME_LIST = "/api/v3/teams/users/me"
# How long a probe lets the client load and talk to its services.
PROBE_WAIT_S = 60
# The client's own calls that carry chats: the chat service, and the
# service for teams and their channels, on the old host and the new.
API = re.compile(r"^https://teams\.(microsoft\.com|cloud\.microsoft)/api/(chatsvc|csa)/")
# Every request to the chat service, on either host: only reads get through.
CHATSVC = re.compile(r"^https://teams\.(microsoft\.com|cloud\.microsoft)/api/chatsvc/")
# Written into the profile by a successful teams-login.
LOGIN_MARK = "readers-digest-login"


class TeamsError(Exception):
    """Teams could not be read; the message says why."""


class NotLoggedIn(TeamsError):
    """Microsoft wants the reader: run readers-digest teams-login."""


def profile_dir(db: Path) -> Path:
    """The Chromium profile of the state db at `db`, which holds the Teams session."""
    return db.parent / "teams-profile"


def last_login(db: Path) -> datetime | None:
    """When teams-login last succeeded for the state db at `db`; None if it never has.

    A login mark whose time no datetime can hold (a clock far off, a file
    restored with a bad mtime) also gives None, as a new teams-login mends
    it. Raises OSError when the profile cannot be read.
    """
    try:
        t = (profile_dir(db) / LOGIN_MARK).stat().st_mtime
    except FileNotFoundError:
        return None
    try:
        return datetime.fromtimestamp(t, UTC)
    except (ValueError, OverflowError, OSError):  # OSError: EOVERFLOW from gmtime
        return None


def chromium_installed() -> bool:
    """Whether Playwright's Chromium is installed, the full browser teams-login starts; starts no browser.

    A headless browser() starts Chromium's headless shell instead, which
    `playwright install chromium` installs with it but this does not look
    for (TODO.md). Raises PlaywrightError, or OSError, when Playwright's
    driver cannot start.
    """
    with sync_playwright() as p:
        return Path(p.chromium.executable_path).exists()


@contextmanager
def browser(db: Path, settings: TeamsSettings, headed: bool = False) -> Iterator[BrowserContext]:
    """The Teams profile of `db`, open in Chromium, closed when the block ends; writes to the chat service fail.

    The proxy is settings.proxy, else HTTPS_PROXY from the environment, else
    none. Raises PlaywrightError when Chromium cannot start (not installed:
    `playwright install chromium`).
    """
    proxy = settings.proxy or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    profile = profile_dir(db)
    profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(profile, 0o700)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(profile), headless=not headed, proxy={"server": proxy} if proxy else None,
            locale=settings.locale, timezone_id=settings.timezone,
        )
        ctx.route(CHATSVC, _read_only)
        try:
            yield ctx
        finally:
            ctx.close()


def login(db: Path, settings: TeamsSettings, wait_s: int = LOGIN_WAIT_S) -> None:
    """Open Teams headed for the reader to log in; return once the client talks to its chat service.

    Raises TeamsError if that does not happen within `wait_s` seconds.
    """
    with browser(db, settings, headed=True) as ctx:
        seen: list[str] = []
        ctx.on("response", lambda r: seen.append(r.url) if API.match(r.url) else None)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(TEAMS_URL, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
        print("Log in to Teams in the window. It closes by itself once Teams has loaded your chats.")
        for _ in range(wait_s):
            if seen:
                # Let the client finish storing its tokens in the profile.
                page.wait_for_timeout(5000)
                (profile_dir(db) / LOGIN_MARK).write_text(datetime.now(UTC).isoformat() + "\n")
                return
            page.wait_for_timeout(1000)
        raise TeamsError(f"Teams did not load any chats within {wait_s}s; nothing is stored but the profile")


def _open(ctx: BrowserContext, settings: TeamsSettings, seen: Callable[[], bool], wait_s: int = OPEN_WAIT_S) -> Page:
    """Load Teams until `seen()` says its client has called its services, getting through the login on the way.

    Raises NotLoggedIn when Microsoft asks for more than the remembered
    session, and TeamsError when the client does not load within `wait_s`.
    """
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(TEAMS_URL, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
    picked = False
    on_login = 0
    for _ in range(wait_s):
        if seen():
            return page
        host = page.url.split("/")[2] if "://" in page.url else ""
        on_login = on_login + 1 if host == LOGIN_HOST else 0
        if host == LOGIN_HOST:
            account = (page.get_by_text(re.compile(f"^{re.escape(settings.account)}$", re.IGNORECASE))
                       if settings.account else None)
            if not picked and account is not None and account.count():
                account.first.click()
                picked = True
                on_login = 0
            elif _STAY_SIGNED_IN.search(_text(page)) and page.locator(STAY_SIGNED_IN_BUTTON).count():
                page.locator(STAY_SIGNED_IN_BUTTON).click()
                on_login = 0
            elif on_login > LOGIN_PAGE_WAIT_S:
                raise NotLoggedIn("Microsoft asks for more than the remembered session (an account, a password "
                                  "or MFA): run readers-digest teams-login")
        page.wait_for_timeout(1000)
    raise TeamsError(f"Teams did not load within {wait_s}s")


def read(db: Path, settings: TeamsSettings, known: dict[str, datetime] | None = None,
         before: dict[str, Conversation] | None = None, seen: dict[str, Activity] | None = None
         ) -> tuple[list[Conversation], list[Message], list[Activity] | None, list[str]]:
    """Every chat the reader is in, the messages of the unread ones, the unread channel activities the activity
    feed names, and one line per chat (or the feed, or a post) that could not be read.

    Only conversations Teams marks unread are fetched, from the reader's
    read position on; without one, as far back as MAX_PAGES reach. `known`
    is the newest message stored per conversation: what is older is not
    fetched again, so a message edited after it was stored keeps its old
    text. `before` is the chat list as last stored, by id: a 1:1 chat's
    newest text message (Conversation.last) the chat list does not name is
    taken from there, or asked of the chat service (_with_last). The
    requests go out with the headers the client itself sent to the chat
    service (its access token among them), in the profile's own
    session.

    The activities are None when the feed could not be read (a line says
    why), not a claim that nothing is unread. Each one's post is fetched
    whole once: one in `seen`, the activities as last stored by id, keeps
    the text it has there if that is whole (Activity.whole). A post that
    cannot be fetched keeps the feed's preview, with a line saying so, and
    is tried again on the next read.

    Raises TeamsError (NotLoggedIn among them), PlaywrightError, or OSError
    when the profile directory cannot be made.
    """
    cap: dict = {}

    def on_request(q) -> None:
        if "headers" not in cap and CHATSVC.match(q.url) and "/users/ME/" in q.url and "authorization" in q.headers:
            cap["headers"] = {k: v for k, v in q.headers.items()
                              if k not in ("cookie", "referer", "user-agent") and not k.startswith(":")}
            cap["base"] = q.url.split("/users/ME/")[0]

    def on_response(r) -> None:
        if "me" not in cap and API.match(r.url) and ME_LIST in r.url and r.status == 200:
            try:
                cap["me"] = r.json()
            except (PlaywrightError, ValueError):
                pass  # a later response carries it again

    with browser(db, settings) as ctx:
        ctx.on("request", on_request)
        ctx.on("response", on_response)
        _open(ctx, settings, lambda: "headers" in cap and "me" in cap)
        oid, tenant = _reader(cap["headers"]["authorization"])
        me = chat.my_mri(oid)
        now = datetime.now(UTC)
        try:
            convs = chat.conversations(cap["me"], me, now)
        except ValueError as e:
            raise TeamsError(str(e)) from e
        convs, msgs, skipped = _fetch(ctx, cap["base"], cap["headers"], convs, me, now, known or {}, before or {})
        acts = _activities(ctx, cap["base"], cap["headers"], me, channel.channels(cap["me"]), tenant, seen or {},
                           skipped)
        return convs, msgs, acts, skipped


def _fetch(ctx: BrowserContext, base: str, headers: dict, convs: list[Conversation], me: str, now: datetime,
           known: dict[str, datetime], before: dict[str, Conversation]
           ) -> tuple[list[Conversation], list[Message], list[str]]:
    """What read() returns for `convs`, the chat list as of `now`, asked of the chat service at `base`."""
    msgs: list[Message] = []
    skipped: list[str] = []
    for c, since in _plan(convs, known):
        try:
            msgs += _messages(ctx, base, headers, c, since, me)
        except TeamsError as e:
            skipped.append(f"{c.kind} {c.title or c.id[:12]}: {e}")
    convs = [_with_last(ctx, base, headers, c, me, now, [m for m in msgs if m.conversation_id == c.id],
                        before.get(c.id), skipped) for c in convs]
    return convs, msgs, skipped


def _messages(ctx: BrowserContext, base: str, headers: dict, c: Conversation, since: datetime,
              me: str) -> list[Message]:
    url = _messages_url(base, c, PAGE_SIZE) + f"&startTime={int(since.timestamp() * 1000)}"
    out: list[Message] = []
    for _ in range(MAX_PAGES):
        page = _get(ctx, url, headers)
        try:
            out += chat.messages(c.id, page, me)
            oldest = chat.oldest_arrival(page)
        except ValueError as e:
            raise TeamsError(str(e)) from e
        older = chat.backward_link(page)
        # A full page whose oldest message is still new enough has more
        # behind it. Only links back to the same service are followed.
        if len(page.get("messages") or []) < PAGE_SIZE or oldest is None or oldest < since \
                or not older.startswith(base + "/"):
            break
        url = older
    return sorted((m for m in out if m.sent_at >= since), key=lambda m: (m.sent_at, m.id))


def _with_last(ctx: BrowserContext, base: str, headers: dict, c: Conversation, me: str, now: datetime,
               fetched: list[Message], before: Conversation | None, skipped: list[str]) -> Conversation:
    """`c`, a chat of the chat list, with its newest text message (Conversation.last) where the list did not name one.

    Only for a 1:1 chat. Taken from, in turn: `fetched`, this read's
    messages of `c`, which reach to now; `before`, the chat as last stored,
    if no message has come since (same last_message_at); the newest
    LAST_PAGE_SIZE messages asked of the chat service, if `c` was active
    within LAST_SENDER_DAYS of `now`, if they hold one. Where they hold none,
    or asking fails (added to `skipped`), what `before` knew is kept, even a
    text deleted since.
    """
    if c.last is not None or c.kind != "1:1":
        return c
    if fetched:
        return replace(c, last=chat.newest_text(fetched))
    known = before.last if before is not None else None
    unchanged = before is not None and before.last_message_at == c.last_message_at
    if (known is not None and unchanged) or c.last_message_at is None \
            or c.last_message_at <= now - timedelta(days=LAST_SENDER_DAYS):
        return replace(c, last=known)
    try:
        return replace(c, last=_last(ctx, base, headers, c, me) or known)
    except TeamsError as e:
        skipped.append(f"{c.kind} {c.title or c.id[:12]}, its newest text message: {e}")
        return replace(c, last=known)


def _last(ctx: BrowserContext, base: str, headers: dict, c: Conversation, me: str) -> chat.LastMessage | None:
    """The newest text message among the newest LAST_PAGE_SIZE messages of `c`, asked of the chat service; None if
    there is none. Raises TeamsError as _get does, or when the page has a field of an unexpected type."""
    try:
        return chat.newest_text(chat.messages(c.id, _get(ctx, _messages_url(base, c, LAST_PAGE_SIZE), headers), me))
    except ValueError as e:
        raise TeamsError(str(e)) from e


def _activities(ctx: BrowserContext, base: str, headers: dict, me: str, names: dict[str, channel.Channel],
                tenant: str | None, seen: dict[str, Activity], skipped: list[str]) -> list[Activity] | None:
    """The unread channel activities of the feed, with their posts' text, as read() describes; None, with a line in
    `skipped`, when the feed cannot be read."""
    feed = f"{base}/users/ME/conversations/{quote(channel.FEED, safe='')}"
    url = f"{feed}/messages?view={quote(MESSAGES_VIEW, safe='')}&pageSize={PAGE_SIZE}&startTime=1"
    acts: list[Activity] = []
    try:
        before = channel.read_before(_get(ctx, feed, headers))
        for _ in range(FEED_PAGES):
            page = _get(ctx, url, headers)
            acts += channel.activities(page, me, names, tenant, before)
            # A short page is the feed's last, and one reaching back past Mark
            # all as read has nothing unread behind it.
            url, oldest = chat.backward_link(page), channel.oldest(page)
            if len(page.get("messages") or []) < PAGE_SIZE or (before and oldest and oldest <= before) \
                    or not url.startswith(base + "/"):
                break
    except (TeamsError, ValueError) as e:
        skipped.append(f"the activity feed: {e}")
        return None
    return [_with_text(ctx, base, headers, a, me, seen.get(a.id), skipped) for a in acts]


def _with_text(ctx: BrowserContext, base: str, headers: dict, a: Activity, me: str, seen: Activity | None,
               skipped: list[str]) -> Activity:
    """`a` with its post's whole text (Activity.whole): `seen`'s when that is whole, else fetched; the preview,
    not whole, when the post cannot be fetched (a line in `skipped`), so the next read tries again."""
    if seen is not None and seen.whole:
        return replace(a, text=seen.text, whole=True)
    url = f"{base}/users/ME/conversations/{quote(a.channel_id, safe='')}/messages/{quote(a.message_id, safe='')}"
    try:
        m = chat.message(a.channel_id, _get(ctx, url, headers), me)
    except (AttributeError, TypeError) as e:
        skipped.append(f"the post {a.message_id} in {channel.place(a)}: an unexpected field: {e}")
        return a
    except TeamsError as e:
        skipped.append(f"the post {a.message_id} in {channel.place(a)}: {e}")
        return a
    return replace(a, text=m.text if m is not None else a.text, whole=True)


def _messages_url(base: str, c: Conversation, page_size: int) -> str:
    """The first page, newest first, of the messages of `c` on the chat service at `base`."""
    return (f"{base}/users/ME/conversations/{quote(c.id, safe='')}/messages?view={quote(MESSAGES_VIEW, safe='')}"
            f"&pageSize={page_size}")


def _get(ctx: BrowserContext, url: str, headers: dict) -> dict:
    """The JSON object the chat service answers a GET of `url` with; TeamsError if it answers anything else, or
    not within REQUEST_TIMEOUT_MS. Any other PlaywrightError (a closed browser) is raised as it is: the read
    as a whole has failed, not one chat."""
    try:
        r = ctx.request.get(url, headers=headers, timeout=REQUEST_TIMEOUT_MS)
    except PlaywrightTimeout as e:
        raise TeamsError(f"the chat service did not answer: {e}") from e
    if not r.ok:
        raise TeamsError(f"the chat service answered {r.status}")
    try:
        body = r.json()
    except (PlaywrightError, ValueError) as e:
        raise TeamsError(f"the chat service sent no JSON: {e}") from e
    if not isinstance(body, dict):
        raise TeamsError(f"the chat service sent a {type(body).__name__}, not an object")
    return body


# What "from the start" means for a conversation with no read position.
_NEVER = datetime.fromtimestamp(0, UTC)


def _plan(convs: list[Conversation], known: dict[str, datetime]) -> list[tuple[Conversation, datetime]]:
    """The conversations to fetch, each from where: the unread ones, from the read position or the newest stored."""
    return [(c, max(c.read_at or _NEVER, known.get(c.id, _NEVER))) for c in convs if c.unread]


def _read_only(route) -> None:
    # The client could mark a chat read (a PUT of its consumption horizon)
    # when it opens one; that would take away the very marker this tool
    # reads, and the tool only reads.
    if route.request.method in READS:
        route.continue_()
    else:
        route.abort()


def _reader(authorization: str) -> tuple[str, str | None]:
    """The reader's object id and their tenant (None when the token names none), from the access token's claims;
    read locally, the token is not checked here. Raises TeamsError when the token names no user."""
    try:
        payload = authorization.split()[-1].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        oid = claims["oid"]
    except (IndexError, ValueError, KeyError, TypeError) as e:
        raise TeamsError(f"the client's token names no user ({type(e).__name__})") from e
    tid = claims.get("tid")
    return oid, tid if isinstance(tid, str) and tid else None


def _text(page: Page) -> str:
    try:
        return page.evaluate("document.body ? document.body.innerText.slice(0, 2000) : ''")
    except PlaywrightError:
        return ""  # navigating; the next second looks again


def probe(db: Path, settings: TeamsSettings, out: Path, wait_s: int = PROBE_WAIT_S) -> tuple[int, int]:
    """Record in `out` the shape of the client's chat and channel calls and of every HTTP write it makes.

    For fixing the reader when Microsoft changes what Teams sends, and for
    finding what the client writes (shape.Recording says what is kept:
    never a value of a header, a query or a body). Returns how many chat
    and channel calls and how many writes it recorded; raises as read() does.
    """
    rec = Recording(API)

    def body(r) -> object:
        try:
            return r.json()
        except (PlaywrightError, ValueError):
            return None

    with browser(db, settings) as ctx:
        ctx.on("request", lambda r: rec.request(r.method, r.url))
        ctx.on("response", lambda r: rec.response(r.request.method, r.url, r.status, r.request.headers,
                                                  lambda: body(r)))
        page = _open(ctx, settings, lambda: bool(rec.calls))
        page.wait_for_timeout(wait_s * 1000)
    write_private(out, rec.json())
    return len(rec.calls), len(rec.writes)
