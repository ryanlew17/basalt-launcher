"""HTTP/SSE client for Basalt's server API. Implemented by Agent A3."""

from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator
from typing import Any

import httpx

from basalt_launcher.types import ApiError


def sse_events(lines: Iterable[str]) -> Iterator[tuple[str, str]]:
    """Parse SSE lines into (event_name, data_text) tuples.

    Ignores lines starting with ':' (comments/heartbeats) and unknown fields. Concatenates
    multiple data: lines with '\n'. Dispatches on blank lines (default event name 'message'
    when no event field given). Flushes pending event at end of iterable if non-empty.
    Strips at most one leading space after field colon per SSE spec.
    """
    raise NotImplementedError


class ReconnectBackoff:
    """Backoff sequence starting at 1.0s, doubling up to max_delay (default 10.0)."""

    def __init__(self, initial: float = 1.0, max_delay: float = 10.0) -> None:
        self.initial = initial
        self.max_delay = max_delay
        self.current = initial

    def next_delay(self) -> float:
        raise NotImplementedError

    def reset(self) -> None:
        self.current = self.initial


class BasaltClient:
    """Client for one Basalt server.

    Conventions:
    - request_json returns (http_status, parsed_json_or_text) for any HTTP response;
      raises ApiError(status=0) only on transport/connection/timeout errors.
    - High-level getters/actions return parsed payload on 2xx (health also accepts 503
      JSON carrying service == "basalt" or status in ("loading", "starting")), and raise
      ApiError(message, status=code, payload=data) on non-2xx or ApiError(0) on transport failure.
      Error message should include server error.message text when present.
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

    def close(self) -> None:
        raise NotImplementedError

    def request_json(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        timeout: float | None = None,
        on_web_port: bool = False,
    ) -> tuple[int, Any]:
        raise NotImplementedError

    def health(self) -> dict[str, Any]:
        raise NotImplementedError

    def status(self) -> dict[str, Any]:
        raise NotImplementedError

    def v1_status(self) -> dict[str, Any]:
        raise NotImplementedError

    def models(self) -> list[dict[str, Any]]:
        """GET /v1/models -> list from "data" (or "models" fallback)."""
        raise NotImplementedError

    def props(self) -> dict[str, Any]:
        raise NotImplementedError

    def slots(self) -> list[Any]:
        raise NotImplementedError

    def metrics(self, model: str | None = None) -> dict[str, Any]:
        raise NotImplementedError

    def monitor(self, request_id: str | None = None) -> dict[str, Any]:
        raise NotImplementedError

    def logs(self, after: int | None = None, limit: int = 300) -> dict[str, Any]:
        raise NotImplementedError

    def config_read(self, revision: str | None = None) -> dict[str, Any]:
        raise NotImplementedError

    def config_check(self, text: str) -> dict[str, Any]:
        raise NotImplementedError

    def load_model(self, model: str | None = None, timeout: float = 300.0) -> dict[str, Any]:
        raise NotImplementedError

    def unload_model(self, model: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
        raise NotImplementedError

    def sleep(self, model: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
        raise NotImplementedError

    def wake(self, model: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
        raise NotImplementedError

    def pause(self, unload: bool = False) -> dict[str, Any]:
        raise NotImplementedError

    def resume(self) -> dict[str, Any]:
        raise NotImplementedError

    def clear_cache(self, timeout: float = 15.0) -> dict[str, Any]:
        raise NotImplementedError

    def set_vram_reserve(self, reserve_mib: int | None) -> dict[str, Any]:
        raise NotImplementedError

    def trace(self) -> dict[str, Any]:
        raise NotImplementedError

    def answer_now(self, request_id: str | None = None, session_id: str | None = None) -> dict[str, Any]:
        raise NotImplementedError

    def clear_monitor(self) -> dict[str, Any]:
        raise NotImplementedError

    def config_save(self, text: str, revision: str | None = None) -> dict[str, Any]:
        raise NotImplementedError

    def iter_state_stream(
        self,
        stop_event: threading.Event | None = None,
        read_timeout: float = 20.0,
    ) -> Iterator[dict[str, Any]]:
        """SSE GET /api/state/stream: yield parsed data dicts for event == "state"."""
        raise NotImplementedError

    def iter_log_stream(
        self,
        after: int | None = None,
        limit: int = 300,
        stop_event: threading.Event | None = None,
        read_timeout: float = 20.0,
    ) -> Iterator[dict[str, Any]]:
        """SSE GET /api/logs/stream?after=&limit=: yield parsed data dicts for event == "logs"."""
        raise NotImplementedError
