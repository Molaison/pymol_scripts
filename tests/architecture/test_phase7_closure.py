"""Phase 7 architectural closure regression tests.

Covers:
1. Zero Layer-1 package cycles and Layer-0 ``core.remote_hooks`` PLIP inversion.
2. Canonical ``interactions.interface_atoms`` + identity-preserving shim in
   ``presentation.interface_atoms``.
3. Qt-free ``styles`` package and relocated ``ui.appearance_page.AppearancePage``.
4. Pure-Python ``annotation.state`` extraction, re-export identity in
   ``annotation.plugin``, and hot-reload identity preservation.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
import sys
import types
import unittest


ROOT = Path(__file__).resolve().parents[2]
PKG_ROOT = ROOT / "pymolplugins"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class Phase7ClosureTests(unittest.TestCase):
    def test_remote_hooks_inversion_and_stale_exception_hierarchy(self):
        import pymolplugins
        from pymolplugins.core import remote_hooks
        from pymolplugins.interactions.controller import RemoteInteractionStaleError

        self.assertTrue(
            issubclass(RemoteInteractionStaleError, remote_hooks.RemoteStaleResultError)
        )
        self.assertIsNotNone(remote_hooks.get_plip_commit_handler())

        calls = []
        previous = remote_hooks.get_plip_commit_handler()
        try:
            def _fake_handler(cmd_api, submission, result, *, expected_current=True):
                calls.append((cmd_api, submission, result, expected_current))
                return "ok-summary"

            remote_hooks.register_plip_commit_handler(_fake_handler)
            summary = remote_hooks.commit_plip_result(
                "fake-cmd", "sub1", {"kind": "plip"}, expected_current=False,
            )
            self.assertEqual(summary, "ok-summary")
            self.assertEqual(calls, [("fake-cmd", "sub1", {"kind": "plip"}, False)])
        finally:
            remote_hooks.register_plip_commit_handler(previous)

        # Re-installing default hooks stays idempotent and keeps a callable handler.
        pymolplugins._install_default_hooks()
        self.assertTrue(callable(remote_hooks.get_plip_commit_handler()))

    def test_interface_atoms_canonical_module_and_identity_shim(self):
        canonical = importlib.import_module("pymolplugins.interactions.interface_atoms")
        compat = importlib.import_module("pymolplugins.presentation.interface_atoms")
        self.assertIs(compat, canonical)
        self.assertTrue(hasattr(canonical, "assembly_details"))
        self.assertTrue(hasattr(canonical, "POSITIVE_ATOMS"))

    def test_styles_package_is_qt_free_and_appearance_page_lives_in_ui(self):
        self.assertFalse((PKG_ROOT / "styles" / "widgets.py").exists())
        self.assertTrue((PKG_ROOT / "ui" / "appearance_page.py").is_file())
        from pymolplugins.ui.appearance_page import AppearancePage

        self.assertEqual(AppearancePage.__module__, "pymolplugins.ui.appearance_page")

    def test_annotation_state_is_pure_python_and_reexported_by_plugin(self):
        state_path = PKG_ROOT / "annotation" / "state.py"
        tree = ast.parse(state_path.read_text(encoding="utf-8"), filename=str(state_path))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        for mod in imported:
            self.assertFalse(
                mod == "pymol" or mod.startswith("pymol."),
                f"annotation/state.py must never import pymol or pymol.Qt: {mod}",
            )
            for qt_name in ("PyQt5", "PyQt6", "PySide2", "PySide6", "QtCore", "QtWidgets", "QtGui"):
                self.assertNotIn(qt_name, mod.split("."))

        from pymolplugins.annotation import plugin, state

        for name in (
            "AnnotatorState",
            "STRUCTURE_PATTERN",
            "REVIEW_STATUS_LABEL",
            "REVIEW_STATUS_LATER",
            "_CsvPreparationCancelled",
            "_PreparedCsvLoad",
            "_PreparedCsvPreview",
            "_PreparedDirectoryLoad",
            "_validate_persisted_config",
            "_validate_persisted_position",
            "_completion_query",
            "_replace_completion_token",
        ):
            self.assertIs(
                getattr(plugin, name),
                getattr(state, name),
                f"annotation.plugin.{name} must re-export annotation.state.{name}",
            )

        # Back-filling missing fields on a legacy partial state object works cleanly.
        legacy = types.SimpleNamespace(source_mode="csv")
        state.ensure_state_fields(legacy)
        self.assertEqual(legacy.source_mode, "csv")
        self.assertEqual(legacy.view_colors, {})
        self.assertEqual(legacy.label_name, "quality")
        self.assertIsInstance(legacy.entries, list)

    def test_hot_reload_preserves_phase7_identities(self):
        from pymolplugins.annotation import state as ann_state
        from pymolplugins.core import remote_hooks
        from pymolplugins.host import hot_reload

        err_before = remote_hooks.RemoteStaleResultError
        handler_before = remote_hooks.get_plip_commit_handler()
        state_cls_before = ann_state.AnnotatorState
        cancel_cls_before = ann_state._CsvPreparationCancelled

        hot_reload.remember_sources()
        hot_reload.refresh("core.remote_hooks+annotation.state")

        self.assertIs(remote_hooks.RemoteStaleResultError, err_before)
        self.assertIs(remote_hooks.get_plip_commit_handler(), handler_before)
        self.assertIs(ann_state.AnnotatorState, state_cls_before)
        self.assertIs(ann_state._CsvPreparationCancelled, cancel_cls_before)


if __name__ == "__main__":
    unittest.main()
