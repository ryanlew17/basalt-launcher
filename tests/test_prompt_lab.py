from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from textual.widgets import Button, Input, RichLog, Select, Static, TextArea

from basalt_launcher import prompt_lab
from basalt_launcher.api import BasaltClient
from basalt_launcher.prompt_lab import BenchmarkModal, PromptLabModal, build_bench_command, stream_chat_completion
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.types import ApiError


async def settle(pilot: Any, predicate: Any, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause(0.05)
        if predicate():
            return True
    return bool(predicate())


def _sse_lines(*payloads: str) -> bytes:
    out = [": heartbeat comment", ""]
    for p in payloads:
        out.extend([f"event: chat", f"data: {p}", ""])
    out.extend(["data: [DONE]", ""])
    return "\n".join(out).encode("utf-8")


def test_stream_chat_completion_parses_sse_and_sends_headers() -> None:
    seen: list[httpx.Request] = []
    body_bytes = _sse_lines(
        json.dumps({"choices": [{"delta": {"reasoning_content": "Think [1] "}}]}),
        json.dumps({"choices": [{"delta": {"reasoning": "and more "}}]}),
        json.dumps({"choices": [{"delta": {"content": "Hello "}}]}),
        json.dumps({"choices": [{"delta": {"content": "[world]"}, "finish_reason": None}]}, separators=(",", ":")),
        json.dumps({"choices": [], "usage": {"completion_tokens": 12}}),
    )
    # Append one post-DONE chunk to verify [DONE] terminates iteration immediately.
    raw_sse = body_bytes + b'data: {"choices": [{"delta": {"content": "AFTER_DONE"}}]}\n\n'

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=raw_sse, headers={"content-type": "text/event-stream"})

    transport = httpx.MockTransport(handler)
    payload = {"model": "m1", "messages": [{"role": "user", "content": "hi"}], "session_id": "sess-123"}
    events = list(stream_chat_completion(
        "http://127.0.0.1:18991/",
        payload,
        api_key="secret-key",
        transport=transport,
        extra_headers={"x-client-request-id": "reqabc123456"},
    ))

    done_events = [e for e in events if e.get("done")]
    assert len(done_events) == 1
    assert events[-1] == {"done": True}
    content = "".join(e["content"] for e in events if not e.get("done"))
    reasoning = "".join(e["reasoning"] for e in events if not e.get("done"))
    assert content == "Hello [world]"
    assert reasoning == "Think [1] and more "
    assert all("AFTER_DONE" not in e.get("content", "") for e in events)

    assert len(seen) == 1
    req = seen[0]
    assert str(req.url) == "http://127.0.0.1:18991/v1/chat/completions"
    assert req.headers.get("x-client-request-id") == "reqabc123456"
    assert req.headers.get("authorization") == "Bearer secret-key"
    assert req.headers.get("content-type") == "application/json"
    assert req.headers.get("accept") == "text/event-stream"
    assert req.headers.get("host") == "127.0.0.1:18991"
    assert "origin" not in req.headers
    body = json.loads(req.content.decode("utf-8"))
    assert body["stream"] is True
    assert body["session_id"] == "sess-123"
    assert payload.get("stream") is None  # caller payload not mutated


def test_iter_chat_stream_accepts_basalt_client_instance() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=_sse_lines(json.dumps({"choices": [{"delta": {"content": "ok"}}]})))

    mock_transport = httpx.MockTransport(handler)
    client = BasaltClient(host="127.0.0.1", port=18992, api_key="k2", transport=mock_transport)
    events = list(prompt_lab.iter_chat_stream(client, {"model": "m", "messages": []}))
    assert events[-1] == {"done": True}
    assert "".join(e.get("content", "") for e in events if not e.get("done")) == "ok"
    assert seen[0].headers.get("authorization") == "Bearer k2"
    client.close()


