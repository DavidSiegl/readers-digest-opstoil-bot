from datetime import UTC

from conftest import ALERT_RULE, activity, at, mail, make_config

from readers_digest import as_json
from readers_digest.digest import collect
from readers_digest.store import Source, Store
from readers_digest.teams.chat import Conversation, LastMessage, Message


def test_each_ticket_the_digest_shows_is_listed_once_with_the_lists_it_is_under_as_fields(tmp_path):
    cfg = make_config(ALERT_RULE)
    with Store(tmp_path / "state.db", cfg.rules) as store:
        store.record([
            mail("[OPS-1] fresh is now Open", at(10)),
            mail("[OPS-2] moved is now Open", at(1)), mail("[OPS-2] moved is now Waiting", at(10)),
            mail("[OPS-3] quiet is now Open", at(4)),
            mail("[OPS-4] done is now Open", at(1)), mail("[OPS-4] done is now Closed", at(10)),
            mail("[OPS-5] later is now Open", at(4)),
            mail("[FIRING:1] HighCPU", at(10)),
        ])
        store.snooze(next(t for t in store.tickets() if t.id == "OPS-5"), at(20))
        d = collect(store, cfg, at(9), at(11))
    tickets = {x["id"]: x for x in as_json.digest(d, UTC)["tickets"]}
    assert len(tickets) == len(as_json.digest(d, UTC)["tickets"])
    flags = {i: [f for f in ("new", "changed", "stale", "closed") if x[f]] for i, x in tickets.items()}
    assert flags == {"OPS-1": ["new"], "OPS-2": ["changed"], "OPS-3": ["stale"], "OPS-4": ["closed"], "OPS-5": [],
                     "HighCPU": []}  # a section's tickets are in no list but its own
    assert tickets["OPS-5"]["snoozed"] == {"until": "2026-11-20T10:00:00+00:00"}
    assert tickets["OPS-1"]["snoozed"] is None
    assert tickets["HighCPU"]["section"] == "Alerts" and tickets["OPS-1"]["section"] is None
    assert tickets["OPS-1"]["first_seen"] == "2026-11-10T10:00:00+00:00"


def test_teams_chats_unread_and_waiting_for_a_reply_are_listed_with_teams_on(tmp_path):
    cfg = make_config("[teams]\nenabled = true\nreply_after_hours = 4\n")
    with Store(tmp_path / "state.db", cfg.rules) as store:
        store.mark_ok(Source.TEAMS, at(4))
        store.record_teams(
            [Conversation("grp", "group", "Ops chat", at(4, 2), unread=True),
             Conversation("dm", "1:1", "", at(4, 1), last=LastMessage("1", at(4, 1), "Bob", False))],
            [Message("grp", "2", at(4, 2), "8:orgid:bob", "Bob", "ping", False, True),
             Message("dm", "1", at(4, 1), "8:orgid:bob", "Bob", "Can you check?", False, False)])
        out = as_json.digest(collect(store, cfg, at(3), at(4, 9)), UTC)
    assert out["sources"]["teams"]["last_ok_at"] == "2026-11-04T10:00:00+00:00"
    [grp] = [u for u in out["teams"] if u["id"] == "grp"]
    assert grp["title"] == "Ops chat" and grp["kind"] == "group" and grp["tag"] is None
    assert grp["messages"] == [{"id": "2", "sent_at": "2026-11-04T02:00:00+00:00", "sender": "Bob", "text": "ping",
                                "mentions_me": True, "quotes_me": False}]
    assert out["teams_waiting"] == [{"key": "teams:dm:1", "id": "dm", "title": "Bob", "sender": "Bob",
                                     "sent_at": "2026-11-04T01:00:00+00:00", "text": "Can you check?"}]


def test_channel_threads_are_listed_with_their_activities_and_null_with_teams_off(tmp_path):
    cfg = make_config("[teams]\nenabled = true\n")
    with Store(tmp_path / "state.db", cfg.rules) as store:
        store.record_activities([activity("1", at(4))])
        out = as_json.digest(collect(store, cfg, at(3), at(4, 9)), UTC)
        off = as_json.digest(collect(store, make_config(), at(3), at(4, 9)), UTC)
    [x] = out["teams_channels"]
    assert {k: v for k, v in x.items() if k != "link"} == {
        "key": "teams-channel:1", "channel_id": "19:deploys@thread.tacv2", "root_id": "100", "team": "Platform",
        "channel": "Deployments", "tag": None,
        "activities": [{"id": "1", "kind": "mention", "message_id": "10", "at": "2026-11-04T10:00:00+00:00",
                        "sender": "Ada Example", "text": "check the rollout?"}]}
    assert x["link"].startswith("https://teams.microsoft.com/l/message/")
    assert off["teams_channels"] is None
