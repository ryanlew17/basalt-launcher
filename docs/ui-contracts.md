# UI Architecture and View Contracts

This document describes the Textual UI contracts for Basalt Launcher. Read it together with
`AGENTS.md` (development workflow and tests), `docs/contracts.md` (HTTP client ownership and
Basalt integration), and `src/basalt_launcher/styles.tcss` + `theme.py` (design system).

## 1. Hard rules for files and text

- Repository files and UI source labels are 100% pure ASCII English (enforced by
  `tests/test_repo_hygiene.py`). Model output rendered at runtime may be full UTF-8.
- Each View is a `textual.widget.Widget` subclass (NOT `Screen`), with constructor
  `def __init__(self, **kwargs: Any) -> None:` calling `super().__init__(**kwargs)`.
- Views live inside a single `ContentSwitcher` (`#main-switcher`). Hidden views stay mounted
  in the DOM, so:
  - Every widget `id` across all views must be unique app-wide (use per-view prefixes such as
    `btn-dash-pause`, `sys-root-label`, `btn-dash-load`).
  - Inactive views must pause timers/polling (`set_active(False)`) so hidden views do no
    background HTTP or SSE work.
- Text shown via `Static`: pass `markup=False` (or pass `rich.text.Text` with explicit spans).
  Never pass unescaped model/user strings through Rich markup. Update with `.update(text)` and
  read plain text via `.content` (`content.plain if hasattr(content, "plain") else str(content)`).

## 2. CSS rules and scoping (important Textual specifics)

- Views use default `SCOPED_CSS = True` and write `DEFAULT_CSS` selectors for internal children
  (`#my-id`, `.my-class`). Do not prefix selectors with the view's own root class (Textual
  already scopes selectors by root class, so `ViewClass ViewClass #id` never matches).
- Set a View's own root size/layout in `__init__` via `self.styles.width = "1fr"`,
  `self.styles.height = "1fr"`, `self.styles.layout = "vertical"`.
- **App CSS precedence**: `styles.tcss` is loaded as App CSS by BOTH `BasaltLauncherApp` and test
  `HostApp` (`HostApp.CSS = load_global_css()`). App CSS rules override widget `DEFAULT_CSS`
  regardless of selector specificity. Keep bar heights and shared widget rules in `styles.tcss`
  and do not fight them with conflicting view `DEFAULT_CSS` values.
- Never use `dock` on inner containers inside views (avoid overlap). Use normal vertical layout
  with fixed-height header/footer rows and `1fr` middle body. Only `ToastRack` and inner
  `TabbedContent` tabs use Textual docking rules (`ToastRack` explicitly uses `dock: none`).

## 3. Required View interface

`BasaltLauncherApp` (`app.py`) calls these on each view:

1. `refresh_data(self) -> None`
   - Non-blocking; schedules background thread workers for HTTP/file reads and updates UI on the
     UI thread via `self.app.call_from_thread(...)` or Textual messages.
   - Safe to call repeatedly (`_in_flight` + `_queued_refresh` coalescing so refreshes never pile up).
2. `set_active(self, active: bool) -> None`
   - Starts/resumes timers and calls `refresh_data()` when `active=True`; stops timers and pauses
     streams when `active=False`. Always clean up timers and `_stop_event` in `on_unmount`.
3. `focus_default(self) -> None`
   - Focuses the main interactive control of the view (table, tree, or log pane). App calls this
     after every tab switch so focus is always inside the visible view.
4. `handle_shortcut(self, key: str) -> bool`
   - Called by `BasaltLauncherApp.on_key` only when no modal is open, focus is NOT inside
     `Input`/`TextArea`/`Select`, and the key is a single printable character or `/`.
   - Return `True` if handled (App stops the event and updates `#keybar`), else `False`.
   - Do NOT define `Widget.BINDINGS` for letter shortcuts on Views (prevents double firing).
     `ModalScreen` subclasses MAY define their own `BINDINGS` (`escape`, `ctrl+enter`, etc.).
   - Reserved global keys handled by App and never forwarded: `1`-`6`, `o` (open web),
     `t` (cycle theme), `q` (quit), `?`/`question_mark` (help), `Ctrl+K`/`Ctrl+P` palette,
     `Ctrl+R` refresh, `F1` help.
