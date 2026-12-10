import importlib.util
import json
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import ALERT_RULE, CONFIG, at, mail, mail_key, make_config, tag_thread, thread, with_assignee
from test_imap import PASSWORD, USER, FakeIMAP, FakeServer

from readers_digest import check, cli
from readers_digest.store import Store


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A config file holding CONFIG, and every XDG directory and HOME inside tmp_path."""
    for var in ("HOME", "XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "XDG_CACHE_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var.lower()))
    path = tmp_path / "config.toml"
    path.write_text(CONFIG)
    return tmp_path


def main(home, *argv):
    return cli.main(["--config", str(home / "config.toml"), "--db", str(home / "db" / "state.db"), *argv])


def test_match_exits_0_and_says_what_a_rule_reads(home, capsys):
    assert main(home, "match", "[OPS-7] Disk full is now Open") == 0
    out = capsys.readouterr().out
    assert "rule:     update" in out and "state:    Open" in out
    assert "url:      https://tracker.example.com/OPS-7" in out and "section:" not in out and "assignee:" not in out
    assert "action:" not in out


def test_match_says_whom_the_body_names_as_assignee(home, capsys):
    (home / "config.toml").write_text(with_assignee())
    assert main(home, "match", "[OPS-7] Disk full", "--body", "Assignee: Kim Doe") == 0
    assert "assignee: Kim Doe" in capsys.readouterr().out


def test_match_says_which_section_a_rule_lists_its_tickets_in(home, capsys):
    with open(home / "config.toml", "a") as f:
        f.write(ALERT_RULE)
    assert main(home, "match", "[FIRING:1] HighCPU") == 0
    assert "section:  Alerts" in capsys.readouterr().out


def test_match_lists_the_actions_a_rule_fills_in(home, capsys):
    with open(home / "config.toml", "a") as f:
        f.write("[[rule]]\nname = \"rt\"\nsubject = '^RT #(?P<ticket>\\d+)'\n[rule.actions]\n"
                "Take = \"https://rt.example/{ticket}?Action=Take\"\n")
    assert main(home, "match", "RT #5") == 0
    assert "action:   Take https://rt.example/5?Action=Take" in capsys.readouterr().out


def test_match_exits_1_when_no_rule_reads_the_subject(home, capsys):
    assert main(home, "match", "Lunch on Friday?") == 1
    assert capsys.readouterr().out.startswith("no rule matches")


def test_unparsed_prints_groups_largest_first_with_two_examples(home, cfg, capsys):
    now = datetime.now(UTC)
    with Store(home / "db" / "state.db", cfg.rules) as s:
        s.record([mail(f"Incident INC-{i}: printer", now - timedelta(days=i), sender="desk@x.example")
                  for i in range(1, 4)] + [mail("Weekly report", now - timedelta(days=9))])
    assert main(home, "unparsed") == 0
    assert capsys.readouterr().out == (
        "desk@x.example: 3 mails\n"
        "  3  Incident\n"
        "       Incident INC-1: printer\n"
        "       Incident INC-2: printer\n"
        "t@example.com: 1 mail\n"
        "  1  Weekly report\n"
        "       Weekly report\n")
    assert main(home, "unparsed", "--days", "5") == 0
    assert "Weekly" not in capsys.readouterr().out
    assert main(home, "unparsed", "--days", "1") == 0
    assert capsys.readouterr().out == "no unparsed mail in the last 1 day\n"
    for days in ("0", "-3", "x"):
        with pytest.raises(SystemExit):
            main(home, "unparsed", "--days", days)


def test_unparsed_suggest_prints_each_group_s_rule_under_it(home, cfg, capsys):
    with Store(home / "db" / "state.db", cfg.rules) as s:
        s.record([mail(f"Incident INC-{i}: printer", datetime.now(UTC), sender="desk@x.example") for i in (1, 2)])
    assert main(home, "unparsed", "--suggest") == 0
    out = capsys.readouterr().out
    assert "       # matches 2 of 2\n       [[rule]]\n       name = 'suggested-1'\n" in out
    assert "       sender = '^desk@x\\.example$'\n" in out


def test_a_missing_config_exits_1(home, capsys):
    assert cli.main(["--config", str(home / "nope.toml"), "match", "x"]) == 1
    assert "no such file" in capsys.readouterr().err


def test_show_writes_digest_md_owner_only(home, capsys):
    assert main(home, "show", "--quiet") == 0
    digest = home / "db" / "digest.md"
    assert os.stat(digest).st_mode & 0o777 == 0o600
    assert digest.read_text().startswith("# Tickets in focus, ")
    assert capsys.readouterr().out == ""


def test_prune_dry_run_counts_and_keeps(home, cfg, capsys):
    db = home / "db" / "state.db"
    with Store(db, cfg.rules) as s:
        s.record([mail("[OPS-1] long ago", at(1, month=1))])
    assert main(home, "prune", "--days", "30", "--dry-run") == 0
    assert capsys.readouterr().out == "prune: would delete 1 tickets and 1 messages quiet for 30 days or more\n"
    with Store(db, cfg.rules) as s:
        assert [t.id for t in s.tickets()] == ["OPS-1"]


def test_prune_refuses_fewer_days_than_backfill(home):
    with pytest.raises(SystemExit) as e:
        main(home, "prune", "--days", "3")
    assert e.value.code == 2


def test_gui_without_gi_execs_the_system_python(home, monkeypatch):
    find_spec = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None if name == "gi" else find_spec(name, *a))
    calls = []
    monkeypatch.setattr(os, "execve", lambda path, argv, env: calls.append((path, argv, env)))
    assert main(home, "gui", "--hidden") == 0
    [(path, argv, env)] = calls
    assert path == "/usr/bin/python3"
    assert argv[:3] == ["/usr/bin/python3", "-m", "readers_digest.gui"]
    assert argv[-1] == "--hidden" and str(home / "config.toml") in argv
    gui_path = env["PYTHONPATH"].split(os.pathsep)[0]
    assert gui_path.startswith(str(home)) and os.path.islink(os.path.join(gui_path, "readers_digest"))


def test_gui_from_a_zip_archive_puts_the_archive_on_the_path(home, monkeypatch, tmp_path):
    """From a .pyz, `python -m readers_digest` (the window's sync and review) finds the package only there."""
    pyz = tmp_path / "readers-digest.pyz"
    monkeypatch.setattr(cli, "ARCHIVE", pyz)
    monkeypatch.setenv("PYTHONPATH", "/elsewhere")
    find_spec = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None if name == "gi" else find_spec(name, *a))
    calls = []
    monkeypatch.setattr(os, "execve", lambda path, argv, env: calls.append(env))
    assert main(home, "gui") == 0
    assert main(home, "gui") == 0  # as a restart does, with the PYTHONPATH the first set
    assert [env["PYTHONPATH"] for env in calls] == [f"{pyz}{os.pathsep}/elsewhere"] * 2
    assert os.environ["PYTHONPATH"] == calls[0]["PYTHONPATH"]


