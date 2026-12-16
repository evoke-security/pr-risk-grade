import json
import unittest

import support
from pr_risk_grade import config, policy
from pr_risk_grade.grade import decide_manual

CFG = config.load()


def outcome(**kw):
    return policy.decide(policy.parse_grades(support.model_grades(**kw), with_p=True), CFG)


class PolicyTest(unittest.TestCase):
    def test_all_low_auto_approves(self):
        self.assertEqual(outcome(), ("auto", None))

    def test_medium_everywhere_still_auto_approves(self):
        self.assertEqual(outcome(levels={d: "medium" for d in policy.DIMENSION_IDS}), ("auto", None))

    def test_weight_on_high_escalates_a_would_be_approval(self):
        # The grader picks low but puts 19% on high + critical for blast radius.
        self.assertEqual(outcome(p={"blast_radius": (0.42, 0.39, 0.16, 0.03)}), ("escalate", "doubt"))

    def test_weight_under_the_threshold_still_auto_approves(self):
        self.assertEqual(outcome(p={"security": (0.6, 0.3, 0.1, 0.0)}), ("auto", None))

    def test_high_goes_to_review_and_critical_to_a_conversation(self):
        self.assertEqual(outcome(levels={"data": "high"}), ("review", None))
        self.assertEqual(outcome(levels={"security": "critical", "data": "high"}), ("conversation", None))

    def test_a_branch_sync_goes_to_review_even_when_low(self):
        self.assertEqual(outcome(sync=True), ("review", None))

    def test_a_per_dimension_ceiling_tightens_one_dimension(self):
        cfg = config.load('[policy]\nceilings = { data = "low" }\n')
        score = policy.parse_grades(support.model_grades(levels={"data": "medium", "security": "medium"}), with_p=True)
        self.assertEqual(policy.decide(score, cfg), ("review", None))
        # Doubt is measured above each dimension's own ceiling: 10% on medium data is doubt at a low ceiling.
        score = policy.parse_grades(support.model_grades(p={"data": (0.85, 0.15, 0.0, 0.0)}), with_p=True)
        self.assertEqual(policy.decide(score, cfg), ("escalate", "doubt"))
        self.assertEqual(policy.decide(score, CFG), ("auto", None))

    def test_probabilities_are_normalized(self):
        score = policy.parse_grades(support.model_grades(p={"data": (40, 40, 15, 5)}), with_p=True)
        self.assertAlmostEqual(sum(score["dims"]["data"]["p"].values()), 1.0)
        self.assertEqual(policy.decide(score, CFG), ("escalate", "doubt"))

    def test_grades_missing_a_dimension_or_probabilities_are_rejected(self):
        g = support.model_grades()
        del g["dimensions"]["security"]
        self.assertIsNone(policy.parse_grades(g, with_p=True))
        g = support.model_grades()
        g["dimensions"]["data"]["p"] = {"low": 1.0}
        self.assertIsNone(policy.parse_grades(g, with_p=True))
        g = support.model_grades()
        g["dimensions"]["data"]["p"] = {lvl: 0 for lvl in policy.LEVELS}
        self.assertIsNone(policy.parse_grades(g, with_p=True))
        g = support.model_grades()
        g["dimensions"]["data"]["level"] = "severe"
        self.assertIsNone(policy.parse_grades(g, with_p=True))

    def test_dimensions_sent_as_a_json_string_are_decoded(self):
        g = support.model_grades(levels={"security": "high"})
        as_string = {**g, "dimensions": json.dumps(g["dimensions"])}
        self.assertEqual(policy.parse_grades(as_string, with_p=True), policy.parse_grades(g, with_p=True))
        self.assertIsNone(policy.parse_grades({**g, "dimensions": "{not json"}, with_p=True))


class DecideManualTest(unittest.TestCase):
    def grades(self, **levels):
        return {"dimensions": {d: {"level": levels.get(d, "low"), "why": "x"} for d in policy.DIMENSION_IDS}, "sync": False}

    def test_manual_grades_decide_without_escalating(self):
        out = decide_manual(self.grades(blast_radius="critical"), CFG)
        self.assertEqual((out["outcome"], out["verdict"], out["grader"]), ("conversation", "conversation", "manual"))
        self.assertIn("risk/blast_radius:critical", out["labels"])
        self.assertIn("risk/verdict:conversation", out["labels"])
        self.assertEqual(decide_manual(self.grades(security="medium"), CFG)["verdict"], "approve")

    def test_malformed_manual_grades_fail(self):
        for bad in (None, json.loads('{"dimensions": {"architecture": {"level": "low"}}}'), self.grades(data="severe")):
            with self.assertRaises(ValueError):
                decide_manual(bad, CFG)


if __name__ == "__main__":
    unittest.main()
