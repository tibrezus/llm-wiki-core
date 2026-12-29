#!/usr/bin/env bash
set -euo pipefail

# Shared tool installation for CI and local development.
# Source this file: source "$(dirname "$0")/install-tools.sh"

# The prefix `npm install -g` installs the wiki tools under.
#
# Locally: empty — npm's default prefix, so a developer's system-wide installs
# stay where they are. In CI ($GITHUB_ACTIONS is set by GitHub Actions and by
# the Forgejo runner's act emulation): $HOME/.npm-global. Each CI job runs in a
# fresh container, so an install survives only if it sits under a path the
# workflow cache can restore — and the node toolcache prefix moves with the
# node version. A home-relative prefix is the one path every runner shares and
# a cache can carry. WIKI_NPM_PREFIX overrides both.
npm_global_prefix() {
    if [ -n "${WIKI_NPM_PREFIX:-}" ]; then
        echo "$WIKI_NPM_PREFIX"
    elif [ -n "${GITHUB_ACTIONS:-}" ]; then
        echo "$HOME/.npm-global"
    fi
}

npm_install_global() {
    local prefix
    prefix="$(npm_global_prefix)"
    if [ -n "$prefix" ]; then
        npm install -g --prefix "$prefix" "$@"
    else
        npm install -g "$@"
    fi
}

install_node_tools() {
    if command -v markdownlint-cli2 >/dev/null 2>&1; then
        echo "::group::Install Node.js tools (markdownlint-cli2 present — skipped)"
        echo "::endgroup::"; return
    fi
    echo "::group::Install Node.js tools"
    npm_install_global markdownlint-cli2
    echo "::endgroup::"
}

install_python_tools() {
    if command -v mdlint >/dev/null 2>&1 && python3 -c "import yaml" >/dev/null 2>&1; then
        echo "::group::Install Python tools (mdlint + pyyaml present — skipped)"
        echo "::endgroup::"; return
    fi
    echo "::group::Install Python tools"
    _TOOLS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    _SCRIPTS_DIR="$(dirname "$_TOOLS_DIR")"

    # 1) pyyaml via the portable installer (pip / apt / dnf / apk / get-pip).
    bash "$_SCRIPTS_DIR/install-python-deps.sh" pyyaml

    # 2) mdlint-obsidian needs pip. Some runners ship system Python without
    #    pip ('No module named pip'), so bootstrap it from get-pip.py first.
    if ! python3 -m pip --version >/dev/null 2>&1; then
        echo "[install-tools] pip missing; bootstrapping via get-pip.py"
        if command -v curl >/dev/null 2>&1 \
           && curl -sS https://bootstrap.pypa.io/get-pip.py -o /tmp/get-pip.py 2>/dev/null; then
            python3 /tmp/get-pip.py --user --break-system-packages 2>/dev/null \
              || python3 /tmp/get-pip.py --user 2>/dev/null \
              || python3 /tmp/get-pip.py 2>/dev/null \
              || true
        fi
    fi

    # 3) Install mdlint-obsidian (the lint pipeline needs the 'mdlint' binary).
    #    Try several pip invocation styles; only fail if none work.
    if python3 -m pip --version >/dev/null 2>&1; then
        python3 -m pip install --user --break-system-packages mdlint-obsidian 2>/dev/null \
          || python3 -m pip install --user mdlint-obsidian 2>/dev/null \
          || python3 -m pip install --break-system-packages mdlint-obsidian 2>/dev/null \
          || python3 -m pip install mdlint-obsidian 2>/dev/null \
          || pip3 install --user mdlint-obsidian 2>/dev/null \
          || { echo "::error::Failed to install mdlint-obsidian via pip"; exit 1; }
    else
        echo "::error::pip unavailable after bootstrap; cannot install mdlint-obsidian"
        exit 1
    fi
    echo "::endgroup::"
}

