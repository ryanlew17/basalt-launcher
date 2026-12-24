# Basalt Launcher

A standalone, full-screen terminal manager for Basalt (`basalt serve`), inspired by k9s, lazygit, btop, and gh.

Basalt Launcher runs completely independently of any `basalt-vX.Y.Z-*` release directory. It talks to Basalt through its HTTP/SSE APIs, its native CLI checks (`doctor`, `config check`, `--gpu-plan`), and v2 config files. It never imports Basalt's internal Python packages.

## Highlights

- Model-family driven: reads Basalt's official model catalog (`docs/models/models.json`) and `data/flags.toml` directly, so it works for Qwen4, Muse-Glimmer, DeepSeek, Gemma, Mistral, ERNIE, and any future model family shipped in the selected Basalt version.
- Exact `.basalt` architecture detection: reads the file header and `meta` section (`general.architecture`, block and expert counts) without loading weights. Custom variants such as abliterated packs are recognized even when their filenames are not in the official pack list.
- Layered multi-model configuration: per-model differences go into `models[i]` entries, shared defaults into `engine`, global options into `server`. Launch commands only pass process-level flags (`--config`, `--port`, `--python`), so models from different families never receive each other's tuning flags.
- Advanced multi-model workflows: named environment profiles, router swap mode (same GPU) vs parallel multi-GPU placement (disjoint GPU validation), RAM-parking checks on Windows, per-entry KV/context/spec/sampling/reasoning settings filtered by model architecture, and `--gpu-plan` dry-run VRAM/RAM fit prechecks.
- Multi-instance supervision: run several independent Basalt servers on different ports and configs, attach to already-running instances, switch between them in one UI, and stop one without touching the others.
- Live telemetry and logs: SSE state and log streams with automatic polling fallback, sparklines for decode rate, GPU VRAM/utilization meters, request monitor, and startup log capture on disk when HTTP is not up yet.
- Native-style Logs view: curated console output plus engine warnings and errors, duplicate-tail removal, and a load progress indicator, with a switchable Engine verbose mode.
- Modern terminal UI: uniform square `solid` borders (no mixed rounded/square boxes), elevated slate surfaces with dark inset input wells, clearly bordered 3-row buttons and dropdowns with accent focus outlines, tonal warning/danger buttons and unmistakable disabled states, thin 1-cell scrollbars, and a bottom key-badge hint bar (view keys on the left, global keys right-aligned on a distinct dark strip).
- Prompt Lab: built-in streaming chat tester with model-specific reasoning effort tiers and per-request client IDs and session IDs so Answer Now and Stop work reliably. Assistant answers render Markdown with syntax markers kept visible (like modern coding-agent CLIs: `**` stays visible in muted tone while `bold` is genuinely bold; headings, lists, quotes, inline code, code blocks, links, and strikethrough are styled without dropping characters).
- Benchmark modal: runs `bin/basalt-bench` presets with a hard idle-GPU guard (refuses to run while a managed model is loaded), plus an option to run in an external terminal window.

## Prerequisites: uv

