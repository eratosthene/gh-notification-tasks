# GitHub notification task list

A scheduled GitHub Action that keeps one pinned issue up to date with the notifications you actually need to act on:

- **👀 Review requested**: open PRs waiting on your review, whether requested from you directly or from one of your teams. Each one stays on the list until you submit a review or the request is removed.
- **💬 New activity on your PRs**: any unread activity on a PR you opened, with the latest comment.
- **📣 Mentioned you**: direct @mentions. Set `KEEP_MENTIONS=false` to turn this off.
- **📋 Your open PRs**: a status table showing draft, review decision and CI for each.

Checking a box marks that notification as read in GitHub. On review items, the check is kept between runs, so you can use it to say you've seen the request.

**Triage mode** (off by default) does the cleanup:

- For any notification outside the categories above, such as watched repos, team mentions or PRs you once commented on, it marks the notification read and unsubscribes you from that thread, so later activity there won't email you.
- For PRs you've been asked to review, it unsubscribes you from the thread. You get the review-request email, but not one for every later comment or push. If someone requests your review again or @mentions you, GitHub subscribes you again automatically, and the task list always shows pending reviews either way.
- It never touches security alerts or anything on your own PRs.

## Setup (about 10 minutes)

1. **Create a private repo** (for example `gh-notification-tasks`) under your personal account and add these files.

2. **Create a classic personal access token**. Fine-grained tokens can't read notifications.
   - Go to github.com → Settings → Developer settings → Personal access tokens → Tokens (classic) → Generate new token.
   - Give it the scopes **`repo`**, **`notifications`** and **`read:org`**.
   - Choose an expiration. When the token expires, the workflow will fail and GitHub will email you.
   - **If your orgs use SAML SSO:** after you create the token, click **Configure SSO** next to it and **Authorize** it for each org. If you skip this, PRs from that org won't show up, and the run details will list a warning.

3. **Save the token as a secret.** In the repo, go to Settings → Secrets and variables → Actions → New repository secret. Name it `NOTIFY_TOKEN` and paste the token.

4. **Do a first run in report mode.** Go to Actions → *Notification tasks* → Run workflow. When it finishes, open the issue it created, check the list, and **pin the issue** so it sits at the top of the repo.

5. **Turn on triage** once the list looks right. Go to Settings → Secrets and variables → Actions → Variables and add `TRIAGE_MODE` = `triage`. Each run makes at most 300 API writes (`MAX_ACTIONS`), so a large backlog clears over a few runs.

## Recommended GitHub settings

The Action can only clean up threads after a notification has been created. To stop most of the noise at the source:

- **Settings → Notifications**:
  - Turn **off** "Automatically watch repositories". GitHub otherwise subscribes you to every repo you get push access to, which is the org-permissions effect you suspected.
  - Turn **off** "Automatically watch teams".
  - For **Watching**, turn off Email and leave only On GitHub.
  - For **Participating, @mentions and custom**, keep Email on.
- **github.com/watching**: unwatch org repos in bulk, or set them to "Participating and @mentions".

## Notes

- **Schedule:** the workflow runs every 20 minutes from 7am to 6pm Central, Monday to Friday, which comes to roughly 700 Actions minutes a month. To change it, edit the `cron` line in `.github/workflows/notification-tasks.yml`. Free personal accounts get 2,000 private-repo minutes a month.
- **Account:** the issue is written with your own token, so updating it doesn't notify you.
- **Mobile:** the issue also works in the GitHub mobile app.
