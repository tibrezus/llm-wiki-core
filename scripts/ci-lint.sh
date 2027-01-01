#!/usr/bin/env bash
set -euo pipefail

# Lint pipeline — installs tools and runs all validators.
# Called by the reusable lint workflow and usable locally.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LIB_DIR="$SCRIPT_DIR/lib"
source "$LIB_DIR/config.sh"
source "$LIB_DIR/install-tools.sh"

require_config
cd "$INSTANCE_ROOT"

echo "=== LLM Wiki Lint Pipeline ==="
echo "Instance root: $INSTANCE_ROOT"

# Path first, install second: the presence guards in install_all_lint_tools only
# skip an install when the directories that can already hold the tool (the CI
# npm prefix a restored runner cache filled, ~/.local/bin) are on PATH when
# they look. Then again after: a cold install just created the prefix dir.
configure_path
install_all_lint_tools
configure_path

# Ensure pip user bin is on PATH for this shell too
export PATH="$HOME/.local/bin:$PATH"

# --- Parallel gate groups ------------------------------------------------
# With the tool cache restored (llm-wiki-core #46) the wall time is the gates
# themselves. Independent gates run concurrently in two groups (#54 measured
# a warm lint job: markdownlint 9 s + mdlint 2.5 s + remark 6 s serial,
# mermaid 67 s + likec4 5 s serial). Each gate writes its output to a log and
# its exit status is read per pid — a bare `wait` would only report the last
# job of the group.
GATE_TMP=$(mktemp -d)
trap 'rm -rf "$GATE_TMP"' EXIT

echo ""
echo "--- markdownlint / mdlint-obsidian / remark frontmatter (parallel) ---"
markdownlint-cli2 "wiki/**/*.md" "index.md" "log.md" >"$GATE_TMP/markdownlint.log" 2>&1 &
MARKDOWNLINT_PID=$!
# One implementation, shared with the pre-commit hook — see scripts/mdlint.sh,
# which owns the filter list. Do not inline an invocation here.
bash "$SCRIPT_DIR/mdlint.sh" >"$GATE_TMP/obsidian.log" 2>&1 &
MDLINT_PID=$!
npx remark wiki/ --frail >"$GATE_TMP/remark.log" 2>&1 &
REMARK_PID=$!

MDLINT_FAILED=0
MARKDOWNLINT_FAILED=0
REMARK_FAILED=0
wait "$MARKDOWNLINT_PID" || MARKDOWNLINT_FAILED=1
wait "$MDLINT_PID" || MDLINT_FAILED=1
wait "$REMARK_PID" || REMARK_FAILED=1

echo ""
echo "--- markdownlint ---"
cat "$GATE_TMP/markdownlint.log"

echo ""
echo "--- mdlint-obsidian ---"
cat "$GATE_TMP/obsidian.log"

echo ""
echo "--- remark frontmatter schema ---"
cat "$GATE_TMP/remark.log"

if [ "$MARKDOWNLINT_FAILED" -eq 1 ]; then
    echo "::error::markdownlint failed"
    exit 1
fi
if [ "$MDLINT_FAILED" -eq 1 ]; then
    echo "::error::mdlint-obsidian failed"
    exit 1
fi
if [ "$REMARK_FAILED" -eq 1 ]; then
    echo "::error::remark frontmatter schema failed"
    exit 1
fi

echo ""
echo "--- unique filenames ---"
dups=$(find wiki/ -name "*.md" -exec basename {} \; | sort | uniq -d)
if [ -n "$dups" ]; then
    echo "::error::Duplicate filenames in wiki/: $dups"
    exit 1
fi
echo "OK"

echo ""
echo "--- mermaid + likec4 validation (parallel) ---"
# Extract every ```mermaid block from wiki pages and render-check it with mmdc
# (validate-mermaid.py renders uncached blocks concurrently and caches passing
# verdicts); validate LikeC4 models under raw/arch/ with `likec4 validate`
# (validate-likec4.py validates the models concurrently — `format --check`
# always exits 0 and is not a gate). The two gates are independent, so they
# share one parallel group.
python3 "$SCRIPT_DIR/validate-mermaid.py" wiki/ "$INSTANCE_ROOT/.llm-wiki/scripts/lib/puppeteer-config.json" >"$GATE_TMP/mermaid.log" 2>&1 &
MERMAID_PID=$!
python3 "$SCRIPT_DIR/validate-likec4.py" raw/arch >"$GATE_TMP/likec4.log" 2>&1 &
LIKEC4_PID=$!

MERMAID_FAILED=0
LIKEC4_FAILED=0
wait "$MERMAID_PID" || MERMAID_FAILED=1
wait "$LIKEC4_PID" || LIKEC4_FAILED=1

echo ""
echo "--- mermaid diagram validation ---"
cat "$GATE_TMP/mermaid.log"

echo ""
echo "--- likec4 model validation ---"
cat "$GATE_TMP/likec4.log"

if [ "$MERMAID_FAILED" -eq 1 ]; then
    echo "::error::Mermaid diagram validation failed"
    exit 1
fi
if [ "$LIKEC4_FAILED" -eq 1 ]; then
    echo "::error::LikeC4 model validation failed"
    exit 1
fi

