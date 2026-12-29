"""One gate, one implementation — and that implementation must be honest.

The divergence this guards: ci-lint.sh filtered std-internal-link, the pre-commit
hook did not, and the hook then rejected every commit touching wiki/. Two
false-greens found in review are pinned here as well: a stage failure that sets
a variable nobody checks, and a crashed tool read as "no findings".
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

STUB_TEMPLATE = """#!/bin/sh
cat <<'MDLINT_OUT'
{body}
MDLINT_OUT
exit {code}
"""


def _run_mdlint(*args, stdout=None, exit_code=0):
    """Run scripts/mdlint.sh against a stub `mdlint` that prints `stdout`
    (None = prints nothing) and exits `exit_code`."""
    script = ROOT / "scripts" / "mdlint.sh"
    tmp = Path(tempfile.mkdtemp())
    try:
        bindir = tmp / "bin"
        bindir.mkdir()
        wiki = tmp / "wiki"
        wiki.mkdir()
        body = "" if stdout is None else stdout
        (bindir / "mdlint").write_text(STUB_TEMPLATE.format(body=body, code=exit_code))
        (bindir / "mdlint").chmod(0o755)
        env = dict(os.environ, PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}")
        return subprocess.run(["bash", str(script), str(wiki), str(wiki)],
                              cwd=str(tmp), capture_output=True, text=True, env=env)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _stub_json(findings):
    return json.dumps(findings, indent=1)


class TestMdlintSingleGate(unittest.TestCase):
    def test_shared_script_owns_the_filter(self):
        script = ROOT / "scripts" / "mdlint.sh"
        self.assertTrue(script.is_file(), "scripts/mdlint.sh must exist")
        self.assertRegex(script.read_text(), r'FILTERED_RULES="std-internal-link"')

    def test_gate_definitions_name_the_rule_in_exactly_one_place(self):
        # Only files that can *constitute* a gate: scripts, the hook config,
        # generated workflows. Docs may discuss the rule; a gate definition
        # may not duplicate its list.
        bases = [ROOT / "scripts", ROOT / ".pre-commit-config.yaml", ROOT / ".forgejo"]
        hits = []
        for base in bases:
            files = [base] if base.is_file() else (
                [p for p in base.rglob("*") if p.is_file()] if base.is_dir() else [])
            for p in files:
                if "__pycache__" in p.parts or p.suffix == ".pyc":
                    continue
                if "std-internal-link" in p.read_text(errors="ignore"):
                    hits.append(p.relative_to(ROOT).as_posix())
        self.assertEqual(sorted(hits), ["scripts/mdlint.sh"], f"rule list found in: {hits}")

    def test_ci_lint_does_not_invoke_the_tool_directly(self):
        # Catches both shapes in history: a bare `mdlint wiki/ …` and the old
        # `MDLINT_OUT=$(mdlint wiki/ … || true)` assignment.
        text = (ROOT / "scripts" / "ci-lint.sh").read_text()
        # Only executable lines: stage headings like `echo "--- mdlint-obsidian
        # ---"` are labels, not invocations.
        body = "\n".join(l for l in text.splitlines()
                          if not l.lstrip().startswith("#") and 'echo "' not in l)
        body = re.sub(r"mdlint\.sh", "", body)
        self.assertIsNone(re.search(r"\bmdlint\b", body),
                          "ci-lint.sh must call scripts/mdlint.sh, never mdlint itself")

    def test_precommit_hook_calls_the_shared_step(self):
        text = (ROOT / ".pre-commit-config.yaml").read_text()
        m = re.search(r"id:\s*mdlint-obsidian(.*?)(?=\n\s*- id:|\Z)", text, re.S)
        self.assertIsNotNone(m, "the mdlint hook must stay declared")
        self.assertRegex(m.group(1), r"entry:\s*\.llm-wiki/scripts/mdlint\.sh")
        self.assertIsNone(re.search(r"entry:\s*mdlint\s", m.group(1)),
                          "the hook must not call mdlint directly")

    def test_every_stage_failure_variable_is_checked(self):
        # The class: `cmd || VAR=1` under `set -euo pipefail` does not abort,
        # so an unchecked flag turns a red stage green. Review found exactly
        # this (`FAILED=1` set, never read).
        text = (ROOT / "scripts" / "ci-lint.sh").read_text()
        # Any *FAIL*-ish flag, including a bare `FAILED=1` — the exact shape
        # review found (set, never read, so `||` swallowed the red stage).
        flags = set(re.findall(r"([A-Z][A-Z0-9_]*FAIL[A-Z0-9_]*)\s*=\s*1", text))
        self.assertTrue(flags, "expected stage flags to exist in ci-lint.sh")
        for flag in flags:
            self.assertIn(f'[ "${flag}" -eq 1 ]', text,
                          f"{flag} is set but never checked — a false green")

    def test_the_mdlint_stage_fails_the_pipeline(self):
        # Shape test: a stage failure must reach `exit 1`, not just print. Review
        # found the opposite — `|| { …; FAILED=1; }` swallows the red stage under
        # `set -euo pipefail`, so the job stayed green with only an annotation.
        text = (ROOT / "scripts" / "ci-lint.sh").read_text()
        self.assertIn('bash "$SCRIPT_DIR/mdlint.sh"', text,
                      "the mdlint stage must run the shared script")
        # The gate runs in the parallel group: its exit status is read per pid
        # (a bare `wait` reports only the last job of the group).
        call = re.search(r'wait "\$MDLINT_PID" \|\| (\w+)=1', text)
        self.assertIsNotNone(call, "the mdlint stage must capture its failure in a flag")
        flag = "$" + call.group(1)
        guard = re.compile(r'if \[ "' + re.escape(flag) + r'" -eq 1 \]; then[\s\S]*?\bexit 1\b')
        self.assertIsNotNone(guard.search(text),
                            "the mdlint stage must exit non-zero when its flag is set")

    def test_tool_crash_is_not_read_as_no_findings(self):
        # A clean mdlint prints `[]`; empty stdout means the tool died.
        r = _run_mdlint(stdout=None, exit_code=2)
        self.assertEqual(r.returncode, 1, f"stdout={r.stdout!r} stderr={r.stderr!r}")
        self.assertIn("not a clean verdict", r.stderr)

    def test_empty_output_with_zero_exit_still_fails(self):
        r = _run_mdlint(stdout=None, exit_code=0)
        self.assertEqual(r.returncode, 1, repr(r.stderr))
        self.assertIn("cannot decide", r.stderr)

    def test_clean_verdict_is_a_parsed_empty_list(self):
        r = _run_mdlint(stdout="[]", exit_code=1)  # findings-free but non-zero exit
        self.assertEqual(r.returncode, 0, repr(r.stdout))
        self.assertIn("clean", r.stdout)

    def test_filtered_findings_pass_and_say_so(self):
        r = _run_mdlint(stdout=_stub_json([
            {"file": "wiki/a.md", "line": 3, "rule": "std-internal-link",
             "message": "use [[wikilink]] instead"}]), exit_code=1)
        self.assertEqual(r.returncode, 0, repr(r.stdout) + repr(r.stderr))
        self.assertIn("1 finding(s) filtered", r.stdout)

    def test_unfiltered_findings_fail_with_a_locus(self):
        r = _run_mdlint(stdout=_stub_json([
            {"file": "wiki/a.md", "line": 9, "rule": "bad-frontmatter",
             "message": "missing title"}]), exit_code=1)
        self.assertEqual(r.returncode, 1, repr(r.stdout))
        self.assertIn("wiki/a.md:9", r.stdout)
        self.assertIn("bad-frontmatter", r.stdout)

    def test_unparseable_output_fails(self):
        r = _run_mdlint(stdout="not json at all", exit_code=0)
        self.assertEqual(r.returncode, 1, repr(r.stdout))
        self.assertIn("not parseable JSON", r.stdout + r.stderr)

    def test_missing_tool_is_a_loud_failure(self):
        # A hook env without mdlint must not read as "clean".
        script = ROOT / "scripts" / "mdlint.sh"
        tmp = Path(tempfile.mkdtemp())
        try:
            wiki = tmp / "wiki"
            wiki.mkdir()
            # PATH without any dir that could hold mdlint; the guard runs
            # before mktemp/python3, so a bare system PATH is enough.
            env = dict(os.environ, PATH="/usr/bin")
            r = subprocess.run(["bash", str(script), str(wiki), str(wiki)],
                               cwd=str(tmp), capture_output=True, text=True, env=env)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(r.returncode, 1, repr(r.stdout))
        self.assertIn("not on PATH", r.stderr)


if __name__ == "__main__":
    unittest.main()
