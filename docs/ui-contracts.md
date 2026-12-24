# Redesigned UI Contracts (Authoritative for Redesign Swarm)

Read this together with `docs/contracts.md` (backend rules). This file supersedes the
Phase-2 UI section where they disagree.

## 1. Hard rules

- 100% pure ASCII English in every byte written (code, comments, docstrings, UI strings,
  tests, helper docs). Never emit non-ASCII characters (no em-dashes, no box characters in
  literals, no Chinese). Textual and Rich draw borders/Sparklines at runtime.
- Each View is a `textual.widget.Widget` subclass (NOT `Screen`) with constructor
  `def __init__(self, **kwargs: Any) -> None:` calling `super().__init__(**kwargs)`.
- CSS scoping:
  - Use the DEFAULT `SCOPED_CSS = True` (do NOT set `SCOPED_CSS = False`).
  - Write `DEFAULT_CSS` selectors ONLY for internal children (`#my-id`, `.my-class`), never
    prefix selectors with your own root class (Textual already prefixes `ViewClass`).
  - Set the View's own root size/layout in `__init__` via `self.styles.width = "1fr"`,
    `self.styles.height = "1fr"`, `self.styles.layout = "vertical"` (or compose one internal
    container `#root-box` with `height: 1fr; width: 1fr` and style `#root-box` in `DEFAULT_CSS`).
  - Every `DataTable`, `RichLog`, `Tree`, `TextArea` used as a main pane must have `height: 1fr`
    (never `height: auto` for main panes - that collapses tables to 2 rows or creates huge voids).
  - Every `Button` action bar must be a fixed-height container (`height: 3` normal or `height: 3`
    with compact buttons) and must never be inside a `height: auto` shrinking parent.
  - Every `Select` in toolbars must have an explicit width (e.g. `width: 16`, `width: 24`, or
    `width: 28`) and `compact=True` (height 3) or height 3 in a 3-row container. Never leave
    `Select` width unset in a horizontal row (it collapses to 1 character wide!).
  - Never use `dock` on inner containers inside views (avoid overlap). Use normal vertical
    layout with fixed-height header/footer rows and `1fr` middle body.
- Text shown via `Static`: always pass `markup=False` (or pass `rich.text.Text`) so JSON,
  brackets `[0]`, and user/model content never get eaten as Rich markup. For `Static`, update
  via `.update(text)` (Textual 8 has no `.renderable`; read current plain text via `.content`).

## 2. Required View interface (implemented by every one of the 6 views)

`BasaltLauncherApp` (`app.py`) calls these on each view. Implement all five:

1. `refresh_data(self) -> None`
   - Non-blocking; schedules background worker(s) for HTTP/file reads and updates UI on the UI
     thread via `self.app.call_from_thread(...)` or Textual messages.
   - Must be safe to call repeatedly (guard with an `_in_flight` boolean so refreshes never pile up).
2. `set_active(self, active: bool) -> None`
   - Called by App when the tab becomes active/inactive. Stop or pause timers/polling/SSE loops
     when `active` is False so hidden views do NO background HTTP or SSE work. When True resume
     timers and call `self.refresh_data()`.
   - Start timers/polling in `on_mount` only if active (track `self._active = True` initially),
     and always clean up timers/threads/events in `on_unmount` (`self._stop_event.set()`, stop timers).
3. `focus_default(self) -> None`
   - Focus the main interactive control (e.g. models `DataTable`/`Tree`, logs `RichLog` or filter,
     requests `DataTable`, launch parameter `DataTable`, system doctor table). Called by App after
     every tab switch so focus is ALWAYS inside the visible view.
4. `handle_shortcut(self, key: str) -> bool`
   - Called by `BasaltLauncherApp.on_key` ONLY when:
     - there are no modals on screen (`len(app.screen_stack) == 1`), AND
     - focus is NOT inside `Input`, `TextArea`, or `Select`, AND
     - key is a single printable character (including uppercase like `"E"`) or `"/"`.
   - Return `True` if handled (App stops the event and refreshes the keybar), `False` otherwise.
   - Do NOT define `Widget.BINDINGS` for view letter shortcuts on Views (prevents double firing).
     ModalScreen subclasses you define inside your file MAY have their own `BINDINGS` (escape/q etc.).
   - Reserved global keys handled by App (never sent to `handle_shortcut`): `1`-`6`, `o` (open web),
     `t` (theme), `q` (quit), `?`/`question_mark` (help). `Ctrl+K`/`Ctrl+P` palette, `Ctrl+R` refresh,
     `F1` help are also global.
