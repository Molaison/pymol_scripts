"""Run via 21_hidden_desktop.py with repository, package, output, and TNF PSE paths."""

from pathlib import Path
import json
import os
import sys
import traceback

root, package_dir, out, structure = sys.argv[1:5]
out = Path(out)
sys.path[:0] = [package_dir, str(Path(root) / "tests" / "host")]

from pymol import cmd, gui, invocation, plugins
from pymol.Qt import QtCore, QtWidgets
from PyQt5.QtTest import QTest
from pmg_qt.pymol_qt_gui import PyMOLQtGUI
from workspace_helpers import isolate_workspace_settings

def record(**values):
    (out / "02_result.json").write_text(json.dumps(values, indent=2), encoding="utf-8")

def unhandled(kind, error, stack):
    record(status="failed", error="".join(traceback.format_exception(kind, error, stack)))
    os._exit(1)

sys.excepthook = unhandled
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
app.setQuitOnLastWindowClosed(False)
invocation.parse_args(["pymol", "-k", "-q"])
window = PyMOLQtGUI()
gui.createlegacypmgapp = window.createlegacypmgapp
window.add_lineedit()
window.resize(1100, 760)
isolate_workspace_settings(out, window)
from pymolplugins.host.workspace import window_settings
window_settings().setValue("updates/auto_check", False)
from pymolplugins.host import plugin
window.menudict["PluginQt"] = window.menudict["Plugin"]
plugins.HAVE_QT = True
plugin.__init_plugin__()
window.show()
QTest.qWait(300)
cmd.load(structure)
target = "human_1TNF"
other = "mouse_2TNF"
cmd.disable(other)
cmd.zoom(target)
alias = "pp_macaron_one"
expected_color = cmd.get_color_index(alias)
assert expected_color >= 0
before_colors, other_colors = [], []
cmd.iterate(target, "colors.append(color)", space={"colors": before_colors})
cmd.iterate(other, "colors.append(color)", space={"colors": other_colors})
assert before_colors and set(before_colors) != {expected_color}
window.pymolwidget.repaint()
QTest.qWait(50)
assert window.isVisible()
before = window.pymolwidget.grabFrameBuffer()
assert not before.isNull()
menu = window.menudict["Setting"]
action = next(a for a in menu.actions() if a.text().replace("&", "") == "Colors...")
menu.popup(window.mapToGlobal(QtCore.QPoint(90, 35)))
QTest.qWait(50)
QTest.mouseClick(menu, QtCore.Qt.LeftButton, pos=menu.actionGeometry(action).center())
QTest.qWait(160)
dialogs = [w for w in window.findChildren(QtWidgets.QDialog)
           if w.isVisible() and w.findChild(QtWidgets.QListWidget, "list_colors")]
assert len(dialogs) == 1, dialogs
dialog, = dialogs
color_list = dialog.findChild(QtWidgets.QListWidget, "list_colors")
matches = color_list.findItems(alias, QtCore.Qt.MatchExactly)
assert len(matches) == 1
item, = matches
color_list.scrollToItem(item, QtWidgets.QAbstractItemView.PositionAtCenter)
QTest.qWait(50)
QTest.mouseClick(color_list.viewport(), QtCore.Qt.LeftButton,
                 pos=color_list.visualItemRect(item).center())
QTest.qWait(120)
name = dialog.findChild(QtWidgets.QLineEdit, "input_name")
assert name.text() == alias
rgb = cmd.get_color_tuple(expected_color)
for channel, value in zip("RGB", rgb):
    control = dialog.findChild(QtWidgets.QSlider, "slider_" + channel)
    assert abs(control.value() - round(value * 100)) <= 1

picker = dialog.findChild(QtWidgets.QComboBox, "ppColorAliasTarget")
assert picker.currentText() == target
apply = dialog.findChild(QtWidgets.QPushButton, "ppApplyColorAlias")
assert apply.isVisible() and apply.isEnabled()
QTest.mouseClick(apply, QtCore.Qt.LeftButton)
QTest.qWait(140)
actual, other_after = [], []
cmd.iterate(target, "colors.append(color)", space={"colors": actual})
cmd.iterate(other, "colors.append(color)", space={"colors": other_after})
assert len(actual) == len(before_colors) and set(actual) == {expected_color}
assert other_after == other_colors
status = dialog.findChild(QtWidgets.QLabel, "ppColorAliasStatus")
assert target in status.text() and alias in status.text()
assert dialog.grab().save(str(out / "03_color_alias_dialog.png"))
dialog.close()
QTest.qWait(100)
window.pymolwidget.repaint()
QTest.qWait(50)
after = window.pymolwidget.grabFrameBuffer()
assert not after.isNull() and after.size() == before.size() and after != before
assert after.save(str(out / "04_1tnf_colored.png"))
record(status="passed", pymol=cmd.get_version()[0], menu="Setting > Colors...",
       color_alias=alias, rgb=rgb, target=target, target_atoms=len(actual),
       other_preserved=other, applied_by="Apply to target",
       framebuffer=[after.width(), after.height()])
os._exit(0)
