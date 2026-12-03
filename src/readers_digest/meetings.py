"""The meetings of a day, from the calendar invites mail carried.

An invite is the text/calendar part of a mail (iCalendar, RFC 5545, sent as
iTIP, RFC 5546). This reads the few properties a meeting list needs; it is
not a general iCalendar parser.
"""

import re
from collections.abc import Iterable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class Meeting:
    """One occurrence of a meeting, as the newest invite for it describes it."""

    # When it starts and ends. Times of an invite that names no zone it can
    # be read in are in the local zone; an all-day meeting starts and ends at
    # local midnights.
    start: datetime
    end: datetime
    summary: str
    # The organizer's name, else their address; None when the invite names none.
    organizer: str | None
    # A link to join it online, from the invite's location, description or
    # a property naming one; None when it has none.
    join_url: str | None
    all_day: bool = False
    # It recurs by a rule this module does not expand: it may or may not take
    # place on the day asked about, and start and end are its times of day
    # put on that day.
    unexpanded: bool = False


def meetings_between(invites: Iterable[tuple[datetime, str]], start: datetime, end: datetime) -> list[Meeting]:
    """The meetings that take place between `start` and `end`, by start, then summary.

    `invites` are (when its mail was sent, the text of its text/calendar
    part) of each invite mail kept, in any order. Of the invites for one
    meeting, or for one changed occurrence of a recurring meeting (one
    with a RECURRENCE-ID), the one with the highest SEQUENCE counts, of
    equal ones the one sent last (RFC 5546 ranks by SEQUENCE, not by
    order sent); when that one is a METHOD:CANCEL or says STATUS:CANCELLED,
    the meeting or occurrence is gone. A changed occurrence counts only
    when it was sent with or after its series' invite that counts: a
    series' new invite replaces the changes it does not carry (RFC 5546),
    so a cancelled series takes earlier ones with it. Send time decides
    this, not SEQUENCE, which each occurrence counts on its own. Invites of REQUEST and
    PUBLISH (or no METHOD) and CANCEL count, others (an attendee's REPLY)
    do not. A declined meeting is listed: the invite does not say what the
    reader answered.

    A meeting is listed when it starts before `end` and ends after
    `start`, or starts at `start`. DAILY and WEEKLY recurrence rules are
    expanded, with INTERVAL, COUNT, UNTIL, BYDAY and EXDATE. A series of
    any other rule is listed as Meeting.unexpanded once, at its time of day
    on the first date that puts it between `start` and `end`, while that
    date is from its DTSTART on, not after its UNTIL, and less than COUNT
    times INTERVAL periods of its FREQ (a month taken as 31 days, a year
    as 366) after its DTSTART; a rule that skips periods (the 31st of
    each month) runs longer than that. Times are read in their TZID, by
    zoneinfo or else by the invite's VTIMEZONE (Exchange names zones its
    own way); with neither, or none named, in the local zone.

    Never raises for what an invite holds: one that cannot be read, or an
    event in it that cannot, is left out.
    """
    latest = _latest(invites)
    series = {ev.uid: ev for ev in latest if ev.recurrence_id is None}
    counted = [ev for ev in latest if ev.recurrence_id is None or ev.uid not in series
               or ev.sent_at >= series[ev.uid].sent_at]
    # The occurrences each series' changed ones replace, by their RECURRENCE-ID.
    changed: dict[str, set[object]] = {}
    for ev in counted:
        if ev.recurrence_id is not None:
            changed.setdefault(ev.uid, set()).add(ev.recurrence_id)

    out = []
    for ev in counted:
        if ev.cancelled:
            continue
        try:
            out += _occurrences(ev, changed.get(ev.uid, set()), start, end)
        # A date past what datetime holds, from a rule or a time near the year 1 or 9999.
        except OverflowError:
            continue
    return sorted(out, key=lambda m: (m.start, m.summary))


def _occurrences(ev: "_Event", replaced: set[object], start: datetime, end: datetime) -> list[Meeting]:
    # The occurrences of `ev` between `start` and `end` but those its changed ones `replaced` (_key of each).
    if ev.rule is None or ev.recurrence_id is not None:
        return [m for m in [_meeting(ev, ev.start)] if _overlaps(m, start, end)]
    if ev.rule.expandable:
        return [m for s in _starts(ev, end) if _key(s) not in ev.exdates and _key(s) not in replaced
                for m in [_meeting(ev, s)] if _overlaps(m, start, end)]
    m = _unexpanded(ev, start, end)
    return [] if m is None else [m]


