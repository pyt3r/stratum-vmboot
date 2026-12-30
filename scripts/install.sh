#!/bin/bash
# Install the vmboot CLI on Linux. Host tools stay with vmboot setup.
set -euo pipefail

os="$(uname -s)"
if [[ "$os" == "Darwin" ]]; then
  echo "On macOS, install the CLI with Homebrew:"
  echo "  brew install pyt3r/tap/vmboot"
  echo "pipx and uv are the Python install paths:"
  echo "  pipx install vmboot"
  echo "  uv tool install vmboot"
  echo "Then run:"
  echo "  vmboot setup"
  echo "  vmboot doctor"
  exit 1
fi
if [[ "$os" != "Linux" ]]; then
  echo "This installer supports Linux."
  exit 1
fi

install_cli() {
  if command -v pipx >/dev/null 2>&1; then
    pipx install vmboot
    return
  fi
  if command -v uv >/dev/null 2>&1; then
    uv tool install vmboot
    return
  fi
  if command -v python3 >/dev/null 2>&1; then
    python3 -m pip install --user pipx
    python3 -m pipx ensurepath
    export PATH="$HOME/.local/bin:$PATH"
    pipx install vmboot
    return
  fi
  echo "Install pipx or uv, then run this script again."
  echo "  python3 -m pip install --user pipx"
  echo "  python3 -m pipx ensurepath"
  exit 1
}

install_cli

echo
echo "The vmboot CLI is installed. Host tools are a separate step:"
echo "  vmboot setup"
echo "  vmboot doctor"
echo "Then create a lab with vmboot init."
