"""readers-digest: a daily digest of your open tickets, new mail and unread Teams chats, read without changing a thing.

Exit statuses: 0 success; 1 the run failed (a source, the config, the
notifier, the review, writing a file); 2 a usage error (argparse's own).
"""

import argparse
import importlib.util
import os
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from readers_digest import (
    ARCHIVE,
    EXIT_FAILED,
    EXIT_OK,
    __version__,
    as_json,
    failure_line,
    imap,
    lock,
    notify,
    write_private,
)
from readers_digest import check as check_
from readers_digest import config as config_
from readers_digest import review as review_
from readers_digest import unparsed as unparsed_
from readers_digest.config import Config, ConfigError
from readers_digest.digest import (
    Thread,
    clean,
    clean_text,
    collect,
    format_digest,
    md,
    previous_working_day,
    thread_tag,
)
from readers_digest.imap import SourceError
from readers_digest.store import Source, Store, Ticket, default_path
from readers_digest.teams import commands as teams_cmds

# How long a sync waits for another one (the timer's, or the window's) to end,
# or for a teams-login or teams-probe, which hold its lock too.
SYNC_WAIT_S = 10 * 60
# How long a review waits for another one: a review sends every batch to the
# model in turn, each up to [review] timeout_s.
REVIEW_WAIT_S = 30 * 60
# The window needs PyGObject. A uv tool's venv usually runs on a Python the
# distribution's python3-gi was not built for, so `gui` falls back to
# starting the window on the system's own Python (gui()).
SYSTEM_PYTHON = "/usr/bin/python3"


