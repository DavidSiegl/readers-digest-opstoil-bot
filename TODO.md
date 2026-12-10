# TODO

## Planned

Features a fuller version could have; none is started.

- **Ticket-system actions through an API.** Change a ticket in its system
  (take it over, close it) without opening its page, or look up what mail
  does not carry, with credentials per system. A rule's `actions` link to
  the system's pages instead; GitHub, GitLab, Jira Cloud, OTRS/Znuny and
  Zammad have no such page buildable from the ticket's number in the mail.
- **Teams notification mail.** Parse Teams' "you have unread messages" mail
  as a fallback when the web session is logged out.

## Open issues

- **An unquoted "Last, First `<addr>`" is read by the rules only.**
  `digest.sender_name` and the window's reply (`gui/model.py`, `_reply`)
  take the name and the address from `parseaddr`, which finds nothing in
  such a From: the digest and the window label it with the raw header,
  and the window offers no reply to a mail the rules match by its
  address. Closed by one From reader that `rules.address` and both of
  them share.
- **An agent's pull request can reach the trusted node.** Auto-merge
  merges a pull request whatever files it changes, and the
  readers-digest-opstoil-bot-pypi job runs its Jenkinsfile's steps and
  `packaging/pypi/publish.sh` from main on the trusted node, the Homelab
  deploy agents, with the token, so a pull request that edits either runs
  there once it merges: with this job's token, and with whatever the
  node's other jobs hold or will run, hyprmuse's PyPI token and AUR key
  and the deploy's included (review 28 F4, S1; hyprmuse records the same;
  Homelab's README "Untrusted builds" names this job's exception). Closed
  by auto-merge holding pull requests that change `packaging/pypi/`, or by
  the job reading its scripts from a ref only a human can move.
- **Every build of the multibranch job can read the PyPI token.** The
  credential `pypi-readers-digest-opstoil-bot` sits in the
  Readers-Digest-Opstoil-Bot folder's store, beside the multibranch job, and
  Jenkins lets every job below a folder bind its credentials. So a branch an
  agent pushes, before any review, can bind it with `withCredentials` and
  upload any code it likes as readers-digest-opstoil-bot, under a version no
  release or main commit carries, or send the token out from agentbox0,
  whose firewall shuts out the LAN, not the internet. That bypasses the rest
  of the PyPI job: the offline build, the tag checked on main, only
  publish.sh holding the token. The user replaced the account-wide token
  with one scoped to this project after v0.25.0's upload (not checked from
  agentbox), so it no longer reaches the account's other projects; that
  narrows the entry but does not close it. Accepted by the user on
  2026-12-04 to keep the folder layout (review 28 S4). Closed by moving the
  PyPI job and its token into a folder the multibranch job is not under.
- **The agents' GitHub token can create releases.** The PyPI job uploads
  the release `releases/latest` names, built from its tag after checking
  the tag is on main, so through that job an agent can choose which commit
  of main is uploaded but not put other code on the index (it can through
  the entry above). The wheel and
  `readers-digest.pyz` that README's Install downloads from a release are
  not checked at all: an agent could replace them (review 28 F4). Closed
  by giving the Release stage a token agents never hold.
- **`packaging/pypi/publish.sh` has no committed test.** It was run by
  hand on 2026-12-04: `prepare` against GitHub's v0.24.0 with
  test.pypi.org (nothing listed) and a local index listing both files, the
  Jenkinsfile's container build of its output, and `upload` against a
  local index listing both files or the wheel alone or a symlink in place
  of a file, with an upload URL that refuses connections. Jenkins has run
  one path for real: v0.25.0, with neither file on pypi.org, uploaded both.
  Nothing in `scripts/gate` runs it (review 28 F4). Closed by a test that
  drives it against stand-ins for GitHub's `releases/latest` redirect, the
  origin remote and a local index.