The only external tool you need is [uv](https://docs.astral.sh/uv/). uv manages the Python interpreter (3.12 or 3.13), creates `.venv`, and installs all locked dependencies. You do not need to install Python yourself.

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

Open a new terminal and run `uv --version` to verify. If managed Python downloads from GitHub are slow on your network, `uv` also works with a compatible local Python 3.12/3.13 (`python-preference = "system"` is already configured in `pyproject.toml`) or you can set `UV_PYTHON_INSTALL_MIRROR` to a mirror hosting `python-build-standalone` releases.

You also need a Basalt release directory containing its engine binary (`bin/basalt.exe` on Windows), its server Python environment (`.venv` inside Basalt), and a v2 `basalt_config.json`.

## Quick Start

1. Clone or copy this folder anywhere on your machine (for example next to your Basalt release folder).
2. Double-click `basalt-launcher.bat` on Windows, or run from a terminal:
   ```sh
   uv run basalt-launcher --root "E:/path/to/basalt-v0.11.0-windows-x64"
   ```
   On first run `uv run` creates `.venv` and installs dependencies automatically.

Basalt root lookup order:
1. `--root PATH` CLI option (or `--config` parent directory containing `bin/`)
2. `BASALT_ROOT` environment variable
3. Saved launcher setting (persisted automatically when you change root in the UI)
4. Sibling `basalt*` release folders next to this project (newest version first)

For best rendering, use Windows Terminal, WezTerm, Alacritty, or a modern Linux/macOS terminal with truecolor support. All UI labels and source text are plain ASCII; model responses render full UTF-8 text.

## The Six Views

| Key | View | What it does |
| --- | --- | --- |
| `1` | Overview | Status badge, decode tok/s with sparkline, KV cache and slots, GPU VRAM/utilization cards, live model table with per-model Load/Unload/Sleep/Wake, endpoint URLs with one-key copy/open, Pause/Resume, Clear cache, live VRAM reserve change, and an All instances summary mode. |
| `2` | Models | Group by official model family (`MoE`/`Dense` -> family), GPU, or state; filter with `/`; scan local `.basalt` files; inspect Overview, official Family Guide (rendered Markdown), and Entry Overrides; Add model wizard; `--gpu-plan` fit precheck with one-click adoption of suggested KV/context; per-entry override editor filtered to the model's architecture. |
| `3` | Launch & Profiles | Create, duplicate, rename, import, and export named Environment Profiles; edit four clearly separated layers (`Server`, `Engine shared`, per-model `Model entries` filtered by arch, `Process / CLI`); live conflict validation and command/config preview; `config check` and one-click Start or Apply to `basalt_config.json`. |
| `4` | Requests | Live monitor filtered by status (All/Active/Errors), model, and `/` text; side detail preview with Read, Thinking, Tools, Timings, and Raw JSON views; Enter for full-screen reader; Answer Now (`a`) and Clear finished (`C`). |
| `5` | Logs | Combined launcher startup log file (before HTTP is up) and SSE `/api/logs/stream` with restart/overflow banners; level (`All`/`Warn+`/`Errors`) and source (`srv`/`eng`) filters, regex filter, Follow (`f`), Pause buffer (`p`), and Export (`E`). |
| `6` | System | `basalt doctor` hardware cards and check table, `basalt config check` errors, raw JSONC config viewer and validated editor (with `revision` optimistic locking and `.prev.json` restore), multi-instance creation/start/stop/switch, and Basalt root switching. |

### Global Shortcuts

- `1`-`6`: switch views; `Tab` / `Shift+Tab`: move focus between panels.
- `Ctrl+K` or `Ctrl+P`: fuzzy command palette (switch views, switch instances, run doctor, switch themes, open web console, copy API URL).
- `F1` or `?`: keyboard help overlay.
- `r` or `Ctrl+R`: refresh; `t`: cycle color theme; `o` (or `b` on Overview): open web console in browser.
- `q`: quit. If Basalt is running you get three explicit choices: leave servers running, stop current instance and quit, or cancel. Leaving the launcher never kills your models.

## Why Parameter Layering Matters

Basalt applies command-line flags to every model and gives them priority over the config file. Passing global `--kv` or `--temperature` on the command line breaks heterogeneous mixes (for example Qwen4 + Muse-Glimmer + DeepSeek). Also, placing an unsupported flag directly in a `models[i]` entry stops that model's start, whereas an unknown engine flag in the top-level `engine` block is skipped for that model with a log note.

Basalt Launcher therefore writes:

- `server`: only global server options (`host`, `port`, `max-loaded-models`, `max-queue`, `lazy`, `mock-engine`, etc.).
- `engine`: shared defaults (`MODEL_OPTIONS` and cross-model engine flags). Entries inherit them unless overridden.
- `models[i]`: each model's own `model`, `alias`, and only its own explicit overrides, filtered by that model's `arch` applicability (`models`/`except` in `data/flags.toml`).
- Command line: `serve --config <abs> --port <port> --python <basalt venv python>` plus optional `--api-key`. API keys are never written into config files because Basalt refuses them there. `lazy` is also written into `server.lazy` because Basalt's switch flags do not have a `--no-lazy` form.

See [docs/configuration-and-instances.md](docs/configuration-and-instances.md) for multi-GPU rules, Windows limitations, and multi-instance details.

## Non-Interactive CLI Reference

All commands accept `--root`, `--instance`, `--port`, `--api-key`, and `--json` either before or after the subcommand. Exit codes: `0` success, `1` check or action failed, `2` usage or environment error.

```sh
# Interactive TUI (default when no subcommand given)
uv run basalt-launcher tui --root "E:/path/to/basalt"

# Status, doctor, config check, logs
uv run basalt-launcher status --json
uv run basalt-launcher status --all-instances --json
uv run basalt-launcher doctor --json
uv run basalt-launcher config check --json
uv run basalt-launcher config check path/to/other.json
uv run basalt-launcher logs --lines 200
uv run basalt-launcher logs -f --level warn --src eng

# Start, stop, restart (default start waits until /health reports Basalt is ready or loading)
uv run basalt-launcher start --port 18080 --mock-engine
uv run basalt-launcher start --profile stable-256k
uv run basalt-launcher stop --instance default
uv run basalt-launcher stop --all
uv run basalt-launcher restart --profile speed-256k

# Environment profiles and instances
uv run basalt-launcher profile list --json
uv run basalt-launcher profile show stable-256k
uv run basalt-launcher profile create "My setup" --from-config "E:/path/to/basalt_config.json"
uv run basalt-launcher profile validate "My setup"
uv run basalt-launcher profile apply "My setup" --config "E:/path/to/basalt_config.json"

uv run basalt-launcher instance list --json
uv run basalt-launcher instance create "Muse alt" --port 18081
uv run basalt-launcher instance start "My setup" --port 18081 --name "Alt server"
uv run basalt-launcher instance stop alt-server
uv run basalt-launcher instance remove alt-server

# Per-model lifecycle and VRAM fit precheck
uv run basalt-launcher models ls --json
uv run basalt-launcher models load <alias>
uv run basalt-launcher models unload <alias>
uv run basalt-launcher models sleep <alias>
uv run basalt-launcher models wake <alias>
uv run basalt-launcher models plan "E:/models/pack.basalt" --gpu 0 --kv int8 --context 262144 --json
```

## Data Directory

Runtime state (settings, custom profiles, generated environment/instance configs, instance metadata, startup logs, model metadata cache, log exports) lives in `data/` next to this project so the folder stays portable and never touches the Basalt installation directory. Set `BASALT_LAUNCHER_DATA_DIR` to override it.

## Running Tests

```sh
uv sync
uv run pytest
```

Tests cover unit logic (JSONC parsing, model metadata binary headers, flag scoping and arch filtering, layered profile validation, HTTP/SSE with mocked transport, process supervision safety), headless Textual Pilot tests for all six views and modals, full app integration tests, and repository ASCII hygiene.

## License

MIT License - the same open-source license as Basalt. See [LICENSE](LICENSE).
Process supervision and port-verification logic adapts concepts from Basalt's original console controller (MIT).
