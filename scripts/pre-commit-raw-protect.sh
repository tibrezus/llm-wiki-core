#!/usr/bin/env bash
set -euo pipefail

# raw/ holds curated source documents: immutable once placed.
#
# The carve-out is `raw/arch/`, and it is the SAME carve-out the lint pipeline
# applies (scripts/ci-lint.sh, "raw/ immutability": `grep -vE '^raw/arch/'`,
# "legitimate RIG additions"). Those files — rig.db, the Architecture-* pages
# and the derived LikeC4 `model.c4` — are re-derived from each project's RIG
# package by the arch workflow's own commit path, so a regenerated artifact
# has to be committable. Before this, the hook allowed only DELETIONS of
# raw/arch/**/rig.db and refused every other raw/arch change: the local gate
# blocked a path CI blesses, which is how the llm-wiki #12 artifact got fixed
# in CI but nowhere a human could stage it. One rule, stated once per layer,
# identical in both.
#
# DELETIONS ARE ALLOWED OUTSIDE raw/arch/ TOO, and for the same reason the two
# layers must agree: a misplaced source (a snapshot of a living repo, which
# belongs as a `<repo>@<sha>` citation) has to be removable, or the wrong copy
# is permanent. The rule is "never rewrite the evidence", not "never remove
# it". `--diff-filter=d` excludes deleted paths from the check.
#
# Everything else under raw/ stays immutable: an edit there is a silent
# rewrite of the evidence the wiki cites.
changed=$(git diff --cached --diff-filter=d --name-only raw/)
violations=""
while IFS= read -r f; do
    [ -n "$f" ] || continue
    case "$f" in
        raw/arch/*) continue ;;
    esac
    violations="${violations}${f}"$'\n'
done <<< "$changed"
if [ -n "$violations" ]; then
    echo "ERROR: never modify files in raw/ (outside raw/arch/): $violations"
    exit 1
fi
