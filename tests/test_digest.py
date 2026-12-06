from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest
from conftest import (
    ALERT_RULE,
    CONFIG,
    activity,
    at,
    invite,
    mail,
    mail_key,
    make_config,
    tag_thread,
    thread,
    with_assignee,
)

from readers_digest.digest import (
    Thread,
    clean,
    collect,
    focus_known,
    format_digest,
    in_focus,
    mail_group,
    previous_working_day,
    sender_name,
    thread_tag,
    threads,
)
from readers_digest.store import Source, Store, Tag, Ticket
from readers_digest.teams.chat import Conversation, LastMessage, Message


def ids(tickets):
    return [t.id for t in tickets]


def test_open_tickets_are_grouped_by_state_order_then_by_name_then_stateless(store, cfg):
    store.record([
        mail("[OPS-1] a is now Waiting", at(1)),
        mail("[OPS-2] b is now In Progress", at(2)),
        mail("[OPS-3] c is now Open", at(3)),
        mail("[OPS-4] d is now Blocked", at(4)),
        mail("Reminder: OPS-5", at(5)),
        mail("[OPS-6] f is now Open", at(6)),
    ])
    d = collect(store, cfg, at(1), at(10))
    assert [(s, ids(ts)) for s, ts in d.open_by_state] == [
        ("Open", ["OPS-3", "OPS-6"]), ("In Progress", ["OPS-2"]),
        ("Blocked", ["OPS-4"]), ("Waiting", ["OPS-1"]), (None, ["OPS-5"]),
    ]


def test_states_that_differ_only_in_case_form_one_group(store, cfg):
    store.record([mail("[OPS-1] a is now open", at(1)), mail("[OPS-2] b is now OPEN", at(2)),
                  mail("[OPS-3] c is now blocked", at(3)), mail("[OPS-4] d is now Blocked", at(4))])
    d = collect(store, cfg, at(1), at(5))
    assert [(s, ids(ts)) for s, ts in d.open_by_state] == [("Open", ["OPS-1", "OPS-2"]),
                                                          ("blocked", ["OPS-3", "OPS-4"])]


def test_a_ticket_with_no_state_is_listed_under_state_unknown(store, cfg):
    store.record([mail("[OPS-1] Disk full", at(1))])
    text = format_digest(collect(store, cfg, at(1), at(2)), UTC)
    assert "### State unknown (1)" in text
    assert "OPS-1](<https://tracker.example.com/OPS-1>) · Disk full · OPS · open 1d" in text


def test_focus_hides_other_categories_but_keeps_unknown_ones(store, cfg):
    store.record([mail("[OPS-1] mine", at(1)), mail("[DEV-1] theirs", at(1)), mail("Reminder: OPS-2", at(1))])
    focused = collect(store, cfg, at(1), at(2))
    assert sorted(t.id for _, ts in focused.open_by_state for t in ts) == ["OPS-1", "OPS-2"]
    # Out-of-focus tickets are not part of the footer's "Not shown" count, which is only the window's.
    assert focused.hidden == 0
    everything = collect(store, cfg, at(1), at(2), focus_only=False)
    assert "DEV-1" in [t.id for _, ts in everything.open_by_state for t in ts]
    assert format_digest(everything, UTC).startswith("# All tickets, ")


# (category, assignee) of a ticket -> (in_focus, focus_known) under focus '^OPS$' and focus_assignee '^kim$'.
@pytest.mark.parametrize("category, assignee, focused, known", [
    ("OPS", "Kim", True, True), ("OPS", "Sam", False, True), ("DEV", "Kim", False, True),
    ("OPS", None, True, True), (None, "Kim", True, False), (None, "Sam", False, False), (None, None, True, False),
    ("DEV", None, False, True),
])
def test_a_ticket_is_in_focus_when_each_focus_finds_it_or_does_not_know(category, assignee, focused, known):
    s = make_config("focus_assignee = '^kim$'\n").digest
    t = replace(Ticket("", "OPS-1", None, None, category, None, None, at(1), at(1), 0), assignee=assignee)
    assert (in_focus(t, s), focus_known(t, s)) == (focused, known)


