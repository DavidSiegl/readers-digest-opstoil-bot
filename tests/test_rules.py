import re

import pytest

from readers_digest.rules import Kind, Rule, Rules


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


def test_fingerprint_changes_with_what_matching_depends_on_only():
    base = Rules([rule()]).fingerprint
    assert Rules([rule()]).fingerprint == base
    assert Rules([rule(tracker="other")]).fingerprint != base
    assert Rules([rule(url="https://x/{ticket}")]).fingerprint != base
    assert Rules([rule(state="Open")]).fingerprint != base
    assert Rules([rule(pattern=r"^\[(?P<ticket>T-\d+)\]")]).fingerprint != base
