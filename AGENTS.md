# AGENTS.md - Developer and Coding-Agent Guide

This file is for developers and coding agents working on **Basalt Launcher**. For the
human-friendly user guide, see `README.md`. For deep technical specs, see `docs/`.

## 1. Project summary

Basalt Launcher is a standalone terminal manager and non-interactive CLI for Basalt
(`basalt serve`). It lives in its own repository and must never depend on Basalt's internal
Python packages (`serve.*` or `tools.*` inside a Basalt release folder).

- Stack: Python `>=3.12,<3.14`, Textual `>=8,<9` (verified on 8.2.8), `httpx>=0.28`, `psutil>=7`.
- Packaging: `hatchling`, `src/` layout, console script `basalt-launcher = "basalt_launcher.cli:main"`.
- Package manager / runner: `uv` (the only external runtime tool expected on user machines).
- License: MIT (`LICENSE` and `pyproject.toml`).

## 2. Repository map

| Path | Responsibility |
| --- | --- |
| `src/basalt_launcher/cli.py` | Argparse CLI (`tui` default when no subcommand, `status`, `doctor`, `config check`, `logs`, `start`/`stop`/`restart`, `profile`, `instance`, `models`) and non-interactive JSON/plain output. |
| `src/basalt_launcher/app.py` | `BasaltLauncherApp` Textual `App`: header bar, `Tabs` nav, `ContentSwitcher` with 6 views, `#keybar` hint chips, global key routing (`on_key`), instance switching, header ticks, notifications (`notify`, `notify_info`, `_refresh_notifications`), palette commands, quit flow. |
| `src/basalt_launcher/paths.py` | Portable runtime paths (`data/` next to project root unless `BASALT_LAUNCHER_DATA_DIR` is set), settings load/save, Basalt root resolution (`resolve_basalt_root`). `LAUNCHER_ROOT` is `Path(__file__).resolve().parents[2]`. |
| `src/basalt_launcher/api.py` | `BasaltClient` HTTP/SSE wrapper (`httpx`), per-request `timeout=` on read methods, `iter_state_stream`, `iter_log_stream`, action methods raising `ApiError`. |
| `src/basalt_launcher/process.py` | `InstanceSupervisor` and `ManagedInstance`: instance registry, generated configs, hidden process spawn, PID `create_time` verification, ownership checks, start/stop/restart, attach/discover, startup log tailing, `client_for` (shared) vs `new_client` (private). |
| `src/basalt_launcher/profiles.py` | `EnvironmentProfile` and `ProfileStore`, layered config building/validation, model-entry placement vs arch rules, adapter recipe support (`ADAPTER_ENTRY_OPTIONS` 16-key whitelist, `ModelRecipe.base`/`adapter`), family-scoped presets (`family_id` merge via `merge_profile_into_config` / `build_profile_launch_config` / `build_family_profile`), `only_changed` pruning (`prune_profile_defaults`, `value_differs_from_default`), import/export, environment config writer. |
| `src/basalt_launcher/model_family.py` | `ModelFamilyCatalog` + `.basalt` binary header/`meta` reader (`read_model_meta`) and model file scanning; pure `struct` reads without loading weights. |
| `src/basalt_launcher/flags_catalog.py` | `FlagCatalog` over Basalt's `data/flags.toml`: `scope`, `doc.where == "entry only"`, `models`/`except` arch applicability, and value validation (`kv-resident` `N\|host\|auto`, `sampling`/`budget`/`answer-room` numeric rules, `validate_adapter_spec` and `normalize_adapter_paths`). |
| `src/basalt_launcher/planner.py` | Wrapper for `basalt --gpu-plan` dry-run VRAM/RAM fit prechecks and parsing verdicts. |
| `src/basalt_launcher/config_io.py` | JSONC loader/writer, atomic text writes, `.prev.json` backup on explicit config saves. |
| `src/basalt_launcher/doctor.py` | Runs `basalt doctor --json` and `config check` and normalizes results for System view. |
| `src/basalt_launcher/console_logs.py` | Pure log formatting helpers: native console filtering (`srv` lines + engine WARN/ERROR), dedup across dual tail sources, load byte-progress parser. |
| `src/basalt_launcher/types.py` | Dataclasses (`ModelRecipe` (optional `base`/`adapter` fields for 0.12.0 adapters), `EnvironmentProfile` (`family_id` family-preset scope and `only_changed` flag; omitted from `to_dict` when empty/False), `InstanceInfo`, `RuntimeSnapshot`, `ActionResult`, `ApiError`, etc.) and `clean_error_message` (strips newlines/non-ASCII for ASCII toasts). |
| `src/basalt_launcher/screens/*.py` | Six management Views (`dashboard.py` `DashboardView`, `models.py` `ModelsView`, `launch.py` `LaunchView`, `requests.py` `RequestsView`, `logs.py` `LogsView`, `system.py` `SystemView`), all `Widget` subclasses inside `ContentSwitcher`. |
| `src/basalt_launcher/theme.py` | `basalt-dark` `Theme`, color variables, shared hex tokens for programmatic `Text` styles, `load_global_css()` (`styles.tcss`). |
| `src/basalt_launcher/styles.tcss` | Global App CSS design system (buttons, inputs, selects, tables, trees, tabs, modals, toasts, shared bar heights). |
| `src/basalt_launcher/widgets.py` | Shared `StatCard`, `GpuCard`, `MeterBar`, `StatusBadge`, formatters, and `render_key_hints` (key badge chips + labels). |
| `src/basalt_launcher/modals.py` | Reusable modals (`ConfirmModal`, `ChoiceModal`, `HelpModal`, `TextPromptModal`, `FormField`/`FormModal`, `KeyValueEditModal`). |
| `src/basalt_launcher/prompt_lab.py` | `stream_chat_completion` SSE client, `PromptLabModal` (streaming chat, effort tiers, Answer Now, Stop), `BenchmarkModal` (GPU idle guard + `basalt-bench` runner). |
| `src/basalt_launcher/md_inline.py` | Markdown renderer that preserves every source character (`t.plain == source_line`) and applies inline/block styles (`**` kept muted, inner text bold). |
| `src/basalt_launcher/toasts.py` | `ModernToastRack`, `MainScreen`, `polish_toast_rack`: non-docked top-right toasts with slide/fade enter and fade-out exit animations. |
| `src/basalt_launcher/testing.py` | Test-only fakes: `FakeClient`, `FakeManagedInstance`, `FakeSupervisor`, `FakeAppContext`, `HostApp`. |
| `src/basalt_launcher/__main__.py` | `python -m basalt_launcher` entry point (used by `basalt-launcher.bat`). |
| `tools/` | Release helpers `package_release.py` (platform archives) and `release_manifest.py` (`release.json`), mirroring Basalt's tools. |
| `basalt-launcher.sh` / `basalt-launcher.bat` | Linux shell and Windows batch launcher scripts (run `uv run python -m basalt_launcher`). |
| `THIRD_PARTY_LICENSES` | MIT notices for adapted Basalt concepts (ASCII attribution) and dependency license notes. Never omit from release archives. |
| `tests/` | Pytest suite (unit, mocked HTTP/process tests, headless Textual Pilot tests, geometry tests, release tools, ASCII hygiene). |
| `docs/` | `configuration-and-instances.md` (layering/placement/multi-instance), `contracts.md` (Basalt integration and HTTP contracts), `ui-contracts.md` (UI contracts and data shapes). |