echo ""
echo "--- raw/ immutability ---"
# raw/ holds curated source documents that must NEVER be modified once placed.
# The single exception is raw/arch/ — that subdirectory holds CI-fetched /
# agent-regenerated Repository Intelligence Graphs (RIG JSONs) used by the
# LC4 architecture workflow. RIGs are intentionally refreshed over time, so
# they are exempt from the immutability rule.
#
# DELETIONS ARE ALLOWED. A source parked in raw/ that turns out to be
# misplaced (e.g. a snapshot of a living repo, which belongs as a
# `<repo>@<sha>` citation instead) must be removable — otherwise the wrong
# copy is permanent. The rule is "never rewrite the evidence", not "never
# remove it": an in-place edit is a silent rewrite of what the wiki cites, a
# deletion is an explicit, reviewable correction. `--diff-filter=d` excludes
# deleted paths (d = deleted) from the check.
#
# This check only runs on pull/merge requests. PR/MR checkouts (actions/
# checkout, Forgejo Actions, GitLab CI) fetch only the PR ref by default and
# leave the base branch absent, which would make `git diff origin/main...HEAD`
# fail with 'bad revision'. We therefore resolve the base branch name from
# platform-specific env vars and fetch it explicitly before diffing.

base_ref=""
# GitHub Actions + Forgejo Actions (Gitea) — pull_request events
if [ -z "$base_ref" ] && [ -n "${GITHUB_BASE_REF:-}" ]; then
    base_ref="$GITHUB_BASE_REF"
fi
# GitLab CI — merge_request_event
if [ -z "$base_ref" ] && [ -n "${CI_MERGE_REQUEST_TARGET_BRANCH_NAME:-}" ]; then
    base_ref="$CI_MERGE_REQUEST_TARGET_BRANCH_NAME"
fi
# Bitbucket Pipelines / generic fallbacks
if [ -z "$base_ref" ] && [ -n "${BITBUCKET_PR_DESTINATION_BRANCH:-}" ]; then
    base_ref="$BITBUCKET_PR_DESTINATION_BRANCH"
fi

if [ -n "$base_ref" ]; then
    # Make the base branch locally resolvable (shallow-checkout safe). Best
    # effort: if the fetch fails (offline runner, restricted refspec, etc.) we
    # fall through to the rev-parse guard rather than failing the pipeline.
    git fetch --depth=1 origin "$base_ref" >/dev/null 2>&1 || true
    base="origin/$base_ref"
    if git rev-parse --verify --quiet "$base" >/dev/null; then
        # Changed raw/ files, EXCLUDING raw/arch/ (legitimate RIG additions)
        # and EXCLUDING deletions (--diff-filter=d: removing a misplaced
        # source is the sanctioned correction, rewriting one never is).
        changed=$(git diff --diff-filter=d --name-only "${base}...HEAD" -- raw/ | grep -vE '^raw/arch/' || true)
        if [ -n "$changed" ]; then
            echo "::error::Files in raw/ (outside raw/arch/) must not be modified: $changed"
            exit 1
        fi
    else
        echo "::warning::raw/ immutability check skipped: base ref '$base' not resolvable"
    fi
fi
echo "OK"

echo ""
echo "--- repo size guard ---"
# Binaries must be git-lfs tracked: git keeps every committed byte forever, so
# a large binary committed N times is N × size of unremovable history.
# Delegated to its own script (also runnable locally + unit-tested).
BASE_REF="${base:-}" bash "$SCRIPT_DIR/check-repo-size.sh"

echo ""
echo "--- wiki health check ---"
python3 .llm-wiki/scripts/wiki-health.py wiki/

echo ""
echo "--- page size ---"
# Each wiki/ page should be absorbable in a single glance. Over-limit pages
# emit an annotation nudging shrink/split; fails CI only when
# pages.size_strict is true (default: warn).
python3 "$SCRIPT_DIR/validate-page-size.py" wiki/ "$CONFIG_FILE"

echo ""
echo "--- RIG compliance audit (paper: arXiv:2601.10112) ---"
# Audit every committed RIG against the paper's standard.
# ERROR-level checks (correctness) are gating — they indicate structural
# defects (duplicate IDs, dangling refs, circular deps).
# WARN-level checks (evidence, tests, aggregators) are informational —
# we are working towards full compliance but do not block on them.
# Guard with [ -d ]: `find raw/arch` exits non-zero (and under `set -euo
# pipefail` aborts the pipeline) when raw/arch/ is absent — i.e. on any
# instance without architecture projects. Only count if the dir exists.
RIG_COUNT=0
if [ -d raw/arch ]; then
    RIG_COUNT=$(find raw/arch -name 'rig.json' 2>/dev/null | wc -l)
fi
if [ "$RIG_COUNT" -gt 0 ]; then
    # RC captured via ||: under `set -euo pipefail` a bare assignment after
    # the command never runs when the python exits non-zero — the pipeline
    # would abort before the ERROR-level gate below could emit its message.
    RC=0
    python3 .llm-wiki/scripts/arch/rig-compliance.py --all raw/arch/ 2>&1 || RC=$?
    # Exit 1 only if the auditor found ERROR-level issues (exit code 1).
    # Exit code 0 = warnings only, 2 = --strict (not used here).
    if [ "$RC" -eq 1 ]; then
        echo "::error::RIG compliance audit found structural errors"
        exit 1
    elif [ "$RC" -ne 0 ]; then
        echo "::error::RIG compliance audit failed (exit $RC)"
        exit "$RC"
    fi
    echo "OK ($RIG_COUNT RIG file(s) audited)"
else
    echo "OK (no RIG files)"
fi

echo ""
echo "=== Lint Pipeline Complete ==="
