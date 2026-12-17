import os
import pathlib
import tempfile
import unittest
from unittest import mock

import support
from support import FakeProvider, model_grades, pr_from_diff
from pr_risk_grade import action

REPO = "example/shop"
HEAD, BASE = "c" * 40, "b" * 40
EXPORT = support.fixture("export_endpoint.diff")
ENV = {"ANTHROPIC_API_KEY": "k", "RISK_GRADE_MODEL": "m1"}


def event(draft=False):
    return {"repository": {"full_name": REPO},
            "pull_request": {"number": 7, "state": "open", "draft": draft, "head": {"sha": HEAD}, "base": {"sha": BASE}}}


class FakeGitHub:
    def __init__(self, diff=EXPORT, files_at_base=None, labels=(), head_after=HEAD):
        self.pr_data = pr_from_diff(7, "Add invoice export endpoint", diff, head=HEAD)
        self.diff_text, self.files_at_base = diff, files_at_base or {}
        self.current = list(labels)
        self.head_after = head_after
        self.writes, self.reads, self.diffs = [], [], []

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
        self.writes.append(("add", tuple(names)))
        self.current += names

    def remove_label(self, repo, number, name):
        self.writes.append(("remove", name))
        self.current.remove(name)


def _from_env(env, first):
    if not env.get("RISK_GRADE_MODEL"):
        raise action.providers.ProviderError("RISK_GRADE_MODEL is not set")
    return first, None


class ActionTest(unittest.TestCase):
    def run_action(self, gh, grades=None, env=ENV, ev=None, config_path=".github/pr-risk-grade.toml"):
        first = FakeProvider(lambda u: grades or model_grades())
        with mock.patch.object(action.providers, "from_env", lambda e: _from_env(e, first)):
            code, result = action.run(ev or event(), config_path, gh, env=env, log=lambda m: None)
        return code, result, first

    def test_labels_replace_stale_risk_labels_and_leave_others(self):
        gh = FakeGitHub(labels=["risk/data:high", "risk/verdict:human-review", "frontend"])
        code, result, _ = self.run_action(gh)
        self.assertEqual((code, result["verdict"]), (0, "approve"))
        self.assertEqual(sorted(gh.current), sorted(["frontend", "risk/architecture:low", "risk/security:low",
                                                     "risk/blast_radius:low", "risk/data:low", "risk/verdict:approve"]))
        self.assertEqual(gh.diffs, [HEAD])

    def test_a_path_rule_pr_gets_only_the_verdict_label(self):
        gh = FakeGitHub(diff=support.fixture("agent_instructions.diff"))
        code, result, first = self.run_action(gh)
        self.assertEqual((result["outcome"], gh.current, first.calls), ("person", ["risk/verdict:human-review"], []))

    def test_nothing_is_written_when_the_head_moved_during_grading(self):
        gh = FakeGitHub(head_after="d" * 40, labels=["risk/data:high"])
        code, _, _ = self.run_action(gh)
        self.assertEqual((code, gh.writes), (0, []))

    def test_config_and_rubric_come_from_the_base_commit(self):
        gh = FakeGitHub(files_at_base={".github/pr-risk-grade.toml": '[policy]\nauto_max = "low"\n'})
        code, result, _ = self.run_action(gh, model_grades(levels={"data": "medium"}))
        self.assertEqual(result["verdict"], "human review")
        self.assertTrue(gh.reads and all(ref == BASE for _, ref in gh.reads))

    def test_a_config_path_missing_at_the_base_fails_instead_of_falling_back_to_defaults(self):
        gh = FakeGitHub(labels=["risk/verdict:approve"])
        code, result, _ = self.run_action(gh, config_path="config/grade.toml")
        self.assertEqual((code, result, gh.current), (1, None, []))

    def test_a_pr_changing_the_config_goes_to_a_person(self):
        diff = ("diff --git a/config/grade.toml b/config/grade.toml\n--- a/config/grade.toml\n+++ b/config/grade.toml\n"
                "@@ -1 +1 @@\n-auto_max = \"medium\"\n+auto_max = \"critical\"\n")
        gh = FakeGitHub(diff=diff, files_at_base={"config/grade.toml": "[policy]\n"})
        _, result, first = self.run_action(gh, config_path="config/grade.toml")
        self.assertEqual((result["outcome"], first.calls), ("person", []))

    def test_a_grading_failure_fails_the_job_and_clears_labels(self):
        gh = FakeGitHub(labels=["risk/data:low", "risk/verdict:approve"])
        code, result, _ = self.run_action(gh, env={})
        self.assertEqual((code, result, gh.current), (1, None, []))

    def test_drafts_are_skipped(self):
        gh = FakeGitHub()
        code, result, _ = self.run_action(gh, ev=event(draft=True))
        self.assertEqual((code, result, gh.writes), (0, None, []))

    def test_outputs_and_job_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, summary = os.path.join(tmp, "out"), os.path.join(tmp, "summary")
            self.run_action(FakeGitHub(), env=ENV | {"GITHUB_OUTPUT": out, "GITHUB_STEP_SUMMARY": summary})
            outputs = pathlib.Path(out).read_text()
            self.assertIn("verdict=approve\n", outputs)
            self.assertIn(f"head={HEAD}\n", outputs)
            self.assertIn("| Security | low |", pathlib.Path(summary).read_text())


if __name__ == "__main__":
    unittest.main()