def main(argv: list[str] | None = None) -> int:
    """Run the command `argv` (default: sys.argv[1:]) names; returns its exit status."""
    p = argparse.ArgumentParser(prog="readers-digest", description=__doc__.splitlines()[0])
    p.add_argument("--config", type=Path, default=None, help=f"config file (default: {config_.default_path()})")
    p.add_argument("--db", type=Path, default=None, help=f"state database (default: {default_path()})")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("sync", help="read new mail (and Teams chats, if enabled) into the state db")
    s.add_argument("--rescan", action="store_true",
                   help="read every folder's last backfill_days again, cursor or not; what is stored already is"
                        " skipped")
    s.add_argument("--no-teams", action="store_true", help="skip Teams this time")

    sh = sub.add_parser("show", help="print the digest and write digest.md next to the state db")
    sh.add_argument("--all", action="store_true", help="every ticket, not only those in [digest] focus")
    sh.add_argument("--since", type=_timestamp, default=None, metavar="TS",
                    help="ISO 8601 time for the new, changed and closed sections and new mail; without a zone it is"
                         " local time (default: start of the previous working day)")
    sh.add_argument("--notify", action="store_true", help="send a desktop notification for what is new")
    sh.add_argument("--quiet", action="store_true", help="do not print the digest")
    sh.add_argument("--json", action="store_true", help="print the digest as JSON, for scripts (digest.md stays"
                                                        " Markdown)")

    rv = sub.add_parser("review", help="have [review] command tag the mail and Teams chats not reviewed yet, into"
                                       " review.md next to the state db (sends their text to that command)")
    rv.add_argument("--since", type=_timestamp, default=None, metavar="TS",
                    help="look no further back than this ISO 8601 time (default: start of the previous working"
                         " day)")
    rv.add_argument("--quiet", action="store_true", help="do not print the review")

    ml = sub.add_parser("mail", help="print one stored mail whole, with its thread's review tag and draft")
    ml.add_argument("message_id", metavar="MESSAGE-ID", help="its Message-ID, angle brackets included")
    ml.add_argument("--json", action="store_true", help="as JSON, for scripts")
    m = sub.add_parser("match", help="say which rule reads a subject and what it reads, for writing rules")
    m.add_argument("subject")
    m.add_argument("--from", dest="sender", default="", metavar="SENDER",
                   help="the sender: an address, or a whole From: value")
    mb = m.add_mutually_exclusive_group()
    mb.add_argument("--body", default="", metavar="TEXT",
                    help="the body's plain text, for rules' body patterns, which sync applies to tickets folders'"
                         " mail only")
    mb.add_argument("--body-file", type=Path, default=None, metavar="PATH",
                    help="read --body from PATH, plain text (not a whole .eml)")

    u = sub.add_parser("unparsed", help="list the unparsed mail of tickets folders, grouped by sender and the"
                                        " start of its subjects, for writing the rules it lacks")
    u.add_argument("--days", type=_days, default=None, metavar="N", help="only mail of the last N days (default: all"
                                                                       " the state db holds)")
    u.add_argument("--suggest", action="store_true", help="after each group, a [[rule]] to start from, and how many"
                                                          " of the group's subjects it matches")

    pr = sub.add_parser("prune", help="delete what has been quiet for N days from the state db, then shrink it")
    pr.add_argument("--days", type=int, required=True, metavar="N",
                    help="at least [sync] backfill_days, or sync --rescan would store it again")
    pr.add_argument("--dry-run", action="store_true", help="only say what would be deleted")

    ticket_help = "its id as the digest shows it, or TRACKER:ID where two trackers have that id"
    sn = sub.add_parser("snooze", help="leave an open ticket out of the digest, the window and the notifier until a"
                                       " date or for good; a mail that changes its state ends the snooze")
    sn.add_argument("ticket", metavar="TICKET", help=ticket_help)
    until = sn.add_mutually_exclusive_group(required=True)
    until.add_argument("--until", type=_timestamp, metavar="DATE",
                       help="ISO 8601 date or time it comes back at; without a zone it is local time")
    until.add_argument("--for-good", action="store_true", help="until its state changes or it is unsnoozed")
    un = sub.add_parser("unsnooze", help="end a ticket's snooze")
    un.add_argument("ticket", metavar="TICKET", help=ticket_help)

    g = sub.add_parser("gui", help="open the digest in a window with a tray icon (needs PyGObject, GTK 4 and"
                                   " libadwaita)")
    g.add_argument("--hidden", action="store_true", help="start in the tray, e.g. at login")
    g.add_argument("--check", action="store_true", help="only check that the window can start: exit 0 if it can")

    sub.add_parser("check", help="test the setup: the config, each account's password, login and folders, Teams,"
                                 " the review command; reads no mail")
    sub.add_parser("teams-login", help="log in to Teams in the tool's own browser profile (opens a window)")
    sub.add_parser("teams-probe", help="for development: record the shape of Teams' chat calls and every HTTP"
                                       " write the client makes, no content, into teams-probe.json next to the"
                                       " state db")

    args = p.parse_args(argv)
    if args.command == "gui":
        # The window loads the config and opens the db itself, in its own process.
        return gui(args.config, args.db, args.hidden, args.check)
    if args.command == "check":
        # check reports a config that does not load as one of its failures.
        return check_.run(args.config or config_.default_path(), args.db or default_path())
    try:
        cfg = config_.load(args.config or config_.default_path())
    except ConfigError as e:
        print(f"readers-digest: {e}", file=sys.stderr)
        return EXIT_FAILED
    if args.command == "match":
        return match(cfg, args.subject, args.sender, args.body, args.body_file)
    if args.command == "prune" and args.days < cfg.sync.backfill_days:
        p.error(f"--days must be at least [sync] backfill_days ({cfg.sync.backfill_days}): below that, sync"
                f" --rescan would store it again")
    db = args.db or default_path()
    if args.command in ("teams-login", "teams-probe"):
        # Sync's Teams part opens the same browser profile, which two Chromiums cannot share.
        return _locked("sync", SYNC_WAIT_S, lambda: teams_cmds.profile_command(args.command, db, cfg.teams))

    with Store(db, cfg.rules) as store:
        return _store_command(args, cfg, db, store)