5. `key_hints(self) -> list[tuple[str, str]]`
   - Return up to 7 concise `(key_label, action_label)` pairs shown in the deterministic bottom
     `#keybar` (e.g. `[("l", "Load"), ("u", "Unload"), ("/", "Filter"), ("e", "Edit entry")]`).
     Keep labels short so keybar fits on one line at 120 columns.

## 2b. Modern design system rules (post-redesign polish)

- `styles.tcss` is loaded as App CSS by BOTH `BasaltLauncherApp` and test `HostApp`, so App CSS
  overrides every View's `DEFAULT_CSS` regardless of selector specificity. Do not set conflicting
  bar heights or `min-width` in `styles.tcss` unless intentional.
- Borders: use `border: solid` only (square 1-cell borders, neutral `#26334a` on panels/cards,
  `$primary` on modal frames). Never reintroduce `border: round` next to square fills.
- Controls: Buttons and Selects render at 3 rows with solid borders even if `compact=True` is passed
  (global CSS overrides compact border/padding). Prefer omitting `compact=True` for new 3-row toolbar
  buttons/selects. Never add vertical borders on the 3-row header bar (keep header height 3).
- Keybar: `app._update_keybar()` renders via `widgets.render_key_hints`, which builds colored key
  chips plus labels on the left and right-aligned global hints on a darker `#0a0e16` strip. Plain
  text keeps `<key> <label>` contiguous (e.g. `"l Load"`) - keep a single space between key and label.
  `#keybar` is height 2 (`border-top: solid #334155` divider row + 1-row chip row); Dashboard
  `#bottom-bar` is height 4 with `padding: 0 1 1 1` so buttons never touch the divider. In the 3-row
  `#header-main`, every single-line child (title, version pill, root path, tok/s, status badge) must be
  `height: 1; margin-top: 1` so all text aligns on row 1 with the instance Select's label.
- Prompt Lab Markdown: assistant content is styled by `md_inline.render_markdown_lines` which keeps
  all Markdown characters visible (muted markers, real bold/italic/code styling). Every produced
  `Text` must satisfy `t.plain == source_line`. Keep reasoning dim italic and never parse model text
  with `Rich` `markup=True` (model `[...]` tags must never be eaten as Rich markup).

## 3. AppContext services on `self.app` (implemented by real `BasaltLauncherApp` and `HostApp`/`FakeAppContext`)

Attributes:
- `self.app.supervisor`: `InstanceSupervisor`-compatible. Key methods:
  - `list_instances() -> list[InstanceInfo]`
  - `get_instance(id=None) -> ManagedInstance` (`.info: InstanceInfo` with `instance_id`, `name`,
    `root`, `host`, `port`, `web_port`, `config_path`, `profile_id`, `pid`, `owned`, `status`).
  - `snapshot(id=None) -> RuntimeSnapshot` (does HTTP -> worker thread only!).
  - `start_instance(...)`, `stop_instance(instance_id, timeout=30)`, `stop_all()`,
    `create_instance(...)`, `remove_instance(id)`, `discover_external()`, `attach_existing(id)`,
    `set_root(root)`.
- `self.app.current_instance_id: str | None` (`None` = All instances on Overview; otherwise instance id).
- `self.app.root: Path` (current Basalt install directory).
- `self.app.api_key: str | None`.
- `self.app.profile_store`: `ProfileStore` (`list`, `get`, `save`, `delete`, `duplicate`,
  `profile_from_config`, `import_file`, `export_file`, `write_environment_config`).

