"""Tests for generate_ci_workflow and the install cache it depends on.

The generated wiki-ci.yml caches the installed tool prefixes, because on a
fresh CI container the installs dwarf the gates (measured on the codeberg
instance: ~112 s of a 197 s lint job, 32 s of a 49 s index job). These tests
pin the properties that make that cache work, and the ones whose absence
would make it silently decorative:

  1. Both jobs (lint, index) restore the cache, with the platform's cache
     action URL, and the index job's key matches lint's (needs: lint).
  2. The cached paths include the CI npm prefix the installers use; a cache
     that carries ~/.npm-global while installs land in the node toolcache
     prefix saves nothing.
  3. The key keeps GitHub's `${{ ... }}` expressions intact — the generator
     writes through an unquoted heredoc, where an unescaped `${{` would be
     eaten by bash and ship a key with no OS/arch/lockfile scope.
  4. In CI `npm install -g` targets $HOME/.npm-global; locally it does not
     (a dev machine keeps system-wide installs).
  5. Chrome's apt system deps run even when the cache supplied mmdc — they
     are container-image state, not a cacheable directory.
"""

import os
import stat
import subprocess
import tempfile
import unittest


REPO = subprocess.run(
    ["git", "rev-parse", "--show-toplevel"],
    capture_output=True, text=True, check=True,
).stdout.strip()


def generate(platform="forgejo", node_version="20"):
    """Generate the workflow for a platform, return its text."""
    with tempfile.TemporaryDirectory() as tmp:
        script = (
            f'source "{REPO}/scripts/lib/generate.sh"\n'
            f'generate_ci_workflow "{tmp}" "ubuntu-latest" "{node_version}" "{platform}"\n'
        )
        subprocess.run(["bash", "-c", script], check=True)
        for wf_dir in (".github/workflows", ".forgejo/workflows", ".gitea/workflows"):
            path = os.path.join(tmp, wf_dir, "wiki-ci.yml")
            if os.path.exists(path):
                with open(path) as f:
                    return f.read()
    raise AssertionError("no workflow generated")


def run_shell(script, env_extra=None):
    """Run a bash snippet with extra env, return (rc, stdout, stderr)."""
    env = dict(os.environ)
    # Tests must not inherit the CI marker from the test runner itself.
    env.pop("GITHUB_ACTIONS", None)
    env.pop("WIKI_NPM_PREFIX", None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        ["bash", "-c", f'source "{REPO}/scripts/lib/install-tools.sh"\n{script}'],
        capture_output=True, text=True, env=env,
    )


class GenerateCiWorkflowTest(unittest.TestCase):
    PLATFORM_ACTIONS = {
        "github": "actions/cache@v4",
        "forgejo": "https://code.forgejo.org/actions/cache@v4",
        "gitea": "https://gitea.com/actions/cache@v4",
    }

    def test_both_jobs_cache_with_platform_action(self):
        content = generate("forgejo")
        self.assertEqual(content.count("name: Cache tool installs"), 2)
        self.assertEqual(content.count(self.PLATFORM_ACTIONS["forgejo"]), 2)
        # The lint job comes before the index job, and index still needs lint.
        self.assertLess(content.index("  lint:"), content.index("  index:"))
        self.assertIn("needs: lint", content)

    def test_cache_action_url_per_platform(self):
        for platform, action in self.PLATFORM_ACTIONS.items():
            content = generate(platform)
            self.assertIn(f"uses: {action}", content, msg=platform)

    def test_cached_paths_cover_the_ci_install_prefixes(self):
        content = generate("forgejo")
        for path in ("~/.npm-global", "~/.cache/puppeteer",
                     "~/.cache/pip", "~/.local"):
            self.assertIn(path, content)

    def test_key_keeps_github_expressions_and_is_shared(self):
        content = generate("github", node_version="22")
        self.assertIn(
            "key: wiki-tools-22-${{ runner.os }}-${{ runner.arch }}-v1-${{ hashFiles('package-lock.json') }}",
            content)
        self.assertIn("restore-keys: |\n            wiki-tools-22-${{ runner.os }}-${{ runner.arch }}-v1-", content)
        # Same key in both jobs: index restores what lint saved.
        self.assertEqual(content.count("key: wiki-tools-22-"), 2)


class NpmGlobalPrefixTest(unittest.TestCase):
    def test_ci_installs_into_home_relative_prefix(self):
        r = run_shell('npm_global_prefix', {"GITHUB_ACTIONS": "true", "HOME": "/tmp/h"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "/tmp/h/.npm-global")

    def test_local_keeps_the_default_prefix(self):
        r = run_shell('npm_global_prefix')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "")

    def test_explicit_override_wins(self):
        r = run_shell('npm_global_prefix',
                      {"GITHUB_ACTIONS": "true", "WIKI_NPM_PREFIX": "/opt/tools"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "/opt/tools")

    def test_install_passes_prefix_only_in_ci(self):
        with tempfile.TemporaryDirectory() as tmp:
            npm = os.path.join(tmp, "npm")
            with open(npm, "w") as f:
                f.write('#!/bin/sh\necho "$@"\n')
            os.chmod(npm, os.stat(npm).st_mode | stat.S_IEXEC)
            base = {"HOME": tmp, "PATH": f"{tmp}:{os.environ['PATH']}"}
            r = run_shell('npm_install_global likec4', {**base, "GITHUB_ACTIONS": "true"})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip(), f"install -g --prefix {tmp}/.npm-global likec4")
            r = run_shell('npm_install_global likec4', base)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip(), "install -g likec4")


class ChromeDepsOnCacheHitTest(unittest.TestCase):
    """A cache hit skips the npm install, never the container-image deps."""

    def test_apt_deps_still_run_when_mmdc_and_chrome_are_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = os.path.join(tmp, "bin")
            os.makedirs(bin_dir)
            calls = os.path.join(tmp, "calls")

            def stub(name, body):
                path = os.path.join(bin_dir, name)
                with open(path, "w") as f:
                    f.write("#!/bin/sh\n" + body)
                os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)

            stub("mmdc", "exit 0\n")
            stub("id", "echo 0\n")  # root path: apt-get directly, no sudo
            stub("npm", f'echo "npm $@" >> {calls}\n')
            stub("npx", f'echo "npx $@" >> {calls}\n')
            stub("apt-get", f'echo "apt-get $@" >> {calls}\n')

            chrome = os.path.join(tmp, ".cache/puppeteer/chrome/1/chrome-linux64/chrome")
            os.makedirs(os.path.dirname(chrome))
            open(chrome, "w").close()

            env = {
                "HOME": tmp,
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "GITHUB_ACTIONS": "true",
            }
            r = run_shell("install_mermaid_cli", env)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(calls) as f:
                log = f.read()
            self.assertIn("apt-get install", log)
            self.assertNotIn("npm install", log)
            self.assertNotIn("npx ", log)


if __name__ == "__main__":
    unittest.main()