## 3. Environment and commands

- Use the project's own `.venv` (`uv sync` or `uv run ...`). Never run project tests with a
  Basalt release folder's `.venv`.
- `pyproject.toml` sets `[tool.uv] python-preference = "system"` to avoid unnecessary Python
  downloads when a local Python 3.12/3.13 exists.

Standard commands:

```sh
uv sync                                  # create/update .venv from pyproject.toml and uv.lock
uv run pytest                            # run full test suite (pyproject addopts = -q)
uv run pytest tests/test_prompt_lab.py   # run specific test files
uv run basalt-launcher --help            # CLI entry point
uv run basalt-launcher --root <path>     # run TUI against a Basalt install
uv build                                 # build wheel and sdist into dist/ (clean up afterwards)
```

Offline / no-Python-download / CI-friendly run (also safe when `uv` is configured but `.venv`
is already built):

```sh
UV_PYTHON_DOWNLOADS=never uv run --no-sync pytest -o addopts="" -q
# Or directly with the project interpreter:
.venv/Scripts/python.exe -m pytest -o addopts="" -q        # Windows
.venv/bin/python -m pytest -o addopts="" -q               # Linux
```

When piping pytest output in bash, always enable `set -o pipefail` first so `pytest | tail`
does not mask a failing exit code.

## 4. Hard rules