HTTP clients - IMPORTANT client ownership rules (fix for WinError 10038 false failures):
- `self.app.current_client(timeout=None)` returns a **shared poller client** - NEVER call `.close()` on it.
- `self.app.new_client(instance_id=None, timeout=None)` returns a **new private client that YOU OWN**.
  **Use `new_client` inside ALL background worker actions and SSE/polling loops and ALWAYS close it in `finally`:**
  ```python
  def _worker(self) -> None:
      c = self.app.new_client(timeout=5.0)
      try:
          data = c.models(timeout=3.0)
          self.app.call_from_thread(self._apply_models, data)
      except Exception as exc:
          self.app.call_from_thread(self._on_error, clean_error_message(exc))
      finally:
          c.close()
  ```
- High-level `BasaltClient` read methods accept optional `timeout`: `health(timeout=...)`,
  `models(timeout=...)`, `metrics(model=None, timeout=...)`, `monitor(request_id=None, timeout=...)`,
  `logs(after=..., limit=..., timeout=...)`, `status(timeout=...)`, `props(timeout=...)`, `slots(timeout=...)`.
- Actions on clients: `load_model(model, timeout=...)`, `unload_model(model, timeout=...)`,
  `sleep(model=None)`, `wake(model=None)`, `pause(unload=False)`, `resume()`, `clear_cache()`,
  `set_vram_reserve(int_or_None)`, `answer_now(request_id=None, session_id=None)`, `clear_monitor()`,
  `config_read(revision=None)`, `config_check(text)`, `config_save(text, revision=None)`.
- All raise `ApiError(message, status=code, payload=...)` on non-2xx or transport failure.

Other `AppContext` methods:
- `self.app.family_catalog_for(root=None) -> ModelFamilyCatalog`
- `self.app.flag_catalog_for(root=None) -> FlagCatalog`
- `self.app.switch_instance(id_or_None)`, `self.app.switch_root(root: Path | str)`
- `self.app.copy_text(text: str)` (copies to clipboard; never raises)
- `self.app.notify_info(message: str, severity="information", title="", timeout=3.5)` (shows short
  sanitized ASCII toast <=160 chars with `markup=False`; do NOT pass long multi-line logs here - open a
  modal or write into a scrollable panel for long details!). Toasts float top-right (`y=6`, right
  gutter 2) on a non-docked `ModernToastRack` (or polished rack on modals) so they never reflow main
  layout or cover bottom buttons/key hints, with slide/fade enter and fade-out exit animations.
  Direct `app.notify(...)` also defaults to `markup=False` in `BasaltLauncherApp` - never rely on Rich
  markup tags in toast messages.
- `self.app.open_url(url: str)` (opens browser via `webbrowser.open`; fakes record `ctx.opened_urls`)
- `self.app.open_prompt_lab()` and `self.app.open_benchmark()` (open modal overlays; in tests on
  `FakeAppContext` they just increment `ctx.prompt_lab_calls` / `ctx.benchmark_calls` so you can test
  buttons without importing Prompt Lab).

Types and helpers:
- `from basalt_launcher.types import clean_error_message, ActionResult, ApiError, ...`
  `clean_error_message(exc, max_len=110)` strips newlines and non-ASCII (like localized Chinese
  WinError text) and returns a concise ASCII string for toasts/status lines.
- `from basalt_launcher.widgets import StatCard, GpuCard, MeterBar, StatusBadge, fmt_bytes, fmt_count, fmt_mib`
- `from basalt_launcher.modals import ConfirmModal, ChoiceModal, HelpModal, TextPromptModal, FormField, FormModal, KeyValueEditModal`

## 4. Modals inside view modules

- Screen-specific `ModalScreen` subclasses belong inside your own view `.py` file (or, for Prompt
  Lab / Benchmark, inside `prompt_lab.py` owned by S7).
- Standard CSS is already in `styles.tcss`:
  - `.modal-dialog` width 76, `max-height: 88%`.
  - Use `classes="modal-dialog tall-dialog"` for forms/help (`height: 86%`): inside `tall-dialog`,
    put `Static` title (`classes="modal-title"`), then ONE `VerticalScroll` (or `VerticalScroll(classes="form-scroll")`)
    which automatically gets `height: 1fr`, then `Horizontal(classes="modal-buttons")` which has
    fixed `height: 3`. Buttons inside `.modal-buttons` are fixed `height: 3`.
  - `FormModal` and `HelpModal` in `modals.py` already use `tall-dialog` correctly - DO NOT add inline
    `height` overrides to `.form-scroll` in subclasses.

