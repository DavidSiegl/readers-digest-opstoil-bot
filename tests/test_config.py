import re

import pytest
from conftest import ALERT_RULE, CONFIG, make_config

from readers_digest import config
from readers_digest.config import ConfigError, Role, Security


def test_example_config_parses():
    cfg = config.load(config.Path(__file__).parent.parent / "config.example.toml")
    assert [a.name for a in cfg.accounts] == ["work"]
    assert cfg.teams.enabled is False
    assert cfg.teams.reply_after_hours == 4
    assert cfg.rules.match("[JIRA] (OPS-7) Disk full on db01").ticket == "OPS-7"
    assert cfg.rules.match("[Jira] Updates for OPS-7: Disk full on db01").title == "Disk full on db01"
    # README's `match` example.
    m = cfg.rules.match("Request #48213 (Printer jammed): In progress", "help@helpdesk.example.com")
    assert (m.ticket, m.state, m.category) == ("48213", "In progress", "Helpdesk")


def _uncommented(text: str, first: str) -> str:
    """`text` with the run of commented-out TOML lines that starts at the first line `first` uncommented."""
    lines = text.splitlines(keepends=True)
    i = lines.index(first + "\n")
    while i < len(lines) and re.match(r"# (\[|[\w-]+ = )", lines[i]):
        lines[i] = lines[i][2:]
        i += 1
    return "".join(lines)


def test_example_configs_commented_actions_build_rt_and_jira_dc_links(tmp_path):
    example = (config.Path(__file__).parent.parent / "config.example.toml").read_text()
    # The Jira rule's actions come first, then the commented-out RT rule.
    path = tmp_path / "config.toml"
    path.write_text(_uncommented(_uncommented(example, "# [rule.actions]"), "# [[rule]]"))
    rules = config.load(path).rules

    def links(subject: str) -> list[tuple[str, str]]:
        m = rules.match(subject)
        return [(a.label, a.url) for a in m.actions]
    assert links("[JIRA] (OPS-7) Disk full on db01") == [
        ("Assign", "https://jira.example.com/secure/AssignIssue!default.jspa?key=OPS-7"),
        ("Comment", "https://jira.example.com/secure/AddComment!default.jspa?key=OPS-7")]
    assert links("[rt.example.com #48213] Printer jammed") == [
        ("Take", "https://rt.example.com/Ticket/Display.html?id=48213&Action=Take"),
        ("Reply", "https://rt.example.com/Ticket/Update.html?id=48213&Action=Respond"),
        ("Resolve", "https://rt.example.com/Ticket/Update.html?id=48213&Action=Comment&DefaultStatus=resolved")]


def test_defaults_and_derived_values(cfg):
    a = cfg.accounts[0]
    assert (a.port, a.security) == (993, Security.SSL)
    assert [f.role for f in a.folders] == [Role.TICKETS, Role.MAIL]
    assert cfg.mailboxes() == [("work", "INBOX")]
    assert cfg.digest.is_closed("RESOLVED") and not cfg.digest.is_closed(None)
    assert cfg.review.command is None


@pytest.mark.parametrize("extra, message", [
    ("[digest]\nstale_dayz = 3\n", "stale_dayz: unknown key"),
    ("[sync]\nbackfill_days = true\n", "backfill_days: must be a whole number"),
    ("[sync]\ntimeout_s = 0\n", "timeout_s: must be more than 0"),
    ("[teams]\nenabled = 1\n", "enabled: must be true or false"),
    ("[teams]\nreply_after_hours = 0\n", "reply_after_hours: must be more than 0"),
    ("[digest]\nstale_days = 14\nwindow_days = 14\n", "stale_days: must be less than window_days"),
    ("[digest]\nstale_days = { default = 3, Helpdesk = 20 }\n",
     "stale_days: must be less than window_days for helpdesk \\(20 against 14\\)"),
    ("[digest]\nstale_days = 3\nwindow_days = { Helpdesk = 2 }\n",
     "stale_days: must be less than window_days for helpdesk \\(3 against 2\\)"),
    ("[digest]\nstale_days = { Helpdesk = -1 }\n", "stale_days.Helpdesk: must not be negative"),
    ("[digest]\nstale_days = { Helpdesk = \"1\" }\n", "stale_days.Helpdesk: must be a whole number"),
    ("[digest]\nstale_days = \"1\"\n", "stale_days: must be a whole number or a table"),
    ("[digest]\nstale_days = { Helpdesk = 1, HELPDESK = 2 }\n", "stale_days: HELPDESK is named twice"),
    ("[digest]\nstale_days = { default = 1, DEFAULT = 2 }\n", "stale_days: DEFAULT is named twice"),
    ("[[rule]]\nname = \"x\"\nsubject = \"(\"\n", "not a regular expression"),
    ("[[rule]]\nname = \"x\"\nsubject = \"x\"\n", "no .*ticket"),
    ("[[rule]]\nname = \"update\"\nsubject = \"(?P<ticket>x)\"\n", "used twice"),
    ("[[rule]]\nname = \"y\"\nsubject = \"(?P<ticket>x)\"\nurl = \"https://x/\"\n", "must contain {ticket}"),
    ("[[rule]]\nname = \"y\"\nsubject = \"(?P<ticket>x)\"\nurl = \"https://x/{repo}/{ticket}\"\n",
     "{repo} is not a group"),
    ("[[rule]]\nname = \"y\"\nsubject = \"(?P<ticket>x)\"\nbody = \"(\"\n", "body: not a regular expression"),
    ("[[rule]]\nname = \"y\"\nsubject = \"(?P<ticket>x)\"\nbody = \"(?P<status>x)\"\n", "body pattern names none"),
    ("[[rule]]\nname = \"y\"\nsubject = \"(?P<ticket>x)\"\nsection = \" \"\n", "section: must not be blank"),
    ("[[rule]]\nname = \"y\"\nsubject = \"(?P<ticket>x)\"\n[rule.actions]\nTake = 1\n",
     "rule\\[2\\]\\.actions\\.Take: must be a string"),
    ("[[rule]]\nname = \"y\"\nsubject = \"(?P<ticket>x)\"\nactions = \"x\"\n", "actions: must be a table"),
    ("[[rule]]\nname = \"y\"\nsubject = \"(?P<ticket>x)\"\n[rule.actions]\nTake = \"https://x/\"\n",
     "action 'Take': url must contain {ticket}"),
    ("[review]\nmask = [\"emails\"]\n", "mask: each must be one of email, phone, not 'emails'"),
    ("[review]\nmask_patterns = [\"(\"]\n", "mask_patterns: not a regular expression"),
])
def test_mistakes_name_the_key(extra, message):
    # [digest] is already in CONFIG, so those cases replace it instead.
    base = CONFIG.split("[digest]")[0] if extra.startswith("[digest]") else CONFIG
    with pytest.raises(ConfigError, match=message):
        make_config(extra, base)


