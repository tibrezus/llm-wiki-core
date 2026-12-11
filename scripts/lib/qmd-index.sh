#!/usr/bin/env bash
set -euo pipefail

# Shared QMD index pipeline — ONE implementation for the CI gate (ci-index.sh)
# and local setup (qmd-setup.sh).
#
# Provenance (llm-wiki-core #39): ci-index.sh used to call qmd-setup.sh and then
# repeat update+embed+status itself, so every CI run embedded the corpus twice
# (30m 2s + 4m 37s on a CPU-only runner — 98.7% of the job), while the only
# assertion was a BM25 search: `qmd search` is "Full-text BM25 keywords (no LLM)"
# per `qmd --help`, so it passes with zero vectors. The embed was also truncated
# by qmd's own session cap (`--timeout` defaults to 30 minutes) and the job still
# exited 0 — a partially built index was indistinguishable from a complete one.
#
# Contract:
#   qmd_prepare             register collection + contexts, index the tree
#   qmd_assert_collection   the registered collection resolves to THIS instance's
#                           wiki (a global store shared between instances can hold
#                           another instance's collection — `collection add` then
#                           says "already exists" and the run indexes a foreign tree)
#   qmd_assert_parity       every wiki/**/*.md on disk is in the index (catches a
#                           mask that skips files and an index that has gone stale)
#   qmd_assert_search       a corpus-derived term is findable
#   qmd_embed_checked       embed with no silent cap; a truncated or partly failed
#                           embed FAILS
#
# Embedding is opt-in in CI (WIKI_INDEX_EMBED=1) and always on for local setup,
# where the vectors are the point: without them `qmd query` warns "N documents
# (100%) need embeddings". Measured cost of one full corpus: 23 s on GPU (4x RTX
# 3060 workstation), 6m49s on a fast CPU runner, ~35 min on a slow one — which is
# why the gate no longer pays it per push.
#
# Source this file from an entry script AFTER lib/config.sh (qmd_* context reads
# use read_config; config.sh resolves INSTANCE_ROOT from its own caller's dir,
# so it must stay sourced by the entry script, not here).

qmd_wiki_glob_count() {
    find "$INSTANCE_ROOT/wiki" -type f -name '*.md' 2>/dev/null | wc -l
}

# Corpus-derived term: a fixed query like "test query" cannot be answered by a
# small or freshly-bootstrapped wiki, so the term is taken from the corpus itself.
qmd_derive_term() {
    awk -F': *' '/^title:/ {print $2; exit}' "$INSTANCE_ROOT"/wiki/*/*.md 2>/dev/null | head -1
}

# Parse one `qmd status` field out of its text output: 'Total:    144 files
# indexed' -> 144. A missing field yields 0, which is what a complete index means
# for Pending — a complete `qmd status` prints no Pending line at all.
qmd_status_field() {
    local field="$1" line
    line=$(grep -m1 -E "^[[:space:]]*${field}:" || true)
    if [ -z "$line" ]; then
        echo 0
        return 0
    fi
    printf '%s\n' "$line" | sed -E "s/^[[:space:]]*${field}:[[:space:]]*//" | awk '{print $1}'
}

qmd_status_snapshot() {
    qmd status 2>/dev/null || true
}

qmd_prepare() {
    local global_context entity_context concept_context guide_context reference_context
    global_context=$(read_config qmd.global_context)
    entity_context=$(read_config_default qmd.entity_context "")
    concept_context=$(read_config_default qmd.concept_context "")
    guide_context=$(read_config_default qmd.guide_context "")
    reference_context=$(read_config_default qmd.reference_context "")

    echo "Creating wiki collection..."
    qmd collection add "$INSTANCE_ROOT/wiki" --name wiki --mask "**/*.md" 2>/dev/null \
        || echo "Collection 'wiki' already exists."

    echo "Setting contexts..."
    qmd context add / "$global_context" 2>/dev/null || true
    local pair dir val
    for pair in "entities:$entity_context" "concepts:$concept_context" \
                "guides:$guide_context" "reference:$reference_context"; do
        dir="${pair%%:*}"
        val="${pair#*:}"
        if [ -n "$val" ]; then
            qmd context add "qmd://wiki/$dir" "$val" 2>/dev/null || true
        fi
    done

    echo "--- index the tree ---"
    qmd update
}

