#!/usr/bin/env bash
set -euo pipefail

# Local QMD search setup — builds the index the wiki is actually queried with.
#
# This is the path where vectors matter: `qmd query` warns "N documents (100%)
# need embeddings" without them, and `qmd search` (BM25) is only half of it. So
# this script embeds, unlike the CI gate, which deliberately does not (llm-wiki-core
# #39). Both share scripts/lib/qmd-index.sh — one pipeline, two policies.
#
# WIKI_EMBED_TIMEOUT=0 by default: qmd's own 30-minute cap truncates a corpus
# mid-run and prints a warning while still exiting 0; here an incomplete embed is
# a hard failure.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LIB_DIR="$SCRIPT_DIR/lib"
source "$LIB_DIR/config.sh"
source "$LIB_DIR/qmd-index.sh"

require_config
cd "$INSTANCE_ROOT"

if ! command -v qmd &>/dev/null; then
    echo "ERROR: qmd is not installed. Install with: npm install -g @tobilu/qmd"
    exit 1
fi

echo "=== QMD Setup ==="

echo ""
qmd_prepare

echo ""
qmd_assert_collection

echo ""
qmd_assert_parity

echo ""
qmd_assert_search

echo ""
qmd_embed_checked

echo ""
echo "--- status ---"
qmd status

echo ""
echo "=== QMD Setup Complete ==="
echo "Search: qmd query \"your question\""
echo "Status: qmd status"
