"""Focused Qt controls for CSV columns and PyMOL command editing."""

import ast
import re

from pymol import cmd
from pymol.Qt import QtCore, QtGui, QtWidgets

from pymolplugins.core.diagnostics import record_error
from pymolplugins.ui.collapsible import CollapsibleSection, qt_enum
from pymolplugins.ui.icons import set_tool_icon
from .filter_values import FilterValueCatalog
from .filtering import COMPARISON_OPERATORS, TEXT_OPERATORS, column_expression, compile_view
from .history_store import fuzzy_matches


class ScoresTable(QtWidgets.QTableView):
    """Use native row selection and preview on an unmodified click."""

    candidateClicked = QtCore.Signal(object)
    _navigation_keys = frozenset((
        QtCore.Qt.Key_Up, QtCore.Qt.Key_Down, QtCore.Qt.Key_PageUp,
        QtCore.Qt.Key_PageDown, QtCore.Qt.Key_Home, QtCore.Qt.Key_End,
    ))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self._wheel_fraction = 0.0
        self._press_modifiers = qt_enum("KeyboardModifier", "NoModifier")
        self.clicked.connect(self._candidate_clicked)

    def mousePressEvent(self, event):
        self._press_modifiers = event.modifiers()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        super().keyPressEvent(event)
        selection_modifiers = QtCore.Qt.ShiftModifier | QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier
        if (event.key() in self._navigation_keys and not event.modifiers() & selection_modifiers
                and self.currentIndex().isValid()):
            self.candidateClicked.emit(self.currentIndex())

    def _candidate_clicked(self, index):
        selection_modifiers = QtCore.Qt.ShiftModifier | QtCore.Qt.ControlModifier | QtCore.Qt.MetaModifier
        if not self._press_modifiers & selection_modifiers:
            self.candidateClicked.emit(index)

    def scroll_shift_wheel(self, event):
        if not event.modifiers() & qt_enum("KeyboardModifier", "ShiftModifier"):
            return False
        scroll = self.horizontalScrollBar()
        pixel = event.pixelDelta()
        distance = pixel.x() or pixel.y()
        if not distance:
            angle = event.angleDelta()
            step = self.verticalHeader().defaultSectionSize()
            distance = (angle.x() or angle.y()) * step * QtWidgets.QApplication.wheelScrollLines() / 120
        self._wheel_fraction += distance
        movement = int(self._wheel_fraction)
        self._wheel_fraction -= movement
        scroll.setValue(scroll.value() - movement)
        event.accept()
        return True

    def wheelEvent(self, event):
        if not self.scroll_shift_wheel(event):
            super().wheelEvent(event)


