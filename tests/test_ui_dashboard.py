from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from textual.widgets import Button, DataTable, Input, Sparkline, Static

from basalt_launcher.modals import ConfirmModal, FormModal
from basalt_launcher.screens.dashboard import DashboardView
from basalt_launcher.testing import FakeAppContext, FakeClient, HostApp
from basalt_launcher.types import ApiError
from basalt_launcher.widgets import GpuCard, StatCard, StatusBadge


def _text(widget: Static) -> str:
    content = widget.content
    return str(content.plain if hasattr(content, "plain") else content)


def _stat_value(view: DashboardView, card_id: str) -> str:
    return _text(view.query_one(f"#{card_id} .stat-value", Static))


def _stat_sub(view: DashboardView, card_id: str) -> str:
    return _text(view.query_one(f"#{card_id} .stat-sub", Static))


def _badge_text(view: DashboardView) -> str:
    return _text(view.query_one("#server-badge", StatusBadge))


def _row_keys(table: DataTable) -> list[str]:
    return [str(k.value) for k in table.rows.keys()]


def _col_row(table: DataTable, row_key: str) -> list[Any]:
    idx = _row_keys(table).index(row_key)
    return [str(c) if not hasattr(c, "plain") else str(c.plain) for c in table.get_row_at(idx)]


async def settle(pilot: Any, predicate: Any, timeout: float = 4.0) -> None:
    for _ in range(int(timeout / 0.05)):
        await pilot.pause(0.05)
        if predicate():
            return
    assert predicate()


BOTTOM_IDS = [
    "btn-prompt-lab",
    "btn-bench",
    "btn-clear-cache",
    "btn-vram",
    "btn-copy-api",
    "btn-open-web",
]


def test_geometry_wide_and_compact_bounds() -> None:
    async def run() -> None:
        for size in ((140, 38), (120, 30)):
            ctx = FakeAppContext()
            view = DashboardView()
            app = HostApp(view, context=ctx)
            async with app.run_test(size=size) as pilot:
                table = view.query_one("#models-table", DataTable)
                await settle(pilot, lambda: "claude-haiku-5.5" in _row_keys(table))
                for bid in BOTTOM_IDS:
                    btn = view.query_one(f"#{bid}", Button)
                    assert btn.display
                    assert str(btn.label).strip()
                    r = btn.region
                    assert r.width >= len(str(btn.label)) + 2
                    assert r.height >= 1
                    assert r.y >= 0 and r.y + r.height <= app.size.height
                    assert r.x >= 0 and r.x + r.width <= app.size.width
                for btn in view.query(Button):
                    if btn.display:
                        assert btn.region.width > 0 and btn.region.height >= 1
                assert table.region.height >= 5
                assert table.region.y + table.region.height <= app.size.height - 1
                assert not ctx.current_client().closed
        await asyncio.sleep(0)

    asyncio.run(run())


