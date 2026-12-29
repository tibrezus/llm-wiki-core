#!/usr/bin/env python3
"""Validate every ```mermaid block in wiki/ by rendering it with mmdc.

Usage: validate-mermaid.py <wiki_dir> [puppeteer_config]

Extracts each fenced mermaid block from .md files, writes it to a temp file,
and runs `mmdc` to render-check it. Exits 1 if any block fails to render.

A render costs a full node + puppeteer + Chrome cold start (~2.5 s on the
amd64 runners, ~4.4 s on the 4-vCPU arm64 node — llm-wiki-core #54), so the
checker does two things to stop paying that per block per run:

  * renders uncached blocks concurrently in a bounded thread pool
    (WIKI_MERMAID_JOBS, default min(4, cpu_count));
  * remembers blocks that rendered cleanly in a content-addressed cache
    (WIKI_MERMAID_CACHE, default ~/.cache/wiki-mermaid — restored by the CI
    tool cache). The key hashes the cache salt, the mmdc version, the
    puppeteer config and the block text, so any change re-renders. Only
    passing blocks are cached: a failure always re-renders.

If the headless browser cannot be launched (missing system libraries on
self-hosted runners), the check degrades to a warning rather than failing —
this is an infrastructure issue, not a diagram error.
"""
import concurrent.futures
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

# Bump when the cached verdict's meaning changes (key salt).
CACHE_SALT = "v1"


def extract_mermaid_blocks(md_path: Path):
    """Yield (block_index, content) for each mermaid block."""
    content = md_path.read_text(encoding="utf-8", errors="replace")
    blocks = re.findall(r"```mermaid\n(.*?)```", content, re.DOTALL)
    for i, block in enumerate(blocks, 1):
        yield i, block


def find_chrome():
    """Find a Chrome/Chromium binary in puppeteer cache or system paths."""
    # Check explicit env override first
    p = os.environ.get("PUPPETEER_EXECUTABLE_PATH", "")
    if p and os.path.isfile(p):
        return p
    # Search puppeteer cache
    cache_dirs = [
        os.path.expanduser("~/.cache/puppeteer"),
        "/root/.cache/puppeteer",
        "/home/runner/.cache/puppeteer",
    ]
    for cd in cache_dirs:
        if os.path.isdir(cd):
            for root, _dirs, files in os.walk(cd):
                if "chrome" in files and os.access(os.path.join(root, "chrome"), os.X_OK):
                    return os.path.join(root, "chrome")
    # System chromium
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        try:
            r = subprocess.run(["which", name], capture_output=True, text=True)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
        except Exception:
            pass
    return None


def mmdc_version(env):
    """Version string of the installed mmdc, or 'unknown'.

    Part of the cache key: a mermaid/mmdc upgrade can make a previously
    clean block fail to render, so it must invalidate the cached verdicts.
    """
    try:
        r = subprocess.run(["mmdc", "--version"], capture_output=True, text=True,
                           timeout=15, env=env)
        if r.returncode == 0:
            lines = (r.stdout or r.stderr or "").strip().splitlines()
            if lines:
                return lines[-1].strip()
    except Exception:
        pass
    return "unknown"


def cache_dir():
    """The block-verdict cache directory, or None when disabled."""
    raw = os.environ.get("WIKI_MERMAID_CACHE")
    if raw is None:
        raw = os.path.join(os.path.expanduser("~"), ".cache", "wiki-mermaid")
    raw = raw.strip()
    return Path(raw) if raw else None


def cache_key(block, version, config_digest):
    h = hashlib.sha256()
    for part in (CACHE_SALT, version, config_digest, block):
        h.update(part.encode("utf-8", "replace"))
        h.update(b"\0")
    return h.hexdigest()


def render_jobs():
    raw = os.environ.get("WIKI_MERMAID_JOBS", "").strip()
    if raw:
        try:
            n = int(raw)
            if n > 0:
                return n
        except ValueError:
            pass
    return max(1, min(4, os.cpu_count() or 1))