def test_gui_check_is_passed_to_the_window(home, monkeypatch):
    find_spec = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None if name == "gi" else find_spec(name, *a))
    calls = []
    monkeypatch.setattr(os, "execve", lambda path, argv, env: calls.append(argv))
    assert main(home, "gui", "--check") == 0
    [argv] = calls
    assert argv[-1] == "--check"


def test_review_waits_for_another_review_and_gives_up_without_sending(home, capsys, monkeypatch):
    """Two reviews at once would send the same mail text to the model twice."""
    from readers_digest import lock, review

    monkeypatch.setattr(cli, "REVIEW_WAIT_S", 0)
    sent = []
    monkeypatch.setattr(review, "review", lambda *a, **k: sent.append(a) or (None, None))
    with lock.held(lock.path("review"), 0, lambda s: None):
        assert main(home, "review", "--quiet") == 1
    assert sent == []
    assert "review still in use" in capsys.readouterr().err


def test_a_review_that_stopped_part_way_writes_what_it_got_and_exits_1(home, capsys, monkeypatch):
    from readers_digest import review

    monkeypatch.setattr(review, "review", lambda *a, **k: ("# Review, partial\n", review.ReviewError("quota")))
    assert main(home, "review", "--quiet") == 1
    assert (home / "db" / "review.md").read_text() == "# Review, partial\n"
    assert "review: quota" in capsys.readouterr().err


