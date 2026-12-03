import time as clock
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from readers_digest.meetings import meetings_between

VIENNA = ZoneInfo("Europe/Vienna")

# The VTIMEZONE Exchange sends for its own name of Vienna's zone, which zoneinfo does not know.
W_EUROPE = """BEGIN:VTIMEZONE
TZID:W. Europe Standard Time
BEGIN:STANDARD
DTSTART:16010101T030000
TZOFFSETFROM:+0200
TZOFFSETTO:+0100
RRULE:FREQ=YEARLY;INTERVAL=1;BYDAY=-1SU;BYMONTH=10
END:STANDARD
BEGIN:DAYLIGHT
DTSTART:16010101T020000
TZOFFSETFROM:+0100
TZOFFSETTO:+0200
RRULE:FREQ=YEARLY;INTERVAL=1;BYDAY=-1SU;BYMONTH=3
END:DAYLIGHT
END:VTIMEZONE
"""


@pytest.fixture(autouse=True)
def local_vienna(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Vienna")
    clock.tzset()
    yield
    monkeypatch.undo()
    clock.tzset()


def ics(*events: str, method: str = "REQUEST", zones: str = W_EUROPE) -> str:
    """An invite of `method` with `events`, each the lines inside one VEVENT, with CRLF line ends as mail has."""
    body = "".join(f"BEGIN:VEVENT\n{e.strip()}\nEND:VEVENT\n" for e in events)
    text = f"BEGIN:VCALENDAR\nPRODID:test\nVERSION:2.0\nMETHOD:{method}\n{zones}{body}END:VCALENDAR\n"
    return text.replace("\n", "\r\n")


def event(uid: str, start: str, end: str, summary: str, *extra: str, tz: str = "W. Europe Standard Time") -> str:
    return "\n".join([f"UID:{uid}", f"SUMMARY:{summary}", f'DTSTART;TZID="{tz}":{start}',
                      f'DTEND;TZID="{tz}":{end}', *extra])


def sent(day: int, hour: int = 8) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=UTC)


def day(d: int, month: int = 12, year: int = 2026) -> tuple[datetime, datetime]:
    start = datetime(year, month, d, tzinfo=VIENNA)
    return start, start + timedelta(days=1)


def listed(invites, d: int = 3, month: int = 12) -> list[tuple[str, str]]:
    """(start as HH:MM in Vienna, summary) of the meetings on day `d`."""
    return [(m.start.astimezone(VIENNA).strftime("%H:%M"), m.summary)
            for m in meetings_between(invites, *day(d, month))]


def test_three_invites_are_listed_in_time_order_and_a_cancelled_one_is_gone():
    invites = [
        (sent(1), ics(event("a", "20261203T140000", "20261203T150000", "Planning"))),
        (sent(1), ics(event("b", "20261203T090000", "20261203T093000", "Standup"))),
        (sent(1), ics(event("c", "20261203T110000", "20261203T120000", "Review", "SEQUENCE:1"))),
        (sent(2), ics(event("c", "20261203T110000", "20261203T120000", "Review", "SEQUENCE:2"), method="CANCEL")),
        (sent(1), ics(event("d", "20261204T090000", "20261204T100000", "Tomorrow"))),
    ]
    assert listed(invites) == [("09:00", "Standup"), ("14:00", "Planning")]


def test_a_windows_zone_name_is_read_from_the_invites_vtimezone_in_summer_and_winter():
    invites = [(sent(1), ics(event("s", "20260701T090000", "20260701T100000", "Summer"),
                             event("w", "20261203T090000", "20261203T100000", "Winter")))]
    [summer] = meetings_between(invites, *day(1, 7))
    [winter] = meetings_between(invites, *day(3))
    assert summer.start == datetime(2026, 7, 1, 7, tzinfo=UTC)
    assert winter.start == datetime(2026, 12, 3, 8, tzinfo=UTC)
    assert winter.end - winter.start == timedelta(hours=1)


