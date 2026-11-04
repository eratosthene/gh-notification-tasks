# CLAUDE.md

This repo runs a scheduled GitHub Action, `.github/workflows/notification-tasks.yml`. On each run it rebuilds one pinned issue, labeled `notification-tasks`, into a task list of Chris's GitHub notifications. In `triage` mode it also cleans up the rest of his notifications.

## What Chris wants

- **His own PRs:** surface all activity.
- **Review requests,** to him directly or to one of his teams: show the request, but no follow-up noise. The script unsubscribes him from the thread, and the request stays on the list until he reviews.
- **Draft PRs:** hide them from the review list until they're marked ready. Never triage their threads (no marking read, no unsubscribing), so the "ready for review" notification still reaches him.
- **Everything else,** such as watched repos, team mentions, or old threads he once commented on: mark read and unsubscribe, in triage mode only.
- **Direct @mentions:** listed by default. Setting the `KEEP_MENTIONS` variable to `false` turns them off.
- **Merged PRs:** never in the task sections. Notifications on a merged PR count as noise, so triage mode marks them read and unsubscribes. The informational closed section below is the one place they appear.
- **Closed since last run (informational):** PRs closed or merged since the last run that Chris commented on, reviewed or opened. Search-based, read-only, with no checkboxes.
- **Security alerts:** never touched.

## Implementation notes

- The whole thing is `scripts/notification_tasks.py`, which uses the Python standard library only. Keep it that way.
- It authenticates with a classic PAT stored in `secrets.NOTIFY_TOKEN`, with scopes `repo`, `notifications` and `read:org`. The orgs use SAML SSO, so the token is SSO-authorized for each one.
- **Pending reviews:** these come from GraphQL search on `review-requested:<login>`, which includes team requests, not from notifications.
- **Checkboxes in the issue:** each item carries a hidden `<!-- id:... -->` comment. Before rebuilding, the script reads which boxes were checked:
  - A checked `thread:<id>` item gets marked read.
  - A checked `review:` item stays checked across rebuilds.
- **Triage state:** the hidden `<!-- unsubscribed:id@updated_at,... -->` line at the end of the issue body records review threads that were already unsubscribed, so each run doesn't repeat those writes.
- **No cross-references:** if the issue body links to a PR or issue, GitHub adds a "mentioned this" event to it. Wrap every link in the body with `quiet_url()`, which routes it through redirect.github.com, and pass titles and other plain text through `no_ref()` (`md_escape()` already does). The hidden `<!-- id:... -->` comments are exempt.
- **Last run:** the hidden `<!-- last-run:... -->` line records when the previous run started. The closed section searches from that time, falling back to 24 hours when it's missing.
- **Write limit:** `MAX_ACTIONS` caps notification API writes per run. The default is 300.
- **Testing:** test changes against mocked API responses by monkeypatching `gh()`. Never test against the real notifications API in triage mode.
