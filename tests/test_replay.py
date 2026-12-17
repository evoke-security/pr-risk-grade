import copy
import json
import re
import unittest

import support
from support import FakeProvider, model_grades
from pr_risk_grade import config, replay
from pr_risk_grade.grade import Grader

REPO = "example/shop"
NODES = json.loads(support.fixture("replay_prs.json"))
NOW = replay.ts("2026-03-01T00:00:00Z")
START = NOW - 30 * replay.DAY
LEVELS = {101: {}, 102: {"security": "high"}, 103: {}, 105: {"security": "critical"}, 106: {},
          107: {"architecture": "high"}, 108: {"data": "high"}}


class FakeGitHub:
    """Serves the fixture's PRs to replay's searches, three per page."""

    def __init__(self):
        self.queries = []

    def graphql(self, query, q, cursor=None):
        self.queries.append(q)
        kind, a, b = re.search(r"(merged|created):(\S+)\.\.(\S+)", q).groups()
        key = "mergedAt" if kind == "merged" else "createdAt"
        hits = [n for n in NODES if n[key] and replay.ts(a) <= replay.ts(n[key]) <= replay.ts(b)]
        at = int(cursor or 0)
        return {"search": {"issueCount": len(hits), "nodes": copy.deepcopy(hits[at:at + 3]),
                           "pageInfo": {"hasNextPage": at + 3 < len(hits), "endCursor": str(at + 3)}}}

    def diff(self, repo, number):
        return f"diff --git a/app/x.py b/app/x.py\n+change for #{number}\n"

    def files(self, repo, number):
        return files_of(number)


def files_of(number):
    node = next(n for n in NODES if n["number"] == number)
    return [{"path": f["path"], "previous": None, "additions": f["additions"], "deletions": f["deletions"]}
            for f in node["files"]["nodes"]]


def answer(user):
    n = int(re.search(r"example/shop#(\d+)", user)[1])
    return model_grades(levels=LEVELS[n])


def run_replay(now=NOW):
    cfg = config.load()
    gh = FakeGitHub()
    merged, known = replay.fetch(gh, REPO, START, now, set())
    provider = FakeProvider(answer)
    replay.grade_all(gh, Grader(cfg, REPO, provider), REPO, merged, jobs=3, cache_dir=None, log=lambda m: None)
    return replay.summarize(merged, known, cfg, now), merged, provider, gh


class NormalizeTest(unittest.TestCase):
    def node(self, n):
        return replay.normalize(next(x for x in NODES if x["number"] == n), REPO, set())

    def test_reverts_and_references(self):
        self.assertEqual(self.node(111)["reverts"], 103)
        self.assertEqual(self.node(110)["refs"], {101})
        self.assertEqual(self.node(112)["refs"], {106})  # a /pull/N link counts as a reference

    def test_what_counts_as_a_fix(self):
        self.assertTrue(self.node(110)["fix"])        # fix: title
        self.assertTrue(self.node(111)["fix"])        # Revert title
        self.assertTrue(self.node(115)["fix"])        # a fix(...) commit, ignoring the merge commit
        self.assertFalse(self.node(114)["fix"])       # docs: title naming a PR

    def test_only_people_other_than_the_author_count_as_reviewers(self):
        self.assertEqual((self.node(101)["reviewed"], self.node(101)["found"]), (True, False))
        self.assertEqual((self.node(102)["reviewed"], self.node(102)["found"]), (True, True))   # changes requested
        self.assertEqual(self.node(103)["reviewed"], False)                                     # the author's own review
        self.assertEqual((self.node(106)["reviewed"], self.node(106)["found"]), (True, False))  # a bot's findings don't count
        self.assertEqual(self.node(107)["found"], True)                                         # a person's inline thread
        machine = replay.normalize(next(x for x in NODES if x["number"] == 107), REPO, {"rev1"})
        self.assertEqual(machine["found"], False)

    def test_size_skips_lockfiles(self):
        self.assertEqual(replay.size(dict(self.node(101), files=files_of(101)), config.load()), 120)


