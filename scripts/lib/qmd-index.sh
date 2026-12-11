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
#   qmd_prepare             register the collection, prove it belongs to THIS
#                           instance, then set contexts and index the tree
#   qmd_assert_collection   the registered collection resolves to this instance's
#                           wiki (physical path — qmd stores the canonicalized
#                           one, so the comparison must canonicalize too)
#   qmd_assert_parity       this instance's collection holds every wiki page
#                           qmd is able to index
#   qmd_assert_search       a corpus-derived term is answerable, scoped to this
#                           collection, and the answer is parsed as JSON
#   qmd_embed_checked       embed with no silent cap; truncated, failed or
#                           lock-skipped embeds FAIL
#
# Embedding is opt-in in CI (WIKI_INDEX_EMBED=1) and always on for local setup,
# where vectors are the point: without them `qmd query` warns "N documents
# (100%) need embeddings". One full corpus measured 23 s on a GPU workstation
# against 6m49s on a fast CPU runner and ~35 min on a slow one — which is why
# the gate no longer pays for it per push.
#
# Two qmd behaviours drive the shape of this file, both measured against qmd 2.9.0
# rather than assumed:
#   - `qmd status`'s `Total:` counts documents across EVERY collection in the
#     store; a store holding a second collection breaks any check that compares
#     `Total:` to this instance's file count. The per-collection `Files:` line
#     under the collection header is the scoped number.
#   - `qmd status` keeps writing after its first section; piping it into a
#     filter that exits early makes the process die with `Error: write EPIPE`.
#     Status output is therefore captured whole, then parsed.
#
# Source this file from an entry script AFTER lib/config.sh: config.sh resolves
# INSTANCE_ROOT from its own caller's directory, so it stays sourced by the entry
# script and not here.

QMD_COLLECTION="${QMD_COLLECTION:-wiki}"

# --- qmd output, captured ----------------------------------------------------

qmd_status_capture() {
    local out
    # Diagnostics go to STDERR: this function's stdout is captured by the caller,
    # so an echo here would land inside the status text instead of the log.
    if ! out=$(qmd status 2>&1); then
        printf 'qmd status failed:\n' >&2
        printf '%s\n' "$out" | sed 's/^/  /' | head -20 >&2
        return 1
    fi
    if [ -z "$out" ] || ! printf '%s\n' "$out" | grep -q "Total:"; then
        printf 'qmd status produced no parseable output\n' >&2
        return 1
    fi
    printf '%s\n' "$out"
}

# $1 = field name; status text on stdin. A missing line is 0 — a complete index
# prints no `Pending:` line at all.
qmd_status_field() {
    local field="$1" line
    line=$(grep -m1 -E "^[[:space:]]*${field}:" || true)
    if [ -z "$line" ]; then
        echo 0
        return 0
    fi
    printf '%s\n' "$line" | sed -E "s/^[[:space:]]*${field}:[[:space:]]*//" | awk '{print $1}'
}

# The scoped count: `Files:` inside this collection's own block, not the store-wide
# `Total:`. A store with two collections reports Total: 4 against Files: 2 each.
qmd_collection_file_count() {
    local name="${1:-wiki}"
    awk -v n="$name" '
        /^[[:space:]]*Collections[[:space:]]*$/ { incol = 1; next }
        incol && $0 ~ "^[[:space:]]+" n "[[:space:]]*[(]" { own = 1; next }
        incol && own && /Files:/ {
            sub(/^.*Files:[[:space:]]*/, ""); gsub(/[^0-9].*$/, ""); print; exit
        }'
}

# --- the tree as qmd sees it -------------------------------------------------

