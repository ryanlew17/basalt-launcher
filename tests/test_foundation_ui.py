from __future__ import annotations

import asyncio

from textual.app import ComposeResult
from textual.widgets import Static, Button

from basalt_launcher.modals import ChoiceModal, ConfirmModal, FormField, FormModal, HelpModal, KeyValueEditModal, TextPromptModal
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.types import clean_error_message
from basalt_launcher.widgets import GpuCard, MeterBar, StatCard, StatusBadge, fmt_bytes, fmt_count, fmt_mib


def test_format_helpers() -> None:
    assert fmt_bytes(1024 ** 3) == "1.0 GiB"
    assert fmt_count(12500) == "12.5k"
    assert fmt_mib(2048) == "2.0 GiB"
    mixed = "line1\nline2 " + chr(0x5728) + chr(0x4e00) + chr(0x4e2a)
    assert clean_error_message(Exception(mixed)) == "line1 line2"


def test_widgets_and_modals_geometry() -> None:
    from textual.widget import Widget

    class DemoRoot(Widget):
        DEFAULT_CSS = """
        #c1 { width: 30; }
        """
        def compose(self) -> ComposeResult:
            yield StatCard("Decode", "12.5 tok/s", "sub", sparkline=True, id="c1")
            yield MeterBar("KV", id="m1")
            yield GpuCard("RTX", index=0, id="g1")
            yield StatusBadge("Running", "ok", id="b1")

    async def run() -> None:
        results: dict[str, object] = {}
        ctx = FakeAppContext()
        app = HostApp(DemoRoot(), context=ctx)

        async with app.run_test(size=(120, 32)) as pilot:
            await pilot.pause(0.1)
            card = app.query_one("#c1", StatCard)
            card.set_value("48.6 tok/s", "peak 62.3", kind="ok")
            card.set_sparkline([1, 2, 3])
            app.query_one("#m1", MeterBar).set_values(25, 100, text="25%")
            app.query_one("#g1", GpuCard).update_gpu("RTX 5080", 10 * 1024 ** 3, 16 * 1024 ** 3, util_pct=80, subtitle="41 C")
            app.query_one("#b1", StatusBadge).update_badge("Paused", "warn")

            def show(modal, out_key: str):
                app.push_screen(modal, lambda res, k=out_key: results.__setitem__(k, res))

            show(ConfirmModal("Stop server?", "Stop Basalt now?", danger=True), "confirm")
            await pilot.pause(0.05)
            await pilot.press("y")
            await pilot.pause(0.05)
            assert results["confirm"] is True

            show(ChoiceModal("Pick", [("a", "Alpha"), ("b", "Beta")]), "choice")
            await pilot.pause(0.05)
            await pilot.press("down", "enter")
            await pilot.pause(0.05)
            assert results["choice"] == "b"

            show(TextPromptModal("Name", initial="abc", validate=lambda s: None if s.strip() else "Empty"), "prompt")
            await pilot.pause(0.05)
            await pilot.press("enter")
            await pilot.pause(0.05)
            assert results["prompt"] == "abc"

            show(FormModal("Settings", [FormField("n", "Count", 4, "int"), FormField("b", "On", True, "bool"), FormField("mode", "Mode", "fast", "select", options=["slow", "fast"])]), "form")
            await pilot.pause(0.1)
            assert isinstance(app.screen, FormModal)
            top = app.screen
            scroll = top.query_one(".form-scroll")
            for btn in top.query(Button):
                assert btn.region.height >= 3
                assert btn.region.y >= scroll.region.y
                assert btn.region.y + btn.region.height <= app.size.height
                overlaps = (scroll.region.y < btn.region.bottom and btn.region.y < scroll.region.bottom and btn.region.x < scroll.region.right and btn.region.x + btn.region.width > scroll.region.x)
                assert not overlaps, f"Button {btn.id} overlaps form scroll region"
            top.query_one("#field-n").value = "8"
            top.query_one("#submit", Button).press()
            await pilot.pause(0.05)
            assert results["form"] == {"n": 8, "b": True, "mode": "fast"}

            show(KeyValueEditModal("spec", 4, "int"), "kv")
            await pilot.pause(0.05)
            await pilot.press("escape")
            await pilot.pause(0.05)
            assert results["kv"] is None

            show(HelpModal([(f"k{i}", "A fairly long description that wraps nicely without jumping to column zero and obscuring other rows.") for i in range(20)], extra_text="Extra line"), "help")
            await pilot.pause(0.1)
            assert isinstance(app.screen, HelpModal)
            close_btn = app.screen.query_one("#close", Button)
            assert close_btn.region.y + close_btn.region.height <= app.size.height
            assert close_btn.region.height >= 3
            await pilot.press("escape")
            await pilot.pause(0.05)
            assert results["help"] is None

            app.switch_instance("other")
            assert ctx.current_instance_id == "other"
            app.copy_text("hello")
            assert ctx.copied_texts == ["hello"]
            assert ctx.family_catalog_for().get_family("Qwen4-35B-A3B") is not None
            assert ctx.flag_catalog_for().get("max-context") is not None
            assert ctx.supervisor.snapshot().status in ("Running", "Stopped")

            c1 = app.new_client(timeout=1)
            c2 = app.new_client(timeout=9)
            assert c1 is not c2
            c1.models()
            c2.load_model("claude-haiku-5.5")
            assert c1.called("models")
            c1.close()
            assert not c2.closed

    asyncio.run(run())