### Pure ASCII English (enforced by tests)

Every repository file that is tracked or untracked-non-ignored must be **100% ASCII English**:
source code, comments, docstrings, string literals, test names, docs, `.bat`, `.gitignore`,
`.gitattributes`, and Git commit messages.

- Never write CJK characters, em/en dashes, curly quotes, Unicode arrow characters (ASCII `->`
  is fine), or Unicode box characters in source literals (Textual draws borders at runtime).
- Tests that need non-ASCII input build it with `chr(...)`, e.g. `zh = chr(0x7c97) + chr(0x4f53)`.
- `tests/test_repo_hygiene.py` enforces this via `git ls-files --cached --others --exclude-standard`.
  It also checks that `LICENSE` starts with `MIT License\n` and `README.md` contains the exact
  section text `Prerequisites: uv` plus `astral.sh/uv/install.ps1`, `astral.sh/uv/install.sh`,
  and `brew install uv` - keep those in any README rewrite.

### Line endings (LF)

- Use LF (`\n`) line endings for all text files except `.bat` (CRLF for `.bat` via `.gitattributes`).
- On Windows, Python's `Path.write_text()` converts `\n` to `\r\n` by default. When editing
  files from a script, use `p.write_bytes(text.replace("\r\n", "\n").encode("ascii"))` or pass
  `newline="\n"` so files stay LF and diffs do not show whole-file rewrites or trailing `\r`
  whitespace errors. Run `git diff --check` before committing.

### Platform scope and upstream branding

- Supported OS platforms are Windows and Linux only. Basalt requires NVIDIA Blackwell GPUs on
  Windows or Linux and does not run on macOS; never add macOS build targets, release assets,
  or macOS installation instructions (keep the word `macOS` only in explicit "not supported" notes).
- Never copy or bundle Basalt's logo, lockup images (`basalt-lockup-*`), icons, donate graphics, or
  screenshots, and never present this repository as an official Basalt release. Link upstream
  Basalt descriptively via `https://github.com/jesdga95/basalt` and credit Jesus Gulfo (`@jesdga95`)
  and contributors in `README.md` (`Credits` and independence notice). Keep any adapted MIT
  attribution in `THIRD_PARTY_LICENSES` (pure ASCII `Jesus Gulfo` spelling) and ship
  `THIRD_PARTY_LICENSES` in every release archive.

### Git, gitignore, and generated files

- Never commit `.venv/`, `data/`, `__pycache__/`, `.pytest_cache/`, `build/`, `dist/`, `*.egg-info/`,
  `.env` files, logs, screenshots, or real Basalt `basalt_config.json` copies. These are covered
  by `.gitignore`.
- `data/` inside the project folder is the **user's portable runtime data directory** when the
  app runs locally. It holds `data/profiles/` with real user Environment Profiles. Never delete
  `data/profiles/` or treat all of `data/` as disposable test cache. Unit tests are isolated from
  it automatically (`conftest.py` sets `BASALT_LAUNCHER_DATA_DIR` per test to `tmp_path`).
- Use English Conventional Commit messages (e.g. `fix(ui): ...`, `feat(core): ...`). Do not run
  `git push`, create remotes, or publish packages unless the user explicitly asks.

### Safety boundaries around Basalt

- Never modify a Basalt installation directory or its `basalt_config.json` in tests. Write tests
  against temp config copies and `FakeSupervisor`/`tmp_path`.
- Unit/integration tests must never load real models and must never bind or talk to port 8080.
  Use `FakeClient`/`FakeSupervisor` or mocked `httpx` transports and ephemeral ports.
- If the user asks for real-machine verification of Basalt or models, run the test server on a
  separate port (e.g. `18080`) using an isolated supervisor data directory
  (`InstanceSupervisor(root=..., data_dir=temp_dir)`), keep `<basalt_root>/basalt_config.json`
  untouched, and afterwards stop the test server, close any windows you opened, and verify GPU
  memory returns to baseline.
- Never kill processes by a PowerShell/CIM command-line filter that also matches the currently
  running shell command itself. Match window titles of specific executables (`mintty`) or
  exact PIDs captured at process creation.

## 5. Architecture invariants

### Backend and HTTP client ownership

- **Shared vs private HTTP clients** (the main cause of Windows `WinError 10038` socket bugs):
  - `supervisor.client_for(...)`, `app.current_client(...)`, `app.client_for(...)` return a
    shared poller client. Never `.close()` it from views or workers.
  - `supervisor.new_client(...)`, `ManagedInstance.new_client(...)`, `app.new_client(...)`
    return a private client. Close it in `finally`. Use private clients in all background
    worker actions and SSE loops.
