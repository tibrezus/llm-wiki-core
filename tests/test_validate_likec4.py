#!/usr/bin/env python3
"""Unit tests for scripts/validate-likec4.py (llm-wiki-core #54).

The gate validates every raw/arch/<project>/model.c4 with `likec4 validate`
in a bounded thread pool (each invocation boots a node+wasm workspace, ~3 s per
model). These tests pin: the depth rule (a model.c4 at raw/arch/ itself is not
a project), the sorted per-model report, one invalid model failing the run,
the empty case, and the jobs override.
"""

import contextlib
import importlib.util
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "validate-likec4.py"
_spec = importlib.util.spec_from_file_location("validate_likec4", SCRIPT)
validate_likec4 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(validate_likec4)


class _FakeCompleted:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class TestValidateLikeC4(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.arch = Path(self._tmp.name) / "raw" / "arch"
        (self.arch / "proj-a").mkdir(parents=True)
        (self.arch / "proj-b").mkdir(parents=True)
        (self.arch / "proj-a" / "model.c4").write_text("specification {}\n")
        (self.arch / "proj-b" / "model.c4").write_text("specification {}\n")
        # depth 1: not a project directory, must be ignored
        (self.arch / "model.c4").write_text("specification {}\n")

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, fake_run):
        out = io.StringIO()
        argv = ["validate-likec4.py", str(self.arch)]
        with mock.patch.object(validate_likec4.sys, "argv", argv), \
             mock.patch.object(validate_likec4.subprocess, "run", side_effect=fake_run):
            try:
                with contextlib.redirect_stdout(out):
                    validate_likec4.main()
                code = 0
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def test_valid_models_report_in_sorted_order(self):
        seen = []

        def fake_run(cmd, **_kw):
            seen.append(cmd[-1])
            return _FakeCompleted(0, stdout="  likec4.c4:validate ✓ Valid (1 files)\n")

        code, out = self._run(fake_run)
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(seen), seen)
        self.assertEqual(len(seen), 2, "the depth-1 model.c4 must not be validated")
        self.assertIn("OK (2 model file(s))", out)
        self.assertLess(out.index("proj-a/model.c4"), out.index("proj-b/model.c4"))

    def test_one_invalid_model_fails_the_gate(self):
        def fake_run(cmd, **_kw):
            if cmd[-1].endswith("proj-b"):
                return _FakeCompleted(1, stderr="Line 3: Expecting '}'")
            return _FakeCompleted(0)

        code, out = self._run(fake_run)
        self.assertEqual(code, 1, out)
        self.assertIn("::error::LikeC4 model validation failed for", out)
        self.assertIn("proj-b/model.c4", out)
        self.assertNotIn("OK (2 model file(s))", out)

    def test_no_models_is_ok(self):
        empty = Path(self._tmp.name) / "empty"
        empty.mkdir()
        out = io.StringIO()
        argv = ["validate-likec4.py", str(empty)]
        with mock.patch.object(validate_likec4.sys, "argv", argv), \
             mock.patch.object(validate_likec4.subprocess, "run",
                               side_effect=AssertionError("must not run likec4")):
            with contextlib.redirect_stdout(out):
                validate_likec4.main()
        self.assertIn("OK (no .c4 model files)", out.getvalue())

    def test_jobs_env_is_honoured(self):
        with mock.patch.dict(os.environ, {"LIKEC4_JOBS": "6"}):
            self.assertEqual(validate_likec4.validate_jobs(), 6)
        with mock.patch.dict(os.environ, {"LIKEC4_JOBS": ""}):
            self.assertGreaterEqual(validate_likec4.validate_jobs(), 1)
            self.assertLessEqual(validate_likec4.validate_jobs(), 4)


if __name__ == "__main__":
    unittest.main()