## 5. Real Basalt data shapes (verified on live Basalt 0.11.0 with Qwen4-35B-A3B)

- `RuntimeSnapshot` fields: `mode` (`"stopped"`/`"runtime"`), `status` (`"Running"`, `"Loading"`,
  `"Ready (unloaded)"`, `"Starting"`, `"Stopped"`, `"Paused"`), `phase`, `port_state` (`"Basalt"`, `"Free"`,
  `"Starting"`, `"Occupied"`), `pid`, `owned`, `host`, `port`, `web_port`, `message`, `busy`, `health`
  (`/health` dict: `loaded`, `loading`, `percent` (often None during Qwen load!), `max_context`, `model`,
  `paused`, `swap` (`None` or `{"from":..., "to":..., "phase":"loading","elapsed_s":3.3,"waiting":0}`)),
  `models` (`/v1/models` list), `metrics` (`/metrics` or SSE state dict), `loaded_models`, `paused`,
  `started_at`, `config_path`, `profile_name`, properties `api_url`, `web_url`, `tok_s`, `queued`.
- `/v1/models` rows: `id` (alias), `status` (`{"value": "loaded"|"loading"|"unloaded"|"failed"|"starting"}`
  + optional `"error"`), `asleep` (bool), `context_length` (0 or absent while unloaded!), `meta.n_ctx`,
  `kv` (`{"supported": [...], "default": "fp16"}` - NOTE: `default` is the PACK DEFAULT KV, NOT the active KV!
  Active KV comes from profile/config entry `kv` override, `engine.kv`, or startup log `kv=int8`), `reasoning`
  (`{"supported_efforts": [...], "default_effort": ...}`), `architecture.input_modalities`, `parked_mib`,
  `running`, `queued`. Do NOT display `kv.default` as if it were the active KV.
- `metrics["live"]`: `tok_s` (None when idle!), `state` (`"idle"`, `"generating"`, `"reading"`, `"loading"`,
  `"unloaded"`, `"asleep"`), `queued`, `slots` (`{"total","active","queue_depth"}`), `kv`
  (`{"used_tokens","capacity_tokens"}`), `load`, `preempted`.
- `metrics["hardware"]["gpus"]` (LIVE): **NO `"name"` field!** Only `index`, `util` (0-100), `mem_used` (bytes),
  `mem_total` (bytes), `temp`, `power`, `vram_parts` (`{"experts","kv","other"}` bytes), `expert_slots`.
- `metrics["hardware_static"]`: `{"gpus": [{"index": 0, "name": "NVIDIA GeForce RTX 5080", ...}],
  "driver": "...", "cuda": "...", "cpu_name": "..."}` -> join by `index` to get GPU names!
- `metrics["engine"]`: `max_context`, `model`, `ram_experts_mib`, `spill` (`{"vram","ram","ssd"}` shares).
- `metrics["best"]`: `{"decode": {"tok_s": 395.2, ...}}` (nested under `decode`, NOT flat `best.tok_s`).
- `metrics["totals"]`: `requests`, `prompt` (total prompt tokens), `reused` (cached tokens subset of prompt),
  `written` (output tokens), `cost_input_per_million`, `cost_output_per_million`, `cost_usd`.
  Cache reuse = `reused / prompt` (0 when prompt==0). Only show `$cost` when cost per-million prices > 0.
- `metrics["requests"]` (recent finished): items have `id`, `model`, `decode_tok_s`, `ttft_s`,
  `prompt_tokens`, `reused`, `output_tokens`, `hit_rate` (expert hit fraction 0..1), `pcie_share` (0..1),
  `drafts_offered`, `drafts_accepted` (any subset of these keys).