- **A reply goes to whoever wrote last, not to Reply-To.** The window's
  reply button addresses the From of the thread's latest mail, since
  sync keeps no Reply-To header and does not know the reader's own
  address (`Account.user` is the IMAP login): a reply to a mailing list's
  or a no-reply sender's mail, or to a thread whose latest mail is the
  reader's own (a cc to self), needs its address changed in the mail
  client. Closed by keeping Reply-To with the mail and preferring it,
  and by skipping mail from addresses the config names as the reader's.
- **The reopen count reads every state mail on each refresh.**
  `Store.state_history` reads and converts every state-naming mail in the
  store, for all tickets and all time, on each `collect` (each digest and
  window refresh), though the count uses only listed tickets' mail within
  window_days plus the state before it; the cost grows with retention
  (review 18). Closed by narrowing the query to mail since the earliest
  window's start plus each ticket's last state before it.
- **The window's snooze, actions and reply buttons have not run anywhere.**
  digest/04, outbound/02 and outbound/01 ask for a manual run of `readers-digest gui`,
  but GTK 4 and libadwaita are missing where they were written, and
  gui/window.py is omitted from coverage: the snooze MenuButton popover,
  set_create_popup_func, the Calendar date read, the snooze and unsnooze
  button wiring, the ticket rows' actions menu (`_actions_button`), and
  the reply dialog with `Window.write_reply`'s xdg-email run and its
  fallback are unexercised (review 17, finding 2; review 24, R1-F2).
  Closed by that manual run.
- **The window can still wait on a large sync.** Opening the state db
  takes no write lock when it is current, but SQLite's rollback journal
  makes readers wait while a writer whose changes outgrew its page cache
  holds the exclusive lock: a backfill or `sync --rescan` of a big
  folder can freeze the window for up to the 30 s busy timeout. Closed by
  reading in the window off the GTK main loop, or by WAL with its `-wal`
  and `-shm` files made owner-only like the db.
- **A rejected IMAP login is tried again next run.** `SourceError`
  carries `login_rejected`, but nothing reads it: the timer and the
  window's Sync button run the password command and LOGIN on every sync,
  so after a password change each run sends the stale one again, which
  counts towards a lockout. Within a run it is not retried. Closed by
  recording a rejection per account and refusing to log in while the
  password command still prints the password that was rejected (kept as
  a keyed hash, never as the password), or until the user clears it.
- **Teams writes outside the chat service go through.** The route
  matches only `/api/chatsvc/`. Every other write the full Teams client
  makes goes out unblocked during a headless run: presence and endpoint
  registration, csa, activity-feed and read-state calls on other hosts or
  paths. The README says only what is enforced.
  Closed by blocking every non-GET to Teams hosts except what sign-in and
  token refresh need, found with `teams-probe` against a real tenant.
- **Two Teams shapes are read unchecked against a real tenant.**
  `teams/chat.last_message` takes a chat's newest text message from the
  chat list's `lastMessage` (`messageType`, `from`, `imDisplayName`,
  `composeTime`, `properties.deletetime`) (teams/01), and `chat._quoted`
  finds a reply quoting the reader by a
  `<blockquote itemtype="http://schema.skype.com/Reply">` holding
  `itemprop="mri"` (teams/02), both as the Teams web client is known to
  send them; no `teams-probe` or stored message of a real tenant has
  confirmed either. When the list's newest message is not a text, or names
  no sender, `web._with_last` asks the chat service for the chat's newest
  `LAST_PAGE_SIZE` (20) messages, for a 1:1 chat active in the last
  `LAST_SENDER_DAYS` (30) days that has had a message since the last sync
  or has no text stored.
  Closed by checking both with teams/04's probe and a stored quoted reply,
  and dropping the fallback if the list carries the sender.
- **A chat waiting longer than 30 days can go unlisted.** Review 01 F7:
  "With LAST_SENDER_DAYS = 30, a `window_days` above 30 lists no chat past
  30 days on the fallback path." A chat whose newest text was stored
  before keeps it, so only a chat first seen, or last asked about, more
  than 30 days ago is missed, and one first seen with its text followed by
  20 messages of other types. Closed by the list naming the newest text (above), or by
  bounding the lookup by `[digest] window_days` instead of a constant.
