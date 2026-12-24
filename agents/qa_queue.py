"""Bounded deferred-review queue. GitHub stores work; no additional AI call needed."""
import base64
import json
import re

PREFIX = "<!-- sam-agent:deferred:v1:"
DONE_MARK = "<!-- sam-agent:deferred-done:v1 -->"
PATTERN = re.compile(re.escape(PREFIX) + r"([A-Za-z0-9_-]{1,4096}) -->")


def author(item):
    return (item.get("user") or {}).get("login", "").lower()


def find_pending(gh, items, match=None):
    for item in reversed(items):
        if item.get("state") != "open" or "pull_request" in item or author(item) != gh.bot_login.lower():
            continue
        encoded_match = PATTERN.search(item.get("body") or "")
        if not encoded_match:
            continue
        try:
            encoded = encoded_match.group(1)
            task = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
            if not isinstance(task, dict):
                continue
            if task.get("kind") == "pr":
                if type(task.get("number")) is not int or task["number"] <= 0:
                    continue
            elif task.get("kind") == "files":
                paths = task.get("paths")
                if not isinstance(paths, list) or not 1 <= len(paths) <= 3 or not all(isinstance(p, str) for p in paths):
                    continue
            else:
                continue
        except (ValueError, TypeError, UnicodeError):
            continue
        if match is not None and not match(task):
            continue
        comments = []
        for page in range(1, (int(item.get("comments", 0)) + 99) // 100 + 1):
            comments.extend(gh.get(f"/issues/{item['number']}/comments", per_page=100, page=page))
        if any(author(c) == gh.bot_login.lower() and DONE_MARK in (c.get("body") or "") for c in comments):
            continue
        return item["number"], task
    return None


def defer(gh, task, items, preliminary=None):
    if task["kind"] == "files" and not task["paths"]:
        return
    if task["kind"] == "pr":
        same = lambda existing: existing["kind"] == "pr" and existing["number"] == task["number"]
        if find_pending(gh, items, match=same):
            print("A deferred task already exists for this PR; no duplicate issue created.")
            return
        # Bound open queue issues, including completed issues awaiting human closure.
        if sum(item.get("state") == "open" and author(item) == gh.bot_login.lower()
               and PREFIX in (item.get("body") or "") for item in items) >= 5:
            print("Open deferred QA issue limit reached; no new queue issue created.")
            return
    elif find_pending(gh, items):
        print("An unfinished deferred task already exists; no duplicate issue created.")
        return
    encoded = base64.urlsafe_b64encode(json.dumps(task, sort_keys=True).encode()).decode().rstrip("=")
    marker = PREFIX + encoded + " -->"
    if any(author(item) == gh.bot_login.lower() and marker in (item.get("body") or "") for item in items):
        print("This exact deferred task is already recorded; no duplicate issue created.")
        return
    if len(encoded) > 4096:
        print("Deferred task metadata too long; no issue created.")
        return
    if task["kind"] == "pr":
        title = f"[QA queue] Deferred review of PR #{task['number']}"
        scope = f"Pull request #{task['number']} (review its current revision when resumed)."
    else:
        title = "[QA queue] Deferred source review"
        # Avoid echoing suspicious path text or mentions into a GitHub message.
        scope = "Selected source files:\n" + "\n".join("- " + p.replace("@", "@\u200b").replace("\n", " ").replace("\r", " ")[:300] for p in task["paths"])
    body = ("The selected QA model could not finish this task because of a rate limit, temporary API failure, or session request budget. "
            "This is a work item, not a confirmed defect.\n\n" + scope + "\n\nNext step: resume static analysis using the latest available evidence. "
            "For a PR, Sam will submit a native COMMENT review on the pull request and record completion here in a later session. For files, Sam will record the result here. The human lead may close this issue after completion.\n\n" + marker)
    if preliminary:
        body = body + "\n\n### Preliminary lightweight QA (not the final review)\n\n" + preliminary
    result = gh.create_issue(title, body)
    print(f"Deferred QA task stored as issue #{result['number']}.")