def render_block(block, puppeteer_config, env):
    """Render one mermaid block. Returns (returncode, first_error_line)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        src = Path(tmpdir) / "block.mmd"
        out = Path(tmpdir) / "out.svg"
        src.write_text(block)
        cmd = ["mmdc", "-i", str(src), "-o", str(out), "--quiet"]
        if puppeteer_config:
            cmd.extend(["-p", puppeteer_config])
        try:
            result = subprocess.run(cmd, capture_output=True, text=True,
                                    timeout=30, env=env)
        except Exception as e:  # timeout, missing binary, ...
            return 1, str(e)
        if result.returncode != 0:
            err = (result.stderr or "").strip()
            return result.returncode, (err.split("\n")[0] if err else "unknown error")
        return 0, ""


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <wiki_dir> [puppeteer_config]", file=sys.stderr)
        sys.exit(2)

    wiki_dir = Path(sys.argv[1])
    puppeteer_config = sys.argv[2] if len(sys.argv) > 2 else None

    if not wiki_dir.is_dir():
        print(f"Error: {wiki_dir} is not a directory", file=sys.stderr)
        sys.exit(2)

    chrome_path = find_chrome()
    env = os.environ.copy()
    if chrome_path:
        env["PUPPETEER_EXECUTABLE_PATH"] = chrome_path

    blocks = []
    for md_path in sorted(wiki_dir.rglob("*.md")):
        for idx, block in extract_mermaid_blocks(md_path):
            blocks.append((md_path, idx, block))
    total = len(blocks)

    config_digest = "none"
    if puppeteer_config:
        try:
            config_digest = hashlib.sha256(Path(puppeteer_config).read_bytes()).hexdigest()
        except OSError:
            config_digest = "unreadable"

    cdir = cache_dir()
    version = mmdc_version(env) if blocks else "unknown"
    cached = 0
    todo = []  # (md_path, idx, block, key)
    for md_path, idx, block in blocks:
        key = cache_key(block, version, config_digest)
        if cdir is not None and (cdir / (key + ".ok")).is_file():
            cached += 1
        else:
            todo.append((md_path, idx, block, key))

    if todo:
        # Probe whether mmdc can launch a browser at all.
        # If not, degrade to a warning (infrastructure issue, not a content issue).
        browser_available = False
        probe_err = "mmdc exited without a diagnostic"
        with tempfile.TemporaryDirectory() as tmpdir:
            probe = Path(tmpdir) / "probe.mmd"
            probe.write_text("graph TD\n  A --> B\n")
            out = Path(tmpdir) / "probe.svg"
            cmd = ["mmdc", "-i", str(probe), "-o", str(out), "--quiet"]
            if puppeteer_config:
                cmd.extend(["-p", puppeteer_config])
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, env=env)
                browser_available = r.returncode == 0
                if not browser_available:
                    lines = (r.stderr or r.stdout or "").strip().splitlines()
                    if lines:
                        probe_err = lines[0]
            except Exception as e:
                probe_err = str(e)

        if not browser_available:
            print("WARNING: headless browser unavailable — mermaid render check skipped.")
            print("This is an infrastructure issue on the runner, not a diagram error.")
            print(f"chrome binary: {chrome_path or 'NOT FOUND (puppeteer cache empty and no system chromium)'}")
            print(f"probe failure: {probe_err}")
            print("Install Chrome/Chromium and its system libraries on the runner to enable render validation.")
            sys.exit(0)

        failures = []
        jobs = min(render_jobs(), len(todo))
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = {
                pool.submit(render_block, block, puppeteer_config, env): (md_path, idx, key)
                for md_path, idx, block, key in todo
            }
            for fut in concurrent.futures.as_completed(futures):
                md_path, idx, key = futures[fut]
                try:
                    rc, err_line = fut.result()
                except Exception as e:  # pragma: no cover - defensive
                    rc, err_line = 1, str(e)
                if rc == 0:
                    if cdir is not None:
                        try:
                            cdir.mkdir(parents=True, exist_ok=True)
                            tmp = cdir / (key + ".tmp")
                            tmp.write_text("")
                            tmp.replace(cdir / (key + ".ok"))
                        except OSError:
                            pass
                else:
                    failures.append((md_path, idx, err_line))

        if failures:
            for md_path, idx, err_line in sorted(failures, key=lambda f: (str(f[0]), f[1])):
                rel = md_path.relative_to(wiki_dir.parent) if md_path.parent != wiki_dir.parent else md_path
                print(f"  FAIL: {rel} (block {idx})", file=sys.stderr)
                print(f"        {err_line}", file=sys.stderr)
            print(f"\n{len(failures)}/{total} mermaid blocks failed to render", file=sys.stderr)
            sys.exit(1)

    if cached:
        print(f"  ({total - cached} rendered, {cached} from cache)")
    print(f"OK ({total} mermaid block(s) validated)")


if __name__ == "__main__":
    main()