def _store_command(args: argparse.Namespace, cfg: Config, db: Path, store: Store) -> int:
    """Run args.command, one of the commands that work on the state db at `db`, open as `store`; its exit status."""
    if args.command == "sync":
        def sync_all() -> int:
            code = sync(store, cfg, args.rescan)
            if cfg.teams.enabled and not args.no_teams:
                code = max(code, teams_cmds.sync(store, db, cfg.teams))
            store.expire_text(datetime.now(UTC) - timedelta(days=cfg.sync.retention_days))
            return code

        return _locked("sync", SYNC_WAIT_S, sync_all)
    if args.command == "show":
        return show(store, cfg, db.parent / "digest.md", args.since, not args.all, args.notify, args.quiet,
                    args.json)
    if args.command == "mail":
        return mail(store, args.message_id, args.json)
    if args.command == "review":
        # Two reviews at once would send the same mail to the model twice.
        return _locked("review", REVIEW_WAIT_S,
                       lambda: review(store, cfg, db.parent / "review.md", args.since, args.quiet))
    if args.command == "unparsed":
        return unparsed(store, args.days, args.suggest)
    if args.command == "snooze":
        return snooze(store, cfg, args.ticket, args.until)
    if args.command == "unsnooze":
        return unsnooze(store, args.ticket)
    return prune(store, args.days, args.dry_run)


def _locked(name: str, wait_s: float, run: Callable[[], int]) -> int:
    """The exit status of `run()`, run holding lock `name` (lock.path); EXIT_FAILED, not run, if it stays busy.

    Waits up to `wait_s` seconds for another run holding it, saying so on stderr.
    """
    try:
        with lock.held(lock.path(name), wait_s, lambda s: print(f"readers-digest: {name} {s}", file=sys.stderr)):
            return run()
    except lock.Busy as e:
        print(f"readers-digest: {name} {e}", file=sys.stderr)
        return EXIT_FAILED


def sync(store: Store, cfg: Config, rescan: bool = False) -> int:
    """Read every account's new mail into `store`; returns an exit status.

    With rescan, no cursor is passed, so every folder reads its last
    backfill_days again. An account or folder that fails does not stop the
    others; the failures are recorded as Source.MAIL's, for the digest's
    banner.
    """
    now = datetime.now(UTC)
    try:
        read, failures = _read_mail(store, cfg, rescan, now)
        # Every folder's gone mail is marked before any folder's mail is
        # recorded: a mail moved between two mail folders is then gone from
        # the one it left when the other's read adopts it (Store.record),
        # whichever folder or account was read first.
        for r in read:
            if r.complete_since is not None:
                store.mark_gone(r.account, r.folder, r.complete_since, [m.message_id for m in r.mails + r.flags_only])
        for r in read:
            _record_folder(store, r, cfg.sync.backfill_days)
    except Exception as e:
        # Not a source failure, so it surfaces with its traceback, but the
        # digest still learns that this sync did not happen.
        store.mark_failed(Source.MAIL, now, f"{type(e).__name__}: {e}")
        raise
    if failures:
        store.mark_failed(Source.MAIL, now, "; ".join(failures))
        for f in failures:
            print(f"readers-digest: sync failed: {f}", file=sys.stderr)
        return EXIT_FAILED
    store.mark_ok(Source.MAIL, now)
    return EXIT_OK


def _read_mail(store: Store, cfg: Config, rescan: bool,
               now: datetime) -> tuple[list[imap.FolderResult], list[str]]:
    """(What sync reads, at `now`, of each folder of each account that did not fail; a line per failure.)

    With rescan, as sync says. Raises what imap.fetch raises other than SourceError.
    """
    read, failures = [], []
    for a in cfg.accounts:
        try:
            password = imap.read_password(a.password_command)
            results = imap.fetch(a, password, {f.name: None if rescan else store.cursor(a.name, f.name)
                                               for f in a.folders}, date.today(),
                                 previous_working_day(now).date(), cfg.sync)
        except SourceError as e:
            failures.append(f"{a.name}: {e}")
            continue
        for r in results:
            if r.failure is not None:
                failures.append(f"{r.account}/{r.folder}: {r.failure}")
            else:
                read.append(r)
    return read, failures


