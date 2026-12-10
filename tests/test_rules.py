import re

import pytest

from readers_digest import rules as rules_module
from readers_digest.rules import Action, Kind, Rule, Rules, address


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


# Notification mails of the trackers config.example.toml has rules for, as
# (sender, subject, start of the text part), each with what its rule must read:
# (rule, tracker, ticket, title, state, category, url). Reconstructed from
# upstream templates and public archives, names and numbers replaced; the
# research note docs/research/tracker-notification-mails.md says where each
# comes from (G1… GitHub, L1… GitLab, D1… Jira Data Center, C1… Jira Cloud).
_GH_URL = "https://github.com/acme/web/issues/"
_GH_FOOT = "\n\n-- \nReply to this email directly or view it on GitHub:\nhttps://github.com/acme/web/issues/12\n"
_GL_FOOT = "\n\n-- \nReply to this email directly or view it on GitLab: https://gitlab.example.com/acme/web/-/issues/12\n"
_DC_QUOTE = ("\n\n> Disk full on db01\n> -----------------\n>\n>                 Key: OPS-1234\n"
             ">                 URL: https://jira.example.com/browse/OPS-1234\n>             Project: ACME Operations\n"
             ">          Issue Type: Incident\n>            Reporter: alice\n>            Assignee: bob\n")
_DC_TAB = ("\n\n     [ https://jira.example.com/browse/OPS-1234"
           "?page=com.atlassian.jira.plugin.system.issuetabpanels:all-tabpanel ]\n\n")
_DC_URL = "https://jira.example.com/browse/OPS-1234"
_CLOUD_URL = "https://acme.atlassian.net/browse/OPS-1234"


def _cloud(actor: str, verb: str, change: str) -> str:
    """A Jira Cloud batched text part for OPS-1234, `change` being its line after the actor and time."""
    link = "( https://acme.atlassian.net/browse/OPS-1234?atlOrigin=eyJp )"
    return (f"{actor} *{verb}*. ACME Operations/OPS-1234 Disk full on db01 " + "‌\xa0" * 100 + "‌\n\n"
            f"{actor} *{verb}*.\n\nACME Operations ( https://acme.atlassian.net/browse/OPS?atlOrigin=eyJp )\n\n/\n\n"
            f"OPS-1234 {link}\n\nDisk full on db01 {link}\n{actor} 10:05\xa0AM\xa0CET{change}\n\nView issue {link}\n")