def _latest(invites: Iterable[tuple[datetime, str]]) -> list["_Event"]:
    # The event that counts of each meeting and each changed occurrence, as meetings_between says.
    latest: dict[tuple[str, object], _Event] = {}
    for sent_at, text in invites:
        for ev in _events(text, sent_at):
            key = (ev.uid, ev.recurrence_id)
            if key not in latest or (ev.sequence, ev.sent_at) >= (latest[key].sequence, latest[key].sent_at):
                latest[key] = ev
    return list(latest.values())


@dataclass(frozen=True)
class _Event:
    # What one VEVENT of one invite says.
    uid: str
    # _key of its RECURRENCE-ID: the occurrence of a series it changes; None for a meeting or a whole series.
    recurrence_id: object
    sequence: int
    sent_at: datetime
    # METHOD:CANCEL, or STATUS:CANCELLED.
    cancelled: bool
    # A date for an all-day event; a naive datetime is in the local zone.
    start: date | datetime
    duration: timedelta
    summary: str
    organizer: str | None
    join_url: str | None
    # Its RRULE; None when it has none.
    rule: "_Rule | None"
    # _key of each EXDATE.
    exdates: frozenset[object] = field(default_factory=frozenset)


@dataclass
class _Component:
    # A BEGIN:name ... END:name block: its properties by name, each as
    # (parameters by upper-case name, value) in the order written, and the blocks inside it.
    name: str
    props: dict[str, list[tuple[dict[str, str], str]]] = field(default_factory=dict)
    children: list["_Component"] = field(default_factory=list)

    def first(self, name: str) -> tuple[dict[str, str], str] | None:
        values = self.props.get(name)
        return values[0] if values else None

    def text(self, name: str) -> str | None:
        p = self.first(name)
        return None if p is None else _unescape(p[1])


@dataclass(frozen=True)
class _Rule:
    # An RRULE (RFC 5545, 3.3.10), as far as this module reads one.
    # DAILY, WEEKLY, MONTHLY, ...: a key of _PERIOD.
    freq: str
    # At least 1.
    interval: int
    # None when it names no COUNT.
    count: int | None
    # As _when reads it; None when it names no UNTIL.
    until: date | datetime | None
    # The weekdays BYDAY names, 0 for Monday; empty when it names none.
    days: frozenset[int]
    # The weekday a week starts on, 0 for Monday.
    wkst: int
    # _starts can expand it: DAILY or WEEKLY, no parts but _EXPANDED_PARTS, and BYDAY without ordinals.
    expandable: bool


_WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
# The rule parts _starts expands; a rule with any other is listed unexpanded.
_EXPANDED_PARTS = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "WKST"}
# The longest a period of each FREQ lasts.
_PERIOD = {"SECONDLY": timedelta(seconds=1), "MINUTELY": timedelta(minutes=1), "HOURLY": timedelta(hours=1),
           "DAILY": timedelta(days=1), "WEEKLY": timedelta(weeks=1), "MONTHLY": timedelta(days=31),
           "YEARLY": timedelta(days=366)}
_BYDAY = re.compile(r"([+-]?\d*)(MO|TU|WE|TH|FR|SA|SU)")
# A character of a link: control characters end one, since the digest is written to terminals, where they
# would be escape sequences.
_URL_CHAR = r'[^\s<>"\x00-\x1f\x7f-\x9f]'
_URL = re.compile(rf"https://{_URL_CHAR}+")
# Hosts of online meetings, so that a description's other links (a help
# page, a dial-in list) are not taken for the join link.
_MEETING_URL = re.compile(
    r"https://(?:[\w-]+\.)*(?:teams\.microsoft\.com/l/meetup-join|teams\.live\.com/meet|zoom\.us/[jw]/"
    rf"|meet\.google\.com/|webex\.com/|gotomeeting\.com/join|whereby\.com/){_URL_CHAR}*")