def test_days_are_one_number_or_a_table_by_category_ignoring_case_with_a_default():
    s = make_config("[digest]\nstale_days = { default = 4, Helpdesk = 1 }\nwindow_days = 30\n",
                    CONFIG.split("[digest]")[0]).digest
    assert [s.stale_days.of(c) for c in ("helpdesk", "HELPDESK", "OPS", None)] == [1, 1, 4, 4]
    assert (s.stale_days.uniform, s.window_days.of("Helpdesk"), s.window_days.uniform) == (None, 30, 30)
    plain = make_config().digest
    assert (plain.stale_days.of("OPS"), plain.stale_days.uniform, plain.window_days.uniform) == (5, 5, 14)
    capital = make_config("[digest]\nstale_days = { Default = 2, Helpdesk = 1 }\n", CONFIG.split("[digest]")[0])
    assert capital.digest.stale_days.of("OPS") == 2
    no_default = make_config("[digest]\nstale_days = { Helpdesk = 1 }\n", CONFIG.split("[digest]")[0]).digest
    assert no_default.stale_days.of("OPS") == 5


def test_masks_are_the_built_in_kinds_named_in_their_own_order_then_the_patterns():
    r = make_config("[review]\nmask = [\"phone\", \"email\", \"phone\"]\nmask_patterns = ['acme-\\d+']\n").review
    assert [k for k, _ in r.masks] == ["email", "phone", "private"]
    assert r.masks[2][1].search("ACME-42")


def test_a_rule_may_name_a_section_spaces_around_it_ignored():
    rules = make_config(ALERT_RULE.replace('"Alerts"', '" Alerts "')).rules.rules
    assert [(r.name, r.section) for r in rules] == [("reminder", None), ("update", None), ("alert", "Alerts")]


def test_a_rules_actions_are_read_in_the_order_written_their_labels_stripped():
    rules = make_config("[[rule]]\nname = \"rt\"\nsubject = '^RT #(?P<ticket>\\d+)'\n[rule.actions]\n"
                        "Take = \"https://rt/{ticket}/take\"\n\" Reply \" = \"https://rt/{ticket}/reply\"\n").rules.rules
    assert [(a.label, a.url) for a in rules[-1].actions] == [("Take", "https://rt/{ticket}/take"),
                                                            ("Reply", "https://rt/{ticket}/reply")]
    assert rules[0].actions == ()


def test_focus_assignee_is_a_pattern_found_ignoring_case():
    focus = make_config("focus_assignee = '^kim'\n").digest.focus_assignee
    assert focus.search("Kim Doe") and not focus.search("Sam")
    assert make_config().digest.focus_assignee is None


def test_plain_imap_only_to_this_machine():
    plain = CONFIG.replace('host = "imap.example.com"', 'host = "imap.example.com"\nsecurity = "plain"')
    with pytest.raises(ConfigError, match="unencrypted"):
        make_config(base=plain)
    local = plain.replace('host = "imap.example.com"', 'host = "127.0.0.1"')
    assert make_config(base=local).accounts[0].port == 143


def test_missing_file_says_where_to_start(tmp_path):
    with pytest.raises(ConfigError, match="config.example.toml"):
        config.load(tmp_path / "nope.toml")


def test_default_path_follows_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert config.default_path() == tmp_path / "readers-digest" / "config.toml"
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")
    assert config.default_path().parent.parent == config.Path.home() / ".config"
