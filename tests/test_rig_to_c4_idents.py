"""rig-to-c4.py: generated identifiers must not be LikeC4 grammar words.

A reserved word used as an element identifier fails AT the declaration
(`Expecting '}' but found 'shape'`), and the failure cascades — every
declaration after it is lost, so ONE keyword ident surfaced as 28 errors in
the rhesadox arch artifact (llm-wiki #12: `Could not resolve reference to
Referenceable named 'serve' … 'rhesadoxWebAssets'`).
"""

import importlib.util
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ACTION_DIR = Path(__file__).resolve().parent.parent / ".github" / "actions" / "repo-map"
sys.path.insert(0, str(ACTION_DIR))

from rig import db as rig_db  # noqa: E402


def _load(mod_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(mod_name, ACTION_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


r2c = _load("rig_to_c4", "rig-to-c4.py")

DECL = re.compile(r"^\s*([A-Za-z_][\w.]*)\s*=\s*\w+", re.M)


def _mk_db(root: Path) -> Path:
    """A rig whose component display names collide with the grammar."""
    rig = {
        "schema_version": "rig-1.0",
        "repository": {"name": "collide", "language": "zig"},
        "components": [
            {"id": "c-shape", "name": "shape", "type": "package_library",
             "programming_language": "zig",
             # the generator renders nested components from a component's
             # own `source_files` list — not the rig's `files` table — and
             # reads each file's doc comment off disk via --source-dir.
             "source_files": ["src/shape.zig"]},
            {"id": "c-view", "name": "view", "type": "executable",
             "programming_language": "zig"},
            {"id": "c-title", "name": "title", "type": "shared_library",
             "programming_language": "c"},
            # #52: the nested file-component ident comes from the file stem;
            # a Go package's `import.go` yielded the bare keyword `import`.
            {"id": "c-import", "name": "codegraph",
             "type": "package_library", "programming_language": "go",
             "source_files": ["internal/knowledge/codegraph/import.go"]},
        ],
        "external_packages": [], "entrypoints": [], "evidence": [],
        "test_definitions": [], "runners": [],
    }
    db = root / "rig.db"
    rig_db.write_db(rig, db)
    # Two tables matter for the nested-component path: `component_files`
    # (from a component's `source_files`) is what the generator iterates,
    # and `files.doc` is what it reads the doc comment from — `main()`
    # precomputes file data from the DB, so --source-dir never runs when a
    # row exists. A fixture with neither produces no description text at all,
    # which is how the per-entry `rstrip()` fix passed while the real
    # artifact still carried 28 padded lines.
    rig_db.add_files(db, [{"path": "src/shape.zig", "component_id": "c-shape",
                         "language": "zig",
                         "doc": "A shape seam:  \n  generic over a Shape, reads dimensions ONLY through a  \n  protocol."},
                        {"path": "internal/knowledge/codegraph/import.go",
                         "component_id": "c-import", "language": "go",
                         "doc": "Package codegraph imports enola snapshot artifacts."}])
    return db


class TestReservedIdents(unittest.TestCase):
    def test_unique_ident_never_returns_a_reserved_word(self):
        for word in sorted(r2c.C4_RESERVED):
            used: set[str] = set()
            ident = r2c.unique_ident(word, used)
            self.assertNotIn(ident, r2c.C4_RESERVED,
                             f"{word!r} mapped to the reserved word {ident!r}")

    def gen(self) -> str:
        """Run the CLI on the fixture rig and return the model text."""
        tmp = Path(tempfile.mkdtemp())
        try:
            db = _mk_db(tmp)
            out = tmp / "model.c4"
            r = subprocess.run([sys.executable, str(ACTION_DIR / "rig-to-c4.py"),
                                str(db), "-o", str(out)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(out.is_file(), r.stdout + r.stderr)
            return out.read_text(encoding="utf-8")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def idents(self) -> set[str]:
        return {m.group(1).split(".")[0]
                for m in DECL.finditer(self.gen())}

    def test_generated_lines_have_no_trailing_whitespace(self):
        # The instance installs a `trailing-whitespace` pre-commit hook. If
        # the generator emits padding, that hook rewrites the artifact on any
        # human commit, so the arch workflow's bytes and a reviewer's bytes
        # differ for the same rig.db — churn on a derived file.
        text = self.gen()
        # ...and the description text really was emitted, else the check
        # above proves nothing (a rig with no source tree has no doc comments).
        self.assertIn("shape seam", text, "fixture produced no description text")
        padded = [i for i, l in enumerate(text.splitlines(), 1) if l != l.rstrip()]
        self.assertEqual(padded, [], f"trailing whitespace on lines {padded[:8]}")

    def test_the_model_file_ends_with_exactly_one_newline(self):
        # `end-of-file-fixer` is a pre-commit hook in every instance. A
        # generated artifact without a final newline is rewritten on the first
        # human commit, so the arch workflow and a committer never agree on
        # the bytes of the same rig.db.
        text = self.gen()
        self.assertTrue(text.endswith("\n"), "no final newline")
        self.assertFalse(text.endswith("\n\n"), "more than one final newline")

    def test_generated_model_declares_no_reserved_ident(self):
        declared = self.idents()
        self.assertTrue(declared, "the fixture model should declare elements")
        collisions = {d for d in declared if d in r2c.C4_RESERVED}
        self.assertEqual(collisions, set(), f"reserved idents declared: {collisions}")

    def test_colliding_names_are_renamed_not_rejected(self):
        declared = self.idents()
        # the grammar word is gone, the name survives in camelCase form
        self.assertIn("shapeElement", declared)
        self.assertNotIn("shape", declared)
        self.assertNotIn("view", declared)

    def test_a_file_component_named_import_is_renamed(self):
        # #52: `Path(sf).stem` for `import.go` is the bare keyword `import`;
        # declared as-is it breaks the parser at the declaration and every
        # declaration after it is lost (21 errors in the harmostes model).
        declared = self.idents()
        self.assertNotIn("import", declared)
        self.assertIn("importElement", declared)

    def test_identifiers_stay_underscore_free(self):
        # LikeC4 identifiers are [a-zA-Z][a-zA-Z0-9]* — a rename that adds
        # '_' would trade one defect for another.
        for d in self.idents():
            base = d.split(".")[0]
            if base.startswith("_"):   # sanitize() prefixes digits with '_'
                continue
            self.assertNotIn("_", base, f"{base!r} carries an underscore")

    @unittest.skipUnless(shutil.which("likec4"), "likec4 not installed")
    def test_the_generated_model_validates(self):
        # The class only ever showed up through validation, so where the
        # tool is installed the generated model is validated end-to-end.
        tmp = Path(tempfile.mkdtemp())
        try:
            db = _mk_db(tmp)
            out = tmp / "model.c4"
            r = subprocess.run([sys.executable, str(ACTION_DIR / "rig-to-c4.py"),
                                str(db), "-o", str(out)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            (tmp / "likec4.config.json").write_text('{"models": ["model.c4"]}\n')
            v = subprocess.run(["likec4", "validate", str(tmp)],
                               capture_output=True, text=True, timeout=120)
            raw = v.stdout + v.stderr
            # likec4 colourizes its verdict, so the marker is split by
            # escape sequences unless they are stripped first.
            out_text = re.sub(r"\x1b\[[0-9;]*m", "", raw)
            self.assertIn("✓ Valid", out_text, out_text)
            self.assertNotIn("Invalid", out_text, out_text)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