install_remark_deps() {
    echo "::group::Install remark dependencies"
    # The generated workflow used to run `npm ci` itself and then this ran it
    # again — the same 221 packages twice in one job (measured ~4 s of a 154 s
    # lint job, llm-wiki-core #54). The workflow step is gone; this is the one
    # install. The lockfile-hash marker lets a second invocation in the same
    # checkout (local dev, pre-commit then ci-lint) skip it.
    local lock="package-lock.json" marker="node_modules/.wiki-lock-sha" want=""
    if [ -f "$lock" ]; then
        want=$( { sha256sum "$lock" 2>/dev/null || shasum -a 256 "$lock" 2>/dev/null; } | awk '{print $1}' )
    fi
    if [ -n "$want" ] && [ -f "$marker" ] && [ -x node_modules/.bin/remark ] \
        && [ "$(cat "$marker" 2>/dev/null)" = "$want" ]; then
        echo "remark dependencies present — skipped"
        echo "::endgroup::"
        return
    fi
    npm ci 2>/dev/null || npm install
    if [ -n "$want" ]; then
        echo "$want" > "$marker" 2>/dev/null || true
    fi
    echo "::endgroup::"
}

# tree-sitter grammars (QMD deps) fall back to source builds when no prebuild
# matches the runner (musl containers, new node ABIs); that needs make + a
# C++ compiler. GitHub-hosted images have them; slim self-hosted runner
# containers may not.
ensure_native_build_tools() {
    if command -v make >/dev/null 2>&1 && command -v c++ >/dev/null 2>&1; then
        return
    fi
    echo "::group::Install native build tools (make, g++)"
    if command -v apk >/dev/null 2>&1; then
        apk add --no-cache make g++
    elif command -v apt-get >/dev/null 2>&1; then
        apt-get update -qq && apt-get install -y -qq make g++ || sudo apt-get install -y -qq make g++
    else
        echo "::warning::make/c++ missing and no known package manager — tree-sitter source builds will fail"
    fi
    echo "::endgroup::"
}

install_qmd() {
    # Same presence guard as install_likec4/install_node_tools: a self-hosted
    # runner image with qmd baked in used to pay a fresh `npm install -g` (37 s
    # measured) on every run, and it is what lets the index gate's unit tests
    # run hermetically against a stub qmd.
    if command -v qmd >/dev/null 2>&1; then
        echo "::group::Install QMD (qmd present — skipped)"
        echo "::endgroup::"
        return
    fi
    ensure_native_build_tools
    echo "::group::Install QMD"
    npm_install_global @tobilu/qmd
    if ! command -v bun &>/dev/null; then
        curl -fsSL https://bun.sh/install | bash
        echo "$HOME/.bun/bin" >> "${GITHUB_PATH:-/dev/null}"
    fi
    echo "::endgroup::"
}

install_likec4() {
    if command -v likec4 >/dev/null 2>&1; then return; fi
    echo "::group::Install LikeC4"
    npm_install_global likec4 2>/dev/null || npm_install_global likec4
    echo "::endgroup::"
}

# Does the puppeteer cache already hold a Chrome binary?
#
# The browser lives under $HOME/.cache/puppeteer, which the runner cache
# restores. When present, re-running the installer only spends network on an
# already-satisfied dependency.
chrome_browser_cached() {
    compgen -G "$HOME/.cache/puppeteer/chrome/*/chrome-linux*/chrome" >/dev/null 2>&1
}

