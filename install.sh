#!/bin/sh
# Prompt Enhancer — quick install script
# Usage: curl -fsSL https://raw.githubusercontent.com/hongphuc5497/prompt-enhancer/main/install.sh | sh

set -e

PYPI_PACKAGE="prompt-enhancer-cli"
REPO="git+https://github.com/hongphuc5497/prompt-enhancer.git"

echo "📦 Installing Prompt Enhancer..."

# Prefer newest stable interpreter (>= 3.12 required)
PYTHON="${PYTHON3:-$(command -v python3.14 || command -v python3.13 || command -v python3.12 || command -v python3)}"
if [ -z "${PYTHON}" ]; then
    echo "❌ Python 3.12+ not found. Install Python first." >&2
    exit 1
fi
echo "  Using Python: ${PYTHON}"

# PyPI first, git as fallback (e.g. for unreleased main)
"${PYTHON}" -m pip install --user --upgrade --quiet "${PYPI_PACKAGE}" \
    || "${PYTHON}" -m pip install --user --upgrade --quiet "${REPO}"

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
