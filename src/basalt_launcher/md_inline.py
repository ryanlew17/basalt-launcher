"""Markdown renderer that preserves every syntax character and applies styles.

Like modern coding-agent CLIs (Kimi Code, Codex CLI, Claude Code), output such as
``**bold**`` keeps the literal ``**`` markers visible (rendered in a muted tone)
while ``bold`` itself receives real bold styling. Every produced ``Text`` object
satisfies ``t.plain == source_line`` so text is never hidden or rewritten.
"""

from __future__ import annotations

import re

from rich.style import Style
from rich.text import Text

from basalt_launcher.theme import (
    MD_BLOCK_BG,
    MD_BLOCK_FG,
    MD_BOLD_FG,
    MD_CODE_BG,
    MD_CODE_FG,
    MD_FENCE_FG,
    MD_LINK_FG,
    MD_MARKER_FG,
)

MARKER_STYLE = Style(color=MD_MARKER_FG, bold=False, italic=False, strike=False)
BOLD_STYLE = Style(bold=True, color=MD_BOLD_FG)
ITALIC_STYLE = Style(italic=True)
STRIKE_STYLE = Style(strike=True)
CODE_STYLE = Style(color=MD_CODE_FG, bgcolor=MD_CODE_BG)
FENCE_STYLE = Style(color=MD_FENCE_FG, bold=True)
CODE_BLOCK_STYLE = Style(color=MD_BLOCK_FG)
LINK_TEXT_STYLE = Style(color=MD_LINK_FG, underline=True)
LINK_URL_STYLE = Style(color=MD_LINK_FG, underline=True, dim=True)
HEADING_STYLE = Style(color=MD_BOLD_FG, bold=True)
H1_STYLE = Style(color=MD_BOLD_FG, bold=True, underline=True)
BULLET_STYLE = Style(color="#2dd4bf", bold=True)
QUOTE_MARK_STYLE = Style(color="#2dd4bf", bold=True)
QUOTE_TEXT_STYLE = Style(color="#94a3b8", italic=True)
RULE_STYLE = Style(color="#3b4d6b", dim=True)

_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_HEADING_RE = re.compile(r"^(\s*)(#{1,6})(\s+)(.*)$")
_UL_RE = re.compile(r"^(\s*)([-*+])(\s+)(.*)$")
_OL_RE = re.compile(r"^(\s*)(\d+\.)(\s+)(.*)$")
_QUOTE_RE = re.compile(r"^(\s*>+)(\s?)(.*)$")
_RULE_RE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_LINK_RE = re.compile(r"\[([^\]\n]*)\]\(([^)\n]*)\)")
_URL_RE = re.compile(r"https?://[^\s<>()\[\]]+")
_WORD_CHAR_RE = re.compile(r"[A-Za-z0-9_]")


def _combine(base: Style, extra: Style) -> Style:
    return base + extra


def _find_code_span(line: str, start: int) -> tuple[int, int] | None:
    """Find (end_index_after_closing_run, open_run_len) for backtick run at start."""
    j = start
    n = len(line)
    while j < n and line[j] == "`":
        j += 1
    run = j - start
    k = j
    while k < n:
        if line[k] == "`":
            m = k
            while m < n and line[m] == "`":
                m += 1
            if m - k == run:
                return m, run
            k = m
        else:
            k += 1
    return None


def _find_closing(line: str, start: int, delim: str, no_word_left: bool = False) -> int:
    """Return index of closing delimiter run, or -1."""
    idx = start
    n = len(line)
    dlen = len(delim)
    while True:
        pos = line.find(delim, idx)
        if pos < 0:
            return -1
        before = line[pos - 1] if pos > 0 else " "
        after = line[pos + dlen] if pos + dlen < n else " "
        if delim == "*":
            if (pos > 0 and line[pos - 1] == "*") or (pos + 1 < n and line[pos + 1] == "*"):
                idx = pos + 1
                continue
        if dlen == 2 and line[pos : pos + 3] == delim + delim[0] and delim[0] in line[start:pos]:
            idx = pos + 1
            continue
        if delim == "__" and (_WORD_CHAR_RE.match(before) and _WORD_CHAR_RE.match(after)):
            idx = pos + dlen
            continue
        if no_word_left and _WORD_CHAR_RE.match(before) and (pos + dlen < n and _WORD_CHAR_RE.match(line[pos + dlen])):
            idx = pos + dlen
            continue
        if before.isspace() or pos == start:
            idx = pos + dlen
            continue
        return pos


