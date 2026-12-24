"""Management view: DashboardView."""

from typing import Any

from textual.widget import Widget


class DashboardView(Widget):
    """Widget view placed inside ContentSwitcher or a test HostApp.

    Must expose refresh_data() to trigger a non-blocking refresh.
    """

    DEFAULT_CSS = ""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)

    def refresh_data(self) -> None:
        raise NotImplementedError