def test_a_sync_that_finds_the_lock_busy_touches_nothing(home, capsys, monkeypatch):
    from readers_digest import lock

    monkeypatch.setattr(cli, "SYNC_WAIT_S", 0)
    expired = []
    monkeypatch.setattr(Store, "expire_text", lambda self, before: expired.append(before) or 0)
    monkeypatch.setattr(cli, "sync", lambda *a, **k: pytest.fail("sync ran without the lock"))
    with lock.held(lock.path("sync"), 0, lambda s: None):
        assert main(home, "sync") == 1
    assert expired == []
    assert "nothing done" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["teams-login", "teams-probe"])
def test_a_teams_profile_command_waits_for_a_sync_and_gives_up_without_opening_the_profile(home, capsys, monkeypatch,
                                                                                          command):
    """Sync's Teams part opens the same browser profile, which two Chromiums cannot share."""
    from readers_digest import lock
    from readers_digest.teams import commands

    monkeypatch.setattr(cli, "SYNC_WAIT_S", 0)
    monkeypatch.setattr(commands, "profile_command", lambda *a: pytest.fail("the profile opened during a sync"))
    with lock.held(lock.path("sync"), 0, lambda s: None):
        assert main(home, command) == 1
    assert "sync still in use" in capsys.readouterr().err


def test_a_sync_that_gets_the_lock_expires_text_older_than_retention_days(home, monkeypatch):
    with (home / "config.toml").open("a") as f:
        f.write("\n[sync]\nretention_days = 3\n")
    expired = []
    monkeypatch.setattr(Store, "expire_text", lambda self, before: expired.append(before) or 0)
    monkeypatch.setattr(cli, "sync", lambda *a, **k: 0)
    start = datetime.now(UTC)
    assert main(home, "sync", "--no-teams") == 0
    retention = timedelta(days=3)
    assert len(expired) == 1 and start - retention <= expired[0] <= datetime.now(UTC) - retention


def test_a_browser_driver_error_says_it_came_from_the_browser():
    from readers_digest import failure_line

    PlaywrightError = type("Error", (Exception,), {"__module__": "playwright._impl._errors"})
    assert failure_line(PlaywrightError("Target closed\ncall log: ...")) == "browser: Target closed"
    assert failure_line(OSError("disk full")) == "disk full"


def test_sync_stores_the_folders_it_read_and_reports_the_one_it_could_not(store, cfg, monkeypatch, capsys):
    from readers_digest import imap
    from readers_digest.store import Cursor, Source

    old = mail("Earlier", at(1), "<e@x>", folder="INBOX")
    store.record([old])
    ok = imap.FolderResult("work", "INBOX", [mail("Hi", at(3), folder="INBOX")], Cursor("work", "INBOX", 7, 1), False,
                           flags_only=[replace(old, answered=True)])
    bad = imap.FolderResult("work", "Tickets", [], None, False, failure="IMAP: EXAMINE Tickets: NO gone")
    monkeypatch.setattr(imap, "read_password", lambda c: "pw")
    monkeypatch.setattr(imap, "fetch", lambda *a, **k: [bad, ok])
    assert cli.sync(store, cfg) == 1
    assert store.cursor("work", "INBOX") == Cursor("work", "INBOX", 7, 1)
    assert [m.answered for m in store.mail(at(1)) if m.message_id == "<e@x>"] == [True]
    assert "work/Tickets: IMAP: EXAMINE Tickets: NO gone" in store.last_runs(Source.MAIL).last_error
    assert "work/Tickets" in capsys.readouterr().err


def test_sync_marks_gone_the_mail_a_mail_folder_no_longer_holds(store, cfg, monkeypatch):
    from readers_digest import imap

    there, flags, deleted = (mail(s, at(3), f"<{s}@x>", folder="INBOX") for s in ("there", "flags", "deleted"))
    store.record([there, flags, deleted])
    read = imap.FolderResult("work", "INBOX", [there], None, False, flags_only=[flags], complete_since=at(2))
    monkeypatch.setattr(imap, "read_password", lambda c: "pw")
    monkeypatch.setattr(imap, "fetch", lambda *a, **k: [read])
    assert cli.sync(store, cfg) == 0
    assert {m.message_id for m in store.mail(at(1))} == {"<there@x>", "<flags@x>"}