@pytest.mark.parametrize("category, assignee", [("DEV", None), (None, "Sam"), ("DEV", "Sam")])
def test_without_a_focus_every_ticket_is_in_it_and_known_to_be(category, assignee):
    s = make_config().digest
    s = replace(s, focus=None)
    t = replace(Ticket("", "OPS-1", None, None, category, None, None, at(1), at(1), 0), assignee=assignee)
    assert in_focus(t, s) and focus_known(t, s)


def test_focus_assignee_leaves_out_tickets_assigned_to_others(tmp_path):
    cfg = make_config("focus_assignee = '^kim$'\n", base=with_assignee())
    with Store(tmp_path / "state.db", cfg.rules) as s:
        s.record([mail("[OPS-1] mine", at(1), head="Assignee: Kim"),
                  mail("[OPS-2] theirs", at(1), head="Assignee: Sam"), mail("[OPS-3] nobody's yet", at(1))])
        d = collect(s, cfg, at(1), at(2))
    assert sorted(t.id for _, ts in d.open_by_state for t in ts) == ["OPS-1", "OPS-3"]


def test_quiet_tickets_are_stale_and_quieter_ones_leave_the_window_and_are_counted(store, cfg):
    store.record([mail("[OPS-1] gone quiet", at(1)), mail("[OPS-2] quiet", at(14)), mail("[OPS-3] busy", at(18))])
    d = collect(store, cfg, at(19), at(20))
    assert ids(d.stale) == ["OPS-2"]
    assert sorted(t.id for _, ts in d.open_by_state for t in ts) == ["OPS-2", "OPS-3"]
    assert d.hidden == 1
    text = format_digest(d, UTC)
    assert "## Stale: no mail for 5 days or more (1)" in text and "last mail 6d ago" in text
    assert "Not shown: 1 open ticket with no mail in the last 14 days" in text


def test_each_category_has_its_own_stale_and_window_days(store):
    cfg = make_config("[digest]\nstale_days = { default = 5, dev = 1 }\nwindow_days = { default = 14, DEV = 3 }\n",
                      CONFIG.split("[digest]")[0])
    store.record([mail("[OPS-1] quiet", at(17)), mail("[DEV-1] quiet", at(17)), mail("[DEV-2] gone", at(16))])
    d = collect(store, cfg, at(19), at(19, 12))
    assert ids(d.stale) == ["DEV-1"] and d.hidden == 1
    assert sorted(t.id for _, ts in d.open_by_state for t in ts) == ["DEV-1", "OPS-1"]
    text = format_digest(d, UTC)
    assert "## Stale (1)" in text and "last mail 2d ago · stale after 1 day" in text
    assert "Not shown: 1 open ticket with no mail within their category's window" in text


def test_an_open_ticket_whose_state_changed_since_is_listed_once_under_changed_since(store, cfg):
    store.record([
        mail("[OPS-1] moved is now Open", at(1)), mail("[OPS-1] moved is now In Progress", at(3, 9)),
        mail("[OPS-2] early is now Open", at(1)), mail("[OPS-2] early is now Blocked", at(2, 9)),
        mail("[OPS-3] same is now Open", at(1)), mail("[OPS-3] same is now Open", at(3)),
        mail("[OPS-4] fresh is now Open", at(3)), mail("[OPS-4] fresh is now Blocked", at(3, 11)),
        mail("[OPS-5] done is now Open", at(1)), mail("[OPS-5] done is now Closed", at(3)),
        mail("[OPS-6] named is now Waiting", at(2, 12)),
        mail("[OPS-6] named", at(1)),
    ])
    d = collect(store, cfg, at(2, 10), at(4))
    assert ids(d.changed) == ["OPS-6", "OPS-1"]
    text = format_digest(d, UTC)
    section = text.split("## Changed since 2026-11-02 10:00 (2)\n\n")[1].split("\n\n")[0]
    assert section.splitlines() == [
        "- [OPS-6](<https://tracker.example.com/OPS-6>) · named · OPS · Waiting since 2026-11-02 12:00",
        "- [OPS-1](<https://tracker.example.com/OPS-1>) · moved · OPS · In Progress since 2026-11-03 09:00",
    ]
    assert text.index("## New since") < text.index("## Changed since") < text.index("## Stale")