def vtimezone(tzid: str, standard: tuple[str, str, str], daylight: tuple[str, str, str] | None) -> str:
    """A VTIMEZONE as Exchange writes it; each part is (offset from, offset to, RRULE), daylight None for none."""
    def part(kind, p):
        return (f"BEGIN:{kind}\nDTSTART:16010101T020000\nTZOFFSETFROM:{p[0]}\nTZOFFSETTO:{p[1]}\n"
                f"RRULE:{p[2]}\nEND:{kind}\n")
    return (f"BEGIN:VTIMEZONE\nTZID:{tzid}\n" + part("STANDARD", standard)
            + (part("DAYLIGHT", daylight) if daylight else "") + "END:VTIMEZONE\n")


@pytest.mark.parametrize("zone, start, utc", [
    # The second Sunday of March and the first of November, as in the US: 10 March 2026 is daylight time.
    (vtimezone("Eastern Standard Time", ("-0400", "-0500", "FREQ=YEARLY;BYDAY=1SU;BYMONTH=11"),
               ("-0500", "-0400", "FREQ=YEARLY;BYDAY=2SU;BYMONTH=3")), "20260310T090000", "2026-03-10 13:00"),
    (vtimezone("Eastern Standard Time", ("-0400", "-0500", "FREQ=YEARLY;BYDAY=1SU;BYMONTH=11"),
               ("-0500", "-0400", "FREQ=YEARLY;BYDAY=2SU;BYMONTH=3")), "20261203T090000", "2026-12-03 14:00"),
    # South of the equator daylight time spans the turn of the year.
    (vtimezone("AUS Eastern Standard Time", ("+1100", "+1000", "FREQ=YEARLY;BYDAY=1SU;BYMONTH=4"),
               ("+1000", "+1100", "FREQ=YEARLY;BYDAY=1SU;BYMONTH=10")), "20261203T090000", "2026-12-02 22:00"),
    (vtimezone("AUS Eastern Standard Time", ("+1100", "+1000", "FREQ=YEARLY;BYDAY=1SU;BYMONTH=4"),
               ("+1000", "+1100", "FREQ=YEARLY;BYDAY=1SU;BYMONTH=10")), "20260710T090000", "2026-07-09 23:00"),
    # No daylight time: the standard offset all year.
    (vtimezone("India Standard Time", ("+0530", "+0530", "FREQ=YEARLY;BYDAY=1SU;BYMONTH=1"), None),
     "20260710T090000", "2026-07-10 03:30"),
    # A zone it cannot read is local time: a broken offset, a change that is not yearly, no zone at all.
    (vtimezone("Broken", ("+1", "+0100", "FREQ=YEARLY;BYDAY=-1SU;BYMONTH=10"), None), "20261203T090000",
     "2026-12-03 08:00"),
    (vtimezone("Broken", ("+0200", "+0100", "FREQ=MONTHLY;BYDAY=-1SU;BYMONTH=10"),
               ("+0100", "+0200", "FREQ=YEARLY;BYDAY=-1SU;BYMONTH=3")), "20261203T090000", "2026-12-03 08:00"),
    ("BEGIN:VTIMEZONE\nTZID:Broken\nEND:VTIMEZONE\n", "20261203T090000", "2026-12-03 08:00"),
])
def test_a_vtimezone_gives_the_offset_of_its_rule_on_the_day(zone, start, utc):
    tzid = zone.split("TZID:")[1].split("\n")[0]
    e = event("v", start, start, "Call", tz=tzid)
    first = datetime.strptime(start[:8], "%Y%m%d").replace(tzinfo=VIENNA)
    [m] = meetings_between([(sent(1), ics(e, zones=zone))], first - timedelta(days=1), first + timedelta(days=2))
    assert f"{m.start.astimezone(UTC):%Y-%m-%d %H:%M}" == utc


