"""One gate, one implementation: the mdlint step must not be re-inlined.

The divergence this guards: ci-lint.sh filtered std-internal-link, the pre-commit
hook did not, and the hook then rejected every commit touching wiki/.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TestMdlintSingleGate(unittest.TestCase):
    def test_shared_script_exists_and_owns_the_filter(self):
        script = ROOT / "scripts" / "mdlint.sh"
        self.assertTrue(script.is_file(), "scripts/mdlint.sh must exist")
        text = script.read_text()
        self.assertRegex(text, r'FILTERED_RULES="std-internal-link"')

    def test_filter_rule_applies_in_exactly_one_gate_definition(self):
        # A second copy of the rule list is how the two gates diverged. Tests
        # and caches may name the rule; a gate definition may not.
        hits = [
            p.relative_to(ROOT).as_posix()
            for p in ROOT.rglob("*")
            if p.is_file()
            and ".git" not in p.parts
            and "tests" not in p.parts
            and "__pycache__" not in p.parts
            and p.suffix not in (".pyc", ".py")
            and "std-internal-link" in p.read_text(errors="ignore")
        ]
        self.assertEqual(hits, ["scripts/mdlint.sh"], f"rule list found in: {hits}")

    def test_ci_lint_calls_the_shared_step(self):
        text = (ROOT / "scripts" / "ci-lint.sh").read_text()
        self.assertIn('bash "$SCRIPT_DIR/mdlint.sh"', text)
        # No inline invocation of the tool in CI.
        self.assertIsNone(
            re.search(r"^\s*mdlint\s", text, re.MULTILINE),
            "ci-lint.sh must not call mdlint directly",
        )

    def test_precommit_hook_calls_the_shared_step(self):
        text = (ROOT / ".pre-commit-config.yaml").read_text()
        m = re.search(r"id:\s*mdlint-obsidian(.*?)(?=\n\s*- id:|\Z)", text, re.S)
        self.assertIsNotNone(m, "the mdlint hook must stay declared")
        block = m.group(1)
        self.assertRegex(block, r"entry:\s*\.llm-wiki/scripts/mdlint\.sh")
        self.assertIsNone(
            re.search(r"entry:\s*mdlint\s", block),
            "the hook must not call mdlint directly",
        )

    def test_the_two_gates_name_the_same_file(self):
        ci = (ROOT / "scripts" / "ci-lint.sh").read_text()
        hook = (ROOT / ".pre-commit-config.yaml").read_text()
        self.assertIn("mdlint.sh", ci)
        self.assertIn("mdlint.sh", hook)


if __name__ == "__main__":
    unittest.main()