def test_a_ticket_line_links_its_actions_after_what_it_says(tmp_path):
    cfg = make_config("[[rule]]\nname = \"rt\"\n"
                      "subject = '^RT #(?P<ticket>\\d+) (?P<title>.+?)(?: is (?P<state>Resolved))?$'\n"
                      "[rule.actions]\n\"Take [it]\" = \"https://rt.example/{ticket}?Action=Take\"\n"
                      "Reply = \"https://rt.example/{ticket}?Action=Respond\"\n")
    with Store(tmp_path / "state.db", cfg.rules) as s:
        s.record([mail("RT #5 Printer jammed", at(1)), mail("RT #6 Toner is Resolved", at(1)),
                  mail("[OPS-1] Disk is now Closed", at(1))])
        text = format_digest(collect(s, cfg, at(1), at(2)), UTC)
    assert ("- 5 · Printer jammed · unknown category · open 1d · [Take \\[it\\]](<https://rt.example/5?Action=Take>)"
            " · [Reply](<https://rt.example/5?Action=Respond>)") in text
    assert "- [OPS-1](<https://tracker.example.com/OPS-1>) · Disk · OPS · Closed\n" in text
    # A closed ticket has nothing left to take or resolve.
    assert "- 6 · Toner · unknown category · Resolved\n" in text


def test_tickets_closed_since_are_listed_and_older_closed_ones_are_not(store, cfg):
    store.record([
        mail("[OPS-1] early is now Closed", at(1)),
        mail("[OPS-2] late is now In Progress", at(1)),
        mail("[OPS-2] late is now Resolved", at(3)),
        mail("[OPS-3] still open", at(3)),
    ])
    d = collect(store, cfg, at(2), at(4))
    assert ids(d.closed) == ["OPS-2"]
    assert ids(t for _, ts in d.open_by_state for t in ts) == ["OPS-3"]
    assert d.closed[0].url == "https://tracker.example.com/OPS-2"


def test_links_come_from_the_url_template_of_the_rule_that_read_the_ticket(store, cfg):
    store.record([mail("[OPS-1] has a page", at(1)), mail("Reminder: OPS-2", at(1))])
    d = collect(store, cfg, at(1), at(2))
    assert {t.id: t.url for t in d.new} == {"OPS-1": "https://tracker.example.com/OPS-1", "OPS-2": None}
    text = format_digest(d, UTC)
    assert "- [OPS-1](<https://tracker.example.com/OPS-1>)" in text
    assert "- OPS-2 · (no title) · unknown category · open 1d · 1 reminder" in text


def test_a_failed_mail_sync_shows_a_banner_with_the_last_good_one(store, cfg):
    assert "failed" not in format_digest(collect(store, cfg, at(1), at(3)), UTC)
    store.mark_ok(Source.MAIL, at(1))
    store.mark_failed(Source.MAIL, at(2), "IMAP:\n down")
    text = format_digest(collect(store, cfg, at(1), at(3)), UTC)
    assert "> **Last mail sync failed** at 2026-11-02 10:00: IMAP: down\n" in text
    assert "> The data below is from the last successful sync, 2026-11-01 10:00." in text


def test_a_banner_for_a_sync_that_never_succeeded(store, cfg):
    store.mark_failed(Source.MAIL, at(2), "no route")
    text = format_digest(collect(store, cfg, at(1), at(3)), UTC)
    assert "> None has succeeded yet." in text and "Last successful sync: never" in text


