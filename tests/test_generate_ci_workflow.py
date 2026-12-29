"""Tests for generate_ci_workflow and the install cache it depends on.

The generated wiki-ci.yml caches the installed tool prefixes, because on a
fresh CI container the installs dwarf the gates (measured on the codeberg
instance: ~112 s of a 197 s lint job, 32 s of a 49 s index job). These tests
pin the properties that make that cache work, and the ones whose absence
would make it silently decorative:

  1. Both jobs (lint, index) restore the cache, with the platform's cache
     action URL, and each has its own primary key sharing one restore-key
     prefix (index restores lint's cache; index also saves qmd).
  2. The cached paths include the CI npm prefix and pip user site the
     installers use; a cache that carries ~/.npm-global while installs land in
     the node toolcache prefix saves nothing. Chrome is cached by subtree only
     (chrome-headless-shell is never launched).
  3. The key keeps GitHub's `${{ ... }}` expressions intact — the generator
     writes through an unquoted heredoc, where an unescaped `${{` would be
     eaten by bash and ship a key with no OS/arch/lockfile scope.
  4. In CI `npm install -g` targets $HOME/.npm-global; locally it does not
     (a dev machine keeps system-wide installs).
  5. Chrome's apt system deps still run when the cache supplied mmdc — they
     are container-image state, not a cacheable directory — with a dpkg fast
     path when the image already has every package.
  6. install-python-deps.sh prefers the pip user site (cached) over the system
     site (ephemeral).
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
        for path in ("~/.npm-global", "~/.cache/puppeteer/chrome",
                     "~/.cache/wiki-mermaid", "~/.cache/chrome-deps",
                     "~/.cache/pip", "~/.local"):
            self.assertIn(path, content)
        # Only the chrome/ subtree: the headless shell is never launched and
        # was 283 MB of the 692 MB puppeteer tree.
        self.assertNotIn("~/.cache/puppeteer\n", content)
        self.assertNotIn("~/.cache/puppeteer/chrome-headless-shell", content)

    def test_key_keeps_github_expressions_and_jobs_are_isolated(self):
        content = generate("github", node_version="22")
        for job in ("lint", "index"):
            self.assertIn(
                f"key: wiki-tools-22-${{{{ runner.os }}}}-${{{{ runner.arch }}}}-v5-{job}-${{{{ hashFiles('package-lock.json') }}}}\n",
                content)
            self.assertIn(
                f"restore-keys: |\n            wiki-tools-22-${{{{ runner.os }}}}-${{{{ runner.arch }}}}-v5-{job}-",
                content)

    def test_index_job_does_not_cache_the_lint_tools_or_chrome(self):
        content = generate("forgejo")
        lint_job, index_job = content.split("  index:", 1)
        self.assertIn("~/.cache/puppeteer/chrome", lint_job)
        self.assertNotIn("~/.cache/puppeteer/chrome", index_job)
        # The mermaid block verdicts and the Chrome-deps payload are lint-only.
        for path in ("~/.cache/wiki-mermaid", "~/.cache/chrome-deps"):
            self.assertIn(path, lint_job)
            self.assertNotIn(path, index_job)

    def test_workflow_does_not_run_npm_ci_itself(self):
        # ci-lint.sh's install_remark_deps is the one npm ci; the workflow ran
        # it and then the pipeline ran it again (llm-wiki-core #54).
        content = generate("forgejo")
        self.assertNotIn("Install npm dependencies", content)
        self.assertNotIn("npm ci", content)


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

    def _run(self, dpkg_rc):
        tmp = tempfile.mkdtemp()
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
        stub("dpkg", f"exit {dpkg_rc}\n")

        chrome = os.path.join(tmp, ".cache/puppeteer/chrome/1/chrome-linux64/chrome")
        os.makedirs(os.path.dirname(chrome))
        open(chrome, "w").close()

        env = {
            "HOME": tmp,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "GITHUB_ACTIONS": "true",
        }
        self.r = run_shell("install_mermaid_cli", env)
        log = ""
        if os.path.exists(calls):
            with open(calls) as f:
                log = f.read()
        return log

    def test_apt_deps_still_run_when_mmdc_and_chrome_are_cached(self):
        log = self._run(dpkg_rc=1)  # a lib is missing
        self.assertEqual(self.r.returncode, 0, self.r.stderr)
        self.assertIn("apt-get install", log)
        self.assertNotIn("npm install", log)
        self.assertNotIn("npx ", log)

    def test_installed_libs_skip_apt(self):
        log = self._run(dpkg_rc=0)  # every lib already in the image
        self.assertEqual(self.r.returncode, 0, self.r.stderr)
        self.assertNotIn("apt-get", log)
        self.assertNotIn("npm install", log)


class PythonDepsUserSiteTest(unittest.TestCase):
    """pyyaml must land in the cached user site, not the system site."""

    def test_user_site_variant_is_tried_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = os.path.join(tmp, "bin")
            os.makedirs(bin_dir)
            marker = os.path.join(tmp, "installed")
            calls = os.path.join(tmp, "calls")
            py = os.path.join(bin_dir, "python3")
            with open(py, "w") as f:
                f.write(
                    "#!/bin/sh\n"
                    f'if [ "$1" = "-c" ]; then [ -f {marker} ]; exit $?; fi\n'
                    f'echo "$@" >> {calls}\n'
                    f'touch {marker}\n'
                )
            os.chmod(py, os.stat(py).st_mode | stat.S_IEXEC)
            env = {"HOME": tmp, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
            r = subprocess.run(
                ["bash", f"{REPO}/scripts/install-python-deps.sh", "pyyaml"],
                capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(calls) as f:
                log = f.read()
            self.assertEqual(log.strip(),
                             "-m pip install --user --break-system-packages pyyaml")



class RemarkDepsGuardTest(unittest.TestCase):
    """llm-wiki-core #54: the workflow's npm ci step is gone, and a second
    install_remark_deps in the same checkout skips on the lockfile marker."""

    def test_second_install_is_skipped_until_the_lockfile_changes(self):
        tmp = tempfile.mkdtemp()
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(bin_dir)
        calls = os.path.join(tmp, "calls")
        npm = os.path.join(bin_dir, "npm")
        with open(npm, "w") as f:
            f.write("#!/bin/sh\n"
                    f'echo "$@" >> {calls}\n'
                    "mkdir -p node_modules/.bin\n"
                    "printf '#!/bin/sh\\nexit 0\\n' > node_modules/.bin/remark\n"
                    "chmod +x node_modules/.bin/remark\n")
        os.chmod(npm, os.stat(npm).st_mode | stat.S_IEXEC)
        with open(os.path.join(tmp, "package-lock.json"), "w") as f:
            f.write('{"lockfileVersion": 3}\n')
        env = {"HOME": tmp, "PATH": f"{bin_dir}:{os.environ['PATH']}"}

        r1 = run_shell(f'cd "{tmp}" && install_remark_deps', env)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(open(calls).read().splitlines(), ["ci"])

        r2 = run_shell(f'cd "{tmp}" && install_remark_deps', env)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("present — skipped", r2.stdout)
        self.assertEqual(len(open(calls).read().splitlines()), 1,
                         "the matching marker must skip the second npm ci")

        # A lockfile change invalidates the marker.
        with open(os.path.join(tmp, "package-lock.json"), "w") as f:
            f.write('{"lockfileVersion": 3, "packages": {}}\n')
        r3 = run_shell(f'cd "{tmp}" && install_remark_deps', env)
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual(len(open(calls).read().splitlines()), 2,
                         "a changed lockfile must re-install")



class ChromeDepsPayloadCacheTest(unittest.TestCase):
    """llm-wiki-core #54: the installed apt payload is cached and restored into
    / on a later job, keyed by image + arch + package list."""

    def _run(self, tmp, payload_key=None, ldconfig_ok=True):
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(bin_dir, exist_ok=True)
        calls = os.path.join(tmp, "calls")

        def stub(name, body):
            path = os.path.join(bin_dir, name)
            with open(path, "w") as f:
                f.write("#!/bin/sh\n" + body)
            os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)

        stub("id", "echo 0\n")
        stub("dpkg", "exit 1\n")  # every lib reported missing
        stub("apt-get", f'echo "apt-get $@" >> {calls}\n')
        if ldconfig_ok:
            stub("ldconfig", 'if [ "$1" = "-p" ]; then\n'
                             '  echo "libnss3.so (libc6) => /usr/lib/libnss3.so"\n'
                             '  echo "libgbm.so (libc6) => /usr/lib/libgbm.so"\n'
                             'fi\n')
        else:
            stub("ldconfig", "exit 0\n")
        os.makedirs(os.path.join(tmp, "root"), exist_ok=True)
        if payload_key:
            import io as _io
            import tarfile
            cdir = os.path.join(tmp, ".cache", "chrome-deps")
            os.makedirs(cdir, exist_ok=True)
            with tarfile.open(os.path.join(cdir, payload_key + ".tar.gz"), "w:gz") as tf:
                data = b"lib"
                info = tarfile.TarInfo("usr/lib/libnss3.so")
                info.size = len(data)
                tf.addfile(info, _io.BytesIO(data))
        env = {"HOME": tmp, "PATH": f"{bin_dir}:{os.environ['PATH']}",
               "WIKI_CHROME_DEPS_KEY": "testkey",
               "WIKI_CHROME_DEPS_ROOT": os.path.join(tmp, "root")}
        r = run_shell("install_chrome_system_deps", env)
        log = open(calls).read() if os.path.exists(calls) else ""
        return r, log

    def test_cached_payload_is_restored_without_apt(self):
        with tempfile.TemporaryDirectory() as tmp:
            r, log = self._run(tmp, payload_key="testkey")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("restored from cache", r.stdout)
            self.assertNotIn("apt-get", log)
            self.assertTrue(os.path.isfile(os.path.join(tmp, "root", "usr", "lib", "libnss3.so")),
                            "the payload must land under the root")

    def test_missing_payload_key_falls_back_to_apt(self):
        with tempfile.TemporaryDirectory() as tmp:
            r, log = self._run(tmp, payload_key="otherkey")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("restored from cache", r.stdout)
            self.assertIn("apt-get install", log)

    def test_payload_failing_verification_falls_back_to_apt(self):
        with tempfile.TemporaryDirectory() as tmp:
            r, log = self._run(tmp, payload_key="testkey", ldconfig_ok=False)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("unusable; falling back to apt", r.stdout)
            self.assertIn("apt-get install", log)


if __name__ == "__main__":
    unittest.main()