TRACKER_MAILS = {
    "G1 issue opened": (
        "alice <notifications@github.com>", "[acme/web] Login broken on Safari (Issue #12)",
        "alice created an issue (acme/web#12)\n\nThe login button does nothing on Safari 18." + _GH_FOOT,
        ("github", "github", "12", "Login broken on Safari", None, "acme/web", _GH_URL + "12")),
    "G2 comment": (
        "Bob Builder <notifications@github.com>", "Re: [acme/web] Login broken on Safari (Issue #12)",
        "bob left a comment (acme/web#12)\n\nReproduced on 18.1 as well." + _GH_FOOT,
        ("github", "github", "12", "Login broken on Safari", None, "acme/web", _GH_URL + "12")),
    "G3 closed": (
        "alice <notifications@github.com>", "Re: [acme/web] Login broken on Safari (Issue #12)",
        "Closed #12 as completed." + _GH_FOOT,
        ("github", "github", "12", "Login broken on Safari", "Closed", "acme/web", _GH_URL + "12")),
    "G3b closed as not planned": (
        "alice <notifications@github.com>", "Re: [acme/web] Login broken on Safari (Issue #12)",
        "Closed #12 as not planned." + _GH_FOOT,
        ("github", "github", "12", "Login broken on Safari", "Closed", "acme/web", _GH_URL + "12")),
    "G4 reopened": (
        "Bob Builder <notifications@github.com>", "Re: [acme/web] Login broken on Safari (Issue #12)",
        "Reopened #12." + _GH_FOOT,
        ("github", "github", "12", "Login broken on Safari", "Reopened", "acme/web", _GH_URL + "12")),
    "G5 PR merged": (
        "alice <notifications@github.com>", "Re: [acme/web] Fix Safari login (PR #34)",
        "Merged #34 into main." + _GH_FOOT,
        ("github", "github", "34", "Fix Safari login", "Merged", "acme/web", _GH_URL + "34")),
    "G5b PR opened, its description starting like an event": (
        "alice <notifications@github.com>", "[acme/web] Fix Safari login (PR #34)",
        "Merged #33 first, then this.\n\nYou can view, comment on, or merge this pull request online at:" + _GH_FOOT,
        ("github", "github", "34", "Fix Safari login", None, "acme/web", _GH_URL + "34")),
    "G6 thread from before Issue/PR in subjects": (
        "annevk <notifications@github.com>", "Re: [acme/web] Is `long?` an integer type? (#670)",
        "Closed #670 as completed via #1624." + _GH_FOOT,
        ("github", "github", "670", "Is `long?` an integer type?", "Closed", "acme/web", _GH_URL + "670")),
    "L1 issue created": (
        "Alice Smith (@alice) <gitlab@gitlab.example.com>", "Web | Login broken on Safari (#12)",
        "\n\nIssue created by Alice Smith: https://gitlab.example.com/acme/web/-/issues/12\n\nAssignee: Bob Builder\n\n"
        "The login button does nothing on Safari 18." + _GL_FOOT,
        ("gitlab", "gitlab", "#12", "Login broken on Safari", None, "Web", None)),
    "L2 comment": (
        "Bob Builder (@bob) <gitlab@gitlab.example.com>", "Re: Web | Login broken on Safari (#12)",
        "\n\nBob Builder commented: https://gitlab.example.com/acme/web/-/issues/12#note_123456\n\n"
        "[Private project]\n\nReproduced on 18.1 as well." + _GL_FOOT,
        ("gitlab", "gitlab", "#12", "Login broken on Safari", None, "Web", None)),
    "L3 issue closed": (
        "Alice Smith (@alice) <gitlab@gitlab.example.com>", "Re: Web | Login broken on Safari (#12)",
        "\n\nIssue was closed by Alice Smith\n\nIssue #12: https://gitlab.example.com/acme/web/-/issues/12" + _GL_FOOT,
        ("gitlab", "gitlab", "#12", "Login broken on Safari", "closed", "Web", None)),
    "L4 issue reopened": (
        "Bob Builder (@bob) <gitlab@gitlab.example.com>", "Re: Web | Login broken on Safari (#12)",
        "\n\nIssue was reopened by Bob Builder\n\nIssue 12: https://gitlab.example.com/acme/web/-/issues/12" + _GL_FOOT,
        ("gitlab", "gitlab", "#12", "Login broken on Safari", "reopened", "Web", None)),
    "L5 MR merged, gitlab.com": (
        "Alice Smith (@alice) <gitlab@mg.gitlab.com>", "Re: Web | Fix Safari login (!34)",
        "\n\nMerge request !34 was merged\n\nMerge request URL: https://gitlab.com/acme/web/-/merge_requests/34\n\n"
        "Branches: fix-safari-login to main\n\nAuthor: Alice Smith\nAssignee: Bob Builder" + _GL_FOOT,
        ("gitlab", "gitlab", "!34", "Fix Safari login", "merged", "Web", None)),
    "L6 MR closed": (
        "Alice Smith (@alice) <gitlab@mg.gitlab.com>", "Re: Web | Fix Safari login (!34)",
        "\n\nMerge request !34 was closed by Alice Smith" + _GL_FOOT,
        ("gitlab", "gitlab", "!34", "Fix Safari login", "closed", "Web", None)),
    "D1 created": (
        '"alice (Jira)" <jira@jira.example.com>', "[JIRA] (OPS-1234) Disk full on db01",
        "alice created OPS-1234:\n-----------------------\n\n             Summary: Disk full on db01\n"
        "                 Key: OPS-1234\n             Project: ACME Operations\n            Assignee: bob\n\n\n"
        "/var on db01 is at 100 %.\n\n\n\n--\nThis message was sent by Atlassian Jira\n(v9.12.2#912002)",
        ("jira", "jira", "OPS-1234", "Disk full on db01", None, "OPS", _DC_URL)),
    "D2 commented": (
        '"bob (Jira)" <jira@jira.example.com>', "[JIRA] (OPS-1234) Disk full on db01",
        _DC_TAB + "bob commented on OPS-1234:\n-------------------------\n\n"
        "Old logs removed, the disk closed OPS-1234.\nStatus: Done" + _DC_QUOTE,
        ("jira", "jira", "OPS-1234", "Disk full on db01", None, "OPS", _DC_URL)),
    "D3 resolved": (
        '"bob (Jira)" <jira@jira.example.com>', "[JIRA] (OPS-1234) Disk full on db01",
        _DC_TAB + "bob resolved OPS-1234.\n----------------------\n    Resolution: Done" + _DC_QUOTE,
        ("jira", "jira", "OPS-1234", "Disk full on db01", "resolved", "OPS", _DC_URL)),
    "D4 status through an Updated event": (
        '"bob (Jira)" <jira@jira.example.com>', "[JIRA] (OPS-1234) Disk full on db01",
        _DC_TAB + "bob updated OPS-1234:\n---------------------\n    Resolution: Done\n"
        "        Status: Done  (was: In Progress)" + _DC_QUOTE,
        ("jira", "jira", "OPS-1234", "Disk full on db01", "Done", "OPS", _DC_URL)),
    "D5 reopened": (
        '"alice (Jira)" <jira@jira.example.com>', "[JIRA] (OPS-1234) Disk full on db01",
        _DC_TAB + "alice reopened OPS-1234:\n------------------------\n\nFull again this morning." + _DC_QUOTE,
        ("jira", "jira", "OPS-1234", "Disk full on db01", "reopened", "OPS", _DC_URL)),
    "D6 batched": (
        '"Jira" <jira@jira.example.com>', "[JIRA] Updates for OPS-1234: Disk full on db01",
        "ACME Operations / OPS-1234 [Done]\n\nDisk full on db01\n\n" + "=" * 40,
        ("jira-batched", "jira", "OPS-1234", "Disk full on db01", "Done", "OPS", _DC_URL)),
    "C1 commented": (
        '"bob (Jira)" <jira@acme.atlassian.net>', "[JIRA] (OPS-1234) Disk full on db01",
        _cloud("bob", "added 1 new comment", "\n\nOld logs removed, Status: In Progress Done"),
        ("jira-cloud", "jira-cloud", "OPS-1234", "Disk full on db01", None, "OPS", _CLOUD_URL)),
    "C2 status to Done": (
        '"bob (Jira)" <jira@acme.atlassian.net>', "[JIRA] (OPS-1234) Disk full on db01",
        _cloud("bob", "made 2 updates", " Resolution: Done Status: In Progress Done"),
        ("jira-cloud", "jira-cloud", "OPS-1234", "Disk full on db01", "Done", "OPS", _CLOUD_URL)),
    "C3 reopened": (
        '"alice (Jira)" <jira@acme.atlassian.net>', "[JIRA] (OPS-1234) Disk full on db01",
        _cloud("alice", "made 1 update", " Status: Done To Do"),
        ("jira-cloud", "jira-cloud", "OPS-1234", "Disk full on db01", "To Do", "OPS", _CLOUD_URL)),
    "C4 created": (
        '"alice (Jira)" <jira@acme.atlassian.net>', "[JIRA] (OPS-1234) Disk full on db01",
        "alice ( https://acme.atlassian.net/secure/ViewProfile.jspa?accountId=5b10 ) *created* an issue\n\n"
        "ACME Operations ( https://acme.atlassian.net/browse/OPS ) / Incident OPS-1234 Disk full on db01\n\n"
        "Issue Type: Incident Assignee: bob Created: 06/Dec/2026 09:43 AM Priority: High Reporter: alice\n\n"
        "/var on db01 is at 100 %.",
        ("jira-cloud", "jira-cloud", "OPS-1234", "Disk full on db01", None, "OPS", _CLOUD_URL)),
    "C5 single-event resolve, 2023": (
        '"Sanne (Jira)" <jira@acme.atlassian.net>', "[JIRA] (OPS-1234) Disk full on db01",
        "Sanne ( https://acme.atlassian.net/secure/ViewProfile.jspa?accountId=5b10 ) *resolved* as *Fixed*\n\n"
        "ACME Operations ( … ) / Task ( … ) OPS-1234 ( … ) Disk full on db01 ( … )\n\n"
        "Change By: Sanne ( … ) Resolution: Fixed Status: Selected for Development Resolved",
        ("jira-cloud", "jira-cloud", "OPS-1234", "Disk full on db01", "Resolved", "OPS", _CLOUD_URL)),
}


