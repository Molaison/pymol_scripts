"""Regression tests for Phase 5 upward-leak inversions and shared UI foundation."""

from __future__ import annotations

import gc
import importlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from weakref import WeakKeyDictionary, proxy as weak_proxy

from pymolplugins.core import exec_checked, parameters, ui_actions
from pymolplugins.scene import molecule_signature
from pymolplugins.scene import signatures as scene_signatures


class Phase5ArchitectureTests(unittest.TestCase):
    def test_exec_checked_is_shared_between_core_and_targets(self):
        from pymolplugins.targets import commands as target_commands

        self.assertIs(target_commands._execute_checked, exec_checked._execute_checked)
        self.assertIs(target_commands._PENDING_EXECUTIONS, exec_checked._PENDING_EXECUTIONS)
        self.assertIs(target_commands.ForeachCommandError, exec_checked.ForeachCommandError)

        executed = []

        class FakeCmd:
            def do(self, line, echo=0):
                executed.append(line)
                _, _, tail = line.partition("; /")
                if tail:
                    eval(tail)

        exec_checked._execute_checked(FakeCmd(), "show cartoon, all")
        self.assertEqual(len(executed), 1)
        self.assertIn("pymolplugins.core.exec_checked", executed[0])

        class FailingCmd:
            def do(self, line, echo=0):
                pass

        with self.assertRaises(exec_checked.ForeachCommandError):
            exec_checked._execute_checked(FailingCmd(), "invalid_cmd")

    def test_completion_registrar_hook_buffers_flushes_weakproxies_and_reentry(self):
        orig_registrar = parameters._completion_registrar
        orig_pending = list(parameters._pending_completions)
        try:
            parameters._completion_registrar = None
            parameters._pending_completions.clear()

            class FakeCmd:
                def __init__(self):
                    self.extensions = {}

                def extend(self, name, fn):
                    self.extensions[name] = fn

            # Also verify a module defining custom __dir__ matches its weakref.proxy.
            custom_mod = types.ModuleType("custom_cmd_mod")
            custom_mod.__dir__ = lambda: ["extend"]
            custom_mod.extensions = {}
            custom_mod.extend = lambda name, fn: custom_mod.extensions.__setitem__(name, fn)
            custom_proxy = weak_proxy(custom_mod)
            self.assertEqual(
                parameters._api_identity_key(custom_mod),
                parameters._api_identity_key(custom_proxy),
            )

            live_cmd = FakeCmd()
            live_proxy = weak_proxy(live_cmd)
            ephemeral_cmd = FakeCmd()
            dead_target = FakeCmd()
            dead_proxy = weak_proxy(dead_target)

            def sample_old(value):
                return value

            def sample_new(value, extra=1):
                return value, extra

            parameters.extend_command(dead_proxy, "pp_dead_proxy", sample_old)
            parameters.extend_command(ephemeral_cmd, "pp_ephemeral_test", sample_old)
            parameters.extend_command(live_cmd, "pp_live_test", sample_old)
            # Queue via weakref.proxy, then re-entrantly overwrite via unwrapped object.
            parameters.extend_command(live_proxy, "pp_reentrant", sample_old)

            del ephemeral_cmd
            del dead_target
            gc.collect()

            seen = []

            def registrar(api, name, fn):
                seen.append((api, name, fn))
                if name == "pp_live_test":
                    # Re-entrantly register newer pp_reentrant using unwrapped live_cmd.
                    parameters.extend_command(live_cmd, "pp_reentrant", sample_new)

            parameters.set_completion_registrar(registrar)
            # Dead proxy & collected ephemeral cmd are skipped; newer re-entrant
            # registration must NOT be overwritten by older queued proxy entry.
            self.assertEqual(
                [(name, fn) for _, name, fn in seen],
                [("pp_live_test", sample_old), ("pp_reentrant", sample_new)],
            )
            self.assertEqual(parameters._pending_completions, [])
        finally:
            parameters._completion_registrar = orig_registrar
            parameters._pending_completions[:] = orig_pending

    def test_install_default_hooks_handles_pre_phase5_core_parameters_upgrade_order(self):
        import pymolplugins
        import pymolplugins.core as core_pkg

        orig_mod = sys.modules["pymolplugins.core.parameters"]
        orig_attr = getattr(core_pkg, "parameters")
        try:
            # Simulate pre-Phase-5 core.parameters lacking set_completion_registrar.
            legacy_params = types.ModuleType("pymolplugins.core.parameters")
            sys.modules["pymolplugins.core.parameters"] = legacy_params
            setattr(core_pkg, "parameters", legacy_params)
            # Must NOT raise AttributeError during live hot-upgrade ordering.
            pymolplugins._install_default_hooks()
        finally:
            sys.modules["pymolplugins.core.parameters"] = orig_mod
            setattr(core_pkg, "parameters", orig_attr)

    def test_default_composition_root_hooks_work_without_loading_host_plugin(self):
        # Verify in a fresh subprocess that importing standalone entrypoints
        # (targets.commands, styles.qt_plugin, residues.panel) gets default hooks
        # without needing host.plugin imported first.
        repo_root = str(Path(__file__).resolve().parents[2])
        probe = (
            "import sys; "
            f"sys.path.insert(0, {repo_root!r}); "
            "import pymolplugins; "
            "from pymolplugins.core import parameters, ui_actions; "
            "assert 'pymolplugins.host.plugin' not in sys.modules; "
            "assert ui_actions.has_ui_action('show_presets'); "
            "assert parameters._completion_registrar is not None; "
            "print('HOOKS_OK')"
        )
        proc = subprocess.run(
            [sys.executable, "-I", "-c", probe],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Standalone composition-root probe failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}",
        )
        self.assertIn("HOOKS_OK", proc.stdout)

    def test_ui_actions_registry_and_show_presets_inversion(self):
        orig_actions = dict(ui_actions._ACTIONS)
        try:
            ui_actions._ACTIONS.clear()
            self.assertFalse(ui_actions.has_ui_action("demo_action"))
            with self.assertRaises(RuntimeError):
                ui_actions.invoke_ui_action("demo_action")

            calls = []
            ui_actions.register_ui_action(
                "show_presets", lambda **kw: calls.append(kw) or "opened"
            )
            self.assertTrue(ui_actions.has_ui_action("show_presets"))

            from pymolplugins.residues import panel as residue_panel

            self.assertEqual(residue_panel.show_panel(), "opened")
            self.assertEqual(
                calls,
                [{"tab": "color", "palette": "residue_layers"}],
            )
        finally:
            ui_actions._ACTIONS.clear()
            ui_actions._ACTIONS.update(orig_actions)

    def test_ai_provider_shim_identity_and_standalone_cli_execution(self):
        legacy = importlib.import_module("pymolplugins.annotation.ai_provider")
        canonical = importlib.import_module("pymolplugins.remote.ai_provider")
        self.assertIs(legacy, canonical)

        pkg_root = Path(canonical.__file__).resolve().parents[1]
        for script in (
            pkg_root / "remote" / "ai_provider.py",
            pkg_root / "annotation" / "ai_provider.py",
        ):
            payload = json.dumps({"action": "describe", "connection": {"mode": "custom"}}) + "\n"
            with subprocess.Popen(
                [sys.executable, "-I", str(script)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ) as proc:
                try:
                    assert proc.stdin is not None and proc.stdout is not None
                    proc.stdin.write(payload)
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                    proc.stdin.close()
                    proc.wait(timeout=15)
                    stderr = proc.stderr.read() if proc.stderr is not None else ""
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=5)
                returncode = proc.returncode
            self.assertEqual(
                returncode,
                0,
                f"{script} CLI failed:\nSTDOUT:{line}\nSTDERR:{stderr}",
            )
            response = json.loads(line.strip())
            self.assertTrue(response["ok"])
            self.assertEqual(response["provider"], "custom")
            self.assertFalse(response["configured"])

    def test_bundle_view_identity_candidate_cavity_and_review_file_isolation(self):
        from pymolplugins.presentation import presets as pres_presets
        from pymolplugins.presentation.selections import CandidateCavity

        # Importing review_file must NOT clobber a custom cavity renderer.
        orig_cavity = dict(pres_presets._CAVITY_RENDERER)
        try:
            sentinel_prepare = object()
            sentinel_draw = object()
            pres_presets.register_cavity_renderer(sentinel_prepare, sentinel_draw)
            sys.modules.pop("pymolplugins.annotation.review_file", None)
            importlib.import_module("pymolplugins.annotation.review_file")
            self.assertIs(pres_presets._CAVITY_RENDERER["prepare"], sentinel_prepare)
            self.assertIs(pres_presets._CAVITY_RENDERER["draw"], sentinel_draw)
        finally:
            pres_presets._CAVITY_RENDERER.clear()
            pres_presets._CAVITY_RENDERER.update(orig_cavity)

        legacy = importlib.import_module("pymolplugins.annotation.bundle_view")
        canonical = importlib.import_module("pymolplugins.presentation.bundle_view")

        self.assertIs(legacy.CandidateCavity, CandidateCavity)
        self.assertIs(legacy.CavityRender, canonical.CavityRender)
        self.assertIs(legacy.BundleViewRequest, canonical.BundleViewRequest)
        self.assertIs(legacy.BundleMembraneLayer, canonical.BundleMembraneLayer)
        self.assertIs(legacy.prepare_bundle_view, canonical.prepare_bundle_view)
        self.assertIs(legacy.prepare_candidate_cavity, canonical.prepare_candidate_cavity)
        self.assertIs(legacy.draw_candidate_cavity, canonical.draw_candidate_cavity)
        self.assertIs(legacy._BUNDLE_LEGENDS, canonical._BUNDLE_LEGENDS)
        self.assertTrue(Path(legacy.__file__).with_name("_bundle_skill").is_dir())
        self.assertEqual(
            Path(legacy.__file__).with_name("_bundle_skill").resolve(),
            canonical._SKILL_ROOT.resolve(),
        )

    def test_shared_ui_shims_and_scene_signatures_preserve_identity(self):
        self.assertIs(molecule_signature, scene_signatures.molecule_signature)
        pairs = [
            ("pymolplugins.host.ui_icons", "pymolplugins.ui.icons"),
            ("pymolplugins.annotation.panel_style", "pymolplugins.ui.panel_style"),
            ("pymolplugins.annotation.view_controls", "pymolplugins.ui.view_controls"),
            ("pymolplugins.annotation.view_jobs", "pymolplugins.ui.view_jobs"),
            ("pymolplugins.annotation.compare_scene", "pymolplugins.ui.compare_scene"),
        ]
        for legacy_name, canonical_name in pairs:
            self.assertIs(
                importlib.import_module(legacy_name),
                importlib.import_module(canonical_name),
                f"UI shim broke identity: {legacy_name}",
            )
        from pymolplugins.annotation import qt_widgets
        from pymolplugins.ui import collapsible

        self.assertIs(qt_widgets.CollapsibleSection, collapsible.CollapsibleSection)
        self.assertIs(qt_widgets.qt_enum.__code__, collapsible.qt_enum.__code__)

    def test_hot_reload_preserves_annassign_state_and_shared_class_identities(self):
        from pymolplugins.host import hot_reload
        import pymolplugins.ui as ui_pkg
        from pymolplugins.ui import collapsible, compare_scene
        from pymolplugins.presentation import bundle_view as canonical_bv
        from pymolplugins.annotation import bundle_view as legacy_bv

        # 1) ast.AnnAssign state preservation across core reloads.
        self.assertTrue(ui_actions.has_ui_action("show_presets"))
        before_registrar = parameters._completion_registrar
        before_pending = exec_checked._PENDING_EXECUTIONS
        hot_reload.refresh("core.ui_actions+core.parameters+core.exec_checked")
        self.assertTrue(ui_actions.has_ui_action("show_presets"))
        self.assertIs(parameters._completion_registrar, before_registrar)
        self.assertIs(exec_checked._PENDING_EXECUTIONS, before_pending)

        # 2) Joint reload of presentation.bundle_view + annotation.bundle_view preserves class identity.
        before_req = canonical_bv.BundleViewRequest
        before_mem = canonical_bv.BundleMembraneLayer
        hot_reload.refresh("presentation.bundle_view+annotation.bundle_view")
        self.assertIs(canonical_bv.BundleViewRequest, before_req)
        self.assertIs(legacy_bv.BundleViewRequest, before_req)
        self.assertIs(canonical_bv.BundleMembraneLayer, before_mem)
        self.assertIs(legacy_bv.BundleMembraneLayer, before_mem)

        # 3) Reloading ui.compare_scene + ui.collapsible preserves re-exported class identities.
        before_collapsible = collapsible.CollapsibleSection
        before_compare = compare_scene.CompareScene
        hot_reload.refresh("ui.compare_scene+ui.collapsible")
        self.assertIs(collapsible.CollapsibleSection, before_collapsible)
        self.assertIs(ui_pkg.CollapsibleSection, before_collapsible)
        self.assertIs(compare_scene.CompareScene, before_compare)
        self.assertIs(ui_pkg.CompareScene, before_compare)

    def test_live_hot_upgrade_transfers_compare_scene_active_and_bundle_legends(self):
        import pymolplugins.annotation as ann_pkg
        from pymolplugins.host import hot_reload
        from pymolplugins.presentation import bundle_view as canonical_bv
        from pymolplugins.ui import compare_scene as canonical_cs

        # 1) CompareScene._active handoff from pre-shim module.
        cs_name = "pymolplugins.annotation.compare_scene"
        cs_path = Path(ann_pkg.__file__).resolve().parent / "compare_scene.py"
        orig_cs_mod = sys.modules.get(cs_name)
        orig_cs_attr = getattr(ann_pkg, "compare_scene", None)
        orig_active = canonical_cs._active
        orig_cs_source = hot_reload._sources.get(cs_path)
        try:
            canonical_cs._active = None
            class FakeTimer:
                def __init__(self):
                    self.running = False

                def start(self, _ms=0):
                    self.running = True

                def stop(self):
                    self.running = False

            legacy_cs = types.ModuleType(cs_name)
            legacy_cs.__file__ = str(cs_path)
            legacy_cs.__package__ = "pymolplugins.annotation"
            legacy_cs._active = None
            legacy_cs.cmd = types.SimpleNamespace(get_names=lambda _kind="objects": [])

            exec(
                """
class CompareScene:
    def __init__(self, timer, leave):
        self.timer = timer
        self.leave = leave
        self.names = set()
        self.molecules = {}
        self._scan = None
    def _molecules(self):
        return {}
    @property
    def active(self):
        return _active is self
    def start(self):
        global _active
        if self.active:
            return
        if _active is not None and getattr(_active, "active", True):
            _active.leave()
        _active = self
        self.timer.start(250)
    def stop(self):
        global _active
        if self.active:
            _active = None
        self.timer.stop()
""",
                vars(legacy_cs),
            )
            old_timer = FakeTimer()
            old_session = legacy_cs.CompareScene(old_timer, lambda: old_session.stop())
            old_session.start()
            self.assertTrue(old_session.active)
            sys.modules[cs_name] = legacy_cs
            setattr(ann_pkg, "compare_scene", legacy_cs)

            hot_reload.refresh("annotation.compare_scene")
            self.assertIs(sys.modules[cs_name], canonical_cs)
            self.assertIs(canonical_cs._active, old_session)
            self.assertTrue(old_session.active)

            # Start a new canonical session -> old_session stops cleanly.
            new_timer = FakeTimer()
            new_session = object.__new__(canonical_cs.CompareScene)
            new_session.timer = new_timer
            new_session.leave = lambda: new_session.stop()
            new_session.names = set()
            new_session.molecules = {}
            new_session._scan = None
            new_session._molecules = lambda: {}
            new_session.start()
            self.assertIs(canonical_cs._active, new_session)
            self.assertFalse(old_session.active)
            self.assertFalse(old_timer.running)
            self.assertTrue(new_timer.running)

            # Restarting pre-upgrade old_session must stop new_session (no dual-active split).
            old_session.start()
            self.assertIs(canonical_cs._active, old_session)
            self.assertTrue(old_session.active)
            self.assertFalse(new_session.active)
            self.assertTrue(old_timer.running)
            self.assertFalse(new_timer.running)
            old_session.stop()
            self.assertIsNone(canonical_cs._active)

            # Simulate rollback restoring sys.modules[cs_name] back to legacy_cs:
            # old_session stop/start must stay coherent with legacy_cs._active.
            legacy_cs._active = old_session
            old_timer.running = True
            sys.modules[cs_name] = legacy_cs
            self.assertTrue(old_session.active)
            old_session.stop()
            self.assertIsNone(legacy_cs._active)
            self.assertFalse(old_session.active)
            self.assertFalse(old_timer.running)
            old_session.start()
            self.assertIs(legacy_cs._active, old_session)
            self.assertTrue(old_session.active)
            self.assertTrue(old_timer.running)
            old_session.stop()
        finally:
            canonical_cs._active = orig_active
            if orig_cs_mod is not None:
                sys.modules[cs_name] = orig_cs_mod
            else:
                sys.modules.pop(cs_name, None)
            if orig_cs_attr is not None:
                setattr(ann_pkg, "compare_scene", orig_cs_attr)
            elif hasattr(ann_pkg, "compare_scene"):
                delattr(ann_pkg, "compare_scene")
            if orig_cs_source is None:
                hot_reload._sources.pop(cs_path, None)
            else:
                hot_reload._sources[cs_path] = orig_cs_source

        # 2) _BUNDLE_LEGENDS handoff from pre-migration annotation.bundle_view.
        bv_name = "pymolplugins.annotation.bundle_view"
        bv_path = Path(ann_pkg.__file__).resolve().parent / "bundle_view.py"
        orig_bv_mod = sys.modules.get(bv_name)
        orig_bv_attr = getattr(ann_pkg, "bundle_view", None)
        orig_bv_source = hot_reload._sources.get(bv_path)

        class DummyApi:
            pass

        dummy_api = DummyApi()
        sentinel_wizard = object()
        try:
            legacy_bv = types.ModuleType(bv_name)
            legacy_bv.__file__ = str(bv_path)
            legacy_bv.__package__ = "pymolplugins.annotation"
            legacy_bv._BUNDLE_LEGENDS = WeakKeyDictionary({dummy_api: sentinel_wizard})
            sys.modules[bv_name] = legacy_bv
            setattr(ann_pkg, "bundle_view", legacy_bv)

            hot_reload.refresh("annotation.bundle_view")
            self.assertIs(canonical_bv._BUNDLE_LEGENDS.get(dummy_api), sentinel_wizard)
        finally:
            canonical_bv._BUNDLE_LEGENDS.pop(dummy_api, None)
            if orig_bv_mod is not None:
                sys.modules[bv_name] = orig_bv_mod
            else:
                sys.modules.pop(bv_name, None)
            if orig_bv_attr is not None:
                setattr(ann_pkg, "bundle_view", orig_bv_attr)
            elif hasattr(ann_pkg, "bundle_view"):
                delattr(ann_pkg, "bundle_view")
            if orig_bv_source is None:
                hot_reload._sources.pop(bv_path, None)
            else:
                hot_reload._sources[bv_path] = orig_bv_source

    def test_layer_boundary_scanner_detects_literal_dunder_import(self):
        from tests.architecture import test_layer_boundaries as lb

        with tempfile.TemporaryDirectory() as root:
            core_dir = Path(root) / "core"
            core_dir.mkdir()
            sample = core_dir / "probe.py"
            sample.write_text(
                'x = __import__("pymolplugins.host.compare_structures")\n'
                'y = builtins.__import__(name="pymolplugins.annotation.plugin")\n'
                'z = __import__("pymolplugins", fromlist=("host",))\n'
                'w = __import__("pymolplugins.annotation", None, None, ["review_file"])\n'
                'r = __import__("", globals(), None, ("host",), level=2)\n',
                encoding="utf-8",
            )
            # Temporarily test _iter_imported_modules against an in-tree style relative path.
            orig_pkg_root = lb.PKG_ROOT
            try:
                lb.PKG_ROOT = Path(root)
                found = set(lb._iter_imported_modules(sample))
            finally:
                lb.PKG_ROOT = orig_pkg_root
            self.assertIn("pymolplugins.host.compare_structures", found)
            self.assertIn("pymolplugins.annotation.plugin", found)
            self.assertIn("pymolplugins.host", found)
            self.assertIn("pymolplugins.annotation.review_file", found)

            # Verify relative __import__ with level=2 alone resolves pymolplugins.host.
            rel_only = core_dir / "rel_only.py"
            rel_only.write_text(
                'r = __import__("", globals(), None, ("host",), level=2)\n',
                encoding="utf-8",
            )
            try:
                lb.PKG_ROOT = Path(root)
                rel_found = set(lb._iter_imported_modules(rel_only))
            finally:
                lb.PKG_ROOT = orig_pkg_root
            self.assertIn("pymolplugins.host", rel_found)


if __name__ == "__main__":
    unittest.main()