def test_previous_working_day_skips_the_weekend():
    plus_one = timezone(timedelta(hours=1))
    monday, tuesday = datetime(2026, 11, 30, 9, tzinfo=plus_one), datetime(2026, 11, 24, 9, tzinfo=plus_one)
    assert previous_working_day(monday, plus_one) == datetime(2026, 11, 27, tzinfo=plus_one)
    assert previous_working_day(tuesday, plus_one) == datetime(2026, 11, 23, tzinfo=plus_one)
    for weekend_day in (28, 29):
        now = datetime(2026, 11, weekend_day, 9, tzinfo=plus_one)
        assert previous_working_day(now, plus_one) == datetime(2026, 11, 27, tzinfo=plus_one)


def test_previous_working_day_starts_at_midnight_across_a_dst_change():
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")  # summer time from Sunday 8 March 2026
    since = previous_working_day(datetime(2026, 3, 9, 9, tzinfo=ny), ny)
    assert since == datetime(2026, 3, 6, tzinfo=ny) and since.utcoffset() == timedelta(hours=-5)


def test_mail_group_puts_the_readers_mail_first_and_fyi_noise_last():
    def tag(act, kind):
        return Tag("k", act, kind, "", None)

    m = Thread((mail("Lunch?", at(1), "<l@x>", folder="INBOX"),))
    assert mail_group(m, None) == 1
    assert mail_group(m, tag("me", "noise")) == 0
    assert mail_group(m, tag("nobody", "fyi")) == mail_group(m, tag("nobody", "noise")) == 2
    assert mail_group(m, tag("team", "fyi")) == mail_group(m, tag("nobody", "question")) == 1


def test_answered_mail_is_not_for_you_and_flagged_mail_is_whatever_its_tag():
    def tag(act, kind):
        return Tag("k", act, kind, "", None)

    m = mail("Lunch?", at(1), "<l@x>", folder="INBOX")
    answered, flagged = Thread((replace(m, answered=True),)), Thread((replace(m, flagged=True),))
    assert mail_group(answered, tag("me", "question")) == 1
    assert mail_group(answered, tag("nobody", "fyi")) == 2
    assert mail_group(flagged, None) == mail_group(flagged, tag("nobody", "noise")) == 0
    assert mail_group(Thread((replace(m, answered=True, flagged=True),)), tag("me", "question")) == 0


def test_a_thread_is_answered_by_its_latest_mail_and_flagged_by_any():
    first, *rest = thread(3)
    me = Tag("k", "me", "question", "", None)
    assert mail_group(Thread((replace(first, answered=True), *rest)), me) == 0
    assert mail_group(Thread((first, rest[0], replace(rest[1], answered=True))), me) == 1
    assert mail_group(Thread((replace(first, flagged=True), *rest)), None) == 0


def test_threads_group_by_folder_and_thread_newest_first():
    plan = thread(3)
    other = mail("Lunch?", at(2, 12), "<l@x>", folder="INBOX")
    elsewhere = replace(plan[1], message_id="<copy@x>", folder="Later")
    got = threads([other, *reversed(plan), elsewhere])
    assert [[m.message_id for m in x.mails] for x in got] == [
        ["<t0@x>", "<t1@x>", "<t2@x>"], ["<l@x>"], ["<copy@x>"]]
    assert (got[0].key, got[0].subject, got[0].latest.message_id) == (mail_key("<t0@x>"), "Plan", "<t2@x>")
    assert got[2].key == mail_key("<t0@x>", "Later")


