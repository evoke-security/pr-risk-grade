import unittest

import support  # noqa: F401
from pr_risk_grade import config
from pr_risk_grade.diffs import change_from_diff
from pr_risk_grade.grade import Grader

DIFF = """\
diff --git a/app/api.py b/app/api.py
index 1111111..2222222 100644
--- a/app/api.py
+++ b/app/api.py
@@ -1,3 +1,3 @@
 import os
--- a/comment that looks like a header
+++ b/same
-old = 1
+new = 2
diff --git a/.github/workflows/codeql.yml b/docs/codeql.yml.txt
similarity index 100%
rename from .github/workflows/codeql.yml
rename to docs/codeql.yml.txt
diff --git a/docs/new.md b/docs/new.md
new file mode 100644
index 0000000..3333333
--- /dev/null
+++ b/docs/new.md
@@ -0,0 +1 @@
+hello
diff --git a/old.txt b/old.txt
deleted file mode 100644
index 4444444..0000000
--- a/old.txt
+++ /dev/null
@@ -1 +0,0 @@
-bye
diff --git a/img/logo.png b/img/logo.png
index 5555555..6666666 100644
Binary files a/img/logo.png and b/img/logo.png differ
diff --git "a/docs/caf\\303\\251\\tmenu.md" "b/docs/caf\\303\\251\\tmenu.md"
index 7777777..8888888 100644
--- "a/docs/caf\\303\\251\\tmenu.md"
+++ "b/docs/caf\\303\\251\\tmenu.md"
@@ -1 +1 @@
-a
+b
"""


class ChangeFromDiffTest(unittest.TestCase):
    def test_paths_renames_and_line_counts(self):
        change = change_from_diff(DIFF, "Tidy up")
        self.assertEqual([(f["path"], f["previous"], f["additions"], f["deletions"]) for f in change["files"]], [
            ("app/api.py", None, 2, 2),  # hunk lines that look like ---/+++ headers still count
            ("docs/codeql.yml.txt", ".github/workflows/codeql.yml", 0, 0),
            ("docs/new.md", None, 1, 0),
            ("old.txt", None, 0, 1),
            ("img/logo.png", None, 0, 0),
            ("docs/café\tmenu.md", None, 1, 1),
        ])
        self.assertEqual((change["changedFiles"], change["additions"], change["deletions"], change["title"]), (6, 4, 4, "Tidy up"))

    def test_a_plain_git_diff_gets_the_same_path_rules_as_a_pull_request(self):
        def never(*_):
            raise AssertionError("the grader was called")
        out = Grader(config.load(), "acme/api", support.FakeProvider(never)).grade(change_from_diff(DIFF), never)
        self.assertEqual(out["outcome"], "person")
        self.assertIn("CI and repository settings", out["reason"])


if __name__ == "__main__":
    unittest.main()