- Config layering: `server` (pure server flags), `engine` (shared `MODEL_OPTIONS` (31 keys in
  Basalt 0.12.0 including `terse`; 30 in 0.11) + shared engine flags that auto-skip unsupported
  models), `models[i]` (entry overrides filtered by `arch`, or adapter entries with `base` +
  `adapter` + `ADAPTER_ENTRY_OPTIONS`), CLI (process-level flags only). API keys go on CLI/headers,
  never into JSON configs. `lazy` and `mock-engine` are written into `server` config because Basalt
  has no `--no-lazy` switch.
- Adapter rules (Basalt 0.12.0+, see `docs/configuration-and-instances.md` section 2a):
  - `adapter` and `base` never go in `engine` (`doc.where == "entry only"` on `adapter` in
    `flags.toml`; `FlagCatalog.engine_specs()` only returns `in_engine=True` specs). `adapter`
    stays in `entry_specs()` for supported archs and accepts str/dict/list values.
  - Adapter entries (`recipe.base` non-empty, emitted without `"model"`) allow only `alias`,
    `base`, `adapter`, and the 16 `ADAPTER_ENTRY_OPTIONS` (not `terse`, `kv`, `gpu`, `max-context`,
    etc.). `base` must be the `alias` of a non-adapter model entry in the same config.
  - `validate_profile` reports misplaced `MODEL_OPTIONS` in `profile.server` even though
    `build_config` moves them into `engine` as an emission safety net (existing convention).
  - When instance configs are copied into `data/instances/<id>/`, `_normalize_config_paths`
    resolves relative `model`, `adapter` files, `image-dir`, and `tokenizer` against the source
    config directory. Profile `basalt_root` overrides instance root only if that directory exists.
- **Never invent model parameter defaults** (explicit user rule for minimal configs):
  - When `gpu`, `kv`, `max-context`, `spec`/`mtp-*`, or `resident-experts` are absent from a
    profile/config, never inject them into generated configs, model entries, Add/Edit forms,
    `validate_profile` placement logic, or `--gpu-plan` commands. Basalt's own per-model/pack
    defaults apply (note `flags.toml` `flag.default` for `spec` is `0` on the CLI, but the server
    applies model defaults such as `16` on Muse Glimmer 1.5 30B; `kv` default comes from the
    pack/model (`fp16` on Muse Glimmer 1.5); `resident-experts` is auto-on only with a profile).
  - `ModelFamilyCatalog.default_recipe_overrides()` intentionally returns `{}`. `FamilyInfo`
    `recommend_kv`/`recommend_context` are reference hints for option lists only, never
    auto-selected into `overrides`. `ProfileStore._seed_builtins()` seeds only a faithful
    `imported-current-config` mirror (no hardcoded `spec`/`kv`/`vram-reserve` variant profiles).
  - `run_gpu_plan` / `build_gpu_plan_command` omit `--gpu`, `--kv`, `--max-context` when unset.
    Raw `basalt --model ... --serve` CLI takes `--vision` as a boolean switch (`--vision dynamic`
    is only valid in JSON config `vision` or on the Python server CLI, not on raw engine CLI).
  - `_on_add_model_done`: when `values` contains a `"overrides"` dict, use it verbatim even when
    `{}` (never run a flat-dict fallback that would insert an `"overrides"` key into `models[i]`).
