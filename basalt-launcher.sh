#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"

if ! command -v uv >/dev/null 2>&1; then
    echo "[ERROR] uv is required but was not found on PATH." >&2
    echo "Install uv on Linux with:" >&2
    echo "  curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
    echo "Or with Homebrew on Linux (Linuxbrew): brew install uv" >&2
    echo "See README.md (Requirements -> Prerequisites: uv) for details." >&2
    exit 1
fi

exec uv run python -m basalt_launcher "$@"
