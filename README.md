<p align="center">
  <img src="https://raw.githubusercontent.com/DavidSiegl/readers-digest-opstoil-bot/main/src/readers_digest/gui/icons/readers-digest.svg" width="128" height="128"
       alt="A little bot in reading glasses, reading its digest">
</p>

<!-- The Python badge repeats pyproject.toml's requires-python, and the review badge what
     "Review" says a review command may be: a change to one changes the other. -->
<p align="center">
  <a href="https://github.com/DavidSiegl/readers-digest-opstoil-bot/releases/latest"><img src="https://img.shields.io/github/v/release/DavidSiegl/readers-digest-opstoil-bot" alt="Latest release"></a>
  <a href="https://github.com/DavidSiegl/readers-digest-opstoil-bot/releases"><img src="https://img.shields.io/github/downloads/DavidSiegl/readers-digest-opstoil-bot/total?label=asset%20downloads" alt="Downloads of all release assets"></a>
  <a href="https://github.com/DavidSiegl/readers-digest-opstoil-bot#review"><img src="https://img.shields.io/badge/LLM%20review-any%20model%2C%20local%20or%20hosted-informational" alt="LLM review: any model, local or hosted"></a>
  <a href="https://www.python.org"><img src="https://img.shields.io/badge/built%20with-Python%203.12%2B-3776AB?logo=python&logoColor=white" alt="Built with Python 3.12 or later"></a>
  <a href="https://github.com/DavidSiegl/readers-digest-opstoil-bot/blob/main/LICENSE"><img src="https://img.shields.io/github/license/DavidSiegl/readers-digest-opstoil-bot" alt="License"></a>
  <a href="https://github.com/DavidSiegl/readers-digest-opstoil-bot/commits/main"><img src="https://img.shields.io/github/last-commit/DavidSiegl/readers-digest-opstoil-bot" alt="Last commit"></a>
  <a href="https://ko-fi.com/davidsiegl"><img src="https://img.shields.io/badge/Ko--fi-support%20me-FF5E5B?logo=kofi&logoColor=white" alt="Support me on Ko-fi"></a>
</p>

# A Reader's Digest Opstoil Bot

A daily digest of your open tickets, new mail and unread Teams chats and channel mentions,
triaged by a language model of your choice, and read without changing a
thing in your mailbox.

Ticket systems send a mail for every change: created, assigned, commented,
state changed, reminder. `readers-digest` reads those notifications over
IMAP, works out from their subjects which tickets are open and what state
each is in, and writes one short digest: today's meetings, from the
invites in your mail, then what is open by state, what is new or changed
state since the previous working day, what has gone quiet, and what closed. For a shift handover, `readers-digest show --since` the
shift's start lists what happened since then instead.