# Properties some calendars put the join link in.
_URL_PROPS = ("X-MICROSOFT-SKYPETEAMSMEETINGURL", "X-GOOGLE-CONFERENCE")
_DURATION = re.compile(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def _events(text: str, sent_at: datetime) -> list[_Event]:
    # The events of invite `text` that count (meetings_between), or none when it cannot be read.
    cal = _parse(text)
    if cal is None:
        return []
    method = (cal.text("METHOD") or "PUBLISH").upper()
    if method not in ("REQUEST", "PUBLISH", "CANCEL"):
        return []
    zones = {tzid: z for c in cal.children if c.name == "VTIMEZONE"
             if (tzid := c.text("TZID")) and (z := _vtimezone(c)) is not None}
    out = []
    for c in cal.children:
        if c.name == "VEVENT":
            try:
                ev = _event(c, method, sent_at, zones)
            # TypeError: a DTEND of another type than DTSTART, a date and a time.
            except (ValueError, OverflowError, TypeError):
                continue
            if ev is not None:
                out.append(ev)
    return out


def _event(c: _Component, method: str, sent_at: datetime, zones: dict[str, tzinfo]) -> _Event | None:
    # The VEVENT `c` of an invite of `method`; None when it lacks a UID or a start.
    uid, dtstart = c.text("UID"), c.first("DTSTART")
    if not uid or dtstart is None:
        return None
    start = _when(*dtstart, zones)
    if (dtend := c.first("DTEND")) is not None:
        # Python subtracts times of one zone on the wall clock, as RFC 5545, 3.3.10, wants.
        duration = _when(*dtend, zones) - start
    elif (d := c.text("DURATION")) is not None:
        duration = _duration(d)
    else:
        # RFC 5545, 3.6.1: a date lasts one day, a time no time at all.
        duration = timedelta(0) if isinstance(start, datetime) else timedelta(days=1)
    rid = c.first("RECURRENCE-ID")
    rrule = c.text("RRULE")
    return _Event(
        uid=uid,
        recurrence_id=None if rid is None else _key(_when(*rid, zones)),
        sequence=int(c.text("SEQUENCE") or "0"),
        sent_at=sent_at,
        cancelled=method == "CANCEL" or (c.text("STATUS") or "").upper() == "CANCELLED",
        start=start,
        duration=duration,
        summary=c.text("SUMMARY") or "",
        organizer=_organizer(c.first("ORGANIZER")),
        join_url=_join_url(c),
        rule=None if rrule is None else _recurrence(rrule),
        exdates=frozenset(_key(_when(params, d, zones)) for params, dates in c.props.get("EXDATE", [])
                          for d in dates.split(",") if d),
    )


def _parse(text: str) -> _Component | None:
    # The VCALENDAR of `text`, lines it cannot read and an END without a BEGIN left out; None when it has none.
    # Lines are folded by a line end followed by a space or a tab (RFC 5545, 3.1).
    lines = re.sub(r"\r?\n[ \t]", "", text).splitlines()
    stack: list[_Component] = []
    for name, params, value in filter(None, map(_content_line, lines)):
        if name == "BEGIN":
            stack.append(_Component(value.upper()))
        elif name == "END" and stack:
            c = stack.pop()
            if not stack:
                return c if c.name == "VCALENDAR" else None
            stack[-1].children.append(c)
        elif stack:
            stack[-1].props.setdefault(name, []).append((params, value))
    return None


def _content_line(line: str) -> tuple[str, dict[str, str], str] | None:
    # (name, parameters by upper-case name, value) of one unfolded line, a parameter's quotes removed;
    # None for a line that is not a content line (RFC 5545, 3.1).
    m = re.match(r'([A-Za-z0-9-]+)((?:;[A-Za-z0-9-]+=(?:"[^"]*"|[^";:]*)(?:,(?:"[^"]*"|[^";:,]*))*)*):(.*)$', line)
    if m is None:
        return None
    params = {}
    for p in re.finditer(r';([A-Za-z0-9-]+)=("[^"]*"|[^";:]*)', m[2]):
        params[p[1].upper()] = p[2].strip('"')
    return m[1].upper(), params, m[3]


def _unescape(value: str) -> str:
    # A TEXT value as written (RFC 5545, 3.3.11).
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m[1] in "nN" else m[1], value)


