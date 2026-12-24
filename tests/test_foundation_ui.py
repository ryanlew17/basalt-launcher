from __future__ import annotations

import asyncio

from textual.app import ComposeResult
from textual.widgets import Static

from basalt_launcher.modals import ChoiceModal, ConfirmModal, FormField, FormModal, HelpModal, KeyValueEditModal, TextPromptModal
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.widgets import GpuCard, MeterBar, StatCard, StatusBadge, fmt_bytes, fmt_count, fmt_mib


def test_format_helpers() -> None:
    assert fmt_bytes(1024 ** 3) == "1.0 GiB"
    assert fmt_count(12500) == "12.5k"
    assert fmt_mib(2048) == "2.0 GiB"


def test_widgets_and_modals_smoke() -> None:
    from textual.widget import Widget

    class DemoRoot(Widget):
        def compose(self) -> ComposeResult:
            yield StatCard("Decode", "12.5 tok/s", "sub", sparkline=True, id="c1")
            yield MeterBar("KV", id="m1")
            yield GpuCard("RTX", index=0, id="g1")
            yield StatusBadge("Running", "ok", id="b1")

    async def run() -> None:
        results: dict[str, object] = {}
        ctx = FakeAppContext()
        app = HostApp(DemoRoot(), context=ctx)

        async with app.run_test(size=(120, 35)) as pilot:
            await pilot.pause()
            card = app.query_one("#c1", StatCard)
            card.set_value("48.6 tok/s", "peak 62.3", kind="ok")
            card.set_sparkline([1, 2, 3])
            app.query_one("#m1", MeterBar).set_values(25, 100, text="25%")
            app.query_one("#g1", GpuCard).update_gpu("RTX 5090", 10 * 1024 ** 3, 32 * 1024 ** 3, util_pct=80, subtitle="64 C")
            app.query_one("#b1", StatusBadge).update_badge("Paused", "warn")

            def show(modal, out_key: str):
                app.push_screen(modal, lambda res, k=out_key: results.__setitem__(k, res))

            show(ConfirmModal("Stop server?", "Stop Basalt now?", danger=True), "confirm")
            await pilot.pause()
            await pilot.press("y")
            await pilot.pause()
            assert results["confirm"] is True

            show(ChoiceModal("Pick", [("a", "Alpha"), ("b", "Beta")]), "choice")
            await pilot.pause()
            await pilot.press("down", "enter")
            await pilot.pause()
            assert results["choice"] == "b"

            show(TextPromptModal("Name", initial="abc", validate=lambda s: None if s.strip() else "Empty"), "prompt")
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert results["prompt"] == "abc"

            show(FormModal("Settings", [FormField("n", "Count", 4, "int"), FormField("b", "On", True, "bool"), FormField("mode", "Mode", "fast", "select", options=["slow", "fast"])]), "form")
            await pilot.pause(0.1)
            app.screen.query_one("#field-n").value = "8"
            await pilot.click("#submit")
            await pilot.pause()
            assert results["form"] == {"n": 8, "b": True, "mode": "fast"}

            show(KeyValueEditModal("spec", 4, "int"), "kv")
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            assert results["kv"] is None

            show(HelpModal([("q", "Quit"), ("?", "Help")], extra_text="Extra line"), "help")
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            assert results["help"] is None

            # HostApp context delegation
            app.switch_instance("other")
            assert ctx.current_instance_id == "other"
            app.copy_text("hello")
            assert ctx.copied_texts == ["hello"]
            assert ctx.family_catalog_for().get_family("Qwen4-35B-A3B") is not None
            assert ctx.flag_catalog_for().get("max-context") is not None
            assert ctx.supervisor.snapshot().status in ("Running", "Stopped")
            assert isinstance(app.query_one("#m1"), MeterBar)

    asyncio.run(run())
