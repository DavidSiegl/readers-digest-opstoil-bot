import importlib.util
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import CONFIG, at, mail

from readers_digest import cli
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
    assert "url:      https://tracker.example.com/OPS-7" in out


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
