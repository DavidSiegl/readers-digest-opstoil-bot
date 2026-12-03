import re

import pytest

from readers_digest.rules import Action, Kind, Rule, Rules


def rule(name="r", pattern=r"^\[(?P<ticket>T-\d+)\] (?P<title>.*)$", **kw):
    return Rule(name, re.compile(pattern, re.IGNORECASE), **kw)


def test_first_matching_rule_wins_and_reads_the_groups():
    rules = Rules([rule("a", r"^\[(?P<ticket>T-\d+)\] (?P<title>.*) is (?P<state>\w+)$"), rule("b")])
    m = rules.match("[T-1]  Disk   full is Closed")
    assert (m.rule, m.ticket, m.title, m.state, m.kind) == ("a", "T-1", "Disk full", "Closed", Kind.UPDATE)
    assert rules.match("[T-2] Disk full").rule == "b"
    assert rules.match("nothing") is None


def test_fixed_state_and_category_fill_in_for_missing_groups():
    m = Rules([rule(state="Open", category="Ops")]).match("[T-1] x")
    assert (m.state, m.category) == ("Open", "Ops")


def test_sender_pattern_must_match_too():
    rules = Rules([rule(sender=re.compile(r"@tracker\.example$"))])
    assert rules.match("[T-1] x", "bot@tracker.example") is not None
    assert rules.match("[T-1] x", "someone@else.example") is None
    assert rules.match("[T-1] x", "Tracker Bot <BOT@Tracker.example>") is not None


def test_empty_group_counts_as_absent():
    m = Rules([rule(pattern=r"^\[(?P<ticket>T-\d+)\](?P<title>\s*)$")]).match("[T-1]  ")
    assert m.title is None


def test_a_rule_needs_a_ticket_group_and_an_update_or_reminder_kind():
    with pytest.raises(ValueError, match="no .*ticket"):
        Rules([rule(pattern=r"^x$")])
    with pytest.raises(ValueError, match="kind"):
        Rules([rule(kind=Kind.MAIL)])


def test_rules_that_name_no_tracker_share_one():
    rules = Rules([rule("a", r"^A (?P<ticket>\d+)$"), rule("b", r"^B (?P<ticket>\d+)$"),
                   rule("c", r"^C (?P<ticket>\d+)$", tracker="desk")])
    assert [rules.match(s).tracker for s in ("A 12", "B 12", "C 12")] == ["", "", "desk"]


def test_a_tracker_cannot_contain_a_colon():
    with pytest.raises(ValueError, match="tracker 'a:b' must not contain ':'"):
        Rules([rule(tracker="a:b")])


def test_url_fills_in_the_ticket():
    assert Rules([rule(url="https://t.example/{ticket}")]).match("[T-1] x").url == "https://t.example/T-1"
    assert Rules([rule()]).match("[T-1] x").url is None


GITHUB = r"^\[(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)\] .* \(Issue #(?P<ticket>\d+)\)$"


def test_url_fills_in_every_named_group():
    rules = Rules([rule(pattern=GITHUB, url="https://github.com/{owner}/{repo}/issues/{ticket}")])
    assert rules.match("[acme/web] Login broken (Issue #12)").url == "https://github.com/acme/web/issues/12"


def test_no_url_when_a_group_it_names_took_no_part_or_is_empty():
    rules = Rules([rule(pattern=r"^(?:(?P<project>\w*): )?#(?P<ticket>\d+)$", url="https://t.example/{project}/{ticket}")])
    assert rules.match("web: #3").url == "https://t.example/web/3"
    assert rules.match("#3").url is None
    assert rules.match(": #3").url is None


def test_url_percent_encodes_the_groups_so_a_subject_cannot_pick_the_path_or_end_a_link():
    rules = Rules([rule(pattern=r"^\[(?P<ticket>.+)\]$", url="https://t.example/browse/{ticket}")])
    assert rules.match("[../admin?x=1#> [y](z]").url == \
        "https://t.example/browse/..%2Fadmin%3Fx%3D1%23%3E%20%5By%5D%28z"


@pytest.mark.parametrize("url, message", [
    ("https://t.example/", "must contain {ticket}"),
    ("https://t.example/{repo}/{ticket}", "{repo} is not a group"),
    ("https://t.example/{ticket!r}", "{ticket} must be a plain {name}"),
    ("https://t.example/{ticket:>9}", "{ticket} must be a plain {name}"),
    ("https://t.example/{ticket", "url"),
])
def test_a_url_may_name_only_groups_of_the_subject_and_must_name_the_ticket(url, message):
    with pytest.raises(ValueError, match=message):
        Rules([rule(url=url)])


RT = r"^Request #(?P<ticket>\d+) \((?P<queue>\w*)\)"