def _record_folder(store: Store, r: imap.FolderResult, backfill_days: int) -> None:
    """Store what sync read of one folder, `r`, which did not fail, and say what it was on stdout and stderr."""
    new = store.record(r.mails, r.cursor)
    store.update_flags(r.flags_only)
    for why in r.skipped:
        print(f"readers-digest: skipped {why}", file=sys.stderr)
    how = f"backfill of {backfill_days} days" if r.backfilled else "incremental"
    print(f"{r.account}/{r.folder}: {new} new ({len(r.mails)} read, {how}, {len(r.skipped)} skipped)")


def show(store: Store, cfg: Config, out: Path, since: datetime | None, focus_only: bool, notify_: bool,
         quiet: bool, as_json_: bool = False) -> int:
    """Write the digest to `out`, print it unless `quiet` (as_json_: as as_json.digest's JSON, not Markdown), and
    with notify_ announce what is new; an exit status."""
    now = _now()
    since = since or previous_working_day(now)
    d = collect(store, cfg, since, now, focus_only)
    text = format_digest(d)
    try:
        write_private(out, text)
    except OSError as e:
        print(f"readers-digest: cannot write {out}: {e}", file=sys.stderr)
        return EXIT_FAILED
    if not quiet:
        print(as_json.dumps(as_json.digest(d)) + "\n" if as_json_ else text, end="")
    if not notify_:
        return EXIT_OK
    line, keys = notify.decide(store, cfg, since, now)
    if line is not None:
        try:
            notify.send(line)
        except notify.NotifyError as e:
            # Not marked as announced, so the next run tries again.
            print(f"readers-digest: {e}", file=sys.stderr)
            return EXIT_FAILED
    store.mark_announced(keys, now)
    return EXIT_OK


def mail(store: Store, message_id: str, as_json_: bool) -> int:
    """Print the stored mail `message_id` whole, with its thread's review tag (digest.thread_tag) and draft, as
    text or (as_json_) as as_json.mail's JSON; EXIT_FAILED, saying so on stderr, when no such mail is stored.

    Everything printed that someone else wrote is cleaned (digest.clean,
    clean_text, as_json.dumps).
    """
    found = store.thread_of(message_id)
    if found is None:
        print(f"readers-digest: no mail {clean(message_id)} in the state db", file=sys.stderr)
        return EXIT_FAILED
    m, mails = found
    gone = all(x.message_id != m.message_id for x in mails)
    # With all of its thread gone (archived after acting on it, say), the mail is tagged as a thread of its own,
    # so that the tag it was reviewed under still shows; each gone mail of the thread answers for itself.
    x = Thread(tuple(mails) or (m,))
    tag, key = thread_tag(store, x), x.key
    if as_json_:
        print(as_json.dumps(as_json.mail(m, gone, key, tag)))
        return EXIT_OK
    flags = ", ".join(f for f, on in (("answered", m.answered), ("flagged", m.flagged)) if on) or "none"
    note = as_json.text_note(m) or ""
    out = [f"From: {clean(m.sender)}", f"Date: {m.sent_at.astimezone().strftime('%Y-%m-%d %H:%M')}",
           f"Subject: {clean(m.subject)}", f"Folder: {clean(m.account)}/{clean(m.folder)}"
           + (" (gone from it)" if gone else ""), f"Message-ID: {clean(m.message_id)}", f"Flags: {flags}", "",
           clean_text(m.body_text) if m.body_text is not None else f"(text not kept: {clean(note)})", ""]
    if tag is None:
        out.append("Review: not reviewed, or a newer mail came since")
    else:
        out.append(f"Review: {clean(tag.act)}, {clean(tag.kind)}: {clean(tag.summary)}")
        out += ["", "Draft:", clean_text(tag.draft)] if tag.draft else []
    print("\n".join(out))
    return EXIT_OK


def review(store: Store, cfg: Config, out: Path, since: datetime | None, quiet: bool) -> int:
    """Review what is new, write review.md to `out` and print it unless `quiet`; an exit status.

    review.md is replaced only when some entry was answered, so the last
    review stays readable until the next one. A review the model stopped
    part way writes what it answered and exits EXIT_FAILED.
    """
    now = _now()
    since = since or previous_working_day(now)
    text, err = review_.review(store, cfg, since, now)
    if err is not None:
        print(f"readers-digest: review: {failure_line(err)}", file=sys.stderr)
    if text is None:
        if err is None:
            print(f"review: nothing new since {since.isoformat(timespec='minutes')}")
        return EXIT_FAILED if err else EXIT_OK
    try:
        write_private(out, text)
    except OSError as e:
        print(f"readers-digest: cannot write {out}: {e}", file=sys.stderr)
        return EXIT_FAILED
    if not quiet:
        print(text, end="")
    return EXIT_FAILED if err else EXIT_OK


