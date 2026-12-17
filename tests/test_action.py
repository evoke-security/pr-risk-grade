import os
import pathlib
import tempfile
import unittest
from unittest import mock

import support
from support import FakeProvider, model_grades, pr_from_diff
from pr_risk_grade import action
from pr_risk_grade.github import GitHub, GitHubError

REPO = "example/shop"
HEAD, BASE = "c" * 40, "b" * 40
EXPORT = support.fixture("export_endpoint.diff")
ENV = {"ANTHROPIC_API_KEY": "k", "RISK_GRADE_MODEL": "m1"}


def event(draft=False, author="dev1"):
    return {"repository": {"full_name": REPO, "default_branch": "main"},
            "pull_request": {"number": 7, "state": "open", "draft": draft, "user": {"login": author},
                             "head": {"sha": HEAD}, "base": {"sha": BASE}}}


class FakeGitHub:
    def __init__(self, diff=EXPORT, files_at_base=None, labels=(), reviews=(), comments=(), head_after=HEAD,
                 base_branch="main", approves_as="github-actions[bot]", fail_on=()):
        self.pr_data = dict(pr_from_diff(7, "Add invoice export endpoint", diff, head=HEAD), baseRefName=base_branch)
        self.diff_text, self.files_at_base = diff, files_at_base or {}
        self.current = list(labels)
        self.review_list, self.comment_list = list(reviews), list(comments)
        self.head_after, self.approves_as, self.fail_on = head_after, approves_as, fail_on
        self.writes, self.reads, self.diffs = [], [], []

    def _maybe_fail(self, op):
        if op in self.fail_on:
            raise GitHubError(f"{op} failed")

    def file_at(self, repo, path, ref):
        self.reads.append((path, ref))
        return self.files_at_base.get(path)

    def pr(self, repo, number):
        return self.pr_data

    def diff_between(self, repo, base, head):
        self.diffs.append(head)
        return self.diff_text

    def head(self, repo, number):
        return self.head_after

    def labels(self, repo, number):
        return list(self.current)

    def add_labels(self, repo, number, names):
        self._maybe_fail("add_labels")
        self.writes.append(("add", tuple(names)))
        self.current += names

    def remove_label(self, repo, number, name):
        self.writes.append(("remove", name))
        self.current.remove(name)

    def reviews(self, repo, number):
        return self.review_list

    def approve(self, repo, number, commit, body):
        self.writes.append(("approve", commit))
        return {"id": 99, "user": {"login": self.approves_as}}

    def dismiss(self, repo, number, review_id, message):
        self.writes.append(("dismiss", review_id))

    def comments(self, repo, number):
        return self.comment_list

    def comment(self, repo, number, body, comment_id=None):
        self._maybe_fail("comment")
        self.writes.append(("comment", comment_id))