def test_metrics_idle_kv_gpu_and_cost_rules() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(140, 38)) as pilot:
            table = view.query_one("#models-table", DataTable)
            await settle(pilot, lambda: "claude-haiku-5.5" in _row_keys(table))
            assert _stat_value(view, "card-toks") == "idle"
            kv_row = _col_row(table, "claude-haiku-5.5")
            assert "int8" in kv_row[3]
            assert "int8" in _stat_sub(view, "card-model")
            assert "$0.0000" not in _stat_value(view, "card-totals") + _stat_sub(view, "card-totals")
            assert "$0." not in _stat_value(view, "card-totals") + _stat_sub(view, "card-totals")
            assert "reuse" in _stat_value(view, "card-totals")
            assert view.query_one("#card-toks Sparkline", Sparkline).region.height == 2

            gpu_cards = [g for g in view.query(GpuCard) if g.display]
            assert gpu_cards
            names = [_text(g.query_one(".gpu-name", Static)) for g in gpu_cards]
            subs = [_text(g.query_one(".gpu-sub", Static)) for g in gpu_cards]
            assert any("RTX 5080" in n for n in names)
            assert all("GPU 0: GPU" not in n for n in names)
            assert any("41C" in s and "42W" in s and "exp" in s for s in subs)
            assert all(g.region.height <= 5 for g in gpu_cards)

            # Live generation updates tok/s and grows the internal sparkline deque.
            client = ctx.current_client()
            client.metrics_data["live"]["state"] = "generating"
            client.metrics_data["live"]["tok_s"] = 48.6
            view.refresh_data()
            await settle(pilot, lambda: "48.6" in _stat_value(view, "card-toks"))
            assert "48.6 tok/s" in _stat_value(view, "card-toks")
            client.metrics_data["live"]["tok_s"] = 50.2
            view.refresh_data()
            await settle(pilot, lambda: len(view._tok_history) >= 2)

            # Elastic KV capacity (None) renders a clear label, and swap shows loading progress.
            client.metrics_data["live"]["kv"]["capacity_tokens"] = None
            client.health_data["loading"] = True
            client.health_data["percent"] = None
            client.health_data["swap"] = {"from": None, "to": "muse-glimmer", "phase": "loading", "elapsed_s": 3.3, "waiting": 0}
            view.refresh_data()
            await settle(pilot, lambda: "elastic" in _stat_value(view, "card-kv") and "3.3s" in _stat_sub(view, "card-model"))
            assert "Loading" in _stat_sub(view, "card-model")
            assert "muse-glimmer" in _stat_sub(view, "card-model")

    asyncio.run(run())


def test_prompt_lab_benchmark_and_bottom_bar_actions() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 30)) as pilot:
            await settle(pilot, lambda: view._running)
            view.query_one("#btn-prompt-lab", Button).press()
            await settle(pilot, lambda: ctx.prompt_lab_calls == 1)
            view.query_one("#btn-bench", Button).press()
            await settle(pilot, lambda: ctx.benchmark_calls == 1)
            view.query_one("#btn-open-web", Button).press()
            await settle(pilot, lambda: "http://127.0.0.1:8080/" in ctx.opened_urls)
            view.query_one("#btn-copy-api", Button).press()
            await settle(pilot, lambda: "http://127.0.0.1:8080/v1" in ctx.copied_texts)
            view.query_one("#btn-clear-cache", Button).press()
            await settle(pilot, lambda: bool(ctx.current_client().called("clear_cache")))
            assert view.handle_shortcut("y") is True
            assert ctx.copied_texts.count("http://127.0.0.1:8080/v1") >= 2
            assert ctx.current_client().closed is False

    asyncio.run(run())


def test_model_load_unload_buttons_and_transport_retry(monkeypatch: Any) -> None:
    async def run(monkeypatch: Any) -> None:
        ctx = FakeAppContext()
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(140, 38)) as pilot:
            table = view.query_one("#models-table", DataTable)
            await settle(pilot, lambda: "muse-glimmer" in _row_keys(table) and view._running)
            table.focus()
            table.move_cursor(row=_row_keys(table).index("muse-glimmer"))
            view.query_one("#btn-dash-load", Button).press()
            client = ctx.current_client()
            await settle(
                pilot,
                lambda: any(m.get("id") == "muse-glimmer" and m.get("status", {}).get("value") == "loaded" for m in client.models_data),
            )
            assert client.called("load_model")[0][0][0] == "muse-glimmer"
            assert all("failed" not in n.lower() for n in ctx.notifications)

            # Simulate server performing unload but dropping the connection (status == 0).
            orig_unload = FakeClient.unload_model
            state = {"dropped": False}

            def flaky_unload(self: FakeClient, model: Any = None, timeout: float = 120.0) -> Any:
                out = orig_unload(self, model=model, timeout=timeout)
                if not state["dropped"]:
                    state["dropped"] = True
                    raise ApiError("connection reset by peer", status=0)
                return out

            monkeypatch.setattr(FakeClient, "unload_model", flaky_unload)
            table.move_cursor(row=_row_keys(table).index("muse-glimmer"))
            assert view.handle_shortcut("u") is True
            await settle(
                pilot,
                lambda: any("Unloaded model muse-glimmer" in n for n in ctx.notifications),
                timeout=5.0,
            )
            assert any(m.get("id") == "muse-glimmer" and m.get("status", {}).get("value") == "unloaded" for m in client.models_data)
            assert all("failed" not in n.lower() and "error" not in n.lower() for n in ctx.notifications)

    asyncio.run(run(monkeypatch))