def test_new_mail_is_listed_by_group_with_its_tag_and_summary(store, cfg):
    news = mail("Newsletter", at(2), "<n@x>", folder="INBOX", sender="News <news@example.com>")
    asked = mail("Please review", at(4), "<r@x>", folder="INBOX", sender="Sam Sender <sam@example.com>")
    store.record([news, mail("Lunch?", at(3), "<l@x>", folder="INBOX", sender="bob@example.com"), asked])
    tag_thread(store, [asked], "me", "request", "Sam wants\na review")
    tag_thread(store, [news], "nobody", "noise")
    text = format_digest(collect(store, cfg, at(1), at(5)), UTC)
    section = text.split("## New mail in work/INBOX since 2026-11-01 10:00 (3)\n\n")[1].split("\n\n---")[0]
    assert section.splitlines() == [
        "- 2026-11-04 10:00 · [me · request] · Sam Sender · Please review",
        "  - Sam wants a review",
        "- 2026-11-03 10:00 · bob@example.com · Lunch?",
        "",
        "FYI / noise (1):",
        "",
        "- 2026-11-02 10:00 · [nobody · noise] · News · Newsletter",
    ]


def test_a_thread_is_one_line_with_its_latest_mail_and_how_many_it_holds(store, cfg):
    five = thread(5)
    store.record([*five, mail("Lunch?", at(3), "<l@x>", folder="INBOX", sender="bob@example.com")])
    tag_thread(store, five, "me", "question", "Bob asks about the plan")
    text = format_digest(collect(store, cfg, at(1), at(6)), UTC)
    section = text.split("## New mail in work/INBOX since 2026-11-01 10:00 (2)\n\n")[1].split("\n\n---")[0]
    assert section.splitlines() == [
        "- 2026-11-05 10:00 · [me · question] · bob@example.com · Plan · 5 mails",
        "  - Bob asks about the plan",
        "- 2026-11-03 10:00 · bob@example.com · Lunch?",
    ]


def test_clean_keeps_text_from_others_on_one_line():
    assert clean("  Disk\r\nfull\n\n\tagain ") == "Disk full again"
    assert sender_name('"Bob\nBuilder" <bob@example.com>') == "Bob Builder"
    assert sender_name("") == "(no sender)"


def test_clean_drops_control_characters_that_a_terminal_would_obey():
    assert clean("Ticket \x1b]0;pwned\x07\x1b[2J done\x9b") == "Ticket ]0;pwned [2J done"


def test_format_digest_renders_every_section(store):
    cfg = make_config("[teams]\nenabled = true\n")
    store.record([mail("[OPS-1] new one", at(3)), mail("[OPS-2] x is now Done", at(3)), mail("Weekly report", at(3)),
                  mail("Hi", at(3), folder="INBOX")])
    store.mark_ok(Source.MAIL, at(3))
    store.mark_ok(Source.TEAMS, at(3))
    text = format_digest(collect(store, cfg, at(2), at(4)), UTC)
    for heading in ["# Tickets in focus, 2026-11-04 10:00", "## Open (1)", "### State unknown (1)",
                    "## New since 2026-11-02 10:00 (1)", "## Stale: no mail for 5 days or more (0)",
                    "## Closed since 2026-11-02 10:00 (1)", "## New mail in work/INBOX since 2026-11-02 10:00 (1)",
                    "## Unread in Teams (0)", "## In Teams channels (0)",
                    "Last successful sync: 2026-11-03 10:00 · Unparsed subjects: 1"
                    " · Last Teams read: 2026-11-03 10:00", "- Weekly report"]:
        assert heading in text, heading
    # No invites, no Today: the digest does not claim a free day.
    assert "## Today" not in text
    assert text.endswith("\n")


