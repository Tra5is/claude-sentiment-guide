#!/bin/bash
# ~/.claude/sentiment-monitor/setup.sh
# Ensures jq is available for the sentiment monitor scripts.
# Tries system PATH first, then choco, then direct binary download.

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$SCRIPT_DIR/bin"
LOCAL_JQ="$BIN_DIR/jq"

echo "[Sentiment Monitor] Checking for Python >= 3.11 (required by signal_scorer.py)..."
PYTHON_BIN=$(command -v python3 2>/dev/null || command -v python 2>/dev/null || command -v py 2>/dev/null)
if [ -z "$PYTHON_BIN" ] || ! "$PYTHON_BIN" -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)' 2>/dev/null; then
  echo "[Sentiment Monitor] ERROR: Python >= 3.11 not found." >&2
  echo "  signal_scorer.py uses tomllib from the stdlib, which requires Python 3.11+." >&2
  echo "  Resolution: Install Python 3.11 or later from https://www.python.org/downloads/" >&2
  echo "  After install, ensure 'python3' or 'python' is on PATH." >&2
  exit 1
fi
echo "[Sentiment Monitor] Python OK: $("$PYTHON_BIN" --version 2>&1) at $PYTHON_BIN"

echo "[Sentiment Monitor] Checking for jq..."

# 1. Check if jq is already on PATH
if command -v jq >/dev/null 2>&1; then
  echo "[Sentiment Monitor] jq found on PATH: $(command -v jq)"
  jq --version
  echo "[Sentiment Monitor] Setup complete."
  exit 0
fi

# 2. Check if we already downloaded it locally
if [ -f "$LOCAL_JQ" ] || [ -f "${LOCAL_JQ}.exe" ]; then
  JQ_BIN="$LOCAL_JQ"
  [ -f "${LOCAL_JQ}.exe" ] && JQ_BIN="${LOCAL_JQ}.exe"
  if "$JQ_BIN" --version >/dev/null 2>&1; then
    echo "[Sentiment Monitor] jq found locally: $JQ_BIN"
    "$JQ_BIN" --version
    echo "[Sentiment Monitor] Setup complete."
    exit 0
  else
    echo "[Sentiment Monitor] Local jq binary exists but is not functional. Re-downloading."
    rm -f "$JQ_BIN"
  fi
fi

echo "[Sentiment Monitor] jq not found. Attempting installation..."

# 3. Try Chocolatey
if command -v choco >/dev/null 2>&1; then
  echo "[Sentiment Monitor] Trying: choco install jq -y"
  if choco install jq -y 2>&1; then
    # Refresh PATH to pick up newly installed binary
    export PATH="$PATH:/c/ProgramData/chocolatey/bin"
    if command -v jq >/dev/null 2>&1; then
      echo "[Sentiment Monitor] jq installed via Chocolatey."
      jq --version
      echo "[Sentiment Monitor] Setup complete."
      exit 0
    fi
  fi
  echo "[Sentiment Monitor] Chocolatey installation failed (may need admin). Trying direct download..."
fi

# 4. Direct download from GitHub releases
mkdir -p "$BIN_DIR"
JQ_VERSION="1.7.1"
JQ_URL="https://github.com/jqlang/jq/releases/download/jq-${JQ_VERSION}/jq-windows-amd64.exe"
DEST="${LOCAL_JQ}.exe"

echo "[Sentiment Monitor] Downloading jq ${JQ_VERSION} from GitHub..."
echo "  URL: $JQ_URL"
echo "  Destination: $DEST"

if command -v curl >/dev/null 2>&1; then
  curl -fSL --progress-bar -o "$DEST" "$JQ_URL"
elif command -v wget >/dev/null 2>&1; then
  wget -O "$DEST" "$JQ_URL"
else
  echo "[Sentiment Monitor] ERROR: Neither curl nor wget found." >&2
  echo "  Resolution: Install jq manually:" >&2
  echo "    choco install jq    (as admin)" >&2
  echo "    winget install jqlang.jq" >&2
  echo "    Or download from: https://github.com/jqlang/jq/releases" >&2
  exit 1
fi

# Verify the download
if [ ! -f "$DEST" ]; then
  echo "[Sentiment Monitor] ERROR: Download failed. File not found at $DEST" >&2
  echo "  Resolution: Download jq manually from https://github.com/jqlang/jq/releases" >&2
  echo "  Place the binary at: $DEST" >&2
  exit 1
fi

chmod +x "$DEST"

if "$DEST" --version >/dev/null 2>&1; then
  echo "[Sentiment Monitor] jq downloaded and verified."
  "$DEST" --version
  echo "[Sentiment Monitor] Setup complete."
  exit 0
else
  echo "[Sentiment Monitor] ERROR: Downloaded binary is not functional." >&2
  echo "  File: $DEST" >&2
  echo "  Resolution: Download jq manually from https://github.com/jqlang/jq/releases" >&2
  rm -f "$DEST"
  exit 1
fi
