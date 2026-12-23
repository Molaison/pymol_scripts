import gzip
import importlib
import os
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from pymolplugins.annotation.cluster_review import rank_clusters
from pymolplugins.dataset.model import AnnotationDataset, AnnotationEntry


def _install_pymol_shims(use_real_qt: bool = False):
    """Install lightweight PyMOL shims (using real PyQt5 when requested)."""
    saved = {
        name: sys.modules.get(name)
        for name in (
            "pymol",
            "pymol.cmd",
            "pymol.gui",
            "pymol.Qt",
            "pymol.util",
            "pymol.setting",
            "chempy",
            "chempy.models",
        )
    }

    class FakeCmd:
        def __init__(self):
            self.types = {}
            self.enabled = set()
            self.loaded_paths = {}
            self.deleted = []
            self.extensions = {}
            self.keyword = {}
            self.commands = []
            self.key_mappings = {}

        def get_object_list(self, selection="all"):
            return [n for n, k in self.types.items() if k == "object:molecule"]

        def get_names(self, mode="objects", enabled_only=0, selection=""):
            vals = list(self.types)
            return [n for n in vals if n in self.enabled] if enabled_only else vals

        def load(self, path, name, quiet=1, zoom=-1):
            self.types[name] = "object:molecule"
            self.loaded_paths[name] = path
            self.enabled.add(name)

        def delete(self, name):
            self.deleted.append(name)
            self.types.pop(name, None)
            self.loaded_paths.pop(name, None)
            self.enabled.discard(name)

        def set_name(self, old_name, new_name):
            self.types[new_name] = self.types.pop(old_name)
            if old_name in self.loaded_paths:
                self.loaded_paths[new_name] = self.loaded_paths.pop(old_name)
            if old_name in self.enabled:
                self.enabled.discard(old_name)
                self.enabled.add(new_name)

        def enable(self, name):
            self.enabled.add(name)

        def disable(self, name):
            self.enabled.discard(name)

        def get_type(self, name):
            return self.types.get(name, "")

        def group(self, name, members="", action="add"):
            self.types[name] = "object:group"
            self.enabled.add(name)

        def sync(self):
            pass

        def refresh(self):
            pass

        def get_view(self):
            return (0.0,) * 18

        def set_view(self, view, animate=0):
            self.view = view

        def do(self, command, echo=1):
            self.commands.append(command)

        def extend(self, name, callback):
            self.extensions[name] = callback
            self.keyword[name] = [callback, 0, 0, ",", 0]

        def set_key(self, key, callback):
            self.key_mappings[key] = (callback, (), {})

    fake_cmd = FakeCmd()
    pymol_mod = types.ModuleType("pymol")
    pymol_mod.cmd = fake_cmd
    pymol_cmd_mod = types.ModuleType("pymol.cmd")
    for attr in dir(fake_cmd):
        if not attr.startswith("__"):
            setattr(pymol_cmd_mod, attr, getattr(fake_cmd, attr))

    pymol_gui_mod = types.ModuleType("pymol.gui")
    pymol_gui_mod.get_qtwindow = lambda: None

    pymol_qt_mod = types.ModuleType("pymol.Qt")
    if use_real_qt:
        from PyQt5 import QtCore, QtGui, QtWidgets

        if not hasattr(QtCore, "Signal"):
            QtCore.Signal = QtCore.pyqtSignal
        if not hasattr(QtCore, "Slot"):
            QtCore.Slot = QtCore.pyqtSlot
        pymol_qt_mod.QtCore = QtCore
        pymol_qt_mod.QtGui = QtGui
        pymol_qt_mod.QtWidgets = QtWidgets
    else:
        from tests.annotation.test_structure_annotator_core import _qt_modules

        qt_core, qt_widgets = _qt_modules()
        qt_gui = types.SimpleNamespace()
        if not hasattr(qt_core, "Signal"):
            qt_core.Signal = lambda *args, **kwargs: object()
        if not hasattr(qt_core, "Slot"):
            qt_core.Slot = lambda *args, **kwargs: (lambda fn: fn)
        pymol_qt_mod.QtCore = qt_core
        pymol_qt_mod.QtGui = qt_gui
        pymol_qt_mod.QtWidgets = qt_widgets

    chempy_mod = types.ModuleType("chempy")
    chempy_models_mod = types.ModuleType("chempy.models")
    chempy_models_mod.Indexed = type("Indexed", (), {})
    chempy_mod.models = chempy_models_mod

    pymol_util_mod = types.ModuleType("pymol.util")
    pymol_setting_mod = types.ModuleType("pymol.setting")
    pymol_mod.util = pymol_util_mod
    pymol_mod.setting = pymol_setting_mod
    pymol_mod.gui = pymol_gui_mod
    pymol_mod.Qt = pymol_qt_mod
    sys.modules["pymol"] = pymol_mod
    sys.modules["pymol.cmd"] = pymol_cmd_mod
    sys.modules["pymol.gui"] = pymol_gui_mod
    sys.modules["pymol.Qt"] = pymol_qt_mod
    sys.modules["pymol.util"] = pymol_util_mod
    sys.modules["pymol.setting"] = pymol_setting_mod
    sys.modules["chempy"] = chempy_mod
    sys.modules["chempy.models"] = chempy_models_mod
    return saved, fake_cmd


