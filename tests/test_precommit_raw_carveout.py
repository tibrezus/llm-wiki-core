"""pre-commit-raw-protect.sh: the local raw/ rule must be the CI rule.

CI's "raw/ immutability" stage exempts `raw/arch/` (scripts/ci-lint.sh:
`grep -vE '^raw/arch/'`, "legitimate RIG additions") because the arch workflow
re-derives those files from each project's RIG package. The hook exempted
only DELETIONS of `raw/arch/**/rig.db`, so a regenerated LikeC4 model
(llm-wiki #12's whole point) was committable in CI and unstaged-able locally.
These tests pin the two layers to one rule.
"""

import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "pre-commit-raw-protect.sh"


def _repo(tmp: Path) -> Path:
    root = tmp / "repo"
    root.mkdir()
    run = lambda *a, **k: subprocess.run(a, cwd=root, check=True, **k)  # noqa: E731
    run("git", "init", "-q", "-b", "main", ".")
    run("git", "-c", "user.name=t", "-c", "user.email=t@x", "commit", "-q", "--allow-empty",
        "-m", "init")
    for path in ("raw/arch/rhesadox/model.c4", "raw/arch/rhesadox/rig.db", "raw/docs/spec.md"):
        p = root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("content\n")
    run("git", "add", "-A")
    run("git", "-c", "user.name=t", "-c", "user.email=t@x", "commit", "-q", "-m", "seed")
    return root


def _stage(root: Path, path: str, change: str) -> None:
    p = root / path
    if change == "modify":
        p.write_text("rewritten\n")
    elif change == "add":
        p.write_text("new\n")
    elif change == "delete":
        p.unlink()
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)


class TestRawCarveout(unittest.TestCase):
    def run_hook(self, root: Path):
        return subprocess.run(["bash", str(SCRIPT)], cwd=root,
                              capture_output=True, text=True)

    def test_a_regenerated_arch_artifact_may_be_committed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _repo(Path(tmp))
            _stage(root, "raw/arch/rhesadox/model.c4", "modify")
            r = self.run_hook(root)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("raw/arch/rhesadox/model.c4",
                          subprocess.run(["git", "diff", "--cached", "--name-only"],
                                         cwd=root, capture_output=True, text=True).stdout)

    def test_an_added_arch_artifact_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _repo(Path(tmp))
            _stage(root, "raw/arch/rhesadox/Architecture-CI.md", "add")
            self.assertEqual(self.run_hook(root).returncode, 0)

    def test_a_curated_doc_may_not_be_touched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _repo(Path(tmp))
            _stage(root, "raw/docs/spec.md", "modify")
            r = self.run_hook(root)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("raw/docs/spec.md", r.stdout)
            self.assertIn("never modify files in raw/", r.stdout)

    def test_the_rig_db_deletion_carveout_still_holds(self):
        # it held before; it must not regress while the wider carve-out is added
        with tempfile.TemporaryDirectory() as tmp:
            root = _repo(Path(tmp))
            _stage(root, "raw/arch/rhesadox/rig.db", "delete")
            self.assertEqual(self.run_hook(root).returncode, 0)

    def test_the_carveout_stays_inside_raw_arch(self):
        # `raw/archives/x` is not `raw/arch/` — prefix matching must not leak.
        with tempfile.TemporaryDirectory() as tmp:
            root = _repo(Path(tmp))
            (root / "raw/archives").mkdir()
            (root / "raw/archives/x.md").write_text("content\n")
            _stage(root, "raw/archives/x.md", "modify")
            r = self.run_hook(root)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("raw/archives/x.md", r.stdout)


if __name__ == "__main__":
    unittest.main()
