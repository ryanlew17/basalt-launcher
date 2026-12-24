from __future__ import annotations

import json
import threading
from typing import Any

import httpx
import pytest

from basalt_launcher.api import BasaltClient, ReconnectBackoff, sse_events
from basalt_launcher.types import ApiError


def _json_response(status: int, payload: Any) -> httpx.Response:
    return httpx.Response(
        status,
        headers={"content-type": "application/json"},
        json=payload,
    )


def _make_client(handler, **kwargs) -> BasaltClient:
    transport = httpx.MockTransport(handler)
    client = BasaltClient(transport=transport, **kwargs)
    return client


def test_post_headers_match_same_origin_and_auth() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _json_response(200, {"status": "ok"})

    client = _make_client(handler, api_key="secret")
    try:
        client.config_save("server:\n  port: 8080", revision="abc.1")
        client.pause(unload=False)
        client.load_model("model-x")
    finally:
        client.close()

    assert [r.url.path for r in requests] == [
        "/api/config/save",
        "/pause",
        "/v1/load",
    ]
    for request in requests:
        host = request.headers["host"]
        assert request.headers["origin"] == f"http://{host}"
        assert request.headers["sec-fetch-site"] == "same-origin"
        assert request.headers["content-type"].startswith("application/json")
        assert request.headers["authorization"] == "Bearer secret"
        assert request.headers["accept"] == "application/json"
        assert request.url.netloc.decode() == host

    assert json.loads(requests[0].content) == {
        "text": "server:\n  port: 8080",
        "revision": "abc.1",
    }
    assert json.loads(requests[1].content) == {"unload": False}
    assert json.loads(requests[2].content) == {"model": "model-x"}


def test_host_normalization_and_ipv6_brackets() -> None:
    for wildcard in ("0.0.0.0", "::", "*", ""):
        client = BasaltClient(host=wildcard, port=8080)
        assert client.connect_host == "127.0.0.1"
        assert client.base_url == "http://127.0.0.1:8080"
        client.close()

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _json_response(200, {})

    client = _make_client(handler, host="[::1]", port=9000, api_key="")
    assert client.connect_host == "::1"
    assert client.base_url == "http://[::1]:9000"
    assert client.web_base_url == "http://[::1]:9000"
    try:
        client.pause(unload=True)
    finally:
        client.close()
    assert seen[0].headers["host"] == "[::1]:9000"
    assert seen[0].headers["origin"] == "http://[::1]:9000"
    assert "authorization" not in seen[0].headers


def test_on_web_port_and_relative_path() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _json_response(200, {"ok": True})

    client = _make_client(handler, host="0.0.0.0", port=8001, web_port=9001, web_host="*")
    assert client.connect_web_host == "127.0.0.1"
    assert client.web_base_url == "http://127.0.0.1:9001"
    try:
        code, data = client.request_json("POST", "pause", on_web_port=True)
    finally:
        client.close()
    assert (code, data) == (200, {"ok": True})
    assert seen[0].url.port == 9001
    assert seen[0].headers["host"] == "127.0.0.1:9001"
    assert seen[0].headers["origin"] == "http://127.0.0.1:9001"


def test_request_json_error_statuses_non_json_and_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/conflict":
            return _json_response(409, {"error": {"message": "busy"}})
        if request.url.path == "/fail":
            return httpx.Response(500, text="plain failure body")
        if request.url.path == "/empty":
            assert request.content == b""
            return httpx.Response(204, content=b"")
        return httpx.Response(200, content=b"")

    client = _make_client(handler)
    try:
        code, data = client.request_json("GET", "/conflict")
        assert code == 409
        assert data["error"]["message"] == "busy"

        code, data = client.request_json("POST", "/fail")
        assert code == 500
        assert data == {"raw": "plain failure body"}

        code, data = client.request_json("GET", "/empty")
        assert (code, data) == (204, {})

        code, data = client.request_json("POST", "/ok")
        assert (code, data) == (200, {})
    finally:
        client.close()


