"""Custom Basalt color theme and shared CSS loader."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from textual.theme import Theme

if THEMING_CHECKING := TYPE_CHECKING:
    from textual.app import App

BASALT_DARK_NAME = "basalt-dark"

# Shared hex tokens for programmatic Text styles (key chips, markdown markers).
KEYBAR_BG = "#0a0e16"
KEY_CHIP_BG = "#1f2d44"
KEY_CHIP_FG = "#5eead4"
KEY_LABEL_FG = "#cbd5e1"
KEY_SEP_FG = "#334155"
MD_MARKER_FG = "#8b9bb4"
MD_BOLD_FG = "#f8fafc"
MD_CODE_FG = "#5eead4"
MD_CODE_BG = "#162233"
MD_FENCE_FG = "#7dd3fc"
MD_BLOCK_FG = "#a5d6ff"
MD_BLOCK_BG = "#0f1826"
MD_LINK_FG = "#60a5fa"


def basalt_dark_theme() -> Theme:
    return Theme(
        name=BASALT_DARK_NAME,
        primary="#2dd4bf",
        secondary="#60a5fa",
        accent="#f59e0b",
        warning="#fbbf24",
        error="#fb7185",
        success="#34d399",
        foreground="#e6edf7",
        background="#0b0f17",
        surface="#131a26",
        panel="#1b2536",
        boost="#233048",
        dark=True,
        variables={
            "boost": "#233048",
            "border": "#475569",
            "border-blurred": "#2e3c54",
            "text-muted": "#8b9bb4",
            "text-disabled": "#55647c",
            "block-cursor-background": "#253a5a",
            "block-cursor-foreground": "#f8fafc",
            "block-cursor-text-style": "bold",
            "block-cursor-blurred-background": "#1b2940",
            "block-cursor-blurred-foreground": "#dbe7ff",
            "block-cursor-blurred-text-style": "none",
            "block-hover-background": "#1d2b42",
            "input-background": "#0e1522",
            "input-cursor-background": "#2dd4bf",
            "input-cursor-foreground": "#0b0f17",
            "input-cursor-text-style": "none",
            "input-selection-background": "#2dd4bf44",
            "scrollbar": "#2b3a52",
            "scrollbar-hover": "#3f5478",
            "scrollbar-active": "#2dd4bf",
            "scrollbar-background": "#131a26",
            "button-color-foreground": "#042f2a",
            "button-focus-text-style": "bold",
        },
    )


def register_themes(app: App) -> None:
    app.register_theme(basalt_dark_theme())
    app.theme = BASALT_DARK_NAME


@lru_cache(maxsize=1)
def load_global_css() -> str:
    path = Path(__file__).with_name("styles.tcss")
    return path.read_text(encoding="ascii") if path.is_file() else ""
