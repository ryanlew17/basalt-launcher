"""HTTP/SSE client for Basalt's server API. Implemented by Agent A3."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterable, Iterator
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from basalt_launcher.types import ApiError


class _SSEParser:
    """Incremental SSE line parser shared by sse_events and streaming methods."""

    def __init__(self) -> None:
        self.event_name = ""
        self.data_lines: list[str] = []

    def _dispatch(self) -> tuple[str, str] | None:
        if not self.data_lines:
            self.event_name = ""
            return None
        event = (self.event_name or "message", "\n".join(self.data_lines))
        self.event_name = ""
        self.data_lines = []
        return event

    def feed(self, line: str) -> tuple[str, str] | None:
        if line.endswith("\r"):
            line = line[:-1]
        if line == "":
            return self._dispatch()
        if line.startswith(":"):
            return None
        field, sep, value = line.partition(":")
        if not sep:
            value = ""
        elif value.startswith(" "):
            value = value[1:]
        if field == "event":
            self.event_name = value
        elif field == "data":
            self.data_lines.append(value)
        return None

    def flush(self) -> tuple[str, str] | None:
        return self._dispatch()


def _normalize_connect_host(host: str | None) -> str:
    value = str(host or "").strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    if value in ("0.0.0.0", "::", "*", ""):
        return "127.0.0.1"
    return value


def _bracket_ipv6(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _host_header(host: str, port: int) -> str:
    return f"{_bracket_ipv6(host)}:{port}"


def _error_message(data: Any, code: int) -> str:
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str) and err:
            return err
        message = data.get("message")
        if isinstance(message, str) and message:
            return message
    return f"HTTP {code}"


def _decode_response_body(response: httpx.Response) -> Any:
    if not response.content:
        return {}
    try:
        return response.json()
    except ValueError:
        return {"raw": response.text[:500]}


def sse_events(lines: Iterable[str]) -> Iterator[tuple[str, str]]:
    """Parse SSE lines into (event_name, data_text) tuples.

    Ignores lines starting with ':' (comments/heartbeats) and unknown fields. Concatenates
    multiple data: lines with '\n'. Dispatches on blank lines (default event name 'message'
    when no event field given). Flushes pending event at end of iterable if non-empty.
    Strips at most one leading space after field colon per SSE spec.
    """
    parser = _SSEParser()
    for line in lines:
        event = parser.feed(line)
        if event is not None:
            yield event
    event = parser.flush()
    if event is not None:
        yield event


class ReconnectBackoff:
    """Backoff sequence starting at 1.0s, doubling up to max_delay (default 10.0)."""

    def __init__(self, initial: float = 1.0, max_delay: float = 10.0) -> None:
        self.initial = initial
        self.max_delay = max_delay
        self.current = initial

    def next_delay(self) -> float:
        delay = self.current
        self.current = min(self.current * 2, self.max_delay)
        return delay

    def reset(self) -> None:
        self.current = self.initial


class BasaltClient:
    """Client for one Basalt server.

    Conventions:
    - request_json returns (http_status, parsed_json_or_dict) for any HTTP response;
      non-JSON bodies become {"raw": text[:500]} and empty bodies become {}.
      It raises ApiError(status=0) only on transport/connection/timeout errors.
    - High-level getters/actions return parsed payload on 2xx (health also accepts 503
      JSON carrying service == "basalt" or status in ("loading", "starting")), and raise
      ApiError(message, status=code, payload=data) on non-2xx or ApiError(0) on transport failure.
      Error message includes server error.message text when present.
    - Headers:
      * always Accept: application/json; Authorization: Bearer <api_key> when api_key set.
      * for POST: Content-Type: application/json, explicit Host header "<connect_host>:<target_port>",
        Origin "http://<connect_host>:<target_port>" (same netloc as Host), Sec-Fetch-Site: same-origin.
      This passes Basalt's _own_page, own_page, and _foreign_page checks for loopback clients.
    - transport parameter is forwarded to httpx.Client for MockTransport tests. When a
      custom transport is supplied, SSE methods must ALSO use a client built with that transport.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8080,
        web_port: int | None = None,
        web_host: str | None = None,
        api_key: str | None = None,
        timeout: float = 1.5,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.connect_host = _normalize_connect_host(host)
        self.connect_web_host = (
            _normalize_connect_host(web_host) if web_host is not None else self.connect_host
        )
        self.web_host = self.connect_web_host
        self.web_port = web_port or port
        self.api_key = api_key or None
        self.timeout = timeout
        self._transport = transport
        self.base_url = f"http://{_bracket_ipv6(self.connect_host)}:{self.port}"
        self.web_base_url = (
            f"http://{_bracket_ipv6(self.connect_web_host)}:{self.web_port}"
        )
        self._lock = threading.RLock()
        self._closed = False
        self._client = httpx.Client(
            transport=transport,
            timeout=timeout,
            trust_env=False,
        )

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._client.close()

    def _headers_for(
        self,
        port: int | None = None,
        sse: bool = False,
        method: str = "GET",
        host: str | None = None,
    ) -> dict[str, str]:
        target_host = host if host is not None else self.connect_host
        target_port = port if port is not None else self.port
        headers = {"Accept": "text/event-stream" if sse else "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if not sse and method.upper() != "GET":
            host_header = _host_header(target_host, target_port)
            headers["Content-Type"] = "application/json"
            headers["Host"] = host_header
            headers["Origin"] = f"http://{host_header}"
            headers["Sec-Fetch-Site"] = "same-origin"
        return headers

    def request_json(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        timeout: float | None = None,
        on_web_port: bool = False,
    ) -> tuple[int, Any]:
        method_upper = method.upper()
        base_url = self.web_base_url if on_web_port else self.base_url
        if path.startswith("http://") or path.startswith("https://"):
            url = path
        else:
            url = base_url + (path if path.startswith("/") else f"/{path}")
        target_host = self.connect_web_host if on_web_port else self.connect_host
        target_port = self.web_port if on_web_port else self.port
        headers = self._headers_for(target_port, method=method_upper, host=target_host)
        if method_upper == "GET":
            payload: dict[str, Any] | None = None
        elif body is not None:
            payload = body
        elif method_upper == "POST":
            payload = {}
        else:
            payload = None
        try:
            response = self._client.request(
                method_upper,
                url,
                json=payload,
                headers=headers,
                timeout=timeout if timeout is not None else self.timeout,
            )
        except httpx.HTTPError as exc:
            raise ApiError(f"Cannot reach Basalt at {base_url}: {exc}", status=0) from exc
        return response.status_code, _decode_response_body(response)

    def _call_json(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        timeout: float | None = None,
        on_web_port: bool = False,
        allow_statuses: Iterable[int] = (),
    ) -> Any:
        code, data = self.request_json(
            method,
            path,
            body=body,
            timeout=timeout,
            on_web_port=on_web_port,
        )
        allowed = {int(s) for s in allow_statuses}
        if 200 <= code < 300 or code in allowed:
            return data
        raise ApiError(
            f"{path}: {_error_message(data, code)}",
            status=code,
            payload=data,
        )

    def health(self, timeout: float | None = None) -> dict[str, Any]:
        code, data = self.request_json("GET", "/health", timeout=timeout)
        if 200 <= code < 300 and isinstance(data, dict):
            return data
        if code == 503 and isinstance(data, dict) and (
            data.get("service") == "basalt"
            or data.get("status") in ("loading", "starting")
        ):
            return data
        raise ApiError(
            f"/health: {_error_message(data, code)}",
            status=code,
            payload=data,
        )

    def status(self, timeout: float | None = None) -> dict[str, Any]:
        return self._call_json("GET", "/status", timeout=timeout)

    def v1_status(self, timeout: float | None = None) -> dict[str, Any]:
        return self._call_json("GET", "/v1/status", timeout=timeout)

    def models(self, timeout: float | None = None) -> list[dict[str, Any]]:
        """GET /v1/models -> list from "data" (or "models" fallback)."""
        data = self._call_json("GET", "/v1/models", timeout=timeout)
        if isinstance(data, dict):
            items = data.get("data")
            if isinstance(items, list):
                return items
            items = data.get("models")
            if isinstance(items, list):
                return items
        return []

    def props(self, timeout: float | None = None) -> dict[str, Any]:
        return self._call_json("GET", "/props", timeout=timeout)

    def slots(self, timeout: float | None = None) -> list[Any]:
        data = self._call_json("GET", "/slots", timeout=timeout)
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("slots"), list):
            return data["slots"]
        return []

    def metrics(self, model: str | None = None, timeout: float | None = None) -> dict[str, Any]:
        path = "/metrics" if model is None else f"/metrics?model={quote(model, safe='')}"
        return self._call_json("GET", path, timeout=timeout)

    def monitor(self, request_id: str | None = None, timeout: float | None = None) -> dict[str, Any]:
        path = (
            "/api/monitor"
            if request_id is None
            else f"/api/monitor?id={quote(request_id, safe='')}"
        )
        return self._call_json("GET", path, timeout=timeout)

    def logs(self, after: int | None = None, limit: int = 300, timeout: float | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if after is not None:
            params["after"] = after
        params["limit"] = int(limit)
        return self._call_json("GET", f"/api/logs?{urlencode(params)}", timeout=timeout)

    def config_read(self, revision: str | None = None, timeout: float | None = None) -> dict[str, Any]:
        body = {} if revision is None else {"revision": revision}
        return self._call_json("POST", "/api/config/read", body=body, timeout=timeout)

    def config_check(self, text: str) -> dict[str, Any]:
        return self._call_json(
            "POST",
            "/api/config/check",
            body={"text": text},
            timeout=max(self.timeout, 15.0),
        )

    def load_model(self, model: str | None = None, timeout: float = 300.0) -> dict[str, Any]:
        body = {"model": model} if model is not None else {}
        return self._call_json("POST", "/v1/load", body=body, timeout=timeout)

    def unload_model(self, model: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
        body = {"model": model} if model is not None else {}
        return self._call_json("POST", "/v1/unload", body=body, timeout=timeout)

    def sleep(self, model: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
        body = {"model": model} if model else {}
        return self._call_json("POST", "/sleep", body=body, timeout=timeout)

    def wake(self, model: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
        body = {"model": model} if model else {}
        return self._call_json("POST", "/wake", body=body, timeout=timeout)

    def pause(self, unload: bool = False) -> dict[str, Any]:
        return self._call_json("POST", "/pause", body={"unload": bool(unload)})

    def resume(self) -> dict[str, Any]:
        return self._call_json("POST", "/wake", body={})

    def clear_cache(self, timeout: float = 15.0) -> dict[str, Any]:
        return self._call_json("POST", "/v1/cache/clear", body={}, timeout=timeout)

    def set_vram_reserve(self, reserve_mib: int | None) -> dict[str, Any]:
        return self._call_json("POST", "/v1/vram", body={"reserve_mib": reserve_mib})

    def trace(self) -> dict[str, Any]:
        return self._call_json("POST", "/v1/trace", body={}, timeout=15.0)

    def answer_now(self, request_id: str | None = None, session_id: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if request_id is not None:
            body["request_id"] = request_id
        if session_id is not None:
            body["session_id"] = session_id
        return self._call_json("POST", "/v1/answer_now", body=body)

    def clear_monitor(self) -> dict[str, Any]:
        return self._call_json(
            "POST",
            "/api/monitor/clear",
            body={},
            timeout=max(self.timeout, 5.0),
        )

    def config_save(self, text: str, revision: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"text": text}
        if revision is not None:
            body["revision"] = revision
        return self._call_json("POST", "/api/config/save", body=body)

    def _iter_sse_events(
        self,
        response: httpx.Response,
        stop_event: threading.Event | None,
    ) -> Iterator[tuple[str, str]]:
        parser = _SSEParser()
        for line in response.iter_lines():
            if stop_event is not None and stop_event.is_set():
                return
            event = parser.feed(line)
            if event is not None:
                yield event
        if stop_event is None or not stop_event.is_set():
            event = parser.flush()
            if event is not None:
                yield event

    def _stream_sse(
        self,
        path: str,
        event_type: str,
        stop_event: threading.Event | None,
        read_timeout: float,
    ) -> Iterator[dict[str, Any]]:
        if stop_event is not None and stop_event.is_set():
            return
        url = self.base_url + path
        timeout = httpx.Timeout(timeout=read_timeout, connect=5.0)
        headers = self._headers_for(self.port, sse=True)
        try:
            with httpx.Client(
                transport=self._transport,
                timeout=timeout,
                trust_env=False,
            ) as client:
                with client.stream("GET", url, headers=headers) as response:
                    if response.status_code != 200:
                        response.read()
                        payload = _decode_response_body(response)
                        raise ApiError(
                            f"{path}: {_error_message(payload, response.status_code)}",
                            status=response.status_code,
                            payload=payload,
                        )
                    for event_name, data_text in self._iter_sse_events(response, stop_event):
                        if stop_event is not None and stop_event.is_set():
                            return
                        if event_name != event_type or not data_text:
                            continue
                        try:
                            parsed = json.loads(data_text)
                        except ValueError:
                            continue
                        if isinstance(parsed, dict):
                            yield parsed
        except httpx.HTTPError as exc:
            raise ApiError(f"Cannot reach Basalt at {self.base_url}: {exc}", status=0) from exc

    def iter_state_stream(
        self,
        stop_event: threading.Event | None = None,
        read_timeout: float = 20.0,
    ) -> Iterator[dict[str, Any]]:
        """SSE GET /api/state/stream: yield parsed data dicts for event == "state".

        On transport failure raises ApiError(status=0); callers should retry with
        ReconnectBackoff when stop_event is not set.
        """
        return self._stream_sse("/api/state/stream", "state", stop_event, read_timeout)

    def iter_log_stream(
        self,
        after: int | None = None,
        limit: int = 300,
        stop_event: threading.Event | None = None,
        read_timeout: float = 20.0,
    ) -> Iterator[dict[str, Any]]:
        """SSE GET /api/logs/stream?after=&limit=: yield parsed data dicts for event == "logs".

        On transport failure raises ApiError(status=0); callers should retry with
        ReconnectBackoff when stop_event is not set.
        """
        params: dict[str, Any] = {}
        if after is not None:
            params["after"] = after
        params["limit"] = int(limit)
        path = f"/api/logs/stream?{urlencode(params)}"
        return self._stream_sse(path, "logs", stop_event, read_timeout)