def test_an_iana_zone_a_utc_time_and_a_floating_time_are_each_read_as_they_say():
    invites = [(sent(1), ics(
        event("ny", "20261203T090000", "20261203T100000", "New York", tz="America/New_York"),
        "UID:z\nSUMMARY:UTC\nDTSTART:20261203T090000Z\nDTEND:20261203T100000Z",
        "UID:f\nSUMMARY:Floating\nDTSTART:20261203T090000\nDURATION:PT45M"))]
    got = {m.summary: m for m in meetings_between(invites, *day(3))}
    assert got["New York"].start == datetime(2026, 12, 3, 14, tzinfo=UTC)
    assert got["UTC"].start == datetime(2026, 12, 3, 9, tzinfo=UTC)
    assert got["Floating"].start == datetime(2026, 12, 3, 9, tzinfo=VIENNA)
    assert got["Floating"].end - got["Floating"].start == timedelta(minutes=45)


def test_the_newest_sequence_counts_whatever_order_the_mail_comes_in():
    moved = ics(event("m", "20261203T160000", "20261203T170000", "Moved", "SEQUENCE:2"))
    first = ics(event("m", "20261203T100000", "20261203T110000", "Original", "SEQUENCE:0"))
    assert listed([(sent(2), moved), (sent(1), first)]) == [("16:00", "Moved")]
    # Of equal sequences, the one sent last.
    again = ics(event("m", "20261203T120000", "20261203T130000", "Resent", "SEQUENCE:2"))
    assert listed([(sent(2), moved), (sent(2, 9), again)]) == [("12:00", "Resent")]


def test_a_called_off_and_an_older_cancel_are_read_as_they_say():
    request = ics(event("x", "20261203T100000", "20261203T110000", "Kept", "SEQUENCE:3"))
    old_cancel = ics(event("x", "20261203T100000", "20261203T110000", "Kept", "SEQUENCE:1"), method="CANCEL")
    called_off = ics(event("y", "20261203T120000", "20261203T130000", "Off", "STATUS:CANCELLED"))
    assert listed([(sent(1), request), (sent(2), old_cancel), (sent(1), called_off)]) == [("10:00", "Kept")]


def test_a_reply_does_not_count():
    reply = ics(event("r", "20261203T100000", "20261203T110000", "Accepted: Sync"), method="REPLY")
    assert listed([(sent(1), reply)]) == []


def test_a_weekly_series_is_expanded_with_byday_interval_count_and_exdate():
    weekly = event("w", "20261116T090000", "20261116T091500", "Standup",
                   "RRULE:FREQ=WEEKLY;INTERVAL=1;BYDAY=MO,WE,FR;WKST=MO", "EXDATE;TZID=W. Europe Standard Time:"
                   "20261204T090000")
    fortnightly = event("f", "20261119T130000", "20261119T140000", "1:1", "RRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=3")
    invites = [(sent(1), ics(weekly)), (sent(1), ics(fortnightly))]
    assert listed(invites, 2) == [("09:00", "Standup")]
    assert listed(invites, 3) == [("13:00", "1:1")]
    assert listed(invites, 4) == []
    assert listed(invites, 7) == [("09:00", "Standup")]
    # The third and last of the fortnightly ones, on a Thursday the weekly one skips.
    assert listed(invites, 17) == [("13:00", "1:1")]
    assert listed(invites, 31) == []


def test_a_daily_series_ends_at_until_and_keeps_its_wall_time_across_the_change_to_winter_time():
    daily = event("d", "20261020T083000", "20261020T084500", "Check-in",
                  "RRULE:FREQ=DAILY;INTERVAL=1;BYDAY=MO,TU,WE,TH,FR;UNTIL=20261203T073000Z")
    invites = [(sent(1), ics(daily))]
    assert listed(invites, 3) == [("08:30", "Check-in")]
    assert listed(invites, 2, 11) == [("08:30", "Check-in")]
    assert listed(invites, 1, 11) == []
    assert listed(invites, 4) == []


