"""Phase 8 User-Centered UX Interaction & Static Guardrail Verification Suite.

Enforces the engineering contracts defined in ``docs/ux_evaluation_playbook.md``
and Section 4 of ``docs/ui_design_guidelines.md`` under ``QT_QPA_PLATFORM=offscreen``:

1. Shared Phase 8 UX widgets (``pymolplugins/ui/ux_widgets.py``):
   - ``ActiveModeChipBar`` (anti-Mode-Error removable chips)
   - ``InlineJumpBadge`` (in-place jump editing with inline validation & Esc cancel)
   - ``ShortcutCheatSheetDialog`` (modeless shortcut discovery closing on Esc / ?)
2. Enhanced ``InlineFeedbackBar`` (``pymolplugins/ui/panel_style.py``):
   - Transient reversible microinteractions (``show_transient`` + ``action_text``)
   - Determinate vs indeterminate progress
   - Zero vertical layout shift across idle -> transient+action -> determinate -> busy -> idle
3. Inline validation & safe destructive confirmation (``pymolplugins/ui/interactions.py``):
   - ``set_inline_validity`` state/tooltip/accessibility round-trip
   - ``confirm_destructive`` explicit verb button with Cancel as default & escape button
4. Static AST & documentation guardrails:
   - Zero raw ``#hex`` literals in ``ux_widgets.py`` and all Qt UI modules
   - Zero Layer-2 workspace imports in ``pymolplugins/ui/ux_widgets.py``
   - UX evaluation playbook & design guideline cross-references present
"""

from __future__ import annotations

import ast
from pathlib import Path
import re
import unittest
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[2]
PKG_ROOT = REPO_ROOT / "pymolplugins"
UX_WIDGETS_PATH = PKG_ROOT / "ui" / "ux_widgets.py"
PLAYBOOK_PATH = REPO_ROOT / "docs" / "ux_evaluation_playbook.md"
GUIDELINES_PATH = REPO_ROOT / "docs" / "ui_design_guidelines.md"

LAYER_2_WORKSPACES = frozenset(
    {"annotation", "collections", "host", "rfd4", "targets", "tasks"}
)
HEX_LITERAL_RE = re.compile(r"#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?\b")


