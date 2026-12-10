"""The commands that drive the Teams web client: sync's Teams part, teams-login and teams-probe.

web, which imports Playwright, is imported only when one of them runs, so
every other command starts without it and works without the `teams` extra.
"""

import sys
from datetime import UTC, datetime
from pathlib import Path

from readers_digest import EXIT_FAILED, EXIT_OK, failure_line
from readers_digest.config import TeamsSettings
from readers_digest.store import Source, Store

# Why a Teams command cannot run without the `teams` extra; check says it too.
NO_EXTRA = "Playwright is not installed: install the `teams` extra, then run `playwright install chromium`"


def sync(store: Store, db: Path, settings: TeamsSettings) -> int:
    """Read the Teams chat list, unread messages and unread channel activities into `store`; returns an exit status.

    `db` is the state db's path: the Teams browser profile lives next to
    it. A failure is recorded as Source.TEAMS's, for the digest's banner,
    marked as wanting a login when teams-login would mend it, and printed
    to stderr. A chat, the activity feed or a post that could not be read
    is not a failure: a line on stderr says what was skipped, and when it is
    the feed, the activities stored before stay.
    """
    now = datetime.now(UTC)

    def failed(why: str, error_wants_login: bool = False) -> int:
        store.mark_failed(Source.TEAMS, now, why, error_wants_login)
        print(f"readers-digest: teams: {why}", file=sys.stderr)
        return EXIT_FAILED

    try:
        from readers_digest.teams import web
    except ImportError:
        return failed(NO_EXTRA)
    try:
        login_at = web.last_login(db)
    except OSError as e:
        return failed(f"cannot read the Teams profile: {failure_line(e)}")
    if login_at is None:
        return failed("no usable Teams login: run readers-digest teams-login", error_wants_login=True)
    try:
        stored, _ = store.teams()
        convs, msgs, acts, skipped = web.read(db, settings, store.teams_latest(), {c.id: c for c in stored},
                                              {a.id: a for a in store.teams_activities()})
    except web.NotLoggedIn as e:
        return failed(failure_line(e), error_wants_login=True)
    except (web.TeamsError, web.PlaywrightError, OSError) as e:  # OSError: the profile directory
        return failed(failure_line(e))
    new = store.record_teams(convs, msgs)
    if acts is not None:
        store.record_activities(acts)
    store.mark_ok(Source.TEAMS, now)
    for why in skipped:
        print(f"readers-digest: teams: skipped {why}", file=sys.stderr)
    print(f"teams: {len(convs)} chats, {sum(c.unread for c in convs)} unread, {new} new messages ({len(msgs)} read)"
          + (f", {len(acts)} unread in channels" if acts is not None else "")
          + (f", {len(skipped)} skipped" if skipped else ""))
    return EXIT_OK


def profile_command(command: str, db: Path, settings: TeamsSettings) -> int:
    """Run teams-login or teams-probe on the Teams profile next to `db`; returns an exit status.

    Neither touches the state db. teams-probe writes teams-probe.json next to it.
    """
    try:
        from readers_digest.teams import web
    except ImportError:
        print(f"readers-digest: {command}: {NO_EXTRA}", file=sys.stderr)
        return EXIT_FAILED
    try:
        if command == "teams-login":
            web.login(db, settings)
            print(f"teams-login: logged in; the session is kept in {web.profile_dir(db)}")
        else:
            out = db.parent / "teams-probe.json"
            calls, writes = web.probe(db, settings, out)
            print(f"teams-probe: {calls} chat and channel calls and {writes} writes recorded in {out}"
                  " (shapes only, no content)")
    except (web.TeamsError, web.PlaywrightError, OSError) as e:  # OSError: the profile, teams-probe.json
        print(f"readers-digest: {command}: {failure_line(e)}", file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK
