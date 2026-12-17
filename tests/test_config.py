import unittest

import support  # noqa: F401
from pr_risk_grade import config, rubric
from pr_risk_grade.policy import LEVELS


def rule_for(cfg, path):
    hits = cfg.always_human_hits([{"path": path}])
    return hits[0][0] if hits else None


class PathRuleTest(unittest.TestCase):
    cfg = config.load()

    def test_default_rules_send_risky_paths_to_a_person(self):
        cases = {
            "app/db/migrations/0042_add_invoice_currency.py": "database migration",
            "backend/alembic/versions/abc123_docs.py": "database migration",
            "db/migrate/20260101_add_orders.rb": "database migration",
            ".github/workflows/ci.yml": "CI and repository settings",
            "services/api/deploy/prod/task.json": "infrastructure or deploy file",
            "infrastructure/network.py": "infrastructure or deploy file",
            "services/api/Dockerfile.prod": "infrastructure or deploy file",
            "envs/prod/main.tf": "infrastructure or deploy file",
            "docker-compose.override.yml": "infrastructure or deploy file",
            "CLAUDE.md": "agent or tooling instruction file",
            "services/api/AGENTS.md": "agent or tooling instruction file",
            ".agents/skills/review/SKILL.md": "agent or tooling instruction file",
            "tools/skills/release/SKILL.md": "agent or tooling instruction file",
            ".claude/settings.json": "agent or tooling instruction file",
            ".github/pr-risk-grade.toml": "CI and repository settings",
            # Case doesn't matter: macOS and Windows checkouts treat these as the same file.
            "docs/claude.md": "agent or tooling instruction file",
            "src/Data/Migrations/20260101_Init.cs": "database migration",
            # A symlink or submodule at the directory's own path replaces what it holds.
            ".claude": "agent or tooling instruction file",
            "CODEOWNERS": "CI and repository settings",
            "envs/prod/main.tf.json": "infrastructure or deploy file",
        }
        for path, rule in cases.items():
            with self.subTest(path=path):
                self.assertEqual(rule_for(self.cfg, path), rule)

    def test_lookalike_paths_are_graded(self):
        for path in ["app/deploy_utils.py", "docs/migrations.md", "app/infrastructure_status.py",
                     "web/src/Dockerfile-viewer.vue.bak/x.ts", "README.md", "docs/claude-notes.md"]:
            with self.subTest(path=path):
                self.assertIsNone(rule_for(self.cfg, path))

    def test_anchored_patterns_match_from_the_root_and_double_star_spans_directories(self):
        self.assertTrue(config.path_matches("config/ci/gates.yaml", "config/**/*.yaml"))
        self.assertTrue(config.path_matches("config/gates.yaml", "config/**/*.yaml"))
        self.assertFalse(config.path_matches("app/config/gates.yaml", "config/**/*.yaml"))
        self.assertTrue(config.path_matches("app/payments/stripe.py", "app/payments/*"))
        self.assertFalse(config.path_matches("app/payments/v2/stripe.py", "app/payments/*"))

    def test_the_config_file_and_custom_rubric_always_go_to_a_person(self):
        cfg = config.load('[policy]\nrubric = "config/rubric.md"\n', "config/pr-risk-grade.toml",
                          rubric_loader=lambda p: rubric_text())
        self.assertEqual(rule_for(cfg, "config/pr-risk-grade.toml"), config.SELF_RULE)
        self.assertEqual(rule_for(cfg, "config/rubric.md"), config.SELF_RULE)
        self.assertIsNone(rule_for(cfg, "other/pr-risk-grade.toml"))

    def test_user_rules_add_to_the_defaults_and_unset_keys_keep_theirs(self):
        cfg = config.load('[[always_human]]\nname = "payments"\npatterns = ["app/payments/**"]\n[policy]\nauto_max = "low"\n')
        self.assertEqual(rule_for(cfg, "app/payments/refund.py"), "payments")
        self.assertEqual(rule_for(cfg, "CLAUDE.md"), "agent or tooling instruction file")
        self.assertEqual((cfg.auto_max, cfg.conversation_at, cfg.escalate_at), ("low", "critical", 0.15))

    def test_a_rule_named_like_a_default_replaces_it_and_empty_patterns_turn_it_off(self):
        cfg = config.load('[[always_human]]\nname = "infrastructure or deploy file"\npatterns = ["ops/"]\n'
                          '[[always_human]]\nname = "database migration"\npatterns = []\n')
        self.assertEqual(rule_for(cfg, "ops/run.sh"), "infrastructure or deploy file")
        self.assertIsNone(rule_for(cfg, "deploy/prod/task.json"))
        self.assertIsNone(rule_for(cfg, "db/migrate/1_init.rb"))
        self.assertEqual(rule_for(cfg, ".github/workflows/ci.yml"), "CI and repository settings")

    def test_sizing_skips_lockfiles_and_generated_code(self):
        cfg = self.cfg
        self.assertFalse(cfg.counted("uv.lock"))
        self.assertFalse(cfg.counted("web/src/__generated__/schema.ts"))
        self.assertFalse(cfg.counted("api/types.generated.go"))
        self.assertTrue(cfg.counted("app/api/export.py"))


