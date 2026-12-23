"""Annotation forms and compact candidate score guidance for the Qt workspace."""

import html
import sys

from pymol.Qt import QtCore, QtWidgets

from .qt_widgets import ColumnPicker, qt_enum
from .panel_style import ElidedLabel, shortcut_keycap
from .review_config import clearing_choices, decode_value, encode_value, validate_fields, validate_score_config


_SAVE_CLICK = "Command+click" if sys.platform == "darwin" else "Ctrl+click"
_SAVE_SHORTCUT = "Cmd+S" if sys.platform == "darwin" else "Ctrl+S"
_SHORTCUT_MODIFIER = "Option" if sys.platform == "darwin" else "Alt"
CHOICE_KEYS = "QWERASDFZXCV"


class ChoicePicker(ColumnPicker):
    advanceRequested = QtCore.Signal()

    def __init__(self, parent=None, *, keys=()):
        super().__init__(parent)
        self.keys = keys
        self.search.setPlaceholderText("Search choices")
        self.setToolTip(f"Select choices; {_SAVE_CLICK} a choice to save and go to the next candidate.")
        self._pressed_choice = None
        self._apply_next = False
        self.items.viewport().installEventFilter(self)
        self.apply_button.installEventFilter(self)
        self.apply_button.setToolTip(f"Apply choices; {_SAVE_CLICK} to save and go to the next candidate.")

    def set_columns(self, columns, selected=()):
        super().set_columns(columns, selected)
        for index, key in enumerate(self.keys):
            if index < self.items.count():
                self.items.item(index).setIcon(shortcut_keycap(key))
        self.setText(", ".join(self._selected) or "Choose values…")

    def _count(self, *args):
        self.count_label.setText(f"{len(self._choices())} selected")

    def _apply(self, advance=False):
        advance = bool(advance or self._apply_next)
        self._apply_next = False
        super()._apply()
        self.setText(", ".join(self._selected) or "Choose values…")
        if advance:
            self.advanceRequested.emit()

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
            advance = bool(event.modifiers() & QtCore.Qt.ControlModifier) and not bool(event.modifiers() & QtCore.Qt.ShiftModifier)
            if obj is self.apply_button:
                self._apply_next = advance
            elif obj is self.items.viewport():
                item = self.items.itemAt(event.pos())
                if item is not None:
                    self._pressed_choice = (item, advance)
                    return True
        if (obj is self.apply_button and event.type() == QtCore.QEvent.MouseButtonRelease
                and not self.apply_button.rect().contains(event.pos())):
            self._apply_next = False
        if (obj is self.items.viewport() and event.type() == QtCore.QEvent.MouseButtonRelease
                and event.button() == QtCore.Qt.LeftButton and self._pressed_choice is not None):
            item, advance = self._pressed_choice
            self._pressed_choice = None
            if item is self.items.itemAt(event.pos()):
                item.setCheckState(QtCore.Qt.Unchecked if item.checkState() == QtCore.Qt.Checked else QtCore.Qt.Checked)
                if advance:
                    self._apply(advance=True)
            return True
        return super().eventFilter(obj, event)


class _AnnotationScrollArea(QtWidgets.QScrollArea):
    """Reserve space for common forms and scroll larger field sets."""

    def sizeHint(self):
        hint = super().sizeHint()
        hint.setHeight(self.widget().sizeHint().height() + 2 * self.frameWidth())
        return hint

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        hint.setHeight(max(38, min(self.widget().sizeHint().height(), 200)))
        return hint

    def eventFilter(self, watched, event):
        if watched is self.widget() and event.type() == QtCore.QEvent.LayoutRequest:
            self.updateGeometry()
        return super().eventFilter(watched, event)


class _ChoiceButton(QtWidgets.QPushButton):
    def paintEvent(self, event):
        option = QtWidgets.QStyleOptionButton()
        self.initStyleOption(option)
        painter = QtWidgets.QStylePainter(self)
        style = QtWidgets.QStyle
        rect = self.style().subElementRect(style.SE_PushButtonContents, option, self)
        width = rect.width() - (option.iconSize.width() + 4 if not option.icon.isNull() else 0)
        option.text = self.fontMetrics().elidedText(option.text, QtCore.Qt.ElideMiddle, max(0, width))
        painter.drawControl(style.CE_PushButton, option)


