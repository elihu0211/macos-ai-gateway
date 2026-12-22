"""The checks before a commit are the checks of the `lint` job: one set of tools and versions, said twice."""
import pathlib
import unittest
from typing import Any, cast

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]


def hooks() -> dict[str, dict[str, Any]]:
    config = cast("dict[str, Any]", yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")))
    return {hook["id"]: hook for repo in config["repos"] for hook in repo["hooks"]}


class Hooks(unittest.TestCase):
    def test_a_commit_runs_the_tools_and_versions_of_the_lint_job(self):
        workflow = " ".join((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8").split())
        found = hooks()
        for name in ("ruff", "shellcheck", "actionlint"):
            self.assertIn(found[name]["entry"], workflow, f"{name} in .pre-commit-config.yaml is not what ci.yml runs")

    def test_a_push_runs_the_tests_and_a_commit_the_type_check(self):
        found = hooks()
        self.assertEqual(found["tests"]["entry"], "scripts/test.sh")
        self.assertEqual(found["tests"]["stages"], ["pre-push"])
        self.assertEqual(found["pyright"]["entry"], "scripts/typecheck.sh")
        for script in ("scripts/test.sh", "scripts/typecheck.sh"):
            self.assertTrue((ROOT / script).stat().st_mode & 0o111, f"{script} cannot be run")

    def test_the_test_script_runs_the_type_check(self):
        self.assertIn("scripts/typecheck.sh", (ROOT / "scripts" / "test.sh").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
