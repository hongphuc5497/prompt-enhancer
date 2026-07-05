#!/bin/sh
# Prompt Enhancer — quick install script
# Usage: curl -fsSL https://raw.githubusercontent.com/hongphuc5497/prompt-enhancer/main/install.sh | sh

set -e

PYPI_PACKAGE="prompt-enhancer-cli"
REPO="git+https://github.com/hongphuc5497/prompt-enhancer.git"

echo "📦 Installing Prompt Enhancer..."

# Prefer newest stable interpreter (>= 3.12 required).
# The `|| true` keeps `set -e` from killing the script before the friendly
# error below when no python3 exists at all.
PYTHON="${PYTHON3:-$(command -v python3.14 || command -v python3.13 || command -v python3.12 || command -v python3 || true)}"
if [ -z "${PYTHON}" ]; then
    echo "❌ Python 3.12+ not found. Install Python first." >&2
    exit 1
fi
if ! "${PYTHON}" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'; then
    echo "❌ ${PYTHON} is older than 3.12. Install Python 3.12+ first." >&2
    exit 1
fi
echo "  Using Python: ${PYTHON}"

# PyPI first, git as fallback (e.g. for unreleased main)
if ! "${PYTHON}" -m pip install --user --upgrade --quiet "${PYPI_PACKAGE}" \
    && ! "${PYTHON}" -m pip install --user --upgrade --quiet "${REPO}"; then
    echo "" >&2
    echo "❌ pip install failed. On Debian/Ubuntu/Homebrew Python (PEP 668," >&2
    echo "   'externally-managed-environment'), install with pipx instead:" >&2
    echo "       pipx install ${PYPI_PACKAGE}" >&2
    exit 1
fi

# Warn if the user-scripts dir is not on PATH
USER_BIN="$("${PYTHON}" -c 'import site, os; print(os.path.join(site.USER_BASE, "bin"))')"
case ":${PATH}:" in
    *:"${USER_BIN}":*) ;;
    *)
        echo ""
        echo "⚠️  ${USER_BIN} is not on your PATH. Add this to your shell rc:"
        echo "    export PATH=\"${USER_BIN}:\$PATH\""
        ;;
esac

echo ""
echo "✅ Prompt Enhancer installed!"
echo "   Set up your API key:   pe init"
echo "   Then try:              pe persona \"a Rust dev who likes functional style\""