The rest of your mail and your unread Teams chats go to a model review.
Connect any language model you can run as a command, local or hosted, and
it reads each new mail thread and chat and tags it with who has to act (you, your
team or nobody), what it is (request, question, alert, FYI or noise), a
one-line summary, and for whatever asks you for an answer a reply draft.
The digest then puts the mail that needs you first and FYI and noise
last, and `review.md` lists every entry with its summary and draft. The
review is off until you name the command, so nothing leaves your machine
before you choose where it goes (see
[Review](https://github.com/DavidSiegl/readers-digest-opstoil-bot#review)).

```markdown
# Tickets in focus, 2026-11-27 12:01

## Open (4)

### Open (3)

- [OPS-1301](<https://jira.example.com/browse/OPS-1301>) · Backup job slow on db02 · OPS · open 9d
- [OPS-1290](<https://jira.example.com/browse/OPS-1290>) · Rotate TLS certificates · OPS · open 6d · reopened 1×
- [OPS-1312](<https://jira.example.com/browse/OPS-1312>) · Disk full on db01 · OPS · open 3h

### In Progress (1)

- [48213](<https://helpdesk.example.com/requests/48213>) · Printer jammed · Helpdesk · open 20h · 1 reminder

## New since 2026-11-26 00:00 (2)
...
## Changed since 2026-11-26 00:00 (1)

- [OPS-1290](<https://jira.example.com/browse/OPS-1290>) · Rotate TLS certificates · OPS · Open since 2026-11-26 14:10 · reopened 1×

## Stale: no mail for 5 days or more (2)
...
## Closed since 2026-11-26 00:00 (1)

- [48190](<https://helpdesk.example.com/requests/48190>) · VPN token expired · Helpdesk · Resolved

## New mail in work/INBOX since 2026-11-26 00:00 (2)

- 2026-11-27 08:01 · [me · request] · Sam Example · Can you look at the restore test?
  - Sam asks you to check last night's restore test before the 15:00 change.

FYI / noise (1):

- 2026-11-27 06:30 · [nobody · fyi] · Facilities · Lift maintenance on Friday
  - The lifts are out of service on Friday morning.

---

Last successful sync: 2026-11-27 12:01 · Unparsed subjects: 0
```

And the model review's own page, `review.md`:

```markdown
# Review, 2026-11-27 12:01

2 new entries since 2026-11-26 00:00.

> Written by a language model from text other people wrote. Check it against the source before acting.

## For you (1)

- **mail from Sam Example: Can you look at the restore test?** · request — Sam asks you to check last night's restore test before the 15:00 change.

  Draft:

  > Hi Sam, I'll go through the restore test log this morning and get back to you before 15:00.

## For the team (0)

None.

## Nothing to do (1)

- **mail from Facilities: Lift maintenance on Friday** · fyi — The lifts are out of service on Friday morning.
```

It is a command-line tool with an optional GTK window and tray icon; the
window is called Toil Digest. The core needs nothing but the standard
library of Python 3.12 or later; the tests run on 3.12 alone.

## What it never does

- It never changes your mailbox. It opens folders with IMAP `EXAMINE` (not
  `SELECT`) and fetches with `BODY.PEEK`, so no mail is marked read,
  flagged, moved or deleted, and nothing it does shows in another client.
- It never posts to Teams. Every write to Teams' chat service is blocked
  in the tool's browser profile, so it never sends a message, reacts, or
  marks a chat read. The rest of the Teams web app runs as in a browser
  while a sync reads, so colleagues may see you as online meanwhile.
- It never types a password into a web page. A password the IMAP server
  rejected is not tried again in the same run, but the next sync tries
  it again (TODO.md, Open issues).
- It never runs or sends what a model wrote. A mail's reply draft opens
  in an editor in the window, and "Open in mail client" hands the text
  you edited to your mail client (`xdg-email`, else whatever opens
  `mailto:` links) as a new message with a `Re:` subject to whoever
  wrote the thread's latest mail, you too if that was you; you send it
  from there, or the text goes to the clipboard if no client opened it.
  The message carries no In-Reply-To or References, which `mailto:`
  cannot set, so your client may file it outside the thread. A Teams
  draft, and one for mail whose sender has no address, goes to the
  clipboard.

What it keeps: a SQLite database in `~/.local/state/readers-digest/`
(mode 0600) with the headers of the mail it read, the text of non-ticket
mail and of chat messages for `retention_days` (default 7), the first
2000 characters of each ticket notification's text for as long as it keeps
the notification, and the calendar part of each invite for as long as it
keeps the mail.

## Install

From [PyPI](https://pypi.org/project/readers-digest-opstoil-bot/):

```sh
uv tool install readers-digest-opstoil-bot     # or: pipx install readers-digest-opstoil-bot
```

Or from a checkout:

```sh
git clone https://github.com/DavidSiegl/readers-digest-opstoil-bot.git && cd readers-digest-opstoil-bot
uv tool install .            # or: pipx install .
```

Or download the wheel attached to a
[release](https://github.com/DavidSiegl/readers-digest-opstoil-bot/releases)
and install that, with `<version>` the release's version:

```sh
uv tool install './readers_digest_opstoil_bot-<version>-py3-none-any.whl'          # or, with Teams:
uv tool install './readers_digest_opstoil_bot-<version>-py3-none-any.whl[teams]'   # then playwright, as below
```

Or, with nothing to install, download `readers-digest.pyz` from a release:
one file that any Python 3.12 or later runs (tested on 3.12), the window
included, but not Teams, which needs Playwright and its browser.

```sh
chmod +x readers-digest.pyz && ./readers-digest.pyz --version   # or: python3 readers-digest.pyz --version
```

Neither the wheel nor the .pyz holds the example config: download
[config.example.toml](https://github.com/DavidSiegl/readers-digest-opstoil-bot/blob/main/config.example.toml)
from the repository for
[Configure](https://github.com/DavidSiegl/readers-digest-opstoil-bot#configure).

With Teams (from a checkout, `'.[teams]'`):

```sh
uv tool install 'readers-digest-opstoil-bot[teams]'
~/.local/share/uv/tools/readers-digest-opstoil-bot/bin/playwright install chromium
```

## Configure

```sh
mkdir -p ~/.config/readers-digest
cp config.example.toml ~/.config/readers-digest/config.toml
```

[config.example.toml](https://github.com/DavidSiegl/readers-digest-opstoil-bot/blob/main/config.example.toml)
documents every key. What you have to write yourself:

- **Accounts and folders.** One `[[account]]` per IMAP login, with a
  `password_command` that prints the password (`pass`, `secret-tool`, a
  keyring helper). Each folder has a role: a `tickets` folder holds only
  notifications (a filter in your mail client puts them there), a `mail`
  folder holds anything.
- **Today.** The digest opens with the day's meetings, and the window's
  Mail page with a Today group, read from the calendar invites in `mail`
  folders: start and end in your zone, title, organizer and the link to
  join. A cancellation or a newer version of an invite replaces it; an
  invite you declined is still listed, since the mail does not say how you
  answered. Daily and weekly series are worked out day by day; a series of
  any other rule, a monthly one say, is listed on every day from its first
  to its end as "recurring, check your calendar", since the digest does
  not work out which days it falls on. An invite is read with its mail's
  text, so only from mail younger than `retention_days` when a sync reads
  it, and kept from then on, even after its text expires or your mail
  client deletes it, until `prune` removes the mail: a series whose invite
  came before that is not known. Invites stored before 0.22.0 count once
  `sync --rescan` reads them again. The section is left out when no
  meeting is known for the day.
- **Subject rules.** One `[[rule]]` per kind of notification subject: a
  regular expression with named groups for the ticket's id and, where the
  subject has them, its title, state and category, plus an optional URL
  template for a link that can use any of the groups. A rule's optional
  `body` pattern reads the state, title or category from the start of a
  ticket notification's text, for systems whose subjects do not say it
  (GitHub's "Closed #12 as completed"). The example config's rules read
  Jira Cloud, Jira Data Center, GitHub.com and GitLab (gitlab.com or your
  own) this way, so their tickets close when the tracker closes them; they
  were written against those systems' templates and public mail archives,
  so try them on a mail of yours with `match --body-file`. A `tracker` names the ticket
  system, so request 12 of a helpdesk and issue 12 on GitHub stay two
  tickets; rules that name none share one, as every rule did before 0.4.0.
  A rule's `[rule.actions]` table names links for doing something to a
  ticket in its system, each a label and a URL template as `url` is; the
  digest's lines and the window's rows of open tickets offer them. A
  ticket keeps the actions of its newest mail that has any, so a reminder
  rule of the same system needs none. Request
  Tracker's take, reply and resolve pages and Jira Data Center's assign
  and comment pages can be built from the ticket's number; GitHub's,
  Jira Cloud's, OTRS's and Zammad's cannot, so they have only the ticket's
  page, and GitLab's none, as its subjects name the project but not its
  path. A `section` lists the rule's tickets under a heading
  of their own after Open, instead of in Open, New, Changed, Stale and
  Closed: monitoring alerts, say, with how often each reopened. The
  notifier announces such a ticket each time it opens or reopens, and the
  window gives each section a group. The first rule that matches wins. Try
  one on a real subject before you sync:

  ```sh
  readers-digest match 'Request #48213 (Printer jammed): In progress' --from help@helpdesk.example.com
  ```

  Changing the rules needs no rebuild: the next run reads every stored
  subject and body start again with the new rules. Notifications stored by
  a version before 0.7.0 have no body start until `sync --rescan` reads them
  again, which fills it in for those within `backfill_days`.
- **Focus.** `[digest] focus` is a regular expression on the category, so the
  digest shows only your team's queues; `focus_assignee`, one on the assignee
  a rule reads with an `assignee` group, shows only what is assigned to you.
  With both, a ticket must pass both; one whose category or assignee is not
  known yet passes that filter. A ticket keeps the assignee of its newest
  mail that names one, so a mail with an empty assignee does not unassign
  it; a group that captures the tracker's word for nobody ("Unassigned")
  does. `show --all` shows every ticket.

Then:

```sh
readers-digest sync      # the first run reads the last backfill_days (30)
readers-digest show      # prints the digest and writes digest.md
```

## Commands

| Command | What it does |
|---|---|
| `sync` | Read new mail from every account (and Teams, if enabled) into the state db. An account whose login fails does not stop the others. |
| `show` | Print the digest and write `digest.md` next to the state db. `--notify` sends a desktop notification for what is new; `--all` ignores focus; `--json` prints it as JSON instead (below). |
| `mail MESSAGE-ID` | Print one stored mail whole: its headers, its kept text or why none is kept, and its thread's review tag and draft. `--json` prints it as JSON. Reads the state db, never the mailbox, so it shows a mail as the last sync left it; exit 1 when no such mail is stored. |
| `review` | Send the mail and chats not reviewed yet to `[review] command`, store a tag for each, write `review.md`. |
| `match SUBJECT` | Say which rule reads a subject and what it reads; exit 1 when none does. `--from` gives the sender, `--body TEXT` or `--body-file PATH` the body for `body` patterns. |
| `unparsed` | List the unparsed mail of tickets folders by sender, grouped by the words its subjects start with, largest group first, for writing the rules it lacks. `--days N` looks at the last N days only; `--suggest` adds a `[[rule]]` to start from after each group, with how many of its subjects that rule matches. |
| `snooze TICKET --until DATE` or `--for-good` | Leave an open ticket out of the digest, the window and the notifier until DATE, or for good; a mail that changes its state brings it back sooner. TICKET is its id as the digest shows it, or `TRACKER:ID` when two trackers have that id. The footer counts snoozed tickets. Only the state db changes, never the mailbox. |
| `unsnooze TICKET` | End a ticket's snooze. |
| `prune --days N` | Delete what has been quiet for N days, then shrink the db. `--dry-run` only says what would go. |
| `gui` | Open the window with a tray icon. |
| `check` | Test the setup, one line per check: the config loads; each account's password command, its login and its folders, with the closest names on the server for a folder that is not there; with Teams on, Playwright, Chromium and the last `teams-login`; that `[review] command` is on PATH. Reads no mail; exit 1 if a check fails. |
| `teams-login` | Log in to Teams once, in the tool's own browser profile. Waits for a sync that is running, which uses the profile too. |
| `teams-probe` | Record the shape of Teams' chat calls and the client's HTTP writes, without content, into `teams-probe.json` (see [Teams](https://github.com/DavidSiegl/readers-digest-opstoil-bot#teams)). |

`readers-digest --help` and `readers-digest COMMAND --help` list every option.

### JSON for scripts

`show --json` and `mail --json` print objects with a `version`, which goes up only when a field is renamed, removed or
changes meaning. Times are ISO 8601 in the local zone with its offset; a field that can be absent is `null`, never
missing. Keys are those of the window and the review: `ticket:<tracker>:<id>`, `mail:<account>:<folder>:<thread>`,
`teams:<conversation>:<message>`, `teams-channel:<activity>`. A tag is `{"act", "kind", "summary", "draft"}`, or `null` when the thread is not
reviewed or a mail came since.

`show --json` holds `tickets` (each ticket once, with `new`, `changed`, `stale`, `closed` and `snoozed` as fields),
`mail` (threads with their mails' headers and tag), `teams`, `teams_waiting` and `teams_channels` (`null` with Teams
off), `meetings`,
`sources`, `hidden` and `unparsed`. A waybar module saying "3 for you, 1 stale", counting what the window lists
first (mail flagged, or tagged for you and not answered) and the Teams chats tagged for you:

```sh
readers-digest show --json | jq -r '
  "\([.mail[] | select(.flagged or (.tag.act == "me" and (.answered | not)))] + [(.teams // [])[] | select(.tag.act == "me")] | length) for you, \([.tickets[] | select(.stale)] | length) stale"'
```

`mail --json` holds `mail` (headers, `text`, `text_note` saying why `text` is `null`, and `gone`, true when the
mail has left its folder), `thread_key` and `tag`:

```sh
readers-digest mail '<abc@example.com>' --json | jq -r '.tag.draft // "no draft"'
```

`src/readers_digest/as_json.py` is the full shape.

## Review

`review` is off until you set `[review] command`. The command gets a prompt
on stdin and prints its answer on stdout, so any model will do: a local one
(`ollama run llama3.1`) or a CLI for a hosted one (`llm -m …`).

**Whatever that command talks to sees the text of your mail and chats.**
Pick one you are allowed to send them to.

To keep some of it back, `[review] mask` replaces email addresses and phone
numbers with placeholders such as `⟦email 1⟧` before the command sees the
text, and `mask_patterns` does the same for your own regular expressions
(customer numbers, hostnames). The model writes the placeholders where it
needs the values, and `review.md` and the window show the real ones. When
in doubt the phone finder masks: a date or count right after a number may
be masked with it, and grouped digits that start with 0 (an order number)
may pass for one. It finds numbers that start with `+`, with a trunk 0
and an area code (`030 1234567`), or as North American `555-123-4567`;
others go as they are, as do names and everything else in the text.

The prompt fences the mail as data and asks for JSON in a fixed shape that
tags every entry exactly once; an answer that does not is asked for again
once, then refused. Each entry gets who has to act (`me`, `team`,
`nobody`), what it is (`request`, `question`, `alert`, `fyi`, `noise`), a
summary, and, for mail to you, a reply draft. The digest and the window
group mail by these tags, and by the flags your mail client sets: a thread
whose latest mail you have answered there is no longer listed as for you,
and one with a mail you flagged is, whatever its tag; the window marks
both. A folder's mail of one thread is one entry everywhere: its latest
mail, its subject and how many mails it holds; the model reads them all,
and reads the thread again once a mail arrives in it or is moved into its
folder, which shows it as not reviewed until then. Each sync
reads the flags of the mail since the previous working day again, without its text, and mail
you have deleted in another client since then, or moved to a folder that
is not a `mail` folder, is no longer listed; moved back, it is again. Entries
go to the command in batches; when it fails part way, `review.md` holds
the batches it answered, `review` exits 1, and the rest wait for the next
run.

## Teams

Install with the `teams` extra (above), set `[teams] enabled = true` and
`account`, and run `readers-digest teams-login` once: a browser window
opens, and you log in the way Microsoft asks. The session stays in a
Chromium profile next to the state db, used for nothing else. Later syncs
reuse it headless and read your unread chats, and, from Teams' activity
feed, the unread channel posts that mention you or reply in a thread of
yours, listed under In Teams channels (channels are not read otherwise). A 1:1 chat
whose last text message is from the other person and still unanswered after
`[teams] reply_after_hours` (4 by default) is listed under Waiting for your
reply in Teams, whether you read it elsewhere or not. When
Microsoft wants the password again, sync says so, and you run
`teams-login` again, or press Log in to Teams on the window's banner or in
the tray icon's menu, which runs it and then a sync.

This reads the Teams web app's own calls, which Microsoft does not document
and may change. `readers-digest teams-probe` records their shape, without
content, into `teams-probe.json` for when they do, and lists every HTTP write
the client makes, on any host, by method and URL with its ids and values left
out (what it sends over its WebSocket is not seen).

## Running it on a timer

[contrib/systemd](https://github.com/DavidSiegl/readers-digest-opstoil-bot/tree/main/contrib/systemd)
has a user service that runs `sync` and then `show --notify --quiet`, and a
timer that starts it every 30 minutes on weekdays:

```sh
cp contrib/systemd/readers-digest.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now readers-digest.timer
```

A failed sync still runs `show`, which puts a banner in the digest and
notifies once per outage.

Without lingering, systemd stops your user services when your last session ends,
so a logout or a crashed desktop kills a run half-way. Lingering keeps them
running:

```sh
loginctl enable-linger "$USER"
```

The timer then also fires while nobody is logged in. Lingering keeps
socket-activated agents (gpg-agent, a user-unit keyring) running, with what
they cached before you logged out, so `password_command` may still work, or
may fail if the secret needs unlocking. A notification needs a desktop:
with none, `show --notify` fails, so the service is marked failed and the
next run tries the popup again; it arrives after you log in. The digest and
the journal say what happened either way.

## The window

`readers-digest gui` shows the digest in a GTK 4 window, with Sync and
Review buttons, links to the tickets, a reply button that opens a mail's
reply draft for editing and then in your mail client, and a copy button
for other drafts.
Each open ticket has a snooze button (until tomorrow, next Monday, a day
picked on a calendar, or for good), which runs `readers-digest snooze`;
snoozed tickets are listed in a folded "Snoozed" group, each with a
button to unsnooze it.
Closing it leaves an icon in the tray (a StatusNotifierItem: Waybar, KDE,
and GNOME with the AppIndicator extension show it), with a dot when
something new needs you. After an upgrade, the window restarts itself on
the new code once no sync or review is running.

The window needs PyGObject, GTK 4 and libadwaita from your distribution:

```sh
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1    # Debian, Ubuntu
sudo dnf install python3-gobject gtk4 libadwaita           # Fedora
```

When the tool's own Python cannot import them, `gui` runs the window on
`/usr/bin/python3`. For a launcher entry and its icon:

```sh
cp contrib/desktop/io.github.DavidSiegl.ToilDigest.desktop ~/.local/share/applications/
mkdir -p ~/.local/share/icons/hicolor/scalable/apps
cp src/readers_digest/gui/icons/readers-digest.svg ~/.local/share/icons/hicolor/scalable/apps/
# To start hidden in the tray at login:
cp contrib/desktop/readers-digest-autostart.desktop ~/.config/autostart/
```

If the launcher does nothing, its PATH lacks `~/.local/bin`: put the full
path to `readers-digest` in the entry's `Exec=`.

## Releasing

Each merge into `main` that raises the version in `pyproject.toml` is released by CI
(the Jenkinsfile's Release stage), with the sdist, the wheel and `readers-digest.pyz`
that `scripts/package` builds.
[docs/agents/README.md](https://github.com/DavidSiegl/readers-digest-opstoil-bot/blob/main/docs/agents/README.md)
says when and how to raise it.
One job builds the packages and then publishes them with a token that may write to the
repo, so a build dependency could reach that token; agent-estate's
[ADR 0002](https://github.com/DavidSiegl/agent-estate/blob/main/docs/adr/0002-release-token-on-the-untrusted-agent.md)
says why that is accepted.
A job of its own, `packaging/pypi/Jenkinsfile`, then builds the release's tag from source in
a container without network on a node without credentials, its build backend pinned by hash,
and uploads its sdist and wheel to PyPI from a trusted node (`packaging/pypi/publish.sh`).

## License

MIT, see [LICENSE](https://github.com/DavidSiegl/readers-digest-opstoil-bot/blob/main/LICENSE).