class ConfigErrorTest(unittest.TestCase):
    def test_mistakes_are_reported_not_ignored(self):
        bad = [
            "[policy]\nauto_maximum = 'medium'\n",          # typo in a key
            "[polcy]\nauto_max = 'medium'\n",               # typo in a section
            "[policy]\nauto_max = 'severe'\n",              # not a level
            "[policy]\nceilings = { speed = 'low' }\n",     # not a dimension
            "[policy]\nescalate_at = 15\n",                 # a percentage, not a probability
            "[policy]\nmax_diff_chars = '400k'\n",          # wrong type
            "[[always_human]]\nname = 'x'\npatterns = []\nextra = 1\n",
            "[[always_human]]\nname = 'x'\npatterns = ['']\n",
            "not toml = = =",
        ]
        for text in bad:
            with self.subTest(text=text), self.assertRaises(config.ConfigError):
                config.load(text)

    def test_a_rubric_named_but_unreadable_fails(self):
        with self.assertRaises(config.ConfigError):
            config.load('[policy]\nrubric = "x.md"\n')


def rubric_text():
    return config.builtin_rubric()


class RubricTest(unittest.TestCase):
    def test_every_dimension_has_four_levels_in_the_built_in_rubric(self):
        r = rubric.parse(rubric_text())
        self.assertEqual(sorted(r["dims"]), sorted(["architecture", "security", "blast_radius", "data"]))
        for d in r["dims"].values():
            self.assertEqual(list(d["levels"]), LEVELS)
            self.assertTrue(all(d["levels"].values()))
        self.assertIsNotNone(r["sync"])

    def test_a_rubric_missing_a_level_fails(self):
        broken = rubric_text().replace("- critical: changes tenant isolation", "- severe: changes tenant isolation")
        with self.assertRaises(rubric.RubricError):
            rubric.instructions(broken, "example/shop")

    def test_the_preamble_names_the_repository_and_what_it_is(self):
        text = rubric.instructions(rubric_text(), "example/shop", "a web shop for garden tools")
        self.assertTrue(text.startswith("You score one pull request in example/shop, a web shop for garden tools."))
        self.assertTrue(rubric.instructions(rubric_text(), "example/shop").startswith("You score one pull request in example/shop."))
        self.assertIn("`p`", text)

    def test_a_custom_rubric_without_a_branch_sync_section_gets_one(self):
        custom = rubric_text().split("## Branch syncs")[0]
        self.assertIn("## Branch syncs", rubric.instructions(custom, "example/shop"))

    def test_a_rubric_that_doesnt_name_the_repository_fails(self):
        with self.assertRaises(rubric.RubricError):
            rubric.instructions(rubric_text().replace("{repo}", "this repository"), "example/shop")


if __name__ == "__main__":
    unittest.main()
