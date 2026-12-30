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
  if ! command -v curl >/dev/null 2>&1; then
    echo "Install curl, pipx, or uv, then run this script again."
    exit 1
  fi
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="${XDG_BIN_HOME:-$HOME/.local/bin}:$PATH"
  uv tool install stratvm
}

install_cli

echo
echo "The stratvm CLI is installed. Host tools are a separate step:"
echo "  stratvm setup"
echo "  stratvm doctor"
echo "Then create a lab with stratvm init."