5. `key_hints(self) -> list[tuple[str, str]]`
   - Returns up to 7 short `(key_label, action_label)` pairs shown in `#keybar`.
   - `app._update_keybar()` renders them via `widgets.render_key_hints` into key badge chips plus
     labels on the left and right-aligned global hints on the right. Plain text keeps
     `<key> <label>` contiguous (single space, e.g. `"l Load"`). Keep labels short so hints fit.

## 4. Modern design system and geometry invariants

- **Borders**: square `solid` only (no `round` mixed with square fills). Neutral `#26334a` on
  panels/cards, `$primary` on modal frames.
- **Surfaces**: app background `$background` (`#0b0f17`), elevated cards/bars `$surface`
  (`#131a26`), inset inputs `#0e1522` with `solid #2e3c54` borders and `$primary` focus border.
- **Buttons**: 3 rows high with `solid` borders (`line-pad: 1`, `padding: 0`, global `min-width: 8`
  in `styles.tcss`; `#profile-actions` grid overrides `min-width: 1; width: 100%`). Solid teal
  primary with dark text; tonal amber warning and tonal red error; clearly dimmed disabled style.
  Global CSS makes `compact=True` buttons/selects 3 rows with borders anyway, but prefer omitting
  `compact=True` on 3-row toolbars. Leave at least 1 column gap between adjacent buttons
  (margins, not touching border boxes) and `width >= len(label) + 4` for fixed-width buttons.
- **Inputs and Selects**: `Select` height 3 with `SelectCurrent` height 3; every toolbar `Select`
  has an explicit width. Main `DataTable`/`Tree`/`RichLog`/`TextArea` panes have `height: 1fr`
  (never `height: auto`). Scrollbars are globally `scrollbar-size: 1 1`.
- **Top header (`#header-main`, height 3)**:
  - Left to right: `#app-title`, `#header-version` pill, `#root-label` (`width: 1fr` flexible
    middle), `#global-toks`, `#global-status-badge`, `#global-instance-select` (`width: 26`).
  - Every single-line child has `height: 1; margin-top: 1` so all text sits on row 1 (`y=1`), the
    same row as the `Select` label. Only `#global-instance-select` is 3 rows tall (`y=0`).
  - Status badge shows status text only (no `:port` duplication next to the instance name).
- **Navigation (`#nav-tabs`)**: `Tabs` widget with `height: 2` (tab row + underline row).
- **Bottom chrome (Dashboard `#bottom-bar` and App `#keybar`)**:
  - `#bottom-bar` (`Horizontal`) height 4 with `padding: 0 1 1 1` and `$surface` background:
    3 rows of buttons plus 1 row of surface padding below buttons.
  - `#keybar` (`Static`) height 2 with `border-top: solid #334155` and background `#0a0e16`:
    1 divider line row plus 1 key-chip content row. Keep `keybar.region.bottom == app.size.height`.
- **Toasts**: `MainScreen` uses `ModernToastRack` (`src/basalt_launcher/toasts.py`) and modal
  screens are adapted on demand via `polish_toast_rack`. Toasts use `dock: none` on `_toastrack`,
  size tightly to their widest bubble, and position via `absolute_offset` at top-right (`y=6`,
  right gutter 2). They never reflow main layout, never intercept clicks outside their box, and
  animate slide/fade in and fade/slide out before removal (respecting `animation_level`).

## 5. AppContext services on `self.app`

Implemented by `BasaltLauncherApp` and `testing.FakeAppContext` (used with `HostApp` in tests):

- `self.app.supervisor`: `InstanceSupervisor`-compatible (`list_instances`, `get_instance`,
  `snapshot`, `start_instance`, `stop_instance`, `stop_all`, `create_instance`, `remove_instance`,
  `discover_external`, `attach_existing`, `set_root`).
