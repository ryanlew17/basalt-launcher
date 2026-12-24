# Development Contracts and Parallel Work Rules

This document freezes cross-module contracts so independent subagents can implement
parts concurrently without editing each other's files.

## Language and ASCII Rule

Every file in this repository (code, comments, docstrings, UI strings, tests, Markdown,
`.bat`, `LICENSE`, Git commit messages) must be pure ASCII English. Never commit Chinese
characters or any non-ASCII byte (including em-dashes, curly quotes, arrows, or non-ASCII
names copied from Basalt sources). `tests/test_repo_hygiene.py` enforces this.

## Environment

- Project root: `E:\Text_Generation\basalt-launcher`
- Run tests with `uv run pytest ...` from the project root (uses project `.venv`, Python 3.13).
- Do not run tests with Basalt's `.venv` and never modify Basalt's installation directory.
- Only external tool needed at runtime is `uv`.

## File Ownership (White Lists)

Agents may only create or edit files explicitly assigned to them. They must not edit:
`types.py`, `paths.py`, `pyproject.toml`, `README.md`, `docs/contracts.md`, `conftest.py`,
`test_repo_hygiene.py`, `testing.py`, `styles.tcss`, `app.py`, `widgets.py`, `modals.py`.

Batch A assignments:
- A1: `model_family.py`, `flags_catalog.py`, `planner.py` and `tests/test_model_family.py`, `tests/test_flags_catalog.py`, `tests/test_planner.py`
- A2: `config_io.py`, `profiles.py` and `tests/test_config_io.py`, `tests/test_profiles.py`
- A3: `api.py` and `tests/test_api.py`
- A4: `process.py`, `doctor.py` and `tests/test_process.py`, `tests/test_doctor.py`
- A5: `cli.py`, `__main__.py` and `tests/test_cli.py`

Do not change public signatures or dataclass field names in frozen files; only fill in
function bodies (adding private helpers/classes in your own file is allowed).

## Basalt Integration Facts (Verified)

- Basalt executable: `<root>/bin/basalt.exe` on Windows, `<root>/bin/basalt` otherwise.
- Always pass `cwd=<root>` when running `basalt serve`, `basalt doctor`, or `basalt config check`.
- Config v2 layering (see `serve/config.py:300-365` in Basalt):
  - `models[i]`: `model`, `alias`, plus flat `MODEL_OPTIONS` (`scope="entry"`) and engine flags.
  - `engine` block: `MODEL_OPTIONS` (inherited by entries unless overridden) + engine flags.
    Engine flags unknown to a model are auto-skipped at top-level `engine`, but cause the
    model to fail startup when placed in `models[i]` or passed on the command line.
  - `server` block: pure server options (`host`, `port`, `max-loaded-models`, `max-queue`,
    `queue-timeout`, `lazy`, `mock-engine`, `model-cache-mib`, etc.).
  - `model`/`alias` go only in entries; `engine-bin`, `config`, `api-key`, `api-key-file` are
    CLI-only (`engine-bin` is set internally by `basalt serve`; never pass it yourself).
  - `api-key` is refused in config files; pass via `--api-key` CLI or client `Authorization` header.
  - `lazy` and `mock-engine` are `store_true` switches (no `--no-lazy` CLI flag). Control them via
    `server` config block; `--mock-engine` on CLI is also fine as an ad-hoc override.
- HTTP `Origin` / `Host` rules (`serve/security.py:306`, `serve/handler.py:224`):
  - Set `Host: <connect_host>:<port>`, `Origin: http://<connect_host>:<port>` (identical netloc),
    `Sec-Fetch-Site: same-origin`, `Content-Type: application/json` on POST requests.
  - Also pass `Authorization: Bearer <key>` when an API key is configured.
- SSE endpoints:
  - `GET /api/state/stream`: frames `event: state\ndata: <json>\n\n` (plus `: heartbeat` comments).
  - `GET /api/logs/stream?after=<id>&limit=<n>`: frames `event: logs` with data
    `{lines: [{id, t, src, lvl, msg}], last, next, instance_id, reset, dropped}`. `src` is `"eng"`
    for C++ engine stderr and server tags otherwise; `lvl` values from Basalt loglevel (`info`, `warn`, `err` etc. - normalize case-insensitively, mapping `err`/`error` to `"error"`, `warn`/`warning` to `"warn"`).