class ColumnPicker(QtWidgets.QToolButton):
    """Search and stage column choices before applying one view change."""

    selectionChanged = QtCore.Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._selected = []
        self._columns = []
        self.setText("Columns…")
        self.setAccessibleName("Score columns menu")
        self.setToolTip("Choose which score columns to show")
        self.menu = QtWidgets.QMenu(self)
        content = QtWidgets.QWidget()
        content.setMinimumWidth(340)
        layout = QtWidgets.QVBoxLayout(content)
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText("Search column names")
        self.search.setAccessibleName("Search score columns")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        self.items = QtWidgets.QListWidget()
        self.items.setAccessibleName("Score columns")
        self.items.setUniformItemSizes(True)
        self.items.setMinimumHeight(230)
        self.items.itemChanged.connect(self._count)
        layout.addWidget(self.items)
        self.count_label = QtWidgets.QLabel()
        self.count_label.setAccessibleName("Selected column count")
        layout.addWidget(self.count_label)
        row = QtWidgets.QHBoxLayout()
        self.all_button = QtWidgets.QPushButton("Select all")
        self.clear_button = QtWidgets.QPushButton("Clear all")
        self.apply_button = QtWidgets.QPushButton("Apply")
        self.all_button.clicked.connect(lambda: self._check_all(True))
        self.clear_button.clicked.connect(lambda: self._check_all(False))
        self.apply_button.clicked.connect(self._apply)
        for button in (self.all_button, self.clear_button, self.apply_button):
            row.addWidget(button)
        layout.addLayout(row)
        action = QtWidgets.QWidgetAction(self.menu)
        action.setDefaultWidget(content)
        self.menu.addAction(action)
        self.clicked.connect(lambda: self.open_menu())
        self._count()

    def set_columns(self, columns, selected=()):
        self._columns = list(dict.fromkeys(str(name) for name in columns))
        self._selected = [name for name in selected if name in self._columns]
        self.setText(f"Columns ({len(self._selected)})…")
        self.items.blockSignals(True)
        self.items.clear()
        for name in self._columns:
            item = QtWidgets.QListWidgetItem(name, self.items)
            item.setFlags(item.flags() | qt_enum("ItemFlag", "ItemIsUserCheckable"))
            item.setCheckState(qt_enum("CheckState", "Checked" if name in self._selected else "Unchecked"))
        self.items.blockSignals(False)
        self._filter(self.search.text())

    def open_menu(self, anchor=None):
        self.set_columns(self._columns, self._selected)
        anchor = anchor if anchor is not None else self
        self.menu.popup(anchor.mapToGlobal(QtCore.QPoint(0, anchor.height())))
        self.search.setFocus()

    def _filter(self, query):
        matching = set(fuzzy_matches(self._columns, query))
        for index in range(self.items.count()):
            item = self.items.item(index)
            item.setHidden(item.text() not in matching)
        self._count()

    def _check_all(self, checked):
        self.items.blockSignals(True)
        state = qt_enum("CheckState", "Checked" if checked else "Unchecked")
        for index in range(self.items.count()):
            self.items.item(index).setCheckState(state)
        self.items.blockSignals(False)
        self._count()

    def _choices(self):
        checked = qt_enum("CheckState", "Checked")
        names = [self.items.item(i).text() for i in range(self.items.count())
                 if self.items.item(i).checkState() == checked]
        return [name for name in self._selected if name in names] + [name for name in names if name not in self._selected]

    def _count(self, *args):
        visible = sum(not self.items.item(i).isHidden() for i in range(self.items.count()))
        self.count_label.setText(f"{len(self._choices())} selected · {visible} matching · {self.items.count()} columns")

    def _apply(self):
        self._selected = self._choices()
        self.setText(f"Columns ({len(self._selected)})…")
        self.menu.hide()
        self.selectionChanged.emit(list(self._selected))