# Chrome system dependencies (needed on minimal CI runners). Two failure
# classes hid here, both discovered when the ARC dind runner image
# (ghcr.io/actions/actions-runner:latest) drifted to Ubuntu 24.04 and
# the render check silently degraded to a skip on every PR
# (rezuscloud/llm-wiki#15):
#   1. The dind pod runs as ROOT, where `sudo` is not in sudoers — the
#      old `sudo apt-get ... || true` never installed anything in CI at
#      all (the pre-drift image baked the libs; the refresh removed
#      them). Call apt-get directly when already root.
#   2. Ubuntu 24.04 (noble) renamed libasound2 in the 64-bit-time_t
#      transition, and apt aborts the WHOLE list on one unresolvable
#      name — so even with sudo the noble case installed nothing. Pick
#      the name the running distro actually ships (t64 era: 24.04+).
# These live in the container image, not in a cacheable directory: a fresh CI
# job loses them, so this runs on every CI job even when the tool cache hit.
# The install is LOUD (no || true): a failed dependency install must fail this
# job before validate-mermaid.py can silently skip the render check.
# macOS/non-apt hosts skip via the command -v guard.
install_chrome_system_deps() {
    if ! command -v apt-get &>/dev/null; then return; fi
    local asound=libasound2 apt
    grep -qs '^VERSION_ID="2[4-9]' /etc/os-release && asound=libasound2t64
    # Fast path: the act runner images already carry these libs. Probing them
    # with dpkg costs ~0.1 s; an unconditional `apt-get update` + install of
    # already-present packages cost 17-25 s per job (measured, llm-wiki-core
    # #46). A package that is genuinely missing (the image-refresh drift this
    # step exists for) falls through to the install.
    local pkgs="libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libxkbcommon0
        libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1
        libpango-1.0-0 libcairo2 ${asound}" pkg missing
    missing=""
    for pkg in $pkgs; do
        dpkg -s "$pkg" >/dev/null 2>&1 || missing="$missing $pkg"
    done
    if [ -z "$missing" ]; then
        echo "Chrome system deps already installed (dpkg probe)"
        return
    fi
    # The payload cache (llm-wiki-core #54): on an image without the libs the
    # apt install pulls 56 packages and costs ~20 s on every fresh job
    # (measured, codeberg lint job), even though the result is deterministic
    # per (os-release, arch, package list). After a successful install the
    # unpacked files are saved as a tar under ~/.cache/chrome-deps (cached by
    # the CI tool cache); a later job in the same image extracts it into / in
    # a few seconds and refreshes the linker cache with ldconfig. Any
    # mismatch (different image, arch or package list) or failed verify falls
    # back to apt.
    local root="${WIKI_CHROME_DEPS_ROOT:-/}"
    local cdir="$HOME/.cache/chrome-deps" key payload
    key="${WIKI_CHROME_DEPS_KEY:-$( { cat /etc/os-release 2>/dev/null; uname -m; echo "$pkgs"; } | sha256sum 2>/dev/null | awk '{print $1}' )}"
    payload="$cdir/$key.tar.gz"

    if [ -n "$key" ] && [ -f "$payload" ] && [ "$(id -u)" = "0" ] && command -v ldconfig >/dev/null 2>&1; then
        if tar -xzpf "$payload" -C "$root" 2>/dev/null \
            && ldconfig 2>/dev/null \
            && ldconfig -p 2>/dev/null | grep -q 'libnss3\.so' \
            && ldconfig -p 2>/dev/null | grep -q 'libgbm\.so'; then
            echo "Chrome system deps restored from cache ($key)"
            return
        fi
        echo "WARNING: chrome-deps cache payload unusable; falling back to apt"
    fi

    if [ "$(id -u)" = "0" ]; then
        apt="apt-get"
    elif sudo -n true 2>/dev/null; then
        apt="sudo -n apt-get"
    else
        # Local dev without passwordless sudo: skip loudly, not silently —
        # the mmdc probe downstream reports honestly if the system lacks
        # the libs. CI (dind pod, root) always takes the direct path.
        echo "WARNING: skipping Chrome system deps — sudo unavailable (non-interactive); install ${asound} and friends manually if the render check skips."
        return
    fi
    local apt_log
    apt_log="$(mktemp)"
    $apt update -qq
    if ! $apt install -y -qq \
        libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libxkbcommon0 \
        libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 \
        libpango-1.0-0 libcairo2 "$asound" 2>&1 | tee "$apt_log"; then
        rm -f "$apt_log"
        echo "::error::Chrome system deps install failed"
        return 1
    fi

    # Save the payload for the next fresh job in this image (best effort).
    local names list
    names=$(sed -n 's/^Unpacking \([^ ]*\).*/\1/p' "$apt_log" | sed 's/:.*//' | sort -u)
    rm -f "$apt_log"
    if [ -n "$names" ] && mkdir -p "$cdir" 2>/dev/null; then
        list="$(mktemp)"
        # Members are stored relative to the payload root (the leading slash
        # stripped) so extraction can never touch a path outside $root.
        for pkg in $names; do dpkg -L "$pkg" 2>/dev/null || true; done \
            | grep -E '^/(usr|lib|etc)/' \
            | grep -vE '^/(usr/share/(doc|man|locale)|etc/alternatives)' \
            | sed 's#^/##' | sort -u > "$list"
        if [ -s "$list" ] && [ ! -f "$payload" ]; then
            if tar -czf "$payload.tmp" -C "$root" -T "$list" 2>/dev/null; then
                mv -f "$payload.tmp" "$payload"
                echo "Chrome system deps payload saved ($(wc -l < "$list" | tr -d ' ') files)"
            fi
            rm -f "$payload.tmp"
        fi
        rm -f "$list"
    fi
}

