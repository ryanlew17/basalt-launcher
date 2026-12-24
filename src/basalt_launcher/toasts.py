"""Modern non-overlapping toast rack with smooth enter and exit animations."""

from __future__ import annotations

from typing import Any

from textual.geometry import Offset
from textual.notifications import Notifications
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets._toast import Toast, ToastHolder, ToastRack
from textual.css.query import NoMatches

ENTER_DURATION = 0.24
EXIT_DURATION = 0.18
EXIT_FALLBACK_DELAY = 0.45
RACK_TOP_OFFSET = 6
RACK_RIGHT_GUTTER = 2


class ModernToastRack(ToastRack):
    """Floating toast rack in the top-right corner below header and tabs.

    dock is disabled and the rack sizes itself tightly to the widest toast so
    its bounding box never covers unrelated panels or intercepts their clicks.
    Uses plain Toast widgets (preserving their timer and click-to-dismiss logic)
    and wraps each instance's remove() so expiry, click and rack pruning all run
    a smooth fade/slide-out animation before removing the holder.
    """

    def show(self, notifications: Notifications) -> None:
        self.display = bool(notifications)
        for toast in list(self.query(Toast)):
            self._ensure_wrapped(toast)
            if toast._notification not in notifications:
                self._dismiss(toast)

        new_toasts: list[Any] = []
        for notification in notifications:
            try:
                self.get_child_by_id(self._toast_id(notification))
            except NoMatches:
                if not notification.has_expired:
                    new_toasts.append(notification)

        if new_toasts:
            self.mount_all(
                ToastHolder(Toast(n), id=self._toast_id(n))
                for n in new_toasts
            )
            for toast in self.query(Toast):
                self._ensure_wrapped(toast)
        self.call_after_refresh(self._position_rack)

    def _position_rack(self) -> None:
        try:
            if not self.is_mounted or not self.display:
                return
            width = self.screen.size.width or self.app.size.width
            self_w = self.size.width
            x = max(0, width - self_w - RACK_RIGHT_GUTTER)
            new_off = Offset(x, RACK_TOP_OFFSET)
            if self.absolute_offset != new_off:
                self.absolute_offset = new_off
                self.refresh(layout=True)
        except Exception:
            pass

    def on_resize(self) -> None:
        self._position_rack()

    def _sync_display(self) -> None:
        try:
            if not self.is_mounted:
                return
            if not list(self.query(Toast)):
                self.display = False
            else:
                self._position_rack()
        except Exception:
            pass

    def _dismiss(self, toast: Toast) -> None:
        dismiss_fn = getattr(toast, "_basalt_dismiss", None)
        if callable(dismiss_fn):
            dismiss_fn()
        else:
            try:
                toast.remove()
            except Exception:
                pass

    def _ensure_wrapped(self, toast: Toast) -> None:
        if getattr(toast, "_basalt_wrapped", False):
            return
        toast._basalt_wrapped = True
        holder = toast.parent if isinstance(toast.parent, ToastHolder) else None
        orig_toast_remove = toast.remove
        orig_holder_remove = holder.remove if holder is not None else None
        state: dict[str, Any] = {"dismissing": False, "removed": False, "timer": None}

        def finish_remove() -> None:
            if state["removed"]:
                return
            state["removed"] = True
            timer = state.get("timer")
            if timer is not None:
                try:
                    timer.stop()
                except Exception:
                    pass
            try:
                if orig_holder_remove is not None:
                    orig_holder_remove()
                else:
                    orig_toast_remove()
            except Exception:
                pass
            try:
                self.call_after_refresh(self._sync_display)
            except Exception:
                pass

        def dismiss() -> None:
            if state["dismissing"]:
                return
            state["dismissing"] = True
            try:
                toast.animate("offset", Offset(0, -1), duration=EXIT_DURATION, easing="out_cubic")
                self.app.animator.animate(
                    toast.styles,
                    "opacity",
                    0.0,
                    duration=EXIT_DURATION - 0.02,
                    easing="out_cubic",
                    on_complete=finish_remove,
                )
                state["timer"] = self.set_timer(EXIT_FALLBACK_DELAY, finish_remove)
            except Exception:
                finish_remove()

        def wrapped_remove(*args: Any, **kwargs: Any) -> None:
            dismiss()

        toast._basalt_dismiss = dismiss
        toast.remove = wrapped_remove  # type: ignore[method-assign]
        if holder is not None:
            holder.remove = wrapped_remove  # type: ignore[method-assign]

        try:
            toast.styles.opacity = 0.0
            toast.styles.offset = (0, -2)
            toast.animate("offset", Offset(0, 0), duration=ENTER_DURATION, easing="out_cubic")
            self.app.animator.animate(
                toast.styles,
                "opacity",
                1.0,
                duration=ENTER_DURATION - 0.02,
                easing="out_cubic",
            )
        except Exception:
            try:
                toast.styles.opacity = 1.0
            except Exception:
                pass


class MainScreen(Screen):
    """Default screen whose toast rack uses ModernToastRack."""

    def _extend_compose(self, widgets: list[Widget]) -> None:
        super()._extend_compose(widgets)
        for i, widget in enumerate(widgets):
            if type(widget) is ToastRack:
                widgets[i] = ModernToastRack(id=widget.id or "textual-toastrack")


def polish_toast_rack(rack: ToastRack) -> None:
    """Give a plain ToastRack (e.g. on modal screens) the ModernToastRack behavior."""
    from types import MethodType

    if isinstance(rack, ModernToastRack) or getattr(rack, "_basalt_rack_polished", False):
        return
    rack._basalt_rack_polished = True  # type: ignore[attr-defined]
    for name in ("show", "_position_rack", "_sync_display", "_dismiss", "_ensure_wrapped"):
        setattr(rack, name, MethodType(getattr(ModernToastRack, name), rack))
