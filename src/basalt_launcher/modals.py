"""Reusable modal dialogs for confirmations, choices, prompts, forms and help."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, OptionList, Select, Static
from textual.widgets.option_list import Option


class ConfirmModal(ModalScreen[bool]):
    """Yes/No confirmation dialog. Dismisses True on confirm, False on cancel/Escape."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("y", "confirm", "Confirm"),
        Binding("n", "cancel", "Cancel"),
    ]

    def __init__(
        self,
        title: str,
        message: str = "",
        confirm_label: str = "Confirm",
        cancel_label: str = "Cancel",
        danger: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._title = title
        self._message = message
        self._confirm_label = confirm_label
        self._cancel_label = cancel_label
        self._danger = danger

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog"):
            yield Static(self._title, classes="modal-title")
            yield Static(self._message, classes="modal-message")
            with Horizontal(classes="modal-buttons"):
                yield Button(self._cancel_label, id="cancel", variant="default")
                yield Button(self._confirm_label, id="confirm", variant="error" if self._danger else "primary")

    def on_mount(self) -> None:
        self.query_one("#confirm", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "confirm")

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class ChoiceModal(ModalScreen[Any]):
    """List of choices with keyboard/mouse selection. Dismisses chosen value or None.

    options: sequence of value strings or (value, label) tuples. Values may be any object.
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, options: Sequence[Any], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._title = title
        self._values: list[Any] = []
        labels: list[str] = []
        for i, item in enumerate(options):
            if isinstance(item, tuple) and len(item) == 2:
                val, label = item
            else:
                val, label = item, str(item)
            self._values.append(val)
            labels.append(str(label))
        self._labels = labels

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog"):
            yield Static(self._title, classes="modal-title")
            opts = [Option(label, id=f"opt-{i}") for i, label in enumerate(self._labels)]
            yield OptionList(*opts, id="choice-list")
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        lst = self.query_one("#choice-list", OptionList)
        if self._labels:
            lst.highlighted = 0
        lst.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        opt_id = event.option.id or ""
        if opt_id.startswith("opt-") and opt_id[4:].isdigit():
            idx = int(opt_id[4:])
            if 0 <= idx < len(self._values):
                self.dismiss(self._values[idx])

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class HelpModal(ModalScreen[None]):
    """Scrollable keyboard shortcut help overlay."""

    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("q", "close", "Close"),
        Binding("question_mark", "close", "Close"),
    ]

    def __init__(self, bindings: Sequence[tuple[str, str]] | None = None, title: str = "Keyboard shortcuts", extra_text: str = "", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._shortcut_rows = list(bindings or [])
        self._modal_title = title
        self._extra_text = extra_text

    def compose(self) -> ComposeResult:
        import textwrap

        key_width = 16
        desc_width = 50
        rows = []
        for key, desc in self._shortcut_rows:
            wrapped = textwrap.wrap(str(desc), width=desc_width) or [""]
            first = f"{str(key):<{key_width}}  {wrapped[0]}"
            rows.append(first)
            for cont in wrapped[1:]:
                rows.append(f"{'':<{key_width}}  {cont}")
        body = "\n".join(rows) if rows else "  Use Tab to move focus, arrows to navigate, Enter to activate."
        if self._extra_text:
            extra_lines: list[str] = []
            for para in str(self._extra_text).split("\n"):
                extra_lines.extend(textwrap.wrap(para, width=key_width + 2 + desc_width) or [""])
            body = body + "\n\n" + "\n".join(extra_lines)
        with Vertical(classes="modal-dialog tall-dialog"):
            yield Static(self._modal_title, classes="modal-title", markup=False)
            with VerticalScroll(id="help-scroll"):
                yield Static(body, markup=False, id="help-body")
            with Horizontal(classes="modal-buttons"):
                yield Button("Close", id="close", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class TextPromptModal(ModalScreen[str | None]):
    """Single-line text input dialog. Dismisses entered string or None on cancel.

    validate callback: given text, return error string to block submission or None when valid.
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(
        self,
        title: str,
        label: str = "",
        initial: str = "",
        placeholder: str = "",
        validate: Callable[[str], str | None] | None = None,
        confirm_label: str = "OK",
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._title = title
        self._label = label
        self._initial = initial
        self._placeholder = placeholder
        self._validate = validate
        self._confirm_label = confirm_label

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog"):
            yield Static(self._title, classes="modal-title")
            if self._label:
                yield Static(self._label, classes="modal-help")
            yield Input(value=self._initial, placeholder=self._placeholder, id="prompt-input")
            yield Static("", classes="modal-error", id="prompt-error")
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel", id="cancel")
                yield Button(self._confirm_label, id="confirm", variant="primary")

    def on_mount(self) -> None:
        inp = self.query_one("#prompt-input", Input)
        inp.focus()
        inp.cursor_position = len(inp.value)

    def _try_submit(self) -> None:
        value = self.query_one("#prompt-input", Input).value
        if self._validate is not None:
            err = self._validate(value)
            if err:
                self.query_one("#prompt-error", Static).update(err)
                return
        self.dismiss(value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._try_submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "confirm":
            self._try_submit()
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


@dataclass
class FormField:
    """Field descriptor for FormModal.

    kind: "text", "int", "float", "bool", or "select".
    For select: options is sequence of strings or (label, value) pairs.
    Empty numeric input yields None (meaning unset) instead of raising.
    """

    key: str
    label: str
    value: Any = None
    kind: str = "text"
    options: Sequence[Any] = ()
    help_text: str = ""
    placeholder: str = ""


class FormModal(ModalScreen[dict[str, Any] | None]):
    """Form dialog built from FormField specs. Dismisses dict of values or None."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(
        self,
        title: str,
        fields: Sequence[FormField],
        submit_label: str = "Save",
        validate: Callable[[dict[str, Any]], str | None] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._title = title
        self._fields = list(fields)
        self._submit_label = submit_label
        self._validate = validate

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog tall-dialog"):
            yield Static(self._title, classes="modal-title", markup=False)
            with VerticalScroll(classes="form-scroll"):
                for f in self._fields:
                    with Vertical(classes="form-field"):
                        yield Label(f.label, classes="form-label")
                        if f.kind == "bool":
                            yield Checkbox("", value=bool(f.value), id=f"field-{f.key}")
                        elif f.kind == "select":
                            opts: list[tuple[Any, Any]] = []
                            for o in f.options:
                                if isinstance(o, tuple) and len(o) == 2:
                                    opts.append((str(o[0]), o[1]))
                                else:
                                    opts.append((str(o), o))
                            vals = [v for _, v in opts]
                            sel_value = f.value if f.value in vals else (vals[0] if vals and f.value is None else Select.NULL)
                            yield Select(opts, value=sel_value, allow_blank=True, prompt="(unset)", id=f"field-{f.key}")
                        else:
                            text_val = "" if f.value is None else str(f.value)
                            yield Input(value=text_val, placeholder=f.placeholder, id=f"field-{f.key}")
                        if f.help_text:
                            yield Static(f.help_text, classes="form-help")
            yield Static("", classes="modal-error", id="form-error")
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel", id="cancel")
                yield Button(self._submit_label, id="submit", variant="primary")

    def on_mount(self) -> None:
        first = self.query("Input, Select, Checkbox").first(Input)
        if first is not None:
            first.focus()

    def _collect(self) -> dict[str, Any] | None:
        out: dict[str, Any] = {}
        for f in self._fields:
            widget = self.query_one(f"#field-{f.key}")
            if isinstance(widget, Checkbox):
                out[f.key] = bool(widget.value)
            elif isinstance(widget, Select):
                out[f.key] = None if widget.value is Select.NULL else widget.value
            else:
                raw = widget.value.strip()
                if f.kind in ("int", "float"):
                    if not raw:
                        out[f.key] = None
                        continue
                    try:
                        out[f.key] = int(raw) if f.kind == "int" else float(raw)
                    except ValueError:
                        self.query_one("#form-error", Static).update(f"{f.label}: enter a valid {'whole number' if f.kind == 'int' else 'number'} (or leave blank to unset).")
                        return None
                    if f.kind == "int" and isinstance(out[f.key], float):
                        self.query_one("#form-error", Static).update(f"{f.label}: enter a whole number.")
                        return None
                else:
                    out[f.key] = raw
        return out

    def _try_submit(self) -> None:
        values = self._collect()
        if values is None:
            return
        if self._validate is not None:
            err = self._validate(values)
            if err:
                self.query_one("#form-error", Static).update(err)
                return
        self.dismiss(values)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._try_submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "submit":
            self._try_submit()
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class KeyValueEditModal(ModalScreen[Any]):
    """Edit a single setting value with type-appropriate input.

    Dismisses:
      - parsed value (str/int/float/bool) on Save
      - KeyValueEditModal.CLEAR sentinel string when Clear clicked
      - None on Cancel/Escape
    """

    CLEAR = "__clear_value__"
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(
        self,
        key: str,
        value: Any = None,
        value_type: str = "string",
        choices: Sequence[Any] = (),
        default: Any = None,
        help_text: str = "",
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._key = key
        self._value = value
        self._value_type = value_type
        self._choices = list(choices)
        self._default = default
        self._help_text = help_text

    def compose(self) -> ComposeResult:
        default_note = f" (default: {self._default})" if self._default is not None else ""
        with Vertical(classes="modal-dialog"):
            yield Static(f"Edit {self._key}{default_note}", classes="modal-title")
            if self._help_text:
                yield Static(self._help_text, classes="modal-help")
            if self._value_type in ("boolean", "switch") and not self._choices:
                yield Checkbox("Enabled (true)", value=bool(self._value), id="kv-check")
            elif self._choices:
                opts = [(str(c), c) for c in self._choices]
                vals = [c for _, c in opts]
                v = self._value if self._value in vals else Select.NULL
                yield Select(opts, value=v, allow_blank=True, id="kv-select")
            else:
                initial = "" if self._value is None else str(self._value)
                yield Input(value=initial, id="kv-input")
            yield Static("", classes="modal-error", id="kv-error")
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel", id="cancel")
                yield Button("Clear", id="clear")
                yield Button("Save", id="save", variant="primary")

    def on_mount(self) -> None:
        for sel in ("#kv-input", "#kv-select", "#kv-check"):
            found = self.query(sel)
            if found:
                found.first().focus()
                break

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        bid = event.button.id
        if bid == "cancel":
            self.dismiss(None)
            return
        if bid == "clear":
            self.dismiss(self.CLEAR)
            return
        if self.query("#kv-check"):
            self.dismiss(bool(self.query_one("#kv-check", Checkbox).value))
            return
        if self.query("#kv-select"):
            val = self.query_one("#kv-select", Select).value
            self.dismiss(None if val is Select.NULL else val)
            return
        raw = self.query_one("#kv-input", Input).value.strip()
        if not raw:
            self.dismiss(None if self._value_type in ("int", "float") else "")
            return
        if self._value_type in ("int", "float"):
            try:
                val = int(raw) if self._value_type == "int" else float(raw)
            except ValueError:
                self.query_one("#kv-error", Static).update("Enter a valid number (or blank to unset).")
                return
            self.dismiss(val)
            return
        self.dismiss(raw)

    def action_cancel(self) -> None:
        self.dismiss(None)
