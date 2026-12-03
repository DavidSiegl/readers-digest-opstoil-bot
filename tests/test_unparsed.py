from conftest import at, mail

from readers_digest.unparsed import Group, group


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
