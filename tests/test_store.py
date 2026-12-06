import os
import sqlite3
from dataclasses import replace
from datetime import UTC, timedelta

import pytest
from conftest import ALERT_REMINDER_RULE, ALERT_RULE, CONFIG, activity, at, mail, make_config, thread, with_assignee

from readers_digest.digest import collect, format_digest
from readers_digest.store import SCHEMA_VERSION, Cursor, Snooze, Source, Store, Tag, Ticket
from readers_digest.teams.chat import Conversation, LastMessage, Message


def test_two_replies_to_one_mail_share_its_thread_id_and_it_is_stored(store):
    first = mail("Lunch?", at(1), "<1@x>", folder="INBOX")
    reply = replace(mail("Re: Lunch?", at(2), "<2@x>", folder="INBOX"), in_reply_to="<1@x>", references=("<1@x>",))
    # A mailer that sets In-Reply-To alone, and one whose References start further up the thread.
    other = replace(mail("Re: Lunch?", at(3), "<3@x>", folder="INBOX"), in_reply_to="<1@x>")
    deeper = replace(mail("Re: Re: Lunch?", at(4), "<4@x>", folder="INBOX"), in_reply_to="<2@x>",
                     references=("<1@x>", "<2@x>"))
    store.record([first, reply, other, deeper])
    assert {m.message_id: m.thread_id for m in store.mail(at(1))} == {
        "<1@x>": "<1@x>", "<2@x>": "<1@x>", "<3@x>": "<1@x>", "<4@x>": "<1@x>"}
    assert [m.references for m in store.mail(at(4))] == [("<1@x>", "<2@x>")]
    rows = store.con.execute("SELECT thread_id FROM message ORDER BY message_id")
    assert [r[0] for r in rows] == ["<1@x>"] * 4


def test_record_keeps_the_flags_a_stored_mail_has_now(store):
    m = mail("Lunch?", at(1), "<1@x>", folder="INBOX")
    store.record([replace(m, flagged=True)])
    assert [(x.answered, x.flagged) for x in store.mail(at(1))] == [(False, True)]
    assert store.record([replace(m, answered=True)]) == 0
    assert [(x.answered, x.flagged) for x in store.mail(at(1))] == [(True, False)]
    # A copy in another folder has flags of its own, which are not this mail's.
    store.record([replace(m, folder="Archive")])
    assert [(x.answered, x.flagged) for x in store.mail(at(1))] == [(True, False)]


def test_update_flags_changes_only_stored_mail_in_its_own_folder(store):
    m = mail("Lunch?", at(1), "<1@x>", folder="INBOX")
    store.record([m])
    store.update_flags([replace(m, answered=True), replace(m, folder="Archive", flagged=True),
                        mail("Other", at(1), "<2@x>", folder="INBOX")])
    assert [(x.message_id, x.answered, x.flagged) for x in store.mail(at(1))] == [("<1@x>", True, False)]


def test_record_dedups_by_message_id_and_moves_the_cursor(store):
    m = mail("[OPS-1] Disk full", at(1))
    assert store.record([m], Cursor("work", "Tickets", 7, 42)) == 1
    assert store.record([m, m]) == 0
    assert store.cursor("work", "Tickets") == Cursor("work", "Tickets", 7, 42)
    assert store.cursor("work", "INBOX") is None


def test_fold_takes_the_latest_values_whatever_order_mail_arrives_in(store):
    history = [
        mail("[OPS-1] Disk full", at(1)),
        mail("Reminder: OPS-1", at(2)),
        mail("[OPS-1] Disk full is now In Progress", at(3)),
        mail("Reminder: OPS-1", at(4)),
        mail("[OPS-1] Disk still full", at(5)),
    ]
    store.record(reversed(history[2:]))
    store.record(reversed(history[:2]))
    [t] = store.tickets()
    assert (t.id, t.title, t.category, t.state) == ("OPS-1", "Disk still full", "OPS", "In Progress")
    assert (t.state_at, t.first_seen, t.last_seen, t.reminders) == (at(3), at(1), at(5), 1)
    assert (t.tracker, t.url) == ("", "https://tracker.example.com/OPS-1")


def github_rule(name: str, tracker: str, repo: str = r"[\w-]+") -> str:
    """A [[rule]] for GitHub issue subjects of the repositories `repo` finds under the owner acme."""
    return (f"[[rule]]\nname = \"{name}\"\ntracker = \"{tracker}\"\n"
            f"subject = '^\\[(?P<owner>acme)/(?P<repo>{repo})\\] .* \\(Issue #(?P<ticket>\\d+)\\)$'\n"
            "url = \"https://github.com/{owner}/{repo}/issues/{ticket}\"\n")


def test_two_trackers_reading_the_same_id_give_two_tickets_in_the_digest(tmp_path):
    cfg = make_config("[[rule]]\nname = \"desk\"\ntracker = \"desk\"\nsubject = '^Request #(?P<ticket>\\d+)$'\n"
                      + github_rule("gh", "gh"))
    with Store(tmp_path / "state.db", cfg.rules) as s:
        s.record([mail("Request #12", at(1)), mail("[acme/web] Broken (Issue #12)", at(2))])
        assert {(t.tracker, t.id, t.url) for t in s.tickets()} == {
            ("desk", "12", None), ("gh", "12", "https://github.com/acme/web/issues/12")}
        text = format_digest(collect(s, cfg, at(1), at(3)), UTC)
    assert "- 12 · (no title)" in text
    assert "- [12](<https://github.com/acme/web/issues/12>)" in text


