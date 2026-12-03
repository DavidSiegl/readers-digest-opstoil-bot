"""Shared test data: a config with one account, a tickets and a mail folder, and two rules."""

import tomllib
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from readers_digest import config
from readers_digest.store import Mail, Store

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


@pytest.fixture
def cfg() -> config.Config:
    return make_config()


@pytest.fixture
def store(tmp_path, cfg):
    with Store(tmp_path / "state.db", cfg.rules) as s:
        yield s
