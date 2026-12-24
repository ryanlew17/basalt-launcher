# Basalt Launcher

A standalone, full-screen terminal control center for Basalt (`basalt serve`), inspired by k9s, lazygit, btop, and gh.

Basalt Launcher lives in its own folder, completely separate from any Basalt release directory. It talks to Basalt over HTTP/SSE, Basalt's own CLI checks (`doctor`, `config check`, `--gpu-plan`), and Basalt's v2 config format. It never imports Basalt's internal Python code, and it never changes `<basalt_root>/basalt_config.json` unless you explicitly apply a profile to it.

## What you get

- **Live Overview dashboard**: decode speed and sparkline, KV cache and slots, GPU VRAM/utilization meters, live model states, endpoint URLs with one-key copy/open, pause/resume, cache clear, VRAM reserve control, and an All instances summary mode.
- **Model catalog and family guides**: groups models by official model family (`MoE`/`Dense`), GPU, or state. Reads `.basalt` file headers directly (no weights loaded), so custom packs like abliterated variants are still recognized. Includes official family guides and per-entry override editing.
- **Environment Profiles with safe layering**: save reusable setups (KV cache type, context length, GPU placement, sampling, reasoning effort, server options) and validate conflicts before starting. Per-model settings stay in `models[i]`, shared settings in `engine`, and server settings in `server`, so models from different families never receive flags they do not understand.
- **Prompt Lab (built-in chat tester)**: streaming chat against the selected server with model-specific reasoning effort tiers, max token limit, `Answer now` (stop thinking early and answer immediately), `Stop`, and session reset. Answers render Markdown like modern coding-agent CLIs: `**` stays visible in a muted color while `bold` is genuinely bold, along with styled headings, lists, inline code, code blocks, quotes, links, and strikethrough.
- **Benchmark runner**: runs `bin/basalt-bench` presets (Quick, Standard, Community, or Custom fixtures) with a hard idle-GPU guard so a benchmark never competes with a loaded model.
- **Request monitor and logs**: live request table with filtering, detail view (answer, thinking, tool calls, timings, raw JSON), curated native-style logs or full engine verbose logs, regex filter, follow/pause, and export.
- **Multi-instance support**: run or attach to several Basalt servers on different ports, switch between them in the top-right dropdown, and stop one without touching the others.
- **Thoughtful terminal UX**: crisp square borders, clearly separated buttons and dropdowns, a command palette (`Ctrl+K`), a key-badge hint bar at the bottom, non-overlapping animated notification toasts in the top-right corner, and safe quit choices (closing the launcher never kills your running models unless you ask it to).

## Prerequisites: uv

