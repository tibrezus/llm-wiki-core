"""Tests for the QMD index gate (scripts/ci-index.sh + scripts/lib/qmd-index.sh).

The gate exists because of llm-wiki-core #39: the instance's QMD Index Health
job spent 98.7% of its wall clock (35 min on a CPU-only runner) embedding the
corpus TWICE, while its only assertion was a BM25 search — `qmd search` is
"Full-text BM25 keywords (no LLM)" — which passes with zero vectors. The embed
was additionally truncated by qmd's own 30-minute session cap
(`Session expired — skipping remaining document batches`) and the job exited 0,
so a partial index was indistinguishable from a complete one.

Contract under test:
  - the registered collection resolves to THIS instance's wiki, compared on
    canonical paths (qmd canonicalizes at `collection add`);
  - the collection covers every indexable page on disk, scoped to THIS collection:
    `qmd status`'s `Total:` counts documents across EVERY collection in the store,
    so parity must read the collection's own `Files:` line;
  - "indexable" follows qmd's scanner: dot files/dirs, node_modules|dist|build|
    vendor and whitespace-only files are not indexed and must not be counted;
  - a corpus-derived term is answerable, scoped to the collection, and the answer
    is parsed as JSON (qmd prints CLI help to stdout with exit 0 when a term
    looks like a flag);
  - embedding is opt-in in CI and, when it runs, a truncated / failed / lock-skipped
    embed FAILS. Fixture pairs are the real measured outputs.

Hermetic: a stub `qmd` on PATH replays fixtures — no install, no model download,
no network. HOME is pinned to the temp root so a real qmd in ~/.local/bin,
~/.bun/bin or the npm-global bin cannot shadow the stub.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

MODULE_ROOT = Path(__file__).resolve().parent.parent


# Measured: a complete `qmd status` prints no Pending line at all.
STATUS_COMPLETE = """QMD Status

Documents
  Total:    3 files indexed
  Vectors:  786 embedded
  Updated:  7m ago

