#!/usr/bin/env python3
"""Unit tests for validate-mermaid.py's browser-unavailable skip path.

The skip path (no launchable chrome) must stay a warning with exit 0 — an
infrastructure gap is not a diagram error (rezuscloud/llm-wiki#15) — but it
must now carry the diagnosis: which chrome binary was found (or NOT FOUND)
and the probe's actual failure line, so runner-image drift is legible from
one CI glance instead of a bare "system libs missing" guess.
"""

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "validate-mermaid.py"

# Hyphenated script name — load by path.
_spec = importlib.util.spec_from_file_location("validate_mermaid", SCRIPT)
validate_mermaid = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(validate_mermaid)


class _FakeCompleted:
    def __init__(self, returncode=0, stderr="", stdout=""):
        self.returncode = returncode
        self.stderr = stderr
        self.stdout = stdout


class TestSkipWarning(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.wiki = Path(self._tmp.name)
        # Isolate HOME: find_chrome() scans ~/.cache/puppeteer — a dev machine
        # with a real cache would otherwise leak a found binary into tests.
        self._env_patcher = mock.patch.dict(os.environ, {"HOME": self._tmp.name})
        self._env_patcher.start()
        (self.wiki / "page.md").write_text("```mermaid\ngraph TD\n  A --> B\n```\n")

    def tearDown(self):
        self._env_patcher.stop()
        self._tmp.cleanup()

    def _run_main(self, fake_run):
        """Run main() with argv/subprocess patched; return (exit_code, stdout)."""
        out = io.StringIO()
        argv = ["validate-mermaid.py", str(self.wiki)]
        with mock.patch.object(validate_mermaid.sys, "argv", argv), \
             mock.patch.object(validate_mermaid.subprocess, "run", side_effect=fake_run):
            try:
                with contextlib.redirect_stdout(out):
                    validate_mermaid.main()
                code = 0
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def test_no_chrome_probe_fails_says_not_found_and_carries_probe_error(self):
        # which() fails for every system chromium name (returncode 1), mmdc
        # probe fails with a library-load error line.
        def fake_run(cmd, **_kw):
            if cmd[0] == "which":
                return _FakeCompleted(returncode=1)
            return _FakeCompleted(
                returncode=1,
                stderr="/home/runner/.cache/puppeteer/chrome/chrome: "
                       "error while loading shared libraries: libasound2: cannot open",
            )

        code, out = self._run_main(fake_run)
        self.assertEqual(code, 0, "skip must stay a warning (exit 0), not a failure")
        self.assertIn("NOT FOUND", out)
        self.assertIn("error while loading shared libraries", out)
        self.assertIn("infrastructure issue", out)

    def test_chrome_found_but_probe_fails_names_the_binary(self):
        # PUPPETEER_EXECUTABLE_PATH points at a (fake) binary file, the mmdc
        # probe still fails — the warning must name the binary it tried.
        fake_chrome = self.wiki / "fake-chrome"
        fake_chrome.write_text("#!/bin/sh\nexit 1\n")
        env_patch = {"PUPPETEER_EXECUTABLE_PATH": str(fake_chrome)}

        def fake_run(cmd, **_kw):
            if cmd[0] == "which":
                return _FakeCompleted(returncode=1)
            return _FakeCompleted(returncode=1, stderr="Host system is missing dependencies")

        with mock.patch.dict(os.environ, env_patch):
            code, out = self._run_main(fake_run)
        self.assertEqual(code, 0)
        self.assertIn("fake-chrome", out)
        self.assertIn("Host system is missing dependencies", out)

    def test_probe_success_runs_the_real_check_without_warning(self):
        # Probe passes and every block renders: no skip warning, exit 0.
        def fake_run(cmd, **_kw):
            return _FakeCompleted(returncode=0)

        code, out = self._run_main(fake_run)
        self.assertEqual(code, 0)
        self.assertNotIn("WARNING", out)



class TestBlockCacheAndParallel(unittest.TestCase):
    """llm-wiki-core #54: uncached blocks render in a pool, passing verdicts
    are cached content-addressed (mmdc version + puppeteer config + block),
    and failures are never cached."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.wiki = self.root / "wiki"
        self.wiki.mkdir()
        self.cache = self.root / "cache"
        (self.wiki / "a.md").write_text("```mermaid\ngraph TD\n  A --> B\n```\n")
        (self.wiki / "b.md").write_text("```mermaid\ngraph TD\n  C --> D\n```\n")
        self._env = mock.patch.dict(os.environ, {
            "HOME": str(self.root),
            "WIKI_MERMAID_CACHE": str(self.cache),
            "WIKI_MERMAID_JOBS": "2",
        })
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def _run(self, fake_run):
        out = io.StringIO()
        argv = ["validate-mermaid.py", str(self.wiki)]
        with mock.patch.object(validate_mermaid.sys, "argv", argv), \
             mock.patch.object(validate_mermaid.subprocess, "run", side_effect=fake_run):
            try:
                with contextlib.redirect_stdout(out):
                    validate_mermaid.main()
                code = 0
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def _fake(self, renders, version="11.17.0", fail_blocks=False):
        def fake_run(cmd, **_kw):
            if cmd[0] == "which":
                return _FakeCompleted(returncode=1)
            if cmd[1:] == ["--version"]:
                return _FakeCompleted(returncode=0, stdout=version + "\n")
            renders.append(cmd[2])
            if fail_blocks and "block.mmd" in cmd[2]:
                return _FakeCompleted(returncode=1, stderr="Parse error on line 1")
            return _FakeCompleted(returncode=0)
        return fake_run

    def test_second_run_serves_every_block_from_cache(self):
        renders = []
        code, out = self._run(self._fake(renders))
        self.assertEqual(code, 0, out)
        self.assertIn("OK (2 mermaid block(s) validated)", out)
        self.assertEqual(len(renders), 3, "probe + 2 block renders expected")

        renders.clear()
        code, out = self._run(self._fake(renders))
        self.assertEqual(code, 0, out)
        self.assertEqual(renders, [], "cached blocks must not re-render")
        self.assertIn("2 from cache", out)
        self.assertIn("OK (2 mermaid block(s) validated)", out)

    def test_changed_block_re_renders_only_that_block(self):
        renders = []
        self._run(self._fake(renders))
        (self.wiki / "b.md").write_text("```mermaid\ngraph TD\n  C --> E\n```\n")
        renders.clear()
        code, out = self._run(self._fake(renders))
        self.assertEqual(code, 0, out)
        self.assertEqual(len(renders), 2, "probe + the one changed block")
        self.assertIn("1 rendered, 1 from cache", out)

    def test_mmdc_version_change_invalidates_cache(self):
        renders = []
        self._run(self._fake(renders, version="11.17.0"))
        renders.clear()
        code, out = self._run(self._fake(renders, version="11.18.0"))
        self.assertEqual(code, 0, out)
        self.assertEqual(len(renders), 3, "a new mmdc version must re-render all blocks")

    def test_failures_are_not_cached(self):
        renders = []
        code, out = self._run(self._fake(renders, fail_blocks=True))
        self.assertEqual(code, 1)
        self.assertEqual(len(renders), 3)
        ok_files = list(self.cache.glob("*.ok")) if self.cache.exists() else []
        self.assertEqual(ok_files, [], "a failed block must not get a cache entry")
        # The failure re-renders on the next run rather than reading a verdict.
        renders.clear()
        code, out = self._run(self._fake(renders, fail_blocks=True))
        self.assertEqual(code, 1)
        self.assertEqual(len(renders), 3)

    def test_jobs_env_is_honoured(self):
        with mock.patch.dict(os.environ, {"WIKI_MERMAID_JOBS": "7"}):
            self.assertEqual(validate_mermaid.render_jobs(), 7)
        with mock.patch.dict(os.environ, {"WIKI_MERMAID_JOBS": ""}):
            self.assertLessEqual(validate_mermaid.render_jobs(), 4)
            self.assertGreaterEqual(validate_mermaid.render_jobs(), 1)


if __name__ == "__main__":
    unittest.main()