The only external tool you need besides Basalt itself is [uv](https://docs.astral.sh/uv/). uv uses Python 3.12 or 3.13, creates the project's `.venv`, and installs the locked dependencies for you.

Install uv for your operating system:

- **Windows (PowerShell)**:
  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```
  Or with winget:
  ```powershell
  winget install --id=astral-sh.uv -e
  ```
- **macOS / Linux (shell)**:
  ```sh
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```
- **macOS (Homebrew)**:
  ```sh
  brew install uv
  ```
- **Alternative (pipx or pip already installed)**:
  ```sh
  pipx install uv   # or: pip install uv
  ```

Open a new terminal afterwards and run `uv --version` to confirm it is on `PATH`.

Notes:

- `pyproject.toml` already sets `python-preference = "system"`, so uv prefers a compatible Python 3.12/3.13 already on your machine instead of downloading one. If you want uv to download Python on a slow network, you can also set `UV_PYTHON_INSTALL_MIRROR` to a mirror.
- You also need a **Basalt release directory** containing `bin/basalt.exe` (Windows) or `bin/basalt` (other platforms), its `.venv` server environment, and a v2 `basalt_config.json`.
- For best appearance, use **Windows Terminal**, **WezTerm**, **Alacritty**, or another modern terminal with truecolor support.

## Quick start

1. Clone or copy this repository to its own folder (placing it next to your Basalt folder is convenient, but not required):
   ```sh
   git clone https://github.com/ryanlew17/basalt-launcher.git
   cd basalt-launcher
   ```
2. Start the launcher:
   - **Windows**: double-click `basalt-launcher.bat`, or run in a terminal:
     ```sh
     uv run basalt-launcher --root "E:/path/to/basalt-v0.11.0-windows-x64"
     ```
   - **macOS / Linux**:
     ```sh
     ./basalt-launcher.sh --root "/path/to/basalt"
     # or: uv run basalt-launcher --root "/path/to/basalt"
     ```
   On the first run, `uv run` automatically creates `.venv` and installs the locked dependencies.

You can omit `--root` if Basalt can be found automatically. Lookup order is:

1. `--root PATH` on the command line (or the folder of `--config` if it has `bin/`).
2. The `BASALT_ROOT` environment variable.
3. The root saved in launcher settings (updated when you change root in **System -> Instances & root**).
4. Sibling folders named `basalt*` next to this project (newest version number first).

## Release archives and version numbers

Basalt Launcher release versions track Basalt's releases: tag `vX.Y.Z` matches Basalt's `vX.Y.Z`,
and the GitHub Release is titled `Basalt Launcher X.Y.Z`. Just like Basalt's releases, each
release attaches four platform archives (`windows-x64.zip`, `windows-arm64.zip`,
`linux-x64.tar.gz`, `linux-arm64.tar.gz`) plus a `release.json` manifest with sizes and SHA-256
hashes. Each archive contains the launcher source, launch scripts, `pyproject.toml` and `uv.lock`
(no `.venv` and no user data), so you extract it, run `uv sync` once, and launch it with
`basalt-launcher.bat` (Windows) or `./basalt-launcher.sh` (Linux/macOS). A matching Basalt
release is still required separately. Format details are in
[docs/release-manifest.md](docs/release-manifest.md).

## A tour of the six views

Press `1`-`6` (or click a tab) to switch views. On the top right, the dropdown switches which server instance you are looking at, and the colored badge shows its state.

| Key | View | What you can do there |
| --- | --- | --- |
| `1` | **Overview** | See server status, decode tok/s, KV cache and slots, GPU VRAM/temperature/power, loaded and unloaded models, recent activity, and endpoint URLs. Start (normal or lazy), stop, restart, pause/resume, load/unload models, copy the API URL, open the web UI, open **Prompt Lab** or **Benchmark**, or switch to the All instances table. |
| `2` | **Models** | Browse models grouped by family, GPU, or state; filter with `/`; scan folders for `.basalt` files; read Overview, Family Guide, and Overrides tabs; add a model with a guided wizard; run `--gpu-plan` fit prechecks; edit per-entry KV/context/spec/sampling/reasoning settings filtered to that model's architecture. |
| `3` | **Launch & Profiles** | Create, clone, import, export, and delete named Environment Profiles. Edit four clearly separated layers (`Server`, `Engine`, `Models` entries, `CLI`), check rules and `basalt config check` live, preview the generated config or exact command line, then `Start` or `Apply` to a config file. |
| `4` | **Requests** | Watch requests live with status/model/text filters. Inspect the selected request's conversation, thinking, tool calls, timings, or raw JSON; press `Enter` for a full-screen reader; use `Answer now` for requests with a session ID or `Clear finished` to tidy the list. |
| `5` | **Logs** | View combined startup and live server logs. Default **Console (native)** mode shows clean server lines plus engine warnings/errors without noisy progress spam; switch to **Engine verbose (all)** when debugging. Filter by level, source (`srv`/`eng`), or regex; toggle Follow, Pause, Wrap; export visible lines to a file. |
| `6` | **System** | Run `basalt doctor` to check GPU/CUDA/driver/RAM/disk, view hardware info and config check problems, view or edit raw JSONC config safely (revision conflict protection and `.prev.json` backups), manage multi-instance entries, and change the Basalt root directory. |

## Everyday tips and workflows

### Chat with a model and control thinking

Open **Prompt Lab** from the Overview bottom bar (or `Ctrl+K` -> `Open Prompt Lab`).

- Choose a loaded **Model** from the dropdown, pick an **Effort** tier (`low`, `medium`, `high`, etc. depending on the model, or `Model default`), and set **Max tokens**.
- Type in the box and press `Ctrl+Enter` (or click **Send**) to stream a reply. `Enter` inserts a newline.
- While the model is thinking, click **Answer now** to tell Basalt to close thinking for this session and produce the final answer right away. Click **Stop** to cancel the stream.
- Prompt Lab always attaches a request ID and session ID, so both **Answer now** and **Stop** reliably target your chat. (On the **Requests** tab, `Answer now` only works for requests that carry a `session_id` because Basalt's API does not accept short monitor IDs.)
- **New chat** clears the screen and starts a fresh session ID without loading the model again. Press `Esc` to close Prompt Lab.

### Benchmark without skewing numbers

Open **Benchmark** from Overview. Pick a preset (`Quick`, `Standard`, `Community`, or `Custom fixtures`), repeats, fixtures, and prefill size, then click **Run**.

The runner checks all known Basalt instances first and **refuses to run while a model is loaded or loading** - unload models first for clean GPU measurements. **Stop** terminates the benchmark process tree cleanly; **Ext. terminal** runs the command in a separate visible console window if you prefer.

### Run multiple models safely

Basalt applies command-line flags to every model. Passing something like `--kv` or `--temperature` on the command line breaks heterogeneous mixes (for example Qwen4 plus Muse-Glimmer). Basalt Launcher avoids this by putting per-model parameters into `models[i]` (filtered by each model's architecture), shared defaults into `engine`, and server options into `server`, while keeping the launch command minimal.

For single-server multi-model setups:

- **Swap mode (`max-loaded-models = 1`)**: several models can share one GPU because only one is active at a time; loading another swaps or sleeps the previous one. Best default for a single GPU.
- **Parallel mode (`max-loaded-models > 1`)**: the launcher checks that model GPU sets do not overlap, because loaded models on the same card cannot share VRAM budgets safely.
- **VRAM fit precheck (`--gpu-plan`)**: dry-run check from Models or `models plan` CLI. It opens a CUDA context for a few seconds to read free VRAM and returns `fits` (all experts in VRAM), `ram` (experts spill to host RAM), or `no` (won't start), plus per-KV largest context figures. It never loads model weights.

Windows limitations to know: Basalt's RAM model parking (`model-cache-mib`) is unsupported on Windows and blocked by validation, and `/sleep` can return `501 unsupported` (use **Unload** or `idle-unload` instead to free VRAM). For full placement and multi-GPU rules, see [docs/configuration-and-instances.md](docs/configuration-and-instances.md).

### Run several Basalt servers at once

Use **System -> Instances & root** (or the `instance` CLI subcommands) to create instances on separate ports (for example `8080` and `18081`). Each instance has its own generated config, process state, and startup log files. Switch between them with the top-right dropdown; choose **All instances** in that dropdown to see them all together on Overview.

When you press `q` while a Basalt server is running, you get three explicit choices:

1. **Leave Basalt server(s) running and quit launcher** (default safe choice - your models keep serving clients).
2. **Stop current Basalt instance and quit**.
3. **Cancel** and stay in the launcher.

## Keyboard and mouse

Everything works with the mouse (click buttons, tabs, dropdowns, list rows; use the mouse wheel to scroll) and with the keyboard:

| Key | Action |
| --- | --- |
| `1` - `6` | Switch to Overview, Models, Launch & Profiles, Requests, Logs, System |
| `Tab` / `Shift+Tab` | Move focus forward / backward between controls |
| `Up` / `Down` / `Left` / `Right`, `Enter` | Navigate lists/tables/dropdowns and activate |
| `Ctrl+K` or `Ctrl+P` | Open the fuzzy command palette (views, instances, doctor, Prompt Lab, Benchmark, themes, URLs, root tasks) |
| `F1` or `?` | Show the keyboard help overlay |
| `r` or `Ctrl+R` | Refresh the current view (`r` works when not typing in an input) |
| `t` | Cycle color themes |
| `o` (or `b` on Overview) | Open the Basalt web console in your browser |
| `/` | Focus the filter input on views with a text filter |
| `Esc` | Close the current modal or cancel a dialog |
| `q` | Quit (asks what to do with running servers) |

The bottom of the screen is split into two clearly separated bars: **action buttons** on top, and a **key-badge hint bar** below the divider line. View-specific keys appear as badges on the left (they update with the current state, such as Start vs Stop), and global keys (`1-6`, `Ctrl+K`, `?`, `q`) are right-aligned.

Notifications (copied URL, action results, errors) appear briefly in the **top-right corner below the tabs**, fade in and out smoothly, and never cover bottom buttons or shift the page layout. Click a toast to dismiss it immediately.

## Non-interactive CLI

Every management screen action also has a script-friendly CLI subcommand. Common options (`--root`, `--instance`, `--port`, `--api-key`, `--json`) work either before or after the subcommand. Exit codes are `0` for success, `1` for a failed check/action, and `2` for usage or environment errors.

```sh
# Open the interactive UI (default when no subcommand is given)
uv run basalt-launcher tui --root "E:/path/to/basalt"
uv run basalt-launcher --root "E:/path/to/basalt"

# Status, doctor, config validation, logs
uv run basalt-launcher status --json
uv run basalt-launcher status --all-instances --json
uv run basalt-launcher doctor --json
uv run basalt-launcher config check --json
uv run basalt-launcher config check path/to/basalt_config.json --json
uv run basalt-launcher logs --lines 200
uv run basalt-launcher logs -f --level warn --src eng

# Start, stop, restart (start waits for Basalt health unless --detach is passed)
uv run basalt-launcher start --port 18080 --mock-engine
uv run basalt-launcher start --profile stable-256k
uv run basalt-launcher stop --instance default
uv run basalt-launcher stop --all
uv run basalt-launcher restart --profile speed-256k

# Environment profiles
uv run basalt-launcher profile list --json
uv run basalt-launcher profile show stable-256k
uv run basalt-launcher profile create "My setup" --from-config "E:/path/to/basalt_config.json"
uv run basalt-launcher profile validate "My setup"
uv run basalt-launcher profile apply "My setup" --config "E:/path/to/basalt_config.json"

# Instances
uv run basalt-launcher instance list --json
uv run basalt-launcher instance create "Second server" --port 18081
uv run basalt-launcher instance start "My setup" --port 18081 --name "Alt server"
uv run basalt-launcher instance stop alt-server
uv run basalt-launcher instance remove alt-server   # stop it first

# Per-model control and GPU fit precheck
uv run basalt-launcher models ls --json
uv run basalt-launcher models load <alias>
uv run basalt-launcher models unload <alias>
uv run basalt-launcher models sleep <alias>
uv run basalt-launcher models wake <alias>
uv run basalt-launcher models plan "E:/models/pack.basalt" --gpu 0 --kv int8 --context 262144 --json
```

Run `uv run basalt-launcher <subcommand> --help` for every available flag.

## Where files are stored

- For a source checkout, runtime data is stored in **`data/` inside this project folder** (it is excluded from Git):
  - `data/profiles/` - your saved custom Environment Profiles
  - `data/environments/` and `data/instances/<id>/` - generated configs, instance registry/runtime state, and server startup logs (`logs/server-*.log`)
  - `data/settings.json` - saved launcher preferences (such as root and scan folders)
  - `data/model_meta_cache.json` - `.basalt` header metadata cache
- Set the environment variable `BASALT_LAUNCHER_DATA_DIR` to any folder path to override the `data/` location. This is recommended if you install the package with `uv tool install .` (otherwise `data/` is placed relative to the installed package inside the tool environment).
- Profile and instance launches **never touch** `<basalt_root>/basalt_config.json`. Only an explicit **Apply** (in Launch & Profiles) or `profile apply` writes to a config file, and it first saves a `basalt_config.prev.json` backup next to it.
- API keys are never written into config files. Pass them with `--api-key` or the `BASALT_API_KEY` environment variable.

## Troubleshooting

- **`uv` is not recognized / `.bat` says uv is required**: install uv from the instructions above and open a **new** terminal so `PATH` updates, then run `uv --version`.
- **Launcher opened the wrong Basalt folder or cannot find `bin/basalt.exe`**: pass `--root "<path>"` explicitly once, or change root in **System -> Instances & root**. The chosen root is saved in `data/settings.json`.
- **A server fails to start or refuses a config**: open **System** and click **Run doctor** and **Config check**, open **Launch & Profiles** to inspect validation messages, or check **Logs** and `data/instances/<id>/logs/server-*.log` for early startup errors before HTTP comes up. Also check that the port is not already taken by another program.
- **Port already in use**: another Basalt or app is listening there. Pick a different port (`--port`, or per-instance port in System) or attach to the already-running Basalt instance via **Discover** on Overview.
- **Buttons like `Clear cache` or `VRAM` are greyed out**: those actions only work while the server process is running. Start the server first.
- **`Answer now` does nothing or reports "Not in thinking phase"**: `Answer now` only affects a generation that is currently in its thinking phase. Use it in **Prompt Lab** while thinking is streaming.
- **`models plan` takes a few seconds**: `--gpu-plan` briefly initializes CUDA to measure free VRAM. Close large GPU workloads if you want the cleanest measurement.
- **Borders look wrong or colors are missing**: use Windows Terminal, WezTerm, or another modern truecolor terminal (some bare `cmd.exe` configurations with legacy rendering or `NO_COLOR` set can strip colors).

## Documentation and contributing

- Release packaging and manifest policy: [docs/release-manifest.md](docs/release-manifest.md).
- User/developer design details:
  - [docs/configuration-and-instances.md](docs/configuration-and-instances.md) - parameter layering, multi-GPU placement, Windows limits, profiles vs raw config, supervision safety.
  - [docs/contracts.md](docs/contracts.md) - verified Basalt HTTP/SSE/control endpoints and backend contracts.
  - [docs/ui-contracts.md](docs/ui-contracts.md) - Textual view contracts, design system rules, and real Basalt data shapes.
- Developer and coding-agent guide (architecture, coding rules, tests): [AGENTS.md](AGENTS.md).

To run the test suite on a development machine:

```sh
uv run pytest
```

Tests that require real `.basalt` model packs skip automatically when those files are not present, so a fresh clone runs cleanly without downloading models.

## License

Copyright (c) 2026 ryanlew17. MIT License - the same open-source license as Basalt. See [LICENSE](LICENSE).
Process supervision and port-verification logic adapts concepts from Basalt's original console controller (MIT).