def test_a_changed_occurrence_replaces_its_series_one_and_a_cancelled_one_drops_it():
    series = event("s", "20261130T100000", "20261130T110000", "Sync", "RRULE:FREQ=DAILY;COUNT=10")
    moved = event("s", "20261203T150000", "20261203T160000", "Sync (moved)", "SEQUENCE:1",
                  "RECURRENCE-ID;TZID=W. Europe Standard Time:20261203T100000")
    dropped = event("s", "20261204T100000", "20261204T110000", "Sync", "SEQUENCE:1",
                    "RECURRENCE-ID;TZID=W. Europe Standard Time:20261204T100000")
    invites = [(sent(1), ics(series)), (sent(2), ics(moved)), (sent(2), ics(dropped, method="CANCEL"))]
    assert listed(invites, 3) == [("15:00", "Sync (moved)")]
    assert listed(invites, 4) == []
    assert listed(invites, 5) == [("10:00", "Sync")]


def test_a_cancelled_series_takes_its_changed_occurrences_with_it():
    series = event("s", "20261130T100000", "20261130T110000", "Sync", "RRULE:FREQ=DAILY")
    moved = event("s", "20261203T150000", "20261203T160000", "Sync", "SEQUENCE:1",
                  "RECURRENCE-ID;TZID=W. Europe Standard Time:20261203T100000")
    cancel = event("s", "20261130T100000", "20261130T110000", "Sync", "SEQUENCE:2", "RRULE:FREQ=DAILY")
    assert listed([(sent(1), ics(series)), (sent(1), ics(moved)), (sent(2), ics(cancel, method="CANCEL"))]) == []


def test_a_rule_not_expanded_is_listed_as_recurring_on_each_day_of_its_life():
    monthly = event("m", "20261105T100000", "20261105T110000", "Monthly", "RRULE:FREQ=MONTHLY;BYMONTHDAY=5;"
                    "UNTIL=20261231T000000Z")
    invites = [(sent(1), ics(monthly))]
    [m] = meetings_between(invites, *day(3))
    assert m.unexpanded and m.start == datetime(2026, 12, 3, 10, tzinfo=VIENNA)
    assert listed(invites, 4, 11) == []
    assert meetings_between(invites, *day(2, 1, 2027)) == []


def test_a_rule_not_expanded_of_another_zone_is_put_on_the_date_within_the_day_asked_about():
    # Vienna's 3 December starts at 23:00 UTC on the 2nd: the series' own date of that start is the day before.
    monthly = "UID:u\nSUMMARY:UTC monthly\nDTSTART:20261105T120000Z\nDTEND:20261105T130000Z\nRRULE:FREQ=MONTHLY"
    [m] = meetings_between([(sent(1), ics(monthly))], *day(3))
    assert m.unexpanded and m.start == datetime(2026, 12, 3, 12, tzinfo=UTC)


def test_organizer_join_link_and_folded_escaped_text():
    e = "\n".join([
        "UID:t", "SUMMARY:Design\\, round 2", 'DTSTART;TZID="W. Europe Standard Time":20261203T100000',
        'DTEND;TZID="W. Europe Standard Time":20261203T110000',
        'ORGANIZER;CN="Doe, Kim":mailto:kim@example.com',
        "LOCATION:Microsoft Teams Meeting",
        "DESCRIPTION:Help: https://aka.ms/JoinTeamsMeeting\\nJoin: <https://teams.microsoft.com/l/meetup-join/1",
        " 9%3ameeting_abc%40thread.v2/0?context=x>\\n"])
    plain = "UID:p\nSUMMARY:Room\nDTSTART:20261203T120000Z\nDTEND:20261203T130000Z\nORGANIZER:mailto:sam@example.com"
    [design, room] = meetings_between([(sent(1), ics(e, plain))], *day(3))
    assert design.summary == "Design, round 2" and design.organizer == "Doe, Kim"
    assert design.join_url == "https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0?context=x"
    assert room.organizer == "sam@example.com" and room.join_url is None