def test_sync_keeps_listing_a_mail_moved_to_a_mail_folder_read_before_the_one_it_left(store, cfg, monkeypatch):
    from readers_digest import imap

    moved = mail("moved", at(3), "<moved@x>", folder="INBOX")
    store.record([moved])
    later = imap.FolderResult("work", "Later", [replace(moved, folder="Later")], None, False, complete_since=at(2))
    inbox = imap.FolderResult("work", "INBOX", [], None, False, complete_since=at(2))
    monkeypatch.setattr(imap, "read_password", lambda c: "pw")
    monkeypatch.setattr(imap, "fetch", lambda *a, **k: [later, inbox])
    assert cli.sync(store, cfg) == 0
    assert [(m.message_id, m.folder) for m in store.mail(at(1))] == [("<moved@x>", "Later")]


def test_sync_reads_flags_since_the_previous_working_day(store, cfg, monkeypatch):
    from readers_digest import imap

    calls = []
    monkeypatch.setattr(imap, "read_password", lambda c: "pw")
    monkeypatch.setattr(imap, "fetch", lambda a, pw, cursors, today, flags_since, s: calls.append((today, flags_since))
                        or [])
    assert cli.sync(store, cfg) == 0
    [(today, flags_since)] = calls
    between = [flags_since + timedelta(days=n) for n in range(1, (today - flags_since).days)]
    assert flags_since < today and flags_since.weekday() < 5 and all(d.weekday() >= 5 for d in between)


def test_write_private_replaces_the_file_owner_only_even_under_an_open_umask(tmp_path):
    from readers_digest import write_private

    old = os.umask(0)
    try:
        path = tmp_path / "out.json"
        write_private(path, "one")
        write_private(path, "two")
    finally:
        os.umask(old)
    assert path.read_text() == "two" and os.stat(path).st_mode & 0o777 == 0o600
    assert list(tmp_path.iterdir()) == [path]


