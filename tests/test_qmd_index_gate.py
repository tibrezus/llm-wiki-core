"""Tests for the QMD index gate (scripts/ci-index.sh + scripts/lib/qmd-index.sh).

The gate protects against what actually happened in llm-wiki-core #39: an
instance's QMD Index Health job spent 98.7% of its wall clock embedding the
corpus twice (30m 2s + 4m 37s on a CPU-only runner), while its only assertion was
a BM25 search — `qmd search` is "Full-text BM25 keywords (no LLM)" — which passes
with zero vectors. The embed was additionally truncated by qmd's own 30-minute
session cap (`Session expired — skipping remaining document batches`) and the
job still exited 0, so a partial index was indistinguishable from a complete one.

Contract under test:
  - the registered collection resolves to THIS instance's wiki (a shared global
    index store can hold another instance's collection; `collection add` then
    reports "already exists" and every later assertion tests a foreign tree);
  - the index covers every wiki/**/*.md on disk (mask loss or staleness fails);
  - a corpus-derived term is answerable;
  - embedding is opt-in in CI and, when it runs, a truncated/partly-failed embed
    FAILS — the fixture pairs below are the real measured outputs.

Hermetic: a stub `qmd` on PATH replays fixtures, so no qmd install, no model
download, no network. install_qmd's presence guard is what makes this possible.
"""

import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path

MODULE_ROOT = Path(__file__).resolve().parent.parent


STATUS_COMPLETE = """QMD Status

Index: /root/.cache/qmd/index.sqlite
Size:  7.5 MB

Documents
  Total:    3 files indexed
  Vectors:  786 embedded
  Updated:  7m ago
"""

# Measured on the arm64 runner (run 9261502) after pass 1 hit qmd's 30-minute
# session cap. Note the Pending line: a complete index prints no Pending line at
# all (see STATUS_COMPLETE).
STATUS_TRUNCATED = """QMD Status

Documents
  Total:    3 files indexed
  Vectors:  690 embedded
  Pending:  17 need embedding (run 'qmd embed')
  Updated:  30m ago
"""

EMBED_CLEAN = """Force re-indexing: clearing all vectors...
Model: embeddinggemma-300M-Q8_0.gguf
\u272b 25l\u272b 25h\u2593 100%
\u2728 Done! Embedded 783 chunks from 144 documents in 23s
"""

# Verbatim from the truncated run: qmd exits 0 after these warnings.
EMBED_TRUNCATED = """Model: embeddinggemma-300M-Q8_0.gguf
QMD Warning: no GPU acceleration, running on CPU (slow). Run 'qmd doctor' for device diagnostics.
\u2729 Session expired \u2e80 skipping remaining document batches
\u2728 Done! Embedded 690 chunks from 144 documents in 30m 2s
\u2729 2 chunks still failed after retries
  concepts/v4-engine-dtype-contract.md#2 (1 attempts): LLM session has been released or aborted
  concepts/v4-engine-dtype-contract.md#3 (1 attempts): LLM session has been released or aborted
"""

SEARCH_HIT = """[
  {
    "docid": "#f2745b",
    "score": 0.94,
    "file": "qmd://wiki/concepts/agentic-tail-ttft-harness.md",
    "line": 2
  }
]
"""


class QmdIndexGateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        # Instance layout: <root>/.llm-wiki/scripts/<script>, scripts/lib/<lib>.
        for rel in ("scripts/ci-index.sh", "scripts/lib/config.sh",
                    "scripts/lib/install-tools.sh", "scripts/lib/qmd-index.sh",
                    "scripts/qmd-setup.sh"):
            dest = self.root / ".llm-wiki" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(MODULE_ROOT / rel, dest)
        self._fixtures = self.root / "qmd-fixtures"
        self._fixtures.mkdir()
        self._argv_log = self.root / "qmd-argv.log"
        self._stub_log = self.root / "qmd-stub.log"
        self._write("wiki.config.yml", """
project:
  name: test-wiki
qmd:
  global_context: "Test knowledge base."
  entity_context: "Technologies."
  concept_context: "Patterns."
ci:
  platform: forgejo
""")
        self._stub_dir = self.root / "stub-bin"
        self._stub_dir.mkdir()
        self._write_stub()
        for i, name in enumerate(("alpha", "beta", "gamma")):
            self._write(f"wiki/concepts/{name}.md",
                        f"---\ntitle: {name.title()} harness \u2014 a thing\n---\n\nbody {i}\n")

    def tearDown(self):
        self._tmp.cleanup()

    # -- helpers ------------------------------------------------------------
    def _write(self, rel, content):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def _fixture(self, name, content):
        (self._fixtures / name).write_text(content, encoding="utf-8")

    def _write_stub(self):
        # A stub `npm` that reports no prefix: install-tools' configure_path
        # prepends "$(npm prefix -g)/bin", which under `npm run test` is the
        # npm-global dir holding a real qmd that would shadow the stub.
        npm = self._stub_dir / "npm"
        npm.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        npm.chmod(0o755)
        path = self._stub_dir / "qmd"
        path.write_text("""#!/usr/bin/env bash
cmd="$1"; shift
printf '%s\n' "$cmd" >> "$QMD_STUB_LOG"
case "$cmd" in
  collection)
    sub="$1"; shift
    case "$sub" in
      add)  echo "Creating collection 'wiki'..."
            printf "Indexed: %s new, 0 updated, 0 unchanged, 0 removed\\n" "$QMD_INDEXED_N"
            echo "\u2728 Collection 'wiki' created successfully" ;;
      show) cat "$QMD_FIXTURES/collection.txt" ;;
    esac ;;
  context)  echo "\u2728 Set context" ;;
  update)   printf "Indexed: 0 new, 0 updated, %s unchanged, 0 removed\\n" "$QMD_INDEXED_N" ;;
  status)   cat "$QMD_FIXTURES/status.txt" ;;
  search)   cat "$QMD_FIXTURES/search.json" ;;
  embed)    printf 'embed %s\\n' "$*" >> "$QMD_ARGV_LOG"; cat "$QMD_FIXTURES/embed.txt" ;;
esac
""", encoding="utf-8")
        path.chmod(0o755)

    def _run(self, script=".llm-wiki/scripts/ci-index.sh", **env):
        e = dict(os.environ)
        e.update({
            "QMD_FIXTURES": str(self._fixtures),
            "QMD_ARGV_LOG": str(self._argv_log),
            "QMD_INDEXED_N": str(env.pop("indexed_n", 3)),
            # Explicit PATH, not the inherited one: install-tools' configure_path
            # prepends the npm global bin, which on a workstation holds a real
            # qmd that would shadow the stub.
            "PATH": os.pathsep.join([str(self._stub_dir), "/usr/local/bin", "/usr/bin", "/bin"]),
            "QMD_STUB_LOG": str(self._stub_log),
        })
        e.update({k: str(v) for k, v in env.items()})
        r = subprocess_run(["bash", script], cwd=self.root, env=e)
        # Loud rather than silent: a shadowed stub would make this whole file
        # exercise someone else's qmd and report green anyway.
        self.assertTrue(self._stub_log.exists(),
                        "stub qmd never ran — a real qmd on PATH shadowed it")
        return r

    def _run_setup(self, **env):
        return self._run(script=".llm-wiki/scripts/qmd-setup.sh", **env)

    def _healthy(self):
        self._fixture("status.txt", STATUS_COMPLETE)
        self._fixture("search.json", SEARCH_HIT)
        self._fixture("embed.txt", EMBED_CLEAN)
        self._fixture("collection.txt",
                      "Collection: wiki\n  Path:     %s\n  Pattern:  **/*.md\n  Contexts: 4\n"
                      % (self.root / "wiki"))

    # -- tests ------------------------------------------------------------
    def test_healthy_index_passes_without_embedding(self):
        self._healthy()
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK: index covers the tree (3 wiki/**/*.md)", r.stdout)
        self.assertIn("QMD search verification passed", r.stdout)
        # The gate must not pay for vectors it never reads.
        self.assertIn("embed: skipped", r.stdout)
        self.assertFalse(self._argv_log.exists())

    def test_stale_index_count_fails(self):
        # The measured local-store state: 144 indexed against 147 pages on disk.
        self._healthy()
        self._write("wiki/concepts/delta.md",
                    "---\ntitle: Delta harness \u2014 new page\n---\n\nbody\n")
        r = self._run()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("Index does not cover the tree: 3 of 4", r.stdout)

    def test_foreign_collection_path_fails(self):
        # A collection registered by a different instance in the same global
        # store: `collection add` says "already exists" and every later check
        # would otherwise silently test the wrong tree.
        self._healthy()
        self._fixture("collection.txt",
                      "Collection: wiki\n  Path:     /home/somewhere/else/wiki\n  Pattern:  **/*.md\n")
        r = self._run()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("resolves to", r.stdout)
        self.assertIn("collection remove wiki", r.stdout)

    def test_empty_search_fails(self):
        self._healthy()
        self._fixture("search.json", "[]\n")
        r = self._run()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("returned no results", r.stdout)

    def test_opt_in_embed_truncated_fails(self):
        self._healthy()
        self._fixture("status.txt", STATUS_TRUNCATED)
        self._fixture("embed.txt", EMBED_TRUNCATED)
        r = self._run(WIKI_INDEX_EMBED=1)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("QMD embed incomplete", r.stdout)
        self.assertIn("session-expired", r.stdout)
        self.assertIn("chunk-failures-after-retries", r.stdout)
        self.assertIn("pending(17", r.stdout)

    def test_embed_log_markers_alone_fail_despite_complete_status(self):
        # Mutation probe, symmetric to the pending probe: the Session-expired
        # and failed-after-retries lines must fail on their own, even when the
        # status snapshot happens to look complete.
        self._healthy()
        self._fixture("embed.txt", EMBED_TRUNCATED)
        r = self._run(WIKI_INDEX_EMBED=1)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("session-expired(mid-run-truncation)", r.stdout)
        self.assertIn("chunk-failures-after-retries", r.stdout)
        self.assertNotIn("pending(17", r.stdout)

    def test_opt_in_embed_complete_passes(self):
        self._healthy()
        r = self._run(WIKI_INDEX_EMBED=1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK: embed complete", r.stdout)

    def test_embed_without_markers_still_fails_on_pending(self):
        # Mutation probe: strip the log warnings, keep the Pending line. The
        # status invariant alone must catch a partial index.
        self._healthy()
        self._fixture("status.txt", STATUS_TRUNCATED)
        self._fixture("embed.txt", EMBED_CLEAN)
        r = self._run(WIKI_INDEX_EMBED=1)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("pending(17", r.stdout)
        self.assertNotIn("session-expired", r.stdout)

    def test_embed_default_is_uncapped(self):
        # qmd's own default is a 30-minute cap; the measured corpus needed ~35
        # min on a slow CPU runner, so the cap must never apply silently.
        self._healthy()
        self._run(WIKI_INDEX_EMBED=1)
        argv = self._argv_log.read_text(encoding="utf-8")
        self.assertIn("--timeout 0", argv)

    def test_pending_field_absent_reads_as_complete(self):
        self._healthy()
        self._run(WIKI_INDEX_EMBED=1)
        argv = self._argv_log.read_text(encoding="utf-8")
        self.assertIn("embed", argv)

    def test_empty_wiki_fails(self):
        self._healthy()
        shutil.rmtree(self.root / "wiki")
        r = self._run()
        self.assertNotEqual(r.returncode, 0)

    def test_local_setup_path_embeds(self):
        # qmd-setup.sh is where vectors are the point (local `qmd query` warns
        # without them); the CI gate is where they are opt-in.
        self._healthy()
        r = self._run_setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("--timeout 0", self._argv_log.read_text(encoding="utf-8"))


def subprocess_run(argv, cwd, env):
    import subprocess
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True)


if __name__ == "__main__":
    unittest.main()