def test_a_read_unanswered_1to1_chat_waits_for_a_reply_until_answered(store):
    cfg = make_config("[teams]\nenabled = true\nreply_after_hours = 4\n")
    store.mark_ok(Source.TEAMS, at(4))

    def waiting_lines(last_id: str, mine: bool = False, hour: int = 5) -> list[str]:
        sent = at(4, hour)
        # A call after the text: last_message_at is later, and changes nothing.
        last = LastMessage(last_id, sent, "Me" if mine else "Bob", mine)
        store.record_teams([Conversation("19:a@x", "1:1", "", at(4, 9), None, False, None, last)],
                           [Message("19:a@x", "1", sent, "8:orgid:bob", "Bob", "Can you  check\nthis?", False, False)])
        text = format_digest(collect(store, cfg, at(3), at(4)), UTC).split("## Waiting for your reply in Teams")[1]
        return text.split("\n\n")[1].splitlines()

    assert waiting_lines("1") == [
        "- [Bob](<https://teams.microsoft.com/l/chat/19%3Aa%40x/conversations>) · 2026-11-04 05:00 · Bob: Can you "
        "check this?"]
    assert waiting_lines("2") == [
        "- [Bob](<https://teams.microsoft.com/l/chat/19%3Aa%40x/conversations>) · 2026-11-04 05:00 · Bob"]
    assert waiting_lines("1", hour=7) == ["None."]
    assert waiting_lines("3", mine=True) == ["None."]


def test_today_lists_the_days_meetings_first_in_time_order_and_a_cancelled_one_is_gone(store, cfg):
    def mail_with(calendar: str, sent: datetime, n: int):
        return replace(mail(f"Invite {n}", sent, folder="INBOX"), calendar=calendar)

    teams = "https://teams.microsoft.com/l/meetup-join/19%3ameeting_1"
    store.record([
        mail_with(invite("p", at(4, 13), 60, "Planning", "ORGANIZER;CN=Kim Doe:mailto:kim@example.com",
                         f"LOCATION:{teams}"), at(1), 1),
        mail_with(invite("s", at(4, 11), 30, "Standup [daily]"), at(1), 2),
        mail_with(invite("r", at(4, 12), 60, "Review"), at(1), 3),
        mail_with(invite("r", at(4, 12), 60, "Review", method="CANCEL"), at(2), 4),
        mail_with(invite("m", at(2, 12), 30, "Monthly", "RRULE:FREQ=MONTHLY"), at(1), 5),
        mail_with(invite("t", at(5, 11), 30, "Tomorrow"), at(1), 6),
    ])
    text = format_digest(collect(store, cfg, at(3), at(4)), UTC)
    lines = text.splitlines()
    i = lines.index("## Today (3)")
    assert i < lines.index("## Open (0)")
    assert lines[i + 2:i + 6] == [
        "- 11:00–11:30 Standup \\[daily\\]",
        "- 12:00–12:30 Monthly · recurring, check your calendar",
        f"- 13:00–14:00 Planning · Kim Doe · [join](<{teams}>)",
        "",
    ]


def test_text_from_others_cannot_make_a_link_or_markup_in_the_digest(store, cfg):
    store.record([mail("[Reset your password](https://phish.example) <b>now</b>", at(3), "<p@x>", folder="INBOX",
                       sender="Mallory_* <m@example.com>")])
    text = format_digest(collect(store, cfg, at(1), at(5)), UTC)
    line = next(x for x in text.splitlines() if "Reset" in x)
    assert line == (r"- 2026-11-03 10:00 · Mallory\_\* · \[Reset your password\](https://phish.example) "
                    r"\<b\>now\</b\>")


def test_a_ticket_that_went_from_closed_to_open_shows_how_often(store, cfg):
    states = ["Open", "Resolved", "Open", "resolved", "Open", "Open"]
    store.record([mail(f"[OPS-1] cpu is now {s}", at(i + 1)) for i, s in enumerate(states)]
                 + [mail("[OPS-2] disk is now Open", at(1)), mail("[OPS-2] disk is now Closed", at(2))])
    d = collect(store, cfg, at(5), at(8))
    assert d.reopenings == {"ticket::OPS-1": [at(3), at(5)]}
    text = format_digest(d, UTC)
    reopened = [line for line in text.splitlines() if "reopened" in line]
    assert reopened and all("OPS-1" in line and line.endswith(" · reopened 2×") for line in reopened)
    assert any(line.endswith(" · OPS · open 7d · reopened 2×") for line in reopened)
    assert any(line.endswith(" · OPS · Open since 2026-11-05 10:00 · reopened 2×") for line in reopened)