def test_request_json_connect_error_raises_status_zero() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    client = _make_client(handler)
    try:
        with pytest.raises(ApiError) as exc_info:
            client.request_json("GET", "/health")
        assert exc_info.value.status == 0
        assert "boom" in str(exc_info.value)
        assert "Cannot reach Basalt" in str(exc_info.value)
    finally:
        client.close()


def test_models_extraction_and_fallbacks() -> None:
    payloads = [
        {"object": "list", "data": [{"id": "a"}], "models": [{"id": "other"}]},
        {"models": [{"id": "b"}]},
        {"data": "not-a-list"},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(200, payloads.pop(0))

    client = _make_client(handler)
    try:
        assert client.models() == [{"id": "a"}]
        assert client.models() == [{"id": "b"}]
        assert client.models() == []
    finally:
        client.close()


def test_control_bodies_and_timeouts() -> None:
    seen: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        seen.append((request.url.path, body, dict(request.extensions)))
        return _json_response(200, {"status": "ok"})

    client = _make_client(handler)
    try:
        client.load_model()
        client.load_model("x", timeout=42.0)
        client.unload_model()
        client.unload_model("x")
        client.sleep()
        client.sleep("x")
        client.wake()
        client.wake("x")
        client.pause(unload=True)
        client.resume()
        client.clear_cache()
        client.set_vram_reserve(1024)
        client.set_vram_reserve(None)
        client.trace()
        client.clear_monitor()
        client.config_read()
        client.config_read(revision="rev.1")
        client.config_check("a: b")
        client.config_save("text body")
    finally:
        client.close()

    expected = [
        ("/v1/load", {}),
        ("/v1/load", {"model": "x"}),
        ("/v1/unload", {}),
        ("/v1/unload", {"model": "x"}),
        ("/sleep", {}),
        ("/sleep", {"model": "x"}),
        ("/wake", {}),
        ("/wake", {"model": "x"}),
        ("/pause", {"unload": True}),
        ("/wake", {}),
        ("/v1/cache/clear", {}),
        ("/v1/vram", {"reserve_mib": 1024}),
        ("/v1/vram", {"reserve_mib": None}),
        ("/v1/trace", {}),
        ("/api/monitor/clear", {}),
        ("/api/config/read", {}),
        ("/api/config/read", {"revision": "rev.1"}),
        ("/api/config/check", {"text": "a: b"}),
        ("/api/config/save", {"text": "text body"}),
    ]
    assert [(path, body) for path, body, _ in seen] == expected
    timeout_ext = seen[1][2]["timeout"]
    assert timeout_ext["read"] == 42.0
    check_timeout = seen[-2][2]["timeout"]
    assert check_timeout["read"] >= 15.0


def test_high_level_error_message_and_status_preserved() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(409, {"error": {"message": "a request is running"}})

    client = _make_client(handler)
    try:
        with pytest.raises(ApiError) as exc_info:
            client.load_model("busy-model")
        err = exc_info.value
        assert err.status == 409
        assert "a request is running" in str(err)
        assert err.payload == {"error": {"message": "a request is running"}}
    finally:
        client.close()


def test_health_loading_503_and_foreign_503() -> None:
    responses = [
        (503, {"service": "basalt", "status": "loading", "percent": 40}),
        (503, {"service": "basalt", "status": "starting"}),
        (200, {"status": "ok", "service": "basalt"}),
        (503, {"error": {"message": "proxy unavailable"}}),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        status, payload = responses.pop(0)
        return _json_response(status, payload)

    client = _make_client(handler)
    try:
        assert client.health()["status"] == "loading"
        assert client.health()["status"] == "starting"
        assert client.health()["status"] == "ok"
        with pytest.raises(ApiError) as exc_info:
            client.health()
        assert exc_info.value.status == 503
        assert "proxy unavailable" in str(exc_info.value)
    finally:
        client.close()


def test_answer_now_payloads_and_400() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if not body:
            return _json_response(400, {"error": {"message": "send request_id or session_id"}})
        return _json_response(200, {"status": "done"})

    client = _make_client(handler)
    try:
        client.answer_now(session_id="sess-1")
        client.answer_now(request_id="req-1")
        client.answer_now(request_id="req-1", session_id="sess-1")
        with pytest.raises(ApiError) as exc_info:
            client.answer_now()
        assert exc_info.value.status == 400
        assert "send request_id or session_id" in str(exc_info.value)
    finally:
        client.close()

    assert bodies == [
        {"session_id": "sess-1"},
        {"request_id": "req-1"},
        {"request_id": "req-1", "session_id": "sess-1"},
        {},
    ]


def test_metrics_monitor_and_logs_query_params() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/slots":
            return _json_response(200, {"slots": [{"id": 0}]})
        return _json_response(200, {})

    client = _make_client(handler)
    try:
        client.metrics(model="org/model v1")
        client.monitor(request_id="req/a b")
        client.logs(after=12, limit=50)
        client.logs()
        assert client.slots() == [{"id": 0}]
    finally:
        client.close()

    assert seen[0].url.path == "/metrics"
    assert seen[0].url.params["model"] == "org/model v1"
    assert seen[1].url.params["id"] == "req/a b"
    assert seen[2].url.params["after"] == "12"
    assert seen[2].url.params["limit"] == "50"
    assert "after" not in seen[3].url.params
    assert seen[3].url.params["limit"] == "300"


def test_slots_plain_list() -> None:
    client = _make_client(lambda request: _json_response(200, [{"id": 1}]))
    try:
        assert client.slots() == [{"id": 1}]
    finally:
        client.close()


def test_close_is_idempotent() -> None:
    client = _make_client(lambda request: _json_response(200, {}))
    client.close()
    client.close()


def test_sse_events_parsing_rules() -> None:
    lines = [
        ": heartbeat\r",
        "retry: 1000",
        "",
        "event: state",
        "data: first",
        "data:second",
        "data:  spaced",
        "unknown: field",
        "",
        "data: default-name",
        "",
        ": comment between frames",
        "event: logs\r",
        "data: {\r",
        'data: "k": 1}\r',
        "\r",
        "event: tail",
        "data: last-no-blank-line",
    ]
    assert list(sse_events(lines)) == [
        ("state", "first\nsecond\n spaced"),
        ("message", "default-name"),
        ("logs", '{\n"k": 1}'),
        ("tail", "last-no-blank-line"),
    ]


def test_reconnect_backoff_sequence_and_reset() -> None:
    backoff = ReconnectBackoff(max_delay=10.0)
    assert [backoff.next_delay() for _ in range(6)] == [1, 2, 4, 8, 10, 10]
    backoff.reset()
    assert backoff.next_delay() == 1
    custom = ReconnectBackoff(initial=0.5, max_delay=2.0)
    assert [custom.next_delay() for _ in range(4)] == [0.5, 1.0, 2.0, 2.0]


def test_state_stream_yields_dicts_and_headers() -> None:
    captured: list[httpx.Request] = []
    body = (
        b": heartbeat\n\n"
        b"event: other\ndata: {\"skip\": true}\n\n"
        b"event: state\ndata: not-json\n\n"
        b"event: state\ndata: [1, 2]\n\n"
        b"event: state\ndata: {\"live\":{\"tok_s\":12.3}}\n\n"
        b": heartbeat\n\n"
        b"event: state\ndata: {\"live\":{\"tok_s\":15}}\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=body,
        )

    client = _make_client(handler, api_key="secret")
    try:
        items = list(client.iter_state_stream())
    finally:
        client.close()

    assert items == [{"live": {"tok_s": 12.3}}, {"live": {"tok_s": 15}}]
    assert captured[0].url.path == "/api/state/stream"
    assert captured[0].headers["accept"] == "text/event-stream"
    assert captured[0].headers["authorization"] == "Bearer secret"


def test_log_stream_payload_and_query() -> None:
    captured: list[httpx.Request] = []
    payload = {
        "lines": [{"id": 5, "t": 1.0, "src": "srv", "lvl": "info", "msg": "hello"}],
        "last": 5,
        "next": 6,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=f"event: logs\ndata: {json.dumps(payload)}\n\n".encode("ascii"),
        )

    client = _make_client(handler)
    try:
        items = list(client.iter_log_stream(after=4, limit=25))
    finally:
        client.close()

    assert items == [payload]
    assert items[0]["lines"][0]["msg"] == "hello"
    assert captured[0].url.path == "/api/logs/stream"
    assert captured[0].url.params["after"] == "4"
    assert captured[0].url.params["limit"] == "25"


def test_sse_non_200_and_transport_errors() -> None:
    def too_many(request: httpx.Request) -> httpx.Response:
        return _json_response(503, {"error": {"message": "Too many log streams (maximum 8)"}})

    client = _make_client(too_many)
    try:
        with pytest.raises(ApiError) as exc_info:
            list(client.iter_log_stream())
        assert exc_info.value.status == 503
        assert "Too many log streams" in str(exc_info.value)
    finally:
        client.close()

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("stream refused", request=request)

    client = _make_client(refused)
    try:
        with pytest.raises(ApiError) as exc_info:
            list(client.iter_state_stream())
        assert exc_info.value.status == 0
    finally:
        client.close()


class _ChunkStream(httpx.SyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks
        self.pulled = 0
        self.closed = False

    def __iter__(self):
        for chunk in self.chunks:
            self.pulled += 1
            yield chunk

    def close(self) -> None:
        self.closed = True


def test_stream_stop_event_pre_set_and_mid_stream_and_close() -> None:
    pre_set = threading.Event()
    pre_set.set()
    calls = 0

    def counting_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=b"event: state\ndata: {\"n\":1}\n\n")

    client = _make_client(counting_handler)
    try:
        assert list(client.iter_state_stream(stop_event=pre_set)) == []
        assert calls == 0
    finally:
        client.close()

    stream = _ChunkStream([
        b"event: state\ndata: {\"n\":1}\n\n",
        b"event: state\ndata: {\"n\":2}\n\n",
        b"event: state\ndata: {\"n\":3}\n\n",
    ])

    def stream_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=stream,
        )

    client = _make_client(stream_handler)
    stop = threading.Event()

    def consume() -> list[dict[str, Any]]:
        out = []
        for item in client.iter_state_stream(stop_event=stop):
            out.append(item)
            if len(out) == 1:
                stop.set()
        return out

    try:
        assert consume() == [{"n": 1}]
        assert stream.pulled < len(stream.chunks)
        assert stream.closed is True
    finally:
        client.close()

    stream2 = _ChunkStream([
        b"event: state\ndata: {\"a\":",
        b"1}\n\nevent: state\ndata: {\"b\":2}",
    ])

    def stream_handler2(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream2)

    client = _make_client(stream_handler2)
    try:
        gen = client.iter_state_stream()
        first = next(gen)
        assert first == {"a": 1}
        gen.close()
        assert stream2.closed is True
    finally:
        client.close()


def test_stream_read_drop_raises_status_zero() -> None:
    class _DroppingStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"event: state\ndata: {\"n\":1}\n\n"
            raise httpx.ReadError("peer closed")

        def close(self) -> None:
            pass

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_DroppingStream())

    client = _make_client(handler)
    try:
        gen = client.iter_state_stream()
        assert next(gen) == {"n": 1}
        with pytest.raises(ApiError) as exc_info:
            next(gen)
        assert exc_info.value.status == 0
    finally:
        client.close()