def test_issue_12_of_two_repos_is_one_ticket_under_one_rule_and_two_under_a_rule_per_repo(tmp_path):
    mails = [mail("[acme/web] Broken (Issue #12)", at(1)), mail("[acme/api] Slow (Issue #12)", at(2))]
    one = make_config(github_rule("gh", "gh")).rules
    with Store(tmp_path / "one.db", one) as s:
        s.record(mails)
        assert [(t.tracker, t.id) for t in s.tickets()] == [("gh", "12")]
    per_repo = make_config(github_rule("web", "gh-web", "web") + github_rule("api", "gh-api", "api")).rules
    with Store(tmp_path / "per-repo.db", per_repo) as s:
        s.record(mails)
        assert {(t.tracker, t.url) for t in s.tickets()} == {
            ("gh-web", "https://github.com/acme/web/issues/12"), ("gh-api", "https://github.com/acme/api/issues/12")}


def test_a_repeated_state_keeps_when_it_was_entered(store):
    store.record([mail("[OPS-1] x is now Open", at(1)), mail("[OPS-1] x is now Open", at(2))])
    assert store.tickets()[0].state_at == at(1)


def test_state_history_lists_every_state_a_tickets_mail_named_oldest_first(store):
    store.record([mail("[OPS-1] x is now Resolved", at(2)), mail("[OPS-1] x is now Open", at(1)),
                  mail("Reminder: OPS-1", at(3)), mail("[OPS-1] x is now Resolved", at(4)),
                  mail("[OPS-2] y", at(1))])
    assert store.state_history() == {"ticket::OPS-1": [("Open", at(1)), ("Resolved", at(2)), ("Resolved", at(4))]}


def test_a_state_spelled_in_another_case_keeps_when_it_was_entered_and_takes_the_new_spelling(store):
    store.record([mail("[OPS-1] x is now In Progress", at(1)), mail("Reminder: OPS-1", at(2)),
                  mail("[OPS-1] x is now in progress", at(3))])
    [t] = store.tickets()
    assert (t.state, t.state_at, t.reminders) == ("in progress", at(1), 1)


def test_unmatched_mail_is_unparsed_in_tickets_folders_and_mail_in_mail_folders(store):
    store.record([mail("Weekly report", at(1)), mail("Lunch?", at(2), folder="INBOX", body="12:00?")])
    assert store.unparsed(5) == (1, ["Weekly report"])
    [m] = store.mail(at(1))
    assert (m.subject, m.body_text) == ("Lunch?", "12:00?")
    assert store.mail(at(3)) == []


def test_changed_rules_rematch_stored_mail(tmp_path, cfg):
    db = tmp_path / "state.db"
    with Store(db, cfg.rules) as s:
        s.record([mail("Incident INC-9: printer on fire", at(1))])
        assert s.unparsed(1)[0] == 1 and s.tickets() == []
    fixed = make_config('[[rule]]\nname = "inc"\nsubject = \'^Incident (?P<ticket>INC-\\d+): (?P<title>.+)$\'\n')
    with Store(db, fixed.rules) as s:
        assert s.unparsed(1)[0] == 0
        assert [(t.id, t.title) for t in s.tickets()] == [("INC-9", "printer on fire")]
    with Store(db, cfg.rules) as s:
        assert s.tickets() == []


def test_a_ticket_has_the_section_of_its_newest_mail_whose_rule_names_one(tmp_path):
    db, cfg = tmp_path / "state.db", make_config(ALERT_RULE + ALERT_REMINDER_RULE)
    with Store(db, cfg.rules) as s:
        s.record([mail("[FIRING:1] HighCPU", at(1)), mail("Still firing: HighCPU", at(2)),
                  mail("[OPS-1] disk is now Open", at(1))])
        assert {t.id: t.section for t in s.tickets()} == {"HighCPU": "Alerts", "OPS-1": None}
    unsectioned = make_config(ALERT_RULE.replace('section = "Alerts"\n', "") + ALERT_REMINDER_RULE)
    with Store(db, unsectioned.rules) as s:
        assert {t.id: t.section for t in s.tickets()} == {"HighCPU": None, "OPS-1": None}


# Jira's subjects name no state; its body's "Status:" line does, when the mail changed it.
JIRA_RULE = """
[[rule]]
name = "jira"
tracker = "jira"
subject = '^\\[JIRA\\] \\((?P<ticket>[A-Z]+-\\d+)\\) (?P<title>.+)$'
"""
JIRA_BODY = "body = '(?m)^Status: (?P<state>.+)$'\n"


def test_a_head_outlives_expire_text_and_a_rule_change_reads_it_again(tmp_path, cfg):
    db = tmp_path / "state.db"
    with Store(db, make_config(JIRA_RULE).rules) as s:
        s.record([mail("[JIRA] (OPS-1) Disk full", at(1), head="Resolved by Kim\nStatus: Done", body="x")])
        assert s.expire_text(at(30)) == 1
        assert [(t.id, t.state) for t in s.tickets()] == [("OPS-1", None)]
    with Store(db, make_config(JIRA_RULE + JIRA_BODY).rules) as s:
        assert [(t.id, t.state) for t in s.tickets()] == [("OPS-1", "Done")]