def test_stale_and_closed_lines_say_how_often_the_ticket_reopened(store, cfg):
    for n, last in ((1, "Open"), (2, "Closed")):
        store.record([mail(f"[OPS-{n}] cpu is now Closed", at(1)), mail(f"[OPS-{n}] cpu is now Open", at(2)),
                      mail(f"[OPS-{n}] cpu is now {last}", at(3))])
    text = format_digest(collect(store, cfg, at(3), at(9)), UTC)
    stale = text.split("## Stale")[1].split("##")[0]
    closed = text.split("## Closed since")[1].split("##")[0]
    assert "OPS-1" in stale and " · Open · reopened 1× · last mail 6d ago" in stale
    assert "OPS-2" in closed and " · Closed · reopened 1×" in closed


def test_a_reopening_older_than_the_window_is_not_counted(store, cfg):
    store.record([mail("[OPS-1] cpu is now Open", at(1)), mail("[OPS-1] cpu is now Closed", at(2)),
                  mail("[OPS-1] cpu is now Open", at(3)), mail("[OPS-1] cpu is now Closed", at(20)),
                  mail("[OPS-1] cpu is now Open", at(21))])
    assert collect(store, cfg, at(21), at(22)).reopenings == {"ticket::OPS-1": [at(21)]}


def test_a_sections_tickets_are_listed_only_under_it_open_then_closed_since(tmp_path):
    cfg = make_config(ALERT_RULE + ALERT_RULE.replace('"alert"', '"probe"').replace('"Alerts"', '"Probes"')
                      .replace("FIRING|RESOLVED", "UP|DOWN"))
    with Store(tmp_path / "state.db", cfg.rules) as store:
        store.record([mail("[FIRING:1] HighCPU", at(1)), mail("[FIRING:2] DiskFull", at(3)),
                      mail("[FIRING:1] OldDisk", at(1)), mail("[RESOLVED] OldDisk", at(3)),
                      mail("[OPS-1] printer is now Open", at(4))])
        d = collect(store, cfg, at(2), at(8))
    assert [(s.title, ids(s.open), ids(s.closed)) for s in d.sections] == [
        ("Alerts", ["HighCPU", "DiskFull"], ["OldDisk"]), ("Probes", [], [])]
    listed = [t for _, ts in d.open_by_state for t in ts] + d.new + d.changed + d.stale + d.closed
    assert ids(listed) == ["OPS-1", "OPS-1"]
    text = format_digest(d, UTC)
    assert text.index("## Open (1)") < text.index("## Alerts (2)") < text.index("## Probes (0)") \
        < text.index("## New since")
    alerts = text.split("## Alerts (2)")[1].split("## Probes")[0]
    assert alerts.index("HighCPU") < alerts.index("DiskFull") < alerts.index("### Closed since 2026-11-02 10:00 (1)") \
        < alerts.index("OldDisk")
    assert text.split("## Probes (0)")[1].split("##")[0].strip() == "None."


def test_a_sections_ticket_leaves_changed_shows_its_reopenings_and_is_snoozed_or_hidden_as_any(tmp_path):
    # Two rules naming one section make one; a changed, reopened ticket stays in it.
    cfg = make_config(ALERT_RULE + ALERT_RULE.replace('"alert"', '"probe"').replace("FIRING|RESOLVED", "UP|DOWN"))
    with Store(tmp_path / "state.db", cfg.rules) as store:
        store.record([mail("[FIRING:1] HighCPU", at(1)), mail("[RESOLVED] HighCPU", at(3)),
                      mail("[FIRING:1] HighCPU", at(4)), mail("[DOWN] Probe", at(5)),
                      mail("[FIRING:1] Noisy", at(5)), mail("[FIRING:1] Quiet", at(1, month=10))])
        store.snooze(next(t for t in store.tickets() if t.id == "Noisy"), None)
        d = collect(store, cfg, at(2), at(6))
    assert [(s.title, ids(s.open)) for s in d.sections] == [("Alerts", ["HighCPU", "Probe"])]
    assert d.changed == [] and d.new == []
    assert [t.id for t, _ in d.snoozed] == ["Noisy"] and d.hidden == 1
    assert "- HighCPU · (no title) · OPS · open 5d · reopened 1×" in format_digest(d, UTC)


