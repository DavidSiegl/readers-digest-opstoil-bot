"""gui.model: what the window shows of a digest. Pure, so no GTK is needed."""

import tomllib
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest
from conftest import ALERT_REMINDER_RULE, ALERT_RULE, activity, invite, mail_key, tag_thread

from readers_digest.config import parse
from readers_digest.digest import collect
from readers_digest.gui import model
from readers_digest.store import Mail, Source, Store
from readers_digest.teams.chat import Conversation, LastMessage, Message

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=1)


def _cfg(teams: bool = False, rules: str = ""):
    """The window's test config; `rules` is TOML of [[rule]] tables tried after its own."""
    return parse({
        "account": [{"name": "work", "host": "imap.example.com", "user": "a@example.com",
                     "password_command": ["true"],
                     "folder": [{"name": "Tickets", "role": "tickets"}, {"name": "INBOX", "role": "mail"}]}],
        "rule": [{"name": "t", "subject": r"^\[(?P<ticket>T-\d+)\] (?P<title>.+?)(?: is (?P<state>\w+))?$",
                  "url": "https://tracker.example.com/{ticket}"}, *tomllib.loads(rules).get("rule", [])],
        "teams": {"enabled": teams},
    })


def test_stale_rows_name_their_categorys_days_when_categories_differ(tmp_path):
    cfg = parse({
        "account": [{"name": "work", "host": "imap.example.com", "user": "a@example.com",
                     "password_command": ["true"], "folder": [{"name": "Tickets", "role": "tickets"}]}],
        "rule": [{"name": "t", "subject": r"^\[(?P<ticket>(?P<category>[A-Z]+)-\d+)\] (?P<title>.+)$"}],
        "digest": {"stale_days": {"default": 5, "HD": 1}},
    })
    with Store(tmp_path / "state.db", cfg.rules) as store:
        store.record([_mail("<1@x>", "[HD-1] Printer", NOW - timedelta(days=2)),
                      _mail("<2@x>", "[OPS-1] Disk", NOW - timedelta(days=6))])
        [stale] = [g for g in _page(_view(store, cfg), "tickets").groups if g.title == "Stale"]
    assert [[b.text for b in r.badges] for r in stale.rows] == [["no mail for 6d, stale after 5 days"],
                                                                ["no mail for 2d, stale after 1 day"]]


def _mail(mid: str, subject: str, at: datetime, folder: str = "Tickets", body: str | None = None) -> Mail:
    role = "tickets" if folder == "Tickets" else "mail"
    return Mail(mid, "work", folder, role, at, "Sam Sender <sam@example.com>", subject, body)


@pytest.fixture
def store(tmp_path):
    with Store(tmp_path / "state.db", _cfg().rules) as s:
        yield s


def _view(store, cfg=None):
    return model.build(collect(store, cfg or _cfg(), SINCE, NOW), UTC)


def _page(v: model.View, name: str) -> model.Page:
    return next(p for p in v.pages if p.name == name)


def test_tickets_page_has_a_group_of_open_tickets_whose_state_changed_since(store):
    store.record([_mail("<1@x>", "[T-1] Disk full is Open", NOW - timedelta(days=3)),
                  _mail("<2@x>", "[T-1] Disk full is Working", NOW - timedelta(hours=3))])
    titles = [g.title for g in _page(_view(store), "tickets").groups]
    assert titles[:2] == ["New since 24.11. 12:00", "Changed since 24.11. 12:00"]
    [row] = _page(_view(store), "tickets").groups[1].rows
    assert row.key == "ticket::T-1" and row.subtitle.startswith("Working")
    assert model.Badge("changed 3h ago") in row.badges