# qmd's scanner skips dot files and dot directories, node_modules/dist/build/
# vendor, and files with no non-whitespace content. Counting anything else makes
# a healthy instance look broken; the exclusions below are what qmd 2.9.0 was
# measured to do on a fixture tree (7 .md files on disk, 2 indexed).
qmd_indexable_md_list() {
    local root="$1" f
    [ -d "$root" ] || return 1
    while IFS= read -r -d '' f; do
        case "${f#"$root"/}" in
            .*|*/.*|node_modules/*|*/node_modules/*|dist/*|*/dist/*|build/*|*/build/*|vendor/*|*/vendor/*) continue ;;
        esac
        [ -s "$f" ] || continue
        grep -q '[^[:space:]]' "$f" 2>/dev/null || continue
        printf '%s\n' "${f#"$root"/}"
    done < <(find "$root" -type f -name '*.md' -print0 2>/dev/null)
}

# Corpus-derived term: a fixed query like "test query" cannot be answered by a
# small or freshly-bootstrapped wiki. Depth-independent on purpose — a wiki whose
# pages sit at wiki/page.md or wiki/a/b/c.md has no wiki/*/*.md to glob.
qmd_derive_term() {
    local root="$1"
    qmd_indexable_md_list "$root" | head -400 |
        while IFS= read -r rel; do
            awk -F': *' '/^title:[[:space:]]*/ {
                v = substr($0, index($0, ":") + 1)
                gsub(/^[[:space:]]+|[[:space:]]+$/, "", v)
                gsub(/^["'"'"']|["'"'"']$/, "", v)
                if (v != "") { print v; exit }
            }' "$root/$rel" 2>/dev/null || true
        done | head -1
}

# --- assertions --------------------------------------------------------------

qmd_prepare() {
    local global_context entity_context concept_context guide_context reference_context
    global_context=$(read_config qmd.global_context)
    entity_context=$(read_config_default qmd.entity_context "")
    concept_context=$(read_config_default qmd.concept_context "")
    guide_context=$(read_config_default qmd.guide_context "")
    reference_context=$(read_config_default qmd.reference_context "")

    echo "Creating wiki collection..."
    qmd collection add "$INSTANCE_ROOT/wiki" --name "$QMD_COLLECTION" --mask "**/*.md" 2>/dev/null \
        || echo "Collection '$QMD_COLLECTION' already exists."

    # Ownership before anything is written: on a shared global store a
    # collection named 'wiki' may belong to another instance, and setting its
    # contexts plus running `qmd update` would mutate that other tree.
    qmd_assert_collection || return 1

    echo "Setting contexts..."
    qmd context add / "$global_context" 2>/dev/null || true
    local pair dir val
    for pair in "entities:$entity_context" "concepts:$concept_context" \
                "guides:$guide_context" "reference:$reference_context"; do
        dir="${pair%%:*}"
        val="${pair#*:}"
        if [ -n "$val" ]; then
            qmd context add "qmd://$QMD_COLLECTION/$dir" "$val" 2>/dev/null || true
        fi
    done

    echo "--- index the tree ---"
    qmd update
}

qmd_assert_collection() {
    local show path pattern expected
    show=$(qmd collection show "$QMD_COLLECTION" 2>&1 || true)
    path=$(printf '%s\n' "$show" | sed -nE 's/^[[:space:]]*Path:[[:space:]]*//p' | head -1)
    pattern=$(printf '%s\n' "$show" | sed -nE 's/^[[:space:]]*Pattern:[[:space:]]*//p' | head -1)

    # qmd canonicalizes at `collection add`; INSTANCE_ROOT comes from a logical
    # pwd. Compare physical to physical, or a symlinked workspace (macOS /tmp,
    # a symlinked home) reds a perfectly healthy instance.
    if [ -d "$INSTANCE_ROOT/wiki" ]; then
        expected=$(cd "$INSTANCE_ROOT/wiki" && pwd -P)
    else
        expected=""
    fi

    if [ ! -d "$INSTANCE_ROOT/wiki" ]; then
        echo "::error::No wiki/ directory at $INSTANCE_ROOT/wiki — nothing to index"
        return 1
    fi
    if [ "$path" != "$expected" ]; then
        echo "::error::Collection '$QMD_COLLECTION' resolves to '${path:-<none>}' — expected '${expected:-<missing wiki/>}'"
        echo "  A stale collection from another instance in this index store would make every"
        echo "  following assertion test a foreign tree. Fix: qmd collection remove $QMD_COLLECTION, then re-run."
        return 1
    fi
    echo "  OK: collection '$QMD_COLLECTION' ($path, mask ${pattern:-<unknown>})"
}

