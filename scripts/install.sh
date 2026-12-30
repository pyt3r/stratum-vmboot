#!/bin/bash
# Install the stratvm CLI on Linux. Host tools stay with stratvm setup.
set -euo pipefail

os="$(uname -s)"
if [[ "$os" == "Darwin" ]]; then
  echo "On macOS, install the CLI with Homebrew:"
  echo "  brew install pyt3r/tap/stratvm"
  echo "pipx and uv are the Python install paths:"
  echo "  pipx install stratvm"
  echo "  uv tool install stratvm"
  echo "Then run:"
  echo "  stratvm setup"
  echo "  stratvm doctor"
  exit 1
fi
if [[ "$os" != "Linux" ]]; then
  echo "This installer supports Linux."
  exit 1
fi

install_cli() {
  if command -v pipx >/dev/null 2>&1; then
    pipx install stratvm
    return
  fi
  if command -v uv >/dev/null 2>&1; then
    uv tool install stratvm
    return
  fi
  if command -v python3 >/dev/null 2>&1; then
    python3 -m pip install --user pipx
    python3 -m pipx ensurepath
    export PATH="$HOME/.local/bin:$PATH"
    pipx install stratvm
    return
  fi
  echo "Install pipx or uv, then run this script again."
  echo "  python3 -m pip install --user pipx"
  echo "  python3 -m pipx ensurepath"
  exit 1
}

install_cli

echo
echo "The stratvm CLI is installed. Host tools are a separate step:"
echo "  stratvm setup"
echo "  stratvm doctor"
echo "Then create a lab with stratvm init."