def test_actions_fill_in_their_templates_in_order_and_leave_out_one_whose_group_is_empty():
    take = Action("Take", "https://rt.example/Ticket/Display.html?id={ticket}&Action=Take")
    queue = Action("Queue", "https://rt.example/Search?queue={queue}&id={ticket}")
    rules = Rules([rule(pattern=RT, actions=(take, queue))])
    assert rules.match("Request #7 (ops)").actions == (
        Action("Take", "https://rt.example/Ticket/Display.html?id=7&Action=Take"),
        Action("Queue", "https://rt.example/Search?queue=ops&id=7"))
    assert rules.match("Request #7 ()").actions == (Action("Take", "https://rt.example/Ticket/Display.html?id=7"
                                                            "&Action=Take"),)
    assert Rules([rule()]).match("[T-1] x").actions == ()


def test_an_action_is_checked_as_a_url_is():
    with pytest.raises(ValueError, match=r"action 'Take': url field \{repo\} is not a group"):
        Rules([rule(actions=(Action("Take", "https://t.example/{repo}/{ticket}"),))])
    with pytest.raises(ValueError, match="action 'Take': url must contain {ticket}"):
        Rules([rule(actions=(Action("Take", "https://t.example/"),))])
    with pytest.raises(ValueError, match="action label must not be blank"):
        Rules([rule(actions=(Action(" ", "https://t.example/{ticket}"),))])


def test_fingerprint_changes_with_what_matching_depends_on_only():
    base = Rules([rule()]).fingerprint
    assert Rules([rule()]).fingerprint == base
    assert Rules([rule(tracker="other")]).fingerprint != base
    assert Rules([rule(url="https://x/{ticket}")]).fingerprint != base
    assert Rules([rule(actions=(Action("Take", "https://x/{ticket}"),))]).fingerprint != base
    assert Rules([rule(state="Open")]).fingerprint != base
    assert Rules([rule(body=re.compile(r"(?P<state>x)"))]).fingerprint != base
    assert Rules([rule(body=re.compile(r"(?P<state>x)", re.M))]).fingerprint != (
        Rules([rule(body=re.compile(r"(?P<state>x)"))]).fingerprint)
    assert Rules([rule(pattern=r"^\[(?P<ticket>T-\d+)\]")]).fingerprint != base


def test_a_body_pattern_fills_in_what_the_subject_did_not_give_and_the_subject_wins():
    body = re.compile(r"^Status: (?P<state>.+)$|^Component: (?P<category>.+)$|^Title: (?P<title>.+)$",
                      re.IGNORECASE | re.MULTILINE)
    rules = Rules([rule(body=body)])
    m = rules.match("[T-1] Disk full", head="Hello\nStatus: Resolved\n")
    assert (m.title, m.state, m.category) == ("Disk full", "Resolved", None)
    m = rules.match("[T-1] Disk full", head="Title: other\nComponent: Ops")
    assert (m.title, m.state, m.category) == ("Disk full", None, None)


def test_a_body_group_fills_in_one_the_subject_left_out_or_empty():
    body = re.compile(r"Component: (?P<category>\w+)", re.IGNORECASE)
    rules = Rules([rule(pattern=r"^\[(?P<ticket>T-\d+)\] (?P<title>.*?)(?P<category>\s*)$", body=body)])
    assert rules.match("[T-1] Disk full", head="Component: Ops").category == "Ops"


def test_a_rule_matches_on_its_subject_alone_when_its_body_pattern_does_not():
    rules = Rules([rule(body=re.compile(r"Status: (?P<state>\w+)"))])
    m = rules.match("[T-1] Disk full", head="nothing here")
    assert (m.ticket, m.state) == ("T-1", None)
    assert rules.match("[T-1] Disk full").state is None
    assert rules.match("nothing", head="Status: Closed") is None


def test_an_assignee_is_read_from_the_subject_or_else_from_the_body():
    rules = Rules([rule(pattern=r"^\[(?P<ticket>T-\d+)\] (?P<title>.+?)(?: \(@(?P<assignee>\w+)\))?$",
                        body=re.compile(r"^Assignee: (?P<assignee>.+)$", re.MULTILINE))])
    assert rules.match("[T-1] Disk full (@kim)", head="Assignee: Sam").assignee == "kim"
    assert rules.match("[T-1] Disk full", head="Hello\nAssignee: Sam").assignee == "Sam"
    assert rules.match("[T-1] Disk full").assignee is None


def test_a_body_pattern_must_name_a_group_it_can_fill_in():
    with pytest.raises(ValueError, match="body pattern names none"):
        Rules([rule(body=re.compile(r"Status: (?P<status>\w+)"))])


@pytest.mark.parametrize("group, fixed", [("state", {"state": "Open"}), ("category", {"category": "Ops"})])
def test_a_rule_cannot_fix_a_value_its_body_pattern_reads(group, fixed):
    # A mail whose body says nothing would set the fixed value, undoing what an earlier body said.
    with pytest.raises(ValueError, match=f"fixed {group}"):
        Rules([rule(body=re.compile(rf"(?P<{group}>x)"), **fixed)])
