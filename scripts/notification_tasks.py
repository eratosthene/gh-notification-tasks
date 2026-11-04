#!/usr/bin/env python3
"""
Build a GitHub task list (a pinned issue) from the notifications that matter,
and optionally triage everything else.

Keeps:
  * PRs you authored that have unread activity (anything at all)
  * PRs where review is requested from you, directly or via one of your teams
    (drafts are hidden, and their threads left alone, until marked ready)
  Merged PRs are never listed; their notifications are treated as noise.
  * Direct @mentions (toggle with KEEP_MENTIONS)
  * For information only: PRs you closed or merged, or that you commented on or
    reviewed, since the last run

In TRIAGE_MODE=triage it also:
  * marks every other notification as read and unsubscribes you from its thread
  * unsubscribes you from PRs you were asked to review, so follow-up comments and
    pushes don't email you. The request stays on the task list until you review,
    and a new review request or @mention subscribes you again automatically.

Standard library only. Environment:
  NOTIFY_TOKEN       classic PAT with: repo, notifications, read:org  (required)
  GITHUB_REPOSITORY  owner/repo where the task issue lives (set by Actions)
  TRIAGE_MODE        "report" (default, read-only apart from the issue) or "triage"
  KEEP_MENTIONS      "true" (default) / "false"
  MAX_ACTIONS        cap on triage API writes per run (default 300)
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
TOKEN = os.environ.get("NOTIFY_TOKEN", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "")
MODE = (os.environ.get("TRIAGE_MODE") or "report").strip().lower()
KEEP_MENTIONS = (os.environ.get("KEEP_MENTIONS") or "true").strip().lower() == "true"
MAX_ACTIONS = int(os.environ.get("MAX_ACTIONS") or "300")
ISSUE_LABEL = "notification-tasks"
ISSUE_TITLE = "GitHub task list"
# Reasons we never touch, even in triage mode.
UNTOUCHED_REASONS = {"security_alert"}

warnings = []


# --------------------------------------------------------------------------- HTTP

def gh(method, url, body=None, ok_statuses=()):
    if not url.startswith("http"):
        url = API + url
    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "notification-tasks-action",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    for attempt in range(3):
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return (json.loads(raw) if raw else None), r.headers.get("Link", "")
        except urllib.error.HTTPError as e:
            if e.code in ok_statuses:
                return None, ""
            if e.code in (502, 503, 504) and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            msg = e.read().decode(errors="replace")[:400]
            raise RuntimeError(f"{method} {url} -> HTTP {e.code}: {msg}") from None
        except urllib.error.URLError:
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            raise


def paged(path, params=None):
    params = dict(params or {})
    params.setdefault("per_page", 50)
    url = f"{API}{path}?{urllib.parse.urlencode(params)}"
    while url:
        data, link = gh("GET", url)
        yield from data or []
        m = re.search(r'<([^>]+)>;\s*rel="next"', link or "")
        url = m.group(1) if m else None


def graphql(query, **variables):
    data, _ = gh("POST", "/graphql", {"query": query, "variables": variables})
    for err in data.get("errors") or []:
        # SSO-unauthorized orgs come back as partial errors; keep going.
        warnings.append(f"GraphQL: {err.get('message', err)}")
    if not data.get("data"):
        raise RuntimeError(f"GraphQL failed: {data.get('errors')}")
    return data["data"]


# ------------------------------------------------------------------------ Lookups

PR_SEARCH = """
query($q: String!, $after: String) {
  search(type: ISSUE, query: $q, first: 50, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on PullRequest {
        url number title isDraft createdAt updatedAt reviewDecision state closedAt
        repository { nameWithOwner }
        author { login }
        commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
        reviewRequests(first: 25) {
          nodes { requestedReviewer {
            __typename
            ... on User { login }
            ... on Team { slug organization { login } }
          } }
        }
      }
    }
  }
}"""


def search_prs(q):
    out, after = [], None
    while True:
        d = graphql(PR_SEARCH, q=q, after=after)["search"]
        out += [n for n in d["nodes"] if n and n.get("url")]
        if not d["pageInfo"]["hasNextPage"] or len(out) >= 300:
            return out
        after = d["pageInfo"]["endCursor"]


def pr_key(repo, number):
    return f"{repo}#{number}".lower()


def api_to_html(url):
    if not url:
        return None
    m = re.match(r"https://api\.github\.com/repos/([^/]+/[^/]+)/(pulls|issues|commits|releases)/(.+)$", url)
    if not m:
        return None
    kind = {"pulls": "pull", "issues": "issues", "commits": "commit", "releases": "releases"}[m.group(2)]
    return f"https://github.com/{m.group(1)}/{kind}/{m.group(3)}"


def ago(iso):
    if not iso:
        return ""
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    s = (datetime.now(timezone.utc) - dt).total_seconds()
    if s < 3600:
        return f"{max(1, int(s // 60))}m ago"
    if s < 86400:
        return f"{int(s // 3600)}h ago"
    return f"{int(s // 86400)}d ago"


def one_line(text, n=90):
    text = re.sub(r"<!--.*?-->", "", text or "", flags=re.S)
    text = re.sub(r"\s+", " ", text).strip()
    text = text.replace("|", "\\|")
    return text if len(text) <= n else text[: n - 1] + "…"


def md_escape(text):
    return no_ref(re.sub(r"([\[\]<>])", r"\\\1", text or ""))


# GitHub adds a "mentioned this" event to any issue or PR this body references, by
# URL or by #123 / owner/repo#123. Link through redirect.github.com (as Dependabot
# does) and put a word joiner after "#" in plain text so nothing counts as a reference.

def quiet_url(url):
    return re.sub(r"^https://github\.com/", "https://redirect.github.com/", url or "")


def no_ref(text):
    text = re.sub(r"#(?=\d)", "#\u2060", text or "")
    return re.sub(r"\bgithub\.com/", "github\u2060.com/", text)


# ---------------------------------------------------------------------- Main flow

def classify_notifications(me, notifications, authored, review, drafts, pr_lookup):
    """Return dict of category -> list of notifications."""
    cats = {"mine": [], "review": [], "mention": [], "noise": [], "untouched": []}
    for n in notifications:
        subj = n.get("subject") or {}
        reason = n.get("reason")
        repo = n["repository"]["full_name"]
        if reason in UNTOUCHED_REASONS:
            cats["untouched"].append(n)
            continue
        if subj.get("type") == "PullRequest" and subj.get("url"):
            number = subj["url"].rstrip("/").split("/")[-1]
            key = pr_key(repo, number)
            n["_key"] = key
            if key in authored:
                cats["mine"].append(n)
                continue
            if key in drafts:  # leave alone so "ready for review" still arrives
                cats["untouched"].append(n)
                continue
            if key in review:
                cats["review"].append(n)
                continue
            info = pr_lookup(repo, number)
            if info["merged"]:  # nothing left to act on
                cats["noise"].append(n)
                continue
            if info["author"] == me:  # closed (unmerged) PR of mine
                cats["mine"].append(n)
                continue
        if reason == "mention" and KEEP_MENTIONS:
            cats["mention"].append(n)
            continue
        cats["noise"].append(n)
    return cats


def latest_comment(n):
    url = (n.get("subject") or {}).get("latest_comment_url")
    if not url or re.search(r"/(pulls|issues)/\d+$", url):
        return None
    try:
        c, _ = gh("GET", url, ok_statuses=(404, 403))
    except RuntimeError:
        return None
    if not c:
        return None
    return {"who": (c.get("user") or {}).get("login"), "body": one_line(c.get("body"), 100),
            "url": c.get("html_url")}


def find_issue(me):
    for issue in paged(f"/repos/{REPO}/issues", {"labels": ISSUE_LABEL, "state": "open", "creator": me}):
        if "pull_request" not in issue:
            return issue
    return None


def saved_unsubs(body):
    m = re.search(r"<!-- unsubscribed:(\S*) -->", body or "")
    return set(filter(None, m.group(1).split(","))) if m else set()


def saved_last_run(body):
    m = re.search(r"<!-- last-run:(\S+) -->", body or "")
    if m:
        return m.group(1)
    return (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")


def checked_ids(body):
    return set(re.findall(r"^\s*- \[[xX]\].*<!-- id:(\S+) -->", body or "", flags=re.M))


def status_bits(pr):
    bits = []
    if pr.get("isDraft"):
        bits.append("draft")
    rd = pr.get("reviewDecision")
    if rd:
        bits.append({"APPROVED": "approved", "CHANGES_REQUESTED": "changes requested",
                     "REVIEW_REQUIRED": "review required"}.get(rd, rd.lower()))
    try:
        st = pr["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["state"]
        bits.append({"SUCCESS": "CI ✅", "FAILURE": "CI ❌", "ERROR": "CI ❌",
                     "PENDING": "CI ⏳", "EXPECTED": "CI ⏳"}.get(st, f"CI {st.lower()}"))
    except (KeyError, IndexError, TypeError):
        pass
    return ", ".join(bits)


def build_body(me, review_items, mine_items, mention_items, my_open, closed_items, prev_checked, stats):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    L = [f"_Auto-updated {now} · mode: **{MODE}** · check a box to mark it seen._", ""]

    def box(item_id):
        return "x" if item_id in prev_checked else " "

    L.append(f"## 👀 Review requested ({len(review_items)})")
    if not review_items:
        L.append("_Nothing waiting on you._")
    for it in sorted(review_items, key=lambda i: (i["id"] in prev_checked, i["created"])):
        L.append(f"- [{box(it['id'])}] **[{no_ref(it['ref'])}]({quiet_url(it['url'])})** {md_escape(it['title'])}"
                 f" — by @{it['author']}, {it['via']}, opened {ago(it['created'])}"
                 f" <!-- id:{it['id']} -->")
    L.append("")

    L.append(f"## 💬 New activity on your PRs ({len(mine_items)})")
    if not mine_items:
        L.append("_No unread activity._")
    for it in mine_items:
        extra = f" — {it['reason']}, {ago(it['updated'])}"
        if it.get("comment"):
            c = it["comment"]
            extra += f": @{c['who']} “[{md_escape(c['body'])}]({quiet_url(c['url'])})”"
        L.append(f"- [ ] **[{no_ref(it['ref'])}]({quiet_url(it['url'])})** {md_escape(it['title'])}{extra} <!-- id:{it['id']} -->")
    L.append("")

    if KEEP_MENTIONS:
        L.append(f"## 📣 Mentioned you ({len(mention_items)})")
        if not mention_items:
            L.append("_No unread mentions._")
        for it in mention_items:
            link = f"[{no_ref(it['ref'])}]({quiet_url(it['url'])})" if it["url"] else no_ref(it["ref"])
            L.append(f"- [ ] **{link}** {md_escape(it['title'])} — {ago(it['updated'])} <!-- id:{it['id']} -->")
        L.append("")

    L.append(f"## 📋 Your open PRs ({len(my_open)})")
    if my_open:
        L += ["| PR | Status | Updated |", "|---|---|---|"]
        for pr in sorted(my_open, key=lambda p: p["updatedAt"], reverse=True):
            ref = f"{pr['repository']['nameWithOwner']}#{pr['number']}"
            L.append(f"| [{no_ref(ref)}]({quiet_url(pr['url'])}) {no_ref(one_line(pr['title'], 60))} | {status_bits(pr)} | {ago(pr['updatedAt'])} |")
    else:
        L.append("_None._")
    L.append("")

    L.append(f"## ✅ Closed since last run ({len(closed_items)})")
    if closed_items:
        L.append("_For information only. Nothing to do here._")
        L += ["| PR | Result | Closed |", "|---|---|---|"]
        for pr in closed_items:
            ref = f"{pr['repository']['nameWithOwner']}#{pr['number']}"
            result = "merged" if pr["state"] == "MERGED" else "closed"
            L.append(f"| [{no_ref(ref)}]({quiet_url(pr['url'])}) {no_ref(one_line(pr['title'], 60))} | {result} | {ago(pr['closedAt'] or pr['updatedAt'])} |")
    else:
        L.append("_None._")
    L.append("")

    L.append("<details><summary>Run details</summary>\n")
    for k, v in stats.items():
        L.append(f"- {k}: {v}")
    for w in warnings[:20]:
        L.append(f"- ⚠️ {one_line(w, 200)}")
    L.append("\n</details>")
    return "\n".join(L)


def main():
    if not TOKEN or not REPO:
        sys.exit("NOTIFY_TOKEN and GITHUB_REPOSITORY must be set.")
    if MODE not in ("report", "triage"):
        sys.exit(f"TRIAGE_MODE must be 'report' or 'triage', got {MODE!r}")

    me = gh("GET", "/user")[0]["login"]
    my_teams = set()
    try:
        my_teams = {f"{t['organization']['login']}/{t['slug']}".lower() for t in paged("/user/teams", {"per_page": 100})}
    except RuntimeError as e:
        warnings.append(f"Couldn't list teams (needs read:org): {e}")

    my_open = search_prs(f"is:pr is:open archived:false author:{me}")
    to_review = search_prs(f"is:pr is:open archived:false review-requested:{me}")
    authored = {pr_key(p["repository"]["nameWithOwner"], p["number"]) for p in my_open}
    drafts = {pr_key(p["repository"]["nameWithOwner"], p["number"]) for p in to_review if p["isDraft"]}
    to_review = [p for p in to_review if not p["isDraft"]]
    review = {pr_key(p["repository"]["nameWithOwner"], p["number"]): p for p in to_review}

    author_cache = {}

    def pr_info(repo, number):
        k = pr_key(repo, number)
        if k not in author_cache:
            try:
                pr, _ = gh("GET", f"/repos/{repo}/pulls/{number}", ok_statuses=(404, 403))
                author_cache[k] = {"author": ((pr or {}).get("user") or {}).get("login"),
                                   "merged": bool((pr or {}).get("merged"))}
            except RuntimeError as e:
                warnings.append(str(e))
                author_cache[k] = {"author": None, "merged": False}
        return author_cache[k]

    notifications = list(paged("/notifications", {"all": "false"}))
    cats = classify_notifications(me, notifications, authored, review, drafts, pr_info)

    # Existing issue + boxes the user ticked since last run.
    issue = find_issue(me)
    prev_checked = checked_ids(issue["body"] if issue else "")
    prev_unsubs = saved_unsubs(issue["body"] if issue else "")
    unsubs = set()

    # Closed PRs you commented on, reviewed or opened since the last run. Informational only.
    run_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    since = saved_last_run(issue["body"] if issue else "")
    closed_mine = {}
    for role in ("commenter", "reviewed-by", "author"):
        for p in search_prs(f"is:pr is:closed archived:false {role}:{me} updated:>={since}"):
            closed_mine.setdefault(pr_key(p["repository"]["nameWithOwner"], p["number"]), p)

    actions = 0

    def act(method, path):
        nonlocal actions
        if actions >= MAX_ACTIONS:
            return False
        gh(method, path, ok_statuses=(404, 304, 205))
        actions += 1
        return True

    # Ticked activity/mention items -> mark read (any mode; it's an explicit request).
    for n in cats["mine"] + cats["mention"]:
        if f"thread:{n['id']}" in prev_checked and act("PATCH", f"/notifications/threads/{n['id']}"):
            n["_done"] = True

    noise_done = unsub_reviews = 0
    if MODE == "triage":
        for n in cats["noise"]:
            if act("DELETE", f"/notifications/threads/{n['id']}/subscription") and \
               act("PATCH", f"/notifications/threads/{n['id']}"):
                noise_done += 1
        for n in cats["review"]:
            tag = f"{n['id']}@{n.get('updated_at', '')}"
            if tag in prev_unsubs:
                unsubs.add(tag)  # already unsubscribed, nothing new since
            elif act("DELETE", f"/notifications/threads/{n['id']}/subscription"):
                unsubs.add(tag)
                unsub_reviews += 1

    # ---- Build items
    review_items = []
    for p in to_review:
        users = [r["requestedReviewer"] for r in p["reviewRequests"]["nodes"] if r.get("requestedReviewer")]
        direct = any(u.get("__typename") == "User" and (u.get("login") or "").lower() == me.lower() for u in users)
        teams = [f"{u['organization']['login']}/{u['slug']}" for u in users
                 if u.get("__typename") == "Team" and f"{u['organization']['login']}/{u['slug']}".lower() in my_teams]
        via = "requested from you" if direct else ("via team " + ", ".join(f"`{t}`" for t in teams) if teams else "via a team")
        ref = f"{p['repository']['nameWithOwner']}#{p['number']}"
        review_items.append({"id": f"review:{ref}", "ref": ref, "url": p["url"], "title": p["title"],
                             "author": (p.get("author") or {}).get("login", "ghost"), "via": via,
                             "created": p["createdAt"]})

    def notif_item(n, with_comment):
        subj = n["subject"]
        num = (subj.get("url") or "").rstrip("/").split("/")[-1]
        ref = f"{n['repository']['full_name']}#{num}" if num.isdigit() else n["repository"]["full_name"]
        return {"id": f"thread:{n['id']}", "ref": ref, "url": api_to_html(subj.get("url")),
                "title": subj.get("title", ""), "reason": n.get("reason", "").replace("_", " "),
                "updated": n.get("updated_at"), "comment": latest_comment(n) if with_comment else None}

    mine_items = [notif_item(n, True) for n in cats["mine"] if not n.get("_done")]
    mine_items.sort(key=lambda i: i["updated"] or "", reverse=True)
    mention_items = [notif_item(n, False) for n in cats["mention"] if not n.get("_done")]
    closed_items = sorted(closed_mine.values(), key=lambda p: p.get("closedAt") or p["updatedAt"], reverse=True)

    stats = {
        "unread notifications scanned": len(notifications),
        "kept (your PRs / reviews / mentions)": f"{len(cats['mine'])} / {len(cats['review'])} / {len(cats['mention'])}",
        "draft review requests hidden": len(drafts),
        "noise": len(cats["noise"]),
        "noise marked read + unsubscribed": noise_done if MODE == "triage" else "— (report mode)",
        "review threads unsubscribed from follow-ups": unsub_reviews if MODE == "triage" else "— (report mode)",
        "API writes": f"{actions}/{MAX_ACTIONS}",
    }
    body = build_body(me, review_items, mine_items, mention_items, my_open, closed_items, prev_checked, stats)
    body += f"\n<!-- unsubscribed:{','.join(sorted(unsubs))} -->"
    body += f"\n<!-- last-run:{run_at} -->"

    if issue:
        gh("PATCH", f"/repos/{REPO}/issues/{issue['number']}", {"body": body})
        url = issue["html_url"]
    else:
        gh("POST", f"/repos/{REPO}/labels", {"name": ISSUE_LABEL, "color": "0e8a16"}, ok_statuses=(422,))
        created, _ = gh("POST", f"/repos/{REPO}/issues", {"title": ISSUE_TITLE, "body": body, "labels": [ISSUE_LABEL]})
        url = created["html_url"]

    summary = "\n".join(f"- {k}: {v}" for k, v in stats.items())
    print(f"Task list: {url}\n{summary}")
    for w in warnings:
        print(f"::warning::{w}")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(f"### [Task list]({url})\n{summary}\n")


if __name__ == "__main__":
    main()