def test_stream_chat_completion_stop_event_and_errors() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=_sse_lines(json.dumps({"choices": [{"delta": {"content": "x"}}]})))

    transport = httpx.MockTransport(handler)
    pre = threading.Event()
    pre.set()
    assert list(stream_chat_completion("http://127.0.0.1:18993", {"messages": []}, stop_event=pre, transport=transport)) == []
    assert calls == 0

    live_stop = threading.Event()
    yielded: list[dict[str, Any]] = []
    for ev in stream_chat_completion("http://127.0.0.1:18993", {"messages": []}, stop_event=live_stop, transport=transport):
        yielded.append(ev)
        live_stop.set()
    assert len(yielded) == 1
    assert yielded[0]["content"] == "x"

    def fail400(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "Invalid reasoning_effort", "type": "bad_request"}})

    with pytest.raises(ApiError) as ei:
        list(stream_chat_completion("http://127.0.0.1:18993", {"messages": []}, transport=httpx.MockTransport(fail400)))
    assert ei.value.status == 400
    assert "Invalid reasoning_effort" in str(ei.value)
    assert isinstance(ei.value.payload, dict)

    def fail_transport(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(ApiError) as ei2:
        list(stream_chat_completion("http://127.0.0.1:18993", {"messages": []}, transport=httpx.MockTransport(fail_transport)))
    assert ei2.value.status == 0
    assert str(ei2.value).startswith("Chat stream failed:")


def test_build_bench_command_presets(tmp_path: Path) -> None:
    root = tmp_path / "basalt"
    cfg = tmp_path / "serve.json"
    model_file = str(tmp_path / "model.basalt")
    cfg.write_text(json.dumps({"models": [{"model": model_file, "alias": "m"}]}), encoding="utf-8")
    bin_name = "basalt-bench.exe" if os.name == "nt" else "basalt-bench"
    expected_bin = str(root / "bin" / bin_name)
    abs_cfg = str(cfg.resolve())

    q = build_bench_command(root, cfg, "quick")
    assert q[0] == expected_bin
    assert q[q.index("--config") + 1] == abs_cfg
    assert q[q.index("-t") + 1] == "conv,prose"
    assert "-p" not in q
    assert "--community" not in q
    assert "--python" not in q

    s = build_bench_command(root, cfg, "standard")
    assert s[0] == expected_bin
    assert s[s.index("--config") + 1] == abs_cfg
    assert s[s.index("-p") + 1] == "16384"
    assert s[s.index("-t") + 1] == "conv,struct,prose"
    assert s.count("-p") == 1 and s.count("-t") == 1

    c = build_bench_command(root, cfg, "community")
    assert c[0] == expected_bin
    assert "--community" in c
    assert "-t" not in c and "-p" not in c
    assert c.count("--community") == 1
    assert model_file in c  # community refuses --config and needs --model

    cu = build_bench_command(root, cfg, "custom", custom_fixtures="conv,grammar", custom_prefill="32768", repeats=3)
    assert cu[cu.index("-t") + 1] == "conv,grammar"
    assert cu[cu.index("-p") + 1] == "32768"
    assert cu[cu.index("-r") + 1] == "3"
    assert cu.count("-t") == 1 and cu.count("-p") == 1 and cu.count("-r") == 1

    cu_blank = build_bench_command(root, cfg, "custom", custom_fixtures="", custom_prefill="")
    assert "-t" not in cu_blank and "-p" not in cu_blank and "-r" not in cu_blank


def _lab_models() -> list[dict[str, Any]]:
    return [
        {
            "id": "qwen4-35b",
            "status": {"value": "loaded"},
            "context_length": 131072,
            "reasoning": {"supported_efforts": ["none", "low", "high"], "default_effort": "high"},
        },
        {
            "id": "muse-alpha",
            "status": {"value": "unloaded"},
            "context_length": 262144,
            "reasoning": {"supported_efforts": ["medium", "high", "xhigh"], "default_effort": "high"},
        },
    ]


def _select_values(sel: Select) -> list[Any]:
    return [v for _, v in sel._options if v is not Select.NULL]


def test_prompt_lab_modal_stream_effort_validation_and_history(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    def fake_stream(base_url: str, payload: dict[str, Any], **kwargs: Any):
        captured.append((base_url, payload, kwargs))
        yield {"done": False, "content": "", "reasoning": "Thinking [step 1]...", "raw": {}}
        yield {"done": False, "content": "Final [answer]", "reasoning": "", "raw": {"usage": {"completion_tokens": 5}}}

    captured: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    monkeypatch.setattr(prompt_lab, "stream_chat_completion", fake_stream)

    async def run() -> None:
        ctx = FakeAppContext()
        ctx.current_client().models_data = _lab_models()
        ctx.api_key = None
        modal = PromptLabModal(root=ctx.root, client_factory=lambda: ctx.new_client(timeout=5), initial_model="muse-alpha")
        app = HostApp(Static("host"), context=ctx)
        try:
            async with app.run_test(size=(120, 32)) as pilot:
                pilot.app.push_screen(modal)
                assert await settle(pilot, lambda: len(modal._model_ids) == 2 and pilot.app.screen is modal)
                # initial_model is preferred
                assert str(modal.query_one("#pl-model", Select).value) == "muse-alpha"
                eff_sel = modal.query_one("#pl-effort", Select)
                assert "medium" in _select_values(eff_sel)
                assert "none" not in _select_values(eff_sel)

                # Switch to Qwen4 and verify effort options update dynamically
                msel = modal.query_one("#pl-model", Select)
                msel.value = "qwen4-35b"
                assert await settle(pilot, lambda: "none" in _select_values(eff_sel))
                assert "medium" not in _select_values(eff_sel)
                eff_sel.value = "none"
                assert modal.query_one("#pl-max-tokens", Input).value == "1024"

                # Invalid max_tokens rejected before starting worker
                mt = modal.query_one("#pl-max-tokens", Input)
                mt.value = "not-a-number"
                ta = modal.query_one("#pl-input", TextArea)
                ta.text = "First question [tag]"
                assert modal.send_message() is False
                assert modal.messages == []
                assert "max_tokens" in str(modal.query_one("#pl-status", Static).content)

                mt.value = "0"
                assert modal.send_message() is False
                assert modal.messages == []

                # Valid send streams reasoning + content
                mt.value = "512"
                assert modal.send_message() is True
                assert await settle(pilot, lambda: not modal._streaming and "Final [answer]" in modal.transcript_text)
                assert "You" in modal.transcript_text
                assert "First question [tag]" in modal.transcript_text
                assert "[Thinking]" in modal.transcript_text
                assert "Thinking [step 1]..." in modal.transcript_text
                assert "tok/s" in modal.transcript_text
                assert modal.messages == [
                    {"role": "user", "content": "First question [tag]"},
                    {"role": "assistant", "content": "Final [answer]"},
                ]
                assert len(captured) == 1
                base_url, payload, kwargs = captured[0]
                assert base_url.startswith("http://")
                assert payload["model"] == "qwen4-35b"
                assert payload["max_tokens"] == 512
                assert payload["reasoning_effort"] == "none"
                assert payload["session_id"] == modal.session_id
                req_header = kwargs["extra_headers"]["x-client-request-id"]
                assert req_header == modal.active_client_request_id and len(req_header) == 12

                # Default effort (blank) omits reasoning_effort from payload
                eff_sel.value = ""
                ta.text = "Second question"
                assert modal.send_message() is True
                assert await settle(pilot, lambda: len(captured) == 2 and not modal._streaming)
                assert "reasoning_effort" not in captured[1][1]

                # New chat resets history, transcript and session_id
                old_session = modal.session_id
                await pilot.click("#pl-new-chat")
                assert modal.messages == []
                assert modal.transcript_text == ""
                assert modal.session_id != old_session
                assert "New session started" in str(modal.query_one("#pl-status", Static).content)

                # Geometry at compact size
                log_r = modal.query_one("#pl-log", RichLog).region
                assert log_r.height >= 6
                for bid in ("#pl-send", "#pl-answer-now", "#pl-stop", "#pl-new-chat", "#pl-close"):
                    btn = modal.query_one(bid, Button)
                    r = btn.region
                    assert r.height >= 3 and r.width >= 8
                    assert str(btn.label)
                    assert r.y >= log_r.bottom
                    assert 0 <= r.y and r.y + r.height <= app.size.height

                await pilot.press("escape")
                assert await settle(pilot, lambda: pilot.app.screen is not modal)
        finally:
            ctx.close()

    asyncio.run(run())


def test_prompt_lab_answer_now_stop_and_escape_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    entered = threading.Event()
    release = threading.Event()
    captured: list[dict[str, Any]] = []

    def blocking_stream(base_url: str, payload: dict[str, Any], **kwargs: Any):
        captured.append(kwargs)
        stop_ev = kwargs.get("stop_event")
        yield {"done": False, "content": "Partial token ", "reasoning": "", "raw": {}}
        entered.set()
        while not release.is_set():
            if stop_ev is not None and stop_ev.is_set():
                return
            time.sleep(0.02)
        yield {"done": False, "content": "rest", "reasoning": "", "raw": {}}

    monkeypatch.setattr(prompt_lab, "stream_chat_completion", blocking_stream)

    async def run() -> None:
        ctx = FakeAppContext()
        ctx.current_client().models_data = _lab_models()
        modal = PromptLabModal(root=ctx.root, client_factory=lambda: ctx.new_client(timeout=5))
        app = HostApp(Static("host"), context=ctx)
        try:
            async with app.run_test(size=(140, 38)) as pilot:
                pilot.app.push_screen(modal)
                assert await settle(pilot, lambda: len(modal._model_ids) == 2 and pilot.app.screen is modal)
                modal.query_one("#pl-input", TextArea).text = "Please think carefully"
                await pilot.click("#pl-send")
                assert await settle(pilot, lambda: entered.is_set() and modal._streaming)
                assert modal.query_one("#pl-log", RichLog).region.height >= 6

                # Answer Now must pass our x-client-request-id, never a monitor id
                await pilot.click("#pl-answer-now")
                assert await settle(pilot, lambda: len(ctx.current_client().called("answer_now")) == 1)
                args, _kw = ctx.current_client().called("answer_now")[0]
                assert args[0] == modal.active_client_request_id
                assert args[0] == captured[0]["extra_headers"]["x-client-request-id"]
                assert args[0] != "req-001"

                # Stop sets stop_event and finishes stream cleanly
                ev_ref = modal._stream_stop
                await pilot.click("#pl-stop")
                assert ev_ref is not None and ev_ref.is_set()
                assert await settle(pilot, lambda: not modal._streaming)

                # Escape while a second stream runs stops the stream on unmount
                release.clear()
                entered.clear()
                modal.query_one("#pl-input", TextArea).text = "Another turn"
                modal.send_message()
                assert await settle(pilot, lambda: entered.is_set() and modal._streaming)
                ev2 = modal._stream_stop
                await pilot.press("escape")
                assert await settle(pilot, lambda: pilot.app.screen is not modal)
                assert ev2 is not None and ev2.is_set()
                release.set()
        finally:
            release.set()
            ctx.close()

    asyncio.run(run())


def _assert_modal_geometry(modal: Any, app: Any, log_id: str, btn_ids: list[str]) -> None:
    log = modal.query_one(log_id, RichLog)
    log_r = log.region
    assert log_r.height >= 6
    for bid in btn_ids:
        btn = modal.query_one(bid, Button)
        r = btn.region
        assert r.height >= 1 and r.width >= 8
        assert str(btn.label) and str(btn.label).isascii()
        assert 0 <= r.y and r.y + r.height <= app.size.height
        assert 0 <= r.x and r.x + r.width <= app.size.width
        assert r.y >= log_r.bottom


@pytest.mark.parametrize("size", [(120, 32), (120, 30), (140, 38)])
def test_prompt_lab_geometry_sizes(size: tuple[int, int], monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    monkeypatch.setattr(prompt_lab, "stream_chat_completion", lambda *a, **k: iter([{"done": True}]))

    async def run() -> None:
        ctx = FakeAppContext()
        modal = PromptLabModal(root=ctx.root, client_factory=lambda: ctx.new_client(timeout=5))
        app = HostApp(Static("host"), context=ctx)
        try:
            async with app.run_test(size=size) as pilot:
                pilot.app.push_screen(modal)
                assert await settle(pilot, lambda: pilot.app.screen is modal and modal.query_one("#pl-log").region.height > 0)
                await pilot.pause(0.05)
                _assert_modal_geometry(
                    modal,
                    app,
                    "#pl-log",
                    ["#pl-send", "#pl-answer-now", "#pl-stop", "#pl-new-chat", "#pl-close"],
                )
                msel = modal.query_one("#pl-model", Select)
                assert msel.region.width >= 20 and msel.region.height == 3
                assert modal.query_one("#pl-effort", Select).region.width >= 20
                assert modal.query_one("#pl-max-tokens", Input).region.width >= 10
        finally:
            ctx.close()

    asyncio.run(run())


class _FakeProc:
    def __init__(self, cmd: Any, **kwargs: Any) -> None:
        self.cmd = cmd
        self.kwargs = kwargs
        self.pid = 5150
        self.stdout = iter(["fixture decode conv 123 tok/s\n", "prefill result [16k] 4567 tok/s\n"])
        self.terminated = False
        self.killed = False
        self.block_wait = False
        self._gate = threading.Event()

    def poll(self) -> int | None:
        if self.block_wait and not self.terminated and not self.killed:
            return None
        return 0

    def wait(self, timeout: float | None = None) -> int:
        if self.block_wait and not self.terminated and not self.killed:
            self._gate.wait(timeout=timeout or 5.0)
        return 0

    def terminate(self) -> None:
        self.terminated = True
        self._gate.set()

    def kill(self) -> None:
        self.killed = True
        self._gate.set()


def test_benchmark_modal_guard_run_stop_and_geometry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import asyncio

    popen_calls: list[_FakeProc] = []

    def fake_popen(cmd: Any, **kwargs: Any) -> _FakeProc:
        proc = _FakeProc(cmd, **kwargs)
        popen_calls.append(proc)
        return proc

    monkeypatch.setattr(prompt_lab.subprocess, "Popen", fake_popen)
    status_state = {"loaded": False, "fail": False}

    def server_status() -> list[dict[str, Any]]:
        if status_state["fail"]:
            raise RuntimeError("probe timed out")
        return [{"port": 18080, "loaded": status_state["loaded"], "running": True}]

    async def run() -> None:
        ctx = FakeAppContext()
        modal = BenchmarkModal(root=tmp_path, config_path=tmp_path / "cfg.json", server_status_fn=server_status)
        app = HostApp(Static("host"), context=ctx)
        try:
            async with app.run_test(size=(120, 32)) as pilot:
                pilot.app.push_screen(modal)
                assert await settle(pilot, lambda: pilot.app.screen is modal)
                await pilot.pause(0.05)
                _assert_modal_geometry(modal, app, "#bm-log", ["#bm-run", "#bm-stop", "#bm-open-term", "#bm-close"])
                assert modal.query_one("#bm-preset", Select).region.width >= 30

                # 1. Model loaded on another port -> hard block, Popen never called
                status_state["loaded"] = True
                await pilot.click("#bm-run")
                assert await settle(pilot, lambda: modal._last_guard_blocked and not modal._guard_checking)
                assert popen_calls == []
                guard_txt = str(modal.query_one("#bm-guard-status", Static).content)
                assert "loaded" in guard_txt and "VRAM" in guard_txt
                assert "18080" in "\n".join(modal.output_lines)

                # 2. Status probe failure -> block safely
                modal._last_guard_blocked = False
                status_state["loaded"] = False
                status_state["fail"] = True
                modal.start_benchmark()
                assert await settle(pilot, lambda: modal._last_guard_blocked and not modal._guard_checking)
                assert popen_calls == []

                # 3. GPU idle -> spawns fake bench and streams output lines
                status_state["fail"] = False
                modal.query_one("#bm-preset", Select).value = "quick"
                modal.start_benchmark()
                assert await settle(pilot, lambda: any("Benchmark exited with code 0" in l for l in modal.output_lines))
                assert len(popen_calls) == 1
                proc = popen_calls[0]
                assert Path(proc.cmd[0]).name.startswith("basalt-bench")
                assert "--config" in proc.cmd and "-t" in proc.cmd
                assert "fixture decode conv 123 tok/s" in modal.output_lines
                assert "prefill result [16k] 4567 tok/s" in modal.output_lines
                assert modal.running is False

                # 4. Running process gets terminated via Stop button
                popen_calls.clear()

                def slow_popen(cmd: Any, **kwargs: Any) -> _FakeProc:
                    p = _FakeProc(cmd, **kwargs)
                    p.block_wait = True
                    popen_calls.append(p)
                    return p

                monkeypatch.setattr(prompt_lab.subprocess, "Popen", slow_popen)
                modal.start_benchmark()
                assert await settle(pilot, lambda: modal.running and len(popen_calls) == 1)
                assert popen_calls[0].terminated is False
                await pilot.click("#bm-stop")
                assert await settle(pilot, lambda: popen_calls[0].terminated)

                # 5. Running process gets terminated on modal close (confirm dialog) and unmount
                assert await settle(pilot, lambda: not modal.running)
                popen_calls.clear()
                modal.start_benchmark()
                assert await settle(pilot, lambda: modal.running and len(popen_calls) == 1)
                proc2 = popen_calls[0]
                await pilot.press("escape")
                assert await settle(pilot, lambda: pilot.app.screen is not modal and type(pilot.app.screen).__name__ == "ConfirmModal")
                await pilot.press("y")
                assert await settle(pilot, lambda: len(pilot.app.screen_stack) == 1)
                assert proc2.terminated is True
        finally:
            for p in popen_calls:
                p._gate.set()
            ctx.close()

    asyncio.run(run())


def test_benchmark_modal_unmount_terminates_without_confirm(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import asyncio

    procs: list[_FakeProc] = []

    def fake_popen(cmd: Any, **kwargs: Any) -> _FakeProc:
        p = _FakeProc(cmd, **kwargs)
        p.block_wait = True
        procs.append(p)
        return p

    monkeypatch.setattr(prompt_lab.subprocess, "Popen", fake_popen)

    async def run() -> None:
        ctx = FakeAppContext()
        modal = BenchmarkModal(
            root=tmp_path,
            config_path=tmp_path / "cfg.json",
            server_status_fn=lambda: [{"port": 19090, "loaded": False, "running": False}],
        )
        app = HostApp(Static("host"), context=ctx)
        try:
            async with app.run_test(size=(140, 38)) as pilot:
                pilot.app.push_screen(modal)
                assert await settle(pilot, lambda: pilot.app.screen is modal)
                _assert_modal_geometry(modal, app, "#bm-log", ["#bm-run", "#bm-stop", "#bm-open-term", "#bm-close"])
                modal.query_one("#bm-preset", Select).value = "community"
                modal.start_benchmark()
                assert await settle(pilot, lambda: len(procs) == 1 and modal.running)
                assert "--community" in procs[0].cmd
                # Dismiss directly (as app shutdown or external dismiss would): on_unmount stops proc
                modal.dismiss(None)
                assert await settle(pilot, lambda: pilot.app.screen is not modal)
                assert procs[0].terminated is True
        finally:
            ctx.close()

    asyncio.run(run())


def test_prompt_lab_keyboard_bindings(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    calls: list[dict[str, Any]] = []

    def fake_stream(base_url: str, payload: dict[str, Any], **kwargs: Any):
        calls.append(payload)
        yield {"done": False, "content": "ok", "reasoning": "", "raw": {}}
        yield {"done": True}

    monkeypatch.setattr(prompt_lab, "stream_chat_completion", fake_stream)

    async def run() -> None:
        ctx = FakeAppContext()
        ctx.current_client().models_data = _lab_models()
        modal = PromptLabModal(root=ctx.root, client_factory=lambda: ctx.new_client(timeout=5))
        app = HostApp(Static("host"), context=ctx)
        try:
            async with app.run_test(size=(120, 32)) as pilot:
                pilot.app.push_screen(modal)
                assert await settle(pilot, lambda: len(modal._model_ids) == 2 and pilot.app.screen is modal)
                ta = modal.query_one("#pl-input", TextArea)
                ta.focus()
                ta.text = "q"
                await pilot.pause(0.05)
                assert ta.text == "q"
                assert pilot.app.screen is modal
                await pilot.press("ctrl+enter")
                assert await settle(pilot, lambda: len(calls) == 1 and not modal.streaming)
                assert modal.messages[0]["content"] == "q"
        finally:
            ctx.close()

    asyncio.run(run())