def test_a_mail_whose_body_names_no_state_leaves_the_state_a_body_gave(tmp_path):
    with Store(tmp_path / "state.db", make_config(JIRA_RULE + JIRA_BODY).rules) as s:
        s.record([mail("[JIRA] (OPS-1) Disk full", at(1), head="Status: Done"),
                  mail("[JIRA] (OPS-1) Disk full", at(2), head="Kim commented: fixed?")])
        [t] = s.tickets()
        assert (t.state, t.state_at, t.last_seen) == ("Done", at(1), at(2))


def test_record_gives_a_stored_mail_the_head_it_lacks_and_refolds_its_ticket(tmp_path):
    with Store(tmp_path / "state.db", make_config(JIRA_RULE + JIRA_BODY).rules) as s:
        m = mail("[JIRA] (OPS-1) Disk full", at(1))
        assert s.record([m]) == 1
        assert [t.state for t in s.tickets()] == [None]
        assert s.record([replace(m, head="Status: Done")]) == 0
        assert [t.state for t in s.tickets()] == ["Done"]
        # A head once stored stays: mail read again cannot change what it said.
        s.record([replace(m, head="Status: Reopened")])
        assert [t.state for t in s.tickets()] == ["Done"]


def test_a_head_from_a_tickets_folder_is_not_added_to_the_same_mail_stored_from_a_mail_folder(tmp_path):
    with Store(tmp_path / "state.db", make_config(JIRA_RULE + JIRA_BODY).rules) as s:
        m = mail("[JIRA] (OPS-1) Disk full", at(1), mid="<1@x>", folder="INBOX")
        s.record([m])
        s.record([replace(m, folder="Tickets", role="tickets", head="Status: Done")])
        assert [t.state for t in s.tickets()] == [None]
        assert [tuple(r) for r in s.con.execute("SELECT role, head FROM message")] == [("mail", None)]


# The columns each schema version added, as (table, column), newest first.
ADDED_COLUMNS = {15: (*(("teams_conversation", c)
                        for c in ("last_id", "last_sent_at", "last_sender_name", "last_mine")),
                      ("teams_message", "quotes_me")),
                 14: (("message", "actions"), ("ticket", "actions")), 13: (("message", "calendar"),),
                 12: (("message", "assignee"), ("ticket", "assignee")), 11: (("run", "error_wants_login"),),
                 10: (("message", "section"), ("ticket", "section")),
                 6: (("message", "gone"),),
                 5: (("message", "answered"), ("message", "flagged")),
                 4: (("message", "in_reply_to"), ("message", "refs"), ("message", "thread_id")),
                 3: (("message", "head"),)}


# The tables each schema version added, newest first.
ADDED_TABLES = {7: ("reviewed_mail",)}


def downgrade(db, version: int) -> None:
    """Make the db at `db`, of SCHEMA_VERSION, one of `version` (at least 2) holding the same mail."""
    con = sqlite3.connect(db)
    for v, columns in ADDED_COLUMNS.items():
        if v > version:
            for table, c in columns:
                con.execute(f"ALTER TABLE {table} DROP COLUMN {c}")
    for v, tables in ADDED_TABLES.items():
        if v > version:
            for t in tables:
                con.execute(f"DROP TABLE {t}")
    con.execute(f"PRAGMA user_version = {version}")
    con.commit()
    con.close()


def test_invites_outlive_expired_text_and_mail_gone_from_its_folder(store):
    invite = replace(mail("Standup", at(2), folder="INBOX", body="Join us"), calendar="BEGIN:VCALENDAR")
    older = replace(mail("Planning", at(1), folder="INBOX"), calendar="BEGIN:VCALENDAR\r\nMETHOD:CANCEL")
    store.record([invite, older, mail("No invite", at(3), folder="INBOX")])
    store.expire_text(at(5))
    store.mark_gone("work", "INBOX", at(1), [])
    assert store.invites() == [(at(1), older.calendar), (at(2), invite.calendar)]


def test_a_version_12_db_gains_the_invite_of_a_mail_read_again(tmp_path, cfg):
    db = tmp_path / "state.db"
    invite = replace(mail("Standup", at(2), folder="INBOX"), calendar="BEGIN:VCALENDAR")
    with Store(db, cfg.rules) as s:
        s.record([replace(invite, calendar=None)])
    downgrade(db, 12)
    with Store(db, cfg.rules) as s:
        assert s.invites() == []
        assert s.record([invite]) == 0
        assert s.invites() == [(at(2), "BEGIN:VCALENDAR")]


# The update rule of CONFIG, with two actions.
WITH_ACTIONS = CONFIG.replace('url = "https://tracker.example.com/{ticket}"\n',
                              'url = "https://tracker.example.com/{ticket}"\n[rule.actions]\n'
                              'Assign = "https://tracker.example.com/assign?key={ticket}"\n'
                              'Comment = "https://tracker.example.com/comment?key={ticket}"\n', 1)