qmd_assert_collection() {
    local show path pattern
    show=$(qmd collection show wiki 2>&1 || true)
    path=$(printf '%s\n' "$show" | sed -nE 's/^[[:space:]]*Path:[[:space:]]*//p' | head -1)
    pattern=$(printf '%s\n' "$show" | sed -nE 's/^[[:space:]]*Pattern:[[:space:]]*//p' | head -1)

    if [ "$path" != "$INSTANCE_ROOT/wiki" ]; then
        echo "::error::Collection 'wiki' resolves to '${path:-<none>}' — expected '$INSTANCE_ROOT/wiki'"
        echo "  A stale collection from another instance in this index store would make every"
        echo "  following assertion test a foreign tree. Fix: qmd collection remove wiki, then re-run."
        return 1
    fi
    echo "  OK: collection 'wiki' ($path, mask ${pattern:-<unknown>})"
}

qmd_assert_parity() {
    local on_disk indexed
    on_disk=$(qmd_wiki_glob_count)
    indexed=$(qmd_status_snapshot | qmd_status_field Total)

    if [ "$on_disk" != "$indexed" ]; then
        echo "::error::Index does not cover the tree: $indexed of $on_disk wiki/**/*.md are indexed"
        echo "  Either the collection mask skips files or the index is stale (run 'qmd update')."
        return 1
    fi
    if [ "$on_disk" -eq 0 ]; then
        echo "::error::No wiki pages found under $INSTANCE_ROOT/wiki — the index has nothing to verify"
        return 1
    fi
    echo "  OK: index covers the tree ($on_disk wiki/**/*.md)"
}

qmd_assert_search() {
    local term result
    term=$(qmd_derive_term)
    if [ -z "$term" ]; then
        echo "::error::No wiki pages with a title: line — add at least one page under wiki/ before the index can be verified"
        return 1
    fi
    echo "Searching for: $term"
    result=$(qmd search "$term" --json -n 1 2>/dev/null || echo "")
    if [ "$result" = "[]" ] || [ -z "$result" ]; then
        echo "::error::QMD search returned no results for '$term'"
        return 1
    fi
    echo "  OK: QMD search verification passed"
}

# WIKI_EMBED_TIMEOUT: minutes, 0 = no cap (default). qmd's own default of 30
# silently truncates a large corpus mid-run; a cap that bites is a FAILURE here,
# never a warning the job prints and passes on.
qmd_embed_checked() {
    local timeout="${WIKI_EMBED_TIMEOUT:-0}" log rc=0 flag=""
    log=$(mktemp)

    if [ "${WIKI_INDEX_EMBED_FORCE:-0}" = "1" ]; then
        flag="--force"
        echo "--- embed (forced rebuild, timeout=${timeout} min) ---"
    else
        echo "--- embed (timeout=${timeout} min, 0 = no cap) ---"
    fi

    # $flag unquoted on purpose: empty expands to zero words; an empty array
# expansion would trip `set -u` on the older bashes in this fleet.
    qmd embed $flag --timeout "$timeout" 2>&1 | tee "$log" || rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "::error::qmd embed exited $rc"
        rm -f "$log"
        return 1
    fi

    local why=""
    if grep -qiE "session expired" "$log"; then
        why="$why session-expired(mid-run-truncation)"
    fi
    if grep -qiE "failed after retries" "$log"; then
        why="$why chunk-failures-after-retries"
    fi
    local pending
    pending=$(qmd_status_snapshot | qmd_status_field Pending)
    if [ "$pending" != "0" ]; then
        why="$why pending($pending docs still need vectors)"
    fi

    rm -f "$log"
    if [ -n "$why" ]; then
        echo "::error::QMD embed incomplete:$why"
        echo "  The index is NOT complete; treat this as a hard failure — a silently"
        echo "  truncated index looks healthy to every other check in this pipeline."
        echo "  Raise WIKI_EMBED_TIMEOUT or run the embed where it can finish (GPU: 23s for this corpus)."
        return 1
    fi
    echo "  OK: embed complete ($(qmd_status_snapshot | qmd_status_field Vectors) vectors, no pending docs)"
}
