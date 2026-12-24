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
| `server` | Pure server options (`host`, `port`, `web-port`, `max-loaded-models`, `max-queue`, `queue-timeout`, `lazy`, `mock-engine`, `model-cache-mib`, etc.) | Process-wide options. |
| `engine` | `MODEL_OPTIONS` shared defaults plus engine flags (`kv`, `max-context`, `spec`, `vram-reserve-mib`, etc.) | Inherited by entries unless overridden. Engine flags unknown to a model are auto-skipped here with a log note. |
| `models[i]` | `model`, `alias`, plus flat entry overrides filtered by `arch` | Highest config priority. An unsupported engine flag inside `models[i]` makes that model fail startup checks. |

Additional rules:

- Command-line flags override all config layers and apply to every model, so launch commands
  only pass process-level flags (`--config`, `--port`, `--python`, `--api-key`) plus explicit
  user-requested extras.
- `lazy` and `mock-engine` are `store_true` switches (no `--no-lazy` CLI flag). Control them via
  `server.lazy` and `server.mock-engine` in config; CLI `--mock-engine` works as an ad-hoc override.
- `engine-bin` is internal to `basalt serve` and is never passed by the launcher.
- `FlagCatalog` parses `data/flags.toml` and checks `models` allowlists, `except` blocklists, and
  `scope` against each model's `arch` (`ModelFamilyCatalog` + `.basalt` header `meta` section).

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

### Control endpoints

- `POST /v1/load` / `POST /v1/unload`: `{"model": name}` (or `{}` for currently shown model).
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

## 5. Model metadata and family matching

- `ModelFamilyCatalog` reads `docs/models/models.json` and maps architecture ids from
  `docs/models/index.md` inside the selected Basalt root.
- `model_family.py` reads `.basalt` binary headers (`BASALTMF` magic and section table) and
  parses only the `meta` JSON section (`meta.gguf_kv` -> `general.architecture`, block count,
  expert count, native context) using `struct` and file seeks - weights are never loaded.
  Results are cached in `data/model_meta_cache.json` keyed by file size/mtime and invalidated
  automatically when a pack changes.