def style_inline(text: str, base: Style | None = None, depth: int = 0) -> Text:
    """Apply inline markdown styling to one text fragment, keeping all characters."""
    base_style = base or Style()
    out = Text()
    n = len(text)
    i = 0
    plain_start = 0

    def flush_plain(end: int) -> None:
        if end > plain_start:
            out.append(text[plain_start:end], style=base_style)

    while i < n:
        ch = text[i]
        matched_end: int | None = None
        piece: Text | None = None

        if ch == "`":
            found = _find_code_span(text, i)
            if found is not None:
                end, run = found
                open_ticks = text[i : i + run]
                close_ticks = text[end - run : end]
                inner = text[i + run : end - run]
                piece = Text()
                piece.append(open_ticks, style=_combine(base_style, MARKER_STYLE))
                piece.append(inner, style=_combine(base_style, CODE_STYLE))
                piece.append(close_ticks, style=_combine(base_style, MARKER_STYLE))
                matched_end = end

        elif ch == "[" and depth < 8:
            m = _LINK_RE.match(text, i)
            if m is not None:
                piece = Text()
                piece.append("[", style=_combine(base_style, MARKER_STYLE))
                piece.append(m.group(1), style=_combine(base_style, LINK_TEXT_STYLE))
                piece.append("](", style=_combine(base_style, MARKER_STYLE))
                piece.append(m.group(2), style=_combine(base_style, LINK_URL_STYLE))
                piece.append(")", style=_combine(base_style, MARKER_STYLE))
                matched_end = m.end()

        elif ch in "*_" and depth < 8:
            triple = ch * 3
            double = ch * 2
            if text.startswith(triple, i):
                close_pos = _find_closing(text, i + 3, triple)
                if close_pos > i + 3 and not text[i + 3].isspace() and not text[close_pos - 1].isspace():
                    inner = text[i + 3 : close_pos]
                    piece = Text()
                    piece.append(triple, style=_combine(base_style, MARKER_STYLE))
                    piece.append_text(style_inline(inner, _combine(base_style, BOLD_STYLE + Style(italic=True)), depth + 1))
                    piece.append(triple, style=_combine(base_style, MARKER_STYLE))
                    matched_end = close_pos + 3
            if piece is None and text.startswith(double, i):
                close_pos = _find_closing(text, i + 2, double)
                if close_pos > i + 2 and not text[i + 2].isspace() and not text[close_pos - 1].isspace():
                    inner = text[i + 2 : close_pos]
                    piece = Text()
                    piece.append(double, style=_combine(base_style, MARKER_STYLE))
                    piece.append_text(style_inline(inner, _combine(base_style, BOLD_STYLE), depth + 1))
                    piece.append(double, style=_combine(base_style, MARKER_STYLE))
                    matched_end = close_pos + 2
            if piece is None:
                prev_ch = text[i - 1] if i > 0 else " "
                if ch == "_" and _WORD_CHAR_RE.match(prev_ch):
                    piece = None
                else:
                    close_pos = _find_closing(text, i + 1, ch, no_word_left=(ch == "_"))
                    if close_pos > i + 1 and not text[i + 1].isspace() and not text[close_pos - 1].isspace():
                        inner = text[i + 1 : close_pos]
                        piece = Text()
                        piece.append(ch, style=_combine(base_style, MARKER_STYLE))
                        piece.append_text(style_inline(inner, _combine(base_style, ITALIC_STYLE), depth + 1))
                        piece.append(ch, style=_combine(base_style, MARKER_STYLE))
                        matched_end = close_pos + 1

        elif text.startswith("~~", i) and depth < 8:
            close_pos = _find_closing(text, i + 2, "~~")
            if close_pos > i + 2 and not text[i + 2].isspace() and not text[close_pos - 1].isspace():
                inner = text[i + 2 : close_pos]
                piece = Text()
                piece.append("~~", style=_combine(base_style, MARKER_STYLE))
                piece.append_text(style_inline(inner, _combine(base_style, STRIKE_STYLE), depth + 1))
                piece.append("~~", style=_combine(base_style, MARKER_STYLE))
                matched_end = close_pos + 2

        if piece is None and ch == "h" and text.startswith(("http://", "https://"), i):
            m = _URL_RE.match(text, i)
            if m is not None:
                piece = Text(m.group(0), style=_combine(base_style, LINK_URL_STYLE))
                matched_end = m.end()

        if piece is not None and matched_end is not None and matched_end > i:
            flush_plain(i)
            out.append_text(piece)
            i = matched_end
            plain_start = i
        else:
            i += 1

    flush_plain(n)
    return out