- `self.app.current_instance_id: str | None` (`None` = All instances on Overview).
- `self.app.root: Path` (selected Basalt install directory), `self.app.api_key: str | None`,
  `self.app.profile_store: ProfileStore`.
- HTTP clients (see `docs/contracts.md` section 4 for ownership rules):
  - `current_client(timeout=None)` / `client_for(instance_id, timeout=None)` -> shared client
    (never close externally).
  - `new_client(instance_id=None, timeout=None)` -> private caller-owned client (close in `finally`).
- `family_catalog_for(root=None)`, `flag_catalog_for(root=None)`.
- `switch_instance(id_or_None)`, `switch_root(root)`.
- `copy_text(text)` (clipboard; never raises).
- `notify_info(message: str, severity="information", title="", timeout=3.5)` (short sanitized
  ASCII toast with `markup=False`). Direct `app.notify(...)` also defaults to `markup=False`.
- `open_url(url)`, `open_prompt_lab()`, `open_benchmark()` (on `FakeAppContext` the latter two
  increment `ctx.prompt_lab_calls` / `ctx.benchmark_calls`).
- Optional family linkage methods on `BasaltLauncherApp` (views look them up via `getattr(..., None)` and
  fall back gracefully on `FakeAppContext` / `HostApp`, so `FakeAppContext` does not have to define them):
  - `open_family_profiles(family_id: str, prefer_profile_id: str | None = None)` -> `switch_tab("launch")` +
    `LaunchView.open_for_family(...)` (sets `_profile_family_filter`, selects or creates a family preset
    with `only_changed=True`, opens `Engine` layer).
  - `open_models_for_family(family_id: str)` -> `switch_tab("models")` + `ModelsView.show_family(family_id)`.

Launch & Profiles family controls (layout invariants tested in `tests/test_family_profiles.py`):
- `#profiles-pane` keeps `width: 28`; contains `#profile-family-filter` (`Select`, height 3, default `"all"`)
  above `#profile-list` (`OptionList`) above `#profile-actions` (2x3 grid, height 9). `self._profiles` holds
  all stored profiles; filtering only changes `_visible_profiles()` and displayed options.
- `#family-bar` (`height: 3`, bottom border divider) sits inside `#editor-pane` between `#working-title`
  and `#layer-tabs`, containing `#profile-family-select` (`Select`), `#only-changed-check` (`Checkbox`,
  `height: 1; margin-top: 1`, `width: 19`) and `#btn-family-models` (`Button`, `width: 11`). All `Select`
  change handlers must guard `event.value != event.select.value` in addition to `_loading_*` flags to drop
  stale asynchronous `Select.Changed` events after programmatic updates.

Shared widgets and modals:
- `from basalt_launcher.widgets import StatCard, GpuCard, MeterBar, StatusBadge, render_key_hints, fmt_bytes, fmt_count, fmt_mib`
- `from basalt_launcher.modals import ConfirmModal, ChoiceModal, HelpModal, TextPromptModal, FormField, FormModal, KeyValueEditModal`

## 6. Modal dialogs

- Screen-specific `ModalScreen` subclasses live beside their view (Prompt Lab and Benchmark
  modals live in `prompt_lab.py`).
- Standard modal styles are in `styles.tcss`:
  - `.modal-dialog`: width 76, `max-width: 94%`, `max-height: 88%`, `padding: 1 2`.
  - `classes="modal-dialog tall-dialog"` for forms/help: inside it put `Static(classes="modal-title")`,
    ONE `VerticalScroll` or `VerticalScroll(classes="form-scroll")` (automatically `height: 1fr`),
    and `Horizontal(classes="modal-buttons")` (fixed `height: 3`). Do not override `.form-scroll`
    height inline on `FormModal`/`HelpModal` subclasses.
  - Modal backdrop dimming comes from the modal screen background; keep `ModalScreen.BINDINGS`
    for `escape` and close any child processes on `on_unmount`.

