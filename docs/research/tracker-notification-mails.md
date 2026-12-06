# Notification mails of Jira Cloud, Jira Data Center, GitHub and GitLab

Research for `.scratch/ticket-parsing/issues/03-example-rules-jira-github-gitlab.md`: what these trackers' notification
mails look like, so that `[[rule]]` patterns in `config.example.toml` can be written against them. A rule sees the
Subject, the sender address, and the first 2000 characters of the plain text (for an HTML-only mail, the text the HTML
renders to). Gathered 2026-12-06.

Evidence comes in three grades, and each claim says which it rests on:

- **source**: the tracker's own templates or code (GitLab's mailer, Jira's Velocity templates as shipped with Jira
  9.12.2).
- **real mail**: an actual notification in a public mail archive or a committed `.eml` file.
- **doc**: the vendor's documentation or a vendor-staff answer.

Every sample mail below is **reconstructed** from those sources, with placeholder names (alice, bob, ACME, acme/web,
OPS-1234). None is a real mail.

A note on whitespace for every tracker: long Subject headers are folded, and some archives show the fold as two
spaces (`(Issue  #1050)`). A subject pattern should use `\s+` wherever a space could be a fold point.

---

## 1. GitHub.com (issues and pull requests)

### Sender (GitHub)

`From: <display name> <notifications@github.com>`. The display name is the actor's profile name, or their login when
they have none (`From: maxi952 <notifications@github.com>`).

- doc: "This address will always be `notifications@github.com`."
  <https://docs.github.com/en/subscriptions-and-notifications/reference/email-notification-headers>
- real mail: every message in <https://lists.w3.org/Archives/Public/public-webapps-github/>, which subscribes to
  GitHub notifications of the W3C/WHATWG repositories and archives the text/plain part verbatim.

### MIME (GitHub)

multipart/alternative, text/plain and text/html. doc: "GitHub will send notifications to you as multipart emails that
contain both HTML and plain text copies of the content."
<https://docs.github.com/en/account-and-profile/managing-subscriptions-and-notifications-on-github/setting-up-notifications/configuring-notifications>
So a rule's `body` sees the text/plain part quoted below.

### Subject (GitHub)

