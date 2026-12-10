"""`readers-digest check`: test the setup without reading mail or sending anything that costs.

Each check prints one line, `ok   WHAT` or `FAIL WHAT: WHY`. A check that
needs one before it (a LOGIN needs a password) is not run when that one
failed, so a failure shows once, where it starts.
"""

import shutil
from collections.abc import Callable, Iterator
from difflib import get_close_matches
from pathlib import Path

from readers_digest import EXIT_FAILED, EXIT_OK, failure_line, imap
from readers_digest import config as config_
from readers_digest.config import Account, ConfigError
from readers_digest.imap import SourceError
from readers_digest.teams import commands as teams_cmds

# One check's line: what was checked, and why it failed, or None if it passed.
Line = tuple[str, str | None]


def run(
    config_path: Path,
    db: Path,
    *,
    out: Callable[[str], object] = print,
    which: Callable[[str], str | None] = shutil.which,
    connect: Callable | None = None,
) -> int:
    """Check the config at `config_path` and everything it names; EXIT_OK if every check passed, else EXIT_FAILED.

    Checks: the config loads; per account, its password_command prints a
    password (never shown), LOGIN takes it (once, never retried), and each
    configured folder opens (EXAMINE), else, for a name LIST does not
    show, the closest names it does are suggested; with Teams enabled, the
    `teams` extra, Chromium, and that teams-login has succeeded for the
    state db at `db`; the program of [review] command is on PATH (it is not
    run). Reads no mail and writes nothing. Each line goes to `out`.
    `which` stands in for shutil.which and `connect` for opening an IMAP
    connection (imap.session), in tests.
    """
    failed = False
    for what, why in _lines(config_path, db, which, connect):
        out(f"ok   {what}" if why is None else f"FAIL {what}: {why}")
        failed = failed or why is not None
    return EXIT_FAILED if failed else EXIT_OK


def _lines(config_path: Path, db: Path, which: Callable[[str], str | None], connect: Callable | None) -> Iterator[Line]:
    """run's checks in order, each yielded as soon as it is done."""
    try:
        cfg = config_.load(config_path)
    except ConfigError as e:
        yield f"config {config_path}", str(e)
        return
    yield f"config {config_path}", None
    for a in cfg.accounts:
        yield from _account(a, cfg.sync.timeout_s, connect)
    if cfg.teams.enabled:
        yield from _teams(db)
    if cfg.review.command is not None:
        program = cfg.review.command[0]
        yield f"review: {program}", None if which(program) else "not found on PATH"


def _account(a: Account, timeout: float, connect: Callable | None) -> Iterator[Line]:
    """The checks of one account: its password, its LOGIN, and each of its folders; IMAP waits `timeout` seconds."""
    password_line, login_line = f"{a.name}: password_command", f"{a.name}: LOGIN as {a.user} at {a.host}"
    try:
        password = imap.read_password(a.password_command)
        found = imap.survey(a, password, timeout, connect=connect)
    except SourceError as e:
        # A password LOGIN cannot send fails there too, not only one the command cannot print.
        if e.component == "password":
            yield password_line, str(e)
        else:
            yield from [(password_line, None), (login_line, str(e))]
        return
    yield from [(password_line, None), (login_line, None)]
    for f in a.folders:
        why = found.refused.get(f.name)
        # A refused name that LIST shows is spelled right, so only an unlisted one gets suggestions.
        if why is not None and f.name not in found.listed:
            close = get_close_matches(f.name, list(dict.fromkeys(found.listed)), n=3, cutoff=0.6)
            why += f"; did you mean {', '.join(close)}?" if close else ""
        yield f"{a.name}/{f.name}", why


def _teams(db: Path) -> Iterator[Line]:
    """The Teams checks for the state db at `db`: the `teams` extra, Chromium, and teams-login. Starts no browser."""
    try:
        from readers_digest.teams import web
    except ImportError:
        yield "teams: Playwright", teams_cmds.NO_EXTRA
        return
    yield "teams: Playwright", None
    try:
        installed = web.chromium_installed()
    except (web.PlaywrightError, OSError) as e:
        yield "teams: Chromium", failure_line(e)
        return
    if not installed:
        yield "teams: Chromium", "not installed: run `playwright install chromium`"
        return
    yield "teams: Chromium", None
    try:
        login = web.last_login(db)
    except OSError as e:  # the profile cannot be read
        yield "teams: login", failure_line(e)
        return
    if login is None:
        yield "teams: login", "no usable Teams login: run readers-digest teams-login"
    else:
        yield f"teams: login, last on {login.astimezone():%Y-%m-%d %H:%M}", None