def test_a_ticket_keeps_the_actions_of_its_newest_mail_that_has_any(tmp_path):
    # The reminder rule names no actions, as a tracker's reminder and batched-update rules need not.
    with Store(tmp_path / "state.db", make_config(base=WITH_ACTIONS).rules) as s:
        s.record([mail("[OPS-1] Disk full", at(1)), mail("Reminder: OPS-1", at(2)), mail("[OPS-2] Slow", at(1))])
        assert {t.id: [(a.label, a.url) for a in t.actions] for t in s.tickets()} == {
            "OPS-1": [("Assign", "https://tracker.example.com/assign?key=OPS-1"),
                      ("Comment", "https://tracker.example.com/comment?key=OPS-1")],
            "OPS-2": [("Assign", "https://tracker.example.com/assign?key=OPS-2"),
                      ("Comment", "https://tracker.example.com/comment?key=OPS-2")]}


def test_a_version_13_db_gives_its_tickets_their_rules_actions(tmp_path):
    db, rules = tmp_path / "state.db", make_config(base=WITH_ACTIONS).rules
    with Store(db, rules) as s:
        s.record([mail("[OPS-1] Disk full", at(1))])
    downgrade(db, 13)
    with Store(db, rules) as s:
        assert [[a.label for a in t.actions] for t in s.tickets()] == [["Assign", "Comment"]]


def test_a_ticket_keeps_the_assignee_its_newest_mail_naming_one_gives(tmp_path):
    with Store(tmp_path / "state.db", make_config(base=with_assignee()).rules) as s:
        s.record([mail("[OPS-1] Disk full", at(1), head="Assignee: Kim"),
                  mail("[OPS-1] Disk full", at(2), head="Assignee: Sam"),
                  mail("[OPS-1] Disk full", at(3), head="Kim commented")])
        assert [t.assignee for t in s.tickets()] == ["Sam"]


def test_a_version_11_db_gives_its_tickets_their_assignees(tmp_path):
    db, rules = tmp_path / "state.db", make_config(base=with_assignee()).rules
    with Store(db, rules) as s:
        s.record([mail("[OPS-1] Disk full", at(1), head="Assignee: Kim")])
    downgrade(db, 11)
    with Store(db, rules) as s:
        assert [t.assignee for t in s.tickets()] == ["Kim"]


def test_a_version_10_db_keeps_its_failures_wanting_no_login(tmp_path, cfg):
    db = tmp_path / "state.db"
    with Store(db, cfg.rules) as s:
        s.mark_failed(Source.TEAMS, at(1), "Teams: down")
    downgrade(db, 10)
    with Store(db, cfg.rules) as s:
        st = s.last_runs(Source.TEAMS)
        assert st.failed and not st.needs_login
        s.mark_failed(Source.TEAMS, at(2), "no Teams login yet", error_wants_login=True)
        assert s.last_runs(Source.TEAMS).needs_login


def test_a_version_9_db_gives_its_tickets_their_rules_sections(tmp_path):
    db, cfg = tmp_path / "state.db", make_config(ALERT_RULE)
    with Store(db, cfg.rules) as s:
        s.record([mail("[FIRING:1] HighCPU", at(1))])
    downgrade(db, 9)
    with Store(db, cfg.rules) as s:
        assert [(t.id, t.section) for t in s.tickets()] == [("HighCPU", "Alerts")]


def test_a_version_6_db_drops_the_tags_of_single_mails_and_keeps_those_of_teams(tmp_path, cfg):
    db = tmp_path / "state.db"
    with Store(db, cfg.rules) as s:
        s.record([mail("Lunch?", at(1), "<1@x>", folder="INBOX")])
        s.record_tags([Tag("<1@x>", "me", "question", "", None), Tag("teams:c:1", "me", "fyi", "", None)], at(2))
    downgrade(db, 6)
    with Store(db, cfg.rules) as s:
        assert set(s.tags()) == {"teams:c:1"}
        assert s.reviewed_mail() == {}


def test_a_version_4_db_gains_flags(tmp_path, cfg):
    db = tmp_path / "state.db"
    m = mail("Lunch?", at(1), "<1@x>", folder="INBOX")
    with Store(db, cfg.rules) as s:
        s.record([replace(m, answered=True)])
    downgrade(db, 4)
    with Store(db, cfg.rules) as s:
        assert [(x.answered, x.flagged) for x in s.mail(at(1))] == [(False, False)]
        s.record([replace(m, answered=True)])
        assert [(x.answered, x.flagged) for x in s.mail(at(1))] == [(True, False)]


def test_a_version_3_db_makes_each_stored_mail_its_own_thread(tmp_path, cfg):
    db = tmp_path / "state.db"
    with Store(db, cfg.rules) as s:
        s.record([mail("Lunch?", at(1), "<1@x>", folder="INBOX")])
    downgrade(db, 3)
    with Store(db, cfg.rules) as s:
        [m] = s.mail(at(1))
        assert (m.in_reply_to, m.references, m.thread_id) == (None, (), "<1@x>")
        assert [tuple(r) for r in s.con.execute("SELECT thread_id FROM message")] == [("<1@x>",)]
        s.record([replace(mail("Re: Lunch?", at(2), "<2@x>", folder="INBOX"), in_reply_to="<1@x>")])
        assert {m.thread_id for m in s.mail(at(1))} == {"<1@x>"}


