"""Headless Qt check: arrow keys preview the row they move to.

Run with the bundled PyMOL Python and QT_QPA_PLATFORM=offscreen.
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from PyQt5.QtTest import QTest
from pymol.Qt import QtCore, QtGui, QtWidgets

from pymolplugins.annotation.qt_widgets import ScoresTable


app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
table = ScoresTable()
model = QtGui.QStandardItemModel(4, 2, table)
table.setModel(model)
table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
table.setCurrentIndex(model.index(0, 0))
table.show()
table.setFocus()

rows = []
table.candidateClicked.connect(lambda index: rows.append(index.row()))
try:
    QTest.keyClick(table, QtCore.Qt.Key_Down)
    assert rows == [1], rows

    rows.clear()
    QTest.keyClick(table, QtCore.Qt.Key_Down, QtCore.Qt.ShiftModifier)
    assert rows == [], rows

    rows.clear()
    QTest.keyClick(table, QtCore.Qt.Key_PageDown)
    assert rows == [3], rows
finally:
    table.close()

print("PASS: plain arrow and page keys preview the selected row; Shift extends without navigation")