_NUMBER_FRAGMENT = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d*)?"
_FILTER_FRAGMENT = re.compile(rf"{_NUMBER_FRAGMENT}|[\w.]+|[!<>=]=?|[+-]")
_FILTER_TOKEN = re.compile(
    r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\x60[^\x60]*\x60)|(["'\x60].*)|("""
    + _NUMBER_FRAGMENT + r"""|[\w.]+|[!<>=]=?|\S)"""
)
_COLUMN_ARGUMENT = "<column>"
_TEXT_ARGUMENT = "text"
_TEXT_ARGUMENT_PREFIX = ', "'
_TEXT_ARGUMENT_TAIL = _TEXT_ARGUMENT_PREFIX + _TEXT_ARGUMENT + '")'
_TEXT_FUNCTION_OPENINGS = tuple(name + "(" for name in TEXT_OPERATORS)
_TEXT_FUNCTION_SNIPPETS = {
    opening + _COLUMN_ARGUMENT + _TEXT_ARGUMENT_TAIL: opening for opening in _TEXT_FUNCTION_OPENINGS
}


def _value_position(tokens, columns):
    """Identify the column that owns the comparison or text argument."""
    previous = tokens[-1].group() if tokens else ""
    comparison = len(tokens) > 1 and previous in COMPARISON_OPERATORS
    function = (len(tokens) >= 4 and previous == "," and tokens[-3].group() == "("
                and tokens[-4].group() in TEXT_OPERATORS)
    name = tokens[-2].group().strip("\x60") if comparison or function else ""
    return (name, function) if name in columns else ("", False)


def _filter_completions(text, columns, catalog):
    """Return the active token and suggestions for the syntactic position."""
    tokens = list(_FILTER_TOKEN.finditer(text))
    last = tokens[-1] if tokens else None
    start, fragment = len(text), ""
    if last and last.end() == len(text) and (
        last.group(2) or _FILTER_FRAGMENT.fullmatch(last.group())
    ):
        start, fragment = last.start(), last.group()
        tokens.pop()
    field, as_text = _value_position(tokens, columns)
    if fragment.startswith(("'", '"')):
        try:
            query = ast.literal_eval(fragment + fragment[0])
        except (ValueError, SyntaxError):
            query = fragment[1:]
        return start, catalog.suggestions(field, query, text=True) if field else []
    literals = catalog.suggestions(field, fragment, text=as_text) if field else []
    previous = tokens[-1].group() if tokens else ""
    if previous == "is":
        options, headers = ("None", "not None"), ()
    elif previous == "not" and len(tokens) > 1 and tokens[-2].group() == "is":
        options, headers = ("None",), ()
    elif previous in COMPARISON_OPERATORS or previous == ",":
        options, headers = ("True", "False", "None"), columns
    elif previous == "(" and len(tokens) > 1 and tokens[-2].group() in TEXT_OPERATORS:
        options, headers = (), columns
    elif previous in ("", "(", "and", "or", "not"):
        options, headers = ("not", "(") + tuple(_TEXT_FUNCTION_SNIPPETS), columns
    else:
        options, headers = ("and", "or", "is None", "is not None") + COMPARISON_OPERATORS, ()
    choices = [item for item in options if item.casefold().startswith(fragment.casefold())]
    if not fragment or not fragment[0].isdigit():
        choices.extend(column_expression(name) for name in fuzzy_matches(headers, fragment.lstrip("`")))
    return start, list(dict.fromkeys(literals + choices))


class ColumnCompletion(QtCore.QObject):
    """Complete exact CSV headers, optionally within a filter expression."""

    def __init__(self, widget, *, expression=False, choices=None):
        super().__init__(widget)
        self.widget, self.expression = widget, expression
        self.enabled = True
        self.columns = []
        self.value_catalog = FilterValueCatalog() if expression else None
        self.choices = choices
        self.model = QtCore.QStringListModel([], widget)
        self.completer = QtWidgets.QCompleter(self.model, widget)
        self.completer.setCaseSensitivity(qt_enum("CaseSensitivity", "CaseInsensitive"))
        self.completer.setMaxVisibleItems(12)
        # QLineEdit's native highlighted handler can rewrite the input while
        # typing. Own insertion explicitly, for both whole fields and tokens.
        widget.setCompleter(None)
        if isinstance(widget.parent(), QtWidgets.QComboBox):
            widget.parent().setCompleter(None)
        self.completer.setWidget(widget)
        self.completer.activated[str].connect(self._accept)
        widget.textEdited.connect(self.refresh)
        widget.installEventFilter(self)
        # QCompleter otherwise hides its popup, then forwards Enter to the
        # line edit where returnPressed would submit the unfinished filter.
        self.completer.popup().installEventFilter(self)

    def set_columns(self, columns):
        self.columns = list(dict.fromkeys(columns))
        self.model.setStringList(self.columns)

    def set_value_dataset(self, dataset):
        if self.value_catalog.dataset is not dataset:
            self.value_catalog = FilterValueCatalog(dataset)

    def _prefix_end(self):
        if self.widget.selectedText() in (_COLUMN_ARGUMENT, _TEXT_ARGUMENT):
            return self.widget.selectionStart()
        return self.widget.cursorPosition()

    def refresh(self, *args):
        if not self.enabled:
            self.completer.popup().hide()
            return
        if self.expression:
            _, values = _filter_completions(
                self.widget.text()[:self._prefix_end()], self.columns, self.value_catalog
            )
        elif self.choices is not None:
            values = self.choices(self.widget.text())
        else:
            query = self.widget.text()
            values = fuzzy_matches(self.columns, query)
        self.model.setStringList(values)
        if values:
            self.completer.setCompletionPrefix("")
            self.completer.complete()
            index = QtCore.QModelIndex() if self.expression else self.completer.completionModel().index(0, 0)
            self.completer.popup().setCurrentIndex(index)
        else:
            self.completer.popup().hide()

    def _accept(self, value):
        self.completer.popup().hide()
        if not self.expression:
            self.widget.setText(value)
            self.widget.setCursorPosition(len(value))
            return
        text, end = self.widget.text(), self.widget.cursorPosition()
        prefix_end = self._prefix_end()
        start, _ = _filter_completions(text[:prefix_end], self.columns, self.value_catalog)
        if text[start:prefix_end].startswith(("'", '"')):
            literal = _FILTER_TOKEN.match(text, start)
            if literal and literal.group(1):
                end = literal.end()
        elif start < prefix_end:
            remaining = re.match(r"[\w.]*", text[end:])
            end += len(remaining.group())
        opening = _TEXT_FUNCTION_SNIPPETS.get(value)
        if opening:
            if text[end:].lstrip().startswith("("):
                name = opening[:-1]
                self.widget.setText(text[:start] + name + text[end:])
                self.widget.setCursorPosition(start + len(name) + text[end:].index("(") + 1)
            else:
                self.widget.setText(text[:start] + value + text[end:])
                self.widget.setSelection(start + len(opening), len(_COLUMN_ARGUMENT))
            self.refresh()
            return
        if value in ("and", "or", "not", *COMPARISON_OPERATORS) and not text[end:end + 1].isspace():
            value += " "
        self.widget.setText(text[:start] + value + text[end:])
        position = start + len(value)
        if text[end:].startswith(_TEXT_ARGUMENT_TAIL) and text[:start].rstrip().endswith(_TEXT_FUNCTION_OPENINGS):
            self.widget.setSelection(position + len(_TEXT_ARGUMENT_PREFIX), len(_TEXT_ARGUMENT))
            self.refresh()
        else:
            self.widget.setCursorPosition(position)

    def eventFilter(self, obj, event):
        if self.enabled and event.type() == QtCore.QEvent.KeyPress and self.completer.popup().isVisible():
            enter = event.key() in (qt_enum("Key", "Key_Return"), qt_enum("Key", "Key_Enter"))
            if enter and self.expression:
                self.completer.popup().hide()
                self.widget.returnPressed.emit()
                return True
            if enter and self.choices is not None:
                self.completer.popup().hide()
                return False
            if enter or event.key() == qt_enum("Key", "Key_Tab"):
                index = self.completer.popup().currentIndex()
                if not index.isValid():
                    index = self.model.index(0, 0)
                self._accept(str(index.data()))
                return True
        return super().eventFilter(obj, event)


def filter_condition_dialog(parent, columns, catalog):
    """Build one filter condition from an exact column, operator and value."""
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle("Add filter condition")
    form = QtWidgets.QFormLayout(dialog)
    column = QtWidgets.QComboBox()
    column.addItems(columns)
    operation = QtWidgets.QComboBox()
    for title, expression in (
        ("Contains text", "contains"), ("Does not contain text", "not contains"),
        ("Starts with", "startswith"), ("Ends with", "endswith"),
        ("Is empty", "is None"), ("Is not empty", "is not None"),
    ):
        operation.addItem(title, expression)
    for comparison in COMPARISON_OPERATORS:
        operation.addItem(comparison, comparison)
    value = QtWidgets.QLineEdit()

    def value_choices(query):
        text = operation.currentData() in TEXT_OPERATORS or operation.currentData() == "not contains"
        return catalog.suggestions(column.currentText(), query, text=text, literal=not text)

    ColumnCompletion(value, choices=value_choices)
    operation.currentIndexChanged.connect(
        lambda: value.setEnabled(operation.currentData() not in ("is None", "is not None"))
    )
    form.addRow("Column", column)
    form.addRow("Condition", operation)
    form.addRow("Value", value)
    buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    if dialog.exec_() != QtWidgets.QDialog.Accepted:
        return ""
    name, op, raw = column_expression(column.currentText()), operation.currentData(), value.text()
    if op in TEXT_OPERATORS or op == "not contains":
        return f"{op}({name}, {raw!r})"
    if op in ("is None", "is not None"):
        return f"{name} {op}"
    try:
        parsed = ast.literal_eval(raw)
    except (ValueError, SyntaxError):
        parsed = raw
    literal = parsed if isinstance(parsed, (bool, int, float, str)) else raw
    return f"{name} {op} {literal!r}"


def top_per_group_dialog(parent, columns, ranking):
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle("Top per group")
    form = QtWidgets.QFormLayout(dialog)
    group = QtWidgets.QComboBox()
    group.setObjectName("top_group_column_combo")
    group.addItems(columns)
    group.setCurrentText(ranking.column if ranking else "target")
    score = QtWidgets.QComboBox()
    score.setObjectName("top_group_score_combo")
    score.setEditable(True)
    score.setMinimumWidth(280)
    score.addItems([column_expression(column) for column in columns])
    if {"ipsae", "iptm"}.issubset(columns):
        score.addItem("ipsae + 0.5 * iptm")
    score.setEditText(ranking.score_text if ranking else "ipsae" if "ipsae" in columns else "")
    score.lineEdit().setPlaceholderText("A numeric column or formula")
    form.addRow("Group by", group)
    form.addRow("Highest score", score)
    error = QtWidgets.QLabel()
    error.setWordWrap(True)
    error.setProperty("role", "error")
    error.hide()
    form.addRow(error)
    buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
    buttons.button(QtWidgets.QDialogButtonBox.Ok).setObjectName("top_group_apply_button")
    form.addRow(buttons)
    result = None

    def choose():
        nonlocal result
        clause = f"top_per_group({column_expression(group.currentText())}, {score.currentText().strip()})"
        try:
            compile_view("where:" + clause, columns)
        except ValueError as exc:
            record_error()
            error.setText(str(exc))
            error.show()
            return
        result = clause
        dialog.accept()

    def remove():
        nonlocal result
        result = ""
        dialog.accept()

    if ranking:
        remove_button = buttons.addButton("Remove ranking", QtWidgets.QDialogButtonBox.ResetRole)
        remove_button.clicked.connect(remove)
    buttons.accepted.connect(choose)
    buttons.rejected.connect(dialog.reject)
    dialog.exec_()
    return result


class CommandCompletion(QtCore.QObject):
    """Use the same Tab completion entry point as PyMOL's command line."""

    def __init__(self, widget, *, multiline=False):
        super().__init__(widget)
        self.widget, self.multiline = widget, multiline
        widget.installEventFilter(self)

    def complete(self):
        if self.multiline:
            cursor = self.widget.textCursor()
            fragment = cursor.block().text()[:cursor.positionInBlock()]
        else:
            cursor = None
            fragment = self.widget.text()[:self.widget.cursorPosition()]
        prefix, separator, command = fragment.rpartition(";")
        if not separator:
            prefix, command = "", fragment
        leading = command[:len(command) - len(command.lstrip())]
        command = command.lstrip()
        placeholder = re.search(r"\{\w*$", command)
        if placeholder:
            candidates = ["{object}", "{selection}", "{file}", "{index}", "{count}", "{entry_id}", "{row_number}", "{label}", "{value}"]
            matches = [value for value in candidates if value.startswith(placeholder.group())]
            completed = command[:placeholder.start()] + matches[0] if len(matches) == 1 else command
        else:
            completed = cmd._parser.complete(command)
        if not completed:
            return
        replacement = prefix + separator + leading + completed
        if self.multiline:
            cursor.setPosition(cursor.block().position(), QtGui.QTextCursor.KeepAnchor)
            cursor.insertText(replacement)
            self.widget.setTextCursor(cursor)
        else:
            position = self.widget.cursorPosition()
            self.widget.setText(replacement + self.widget.text()[position:])
            self.widget.setCursorPosition(len(replacement))

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.KeyPress:
            key = event.key()
            modifiers = event.modifiers()
            if key == qt_enum("Key", "Key_Tab") and not modifiers:
                self.complete()
                return True
            if key == qt_enum("Key", "Key_Space") and modifiers & qt_enum("KeyboardModifier", "ControlModifier"):
                self.complete()
                return True
        return super().eventFilter(obj, event)

    def detach(self):
        self.widget.removeEventFilter(self)


class AnnotationShortcuts(QtCore.QObject):
    """Route Review shortcuts without activating or focusing any widget."""

    def __init__(self, panel):
        super().__init__(panel)
        from pymolplugins.navigation.qt_keys import install_qt_navigation_keys

        install_qt_navigation_keys()
        self.panel = panel
        self.app = QtWidgets.QApplication.instance()
        self.enabled = False
        self._console_selected = False
        shortcut_class = getattr(QtWidgets, "QShortcut", None) or QtGui.QShortcut
        save_key = QtGui.QKeySequence(QtGui.QKeySequence.Save).toString()
        self.alt_actions = {
            QtCore.Qt.Key_Right: panel.next_btn.click, QtCore.Qt.Key_Left: panel.prev_btn.click,
            QtCore.Qt.Key_Z: panel._undo,
        }
        for digit in range(1, 10):
            self.alt_actions[QtCore.Qt.Key_0 + digit] = lambda n=digit: panel._annotate_digit(n)
        callbacks = {f"Alt+{QtGui.QKeySequence(key).toString()}": action
                     for key, action in self.alt_actions.items()}
        callbacks[save_key] = panel.review.save
        self.shortcuts = []
        for key, callback in callbacks.items():
            shortcut = shortcut_class(QtGui.QKeySequence(key), panel)
            context = "ApplicationShortcut" if key == save_key else "WidgetWithChildrenShortcut"
            shortcut.setContext(qt_enum("ShortcutContext", context))
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(self._guard(callback, key == save_key))
            self.shortcuts.append(shortcut)

    def _guard(self, callback, allow_in_editor):
        def run():
            if self.app.activePopupWidget() is not None:
                return
            focused = self.app.focusWidget()
            editors = (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit,
                       QtWidgets.QAbstractSpinBox)
            if not allow_in_editor and isinstance(focused, editors):
                return
            callback()
        return run

    def set_enabled(self, enabled):
        enabled = bool(enabled)
        for shortcut in self.shortcuts:
            shortcut.setEnabled(enabled)
        if enabled != self.enabled:
            self.enabled = enabled
            if enabled:
                self.app.installEventFilter(self)
            else:
                self.app.removeEventFilter(self)

    def eventFilter(self, widget, event):
        if event.type() in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.FocusIn):
            self._track_console_focus(widget, event)
            return False
        if event.type() not in (QtCore.QEvent.ShortcutOverride, QtCore.QEvent.KeyPress):
            return False
        panel = self.panel
        if self.app.activeModalWidget() or self.app.activePopupWidget():
            return False
        # PyMOL also binds Save. Claim the shortcut only inside the annotation form.
        if event.matches(QtGui.QKeySequence.Save) and isinstance(widget, QtWidgets.QWidget):
            form = panel.review.form
            if widget is form or form.isAncestorOf(widget):
                event.accept()
                if event.type() == QtCore.QEvent.KeyPress and not event.isAutoRepeat():
                    panel.review.save()
                return True
        non_shift = QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier | QtCore.Qt.MetaModifier
        if event.key() == QtCore.Qt.Key_Question and not (event.modifiers() & non_shift):
            show_help = getattr(panel, "_show_shortcut_cheatsheet", None)
            if callable(show_help) and panel.isVisible() and self._shortcut_help_target(widget):
                event.accept()
                if event.type() == QtCore.QEvent.KeyPress and not event.isAutoRepeat():
                    show_help()
                return True
            return False
        action = self._review_action(event)
        arrows = event.key() in (QtCore.Qt.Key_Left, QtCore.Qt.Key_Right)
        if action is None or not self._review_target(widget, arrows):
            return False
        # Claim ShortcutOverride before Qt resolves competing host shortcuts.
        # Execute only on the matching press, including viewport-proxied keys.
        event.accept()
        if event.type() == QtCore.QEvent.KeyPress and not event.isAutoRepeat():
            if arrows or (panel.review.form.isEnabled() and not panel._csv_task_id
                          and panel._pending_navigation is None):
                action()
        return True

    def _review_action(self, event):
        key = event.key()
        if event.modifiers() == QtCore.Qt.AltModifier:
            if key == QtCore.Qt.Key_L:
                return self.panel.mark_later_btn.click
            if key == QtCore.Qt.Key_U:
                return self.panel.next_unann_btn.click
            if key in self.alt_actions:
                return self.alt_actions[key]
        if key == QtCore.Qt.Key_L and event.modifiers() == (QtCore.Qt.AltModifier | QtCore.Qt.ShiftModifier):
            return self.panel.next_later_action.trigger
        if event.modifiers() not in (QtCore.Qt.NoModifier, QtCore.Qt.AltModifier):
            return None
        if key == QtCore.Qt.Key_Left:
            return self.panel.prev_btn.click
        if key == QtCore.Qt.Key_Right:
            return self.panel.next_btn.click
        form = self.panel.review.form
        if key == QtCore.Qt.Key_Space and not event.modifiers():
            if form is not None and form.save_and_next and form.save_button.isEnabled():
                return form.save_button.click
            return None
        if form is not None and 0 < key < 128:
            binding = form.choice_keys.get(chr(key))
            if binding:
                return lambda: form.toggle_choice(*binding)
        return None

    def _shortcut_help_target(self, widget):
        from pymol.gui import get_qtwindow

        if not isinstance(widget, QtWidgets.QWidget):
            return False
        panel = self.panel
        window = widget.window()
        shortcut_dialog = getattr(panel, "_shortcut_dialog", None)
        if shortcut_dialog is not None and window is shortcut_dialog:
            return False
        main = get_qtwindow()
        inside_review = widget is panel or panel.isAncestorOf(widget) or window.property("annotationNavigation")
        in_host = main is not None and window is main
        if not (inside_review or in_host):
            return False
        editors = (
            QtWidgets.QLineEdit,
            QtWidgets.QTextEdit,
            QtWidgets.QPlainTextEdit,
            QtWidgets.QAbstractSpinBox,
        )
        cli_lineedit = getattr(main, "lineedit", None) if in_host else None

        def _is_text_input(target, stop_at):
            current = target
            while current is not None:
                if (
                    (cli_lineedit is not None and current is cli_lineedit)
                    or isinstance(current, editors)
                ):
                    return True
                if current in stop_at:
                    break
                current = current.parentWidget()
            return False

        if _is_text_input(widget, (panel, main)):
            return False
        focused = self.app.focusWidget()
        if (
            isinstance(focused, QtWidgets.QWidget)
            and (focused is widget or widget.isAncestorOf(focused))
            and _is_text_input(focused, (widget, panel, main))
        ):
            return False
        return True

    def _track_console_focus(self, widget, event):
        from pymol.gui import get_qtwindow

        # The 3D view proxies its focus to the command line. Only an explicit
        # click or keyboard focus traversal starts editing an empty command.
        main = get_qtwindow()
        console = getattr(main, "lineedit", None)
        if event.type() == QtCore.QEvent.MouseButtonPress:
            if widget is console or widget is getattr(main, "pymolwidget", None):
                self._console_selected = widget is console
        elif widget is console and event.reason() in (
            QtCore.Qt.TabFocusReason, QtCore.Qt.BacktabFocusReason, QtCore.Qt.ShortcutFocusReason,
        ):
            self._console_selected = True
        elif isinstance(widget, QtWidgets.QWidget) and self.panel.isAncestorOf(widget):
            self._console_selected = False

    def _review_target(self, widget, arrows):
        from pymol.gui import get_qtwindow
        from pymolplugins.navigation.qt_keys import scene_key_target
        from .plugin import STATE

        if not isinstance(widget, QtWidgets.QWidget) or not STATE.entries:
            return False
        panel = self.panel
        window = widget.window()
        main = get_qtwindow()
        if scene_key_target(main, widget):
            return panel.isVisible() or bool(arrows and STATE.cluster_scope)
        if not panel.isVisible():
            return False
        if widget is getattr(main, "lineedit", None):
            return not getattr(self, "_console_selected", False) and not widget.text()

        cluster = getattr(panel, "_cluster_dialog", None)
        if cluster is not None and window is cluster:
            if not arrows or cluster.result is None or cluster.future is not None or not cluster.is_current():
                return False
            if widget is cluster.table or cluster.table.isAncestorOf(widget):
                return True
        elif not (arrows and window.property("annotationNavigation")):
            if window is not panel.window() or not (widget is panel or panel.isAncestorOf(widget)):
                return False

        focused = self.app.focusWidget()
        if isinstance(focused, QtWidgets.QWidget) and widget.isAncestorOf(focused):
            widget = focused
        editors = (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit,
                   QtWidgets.QComboBox, QtWidgets.QAbstractSpinBox, QtWidgets.QSlider)
        while widget is not None and widget is not panel:
            if isinstance(widget, editors):
                return False
            if isinstance(widget, QtWidgets.QAbstractItemView):
                return widget is panel.dataset_table
            widget = widget.parentWidget()
        return True
