import subprocess

from conftest import ALERT_RULE, CONFIG, activity, at, mail, make_config, with_assignee

from readers_digest.notify import decide, send
from readers_digest.store import Source, Store
from readers_digest.teams.chat import Conversation, Message


def run(store, cfg, now, since=None):
    """One timer run: decide, then mark what it announced, as `show --notify` does after sending."""
    line, keys = decide(store, cfg, since or at(1), now)
    store.mark_announced(keys, now)
    return line


def test_a_sync_failure_is_announced_once_per_outage(store, cfg):
    store.mark_failed(Source.MAIL, at(2), "IMAP: down")
    assert run(store, cfg, at(2)) == "mail failed: IMAP: down"
    store.mark_failed(Source.MAIL, at(3), "IMAP: still down")
    assert run(store, cfg, at(3)) is None
    store.mark_ok(Source.MAIL, at(4))
    assert run(store, cfg, at(4)) is None
    store.mark_failed(Source.MAIL, at(5), "IMAP: down again")
    assert run(store, cfg, at(5)) == "mail failed: IMAP: down again"


def test_new_focus_tickets_with_a_known_category_are_announced_once(store, cfg):
    store.record([mail("[OPS-1] old", at(1)), mail("[OPS-2] new", at(3)), mail("[OPS-3] newer", at(4)),
                  mail("[DEV-1] not mine", at(3)), mail("Reminder: OPS-4", at(3))])
    assert run(store, cfg, at(5), since=at(2)) == "2 new tickets (OPS-2, OPS-3)"
    assert run(store, cfg, at(6), since=at(2)) is None
    store.record([mail("[OPS-5] another", at(6))])
    assert run(store, cfg, at(7), since=at(2)) == "1 new ticket (OPS-5)"


def test_with_focus_assignee_new_tickets_assigned_to_others_are_not_announced_and_unassigned_ones_are(tmp_path):
    cfg = make_config("focus_assignee = '^kim$'\n", base=with_assignee())
    with Store(tmp_path / "state.db", cfg.rules) as s:
        s.record([mail("[OPS-1] mine", at(3), head="Assignee: Kim"),
                  mail("[OPS-2] theirs", at(3), head="Assignee: Sam"), mail("[OPS-3] nobody's yet", at(3))])
        assert run(s, cfg, at(5), since=at(2)) == "2 new tickets (OPS-1, OPS-3)"


def test_with_focus_assignee_a_section_whose_rule_reads_no_assignee_is_still_announced(tmp_path):
    cfg = make_config("focus_assignee = '^kim$'\n" + ALERT_RULE, base=with_assignee())
    with Store(tmp_path / "state.db", cfg.rules) as store:
        store.record([mail("[FIRING:1] HighCPU", at(2))])
        assert run(store, cfg, at(3)) == "Alerts: 1 opened (HighCPU)"


def test_more_than_three_new_tickets_are_summed_up(store, cfg):
    store.record([mail(f"[OPS-{i}] t", at(2)) for i in range(1, 6)])
    assert run(store, cfg, at(3)) == "5 new tickets (OPS-1, OPS-2, OPS-3 and 2 more)"


def test_teams_messages_to_the_reader_are_announced_once_per_new_message(store):
    cfg = make_config("[teams]\nenabled = true\n")

    def msg(cid, mid, day, mentions_me=False):
        return Message(cid, mid, at(day), "8:orgid:bob", "Bob Example", "ping", False, mentions_me)

    convs = [Conversation("dm", "1:1", "", at(3), unread=True), Conversation("grp", "group", "Ops chat", at(3),
                                                                             unread=True)]
    store.record_teams(convs, [msg("dm", "1", 2), msg("grp", "2", 2)])
    assert run(store, cfg, at(3)) == "Teams: 1 chat for you (Bob Example)"
    assert run(store, cfg, at(4)) is None
    store.record_teams(convs, [msg("dm", "1", 2), msg("grp", "2", 2), msg("grp", "3", 4, mentions_me=True)])
    assert run(store, cfg, at(5)) == "Teams: 1 chat for you (Ops chat)"