| Event | Subject | Evidence |
|---|---|---|
| Issue opened | `[acme/web] Login broken (Issue #12)` | real mail: [2025Jul/0301](https://lists.w3.org/Archives/Public/public-webapps-github/2025Jul/0301.html) `[w3c/IndexedDB] Maxi (Issue #464)` |
| PR opened | `[acme/web] Fix login (PR #34)` | real mail: [2025Jul/0312](https://lists.w3.org/Archives/Public/public-webapps-github/2025Jul/0312.html) `[whatwg/webidl] Meta: update repository files (PR #1505)` |
| Everything after: comment, review, close, reopen, merge | `Re:` and a space, then the opening subject | real mail: [2025Jul/0318](https://lists.w3.org/Archives/Public/public-webapps-github/2025Jul/0318.html) `Re: [w3ctag/design-reviews] Permissions Policy reports for iframes (Issue #1050)` (a close) |
| Threads opened before GitHub added "Issue"/"PR" to subjects | `Re: [w3c/gamepad] Should spec a … gamepad data? (#22)` | real mail: 2026Oct archive of the same list, e.g. `Re: [whatwg/webidl] Is \`long?\` an integer type? (#670)` |

The subject never carries the state. It keeps the title the thread started with (mail clients thread by it), so after a
rename the subject's title can be stale. The repository is `owner/repo` in the brackets.

Pattern (subject): `^(?:Re: )?\[(?P<owner>[^/\]]+)/(?P<repo>[^\]]+)\] (?P<title>.+) \((?:Issue\s+|PR\s+)?#(?P<ticket>\d+)\)$`
— note the optional `Issue`/`PR` word for old threads.

### Body: what states a state, title, repo, assignee (GitHub)

The text/plain part starts with one line naming the event, then a blank line, then content, then the signature line, `--` and a space.
Verbatim first lines (real mail, public-webapps-github, 2024–2026):

```text
Closed #1050 as completed.
Closed #1028 as not planned.
Closed #1644 as duplicate.
Closed #670 as completed via #1624.
Closed #419 as completed via 9adf83e7de3225fb72884c54bc8c9e433819e595.
Reopened #1013.
Merged #1842 into main.
Merged #353 into gh-pages.
```

Sources: [2025Jul/0318](https://lists.w3.org/Archives/Public/public-webapps-github/2025Jul/0318.html) (as completed),
[2024Dec/0386](https://lists.w3.org/Archives/Public/public-webapps-github/2024Dec/0386.html) (as not planned),
[2025Nov/0387](https://lists.w3.org/Archives/Public/public-webapps-github/2025Nov/0387.html) (Reopened),
[2025Jul/0304](https://lists.w3.org/Archives/Public/public-webapps-github/2025Jul/0304.html) (Merged); the "via" and
"duplicate" lines from the 2026Oct archive (messages 0048, 0094, 0109 of
<https://lists.w3.org/Archives/Public/public-webapps-github/2026Oct/>).

A pull request closed without merging: `Closed #130.` — real mail, but from 2021
([2021Nov/0547](https://lists.w3.org/Archives/Public/public-webapps-github/2021Nov/0547.html)); no newer example found.

Other first lines (real mail, 2025Jul and 2026Oct archives):

```text
maxi952 created an issue (w3c/IndexedDB#464)
annevk left a comment (whatwg/webidl#1482)
@annevk approved this pull request.
@annevk commented on this pull request.
@user pushed 1 commit.
```

`created an issue` and `left a comment` carry `owner/repo#N`, so the body names the repository. A new **pull request**
mail has no such first line: it starts straight with the PR description, followed by
`You can view, comment on, or merge this pull request online at:` (2025Jul/0312).

GitHub mails carry **no assignee and no labels** in the body. The title is only in the subject.

Assignment (`Assigned #12 to @bob.` or similar): **not found** in any archive. Unconfirmed.

Signature, always present (2025 form):

```text
-- 
Reply to this email directly or view it on GitHub:
https://github.com/acme/web/issues/12#event-18664260196
You are receiving this because you are subscribed to this thread.

Message ID: <acme/web/issue/12/issue_event/18664260196@github.com>
```

(Before ~2022 the "You are receiving…" line came before "Reply to…", see 2021Nov/0547.)

Pattern (body, state): `(?m)^(?P<state>Closed|Reopened|Merged) #\d+` — the first word is the new state; "as not
planned" / "as duplicate" follow on the same line if a rule wants them.

### Headers, not visible to rules (GitHub)

`List-Id: OWNER/REPO <REPO.OWNER.github.com>`, reason in the second Cc (`Cc: Subscribed <subscribed@noreply.github.com>`,
`state_change@…`, `assign@…`), `X-GitHub-Reason`, `X-GitHub-Recipient`. doc:
<https://docs.github.com/en/subscriptions-and-notifications/reference/email-notification-headers>. Message-ID encodes
the kind: `<acme/web/issues/12@github.com>` for the opening mail,
`<acme/web/issue/12/issue_event/N@github.com>` for state events, `<acme/web/pull/34/review/N@github.com>`.

### Reconstructed samples (GitHub)

Built from the real mails cited above; names and numbers replaced.

#### G1 issue opened

```text
From: alice <notifications@github.com>
Subject: [acme/web] Login broken on Safari (Issue #12)

alice created an issue (acme/web#12)

The login button does nothing on Safari 18.

-- 
Reply to this email directly or view it on GitHub:
https://github.com/acme/web/issues/12
You are receiving this because you are subscribed to this thread.

Message ID: <acme/web/issues/12@github.com>
```

#### G2 comment

```text
From: Bob Builder <notifications@github.com>
Subject: Re: [acme/web] Login broken on Safari (Issue #12)

bob left a comment (acme/web#12)

Reproduced on 18.1 as well.

-- 
Reply to this email directly or view it on GitHub:
https://github.com/acme/web/issues/12#issuecomment-3077579107
You are receiving this because you are subscribed to this thread.

Message ID: <acme/web/issues/12/3077579107@github.com>
```

#### G3 closed

```text
From: alice <notifications@github.com>
Subject: Re: [acme/web] Login broken on Safari (Issue #12)

Closed #12 as completed.

-- 
Reply to this email directly or view it on GitHub:
https://github.com/acme/web/issues/12#event-18664260196
You are receiving this because you are subscribed to this thread.

Message ID: <acme/web/issue/12/issue_event/18664260196@github.com>
```

#### G4 reopened

```text
From: Bob Builder <notifications@github.com>
Subject: Re: [acme/web] Login broken on Safari (Issue #12)

Reopened #12.

-- 
Reply to this email directly or view it on GitHub:
https://github.com/acme/web/issues/12#event-21045367985
You are receiving this because you are subscribed to this thread.

Message ID: <acme/web/issue/12/issue_event/21045367985@github.com>
```

#### G5 PR merged

```text
From: alice <notifications@github.com>
Subject: Re: [acme/web] Fix Safari login (PR #34)

Merged #34 into main.

-- 
Reply to this email directly or view it on GitHub:
https://github.com/acme/web/pull/34#event-18654659448
You are receiving this because you are subscribed to this thread.

Message ID: <acme/web/pull/34/issue_event/18654659448@github.com>
```

---

## 2. GitLab (gitlab.com and self-managed)

All from source, `gitlab-org/gitlab` master as of 2026-12-06 (mirrored at `gitlabhq/gitlabhq`). gitlab.com and
self-managed run the same mailer; they differ only in configuration (sender address, subject prefix/suffix, header
message).

### Sender (GitLab)

`From: <actor's name> (@<username>) <email_from>`.

- source: `Notify#sender` sets `display_name = "#{sender.name} (#{sender.to_reference})"` on the default sender
  address ([app/mailers/notify.rb](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/mailers/notify.rb)); a
  user's reference is `@username`.
- self-managed: `email_from` defaults to `gitlab@<host>`, display name `GitLab` (replaced by the actor's name on
  issue/MR mail) ([config/initializers/1_settings.rb](https://gitlab.com/gitlab-org/gitlab/-/blob/master/config/initializers/1_settings.rb),
  `Settings.gitlab['email_from'] ||= ENV['GITLAB_EMAIL_FROM'] || "gitlab@#{Settings.gitlab.host}"`). Configurable
  (`gitlab_rails['gitlab_email_from']`).
- gitlab.com: `gitlab@mg.gitlab.com`. Evidence: GitLab's own incident report, which calls it the normal From
  address, <https://gitlab.com/gitlab-com/gl-infra/production/-/issues/16223>. Medium confidence (no doc states it).

### MIME (GitLab)

multipart/alternative: every mail below has both a `*.text.erb`/`*.text.haml` and a `*.html.haml` template in
`app/views/notify/`, and ActionMailer sends both. A rule's `body` sees the text part quoted below.

### Subject (GitLab)

source: `Notify#subject` joins `@project.name` and the given text with ` | ` and adds the configured
`email_subject_prefix`/`email_subject_suffix` (both empty by default); `mail_answer_thread` and
`mail_answer_note_thread` prepend `Re:` and a space. Issue subject text is `"#{@issue.title} (##{@issue.iid})"`
([emails/issues.rb](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/mailers/emails/issues.rb)), MR
`"#{@merge_request.title} (#{@merge_request.to_reference})"` = `(!34)`
([emails/merge_requests.rb](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/mailers/emails/merge_requests.rb)),
comments `"#{noteable.title} (#{noteable.reference_link_text})"` = `(#12)` / `(!34)`
([emails/notes.rb](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/mailers/emails/notes.rb)).

| Event | Subject |
|---|---|
| Issue created (`new_issue_email`, `mail_new_thread`) | `Web | Login broken on Safari (#12)` |
| Issue comment, closed, reopened, reassigned, relabeled, … | `Re: Web | Login broken on Safari (#12)` |
| MR created | `Web | Fix Safari login (!34)` |
| MR comment, merged, closed, reopened, approved, … | `Re: Web | Fix Safari login (!34)` |
| with an admin-set prefix `[GitLab]` | `[GitLab] | Web | …` (prefix joined with ` | ` too) |

`Web` is the project's **display name** (`@project.name`), not its path: neither `acme/web` nor the group appears in
the subject. The full path is in the body URL (`https://gitlab.example.com/acme/web/-/issues/12`), so a body pattern
can read the category from there. The subject never carries the state.

Pattern (subject): `^(?:Re: )?(?P<project>.+?) \| (?P<title>.+) \((?P<ticket>[#!]\d+)\)$` — the `#`/`!` keeps issue
12 and MR 12 apart. Note the project name can itself contain ` | ` only if someone names it so.

### Body: verbatim text templates (GitLab)

Layout ([app/views/layouts/notify.text.erb](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/views/layouts/notify.text.erb)):
the admin's header message (empty by default, so the text starts with a blank line), a blank line, the template, then
the signature line (`--` and a space), `Reply to this email directly or view it on GitLab: <url>` (or `View it on GitLab: <url>` when reply by email
is off), and the "You're receiving this email because…" reason.

`work_item_type_for(@issue)` is the work item type's name, `Issue` for an ordinary issue (`Incident`, `Task`, … for
others) ([app/helpers/notify_helper.rb](https://github.com/gitlabhq/gitlabhq/blob/master/app/helpers/notify_helper.rb)).
Issue URLs are `…/-/issues/12` or, for projects on the work-items view, `…/-/work_items/12`
(`Routing::ProjectsHelper#work_item_url`); a pattern should accept both.

**Issue created** — [new_issue_email.text.erb](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/views/notify/new_issue_email.text.erb):

```text
Issue created by Alice Smith: https://gitlab.example.com/acme/web/-/issues/12

Assignee: Bob Builder

<description>
```

`Assignee:` becomes `Assignees: Bob Builder and Carol Chen` for several (`assignees_label`, `to_sentence`,
[issuables_helper.rb](https://github.com/gitlabhq/gitlabhq/blob/master/app/helpers/issuables_helper.rb)); with none
the line is empty.

**Issue closed** — [closed_issue_email.text.haml](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/views/notify/closed_issue_email.text.haml)
with `closure_reason_text` ([emails_helper.rb](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/helpers/emails_helper.rb)):

```text
Issue was closed by Alice Smith

Issue #12: https://gitlab.example.com/acme/web/-/issues/12
```

Closed by a merge request: `Issue was closed by Alice Smith with merge request !34 (https://gitlab.example.com/acme/web/-/merge_requests/34)`.
Closed by a commit: `Issue was closed by Alice Smith with <commit reference>`.

**Issue reopened** — `reopen_issue` sends `issue_status_changed_email` with status `'reopened'`
([notification_service.rb](https://github.com/gitlabhq/gitlabhq/blob/master/app/services/notification_service.rb)),
template [issue_status_changed_email.text.erb](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/views/notify/issue_status_changed_email.text.erb):

```text
Issue was reopened by Alice Smith

Issue 12: https://gitlab.example.com/acme/web/-/issues/12
```

(No `#` before 12 here, unlike the closed mail.)

**Comment** (issue or MR) — [_note_email.text.erb](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/views/notify/_note_email.text.erb):

```text
Alice Smith commented: https://gitlab.example.com/acme/web/-/issues/12#note_123456

[Private project]

<comment text>
```

`commented` becomes `started a new discussion` or `commented on a discussion` (plus `on <file path>` for a diff
comment). `[Private project]` / `[Internal project]` appears only for non-public projects; `[Confidential work item]`
and `[Internal note]` lines can precede the author line.

**Reassigned** — [reassigned_issue_email.text.erb](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/views/notify/reassigned_issue_email.text.erb):

```text
Reassigned Issue 12

https://gitlab.example.com/acme/web/-/issues/12

Bob Builder was added as an assignee.
Carol Chen was removed as an assignee.
```

(or `All assignees were removed.`; MR: `Reassigned merge request 34`.)

**MR created** — [new_merge_request_email.text.erb](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/views/notify/new_merge_request_email.text.erb),
`merge_path_description` ([merge_requests_helper.rb](https://github.com/gitlabhq/gitlabhq/blob/master/app/helpers/merge_requests_helper.rb)),
[_merge_request_participants.text.haml](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/views/notify/_merge_request_participants.text.haml):

```text
Alice Smith created a merge request: https://gitlab.example.com/acme/web/-/merge_requests/34

Branches: fix-safari-login to main
Author: Alice Smith
Assignee: Bob Builder
Reviewer: Carol Chen

<description>
```

From a fork: `Project:Branches: alice/web:fix-safari-login to acme/web:main`.

**MR merged / closed / reopened** — [merged_merge_request_email.text.haml](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/views/notify/merged_merge_request_email.text.haml),
[closed_merge_request_email.text.haml](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/views/notify/closed_merge_request_email.text.haml),
[merge_request_status_email.text.haml](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/views/notify/merge_request_status_email.text.haml)
(status `'reopened'`):

```text
Merge request !34 was merged

Merge request URL: https://gitlab.example.com/acme/web/-/merge_requests/34

Branches: fix-safari-login to main

Author: Alice Smith
Assignee: Bob Builder
```

```text
Merge request !34 was closed by Alice Smith
```

```text
Merge request !34 was reopened by Alice Smith
```

The merged line has no actor. The blank lines between the Haml lines above are inferred; Haml text output was not
run. Anchor patterns with `(?m)^` rather than relying on them.

Patterns (body, state):
`(?m)^(?:Issue|Incident|Task|Merge request(?: ![0-9]+)?) was (?P<state>closed|reopened|merged)\b` — "created by" and
comments carry no state (an issue is open when created).
Category from the URL: `https?://[^/\s]+/(?P<category>[^\s]+?)/-/(?:issues|work_items|merge_requests)/\d+`.

### Headers, not visible to rules (GitLab)

`X-GitLab-Project`, `X-GitLab-Project-Path` (`acme/web`), `X-GitLab-Issue-IID`, **`X-GitLab-Issue-State`** /
`X-GitLab-MergeRequest-State` (the state after the event, e.g. `closed`), `X-GitLab-NotificationReason`,
`List-Id: acme/web <…>` (source: `add_project_headers`, `add_model_headers` in `notify.rb`). These would give state and
category without parsing the body, if rules could ever read headers.

### Reconstructed samples (GitLab)

From the templates above; the footer is abridged to its first line.

#### L1 issue created

```text
From: Alice Smith (@alice) <gitlab@gitlab.example.com>
Subject: Web | Login broken on Safari (#12)


Issue created by Alice Smith: https://gitlab.example.com/acme/web/-/issues/12

Assignee: Bob Builder

The login button does nothing on Safari 18.

-- 
Reply to this email directly or view it on GitLab: https://gitlab.example.com/acme/web/-/issues/12
```

#### L2 comment

```text
From: Bob Builder (@bob) <gitlab@gitlab.example.com>
Subject: Re: Web | Login broken on Safari (#12)


Bob Builder commented: https://gitlab.example.com/acme/web/-/issues/12#note_123456

[Private project]

Reproduced on 18.1 as well.

-- 
Reply to this email directly or view it on GitLab: https://gitlab.example.com/acme/web/-/issues/12#note_123456
```

#### L3 issue closed

```text
From: Alice Smith (@alice) <gitlab@gitlab.example.com>
Subject: Re: Web | Login broken on Safari (#12)


Issue was closed by Alice Smith

Issue #12: https://gitlab.example.com/acme/web/-/issues/12

-- 
Reply to this email directly or view it on GitLab: https://gitlab.example.com/acme/web/-/issues/12
```

#### L4 issue reopened

```text
From: Bob Builder (@bob) <gitlab@gitlab.example.com>
Subject: Re: Web | Login broken on Safari (#12)


Issue was reopened by Bob Builder

Issue 12: https://gitlab.example.com/acme/web/-/issues/12

-- 
Reply to this email directly or view it on GitLab: https://gitlab.example.com/acme/web/-/issues/12
```

**L5 MR merged** (gitlab.com sender)

```text
From: Alice Smith (@alice) <gitlab@mg.gitlab.com>
Subject: Re: Web | Fix Safari login (!34)


Merge request !34 was merged

Merge request URL: https://gitlab.com/acme/web/-/merge_requests/34

Branches: fix-safari-login to main

Author: Alice Smith
Assignee: Bob Builder

-- 
Reply to this email directly or view it on GitLab: https://gitlab.com/acme/web/-/merge_requests/34
```

---

## 3. Jira Data Center / Server

Templates: Jira 9.12.2's `WEB-INF/classes/templates/email/{subject,text,html}/*.vm` and `macros.vm`, as committed in a
plugin project's SDK output: <https://github.com/djdubeyji/FeTo/tree/main/uvl-jira-plugin-main/target/jira/webapp/WEB-INF/classes/templates/email>
(Jira version from its `pom.xml`, `<jira.version>9.12.2</jira.version>`), and the batch templates in
`…/target/jira/home/data/templates/email-batch/`. These are Atlassian's files, copied by a third party; Atlassian
documents the same paths ("Customizing email content",
<https://confluence.atlassian.com/adminjiraserver/customizing-email-content-batched-notifications-976770772.html>).
Real mail: Apache's Jira (`issues.apache.org/jira`, Jira 8.20.10, footer `(v8.20.10#820010)`), raw messages from
`lists.apache.org` (`https://lists.apache.org/api/source.lua?id=<id>`), Oct 2026. The text templates did not change
between 8.20 and 9.12 in any line used here (Apache's output matches the 9.12 templates).

### Sender (Jira DC)

`From: "<actor> (Jira)" <address set in the outgoing mail server>`. real mail: `From: "Shilun Fan (Jira)" <jira@apache.org>`.
The `${fullname} (Jira)` form is the default "Email from" format; the address is whatever the admin configured.
doc (Cloud page, same setting): <https://support.atlassian.com/jira/kb/change-sender-name-jira-cloud-notifications>.

### MIME (Jira DC)

**Single part**: text/plain *or* text/html, per user preference ("Email type" in the profile; the admin default is
`text` until changed: "The first time you access the User Default Settings window, the Email format is set to text",
<https://confluence.atlassian.com/adminjiraserver112/configuring-the-user-default-settings-1688896653.html>).
Atlassian declined multipart: JRASERVER-21237 "Use multipart MIME for text+html email notifications", Won't Do,
<https://jira.atlassian.com/browse/JRA-21237>. real mail: Apache's are `Content-Type: text/plain; charset=utf-8`,
quoted-printable. For users on HTML, the rule sees the HTML rendered to text, which this research did not reproduce
(see open questions).

### Subject (Jira DC)

source: every `templates/email/subject/issue*.vm` (created, commented, resolved, closed, reopened, assigned, updated,
generic) is

```text
#disable_html_escaping()
($issue.key) $issue.summary
```

and Jira prepends the outgoing mail server's **Email prefix**, `[JIRA]` by default (confirmed as the default by a user:
"i checked the prefix. It is just [JIRA]",
<https://community.atlassian.com/forums/Jira-questions/Change-the-e-mail-subject-in-Jira8/qaq-p/1263716>).

| Event | Subject |
|---|---|
| any single-event notification | `[JIRA] (OPS-1234) Disk full on db01` |
| batched (on by default since Jira 8.4) | `[JIRA] Updates for OPS-1234: Disk full on db01` |
| mention | `[JIRA] (OPS-1234) …` or the mention subject (`issuenotify.vm`: a given `$subject`, else the same) |

Batched: source `templates/email-batch/text/IssueUpdateBatcher-subject.vm` is
`$i18n.getText('issue.update.batch.mail.subject', [$header.issueKey, $header.issueSummary])`. The English string was
not found in a primary source; the Persian language pack has it as `بهروزرسانیهای {0}: {1}` ("updates of {0}: {1}",
<https://github.com/Arash-Arass/jira-persian/blob/master/src/issue-update-batch-mail_fa_IR.properties>), and a user
quotes the English as `[JIRA] Updates for (Ticket-Number)` (community thread above). So `Updates for OPS-1234: summary`
is high confidence but not seen verbatim. Batching default and versions: doc,
<https://confluence.atlassian.com/adminjiraserver0910/different-types-of-email-notifications-in-jira-1282246234.html>
("available in 8.1 and later", default "from Jira 8.4").

Apache customised its subject templates (`[jira] [Created] (HADOOP-19996) …`, `[jira] [Resolved] …`); that is not the
default and should not be the example.

### Body (text, single-event)

source `text/issueresolved.vm` (closed, reopened, updated are the same shape):

```text
#parse("templates/email/includes/issueplugins.vm")
     [ ${baseurl}/browse/${issue.getKey()}?page=${tabpanel-all} ]

#headerTitleText($i18n.getText("template.text.issue.resolved.author", $remoteUser.displayName, $issue.key), …)

#changes([])
#comment()
#visibilityText()

#parse("templates/email/text/includes/issuesummary.vm")
```

`#changes([])` prints the changed fields **without Status**; only `#changesIncludingStatus` (used by
`issueupdated.vm` and `issuegenericevent.vm`) prints a `Status:` line (`macros.vm`:
`printChangelog($changelog, $i18n, $ignored, false)`). And `issuesummary.vm` — the `>`-quoted block every mail ends
with — has Key, URL, Project, Issue Type, Components, Reporter, **Assignee**, Priority, Labels, Fix For, but **no
Status**. So the state after the event is in one of two places:

1. the header line of a resolve/close/reopen event: `Shilun Fan resolved HADOOP-19995.` /
   `Siyao Meng closed HADOOP-19959.` / `Toan Le reopened HADOOP-19973:` (real mail; `.` or `:` as the template's
   i18n string has it);
2. a `Status:` changelog line when the transition fired an *Updated* or *Generic* event (custom workflows, "Start
   progress", Patch Available, and resolving where the workflow fires Generic):

```text
Wei-Chiu Chuang updated HADOOP-19958:
-------------------------------------
    Fix Version/s: 3.6.0
       Resolution: Fixed
           Status: Resolved  (was: Patch Available)
```

Changelog lines: field names right-aligned to the longest in the group (4 spaces minimum), value, **two spaces**,
`(was: <old>)`; an emptied field reads `Assignee:     (was: Jose Luis López)`. Real mail: Hadoop
`[jira] [Updated] (HADOOP-19958)` and `(HADOOP-20010)` `Status: Patch Available  (was: Open)`, Oct 2026,
`lists.apache.org` list `common-issues@hadoop.apache.org`.

Real-mail header lines seen (Apache, 8.20.10) and the template key each comes from:

```text
Vikas Kumar created HADOOP-19996:                  template.text.issue.created
ASF GitHub Bot commented on HADOOP-19995:          template.issue.commented.on
Shilun Fan resolved HADOOP-19995.                  template.text.issue.resolved.author
Siyao Meng closed HADOOP-19959.                    template.text.issue.closed
Toan Le reopened HADOOP-19973:                     template.issue.reopened.by
Jose Luis López reassigned HADOOP-19625:           template.text.issue.reassigned
ASF GitHub Bot updated HADOOP-19995:               template.change.updated
```

Each is followed by a line of dashes as long as the header line.

The quoted summary block (real mail, HADOOP-19995):

```text
> Fix the trunk SpotBugs warnings in hadoop-resourceestimator
> -----------------------------------------------------------
>
>                 Key: HADOOP-19995
>                 URL: https://issues.apache.org/jira/browse/HADOOP-19995
>             Project: Hadoop Common
>          Issue Type: Bug
>          Components: hadoop-resourceestimator
>    Affects Versions: 3.5.1
>            Reporter: Jose Luis López
>            Assignee: Jose Luis López
>            Priority: Major
>              Labels: pull-request-available
>             Fix For: 3.5.1, 3.6.0
```

`Project:` is the project **name**, not the key. A *created* mail has the same fields unquoted after the dashes,
starting with `Summary:` (`text/issuecreated.vm`, real mail HADOOP-19996). The footer:
`--\nThis message was sent by Atlassian Jira\n(v8.20.10#820010)`.

Within 2000 characters: the header line and changelog come first, so a `Status:` or `resolved` line is always in
range; the `>` summary block (assignee, project) comes after the comment and can fall past 2000 characters on long
comments.

### Body (text, batched)

source `templates/email-batch/text/IssueUpdateBatcher.vm`, first lines:

```text
$header.projectName / $header.issueKey #if(…issueStatus…)[$header.issueStatus.name]#end

$header.issueSummary

$textUtils.spacer("=", null, null)
```

so a batched text mail starts

```text
ACME Operations / OPS-1234 [Done]

Disk full on db01

==========…
```

which gives category (project name), key and the **current** status in the first line. The English wording of the
lines after it (update/comment counts, "View or comment…", section headers) comes from i18n keys
(`issue.update.batch.mail.*`) whose English text was not found. No real batched DC mail was found.

### Reconstructed samples (Jira DC, text, batching off)

From the 9.12 templates and the Apache real mails; prefix `[JIRA]` as by default.

#### D1 created

```text
From: "alice (Jira)" <jira@jira.example.com>
Subject: [JIRA] (OPS-1234) Disk full on db01

alice created OPS-1234:
-----------------------

             Summary: Disk full on db01
                 Key: OPS-1234
                 URL: https://jira.example.com/browse/OPS-1234
             Project: ACME Operations
          Issue Type: Incident
            Reporter: alice
            Assignee: bob


/var on db01 is at 100 %.



--
This message was sent by Atlassian Jira
(v9.12.2#<build number>)
```

#### D2 commented

```text
From: "bob (Jira)" <jira@jira.example.com>
Subject: [JIRA] (OPS-1234) Disk full on db01


    [ https://jira.example.com/browse/OPS-1234?page=com.atlassian.jira.plugin.system.issuetabpanels:comment-tabpanel&focusedCommentId=10001#comment-10001 ] 

bob commented on OPS-1234:
-------------------------

Old logs removed, 40 % free now.

> Disk full on db01
> -----------------
>
>                 Key: OPS-1234
>                 URL: https://jira.example.com/browse/OPS-1234
>             Project: ACME Operations
>          Issue Type: Incident
>            Reporter: alice
>            Assignee: bob
```

#### D3 resolved

```text
From: "bob (Jira)" <jira@jira.example.com>
Subject: [JIRA] (OPS-1234) Disk full on db01


     [ https://jira.example.com/browse/OPS-1234?page=com.atlassian.jira.plugin.system.issuetabpanels:all-tabpanel ]

bob resolved OPS-1234.
----------------------
    Resolution: Done

> Disk full on db01
> -----------------
>
>                 Key: OPS-1234
>                 URL: https://jira.example.com/browse/OPS-1234
>             Project: ACME Operations
>          Issue Type: Incident
>            Reporter: alice
>            Assignee: bob
```

#### D4 status changed through an Updated/Generic event

```text
From: "bob (Jira)" <jira@jira.example.com>
Subject: [JIRA] (OPS-1234) Disk full on db01


     [ https://jira.example.com/browse/OPS-1234?page=com.atlassian.jira.plugin.system.issuetabpanels:all-tabpanel ]

bob updated OPS-1234:
---------------------
    Resolution: Done
        Status: Done  (was: In Progress)

> Disk full on db01
> -----------------
>
>                 Key: OPS-1234
```

#### D5 reopened

```text
From: "alice (Jira)" <jira@jira.example.com>
Subject: [JIRA] (OPS-1234) Disk full on db01


     [ https://jira.example.com/browse/OPS-1234?page=com.atlassian.jira.plugin.system.issuetabpanels:all-tabpanel ]

alice reopened OPS-1234:
------------------------

Full again this morning.

> Disk full on db01
> -----------------
>
>                 Key: OPS-1234
```

Patterns (body): `(?m)^\s*Status: (?P<state>.+?)  \(was: .*\)$` for the changelog line; for resolve/close/reopen the
header line `(?m)^.+ (?P<state>resolved|closed|reopened) [A-Z][A-Z0-9]+-\d+[.:]$`. Python `re` does not allow the
same group name twice, so the two alternatives must share one `state` group, each picking its context with
lookarounds (open question 5). Assignee: `(?m)^>?\s*Assignee: (?P<assignee>.+)$`. Category:
`(?m)^>?\s*Project: (?P<category>.+)$` (name, not key — the key's prefix in the subject is the simpler category).

---

## 4. Jira Cloud

Real mail: seven committed `.eml` files from a `cgs.atlassian.net` site, Oct 2021–Mar 2022
(<https://github.com/sayzziam/email_scanner/tree/master/emails/main>, files named `[JIRA] (QTSAM-…) ….eml`), one from
Feb 2024 (<https://github.com/deepmistry96/AI-Exploritory/blob/main/Email/Snippets/findtitle.eml>), and the
hibernate-issues list archive of `hibernate.atlassian.net` mail, Jul–Aug 2023
(<https://lists.jboss.org/archives/list/hibernate-issues@lists.jboss.org/2023/8/>, text part as rendered by
HyperKitty, which shortens URLs). **No real Jira Cloud mail from after Feb 2024 was found**; Atlassian renamed
"issues" to "work items" in 2025, so wording such as "View issue" may have changed since.

### Sender (Jira Cloud)

`From: "<actor> (Jira)" <jira@<site>.atlassian.net>` — real mail: `"Malav Chauhan (Jira)" <jira@deepmistry.atlassian.net>`,
`"Egor Krugletsov (Jira)" <jira@cgs.atlassian.net>`; hibernate 2023 shows `Scott Marlow (JIRA)`.
doc: "The sender's email will always be `jira@<yourinstance>.atlassian.net`"; "The From field will be the actioner's
name, if only one person added the updates presented in the email", "Jira, if multiple people added the updates"
(<https://support.atlassian.com/jira-software-cloud/docs/manage-your-jira-personal-settings/>). Admins can change the
address per project and the name format
(<https://support.atlassian.com/jira/kb/change-sender-name-jira-cloud-notifications>).

### MIME (Jira Cloud)

**Not HTML-only.** All eight `.eml` files are `multipart/related` (some inside `multipart/mixed`) containing
`multipart/alternative` with **text/plain and text/html**, plus inline PNG icons. The hibernate archive likewise shows
a text body with `attachment.html (text/html)`. So a rule's `body` sees Jira's own text/plain rendering, quoted below.
(Users could once pick plain text only; JRACLOUD-69399, <https://jira.atlassian.com/browse/JRACLOUD-69399>.
Atlassian said in 2023 that batching does not yet cover "emails that use plain text formatting",
<https://community.atlassian.com/forums/Jira-articles/Say-goodbye-to-inbox-overload-Updates-to-Jira-email-batching/ba-p/2376375>.)

### Subject (Jira Cloud)

| Event | Subject | Evidence |
|---|---|---|
| all issue notifications, batched or not | `[JIRA] (OPS-1234) Disk full on db01` | real mail 2021, 2022, 2023, 2024 |

Jira Cloud batches (3-minute rolling window, up to 10–15 min; mentions and assignment sent at once, doc and staff
answer above) but, unlike DC, keeps the `[JIRA] (KEY) summary` subject: the batched `*made 2 updates*` mail of
Mar 2022 and Feb 2024 both have it. No `Updates for` subject was seen from Cloud. The prefix `[JIRA]` is upper case
in every sample; Atlassian's 2015 blog wrote `[Jira] (ACME-` (<https://www.atlassian.com/blog/jira-software/four-best-practices-using-jira-outlook>),
which a case-insensitive rule matches anyway.

### Body (text/plain), batched format (2021–2024)

Real mail, `bf733aee` = QTSAM-1545 (Oct 2021), URLs abridged to `…`:

```text
Сараев Даниил *made 1 update*. QtSamoware/QTSAM-1545 Вставлять картинки и ссылки при написании письма ‌ ‌ ‌ ‌ …

Сараев Даниил *made 1 update*.

QtSamoware ( https://cgs.atlassian.net/browse/QTSAM?atlOrigin=… )

/

QTSAM-1545 ( https://cgs.atlassian.net/browse/QTSAM-1545?atlOrigin=… )

Вставлять картинки и ссылки при написании письма ( https://cgs.atlassian.net/browse/QTSAM-1545?atlOrigin=… )
Сараев Даниил 12:29 PM MSK Status: Open Dev Doing

View issue ( https://cgs.atlassian.net/browse/QTSAM-1545?atlOrigin=… )

Get Jira notifications on your phone! Download the Jira Cloud app for Android ( … ) or iOS ( … ).
```

Facts a pattern must allow for:

- Line 1 is an e-mail preheader: `<actor> *made N update(s)*. <Project name>/<KEY> <summary>` followed by a long run
  of `U+200C` (zero-width non-joiner) and spaces. It gives project name, key and summary in one line.
- The change line is `<actor> <time> <field>: <old> <new> <field>: <old> <new> …` on **one line**, with no-break
  spaces (`U+00A0`) inside the time (`12:29\xa0PM\xa0MSK`). Real examples: `Status: Open Dev Doing`,
  `Status: Dev Doing Dev Done`, `Fix versions: 4.0.4 Status: Tested On Dev Done`,
  `Summary: Find title Find title for the cart` (2024).
- **Old and new status are separated by a single space only.** In the HTML part they are
  `<span class="diff-old" … text-decoration: line-through>Open</span> <img alt="→"> <span class="diff-new">Dev Doing</span>`;
  the text part drops the arrow. With multi-word status names (`Tested On Dev` → `Done`) the boundary cannot be found
  by a regex in general. A pattern has to name the target states: `Status: .*?\b(?P<state>Done|Closed|Resolved|Won't Do)$`
  or similar, or `Status: \S+ (?P<state>.+)` when old statuses are known to be one word.
- A comment: `<actor> *added 1 new comment*.` and, after the time line, the comment text.
- Other verbs seen: `*made 2 updates*`, `*added 1 new comment*`.

### Body (text/plain), single-event format (2023, hibernate)

HyperKitty's rendering, which breaks links onto their own lines and shortens URLs; real mail:

```text
Sanne Grinovero ( https://hibernate.atlassian.net/secure/ViewProfile.jspa?accountId=… ) *resolved* as *Fixed*

Hibernate Commons Annotations ( … ) / Task ( … ) HCANN-131 ( … ) JavaXPropertyTest was broken by a constant being renamed ( … )

Change By: Sanne Grinovero ( … ) Resolution: Fixed Status: Open Resolved
```

and `*created* an issue` with `Issue Type: Task Assignee: Sanne Grinovero ( … ) Created: 15/Aug/2023 09:43 AM Fix Versions: 6.0.0.next Priority: Major Reporter: …`,
`*commented* on HHH-16529 ( … )` followed by `Re: <summary> ( … )`, `*updated* an issue` with `Change By: …`.
(<https://lists.jboss.org/archives/list/hibernate-issues@lists.jboss.org/2023/8/>, threads HCANN-131 and HHH-16529.)
The same `Status: <old> <new>` problem holds. This form appeared where batching did not apply (custom sender
setups before mid-2023, per Atlassian's 2023 post); whether it is still sent anywhere is unknown.

### Reconstructed samples (Jira Cloud, batched text/plain)

Built from the 2021–2024 `.eml` files; `‌…` stands for the run of `U+200C` and spaces, `?atlOrigin=…` for the
tracking parameter. Created and commented are reconstructed by analogy (no real created-in-batch mail was found;
the hibernate form above is the evidence for created).

#### C1 commented

```text
From: "bob (Jira)" <jira@acme.atlassian.net>
Subject: [JIRA] (OPS-1234) Disk full on db01

bob *added 1 new comment*. ACME Operations/OPS-1234 Disk full on db01 ‌…

bob *added 1 new comment*.

ACME Operations ( https://acme.atlassian.net/browse/OPS?atlOrigin=… )

/

OPS-1234 ( https://acme.atlassian.net/browse/OPS-1234?atlOrigin=… )

Disk full on db01 ( https://acme.atlassian.net/browse/OPS-1234?atlOrigin=… )
bob 10:00 AM CET

Old logs removed, 40 % free now.

View issue ( https://acme.atlassian.net/browse/OPS-1234?atlOrigin=… )
```

#### C2 status to Done

```text
From: "bob (Jira)" <jira@acme.atlassian.net>
Subject: [JIRA] (OPS-1234) Disk full on db01

bob *made 2 updates*. ACME Operations/OPS-1234 Disk full on db01 ‌…

bob *made 2 updates*.

ACME Operations ( https://acme.atlassian.net/browse/OPS?atlOrigin=… )

/

OPS-1234 ( https://acme.atlassian.net/browse/OPS-1234?atlOrigin=… )

Disk full on db01 ( https://acme.atlassian.net/browse/OPS-1234?atlOrigin=… )
bob 10:05 AM CET Resolution: Done Status: In Progress Done

View issue ( https://acme.atlassian.net/browse/OPS-1234?atlOrigin=… )
```

**C3 reopened** (a transition back; reconstructed)

```text
From: "alice (Jira)" <jira@acme.atlassian.net>
Subject: [JIRA] (OPS-1234) Disk full on db01

alice *made 1 update*. ACME Operations/OPS-1234 Disk full on db01 ‌…

alice *made 1 update*.

ACME Operations ( https://acme.atlassian.net/browse/OPS?atlOrigin=… )

/

OPS-1234 ( https://acme.atlassian.net/browse/OPS-1234?atlOrigin=… )

Disk full on db01 ( https://acme.atlassian.net/browse/OPS-1234?atlOrigin=… )
alice 9:12 AM CET Status: Done To Do

View issue ( https://acme.atlassian.net/browse/OPS-1234?atlOrigin=… )
```

**C4 created** (single-event form of 2023, links inline as in the 2021–2024 files)

```text
From: "alice (Jira)" <jira@acme.atlassian.net>
Subject: [JIRA] (OPS-1234) Disk full on db01

alice ( https://acme.atlassian.net/secure/ViewProfile.jspa?accountId=… ) *created* an issue

ACME Operations ( … ) / Incident ( … ) OPS-1234 ( … ) Disk full on db01 ( … )

Issue Type: Incident Assignee: bob ( … ) Created: 06/Dec/2026 09:43 AM Priority: High Reporter: alice ( … )

/var on db01 is at 100 %.
```

Patterns: category from line 1, `^.+? \*(?:made|added) .*?\*\. (?P<category>.+?)/[A-Z][A-Z0-9]+-\d+`; state as
discussed under the status bullet. Assignee appears only in the created form (`Assignee: bob`) or as a change
(`Assignee: alice bob`, same old/new problem).

---

## Open questions / uncertain

1. **Jira Cloud after Feb 2024.** No sample newer than Feb 2024. The 2025 "work item" renaming may have changed
   `View issue`, `*created* an issue`, and possibly the subject. One real Cloud mail from the user's side would settle it.
2. **Jira Cloud status text.** `Status: <old> <new>` with a single space is confirmed in text/plain (2021, 2022, 2023);
   it cannot be split reliably when status names have spaces. Options: name the target states in the pattern, or
   render the HTML part (`alt="→"`) instead of using text/plain for this tracker — a design question for the body
   reader, not a rule.
3. **Jira DC batched mail** (default since 8.4, so likely what DC users get): subject `[JIRA] Updates for KEY: summary`
   inferred from the template and a user quote, not seen verbatim; text body's first line
   `Project name / KEY [Status]` is from the template, the rest's English wording unknown. No HTML rendering checked.
4. **Jira DC users on HTML email** get a single text/html part; what it renders to as text was not reproduced.
5. **Jira DC resolve/close events** do not print a `Status:` line; the state is the verb in the header line. Two
   rules would not do (the first rule whose subject matches wins); config.example.toml's `jira` rule reads both
   with one `state` group whose alternatives pick their context by lookarounds.
6. **GitHub assignment** body (`Assigned #N to @x.`?) not found. PR closed unmerged (`Closed #N.`) only from 2021.
7. **GitLab Haml templates' blank lines** (closed issue, MR merged/closed/reopened) inferred, not rendered.
8. **gitlab.com sender** `gitlab@mg.gitlab.com` from an incident report, not documentation.
9. **GitLab subject** uses the project's display name only; two projects with the same name in different groups give
   the same subject prefix. The body URL has the full path.
10. Subjects keep the original title in GitHub threads (and Jira/GitLab use the current title): a rename is visible
    only in GitLab/Jira subjects.