def test_stop_confirmation_escape_and_confirm_and_start_lazy() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 30)) as pilot:
            await settle(pilot, lambda: view._running)
            info = ctx.supervisor.get_instance("default").info
            assert info.status == "running"

            assert view.handle_shortcut("s") is True
            await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
            await pilot.pause(0.05)
            await pilot.press("escape")
            await settle(pilot, lambda: len(app.screen_stack) == 1)
            assert info.status == "running"

            view.query_one("#btn-stop", Button).press()
            await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
            modal_text = _text(app.screen.query_one(".modal-message", Static))
            assert "Running requests:" in modal_text and "Queued requests:" in modal_text
            await pilot.pause(0.05)
            await pilot.press("y")
            await settle(pilot, lambda: info.status == "stopped")
            await settle(pilot, lambda: "Stopped" in _badge_text(view))
            assert not view.query_one("#btn-stop", Button).display
            assert not view.query_one("#btn-dash-load", Button).display
            assert not view.query_one("#btn-dash-unload", Button).display
            assert view.query_one("#btn-start", Button).display
            assert view.query_one("#btn-start-lazy", Button).display
            assert view.query_one("#btn-discover", Button).display
            assert view.query_one("#btn-clear-cache", Button).disabled
            assert "Start server to see live VRAM" in _text(view.query_one("#gpu-strip", Static))

            view.query_one("#btn-start-lazy", Button).press()
            await settle(pilot, lambda: info.status == "running")
            await settle(pilot, lambda: ctx.current_client().health_data.get("loaded") is False and view._running)
            assert view.query_one("#btn-stop", Button).display

    asyncio.run(run())


def test_pause_resume_vram_gate_and_vram_form(tmp_path: Path) -> None:
    async def run(tmp_path: Path) -> None:
        ctx = FakeAppContext()
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 30)) as pilot:
            await settle(pilot, lambda: view._running)
            client = ctx.current_client()
            pause_btn = view.query_one("#btn-dash-pause", Button)
            pause_btn.press()
            await settle(pilot, lambda: bool(client.called("pause")) and str(pause_btn.label) == "Resume")
            assert client.called("pause")[0][0] == (False,)
            assert ("p", "Resume") in view.key_hints()
            pause_btn.press()
            await settle(pilot, lambda: bool(client.called("resume")) and str(pause_btn.label) == "Pause")

            # VRAM elastic disabled by default: toast and no modal / API call.
            view.query_one("#btn-vram", Button).press()
            await settle(pilot, lambda: "Requires engine.vram-elastic=true" in ctx.notifications)
            assert not isinstance(app.screen, FormModal)
            assert not client.called("set_vram_reserve")

            # Enable engine.vram-elastic in the temp instance config file and retry.
            managed = ctx.supervisor.get_instance("default")
            cfg_path = Path(managed.info.config_path)
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["engine"]["vram-elastic"] = True
            cfg_path.write_text(json.dumps(cfg), encoding="ascii")

            view.refresh_data()
            await settle(pilot, lambda: view._engine_cfg.get("vram-elastic") is True)
            view.query_one("#btn-vram", Button).press()
            await settle(pilot, lambda: isinstance(app.screen, FormModal))
            await pilot.pause(0.05)
            app.screen.query_one("#field-reserve_mib", Input).value = "2048"
            app.screen.query_one("#submit", Button).press()
            await settle(pilot, lambda: any(args and args[0] == 2048 for args, _ in client.called("set_vram_reserve")))
            await settle(pilot, lambda: len(app.screen_stack) == 1)

    asyncio.run(run(tmp_path))


