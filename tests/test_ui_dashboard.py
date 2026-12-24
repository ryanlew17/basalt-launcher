from __future__ import annotations

import asyncio
import json
from pathlib import Path

from textual.widgets import Button, DataTable, Input, Select, Static

from basalt_launcher.modals import ChoiceModal, ConfirmModal, FormModal
from basalt_launcher.screens.dashboard import DashboardView
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.types import ApiError
from basalt_launcher.widgets import GpuCard, StatCard, StatusBadge


def _text(widget: Static) -> str:
    content = widget.content
    return str(content.plain if hasattr(content, "plain") else content)


def _stat_value(view: DashboardView, card_id: str) -> str:
    return _text(view.query_one(f"#{card_id} .stat-value", Static))


def _badge_text(view: DashboardView) -> str:
    return _text(view.query_one("#server-badge", StatusBadge))


def _row_keys(table: DataTable) -> list[str]:
    return [str(k.value) for k in table.rows.keys()]


async def settle(pilot, predicate, timeout: float = 2.0) -> None:
    for _ in range(int(timeout / 0.05)):
        await pilot.pause(0.05)
        if predicate():
            return
    assert predicate()


def test_dashboard_mounts_metrics_models_gpu_endpoints() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 35)) as pilot:
            await settle(
                pilot,
                lambda: "48.6" in _stat_value(view, "card-toks")
                and "muse-glimmer" in _row_keys(view.query_one("#models-table", DataTable)),
            )
            assert "48.6 tok/s" in _stat_value(view, "card-toks")
            assert "8,192" in _stat_value(view, "card-kv")
            assert "262,144" in _stat_value(view, "card-kv")
            assert "slots 1/4 active" in _text(view.query_one("#card-kv .stat-sub", Static))
            assert _stat_value(view, "card-model") == "claude-haiku-5.5"
            assert "128 req" in _stat_value(view, "card-totals")

            keys = _row_keys(view.query_one("#models-table", DataTable))
            assert "claude-haiku-5.5" in keys
            assert "muse-glimmer" in keys

            gpu_names = [_text(c.query_one(".gpu-name", Static)) for c in view.query(GpuCard)]
            gpu_subs = [
                _text(c.query_one(".gpu-sub", Static)) + " " + _text(c.query_one(".meter-text", Static))
                for c in view.query(GpuCard)
            ]
            assert any("RTX 5090" in n for n in gpu_names)
            assert any("GiB" in s and "64C" in s for s in gpu_subs)

            endpoints = _text(view.query_one("#server-panel", Static))
            assert "http://127.0.0.1:8080/v1" in endpoints
            assert "http://127.0.0.1:8080/v1/messages" in endpoints
            assert "Launched by launcher" in endpoints
            assert "Recent activity" in _text(view.query_one("#recent-activity", Static))

    asyncio.run(run())


def test_instance_selector_switches_instance_and_all_mode() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        ctx.supervisor.create_instance(name="Second", instance_id="second", port=8081)
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 35)) as pilot:
            sel = view.query_one("#instance-select", Select)
            await settle(pilot, lambda: "second" in [v for _, v in view._option_pairs])

            sel.value = "second"
            await settle(pilot, lambda: ctx.current_instance_id == "second" and "second" in ctx.instance_switches)
            await settle(pilot, lambda: view._snapshot is not None and view._snapshot.instance_id == "second")

            sel.value = "__all__"
            await settle(pilot, lambda: ctx.current_instance_id is None and None in ctx.instance_switches)
            await settle(pilot, lambda: bool(view.query_one("#all-instances-panel").display))
            assert not view.query_one("#metrics-grid").display
            all_table = view.query_one("#all-inst-table", DataTable)
            await settle(pilot, lambda: {"default", "second"}.issubset(set(_row_keys(all_table))))

            all_table.focus()
            target_idx = _row_keys(all_table).index("second")
            all_table.move_cursor(row=target_idx)
            await pilot.press("enter")
            await settle(pilot, lambda: ctx.current_instance_id == "second")
            await settle(pilot, lambda: not bool(view.query_one("#all-instances-panel").display))
            assert view.query_one("#metrics-grid").display

    asyncio.run(run())


def test_copy_openai_base_url_binding() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 35)) as pilot:
            await settle(pilot, lambda: "48.6" in _stat_value(view, "card-toks"))
            view.query_one("#models-table", DataTable).focus()
            await pilot.press("y")
            await settle(pilot, lambda: "http://127.0.0.1:8080/v1" in ctx.copied_texts)

            view.query_one("#btn-open-web", Button).press()
            await settle(pilot, lambda: "http://127.0.0.1:8080/" in ctx.opened_urls)

    asyncio.run(run())