def test_tickets_page_groups_new_state_and_closed_with_links(store):
    store.record([
        _mail("<1@x>", "[T-1] Disk full is Open", NOW - timedelta(hours=2)),
        _mail("<2@x>", "[T-2] Old one is Open", NOW - timedelta(days=8)),
        _mail("<3@x>", "[T-3] Done thing is Closed", NOW - timedelta(hours=1)),
    ])
    p = _page(_view(store), "tickets")
    titles = [g.title for g in p.groups]
    assert titles[0].startswith("New since")
    assert [r.key for r in p.groups[0].rows] == ["ticket::T-1"]
    assert "Open" in titles
    stale = next(g for g in p.groups if g.title.startswith("Stale"))
    assert [r.key for r in stale.rows] == ["ticket::T-2"]
    closed = p.groups[-1]
    assert closed.folded and [r.key for r in closed.rows] == ["ticket::T-3"]
    assert p.count == 2
    assert p.groups[0].rows[0].link == "https://tracker.example.com/T-1"
    assert model.Badge("new") in p.groups[0].rows[0].badges


def test_a_ticket_row_offers_its_rules_actions(tmp_path):
    cfg = _cfg(rules="[[rule]]\nname = \"rt\"\nsubject = '^RT #(?P<ticket>\\d+)(?: (?P<state>Resolved))?$'\n"
                     "[rule.actions]\nTake = \"https://rt.example/{ticket}?Action=Take\"\n")
    with Store(tmp_path / "state.db", cfg.rules) as store:
        store.record([_mail("<1@x>", "RT #5", NOW - timedelta(hours=1)),
                      _mail("<3@x>", "RT #6 Resolved", NOW - timedelta(hours=1)),
                      _mail("<2@x>", "[T-1] Disk full is Open", NOW - timedelta(hours=1))])
        rows = {r.key: r for g in _page(_view(store, cfg), "tickets").groups for r in g.rows}
    assert [(a.label, a.url) for a in rows["ticket::5"].actions] == [("Take", "https://rt.example/5?Action=Take")]
    assert rows["ticket::T-1"].actions == ()
    # A closed ticket has nothing left to take or resolve.
    assert rows["ticket::6"].actions == ()


def test_mail_page_opens_with_todays_meetings_when_there_are_any(store):
    assert [g.title for g in _page(_view(store), "mail").groups] == ["work/INBOX"]
    url = "https://zoom.us/j/123"
    calendars = [invite("a", NOW + timedelta(hours=2), 30, "Retro", "ORGANIZER:mailto:kim@example.com",
                        f"DESCRIPTION:Join {url}"),
                 invite("b", NOW - timedelta(hours=1), 60, "Sync", "RRULE:FREQ=YEARLY")]
    store.record([replace(_mail(f"<i{n}@x>", "Invite", SINCE, "INBOX"), calendar=c) for n, c in enumerate(calendars)])
    today = _page(_view(store), "mail").groups[0]
    assert today.title == "Today"
    assert [(r.title, r.subtitle, r.link) for r in today.rows] == [
        ("11:00–12:00 Sync", "recurring, check your calendar", None),
        ("14:00–14:30 Retro", "kim@example.com", url),
    ]


def test_mail_page_splits_by_tag_and_folds_noise(store):
    asked = _mail("<a@x>", "Please review", NOW - timedelta(hours=3), "INBOX", "can you look?")
    news = _mail("<b@x>", "Newsletter", NOW - timedelta(hours=2), "INBOX", "news")
    store.record([asked, news, _mail("<c@x>", "Unreviewed", NOW - timedelta(hours=1), "INBOX", "hm")])
    tag_thread(store, [asked], "me", "request", "Sam wants a review", "Hi Sam, …")
    tag_thread(store, [news], "nobody", "noise")
    v = _view(store)
    p = _page(v, "mail")
    by_title = {g.title: g for g in p.groups}
    mine = by_title["work/INBOX · for you"].rows
    assert [r.key for r in mine] == [mail_key("<a@x>")] and mine[0].warn and mine[0].draft == "Hi Sam, …"
    assert mine[0].details[0] == "Sam wants a review"
    assert mine[0].reply == model.Reply("sam@example.com", "Re: Please review")
    assert [r.key for r in by_title["work/INBOX"].rows] == [mail_key("<c@x>")]
    assert model.Badge("not reviewed") in by_title["work/INBOX"].rows[0].badges
    assert by_title["work/INBOX · FYI / noise"].folded
    assert p.count == 1
    assert f"mail {mail_key('<a@x>')} <a@x>" in v.actions