def test_record_gives_a_mail_stored_before_version_4_the_thread_headers_it_lacks(tmp_path, cfg):
    db = tmp_path / "state.db"
    root = mail("Lunch?", at(1), "<1@x>", folder="INBOX")
    reply = replace(mail("Re: Lunch?", at(2), "<2@x>", folder="INBOX"), in_reply_to="<1@x>", references=("<1@x>",))
    with Store(db, cfg.rules) as s:
        s.record([root, reply])
    downgrade(db, 3)
    with Store(db, cfg.rules) as s:
        assert {m.thread_id for m in s.mail(at(1))} == {"<1@x>", "<2@x>"}
        assert s.record([root, reply]) == 0
        assert {m.message_id: (m.in_reply_to, m.references, m.thread_id) for m in s.mail(at(1))} == {
            "<1@x>": (None, (), "<1@x>"), "<2@x>": ("<1@x>", ("<1@x>",), "<1@x>")}
        assert [r[0] for r in s.con.execute("SELECT thread_id FROM message")] == ["<1@x>"] * 2
        # Headers once stored stay: mail read again cannot change what it said.
        s.record([replace(reply, in_reply_to="<9@x>", references=("<9@x>",))])
        assert {m.thread_id for m in s.mail(at(1))} == {"<1@x>"}


def test_a_version_2_db_gains_heads(tmp_path, cfg):
    db = tmp_path / "state.db"
    with Store(db, cfg.rules) as s:
        s.record([mail("[OPS-1] Disk full is now Open", at(1))])
    downgrade(db, 2)
    with Store(db, cfg.rules) as s:
        [t] = s.tickets()
        assert (t.id, t.state) == ("OPS-1", "Open")
        s.record([mail("[OPS-1] Disk full is now Open", at(1), head="hello")])
        assert [tuple(r) for r in s.con.execute("SELECT head FROM message")] == [("hello",)]


# The tables of a version 1 db that later versions changed, as version 1
# made them, holding what version 1 made of an update and a reminder about
# OPS-1 read by two rules (CONFIG's) that name no tracker.
SCHEMA_1 = """
CREATE TABLE message (message_id TEXT PRIMARY KEY, account TEXT NOT NULL, folder TEXT NOT NULL, role TEXT NOT NULL,
    sent_at TEXT NOT NULL, sender TEXT NOT NULL, subject TEXT NOT NULL, body_text TEXT, body_note TEXT,
    kind TEXT NOT NULL, ticket_id TEXT, title TEXT, state TEXT, category TEXT, rule TEXT);
CREATE INDEX message_ticket ON message (ticket_id);
CREATE TABLE ticket (id TEXT PRIMARY KEY, rule TEXT NOT NULL, title TEXT, category TEXT, state TEXT, state_at TEXT,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, reminders INTEGER NOT NULL);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE announced (key TEXT PRIMARY KEY, at TEXT NOT NULL);
CREATE TABLE run (source TEXT PRIMARY KEY, last_ok_at TEXT, last_error_at TEXT, last_error TEXT);
INSERT INTO message VALUES ('<1@x>', 'work', 'Tickets', 'tickets', '2026-11-01T10:00:00.000000+00:00',
    't@example.com', '[OPS-1] Disk full is now Open', NULL, NULL, 'update', 'OPS-1', 'Disk full', 'Open', 'OPS',
    'update');
INSERT INTO message VALUES ('<2@x>', 'work', 'Tickets', 'tickets', '2026-11-02T10:00:00.000000+00:00',
    't@example.com', 'Reminder: OPS-1', NULL, NULL, 'reminder', 'OPS-1', NULL, NULL, NULL, 'reminder');
INSERT INTO ticket VALUES ('OPS-1', 'reminder', 'Disk full', 'OPS', 'Open', '2026-11-01T10:00:00.000000+00:00',
    '2026-11-01T10:00:00.000000+00:00', '2026-11-02T10:00:00.000000+00:00', 1);
INSERT INTO announced VALUES ('OPS-1', '2026-11-01T10:00:00.000000+00:00');
INSERT INTO announced VALUES ('failure:mail', '2026-11-01T10:00:00.000000+00:00');
INSERT INTO announced VALUES ('teams:c:1', '2026-11-01T10:00:00.000000+00:00');
PRAGMA user_version = 1;
"""


def test_a_version_1_db_gives_the_same_digest_and_announcements_once_upgraded(tmp_path, cfg):
    db = tmp_path / "state.db"
    con = sqlite3.connect(db)
    con.executescript(SCHEMA_1)
    # Matched with these very rules: only the schema upgrade can make it refold.
    con.execute("INSERT INTO meta VALUES ('rules', ?)", (cfg.rules.fingerprint,))
    con.commit()
    con.close()
    with Store(tmp_path / "fresh.db", cfg.rules) as fresh:
        fresh.record([mail("[OPS-1] Disk full is now Open", at(1), "<1@x>"), mail("Reminder: OPS-1", at(2), "<2@x>")])
        expected = format_digest(collect(fresh, cfg, at(1), at(3)), UTC)
    with Store(db, cfg.rules) as s:
        [t] = s.tickets()
        assert (t.tracker, t.id, t.state, t.reminders) == ("", "OPS-1", "Open", 1)
        assert format_digest(collect(s, cfg, at(1), at(3)), UTC) == expected
        assert set(s.announced([t.key, "failure:mail", "teams:c:1"])) == {t.key, "failure:mail", "teams:c:1"}
        s.record([mail("[OPS-1] Disk full is now Closed", at(3))])
    with Store(db, cfg.rules) as s:
        assert [(t.id, t.state) for t in s.tickets()] == [("OPS-1", "Closed")]