def test_set_active_controls_polling_timer_and_shortcut_returns() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 30)) as pilot:
            await settle(pilot, lambda: view._snapshot is not None)
            assert view._timer is not None
            client = ctx.current_client()
            view.set_active(False)
            assert view._timer is None
            calls_before = len(client.called("health"))
            view.refresh_data()
            await pilot.pause(0.25)
            assert len(client.called("health")) == calls_before

            view.set_active(True)
            assert view._timer is not None
            await settle(pilot, lambda: len(client.called("health")) > calls_before)

            assert view.handle_shortcut("q") is False
            assert view.handle_shortcut("1") is False
            assert view.handle_shortcut("x") is False
            assert view.handle_shortcut("o") is False
            assert view.handle_shortcut("r") is True
            assert view.handle_shortcut("b") is True
            assert "http://127.0.0.1:8080/" in ctx.opened_urls
            assert view.handle_shortcut("/") is True
            table = view.query_one("#models-table", DataTable)
            await settle(pilot, lambda: app.focused is table)
            assert all(len(k) == 2 for k in view.key_hints()) and len(view.key_hints()) <= 7

    asyncio.run(run())


def test_all_instances_mode_and_switch_both_directions() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        ctx.supervisor.create_instance(name="Second", instance_id="second", port=8081)
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 30)) as pilot:
            await settle(pilot, lambda: view._snapshot is not None)
            app.switch_instance(None)
            view.refresh_data()
            all_table = view.query_one("#all-inst-table", DataTable)
            await settle(
                pilot,
                lambda: view.query_one("#all-dash").display
                and not view.query_one("#single-dash").display
                and {"default", "second"}.issubset(set(_row_keys(all_table))),
            )
            assert all_table.region.height >= 5
            assert all_table.region.y + all_table.region.height <= app.size.height
            assert view.handle_shortcut("p") is False

            all_table.focus()
            all_table.move_cursor(row=_row_keys(all_table).index("second"))
            await pilot.press("enter")
            await settle(pilot, lambda: ctx.current_instance_id == "second" and view.query_one("#single-dash").display)
            await settle(pilot, lambda: not view.query_one("#all-dash").display and view._snapshot is not None and view._snapshot.instance_id == "second")

            view.query_one("#btn-all-view", Button).press()
            await settle(pilot, lambda: ctx.current_instance_id is None and view.query_one("#all-dash").display)
            app.switch_instance("default")
            view.refresh_data()
            await settle(pilot, lambda: view.query_one("#single-dash").display and not view.query_one("#all-dash").display)
            table = view.query_one("#models-table", DataTable)
            await settle(pilot, lambda: "claude-haiku-5.5" in _row_keys(table))

    asyncio.run(run())


def test_stopped_server_merges_config_models_and_focus_and_enter_copy(tmp_path: Path) -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        cfg_path = tmp_path / "basalt_config.json"
        cfg_path.write_text(
            "// local config\n"
            + json.dumps({"version": 2, "engine": {"kv": "int8"}, "models": [{"model": "D:/models/a.gguf", "alias": "local-alias", "max-context": 16384}]}),
            encoding="ascii",
        )
        managed = ctx.supervisor.get_instance("default")
        managed.stop()
        managed.snapshot_obj.models = []
        managed.snapshot_obj.config_path = str(cfg_path)
        managed.info.config_path = str(cfg_path)

        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 30)) as pilot:
            table = view.query_one("#models-table", DataTable)
            await settle(pilot, lambda: "local-alias" in _row_keys(table) and not view._running)
            row = _col_row(table, "local-alias")
            assert "configured" in row[1]
            assert "16,384" in row[2]
            assert "int8" in row[3]

            view.focus_default()
            await settle(pilot, lambda: app.focused is table)
            ep = view.query_one("#server-panel", Static)
            ep.focus()
            await settle(pilot, lambda: app.focused is ep)
            await pilot.press("enter")
            await settle(pilot, lambda: "http://127.0.0.1:8080/v1" in ctx.copied_texts)

            assert view.handle_shortcut("p") is False
            assert view.handle_shortcut("s") is True
            await settle(pilot, lambda: len(app.screen_stack) > 1 or view._running)

    asyncio.run(run())