- Endpoints for control:
  - `POST /v1/load` / `/v1/unload` body `{"model": name}` (or `{}` for shown model).
  - `POST /sleep` / `/wake` body `{}` or `{"model": name}` (may return 501 unsupported on Windows).
  - `POST /pause` body `{"unload": bool}` (resumed via `POST /wake` `{}`).
  - `POST /v1/cache/clear` `{}`, `POST /v1/vram` `{"reserve_mib": int | null}`,
    `POST /v1/trace` `{}`, `POST /v1/answer_now` JSON body with `request_id` and/or `session_id`
    (`serve/handler.py:179-187` reads `req["session_id"]` from JSON body as fallback). Omit None fields;
    when both are None send `{}` and let the server return its 400 error (`ApiError` with message).
  - `POST /api/monitor/clear` `{}` -> `{"remaining": N}`.
  - `POST /api/config/read` `{"revision": rev}` -> `{revision, restart, text?, file?, why?, keys?}`.
  - `POST /api/config/check` `{"text": text}` -> `{"problems": [{"line": int, "message": str}], ...}`.
  - `POST /api/config/save` `{"text": text, "revision": rev}` -> 409 on conflict (`ApiError.status == 409`).

## UI Architecture Contract (Phase 2)

All six screen views are `textual.widget.Widget` subclasses (NOT `Screen` subclasses),
so they can be mounted directly inside `ContentSwitcher` or a lightweight test host:

- `DashboardView` in `screens/dashboard.py`
- `ModelsView` in `screens/models.py`
- `LaunchView` in `screens/launch.py`
- `RequestsView` in `screens/requests.py`
- `LogsView` in `screens/logs.py`
- `SystemView` in `screens/system.py`

Each view constructor signature: `def __init__(self, **kwargs) -> None:` calling `super().__init__(**kwargs)`.
Views must define `DEFAULT_CSS` or `CSS` for their internal layout (prefer `DEFAULT_CSS` on Widget so
styles apply regardless of how host CSS_ORDER loads them; use stable `#id` and `.class` selectors
scoped under a root class on the view, e.g. `.dashboard-view #overview-grid`, to avoid collisions).

Views access application services through `self.app` which implements `AppContext` (see `types.py`):
- `self.app.supervisor` (`InstanceSupervisor`-compatible: `list_instances()`, `snapshot(id=None)`,
  `get_instance(id=None)` returning object with `refresh()`, `start(...)`, `stop()`, `client(timeout=None)`,
  `read_startup_log_tail(n)`, `create_instance(...)`, `remove_instance(id)`)
- `self.app.current_instance_id: str | None` (None means All instances on Dashboard; otherwise an id)
- `self.app.root: Path` (current Basalt installation root)
- `self.app.api_key: str | None`
- `self.app.current_client(timeout=None) -> BasaltClient` (for current instance)
- `self.app.client_for(instance_id, timeout=None) -> BasaltClient`
- `self.app.family_catalog_for(root=None) -> ModelFamilyCatalog`
- `self.app.flag_catalog_for(root=None) -> FlagCatalog`
- `self.app.profile_store -> ProfileStore`
- `self.app.switch_instance(instance_id: str | None) -> None`
- `self.app.switch_root(root: Path | str) -> None`
- `self.app.copy_text(text: str) -> None` (clipboard copy; never fails visibly on headless test host)
- `self.app.notify_info(message: str) -> None` (shows a toast or info banner; safe to call frequently)

Also provided by main agent before Phase 2:
- `widgets.py`: `StatCard`, `GpuCard`, `MeterBar`, `StatusBadge`
- `modals.py`: `ConfirmModal`, `HelpModal`, `TextPromptModal`, `KeyValueEditModal`
- `testing.py`: `FakeAppContext` (with scriptable fake supervisor/client, `open_url` capture etc.)
  and `HostApp` for Pilot tests:
  `async with HostApp(MyView(), context=FakeAppContext()).run_test(size=(120, 35)) as pilot: ...`
- Blocking network / subprocess / `time.sleep` calls must run in background workers
  (`self.run_worker(fn, thread=True)` or `asyncio.to_thread`) never on the UI event loop,
  and widget updates from threads must go through `self.app.call_from_thread(...)` or Textual messages.
- Views should refresh/update via `set_interval` timers and handle `on_unmount` cleanly
  (stop timers and set a `threading.Event` so background SSE loops exit promptly on teardown).
- IMPORTANT Textual gotchas (learned and verified by main agent):
  * Never assign `self._bindings` (or any framework internal attribute like `_screens`, `_nodes`) on
    a Widget/Screen to store custom data - Textual uses `self._bindings` as a `BindingsMap` and your
    list/dict will crash key handling. Use distinctive attribute names (e.g. `self._my_rows`).
  * For text on `Static`, use `.update(text)` or `.content` (`.renderable` does not exist in Textual 8).
  * In Pilot tests, `HostApp` sets `animation_level = "none"`. After `app.push_screen(modal, cb)` use
    `await pilot.pause(0.05)` before querying modal widgets (prefer `app.screen.query_one(...)`,
    or `pilot.click("#id")` on the modal), and after dismissing a modal use `await pilot.pause(0.05)`
    before pushing another modal. Avoid single-chained rapid screen pushes without pauses.
