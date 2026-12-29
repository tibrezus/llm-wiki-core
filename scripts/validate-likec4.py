#!/usr/bin/env python3
"""Validate every LikeC4 model under raw/arch/ with `likec4 validate`.

Usage: validate-likec4.py <raw_arch_dir> [jobs]

Each `likec4 validate` boots a node + wasm workspace (~3 s per model; the
rezuscloud wiki's 9 models took 28 s serially — llm-wiki-core #54), so models
are validated concurrently in a bounded thread pool (LIKEC4_JOBS, default
min(4, cpu_count)). Output is printed in sorted model order; exits 1 if any
model fails to validate.

Unlike `likec4 format --check` (always exit 0), `validate` exits non-zero on
syntax and semantic errors — that is why this gate uses it.
"""
import concurrent.futures
import os
import subprocess
import sys
from pathlib import Path


def validate_jobs():
    raw = os.environ.get("LIKEC4_JOBS", "").strip()
    if raw:
        try:
            n = int(raw)
            if n > 0:
                return n
        except ValueError:
            pass
    return max(1, min(4, os.cpu_count() or 1))


def validate_one(c4dir):
    """Validate one workspace directory. Returns (ok, output)."""
    try:
        r = subprocess.run(["likec4", "validate", str(c4dir)],
                           capture_output=True, text=True, timeout=300)
    except Exception as e:  # timeout, missing binary, ...
        return False, str(e)
    return r.returncode == 0, (r.stdout or "") + (r.stderr or "")


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <raw_arch_dir>", file=sys.stderr)
        sys.exit(2)

    root = Path(sys.argv[1])
    # find raw/arch -mindepth 2 -name 'model.c4': skip a model.c4 directly in
    # raw_arch_dir itself (each project lives in its own subdirectory).
    models = []
    if root.is_dir():
        for p in sorted(root.rglob("model.c4")):
            rel = p.relative_to(root)
            if len(rel.parts) >= 2:
                models.append(p)

    if not models:
        print("OK (no .c4 model files)")
        return

    jobs = min(validate_jobs(), len(models))
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {pool.submit(validate_one, p.parent): p for p in models}
        for fut in concurrent.futures.as_completed(futures):
            p = futures[fut]
            try:
                results[p] = fut.result()
            except Exception as e:  # pragma: no cover - defensive
                results[p] = (False, str(e))

    failed = False
    for p in models:
        ok, out = results[p]
        print(f"  checking {p}")
        out = out.rstrip("\n")
        if out:
            print(out)
        if not ok:
            failed = True
            print(f"::error::LikeC4 model validation failed for {p}")
    if failed:
        sys.exit(1)
    print(f"OK ({len(models)} model file(s))")


if __name__ == "__main__":
    main()