def test_mail_read_again_as_answered_leaves_for_you_and_flagged_mail_joins_it(store):
    asked = _mail("<a@x>", "Please review", NOW - timedelta(hours=3), "INBOX", "can you look?")
    fyi = _mail("<b@x>", "Newsletter", NOW - timedelta(hours=2), "INBOX", "news")
    store.record([asked, fyi])
    tag_thread(store, [asked], "me", "request")
    tag_thread(store, [fyi], "nobody", "noise")
    assert [r.key for r in _groups(store)["work/INBOX · for you"].rows] == [mail_key("<a@x>")]
    # The next sync reads both again: the reader has answered one and flagged the other.
    store.record([replace(asked, answered=True), replace(fyi, flagged=True)])
    groups = _groups(store)
    [flagged] = groups["work/INBOX · for you"].rows
    [answered] = groups["work/INBOX"].rows
    assert flagged.key == mail_key("<b@x>") and model.Badge("flagged", warn=True) in flagged.badges
    assert answered.key == mail_key("<a@x>") and model.Badge("answered") in answered.badges
    assert _page(_view(store), "mail").count == 1


def test_a_thread_is_one_row_with_its_mails_oldest_first(store):
    root = _mail("<r@x>", "Plan", NOW - timedelta(hours=5), "INBOX", "the plan")
    replies = [replace(_mail(f"<{k}@x>", "Re: Plan", NOW - timedelta(hours=5 - k), "INBOX", f"reply {k}"),
                       references=("<r@x>",)) for k in range(1, 5)]
    store.record([root, *replies])
    [row] = _groups(store)["work/INBOX"].rows
    assert (row.title, row.key) == ("Plan", mail_key("<r@x>"))
    assert model.Badge("5 mails") in row.badges
    assert [line for line in row.details if line.startswith("reply") or line == "the plan"] == [
        "the plan", "reply 1", "reply 2", "reply 3", "reply 4"]


def _groups(store) -> dict:
    return {g.title: g for g in _page(_view(store), "mail").groups}


def test_empty_mail_folder_still_listed(store):
    assert [g.title for g in _page(_view(store), "mail").groups] == ["work/INBOX"]


def test_a_mail_row_has_a_reply_only_with_a_draft_and_a_sender_address(store):
    drafted = _mail("<a@x>", "Re: Please review", NOW - timedelta(hours=3), "INBOX", "can you look?")
    undrafted = _mail("<b@x>", "Lunch?", NOW - timedelta(hours=2), "INBOX", "12?")
    nameless = replace(_mail("<c@x>", "Odd", NOW - timedelta(hours=1), "INBOX", "?"), sender="undisclosed")
    store.record([drafted, undrafted, nameless])
    tag_thread(store, [drafted], "me", "request", "", "Sure.")
    tag_thread(store, [undrafted], "me", "request")
    tag_thread(store, [nameless], "me", "request", "", "Who?")
    rows = {r.key: r for g in _page(_view(store), "mail").groups for r in g.rows}
    # Re: once: the subject already has it.
    assert rows[mail_key("<a@x>")].reply == model.Reply("sam@example.com", "Re: Please review")
    assert rows[mail_key("<b@x>")].reply is None
    assert rows[mail_key("<c@x>")].reply is None and rows[mail_key("<c@x>")].draft == "Who?"


@pytest.mark.parametrize("subject, expected", [
    ("Disk full", "Re: Disk full"),
    ("RE: Disk full", "RE: Disk full"),
    ("AW: Platte voll", "AW: Platte voll"),
    ("Aw: missed the train", "Re: Aw: missed the train"),
    ("Re:Disk", "Re:Disk"),
    ("Reply needed", "Re: Reply needed"),
    ("", "Re: "),
])
def test_reply_subject_says_re_once(subject, expected):
    assert model.reply_subject(subject) == expected


def test_reply_uri_is_a_mailto_uri_with_everything_percent_encoded():
    uri = model.reply_uri(model.Reply("a+b@example.com", "Re: 50% & more?"), "Hi,\nyes & no.\r\nBye")
    assert uri == ("mailto:a%2Bb@example.com?subject=Re%3A%2050%25%20%26%20more%3F"
                   "&body=Hi%2C%0D%0Ayes%20%26%20no.%0D%0ABye")


