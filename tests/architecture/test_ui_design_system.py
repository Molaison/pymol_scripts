"""Phase 6 UI Design System & Anti-Pattern Guard verification suite.

Covers:
1. Primitive & Semantic Design Tokens + WCAG 2.1 AA contrast invariants (light & dark).
2. Zero-hack QSS & AST guard forbidding raw `#rrggbb` hex literals in Qt UI modules.
3. Live Qt anti-pattern defenses:
   - Scroll Hijacking (`install_wheel_guard`)
   - Focus Stealing (`safe_restore_focus`)
   - Modal Overuse (`show_non_modal_info`, `ErrorBanner`, non-modal `filter_dialog`)
   - Layout Shift (`InlineFeedbackBar`, `ShowPresetsDialog.scope_stack`, `BatchDialog` footer)
   - Mode Error (`ScopeBadge` semantic tones)
   - Flat Hierarchy & State Loss (`CollectionDialog` roles, read-only scrolling while busy)
   - False Affordance (`position_label` pointing-hand cursor, visible `QSplitter::handle`)
"""

from __future__ import annotations

import ast
from pathlib import Path
import re
import unittest
from unittest import mock

from pymolplugins.ui.tokens import (
    DARK_THEME,
    FONT_SIZE_PT,
    HIT_TARGET,
    LIGHT_THEME,
    RADIUS,
    SPACING,
    contrast_ratio,
    get_theme,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
PKG_ROOT = REPO_ROOT / "pymolplugins"
HEX_LITERAL_RE = re.compile(r"#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?\b")


def _imports_qt(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and "Qt" in node.module:
            return True
        if isinstance(node, ast.Import):
            if any("Qt" in alias.name for alias in node.names):
                return True
    return False


class TestDesignTokensAndContrast(unittest.TestCase):
    def test_spatial_grid_and_fitts_targets(self):
        for key in ("xs", "sm", "md", "lg", "xl"):
            self.assertEqual(SPACING[key] % 4, 0, f"SPACING[{key!r}] must sit on 4px grid")
        self.assertGreaterEqual(HIT_TARGET["control_min_height"], 28)
        self.assertGreaterEqual(HIT_TARGET["primary_min_height"], 32)
        self.assertGreaterEqual(HIT_TARGET["icon_button"], 32)
        self.assertGreaterEqual(HIT_TARGET["feedback_bar_min_height"], 28)
        self.assertLess(FONT_SIZE_PT["caption"], FONT_SIZE_PT["body"])
        self.assertLess(FONT_SIZE_PT["body"], FONT_SIZE_PT["section"])
        self.assertLess(FONT_SIZE_PT["section"], FONT_SIZE_PT["title"])
        self.assertGreater(RADIUS["lg"], RADIUS["sm"])

    def test_wcag_aa_contrast_light_and_dark(self):
        for name, theme in (("light", LIGHT_THEME), ("dark", DARK_THEME)):
            with self.subTest(theme=name):
                # Body & secondary text on canvas, subtle, and control surfaces: >= 4.5:1 (WCAG AA)
                for bg_name, bg in (
                    ("surface_canvas", theme.surface_canvas),
                    ("surface_subtle", theme.surface_subtle),
                    ("surface_control", theme.surface_control),
                ):
                    self.assertGreaterEqual(
                        contrast_ratio(theme.text_primary, bg),
                        4.5,
                        f"{name}: text_primary on {bg_name}",
                    )
                    self.assertGreaterEqual(
                        contrast_ratio(theme.text_secondary, bg),
                        4.5,
                        f"{name}: text_secondary on {bg_name}",
                    )
                    self.assertGreaterEqual(
                        contrast_ratio(theme.text_muted, bg),
                        4.5,
                        f"{name}: text_muted on {bg_name}",
                    )

                # Primary CTA & danger button contrast: >= 4.5:1
                self.assertGreaterEqual(
                    contrast_ratio(theme.text_on_accent, theme.accent_primary),
                    4.5,
                    f"{name}: primary button text",
                )
                self.assertGreaterEqual(
                    contrast_ratio(theme.danger_fg, theme.danger_bg),
                    4.5,
                    f"{name}: danger button text",
                )

                # Semantic status badges: >= 4.5:1
                for kind in ("good", "warn", "bad", "neutral", "error"):
                    fg = getattr(theme, f"status_{kind}_fg")
                    bg = getattr(theme, f"status_{kind}_bg")
                    self.assertGreaterEqual(
                        contrast_ratio(fg, bg),
                        4.5,
                        f"{name}: status_{kind}",
                    )

                # Scope badges (Mode Error prevention): >= 4.5:1
                for kind in ("object", "multi", "scene"):
                    fg = getattr(theme, f"scope_{kind}_fg")
                    bg = getattr(theme, f"scope_{kind}_bg")
                    self.assertGreaterEqual(
                        contrast_ratio(fg, bg),
                        4.5,
                        f"{name}: scope_{kind}",
                    )

                # Focus ring visibility against controls: >= 3.0:1 (WCAG 1.4.11)
                self.assertGreaterEqual(
                    contrast_ratio(theme.accent_focus, theme.surface_control),
                    3.0,
                    f"{name}: accent_focus visibility",
                )

    def test_no_raw_hex_color_literals_in_qt_ui_modules(self):
        """Enforce Single Source of Truth: only ui/tokens.py may define raw hex colors for Qt UI."""
        offenders = []
        for path in sorted(PKG_ROOT.rglob("*.py")):
            rel = path.relative_to(PKG_ROOT).as_posix()
            if rel == "ui/tokens.py":
                continue
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
            if not _imports_qt(tree):
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    matches = HEX_LITERAL_RE.findall(node.value)
                    if matches:
                        offenders.append((rel, node.lineno, matches))
        self.assertEqual(
            offenders,
            [],
            f"Raw hex color literals found in Qt UI modules (move to ui/tokens.py): {offenders}",
        )

    def test_no_regex_dark_mode_string_replacement_hack(self):
        panel_style_src = (PKG_ROOT / "ui" / "panel_style.py").read_text(encoding="utf-8")
        self.assertNotIn("_DARK_COLORS", panel_style_src)
        self.assertNotIn("_STYLE_COLORS", panel_style_src)
        self.assertNotIn("re.sub", panel_style_src)


def _qt_available() -> bool:
    try:
        from pymol.Qt import QtWidgets  # noqa: F401
        return True
    except Exception:
        return False


@unittest.skipUnless(_qt_available(), "Qt runtime required")
class TestLiveQtAntiPatternGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from pymol.Qt import QtWidgets

        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_workspace_qss_renders_light_and_dark_from_tokens(self):
        from pymolplugins.ui.panel_style import scrollbar_style, workspace_style

        light_qss = workspace_style(dark=False)
        dark_qss = workspace_style(dark=True)
        self.assertNotEqual(light_qss, dark_qss)
        for qss, theme in ((light_qss, LIGHT_THEME), (dark_qss, DARK_THEME)):
            self.assertIn(theme.surface_canvas, qss)
            self.assertIn(theme.accent_primary, qss)
            self.assertIn(theme.accent_focus, qss)
            self.assertIn("QSplitter::handle", qss)
            self.assertIn("role='danger'", qss)
            self.assertIn("role='scopeBadge'", qss)
            self.assertIn(theme.scrollbar_thumb, scrollbar_style(dark=(theme is DARK_THEME)))

    def test_wheel_guard_prevents_scroll_hijacking_and_forwards_to_scroll_area(self):
        from pymol.Qt import QtCore, QtGui, QtWidgets
        from pymolplugins.ui.interactions import install_wheel_guard

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.resize(260, 120)
        container = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(container)
        combo = QtWidgets.QComboBox(container)
        combo.addItems(["Alpha", "Beta", "Gamma"])
        spin = QtWidgets.QSpinBox(container)
        spin.setRange(0, 100)
        spin.setValue(10)
        layout.addWidget(combo)
        layout.addWidget(spin)
        spacer = QtWidgets.QWidget(container)
        spacer.setMinimumHeight(400)
        layout.addWidget(spacer)
        scroll.setWidget(container)
        scroll.show()
        self.app.processEvents()
        install_wheel_guard(scroll)

        self.assertEqual(combo.focusPolicy(), QtCore.Qt.StrongFocus)
        self.assertEqual(spin.focusPolicy(), QtCore.Qt.StrongFocus)

        # Unfocused spinbox/combo must ignore wheel events AND forward scroll to QScrollArea.
        combo.clearFocus()
        spin.clearFocus()
        self.assertEqual(scroll.verticalScrollBar().value(), 0)
        wheel = QtGui.QWheelEvent(
            QtCore.QPointF(5, 5),
            QtCore.QPointF(5, 5),
            QtCore.QPoint(0, 0),
            QtCore.QPoint(0, -120),
            QtCore.Qt.NoButton,
            QtCore.Qt.NoModifier,
            QtCore.Qt.NoScrollPhase,
            False,
        )
        self.app.sendEvent(spin, wheel)
        self.app.processEvents()
        self.assertEqual(spin.value(), 10)
        self.assertGreater(scroll.verticalScrollBar().value(), 0)

        wheel2 = QtGui.QWheelEvent(
            QtCore.QPointF(5, 5),
            QtCore.QPointF(5, 5),
            QtCore.QPoint(0, 0),
            QtCore.QPoint(0, -120),
            QtCore.Qt.NoButton,
            QtCore.Qt.NoModifier,
            QtCore.Qt.NoScrollPhase,
            False,
        )
        self.app.sendEvent(combo, wheel2)
        self.assertEqual(combo.currentIndex(), 0)
        scroll.close()
        scroll.deleteLater()

    def test_safe_restore_focus_never_steals_and_handles_docked_ejection(self):
        from pymol.Qt import QtWidgets
        from pymolplugins.ui.interactions import safe_restore_focus

        host = QtWidgets.QMainWindow()
        central = QtWidgets.QWidget(host)
        layout = QtWidgets.QHBoxLayout(central)
        outside = QtWidgets.QLineEdit(central)
        owner = QtWidgets.QWidget(central)
        owner_layout = QtWidgets.QVBoxLayout(owner)
        preview_btn = QtWidgets.QPushButton("Preview", owner)
        stop_btn = QtWidgets.QPushButton("Stop", owner)
        owner_layout.addWidget(preview_btn)
        owner_layout.addWidget(stop_btn)
        layout.addWidget(outside)
        layout.addWidget(owner)
        host.setCentralWidget(central)
        host.show()
        self.app.processEvents()

        # Inactive window: safe_restore_focus must return False and not steal focus.
        with mock.patch.object(host, "isActiveWindow", return_value=False):
            self.assertFalse(safe_restore_focus(owner, stop_btn))

        # Active window, user focused unrelated sibling outside owner: must not steal.
        with mock.patch.object(host, "isActiveWindow", return_value=True), \
                mock.patch.object(QtWidgets.QApplication, "focusWidget", return_value=outside):
            self.assertFalse(safe_restore_focus(owner, stop_btn, previous_focus=outside))

        # Docked focus ejection: previous_focus was preview_btn inside owner, disabling
        # it made Qt eject focus to sibling `outside` — safe_restore_focus restores to stop_btn.
        with mock.patch.object(host, "isActiveWindow", return_value=True), \
                mock.patch.object(QtWidgets.QApplication, "focusWidget", return_value=outside), \
                mock.patch.object(stop_btn, "setFocus") as set_focus:
            self.assertTrue(safe_restore_focus(owner, stop_btn, previous_focus=preview_btn))
            set_focus.assert_called_once()

        # Active window with focus dropped (None): safely restores to target.
        with mock.patch.object(host, "isActiveWindow", return_value=True), \
                mock.patch.object(QtWidgets.QApplication, "focusWidget", return_value=None), \
                mock.patch.object(stop_btn, "setFocus") as set_focus:
            self.assertTrue(safe_restore_focus(owner, stop_btn))
            set_focus.assert_called_once()
        host.close()
        host.deleteLater()

    def test_show_non_modal_info_does_not_block_viewport(self):
        from pymol.Qt import QtWidgets
        from pymolplugins.ui.interactions import show_non_modal_info

        parent = QtWidgets.QWidget()
        box = show_non_modal_info(parent, "Help", "Non-blocking guidance")
        self.assertIsInstance(box, QtWidgets.QMessageBox)
        self.assertFalse(box.isModal())
        self.assertEqual(box.text(), "Non-blocking guidance")
        box.close()
        parent.deleteLater()

    def test_inline_feedback_bar_has_zero_layout_shift(self):
        from pymol.Qt import QtWidgets
        from pymolplugins.ui.panel_style import InlineFeedbackBar

        win = QtWidgets.QWidget()
        win.resize(480, 260)
        layout = QtWidgets.QVBoxLayout(win)
        body = QtWidgets.QLabel("Main content", win)
        bar = InlineFeedbackBar(win, cancel_text="Cancel", collapse_status=True)
        layout.addWidget(body, 1)
        layout.addWidget(bar)
        win.show()
        self.app.processEvents()

        # When empty, status is hidden (compat) yet space is pre-reserved.
        self.assertFalse(bar.status.isVisible())
        idle_body_height = body.height()
        idle_bar_y = bar.y()

        bar.set_busy(True, text="Running task…")
        self.app.processEvents()
        self.assertTrue(bar.progress.isVisible())
        self.assertTrue(bar.cancel_button.isVisible())
        self.assertTrue(bar.status.isVisible())
        self.assertEqual(body.height(), idle_body_height)
        self.assertEqual(bar.y(), idle_bar_y)

        bar.set_busy(False, text="")
        self.app.processEvents()
        self.assertFalse(bar.progress.isVisible())
        self.assertFalse(bar.cancel_button.isVisible())
        self.assertFalse(bar.status.isVisible())
        self.assertEqual(body.height(), idle_body_height)
        self.assertEqual(bar.y(), idle_bar_y)
        win.close()
        win.deleteLater()

    def test_show_presets_scope_badge_and_zero_tab_layout_shift(self):
        from pymolplugins.host.show_presets import ShowPresetsDialog
        from pymolplugins.ui.panel_style import ScopeBadge

        dialog = ShowPresetsDialog()
        dialog.show()
        self.app.processEvents()
        self.assertIsInstance(dialog.scope_label, ScopeBadge)

        tab_y_by_index = []
        tones = []
        for idx in (0, 1, 2):
            dialog.tabs.setCurrentIndex(idx)
            self.app.processEvents()
            tab_y_by_index.append(dialog.tabs.geometry().y())
            tones.append(dialog.scope_label.property("tone"))

        self.assertEqual(tones, ["object", "multi", "scene"])
        self.assertEqual(len(set(tab_y_by_index)), 1, f"Tabs shifted vertically: {tab_y_by_index}")
        dialog.close()
        dialog.deleteLater()

    def test_collections_dialog_hierarchy_inline_error_busy_scroll_and_splitter_roundtrip(self):
        import os
        import tempfile
        from pymol.Qt import QtWidgets
        from pymolplugins.collections.plugin import CollectionDialog

        with tempfile.TemporaryDirectory(prefix="pp-ui-settings-") as tmp:
            settings_path = str(Path(tmp) / "ui.ini")
            with mock.patch.dict(os.environ, {"PYMOLPLUGINS_UI_SETTINGS": settings_path}):
                dialog = CollectionDialog()
                dialog.show()
                self.app.processEvents()

                # 3-tier button hierarchy: primary, danger, quiet present
                roles = {btn.text(): btn.property("role") for btn in dialog.buttons}
                self.assertEqual(roles["生成 Collection"], "primary")
                self.assertEqual(roles["批量导出 PNG"], "primary")
                self.assertEqual(roles["删除"], "danger")
                self.assertEqual(roles["恢复原场景"], "quiet")

                # Inline error banner without modal QMessageBox
                with mock.patch.object(QtWidgets.QMessageBox, "warning") as modal_warn:
                    dialog.show_error(ValueError("Synthetic validation error"))
                modal_warn.assert_not_called()
                self.assertTrue(dialog.error_banner.isVisible())
                self.assertIn("Synthetic validation error", dialog.error_banner.label.text())

                # Busy mode disables mutating forms/buttons while keeping sample list scrollable
                dialog.set_busy(True)
                self.assertFalse(dialog.sampling.isEnabled())
                self.assertFalse(dialog.rendering.isEnabled())
                self.assertTrue(dialog.samples.isEnabled())
                self.assertTrue(dialog.settings_scroll.isEnabled())
                dialog.set_busy(False)
                self.assertTrue(dialog.sampling.isEnabled())

                # Splitter sizes persist cleanly via isolated settings file on closeEvent
                dialog.body.setSizes([420, 580])
                self.app.processEvents()
                saved = dialog.body.sizes()
                dialog.close()
                dialog.deleteLater()
                self.app.processEvents()
                self.assertTrue(Path(settings_path).is_file())

                reopened = CollectionDialog()
                reopened.show()
                self.app.processEvents()
                self.assertAlmostEqual(reopened.body.sizes()[0], saved[0], delta=4)
                reopened.close()
                reopened.deleteLater()

    def test_batch_page_zero_shift_footer(self):
        from pymol import cmd
        from pymolplugins.targets.batch_widgets import BatchPage

        page = BatchPage(cmd, lambda fn: fn())
        self.assertTrue(page.progress.sizePolicy().retainSizeWhenHidden())
        self.assertTrue(page.stop_button.sizePolicy().retainSizeWhenHidden())
        page.close()
        page.deleteLater()

    def test_annotator_layout_non_modal_filter_closes_with_panel_and_pointer_cursor(self):
        from pymol.Qt import QtCore
        from pymolplugins.annotation.plugin import StructureAnnotatorPanel

        panel = StructureAnnotatorPanel()
        panel.show()
        self.app.processEvents()
        self.assertFalse(panel.filter_dialog.isModal())
        self.assertEqual(panel.position_label.cursor().shape(), QtCore.Qt.PointingHandCursor)
        self.assertTrue(panel.progress_bar.sizePolicy().retainSizeWhenHidden())
        self.assertTrue(panel.cancel_task_button.sizePolicy().retainSizeWhenHidden())
        self.assertTrue(panel.status_label.sizePolicy().retainSizeWhenHidden())
        self.assertFalse(panel.status_label.isVisible())

        # Non-modal filter dialog must close when the owner panel closes (no orphan dialog).
        panel.filter_dialog.show()
        self.app.processEvents()
        self.assertTrue(panel.filter_dialog.isVisible())
        panel.close()
        self.app.processEvents()
        self.assertFalse(panel.filter_dialog.isVisible())
        panel.deleteLater()

    def test_pre_phase6_hot_reload_instances_remain_safe(self):
        """Simulate pre-Phase-6 live instances missing new Phase 6 attributes after hot reload."""
        from pymol.Qt import QtWidgets
        from pymolplugins.host.show_presets import ShowPresetsDialog
        from pymolplugins.ui.panel_style import ElidedLabel, StatusLabel

        status = StatusLabel()
        del status._collapse_when_empty
        status.setText("Hot reloaded")
        self.assertTrue(status.isVisibleTo(status))
        status.setText("")
        self.assertTrue(status.isHidden())
        status.deleteLater()

        elided = ElidedLabel("long_structure_identifier.cif")
        del elided._elide_mode
        del elided._error
        elided.resize(120, 24)
        elided.grab()  # Exercises paintEvent without AttributeError
        elided.deleteLater()

        presets = ShowPresetsDialog()
        del presets.scope_stack
        plain_scope = QtWidgets.QLabel(presets)
        presets.scope_label = plain_scope
        presets._tab_changed(1)
        presets._tab_changed(2)
        presets._tab_changed(0)
        self.assertIn("Object", plain_scope.text())
        presets.close()
        presets.deleteLater()


if __name__ == "__main__":
    unittest.main()
