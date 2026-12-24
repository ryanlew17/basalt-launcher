from __future__ import annotations

import threading
import time
from pathlib import Path

from basalt_launcher.api import BasaltClient
from basalt_launcher.process import InstanceSupervisor
from basalt_launcher.types import ApiError


def test_shared_client_never_closed_by_timeout_changes_or_private_clients(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    sup = InstanceSupervisor(root=tmp_path, data_dir=data_dir)
    try:
        inst = sup.get_instance(None)
        inst.info.port = 18099

        shared1 = sup.client_for(inst.info.instance_id, timeout=0.8)
        shared2 = sup.client_for(inst.info.instance_id, timeout=15.0)
        assert shared1 is shared2, "Shared client must be cached by connection identity, not timeout"

        # Simulate in-flight usage check on the underlying httpx client handle
        handle = shared1._client  # httpx.Client inside BasaltClient
        errors: list[str] = []
        stop = threading.Event()

        def poller() -> None:
            while not stop.is_set():
                try:
                    if handle.is_closed:
                        errors.append("shared httpx client was closed during polling")
                        return
                    shared1.request_json("GET", "/health", timeout=0.2)
                except ApiError:
                    pass
                except Exception as exc:
                    # Closed-client errors on httpx surface as RuntimeError or HTTPError
                    errors.append(f"poller unexpected error: {type(exc).__name__}: {exc}")
                    return
                time.sleep(0.002)

        def patch_request_json(client: BasaltClient):
            orig = client.request_json

            def checked(method, path, **kwargs):
                if client._client.is_closed:
                    raise RuntimeError("used closed httpx client")
                return 200, {"service": "basalt", "status": "ok"}

            client.request_json = checked  # type: ignore[method-assign]
            return orig

        patch_request_json(shared1)
        threads = [threading.Thread(target=poller, daemon=True) for _ in range(4)]
        for t in threads:
            t.start()

        try:
            for i in range(40):
                private = sup.new_client(inst.info.instance_id, timeout=15.0 + i)
                private.request_json = (lambda p: lambda method, path, **kw: (200, {"service": "basalt"}))(private)  # type: ignore[method-assign]
                private.load_model("m", timeout=10)
                private.close()
                assert private._client.is_closed
                assert not handle.is_closed, "closing private client closed the shared client"
                time.sleep(0.002)
        finally:
            stop.set()
            for t in threads:
                t.join(timeout=2)

        assert not errors, f"Concurrency errors occurred: {errors[:3]}"
        assert not handle.is_closed
    finally:
        sup.close()