def test_reply_uri_cannot_be_given_more_recipients_or_fields_by_the_address():
    uri = model.reply_uri(model.Reply("x@y?cc=evil@z&bcc=w@v", "s"), "")
    assert uri == "mailto:x@y%3Fcc%3Devil@z%26bcc%3Dw@v?subject=s&body="


def test_teams_page_only_when_enabled(tmp_path):
    cfg = _cfg(teams=True)
    with Store(tmp_path / "t.db", cfg.rules) as s:
        conv = Conversation("19:c@thread", "1:1", "", NOW, "tenant", True, NOW - timedelta(hours=2))
        msg = Message("19:c@thread", "m1", NOW - timedelta(hours=1), "8:orgid:o", "Pat", "ping", False, False)
        s.record_teams([conv], [msg])
        s.mark_ok(Source.TEAMS, NOW)
        v = _view(s, cfg)
        assert [p.name for p in _view(s).pages] == ["tickets", "mail"]
    p = _page(v, "teams")
    (row,) = p.groups[0].rows
    assert row.title == "Pat · 1:1"
    assert row.link.startswith("https://teams.microsoft.com/l/chat/")
    assert p.count == 1
    assert "unread in Teams" in model.summary(v)


def test_teams_page_lists_chats_waiting_for_a_reply_after_the_unread_ones(tmp_path):
    cfg = _cfg(teams=True)
    with Store(tmp_path / "t.db", cfg.rules) as s:
        sent = NOW - timedelta(days=1)
        s.record_teams([Conversation("19:w@x", "1:1", "Pat", sent, None, False, None,
                                     LastMessage("m9", sent, "Pat", False))], [])
        s.mark_ok(Source.TEAMS, NOW)
        v = _view(s, cfg)
    p = _page(v, "teams")
    assert [g.title for g in p.groups] == ["Unread in Teams", "Waiting for your reply", "In Teams channels"]
    (row,) = p.groups[1].rows
    assert (row.title, row.subtitle) == ("Pat · 1:1", "24.11. 12:00 · Pat")
    assert p.count == 0
    # Listed, not announced: no action lights the tray.
    assert not any("19:w@x" in a for a in v.actions)


def test_failed_sync_is_a_banner_and_an_action(store):
    store.mark_failed(Source.MAIL, NOW, "IMAP: LOGIN rejected")
    v = _view(store)
    assert v.banners and "LOGIN rejected" in v.banners[0]
    assert any(a.startswith("mail failed") for a in v.actions)
    assert v.title == "Never synced"
    assert model.summary(v).splitlines()[0] == "0 open tickets"


def test_a_teams_failure_wanting_a_login_offers_one_while_teams_is_read(tmp_path):
    with Store(tmp_path / "state.db", _cfg().rules) as s:
        s.mark_failed(Source.TEAMS, NOW, "Microsoft wants the password", error_wants_login=True)
        assert _view(s, _cfg(teams=True)).teams_login
        assert not _view(s, _cfg()).teams_login
        s.mark_failed(Source.TEAMS, NOW + timedelta(minutes=1), "Teams did not load")
        assert not _view(s, _cfg(teams=True)).teams_login


def test_code_stamp_changes_when_a_module_is_replaced_added_or_removed(tmp_path):
    from readers_digest.gui import code_stamp

    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "a.py").write_text("x = 1\n")
    (tmp_path / "pkg" / "sub" / "b.py").write_text("y = 1\n")
    first = code_stamp(tmp_path / "pkg")
    assert first is not None and code_stamp(tmp_path / "pkg") == first
    (tmp_path / "pkg" / "sub" / "b.py").write_text("y = 22\n")
    second = code_stamp(tmp_path / "pkg")
    assert second != first
    (tmp_path / "pkg" / "c.py").write_text("")
    assert code_stamp(tmp_path / "pkg") != second
    (tmp_path / "pkg" / "c.py").unlink()
    assert code_stamp(tmp_path / "pkg") == second