- **A ticket's state cannot come from a header.** Rules read Subject,
  From and the start of the body, but no other header, so Bugzilla's and
  Redmine's tickets, whose state is in `X-Bugzilla-Status` and
  `X-Redmine-Issue-Status`, stay open until `window_days` hides them.
  Closed by rules that can also match named headers, kept for re-matching
  as the body's start is.
- **Ticket mail in the overlap is downloaded again.** Every sync fetches
  the whole message (`BODY.PEEK[]`, up to `max_body_bytes`) of each
  `tickets` folder mail in the last `overlap_days`, even when the store
  already keeps its head, and `record` then discards it (review 08). A cost,
  not a wrong result, and the same one `mail` folders pay within
  `retention_days`. Closed by skipping the body fetch of a mail whose
  stored row has a head.
- **One rule cannot cover several GitHub repositories or GitLab projects.**
  Issue numbers start again in each repository, but a rule's `tracker` is
  fixed, so issue 12 of two repositories read by one rule fold into one
  ticket (GitLab's rule folds projects of the same name). The remedy today
  is a hand-written rule and tracker per repository (config.example.toml).
  Closed by letting a subject group, such as the repository, be part of the
  tracker.
- **A channel reply without its thread's id stands alone.** A feed item
  with no `sourceReplyChainId` is taken as a root post
  (`teams/channel.py`, `_activity`), so its link opens the reply as a
  thread and two such replies of one thread are listed, announced and
  reviewed apart. The fetched post's `conversationLink`
  (`;messageid=<root id>`, docs/research/teams-activity-feed.md) names the
  root; closed by taking `root_id` from it in `teams/web.py`'s `_with_text`.
- **An edited channel post keeps its first text.** `_with_text`
  (`teams/web.py`) fetches a post once and reuses that text while the
  activity stays unread, so an edit made after that is not shown in the
  digest or the review prompt. Closed by storing the version the text was
  fetched at and fetching again when the feed item's is newer.
- **Unread channel activities past the feed's third page are dropped.**
  `FEED_PAGES` (`teams/web.py`) bounds the read, and `record_activities`
  replaces what is stored, so an unread mention that 600 newer feed items
  push back leaves the digest while still unread. Closed by stopping only
  at Mark all as read, with a larger bound kept as a guard.
- **GitLab tickets have no link.** A rule's `url` takes only subject
  groups (`rules._check_url`), and GitLab's subjects name the project by
  its display name; the path is only in the text
  (`https://…/acme/web/-/issues/12`). Closed by letting a url field be a
  body group too, or by a rule per project with its path written in.
- **Jira Cloud's status changes are read only into listed states.** Its
  text/plain part writes "Status: In Progress Done", old and new with one
  space between, so the example rule lists the states a change can end in
  (config.example.toml, `jira-cloud`); a change into another one leaves the
  ticket in its old state. The HTML part has an arrow between the two
  (docs/research/tracker-notification-mails.md, Jira Cloud). Closed by
  reading the HTML part for such rules, a change to how a mail's text is
  chosen, or by a real Cloud mail showing the text has changed since 2024.
- **Release notes can outgrow what a release accepts.** `scripts/release`
  (rendered from agent-estate v0.3.1) caps the notes at 150 subjects, not
  bytes, and passes them as one `--notes` argument: long or non-ASCII
  subjects can pass Linux's 128 KiB argument limit or GitHub's 125,000
  characters, and `publish` then fails on every push to main with no
  fallback. Its escape also leaves `$` out, which GitHub renders as math,
  and four nits (review 04 F3-F6: the header's fallbacks and lost compare
  link, two unchecked writes). Template code: closed by agent-estate's
  `.scratch/template-ci/issues/03` and a `copier update`.
- **Lifting a hold does not merge a pull request.** `automerge.yml`
  (rendered from agent-estate v0.3.1) runs only on a `status`, and Jenkins
  posts one only when it builds a head; a draft marked ready, or one whose
  `no-automerge` label is removed, waits for its next push (review 27 F4).
  Also from the template: a branch pushed without a pull request is judged
  since the last release, main's merged commits with it (F6), and
  `scripts/gate`'s header overruns its wrap (F7). Closed in agent-estate's
  Jenkins template and a `copier update`.
- **A chain of replies without References splits.** `Mail.thread_id` is
  the first of References, else In-Reply-To: a reply that sets
  In-Reply-To alone takes its parent's id, not its thread's root, so
  `<3>` answering `<2>`, which answered `<1>`, makes a thread of its own
  (review 09), and the digest, window and review list it apart (mail/04).
  RFC 5322 asks for References, so few mailers omit it, and mail/04 left
  it open: Mail.thread_id comes from a mail's own headers each time it is
  read, so closing it means storing a thread id that can differ from
  them. Closed by taking the stored parent's thread id when References is
  empty, and giving it to a reply stored before its parent once the
  parent arrives.
- **Unusual Message-IDs split a thread or store a mail twice.** A
  Message-ID without angle brackets (`abc@x`) is kept as it is, while its
  replies' References and In-Reply-To are read only as `<…>`, so it stays
  apart from its replies. And since 0.8.0 a Message-ID with text around
  its brackets is stored as the bare `<id>`: such a mail stored earlier is
  stored again if a sync reads it again, and a ticket mail then enters
  its ticket's history twice (review 09). Both forms break RFC 5322 and
  are rare. Closed by comparing thread ids without brackets, and by
  rewriting the stored ids of such mail in a schema upgrade.
- **`check` does not look for Chromium's headless shell.** Playwright
  starts `chromium-headless-shell` for sync's headless runs and the full
  Chromium for `teams-login`; `web.chromium_installed` finds only the
  latter, since Playwright names no path for the shell. `playwright install
  chromium` installs both, so only an install with `--only-shell` or
  `--no-shell` is misjudged (review 11). Closed by asking the driver for the
  shell's path once Playwright exposes it.
- **An unreadable Teams profile stops sync with a traceback.**
  `teams/commands.sync` calls `web.last_login` outside its `try`, and
  `last_login` handles only a missing login mark, so a profile it may not
  `stat` raises PermissionError past the Teams failure banner. `check`
  reports it (review 11). Closed by moving that call into the `try`.
- **A snooze ended by a state change stays stored.** `prune` drops a
  snooze when its ticket goes, has gone, or its date is older than the
  cut, but a for-good snooze whose ticket entered another state
  (`Snooze.holds` is then False for good) stays until the ticket itself is
  pruned. It changes no list or count; the table only keeps dead rows
  (review 16). Closed by having `prune` also drop a snooze whose ticket's
  `state_at` is later than the snooze's, compared as datetimes, since rows
  stored before microseconds spell times differently.
- **A ticket id holding `:` can clash with `TRACKER:ID`.** `snooze` and
  `unsnooze` match TICKET against each ticket's id and `tracker:id`, so
  the empty tracker's ticket `ABC:1` and tracker `ABC`'s ticket `1` both
  match `ABC:1`; `:ABC:1` names the first, and a bare `1` names the
  second only while no other ticket has id `1` (review 16). Rules' ticket
  patterns are the reader's, so nothing stops such an id. Closed by a
  separate `--tracker` option, or by preferring an exact `tracker:id`
  match over a bare id.
- **A meeting series whose invite is older than `retention_days` is not
  known.** The invite is the text/calendar part of a mail's body
  (`imap._body`), and a `mail` folder's body is fetched only within
  `retention_days` (`imap._fetch_folder`), so a first sync, or a
  weekly series set up weeks ago, misses it; `prune` drops it with its
  mail too. Closed by fetching BODYSTRUCTURE for older mail and then only
  the calendar part of an invite, and by keeping invite mail from `prune`
  while its series runs.
