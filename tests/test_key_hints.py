from __future__ import annotations

from basalt_launcher.theme import KEY_CHIP_BG, KEY_CHIP_FG
from basalt_launcher.widgets import render_key_hints


def test_key_hints_plain_keeps_key_label_contiguous_and_right_hints() -> None:
    hints = [("l", "Load"), ("u", "Unload")]
    right = [("Ctrl+K", "Palette"), ("q", "Quit")]
    t = render_key_hints(hints, right, width=100)
    assert "l Load" in t.plain
    assert "u Unload" in t.plain
    assert t.plain.endswith(" q Quit")
    # Chip styles: at least 4 styled chip spans with chip background (2 left + 2 right).
    chip_spans = [
        sp
        for sp in t.spans
        if sp.style is not None and sp.style.bgcolor is not None and sp.style.bgcolor.name == KEY_CHIP_BG
    ]
    assert len(chip_spans) >= 4
    chip_fg_colors = {sp.style.color.name for sp in chip_spans}
    assert chip_fg_colors == {KEY_CHIP_FG}


def test_key_hints_narrow_width_never_drops_global_quit_hint() -> None:
    hints = [("l", "Load"), ("u", "Unload"), ("e", "Edit"), ("d", "Duplicate"), ("x", "Export")]
    right = [("Ctrl+K", "Palette"), ("q", "Quit")]
    for width in (30, 40, 50, 60):
        t = render_key_hints(hints, right, width=width)
        assert "q Quit" in t.plain
        if width >= 50:
            assert t.plain.endswith("q Quit") or t.plain.endswith(" q Quit")
        assert t.cell_len <= width


def test_key_hints_zero_width_still_renders_all() -> None:
    t = render_key_hints([("s", "Start")], [("q", "Quit")], width=0)
    assert "s Start" in t.plain
    assert "q Quit" in t.plain
