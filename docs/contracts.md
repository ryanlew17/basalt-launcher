# Basalt Integration and Backend Contracts

This document records verified technical contracts between Basalt Launcher and Basalt.
Agent workflow, testing commands, and repository hygiene rules live in `AGENTS.md`.
UI contracts live in `docs/ui-contracts.md`. Multi-model and multi-instance design notes
live in `docs/configuration-and-instances.md`.

## 1. Independence and safety boundaries

- Basalt Launcher is a standalone package (`src/basalt_launcher`) that never imports
  Basalt's internal packages (`serve.*` or `tools.*` from a Basalt release directory).
- Basalt's installation directory is treated as read-only at runtime except when the user
  explicitly applies a profile to `<basalt_root>/basalt_config.json`. Apply creates a
  `basalt_config.prev.json` backup before replacing the file.
- Default launches write generated configs into launcher `data/` (`data/environments/` or
  `data/instances/<id>/basalt_config.json`) and never edit `<basalt_root>/basalt_config.json`.
- API keys are never written into config files (Basalt refuses `api-key` there). Pass API keys
  via CLI `--api-key` or HTTP `Authorization: Bearer` only.
- Process stop operations signal only verified instance process trees, never the controller's
  own PID or its ancestors.

## 2. Subprocess and supervision facts

- Executable path: `<root>/bin/basalt.exe` on Windows, `<root>/bin/basalt` on other platforms
  (`paths.basalt_executable(root)`).
- Always pass `cwd=<root>` when running `basalt serve`, `basalt doctor`, or `basalt config check`.
- Basalt's own server Python interpreter is `<root>/.venv/Scripts/python.exe` on Windows
  (`<root>/.venv/bin/python` elsewhere). Server launch command shape:
  `basalt serve --config <abs> --port <port> [--python <basalt python>] [--api-key <key>] [--mock-engine]`.
- On Windows, supervised children use `CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP` with
  `STARTUPINFO` `SW_HIDE`: no visible console window, graceful `CTRL_BREAK_EVENT` stop works,
  and stdout/stderr stream into `data/instances/<id>/logs/server-*.log` so early startup errors
  survive even when HTTP never comes up.
- Cross-process reconciliation uses `data/instances/registry.json` and per-instance
  `runtime.json`, verified with `psutil` `create_time` against PID reuse. Basalt ownership is
  confirmed via binary path or `serve/server.py` command line plus `/health` returning
  `service == "basalt"`. After stopping, verify `/health` no longer responds.

## 3. Config v2 layering and flag placement

| Layer | Contents | Behavior at startup |
| --- | --- | --- |
| `server` | Pure server options (`host`, `port`, `web-port`, `max-loaded-models`, `max-queue`, `queue-timeout`, `lazy`, `mock-engine`, `model-cache-mib`, `log-colors`, etc.) | Process-wide options. |
| `engine` | `MODEL_OPTIONS` shared defaults plus shared engine flags (`kv`, `max-context`, `spec`, `vram-reserve-mib`, etc.); `adapter` and `base` are entry-only and excluded | Inherited by entries unless overridden. Engine flags unknown to a model are auto-skipped here with a log note. |
| `models[i]` | Model entry: `model`, `alias`, plus flat entry overrides filtered by `arch`. Adapter entry (0.12.0+): `base`, `adapter`, `alias`, plus only `ADAPTER_ENTRY_OPTIONS` (16 sampling/thinking keys) | Highest config priority. An unsupported engine flag inside a model entry makes that model fail startup checks; any non-whitelisted key on an adapter entry stops startup. |

Additional rules:

- Command-line flags override all config layers and apply to every model, so launch commands
  only pass process-level flags (`--config`, `--port`, `--python`, `--api-key`) plus explicit
  user-requested extras.
- `lazy` and `mock-engine` are `store_true` switches (no `--no-lazy` CLI flag). Control them via
  `server.lazy` and `server.mock-engine` in config; CLI `--mock-engine` works as an ad-hoc override.
- `engine-bin` is internal to `basalt serve` and is never passed by the launcher.
- `FlagCatalog` parses `data/flags.toml` and checks `models` allowlists, `except` blocklists, and
  `scope` against each model's `arch` (`ModelFamilyCatalog` + `.basalt` header `meta` section).