def _imports_qt(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and "Qt" in node.module:
            return True
        if isinstance(node, ast.Import):
            if any("Qt" in alias.name for alias in node.names):
                return True
    return False


def _resolve_relative_module(pkg_parts: list[str], level: int, module: str | None) -> str:
    up = max(0, level - 1)
    if up > len(pkg_parts):
        base: list[str] = []
    elif up:
        base = pkg_parts[: len(pkg_parts) - up]
    else:
        base = list(pkg_parts)
    if module:
        return ".".join([*base, *module.split(".")])
    return ".".join(base)


def _iter_module_imports(path: Path) -> list[str]:
    rel = path.relative_to(PKG_ROOT).with_suffix("")
    parts = list(rel.parts)
    pkg_parts = ["pymolplugins", *parts[:-1]]
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imported: list[str] = []

    import_module_aliases = {"import_module"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "importlib":
            for alias in node.names:
                if alias.name == "import_module":
                    import_module_aliases.add(alias.asname or alias.name)

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                if node.module:
                    imported.append(_resolve_relative_module(pkg_parts, node.level, node.module))
                else:
                    for alias in node.names:
                        if alias.name != "*":
                            imported.append(
                                _resolve_relative_module(pkg_parts, node.level, alias.name)
                            )
            elif node.module:
                imported.append(node.module)
                if node.module == "pymolplugins":
                    for alias in node.names:
                        if alias.name != "*":
                            imported.append(f"pymolplugins.{alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imported.append(alias.name)
        elif isinstance(node, ast.Call):
            fn = node.func
            is_import_module = (
                (isinstance(fn, ast.Attribute) and fn.attr == "import_module")
                or (isinstance(fn, ast.Name) and fn.id in import_module_aliases)
            )
            is_dunder_import = (
                (isinstance(fn, ast.Name) and fn.id == "__import__")
                or (isinstance(fn, ast.Attribute) and fn.attr == "__import__")
            )
            if not (is_import_module or is_dunder_import):
                continue
            name_node = node.args[0] if node.args else None
            for kw in node.keywords:
                if kw.arg == "name":
                    name_node = kw.value
            if isinstance(name_node, ast.Constant) and isinstance(name_node.value, str):
                target = name_node.value
                if is_import_module and target.startswith("."):
                    dots = len(target) - len(target.lstrip("."))
                    imported.append(
                        _resolve_relative_module(pkg_parts, dots, target[dots:] or None)
                    )
                else:
                    imported.append(target)
    return imported


def _qt_available() -> bool:
    try:
        from pymol.Qt import QtWidgets  # noqa: F401
        return True
    except Exception:
        return False


class TestUXStaticGuardrails(unittest.TestCase):
    """Static AST and documentation invariants for Phase 8 UX modules."""

    def test_no_raw_hex_literals_in_ux_widgets_and_qt_ui_modules(self):
        self.assertTrue(UX_WIDGETS_PATH.is_file(), f"Missing {UX_WIDGETS_PATH}")
        offenders = []
        for path in sorted(PKG_ROOT.rglob("*.py")):
            rel = path.relative_to(PKG_ROOT).as_posix()
            if rel == "ui/tokens.py":
                continue
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
            if path != UX_WIDGETS_PATH and not _imports_qt(tree):
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    matches = HEX_LITERAL_RE.findall(node.value)
                    if matches:
                        offenders.append((rel, node.lineno, matches))
        self.assertEqual(
            offenders,
            [],
            f"Raw #hex color literals forbidden outside ui/tokens.py: {offenders}",
        )

    def test_ux_widgets_never_imports_layer2_workspaces(self):
        self.assertTrue(UX_WIDGETS_PATH.is_file(), f"Missing {UX_WIDGETS_PATH}")
        forbidden = []
        for mod in _iter_module_imports(UX_WIDGETS_PATH):
            if mod.startswith("pymolplugins."):
                parts = mod.split(".")
                if len(parts) >= 2 and parts[1] in LAYER_2_WORKSPACES:
                    forbidden.append(mod)
        self.assertEqual(
            forbidden,
            [],
            f"pymolplugins/ui/ux_widgets.py must never import Layer-2 workspaces: {forbidden}",
        )

    def test_ux_playbook_and_guidelines_exist_and_cross_reference(self):
        self.assertTrue(PLAYBOOK_PATH.is_file(), f"Missing {PLAYBOOK_PATH}")
        self.assertTrue(GUIDELINES_PATH.is_file(), f"Missing {GUIDELINES_PATH}")
        playbook = PLAYBOOK_PATH.read_text(encoding="utf-8")
        guidelines = GUIDELINES_PATH.read_text(encoding="utf-8")

        for expected_term in (
            "ActiveModeChipBar",
            "InlineJumpBadge",
            "ShortcutCheatSheetDialog",
            "set_inline_validity",
            "confirm_destructive",
            "Time on Task",
            "Task Success Rate",
            "Error Rate",
            "Learnability",
            "Expert Efficiency",
            "Task 1",
            "Task 2",
            "Task 3",
            "Task 4",
            "Task 5",
        ):
            self.assertIn(expected_term, playbook)

        self.assertIn("docs/ux_evaluation_playbook.md", guidelines)
        self.assertIn("pymolplugins/ui/ux_widgets.py", guidelines)


@unittest.skipUnless(_qt_available(), "Qt runtime required")
class TestUXWidgets(unittest.TestCase):
    """Live offscreen Qt tests for shared Phase 8 widgets in pymolplugins/ui/ux_widgets.py."""

    @classmethod
    def setUpClass(cls):
        from pymol.Qt import QtWidgets

        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_active_mode_chip_bar_lifecycle_and_clear_callback(self):
        from pymol.Qt import QtCore, QtWidgets
        from pymolplugins.ui.ux_widgets import ActiveModeChipBar

        host = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(host)
        bar = ActiveModeChipBar(host)
        layout.addWidget(bar)
        host.show()
        self.app.processEvents()

        # Hidden when empty
        self.assertFalse(bar.isVisible())
        self.assertEqual(bar.chip_keys, ())

        cleared: list[str] = []

        def clear_filter():
            cleared.append("filter")
            # Simulate workspace clearing the active filter and re-syncing remaining chips
            bar.set_chips([("locked", "Read-only snapshot", "neutral", None)])

        bar.set_chips(
            [
                ("filter", "Score >= 0.8", "caution", clear_filter),
                ("blank", "   ", "info", lambda: None),  # Blank label ignored
                ("locked", "Read-only snapshot", "neutral", None),
            ]
        )
        self.app.processEvents()

        self.assertTrue(bar.isVisible())
        self.assertEqual(bar.chip_keys, ("filter", "locked"))
        self.assertEqual(len(bar._chips), 2)

        removable_chip, static_chip = bar._chips
        self.assertEqual(removable_chip.property("role"), "modeChip")
        self.assertEqual(removable_chip.property("tone"), "caution")
        self.assertIn("×", removable_chip.text())
        self.assertEqual(removable_chip.cursor().shape(), QtCore.Qt.PointingHandCursor)
        self.assertTrue(removable_chip.isEnabled())

        self.assertEqual(static_chip.property("tone"), "neutral")
        self.assertNotIn("×", static_chip.text())
        self.assertFalse(static_chip.isEnabled())

        # Clicking removable chip invokes callback and updates chip_keys
        removable_chip.click()
        self.app.processEvents()
        self.assertEqual(cleared, ["filter"])
        self.assertEqual(bar.chip_keys, ("locked",))
        self.assertTrue(bar.isVisible())

        # Clearing all chips hides the bar cleanly
        bar.set_chips([])
        self.app.processEvents()
        self.assertEqual(bar.chip_keys, ())
        self.assertFalse(bar.isVisible())

        host.close()
        host.deleteLater()

    def test_inline_jump_badge_valid_invalid_and_escape_flow(self):
        from pymol.Qt import QtCore, QtGui, QtWidgets
        from pymolplugins.ui.ux_widgets import InlineJumpBadge

        host = QtWidgets.QWidget()
        layout = QtWidgets.QHBoxLayout(host)
        badge = InlineJumpBadge(host)
        layout.addWidget(badge)
        host.show()
        self.app.processEvents()

        jumped: list[int] = []
        badge.jumpRequested.connect(jumped.append)

        # Empty state (0 / 0): disabled, begin_edit is a no-op
        self.assertEqual(badge.button.text(), "0 / 0")
        self.assertFalse(badge.button.isEnabled())
        badge.begin_edit()
        self.assertIs(badge._stack.currentWidget(), badge.button)

        # Populated position displays current / total
        badge.set_position(3, 10)
        self.assertEqual(badge.button.text(), "3 / 10")
        self.assertTrue(badge.button.isEnabled())

        # Clicking enters in-place edit mode
        badge.button.click()
        self.app.processEvents()
        self.assertIs(badge._stack.currentWidget(), badge.editor)
        self.assertEqual(badge.editor.text(), "3")
        self.assertEqual(badge.editor.property("invalid"), "false")

        # Invalid out-of-range and non-numeric inputs mark invalid="true" & block emission
        for bad_text in ("0", "11", "-4", "abc", ""):
            badge.editor.setText(bad_text)
            self.app.processEvents()
            self.assertEqual(
                badge.editor.property("invalid"),
                "true",
                f"Expected invalid='true' for {bad_text!r}",
            )
            self.assertIn("1 and 10", badge.editor.toolTip())
            badge.editor.returnPressed.emit()
            self.assertEqual(jumped, [])
            self.assertIs(badge._stack.currentWidget(), badge.editor)

        # Valid number clears invalid state, emits jumpRequested(n), and exits edit mode
        badge.editor.setText("7")
        self.app.processEvents()
        self.assertEqual(badge.editor.property("invalid"), "false")
        badge.editor.returnPressed.emit()
        self.app.processEvents()
        self.assertEqual(jumped, [7])
        self.assertIs(badge._stack.currentWidget(), badge.button)

        # Pressing Esc cancels edit cleanly without emitting jumpRequested
        badge.button.click()
        self.app.processEvents()
        badge.editor.setText("999")
        self.assertEqual(badge.editor.property("invalid"), "true")
        esc_event = QtGui.QKeyEvent(
            QtCore.QEvent.KeyPress, QtCore.Qt.Key_Escape, QtCore.Qt.NoModifier
        )
        self.app.sendEvent(badge.editor, esc_event)
        self.app.processEvents()
        self.assertIs(badge._stack.currentWidget(), badge.button)
        self.assertEqual(badge.editor.property("invalid"), "false")
        self.assertEqual(jumped, [7])

        # FocusOut cancels edit cleanly
        badge.button.click()
        self.assertIs(badge._stack.currentWidget(), badge.editor)
        focus_out = QtGui.QFocusEvent(QtCore.QEvent.FocusOut)
        self.app.sendEvent(badge.editor, focus_out)
        self.assertIs(badge._stack.currentWidget(), badge.button)

        host.close()
        host.deleteLater()

    def test_shortcut_cheat_sheet_is_non_modal_and_closes_on_escape_or_question(self):
        from pymol.Qt import QtCore, QtGui, QtWidgets
        from pymolplugins.ui.ux_widgets import ShortcutCheatSheetDialog

        sections = [
            ("Navigation", [("J / K", "Next / previous candidate"), ("G", "Jump to index")]),
            ("Review", [("1–4", "Assign rating"), ("?", "Toggle this cheat sheet")]),
        ]
        dlg = ShortcutCheatSheetDialog(sections, title="Annotator Shortcuts")
        dlg.show()
        self.app.processEvents()

        self.assertFalse(dlg.isModal())
        self.assertTrue(dlg.isVisible())
        groups = dlg.findChildren(QtWidgets.QGroupBox)
        self.assertEqual([g.title() for g in groups], ["Navigation", "Review"])

        # Esc closes cleanly
        esc_event = QtGui.QKeyEvent(
            QtCore.QEvent.KeyPress, QtCore.Qt.Key_Escape, QtCore.Qt.NoModifier
        )
        self.app.sendEvent(dlg, esc_event)
        self.app.processEvents()
        self.assertFalse(dlg.isVisible())

        # Re-open and close on '?'
        dlg.show()
        self.app.processEvents()
        self.assertTrue(dlg.isVisible())
        q_event = QtGui.QKeyEvent(
            QtCore.QEvent.KeyPress, QtCore.Qt.Key_Question, QtCore.Qt.ShiftModifier, "?"
        )
        self.app.sendEvent(dlg, q_event)
        self.app.processEvents()
        self.assertFalse(dlg.isVisible())

        dlg.deleteLater()


@unittest.skipUnless(_qt_available(), "Qt runtime required")
class TestInlineFeedbackBarUX(unittest.TestCase):
    """Tests for Phase 8 InlineFeedbackBar microinteractions, determinate progress, and layout stability."""

    @classmethod
    def setUpClass(cls):
        from pymol.Qt import QtWidgets

        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def _assert_lifecycle_zero_shift(self, *, styled: bool):
        from pymol.Qt import QtWidgets
        from pymolplugins.ui.panel_style import InlineFeedbackBar, apply_style

        win = QtWidgets.QWidget()
        win.resize(520, 280)
        if styled:
            apply_style(win, "uxFeedbackHost")
        layout = QtWidgets.QVBoxLayout(win)
        body = QtWidgets.QLabel("Primary structural viewport details", win)
        bar = InlineFeedbackBar(win, cancel_text="Cancel", collapse_status=True)
        layout.addWidget(body, 1)
        layout.addWidget(bar)
        win.show()
        self.app.processEvents()

        baseline = (body.height(), bar.y(), bar.height())

        def assert_zero_shift(stage: str):
            self.app.processEvents()
            current = (body.height(), bar.y(), bar.height())
            self.assertEqual(
                current,
                baseline,
                f"Vertical layout shift detected at stage {stage!r} (styled={styled}): "
                f"expected (body_h, bar_y, bar_h)={baseline}, got {current}",
            )

        # 1. Idle -> transient with reversible Undo action
        undone = []
        bar.show_transient("Saved", action_text="Undo", on_action=lambda: undone.append(True))
        assert_zero_shift("transient+action")
        self.assertTrue(bar.status.isVisible())
        self.assertEqual(bar.status.text(), "Saved")
        self.assertTrue(bar.action_button.isVisible())
        self.assertTrue(bar.action_button.isEnabled())
        self.assertEqual(bar.action_button.text(), "Undo")

        # 2. Clicking action invokes callback and clears action button
        bar.action_button.click()
        assert_zero_shift("after-undo-click")
        self.assertEqual(undone, [True])
        self.assertFalse(bar.action_button.isVisible())
        self.assertFalse(bar.action_button.isEnabled())
        self.assertEqual(bar.action_button.text(), "")

        # 3. Determinate progress (known total) with and without cancel
        bar.set_determinate_progress(3, 10, text="Processing 3 / 10", show_cancel=True)
        assert_zero_shift("determinate-with-cancel")
        self.assertTrue(bar.progress.isVisible())
        self.assertEqual(bar.progress.minimum(), 0)
        self.assertEqual(bar.progress.maximum(), 10)
        self.assertEqual(bar.progress.value(), 3)
        self.assertTrue(bar.cancel_button.isVisible())

        bar.set_determinate_progress(8, 10, text="Processing 8 / 10", show_cancel=False)
        assert_zero_shift("determinate-no-cancel")
        self.assertEqual(bar.progress.value(), 8)
        self.assertFalse(bar.cancel_button.isVisible())

        # 4. Indeterminate busy clears any lingering action and shows indeterminate progress
        bar.show_transient("Queued", action_text="Revert", on_action=lambda: undone.append(False))
        bar.set_busy(True, text="Connecting to worker…", indeterminate=True)
        assert_zero_shift("busy-indeterminate")
        self.assertFalse(bar.action_button.isVisible())
        self.assertEqual(bar.progress.minimum(), 0)
        self.assertEqual(bar.progress.maximum(), 0)
        self.assertTrue(bar.progress.isVisible())
        self.assertTrue(bar.cancel_button.isVisible())

        # 5. Back to idle
        bar.set_busy(False, text="")
        assert_zero_shift("idle-final")
        self.assertFalse(bar.progress.isVisible())
        self.assertFalse(bar.cancel_button.isVisible())
        self.assertFalse(bar.status.isVisible())

        win.close()
        win.deleteLater()

    def test_transient_action_and_zero_vertical_shift_across_all_states(self):
        self._assert_lifecycle_zero_shift(styled=False)
        self._assert_lifecycle_zero_shift(styled=True)


@unittest.skipUnless(_qt_available(), "Qt runtime required")
class TestInteractionHelpersUX(unittest.TestCase):
    """Tests for Phase 8 helpers in pymolplugins/ui/interactions.py."""

    @classmethod
    def setUpClass(cls):
        from pymol.Qt import QtWidgets

        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_set_inline_validity_toggles_state_and_restores_tooltip(self):
        from pymol.Qt import QtWidgets
        from pymolplugins.ui.interactions import set_inline_validity

        line_edit = QtWidgets.QLineEdit()
        line_edit.setToolTip("Enter a PyMOL atom selection")

        # Mark invalid
        set_inline_validity(line_edit, False, "Invalid syntax")
        self.assertEqual(line_edit.property("invalid"), "true")
        self.assertEqual(line_edit.toolTip(), "Invalid syntax")
        self.assertEqual(line_edit.accessibleDescription(), "Invalid syntax")

        # Restore valid -> original tooltip restored, accessibleDescription cleared
        set_inline_validity(line_edit, True)
        self.assertEqual(line_edit.property("invalid"), "false")
        self.assertEqual(line_edit.toolTip(), "Enter a PyMOL atom selection")
        self.assertEqual(line_edit.accessibleDescription(), "")

        # Widget with empty original tooltip restores to empty string
        bare_edit = QtWidgets.QLineEdit()
        set_inline_validity(bare_edit, False, "Required")
        self.assertEqual(bare_edit.toolTip(), "Required")
        set_inline_validity(bare_edit, True)
        self.assertEqual(bare_edit.toolTip(), "")

        # None is safely ignored
        set_inline_validity(None, False, "No-op")

        line_edit.deleteLater()
        bare_edit.deleteLater()

    def test_confirm_destructive_uses_explicit_verb_and_safe_cancel_default(self):
        from pymol.Qt import QtWidgets
        from pymolplugins.ui.interactions import confirm_destructive

        parent = QtWidgets.QWidget()

        # Case 1: User presses Cancel (or hits Enter/Esc default) -> returns False
        captured_cancel: dict = {}

        def fake_exec_cancel(box):
            captured_cancel["title"] = box.windowTitle()
            captured_cancel["text"] = box.text()
            captured_cancel["detail"] = box.informativeText()
            captured_cancel["icon"] = box.icon()
            buttons = {btn.text(): (btn, box.buttonRole(btn)) for btn in box.buttons()}
            captured_cancel["buttons"] = buttons
            captured_cancel["default"] = box.defaultButton()
            captured_cancel["escape"] = box.escapeButton()
            cancel_btn = buttons["Cancel"][0]
            box._pp_clicked = cancel_btn
            return 0

        with mock.patch.object(
            QtWidgets.QMessageBox, "exec_", fake_exec_cancel
        ), mock.patch.object(
            QtWidgets.QMessageBox,
            "clickedButton",
            lambda box: getattr(box, "_pp_clicked", None),
        ):
            confirmed = confirm_destructive(
                parent,
                "Delete Collection",
                "Delete 'binder_round3'?",
                confirm_text="Delete Collection",
                detail="This removes saved metadata from disk.",
            )

        self.assertFalse(confirmed)
        self.assertEqual(captured_cancel["title"], "Delete Collection")
        self.assertEqual(captured_cancel["text"], "Delete 'binder_round3'?")
        self.assertEqual(captured_cancel["detail"], "This removes saved metadata from disk.")
        self.assertEqual(captured_cancel["icon"], QtWidgets.QMessageBox.Warning)

        buttons = captured_cancel["buttons"]
        self.assertIn("Delete Collection", buttons)
        self.assertIn("Cancel", buttons)
        confirm_btn, confirm_role = buttons["Delete Collection"]
        cancel_btn, cancel_role = buttons["Cancel"]
        self.assertEqual(confirm_role, QtWidgets.QMessageBox.DestructiveRole)
        self.assertEqual(cancel_role, QtWidgets.QMessageBox.RejectRole)
        self.assertIs(captured_cancel["default"], cancel_btn)
        self.assertIs(captured_cancel["escape"], cancel_btn)

        # Case 2: User explicitly clicks the destructive verb button -> returns True
        def fake_exec_confirm(box):
            for btn in box.buttons():
                if btn.text() == "Delete Collection":
                    box._pp_clicked = btn
                    break
            return 0

        with mock.patch.object(
            QtWidgets.QMessageBox, "exec_", fake_exec_confirm
        ), mock.patch.object(
            QtWidgets.QMessageBox,
            "clickedButton",
            lambda box: getattr(box, "_pp_clicked", None),
        ):
            confirmed_yes = confirm_destructive(
                parent,
                "Delete Collection",
                "Delete 'binder_round3'?",
                confirm_text="Delete Collection",
            )

        self.assertTrue(confirmed_yes)
        parent.deleteLater()


@unittest.skipUnless(_qt_available(), "Qt runtime required")
class TestPhase8WorkspaceIntegrationUX(unittest.TestCase):
    """End-to-end integration tests for Phase 8 Modules 8A, 8B, and 8C."""

    @classmethod
    def setUpClass(cls):
        from pymol.Qt import QtWidgets

        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_8a_command_palette_bilingual_search_navigation_and_modeless(self):
        from pymol.Qt import QtCore, QtGui
        from pymolplugins.host.command_palette import (
            CommandPaletteDialog,
            build_palette_entries,
            filter_palette_entries,
        )

        entries = build_palette_entries(scene_objects=("1abc", "2def"))
        self.assertGreater(len(entries), 20)
        for query in ("表面", "interface", "annotator", "命令面板"):
            matches = filter_palette_entries(entries, query)
            self.assertTrue(matches, f"Expected matches for bilingual query {query!r}")

        dlg = CommandPaletteDialog()
        try:
            dlg.show()
            self.app.processEvents()
            self.assertFalse(dlg.isModal())
            dlg.search_input.setText("表面")
            self.app.processEvents()
            self.assertGreater(dlg.results_list.count(), 0)

            first_row = dlg.results_list.currentRow()
            down_evt = QtGui.QKeyEvent(
                QtCore.QEvent.KeyPress, QtCore.Qt.Key_Down, QtCore.Qt.NoModifier
            )
            self.app.sendEvent(dlg.search_input, down_evt)
            self.app.processEvents()
            if dlg.results_list.count() > 1:
                self.assertEqual(dlg.results_list.currentRow(), first_row + 1)

            esc_evt = QtGui.QKeyEvent(
                QtCore.QEvent.KeyPress, QtCore.Qt.Key_Escape, QtCore.Qt.NoModifier
            )
            self.app.sendEvent(dlg.search_input, esc_evt)
            self.app.processEvents()
            self.assertFalse(dlg.isVisible())
        finally:
            dlg.close()
            dlg.deleteLater()

    def test_8b_annotator_panel_ux_surfaces_and_modeless_cheatsheet(self):
        from pymolplugins.annotation.plugin import StructureAnnotatorPanel

        panel = StructureAnnotatorPanel()
        try:
            panel.show()
            self.app.processEvents()
            self.assertTrue(hasattr(panel, "active_mode_chips"))
            self.assertTrue(hasattr(panel, "position_jump_badge"))
            self.assertTrue(hasattr(panel, "batch_selection_bar"))
            self.assertFalse(panel.batch_selection_bar.isVisible())

            # Filter live inline validation catches condition syntax error without modal popup
            panel.filter_edit.setText("where: score >=")
            self.app.processEvents()
            self.assertEqual(panel.filter_edit.property("invalid"), "true")
            panel.filter_edit.setText("")
            self.app.processEvents()
            self.assertEqual(panel.filter_edit.property("invalid"), "false")

            # Shortcut cheat sheet opens modeless and closes with parent panel
            panel._show_shortcut_cheatsheet()
            self.app.processEvents()
            cheat = getattr(panel, "_shortcut_dialog", None)
            self.assertIsNotNone(cheat)
            self.assertFalse(cheat.isModal())
            self.assertTrue(cheat.isVisible())

            panel.close()
            self.app.processEvents()
            self.assertFalse(cheat.isVisible())
        finally:
            panel.close()
            panel.deleteLater()

    def test_8c_no_blocking_error_qmessagebox_and_inline_validation_widgets(self):
        # 1. Static guard: residual blocking QMessageBox.warning/critical removed
        for rel in (
            "annotation/reference_track_widgets.py",
            "annotation/review_check_widgets.py",
            "host/workspace.py",
        ):
            src = (PKG_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("QMessageBox.warning", src, rel)
            self.assertNotIn("QMessageBox.critical", src, rel)

        # 2. Inline ErrorBanner present on ReferenceTrackDialog and ReviewCheckDialog
        from pymolplugins.annotation.reference_track_widgets import ReferenceTrackDialog
        from pymolplugins.annotation.review_check_widgets import ReviewCheckDialog

        ref_dlg = ReferenceTrackDialog(None, {}, None, None)
        check_dlg = ReviewCheckDialog(
            {
                "rows": 0,
                "paths_checked": 0,
                "errors": 0,
                "warnings": 0,
                "issues": [],
                "filters": [],
            }
        )
        try:
            self.assertTrue(hasattr(ref_dlg, "error_banner"))
            self.assertTrue(hasattr(check_dlg, "error_banner"))
        finally:
            ref_dlg.close()
            ref_dlg.deleteLater()
            check_dlg.close()
            check_dlg.deleteLater()

        # 3. BatchPage exposes InlineFeedbackBar + retry state without layout shift
        from pymol import cmd
        from pymolplugins.targets.batch_widgets import BatchPage

        page = BatchPage(cmd, lambda *_args, **_kw: None)
        try:
            page.show()
            self.app.processEvents()
            self.assertTrue(hasattr(page, "feedback_bar"))
            self.assertTrue(hasattr(page, "_retry_failed_items"))
            page.feedback_bar.set_determinate_progress(2, 5, text="2/5", show_cancel=True)
            self.assertEqual(page.feedback_bar.progress.maximum(), 5)
            self.assertEqual(page.feedback_bar.progress.value(), 2)
        finally:
            page.close()
            page.deleteLater()

    def test_phase8_audit_regression_guards(self):
        """Lock in key Codex P1/P2 audit fixes across UI, Palette, Annotator, and Collections."""
        import os
        from pymol.Qt import QtCore, QtGui, QtWidgets
        from pymolplugins.collections.plugin import SamplingForm
        from pymolplugins.host.command_palette import CommandPaletteDialog
        from pymolplugins.ui.panel_style import InlineFeedbackBar
        from pymolplugins.ui.ux_widgets import ActiveModeChipBar, InlineJumpBadge

        # 1. P2-9: Unicode superscript '²' never throws in InlineJumpBadge
        badge = InlineJumpBadge()
        badge.set_position(1, 5)
        badge.begin_edit()
        badge.editor.setText("²")
        self.app.processEvents()
        self.assertEqual(badge.editor.property("invalid"), "true")
        badge.deleteLater()

        # 2. P2-6: 5 chips never stretch a 440px parent and reuse button identity
        narrow = QtWidgets.QWidget()
        narrow.resize(440, 120)
        nlay = QtWidgets.QVBoxLayout(narrow)
        bar_chips = ActiveModeChipBar(narrow)
        nlay.addWidget(bar_chips)
        narrow.show()
        specs = [
            (f"k{i}", f"Very long active mode filter label {i}", "caution", lambda: None)
            for i in range(5)
        ]
        bar_chips.set_chips(specs)
        self.app.processEvents()
        self.assertLessEqual(narrow.width(), 460)
        first_btn = bar_chips._chips[0]
        bar_chips.set_chips(specs)
        self.app.processEvents()
        self.assertIs(bar_chips._chips[0], first_btn)
        narrow.close()
        narrow.deleteLater()

        # 3. P2-1 & P2-10: Direct status.setText clears stale Undo action & sets tooltip
        fb = InlineFeedbackBar(collapse_status=True)
        fb.show_transient("Saved", action_text="Undo", on_action=lambda: None)
        self.assertTrue(fb.action_button.isEnabled())
        long_msg = "Loading 1200 candidate structures from remote directory with custom filter"
        fb.status.setText(long_msg)
        self.assertFalse(fb.action_button.isEnabled())
        self.assertEqual(fb.status.toolTip(), long_msg)
        fb.deleteLater()

        # 4. P1-8 & P2-4: CommandPalette Enter on failing action runs strictly once & edited cmd clears Read-only
        calls = []

        def _boom(_cmd_text):
            calls.append(True)
            raise RuntimeError("boom")

        dlg = CommandPaletteDialog(command_runner=_boom)
        try:
            dlg.show()
            self.app.processEvents()
            dlg.command_input.setText("custom_edited_cmd arg1")
            self.app.processEvents()
            self.assertNotEqual(dlg.safety_badge.text(), "Read-only")
            ret = QtGui.QKeyEvent(
                QtCore.QEvent.KeyPress, QtCore.Qt.Key_Return, QtCore.Qt.NoModifier
            )
            self.app.sendEvent(dlg.command_input, ret)
            self.app.processEvents()
            self.assertEqual(len(calls), 1)
        finally:
            dlg.close()
            dlg.deleteLater()

        # 5. P2-12: Changing SamplingForm.count makes 0 os.stat calls on GUI thread
        form = SamplingForm()
        try:
            form.scores.setText("nonexistent_scores.csv")
            with mock.patch.object(os, "stat", side_effect=AssertionError("os.stat called on GUI edit")):
                form.count.setValue(12)
                self.app.processEvents()
        finally:
            form.close()
            form.deleteLater()


if __name__ == "__main__":
    unittest.main()
