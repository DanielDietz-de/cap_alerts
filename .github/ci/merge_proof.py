"""Read-only, same-tree PR validation on a normal default-branch merge."""

from collections.abc import Callable, Mapping
from typing import Any
import sys
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener


MAX_BYTES = 4000000
PAGE_SIZE = 100
HTTP_OK = 200

def require(condition: object, reason: str) -> None:
    """Stop proof processing on the first unverified assumption."""
    if not condition:
        raise ValueError(reason)


class NoRedirect(HTTPRedirectHandler):
    """Keep the short-lived token on the original API host."""
    def redirect_request(self, *_args: object) -> None:
        """Decline all redirects."""
        return None


def read(path: str) -> Any:
    """Read one bounded response from GitHub."""
    request = Request(
        "https://api.github.com/repos/" + os.environ["GITHUB_REPOSITORY"] + "/" + path,
        headers={"Authorization": "Bearer " + os.environ["MERGE_READ_TOKEN"],
                 "Accept": "application/vnd.github+json", "User-Agent": "ci-proof"},
    )
    with build_opener(NoRedirect).open(request, timeout=5) as response:
        require(response.status == HTTP_OK and 'rel="next"' not in response.headers.get("Link", ""),
                "incomplete response")
        raw = response.read(MAX_BYTES + 1)
        require(len(raw) <= MAX_BYTES, "oversize response")
        return json.loads(raw)


def rows(data: dict, key: str) -> list:
    """Reject partial result sets."""
    items = data[key]
    require(isinstance(items, list) and len(items) == data["total_count"] <= PAGE_SIZE, "pagination")
    return items


def success(item: dict) -> bool:
    """Require a completed and successful result."""
    return item["status"] == "completed" and item["conclusion"] == "success"


def positive(value: object) -> bool:
    """Accept only valid numeric identifiers."""
    return type(value) is int and value > 0


def stamp(value: str) -> datetime:
    """Read GitHub timestamps in UTC."""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def qualify(env: Mapping[str, str], event: dict, get: Callable[[str], Any]) -> str:
    """Bind the final tree to the completed PR run and its required steps."""
    repo, branch, workflow = env["GITHUB_REPOSITORY"], env["TARGET_BRANCH"], env["CI_FILE"]
    main, base = env["GITHUB_SHA"], event["before"]
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo) and re.fullmatch(r"[\w.-]+\.ya?ml", workflow)
            and all(re.fullmatch("[0-9a-f]{40}", x) for x in (main, base)), "identity")
    require(env["GITHUB_EVENT_NAME"] == "push" and env["GITHUB_RUN_ATTEMPT"] == "1"
            and repo == event["repository"]["full_name"]
            and branch == event["repository"]["default_branch"]
            and env["GITHUB_REF"] == event["ref"] == "refs/heads/" + branch
            and event["after"] == main
            and all(event[k] is False for k in ("forced", "created", "deleted")), "push")
    require(get("git/ref/heads/" + branch)["object"]["sha"] == main, "advanced branch")
    prs = [p for p in get(f"commits/{main}/pulls?per_page=100") if p["merge_commit_sha"] == main]
    require(len(prs) == 1 and positive(prs[0]["number"]), "association")
    number = prs[0]["number"]
    pr = get(f"pulls/{number}")
    head = pr["head"]["sha"]
    require(pr["number"] == number and pr["merged"] is True and pr["draft"] is False
            and pr["merge_commit_sha"] == main and pr["base"]["ref"] == branch
            and re.fullmatch("[0-9a-f]{40}", head) and head != base
            and pr["base"]["repo"]["full_name"] == repo == pr["head"]["repo"]["full_name"], "PR")
    commit = get("git/commits/" + main)
    tree = commit["tree"]["sha"]
    require(commit["sha"] == main and re.fullmatch("[0-9a-f]{40}", tree)
            and [p["sha"] for p in commit["parents"]] in ([base, head], [base])
            and get("git/commits/" + head)["tree"]["sha"] == tree, "merge tree")
    api = f"actions/workflows/{workflow}/runs?event=pull_request&head_sha={head}&per_page=100"
    runs = rows(get(api), "workflow_runs")
    require(len(runs) == 1, "ambiguous qualification")
    run = runs[0]
    prefix = f"PR {number} ready {base} "
    preview = run["display_title"].removeprefix(prefix)
    ended = stamp(run["updated_at"])
    require(run["display_title"] == prefix + preview and re.fullmatch("[0-9a-f]{40}", preview)
            and positive(run["id"]) and run["event"] == "pull_request" and run["run_attempt"] == 1
            and success(run) and run["head_sha"] == head and run["head_branch"] == pr["head"]["ref"]
            and run["repository"]["full_name"] == repo == run["head_repository"]["full_name"]
            and run["path"] == ".github/workflows/" + workflow and ended <= stamp(pr["merged_at"])
            and timedelta(0) <= datetime.now(timezone.utc) - ended <= timedelta(hours=24), "run")
    tested = get("git/commits/" + preview)
    require(tested["sha"] == preview and tested["tree"]["sha"] == tree
            and [p["sha"] for p in tested["parents"]] == [base, head], "tested merge")
    jobs = rows(get(f"actions/runs/{run['id']}/attempts/1/jobs?per_page=100"), "jobs")
    require(jobs and len({j["name"] for j in jobs}) == len(jobs)
            and all(success(j) and j["run_id"] == run["id"] and j["head_sha"] == head
                    for j in jobs), "incomplete workflow")
    selected = [j for j in jobs if j["name"] == env["CI_JOB_NAME"]]
    require(len(selected) == 1, "missing job")
    inputs = env["CI_INPUTS"]
    require(inputs == "source" or re.fullmatch("[a-f0-9]{64}", inputs), "inputs")
    required = json.loads(env["CI_REQUIRED_STEPS"])
    require(isinstance(required, list) and required, "empty coverage")
    for step in ["Checked inputs " + inputs, *required]:
        hits = [s for s in selected[0]["steps"] if s["name"] == step]
        require(len(hits) == 1 and success(hits[0]), "missing step")
    latest = rows(get(api), "workflow_runs")
    require(len(latest) == 1 and latest[0]["id"] == run["id"] and latest[0]["run_attempt"] == 1
            and success(latest[0]), "superseded run")
    return f"PR #{number} / run {run['id']} / tree {tree} / inputs {inputs}"


def main() -> None:
    """Emit the opt-in flag only after successful verification."""
    try:
        proof = qualify(os.environ, json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()), read)
    except (OSError, ValueError, LookupError, TypeError, AttributeError) as error:
        sys.stdout.write(f"Full validation: {type(error).__name__}\n")
        return
    sys.stdout.write(f"Verified {proof}\n")
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        summary.write("Reused " + proof + "\n")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        output.write("verified=true\n")


if __name__ == "__main__":
    main()
