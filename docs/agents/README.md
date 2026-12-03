# Agent setup

Generated from the agent-estate template; `copier update` rewrites this file, so change the template, or an answer
with `uvx copier update --trust --defaults -d <key>=<value>` (the `agent-estate:init-repo` skill), not the text
here. CLAUDE.md imports it, and AGENTS.md points other tools at it.

## Issue tracker

Specs and tickets live under `.scratch/` (gitignored), mirrored two-way to GitHub Issues on DavidSiegl/readers-digest-opstoil-bot
by ticket-sync. See `docs/agents/issue-tracker.md`.

## Triage labels

Default vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See
`docs/agents/triage-labels.md`.

## Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root, created lazily, unless the repo already records
its decisions elsewhere. See `docs/agents/domain.md`.

## Open issues

`TODO.md` at the repo root is the ledger of known open issues; the `todo-ledger` skill keeps it current as changes
land, deleting what was fixed or decided against.

## Review gate

On: Claude's pushes of a commit with no `Verdict: pass` record under `.scratch/reviews/` are refused, except a tag on a
commit already on the remote's default branch (a release tag on a merge). Run the branch through the `cross-review`
skill before pushing. A fresh clone has the gate off until `.scratch/reviews/` is created
at its root.

## Quality gate

`scripts/gate [BASE]` runs the tests with coverage and the pinned octoflow-gate release over the change since BASE
(default the branch `main`), writing `quality.md` (and `quality.json`, the same report for programs). Run it before
handing a branch to review; fix each issue it lists on changed lines, and fix or justify each finding to weigh. A
change to docs alone (`docs/` and top-level Markdown) runs the gate's linters and no tests.

## CI and merging

Jenkins builds every pull request and `main` with the `Jenkinsfile`, running `scripts/gate` over a pull request since
its merge base and over `main` since its last successful build, and reports `continuous-integration/jenkins/pr-head`
on each pull request through its GitHub App.
A build of `main` with no earlier success to start from judges everything since the release before its commit, or the
whole tree before the first release.

Once that passes on a pull request's head commit, `.github/workflows/automerge.yml` merges it into `main` with a merge
commit and deletes its branch: opening a pull request is handing it over. To keep one for a human, open it as a draft
or label it `no-automerge`. It merges whatever files the pull request changes, CI's, the gate's and its own
configuration included; the header of `automerge.yml` is the rule, and names the `AUTOMERGE_TOKEN` secret it merges
with. Never merge a pull request yourself. A pull request that falls behind `main` is brought up to date by
auto-merge, which merges `main` into its branch, so pull before pushing more to one.

## Releases

A merge into `main` releases the version as GitHub release `v<version>`, with whatever `scripts/package` leaves in
`dist/release/`, if that release doesn't exist yet (`scripts/release publish`, run by Jenkins's Release stage).
The version is read from the first of `pyproject.toml`, `Cargo.toml`, `package.json` or `VERSION` that holds one
(`scripts/release`'s header). So a change reaches users only if it raises the version.

- Every change to a released path raises the version in the same pull request, and every spec or ticket for one lists
  the bump and its level as an acceptance criterion: `patch` for a fix, `minor` for a new feature or flag, `major` for
  a change that breaks what users rely on. Jenkins's Version stage fails a pull request that doesn't.
  Auto-merge brings a pull request that is behind `main` up to date first, so the check runs again against `main` as
  it is when merging.
- While the version is 0.x, a breaking change bumps `minor`: `major` would make it 1.0.0, a deliberate release
  decision rather than a side effect of a change.
- Changes only to exempt paths (docs, tests, CI, repository tooling: `scripts/release`'s header lists them, plus the
  repo's own `.release-exempt`) don't bump the version, and build no package.
- Bump with `uv version --bump <level>`, never by editing `pyproject.toml`: it also updates `uv.lock`.
- Don't create tags or releases by hand; CI does that after the merge.
