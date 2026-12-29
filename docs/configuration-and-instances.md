# Configuration Layers, Multi-Model Placement, and Multi-Instance Design

## 1. Three config layers and why they exist

Basalt's v2 config format has three blocks:

| Layer | Allowed keys | What happens at start |
| --- | --- | --- |
| `server` | Pure server options (`host`, `port`, `web-port`, `max-loaded-models`, `max-queue`, `queue-timeout`, `lazy`, `mock-engine`, `model-cache-mib`, `log-colors`, etc.) | Shared by the whole server process. |
| `engine` | `MODEL_OPTIONS` (31 `scope="entry"` flags in Basalt 0.12.0, 30 in 0.11: `max-running`, `kv-pool`, `gpu`, `gpu-mode`, `vision`, sampling defaults, `reasoning-effort`, and 0.12.0's `terse`) plus shared engine flags (`kv`, `max-context`, `spec`, `vram-reserve-mib`, `expert-profile`, `kv-resident`, etc.), **excluding `adapter` and `base`** | Inherited by every model entry unless the entry overrides the key. Engine flags a specific model family does not implement are automatically skipped for that model with a start log line. `engine.adapter` and `engine.base` are refused by Basalt (`set it in a model entry`). |
| `models[i]` | Model entry: `model`, `alias`, plus flat `MODEL_OPTIONS` and engine flags. Adapter entry (0.12.0+): `base`, `adapter`, `alias`, plus only the 16 adapter sampling/thinking keys (`ADAPTER_ENTRY_OPTIONS`). | Entry overrides win over `engine`. If a model entry contains an engine flag its family does not support, that model fails its startup check. An adapter entry containing any other key stops the start. |

Command-line flags win over all three layers and apply to every model. Basalt Launcher therefore keeps the command line minimal (`--config`, `--port`, optional `--python` and `--api-key`, plus user-specified `extra_cli` with an explicit warning). Per-model parameters always live in `models[i]`.

Special rules enforced by the launcher:

- `api-key` is refused in config files by Basalt. Pass API keys via CLI `--api-key` or HTTP `Authorization: Bearer` only.
- `lazy` and `mock-engine` are `store_true` switches (`action="switch"` -> `argparse.store_true`, not `BooleanOptionalAction`), so Basalt does not accept `--no-lazy`. Launcher writes `lazy` and `mock-engine` into the `server` config block.
- `engine-bin` is set internally by `basalt serve` and is never passed by the launcher.
- **Minimal configs stay minimal (no invented model defaults):** when `gpu`, `kv`, `max-context`, `spec`/`mtp-*`, or `resident-experts` are omitted from `basalt_config.json` or a Profile, Basalt Launcher leaves them out everywhere (instance configs, generated environment configs, model entries, `--gpu-plan` CLI flags). It does **not** assume `gpu="0"`, `kv="int8"`, `spec` off/on, or `resident-experts=true`. Basalt then applies its own per-model defaults (from `flags.toml` `doc`): `kv` pack/model default (Muse Glimmer 1.5 pack default is `fp16`, STQ author recommends `int8`), context default `8192` when `--max-context` is unset, `spec` model default (e.g. `16` for Muse Glimmer 1.5 30B, `8` MTP on Qwen4  -  CLI `flag.default` is only `0` for direct engine runs), and `resident-experts` only auto-on when an expert profile exists (dense models like Muse Glimmer have no expert profiles).

## 2. Architecture-aware parameter filtering

- `ModelFamilyCatalog` loads `docs/models/models.json` (official model ids, `moe`/`dense` category, max context, modalities, max GPUs, pack filenames, `recommend.kv` and `recommend.context`, guide filename) and maps architecture ids from `docs/models/index.md`.
- `read_model_meta` reads `.basalt` binary headers (`BASALTMF` magic, section table) and seeks directly to the `meta` JSON section. From `meta.gguf_kv` it reads `general.architecture` (`arch`), `{arch}.block_count` (layers), `{arch}.expert_count` (experts), and `{arch}.context_length`.
- Layers and experts disambiguate families sharing an architecture (for example `qwen4exp` with 40x256 is Qwen4-35B-A3B, while 48x512 is Qwen3.8-Flash-Next) and match `data/profiles/<arch>-<layers>x<experts>.prof` expert profiles.
- `FlagCatalog` parses `data/flags.toml` with `tomllib` and checks each flag's `models` allowlist and `except` blocklist against the entry's `arch` (`supports_arch`), as well as its `scope` placement (`model-entry`, `entry`, default, `command-line`) and `doc.where` (`where = "entry only"` on `[engine]` entries like `adapter` means `in_model=True` and `in_engine=False`, so `engine_specs()` never offers them for the global `engine` block).
- Value validation mirrors Basalt's `option_words` / `adapters.read` converters: `kv-resident` (`type="custom"`) accepts non-negative ints, digit strings, `"host"`, or `"auto"`; `sampling` flags accept numeric strings or numbers (never booleans) and check each sampler's range (`top-k` integer `>= -1`, `temperature >= 0`, etc.); `budget` flags accept whole numbers `>= 0`; `answer-room` accepts `"auto"` or whole numbers `>= 0`. Engine `custom` flags never leak their permissive type into same-named server options (such as `temperature`).
- Result: the model-entry editor for a Muse-Glimmer model (`museglimmer`) never offers `kv-disk` (a Qwen4-only flag). Add Model, Edit entry, and Launch's Add recipe forms leave `kv`, `max-context`, and `gpu` unset by default (recommended KV formats appear only as dropdown options via `FamilyInfo.recommend_kv`; `default_recipe_overrides()` returns `{}`), so entries inherit Basalt and pack defaults unless the user explicitly selects values. Sampling and reasoning effort likewise default to unset so each pack's own defaults apply.

## 2a. Adapters and control vectors (Basalt 0.12.0+)

Basalt 0.12.0 replaced `--control-vector*` and `--cvec-*` with `--adapter` and added `adapter` config entries (config version stays `2`):

- **Representation:** `ModelRecipe` carries optional `base` (string) and `adapter` fields; `base` non-empty marks an adapter recipe (`recipe.is_adapter`) and `ModelRecipe.model` is omitted from the emitted entry. For normal recipes, a model-bound `adapter` lives in `recipe.overrides["adapter"]`. `to_dict()`/`from_dict()` omit empty `base`/`adapter` so existing profile JSON files stay byte-identical in shape.
- **Adapter entry allowed keys:** `alias`, `base`, `adapter`, and `ADAPTER_ENTRY_OPTIONS` (the exact 16 keys of Basalt's `serve/adapters.py` `OPTIONS`): `temperature`, `top-p`, `top-k`, `min-p`, `presence-penalty`, `frequency-penalty`, `repetition-penalty`, `penalty-last-n`, `seed`, `reasoning-effort`, `reasoning-budget-tokens`, `reasoning-wrap-up`, `thinking-loop-tokens`, `thinking-max-codeblocks`, `answer-room`, `fit-max-tokens`. Note `terse` and `kv`/`gpu`/`max-context` are not allowed on adapter entries; `build_config` writes only `ADAPTER_ENTRY_OPTIONS` from an adapter recipe's `overrides` and `validate_profile` reports any disallowed override keys. Adapter entries inherit the top-level `engine` values for those 16 keys.
- **`base` and `alias` rules:** adapter entries must have a non-empty `alias`, unique across all entries; `base` must match the `alias` of a non-adapter model entry in the same profile/config (never another adapter entry); a `base` entry must not emit `"model"`.
- **`adapter` value validation (`validate_adapter_spec`):** a non-empty file path string, a `{"file", "scale", "layers", "mode", "decode-only"}` object (only those keys allowed), or a non-empty list of them. `scale` is a finite non-zero number; `layers` is `[first, last]` of ints with `0 <= first <= last`; `mode` is `"add"` or `"project"`; `decode-only` is a boolean that must have the same effective value across every item in a list. File paths containing `,name=`, `,scale=` and similar engine option fragments are refused.
- **Relative paths survive config relocation:** Basalt resolves `adapter` `file` paths relative to the config file's directory. `build_config`, `profile_from_config`, and `process._normalize_config_paths` resolve relative adapter `file` paths (and `model`, `image-dir`, `tokenizer`) to absolute paths so generated instance configs under `data/instances/<id>/` never lose relative adapter files. Explicit edits in Models write back to `basalt_config.json` itself, so user-entered relative adapter paths there stay relative to that folder.
- **`kv-resident` streaming and `max-running`:** numeric `kv-resident > 0` or `kv-disk` still requires `max-running == 1` (and `kv-disk` requires `kv == "int8"` and numeric `kv-resident >= max(20480, spec * 2056)`). `kv-resident` `"host"`/`"auto"` back K/V cells with host NUMA VMM and allow multi-slot settings; `"host"` is only valid on `mistral5`/`museglimmer`, `"auto"` only on `museglimmer`, and numeric `N > 0` is refused on both of those archs (launcher checks these when `recipe.arch` is known).
- **Profiles with adapters:** `ProfileStore.profile_from_config` imports both `base` entries and model-bound `adapter` overrides. In Models view, adapter items use unique keys `adapter:<alias>` (never colliding with the base model's path key), show `base` and adapter spec in details, label tree leaves `<alias> [adapter]`, and route load/unload/sleep/wake to the base engine alias. Removing a base model from config is blocked while adapters reference its `alias`; removing a non-adapter model also requires at least one non-adapter model to remain. GPU Plan results on an adapter selection apply `kv`/`max-context` to its base entry.

## 3. Single-server multi-model modes

`max-loaded-models` in `server` (default `1`) controls residency:

- Swap mode (`max-loaded-models = 1`): one model is loaded at a time (unless a router swap queues another). Any number of models can share GPU 0 because inactive models are unloaded or slept when the next model loads. Requests wait for the swap; clients do not get a 503 for a normal swap. This is the right default for a single-GPU machine.
- Parallel residency (`max-loaded-models > 1`): two loaded models can never share a card (an engine does not cap its VRAM for neighbors), including numbered `vision` cards. The launcher checks that at least `max-loaded-models` recipes have pairwise disjoint GPU sets before starting and otherwise shows an overlap error suggesting swap mode or separate cards.

Windows platform constraints surfaced in validation and the UI:

- RAM model parking (`model-cache-mib`) is refused by Basalt at startup on Windows because process suspension is unsupported, and needs at least 2 configured models. The validator blocks it on `win32`.
- `/sleep` can return `501 unsupported` on Windows; the UI reports the server's reason verbatim and suggests `idle-unload` or `POST /v1/unload` to free VRAM instead.
- Multi-GPU placement (`gpu` naming 2+ cards) requires an explicit `gpu-mode` (`peer`, `split`, `pool`, or `tensor` depending on the model family); `gpu: auto` is rejected by Basalt and by the validator.

## 4. Dry-run VRAM/RAM fit (`--gpu-plan`)

Models view and the `models plan` CLI subcommand wrap `basalt --model <pack> --serve --gpu <g> ... --gpu-plan`. This dry run opens a CUDA context to read free VRAM and reads only the pack header and small index sections (no weights loaded) and returns JSON with:

- `memory.verdict`: `fits` (all routed experts stay in VRAM for the full context), `ram` (experts spill to host RAM), or `no` (start refused, with `why` reason).
- Per-card byte breakdown (`weights`, `kv`, `workspace`, `runtime`, `vision`, `experts`, `reserve`) and `host` RAM figures (`expert_bytes`, `pinned`, `total`).
- `largest_context`: for each supported KV format, `starts` (largest context that starts) and `fits` (largest context with all experts in VRAM).

Note: `--gpu-plan` briefly opens a CUDA context for a few seconds, so run it in a background worker (the UI already does) and be aware that running large engines may reduce free VRAM during measurement. `build_gpu_plan_command` only passes `--gpu`, `--kv`, and `--max-context` when non-empty (an unset `gpu` is omitted entirely, letting Basalt pick its default card  -  never stringified as `"None"`). Pass `extra_args` only flags the raw engine binary understands: `--vision` on raw engine CLI is a boolean switch (`--vision dynamic` is valid in JSON config `vision`, converted by `serve/config.py` `vision_mode`, not on raw engine CLI).

### Muse Glimmer 1.5 STQ notes (RTX 5080 16 GB, Windows)

Verified for `Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt` (STQ `PAIR1` dense pack, 52 layers, 13 global + 39 SWA-2048 KV layers; SHA-256 `5331df43...40182ed` matches the author's published checksum):

- **KV format:** STQ author strongly recommends `--kv int8` (or `fp16` with spare VRAM) and advises against `--kv nvfp4` for quality. Minimal config without `kv` uses pack default `fp16` (which fits fine at short context).
- **Windows vs Linux `--kv-resident`:** the author's `--kv-resident auto` spill preset is for Linux; on Windows omit `kv-resident` `auto`/`host` unless explicitly supported. Host/auto KV modes also do not use the `max-running = 1` restriction of numeric KV cell streaming.
- **Measured `--gpu-plan` verdicts on this 16 GB Windows card:**
  - Minimal defaults (`kv=fp16`, `spec=16`, `max-context=8192`): `fits`.
  - `kv=int8`, `spec=16` (DFlash-2), `max-context=131072`: needs `vram-reserve-mib: 300` to fit (`fits`); with default 1024 MiB reserve it reports `no` (`needs 3012 MiB (1024 MiB reserve), ~2344 MiB available after weights`). At 192K/256K with `spec 16` it reports `no` on Windows desktop VRAM.
  - `kv=int8`, `spec=0` (disables DFlash-2 drafter, freeing ~1.74 GiB VRAM), `max-context=262144`: `fits` in pure VRAM.
- **Meta official sampling defaults** for Muse Glimmer 1.5: `temperature=1.0`, `top-p=0.95`, `top-k=64`; `reasoning_effort` tiers `low`/`medium`/`high`/`xhigh` (model default `xhigh`). Apply these per preset/model override rather than globally across mixed model families.

## 5. Environment Profiles vs raw basalt_config.json

An `EnvironmentProfile` is stored in `data/profiles/<id>.json` and owns its own parameters, port, model recipes, and process options. Profiles come in two scopes distinguished by `family_id`:

### 5a. Global profiles (`family_id == ""`)

Full configuration profiles (including legacy profiles and the seeded `imported-current-config` mirror of `basalt_config.json`).

1. Profile / instance-owned config (default): generated into `data/environments/` or `data/instances/<id>/basalt_config.json` with absolute model paths and matching `server.port`. Launching it never modifies `<basalt_root>/basalt_config.json` and keeps totals/logs/backups inside launcher data. When a profile sets `basalt_root`, supervision uses it only if that directory exists (otherwise falls back to the instance's `root` or supervisor root), so stale saved roots from an older Basalt folder do not redirect launches. For non-profile instances whose saved `config_path` no longer exists, start falls back to `<instance_root>/basalt_config.json`.
2. Apply to config file (explicit action): writes `build_config(profile)` into `<basalt_root>/basalt_config.json` (or a chosen target path) after confirmation with `save_json_with_backup`, creating `basalt_config.prev.json` beside it (replaces the whole `models` list). A running Basalt reads config changes on its next restart.

### 5b. Family-scoped presets (`family_id` non-empty) - configuration follows model families

Family presets solve the "one preset replaces the whole config and the profile list grows unmanageably" problem: each preset belongs to one model family (`family_id` such as `Qwen4-35B-A3B` or `Muse-Glimmer-1.5-30B`) and overlays only that family's parameters.

- **Merge semantics (`merge_profile_into_config`):**
  - Works on a deep copy of the base config; never mutates caller's `base_cfg` dict. Preserves the target `server.port` and top-level `engine` block (never adds a top-level `engine` key to a minimal config that had none).
  - Only non-adapter entries (`"base" not in entry`) belonging to `family_id` are updated (matched via `ModelFamilyCatalog.inspect_model(model_path).family_id`, with recipe path fallback). `model` paths and `alias` values on those entries are preserved, adapter entries ride on their base entries untouched, and all other families' entries are left byte-for-byte identical.
  - Combined parameter dict = `{**shared_entry_overrides_from_prof_engine, **matching_recipe_overrides}` (recipe precedence: generic template recipes with empty `model` and no `alias` first, then `alias` match, then resolved `model` path match). `strip_unsupported` against the entry's `arch` drops non-entry keys and flags the family `arch` does not support (when `flags` catalog has specs).
  - Explicit non-port `prof.server` keys (and non-None `prof.lazy` / truthy `prof.mock_engine`) merge into `server`; `port` is never overwritten by a family preset on merge. Starting an instance still applies the instance's `info.port` on the generated instance config.
- **Start behavior (`build_profile_launch_config`):** supervision merges the family preset onto the source `<root>/basalt_config.json` (`profile.basalt_root/basalt_config.json` when valid) so all models in the base config remain routable in the launched server while the target family runs with the preset's settings. Because it always starts from the source config rather than the previous generated instance config, starting repeatedly is idempotent. Relative `model` and `adapter` paths in the merged config are normalized to absolute paths before writing the instance config under `data/instances/<id>/`. CLI `profile apply` uses `merge_profile_into_config` with `.prev.json` backup for family profiles; global profiles still use `build_config`.
- **`only_changed` ("Changed only" UI checkbox):** stored on `EnvironmentProfile` (`only_changed`, omitted from JSON when False). Defaults to **True** for newly created profiles (`New` button, `open_for_family` auto-create, `build_family_profile`, and `profile create --family`); existing profiles without the field default to False. When True: (a) parameter tables show only non-default values (`value_differs_from_default` against `FlagSpec.default`, keeping explicit values where `default` is unknown; `Models` layer shows recipe overrides plus structural `base`/`adapter` for adapters); (b) `LaunchView.save_profile` prunes values equal to `spec.default` from `server`/`engine`/`overrides` before saving. Pressing Enter in the parameter filter input opens `KeyValueEditModal` for that exact key even when currently hidden by `only_changed`.
- **Models <-> Profiles linkage UI:**
  - Models view Overview includes a `Family presets` line summarizing presets associated with the selected model's family (from `profile_family_tags` over `ProfileStore.list(seed=False)`, read in the background refresh worker).
  - Models shortcut `p` (or `m` actions menu -> `Family config profiles...`) calls `app.open_family_profiles(family_id)` -> switches to Launch & Profiles, sets its family filter to that family, selects an existing preset (or creates `<family> preset` in `ProfileStore` if none exists, with `only_changed=True`), and opens on the `Engine` layer.
  - Launch editor family bar (`#family-bar`) contains `#profile-family-select` (assigns `family_id` to the working profile), `#only-changed-check` (`Changed only`), and `#btn-family-models` (calls `app.open_models_for_family(fid)` -> `ModelsView.show_family(fid)` which switches group mode to `family`, sets filter text to `family_id`, and selects a model of that family).
  - Left pane `#profile-family-filter` narrows `#profile-list` display via `_visible_profiles()`; `self._profiles` itself stays unfiltered so CRUD bookkeeping and deletion operate on the complete store list.

## 6. Multi-instance supervision

`InstanceSupervisor` keeps a registry in `data/instances/registry.json` plus per-instance `runtime.json` and log files:

- Instances are identified by `instance_id` and have their own port, config file, and Basalt root.
- Separate CLI invocations and the TUI reconcile with disk state (`registry.json` and `runtime.json`) and verify processes with `psutil` `create_time` to guard against PID reuse. An instance started by one CLI invocation can be stopped by a later invocation safely.
- Process isolation: stop operations only signal the verified process tree of that instance and never signal the controller's own PID or its ancestors. Before stopping, the launcher verifies Basalt ownership (`basalt.exe` or `serve/server.py` command line plus `/health` returning `service == "basalt"`). After stopping it confirms `/health` no longer responds.
- Hidden console launch: child processes use `CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP` with `STARTUPINFO` `SW_HIDE`. They get no visible desktop window, `CTRL_BREAK_EVENT` graceful stop still works, and stdout/stderr are written to `data/instances/<id>/logs/server-*.log` so early startup errors survive even if the HTTP server never starts.
- Leaving the launcher (`q` -> Leave running) keeps servers running. Reopening the launcher rediscovers and attaches to them.