def test_an_all_day_meeting_spans_the_local_day():
    e = "UID:h\nSUMMARY:Offsite\nDTSTART;VALUE=DATE:20261203\nDTEND;VALUE=DATE:20261204"
    [m] = meetings_between([(sent(1), ics(e))], *day(3))
    assert m.all_day and (m.start, m.end) == day(3)
    assert meetings_between([(sent(1), ics(e))], *day(4)) == []


def test_unreadable_invites_and_events_are_left_out_without_raising():
    good = event("g", "20261203T100000", "20261203T110000", "Good")
    no_start = "UID:n\nSUMMARY:No start"
    bad_time = "UID:b\nSUMMARY:Bad\nDTSTART:2026-12-03\nDTEND:20261203T110000Z"
    mixed = "UID:m\nSUMMARY:Mixed\nDTSTART;VALUE=DATE:20261203\nDTEND:20261203T110000Z"
    invites = [(sent(1), "not a calendar"), (sent(1), "END:VCALENDAR"), (sent(1), ics(good, no_start, bad_time, mixed)),
               (sent(1), "BEGIN:VCALENDAR\r\nthis line is no content line\r\nBEGIN:VEVENT\r\n"
                         "UID:x\r\nDTSTART:20261203T120000Z\r\nSUMMARY:Still read\r\nEND:VEVENT\r\nEND:VCALENDAR")]
    assert listed(invites) == [("10:00", "Good"), ("13:00", "Still read")]


@pytest.mark.parametrize("rule", ["FREQ=DAILY;INTERVAL=abc", "FREQ=WEEKLY;COUNT=two", "FREQ=DAILY;UNTIL=soon",
                                  "FREQ=WEEKLY;WKST=XX", "FREQ=MONTHLY;UNTIL=soon", "FREQ=MONTHLY;COUNT=x"])
def test_a_series_whose_rule_cannot_be_read_is_left_out(rule):
    bad = event("b", "20261130T090000", "20261130T100000", "Bad rule", f"RRULE:{rule}")
    good = event("g", "20261203T100000", "20261203T110000", "Good")
    assert listed([(sent(1), ics(bad)), (sent(1), ics(good))]) == [("10:00", "Good")]


def test_a_daily_rule_whose_days_its_interval_never_reaches_or_a_huge_interval_ends():
    # 30 November is a Monday: every 7th day from it is a Monday, never a Tuesday.
    never = event("n", "20261130T090000", "20261130T100000", "Never", "RRULE:FREQ=DAILY;INTERVAL=7;BYDAY=TU")
    once = event("o", "20261130T110000", "20261130T120000", "Once", "RRULE:FREQ=DAILY;INTERVAL=999999999999")
    weekly = event("w", "20261130T130000", "20261130T140000", "Weekly once",
                   "RRULE:FREQ=WEEKLY;INTERVAL=999999999999")
    invites = [(sent(1), ics(never, once, weekly))]
    assert listed(invites, 3) == []
    assert listed(invites, 30, 11) == [("11:00", "Once"), ("13:00", "Weekly once")]


def test_a_rule_not_expanded_ends_after_count_periods_of_its_freq():
    monthly = event("m", "20250101T090000", "20250101T100000", "Twice", "RRULE:FREQ=MONTHLY;COUNT=2")
    invites = [(sent(1), ics(monthly))]
    assert [m.unexpanded for m in meetings_between(invites, *day(20, 2, 2025))] == [True]
    assert listed(invites) == []


INDIA = """BEGIN:VTIMEZONE
TZID:India Standard Time
BEGIN:STANDARD
DTSTART:16010101T000000
TZOFFSETFROM:+0530
TZOFFSETTO:+0530
END:STANDARD
BEGIN:DAYLIGHT
DTSTART:16010101T000000
TZOFFSETFROM:+0530
TZOFFSETTO:+0530
END:DAYLIGHT
END:VTIMEZONE
"""