def test_model_choice_load_sleep_and_clear_cache_button() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 35)) as pilot:
            table = view.query_one("#models-table", DataTable)
            await settle(pilot, lambda: "muse-glimmer" in _row_keys(table))
            table.focus()
            table.move_cursor(row=_row_keys(table).index("claude-haiku-5.5"))
            await pilot.press("enter")
            await settle(pilot, lambda: isinstance(app.screen, ChoiceModal))
            await pilot.pause(0.05)
            await pilot.press("enter")
            client = ctx.current_client()
            await settle(pilot, lambda: bool(client.called("load_model")))
            assert client.called("load_model")[0][0][0] == "claude-haiku-5.5"
            await pilot.pause(0.05)

            view._on_model_choice("claude-haiku-5.5", "sleep")
            await settle(pilot, lambda: bool(client.called("sleep")))
            await settle(pilot, lambda: any("Windows" in n or "idle-unload" in n for n in ctx.notifications))

            view.query_one("#btn-clear-cache", Button).press()
            await settle(pilot, lambda: bool(client.called("clear_cache")))

            view.query_one("#btn-pause", Button).press()
            await settle(pilot, lambda: bool(client.called("pause")))
            assert client.called("pause")[0][0] == (False,)

    asyncio.run(run())


def test_vram_modal_submits_reserve_value() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 35)) as pilot:
            await settle(pilot, lambda: "48.6" in _stat_value(view, "card-toks"))
            view.query_one("#btn-vram", Button).press()
            await settle(pilot, lambda: isinstance(app.screen, FormModal))
            await pilot.pause(0.05)
            inp = app.screen.query_one("#field-reserve_mib", Input)
            inp.value = "2048"
            app.screen.query_one("#submit", Button).press()
            client = ctx.current_client()
            await settle(
                pilot,
                lambda: any(args and args[0] == 2048 for args, _ in client.called("set_vram_reserve")),
            )
            assert len(app.screen_stack) == 1

    asyncio.run(run())


def test_stop_confirmation_cancel_and_confirm() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 35)) as pilot:
            await settle(pilot, lambda: view._snapshot is not None and view._snapshot.mode == "runtime")
            info = ctx.supervisor.get_instance("default").info
            assert info.status == "running"

            view.focus()
            await pilot.press("s")
            await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
            assert len(app.screen_stack) > 1
            await pilot.pause(0.05)
            await pilot.press("escape")
            await settle(pilot, lambda: len(app.screen_stack) == 1)
            assert info.status == "running"
            await pilot.pause(0.05)

            await pilot.press("s")
            await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
            await pilot.pause(0.05)
            await pilot.press("y")
            await settle(pilot, lambda: info.status == "stopped")
            await settle(pilot, lambda: "Stopped" in _badge_text(view))

    asyncio.run(run())


def test_compact_and_wide_layouts_reach_all_actions() -> None:
    action_ids = [
        "btn-load",
        "btn-unload",
        "btn-pause",
        "btn-clear-cache",
        "btn-vram",
        "btn-open-web",
    ]

    async def run() -> None:
        ctx = FakeAppContext()
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(80, 24)) as pilot:
            await settle(pilot, lambda: view._snapshot is not None and "compact" in view.classes)
            assert view.has_class("compact")
            for bid in action_ids:
                btn = view.query_one(f"#{bid}", Button)
                assert btn.display
                assert btn.parent is not None and btn.parent.display

            await pilot.resize_terminal(120, 35)
            await settle(pilot, lambda: not view.has_class("compact"))
            assert not view.has_class("compact")
            for bid in action_ids:
                assert view.query_one(f"#{bid}", Button).display

    asyncio.run(run())


def test_offline_api_error_recovers_and_stays_interactive() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 35)) as pilot:
            await settle(pilot, lambda: "Running" in _badge_text(view))
            client = ctx.current_client()
            client.fail_with = ApiError("offline", status=0)
            view.refresh_data()
            await settle(
                pilot,
                lambda: "offline" in _badge_text(view).lower() and "Error: offline" in _text(view.query_one("#server-panel", Static)),
            )

            client.fail_with = None
            view.query_one("#btn-refresh", Button).press()
            await settle(pilot, lambda: "Running" in _badge_text(view))
            await pilot.press("y")
            await settle(pilot, lambda: "http://127.0.0.1:8080/v1" in ctx.copied_texts)

    asyncio.run(run())


def test_stopped_server_shows_configured_models_fallback(tmp_path: Path) -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        cfg_path = tmp_path / "basalt_config.json"
        cfg_path.write_text(
            "// comment\n" + json.dumps({"version": 2, "models": [{"model": "D:/models/a.gguf", "alias": "local-alias"}]}),
            encoding="ascii",
        )
        managed = ctx.supervisor.get_instance("default")
        managed.stop()
        managed.snapshot_obj.models = []
        managed.snapshot_obj.config_path = str(cfg_path)
        managed.info.config_path = str(cfg_path)

        view = DashboardView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(120, 35)) as pilot:
            table = view.query_one("#models-table", DataTable)
            await settle(pilot, lambda: "local-alias" in _row_keys(table))
            idx = _row_keys(table).index("local-alias")
            row = table.get_row_at(idx)
            assert "configured" in [str(c) for c in row]

    asyncio.run(run())