def _when(params: dict[str, str], value: str, zones: dict[str, tzinfo]) -> date | datetime:
    """The DATE or DATE-TIME `value` with `params` (RFC 5545, 3.3.4-5): a date; or a datetime, naive when local.

    A TZID is looked up by zoneinfo, then in `zones`; one found in neither
    reads as local. Raises ValueError for a value it cannot read.
    """
    value = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or len(value) == 8:
        return datetime.strptime(value, "%Y%m%d").date()
    if value.endswith("Z"):
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    wall = datetime.strptime(value, "%Y%m%dT%H%M%S")
    tzid = params.get("TZID")
    return wall if tzid is None else wall.replace(tzinfo=_zone(tzid, zones))


def _zone(tzid: str, zones: dict[str, tzinfo]) -> tzinfo | None:
    # The zone TZID `tzid` names; None (local) when neither zoneinfo nor the invite's VTIMEZONEs know it.
    try:
        return ZoneInfo(tzid)
    except (ZoneInfoNotFoundError, ValueError):
        return zones.get(tzid)


def _duration(text: str) -> timedelta:
    # A DURATION value (RFC 5545, 3.3.6). Raises ValueError for one it cannot read.
    m = _DURATION.match(text.strip())
    if m is None:
        raise ValueError(f"not a duration: {text!r}")
    w, d, h, mi, s = (int(x or 0) for x in m.groups()[1:])
    out = timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)
    return -out if m[1] == "-" else out


def _key(x: date | datetime) -> object:
    # What identifies the occurrence starting at `x`, for RECURRENCE-ID and EXDATE: its instant, or its date.
    return _instant(x) if isinstance(x, datetime) else x


def _instant(x: date | datetime) -> datetime:
    # `x` as an aware datetime: a naive one is local, a date its local midnight.
    if not isinstance(x, datetime):
        x = datetime.combine(x, time())
    return x.astimezone(UTC)


def _organizer(p: tuple[dict[str, str], str] | None) -> str | None:
    if p is None:
        return None
    params, value = p
    return params.get("CN") or re.sub(r"^mailto:", "", value.strip(), flags=re.IGNORECASE) or None


def _join_url(c: _Component) -> str | None:
    # The first meeting link of the properties that name one, the location, then the description;
    # else any link the location has.
    texts = [c.text(name) or "" for name in (*_URL_PROPS, "LOCATION", "DESCRIPTION")]
    for t in texts:
        if m := _MEETING_URL.search(t):
            return m[0]
    m = _URL.search(c.text("LOCATION") or "")
    return m[0] if m else None


def _rule_parts(text: str) -> dict[str, str]:
    # The parts of RRULE value `text` by upper-case name.
    return {k.upper(): v for k, _, v in (part.partition("=") for part in text.split(";") if part)}


def _recurrence(text: str) -> _Rule:
    # RRULE value `text`. Raises ValueError for one without a FREQ or with a part _Rule keeps that it cannot read.
    parts = _rule_parts(text)
    freq = parts.get("FREQ", "").upper()
    if freq not in _PERIOD:
        raise ValueError(f"not a FREQ: {freq!r}")
    byday = [_BYDAY.fullmatch(d) for d in _list(parts.get("BYDAY"))]
    return _Rule(
        freq=freq,
        interval=max(1, int(parts.get("INTERVAL", "1"))),
        count=max(0, int(parts["COUNT"])) if "COUNT" in parts else None,
        until=_when({}, parts["UNTIL"], {}) if "UNTIL" in parts else None,
        days=frozenset(_WEEKDAYS.index(m[2]) for m in byday if m),
        wkst=_WEEKDAYS.index(parts.get("WKST", "MO").upper()),
        expandable=(freq in ("DAILY", "WEEKLY") and set(parts) <= _EXPANDED_PARTS
                    and all(m and not m[1] for m in byday)),
    )


def _list(value: str | None) -> list[str]:
    return [v.strip().upper() for v in (value or "").split(",") if v.strip()]