- Monitor `client.monitor()` -> `{"requests": [...], "in_flight": int, "capacity": int}`.
  Summary fields: `id` (12-char monitor id - NOT valid for answer_now!), `path`, `model`, `started_at`,
  `finished_at` (None when active), `state` (real values include `"generating"`, `"completed"`, `"queued"`,
  `"error"`), `http_status`, `error` (dict or None), `usage` (`prompt_tokens`, `completion_tokens`,
  `completion_tokens_details.reasoning_tokens`), `timings` (`predicted_per_second`, `prompt_per_second`,
  `prompt_ms`, `decode_ms`, `predicted_n`/`generated`, `cache_n`, `prompt_n`, `draft_n`, `draft_n_accepted`),
  `wallclock_s`, `first_token_s` (TTFT seconds).
  - Active filter: `finished_at is None`. Error filter: `error` truthy or `http_status >= 400` or `state == "error"`.
  - `client.monitor(request_id=id)` returns detail with `input` = **JSON string of original request body**
    (parse with `json.loads` to get `messages`/`model`/`max_tokens`/`session_id`!), `output` (answer string),
    `reasoning` (thinking string), `response` (raw JSON string, empty for streamed), `tools` (list),
    `tool_calls` (list of `{name, arguments}`), `usage`, `timings`, `wallclock_s`, `first_token_s`, `http_status`, `error`.
  - **Answer Now limitation**: Basalt `POST /v1/answer_now` only accepts the response id (`chatcmpl-...`)
    or the request's `x-client-request-id` header value, OR `session_id` matching a live session. It does
    NOT accept monitor summary `id` (returns 404). Therefore on Requests view only call `answer_now` with
    `session_id` when parsed `input` JSON contains `session_id`; otherwise do NOT make a doomed API call -
    show a clear toast explaining Answer Now works for sessions with `session_id` (and in Prompt Lab it always works).
- SSE `client.iter_state_stream(stop_event=..., read_timeout=...)` yields `metrics`-shaped dicts (event `state`).
  SSE `client.iter_log_stream(after=..., limit=..., stop_event=..., read_timeout=...)` yields
  `{lines, next, last, instance_id, reset, dropped}`.

## 6. Tests you must write

- Run ONLY your own test files plus `tests/test_repo_hygiene.py` with:
  `E:/Text_Generation/basalt-launcher/.venv/Scripts/python.exe -m pytest <your tests> tests/test_repo_hygiene.py -v`
  Do NOT run `uv sync`, do NOT run `git add`/`git commit`, do NOT modify any file outside your whitelist.
- Use `HostApp(YourView(), context=ctx)` from `basalt_launcher.testing` and `asyncio.run(...)` wrappers.
  Use a `settle(pilot, predicate, timeout=3.0)` loop (`await pilot.pause(0.05)` per step) to await
  background thread updates instead of fixed single `pilot.pause()`. After opening/dismissing a modal
  use `await pilot.pause(0.05~0.1)`. Prefer querying on `view` (`view.query_one`) inside a view.
- MUST include geometry assertions in your Pilot tests, not just state checks:
  - For key widgets (`view.query_one("#id")`), assert `w.region.width > expected_min_width` (e.g. `>= 8`
    for buttons/Selects so they never collapse to 1 col) and `w.region.height >= 1` (>=3 for non-compact tables).
  - Assert main pane bottom `<= app.size.height - 1` and that main action buttons are visible and inside
    the terminal bounds (`0 <= r.y and r.y + r.height <= app.size.height`, and `r.width > 5`).
  - Test at BOTH a wide size `(140, 38)` AND a compact size `(120, 30)` (and where your layout uses a
    responsive breakpoint around 125 cols, ensure both modes keep action buttons on screen).
  - Verify keyboard shortcuts via `view.handle_shortcut(...)` or `pilot.press` when focus is inside the view.
  - Never write to `E:/Text_Generation/basalt-v0.11.0-windows-x64/basalt_config.json` - `FakeSupervisor`
    already points instance `info.config_path` to a temp file it creates for you, and `ctx.root` is only
    used for reading catalogs unless you explicitly point it at a `tmp_path` copy. Never load real models
    or start real Basalt servers or touch port 8080.
