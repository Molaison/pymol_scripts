"""Headless Qt check: Ctrl/Cmd+S saves the current annotation form."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pymol.Qt import QtCore, QtGui, QtWidgets

from pymolplugins.annotation.qt_widgets import AnnotationShortcuts


app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
panel = QtWidgets.QWidget()
panel._next = mock.Mock()
panel._prev = mock.Mock()
panel._undo = mock.Mock()
panel._annotate_digit = mock.Mock()
panel._toggle_later = mock.Mock()
panel._next_unannotated = mock.Mock()
panel._next_marked_for_later = mock.Mock()
panel.prev_btn = QtWidgets.QPushButton(panel)
panel.next_btn = QtWidgets.QPushButton(panel)
panel.mark_later_btn = QtWidgets.QPushButton(panel)
panel.next_unann_btn = QtWidgets.QPushButton(panel)
panel.next_later_action = QtWidgets.QAction(panel)
panel.prev_btn.clicked.connect(panel._prev)
panel.next_btn.clicked.connect(panel._next)
panel.mark_later_btn.clicked.connect(panel._toggle_later)
panel.next_unann_btn.clicked.connect(panel._next_unannotated)
panel.next_later_action.triggered.connect(panel._next_marked_for_later)
panel.review = SimpleNamespace(save=mock.Mock())
shortcuts = AnnotationShortcuts(panel)
try:
    save_key = QtGui.QKeySequence(QtGui.QKeySequence.Save).toString()
    matching = [shortcut for shortcut in shortcuts.shortcuts
                if shortcut.key().toString() == save_key]
    assert len(matching) == 1, save_key
    matching[0].activated.emit()
    panel.review.save.assert_called_once_with()

    table = QtWidgets.QTableView(panel)
    table.setModel(QtGui.QStandardItemModel(2, 2, table))
    table.setCurrentIndex(table.model().index(0, 0))
    panel.show()
    app.processEvents()
    right = QtGui.QKeyEvent(
        QtCore.QEvent.KeyPress, QtCore.Qt.Key_Right, QtCore.Qt.NoModifier
    )
    assert shortcuts.eventFilter(table, right) is False

    button = QtWidgets.QPushButton("inside", panel)
    panel._prev.reset_mock()
    left = QtGui.QKeyEvent(
        QtCore.QEvent.KeyPress, QtCore.Qt.Key_Left, QtCore.Qt.NoModifier
    )
    assert shortcuts.eventFilter(button, left) is True
    panel._prev.assert_called_once()

    def shortcut(text):
        return next(item for item in shortcuts.shortcuts
                    if item.key().toString() == text)

    shortcut("Alt+L").activated.emit()
    panel._toggle_later.assert_called_once_with()
    shortcut("Alt+U").activated.emit()
    panel._next_unannotated.assert_called_once_with()
    shortcut("Alt+Shift+L").activated.emit()
    panel._next_marked_for_later.assert_called_once_with()

    edit = QtWidgets.QLineEdit("typing", panel)
    edit.show()
    edit.setFocus()
    app.processEvents()
    panel._next.reset_mock()
    panel._toggle_later.reset_mock()
    panel._next_unannotated.reset_mock()
    panel._next_marked_for_later.reset_mock()
    shortcut("Alt+Right").activated.emit()
    shortcut("Alt+L").activated.emit()
    shortcut("Alt+U").activated.emit()
    shortcut("Alt+Shift+L").activated.emit()
    panel._next.assert_not_called()
    panel._toggle_later.assert_not_called()
    panel._next_unannotated.assert_not_called()
    panel._next_marked_for_later.assert_not_called()

    panel.review.save.reset_mock()
    shortcut(save_key).activated.emit()
    panel.review.save.assert_called_once_with()

    panel._undo.reset_mock()
    menu = QtWidgets.QMenu(panel)
    menu.addAction("Open")
    menu.popup(QtCore.QPoint(0, 0))
    app.processEvents()
    shortcut("Alt+Z").activated.emit()
    panel._undo.assert_not_called()
    menu.close()
finally:
    shortcuts.set_enabled(False)
    panel.close()

print("PASS: Save is bound; item views keep arrows; editors and popups block navigation")
