# Basalt Launcher

A standalone, full-screen terminal launcher and manager for [Basalt](https://github.com/jesdga95/basalt) (`basalt serve`): live dashboard, model-family tools, safe multi-model Environment Profiles, streaming Prompt Lab chat, GPU-safe benchmarks, request monitor, logs, `doctor` and config tools, and multi-instance supervision. It also provides a script-friendly non-interactive CLI.

[Basalt](https://github.com/jesdga95/basalt) (repository: [jesdga95/basalt](https://github.com/jesdga95/basalt), website: [basaltllm.com](https://basaltllm.com)) is a local inference engine optimized for NVIDIA Blackwell GPUs on **Linux and Windows**. Because Basalt itself runs on NVIDIA Blackwell CUDA hardware and has no macOS build, **Basalt Launcher targets Windows and Linux only**. Basalt Launcher runs in its own folder outside Basalt's directory, talks to Basalt over HTTP/SSE and Basalt's CLI checks, and never imports Basalt's internal Python code.

Inspired by k9s, lazygit, btop, and gh. MIT licensed, copyright (c) 2026 [ryanlew17](https://github.com/ryanlew17).

## Requirements

- A working [Basalt](https://github.com/jesdga95/basalt) installation containing its engine (`bin/basalt.exe` on Windows, `bin/basalt` on Linux), its `.venv` server environment, and a v2 `basalt_config.json`. This launcher's releases track Basalt's versions (for example `v0.12.0` matches [Basalt `v0.12.0`](https://github.com/jesdga95/basalt/releases/tag/v0.12.0) and supports Basalt 0.12.0's adapter features).
- Supported platforms (set by Basalt's own hardware and OS support):
  - Windows 10 1903+ x64 or Windows on Arm, with an NVIDIA Blackwell GPU (RTX 50 series `sm_120`, or RTX Spark integrated Blackwell `sm_121`).
  - Linux x86-64 (AVX2) or Linux Arm64 (DGX Spark / GB10 `sm_121`), with an NVIDIA Blackwell GPU.
  - No macOS support (neither engine nor launcher runs on macOS). See Basalt's [platforms](https://github.com/jesdga95/basalt/blob/v0.12.0/docs/platforms.md) and [Requirements](https://github.com/jesdga95/basalt#requirements) for Basalt's GPU, NVIDIA driver (R580+), CUDA 13 cuBLAS, glibc and system RAM requirements (MoE experts that do not fit in VRAM live in system RAM).
- [uv](https://docs.astral.sh/uv/) on `PATH`. See the next subsection.
- A modern truecolor terminal such as Windows Terminal, WezTerm, Alacritty, or a modern Linux terminal emulator.

### Prerequisites: uv

Basalt Launcher's only external setup tool is [uv](https://docs.astral.sh/uv/). uv finds Python 3.12 or 3.13, creates `.venv`, and installs the versions pinned in `uv.lock`. `pyproject.toml` sets `python-preference = "system"`, so uv prefers a compatible Python already on the machine.

Install uv:

- Windows (PowerShell):
  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```
  Or with winget: `winget install --id=astral-sh.uv -e`
- Linux (shell):
  ```sh
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```
- Homebrew on Linux (Linuxbrew):
  ```sh
  brew install uv
  ```
- Or with pipx/pip already installed: `pipx install uv` (or `pip install uv`).

Open a new terminal and run `uv --version` to verify `PATH`. On a slow network, `UV_PYTHON_INSTALL_MIRROR` can point uv to a mirror if it ever downloads a Python build.

## Quick start

Either unpack a prebuilt launcher archive from a [release](https://github.com/ryanlew17/basalt-launcher/releases), or clone this repository. Release archives and source checkouts both contain `pyproject.toml` and `uv.lock` and no bundled `.venv`.

### Option A: From a release archive

Release archives are published per tag on the [Releases page](https://github.com/ryanlew17/basalt-launcher/releases); download the `basalt-launcher-vX.Y.Z-<platform>` file for the version you want from what is actually listed there (`windows-x64.zip`, `windows-arm64.zip`, `linux-x64.tar.gz`, or `linux-arm64.tar.gz`). The version on `main` (`pyproject.toml`) always tracks its target Basalt version and may be ahead of the latest published release archive; use Option B below if you want the newest commits on `main` before the next release is published.

Each archive unpacks into a single top-level folder `basalt-launcher-vX.Y.Z-<platform>/`. Example for version `0.12.0` once its release is published:

Linux example:

```sh
tar xzf basalt-launcher-v0.12.0-linux-x64.tar.gz
cd basalt-launcher-v0.12.0-linux-x64
uv sync
./basalt-launcher.sh --root /path/to/basalt
```

Windows (unzip the zip first; from PowerShell):

```powershell
cd basalt-launcher-v0.12.0-windows-x64
uv sync
.\basalt-launcher.bat --root "E:/path/to/basalt-v0.12.0-windows-x64"
```

### Option B: From source

```sh
git clone https://github.com/ryanlew17/basalt-launcher.git
cd basalt-launcher
uv run basalt-launcher --root "/path/to/basalt"
```

On Windows you can also double-click `basalt-launcher.bat`. On Linux you can use `./basalt-launcher.sh` (or `chmod +x basalt-launcher.sh` first if the execute bit was not preserved). The first `uv run` creates `.venv` and installs the locked dependencies automatically.

`--root` is optional when Basalt can be found. Lookup order:

1. `--root PATH` on the command line (or the folder of `--config` if it contains `bin/`).
2. The `BASALT_ROOT` environment variable.
3. The root saved in launcher settings (updated when you change root in **System -> Instances & root**).
4. Sibling folders named `basalt*` next to the launcher folder (newest version first).

Once open, **Overview -> Start** launches Basalt in the background with a hidden console and streams logs to disk. If you already started `basalt serve` yourself (for example `bin/basalt serve --config basalt_config.json` from the Basalt folder), click **Discover** on Overview to attach to it. Run **System -> Run doctor** at any time to see Basalt's driver, Blackwell GPU, cuBLAS and Python environment checks in one table.

## The six views

Press `1`-`6` (or click a tab) to switch views. Use the mouse freely: buttons, tabs, dropdowns, rows and scroll wheels all work. The dropdown on the top right switches which Basalt server instance you are looking at; the colored badge next to it shows its state.

| Key | View | What it does |
| --- | --- | --- |
| `1` | Overview | Live decode tok/s and sparkline, KV cache and slots, GPU VRAM/utilization meters, model load states, recent activity, and copyable endpoint URLs. Start (normal or lazy), Stop, Restart, Pause/Resume, Load/Unload, Clear cache, VRAM reserve, All instances summary, Prompt Lab, Benchmark, Discover. |
| `2` | Models | Browse models grouped by family (`MoE`/`Dense`), GPU, or state; filter with `/`; scan folders for `.basalt` packs; read Overview (shows the family's config presets), Family Guide and Overrides; jump to the selected model's family presets with `p` (or `m` menu); Add model wizard; add/edit LoRA and control vector adapter entries (`n` or `m` menu); `--gpu-plan` VRAM/RAM fit precheck; per-entry KV, context, spec, sampling and reasoning overrides filtered to each model's architecture. |
| `3` | Launch & Profiles | Manage global profiles and model-family parameter presets side by side. Filter the left profile list by model family (top-left family dropdown), assign a profile to a family with the editor's Family dropdown, and toggle `Changed only` to show/save only parameters that differ from defaults (on by default for new profiles). Edit four separated layers (`Server`, `Engine`, `Models` entries, `CLI`) with live conflict checks and command/config preview. `Check config` runs `basalt config check`; `Start` or `Apply` launches a profile or applies it (family presets merge only their family's entries, global profiles replace the config) with a `.prev.json` backup; the `Models` button jumps back to that family in Models. |
| `4` | Requests | Live request monitor filtered by status (All/Active/Errors), model, or `/` text. Side detail pane with answer, thinking, tools, timings and raw JSON views; `Enter` opens a full-screen reader; `Answer now` for requests with a session ID; `Clear finished` clears old rows. |
| `5` | Logs | Combined startup logs and SSE `/api/logs/stream`. Default Console (native) mode keeps clean server lines plus engine warnings/errors and hides progress noise; Engine verbose (all) shows everything. Level/source/regex filters, Follow (`f`), Pause (`p`), Wrap, Export (`E`). |
| `6` | System | `basalt doctor` hardware summary and check table, `config check` results, raw JSONC config viewer and validated editor (revision conflict protection and `.prev.json` restore), multi-instance create/start/stop/switch, and Basalt root switching. |

## Prompt Lab

Open **Prompt Lab** from the Overview bottom bar or with `Ctrl+K` -> `Open Prompt Lab`. Pick a **Model**, an **Effort** tier (offered according to that model's `supported_efforts`, or `Model default`) and **Max tokens**, type a message and press `Ctrl+Enter` (or click **Send**). `Enter` inserts a newline.

Assistant answers render Markdown like modern coding-agent CLIs: syntax characters stay visible (`**` remains visible in a muted color while the enclosed word is genuinely bold), with styled headings, lists, inline code, code blocks, quotes, links and strikethrough. Model output is rendered as plain text spans (never as Rich markup), so brackets in answers are never eaten. Thinking is shown in dim italic above the answer; text is UTF-8.

Prompt Lab attaches both an `x-client-request-id` header and a `session_id` to every request, so **Answer now** (`POST /v1/answer_now`) and **Stop** reliably target your stream. **Answer now** tells Basalt to close an active thinking phase early and answer immediately. **New chat** clears history and starts a fresh session ID; `Esc` closes the drawer. On the **Requests** view, `Answer now` only calls the API for requests whose original body carried a `session_id` (Basalt's `answer_now` does not accept short monitor IDs).

## Benchmark

**Benchmark** runs Basalt's `bin/basalt-bench` with presets (`Quick decode`, `Standard decode + 16k prefill`, `Community preset`, or `Custom fixtures`), repeats, fixture list and prefill size. Before starting, it checks every known Basalt instance and **refuses to run while a model is loaded or loading** so a loaded model never skews results. **Stop** terminates the benchmark process tree; **Ext. terminal** runs the command in a separate visible console window.

## Profiles and parameter layering

Basalt applies command-line flags to every model and gives them priority over the config file. Passing `--kv` or `--temperature` on the command line breaks mixed model families (for example Qwen4 together with Muse-Glimmer). Basalt Launcher avoids this by writing:

- `server`: pure server options (`host`, `port`, `max-loaded-models`, `lazy`, `mock-engine`, `log-colors`, etc.).
- `engine`: shared defaults (`MODEL_OPTIONS` and shared engine flags; unknown engine flags are skipped per model here). `adapter` and `base` are **never** written into `engine` (Basalt accepts them only in model entries).
- `models[i]`: normal entries carry `model`, `alias`, and overrides filtered by `arch`; adapter entries carry `base`, `adapter`, `alias`, and sampling/thinking overrides only. If your `basalt_config.json` is minimal (models with just `model` and `alias`), it stays that way: the launcher never injects `gpu`, `kv`, `max-context`, `spec`/`mtp-*`, or `resident-experts` defaults into entries or `--gpu-plan`, and Add Model / Edit entry leave them blank unless you explicitly choose a value (recommended KV formats are shown as dropdown choices, not auto-selected).
- Command line: only process-level flags (`--config`, `--port`, `--python`, `--api-key`) plus explicit `extra_cli` with a warning.

Because Basalt's defaults differ per model family (for example Muse Glimmer 1.5 packs default `kv` to `fp16` and `spec` to `16` with DFlash-2, `resident-experts` only turns on automatically when an expert profile applies, and the STQ pack author recommends `kv: "int8"` on STQ), leaving keys unset lets each pack run with its intended settings. For the Muse Glimmer 1.5 STQ `3.00bpw` pack on a 16 GB Windows card, avoid Linux's `--kv-resident auto`; `kv: "int8"` + `max-context: 131072` + `spec: 16` fits with `vram-reserve-mib: 300`, while `spec: 0` reaches `max-context: 262144` in pure VRAM. Meta's recommended Muse Glimmer 1.5 sampling defaults are `temperature: 1.0`, `top-p: 0.95`, `top-k: 64`.

API keys are never written into config files (Basalt refuses `api-key` there); pass them with `--api-key` or the `BASALT_API_KEY` environment variable. `lazy` and `mock-engine` are written into `server` config because Basalt has no `--no-lazy` switch.

Single-server multi-model modes follow `max-loaded-models`: swap mode (`1`) lets several models share one GPU by swapping, while parallel residency (`> 1`) requires pairwise disjoint GPU sets. On Windows, Basalt's RAM model parking (`model-cache-mib`) is unsupported and blocked by validation, and `/sleep` can return `501 unsupported` (use Unload or `idle-unload` to free VRAM). Full placement, multi-GPU `gpu-mode` rules, and `--gpu-plan` output fields: [docs/configuration-and-instances.md](docs/configuration-and-instances.md).

### Family-scoped configuration presets and Models <-> Profiles

Profiles follow model families so presets stay organized even as you add more models. There are two scopes:

- **Family-scoped presets (`family_id` set)**: belong to one model family (for example `Qwen4-35B-A3B` or `Muse-Glimmer-1.5-30B`).
  - **Apply** (in the UI or `profile apply`) **merges only parameter overrides onto non-adapter model entries of that family** in the target config. It preserves those entries' `model` paths and `alias` values, and **leaves all other model families, the top-level `engine` block, and `server.port` untouched** (a `.prev.json` backup is always written). This lets Qwen4 and Muse presets live side by side without replacing each other.
  - How parameters combine on merge: family-wide overrides from the `Engine` layer apply to every entry of that family; entries in the `Models` layer refine or override specific models (matched by model file path, then by `alias`, with generic recipes that have no model path acting as family-wide templates). Combined overrides are filtered through `FlagCatalog` for each entry's architecture, so a Qwen-only flag such as `kv-disk` never lands on a Muse model. Explicit non-port `Server` settings (e.g. `max-loaded-models`) also merge into `server`.
  - **Start** from a family preset launches a server using `<basalt_root>/basalt_config.json` (source config) **merged with the preset** rather than a reduced Muse-only or Qwen-only config. All models from your base config remain available in the server while the target family runs with your preset parameters. Merging always starts from the source config, so repeated starts are idempotent (no leftover overrides accumulating).
- **Global profiles (`family_id` empty, label `Global (all models)`)**: full configuration profiles (including legacy profiles and `imported-current-config`). `Apply` replaces the entire target config with `build_config(profile)` as before; `Start` runs only that profile's `models` list.

**Models <-> Profiles linkage:**

- **Models -> Profiles:** select a model in **Models** and press **`p`** (or `m` -> **Family config profiles...**). The app switches directly to **Launch & Profiles** filtered to that model's family, on the `Engine` layer. If presets exist for that family, they are shown and selected; if none exist yet, a starter family preset is created for you from that family's entries in `basalt_config.json` (with `Changed only` on). The Models Overview tab also lists the family's existing presets in the **Family presets** row.
- **Profiles -> Models:** in **Launch & Profiles**, choose the family in the editor's Family dropdown, and click the **Models** button beside it to jump back to **Models** grouped/filtered to that family.
- **Browsing presets by family:** use the dropdown above the profile list on the left (`All profiles` or a specific family) to isolate just one family's presets. Changing the editor's Family dropdown re-scopes the current profile without deleting its draft.

**`Changed only` option (`only_changed`):**

- Shown as the **`Changed only`** checkbox in the family bar of **Launch & Profiles**. It is a **saved option on the profile** (`only_changed` in its JSON file) and **defaults to ON when creating new profiles** (via `New`, via `p` auto-create, or via `profile create --family`).
- When **ON**, the parameter tables in `Server`, `Engine`, and `Models` layers show **only parameters that differ from defaults** (explicitly set values with no fixed default are kept; `Models` shows this recipe's explicit overrides). To **add or change a parameter** that is currently hidden by the filter, either uncheck `Changed only` to browse all parameters, or **type the exact key name in the filter box and press `Enter`** to open its value editor directly.
- When **saving** a profile with `Changed only` ON, the launcher prunes values equal to known flag defaults from `server`, `engine`, and recipe overrides so the saved profile file stores only non-default deltas. Existing profiles created before this feature default to OFF unless you turn it on and save.

CLI support for family presets:

```sh
# Create a family-scoped preset from config (only_changed defaults to on)
uv run basalt-launcher profile create "Muse STQ 128K" --family Muse-Glimmer-1.5-30B --from-config "E:/path/to/basalt_config.json"

# Apply merges ONLY that family's entries into the target config (keeps backup; other models untouched)
uv run basalt-launcher profile apply <profile-id> --config "E:/path/to/basalt_config.json"

# Start launches a server with base config merged with this family preset
uv run basalt-launcher start --profile <profile-id> --port 18080
```

### Adapters and Basalt 0.12.0 parameter changes

Basalt 0.12.0 runs LoRA adapters and control vectors beside a base model without a second copy of its weights, each under its own model name (Qwen4-35B-A3B, Qwen3.8-Flash-Next, Muse Glimmer 1.5, Mistral 5 Nano, and DeepSeek 4.1; see Basalt's official [Adapters guide](https://github.com/jesdga95/basalt/blob/v0.12.0/docs/configuration/adapters.md) for exact limits).

- **Model-bound adapter:** put `adapter` in a normal model entry (or a Profile recipe's overrides) to apply an adapter to that entry's own name: a file path string, an object like `{"file": "v.gguf", "mode": "project", "scale": 0.8, "decode-only": true}`, or a list of them.
- **Named adapter entry (`base` + `adapter`):** in **Models**, press `n` (or choose **Add adapter entry...** in the `m` actions menu) to create an entry such as `{"alias": "Qwen4-steered", "base": "Qwen4", "adapter": "vector.gguf"}` in `basalt_config.json`. `e` edits it, `x` removes it. In **Launch & Profiles**, importing a config that has adapter entries turns them into adapter recipes you can edit in the Models layer (`base`, `adapter`, and the 16 allowed sampling/thinking keys).
- **Adapter entry rules enforced by validation:** `base` must be the `alias` of a non-adapter model entry in the same config; `alias` is required and unique; only the 16 sampling/thinking keys (`temperature`, `top-p`, `top-k`, `min-p`, penalties, `seed`, `reasoning-*`, `thinking-loop-tokens`, `thinking-max-codeblocks`, `answer-room`, `fit-max-tokens`) may appear beside `base`/`adapter`/`alias` - engine settings like `kv`, `gpu`, `max-context`, or `terse` belong on the base entry.
- **Shared engine behavior:** load/unload/sleep/wake actions on an adapter row in Models or the CLI act on its base model's engine (the launcher routes them to `base_alias`). Adapter entries are fixed at server start: restart the server after adding or changing them. Once adapter entries exist in a config, clients must send an explicit `model` name (unknown or missing names get HTTP 404). `models ls` and `models ls --json` show each adapter's `parent`.
- **Removed in Basalt 0.12.0:** the old `--control-vector`, `--control-vector-scaled`, `--control-vector-layer-range`, `--cvec-mode`, and `--cvec-dir` flags/config keys and the `experimental_speed_projection` request field are gone. Basalt's `config check` refuses them and the launcher reads flags from `flags.toml`, so they are not offered for new configs; use `adapter` / `--adapter` instead. Basalt 0.12.0 release archives also no longer include Qwen3.6-35B-A3B (`qwen35moe`); its successor is Qwen4-35B-A3B (custom source builds with `-DBASALT_MODELS=qwen35moe` still work).
- **New options:** `terse` (switch, under `engine` or a model entry: appends the Qwen Sharp terse block on Qwen4 unless the request sets `chat_template_kwargs.terse`), `log-colors` (`auto`/`on`/`off`, pure server option), `basalt-bench --notes TEXT`, and `--kv-resident host` (Mistral 5 Nano, Muse Glimmer 1.5) or `--kv-resident auto` (Muse Glimmer 1.5) alongside numeric `kv-resident` cell counts for Qwen4. Host/auto KV modes can run with multiple slots; numeric `kv-resident > 0` and `kv-disk` streaming still require `max-running = 1`, and `kv-disk` still requires numeric `kv-resident >= max(20480, spec * 2056)` and `kv = "int8"`.

### Upgrading an installed Basalt (for example 0.11.0 -> 0.12.0)

Unpack the new Basalt archive side by side (`basalt-v0.12.0-...` next to `basalt-v0.11.0-...`), run `uv sync` inside the new folder to create its `.venv`, copy your `basalt_config.json` (and any cuBLAS/FFmpeg DLLs you placed beside `basalt.exe` or launcher helper scripts) into the new folder, then verify with `bin/basalt config check basalt_config.json` and `bin/basalt doctor`. Point the launcher at the new folder via `--root`, `BASALT_ROOT`, or **System -> Instances & root**, and update saved instance `root` / profile `basalt_root` values if they pointed to the old folder (profiles saved in launcher `data/profiles/` can also be re-imported from the new `basalt_config.json`). Pack format (`v2`/`v3`) and config version (`2`) are unchanged, so existing `.basalt` packs do not need reconversion.

## Multi-instance and quitting

**System -> Instances & root** (or the `instance` CLI subcommands) creates independent instances with their own ports, generated configs and log files. Switch between them from the top-right dropdown or pick **All instances** in that dropdown for a combined Overview table.

Pressing `q` while Basalt is running offers three explicit choices:

1. Leave Basalt server(s) running and quit launcher (models keep serving).
2. Stop current Basalt instance and quit.
3. Cancel and stay in the launcher.

Process stops signal only verified process trees (checked with PID creation time and Basalt ownership plus `/health`).

## Keyboard shortcuts

| Key | Action |
| --- | --- |
| `1` - `6` | Switch views |
| `Tab` / `Shift+Tab` | Move focus between controls |
| `Up` / `Down` / `Left` / `Right`, `Enter` | Navigate lists/tables/dropdowns and activate |
| `Ctrl+K` / `Ctrl+P` | Command palette (views, instances, Prompt Lab, Benchmark, doctor, themes, URLs) |
| `F1` or `?` | Keyboard help overlay |
| `r` / `Ctrl+R` | Refresh current view |
| `t` | Cycle color themes |
| `o` (or `b` on Overview) | Open Basalt web console in browser |
| `/` | Focus filter input (where supported) |
| `Esc` | Close modal / cancel dialog |
| `q` | Quit |

In **Models** specifically, `e` edits the selected config entry, `a` opens the Add model wizard, `n` opens the Add adapter entry form, `p` opens the selected model's family config presets in Launch & Profiles, `x` removes the selected entry from config (never deletes files on disk), and `m` opens the model actions menu.

At the bottom of the screen, action buttons sit on a bar separated by a divider line from the **key-badge hint bar**: view-specific keys appear as chips on the left (they adapt to state, e.g. Start vs Stop), and global keys are right-aligned. Notifications appear briefly in the top-right corner below the tabs with slide/fade animations, never shifting page layout or covering bottom buttons; click a toast to dismiss it.

## Non-interactive CLI

Every management task also has a CLI subcommand. Common options (`--root`, `--instance`, `--port`, `--api-key`, `--json`) work before or after the subcommand. Exit codes: `0` success, `1` failed check/action, `2` usage or environment error.

```sh
# Interactive UI (default when no subcommand is given)
uv run basalt-launcher tui --root "E:/path/to/basalt"

# Status, doctor, config check, logs
uv run basalt-launcher status --json
uv run basalt-launcher status --all-instances --json
uv run basalt-launcher doctor --json
uv run basalt-launcher config check --json
uv run basalt-launcher logs --lines 200
uv run basalt-launcher logs -f --level warn --src eng

# Start, stop, restart
uv run basalt-launcher start --port 18080 --mock-engine
uv run basalt-launcher start --profile imported-current-config
uv run basalt-launcher stop --instance default
uv run basalt-launcher stop --all
uv run basalt-launcher restart --profile imported-current-config

# Profiles and instances
uv run basalt-launcher profile list --json
uv run basalt-launcher profile create "My setup" --from-config "E:/path/to/basalt_config.json"
uv run basalt-launcher profile create "Qwen preset" --family Qwen4-35B-A3B --from-config "E:/path/to/basalt_config.json"
uv run basalt-launcher profile validate "My setup"
uv run basalt-launcher profile apply "My setup" --config "E:/path/to/basalt_config.json"
uv run basalt-launcher instance list --json
uv run basalt-launcher instance create "Second server" --port 18081
uv run basalt-launcher instance start "My setup" --port 18081 --name "Alt server"
uv run basalt-launcher instance stop alt-server

# Model control and fit precheck
uv run basalt-launcher models ls --json
uv run basalt-launcher models load <alias>
uv run basalt-launcher models unload <alias>
uv run basalt-launcher models plan "E:/models/pack.basalt" --gpu 0 --kv int8 --context 262144 --json
```

Run `uv run basalt-launcher <subcommand> --help` for all flags.

## Configuration and data

- Runtime data lives in **`data/` inside the launcher folder** for source checkouts and release archives: `data/profiles/` (your custom profiles), `data/environments/` and `data/instances/<id>/` (generated configs, `registry.json`, runtime state, and `logs/server-*.log`), `data/settings.json` (saved root and scan folders), and `data/model_meta_cache.json`.
- Set `BASALT_LAUNCHER_DATA_DIR` to override `data/` (recommended if you install with `uv tool install .` so data is not stored inside the tool environment). `data/` and `.venv/` are excluded from Git.
- Default profile/instance launches generate configs under `data/` and **never modify** `<basalt_root>/basalt_config.json`. Only an explicit **Apply** (`profile apply` or Launch & Profiles `Apply`) writes a config file, first saving `basalt_config.prev.json` beside it.

## Troubleshooting

- **`uv` not found**: install uv as above and open a new terminal so `PATH` updates; `basalt-launcher.bat` and `basalt-launcher.sh` print the install command when uv is missing.
- **Wrong Basalt folder or engine missing**: pass `--root "<path>"` or change root in **System -> Instances & root**; confirm `bin/basalt.exe` (Windows) or `bin/basalt` (Linux) exists there.
- **Server fails to start or config rejected**: run **System -> Run doctor** and **Config check**, inspect validation errors in Launch & Profiles, and read **Logs** or `data/instances/<id>/logs/server-*.log` for pre-HTTP startup errors. Check for port conflicts with another Basalt or process.
- **Greyed-out buttons** such as `Clear cache` or `VRAM`: they only work while the Basalt server process is running.
- **`Answer now` reports not in thinking phase**: it only shortens an active thinking phase. Prompt Lab supports it directly during thinking.
- **Missing Blackwell GPU, cuBLAS or driver errors**: these come from Basalt itself; follow Basalt's [Requirements](https://github.com/jesdga95/basalt#requirements) (NVIDIA R580+ driver, CUDA 13 cuBLAS on the loader path or beside `basalt.exe` on Windows, NVIDIA Blackwell GPU). `--gpu-plan` and hardware doctor checks need a working Basalt CUDA environment.
- **Upstream Basalt 0.12.0 notes:** `/metrics` answers HTTP 503 while the server is still starting (normal; the dashboard polls again once ready). Upstream also tracks a Windows issue where, with several models in one config, loading another model after unloading the first can fail until the server restarts ([#4961](https://github.com/jesdga95/basalt/issues/4961)); restarting the server works around it.
- **`ffmpeg -version` works but Basalt `doctor` says "video input is off (no FFmpeg libraries found)"**: this is an engine dynamic-linking detail, not a launcher `PATH` issue (the launcher inherits your system `PATH` unchanged). Per Basalt's official [FFmpeg for video notes](https://github.com/jesdga95/basalt/blob/v0.12.0/docs/platforms.md#ffmpeg-for-video), Basalt loads FFmpeg **shared libraries** (`avformat-63.dll` for FFmpeg 9, `avformat-62.dll` for FFmpeg 8, `61` for 7, `60` for 6, plus matching `avcodec`/`avutil`/`swscale`/`swresample` DLLs) at runtime. Popular `gyan.dev` `full_build` packages are **static builds** (`--enable-static` in `ffmpeg -version`, only `.exe` files in `bin/`): their `ffmpeg.exe` works on the command line but exposes no DLLs for Basalt to load. Fix it by either:
  1. Downloading a **shared build** ([gyan.dev](https://www.gyan.dev/ffmpeg/builds/) `full_build-shared`, or [BtbN FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds) `win64-gpl-shared.zip`) and copying its `bin/*.dll` files **beside `basalt.exe`** (recommended: works regardless of `PATH`), or
  2. Putting the shared build's `bin/` directory on your system/user `PATH` and reopening the terminal/launcher.
  Verify with `bin/basalt doctor` or **System -> Run doctor**: you should see `video input: FFmpeg ...` instead of the warning. Also note Muse Glimmer 1.5 only reads video when `vision` is set to `dynamic` (e.g. in its family preset); text and image inputs work without FFmpeg.

## Documentation

- **User guides:** [release archives and manifest](docs/release-manifest.md) (archive contents, `release.json`, SHA-256 verification), [configuration layers, multi-GPU placement, and multi-instance rules](docs/configuration-and-instances.md).
- **Upstream Basalt:** [github.com/jesdga95/basalt](https://github.com/jesdga95/basalt), [Basalt Requirements](https://github.com/jesdga95/basalt#requirements), [Basalt platforms and release archives](https://github.com/jesdga95/basalt/blob/v0.12.0/docs/platforms.md#release-archives), [Basalt adapters guide](https://github.com/jesdga95/basalt/blob/v0.12.0/docs/configuration/adapters.md), [Basalt releases](https://github.com/jesdga95/basalt/releases).
- **Architecture contracts:** [Basalt HTTP/SSE and backend contracts](docs/contracts.md), [UI contracts and data shapes](docs/ui-contracts.md).
- **Releasing:** [docs/release-manifest.md](docs/release-manifest.md) (version tracking and repeatable runbook).
- **Coding agents:** read [AGENTS.md](AGENTS.md) for module map, hard rules, tests, and Textual 8 notes.

## Credits

- **Upstream engine:** [Basalt](https://github.com/jesdga95/basalt) ([basaltllm.com](https://basaltllm.com)), founded by Jesus Gulfo ([@jesdga95](https://github.com/jesdga95)) and built with its [community](https://github.com/jesdga95/basalt/graphs/contributors); code licensed under MIT. Basalt Launcher's process supervision and port-verification concepts and release packaging conventions adapt Basalt's MIT-licensed work; see [THIRD_PARTY_LICENSES](THIRD_PARTY_LICENSES).
- **Libraries:** [Textual](https://github.com/Textualize/textual) and [Rich](https://github.com/Textualize/rich) (MIT), [httpx](https://github.com/encode/httpx) (BSD-3-Clause), [psutil](https://github.com/giampaolo/psutil) (BSD-3-Clause); setup tooling by [Astral's uv](https://github.com/astral-sh/uv).

### Independence and branding notice

Basalt Launcher is an independent project, not an official Basalt release, and is not affiliated with or endorsed by Basalt's author. This repository **does not include Basalt's logo, lockup images, icons, screenshots, or engine binaries**, and its README uses no Basalt artwork. The name `Basalt` and Basalt's logo are brand identifiers of the Basalt project and its author, not covered by the MIT software license; they are referenced here only descriptively to identify the engine this launcher manages.

## License

MIT, see [LICENSE](LICENSE). Copyright (c) 2026 [ryanlew17](https://github.com/ryanlew17). Third-party MIT notices for adapted concepts are kept in [THIRD_PARTY_LICENSES](THIRD_PARTY_LICENSES).