def test_a_snoozed_ticket_leaves_every_list_until_its_date_or_a_change_of_state(store, cfg):
    store.record([mail("[OPS-1] old is now Open", at(1)), mail("[OPS-2] new is now Open", at(3)),
                  mail("[OPS-3] changed is now Open", at(1)), mail("[OPS-3] changed is now Waiting", at(3))])
    for t in store.tickets():
        store.snooze(t, at(10))
    d = collect(store, cfg, at(2), at(8))
    assert (d.open_by_state, d.new, d.changed, d.stale, d.hidden, len(d.snoozed)) == ([], [], [], [], 0, 3)
    assert "Unparsed subjects: 0 · 3 snoozed" in format_digest(d, UTC)
    store.record([mail("[OPS-1] old is now Waiting", at(8))])
    d = collect(store, cfg, at(2), at(9))
    assert [(s, ids(ts)) for s, ts in d.open_by_state] == [("Waiting", ["OPS-1"])]
    assert ids(t for t, _ in d.snoozed) == ["OPS-3", "OPS-2"]
    d = collect(store, cfg, at(2), at(10))
    assert ids(d.new) == ["OPS-2"] and ids(d.changed) == ["OPS-3", "OPS-1"] and d.snoozed == []
    assert "snoozed" not in format_digest(d, UTC)


def test_a_snoozed_ticket_quiet_for_window_days_is_hidden_like_any_quiet_one(store, cfg):
    store.record([mail("[OPS-1] quiet is now Open", at(1)), mail("[OPS-2] recent is now Open", at(14))])
    for t in store.tickets():
        store.snooze(t, None)
    d = collect(store, cfg, at(14), at(16))
    assert ids(t for t, _ in d.snoozed) == ["OPS-2"] and d.hidden == 1


def test_a_snoozed_ticket_that_closed_is_listed_as_closed(store, cfg):
    store.record([mail("[OPS-1] a is now Open", at(1))])
    [t] = store.tickets()
    store.snooze(t, None)
    store.record([mail("[OPS-1] a is now Closed", at(3))])
    d = collect(store, cfg, at(2), at(4))
    assert ids(d.closed) == ["OPS-1"] and d.snoozed == []


def test_thread_tag_ignores_older_mail_the_review_never_read_but_not_newer_mail(store):
    mails = thread(4)
    store.record(mails[:3])
    tag_thread(store, mails[1:3], "me", "request")  # the review's window began at <t1@x>
    assert thread_tag(store, Thread(tuple(mails[:3]))).act == "me"
    store.record(mails[3:])
    assert thread_tag(store, Thread(tuple(mails))) is None
    assert thread_tag(store, Thread(tuple(thread(1, root="<lone@x>")))) is None


def test_a_channel_thread_for_the_reader_is_one_line_with_a_link_to_its_latest_post(store):
    cfg = make_config("[teams]\nenabled = true\n")
    store.mark_ok(Source.TEAMS, at(3))
    store.record_activities([activity("1", at(3, 9)), activity("2", at(3, 11), kind="reply", sender="Grace",
                                                              text="Done, it is *live*.")])
    text = format_digest(collect(store, cfg, at(2), at(4)), UTC)
    [line] = [ln for ln in text.splitlines() if "Deployments" in ln]
    assert line.startswith("- [Platform › Deployments](<https://teams.microsoft.com/l/message/19%3Adeploys")
    assert "parentMessageId=100" in line
    assert line.endswith(">) · 2 unread · 2026-11-03 11:00 · Grace (replied): Done, it is \\*live\\*.")