class ActionTest(unittest.TestCase):
    def run_action(self, gh, grades=None, mode="shadow", comment=False, env=ENV, ev=None, base_branches=None):
        first = FakeProvider(lambda u: grades or model_grades())
        with mock.patch.object(action.providers, "from_env", lambda e: _from_env(e, first)):
            code, result = action.run(ev or event(), mode, ".github/pr-risk-grade.toml", comment, "github-actions[bot]",
                                      gh, env=env, log=lambda m: None, base_branches=base_branches)
        return code, result

    def test_shadow_mode_only_labels_and_replaces_stale_risk_labels(self):
        gh = FakeGitHub(labels=["risk/data:high", "risk/verdict:human-review", "frontend"])
        code, result = self.run_action(gh, mode="shadow")
        self.assertEqual((code, result["verdict"]), (0, "approve"))
        self.assertEqual(sorted(gh.current), sorted(["frontend", "risk/architecture:low", "risk/security:low",
                                                     "risk/blast_radius:low", "risk/data:low", "risk/verdict:approve"]))
        self.assertFalse([w for w in gh.writes if w[0] in ("approve", "dismiss", "comment")])

    def test_approve_mode_approves_the_graded_head_once_and_grades_that_heads_diff(self):
        gh = FakeGitHub()
        self.run_action(gh, mode="approve")
        self.assertIn(("approve", HEAD), gh.writes)
        self.assertEqual(gh.diffs, [HEAD])
        gh = FakeGitHub(reviews=[{"id": 1, "state": "APPROVED", "login": "github-actions[bot]", "commit_id": HEAD}])
        self.run_action(gh, mode="approve")
        self.assertNotIn(("approve", HEAD), gh.writes)

    def test_approving_a_new_head_withdraws_approvals_of_older_ones(self):
        gh = FakeGitHub(reviews=[{"id": 1, "state": "APPROVED", "login": "github-actions[bot]", "commit_id": "old"}])
        self.run_action(gh, mode="approve")
        self.assertEqual([w for w in gh.writes if w[0] in ("approve", "dismiss")], [("approve", HEAD), ("dismiss", 1)])

    def test_a_pr_into_a_branch_outside_base_branches_is_labeled_but_not_approved(self):
        gh = FakeGitHub(base_branch="stage", reviews=[{"id": 1, "state": "APPROVED", "login": "github-actions[bot]", "commit_id": HEAD}])
        code, result = self.run_action(gh, mode="approve")
        self.assertEqual((code, result["verdict"]), (0, "approve"))
        self.assertIn("risk/verdict:approve", gh.current)
        self.assertEqual([w for w in gh.writes if w[0] in ("approve", "dismiss")], [("dismiss", 1)])
        gh = FakeGitHub(base_branch="stage")
        self.run_action(gh, mode="approve", base_branches=["main", "stage"])
        self.assertIn(("approve", HEAD), gh.writes)

    def test_an_approval_by_a_login_other_than_approver_login_is_withdrawn_and_fails_the_run(self):
        gh = FakeGitHub(approves_as="risk-grader[bot]")
        with self.assertRaises(GitHubError) as ctx:
            self.run_action(gh, mode="approve")
        self.assertIn("Set approver-login: risk-grader[bot]", str(ctx.exception))
        self.assertEqual([w for w in gh.writes if w[0] in ("approve", "dismiss")], [("approve", HEAD), ("dismiss", 99)])

    def test_a_failure_after_grading_still_withdraws_its_approvals(self):
        reviews = [{"id": 1, "state": "APPROVED", "login": "github-actions[bot]", "commit_id": HEAD}]
        gh = FakeGitHub(reviews=reviews, fail_on=("comment",))
        with self.assertRaises(GitHubError):
            self.run_action(gh, mode="approve", comment=True)
        self.assertIn(("dismiss", 1), gh.writes)

    def test_approve_mode_withdraws_its_own_approval_when_the_verdict_changes(self):
        reviews = [{"id": 1, "state": "APPROVED", "login": "github-actions[bot]", "commit_id": "old"},
                   {"id": 2, "state": "APPROVED", "login": "rev1", "commit_id": "old"}]
        gh = FakeGitHub(reviews=reviews)
        code, result = self.run_action(gh, model_grades(levels={"security": "high"}), mode="approve")
        self.assertEqual(result["verdict"], "human review")
        self.assertEqual([w for w in gh.writes if w[0] in ("approve", "dismiss")], [("dismiss", 1)])

    def test_a_pr_authored_by_the_approver_is_never_approved(self):
        gh = FakeGitHub()
        self.run_action(gh, mode="approve", ev=event(author="github-actions[bot]"))
        self.assertNotIn(("approve", HEAD), gh.writes)

    def test_a_path_rule_pr_gets_only_the_verdict_label_and_no_approval(self):
        gh = FakeGitHub(diff=support.fixture("agent_instructions.diff"))
        code, result = self.run_action(gh, mode="approve")
        self.assertEqual((result["outcome"], gh.current), ("person", ["risk/verdict:human-review"]))
        self.assertNotIn(("approve", HEAD), gh.writes)

    def test_nothing_is_written_when_the_head_moved_during_grading(self):
        gh = FakeGitHub(head_after="d" * 40, labels=["risk/data:high"])
        code, _ = self.run_action(gh, mode="approve", comment=True)
        self.assertEqual((code, gh.writes), (0, []))

    def test_config_and_rubric_come_from_the_base_commit(self):
        gh = FakeGitHub(files_at_base={".github/pr-risk-grade.toml": '[policy]\nauto_max = "low"\n'})
        code, result = self.run_action(gh, model_grades(levels={"data": "medium"}))
        self.assertEqual(result["verdict"], "human review")
        self.assertIn((".github/pr-risk-grade.toml", BASE), gh.reads)
        self.assertTrue(all(ref == BASE for _, ref in gh.reads))

    def test_a_pr_changing_the_config_goes_to_a_person(self):
        diff = ("diff --git a/config/grade.toml b/config/grade.toml\n--- a/config/grade.toml\n+++ b/config/grade.toml\n"
                "@@ -1 +1 @@\n-auto_max = \"medium\"\n+auto_max = \"critical\"\n")
        gh = FakeGitHub(diff=diff, files_at_base={"config/grade.toml": "[policy]\n"})
        first = FakeProvider(lambda u: model_grades())
        with mock.patch.object(action.providers, "from_env", lambda e: (first, None)):
            _, result = action.run(event(), "approve", "config/grade.toml", False, "github-actions[bot]", gh, env=ENV, log=lambda m: None)
        self.assertEqual(result["outcome"], "person")
        self.assertEqual(first.calls, [])

    def test_a_grading_failure_fails_the_job_clears_labels_and_withdraws_approval(self):
        reviews = [{"id": 1, "state": "APPROVED", "login": "github-actions[bot]", "commit_id": HEAD}]
        gh = FakeGitHub(labels=["risk/data:low", "risk/verdict:approve"], reviews=reviews)
        code, result = action.run(event(), "approve", ".github/pr-risk-grade.toml", False, "github-actions[bot]",
                                  gh, env={}, log=lambda m: None)
        self.assertEqual((code, result, gh.current), (1, None, []))
        self.assertIn(("dismiss", 1), gh.writes)

    def test_drafts_are_skipped(self):
        gh = FakeGitHub()
        code, result = self.run_action(gh, ev=event(draft=True))
        self.assertEqual((code, result, gh.writes), (0, None, []))

    def test_comment_mode_keeps_one_comment_and_outputs_are_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, summary = os.path.join(tmp, "out"), os.path.join(tmp, "summary")
            gh = FakeGitHub(comments=[{"id": 9, "login": "github-actions[bot]", "body": "old\n" + action.MARK},
                                      {"id": 10, "login": "rev1", "body": action.MARK}])
            self.run_action(gh, comment=True, env=ENV | {"GITHUB_OUTPUT": out, "GITHUB_STEP_SUMMARY": summary})
            self.assertIn(("comment", 9), gh.writes)
            self.assertIn("verdict=approve\n", pathlib.Path(out).read_text())
            self.assertIn("| Security | low |", pathlib.Path(summary).read_text())


def _from_env(env, first):
    if not env.get("RISK_GRADE_MODEL"):
        raise action.providers.ProviderError("RISK_GRADE_MODEL is not set")
    return first, None


class GitHubErrorTest(unittest.TestCase):
    def test_a_refused_approval_says_why_and_how_to_allow_it(self):
        body = '{"message":"Unprocessable Entity","errors":["GitHub Actions is not permitted to approve pull requests."],"status":"422"}'
        gh = GitHub(run=lambda args, stdin: (1, body, "gh: Unprocessable Entity (HTTP 422)\n"))
        with self.assertRaises(GitHubError) as ctx:
            gh.approve("example/shop", 7, HEAD, "ok")
        self.assertIn("not permitted to approve pull requests", str(ctx.exception))
        self.assertIn("Allow GitHub Actions to create and approve pull requests", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
