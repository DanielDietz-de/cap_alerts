"""Synthetic GitHub API regression cases. No network, tokens or local git state."""

import runpy
import unittest
from datetime import datetime, timezone
from pathlib import Path

qualify = runpy.run_path(str(Path(__file__).with_name("merge_proof.py")))["qualify"]


class ProofTest(unittest.TestCase):
    """Model the public API without a credential or network access."""
    def setUp(self) -> None:
        """Create a successful pull request and its synthetic merge."""
        main, base, head, preview, tree = [c * 40 for c in "abcde"]
        repo = {"full_name": "example/demo", "default_branch": "main"}
        self.env = dict(GITHUB_REPOSITORY="example/demo", TARGET_BRANCH="main", CI_FILE="ci.yml",
                        GITHUB_SHA=main, GITHUB_REF="refs/heads/main", GITHUB_EVENT_NAME="push",
                        GITHUB_RUN_ATTEMPT="1", CI_INPUTS="source", CI_JOB_NAME="unit",
                        CI_REQUIRED_STEPS='["Run tests"]')
        self.event = dict(repository=repo, ref="refs/heads/main", after=main, before=base,
                          forced=False, created=False, deleted=False)
        now = datetime.now(timezone.utc).isoformat()
        self.pr = dict(number=4, merged=True, draft=False, merge_commit_sha=main, merged_at=now,
                       base=dict(ref="main", repo=repo), head=dict(repo=repo, sha=head, ref="work"))
        ok = dict(status="completed", conclusion="success")
        self.run = dict(ok, id=22, display_title=f"PR 4 ready {base} {preview}", updated_at=now,
                        event="pull_request", run_attempt=1, head_sha=head, head_branch="work",
                        path=".github/workflows/ci.yml", repository=repo, head_repository=repo)
        self.job = dict(ok, name="unit", run_id=22, head_sha=head,
                        steps=[dict(ok, name="Checked inputs source"), dict(ok, name="Run tests")])
        self.jobs = dict(total_count=1, jobs=[self.job])
        self.runs = dict(total_count=1, workflow_runs=[self.run])
        self.commit = dict(sha=main, parents=[dict(sha=base), dict(sha=head)], tree=dict(sha=tree))
        self.tested = dict(self.commit, sha=preview)
        self.api = {"git/ref/heads/main": {"object": {"sha": main}},
                    f"commits/{main}/pulls?per_page=100": [self.pr], "pulls/4": self.pr,
                    "git/commits/" + main: self.commit, "git/commits/" + preview: self.tested,
                    "git/commits/" + head: dict(tree=dict(sha=tree)),
                    ("actions/workflows/ci.yml/runs?event=pull_request"
                     f"&head_sha={head}&per_page=100"): self.runs,
                    "actions/runs/22/attempts/1/jobs?per_page=100": self.jobs}

    def check(self) -> str:
        """Run the decision against the synthetic responses."""
        return qualify(self.env, self.event, self.api.__getitem__)

    def test_exact_merge_and_squash(self) -> None:
        """Require complete proof in both supported topologies."""
        self.assertIn("run 22", self.check())
        self.commit["parents"] = self.commit["parents"][:1]
        self.assertIn("PR #4", self.check())

    def test_full_fallback(self) -> None:
        """Reject ambiguous provenance, missing checks and stale inputs."""
        for obj, key, wrong in [
            (self.event, "forced", True), (self.env, "GITHUB_RUN_ATTEMPT", "2"),
            (self.env, "GITHUB_EVENT_NAME", "workflow_dispatch"), (self.pr, "merged", False),
            (self.pr, "draft", True), (self.pr["head"], "repo", {"full_name": "other/demo"}),
            (self.commit, "parents", []), (self.tested, "tree", {"sha": "f" * 40}),
            (self.tested, "parents", []), (self.run, "run_attempt", 2),
            (self.run, "updated_at", "2020-01-01T10:00:00Z"), (self.run, "display_title", "draft"),
            (self.run, "conclusion", "cancelled"), (self.runs, "total_count", 2),
            (self.jobs, "total_count", 5), (self.job, "head_sha", "wrong"),
            (self.job, "conclusion", "failure"), (self.job["steps"][1], "conclusion", "skipped"),
            (self.env, "CI_INPUTS", "b" * 64), (self.env, "CI_JOB_NAME", "wrong"),
        ]:
            with self.subTest(key=key):
                previous = obj[key]
                obj[key] = wrong
                with self.assertRaises(ValueError):
                    self.check()
                obj[key] = previous


if __name__ == "__main__":
    unittest.main()