- Basalt 0.12.0 specifics (verified against live `bin/basalt config check --json` on `v0.12.0 (09a63c2896)`):
  - `data/flags.toml` `[engine].adapter` sets `doc.where = "entry only"`; `engine.adapter` is refused by
    `config check` (`set it in a model entry`), and `adapter` in `models[i]` must have `model` or `base`.
  - Five old flags/keys were removed: `control-vector`, `control-vector-scaled`,
    `control-vector-layer-range`, `cvec-mode`, `cvec-dir` (`--control-vector is not an engine flag`).
  - `terse` is the 31st `MODEL_OPTIONS` entry (`scope="entry"`, switch). `log-colors` is a pure server
    option (`auto`/`on`/`off`). `kv-resident` changed to `type="custom"`, `value="N|host|auto"`.
  - `basalt config check` checks flag existence, option placement, argparse-level value parsing,
    and adapter entry structure (`adapters.read` / `base_of_entry` rules), **not** adapter file
    existence or engine-side numeric minima (for example it accepts `kv-resident: 10` or
    `kv-resident: "host"` on Qwen4, which the engine checks at load). Adapter entries must not
    set `terse` either (it is not one of the 16 `ADAPTER_ENTRY_OPTIONS`).

## 4. HTTP and SSE protocol facts

### Request headers and security

- For normal JSON POSTs set `Host: <connect_host>:<port>`, `Origin: http://<connect_host>:<port>`
  (identical netloc), `Sec-Fetch-Site: same-origin`, `Content-Type: application/json`, and
  `Authorization: Bearer <key>` when an API key is configured.
- Omitting `Origin` passes Basalt's foreign-page check and is used by Prompt Lab streaming.

### Streaming endpoints

- `GET /api/state/stream`: SSE frames `event: state` with `data: <json>` (plus `: heartbeat`
  comments). Payloads are shaped like `/metrics` responses (see `docs/ui-contracts.md` section 5).
- `GET /api/logs/stream?after=<id>&limit=<n>`: SSE `event: logs` with data
  `{lines: [{id, t, src, lvl, msg}], last, next, instance_id, reset, dropped}`. `src` is `"eng"`
  for C++ engine stderr and server tags otherwise; normalize `lvl` case-insensitively
  (`err`/`error` -> `"error"`, `warn`/`warning` -> `"warn"`).

### Control endpoints and model rows

- `POST /v1/load` / `POST /v1/unload`: `{"model": name}` (or `{}` for currently shown model).
  Naming an adapter alias in load/unload/sleep/wake acts on the base model's shared engine.
- `/v1/models` adapter rows (Basalt 0.12.0+): carry `"parent": "<base_alias>"` and otherwise share
  the base model's `status`, `meta.n_ctx`, `kv`, and `asleep` state (`AdaptedService` delegates to
  its base service). Launcher UI groups and routes adapter rows by `parent`/config `base`.