qmd_assert_parity() {
    local status indexed listed on_disk
    if ! status=$(qmd_status_capture); then
        echo "::error::qmd status failed — the index cannot be verified"
        return 1
    fi
    indexed=$(printf '%s\n' "$status" | qmd_collection_file_count "$QMD_COLLECTION")
    if ! listed=$(qmd_indexable_md_list "$INSTANCE_ROOT/wiki"); then
        echo "::error::No wiki/ directory at $INSTANCE_ROOT/wiki — nothing to index"
        return 1
    fi
    on_disk=$(printf '%s\n' "$listed" | grep -c '[^[:space:]]' || true)

    if [ "${indexed:-0}" != "${on_disk:-0}" ]; then
        echo "::error::Index does not cover the tree: $indexed indexed, $on_disk indexable under wiki/"
        # Name the gap instead of leaving it a number: pages qmd should have
        # indexed but did not.
        local gone
        gone=$(comm -23 <(printf '%s\n' "$listed" | sort) <(
            qmd ls "$QMD_COLLECTION" 2>/dev/null | sed -E 's#.*qmd://'"$QMD_COLLECTION"'/##' | grep -v '^$' | sort
        ) | head -5)
        if [ -n "$gone" ]; then
            echo "  not indexed: $(printf '%s\n' "$gone" | tr '\n' ' ')"
        fi
        return 1
    fi
    if [ "${on_disk:-0}" -eq 0 ]; then
        echo "::error::No indexable pages under $INSTANCE_ROOT/wiki — the index has nothing to verify"
        return 1
    fi
    echo "  OK: index covers the tree ($on_disk indexable wiki/**/*.md)"
}

qmd_assert_search() {
    local term result
    term=$(qmd_derive_term "$INSTANCE_ROOT/wiki")
    if [ -z "$term" ]; then
        echo "::error::No wiki page carries a title: line — the index cannot be verified against a corpus with no titles"
        return 1
    fi
    echo "Searching for: $term"
    # Scoped to this collection (another instance's collection in the same store
    # must not be able to satisfy the check) and parsed as JSON, because qmd
    # prints CLI help to stdout with exit 0 when a term looks like a flag.
    result=$(qmd search "$term" --json -n 1 -c "$QMD_COLLECTION" 2>/dev/null || echo "")
    if ! printf '%s\n' "$result" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(1)
sys.exit(0 if d else 1)
' 2>/dev/null; then
        echo "::error::QMD search returned no usable result for '$term'"
        return 1
    fi
    echo "  OK: QMD search verification passed"
}

# WIKI_EMBED_TIMEOUT: minutes, 0 = no cap (default). qmd's own default of 30
# truncates a corpus mid-run and prints a warning while exiting 0; a cap that
# bites is a FAILURE here.
qmd_embed_checked() {
    local timeout="${WIKI_EMBED_TIMEOUT:-0}" log rc=0 flag=""
    log=$(mktemp)
    trap 'rm -f "$log"' RETURN

    if [ "${WIKI_INDEX_EMBED_FORCE:-0}" = "1" ]; then
        flag="--force"
        echo "--- embed (forced rebuild, timeout=${timeout} min) ---"
    else
        echo "--- embed (timeout=${timeout} min, 0 = no cap) ---"
    fi

    qmd embed $flag --timeout "$timeout" 2>&1 | tee "$log" || rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "::error::qmd embed exited $rc"
        return 1
    fi

    local why=""
    if grep -qiE "session expired" "$log"; then
        why="$why session-expired(mid-run-truncation)"
    fi
    if grep -qiE "failed after retries" "$log"; then
        why="$why chunk-failures-after-retries"
    fi
    # Another embed holding the lock makes qmd print "Skipping." and exit 0 —
    # which would otherwise read as a completed embed.
    if grep -qiE "another embed process|skipping" "$log"; then
        why="$why embed-skipped(lock-held)"
    fi

    local status pending vectors
    if ! status=$(qmd_status_capture); then
        echo "::error::qmd status failed after embed — completeness is unverified"
        return 1
    fi
    pending=$(printf '%s\n' "$status" | qmd_status_field Pending)
    vectors=$(printf '%s\n' "$status" | qmd_status_field Vectors)
    if [ "$pending" != "0" ]; then
        why="$why pending($pending docs still need vectors)"
    fi

    if [ -n "$why" ]; then
        echo "::error::QMD embed incomplete:$why"
        echo "  The index is NOT complete; treat this as a hard failure — a silently"
        echo "  truncated index looks healthy to every other check in this pipeline."
        echo "  Raise WIKI_EMBED_TIMEOUT or embed where it can finish (GPU: 23s for this corpus)."
        return 1
    fi
    echo "  OK: embed complete ($vectors vectors, no pending docs)"
}
