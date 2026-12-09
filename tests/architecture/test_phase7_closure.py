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
        preview_cls_before = ann_state._PreparedCsvPreview
        load_cls_before = ann_state._PreparedCsvLoad
        dir_cls_before = ann_state._PreparedDirectoryLoad

        hot_reload.remember_sources()
        hot_reload.refresh("core.remote_hooks+annotation.state")

        self.assertIs(remote_hooks.RemoteStaleResultError, err_before)
        self.assertIs(remote_hooks.get_plip_commit_handler(), handler_before)
        self.assertIs(ann_state.AnnotatorState, state_cls_before)
        self.assertIs(ann_state._CsvPreparationCancelled, cancel_cls_before)
        self.assertIs(ann_state._PreparedCsvPreview, preview_cls_before)
        self.assertIs(ann_state._PreparedCsvLoad, load_cls_before)
        self.assertIs(ann_state._PreparedDirectoryLoad, dir_cls_before)

    def test_hot_reload_skips_removed_legacy_module_and_rebinds_shim_aliases(self):
        from pymolplugins.host import hot_reload

        hot_reload.remember_sources()
        # 1. Removed legacy module in sys.modules must not abort unrelated reloads.
        ghost_name = "pymolplugins.styles._ghost_removed_probe"
        ghost = types.ModuleType(ghost_name)
        ghost.__file__ = str(PKG_ROOT / "styles" / "_ghost_removed_probe.py")
        sys.modules[ghost_name] = ghost
        try:
            reloaded = hot_reload.refresh("core.remote_hooks")
            self.assertEqual(reloaded, ["pymolplugins.core.remote_hooks"])
            with self.assertRaises(FileNotFoundError):
                hot_reload.refresh("styles._ghost_removed_probe")
        finally:
            sys.modules.pop(ghost_name, None)

        # 2. Converting a loaded module into a shim rebinds from-imported aliases.
        target_mod = importlib.import_module("pymolplugins.interactions.interface_atoms")
        old_mod_name = "pymolplugins.presentation.interface_atoms"
        orig_entry = sys.modules.get(old_mod_name)
        fake_old = types.ModuleType(old_mod_name)
        fake_old.__file__ = str(PKG_ROOT / "presentation" / "interface_atoms.py")

        def legacy_fn(*args, **kwargs):
            return "legacy"

        legacy_fn.__module__ = old_mod_name
        fake_old.interface_atom_sticks = legacy_fn
        caller_name = "pymolplugins.host._shim_rebind_caller_probe"
        caller = types.ModuleType(caller_name)
        caller.interface_atom_sticks = legacy_fn
        sys.modules[old_mod_name] = fake_old
        sys.modules[caller_name] = caller
        try:
            hot_reload.refresh("presentation.interface_atoms")
            self.assertIs(sys.modules[old_mod_name], target_mod)
            self.assertIs(caller.interface_atom_sticks, target_mod.interface_atom_sticks)
        finally:
            sys.modules.pop(caller_name, None)
            if orig_entry is not None:
                sys.modules[old_mod_name] = orig_entry

    def test_stale_error_and_mixed_version_plip_fallback_and_registration_order(self):
        import pymolplugins
        from pymolplugins.annotation import plugin as ann_plugin
        from pymolplugins.annotation import state as ann_state
        from pymolplugins.core import remote_hooks

        # 1. Stale error classification survives reloaded/mismatched exception base.
        ForeignStale = type(
            "RemoteInteractionStaleError",
            (RuntimeError,),
            {"status": "stale"},
        )
        self.assertTrue(remote_hooks.is_stale_result_error(ForeignStale("changed")))
        self.assertFalse(remote_hooks.is_stale_result_error(RuntimeError("unrelated")))

        # 2. In-flight Phase-6 prepared results still match across Phase 6->7 upgrade.
        LegacyPreparedLoad = type(
            "_PreparedCsvLoad",
            (),
            {"__module__": "pymolplugins.annotation.plugin"},
        )
        self.assertTrue(
            ann_plugin._matches_state_type(
                LegacyPreparedLoad(), ann_state._PreparedCsvLoad
            )
        )
        self.assertFalse(
            ann_plugin._matches_state_type(object(), ann_state._PreparedCsvLoad)
        )

        # 3. Mixed-version fallback finds already-loaded interactions.controller
        #    even when root _install_default_hooks is a pre-Phase-7 no-op.
        prev_handler = remote_hooks.get_plip_commit_handler()
        prev_installer = pymolplugins._install_default_hooks
        prev_ctrl_mod = sys.modules.get("pymolplugins.interactions.controller")
        calls = []

        class _FakeCtrl:
            def commit_remote_result(self, submission, result, *, expected_current=True):
                calls.append((submission, result, expected_current))
                return "mixed-ok"

        fake_ctrl_mod = types.ModuleType("pymolplugins.interactions.controller")
        fake_ctrl_mod.get_controller = lambda cmd_api: _FakeCtrl()
        try:
            remote_hooks.register_plip_commit_handler(None)
            pymolplugins._install_default_hooks = lambda: None
            sys.modules["pymolplugins.interactions.controller"] = fake_ctrl_mod
            res = remote_hooks.commit_plip_result(
                "cmd", "sub", {"ok": True}, expected_current=True
            )
            self.assertEqual(res, "mixed-ok")
            self.assertEqual(calls, [("sub", {"ok": True}, True)])
        finally:
            if prev_ctrl_mod is not None:
                sys.modules["pymolplugins.interactions.controller"] = prev_ctrl_mod
            else:
                sys.modules.pop("pymolplugins.interactions.controller", None)
            pymolplugins._install_default_hooks = prev_installer
            remote_hooks.register_plip_commit_handler(prev_handler)

        # 4. interactions/controller.py registers PLIP hook AFTER get_controller is defined.
        ctrl_path = PKG_ROOT / "interactions" / "controller.py"
        tree = ast.parse(ctrl_path.read_text(encoding="utf-8"), filename=str(ctrl_path))
        get_ctrl_line = None
        reg_call_line = None
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "get_controller":
                get_ctrl_line = node.lineno
            for child in ast.walk(node):
                if (
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Name)
                    and child.func.id == "_register_plip_commit_handler"
                ):
                    reg_call_line = child.lineno
        self.assertIsNotNone(get_ctrl_line)
        self.assertIsNotNone(reg_call_line)
        self.assertGreater(reg_call_line, get_ctrl_line)


if __name__ == "__main__":
    unittest.main()