## 7. Real Basalt data shapes (verified on live Basalt 0.11.0 and 0.12.0 with Qwen4-35B-A3B)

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
  Active KV comes from `row["basalt"]["kv"]` (`svc.card["kv"]`, resolved `--kv` arg; present even before
  first generation on 0.12.0), profile/config entry `kv` override, `engine.kv`, or startup log `kv=int8`.
  Live `row["basalt"]` fields are `gpus` (count), `gpu_ids` (list of card indices), `kv` (active), `slots`,
  and `video` (bool; verified on live 0.12.0 with FFmpeg 8 shared DLLs beside `basalt.exe` and `vision: dynamic`
  on Muse STQ: `row.basalt` = `{"gpus": 1, "gpu_ids": [0], "kv": "int8", "video": true}` while `kv.default` was
  `"fp16"`, and `architecture.input_modalities` = `["text", "image", "video"]`), `reasoning`
  (`{"supported_efforts": [...], "default_effort": ...}`), `architecture.input_modalities`, `parked_mib`,
  `running`, `queued`. Do NOT display `kv.default` as if it were the active KV.
  On Basalt 0.12.0+ adapter entries add `"parent": "<base model id>"` and mirror the base engine's
  `status`/`kv`/`meta` (before base registers, `startup.py` emits placeholder rows with `parent` too).
  Models view shows adapter config entries as `<alias> (adapter)` leaves keyed by `adapter:<alias>`
  (never colliding with the base model's path key), matches their live rows by `alias` (never by base
  model path), and routes load/unload/sleep/wake to `base_alias`. `/metrics` may return HTTP 503 during
  server startup on 0.12.0; `ManagedInstance.refresh()` ignores failed metric polls until ready.
- `metrics["live"]`: `tok_s` (None when idle!), `state` (`"idle"`, `"generating"`, `"reading"`, `"loading"`,
  `"unloaded"`, `"asleep"`), `queued`, `slots` (`{"total","active","queue_depth"}`), `kv`
  (`{"used_tokens","capacity_tokens"}`), `load`, `preempted`.
- `metrics["hardware"]["gpus"]` (LIVE): NO `"name"` field! Only `index`, `util` (0-100), `mem_used` (bytes),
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
  - `client.monitor(request_id=id)` returns detail with `input` = JSON string of original request body
    (parse with `json.loads` to get `messages`/`model`/`max_tokens`/`session_id`!), `output` (answer string),
    `reasoning` (thinking string), `response` (raw JSON string, empty for streamed), `tools` (list),
    `tool_calls` (list of `{name, arguments}`), `usage`, `timings`, `wallclock_s`, `first_token_s`, `http_status`, `error`.
  - Answer Now limitation: on Requests view only call `answer_now` with `session_id` when parsed
    `input` JSON contains `session_id`; otherwise show a toast explaining Answer Now needs a
    `session_id` and point users to Prompt Lab (Prompt Lab always sends `x-client-request-id`
    and `session_id`, so Answer Now works there).
- SSE `client.iter_state_stream(stop_event=..., read_timeout=...)` yields `metrics`-shaped dicts (event `state`).
  SSE `client.iter_log_stream(after=..., limit=..., stop_event=..., read_timeout=...)` yields
  `{lines, next, last, instance_id, reset, dropped}`.

## 8. Prompt Lab rendering and Benchmark notes

- `prompt_lab.py` provides `stream_chat_completion(...)` (SSE generator yielding `content`,
  `reasoning`, `done` dicts; accepts `transport` for tests and `extra_headers` for request IDs).
- Assistant content is styled by `md_inline.render_markdown_lines`: Markdown characters stay
  visible (muted `**` markers with genuinely bold inner text, code chips, fences, lists, links,
  etc.) and every produced `Text` satisfies `t.plain == source_line`. Reasoning stays dim italic.
- `BenchmarkModal` runs `bin/basalt-bench` presets with a hard idle-GPU guard (refuses to start
  while any instance has a model loaded/loading, tracked via `_last_guard_blocked`) and cleans up
  its child process tree on close. Note `basalt-bench --community` rejects `--config` and
  requires `--model` and `--submitter` (command builder handles presets accordingly).