def _starts(ev: _Event, end: datetime) -> Iterator[date | datetime]:
    """The starts of the occurrences of series `ev`, whose rule is expandable, up to the last before `end`.

    EXDATE is not applied here: COUNT counts the occurrences it removes
    (RFC 5545, 3.8.5.1). Raises OverflowError for a date past what date holds.
    """
    assert ev.rule is not None, "_occurrences passes only a series"
    rule = ev.rule
    first = _date(ev.start)
    last = end.astimezone(ev.start.tzinfo if isinstance(ev.start, datetime) else None).date()
    if rule.freq == "DAILY":
        dates = _daily(first, rule.interval, rule.days, last)
    else:
        dates = _weekly(first, rule.interval, rule.days or {first.weekday()}, rule.wkst, last)
    for n, d in enumerate(dates):
        s = _on(ev.start, d)
        if (_instant(s) >= end or (rule.count is not None and n >= rule.count)
                or (rule.until is not None and _after(s, rule.until))):
            return
        yield s


def _daily(first: date, interval: int, days: frozenset[int], last: date) -> Iterator[date]:
    # Every `interval`th day from `first` to `last`, those on a weekday of `days` only when it names any.
    for k in range((last - first).days // interval + 1):
        d = first + timedelta(days=k * interval)
        if not days or d.weekday() in days:
            yield d


def _weekly(first: date, interval: int, days: Iterable[int], wkst: int, last: date) -> Iterator[date]:
    # The `days` of every `interval`th week, weeks starting on weekday `wkst`, from `first` to `last`.
    week = first - timedelta(days=(first.weekday() - wkst) % 7)
    for k in range((last - week).days // (7 * interval) + 1):
        start = week + timedelta(weeks=k * interval)
        for i in range(7):
            d = start + timedelta(days=i)
            if first <= d <= last and d.weekday() in days:
                yield d


def _date(x: date | datetime) -> date:
    # The date of `x` in its own zone.
    return x.date() if isinstance(x, datetime) else x


def _on(start: date | datetime, d: date) -> date | datetime:
    # Series start `start` moved to date `d`, at the same time of day in the same zone.
    return datetime.combine(d, start.timetz()) if isinstance(start, datetime) else d


def _after(s: date | datetime, until: date | datetime) -> bool:
    # Occurrence start `s` is past the rule's UNTIL, which includes the instant it names (RFC 5545, 3.3.10).
    if isinstance(until, datetime):
        return _instant(s) > _instant(until)
    return (s.date() if isinstance(s, datetime) else s) > until


def _meeting(ev: _Event, s: date | datetime) -> Meeting:
    # The occurrence of `ev` that starts at `s`.
    if isinstance(s, datetime):
        return Meeting(_local(s), _local(s + ev.duration), ev.summary, ev.organizer, ev.join_url)
    return Meeting(_instant(s).astimezone(), _instant(s + ev.duration).astimezone(), ev.summary, ev.organizer,
                   ev.join_url, all_day=True)


def _local(s: datetime) -> datetime:
    # `s` as an aware datetime: a naive one is local time.
    return s.astimezone() if s.tzinfo is None else s


def _overlaps(m: Meeting, start: datetime, end: datetime) -> bool:
    return m.start < end and (m.end > start or m.start >= start)


def _unexpanded(ev: _Event, start: datetime, end: datetime) -> Meeting | None:
    # Series `ev`, of a rule not expanded, at its time of day on the first date of its zone that puts it
    # between `start` and `end`; None when there is none in its life, as meetings_between bounds it.
    assert ev.rule is not None, "_occurrences passes only a series"
    rule = ev.rule
    zone = ev.start.tzinfo if isinstance(ev.start, datetime) else None
    first = _date(ev.start)
    # The longest COUNT periods can last; None for no COUNT, or one longer than timedelta holds.
    span = None
    if rule.count is not None:
        with suppress(OverflowError):
            span = rule.count * rule.interval * _PERIOD[rule.freq]
    d, last = (x.astimezone(zone).date() for x in (start, end))
    while d <= last:
        s = _on(ev.start, d)
        m = _meeting(ev, s)
        if (d >= first and (rule.until is None or not _after(s, rule.until)) and (span is None or s - ev.start < span)
                and _overlaps(m, start, end)):
            return replace(m, unexpanded=True)
        d += timedelta(days=1)
    return None


def _vtimezone(c: _Component) -> tzinfo | None:
    """The zone VTIMEZONE `c` describes, as far as a yearly rule of a standard and a daylight time goes.

    None when it has no STANDARD part, or one this cannot read. Of several
    parts of one kind (a zone that changed its rules), the one that starts
    last counts.
    """
    def latest(kind: str) -> _Component | None:
        parts = [p for p in c.children if p.name == kind and p.first("DTSTART")]
        return max(parts, key=lambda p: p.text("DTSTART") or "", default=None)

    std, dst = latest("STANDARD"), latest("DAYLIGHT")
    try:
        if std is None:
            return None
        std_offset = _offset(std.text("TZOFFSETTO") or "")
        if dst is None:
            return timezone(std_offset)
        dst_offset = _offset(dst.text("TZOFFSETTO") or "")
        # Outlook writes a zone without daylight time as a STANDARD and a DAYLIGHT part of one offset, without RRULEs.
        if dst_offset == std_offset:
            return timezone(std_offset)
        return _YearlyZone(std_offset, _change(std), dst_offset, _change(dst))
    except (ValueError, KeyError):
        return None


def _offset(text: str) -> timedelta:
    # A UTC-OFFSET value (RFC 5545, 3.3.14), such as -0500 or +013000.
    m = re.fullmatch(r"([+-])(\d\d)(\d\d)(\d\d)?", text.strip())
    if m is None:
        raise ValueError(f"not a UTC offset: {text!r}")
    out = timedelta(hours=int(m[2]), minutes=int(m[3]), seconds=int(m[4] or 0))
    return -out if m[1] == "-" else out


@dataclass(frozen=True)
class _Change:
    # When each year a zone's time changes: the `nth` weekday `weekday` of `month` (-1 for the last), at wall time `at`
    # of the time before the change.
    month: int
    nth: int
    weekday: int
    at: time

    def on(self, year: int) -> datetime:
        if self.nth > 0:
            first = date(year, self.month, 1)
            d = first + timedelta(days=(self.weekday - first.weekday()) % 7 + 7 * (self.nth - 1))
        else:
            nxt = date(year + self.month // 12, self.month % 12 + 1, 1)
            last = nxt - timedelta(days=1)
            d = last - timedelta(days=(last.weekday() - self.weekday) % 7 + 7 * (-self.nth - 1))
        return datetime.combine(d, self.at)


def _change(part: _Component) -> _Change:
    # The yearly change a STANDARD or DAYLIGHT part's RRULE names. Raises ValueError or KeyError for one it cannot read.
    parts = _rule_parts(part.text("RRULE") or "")
    m = _BYDAY.fullmatch(parts["BYDAY"].upper())
    if parts.get("FREQ", "").upper() != "YEARLY" or m is None or not m[1]:
        raise ValueError(f"not a yearly change: {parts}")
    start = datetime.strptime((part.text("DTSTART") or "").strip(), "%Y%m%dT%H%M%S")
    return _Change(int(parts["BYMONTH"]), int(m[1]), _WEEKDAYS.index(m[2]), start.time())


class _YearlyZone(tzinfo):
    """A zone with a standard and a daylight time that change by the same rule every year, as a VTIMEZONE says.

    Answers utcoffset and dst for wall times in it, what converting them to
    UTC needs; an hour that occurs twice reads as daylight time.
    """

    def __init__(self, std: timedelta, to_std: _Change, dst: timedelta, to_dst: _Change):
        self.std, self.to_std, self.dst_offset, self.to_dst = std, to_std, dst, to_dst

    def _in_dst(self, dt: datetime) -> bool:
        wall = dt.replace(tzinfo=None)
        begins, ends = self.to_dst.on(wall.year), self.to_std.on(wall.year)
        # South of the equator daylight time spans the turn of the year.
        return begins <= wall < ends if begins < ends else not (ends <= wall < begins)

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return self.dst_offset if dt is not None and self._in_dst(dt) else self.std

    def dst(self, dt: datetime | None) -> timedelta:
        return self.dst_offset - self.std if dt is not None and self._in_dst(dt) else timedelta(0)

    def tzname(self, dt: datetime | None) -> str | None:
        return None
