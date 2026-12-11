#!/usr/bin/env bash
# mdlint.sh — the wiki's obsidian-link lint, in ONE place.
#
# Both gates call this script: .llm-wiki/scripts/ci-lint.sh (CI) and the
# instance's pre-commit hook (.pre-commit-config.yaml). They must not carry
# their own invocation. When they each had one, CI filtered `std-internal-link`
# and the hook did not — so the hook rejected EVERY commit touching wiki/,
# because the vault uses [text](path.md) links on purpose and hundreds of
# pre-existing findings matched. A local gate stricter than CI is not a
# stricter gate, it is a broken one: contributors route around it.
#
# Filtered rules live here and only here.

set -euo pipefail

# The vault uses standard markdown links for platform rendering
# (Codeberg/GitHub/Forgejo render [text](path.md); [[wikilinks]] do not), and
# the llm-wiki skill records that as this repo's convention. The rule that
# demands wikilinks is therefore filtered; every other mdlint rule applies.
FILTERED_RULES="std-internal-link"

TARGET="${1:-wiki/}"
VAULT="${2:-wiki/}"

if [ ! -d "$TARGET" ]; then
    echo "mdlint: no $TARGET directory (run from the instance root)" >&2
    exit 1
fi

if ! command -v mdlint >/dev/null 2>&1; then
    echo "mdlint: 'mdlint' not on PATH — install it, or let the pre-commit hook provide it" >&2
    exit 1
fi

# `|| true`: mdlint exits non-zero when it finds anything. The verdict is
# made below, after filtering — not from mdlint's own exit code.
raw=$(mdlint "$TARGET" --vault "$VAULT" --severity error --format json 2>/dev/null || true)

if [ -z "$raw" ]; then
    echo "mdlint: no findings"
    exit 0
fi

# Output is parsed as JSON, never grepped: a rule name appearing inside a
# message must not change the verdict. Unparseable output FAILS — an
# unreadable check is not an empty one.
printf '%s\n' "$raw" | python3 -c '
import json, sys

filtered = set(sys.argv[1].split())
try:
    data = json.loads(sys.stdin.read().strip())
except Exception:
    print("mdlint: output was not parseable JSON — cannot decide", file=sys.stderr)
    sys.exit(1)

if isinstance(data, dict):
    data = data.get("findings") or data.get("results") or []

kept, dropped = [], 0
for e in data:
    if e.get("rule") in filtered:
        dropped += 1
    else:
        kept.append(e)

if dropped:
    print("mdlint: %d finding(s) filtered as %s (markdown links are this wiki'"'"'s convention)"
          % (dropped, ", ".join(sorted(filtered))))

if kept:
    print("mdlint: %d finding(s) to fix:" % len(kept))
    for e in kept:
        loc = e.get("file", "?")
        if e.get("line") is not None:
            loc += ":" + str(e.get("line"))
        print("  %s [%s] %s" % (loc, e.get("rule", "?"), e.get("message", "")))
    sys.exit(1)

print("mdlint: clean")
' "$FILTERED_RULES"