def test_a_zip_archive_runs_the_cli_and_knows_it_is_one(home, tmp_path):
    """The .pyz the release ships, run by `python readers-digest.pyz`: laid out as scripts/package lays
    it out, but from the source tree, not the wheel, so without its metadata."""
    import shutil
    import subprocess
    import sys
    import zipapp

    stage = tmp_path / "stage"
    package = Path(cli.__file__).parent
    shutil.copytree(package, stage / "readers_digest", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(package / "__main__.py", stage)
    pyz = tmp_path / "readers-digest.pyz"
    zipapp.create_archive(stage, pyz)
    env = {**os.environ, "PYTHONPATH": ""}
    argv = [sys.executable, pyz, "--config", home / "config.toml", "match", "[OPS-7] Disk full is now Open"]
    run = subprocess.run(argv, capture_output=True, text=True, env=env, cwd=tmp_path)
    assert run.returncode == 0, run.stderr
    assert "rule:     update" in run.stdout
    run = subprocess.run([sys.executable, pyz, "--config", tmp_path / "missing.toml", "show"],
                         capture_output=True, text=True, env=env, cwd=tmp_path)
    assert run.returncode == 1 and "missing.toml" in run.stderr
    # Through a link, as an install may name the current version: the link is what gets replaced.
    (tmp_path / "current.pyz").symlink_to(pyz)
    env["PYTHONPATH"] = "current.pyz"
    run = subprocess.run([sys.executable, "-c", "import readers_digest; print(readers_digest.ARCHIVE)"],
                         capture_output=True, text=True, env=env, cwd=tmp_path)
    assert run.stdout.strip() == str(tmp_path / "current.pyz"), run.stderr


BODY_RULE = """
[[rule]]
name = "jira"
subject = '^\\[JIRA\\] \\((?P<ticket>[A-Z]+-\\d+)\\) (?P<title>.+)$'
body = '(?m)^Status: (?P<state>.+)$'
"""


def test_match_reads_a_body_given_inline_or_from_a_file(home, capsys):
    with open(home / "config.toml", "a") as f:
        f.write(BODY_RULE)
    assert main(home, "match", "[JIRA] (OPS-7) Disk full", "--body", "Hi\r\nStatus: Done\r\n") == 0
    assert "state:    Done" in capsys.readouterr().out
    (home / "body.txt").write_text("Status: Closed\n")
    assert main(home, "match", "[JIRA] (OPS-7) Disk full", "--body-file", str(home / "body.txt")) == 0
    assert "state:    Closed" in capsys.readouterr().out
    assert main(home, "match", "[JIRA] (OPS-7) Disk full", "--body-file", str(home / "missing.txt")) == 1
    assert "cannot read --body-file" in capsys.readouterr().err


# --- check --------------------------------------------------------------------


class FakeWeb:
    """Stands in for readers_digest.teams.web, which needs Playwright: Chromium installed, logged in at `login`."""

    class PlaywrightError(Exception):
        pass

    def __init__(self, chromium=True, login=datetime(2026, 12, 1, 9, 0, tzinfo=UTC)):
        self.chromium, self.login = chromium, login

    def chromium_installed(self):
        if isinstance(self.chromium, Exception):
            raise self.chromium
        return self.chromium

    def last_login(self, db):
        if isinstance(self.login, Exception):
            raise self.login
        return self.login


def run_check(home, server, extra="", base=CONFIG, on_path=("llm",)):
    """check.run on CONFIG + `extra` against `server`; (exit status, the lines it printed)."""
    path = home / "check.toml"
    # The password FakeServer takes.
    path.write_text(base.replace('["printf", "secret"]', f"""["printf", "%s", '{PASSWORD}']""") + extra)
    lines = []
    code = check.run(path, home / "db" / "state.db", out=lines.append,
                     which=lambda p: f"/usr/bin/{p}" if p in on_path else None,
                     connect=lambda a, t: FakeIMAP(server))
    return code, lines


def test_check_passes_a_working_setup_and_lists_every_check(home, monkeypatch):
    monkeypatch.setitem(sys.modules, "readers_digest.teams.web", FakeWeb())
    code, lines = run_check(home, FakeServer(), '\n[review]\ncommand = ["llm", "-m", "x"]\n[teams]\nenabled = true\n')
    assert code == 0
    assert [ln.split(" ", 1)[0] for ln in lines] == ["ok"] * len(lines)
    assert [ln[5:] for ln in lines[1:]] == [
        "work: password_command", "work: LOGIN as alex@example.com at imap.example.com", "work/Tickets",
        "work/INBOX", "teams: Playwright", "teams: Chromium",
        f"teams: login, last on {datetime(2026, 12, 1, 9, 0, tzinfo=UTC).astimezone():%Y-%m-%d %H:%M}",
        "review: llm"]


def test_check_fails_a_mistyped_folder_and_suggests_the_right_name(home):
    base = CONFIG.replace('name = "Tickets"', 'name = "Tikets"')
    code, lines = run_check(home, FakeServer({"Archive": {}}), base=base)
    assert code == 1
    assert "FAIL work/Tikets: IMAP: EXAMINE Tikets: NO folder not found; did you mean Tickets?" in lines
    assert "ok   work/INBOX" in lines


def test_check_suggests_nothing_for_a_folder_the_server_lists_but_refuses(home):
    server = FakeServer(listed=['LIST () "/" "Tickets"', 'LIST () "/" "Tickets.old"', 'LIST () "/" "INBOX"'])
    del server.mailboxes["Tickets"]
    code, lines = run_check(home, server)
    assert code == 1
    assert "FAIL work/Tickets: IMAP: EXAMINE Tickets: NO folder not found" in lines


def test_check_suggests_nothing_when_no_name_on_the_server_is_close(home):
    code, lines = run_check(home, FakeServer(), base=CONFIG.replace('name = "Tickets"', 'name = "Zzz"'))
    assert "FAIL work/Zzz: IMAP: EXAMINE Zzz: NO folder not found" in lines


def test_check_fails_a_password_login_cannot_send_under_password_command(home):
    code, lines = run_check(home, FakeServer(), base=CONFIG.replace('["printf", "secret"]', '["printf", "pässword"]'))
    assert code == 1
    assert lines[1:] == ["FAIL work: password_command: password: work: the password is not ASCII, which IMAP LOGIN"
                         " cannot send"]


def test_check_does_not_log_in_without_a_password(home):
    server = FakeServer()
    code, lines = run_check(home, server, base=CONFIG.replace('["printf", "secret"]', '["false"]'))
    assert code == 1
    assert lines[1:] == ["FAIL work: password_command: password: false exited 1"]
    assert server.commands == []


def test_check_logs_in_once_and_lists_no_folders_when_login_is_rejected(home):
    server = FakeServer()
    code, lines = run_check(home, server, base=CONFIG.replace('["printf", "secret"]', '["printf", "wrong"]'))
    assert code == 1
    assert lines[-1].startswith("FAIL work: LOGIN as alex@example.com at imap.example.com: IMAP: LOGIN")
    assert [c for c in server.commands if c.startswith("LOGIN")] == [f"LOGIN {USER}"]


def test_check_fails_a_review_command_not_on_path_without_running_it(home):
    code, lines = run_check(home, FakeServer(), '\n[review]\ncommand = ["nosuch"]\n', on_path=())
    assert code == 1
    assert lines[-1] == "FAIL review: nosuch: not found on PATH"


@pytest.mark.parametrize("web, line", [
    (None, "FAIL teams: Playwright: Playwright is not installed: install the `teams` extra, then run"
           " `playwright install chromium`"),
    (FakeWeb(chromium=False), "FAIL teams: Chromium: not installed: run `playwright install chromium`"),
    (FakeWeb(chromium=FakeWeb.PlaywrightError("driver gone")), "FAIL teams: Chromium: driver gone"),
    (FakeWeb(login=None), "FAIL teams: login: no usable Teams login: run readers-digest teams-login"),
    # Playwright's node driver missing or not executable: subprocess raises OSError, not a PlaywrightError.
    (FakeWeb(chromium=FileNotFoundError("no node")), "FAIL teams: Chromium: no node"),
    (FakeWeb(login=PermissionError("profile unreadable")), "FAIL teams: login: profile unreadable"),
])
def test_check_says_what_teams_lacks(home, monkeypatch, web, line):
    # None in sys.modules makes the import fail, as without the extra.
    monkeypatch.setitem(sys.modules, "readers_digest.teams.web", web)
    code, lines = run_check(home, FakeServer(), "\n[teams]\nenabled = true\n")
    assert code == 1
    assert lines[-1] == line


def test_check_reports_a_config_that_does_not_load(home, capsys):
    (home / "config.toml").write_text(CONFIG + "\n[sync]\nnosuch = 1\n")
    assert main(home, "check") == 1
    [line] = capsys.readouterr().out.splitlines()
    assert line.startswith(f"FAIL config {home / 'config.toml'}: ") and "nosuch" in line


def test_snooze_and_unsnooze_name_a_ticket_by_its_id(home, cfg, capsys):
    with Store(home / "db" / "state.db", cfg.rules) as s:
        s.record([mail("[OPS-1] a", at(1))])
    assert main(home, "snooze", "OPS-1", "--for-good") == 0
    assert capsys.readouterr().out == "snoozed OPS-1 for good, or until a mail changes its state\n"
    assert main(home, "unsnooze", "OPS-1") == 0
    assert main(home, "unsnooze", "OPS-1") == 0
    assert capsys.readouterr().out == "unsnoozed OPS-1\nOPS-1 was not snoozed\n"
    assert main(home, "snooze", "OPS-2", "--for-good") == 1
    assert "no ticket OPS-2" in capsys.readouterr().err


def test_snooze_asks_for_tracker_and_id_when_two_trackers_have_the_id(home, capsys):
    extra = "[[rule]]\nname = \"desk\"\ntracker = \"desk\"\nsubject = '^Request #(?P<ticket>\\d+)$'\n" \
            "[[rule]]\nname = \"hr\"\ntracker = \"hr\"\nsubject = '^HR #(?P<ticket>\\d+)$'\n"
    (home / "config.toml").write_text(CONFIG + extra)
    with Store(home / "db" / "state.db", make_config(extra).rules) as s:
        s.record([mail("Request #12", at(1)), mail("HR #12", at(1))])
    assert main(home, "snooze", "12", "--for-good") == 1
    assert "12 names 2 tickets; name one of desk:12, hr:12" in capsys.readouterr().err
    assert main(home, "snooze", "hr:12", "--until", "2099-01-01") == 0
    assert capsys.readouterr().out == "snoozed hr:12 until 2099-01-01 00:00, or until a mail changes its state\n"
    with Store(home / "db" / "state.db", make_config(extra).rules) as s:
        assert list(s.snoozes()) == ["ticket:hr:12"]


def test_snooze_refuses_a_date_that_has_passed(home, capsys):
    assert main(home, "snooze", "OPS-1", "--until", "2020-01-01") == 1
    assert "is not in the future" in capsys.readouterr().err


def test_snooze_takes_an_id_as_the_digest_escapes_it(home, capsys):
    extra = "[[rule]]\nname = \"inc\"\nsubject = '^(?P<ticket>INC_\\d+) '\n"
    (home / "config.toml").write_text(CONFIG + extra)
    with Store(home / "db" / "state.db", make_config(extra).rules) as s:
        s.record([mail("INC_7 broken", at(1))])
    assert main(home, "snooze", "INC\\_7", "--for-good") == 0
    assert capsys.readouterr().out.startswith("snoozed INC_7 for good")


def test_snooze_refuses_a_closed_ticket(home, cfg, capsys):
    with Store(home / "db" / "state.db", cfg.rules) as s:
        s.record([mail("[OPS-1] a is now Closed", at(1))])
    assert main(home, "snooze", "OPS-1", "--for-good") == 1
    assert "OPS-1 is closed" in capsys.readouterr().err


# --- show --json and mail ------------------------------------------------------


@pytest.fixture
def known_store(home, cfg, monkeypatch):
    """At 2026-11-10 12:00 UTC: OPS-1 opened that morning, and an INBOX thread <t0@x>, <t1@x> since the 9th, tagged
    from both its mails with a draft; the path of its state db."""
    monkeypatch.setattr(cli, "_now", lambda: at(10, 12))
    db = home / "db" / "state.db"
    with Store(db, cfg.rules) as s:
        s.record([mail("[OPS-1] Disk full is now Open", at(10, 8), "<ops1@x>"), *thread(2, first=9)])
        tag_thread(s, thread(2, first=9), "me", "request", "Asks for the plan", "Here it is.")
    return db


def test_show_json_prints_the_digest_as_json_and_writes_digest_md_as_markdown(home, known_store, capsys):
    assert main(home, "show", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["version"] == 1 and out["focus_only"] is True
    assert datetime.fromisoformat(out["generated_at"]) == at(10, 12)
    assert out["sources"]["teams"] is None and out["teams"] is None and out["teams_waiting"] is None
    assert out["sources"]["mail"] == {"last_ok_at": None, "failed": False, "error": None, "needs_login": False}
    [ticket] = out["tickets"]
    assert ticket["key"] == "ticket::OPS-1" and ticket["state"] == "Open" and ticket["section"] is None
    assert ticket["new"] is True and not (ticket["changed"] or ticket["stale"] or ticket["closed"])
    assert ticket["snoozed"] is None and ticket["reopened_at"] == []
    assert datetime.fromisoformat(ticket["state_at"]) == at(10, 8)
    [x] = out["mail"]
    assert x["key"] == mail_key("<t0@x>") and x["subject"] == "Plan"
    assert [m["message_id"] for m in x["mails"]] == ["<t0@x>", "<t1@x>"]
    assert x["tag"] == {"act": "me", "kind": "request", "summary": "Asks for the plan", "draft": "Here it is."}
    assert "text" not in x["mails"][0]
    assert out["unparsed"] == {"count": 0, "subjects": []}
    assert (home / "db" / "digest.md").read_text().startswith("# Tickets in focus, ")


def test_show_json_quiet_prints_nothing(home, known_store, capsys):
    assert main(home, "show", "--json", "--quiet") == 0
    assert capsys.readouterr().out == ""


def test_mail_prints_one_mail_whole_with_its_thread_s_tag_and_draft(home, known_store, capsys):
    assert main(home, "mail", "<t1@x>") == 0
    out = capsys.readouterr().out
    assert out.startswith("From: bob@example.com\nDate: ")
    assert "Subject: Re: Plan\nFolder: work/INBOX\nMessage-ID: <t1@x>\nFlags: none\n\nreply 1\n\n" in out
    assert out.endswith("Review: me, request: Asks for the plan\n\nDraft:\nHere it is.\n")


def test_mail_json_has_the_text_and_the_thread_s_key_and_tag(home, known_store, capsys):
    assert main(home, "mail", "<t0@x>", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["version"] == 1 and out["thread_key"] == mail_key("<t0@x>")
    assert out["mail"]["text"] == "the plan" and out["mail"]["text_note"] is None and out["mail"]["gone"] is False
    assert datetime.fromisoformat(out["mail"]["sent_at"]) == at(9)
    assert out["tag"]["draft"] == "Here it is."


def test_mail_says_why_a_ticket_mail_has_no_text_and_that_it_is_not_reviewed(home, known_store, capsys):
    assert main(home, "mail", "<ops1@x>") == 0
    out = capsys.readouterr().out
    assert "\n(text not kept: not kept for a tickets folder)\n" in out
    assert out.endswith("Review: not reviewed, or a newer mail came since\n")
    assert main(home, "mail", "<ops1@x>", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["mail"]["text"] is None and out["mail"]["text_note"] == "not kept for a tickets folder"
    assert out["tag"] is None


def test_mail_exits_1_when_no_such_mail_is_stored(home, known_store, capsys):
    assert main(home, "mail", "<nope@x>") == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "no mail <nope@x> in the state db" in captured.err


def test_mail_strips_controls_from_what_others_wrote_and_keeps_the_body_s_lines(home, cfg, capsys):
    with Store(home / "db" / "state.db", cfg.rules) as s:
        s.record([mail("Hi\x1b[2J\x9b31m", at(9), "<esc@x>", folder="INBOX", sender="Eve\x1b]52;c;eA==\x07",
                       body="line 1\r\n\x1b]8;;https://evil\x07line\t2\x9b")])
    assert main(home, "mail", "<esc@x>") == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out and "\x9b" not in out
    assert "From: Eve ]52;c;eA==\n" in out and "Subject: Hi [2J 31m\n" in out
    assert "\n\nline 1\n]8;;https://evilline\t2\n\n" in out
    assert main(home, "mail", "<esc@x>", "--json") == 0
    raw = capsys.readouterr().out
    assert "\x1b" not in raw and "\x9b" not in raw and "\\u009b" in raw
    assert json.loads(raw)["mail"]["subject"] == "Hi\x1b[2J\x9b31m"


def test_mail_says_a_mail_gone_from_its_folder_is_gone_and_keeps_its_thread_s_tag(home, known_store, cfg, capsys):
    later = thread(3, first=9)[2]
    with Store(known_store, cfg.rules) as s:
        s.record([later])
        s.mark_gone("work", "INBOX", at(9), ["<t0@x>", "<t1@x>"])
    assert main(home, "mail", "<t2@x>") == 0
    out = capsys.readouterr().out
    assert "Folder: work/INBOX (gone from it)\n" in out and "Review: me, request" in out
    assert main(home, "mail", "<t2@x>", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["mail"]["gone"] is True and out["tag"]["act"] == "me" and out["thread_key"] == mail_key("<t0@x>")


def test_mail_whose_whole_thread_left_its_folder_still_shows_its_tag_and_draft(home, known_store, cfg, capsys):
    with Store(known_store, cfg.rules) as s:
        s.mark_gone("work", "INBOX", at(9), [])
    assert main(home, "mail", "<t1@x>") == 0
    out = capsys.readouterr().out
    assert "(gone from it)" in out and out.endswith("Review: me, request: Asks for the plan\n\nDraft:\nHere it is.\n")