def test_db_is_owner_only_and_refuses_a_newer_schema(tmp_path, cfg):
    db = tmp_path / "sub" / "state.db"
    Store(db, cfg.rules).close()
    assert os.stat(db).st_mode & 0o077 == 0
    con = sqlite3.connect(db)
    con.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    con.close()
    with pytest.raises(sqlite3.DatabaseError, match="newer"):
        Store(db, cfg.rules)


def test_naive_timestamps_are_refused(store):
    with pytest.raises(ValueError, match="timezone"):
        store.record([mail("x", at(1).replace(tzinfo=None))])


def test_last_runs(store):
    assert not store.last_runs(Source.MAIL).failed
    store.mark_ok(Source.MAIL, at(1))
    store.mark_failed(Source.MAIL, at(2), "IMAP: down")
    st = store.last_runs(Source.MAIL)
    assert st.failed and st.last_error == "IMAP: down"
    store.mark_ok(Source.MAIL, at(3))
    assert not store.last_runs(Source.MAIL).failed
    assert store.last_runs(Source.TEAMS).last_ok_at is None


def test_a_failure_wants_a_login_until_a_later_attempt_says_otherwise(store):
    assert not store.last_runs(Source.TEAMS).needs_login
    store.mark_failed(Source.TEAMS, at(1), "Microsoft wants the password", error_wants_login=True)
    assert store.last_runs(Source.TEAMS).needs_login
    store.mark_failed(Source.TEAMS, at(2), "Teams: down")
    assert not store.last_runs(Source.TEAMS).needs_login
    store.mark_failed(Source.TEAMS, at(3), "Microsoft wants the password", error_wants_login=True)
    store.mark_ok(Source.TEAMS, at(4))
    assert not store.last_runs(Source.TEAMS).needs_login


def conv(cid="c1", unread=True, read_at=None, last=None):
    return Conversation(cid, "1:1", "", at(5), None, unread, read_at, last)


def msg(cid, mid, day, text="hi"):
    return Message(cid, mid, at(day), "8:orgid:bob", "Bob", text, False, False)


def test_record_teams_replaces_the_chat_list(store):
    assert store.record_teams([conv("c1"), conv("c2")], [msg("c1", "1", 1), msg("c2", "2", 2)]) == 2
    assert store.record_teams([conv("c1")], [msg("c1", "1", 1), msg("c1", "3", 3)]) == 1
    convs, msgs = store.teams()
    assert [c.id for c in convs] == ["c1"]
    assert [m.id for m in msgs] == ["1", "3"]
    assert store.teams_latest() == {"c1": at(3)}


def test_record_teams_keeps_whether_a_message_quotes_the_reader(store):
    store.record_teams([conv("c1")], [replace(msg("c1", "1", 1), quotes_me=True), msg("c1", "2", 2)])
    assert {m.id: m.quotes_me for m in store.teams()[1]} == {"1": True, "2": False}


def test_record_teams_keeps_each_chats_newest_text_message(store):
    last = LastMessage("9", at(4, 12), "Bob", False)
    store.record_teams([conv("c1", last=last), conv("c2")], [])
    assert {c.id: c.last for c in store.teams()[0]} == {"c1": last, "c2": None}


def test_a_version_14_db_knows_no_chats_newest_text_message_until_the_next_sync(tmp_path, cfg):
    db, last = tmp_path / "state.db", LastMessage("9", at(4), "Bob", True)
    with Store(db, cfg.rules) as s:
        s.record_teams([conv("c1")], [])
    downgrade(db, 14)
    with Store(db, cfg.rules) as s:
        assert [c.last for c in s.teams()[0]] == [None]
        s.record_teams([conv("c1", last=last)], [])
        assert [c.last for c in s.teams()[0]] == [last]


def test_expire_text_keeps_unread_teams_messages(store):
    store.record([mail("Hi", at(1), folder="INBOX", body="text")])
    store.record_teams([conv("c1", read_at=at(1, 12)), conv("c2", unread=False)],
                       [msg("c1", "old", 1), msg("c1", "new", 2), msg("c2", "read", 2)])
    assert store.expire_text(at(10)) == 3
    assert store.mail(at(1))[0].body_note == "expired"
    assert {m.id: m.text for m in store.teams()[1]} == {"old": "", "new": "hi", "read": ""}


def test_prune_removes_quiet_tickets_whole_and_their_tags(store):
    store.record([mail("[OPS-1] old", at(1)), mail("[OPS-1] old again", at(2)), mail("[OPS-2] busy", at(1)),
                  mail("[OPS-2] busy", at(20)), mail("Hi", at(1), "<hi@x>", folder="INBOX")])
    store.record_tags([Tag("<hi@x>", "me", "fyi", "s", None)], at(2))
    keys = [t.key for t in store.tickets()]
    store.mark_announced(keys, at(2))
    assert store.prune(at(10), dry_run=True) == (1, 3)
    assert len(store.tickets()) == 2
    assert store.prune(at(10)) == (1, 3)
    assert [t.id for t in store.tickets()] == ["OPS-2"]
    assert store.tags() == {}
    assert store.announced(keys) == {}