- **Family-scoped profiles, `only_changed`, and Models <-> Profiles linkage:**
  - Scope split on `EnvironmentProfile.family_id`:
    - `family_id == ""` (global profile, e.g. legacy profiles and `imported-current-config`): keeps
      `build_config` full-replacement on `Apply` and standalone config on `Start`. Do NOT change global
      behavior without updating its tests (`tests/test_ui_launch.py` expects full-config apply for `prof-a`).
    - `family_id` non-empty (family preset): `Apply` and CLI `profile apply` use
      `merge_profile_into_config` onto the target config; `Start` and `create_instance` use
      `build_profile_launch_config` (always merges from `<root>/basalt_config.json` source config so
      repeated starts are idempotent and all base models stay in the server). Merge rules: preserve
      each model entry's `model` and `alias`, other families' entries, top-level `engine`, and
      `server.port`; merge non-port explicit `prof.server` keys; combine `prof.engine` shared overrides
      with matching recipe overrides and filter via `FlagCatalog.strip_unsupported` for the entry's
      `arch` (guard `strip_unsupported` with non-empty `all_specs()` so an empty flag catalog never
      strips everything). Recipe precedence: generic (`model=""` and no `alias`) -> `alias` match ->
      resolved `model` path match (later wins). Skip model-specific `kv-disk`/`kv-resident` streaming
      checks on generic `model=""` family template recipes in `validate_profile`.
  - `only_changed` (savable field on `EnvironmentProfile`, default False on the dataclass for legacy
    profiles, **default True on every newly created profile** in `_prompt_new_profile`,
    `build_family_profile` / `profile create --family`, and `open_for_family` auto-create):
    - When ON, `_rebuild_params_table` and `_rebuild_recipe_table` show only non-default values
      (`value_differs_from_default`; for adapter recipes also keep structural `base`/`adapter` rows).
    - `LaunchView.save_profile` calls `prune_profile_defaults` (drops values equal to `spec.default`,
      never touches recipes' `model`/`alias`/`base`/`adapter`) before `ProfileStore.save`.
    - `on_input_submitted` on `#param-filter` / `#recipe-filter` opens `KeyValueEditModal` for the exact
      typed key even when hidden by `only_changed`.
  - Linkage entry points (must stay consistent across `app.py`, `models.py`, `launch.py`):
    - `BasaltLauncherApp.open_family_profiles(family_id)` -> `switch_tab("launch")` + `LaunchView.open_for_family(fid)`.
      `open_for_family` selects an existing family preset or creates `<family> preset` on store, sets
      `_profile_family_filter = fid` and lands on `Engine` layer (`set_layer("engine")`).
    - `BasaltLauncherApp.open_models_for_family(family_id)` -> `switch_tab("models")` + `ModelsView.show_family(fid)`
      (sets `_group_mode="family"`, `_filter_text=fid`, `#model-filter` value, selects first matching item).
      Triggered by `#btn-family-models` -> `LaunchView.jump_to_family_models`.
    - Models side: `ModelsView.open_family_profiles()` (`p` shortcut or `m` menu `"family_profiles"`) calls
      `app.open_family_profiles`; Models Overview shows `"Family presets"` from `_family_profiles_summary`
      (computed in `refresh_data` worker thread via `profile_family_tags`, passed to `_apply_refresh` as optional
      last positional arg `fam_profiles_summary=None` for backward compatibility).
    - Left pane `#profile-family-filter` (`"all"` default -> `_visible_profiles() == self._profiles`, so legacy
      OptionList `option_count` CRUD tests pass). Keep `self._profiles` holding ALL profiles (not filtered) so
      `delete_profile` loops in `tests/test_ui_launch.py` keep matching `store.list()`.
  - **Textual `Select` stale `Changed` event gotcha (hard-won):** programmatic `Select.set_options` /
    `.value` assignments emit `Select.Changed` asynchronously; `call_after_refresh(_reset_select_guards)`
    can clear `_loading_*` flags BEFORE stale events are delivered. Always include
    `event.value != event.select.value` in `on_select_changed` guards alongside `_loading_*` (and `Select.NULL`
    checks) - otherwise a stale `"all"` event overwrites a just-applied family filter!
  - Never insert new methods between an existing `@staticmethod` decorator line and its `def` line
    (decorator would bind to the new method; caught by Pilot shortcut tests).
  - Geometry anchors (`tests/test_ui_launch.py`, `test_app_integration.py`):
    - `#profiles-pane` width 28 exact; `#params-table` height >= 8 at `(120, 30)` (measured ~11 with `#family-bar`).
    - `#family-bar` height 3 inside `#editor-pane` (between `#working-title` and `#layer-tabs`): children
      `#profile-family-select` (`width: 1fr`), `#only-changed-check` (`height: 1; margin-top: 1`), `#btn-family-models` (`width: 11`).
    - `#profile-family-filter` height 3 inside `#profiles-pane` above `#profile-list`; `#profile-actions` grid stays height 9.
- Always sanitize exception strings with `clean_error_message` before showing them in toasts or
  single-line status labels (Windows error strings can contain localized non-ASCII text and CRLF).

### Textual UI invariants

- The six views are `Widget` subclasses (`DashboardView`, `ModelsView`, `LaunchView`,
  `RequestsView`, `LogsView`, `SystemView`) all mounted at once inside `#main-switcher`
  (`ContentSwitcher`). Because hidden views remain in the DOM:
  - Widget `id`s must be unique across all views. Prefix per view (e.g. `btn-dash-pause`,
    `sys-root-label`). Check with Grep before adding a new id.
  - Views must stop timers and SSE threads in `set_active(False)` and `on_unmount`.
- View interface implemented by every view: `refresh_data()`, `set_active(active)`,
  `focus_default()`, `handle_shortcut(key) -> bool`, `key_hints()`.
  - Do not add letter `BINDINGS` to Views. `BasaltLauncherApp.on_key` routes single-character keys
    via `handle_shortcut` only when no modal is open and focus is not in `Input`/`TextArea`/`Select`.
- CSS precedence: `styles.tcss` is loaded as App CSS (also in `testing.HostApp`). App CSS beats
  view `DEFAULT_CSS` regardless of specificity. Put global widget and shared bar rules in
  `styles.tcss`; keep view `DEFAULT_CSS` for internal child selectors with `SCOPED_CSS = True`
  (never prefix selectors with the view's own root class).
- `Static` content: always `markup=False` or `Text` objects so brackets in JSON/model output
  survive. Read text via `.content` (`content.plain if hasattr(content, "plain") else str(content)`);
  Textual 8 has no `.renderable` on `Static`.
- Geometry invariants tested by `tests/test_chrome_bars.py`, `test_app_integration.py`, and
  `test_toasts.py`:
  - `#header-main` height 3; single-line children `height: 1; margin-top: 1` (row `y=1`) and right
    order `toks`, `status badge`, `instance Select` (`width: 26`, height 3).
  - `#nav-tabs` `Tabs` height 2. `#keybar` `Static` height 2 (`border-top: solid #334155` plus
    1 chip row, `region.bottom == app.size.height`, plain content keeps `<key> <label>` contiguous
    such as `"l Load"`). `#bottom-bar` height 4 with `padding: 0 1 1 1` separating buttons from
    `#keybar`.
  - Toasts use `ModernToastRack` / `polish_toast_rack`: `dock: none` on `_toastrack`, tight
    `width: auto` bounding box positioned with `absolute_offset` at `y=6` and right gutter 2.

### Basalt API gotchas to remember

- Answer Now (`POST /v1/answer_now`) only accepts response IDs (`chatcmpl-...`), request
  `x-client-request-id` values, or live `session_id`. It does NOT accept monitor summary `id`
  (returns 404). Prompt Lab always sends `x-client-request-id` and `session_id`; Requests view
  only calls it when parsed request input has `session_id`.
- `/v1/models` `kv.default` is the pack default KV, not necessarily active KV. Get active KV from
  `row["basalt"]["kv"]` (populated from `svc.card["kv"]`, the resolved `--kv` engine arg Basalt's own
  Console displays), entry/profile override, `engine.kv`, or startup log. GPU card indices on live
  rows are in `row["basalt"]["gpu_ids"]` (a list), not `basalt.gpu`.
- `/v1/models` adapter rows (Basalt 0.12.0+) carry `parent` (base alias) and share base `status`,
  `kv`, and `meta` (`AdaptedService` delegates to base). Match adapter config items to live rows by
  `alias` (never by base model path, which would steal the base row), and target `base_alias` for
  load/unload/sleep/wake. Removing a base from config is blocked while adapter entries use it.
- `/metrics` returns HTTP 503 on Basalt 0.12.0 while the server is starting; `refresh()` treats a
  failed `metrics()` call as empty metrics for that tick, never as a dead server.
- `_custom_keys` in `FlagCatalog` applies only when `spec.source == "engine"`: upstream `flags.toml`
  has same-named flags in `[server]` and `[engine]` (e.g. `temperature`) with different types.
- `metrics["hardware"]["gpus"]` live entries have no GPU `name`; join with
  `metrics["hardware_static"]["gpus"]` by `index`.
- `metrics["best"]` nests decode rate under `best["decode"]["tok_s"]`.

## 6. Testing guide

### Optional real-file integration tests (portable by design)

`tests/conftest.py` isolates `BASALT_LAUNCHER_DATA_DIR` and removes `BASALT_ROOT` from the
environment for every test. Tests that check real Basalt installations or `.basalt` files are
**optional and skip cleanly when files are absent**, so a fresh clone or CI passes without models.

Optional environment variables for full local coverage:

| Variable | Used for | Default behavior when unset |
| --- | --- | --- |
| `BASALT_TEST_ROOT` | `basalt_root` fixture, doctor/launch real-config and flag-dependent model tests | Auto-discovers sibling `basalt*` folders via `paths.resolve_basalt_root(use_saved=False)`; skips tests needing `flags.toml`/binary if none. |
| `BASALT_TEST_QWEN_MODEL` | `qwen_model_file` fixture (real `.basalt` header tests) | Skips Qwen real-file assertions when nonexistent. |
| `BASALT_TEST_MUSE_MODEL` | `muse_model_file` fixture (real `.basalt` header tests) | Skips Muse assertions when file absent. |

### Test harness and conventions

- Use `FakeAppContext` + `HostApp` from `src/basalt_launcher/testing.py` for view tests:
  `HostApp(view, context=ctx)` loads `styles.tcss` and registers `basalt-dark` theme.
- `HostApp` sets `app.animation_level = "none"`. For real timing/animation assertions, set
  `app.animation_level = "full"` explicitly (and use generous `pilot.pause` windows).
- `app.run_test(size=(w, h))` in Textual 8.2 **defaults to `notifications=False`**, which does not
  mount `ToastRack` at all. Pass `notifications=True` when testing toasts (`tests/test_toasts.py`).
- Use a `settle(pilot, predicate, timeout=3.0)` loop (`await pilot.pause(0.05)` per iteration)
  to wait for background thread updates; do not rely on a single fixed `pilot.pause()` for worker
  results. Pause `0.05`-`0.1s` after pushing or dismissing modals.
- Include geometry assertions alongside state assertions:
  - Test wide (`(140, 38)` or `(150, 40)` or `(160, 42)`) and compact (`(120, 30)`) sizes.
  - Assert key widgets have expected width/height (`region.width`, `region.height`) and stay
    within screen bounds (`0 <= r.y` and `r.y + r.height <= app.size.height`).
  - Bordered buttons with `line-pad: 1` need `width >= len(label) + 4` to avoid clipping labels.
  - Verify buttons do not touch or overlap (`next.x > prev.right`) and do not overlap main tables.
- Use `asyncio.run(...)` wrappers or existing async test patterns matching neighboring files.
  Never make network calls to real Basalt or start real Basalt processes inside unit tests.

## 7. Verified Textual 8.2 gotchas (hard-won, do not rediscover)

1. **`Widget.animate("opacity", ...)` raises `AttributeError`**: `Widget.opacity` is a read-only
   property. Animate `styles` via `app.animator.animate(widget.styles, "opacity", value, ...)`.
2. **`offset` animation types**: `widget.styles.offset` returns `ScalarOffset` (no `.blend`),
   which fails `Animator`. Use `widget.animate("offset", Offset(x, y), ...)` with
   `textual.geometry.Offset` (which has `.blend`) and `widget.offset` accessor.
3. **`animation_level == "none"` timing**: `Animator` applies `final_value` and runs
   `on_complete` on a later timer tick (~one tick), not synchronously inside `animate()`. Make
   `on_complete` callbacks idempotent (guard with a `done` flag and also stop fallback timers).
4. **`get_child_by_type(T)` uses exact type equality** (`type(child) is T`, ignores subclasses).
   This is why `BasaltLauncherApp` overrides `_refresh_notifications` with an `isinstance` scan
   over `screen.children` to support `ModernToastRack` subclasses.
5. **Relative `offset` compounds with layout origin**: on `ModalScreen` (`align: center middle`)
   `styles.offset` adds to the centered origin and can push widgets off-screen. For absolute
   screen coordinates use `widget.absolute_offset = Offset(x, y)` followed by
   `widget.refresh(layout=True)` (the same mechanism `Tooltip` uses).
6. **Vertical alignment of 1-row children in `Horizontal`**: `height: 1` children can land at
   `y=0` even with `align-vertical: middle`. Set explicit `margin-top: 1` on 1-row children inside
   a 3-row header when exact row alignment matters.
7. **Alpha-transparent containers paint opaque background**: Textual blends `background:
   transparent` over screen background when emitting segments, and container regions also catch
   mouse hits and claim compositor cells. Floating overlays must have a tight bounding box
   (`width: auto` hugging content), not `width: 1fr` covering unrelated controls. Avoid `dock` on
   overlays whose height grows dynamically - `dock` steals rows from main screen layout.
8. **`compact=True` adds `.-textual-compact`**: sets `border: none !important; height: 1;
   padding: 0` on Button/Input/Checkbox and borderless `SelectCurrent`. `styles.tcss` overrides
   these globally so toolbars render 3-row bordered controls; still prefer omitting
   `compact=True` on new 3-row toolbars.
9. **Never touch framework private storage for custom state**: `self._bindings` is Textual's
   `BindingsMap`. Use descriptive attribute names (`self._rows`, `self._state`).

## 8. Screenshot / visual verification tips (development only, outside repo)

- Rich `app.export_screenshot()` SVG embeds `@font-face` URLs pointing to `cdnjs.cloudflare.com`
  (Fira Code). Offline headless Chrome conversion can hang on those network requests: strip
  `@font-face` blocks and override `font-family` to local monospace fonts with
  `font-variant-ligatures: none` (Fira Code turns `---` into an em-dash ligature).
- Rich SVG export computes `textLength` using character count rather than display cell width
  for wide CJK characters, which overlaps glyphs in browsers. Recompute `textLength` with
  `rich.cells.cell_len` times the per-cell width and keep `lengthAdjust="spacingAndGlyphs"`.
  Always verify CJK rendering in a real terminal too.
- Pass `env -u NO_COLOR TERM=xterm-256color COLORTERM=truecolor` on Git Bash so Textual emits
  full colors instead of ANSI-default monochrome.
- Keep all temporary verification scripts and PNGs outside the repository (system temp folder)
  and delete them when done.

## 9. Release process (version always tracks Basalt)

- **Push vs release**: pushing commits to `main` (even when `pyproject.toml` version is ahead of the
  latest published release, or local `main` was bumped for Basalt 0.12.0) does NOT create tags,
  GitHub Releases, or release assets. Only tag and publish a GitHub Release when the user explicitly
  asks for a release. Never move an already-published tag.
- **Version rule**: Basalt Launcher releases use the **same version number as Basalt** for every
  release. Tag is `vX.Y.Z` (same as Basalt's tag), release title is `Basalt Launcher X.Y.Z`
  (mirrors Basalt's `Basalt X.Y.Z`), and `pyproject.toml` `version` plus `src/basalt_launcher/__init__.py`
  `__version__` must both equal `X.Y.Z`. Always run `uv lock` after changing `version` so
  `uv.lock`'s editable self-package entry updates too (`tests/test_release_tools.py` checks all three).
- **Assets mirror Basalt**: four platform archives named
  `basalt-launcher-<tag>-{linux-arm64.tar.gz,linux-x64.tar.gz,windows-arm64.zip,windows-x64.zip}`
  (top-level folder `<archive-stem>/`, source + `pyproject.toml` + `uv.lock` + launch scripts + docs,
  **no `.venv` and no `data/`**) plus `release.json` (`schema: 1` core fields). Do not publish
  Basalt's `.minisig` name without signing, and never use Basalt's signing key.
- **Draft-first publish flow** (same as Basalt's `release.yml`): run tests -> commit and push
  `main` -> create and push annotated tag `vX.Y.Z` -> build the 4 archives and `release.json`
  with `tools/package_release.py` and `tools/release_manifest.py` -> `gh release create ... --draft`
  -> upload the 5 explicit asset files -> `gh release edit --draft=false` -> verify 5 uploaded
  assets and SHA-256 digests -> clean `dist/`.
- Full format details and copy-paste runbook: `docs/release-manifest.md`.

## 10. Documentation map and maintenance

- `README.md` - human-friendly end-user guide (English, pure ASCII). Update it when user-visible
  commands, shortcuts, views, or setup steps change.
- `AGENTS.md` (this file) - developer/agent architecture, rules, tests, Textual pitfalls.
- `docs/configuration-and-instances.md` - config layering rationale, model family/arch filtering,
  single-GPU swap vs multi-GPU parallel, Windows limitations, profiles vs raw config, supervision.
- `docs/contracts.md` - Basalt HTTP/SSE/control endpoint contracts and backend client rules.
- `docs/ui-contracts.md` - View interface, CSS scoping and precedence, design system geometry
  invariants, AppContext API, verified live Basalt data shapes.
- `docs/release-manifest.md` - version tracking policy, archive contents, `release.json` schema,
  integrity verification, and step-by-step release runbook.

If you change behavior documented in any of these files, update the corresponding document in
the same commit.
