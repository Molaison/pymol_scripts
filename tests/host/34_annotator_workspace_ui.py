"""Exercise the annotator's compact review and Setup on a native Windows desktop."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from annotator_layout_smoke import click, visible
from annotator_workflow_smoke import fixture, wait_for
from workspace_helpers import isolate_workspace_settings


def check_controls(widgets):
    from pymol.Qt import QtCore, QtWidgets

    bounds = []
    for widget in widgets:
        assert widget.visibleRegion().boundingRect().contains(widget.rect()), (
            widget.text(), widget.rect().getRect(), widget.visibleRegion().boundingRect().getRect()
        )
        rect = QtCore.QRect(*visible(widget))
        assert not any(rect.intersects(other) for other in bounds), widget.text()
        bounds.append(rect)
        if isinstance(widget, QtWidgets.QPushButton):
            option = QtWidgets.QStyleOptionButton()
            widget.initStyleOption(option)
            content = widget.style().subElementRect(QtWidgets.QStyle.SE_PushButtonContents, option, widget)
            text_width = widget.fontMetrics().horizontalAdvance(widget.text())
            icon_width = widget.iconSize().width() + 4 if not widget.icon().isNull() else 0
            assert text_width + icon_width <= content.width(), (widget.text(), text_width, icon_width, content.width())
        elif isinstance(widget, QtWidgets.QToolButton) and widget.text():
            assert widget.fontMetrics().horizontalAdvance(widget.text()) <= widget.width() - 8, widget.text()
    return [list(rect.getRect()) for rect in bounds]


def check_review(panel, annotation, app, output):
    from pymol.Qt import QtCore, QtWidgets
    from PyQt5.QtTest import QTest

    original = annotation.STATE.current_entry_id()
    assert not panel.undo_btn.isEnabled() and "No annotation saves" in panel.undo_btn.toolTip()
    assert "Alt+Z" in panel.undo_btn.toolTip() and "Alt+Z" in panel.undo_action.text()
    assert "Alt+U" in panel.next_unann_btn.toolTip() and "Alt+U" in panel.next_unann_action.text()
    assert "Alt+L" in panel.mark_later_btn.toolTip() and "Alt+L" in panel.mark_later_action.text()
    assert "Alt+Shift+L" in panel.next_later_action.text()
    assert panel.later_btn is panel.mark_later_btn
    panel.auto_advance_cb.setChecked(True)
    click(panel.mark_later_btn)
    wait_for(app, lambda: not panel._pending_navigation and not panel._csv_task_id)
    assert original != annotation.STATE.current_entry_id()
    assert not panel.mark_later_btn.isChecked() and not panel.review_status_label.isVisible()

    with patch.object(QtWidgets.QInputDialog, "getInt", return_value=(1, True)) as jump:
        click(panel.position_label)
    jump.assert_called_once()
    wait_for(app, lambda: not panel._pending_navigation and not panel._csv_task_id)
    assert original == annotation.STATE.current_entry_id() and panel.mark_later_btn.isChecked()
    assert panel.review_status_label.isVisible()
    assert not panel.mark_later_action.isEnabled() and panel.clear_later_action.isEnabled()
    click(panel.mark_later_btn)
    panel._refresh_status()
    assert original == annotation.STATE.current_entry_id()
    assert "Cleared the later mark" in panel.status_label.text() and panel.status_label.isVisible()
    assert panel.mark_later_action.isEnabled() and not panel.clear_later_action.isEnabled()

    panel.auto_advance_cb.setChecked(False)
    click(panel.mark_later_btn)
    assert original == annotation.STATE.current_entry_id()
    assert panel.mark_later_btn.isChecked() and panel.review_status_label.isVisible()
    click(panel.next_unann_btn)
    wait_for(app, lambda: not panel._pending_navigation and not panel._csv_task_id)
    assert original != annotation.STATE.current_entry_id()
    with patch.object(QtWidgets.QInputDialog, "getInt", return_value=(1, True)):
        click(panel.position_label)
    wait_for(app, lambda: not panel._pending_navigation and not panel._csv_task_id)
    click(panel.mark_later_btn)
    panel._refresh_status()
    click(panel.review.form.primary_buttons[0])
    wait_for(app, lambda: not panel._csv_task_id)
    if panel.review.form.dirty:
        click(panel.review.form.save_button)
        wait_for(app, lambda: not panel._csv_task_id)
    assert panel.undo_btn.isEnabled() and panel.undo_action.isEnabled()
    click(panel.undo_btn)
    wait_for(app, lambda: not panel._csv_task_id)
    panel._refresh_status()
    assert "Undid" in panel.status_label.text() and not panel.undo_btn.isEnabled()
    destination = output.with_suffix(".csv")
    with patch.object(QtWidgets.QFileDialog, "getSaveFileName", return_value=(str(destination), "CSV")):
        panel.export_action.trigger()
    panel._refresh_status()
    assert destination.is_file() and "Exported annotations" in panel.status_label.text()
    click(panel.next_btn)
    wait_for(app, lambda: not panel._pending_navigation and not panel._csv_task_id)
    assert not panel.status_label.isVisible()
    panel.status_label.transient_timer.setInterval(30)
    panel.status_label.set_transient("Temporary feedback")
    QTest.qWait(90)
    assert not panel.status_label.isVisible() and not panel.status_label.text()

    panel._show_error("Example error")
    assert panel.error_label.isVisible() and panel.error_label.accessibleName() == "Structure Annotator error"
    assert '<a href="details">' in panel.error_label.text()
    check_controls((panel.error_label, panel.error_banner.dismiss_button))
    click(panel.error_banner.dismiss_button)
    assert not panel.error_label.isVisible() and not panel.error_banner.isVisible()
    panel._show_error("Another error")
    assert panel.error_label.isVisible() and "Another error" in panel.error_label.text()
    panel.error_label.hide()
    assert not panel.error_banner.isVisible()


def check_layout(panel, window, annotation, app, output):
    from pymol.Qt import QtCore, QtGui, QtWidgets
    from PyQt5.QtTest import QTest
    from pymolplugins.host.workspace import _DEFAULT_DOCK_WIDTH

    result = {}
    quick_values = ["Good", "Maybe", "Bad", "Fold", "Interface", "Other"]
    for width in (_DEFAULT_DOCK_WIDTH, panel.minimum_dock_width):
        window.resizeDocks([panel.workspace_window], [width], QtCore.Qt.Horizontal)
        QTest.qWait(80)
        assert width <= panel.width() <= width + 2, (width, panel.width(), panel.minimumSizeHint().width())
        header = (
            panel.active_source_label, panel.import_button, panel.view_open_button, panel.compare_toggle,
            panel.more_button, panel.reference_track_button, panel.settings_button,
            panel.quick_start_button, panel.window_mode_button,
        )
        table = (panel.view_summary_label, panel.column_picker, panel.table_options_button,
                 panel.overview_button, panel.cluster_button, panel.filter_button)
        review = (panel.current_title_label, panel.position_label, panel.next_unann_btn, panel.mark_later_btn,
                  panel.undo_btn, panel.prev_btn, panel.next_btn)
        layout = {"header": check_controls(header), "table": check_controls(table),
                  "candidate": check_controls(review)}
        assert panel.active_source_label.contentsRect().width() >= 180
        for count in (5, 6):
            annotation.STATE.annotation_fields = [
                dict(name="quality", type="single", required=True, values=quick_values[:count]),
                dict(name="notes", type="text", required=False, values=[]),
            ]
            panel.review.rebuild_form()
            app.processEvents()
            form = panel.review.form
            assert [button.text() for button in form.primary_buttons] == quick_values[:count]
            assert all(not button.icon().isNull() for button in form.primary_buttons)
            layout[f"choices_{count}"] = check_controls(form.primary_buttons)
            assert all(button.width() <= button.sizeHint().width() for button in form.primary_buttons)
        for hint in ("Saved", "Not saved"):
            form.hint_label.setText(hint)
            app.processEvents()
            assert form.hint_label.fontMetrics().horizontalAdvance(hint) <= form.hint_label.contentsRect().width()
            check_controls((form.optional_toggle, form.score_button, form.hint_label,
                            form.options_button, form.save_button))
        assert panel.grab().save(str(output.with_name(f"{output.stem}-{width}-review.png")))

        click(panel.settings_button)
        groups = panel.settings_tab.findChildren(QtWidgets.QGroupBox)
        assert [group.title() for group in groups] == ["Review behavior and fields", "Commands"]
        controls = [button for button in panel.settings_tab.findChildren(QtWidgets.QAbstractButton) if button.isVisible()]
        check_controls(controls)
        assert panel.settings_save_btn in controls
        assert {"Annotation fields…", "Score rules…", "Review steps…", "Highlight antibody CDRs (IMGT)",
                "Saved commands…", "Run command once…", "Loading and preloading"} <= {button.text() for button in controls}
        setup_toggle = next(button for button in controls if button.text() == panel.auto_advance_cb.text())
        click(setup_toggle)
        assert panel.auto_advance_cb.isChecked() == setup_toggle.isChecked()
        panel.auto_advance_cb.setChecked(not setup_toggle.isChecked())
        assert panel.auto_advance_cb.isChecked() == setup_toggle.isChecked()
        assert panel.grab().save(str(output.with_name(f"{output.stem}-{width}-setup.png")))
        click(panel.back_button)
        result[str(width)] = layout

    # Check the score roles against rendered Qt colors in the active palette.
    footer = panel.score_footer
    score_button = panel.review.form.score_button
    assert score_button.isChecked() and footer.isVisible()
    click(score_button)
    assert not footer.isVisible()
    click(score_button)
    panel.review.scores.apply_config({"rules": {"AC.iptm": {"direction": "higher", "good": 0.0}}})
    wait_for(app, lambda: panel.review.scores.future is None)
    assert len(footer.cards) == 12
    scrollbar = footer.scroll.verticalScrollBar()
    assert scrollbar.maximum() > 0
    last_value = footer.cards["score_10"][1][1]
    scrollbar.setValue(scrollbar.maximum())
    QTest.qWait(25)
    assert scrollbar.value() > 0
    assert last_value.visibleRegion().boundingRect().contains(last_value.rect()), (
        last_value.rect().getRect(), last_value.visibleRegion().boundingRect().getRect()
    )
    scrollbar.setValue(0)
    app.processEvents()
    badge, relative = footer.cards["AC.iptm"][1][2:]
    image = badge.grab().toImage()
    background = image.pixelColor(5, image.height() // 2)
    dark = app.palette().color(QtGui.QPalette.Window).lightness() < 128
    assert (background.lightness() < 128) == dark
    assert (relative.palette().color(QtGui.QPalette.WindowText).lightness() >= 128) == dark
    return result


def run(output, dark):
    from pymol import cmd, gui, invocation
    from pymol.Qt import QtGui, QtWidgets
    from pmg_qt.pymol_qt_gui import PyMOLQtGUI
    from pymolplugins.annotation import plugin as annotation
    from pymolplugins.annotation.persistence import flush_writes

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    if dark:
        palette = app.palette()
        for role in (QtGui.QPalette.Window, QtGui.QPalette.Base, QtGui.QPalette.Button):
            palette.setColor(role, QtGui.QColor("#25272a"))
        for role in (QtGui.QPalette.WindowText, QtGui.QPalette.Text, QtGui.QPalette.ButtonText):
            palette.setColor(role, QtGui.QColor("#ecedf0"))
        app.setPalette(palette)
    invocation.parse_args(["pymol", "-k", "-q"])
    window = PyMOLQtGUI()
    gui.createlegacypmgapp = window.createlegacypmgapp
    window.add_lineedit()
    window.resize(1550, 850)
    window.show()
    app.processEvents()
    with tempfile.TemporaryDirectory(prefix="PymolPlugins-compact-ui-") as temporary:
        directory = Path(temporary)
        os.environ["PYMOLPLUGINS_ANNOTATOR_HISTORY"] = str(directory / "history.json")
        os.environ["PYMOLPLUGINS_ANNOTATOR_MAPPINGS"] = str(directory / "mappings.json")
        os.environ["PYMOLPLUGINS_STRUCTURE_CACHE_DIR"] = str(directory / "cache")
        isolate_workspace_settings(directory, window, mode="docked")
        path = fixture(directory, 3, 15)
        annotation.STATE = annotation.AnnotatorState()
        panel = annotation.show_structure_annotator_panel()
        try:
            panel.source_path_edit.setText(str(path))
            click(panel.source_open_button)
            wait_for(app, lambda: annotation.STATE.files and not panel._csv_task_id)
            assert panel.main_tabs.currentIndex() == 0
            assert cmd.count_atoms(annotation.STATE.current_object) == 3
            metrics = ["AC.iptm", *(f"score_{index}" for index in range(11))]
            panel._columns_selected(metrics)
            wait_for(app, lambda: panel.review.scores.future is None)
            assert list(panel.score_footer.cards) == metrics
            geometry = check_layout(panel, window, annotation, app, output)
            check_review(panel, annotation, app, output)
            return {"status": "passed", "palette": "dark" if dark else "light",
                    "pymol": cmd.get_version()[0], "geometry": geometry}
        finally:
            panel.close()
            assert annotation._csv_async_pool().waitForDone(30000)
            flush_writes()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--dark", action="store_true")
    args = parser.parse_args()
    try:
        result = run(args.output, args.dark)
    except Exception:
        result = {"status": "failed", "traceback": traceback.format_exc()}
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    from pymol import cmd
    cmd.quit(0 if result["status"] == "passed" else 1)
