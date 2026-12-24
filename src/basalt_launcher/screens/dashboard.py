"""Management view: DashboardView."""

from typing import Any

from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import Static


class DashboardView(Widget):
    """DashboardView placeholder implementing the View interface contract."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.styles.height = "1fr"
        self.styles.width = "1fr"

    def compose(self) -> ComposeResult:
        yield Static("DashboardView placeholder", id="dashboard-placeholder")

    def refresh_data(self) -> None:
        pass

    def set_active(self, active: bool) -> None:
        pass

    def handle_shortcut(self, key: str) -> bool:
        return False

    def key_hints(self) -> list[tuple[str, str]]:
        return []

    def focus_default(self) -> None:
        self.focus()