@pytest.fixture(scope="module")
def example():
    from readers_digest import config
    return config.load(config.Path(__file__).parent.parent / "config.example.toml")


@pytest.mark.parametrize("sample", TRACKER_MAILS)
def test_the_example_configs_rules_read_each_trackers_notification_mail(example, sample):
    from readers_digest.imap import head
    sender, subject, text, want = TRACKER_MAILS[sample]
    m = example.rules.match(subject, sender, head(text))
    assert (m.rule, m.tracker, m.ticket, m.title, m.state, m.category, m.url) == want


def test_the_states_the_example_rules_read_for_done_count_as_closed_and_the_others_as_open(example):
    done = {"G3 closed", "G3b closed as not planned", "G5 PR merged", "G6 thread from before Issue/PR in subjects",
            "L3 issue closed", "L5 MR merged, gitlab.com", "L6 MR closed", "D3 resolved",
            "D4 status through an Updated event", "D6 batched", "C2 status to Done", "C5 single-event resolve, 2023"}
    assert {sample for sample, (*_, want) in TRACKER_MAILS.items() if example.digest.is_closed(want[4])} == done


@pytest.mark.parametrize("sender", ["Bot, Tracker <BOT@tracker.example>",
                                    "Bot, Tracker <bot@tracker.example> (Helpdesk)",
                                    "Tracker <@relay.example:bot@tracker.example>",
                                    '"Bot, Tracker" <bot@tracker.example>',
                                    "bot@tracker.example (Bot, Tracker)",
                                    "Bot (x, y) <bot@tracker.example>",
                                    "Bot <bot@tracker.example>, Bot <BOT@tracker.example>",
                                    "bot@tracker.example"])
def test_address_is_the_one_address_of_any_from_header(sender):
    assert address(sender) == "bot@tracker.example"


@pytest.mark.parametrize("sender", ["A <a@else.example>, B <B@tracker.example>", " no address "])
def test_address_is_the_whole_header_without_exactly_one(sender):
    assert address(sender) == sender.strip().lower()


def test_fingerprint_changes_with_the_matcher(monkeypatch):
    base = Rules([rule()]).fingerprint
    monkeypatch.setattr(rules_module, "MATCHER_VERSION", rules_module.MATCHER_VERSION + 1)
    assert Rules([rule()]).fingerprint != base