def test_record_tags_notes_the_mail_each_tag_was_made_from(store):
    store.record_tags([Tag("a", "me", "fyi", "", None), Tag("b", "team", "fyi", "", None)], at(1),
                      {"a": ["<1@x>", "<2@x>"], "b": ["<3@x>"]})
    store.record_tags([Tag("c", "nobody", "noise", "", None)], at(2), {"c": ["<2@x>"]})
    assert store.reviewed_mail() == {"<1@x>": "a", "<2@x>": "c", "<3@x>": "b"}


def test_prune_keeps_a_tag_while_any_mail_it_was_made_from_is_stored(store):
    store.record([mail("Old", at(1), "<1@x>", folder="INBOX"), mail("New", at(20), "<2@x>", folder="INBOX"),
                  mail("Gone", at(1), "<3@x>", folder="INBOX")])
    store.record_tags([Tag("kept", "me", "fyi", "", None), Tag("pruned", "me", "fyi", "", None)], at(20),
                      {"kept": ["<1@x>", "<2@x>"], "pruned": ["<3@x>"]})
    store.prune(at(10))
    assert set(store.tags()) == {"kept"}
    assert store.reviewed_mail() == {"<2@x>": "kept"}


def test_tags_and_announcements_round_trip(store):
    store.record_tags([Tag("k", "me", "question", "Bob asks", "Hi Bob")], at(1))
    store.record_tags([Tag("k", "team", "fyi", "", None)], at(2))
    assert store.tags()["k"] == Tag("k", "team", "fyi", "", None)
    store.mark_announced(["a"], at(1))
    assert store.announced(["a", "b"]) == {"a": at(1)}
    assert store.announced([]) == {}


def test_record_is_atomic(store):
    bad = mail("x", at(1).replace(tzinfo=None))
    with pytest.raises(ValueError):
        store.record([mail("[OPS-1] a", at(1)), bad], Cursor("work", "Tickets", 1, 5))
    assert store.tickets() == [] and store.cursor("work", "Tickets") is None


def test_age_of_tickets_never_depends_on_now(store):
    store.record([mail("[OPS-1] a", at(1) + timedelta(minutes=30))])
    assert store.tickets()[0].first_seen == at(1) + timedelta(minutes=30)


def test_opening_tightens_a_default_state_dir_made_world_readable(cfg, tmp_path, monkeypatch):
    # teams-login and the gui's path lookup can create it before any Store, with umask permissions.
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    from readers_digest.store import default_path

    default_path().parent.mkdir(mode=0o755)
    with Store(default_path(), cfg.rules):
        pass
    assert os.stat(default_path().parent).st_mode & 0o777 == 0o700


def test_opening_leaves_a_db_dir_chosen_with_db_alone(cfg, tmp_path):
    d = tmp_path / "shared"
    d.mkdir(mode=0o755)
    with Store(d / "state.db", cfg.rules):
        pass
    assert os.stat(d).st_mode & 0o777 == 0o755