install_mermaid_cli() {
    local installed_mmdc=0
    if command -v mmdc >/dev/null 2>&1; then
        echo "::group::Install Mermaid CLI (mmdc present — npm install skipped)"
        echo "::endgroup::"
    else
        echo "::group::Install Mermaid CLI"
        npm_install_global @mermaid-js/mermaid-cli 2>/dev/null || npm_install_global @mermaid-js/mermaid-cli
        echo "::endgroup::"
        installed_mmdc=1
    fi
    # Chromium for Puppeteer (mmdc uses it to render). A restored cache already
    # has the binary; only a miss pays the download.
    if ! chrome_browser_cached; then
        echo "::group::Install Chrome (puppeteer)"
        npx puppeteer browsers install chrome 2>/dev/null || true
        echo "::endgroup::"
    fi
    # Fresh CI containers carry neither the libs nor the tools, so CI always
    # installs the libs; a persistent dev machine only needs them alongside a
    # fresh mermaid-cli install.
    if [ "$installed_mmdc" = 1 ] || [ -n "${GITHUB_ACTIONS:-}" ]; then
        echo "::group::Install Chrome system deps"
        install_chrome_system_deps
        echo "::endgroup::"
    fi
}

install_all_lint_tools() {
    install_node_tools
    install_python_tools
    install_remark_deps
    install_likec4
    install_mermaid_cli
}

configure_path() {
    # `npm_bin="$(npm prefix -g 2>/dev/null)/bin"` aborts the calling script:
    # under `set -e` a plain assignment takes the exit status of the command
    # substitution, so a runner without npm (or with a failing npm config) killed
    # the index job right after install. Guard the lookup, do not paper over it.
    if command -v npm >/dev/null 2>&1; then
        local npm_prefix npm_bin
        # The CI npm prefix (see npm_global_prefix) wins over npm's default:
        # it is where a restored cache put the tools, and where the cold path
        # installs them.
        npm_prefix="$(npm_global_prefix || true)"
        [ -n "$npm_prefix" ] || npm_prefix="$(npm prefix -g 2>/dev/null || true)"
        npm_bin="${npm_prefix}/bin"
        # A failed lookup leaves npm_bin == "/bin": prepending that to PATH would
        # be a no-op at best and shadow real tools with /bin copies at worst.
        if [ -d "$npm_bin" ] && [ "$npm_bin" != "/bin" ]; then
            echo "$npm_bin" >> "${GITHUB_PATH:-/dev/null}"
            export PATH="$npm_bin:$PATH"
        fi
    fi
    local pip_bin="$HOME/.local/bin"
    if [ -d "$pip_bin" ]; then
        echo "$pip_bin" >> "${GITHUB_PATH:-/dev/null}"
        export PATH="$pip_bin:$PATH"
    fi
}