def match(cfg: Config, subject: str, sender: str, body: str = "", body_file: Path | None = None) -> int:
    """Print what the rules read from `subject`, `sender` and `body` (or the text of `body_file`, when given).

    `body` is plain text, as sync takes from a mail's text or HTML part; it
    is cut as imap.head cuts that of a tickets folder's mail, the only mail
    whose body sync gives the rules. Returns
    EXIT_FAILED when no rule matches, or body_file cannot be read.
    """
    if body_file is not None:
        try:
            body = body_file.read_text(errors="replace")
        except OSError as e:
            print(f"readers-digest: cannot read --body-file: {e}", file=sys.stderr)
            return EXIT_FAILED
    m = cfg.rules.match(subject, sender, imap.head(body))
    if m is None:
        print("no rule matches: in a tickets folder this mail counts as unparsed, in a mail folder it is new mail")
        return EXIT_FAILED
    print(f"rule:     {m.rule}\ntracker:  {m.tracker or '(none)'}\nkind:     {m.kind}\nticket:   {m.ticket}\n"
          f"title:    {m.title}\nstate:    {m.state}\ncategory: {m.category}")
    if m.url:
        print(f"url:      {m.url}")
    if m.section:
        print(f"section:  {m.section}")
    if m.assignee:
        print(f"assignee: {m.assignee}")
    for a in m.actions:
        print(f"action:   {a.label} {a.url}")
    return EXIT_OK


# Example subjects `unparsed` prints per group.
UNPARSED_EXAMPLES = 2


def unparsed(store: Store, days: int | None, suggest: bool = False) -> int:
    """Print the unparsed mail of tickets folders as unparsed.group groups it, of the last `days` days or all.

    With `suggest`, each group is followed by the rule unparsed.rule_for makes for it.
    """
    since = None if days is None else _now() - timedelta(days=days)
    groups = unparsed_.group(store.unparsed_mail(since))
    if groups:
        print(unparsed_.format_groups(groups, UNPARSED_EXAMPLES, suggest), end="")
    else:
        print("no unparsed mail" + ("" if days is None else f" in the last {days} day{'s' if days != 1 else ''}"))
    return EXIT_OK


def snooze(store: Store, cfg: Config, name: str, until: datetime | None) -> int:
    """Snooze the open ticket `name` names (see _ticket_named) until `until`, None for good; an exit status.

    EXIT_FAILED when `name` names no one ticket, the ticket is closed (the
    digest lists closed tickets snoozed or not), or `until` is not in the future.
    """
    if until is not None and until <= _now():
        print(f"readers-digest: --until {until.isoformat(timespec='minutes')} is not in the future", file=sys.stderr)
        return EXIT_FAILED
    t = _ticket_named(store, name)
    if t is None:
        return EXIT_FAILED
    if cfg.digest.is_closed(t.state):
        print(f"readers-digest: {_name(t)} is closed; only an open ticket can be snoozed", file=sys.stderr)
        return EXIT_FAILED
    store.snooze(t, until)
    when = "for good" if until is None else f"until {until.astimezone().strftime('%Y-%m-%d %H:%M')}"
    print(f"snoozed {_name(t)} {when}, or until a mail changes its state")
    return EXIT_OK


def unsnooze(store: Store, name: str) -> int:
    """End the snooze of the ticket `name` names (see _ticket_named); EXIT_FAILED when it names no one ticket."""
    t = _ticket_named(store, name)
    if t is None:
        return EXIT_FAILED
    print(f"unsnoozed {_name(t)}" if store.unsnooze(t) else f"{_name(t)} was not snoozed")
    return EXIT_OK