class ChoiceButtons(QtWidgets.QWidget):
    chosen = QtCore.Signal(str, bool)

    def __init__(self, choices, *, keys=()):
        super().__init__()
        self._choices = list(choices)
        self._keys = tuple(keys)
        self.buttons = []
        self.columns = 0
        row = QtWidgets.QGridLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        for index, choice in enumerate(choices):
            button = _ChoiceButton(choice, self)
            button.setProperty("role", "choice")
            button.setAutoDefault(False)
            button.setCheckable(True)
            button.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
            tip = f"{choice} · Select again to clear."
            if index < len(keys):
                key = keys[index]
                binding = f"{key} or {_SHORTCUT_MODIFIER}+{key}" if key.isdigit() else key
                tip = f"{binding} · {tip}"
                button.setIcon(shortcut_keycap(key))
                button.setIconSize(QtCore.QSize(16, 16))
            button.setProperty("choiceHint", tip)
            button.setToolTip(f"{tip} {_SAVE_CLICK} to save and advance.")
            button.clicked.connect(lambda checked, value=choice: self.chosen.emit(value, checked))
            self.buttons.append(button)
        self.previous = ElidedLabel()
        self.previous.setProperty("role", "muted")
        self.previous.hide()
        self._arrange()

    def set_quick_save_tooltips(self, quick_save):
        action = (
            "Click to save; Shift+click to stage draft. Select again to clear."
            if quick_save
            else "Click to stage draft (click Save to apply). Select again to clear."
        )
        for index, (button, choice) in enumerate(zip(self.buttons, self._choices)):
            tip = f"{choice} · {action}"
            if index < len(self._keys):
                key = self._keys[index]
                binding = f"{key} or {_SHORTCUT_MODIFIER}+{key}" if key.isdigit() else key
                tip = f"{binding} · {tip}"
            button.setToolTip(tip)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self):
        grid = self.layout()
        gap = grid.spacing()
        widest = max(button.sizeHint().width() for button in self.buttons)
        limit = min(4, len(self.buttons))
        columns = max(1, min(limit, (self.width() + gap) // (widest + gap)))
        if len(self.buttons) == 4 and columns == 3:
            columns = 2
        if columns == self.columns:
            return
        for col in range(max(columns, self.columns)):
            grid.setColumnStretch(col, int(col < columns))
        self.columns = columns
        for index, button in enumerate(self.buttons):
            grid.addWidget(button, index // columns, index % columns)
        rows = (len(self.buttons) + columns - 1) // columns
        grid.addWidget(self.previous, rows, 0, 1, columns)

    def set_choices(self, selected):
        visible = {button.text() for button in self.buttons}
        for button in self.buttons:
            button.setChecked(button.text() in selected)
        older = [value for value in selected if value not in visible]
        text = "Saved: " + ", ".join(older) if older else ""
        self.previous.setText(text)
        self.previous.setToolTip(text)
        self.previous.setVisible(bool(older))


class AnnotationForm(QtWidgets.QWidget):
    changed = QtCore.Signal()
    fieldChosen = QtCore.Signal(str, str)
    saveRequested = QtCore.Signal()
    advanceRequested = QtCore.Signal()
    useDisplayedRequested = QtCore.Signal()

    def __init__(self, fields, parent=None):
        super().__init__(parent)
        self.setObjectName("annotationForm")
        self.fields = validate_fields(fields)
        self.editors, self.values, self.primary_buttons = {}, {}, []
        self.choice_keys = {}
        self.saved_values = {}
        self.dirty = set()
        self.required_filled = {}
        self._loading = False
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.target_banner = QtWidgets.QFrame(self)
        self.target_banner.setObjectName("targetBanner")
        banner_layout = QtWidgets.QHBoxLayout(self.target_banner)
        banner_layout.setContentsMargins(8, 4, 6, 4)
        banner_layout.setSpacing(6)
        self.target_label = ElidedLabel("Annotate the displayed candidate", self.target_banner)
        self.target_label.setAccessibleName("Annotation target")
        self.use_displayed_button = QtWidgets.QPushButton("Use displayed", self.target_banner)
        self.use_displayed_button.setAutoDefault(False)
        self.use_displayed_button.setProperty("role", "compact")
        self.use_displayed_button.setToolTip("Select the candidate currently shown in 3D")
        self.use_displayed_button.clicked.connect(self.useDisplayedRequested)
        banner_layout.addWidget(self.target_label, 1)
        banner_layout.addWidget(self.use_displayed_button, 0)
        self.target_banner.hide()
        layout.addWidget(self.target_banner)
        content = QtWidgets.QWidget()
        form = self.content_layout = QtWidgets.QVBoxLayout(content)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(5)
        self.optional_content = QtWidgets.QWidget()
        optional = QtWidgets.QVBoxLayout(self.optional_content)
        optional.setContentsMargins(0, 0, 0, 0)
        optional.setSpacing(5)
        self.optional_fields = set()
        letters = iter(CHOICE_KEYS)
        for index, field in enumerate(self.fields):
            keys = []
            for position, choice in enumerate(field["values"]):
                key = str(position + 1) if index == 0 and position < 9 else next(letters, None)
                if key is None:
                    break
                keys.append(key)
                self.choice_keys[key] = (field["name"], choice)
            editor = self._editor(field, index == 0, keys)
            self.editors[field["name"]] = editor
            collapsed = index != 0 and not field["required"] and field["type"] == "text"
            section = optional if collapsed else form
            if collapsed:
                self.optional_fields.add(field["name"])
            title = field["name"].replace("_", " ").capitalize()
            label = ElidedLabel(title + (" *" if field["required"] else ""))
            label.setToolTip(title + (" (required)" if field["required"] else ""))
            label.setBuddy(editor)
            label.setProperty("role", "muted")
            label.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Preferred)
            label.setFixedWidth(92)
            field_row = QtWidgets.QHBoxLayout()
            field_row.addWidget(label)
            field_row.addWidget(editor, 1)
            section.addLayout(field_row)
        self.optional_toggle = QtWidgets.QPushButton("+ Add note" if self.optional_fields == {"notes"} else "+ More fields")
        self.optional_toggle.setAutoDefault(False)
        self.optional_toggle.setCheckable(True)
        self.optional_toggle.setProperty("role", "compact")
        self.optional_toggle.toggled.connect(self.optional_content.setVisible)
        self.optional_toggle.clicked.connect(self._reveal_optional_fields)
        self.optional_toggle.setVisible(bool(self.optional_fields))
        self.optional_content.hide()
        form.addWidget(self.optional_content)
        form.addStretch()
        scroll = self.scroll = _AnnotationScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setWidget(content)
        scroll.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Maximum)
        layout.addWidget(scroll)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(4)
        self.save_button = QtWidgets.QPushButton("Save and next")
        self.save_button.setProperty("role", "primary")
        self.save_button.setMinimumWidth(132)
        self.save_button.setAutoDefault(False)
        self.save_button.setToolTip(f"Save annotation ({_SAVE_SHORTCUT})")
        self.save_button.clicked.connect(self.saveRequested)
        self.options_button = QtWidgets.QToolButton(self)
        self.options_button.setText("Fields")
        self.options_button.setAccessibleName("Annotation options")
        self.options_button.setToolTip("Annotation fields & review options")
        self.options_button.setProperty("role", "compact")
        self.options_button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.hint_label = ElidedLabel()
        self.hint_label.setProperty("role", "muted")
        self.hint_label.ensurePolished()
        self.hint_label.setMinimumWidth(self.hint_label.fontMetrics().horizontalAdvance("Not saved"))
        self.score_button = QtWidgets.QPushButton("Scores")
        self.score_button.setAutoDefault(False)
        self.score_button.setCheckable(True)
        self.score_button.setChecked(True)
        self.score_button.setProperty("role", "compact")
        self.score_button.setToolTip("Show or hide candidate scores")
        row.addWidget(self.score_button)
        row.addWidget(self.options_button)
        row.addWidget(self.optional_toggle)
        self.hint_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        row.addWidget(self.hint_label, 1)
        row.addSpacing(4)
        row.addWidget(self.save_button)
        layout.addLayout(row)
        # Keep saving beside the fields instead of at an auto-hidden taskbar edge.
        layout.addStretch(1)

    def _reveal_optional_fields(self, checked):
        if checked:
            QtCore.QTimer.singleShot(0, self._scroll_to_optional_fields)

    def _scroll_to_optional_fields(self):
        self.scroll.ensureWidgetVisible(self.optional_content, 0, 0)

    def set_target_banner(self, text, *, visible, show_use_displayed=True):
        self.target_label.setText(text)
        self.target_label.setToolTip(text)
        self.use_displayed_button.setVisible(bool(visible and show_use_displayed))
        self.target_banner.setVisible(bool(visible))

    def update_primary_tooltips(self, *, quick_save):
        if not self.fields:
            return
        primary = self.fields[0]
        editor = self.editors.get(primary["name"])
        if primary["type"] == "single" and isinstance(editor, ChoiceButtons):
            editor.set_quick_save_tooltips(quick_save)

    def update_choice_hints(self, on_displayed):
        hint = (f"{_SAVE_CLICK} to save and advance." if on_displayed
                else "Choices stay in the draft until you save the selection.")
        for editor in self.editors.values():
            if isinstance(editor, ChoiceButtons):
                for button in editor.buttons:
                    base = button.property("choiceHint")
                    if base:
                        button.setToolTip(f"{base} {hint}")

    def _editor(self, field, primary, keys):
        name, kind = field["name"], field["type"]
        self.values[name] = [] if kind == "multiple" else ""
        if kind == "text":
            editor = QtWidgets.QLineEdit()
            editor.setPlaceholderText("Enter " + name.replace("_", " "))
            editor.textEdited.connect(lambda value, key=name: self._change(key, value))
        elif not primary or (kind == "single" and len(field["values"]) <= 6 and max(map(len, field["values"])) <= 24):
            editor = ChoiceButtons(field["values"], keys=keys)
            if primary:
                self.primary_buttons = editor.buttons
                if kind == "single":
                    editor.set_quick_save_tooltips(False)
            if kind == "multiple":
                editor.chosen.connect(lambda value, checked: self._toggle_choice(field, value, checked))
            else:
                editor.chosen.connect(lambda value, checked: self.fieldChosen.emit(name, value if checked else ""))
        elif kind == "multiple":
            editor = ChoicePicker(keys=keys)
            editor.set_columns(field["values"])
            editor.selectionChanged.connect(lambda value, key=name: self._change(key, value))
            editor.advanceRequested.connect(self.advanceRequested)
        else:
            editor = QtWidgets.QComboBox()
            editor.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            editor.setMinimumContentsLength(12)
            editor.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            editor.addItem("Choose…", "")
            for index, value in enumerate(field["values"]):
                editor.addItem(value, value)
                if index < len(keys):
                    editor.setItemIcon(index + 1, shortcut_keycap(keys[index]))
            editor.activated.connect(lambda _index: self.toggle_choice(name, editor.currentData() or ""))
        return editor

    def toggle_choice(self, name, value):
        field = next(item for item in self.fields if item["name"] == name)
        current = self.values[name]
        editor = self.editors[name]
        if isinstance(editor, ChoiceButtons) and value in field["values"]:
            self.scroll.ensureWidgetVisible(editor.buttons[field["values"].index(value)], 0, 2)
        if field["type"] == "multiple":
            self._toggle_choice(field, value, value not in current)
        else:
            self.fieldChosen.emit(name, "" if value == current else value)

    def _toggle_choice(self, field, value, checked):
        selected = set(self.values[field["name"]])
        (selected.add if checked else selected.discard)(value)
        self.set_value(field, [choice for choice in field["values"] if choice in selected], dirty=True)
        modifiers = QtWidgets.QApplication.keyboardModifiers()
        if modifiers & QtCore.Qt.ControlModifier and not modifiers & QtCore.Qt.ShiftModifier:
            self.advanceRequested.emit()

    def _change(self, name, value):
        if self._loading:
            return
        self.values[name] = value
        if name in self.saved_values and self.saved_values[name] == value:
            self.dirty.discard(name)
        else:
            self.dirty.add(name)
        self.changed.emit()

    def set_value(self, field, value, dirty=False):
        name = field["name"]
        editor = self.editors[name]
        self._loading = True
        try:
            self.values[name] = value
            if field["type"] == "text":
                editor.setText(str(value))
            elif isinstance(editor, ChoiceButtons):
                editor.set_choices(value if field["type"] == "multiple" else [value] if value else [])
            elif field["type"] == "multiple":
                editor.set_columns(field["values"], value)
            elif isinstance(editor, QtWidgets.QComboBox):
                index = editor.findData(value)
                if index < 0 and value:
                    editor.addItem(str(value) + " (saved)", value)
                    index = editor.count() - 1
                editor.setCurrentIndex(max(0, index))
            else:
                for button, choice in zip(self.primary_buttons, field["values"]):
                    button.setChecked(value == choice)
        finally:
            self._loading = False
        if dirty:
            self._change(name, value)

    def load_annotations(self, values, mixed=(), drafts=None, required_filled=None):
        self.dirty.clear()
        self.required_filled = dict(required_filled or {})
        self.hint_label.setText("Mixed values" if mixed else "")
        optional_visible = False
        for field in self.fields:
            self.set_value(field, decode_value(field, values.get(field["name"])))
            editor = self.editors[field["name"]]
            if isinstance(editor, QtWidgets.QLineEdit):
                editor.setPlaceholderText("Mixed values" if field["name"] in mixed else "Enter " + field["name"].replace("_", " "))
            if field["name"] in self.optional_fields and (self.values[field["name"]] or field["name"] in mixed):
                optional_visible = True
        self.saved_values = {key: value for key, value in self.values.items() if key not in mixed}
        for field in self.fields:
            if drafts and field["name"] in drafts:
                self.set_value(field, decode_value(field, drafts[field["name"]]), dirty=True)
                if field["name"] in self.optional_fields:
                    optional_visible = True
        self.optional_toggle.setChecked(optional_visible)
        if self.dirty:
            self.hint_label.setText("Not saved")

    def can_save(self):
        return bool(self.dirty) and (self.clearing_choices() or not self.required_missing())

    def clearing_choices(self):
        return clearing_choices(self.fields, {name: self.values[name] for name in self.dirty})

    def required_missing(self):
        missing = []
        for field in self.fields:
            name = field["name"]
            if field["required"]:
                value = self.values[name]
                present = bool(value) if isinstance(value, list) else bool(value.strip())
                filled = present if name in self.dirty else self.required_filled.get(name, present)
                if not filled:
                    missing.append(name)
        return missing

    def updates(self):
        return {field["name"]: encode_value(field, self.values[field["name"]])
                for field in self.fields if field["name"] in self.dirty}


class AnnotationFieldsDialog(QtWidgets.QDialog):
    def __init__(self, fields, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Annotation fields")
        self.resize(680, 390)
        layout = QtWidgets.QVBoxLayout(self)
        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Field", "Type", "Required", "Choices"])
        self.table.horizontalHeaderItem(3).setToolTip("Separate choices with semicolons.")
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setDefaultSectionSize(36)
        for column, width in enumerate((170, 202, 100, 180)):
            self.table.setColumnWidth(column, width)
        layout.addWidget(self.table)
        for field in fields:
            self.add_field(field)
        row = QtWidgets.QHBoxLayout()
        add = QtWidgets.QPushButton("Add field")
        remove = QtWidgets.QPushButton("Remove selected")
        add.clicked.connect(lambda: self.add_field({"name": f"field_{self.table.rowCount()+1}", "type": "single", "values": ["Yes", "No"], "required": False}))
        remove.clicked.connect(lambda: self.table.removeRow(self.table.currentRow()))
        row.addWidget(add)
        row.addWidget(remove)
        layout.addLayout(row)
        self.error = QtWidgets.QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.result_fields = None

    def add_field(self, field):
        index = self.table.rowCount()
        self.table.insertRow(index)
        self.table.setItem(index, 0, QtWidgets.QTableWidgetItem(field["name"]))
        kind = QtWidgets.QComboBox()
        for label, value in [("Single choice", "single"), ("Multiple choices", "multiple"), ("Text", "text")]:
            kind.addItem(label, value)
        kind.setCurrentIndex(kind.findData(field["type"]))
        self.table.setCellWidget(index, 1, kind)
        required = QtWidgets.QCheckBox()
        required.setChecked(field["required"])
        self.table.setCellWidget(index, 2, required)
        self.table.setItem(index, 3, QtWidgets.QTableWidgetItem(";".join(field.get("values", []))))

    def _accept(self):
        try:
            fields = []
            for row in range(self.table.rowCount()):
                kind = self.table.cellWidget(row, 1).currentData()
                choices = self.table.item(row, 3).text()
                fields.append({"name": self.table.item(row, 0).text(), "type": kind,
                               "required": self.table.cellWidget(row, 2).isChecked(),
                               "values": [value.strip() for value in choices.split(";") if value.strip()] if kind != "text" else []})
            if not fields:
                raise ValueError("Keep at least one annotation field")
            self.result_fields = validate_fields(fields)
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        self.accept()


class ScoreGuidanceDialog(QtWidgets.QDialog):
    def __init__(self, columns, config, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Candidate score guidance")
        self.resize(920, 420)
        config = validate_score_config(config or {})
        layout = QtWidgets.QVBoxLayout(self)
        self.automatic = QtWidgets.QCheckBox("Show all selected numeric columns automatically")
        self.automatic.setChecked(config["columns"] is None)
        layout.addWidget(self.automatic)
        self.table = QtWidgets.QTableWidget(len(columns), 6)
        self.table.setHorizontalHeaderLabels(["Show", "Column", "Better direction", "Good threshold", "Bad threshold", "CSV pass column"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setDefaultSectionSize(36)
        for column, width in enumerate((60, 160, 222, 140, 140, 160)):
            self.table.setColumnWidth(column, width)
        for row, name in enumerate(columns):
            rule = config["rules"].get(name, {})
            shown = QtWidgets.QCheckBox()
            shown.setChecked(name in (config["columns"] or []))
            self.table.setCellWidget(row, 0, shown)
            item = QtWidgets.QTableWidgetItem(name)
            item.setFlags(item.flags() & ~qt_enum("ItemFlag", "ItemIsEditable"))
            self.table.setItem(row, 1, item)
            direction = QtWidgets.QComboBox()
            for label, value in [("Numeric rank only", "neutral"), ("Higher is better", "higher"), ("Lower is better", "lower")]:
                direction.addItem(label, value)
            direction.setCurrentIndex(direction.findData(rule.get("direction", "neutral")))
            self.table.setCellWidget(row, 2, direction)
            for column, key in [(3, "good"), (4, "bad")]:
                self.table.setItem(row, column, QtWidgets.QTableWidgetItem("" if rule.get(key) is None else str(rule[key])))
            self.table.setItem(row, 5, QtWidgets.QTableWidgetItem(rule.get("pass_column", "")))
        layout.addWidget(self.table)
        self.error = QtWidgets.QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.result_config = None

    def _accept(self):
        try:
            columns, rules = [], {}
            for row in range(self.table.rowCount()):
                name = self.table.item(row, 1).text()
                if self.table.cellWidget(row, 0).isChecked():
                    columns.append(name)
                rule = {"direction": self.table.cellWidget(row, 2).currentData(), "pass_column": self.table.item(row, 5).text().strip()}
                for column, key in [(3, "good"), (4, "bad")]:
                    value = self.table.item(row, column).text().strip()
                    rule[key] = float(value) if value else None
                rules[name] = rule
            self.result_config = validate_score_config({"columns": None if self.automatic.isChecked() else columns, "rules": rules})
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        self.accept()


class ScoreFooter(QtWidgets.QWidget):
    copyRequested = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 10, 2)
        self.title = QtWidgets.QLabel("Candidate scores", self)
        self.title.setTextFormat(qt_enum("TextFormat", "PlainText"))
        self.title.hide()

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setAccessibleName("Candidate scores")
        self.scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.scroll.setWidgetResizable(True)
        self.scroll.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Maximum)
        body = QtWidgets.QWidget()
        scores = QtWidgets.QVBoxLayout(body)
        scores.setContentsMargins(0, 0, 0, 0)
        self.hint = QtWidgets.QLabel()
        self.hint.setProperty("role", "muted")
        self.hint.setWordWrap(True)
        scores.addWidget(self.hint)
        self.grid = QtWidgets.QGridLayout()
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setVerticalSpacing(3)
        scores.addLayout(self.grid)
        scores.addStretch()
        self.scroll.setWidget(body)
        body.installEventFilter(self)
        layout.addWidget(self.scroll, 1)

        actions = QtWidgets.QVBoxLayout()
        actions.setSpacing(3)
        self.copy_button = QtWidgets.QToolButton()
        self.copy_button.setText("Copy ID")
        self.copy_button.setProperty("role", "compact")
        self.copy_button.clicked.connect(self.copyRequested)
        actions.addWidget(self.copy_button)
        self.help_button = QtWidgets.QToolButton()
        self.help_button.setText("About scores")
        self.help_button.setProperty("role", "compact")
        self.help_button.setAccessibleName("About scores")
        self.help_button.setToolTip("About scores")
        self.help_button.clicked.connect(self._show_help)
        actions.addWidget(self.help_button)
        layout.addLayout(actions)
        layout.setAlignment(actions, QtCore.Qt.AlignTop)
        self.cards = {}
        self._grid_columns = 2

    def _show_help(self):
        from pymolplugins.ui.interactions import show_non_modal_info

        show_non_modal_info(
            self,
            "About scores",
            "Relative rank compares the current filtered set, not just a sample; it is not pass/fail.\n\n"
            "Target and CSV pass/fail badges use configured rules or table values.",
        )

    def enable_copy(self, widget):
        widget.setCursor(QtCore.Qt.PointingHandCursor)
        widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if (watched is not self.scroll.widget() and event.type() == QtCore.QEvent.MouseButtonRelease
                and event.button() == QtCore.Qt.LeftButton and watched.rect().contains(event.pos())):
            self.copyRequested.emit()
            return True
        if watched is self.scroll.widget() and event.type() == QtCore.QEvent.LayoutRequest:
            height = watched.sizeHint().height()
            self.scroll.setFixedHeight(min(height, 110))
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        columns = 3 if self.width() >= 400 else 2
        if columns != self._grid_columns:
            self._grid_columns = columns
            for index, (frame, _labels) in enumerate(self.cards.values()):
                self.grid.addWidget(frame, index // columns, index % columns)

    def show_scores(self, candidate, cards, cohort_count, selected_count=1, loading=False):
        self.title.setText(f"Candidate: {candidate}" + (f" · {selected_count} rows selected for annotation" if selected_count > 1 else ""))
        self.title.setToolTip(str(candidate))
        names = tuple(card["column"] for card in cards)
        if names != tuple(self.cards):
            while self.grid.count():
                frame = self.grid.takeAt(0).widget()
                frame.hide()
                frame.deleteLater()
            self.cards = {}
            for index, name in enumerate(names):
                frame = QtWidgets.QFrame()
                self.enable_copy(frame)
                box = QtWidgets.QVBoxLayout(frame)
                box.setContentsMargins(2, 2, 6, 2)
                box.setSpacing(1)
                labels = [ElidedLabel() for _ in range(4)]
                labels[0].setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)
                labels[0].setProperty("role", "muted")
                labels[1].setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
                labels[1].setProperty("role", "scoreValue")
                labels[2].setProperty("role", "scoreBadge")
                labels[3].setProperty("role", "scoreRelative")
                for label in labels:
                    label.setTextFormat(qt_enum("TextFormat", "PlainText"))
                heading = QtWidgets.QHBoxLayout()
                heading.setSpacing(10)
                heading.addWidget(labels[0])
                heading.addWidget(labels[1])
                if len(names) == 1:
                    labels[3].setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)
                    heading.addWidget(labels[3])
                heading.addStretch(1)
                box.addLayout(heading)
                box.addWidget(labels[2])
                if len(names) > 1:
                    box.addWidget(labels[3])
                self.grid.addWidget(frame, index // self._grid_columns, index % self._grid_columns)
                self.cards[name] = (frame, labels)
            self.scroll.verticalScrollBar().setValue(0)
        self.hint.setText("Updating scores…" if loading else "")
        self.hint.setVisible(loading)
        self.scroll.setVisible(bool(cards) or loading)
        self.help_button.setVisible(bool(cards))
        for card in cards:
            frame, labels = self.cards[card["column"]]
            for label, text in zip(labels, (card["column"], card["value"], card["absolute"], card["relative"].split(" · ")[0])):
                if label.text() != text:
                    label.setText(text)
            badge = labels[2]
            tone = card["absolute_tone"]
            if badge.property("tone") != tone:
                badge.setProperty("tone", tone)
                badge.style().unpolish(badge)
                badge.style().polish(badge)
                badge.update()
            labels[2].setVisible(card["absolute"] != "No absolute rule")
            direction = card["direction"]
            frame.setToolTip("<qt>" + html.escape(f"{card['column']} = {card['raw']}\n{card['absolute']}\n{card['relative']}\nDirection: {direction}\nClick to copy ID").replace("\n", "<br>") + "</qt>")