class FollowUpTest(unittest.TestCase):
    def test_a_fix_counts_only_after_the_merge_and_within_the_window(self):
        prs = [replay.normalize(n, REPO, set()) for n in NODES]
        fixes = replay.follow_ups(prs, 14)
        self.assertEqual(fixes, {101: [110], 105: [115], 108: [113]})
        self.assertNotIn(106, fixes)               # #112 came 18 days after the merge
        self.assertIn(106, replay.follow_ups(prs, 30))


class ReplayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s, cls.merged, cls.provider, cls.gh = run_replay()

    def test_only_merged_prs_are_graded_and_path_rules_skip_the_model(self):
        self.assertEqual([p["number"] for p in self.merged], [101, 102, 103, 104, 105, 106, 107, 108])
        self.assertEqual(len(self.provider.calls), 7)
        self.assertEqual(self.s["counts"], {"auto": 3, "review": 3, "conversation": 1, "escalate": 0, "person": 1, "error": 0})

    def test_searches_cover_the_window_in_chunks_for_merged_and_created_prs(self):
        kinds = [re.search(r"(merged|created):", q)[1] for q in self.gh.queries]
        self.assertIn("merged", kinds)
        self.assertIn("created", kinds)
        self.assertTrue(all(f"repo:{REPO} is:pr" in q for q in self.gh.queries))

    def test_outcomes_of_would_approve_prs_against_same_size_human_reviewed_prs(self):
        f, r, fl = self.s["follow_up"], self.s["reverted"], self.s["flagged"]
        self.assertEqual((f["n"], f["of"], f["people_n"], f["people_of"]), (1, 3, 2, 4))
        self.assertAlmostEqual(f["expected"], 2 / 3)
        self.assertEqual((r["n"], r["of"], r["expected"]), (1, 3, 0.0))
        self.assertEqual((fl["n"], fl["of"], fl["people_n"], fl["people_of"]), (0, 2, 2, 4))
        self.assertAlmostEqual(fl["expected"], 0.5)

    def test_the_report_is_a_markdown_table(self):
        text = replay.report(self.s, REPO, 30, START, NOW, config.load(), "fake:m1", None)
        self.assertIn("| Approve | 3 | 38% |", text)
        self.assertIn("| Always to a person (path rules, not graded) | 1 | 12% |", text)
        self.assertIn("| Reverted | 1 of 3 merged (33%) | 0% | 0 of 4 (0%) |", text)
        self.assertIn("| Follow-up fix within 14 days | 1 of 3 merged (33%) | 67% | 2 of 4 (50%) |", text)
        self.assertIn("| Reviewer flagged something | 0 of 2 reviewed (0%) | 50% | 2 of 4 (50%) |", text)
        self.assertIn("- #101 Add invoice export endpoint (120 lines): follow-up #110", text)
        self.assertIn("- #103 Add retry to webhook sender (40 lines): reverted", text)
        self.assertIn("- #105 Scope reports to the tenant: architecture low, security critical", text)
        self.assertNotIn("still open", text)

    def test_recent_merges_are_flagged_as_having_an_open_follow_up_window(self):
        s, *_ = run_replay(now=replay.ts("2026-02-20T00:00:00Z"))
        self.assertEqual(s["open_window"], 1)

    def test_grading_errors_are_reported_not_hidden(self):
        cfg = config.load()
        gh = FakeGitHub()
        merged, known = replay.fetch(gh, REPO, START, NOW, set())
        from pr_risk_grade.providers import ProviderError
        broken = FakeProvider(lambda u: ProviderError("HTTP 401"))
        replay.grade_all(gh, Grader(cfg, REPO, broken), REPO, merged, 2, None, log=lambda m: None)
        s = replay.summarize(merged, known, cfg, NOW)
        self.assertEqual((s["counts"]["error"], s["counts"]["person"]), (7, 1))
        self.assertIn("HTTP 401", replay.report(s, REPO, 30, START, NOW, cfg, "fake:m1", None))


if __name__ == "__main__":
    unittest.main()