def test_opening_an_up_to_date_db_does_not_wait_for_a_writer(store, cfg):
    import threading

    writer = sqlite3.connect(store.path, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    opened = []
    t = threading.Thread(target=lambda: opened.append(Store(store.path, cfg.rules).close()), daemon=True)
    t.start()
    t.join(5)
    writer.execute("ROLLBACK")
    writer.close()
    assert opened, "opening waited for the writer's lock"


def test_a_teams_message_later_in_the_read_positions_second_stays_unread(store):
    from dataclasses import replace

    read = at(2).replace(microsecond=300_000)
    later = replace(msg("c1", "later", 2), sent_at=at(2).replace(microsecond=800_000))
    store.record_teams([conv("c1", read_at=read)], [later])
    assert store.expire_text(at(10)) == 0
    [c], [m] = store.teams()
    assert (c.read_at, m.sent_at) == (read, later.sent_at)


# --- gone from the folder -----------------------------------------------------


def test_mark_gone_hides_mail_no_longer_in_its_folder_and_shows_it_again_when_it_returns(store):
    kept, deleted = mail("Lunch?", at(2), "<1@x>", folder="INBOX"), mail("Fwd", at(2), "<2@x>", folder="INBOX")
    store.record([kept, deleted])
    assert store.mark_gone("work", "INBOX", at(1), ["<1@x>"]) == 1
    assert [m.message_id for m in store.mail(at(1))] == ["<1@x>"]
    assert store.mark_gone("work", "INBOX", at(1), ["<1@x>"]) == 0  # gone already
    assert store.mark_gone("work", "INBOX", at(1), ["<1@x>", "<2@x>"]) == 0
    assert {m.message_id for m in store.mail(at(1))} == {"<1@x>", "<2@x>"}


def test_mark_gone_leaves_older_mail_other_folders_and_ticket_mail_alone(store):
    store.record([mail("Old", at(1), "<old@x>", folder="INBOX"), mail("Other", at(3), "<o@x>", folder="Later"),
                  mail("[OPS-1] Disk full is now Open", at(3), "<t@x>")])
    assert store.mark_gone("work", "INBOX", at(2), []) == 0
    assert store.mark_gone("work", "Tickets", at(2), []) == 0
    assert {m.message_id for m in store.mail(at(1))} == {"<old@x>", "<o@x>"}
    assert [t.id for t in store.tickets()] == ["OPS-1"]


def test_a_gone_mail_read_in_another_mail_folder_moved_there(store):
    m = mail("Lunch?", at(2), "<1@x>", folder="INBOX")
    store.record([m])
    store.mark_gone("work", "INBOX", at(1), [])
    store.record([replace(m, folder="Later", flagged=True)])
    [moved] = store.mail(at(1))
    assert (moved.folder, moved.flagged) == ("Later", True)
    assert store.mark_gone("work", "INBOX", at(1), []) == 0  # no longer INBOX's
    store.mark_gone("work", "Later", at(1), [])
    store.update_flags([replace(m, folder="Archive")])
    assert [x.folder for x in store.mail(at(1))] == ["Archive"]


def test_a_mail_still_in_its_folder_is_not_taken_by_a_copy_elsewhere(store):
    m = mail("Lunch?", at(2), "<1@x>", folder="INBOX")
    store.record([m, replace(m, folder="Later")])
    assert [x.folder for x in store.mail(at(1))] == ["INBOX"]


def test_a_version_5_db_has_no_mail_gone(tmp_path, cfg):
    db = tmp_path / "state.db"
    with Store(db, cfg.rules) as s:
        s.record([mail("Lunch?", at(1), "<1@x>", folder="INBOX")])
    downgrade(db, 5)
    with Store(db, cfg.rules) as s:
        assert [m.message_id for m in s.mail(at(1))] == ["<1@x>"]
        assert s.mark_gone("work", "INBOX", at(1), []) == 1


def test_a_snooze_keeps_the_ticket_s_state_at_and_unsnooze_ends_it(store):
    store.record([mail("[OPS-1] a is now Open", at(1)), mail("[OPS-2] b", at(1))])
    one, two = store.tickets()
    store.snooze(one, at(10))
    store.snooze(two, None)
    assert store.snoozes() == {one.key: Snooze(at(10), at(1)), two.key: Snooze(None, None)}
    store.snooze(one, None)
    assert store.snoozes()[one.key] == Snooze(None, at(1))
    assert store.unsnooze(one) and not store.unsnooze(one)
    assert list(store.snoozes()) == [two.key]


def test_a_snooze_holds_until_its_date_or_a_change_of_state():
    s = Snooze(at(10), at(1))
    t = Ticket("", "OPS-1", None, None, None, "Open", at(1), at(1), at(2), 0)
    assert s.holds(t, at(9)) and not s.holds(t, at(10))
    assert not s.holds(replace(t, state_at=at(3)), at(9))
    assert Snooze(None, at(1)).holds(t, at(30))


def test_prune_drops_the_snoozes_of_tickets_it_deletes_and_those_that_ended_before_its_cut(store):
    store.record([mail("[OPS-1] old", at(1)), mail("[OPS-2] busy", at(20)), mail("[OPS-3] busy", at(20))])
    old, busy, ended = store.tickets()
    store.snooze(old, None)
    store.snooze(busy, None)
    store.snooze(ended, at(5))
    store.prune(at(10), dry_run=True)
    assert len(store.snoozes()) == 3
    store.prune(at(10))
    assert list(store.snoozes()) == [busy.key]


def test_a_late_mail_that_moves_state_at_earlier_in_the_same_state_keeps_the_snooze(store):
    store.record([mail("[OPS-1] a is now New", at(1)), mail("[OPS-1] a is now Open", at(3))])
    [t] = store.tickets()
    store.snooze(t, None)
    store.record([mail("[OPS-1] a is now Open", at(2))])
    [t] = store.tickets()
    assert t.state_at == at(2) and store.snoozes()[t.key].holds(t, at(4))


def test_prune_drops_a_snooze_whose_ticket_is_gone(tmp_path):
    with Store(tmp_path / "state.db", make_config().rules) as s:
        s.record([mail("[OPS-1] a", at(20))])
        s.snooze(s.tickets()[0], None)
    # A rule change that reads its mail as another ticket's leaves no ticket under the snooze's key.
    other = make_config(base=CONFIG.replace("(?P<ticket>(?P<category>[A-Z]+)-\\d+)",
                                            "(?P<category>[A-Z]+)-(?P<ticket>\\d+)"))
    with Store(tmp_path / "state.db", other.rules) as s:
        assert [t.id for t in s.tickets()] == ["1"]
        s.prune(at(10))
        assert s.snoozes() == {}


def test_thread_of_gives_a_mail_gone_or_not_and_its_thread_in_its_folder_less_mail_gone(store):
    store.record([*thread(3), mail("Plan", at(1), "<other@x>", folder="Later")])
    store.mark_gone("work", "INBOX", at(1), ["<t0@x>", "<t2@x>"])
    for mid in ("<t2@x>", "<t1@x>"):
        m, mails = store.thread_of(mid)
        assert m.message_id == mid and [x.message_id for x in mails] == ["<t0@x>", "<t2@x>"]
    assert store.thread_of("<nope@x>") is None


def test_record_activities_replaces_what_is_stored_and_a_tag_lasts_while_its_activity_does(store):
    a, b = activity("1", at(1)), replace(activity("2", at(2), kind="reply", root="200"), whole=True)
    store.record_activities([b, a])
    assert store.teams_activities() == [a, b]
    store.record_tags([Tag("teams-channel:2", "me", "question", "", None)], at(2))
    store.prune(at(30))
    assert set(store.tags()) == {"teams-channel:2"}
    store.record_activities([a])
    assert store.teams_activities() == [a]
    store.prune(at(30))
    assert store.tags() == {}
