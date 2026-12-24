"""Reusable TUI widgets shared by all management views."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Label, ProgressBar, Sparkline, Static

from basalt_launcher.theme import KEY_CHIP_BG, KEY_CHIP_FG, KEY_LABEL_FG


def fmt_bytes(value: Any, decimals: int = 1) -> str:
    if not isinstance(value, (int, float)):
        return "-"
    n = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024.0 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.{decimals}f} {unit}"
        n /= 1024.0
    return f"{n:.1f} TiB"


def fmt_count(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return "-"
    n = int(value)
    if abs(n) >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if abs(n) >= 10_000:
        return f"{n / 1_000:.1f}k"
    return f"{n:,}"


def fmt_mib(value: Any, decimals: int = 0) -> str:
    if not isinstance(value, (int, float)):
        return "-"
    n = float(value)
    if n >= 1024:
        return f"{n / 1024:.1f} GiB"
    return f"{n:.{decimals}f} MiB"


def _key_chip_item(key: str, label: str) -> Text:
    item = Text()
    item.append(f" {key} ", Style(bgcolor=KEY_CHIP_BG, color=KEY_CHIP_FG, bold=True))
    item.append(label, Style(color=KEY_LABEL_FG))
    return item


def render_key_hints(
    hints: Sequence[tuple[str, str]],
    global_hints: Sequence[tuple[str, str]] | None = None,
    width: int = 0,
) -> Text:
    """Render key badge chips plus labels with right-aligned global hints.

    Plain text keeps '<key> <label>' contiguous inside each chip/label pair.
    """
    left_items = [_key_chip_item(str(k), str(lbl)) for k, lbl in hints if lbl]
    right_items = [_key_chip_item(str(k), str(lbl)) for k, lbl in (global_hints or []) if lbl]

    def join_items(items: list[Text]) -> Text:
        out = Text()
        for i, it in enumerate(items):
            if i:
                out.append("  ")
            out.append_text(it)
        return out

    left_plain = join_items(left_items)
    right_plain = join_items(right_items)
    out = Text()
    if width and width > 0:
        right_w = right_plain.cell_len if right_items else 0
        if right_items and right_w + 4 <= width:
            budget = width - right_w - 4
            chosen: list[Text] = []
            used = 0
            for it in left_items:
                add = it.cell_len + (2 if chosen else 0)
                if used + add > budget:
                    break
                chosen.append(it)
                used += add
            left_plain = join_items(chosen)
            gap = max(2, width - left_plain.cell_len - right_w)
            out.append_text(left_plain)
            if right_items:
                out.append(" " * gap)
                out.append_text(right_plain)
            return out
        out.append_text(left_plain)
        if right_items:
            out.append("    ")
            out.append_text(right_plain)
        return out

    out.append_text(left_plain)
    if left_items and right_items:
        out.append("    ")
    out.append_text(right_plain)
    return out


class StatusBadge(Static):
    """Compact colored status pill.

    kind: "ok" (green), "warn" (amber), "error" (red), "accent" (teal), "muted" (gray).
    """

    DEFAULT_CSS = ""

    def __init__(self, text: str = "", kind: str = "muted", **kwargs: Any) -> None:
        super().__init__(text, **kwargs)
        safe_kind = kind if kind in ("ok", "warn", "error", "accent", "muted") else "muted"
        self.badge_kind = safe_kind
        self.add_class(f"badge-{safe_kind}")

    def update_badge(self, text: str, kind: str = "muted") -> None:
        self.badge_kind = kind if kind in ("ok", "warn", "error", "accent", "muted") else "muted"
        self.remove_class("badge-ok", "badge-warn", "badge-error", "badge-accent", "badge-muted")
        self.add_class(f"badge-{self.badge_kind}")
        self.update(text)


class MeterBar(Vertical):
    """Title + text value row with a Textual ProgressBar below.

    height of the whole widget is 3 lines (1 header + 1 bar + margins).
    """

    def __init__(self, title: str = "", total: float | None = 100.0, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._title = title
        self._total = total

    def compose(self) -> ComposeResult:
        with Horizontal(classes="meter-head"):
            yield Static(self._title, classes="meter-title", markup=False)
            yield Static("", classes="meter-text", markup=False)
        bar = ProgressBar(total=self._total or 100.0, show_percentage=False, show_eta=False)
        yield bar

    @property
    def bar(self) -> ProgressBar:
        return self.query_one(ProgressBar)

    def set_ratio(self, ratio: float | None, text: str = "", title: str | None = None) -> None:
        ratio_val = max(0.0, min(1.0, float(ratio or 0.0)))
        self.bar.total = 100.0
        self.bar.progress = ratio_val * 100.0
        self.query_one(".meter-text", Static).update(text)
        if title is not None:
            self.query_one(".meter-title", Static).update(title)

    def set_values(self, used: float | None, total: float | None, text: str | None = None, title: str | None = None) -> None:
        u = float(used or 0.0)
        t = float(total or 0.0)
        label = text if text is not None else (f"{u:.0f} / {t:.0f}" if t > 0 else f"{u:.0f}")
        self.set_ratio((u / t) if t > 0 else 0.0, label, title=title)


class StatCard(Vertical):
    """Bordered metric card with title, large value, optional Sparkline and subtitle.

    Public attributes:
      .sparkline -> Sparkline or None (present only when sparkline=True)
    Methods:
      .set_value(value: str, subtitle: str | None = None, kind: str | None = None)
      .set_sparkline(values: Sequence[float])
    kind for value coloring: "ok", "warn", "error", "accent", or None (default foreground).
    """

    def __init__(
        self,
        title: str = "",
        value: str = "-",
        subtitle: str = "",
        sparkline: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._initial_title = title
        self._initial_value = value
        self._initial_subtitle = subtitle
        self._want_sparkline = sparkline
        self.sparkline: Sparkline | None = None

    def compose(self) -> ComposeResult:
        yield Label(self._initial_title, classes="stat-title")
        yield Static(self._initial_value, classes="stat-value")
        if self._want_sparkline:
            self.sparkline = Sparkline([])
            yield self.sparkline
        yield Static(self._initial_subtitle, classes="stat-sub")

    def set_value(self, value: str, subtitle: str | None = None, kind: str | None = None) -> None:
        val = self.query_one(".stat-value", Static)
        val.update(value)
        for cls in ("ok", "warn", "error", "accent"):
            val.remove_class(cls)
        if kind in ("ok", "warn", "error", "accent"):
            val.add_class(kind)
        if subtitle is not None:
            self.query_one(".stat-sub", Static).update(subtitle)

    def set_sparkline(self, values: Sequence[float]) -> None:
        if self.sparkline is not None:
            data = [float(v) for v in values if isinstance(v, (int, float))]
            self.sparkline.data = data


class GpuCard(Vertical):
    """Card for one GPU: name, VRAM MeterBar (in bytes), and utilization/subtitle line."""

    def __init__(self, name: str = "GPU", index: int | str | None = None, **kwargs: Any) -> None:
        self.gpu_index = index
        super().__init__(**kwargs)
        self._initial_name = f"GPU {index}: {name}" if index is not None else name

    def compose(self) -> ComposeResult:
        yield Static(self._initial_name, classes="gpu-name")
        meter = MeterBar(title="VRAM")
        yield meter
        yield Static("", classes="gpu-sub")

    def update_gpu(
        self,
        name: str | None = None,
        used_bytes: float | None = None,
        total_bytes: float | None = None,
        util_pct: float | None = None,
        subtitle: str = "",
        index: int | str | None = None,
    ) -> None:
        label = name or "GPU"
        idx = self.gpu_index if index is None else index
        self.query_one(".gpu-name", Static).update(f"GPU {idx}: {label}" if idx is not None else label)
        text = f"{fmt_bytes(used_bytes)} / {fmt_bytes(total_bytes)}" if total_bytes else fmt_bytes(used_bytes)
        meter = self.query_one(MeterBar)
        meter.set_values(used_bytes, total_bytes, text=text, title="VRAM")
        sub_parts: list[str] = []
        if util_pct is not None:
            sub_parts.append(f"Util {util_pct:.0f}%")
        if subtitle:
            sub_parts.append(subtitle)
        self.query_one(".gpu-sub", Static).update(" | ".join(sub_parts) or "VRAM usage")
