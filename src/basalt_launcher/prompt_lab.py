"""Prompt Lab chat drawer and basalt-bench runner modals."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, RichLog, Select, Static, TextArea

from basalt_launcher.md_inline import render_markdown_lines
from basalt_launcher.modals import ConfirmModal
from basalt_launcher.types import ApiError, clean_error_message

USER_STYLE = "bold #38bdf8"
ASSISTANT_STYLE = "bold #2dd4bf"
MUTED_STYLE = "#8b949e"
THINKING_STYLE = "italic #8b949e"
MAX_BENCH_LINES = 2000


def _bench_bin_path(root: Path | str) -> Path:
    exe = "basalt-bench.exe" if os.name == "nt" else "basalt-bench"
    return Path(root) / "bin" / exe


def _extract_error_message(raw: bytes, code: int) -> tuple[str, Any]:
    parsed: Any = None
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
    except ValueError:
        parsed = {"raw": raw.decode("utf-8", errors="replace")[:500]}
    message = ""
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict) and err.get("message"):
            message = str(err["message"])
        elif isinstance(err, str) and err:
            message = err
        elif parsed.get("message"):
            message = str(parsed["message"])
    if not message:
        message = f"HTTP {code}"
    return message, parsed


def stream_chat_completion(
    base_url: str,
    payload: dict[str, Any],
    api_key: str | None = None,
    stop_event: threading.Event | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 120.0,
    extra_headers: dict[str, str] | None = None,
) -> Iterator[dict[str, Any]]:
    """POST base_url/v1/chat/completions with stream=True and yield SSE deltas.

    Yields {"done": False, "content": str, "reasoning": str, "raw": chunk} per data chunk
    and a terminal {"done": True} on [DONE]. Omitting Origin passes Basalt _foreign_page.
    Pass extra_headers={"x-client-request-id": ...} so Answer Now can target the request.
    Stops cleanly (closing the response via context manager) when stop_event is set.
    """
    if stop_event is not None and stop_event.is_set():
        return
    url = base_url.rstrip("/") + "/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "Sec-Fetch-Site": "same-origin",
    }
    netloc = urlsplit(url).netloc
    if netloc:
        headers["Host"] = netloc
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if extra_headers:
        headers.update(extra_headers)

    try:
        with httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(timeout, connect=5.0),
            trust_env=False,
        ) as client:
            with client.stream("POST", url, json={**payload, "stream": True}, headers=headers) as response:
                if response.status_code != 200:
                    raw = response.read()
                    message, parsed = _extract_error_message(raw, response.status_code)
                    raise ApiError(message, status=response.status_code, payload=parsed)
                for line in response.iter_lines():
                    if stop_event is not None and stop_event.is_set():
                        return
                    s = line.strip()
                    if not s or s.startswith(":") or not s.startswith("data:"):
                        continue
                    data_text = s[5:].strip()
                    if data_text == "[DONE]":
                        yield {"done": True}
                        return
                    try:
                        chunk = json.loads(data_text)
                    except ValueError:
                        continue
                    if not isinstance(chunk, dict):
                        continue
                    choices = chunk.get("choices") or []
                    delta: dict[str, Any] = {}
                    if choices and isinstance(choices[0], dict):
                        d = choices[0].get("delta")
                        if isinstance(d, dict):
                            delta = d
                    content = delta.get("content") or ""
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                    if not isinstance(content, str):
                        content = str(content)
                    if not isinstance(reasoning, str):
                        reasoning = str(reasoning)
                    yield {"done": False, "content": content, "reasoning": reasoning, "raw": chunk}
    except httpx.HTTPError as exc:
        if stop_event is not None and stop_event.is_set():
            return
        raise ApiError(f"Chat stream failed: {exc}", status=0) from exc


def iter_chat_stream(
    client_or_url: Any,
    payload: dict[str, Any],
    api_key: str | None = None,
    stop_event: threading.Event | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 120.0,
    extra_headers: dict[str, str] | None = None,
) -> Iterator[dict[str, Any]]:
    """Convenience wrapper accepting a BasaltClient instance or a base URL string."""
    if isinstance(client_or_url, str):
        base_url = client_or_url
    else:
        base_url = str(getattr(client_or_url, "base_url", ""))
        if api_key is None:
            api_key = getattr(client_or_url, "api_key", None)
        if transport is None:
            transport = getattr(client_or_url, "_transport", None)
    yield from stream_chat_completion(
        base_url,
        payload,
        api_key=api_key,
        stop_event=stop_event,
        transport=transport,
        timeout=timeout,
        extra_headers=extra_headers,
    )


def _model_from_config(config_path: Path | str) -> str | None:
    try:
        data = json.loads(Path(config_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    models = data.get("models")
    if isinstance(models, list) and models and isinstance(models[0], dict):
        val = models[0].get("model")
        if val:
            return str(val)
    val = data.get("model")
    return str(val) if val else None


def build_bench_command(
    root: Path | str,
    config_path: Path | str,
    preset: str,
    custom_fixtures: str = "conv,struct,prose",
    custom_prefill: str = "16384",
    repeats: int = 1,
) -> list[str]:
    """Build a basalt-bench argv for quick, standard, community, or custom presets.

    Note: basalt-bench --help states --config cannot be combined with --community and
    --community refuses -t/-p and requires --model and --submitter, so the community
    preset extracts the first model path from the config file and uses a local
    --submitter label. --python is omitted because basalt-bench does not list that flag.
    """
    bench_bin = str(_bench_bin_path(root))
    preset_key = (preset or "standard").strip().lower()
    abs_config = str(Path(config_path).resolve())

    if preset_key == "community":
        model_path = _model_from_config(config_path)
        submitter = os.environ.get("USERNAME") or os.environ.get("USER") or "local"
        if model_path:
            return [bench_bin, "--model", model_path, "--community", "--submitter", submitter]
        return [bench_bin, "--config", abs_config, "--community", "--submitter", submitter]

    cmd = [bench_bin, "--config", abs_config]
    if preset_key == "quick":
        cmd += ["-t", "conv,prose"]
    elif preset_key == "custom":
        fixtures = (custom_fixtures or "").strip()
        prefill = (custom_prefill or "").strip()
        if fixtures:
            cmd += ["-t", fixtures]
        if prefill:
            cmd += ["-p", prefill]
        try:
            reps = int(repeats)
        except (TypeError, ValueError):
            reps = 1
        if reps > 1:
            cmd += ["-r", str(max(1, reps))]
    else:
        cmd += ["-p", "16384", "-t", "conv,struct,prose"]
    return cmd


class PromptLabModal(ModalScreen[None]):
    """Streaming chat test drawer with model/effort pickers, Answer Now, and Stop."""

    BINDINGS = [
        Binding("escape", "close_lab", "Close", priority=True),
        Binding("ctrl+enter", "send_message", "Send", priority=True),
    ]

    DEFAULT_CSS = """
    #pl-dialog {
        width: 94%;
        height: 88%;
        max-width: 96%;
        max-height: 92%;
        background: $background;
        border: solid $primary;
        padding: 0 1;
        layout: vertical;
    }
    #pl-header {
        height: 1;
        width: 1fr;
        margin-bottom: 1;
        color: $primary;
        text-style: bold;
    }
    #pl-top-bar {
        height: 3;
        width: 1fr;
        layout: horizontal;
        align-vertical: middle;
        margin-bottom: 1;
    }
    #pl-top-bar Select {
        height: 3;
    }
    #pl-top-bar Input {
        height: 3;
    }
    #pl-top-bar .pl-label {
        width: auto;
        height: 3;
        content-align: left middle;
        color: #8b9bb4;
        padding-right: 1;
        background: transparent;
    }
    #pl-top-bar .pl-gap {
        margin-left: 2;
    }
    #pl-model {
        width: 30;
    }
    #pl-effort {
        width: 22;
    }
    #pl-max-tokens {
        width: 11;
    }
    #pl-status {
        height: 1;
        width: 1fr;
        color: #8b9bb4;
        margin-bottom: 0;
    }
    #pl-log {
        height: 1fr;
        width: 1fr;
        background: #0f1622;
        border: solid #26334a;
        padding: 0 1;
        border-title-color: $primary;
        scrollbar-size: 1 1;
    }
    #pl-input {
        height: 5;
        width: 1fr;
        margin-top: 1;
        background: #0e1522;
        border: solid #2e3c54;
    }
    #pl-actions {
        height: 3;
        width: 1fr;
        layout: horizontal;
        align-vertical: middle;
        margin-top: 1;
    }
    #pl-actions Button {
        height: 3;
        margin-right: 1;
    }
    #pl-actions .pl-spacer {
        width: 1fr;
        height: 1;
    }
    #pl-send { width: 11; }
    #pl-answer-now { width: 17; }
    #pl-stop { width: 11; }
    #pl-new-chat { width: 15; }
    #pl-close { width: 11; margin-right: 0; }
    """

    def __init__(
        self,
        root: Path | str,
        client_factory: Callable[[], Any],
        initial_model: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.root_path = Path(root)
        self._factory = client_factory
        self.initial_model = initial_model
        self.session_id = uuid.uuid4().hex
        self.messages: list[dict[str, str]] = []
        self.transcript_text = ""
        self.models_data: list[dict[str, Any]] = []
        self._model_ids: list[str] = []
        self._models_by_id: dict[str, dict[str, Any]] = {}
        self._entries: list[dict[str, str]] = []
        self._active_reasoning = ""
        self._active_content = ""
        self._loading = False
        self._streaming = False
        self._stream_stop: threading.Event | None = None
        self._stream_thread: threading.Thread | None = None
        self._stream_seq = 0
        self.active_client_request_id: str | None = None
        self.active_session_id: str | None = None
        self._unmounted = False
        self.styles.align = ("center", "middle")

    @property
    def streaming(self) -> bool:
        return self._streaming

    def compose(self) -> ComposeResult:
        with Vertical(id="pl-dialog"):
            yield Static("Prompt Lab  -  streaming chat and reasoning controls", id="pl-header", markup=False)
            with Horizontal(id="pl-top-bar"):
                yield Static("Model", classes="pl-label", markup=False)
                yield Select(
                    [],
                    id="pl-model",
                    allow_blank=True,
                    value=Select.NULL,
                )
                yield Static("Effort", classes="pl-label pl-gap", markup=False)
                yield Select(
                    [("Model default", "")],
                    id="pl-effort",
                    value="",
                    allow_blank=False,
                )
                yield Static("Max tokens", classes="pl-label pl-gap", markup=False)
                yield Input(value="1024", id="pl-max-tokens", placeholder="max tokens")
            yield Static("Loading models... | Send (Ctrl+Enter)", id="pl-status", markup=False)
            log = RichLog(id="pl-log", wrap=True, markup=False, auto_scroll=True)
            log.border_title = "Conversation"
            yield log
            yield TextArea(placeholder="Type a message... (Ctrl+Enter to send, Enter for newline)", id="pl-input")
            with Horizontal(id="pl-actions"):
                yield Button("Send", id="pl-send", variant="primary")
                yield Button("Answer now", id="pl-answer-now", variant="warning")
                yield Button("Stop", id="pl-stop")
                yield Button("New chat", id="pl-new-chat")
                yield Static("", classes="pl-spacer")
                yield Button("Close", id="pl-close")

    def on_mount(self) -> None:
        t = threading.Thread(target=self._models_worker, daemon=True, name="prompt-lab-models")
        t.start()
        try:
            self.query_one("#pl-input", TextArea).focus()
        except Exception:
            pass

    def _notify(self, message: str) -> None:
        msg = clean_error_message(message, max_len=150)
        try:
            self.app.notify_info(msg)
        except Exception:
            try:
                self.notify(msg, markup=False)
            except Exception:
                pass

    def _call_ui(self, fn: Callable[..., Any], *args: Any) -> None:
        if self._unmounted:
            return
        try:
            self.app.call_from_thread(fn, *args)
        except Exception:
            pass

    def _safe_status(self, text: str) -> None:
        try:
            self.query_one("#pl-status", Static).update(text[:110])
        except Exception:
            pass

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        bid = event.button.id
        if bid == "pl-send":
            self.send_message()
        elif bid == "pl-answer-now":
            self.request_answer_now()
        elif bid == "pl-stop":
            self.stop_stream()
        elif bid == "pl-new-chat":
            self.new_chat()
        elif bid == "pl-close":
            self.action_close_lab()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "pl-model" and not self._loading:
            mid = "" if event.value is Select.NULL else str(event.value)
            self._update_effort_options(mid)
            self._update_model_status(mid)

    def _models_worker(self) -> None:
        c = self._factory()
        try:
            models = c.models(timeout=10.0)
        except Exception as exc:
            self._call_ui(self._on_models_error, clean_error_message(exc, max_len=120))
            return
        finally:
            try:
                c.close()
            except Exception:
                pass
        self._call_ui(self._apply_models, models)

    def _on_models_error(self, message: str) -> None:
        self._safe_status(f"Model list failed: {message}")

    def _apply_models(self, models: list[dict[str, Any]]) -> None:
        self.models_data = list(models or [])
        opts: list[tuple[str, str]] = []
        ids: list[str] = []
        by_id: dict[str, dict[str, Any]] = {}
        for m in self.models_data:
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id") or "")
            if not mid:
                continue
            st = m.get("status")
            state = str(st.get("value") or "unknown") if isinstance(st, dict) else str(st or "unknown")
            opts.append((f"{mid} ({state})"[:42], mid))
            ids.append(mid)
            by_id[mid] = m
        self._model_ids = ids
        self._models_by_id = by_id

        sel = self.query_one("#pl-model", Select)
        current = "" if sel.value is Select.NULL else str(sel.value)
        chosen = current if current in ids else ""
        if not chosen and self.initial_model and self.initial_model in ids:
            chosen = self.initial_model
        if not chosen:
            for mid in ids:
                st = by_id[mid].get("status")
                if isinstance(st, dict) and st.get("value") == "loaded":
                    chosen = mid
                    break
        if not chosen and ids:
            chosen = ids[0]

        self._loading = True
        try:
            sel.set_options(opts)
            if chosen:
                sel.value = chosen
        finally:
            self._loading = False
        self._update_effort_options(chosen)
        if chosen:
            self._update_model_status(chosen)
        else:
            self._safe_status("No models reported by server. Send (Ctrl+Enter) once loaded.")

    def _update_effort_options(self, model_id: str) -> None:
        efforts: list[str] = []
        m = self._models_by_id.get(model_id) or {}
        r = m.get("reasoning") if isinstance(m, dict) else None
        raw = r.get("supported_efforts") if isinstance(r, dict) else None
        if isinstance(raw, list):
            for e in raw:
                s = str(e)
                if s and s not in efforts:
                    efforts.append(s)
        opts: list[tuple[str, str]] = [("Model default", "")]
        for e in efforts:
            opts.append((e[:24], e))
        sel = self.query_one("#pl-effort", Select)
        prev = "" if sel.value is Select.NULL else str(sel.value)
        self._loading = True
        try:
            sel.set_options(opts)
            sel.value = prev if prev in [v for _, v in opts] else ""
        finally:
            self._loading = False

    def _update_model_status(self, model_id: str) -> None:
        m = self._models_by_id.get(model_id) or {}
        ctx = m.get("context_length") or (m.get("meta") or {}).get("n_ctx") or 0
        label = f"Model {model_id}" + (f" | ctx {ctx}" if ctx else "")
        self._safe_status(label + " | Send (Ctrl+Enter)")

    def _selected_model_id(self) -> str:
        sel = self.query_one("#pl-model", Select)
        if sel.value is not Select.NULL and str(sel.value):
            return str(sel.value)
        return self._model_ids[0] if self._model_ids else (self.initial_model or "")

    def _max_tokens_value(self) -> int | None:
        raw = self.query_one("#pl-max-tokens", Input).value.strip()
        try:
            val = int(raw)
        except ValueError:
            return None
        if val < 1 or val > 131072:
            return None
        return val

    def send_message(self) -> bool:
        if self._streaming:
            self._notify("Already generating; use Answer now or Stop.")
            return False
        text = self.query_one("#pl-input", TextArea).text.strip()
        if not text:
            self._notify("Type a message first.")
            return False
        max_tokens = self._max_tokens_value()
        if max_tokens is None:
            msg = "max_tokens must be a whole number from 1 to 131072."
            self._safe_status(msg)
            self._notify(msg)
            return False
        model_id = self._selected_model_id()
        if not model_id:
            self._notify("Select a model before sending.")
            return False

        effort_sel = self.query_one("#pl-effort", Select)
        effort_val = "" if effort_sel.value is Select.NULL else str(effort_sel.value)
        payload: dict[str, Any] = {
            "model": model_id,
            "messages": self.messages + [{"role": "user", "content": text}],
            "max_tokens": max_tokens,
            "stream": True,
            "session_id": self.session_id,
        }
        if effort_val:
            payload["reasoning_effort"] = effort_val

        user_msg = {"role": "user", "content": text}
        self.messages.append(user_msg)
        self._entries.append({"kind": "user", "content": text, "reasoning": "", "footer": ""})
        self.query_one("#pl-input", TextArea).clear()
        self._refresh_transcript()

        req_uuid = uuid.uuid4().hex[:12]
        self.active_client_request_id = req_uuid
        self.active_session_id = self.session_id
        stop_event = threading.Event()
        self._stream_stop = stop_event
        self._stream_seq += 1
        seq = self._stream_seq
        self._streaming = True
        self._active_reasoning = ""
        self._active_content = ""
        self._safe_status(f"Generating... (session {self.session_id[:8]}) | starting")

        t = threading.Thread(
            target=self._stream_worker,
            args=(payload, req_uuid, stop_event, self.session_id, seq),
            daemon=True,
            name="prompt-lab-stream",
        )
        self._stream_thread = t
        t.start()
        return True

    def action_send_message(self) -> None:
        self.send_message()

    def _stream_worker(self, payload: dict[str, Any], req_uuid: str, stop_event: threading.Event, session_id: str, seq: int) -> None:
        full_content = ""
        full_reasoning = ""
        usage: dict[str, Any] = {}
        timings: dict[str, Any] = {}
        ttft: float | None = None
        start = time.monotonic()
        last_flush = 0.0
        error_text = ""
        try:
            c = self._factory()
            try:
                base_url = str(getattr(c, "base_url", ""))
                api_key = getattr(c, "api_key", None)
            finally:
                try:
                    c.close()
                except Exception:
                    pass
            for ev in stream_chat_completion(
                base_url,
                payload,
                api_key=api_key,
                stop_event=stop_event,
                timeout=180.0,
                extra_headers={"x-client-request-id": req_uuid},
            ):
                if ev.get("done"):
                    break
                raw = ev.get("raw") or {}
                if isinstance(raw, dict):
                    if isinstance(raw.get("usage"), dict):
                        usage = raw["usage"]
                    if isinstance(raw.get("timings"), dict):
                        timings = raw["timings"]
                chunk_c = ev.get("content") or ""
                chunk_r = ev.get("reasoning") or ""
                if (chunk_c or chunk_r) and ttft is None:
                    ttft = time.monotonic() - start
                full_content += chunk_c
                full_reasoning += chunk_r
                now = time.monotonic()
                if now - last_flush >= 0.1:
                    last_flush = now
                    self._call_ui(self._on_stream_delta, session_id, seq, full_reasoning, full_content)
        except Exception as exc:
            error_text = clean_error_message(exc, max_len=150)
        elapsed = time.monotonic() - start
        self._call_ui(
            self._on_stream_done,
            session_id,
            seq,
            full_reasoning,
            full_content,
            usage,
            timings,
            elapsed,
            ttft,
            stop_event.is_set(),
            error_text,
        )

    def _on_stream_delta(self, session_id: str, seq: int, reasoning: str, content: str) -> None:
        if session_id != self.session_id or not self._streaming or seq != self._stream_seq:
            return
        self._active_reasoning = reasoning
        self._active_content = content
        self._refresh_transcript(reasoning, content)
        self._safe_status(f"Generating... (session {self.session_id[:8]}) | out {len(content)} chars")

    def _on_stream_done(
        self,
        session_id: str,
        seq: int,
        reasoning: str,
        content: str,
        usage: dict[str, Any],
        timings: dict[str, Any],
        elapsed: float,
        ttft: float | None,
        stopped: bool,
        error_text: str,
    ) -> None:
        if seq != self._stream_seq:
            return
        self._streaming = False
        if session_id != self.session_id:
            return
        self._active_reasoning = ""
        self._active_content = ""

        if error_text:
            msg = f"[Error] {error_text}"
            self._entries.append({"kind": "error", "content": msg, "reasoning": reasoning, "footer": ""})
            self._refresh_transcript()
            self._safe_status(f"Error: {error_text} | Send (Ctrl+Enter) ready")
            self._notify(f"Chat failed: {error_text}")
            return

        if content:
            self.messages.append({"role": "assistant", "content": content})
        out_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
        if not isinstance(out_tokens, (int, float)) or not out_tokens:
            out_tokens = max(1, (len(content) + len(reasoning)) // 4) if (content or reasoning) else 0
        out_tokens = int(out_tokens)
        tok_s: float | None = None
        if isinstance(timings, dict) and timings.get("predicted_per_second"):
            try:
                tok_s = float(timings["predicted_per_second"])
            except (TypeError, ValueError):
                tok_s = None
        if tok_s is None and out_tokens > 0:
            decode_s = max(0.01, elapsed - (ttft or 0.0))
            tok_s = out_tokens / decode_s
        footer = self._footer_text(tok_s, ttft, out_tokens)
        self._entries.append({"kind": "assistant", "content": content, "reasoning": reasoning, "footer": footer})
        self._refresh_transcript()
        if stopped:
            self._safe_status(f"Stopped | {footer} | Send (Ctrl+Enter)")
        else:
            self._safe_status(f"{footer[4:]} | Send (Ctrl+Enter)")

    def _footer_text(self, tok_s: float | None, ttft: float | None, out_tokens: int) -> str:
        rate = f"{tok_s:.1f} tok/s" if tok_s is not None else "n/a tok/s"
        ttft_s = f"{ttft:.2f}s" if ttft is not None else "n/a"
        return f"--- {rate} | TTFT {ttft_s} | {out_tokens} tokens"

    def _refresh_transcript(self, cur_reasoning: str = "", cur_content: str = "") -> None:
        entries = list(self._entries)
        if cur_reasoning or cur_content:
            entries.append({"kind": "streaming", "content": cur_content, "reasoning": cur_reasoning, "footer": ""})
        try:
            log = self.query_one("#pl-log", RichLog)
        except Exception:
            log = None
        if log is not None:
            log.clear()
        plain_parts: list[str] = []
        for idx, ent in enumerate(entries):
            if idx:
                self._emit_blank(log, plain_parts)
            kind = ent["kind"]
            if kind == "user":
                self._emit_text(log, Text("You", style=USER_STYLE), plain_parts, "You")
                self._emit_body(log, ent["content"], None, plain_parts)
            elif kind in ("assistant", "streaming"):
                self._emit_text(log, Text("Assistant", style=ASSISTANT_STYLE), plain_parts, "Assistant")
                if ent["reasoning"]:
                    self._emit_text(log, Text("[Thinking]", style=THINKING_STYLE), plain_parts, "[Thinking]")
                    self._emit_body(log, ent["reasoning"], THINKING_STYLE, plain_parts)
                    if ent["content"]:
                        self._emit_blank(log, plain_parts)
                if ent["content"] or kind == "assistant":
                    self._emit_md_body(log, ent["content"], plain_parts)
                if ent["footer"]:
                    self._emit_text(log, Text(ent["footer"], style=MUTED_STYLE), plain_parts, ent["footer"])
            elif kind == "error":
                if ent["reasoning"]:
                    self._emit_body(log, ent["reasoning"], THINKING_STYLE, plain_parts)
                self._emit_body(log, ent["content"], "#fb7185", plain_parts)
        self.transcript_text = "\n".join(plain_parts).strip("\n")

    def _emit_text(self, log: RichLog | None, text_obj: Text, plain_parts: list[str], plain: str) -> None:
        if log is not None:
            log.write(text_obj)
        plain_parts.append(plain)

    def _emit_blank(self, log: RichLog | None, plain_parts: list[str]) -> None:
        if log is not None:
            log.write(Text(""))
        plain_parts.append("")

    def _emit_body(self, log: RichLog | None, body: str, style: str | None, plain_parts: list[str]) -> None:
        lines = body.split("\n")
        for ln in lines:
            if log is not None:
                log.write(Text(ln, style=style) if style else Text(ln))
        plain_parts.extend(lines)

    def _emit_md_body(self, log: RichLog | None, body: str, plain_parts: list[str]) -> None:
        for text_obj in render_markdown_lines(body):
            if log is not None:
                log.write(text_obj)
            plain_parts.append(text_obj.plain)

    def stop_stream(self) -> None:
        if self._stream_stop is not None:
            self._stream_stop.set()
        if self._streaming:
            self._safe_status("Stopping generation...")

    def request_answer_now(self) -> None:
        req_id = self.active_client_request_id
        sess_id = self.session_id
        if not self._streaming and not req_id:
            self._notify("No active generation.")
            return
        t = threading.Thread(target=self._answer_now_worker, args=(req_id, sess_id), daemon=True, name="prompt-lab-answer-now")
        t.start()

    def _answer_now_worker(self, req_id: str | None, sess_id: str) -> None:
        c = self._factory()
        try:
            c.answer_now(request_id=req_id, session_id=None if req_id else sess_id)
            self._call_ui(self._on_answer_now_ok)
        except ApiError as exc:
            msg = clean_error_message(exc, max_len=110)
            if getattr(exc, "status", None) == 409:
                msg = f"Not in thinking phase: {msg}"
            self._call_ui(self._on_answer_now_err, msg)
        except Exception as exc:
            self._call_ui(self._on_answer_now_err, clean_error_message(exc, max_len=110))
        finally:
            try:
                c.close()
            except Exception:
                pass

    def _on_answer_now_ok(self) -> None:
        self._notify("Answer now requested")
        if self._streaming:
            self._safe_status(f"Answer now requested | session {self.session_id[:8]}")

    def _on_answer_now_err(self, message: str) -> None:
        self._notify(message)
        self._safe_status(f"Answer now: {message}")

    def new_chat(self) -> None:
        if self._stream_stop is not None:
            self._stream_stop.set()
        self._streaming = False
        self._stream_stop = None
        self._stream_seq += 1
        self.session_id = uuid.uuid4().hex
        self.messages = []
        self._entries = []
        self._active_reasoning = ""
        self._active_content = ""
        self.active_client_request_id = None
        self.active_session_id = None
        self.transcript_text = ""
        try:
            self.query_one("#pl-log", RichLog).clear()
        except Exception:
            pass
        self._safe_status("New session started | Send (Ctrl+Enter)")

    def action_close_lab(self) -> None:
        if self._stream_stop is not None:
            self._stream_stop.set()
        self.dismiss(None)

    def on_unmount(self) -> None:
        self._unmounted = True
        if self._stream_stop is not None:
            self._stream_stop.set()


class BenchmarkModal(ModalScreen[None]):
    """basalt-bench runner with a hard GPU/model-idle guard and clean process teardown."""

    BINDINGS = [Binding("escape", "request_close", "Close")]

    DEFAULT_CSS = """
    #bm-dialog {
        width: 94%;
        height: 88%;
        max-width: 96%;
        max-height: 92%;
        background: $background;
        border: solid $primary;
        padding: 0 1;
        layout: vertical;
    }
    #bm-header {
        height: 1;
        width: 1fr;
        color: $primary;
        text-style: bold;
        margin-bottom: 1;
    }
    .bm-row {
        height: 3;
        width: 1fr;
        layout: horizontal;
        align-vertical: middle;
    }
    .bm-row Select {
        height: 3;
    }
    .bm-row Input {
        height: 3;
    }
    .bm-row .bm-label {
        width: auto;
        height: 3;
        content-align: left middle;
        color: #8b9bb4;
        padding: 0 1;
        background: transparent;
    }
    .bm-row .bm-label-first {
        padding-left: 0;
    }
    #bm-preset { width: 36; }
    #bm-repeats { width: 12; }
    #bm-fixtures { width: 26; }
    #bm-prefill { width: 12; }
    #bm-bin-status {
        width: 1fr;
        height: 3;
        content-align: left middle;
        color: $text-muted;
        margin-left: 1;
    }
    #bm-guard-status {
        height: 1;
        width: 1fr;
        color: #fcd34d;
        margin-top: 0;
        text-overflow: ellipsis;
    }
    #bm-log {
        height: 1fr;
        width: 1fr;
        margin-top: 1;
        background: #0f1622;
        border: solid #26334a;
        padding: 0 1;
        border-title-color: $primary;
        scrollbar-size: 1 1;
    }
    #bm-actions {
        height: 3;
        width: 1fr;
        layout: horizontal;
        align-vertical: middle;
        margin-top: 1;
    }
    #bm-actions Button {
        height: 3;
        margin-right: 1;
    }
    #bm-actions .bm-spacer {
        width: 1fr;
        height: 1;
    }
    #bm-run { width: 12; }
    #bm-stop { width: 11; }
    #bm-open-term { width: 20; }
    #bm-close { width: 11; margin-right: 0; }
    """

    PRESET_OPTIONS = [
        ("Quick decode (conv,prose)", "quick"),
        ("Standard decode + 16k prefill", "standard"),
        ("Community preset (community-1)", "community"),
        ("Custom fixtures", "custom"),
    ]

    def __init__(
        self,
        root: Path | str,
        config_path: Path | str,
        server_status_fn: Callable[[], list[dict[str, Any]]],
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.root_path = Path(root)
        self.config_path = Path(config_path)
        self.server_status_fn = server_status_fn
        self.output_lines: list[str] = []
        self.bench_bin = _bench_bin_path(self.root_path)
        self._proc: Any = None
        self._bench_running = False
        self._guard_checking = False
        self._last_guard_blocked = False
        self._proc_terminated = False
        self._unmounted = False
        self._close_dialog_open = False
        self.styles.align = ("center", "middle")

    @property
    def running(self) -> bool:
        return self._bench_running

    def compose(self) -> ComposeResult:
        with Vertical(id="bm-dialog"):
            yield Static("Benchmark  -  basalt-bench runner", id="bm-header", markup=False)
            with Horizontal(classes="bm-row"):
                yield Static("Preset", classes="bm-label bm-label-first", markup=False)
                yield Select(self.PRESET_OPTIONS, id="bm-preset", value="standard", allow_blank=False)
                yield Static("Repeats", classes="bm-label", markup=False)
                yield Input(value="1", id="bm-repeats", placeholder="repeats")
            with Horizontal(classes="bm-row"):
                yield Static("Fixtures", classes="bm-label bm-label-first", markup=False)
                yield Input(value="conv,struct,prose", id="bm-fixtures", placeholder="fixtures")
                yield Static("Prefill", classes="bm-label", markup=False)
                yield Input(value="16384", id="bm-prefill", placeholder="prefill")
                yield Static("", id="bm-bin-status", markup=False)
            yield Static("Idle guard: not checked yet. Models must be unloaded before running.", id="bm-guard-status", markup=False)
            bm_log = RichLog(id="bm-log", wrap=True, markup=False, auto_scroll=True)
            bm_log.border_title = "Output"
            yield bm_log
            with Horizontal(id="bm-actions"):
                yield Button("Run", id="bm-run", variant="primary")
                yield Button("Stop", id="bm-stop")
                yield Button("Ext. terminal", id="bm-open-term")
                yield Static("", classes="bm-spacer")
                yield Button("Close", id="bm-close")

    def on_mount(self) -> None:
        found = self.bench_bin.exists()
        info = f"bin: found ({self.bench_bin.name})" if found else f"bin: MISSING ({self.bench_bin})"
        self.query_one("#bm-bin-status", Static).update(info)
        self._append_output(f"Basalt root: {self.root_path}")
        self._append_output(f"Bench binary: {self.bench_bin} ({'found' if found else 'missing'})")
        self._append_output(f"Config: {self.config_path}")

    def _call_ui(self, fn: Callable[..., Any], *args: Any) -> None:
        if self._unmounted:
            return
        try:
            self.app.call_from_thread(fn, *args)
        except Exception:
            pass

    def _notify(self, message: str) -> None:
        msg = clean_error_message(message, max_len=150)
        try:
            self.app.notify_info(msg)
        except Exception:
            try:
                self.notify(msg, markup=False)
            except Exception:
                pass

    def _append_output(self, line: str) -> None:
        clean = str(line).rstrip("\r\n")
        self.output_lines.append(clean)
        if len(self.output_lines) > MAX_BENCH_LINES:
            del self.output_lines[: len(self.output_lines) - MAX_BENCH_LINES]
        try:
            self.query_one("#bm-log", RichLog).write(Text(clean))
        except Exception:
            pass

    def _set_guard_status(self, text: str) -> None:
        try:
            self.query_one("#bm-guard-status", Static).update(text[:180])
        except Exception:
            pass

    def _set_run_enabled(self, enabled: bool) -> None:
        try:
            self.query_one("#bm-run", Button).disabled = not enabled
        except Exception:
            pass

    def _build_from_inputs(self) -> list[str] | None:
        preset_val = self.query_one("#bm-preset", Select).value
        preset = "standard" if preset_val is Select.NULL else str(preset_val)
        raw_reps = self.query_one("#bm-repeats", Input).value.strip() or "1"
        try:
            repeats = int(raw_reps)
            if repeats < 1 or repeats > 100:
                raise ValueError
        except ValueError:
            self._notify("repeats must be a whole number from 1 to 100.")
            self._set_guard_status("Invalid repeats: enter a whole number from 1 to 100.")
            return None
        fixtures = self.query_one("#bm-fixtures", Input).value
        prefill = self.query_one("#bm-prefill", Input).value
        return build_bench_command(
            self.root_path,
            self.config_path,
            preset,
            custom_fixtures=fixtures,
            custom_prefill=prefill,
            repeats=repeats,
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        bid = event.button.id
        if bid == "bm-run":
            self.start_benchmark()
        elif bid == "bm-stop":
            self.stop_benchmark()
        elif bid == "bm-open-term":
            self.open_external_terminal()
        elif bid == "bm-close":
            self.request_close()

    def start_benchmark(self) -> bool:
        if self._bench_running or self._guard_checking:
            self._notify("Benchmark is already running or checking idle state.")
            return False
        cmd = self._build_from_inputs()
        if cmd is None:
            return False
        self._last_guard_blocked = False
        self._guard_checking = True
        self._set_run_enabled(False)
        self._set_guard_status("Checking GPU/model idle state across supervised servers...")
        self._spawn_guard_thread("inline", cmd)
        return True

    def _spawn_guard_thread(self, mode: str, cmd: list[str]) -> None:
        t = threading.Thread(target=self._guard_worker, args=(mode, cmd), daemon=True, name="bench-guard")
        t.start()

    def _guard_worker(self, mode: str, cmd: list[str]) -> None:
        try:
            statuses = self.server_status_fn()
        except Exception as exc:
            self._call_ui(self._on_guard_result, mode, cmd, None, clean_error_message(exc, max_len=120))
            return
        loaded = [
            s for s in (statuses or [])
            if isinstance(s, dict) and (bool(s.get("loaded")) or bool(s.get("loading")))
        ]
        self._call_ui(self._on_guard_result, mode, cmd, loaded, None)

    def _on_guard_result(self, mode: str, cmd: list[str], loaded: list[dict[str, Any]] | None, err: str | None) -> None:
        self._guard_checking = False
        if self._unmounted:
            return
        if err is not None:
            self._last_guard_blocked = True
            msg = f"Cannot run benchmark: GPU idle check failed ({err}). Refusing to risk a VRAM collision."
            self._append_output(msg)
            self._set_guard_status(f"Idle check failed: {err}. Blocked for VRAM safety.")
            self._set_run_enabled(True)
            return
        if loaded:
            self._last_guard_blocked = True
            ports = ", ".join(str(s.get("port", "?")) for s in loaded)
            msg = (
                f"Cannot run benchmark: a model is currently loaded on port {ports}. "
                "Unload models (Models tab) or stop the server first so basalt-bench has free VRAM."
            )
            self._append_output(msg)
            self._set_guard_status(f"Blocked: model loaded on port {ports}. Free VRAM (unload in Models tab) first.")
            self._set_run_enabled(True)
            self._notify(f"Benchmark blocked: model loaded on port {ports}.")
            return

        self._last_guard_blocked = False
        if mode == "external":
            self._launch_external(cmd)
            return
        self._spawn_bench(cmd)

    def _launch_external(self, cmd: list[str]) -> None:
        cmd_str = " ".join(f'"{a}"' if (" " in a and '"' not in a) else a for a in cmd)
        try:
            if os.name == "nt":
                flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
                proc = subprocess.Popen(
                    ["cmd.exe", "/k", f"{cmd_str} & pause"],
                    cwd=str(self.root_path),
                    creationflags=flags,
                )
            else:
                proc = subprocess.Popen(cmd, cwd=str(self.root_path))
        except Exception as exc:
            msg = f"Could not open external terminal: {clean_error_message(exc)}"
            self._append_output(msg)
            self._set_guard_status(msg)
            self._notify(msg)
            return
        self._append_output(f"Opened basalt-bench in an external terminal (launcher pid {getattr(proc, 'pid', '?')}).")
        self._set_guard_status("External terminal launched. Run button remains guarded for the inline runner.")

    def _spawn_bench(self, cmd: list[str]) -> None:
        if self._unmounted:
            return
        if not self.bench_bin.exists():
            self._append_output(f"Note: expected bench binary path not found on disk yet: {self.bench_bin}")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.root_path),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
        except Exception as exc:
            msg = f"Failed to start basalt-bench: {clean_error_message(exc)}"
            self._append_output(msg)
            self._set_guard_status(msg)
            self._set_run_enabled(True)
            self._notify(msg)
            return

        self._proc = proc
        self._proc_terminated = False
        self._bench_running = True
        self._set_run_enabled(False)
        self._append_output("$ " + " ".join(cmd))
        self._set_guard_status("Running basalt-bench (GPU idle guard passed). Streaming output below.")
        t = threading.Thread(target=self._bench_reader, args=(proc,), daemon=True, name="bench-reader")
        t.start()

    def _bench_reader(self, proc: Any) -> None:
        out = getattr(proc, "stdout", None)
        if out is not None:
            try:
                for line in out:
                    self._call_ui(self._append_output, str(line).rstrip("\r\n"))
            except Exception:
                pass
        rc: Any = None
        try:
            rc = proc.wait()
        except Exception:
            try:
                rc = proc.poll()
            except Exception:
                rc = -1
        self._call_ui(self._on_bench_finished, rc, proc)

    def _on_bench_finished(self, rc: Any, proc: Any = None) -> None:
        if proc is not None and self._proc is not None and proc is not self._proc:
            return
        self._bench_running = False
        self._proc = None
        self._append_output(f"Benchmark exited with code {rc}")
        self._set_guard_status(f"Benchmark exited with code {rc}. Ready for another run (GPU idle check runs again).")
        self._set_run_enabled(True)

    def _terminate_proc(self) -> None:
        proc = self._proc
        if proc is None or self._proc_terminated:
            return
        self._proc_terminated = True
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def stop_benchmark(self) -> None:
        if not self._bench_running and self._proc is None:
            self._set_guard_status("No benchmark process is currently running.")
            return
        self._set_guard_status("Stopping benchmark process...")
        self._append_output("Stop requested: terminating basalt-bench process tree.")
        self._terminate_proc()

    def open_external_terminal(self) -> None:
        if self._bench_running or self._guard_checking:
            self._notify("Benchmark is running or idle check in progress.")
            return
        cmd = self._build_from_inputs()
        if cmd is None:
            return
        self._guard_checking = True
        self._set_guard_status("Checking GPU/model idle state before opening external terminal...")
        self._spawn_guard_thread("external", cmd)

    def request_close(self) -> None:
        if self._bench_running and self._proc is not None:
            if self._close_dialog_open:
                return
            self._close_dialog_open = True

            def _done(ok: bool | None) -> None:
                self._close_dialog_open = False
                if ok:
                    self._terminate_proc()
                    self.dismiss(None)

            try:
                self.app.push_screen(
                    ConfirmModal(
                        "Benchmark still running",
                        "basalt-bench is still running. Stop it (and its engine) and close this dialog?",
                        confirm_label="Stop & close",
                        cancel_label="Keep running",
                        danger=True,
                    ),
                    _done,
                )
            except Exception:
                self._close_dialog_open = False
                self._terminate_proc()
                self.dismiss(None)
            return
        self.dismiss(None)

    def action_request_close(self) -> None:
        self.request_close()

    def on_unmount(self) -> None:
        self._unmounted = True
        self._terminate_proc()