def test_a_vtimezone_without_daylight_time_written_as_two_equal_parts_is_its_offset():
    e = event("i", "20261203T150000", "20261203T160000", "Bangalore sync", tz="India Standard Time")
    assert listed([(sent(1), ics(e, zones=INDIA))]) == [("10:30", "Bangalore sync")]


def test_a_changed_occurrence_sent_before_its_series_last_changed_no_longer_counts():
    series = event("s", "20261130T090000", "20261130T100000", "Sync", "RRULE:FREQ=DAILY")
    moved = event("s", "20261203T110000", "20261203T120000", "Sync (moved)", "SEQUENCE:1",
                  "RECURRENCE-ID;TZID=W. Europe Standard Time:20261203T090000")
    later = event("s", "20261130T100000", "20261130T110000", "Sync", "SEQUENCE:2", "RRULE:FREQ=DAILY")
    assert listed([(sent(1), ics(series)), (sent(2), ics(moved)), (sent(2, 9), ics(later))]) == [("10:00", "Sync")]
    # The series' new invite may carry the change itself.
    kept = event("s", "20261203T110000", "20261203T120000", "Sync (moved)", "SEQUENCE:2",
                 "RECURRENCE-ID;TZID=W. Europe Standard Time:20261203T100000")
    assert listed([(sent(1), ics(series)), (sent(2, 9), ics(later, kept))]) == [("11:00", "Sync (moved)")]


def test_a_join_link_ends_at_a_control_character():
    e = event("z", "20261203T100000", "20261203T110000", "Zoom", "LOCATION:https://zoom.us/j/1\x1b]0;x\x07")
    [m] = meetings_between([(sent(1), ics(e))], *day(3))
    assert m.join_url == "https://zoom.us/j/1"


def test_a_changed_occurrence_counts_by_when_it_was_sent_not_by_its_own_sequence():
    series = event("s", "20261130T090000", "20261130T100000", "Sync", "SEQUENCE:2", "RRULE:FREQ=DAILY")
    rid = "RECURRENCE-ID;TZID=W. Europe Standard Time:20261203T090000"
    # Carried in the series' new invite at its own, lower SEQUENCE.
    moved = event("s", "20261203T110000", "20261203T120000", "Sync (moved)", "SEQUENCE:1", rid)
    assert listed([(sent(2), ics(series, moved))]) == [("11:00", "Sync (moved)")]
    # One occurrence cancelled after the series' last change, at a lower SEQUENCE.
    off = event("s", "20261203T090000", "20261203T100000", "Sync", "SEQUENCE:0", rid)
    assert listed([(sent(1), ics(series)), (sent(2), ics(off, method="CANCEL"))]) == []
    # A cancelled series drops a change sent before the cancel, whatever its SEQUENCE.
    late = event("s", "20261203T110000", "20261203T120000", "Sync (moved)", "SEQUENCE:3", rid)
    cancel = event("s", "20261130T090000", "20261130T100000", "Sync", "SEQUENCE:2", "RRULE:FREQ=DAILY")
    assert listed([(sent(1), ics(series)), (sent(2), ics(late)), (sent(2, 10), ics(cancel, method="CANCEL"))]) == []


def test_a_rule_not_expanded_with_a_count_beyond_dates_or_shorter_than_a_day():
    long = event("l", "20250101T090000", "20250101T100000", "Yearly", "RRULE:FREQ=YEARLY;COUNT=8000")
    hourly = "UID:h\nSUMMARY:Hourly\nDTSTART;VALUE=DATE:20261203\nRRULE:FREQ=HOURLY;COUNT=3"
    invites = [(sent(1), ics(long, hourly))]
    assert [(m.summary, m.unexpanded) for m in meetings_between(invites, *day(3))] == [
        ("Hourly", True), ("Yearly", True)]
    assert listed(invites, 4) == [("09:00", "Yearly")]
