#!/usr/bin/env bash
set -euo pipefail

# QMD index gate — proves the instance's search index is real: the registered
# collection belongs to this instance, the collection covers every indexable page
# on disk, and a corpus-derived query is answerable. Under a minute, on any runner.
#
# Embedding is opt-in here (WIKI_INDEX_EMBED=1). It used to be unconditional and
# duplicated, costing 98.7% of the job's wall clock (35 min on a CPU-only runner)
# to satisfy an assertion that never reads vectors — `qmd search` is BM25, "no
# LLM" per `qmd --help` — and whose 30-minute session cap silently truncated
# the corpus while the job exited 0 (llm-wiki-core #39). See lib/qmd-index.sh.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LIB_DIR="$SCRIPT_DIR/lib"
source "$LIB_DIR/config.sh"
source "$LIB_DIR/install-tools.sh"
source "$LIB_DIR/qmd-index.sh"

require_config
cd "$INSTANCE_ROOT"

echo "=== QMD Index Gate ==="

# Path first, install second: install_qmd's presence guard only helps if the
# directories that can already hold qmd (npm global bin, ~/.local/bin, ~/.bun/bin)
# are on PATH when it looks.
configure_path
export PATH="$HOME/.local/bin:$HOME/.bun/bin:$PATH"
install_qmd
# A cold install just created the CI npm prefix bin dir (and possibly ~/.bun/bin):
# re-run so this shell — and the steps after it — see the tools it installed.
configure_path
export PATH="$HOME/.local/bin:$HOME/.bun/bin:$PATH"

echo ""
qmd_prepare

echo ""
qmd_assert_parity

echo ""
qmd_assert_search

echo ""
if [ "${WIKI_INDEX_EMBED:-0}" = "1" ]; then
    qmd_embed_checked
else
    echo "--- embed: skipped (opt in with WIKI_INDEX_EMBED=1; the gate does not read vectors) ---"
fi

echo ""
echo "--- status ---"
qmd status

echo ""
echo "=== QMD Index Gate Complete ==="
