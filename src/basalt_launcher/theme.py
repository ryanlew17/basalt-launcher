"""Custom Basalt color theme and shared CSS loader."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from textual.theme import Theme

if THEMING_CHECKING := TYPE_CHECKING:
    from textual.app import App

BASALT_DARK_NAME = "basalt-dark"


def basalt_dark_theme() -> Theme:
    return Theme(
        name=BASALT_DARK_NAME,
        primary="#2dd4bf",
        secondary="#38bdf8",
        accent="#fb923c",
        warning="#fbbf24",
        error="#f87171",
        success="#34d399",
        foreground="#e2e8f0",
        background="#0f131a",
        surface="#171c26",
        panel="#1e2633",
        boost="#253042",
        dark=True,
        variables={
            "block-hover-background": "#263244",
            "input-background": "#111722",
        },
    )


def register_themes(app: App) -> None:
    app.register_theme(basalt_dark_theme())
    app.theme = BASALT_DARK_NAME


@lru_cache(maxsize=1)
def load_global_css() -> str:
    path = Path(__file__).with_name("styles.tcss")
    return path.read_text(encoding="ascii") if path.is_file() else ""