def _restore_pymol_shims(saved):
    for name, mod in saved.items():
        if mod is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = mod


def _write_pdb(path: Path, header: str = "TEST", remark: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"HEADER    {header}\n"]
    if remark:
        lines.append(f"{remark}\n")
    lines.append(
        "ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00 20.00           C\n"
        "END\n"
    )
    content = "".join(lines)
    if str(path).endswith(".gz"):
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            handle.write(content)
    else:
        path.write_text(content, encoding="utf-8")


class NestedDirectoryScanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved, cls._fake_cmd = _install_pymol_shims(use_real_qt=False)
        for name in list(sys.modules):
            if name == "pymolplugins.annotation.plugin":
                del sys.modules[name]
        cls.plugin = importlib.import_module("pymolplugins.annotation.plugin")

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop("pymolplugins.annotation.plugin", None)
        _restore_pymol_shims(cls._saved)

    def test_nested_directory_entries_use_forward_slash_relative_display_name(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            f1 = root_path / "run_a" / "ranked_0.pdb"
            f2 = root_path / "run_b" / "ranked_0.pdb"
            f3 = root_path / "top.pdb"
            for f in (f1, f2, f3):
                _write_pdb(f)

            entries = self.plugin._directory_entries(root, [str(f1), str(f2), str(f3)])
            self.assertEqual(
                [e.display_name for e in entries],
                ["run_a/ranked_0.pdb", "run_b/ranked_0.pdb", "top.pdb"],
            )
            # Entry IDs remain directory_entry_id(relative) and unique
            self.assertEqual(
                entries[0].id,
                self.plugin.directory_entry_id(os.path.relpath(str(f1), root)),
            )
            self.assertNotEqual(entries[0].id, entries[1].id)
            # Managed PyMOL object names stay unique for colliding basenames
            self.plugin.STATE.entries = list(entries)
            self.plugin.STATE.managed_objects = []
            obj0 = self.plugin._object_name_for_index(entries[0].source_path, 0)
            obj1 = self.plugin._object_name_for_index(entries[1].source_path, 1)
            self.assertNotEqual(obj0, obj1)

    def test_flat_directory_entries_preserve_plain_basenames(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            f1 = root_path / "a.pdb"
            f2 = root_path / "b.pdb"
            _write_pdb(f1)
            _write_pdb(f2)

            entries = self.plugin._directory_entries(root, [str(f1), str(f2)])
            self.assertEqual([e.display_name for e in entries], ["a.pdb", "b.pdb"])

    def test_rank_clusters_propagates_disambiguated_display_name(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            f1 = root_path / "run_a" / "ranked_0.pdb"
            f2 = root_path / "run_b" / "ranked_0.pdb"
            _write_pdb(f1)
            _write_pdb(f2)

            entries = self.plugin._directory_entries(root, [str(f1), str(f2)])
            clusters = rank_clusters(
                entries,
                {entries[0].id: "cluster_1", entries[1].id: "cluster_2"},
                {},
            )
            self.assertEqual(
                sorted(c.label for c in clusters),
                ["run_a/ranked_0.pdb", "run_b/ranked_0.pdb"],
            )

    def test_list_structure_files_recovers_from_unreadable_subfolder_and_counts_dedupe(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            _write_pdb(root_path / "run_a" / "ranked_0.pdb")
            _write_pdb(root_path / "run_a" / "pair.pdb")
            _write_pdb(root_path / "run_a" / "pair.pdb.gz")
            _write_pdb(root_path / "run_b" / "ranked_0.pdb")
            restricted = root_path / "restricted"
            restricted.mkdir()

            real_scandir = os.scandir

            def guarded_scandir(target):
                if os.path.normcase(os.path.abspath(str(target))) == os.path.normcase(
                    os.path.abspath(str(restricted))
                ):
                    raise PermissionError(13, "Permission denied", str(restricted))
                return real_scandir(target)

            with mock.patch("os.scandir", side_effect=guarded_scandir):
                files, diagnostics = self.plugin._list_structure_files(
                    root,
                    self.plugin.STRUCTURE_PATTERN,
                    prefer_gz=True,
                    return_diagnostics=True,
                )

            rel_files = [
                os.path.relpath(f, root).replace(os.sep, "/") for f in files
            ]
            self.assertEqual(
                rel_files,
                ["run_a/pair.pdb.gz", "run_a/ranked_0.pdb", "run_b/ranked_0.pdb"],
            )
            self.assertEqual(diagnostics.scope, "recursive")
            self.assertEqual(diagnostics.deduplicated_count, 1)
            self.assertEqual(diagnostics.skipped_annotated_count, 0)
            self.assertEqual(diagnostics.unreadable_count, 1)
            self.assertEqual(diagnostics.warnings[0].relative_path, "restricted")
            self.assertIn("Permission denied", diagnostics.warnings[0].error)

    def test_skipped_annotated_count_is_reported_in_diagnostics_and_status(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            _write_pdb(
                root_path / "run_a" / "ranked_0.pdb",
                remark="REMARK 950 PYMOL_ANNOTATOR quality=Good ts=2026-01-01T00:00:00",
            )
            _write_pdb(root_path / "run_b" / "ranked_0.pdb")

            files, direct_diag = self.plugin._list_structure_files(
                root,
                self.plugin.STRUCTURE_PATTERN,
                prefer_gz=True,
                skip_annotated=True,
                label_key="quality",
                return_diagnostics=True,
            )
            self.assertEqual(len(files), 1)
            self.assertEqual(direct_diag.skipped_annotated_count, 1)

            annotated_id = self.plugin.directory_entry_id(
                os.path.relpath(str(root_path / "run_a" / "ranked_0.pdb"), root)
            )
            self.plugin.STATE.skip_annotated = True
            try:
                context = self.plugin._capture_csv_runtime_context()
                with mock.patch.object(
                    self.plugin.RowAnnotationStore,
                    "snapshot",
                    return_value={annotated_id: {"quality": "Good"}},
                ):
                    plan = self.plugin._prepare_directory_load(
                        root, "", context, restore_saved=False
                    )
            finally:
                self.plugin.STATE.skip_annotated = False

            self.assertEqual([e.display_name for e in plan.entries], ["run_b/ranked_0.pdb"])
            self.assertEqual(plan.scan_diagnostics.skipped_annotated_count, 1)
            status = self.plugin._format_directory_load_status(
                len(plan.entries), plan.scan_diagnostics
            )
            self.assertIn("Loaded 1 structure (recursive)", status)
            self.assertIn("1 annotated skipped", status)

    def test_root_scandir_oserror_still_aborts(self):
        with tempfile.TemporaryDirectory() as root:
            with mock.patch(
                "os.scandir",
                side_effect=PermissionError(13, "Root denied", root),
            ):
                with self.assertRaises(PermissionError):
                    self.plugin._list_structure_files(
                        root,
                        self.plugin.STRUCTURE_PATTERN,
                        prefer_gz=True,
                        return_diagnostics=True,
                    )

    def test_windows_item_stat_oserror_is_recovered_and_recorded(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            good_dir = root_path / "run_a"
            bad_dir = root_path / "restricted"
            _write_pdb(good_dir / "ranked_0.pdb")
            bad_dir.mkdir()

            real_scandir = os.scandir

            class WrappedDirEntry:
                def __init__(self, entry, fail_stat: bool):
                    self._entry = entry
                    self.name = entry.name
                    self._fail_stat = fail_stat

                def is_dir(self, follow_symlinks=True):
                    return self._entry.is_dir(follow_symlinks=follow_symlinks)

                def is_file(self, follow_symlinks=True):
                    return self._entry.is_file(follow_symlinks=follow_symlinks)

                def stat(self, follow_symlinks=True):
                    if self._fail_stat:
                        raise PermissionError(5, "Access is denied", str(bad_dir))
                    return types.SimpleNamespace(st_reparse_tag=0)

            class WrappedScan:
                def __init__(self, ctx):
                    self._ctx = ctx

                def __enter__(self):
                    self._it = self._ctx.__enter__()
                    return self

                def __exit__(self, *args):
                    return self._ctx.__exit__(*args)

                def __iter__(self):
                    for item in self._it:
                        yield WrappedDirEntry(item, fail_stat=(item.name == "restricted"))

            with mock.patch.object(os, "name", "nt"), mock.patch.object(
                stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003, create=True
            ), mock.patch(
                "os.scandir", side_effect=lambda p: WrappedScan(real_scandir(p))
            ):
                files, diagnostics = self.plugin._list_structure_files(
                    root,
                    self.plugin.STRUCTURE_PATTERN,
                    prefer_gz=True,
                    return_diagnostics=True,
                )

            rel_files = [os.path.relpath(f, root).replace(os.sep, "/") for f in files]
            self.assertEqual(rel_files, ["run_a/ranked_0.pdb"])
            self.assertEqual(diagnostics.unreadable_count, 1)
            self.assertEqual(diagnostics.warnings[0].relative_path, "restricted")
            self.assertIn("Access is denied", diagnostics.warnings[0].error)

    def test_prepare_directory_load_carries_local_and_ssh_diagnostics(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            _write_pdb(root_path / "run_a" / "ranked_0.pdb")
            _write_pdb(root_path / "run_a" / "pair.pdb")
            _write_pdb(root_path / "run_a" / "pair.pdb.gz")
            _write_pdb(root_path / "run_b" / "ranked_0.pdb")
            restricted = root_path / "restricted"
            restricted.mkdir()

            real_scandir = os.scandir

            def guarded_scandir(target):
                if os.path.normcase(os.path.abspath(str(target))) == os.path.normcase(
                    os.path.abspath(str(restricted))
                ):
                    raise PermissionError(13, "Permission denied", str(restricted))
                return real_scandir(target)

            context = self.plugin._capture_csv_runtime_context()
            with mock.patch("os.scandir", side_effect=guarded_scandir):
                plan = self.plugin._prepare_directory_load(root, "", context)

            self.assertEqual(
                [e.display_name for e in plan.entries],
                ["run_a/pair.pdb.gz", "run_a/ranked_0.pdb", "run_b/ranked_0.pdb"],
            )
            self.assertIsNotNone(plan.scan_diagnostics)
            self.assertEqual(plan.scan_diagnostics.scope, "recursive")
            self.assertEqual(plan.scan_diagnostics.deduplicated_count, 1)
            self.assertEqual(plan.scan_diagnostics.unreadable_count, 1)
            self.assertEqual(plan.scan_diagnostics.warnings[0].relative_path, "restricted")

            status_text = self.plugin._format_directory_load_status(
                len(plan.entries), plan.scan_diagnostics
            )
            self.assertIn("Loaded 3 structures (recursive)", status_text)
            self.assertIn("1 duplicate pair deduplicated", status_text)
            self.assertIn("1 unreadable subfolder", status_text)

            summary, details = self.plugin._format_directory_scan_warning(
                root, plan.scan_diagnostics
            )
            self.assertIn("restricted", summary)
            self.assertIn("Permission denied", details)

        # Verify SSH directory load sets top-level scope diagnostics
        ssh_dir = "ssh://user@example.org/data/runs"
        ssh_entry = AnnotationEntry(
            id="directory:abc",
            ordinal=0,
            display_name="top_only.pdb",
            source_path="/data/runs/top_only.pdb",
            source_kind="directory",
            source_base=ssh_dir,
            metadata={"structure_path": "/data/runs/top_only.pdb", "name": "top_only.pdb", "relative_path": "top_only.pdb"},
            raw_values=("/data/runs/top_only.pdb", "top_only.pdb", "top_only.pdb"),
            resolved_path="ssh://user@example.org/data/runs/top_only.pdb",
        )
        remote_dataset = AnnotationDataset(
            source_kind="directory",
            source_path=ssh_dir,
            source_base="/data/runs",
            entries=(ssh_entry,),
            columns=("structure_path", "name", "relative_path"),
            path_column="structure_path",
        )
        fake_mat = self.plugin.MaterializedStructure(
            source_path=ssh_entry.source_path,
            path="/tmp/top_only.pdb",
            identity=None,
            mode="direct",
            cache_key=None,
            cache_hit=True,
        )
        context = self.plugin._capture_csv_runtime_context()
        with mock.patch(
            "pymolplugins.annotation.sources.ssh_source.load_ssh_directory",
            return_value=remote_dataset,
        ), mock.patch.object(
            self.plugin, "_materialize_entry", return_value=fake_mat
        ), mock.patch.object(
            self.plugin, "_read_persisted_dataset_state", return_value=None
        ), mock.patch.object(
            self.plugin, "directory_annotation_sidecar_path", return_value=os.path.join(tempfile.gettempdir(), "ssh_test_annotations.json")
        ), mock.patch.object(
            self.plugin, "dataset_state_path", return_value=os.path.join(tempfile.gettempdir(), "ssh_test_state.json")
        ):
            ssh_plan = self.plugin._prepare_directory_load(ssh_dir, "", context)

        self.assertIsNotNone(ssh_plan.scan_diagnostics)
        self.assertEqual(ssh_plan.scan_diagnostics.scope, "top-level")
        ssh_status = self.plugin._format_directory_load_status(
            len(ssh_plan.entries), ssh_plan.scan_diagnostics
        )
        self.assertIn("top-level only · SSH", ssh_status)


def _has_pyqt5() -> bool:
    try:
        import PyQt5.QtWidgets  # noqa: F401
        return True
    except Exception:
        return False


@unittest.skipUnless(_has_pyqt5(), "PyQt5 runtime required for live panel tests")
class LiveQtNestedDirectoryPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls._saved, cls._fake_cmd = _install_pymol_shims(use_real_qt=True)
        for name in list(sys.modules):
            if name.startswith("pymolplugins.annotation") or name.startswith("pymolplugins.ui"):
                del sys.modules[name]
        from PyQt5 import QtWidgets

        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        cls.plugin = importlib.import_module("pymolplugins.annotation.plugin")

    @classmethod
    def tearDownClass(cls):
        for name in list(sys.modules):
            if name.startswith("pymolplugins.annotation") or name.startswith("pymolplugins.ui"):
                del sys.modules[name]
        _restore_pymol_shims(cls._saved)

    def test_panel_displays_nested_labels_status_summary_and_nonblocking_warning(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            _write_pdb(root_path / "run_a" / "ranked_0.pdb")
            _write_pdb(root_path / "run_a" / "pair.pdb")
            _write_pdb(root_path / "run_a" / "pair.pdb.gz")
            _write_pdb(root_path / "run_b" / "ranked_0.pdb")
            restricted = root_path / "restricted"
            restricted.mkdir()

            real_scandir = os.scandir

            def guarded_scandir(target):
                if os.path.normcase(os.path.abspath(str(target))) == os.path.normcase(
                    os.path.abspath(str(restricted))
                ):
                    raise PermissionError(13, "Permission denied", str(restricted))
                return real_scandir(target)

            panel = self.plugin.StructureAnnotatorPanel()
            panel.resize(960, 720)
            panel.show()
            self._app.processEvents()
            try:
                # Focus a control in the review tab to ensure status/error banner does not steal focus
                panel.filter_edit.setFocus()
                self._app.processEvents()

                context = self.plugin._capture_csv_runtime_context()
                with mock.patch("os.scandir", side_effect=guarded_scandir):
                    plan = self.plugin._prepare_directory_load(root, "", context)

                def commit_plan(task_id: str, prepared_plan):
                    panel._csv_task_id = task_id
                    panel._csv_task_kind = "directory"
                    job = {
                        "epoch": panel._csv_task_epoch,
                        "arguments_fingerprint": panel._csv_arguments_fingerprint(
                            panel._directory_arguments()
                        ),
                        "config_fingerprint": panel._annotation_ui_fingerprint(),
                        "dataset_generation": int(self.plugin.STATE.dataset_generation),
                        "annotation_generation": int(self.plugin.STATE.annotation_generation),
                    }
                    panel._complete_csv_task(task_id, job, prepared_plan, None)
                    self._app.processEvents()

                commit_plan("1", plan)

                # Review table column 2 shows disambiguated relative paths
                from PyQt5 import QtCore

                model = panel._dataset_model
                col2_values = [
                    model.data(model.index(row, 2), QtCore.Qt.DisplayRole)
                    for row in range(model.rowCount())
                ]
                self.assertEqual(
                    col2_values,
                    ["run_a/pair.pdb.gz", "run_a/ranked_0.pdb", "run_b/ranked_0.pdb"],
                )
                # Candidate header & view scope show disambiguated display_name
                self.assertEqual(panel.current_title_label.text(), "run_a/pair.pdb.gz")
                self.assertIn("run_a/pair.pdb.gz", panel.candidate_view_scope.text())

                # status_label surfaces loaded, deduplicated, unreadable, and scope inline
                status_text = panel.status_label.text()
                self.assertIn("Loaded 3 structures (recursive)", status_text)
                self.assertIn("1 duplicate pair deduplicated", status_text)
                self.assertIn("1 unreadable subfolder", status_text)

                # error_label shows non-blocking warning with Details... link naming restricted
                self.assertTrue(panel.error_label.isVisible())
                self.assertIn("restricted", panel.error_label.text())
                self.assertIn("Details…", panel.error_label.text())
                self.assertIn("Permission denied", panel._error_details)

                # Focus was not stolen by status_label or error_label
                self.assertNotIn(
                    self._app.focusWidget(),
                    (panel.status_label, panel.error_label, panel.error_banner),
                )

                # Now simulate an SSH directory commit and verify top-level scope note & cleared warning
                ssh_dir = "ssh://user@example.org/data/runs"
                ssh_entry = AnnotationEntry(
                    id="directory:ssh1",
                    ordinal=0,
                    display_name="top_only.pdb",
                    source_path="/data/runs/top_only.pdb",
                    source_kind="directory",
                    source_base=ssh_dir,
                    metadata={"structure_path": "/data/runs/top_only.pdb", "name": "top_only.pdb", "relative_path": "top_only.pdb"},
                    raw_values=("/data/runs/top_only.pdb", "top_only.pdb", "top_only.pdb"),
                    resolved_path="ssh://user@example.org/data/runs/top_only.pdb",
                )
                ssh_plan = self.plugin._PreparedDirectoryLoad(
                    dataset=AnnotationDataset(
                        source_kind="directory",
                        source_path=ssh_dir,
                        source_base="/data/runs",
                        entries=(ssh_entry,),
                        columns=("structure_path", "name", "relative_path"),
                        path_column="structure_path",
                    ),
                    entries=(ssh_entry,),
                    config=plan.config,
                    index=0,
                    materialized=self.plugin.MaterializedStructure(
                        source_path=ssh_entry.source_path,
                        path=str(root_path / "run_a" / "ranked_0.pdb"),
                        identity=plan.materialized.identity,
                        mode="direct",
                        cache_key=None,
                        cache_hit=True,
                    ),
                    annotation_store=plan.annotation_store,
                    annotated_ids=frozenset(),
                    navigation_session=self.plugin._new_navigation_session((ssh_entry,), 0),
                    state_path=plan.state_path,
                    scan_diagnostics=self.plugin._DirectoryScanDiagnostics(scope="top-level"),
                )
                commit_plan("2", ssh_plan)

                self.assertIn("top-level only · SSH", panel.status_label.text())
                self.assertFalse(panel.error_label.isVisible())
            finally:
                panel.close()


if __name__ == "__main__":
    unittest.main()
