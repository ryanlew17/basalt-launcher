from __future__ import annotations

import asyncio
import random

from rich.style import Style
from textual.widgets import RichLog, Static

from basalt_launcher.md_inline import render_markdown_lines, render_md_line, style_inline
from basalt_launcher.md_inline import MARKER_STYLE
from basalt_launcher.prompt_lab import PromptLabModal
from basalt_launcher.testing import FakeAppContext, HostApp


def _has_bold_on(text_obj, needle: str) -> bool:
    start = text_obj.plain.index(needle)
    end = start + len(needle)
    covered = set()
    for span in text_obj.spans:
        style = span.style if isinstance(span.style, Style) else Style.parse(str(span.style))
        if style.bold:
            for i in range(max(start, span.start), min(end, span.end)):
                covered.add(i)
    return covered == set(range(start, end))


def test_bold_preserves_markers_and_styles_inner_text() -> None:
    zh = chr(0x7c97) + chr(0x4f53)
    src = f"This is **{zh}** and **bold** end."
    t = render_md_line(src)
    assert t.plain == src
    assert f"**{zh}**" in t.plain
    assert "**bold**" in t.plain
    assert _has_bold_on(t, zh)
    assert _has_bold_on(t, "bold")

    # Delimiters themselves must never be bold and use the muted marker color.
    bold_open = src.index("**")
    marker_colors = set()
    for span in t.spans:
        if span.start in (bold_open, bold_open + 1, src.index("**bold**"), src.index("**bold**") + 5):
            st = span.style if isinstance(span.style, Style) else Style.parse(str(span.style))
            assert not st.bold
            assert not st.italic
            marker_colors.add(str(st.color))
    assert marker_colors == {str(MARKER_STYLE.color)}


def test_inline_code_protects_inner_markdown() -> None:
    src = "Use `a **not bold** b` and then **real**."
    t = render_md_line(src)
    assert t.plain == src
    assert not _has_bold_on(t, "**not bold**")
    assert _has_bold_on(t, "real")
    has_code_bg = any(
        (sp.style.bgcolor is not None if isinstance(sp.style, Style) else False)
        and "a **not bold** b" in src[sp.start : sp.end]
        for sp in t.spans
    )
    assert has_code_bg


def test_italic_strike_links_and_underscore_words() -> None:
    src = "*it* _also_ snake_case_name ~~gone~~ [site](https://example.com) https://bare.test/x"
    t = render_md_line(src)
    assert t.plain == src

    def has_style(needle: str, attr: str) -> bool:
        pos = t.plain.index(needle)
        for sp in t.spans:
            st = sp.style if isinstance(sp.style, Style) else Style.parse(str(sp.style))
            if sp.start <= pos and sp.end >= pos + len(needle) and getattr(st, attr):
                return True
        return False

    assert has_style("it", "italic")
    assert has_style("also", "italic")
    assert not has_style("case", "italic")
    assert has_style("gone", "strike")
    assert has_style("site", "underline")
    assert "[site](https://example.com)" in t.plain


def test_code_fences_block_state_and_fences_visible() -> None:
    body = "```python\nx = '**raw**'\n```\nAfter **yes**"
    lines = render_markdown_lines(body)
    src_lines = body.split("\n")
    assert [t.plain for t in lines] == src_lines
    assert lines[0].plain == "```python"
    assert not _has_bold_on(lines[1], "raw")
    assert not any(
        (sp.style.bold if isinstance(sp.style, Style) else False)
        for sp in lines[1].spans
    )
    assert _has_bold_on(lines[3], "yes")


def test_block_elements_keep_original_characters() -> None:
    sample = "\n".join([
        "# Title **one**",
        "## Sub *two*",
        "- bullet `code`",
        "  * nested star",
        "1. first",
        "12. twelfth",
        "> quoted **bold**",
        "---",
        "***",
        "***both***",
        "**bold with *inner* stars***",
    ])
    lines = render_markdown_lines(sample)
    assert "\n".join(t.plain for t in lines) == sample
    assert _has_bold_on(lines[0], "Title")
    assert _has_bold_on(lines[-2], "both")
    assert _has_bold_on(lines[-1], "inner")
    assert _has_bold_on(lines[-1], "bold with")


def test_unclosed_and_unbalanced_markers_fall_back_plain() -> None:
    for src in ("unclosed **bold", "`open tick", "** leading space**", "a ** b ** c", "[unclosed](url"):
        t = render_md_line(src)
        assert t.plain == src


def test_random_fuzz_preserves_exact_plain_text() -> None:
    rng = random.Random(20261225)
    alphabet = list("abcXYZ019 *_`~[]()#->|:>\\n.\"'") + [chr(0x4e2d), chr(0x6587), chr(0x7c97)]
    for _ in range(400):
        s = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 80)))
        assert render_md_line(s).plain == s
        lines = render_markdown_lines(s)
        assert [t.plain for t in lines] == s.split("\n")


def test_prompt_lab_transcript_uses_markdown_rendering() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        modal = PromptLabModal(root=ctx.root, client_factory=lambda: ctx.new_client(timeout=5))
        app = HostApp(Static("host"), context=ctx)
        try:
            async with app.run_test(size=(140, 38)) as pilot:
                app.push_screen(modal)
                await pilot.pause(0.2)
                zh = chr(0x7c97) + chr(0x4f53)
                ans = f"Answer with **{zh}** and **bold** plus `code`.\n- item **two**"
                modal._entries = [{"kind": "assistant", "content": ans, "reasoning": "", "footer": ""}]
                modal._refresh_transcript()
                await pilot.pause(0.1)
                assert ans in modal.transcript_text
                assert f"**{zh}**" in modal.transcript_text
                log = modal.query_one("#pl-log", RichLog)
                plain_lines = [strip.text for strip in log.lines]
                assert any(f"**{zh}**" in ln for ln in plain_lines)
                # Verify RichLog strips carry bold styling on the inner word.
                target_strip = next(strip for strip in log.lines if f"**{zh}**" in strip.text)
                segs = target_strip._segments
                bold_chars = ""
                for seg in segs:
                    if seg.style and seg.style.bold:
                        bold_chars += seg.text
                assert zh in bold_chars
        finally:
            ctx.close()

    asyncio.run(run())
