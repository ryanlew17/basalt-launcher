# Basalt Launcher

A standalone, keyboard- and mouse-driven terminal manager for [Basalt](https://github.com/) (`basalt serve`).
It runs independently of any `basalt-vX.Y.Z-*` release folder and talks to Basalt over HTTP/SSE, its native CLI checks, and v2 config files.

## Features

- Model-family-aware configuration driven by Basalt's official model catalog (`docs/models/models.json`) and `data/flags.toml`.
- Exact `.basalt` architecture detection from file metadata, including custom fine-tuned variants.
- Layered configuration (`server`, `engine`, per-model entries) so different model families never share incompatible CLI flags.
- Environment profiles for named configurations and multi-instance supervision on separate ports.
- Live state and log streaming (SSE) with automatic fallback to polling and startup log capture.
- Non-interactive CLI subcommands for scripting (`status`, `start`, `stop`, `profile`, `instance`, `models`, `logs`, `doctor`, `config check`).

## Prerequisites: uv

The only external tool you need is [`uv`](https://docs.astral.sh/uv/). It downloads a compatible Python 3.12/3.13 (if one is not already installed), creates the virtual environment, and installs all locked dependencies automatically.

Install `uv` for your operating system:

- Windows (PowerShell):
  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```
  Or with winget:
  ```powershell
  winget install --id=astral-sh.uv -e
  ```
- macOS / Linux (shell):
  ```sh
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```
- macOS (Homebrew):
  ```sh
  brew install uv
  ```
- Any platform with Python or pipx already installed (alternative):
  ```sh
  pipx install uv   # or: pip install uv
  ```

Open a new terminal after installing and verify with `uv --version`. If managed Python downloads from GitHub are slow on your network, you can set `UV_PYTHON_INSTALL_MIRROR` to a mirror that serves `python-build-standalone` releases.

You also need a Basalt release folder that contains `bin/basalt.exe` (or the platform binary), its `.venv` Python server environment, and `basalt_config.json`.

## Quick Start

1. From a terminal or by double-clicking `basalt-launcher.bat` on Windows:
   ```sh
   uv run basalt-launcher --root "E:/path/to/basalt-v0.11.0-windows-x64"
   ```
   On Windows you can also run `basalt-launcher.bat` after setting `BASALT_ROOT` or when the Basalt release folder sits next to this project.
2. Basalt root lookup order: `--root` CLI option, `BASALT_ROOT` environment variable, saved launcher setting, then sibling `basalt-v*` folders next to this project.
3. To run without entering the TUI, use the CLI subcommands (see `uv run basalt-launcher --help`).

## License

MIT License - the same open-source license as Basalt. See [LICENSE](LICENSE).
Process supervision and port-verification logic adapts concepts from Basalt's console controller (MIT).