def test_code_stamp_is_none_for_a_package_mid_install(tmp_path):
    from readers_digest.gui import code_stamp

    assert code_stamp(tmp_path / "gone") is None
    (tmp_path / "empty").mkdir()
    assert code_stamp(tmp_path / "empty") is None


def test_code_stamp_of_a_zip_archive_changes_when_it_is_replaced(tmp_path):
    from readers_digest.gui import code_stamp

    pyz = tmp_path / "readers-digest.pyz"
    pyz.write_bytes(b"one")
    first = code_stamp(pyz)
    assert first is not None and code_stamp(pyz) == first
    pyz.write_bytes(b"three")
    assert code_stamp(pyz) != first
    pyz.unlink()
    assert code_stamp(pyz) is None


def test_snoozed_tickets_are_listed_only_in_a_folded_snoozed_group_offering_unsnooze(store):
    store.record([_mail("<1@x>", "[T-1] Disk full is Open", NOW - timedelta(hours=3)),
                  _mail("<2@x>", "[T-2] Slow is Open", NOW - timedelta(hours=2))])
    one, two = store.tickets()
    store.snooze(one, None)
    store.snooze(two, datetime(2026, 11, 27, tzinfo=UTC))
    v = _view(store)
    groups = {g.title: g for g in _page(v, "tickets").groups}
    snoozed = groups.pop("Snoozed")
    assert snoozed.folded and all(not g.rows for g in groups.values())
    assert [(r.key, r.ticket, r.snoozed, r.badges) for r in snoozed.rows] == [
        ("ticket::T-1", ":T-1", True, (model.Badge("for good"),)),
        ("ticket::T-2", ":T-2", True, (model.Badge("until 27.11."),))]
    assert v.footer.endswith(" · 2 snoozed")


def test_a_snoozed_rows_date_names_its_year_when_it_is_not_this_years(store):
    store.record([_mail("<1@x>", "[T-1] Disk full is Open", NOW - timedelta(hours=3))])
    [one] = store.tickets()
    store.snooze(one, datetime(2027, 1, 15, tzinfo=UTC))
    [snoozed] = [g for g in _page(_view(store), "tickets").groups if g.title == "Snoozed"]
    assert snoozed.rows[0].badges == (model.Badge("until 15.01.2027"),)


def test_a_reopened_tickets_row_has_a_badge_saying_how_often_open_snoozed_or_closed(store):
    for n, last in ((1, "Open"), (2, "Open"), (3, "Closed")):
        store.record([_mail(f"<{n}a@x>", f"[T-{n}] CPU is Open", NOW - timedelta(hours=4)),
                      _mail(f"<{n}b@x>", f"[T-{n}] CPU is Resolved", NOW - timedelta(hours=3)),
                      _mail(f"<{n}c@x>", f"[T-{n}] CPU is Open", NOW - timedelta(hours=2)),
                      _mail(f"<{n}d@x>", f"[T-{n}] CPU is {last}", NOW - timedelta(hours=1))])
    store.snooze(store.tickets()[1], None)
    groups = {g.title: g for g in _page(_view(store), "tickets").groups}
    rows = {r.key: r for g in groups.values() for r in g.rows}
    assert [r.key for r in groups["Snoozed"].rows] == ["ticket::T-2"]
    assert all(model.Badge("reopened 1×") in rows[f"ticket::T-{n}"].badges for n in (1, 2, 3))


def test_a_section_is_a_group_of_its_open_tickets_then_those_closed_since(tmp_path):
    cfg = _cfg(rules=ALERT_RULE)
    with Store(tmp_path / "state.db", cfg.rules) as store:
        store.record([_mail("<1@x>", "[FIRING:1] HighCPU", NOW - timedelta(hours=3)),
                      _mail("<2@x>", "[FIRING:1] OldDisk", NOW - timedelta(hours=3)),
                      _mail("<3@x>", "[RESOLVED] OldDisk", NOW - timedelta(hours=2))])
        v = _view(store, cfg)
    page = _page(v, "tickets")
    [alerts] = [g for g in page.groups if g.title == "Alerts"]
    assert [(r.key, r.ticket) for r in alerts.rows] == [("ticket:am:HighCPU", "am:HighCPU"),
                                                        ("ticket:am:OldDisk", None)]
    assert page.count == 1 and "ticket:am:HighCPU" in v.actions
    assert all(r.key == "" or "am:" not in r.key for g in page.groups if g.title != "Alerts" for r in g.rows)