def render_md_line(line: str, base_style: str | Style = "", in_code: bool = False) -> Text:
    """Render one markdown line into a rich Text whose .plain equals ``line``."""
    base = Style.parse(base_style) if isinstance(base_style, str) else base_style

    if in_code:
        out = Text(line, style=_combine(base, CODE_BLOCK_STYLE) if line else _combine(base, CODE_BLOCK_STYLE))
        return out

    fm = _FENCE_RE.match(line)
    if fm is not None:
        out = Text()
        lead_ws = line[: len(line) - len(line.lstrip())]
        if lead_ws:
            out.append(lead_ws, style=base)
        ticks = fm.group(1)
        lang = fm.group(2)
        out.append(ticks, style=_combine(base, MARKER_STYLE))
        out.append(lang, style=_combine(base, FENCE_STYLE))
        return out

    if not line:
        return Text("", style=base)

    if _RULE_RE.match(line):
        return Text(line, style=_combine(base, RULE_STYLE))

    hm = _HEADING_RE.match(line)
    if hm is not None:
        out = Text()
        out.append(hm.group(1), style=base)
        out.append(hm.group(2), style=_combine(base, BULLET_STYLE))
        out.append(hm.group(3), style=base)
        hstyle = H1_STYLE if len(hm.group(2)) == 1 else HEADING_STYLE
        out.append_text(style_inline(hm.group(4), _combine(base, hstyle)))
        return out

    ul = _UL_RE.match(line)
    if ul is not None:
        out = Text()
        out.append(ul.group(1), style=base)
        out.append(ul.group(2), style=_combine(base, BULLET_STYLE))
        out.append(ul.group(3), style=base)
        out.append_text(style_inline(ul.group(4), base))
        return out

    ol = _OL_RE.match(line)
    if ol is not None:
        out = Text()
        out.append(ol.group(1), style=base)
        out.append(ol.group(2), style=_combine(base, BULLET_STYLE))
        out.append(ol.group(3), style=base)
        out.append_text(style_inline(ol.group(4), base))
        return out

    qm = _QUOTE_RE.match(line)
    if qm is not None:
        out = Text()
        out.append(qm.group(1), style=_combine(base, QUOTE_MARK_STYLE))
        out.append(qm.group(2), style=base)
        out.append_text(style_inline(qm.group(3), _combine(base, QUOTE_TEXT_STYLE)))
        return out

    return style_inline(line, base)


def render_markdown_lines(text: str, base_style: str | Style = "") -> list[Text]:
    """Render multi-line markdown text into styled Text lines preserving all chars."""
    base = Style.parse(base_style) if isinstance(base_style, str) else base_style
    lines = text.split("\n")
    result: list[Text] = []
    in_code = False
    fence_char = ""
    fence_len = 0
    for ln in lines:
        fm = _FENCE_RE.match(ln)
        if in_code:
            result.append(render_md_line(ln, base, in_code=True))
            if fm is not None:
                run = fm.group(1)
                if run[0] == fence_char and len(run) >= fence_len and not fm.group(2).strip():
                    in_code = False
            continue
        if fm is not None:
            run = fm.group(1)
            in_code = True
            fence_char = run[0]
            fence_len = len(run)
            result.append(render_md_line(ln, base, in_code=False))
            continue
        result.append(render_md_line(ln, base, in_code=False))
    return result
