"""Tests for generate_package_json — the generated `check` is the lint job.

The instance README and the module procedure (`AGENTS.md`, "Evolving the
generators", step 4) both end with "npm run check; push on main". These tests
pin that this step is THE gate CI runs, so the friendly-named check can never
again be a strict subset of the job (it was: markdownlint + remark + health,
while ci-lint.sh also ran mdlint-obsidian, unique filenames, mermaid, LikeC4,
the raw/ immutability, size and page-size guards and the RIG audit — three
rounds of red `main` on the codeberg instance got through it):

  1. `check` runs exactly the scripts the lint workflow template runs.
  2. The lint template is the definition: a script added to it (or removed)
     turns `check` red until `check` follows.
  3. `lint`, `lint:fix`, `validate` and `health` remain as the individual tools.
"""

import json
import os
import re
import subprocess
import tempfile
import unittest


REPO = subprocess.run(
    ["git", "rev-parse", "--show-toplevel"],
    capture_output=True, text=True, check=True,
).stdout.strip()

LINT_TEMPLATE = os.path.join(REPO, ".github", "workflows", "lint.yml")
SCRIPT_STEP = re.compile(r"^\s*run: bash (\.llm-wiki/scripts/[a-z0-9-]+\.sh)\s*$", re.M)
CHECK_SCRIPT = re.compile(r"bash (\.llm-wiki/scripts/[a-z0-9-]+\.sh)")


def generate_scripts():
    """Run generate_package_json into a temp dir, return its `scripts` map."""
    with tempfile.TemporaryDirectory() as tmp:
        script = (
            f'source "{REPO}/scripts/lib/generate.sh"\n'
            'generate_package_json "$1" "Test"\n'
        )
        subprocess.run(
            ["bash", "-c", script, "generate", tmp],
            capture_output=True, text=True, check=True,
        )
        with open(os.path.join(tmp, "package.json")) as f:
            return json.load(f)["scripts"]


def lint_template_scripts():
    """The scripts the lint workflow template runs, in order (it is the definition)."""
    with open(LINT_TEMPLATE) as f:
        return SCRIPT_STEP.findall(f.read())


class GeneratePackageJsonTest(unittest.TestCase):
    def test_check_is_the_lint_workflows_job(self):
        """`check` names every script the lint template runs — exactly those, in order."""
        scripts = generate_scripts()
        self.assertEqual(CHECK_SCRIPT.findall(scripts["check"]), lint_template_scripts())

    def test_check_runs_the_scripts_in_order_and_stops_at_the_first_failure(self):
        scripts = generate_scripts()
        parts = [p.strip() for p in scripts["check"].split("&&")]
        self.assertGreaterEqual(len(parts), 2, "one script is not a gate chain")
        for part in parts:
            self.assertTrue(part.startswith("bash .llm-wiki/scripts/"), part)

    def test_individual_tools_remain(self):
        """The single-purpose scripts stay; `check` no longer hides behind them."""
        scripts = generate_scripts()
        for name in ("lint", "lint:fix", "validate", "health"):
            self.assertIn(name, scripts)
        for name in ("lint", "validate", "health"):
            self.assertNotIn(f"npm run {name}", scripts["check"])


if __name__ == "__main__":
    unittest.main()