- `/metrics` availability during startup (0.12.0+): answers HTTP `503` while the server is still
  starting (Basalt #4432). `ManagedInstance.refresh()` catches `metrics()` exceptions and leaves
  `snap.metrics` empty until the next poll succeeds; it never marks the instance stopped on a
  `/metrics` 503 as long as `/health` reports `service == "basalt"`.
- `POST /v1/completions/stream` (0.12.0+): NDJSON streaming-input session whose first body line is
  the request object (as `/v1/completions`, less `prompt`) and following lines are input pieces.
  Basalt Launcher's Prompt Lab uses `POST /v1/chat/completions` SSE and does not call this route.
- `POST /sleep` / `POST /wake`: `{}` or `{"model": name}`. `/sleep` may return `501 unsupported`
  on Windows; `/wake` `{}` also resumes a paused server. Use `idle-unload` or `/v1/unload` when
  sleep is unsupported.
- `POST /pause`: `{"unload": bool}`.
- `POST /v1/cache/clear` `{}`; `POST /v1/vram` `{"reserve_mib": int | null}`; `POST /v1/trace` `{}`.
- `POST /v1/answer_now`: JSON body with `request_id` and/or `session_id` (omit `None` fields).
  Basalt accepts a response id (`chatcmpl-...`), the request's `x-client-request-id` header, or a
  live `session_id`. It does NOT accept monitor summary `id` (returns 404).
- `POST /api/monitor/clear`: `{}` -> `{"remaining": N}`.
- `POST /api/config/read`: `{"revision": rev}` -> `{revision, restart, text?, file?, why?, keys?}`.
- `POST /api/config/check`: `{"text": text}` -> `{"problems": [{"line": int, "message": str}], ...}`.
- `POST /api/config/save`: `{"text": text, "revision": rev}` -> returns 409 on revision conflict.

### `BasaltClient` contract (`src/basalt_launcher/api.py`)

- Non-2xx and transport failures raise `ApiError(message, status=..., payload=...)`.
- Read methods accept an optional per-request `timeout` override: `health`, `models`, `metrics`,
  `monitor`, `logs`, `status`, `props`, `slots`.
- Client ownership rules (critical on Windows to avoid `WinError 10038` and cross-thread socket
  races):
  - `supervisor.client_for(...)` / `app.current_client(...)` / `app.client_for(...)` return a
    **shared polling client**. NEVER call `.close()` on it. Its cache key does not depend on
    timeout (use per-request `timeout=` instead).
  - `supervisor.new_client(...)` / `ManagedInstance.new_client(...)` / `app.new_client(...)`
    return a **new private client owned by the caller**. Close it in `finally`. Use private
    clients for every background worker action, control call, and SSE stream.

## 4a. FFmpeg video loading and PATH contract (Windows)

- Basalt's engine loads FFmpeg **shared libraries** at runtime (`avformat-63.dll` for FFmpeg 9,
  `avformat-62.dll` for FFmpeg 8, `avformat-61.dll` for 7, `avformat-60.dll` for 6, plus matching
  `avcodec`/`avutil`/`swscale`/`swresample` DLLs), searching beside `basalt.exe` or in `PATH`
  directories (not the current working directory). It does NOT use `ffmpeg.exe`.
- Static `ffmpeg.exe` builds (such as `gyan.dev` `full_build` with `--enable-static`) make
  `ffmpeg -version` work on `PATH` but ship zero DLLs, so `basalt doctor` reports video input
  off with `(tried avformat-63.dll, avformat-62.dll, avformat-61.dll, avformat-60.dll)`. A
  `full_build-shared` (gyan.dev) or `win64-gpl-shared` (BtbN) build supplies the DLLs.
- The launcher never overrides or strips `PATH` for Basalt child processes (`doctor`, `config
  check`, `serve`) or `--gpu-plan` runs - subprocesses inherit the launcher's environment, which
  includes the system/user `PATH`. Placing the FFmpeg shared DLLs beside `basalt.exe` works
  regardless of `PATH` (verified with `PATH` containing only `C:/Windows/System32`).
- On `/v1/models` rows, `architecture.input_modalities` includes `"video"` and
  `row["basalt"]["video"]` is `true` only when FFmpeg shared libraries loaded AND the model entry
  enables vision. Muse Glimmer 1.5 reads video only with `vision: "dynamic"` (`docs/running.md`).

## 5. Model metadata and family matching

- `ModelFamilyCatalog` reads `docs/models/models.json` and maps architecture ids from
  `docs/models/index.md` inside the selected Basalt root. Basalt 0.12.0 lists 15 families
  (0.11.0 listed 14), adding `Hy4.1-flash` (`arch: hy4flash`, guide `hy41-flash.md`) alongside
  `Hy4-flash` (same `arch`); pack filename matching (`packs`) keeps them distinct. Basalt 0.12.0
  release binaries omit `qwen35moe` (Qwen3.6-35B-A3B) even though `models.json` still documents
  that family for custom source builds (`-DBASALT_MODELS=qwen35moe`).
- `model_family.py` reads `.basalt` binary headers (`BASALTMF` magic and section table) and
  parses only the `meta` JSON section (`meta.gguf_kv` -> `general.architecture`, block count,
  expert count, native context) using `struct` and file seeks - weights are never loaded.
  Results are cached in `data/model_meta_cache.json` keyed by file size/mtime and invalidated
  automatically when a pack changes.