def _ticket_named(store: Store, name: str) -> Ticket | None:
    """The stored ticket whose id is `name`, or whose tracker and id are `name` as TRACKER:ID.

    The id may also be given as the digest prints it, Markdown escaped (digest.md).

    None, having said why on stderr, when no ticket or several do: several
    are listed as TRACKER:ID, for the reader to name one.
    """
    found = [t for t in store.tickets() if name in (t.id, md(t.id), f"{t.tracker}:{t.id}", f"{t.tracker}:{md(t.id)}")]
    if len(found) == 1:
        return found[0]
    if found:
        print(f"readers-digest: {name} names {len(found)} tickets; name one of"
              f" {', '.join(f'{t.tracker}:{t.id}' for t in found)}", file=sys.stderr)
    else:
        print(f"readers-digest: no ticket {name} in the state db", file=sys.stderr)
    return None


def _name(t: Ticket) -> str:
    """`t` as the reader names it: its id, with its tracker before it when it has one."""
    return f"{t.tracker}:{t.id}" if t.tracker else t.id


def prune(store: Store, days: int, dry_run: bool) -> int:
    """Delete what has been quiet for `days` days (Store.prune), then shrink the file; an exit status."""
    r = store.prune(_now() - timedelta(days=days), dry_run)
    verb = "would delete" if dry_run else "deleted"
    print(f"prune: {verb} {r.tickets} tickets and {r.messages} messages quiet for {days} days or more")
    if not dry_run:
        store.con.execute("VACUUM")
    return EXIT_OK


def gui(config: Path | None, db: Path | None, hidden: bool = False, check: bool = False,
        execve: Callable | None = None) -> int:
    """Run the window: in this process if it can load PyGObject, else on the system Python, replacing this one.

    The window runs this CLI, on this Python (`python -m readers_digest`), for sync and review;
    run from a zip archive, this puts the archive on PYTHONPATH, in os.environ, for them to find it.
    `check` only loads what the window needs, and the config, and exits.
    """
    if ARCHIVE is not None:
        os.environ["PYTHONPATH"] = _with_path(ARCHIVE)
    argv = ["--cli-python", sys.executable]
    argv += ["--config", str(config)] if config else []
    argv += ["--db", str(db)] if db else []
    argv += ["--hidden"] if hidden else []
    argv += ["--check"] if check else []
    if importlib.util.find_spec("gi") is not None:
        from readers_digest.gui.window import main as window
        return window(argv)
    try:
        path = _with_path(ARCHIVE or _gui_path())
        (execve or os.execve)(SYSTEM_PYTHON, [SYSTEM_PYTHON, "-m", "readers_digest.gui", *argv],
                              {**os.environ, "PYTHONPATH": path})
    except OSError as e:
        print(f"readers-digest: cannot start the window with {SYSTEM_PYTHON}: {e}", file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK  # only reached when execve is a test double


def _with_path(entry: Path) -> str:
    """PYTHONPATH with `entry` first, and only there, so that each restart through gui leaves it as long."""
    rest = [x for x in os.environ.get("PYTHONPATH", "").split(os.pathsep) if x and x != str(entry)]
    return os.pathsep.join([str(entry), *rest])


def _gui_path() -> Path:
    """A directory that holds only a link to this package, for the system Python's path.

    The package's own parent is the tool's site-packages, whose compiled
    modules are built for the tool's Python, not the system's. The link
    names the package's directory, which a reinstall replaces in place, so
    a running window finds the new version there.
    """
    d = default_path().parent / "gui-path"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    link, target = d / "readers_digest", Path(__file__).resolve().parent
    if not (link.is_symlink() and link.resolve() == target):
        tmp = d / "readers_digest.tmp"
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(target, target_is_directory=True)
        os.replace(tmp, link)
    return d


def _now() -> datetime:
    return datetime.now().astimezone()


def _days(s: str) -> int:
    try:
        n = int(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number of days: {s!r}") from None
    if n < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, not {n}")
    return n


def _timestamp(s: str) -> datetime:
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an ISO 8601 timestamp: {s!r}") from None
    return dt if dt.tzinfo else dt.astimezone()