Collections
  wiki (qmd://wiki/)
    Pattern:  **/*.md
    Files:    3 (updated 7m ago)
    Contexts: 4
"""

# A store holding a second collection: Total: is store-wide (6), each collection
# reports its own Files:. The gate must compare against the scoped number.
STATUS_SECOND_COLLECTION = """QMD Status

Documents
  Total:    6 files indexed
  Vectors:  786 embedded

Collections
  wiki (qmd://wiki/)
    Pattern:  **/*.md
    Files:    3 (updated 7m ago)
  notes (qmd://notes/)
    Pattern:  **/*.md
    Files:    3 (updated 1m ago)
"""

# Measured on the arm64 runner (run 9261502) after pass 1 hit qmd's 30-minute
# session cap. The Pending line is the direct invariant.
STATUS_TRUNCATED = """QMD Status

Documents
  Total:    3 files indexed
  Vectors:  690 embedded
  Pending:  17 need embedding (run 'qmd embed')
  Updated:  30m ago

Collections
  wiki (qmd://wiki/)
    Pattern:  **/*.md
    Files:    3 (updated 30m ago)
"""

STATUS_ONE_PAGE = """QMD Status

Documents
  Total:    1 files indexed
  Vectors:  4 embedded

Collections
  wiki (qmd://wiki/)
    Pattern:  **/*.md
    Files:    1 (updated 1m ago)
"""

EMBED_CLEAN = """Model: embeddinggemma-300M-Q8_0.gguf
\u2729 Done! Embedded 783 chunks from 144 documents in 23s
"""

# Verbatim from the truncated run: qmd exits 0 after these warnings.
EMBED_TRUNCATED = """Model: embeddinggemma-300M-Q8_0.gguf
QMD Warning: no GPU acceleration, running on CPU (slow). Run 'qmd doctor' for device diagnostics.
\u2729 Session expired \u2e80 skipping remaining document batches
\u2728 Done! Embedded 690 chunks from 144 documents in 30m 2s
\u2729 2 chunks still failed after retries
  concepts/v4-engine-dtype-contract.md#2 (1 attempts): LLM session has been released or aborted
"""

SEARCH_HIT = """[
  {
    "docid": "#f2745b",
    "score": 0.94,
    "file": "qmd://wiki/concepts/alpha.md",
    "line": 2
  }
]
"""


class QmdIndexGateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for rel in ("scripts/ci-index.sh", "scripts/qmd-setup.sh",
                    "scripts/lib/config.sh", "scripts/lib/install-tools.sh",
                    "scripts/lib/qmd-index.sh"):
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
        self._healthy_tree()

    def tearDown(self):
        self._tmp.cleanup()

    # -- helpers ------------------------------------------------------------
    def _write(self, rel, content):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def _fixture(self, name, content):
        (self._fixtures / name).write_text(content, encoding="utf-8")

    def _healthy_tree(self):
        for name in ("alpha", "beta", "gamma"):
            self._write(f"wiki/concepts/{name}.md",
                        f"---\ntitle: {name.title()} harness \u2014 a thing\n---\n\nbody\n")

    def _write_stub(self):
        # A stub `npm` that reports no prefix: install-tools' configure_path
        # prepends "$(npm prefix -g)/bin", which on a workstation is the npm-global
        # dir holding a real qmd that would shadow the stub.
        npm = self._stub_dir / "npm"
        npm.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        npm.chmod(0o755)
        (self._stub_dir / "qmd").write_text("""#!/usr/bin/env bash
cmd="$1"; shift
printf '%s\\n' "$cmd" >> "$QMD_STUB_LOG"
case "$cmd" in
  collection)
    sub="$1"; shift
    case "$sub" in
      add)  printf "Indexed: %s new, 0 updated, 0 unchanged, 0 removed\\n" "$QMD_INDEXED_N" ;;
      show) cat "$QMD_FIXTURES/collection.txt" ;;
    esac ;;
  context) echo "Set context" ;;
  update)  printf "Indexed: 0 new, 0 updated, %s unchanged, 0 removed\\n" "$QMD_INDEXED_N" ;;
  status)  if [ "${QMD_STATUS_FAIL:-0}" = 1 ]; then echo "SQL error: no such table" >&2; exit 1; fi
           cat "$QMD_FIXTURES/status.txt" ;;
  ls)      cat "$QMD_FIXTURES/ls.txt" 2>/dev/null || true ;;
  search)  cat "$QMD_FIXTURES/search.json" ;;
  embed)   printf 'embed %s\\n' "$*" >> "$QMD_ARGV_LOG"
           if [ "${QMD_EMBED_FAIL:-0}" = 1 ]; then echo "out of memory" ; exit 70; fi
           cat "$QMD_FIXTURES/embed.txt" ;;
esac
""", encoding="utf-8")

        (self._stub_dir / "qmd").chmod(0o755)

    def _collection_fixture(self, path=None):
        self._fixture("collection.txt",
                      "Collection: wiki\n  Path:     %s\n  Pattern:  **/*.md\n  Contexts: 4\n"
                      % (path if path is not None else self.root / "wiki"))

    def _run_setup(self, **env):
        return self._run(script=".llm-wiki/scripts/qmd-setup.sh", **env)

    def _healthy(self):
        self._fixture("status.txt", STATUS_COMPLETE)
        self._fixture("search.json", SEARCH_HIT)
        self._fixture("embed.txt", EMBED_CLEAN)
        self._fixture("ls.txt", "\n".join(
            f"  19 B  Dec 11  qmd://wiki/concepts/{n}.md" for n in ("alpha", "beta", "gamma")))
        self._collection_fixture()

    def _run(self, script=".llm-wiki/scripts/ci-index.sh", cwd=None, **env):
        e = {
            "QMD_FIXTURES": str(self._fixtures),
            "QMD_ARGV_LOG": str(self._argv_log),
            "QMD_STUB_LOG": str(self._stub_log),
            "QMD_INDEXED_N": str(env.pop("indexed_n", 3)),
            # HOME pinned to the temp root: a real qmd in ~/.local/bin, ~/.bun/bin
            # or the npm-global bin must not be able to shadow the stub.
            "HOME": str(self.root / "home"),
            "PATH": os.pathsep.join([str(self._stub_dir), "/usr/local/bin", "/usr/bin", "/bin"]),
        }
        e.update({k: str(v) for k, v in env.items()})
        r = subprocess.run(["bash", script], cwd=str(cwd or self.root), env=e,
                           capture_output=True, text=True)
        self.assertTrue(self._stub_log.exists(),
                        "stub qmd never ran — a real qmd on PATH shadowed it")
        return r

    # -- the gate's own claims ----------------------------------------------
    def test_healthy_index_passes_without_embedding(self):
        self._healthy()
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK: index covers the tree (3 indexable wiki/**/*.md)", r.stdout)
        self.assertIn("QMD search verification passed", r.stdout)
        self.assertIn("embed: skipped", r.stdout)
        self.assertFalse(self._argv_log.exists())

    def test_second_collection_in_the_store_does_not_break_parity(self):
        # qmd's `Total:` is store-wide; a workstation or runner whose index holds
        # another collection would otherwise red a healthy instance (Total: 6 vs
        # 3 pages) — and green a missing-file case.
        self._healthy()
        self._fixture("status.txt", STATUS_SECOND_COLLECTION)
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_files_qmd_cannot_index_are_not_counted(self):
        # Measured against the real binary: dot dirs, node_modules, dist, empty
        # and whitespace-only files are never indexed, so counting them would
        # red a healthy tree.
        self._healthy()
        self._write("wiki/.obsidian/workspace.md", "---\ntitle: Obsidian\n---\n")
        self._write("wiki/node_modules/dep.md", "---\ntitle: Dep\n---\n")
        self._write("wiki/dist/out.md", "---\ntitle: Built\n---\n")
        self._write("wiki/concepts/empty.md", "")
        self._write("wiki/concepts/ws.md", "   \n\t\n")
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("(3 indexable wiki/**/*.md)", r.stdout)

    def test_depth_independent_term_derivation(self):
        # wiki/*/*.md would leave the glob literal and die silently in a tree
        # whose pages sit one level deeper.
        self._healthy()
        shutil.rmtree(self.root / "wiki")
        self._write("wiki/concepts/deep/nested/page.md",
                    "---\ntitle: Nested harness \u2014 deep page\n---\n\nbody\n")
        self._fixture("status.txt", STATUS_ONE_PAGE)
        self._fixture("search.json", SEARCH_HIT)
        self._fixture("ls.txt", "  19 B  Dec 11  qmd://wiki/concepts/deep/nested/page.md\n")
        r = self._run(indexed_n=1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Searching for: Nested harness", r.stdout)

    def test_missing_wiki_directory_fails_loudly(self):
        shutil.rmtree(self.root / "wiki")
        r = self._run()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("No wiki/ directory", r.stdout + r.stderr)

    def test_stale_index_count_fails_and_names_the_gap(self):
        self._healthy()
        self._write("wiki/concepts/delta.md", "---\ntitle: Delta harness\n---\n\nbody\n")
        self._fixture("ls.txt", "\n".join(
            f"  19 B  Dec 11  qmd://wiki/concepts/{n}.md"
            for n in ("alpha", "beta", "gamma")))
        r = self._run()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("does not cover the tree: 3 indexed, 4 indexable", r.stdout)
        self.assertIn("not indexed: concepts/delta.md", r.stdout)

    def test_foreign_collection_path_fails(self):
        # A collection registered by another instance in the same global store:
        # `collection add` reports "already exists" and every later check would
        # otherwise test a foreign tree — so ownership is asserted BEFORE contexts
        # are set and `qmd update` runs.
        self._healthy()
        self._fixture("collection.txt",
                      "Collection: wiki\n  Path:     /home/somewhere/else/wiki\n  Pattern:  **/*.md\n")
        r = self._run()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("collection remove wiki", r.stdout)

    def test_symlinked_instance_root_passes(self):
        # qmd canonicalizes the collection path at `collection add`, so the store
        # holds the PHYSICAL path; INSTANCE_ROOT comes from a logical pwd. Running
        # the instance through a symlink (macOS /tmp, a symlinked workspace) must
        # still pass — the comparison has to canonicalize both sides.
        self._healthy()
        link = Path(self._tmp.name) / "link"
        link.symlink_to(self.root)
        self._collection_fixture(path=self.root / "wiki")  # physical, as qmd stores it
        r = self._run(cwd=link)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK: collection 'wiki' (", r.stdout)

    def test_search_result_must_be_json(self):
        self._healthy()
        # qmd prints CLI help to stdout with exit 0 when a term looks like a flag.
        self._fixture("search.json", "Usage: qmd search [options] <query>\n")
        r = self._run()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("returned no usable result", r.stdout)

    def test_empty_search_fails(self):
        self._healthy()
        self._fixture("search.json", "[]\n")
        r = self._run()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("returned no usable result", r.stdout)

    # -- embedding: opt-in, and honest when it runs -------------------------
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

    def test_opt_in_embed_complete_passes(self):
        self._healthy()
        r = self._run(WIKI_INDEX_EMBED=1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK: embed complete (786 vectors, no pending docs)", r.stdout)

    def test_embed_log_markers_alone_fail_despite_complete_status(self):
        # Mutation probe: the Session-expired / failed-after-retries lines must
        # fail on their own, even when the status snapshot looks complete.
        self._healthy()
        self._fixture("embed.txt", EMBED_TRUNCATED)
        r = self._run(WIKI_INDEX_EMBED=1)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("session-expired(mid-run-truncation)", r.stdout)
        self.assertIn("chunk-failures-after-retries", r.stdout)
        self.assertNotIn("pending(17", r.stdout)

    def test_embed_without_markers_still_fails_on_pending(self):
        # Mutation probe: strip the log warnings, keep the Pending line.
        self._healthy()
        self._fixture("status.txt", STATUS_TRUNCATED)
        r = self._run(WIKI_INDEX_EMBED=1)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("pending(17", r.stdout)
        self.assertNotIn("session-expired", r.stdout)

    def test_embed_skipped_under_lock_fails(self):
        # qmd prints "Another embed process is already running. Skipping." and
        # exits 0 — which would otherwise read as a completed embed.
        self._healthy()
        self._fixture("embed.txt", "Another embed process is already running. Skipping.\n")
        r = self._run(WIKI_INDEX_EMBED=1)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("embed-skipped(lock-held)", r.stdout)

    def test_embed_nonzero_exit_fails(self):
        self._healthy()
        r = self._run(WIKI_INDEX_EMBED=1, QMD_EMBED_FAIL=1)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("qmd embed exited 70", r.stdout)

    def test_status_failure_is_not_read_as_complete(self):
        # `qmd status` dying must not evaluate to "0 pending, all good".
        self._healthy()
        r = self._run(WIKI_INDEX_EMBED=1, QMD_STATUS_FAIL=1)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("qmd status failed", r.stdout)
        self.assertNotIn("OK: embed complete", r.stdout)

    def test_embed_default_is_uncapped_and_force_is_opt_in(self):
        self._healthy()
        self._run(WIKI_INDEX_EMBED=1)
        argv = self._argv_log.read_text(encoding="utf-8")
        self.assertIn("--timeout 0", argv)
        self.assertNotIn("--force", argv)

    def test_embed_timeout_override(self):
        self._healthy()
        self._run(WIKI_INDEX_EMBED=1, WIKI_EMBED_TIMEOUT=45, WIKI_INDEX_EMBED_FORCE=1)
        argv = self._argv_log.read_text(encoding="utf-8")
        self.assertIn("--timeout 45", argv)
        self.assertIn("--force", argv)

    def test_local_setup_path_embeds(self):
        # qmd-setup.sh is where vectors are the point (local `qmd query` warns
        # without them); the CI gate is where they are opt-in.
        self._healthy()
        r = self._run_setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("--timeout 0", self._argv_log.read_text(encoding="utf-8"))

    def test_status_is_parsed_from_captured_output_not_a_pipe(self):
        # `qmd status | grep -m1` makes the real qmd die with `Error: write EPIPE`
        # because it keeps writing after its first section; the gate captures
        # whole output first. The stub reproduces the shape (status keeps writing
        # after the Documents section) — a piped early-exit reader would truncate.
        self._healthy()
        r = self._run(WIKI_INDEX_EMBED=1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK: embed complete (786 vectors", r.stdout)


if __name__ == "__main__":
    unittest.main()
