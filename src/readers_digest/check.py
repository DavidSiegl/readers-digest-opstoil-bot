"""`readers-digest check`: test the setup without reading mail or sending anything that costs.

Each check prints one line, `ok   WHAT` or `FAIL WHAT: WHY`. A check that
needs one before it (a LOGIN needs a password) is not run when that one
failed, so a failure shows once, where it starts.
"""

import shutil
from collections.abc import Callable, Iterator
from difflib import get_close_matches
from pathlib import Path

from readers_digest import EXIT_FAILED, EXIT_OK, imap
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
    configured folder is on the server, else the closest names there are
    suggested; with Teams enabled, what teams.commands.check checks for the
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
        yield from teams_cmds.check(db)
    if cfg.review.command is not None:
        program = cfg.review.command[0]
        yield f"review: {program}", None if which(program) else "not found on PATH"


def _account(a: Account, timeout: float, connect: Callable | None) -> Iterator[Line]:
    """The checks of one account: its password, its LOGIN, and each of its folders; IMAP waits `timeout` seconds."""
    try:
        password = imap.read_password(a.password_command)
    except SourceError as e:
        yield f"{a.name}: password_command", str(e)
        return
    yield f"{a.name}: password_command", None
    login = f"{a.name}: LOGIN as {a.user} at {a.host}"
    try:
        on_server = imap.folders(a, password, timeout, connect=connect)
    except SourceError as e:
        yield login, str(e)
        return
    yield login, None
    # INBOX is the one name IMAP matches whatever its case (RFC 3501, 5.1).
    known = {_folder_key(n) for n in on_server}
    for f in a.folders:
        if _folder_key(f.name) in known:
            yield f"{a.name}/{f.name}", None
        else:
            close = get_close_matches(f.name, on_server, n=3, cutoff=0.6)
            why = "not on the server" + (f"; did you mean {', '.join(close)}?" if close else "")
            yield f"{a.name}/{f.name}", why


def _folder_key(name: str) -> str:
    """`name` as the server tells folders apart: INBOX in any case is INBOX."""
    return "INBOX" if name.upper() == "INBOX" else name
