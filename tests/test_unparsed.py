import pytest
from conftest import at, mail, make_config

from readers_digest.rules import Rules
from readers_digest.unparsed import Group, Suggestion, format_groups, group, rule_for


def test_subjects_group_by_the_longest_word_prefix_they_share_with_another():
    mails = [mail("[JIRA] (OPS-1) Disk full", at(1)), mail("[JIRA] (OPS-2) Backup late", at(2)),
             mail("[JIRA] Updates for OPS-1: Disk full", at(3)), mail("[JIRA] Updates for OPS-3: Cert", at(4)),
             mail("[JIRA] Updates for OPS-4: Fan", at(5))]
    assert group(mails) == [
        Group("t@example.com", "[JIRA] Updates for", ("[JIRA] Updates for OPS-4: Fan",
                                                      "[JIRA] Updates for OPS-3: Cert",
                                                      "[JIRA] Updates for OPS-1: Disk full")),
        Group("t@example.com", "[JIRA]", ("[JIRA] (OPS-2) Backup late", "[JIRA] (OPS-1) Disk full")),
    ]


def test_senders_group_apart_by_address_most_mail_first():
    mails = [mail("Request #1 done", at(1), sender="Desk <HELP@desk.example>"), mail("Request #2 done", at(2),
             sender="help@desk.example"), mail("Request #3 done", at(3), sender="other@x.example")]
    assert [(g.sender, g.prefix, len(g.subjects)) for g in group(mails)] == [
        ("help@desk.example", "Request", 2), ("other@x.example", "Request #3 done", 1)]


def test_a_subject_sharing_no_first_word_is_its_own_group_and_subjects_are_one_line():
    mails = [mail("Weekly\n  report", at(1)), mail("Outage notice", at(2)), mail("", at(3))]
    assert [(g.prefix, g.subjects) for g in group(mails)] == [
        ("", ("",)), ("Outage notice", ("Outage notice",)), ("Weekly report", ("Weekly report",))]


def test_no_mail_gives_no_groups():
    assert group([]) == []


def test_a_repeated_subject_stays_in_its_template_s_group():
    mails = [mail("[JIRA] (OPS-1) Disk full", at(d)) for d in (1, 2, 3)]
    mails += [mail("[JIRA] (OPS-2) Backup late", at(4)), mail("[JIRA] (OPS-3) Cert", at(5))]
    assert [(g.prefix, len(g.subjects)) for g in group(mails)] == [("[JIRA]", 5)]


def suggested(subjects: list[str], sender: str = "jira@x.example") -> Suggestion | None:
    """The suggestion for the group of `subjects`, newest first, all from `sender`, as group() makes it."""
    [g] = group([mail(s, at(len(subjects) - i), sender=sender) for i, s in enumerate(subjects)])
    return rule_for(g, "suggested-1")


def loaded(s: Suggestion) -> Rules:
    """The rules of the test config with `s` appended, as the config loader reads them."""
    return make_config(s.toml).rules


@pytest.mark.parametrize("subjects, ticket, title", [
    (["[JIRA] (OPS-12) Disk full", "[JIRA] (OPS-3) Cert"], "OPS-12", "Disk full"),
    (["Build 41 failed on main", "Build 42 passed"], "41", "failed on main"),
    (["[acme/web] Login broken (Issue #12)", "[acme/web] Slow (Issue #9)"], "12", None),
    (["Request #48213 (it's jammed): open"], "48213", "(it's jammed): open"),
    (["[JIRA] 2 comments on OPS-12: Disk full", "[JIRA] 3 comments on OPS-13: Cert"], "OPS-12", "Disk full"),
    (["[JIRA] (ABC2-12) Disk full", "[JIRA] (ABC2-13) Cert"], "ABC2-12", "Disk full"),
    (["Incident INC-7 updated: priority 2", "Incident INC-7 updated: priority 3"], "INC-7",
     "updated: priority 2"),
    (["Alert (OPS-12) [P1] Disk full", "Alert (OPS-13) #3 Cert"], "OPS-12", "[P1] Disk full"),
    (["Bob's \U0001F600 OPS-1 x", "Bob's \U0001F600 OPS-2 y"], "OPS-1", "x"),
])
def test_a_suggestion_loads_as_a_rule_that_reads_the_ticket_and_matches_its_group(subjects, ticket, title):
    s = suggested(subjects)
    assert s is not None and s.matched == len(subjects)
    m = loaded(s).match(subjects[0], "Jira <jira@x.example>")
    assert (m.rule, m.ticket, m.title, m.state, m.category) == ("suggested-1", ticket, title, None, None)
    assert loaded(s).match(subjects[0], "other@x.example") is None


def test_a_suggestion_matches_the_subject_as_stored_not_only_as_shown():
    s = suggested(["[JIRA] (OPS-1) Disk full", "[JIRA] (OPS-2) Cert"])
    assert loaded(s).match("[JIRA]  (OPS-1)\tDisk full", "jira@x.example").ticket == "OPS-1"


def test_a_suggestion_counts_the_subjects_it_does_not_match():
    s = suggested(["[JIRA] (OPS-1) Disk full", "[JIRA] Updates for OPS-2: Fan", "[JIRA] nothing"])
    assert s.matched == 1
    assert s.toml.startswith("# matches 1 of 3\n")


def test_no_suggestion_without_a_ticket_id_and_no_sender_line_without_a_sender():
    assert suggested(["Weekly report"]) is None
    s = suggested(["Build 41 failed"], sender="")
    assert "sender" not in s.toml and s.matched == 1


def test_format_groups_with_suggest_appends_each_group_s_suggestion():
    groups = group([mail("Build 41 failed", at(1)), mail("Build 42 failed", at(2)), mail("Weekly report", at(3))])
    text = format_groups(groups, 1, suggest=True)
    assert text == (
        "t@example.com: 3 mails\n"
        "  2  Build\n"
        "       Build 42 failed\n"
        f"{indented(rule_for(groups[0], 'suggested-1').toml)}"
        "  1  Weekly report\n"
        "       Weekly report\n"
        "       (no ticket id to read: no rule suggested)\n")
    assert format_groups(groups, 1) == text.replace(indented(rule_for(groups[0], "suggested-1").toml), "").replace(
        "       (no ticket id to read: no rule suggested)\n", "")


def indented(toml: str) -> str:
    return "".join(f"       {line}\n" for line in toml.splitlines())
