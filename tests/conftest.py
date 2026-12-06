"""Shared test data: a config with one account, a tickets and a mail folder, and two rules."""

import tomllib
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from readers_digest import config
from readers_digest.digest import threads
from readers_digest.store import Mail, Store, Tag
from readers_digest.teams.channel import Activity

CONFIG = r'''
[[account]]
name = "work"
host = "imap.example.com"
user = "alex@example.com"
password_command = ["printf", "secret"]

[[account.folder]]
name = "Tickets"
role = "tickets"

[[account.folder]]
name = "INBOX"
role = "mail"

[[rule]]
name = "reminder"
subject = '^Reminder: (?P<ticket>OPS-\d+)'
kind = "reminder"

[[rule]]
name = "update"
subject = '^\[(?P<ticket>(?P<category>[A-Z]+)-\d+)\] (?P<title>.+?)(?: is now (?P<state>.+))?$'
url = "https://tracker.example.com/{ticket}"

[digest]
focus = '^OPS$'
state_order = ["Open", "In Progress"]
'''


# CONFIG's update rule, also reading the assignee from an "Assignee: …" line of the body.
ASSIGNEE_BODY = "body = '(?m)^Assignee: (?P<assignee>.+)$'\n"


def with_assignee(extra: str = "") -> str:
    """CONFIG with its update rule reading the assignee from the body, then `extra` appended."""
    return CONFIG.replace('url = "https://tracker.example.com/{ticket}"\n',
                          'url = "https://tracker.example.com/{ticket}"\n' + ASSIGNEE_BODY, 1) + extra


# Alertmanager-style mail, listed in a section of its own; "[RESOLVED] X" closes alert X.
ALERT_RULE = r'''
[[rule]]
name = "alert"
tracker = "am"
section = "Alerts"
category = "OPS"
subject = '^\[(?P<state>FIRING|RESOLVED)(?::\d+)?\] (?P<ticket>\S+)'
'''

# A reminder about an alert of ALERT_RULE, from a rule that names no section.
ALERT_REMINDER_RULE = r'''
[[rule]]
name = "alert-reminder"
tracker = "am"
kind = "reminder"
subject = '^Still firing: (?P<ticket>\S+)'
'''


def make_config(extra: str = "", base: str = CONFIG) -> config.Config:
    """The test config, with the TOML in `extra` appended."""
    return config.parse(tomllib.loads(base + extra))


def at(day: int, hour: int = 10, month: int = 11) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=UTC)


def mail(subject: str, sent: datetime, mid: str | None = None, folder: str = "Tickets", sender: str = "t@example.com",
         body: str | None = None, head: str | None = None) -> Mail:
    """A mail as sync would hand it to the store; role follows the folder, as in CONFIG."""
    role = "tickets" if folder == "Tickets" else "mail"
    return Mail(mid or f"<{subject}|{sent.isoformat()}@test>", "work", folder, role, sent, sender, subject, body,
                head=head)


def invite(uid: str, start: datetime, minutes: int, summary: str, *extra: str, method: str = "REQUEST") -> str:
    """The text/calendar part of an invite of `method` to meeting `uid` from `start` for `minutes`; `extra` are
    more lines of its VEVENT."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"METHOD:{method}", "BEGIN:VEVENT", f"UID:{uid}", f"SUMMARY:{summary}",
             f"DTSTART:{start:%Y%m%dT%H%M%SZ}", f"DTEND:{start + timedelta(minutes=minutes):%Y%m%dT%H%M%SZ}", *extra,
             "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(lines) + "\r\n"


def thread(n: int, first: int = 1, root: str = "<t0@x>", subject: str = "Plan") -> list[Mail]:
    """`n` mails of one thread in INBOX, the first on day `first` at 10:00 and one a day after, as sync reads them.

    The first is `root` with `subject`, from ann@example.com; each other one,
    <t1@x>, <t2@x> and so on, answers it ("Re: …", References `root`), from
    bob@example.com, with the body "reply k".
    """
    out = [mail(subject, at(first), root, folder="INBOX", sender="ann@example.com", body="the plan")]
    for k in range(1, n):
        out.append(replace(mail(f"Re: {subject}", at(first + k), f"<t{k}@x>", folder="INBOX",
                                sender="bob@example.com", body=f"reply {k}"), in_reply_to=root, references=(root,)))
    return out


def mail_key(root: str, folder: str = "INBOX") -> str:
    """The Thread.key of the thread in `folder` that starts with the mail `root`."""
    return f"mail:work:{folder}:{root}"


def tag_thread(store: Store, mails: list[Mail], act: str, kind: str, summary: str = "",
               draft: str | None = None) -> str:
    """Store a tag for the one thread `mails` make, as a review that read them all would; its key."""
    [x] = threads(mails)
    store.record_tags([Tag(x.key, act, kind, summary, draft)], x.latest.sent_at,
                      {x.key: [m.message_id for m in x.mails]})
    return x.key


def activity(id: str, when: datetime, kind: str = "mention", root: str = "100", text: str = "check the rollout?",
             sender: str = "Ada Example") -> Activity:
    """An unread channel activity in Platform › Deployments, its post `id` + "0" in the thread `root`."""
    return Activity(id, kind, "19:deploys@thread.tacv2", id + "0", root, when, sender, text, "Deployments",
                    "Platform", "group-1", "tenant-1")


@pytest.fixture
def cfg() -> config.Config:
    return make_config()


@pytest.fixture
def store(tmp_path, cfg):
    with Store(tmp_path / "state.db", cfg.rules) as s:
        yield s