def test_a_group_chat_message_quoting_the_reader_is_announced(store):
    cfg = make_config("[teams]\nenabled = true\n")
    store.record_teams([Conversation("grp", "group", "Ops chat", at(3), unread=True)],
                       [Message("grp", "1", at(2), "8:orgid:bob", "Bob", "Yes, at 12", False, False, True)])
    assert run(store, cfg, at(3)) == "Teams: 1 chat for you (Ops chat)"


def test_teams_is_not_announced_when_teams_is_off(store, cfg):
    store.record_teams([Conversation("dm", "1:1", "", at(3), unread=True)],
                       [Message("dm", "1", at(2), "8:orgid:bob", "Bob", "ping", False, False)])
    assert decide(store, cfg, at(1), at(3)) == (None, [])


def test_send_escapes_markup_and_keeps_the_line_on_one_line():
    argv = []
    send("Teams: 1 chat for you (<b>URGENT</b>\n& more)", run=lambda a, **kw: argv.extend(a) or
         subprocess.CompletedProcess(a, 0, "", ""))
    assert argv[-1] == "Teams: 1 chat for you (&lt;b&gt;URGENT&lt;/b&gt; &amp; more)"


def test_a_snoozed_new_ticket_is_not_announced(store, cfg):
    store.record([mail("[OPS-1] noisy", at(2)), mail("[OPS-2] new", at(2))])
    store.snooze(store.tickets()[0], None)
    assert run(store, cfg, at(3)) == "1 new ticket (OPS-2)"


def test_a_sections_ticket_is_announced_when_it_opens_and_again_each_time_it_reopens(tmp_path):
    cfg = make_config(ALERT_RULE)
    with Store(tmp_path / "state.db", cfg.rules) as store:
        store.record([mail("[FIRING:1] HighCPU", at(2))])
        assert run(store, cfg, at(3)) == "Alerts: 1 opened (HighCPU)"
        assert run(store, cfg, at(4)) is None
        store.record([mail("[RESOLVED] HighCPU", at(4))])
        assert run(store, cfg, at(5)) is None
        store.record([mail("[FIRING:1] HighCPU", at(5))])
        assert run(store, cfg, at(6)) == "Alerts: 1 opened (HighCPU)"
        assert run(store, cfg, at(7)) is None


def test_a_reopening_since_since_is_announced_though_older_than_the_window(tmp_path):
    # Friday night's reopening, first read on Monday: since reaches back past the 2-day window.
    cfg = make_config(ALERT_RULE, base=CONFIG.replace("[digest]\n", "[digest]\nstale_days = 1\nwindow_days = 2\n"))
    with Store(tmp_path / "state.db", cfg.rules) as store:
        store.record([mail("[FIRING:1] HighCPU", at(1)), mail("[RESOLVED] HighCPU", at(2)),
                      mail("[FIRING:1] HighCPU", at(3, 23)), mail("[FIRING:1] HighCPU", at(5, 12))])
        assert run(store, cfg, at(6, 9), since=at(3, 0)) == "Alerts: 1 opened (HighCPU)"


def test_a_channel_thread_for_the_reader_is_announced_once_per_new_activity(store):
    cfg = make_config("[teams]\nenabled = true\n")
    store.record_activities([activity("1", at(2))])
    assert run(store, cfg, at(3)) == "Teams: 1 channel thread for you (Platform › Deployments)"
    assert run(store, cfg, at(4)) is None
    store.record_activities([activity("1", at(2)), activity("2", at(4), kind="reply")])
    assert run(store, cfg, at(5)) == "Teams: 1 channel thread for you (Platform › Deployments)"


def test_two_threads_of_one_channel_name_it_once(store):
    cfg = make_config("[teams]\nenabled = true\n")
    store.record_activities([activity("1", at(2)), activity("2", at(2), root="200")])
    assert run(store, cfg, at(3)) == "Teams: 2 channel threads for you (Platform › Deployments)"