def test_a_sections_ticket_that_opened_since_is_new_and_its_reminders_light_the_tray(tmp_path):
    cfg = _cfg(rules=ALERT_RULE + ALERT_REMINDER_RULE)
    with Store(tmp_path / "state.db", cfg.rules) as store:
        store.record([_mail("<1@x>", "[FIRING:1] HighCPU", NOW - timedelta(hours=3)),
                      _mail("<2@x>", "Still firing: HighCPU", NOW - timedelta(hours=2))])
        v = _view(store, cfg)
    [row] = [r for g in _page(v, "tickets").groups if g.title == "Alerts" for r in g.rows]
    assert model.Badge("new") in row.badges
    assert "reminders ticket:am:HighCPU 1" in v.actions


def test_open_rows_offer_snooze_and_closed_rows_do_not(store):
    store.record([_mail("<1@x>", "[T-1] Disk full is Open", NOW - timedelta(hours=3)),
                  _mail("<2@x>", "[T-2] Slow is Closed", NOW - timedelta(hours=2))])
    rows = {r.key: r for g in _page(_view(store), "tickets").groups for r in g.rows}
    assert (rows["ticket::T-1"].ticket, rows["ticket::T-1"].snoozed) == (":T-1", False)
    assert rows["ticket::T-2"].ticket is None


def test_snooze_choices_are_tomorrow_next_monday_and_for_good_at_local_midnight():
    tz = timezone(timedelta(hours=1))
    wednesday = datetime(2026, 11, 25, 23, 30, tzinfo=tz)
    assert model.snooze_choices(wednesday, tz) == (
        ("Until tomorrow", datetime(2026, 11, 26, tzinfo=tz)),
        ("Until next Monday", datetime(2026, 11, 30, tzinfo=tz)),
        ("For good", None))
    monday = datetime(2026, 11, 30, 9, tzinfo=tz)
    assert model.snooze_choices(monday, tz)[1] == ("Until next Monday", datetime(2026, 12, 7, tzinfo=tz))
    # On a Sunday tomorrow is a Monday: next Monday is the one after it.
    sunday = datetime(2026, 11, 29, 9, tzinfo=tz)
    assert model.snooze_choices(sunday, tz)[:2] == (("Until tomorrow", datetime(2026, 11, 30, tzinfo=tz)),
                                                    ("Until next Monday", datetime(2026, 12, 7, tzinfo=tz)))


def test_snooze_commands_name_the_ticket_as_the_cli_does_and_the_snooze_chosen():
    tz = timezone(timedelta(hours=1))
    until = datetime(2026, 11, 26, tzinfo=tz)
    assert model.snooze_command(":T-1", until, tz) == (
        "snooze T-1 until 26.11.2026", ["snooze", ":T-1", "--until", "2026-11-26T00:00:00+01:00"])
    assert model.snooze_command("hr:12", None, tz) == ("snooze hr:12 for good", ["snooze", "hr:12", "--for-good"])
    assert model.unsnooze_command(":T-1") == ("unsnooze T-1", ["unsnooze", ":T-1"])


def test_a_channel_thread_is_a_row_on_the_teams_page_and_an_action(tmp_path):
    cfg = _cfg(teams=True)
    with Store(tmp_path / "t.db", cfg.rules) as s:
        s.record_activities([activity("1", NOW - timedelta(hours=1))])
        s.mark_ok(Source.TEAMS, NOW)
        v = _view(s, cfg)
    p = _page(v, "teams")
    (row,) = p.groups[2].rows
    assert (row.title, row.subtitle) == ("Platform › Deployments", "25.11. 11:00 · Ada Example (mentioned you): "
                                         "check the rollout?")
    assert row.link.startswith("https://teams.microsoft.com/l/message/") and row.key == "teams-channel:1"
    assert p.count == 1
    assert "teams teams-channel:1" in v.actions
