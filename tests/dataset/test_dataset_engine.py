"""Unit tests for Layer 1 ``pymolplugins.dataset`` and Phase 4 unification."""

from __future__ import annotations

import gzip
import importlib
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest

import pymolplugins.dataset as dataset_pkg
from pymolplugins.dataset import (
    AnnotationDataset,
    AnnotationEntry,
    ClusterPartition,
    Record,
    RecordSet,
    compile_cluster_score,
    compile_view,
    filter_and_sort_entries,
    make_joint_strata,
    quantile_edges,
    record_set_from_rows,
    resume_entry_index,
    sort_entries,
    stratified_sample,
    summarize_distribution,
    unique_column_name,
    write_delimited_rows_atomic,
)
from pymolplugins.dataset.file_annotations import (
    annotate_structure_file,
    derive_object_name,
    has_annotation_fast,
    read_cif_annotations,
    read_pdb_annotations,
    remove_structure_annotation,
)
from pymolplugins.presentation.command_templates import (
    BUCKET_FIELDS,
    STEP_FIELDS,
    format_commands,
    validate_commands,
)


class DatasetEngineContractTests(unittest.TestCase):
    def test_record_and_record_set_aliases_and_rows_builder(self):
        self.assertIs(Record, AnnotationEntry)
        self.assertIs(RecordSet, AnnotationDataset)

        rows = [
            {"path": "/tmp/a.pdb", "id": "A", "score": 0.91, "rank": 1, "note": "good"},
            {"path": "/tmp/b.pdb", "id": "A", "score": 0.45, "rank": 2, "note": ""},
            {"path": "", "id": "", "score": None, "rank": 3, "note": "missing"},
        ]
        rs = record_set_from_rows(rows, id_field="id", label_field="note")
        self.assertEqual(rs.count, 3)
        self.assertEqual([e.id for e in rs.entries], ["A", "A#2", "row:2"])
        self.assertEqual(rs.entries[0].display_name, "good")
        self.assertEqual(rs.entries[1].display_name, "A")
        self.assertEqual(rs.column_spec("score").kind, "number")
        self.assertEqual(rs.column_spec("rank").kind, "integer")
        self.assertEqual(rs.column_spec("note").kind, "text")
        self.assertTrue(rs.entries[0].is_navigable)
        self.assertFalse(rs.entries[2].is_navigable)

    def test_cluster_partition_contract(self):
        partition = ClusterPartition.from_assignments(
            "foldseek",
            {"id3": "id1", "id1": "id1", "id2": "id2"},
            skipped={"id4": "missing"},
            metadata={"tm_threshold": 0.7},
            order=["id1", "id2", "id3"],
        )
        self.assertEqual(partition.method, "foldseek")
        self.assertEqual(partition.cluster_count, 2)
        self.assertEqual(partition.representatives, ("id1", "id2"))
        self.assertEqual(partition.cluster_of("id3"), "id1")
        self.assertIsNone(partition.cluster_of("unknown"))
        self.assertEqual(partition.members_of("id1"), ("id1", "id3"))
        self.assertEqual(partition.members_of("id2"), ("id2",))
        self.assertEqual(partition.skipped, {"id4": "missing"})

    def test_identity_preserving_compatibility_shims(self):
        leaf_pairs = [
            ("pymolplugins.annotation.model", "pymolplugins.dataset.model"),
            ("pymolplugins.annotation.state_store", "pymolplugins.dataset.state_store"),
            ("pymolplugins.annotation.path_formats", "pymolplugins.dataset.path_formats"),
            ("pymolplugins.annotation.path_resolver", "pymolplugins.dataset.path_resolver"),
            ("pymolplugins.annotation.mapping_store", "pymolplugins.dataset.mapping_store"),
            ("pymolplugins.annotation.cache", "pymolplugins.dataset.cache"),
            ("pymolplugins.annotation.materializer", "pymolplugins.dataset.materializer"),
            ("pymolplugins.annotation.sampling", "pymolplugins.dataset.sampling"),
            ("pymolplugins.annotation.cluster_engine", "pymolplugins.dataset.clustering"),
            ("pymolplugins.annotation.filtering", "pymolplugins.dataset.filtering"),
            ("pymolplugins.annotation.filter_values", "pymolplugins.dataset.filter_values"),
            ("pymolplugins.annotation.column_profiles", "pymolplugins.dataset.column_profiles"),
            ("pymolplugins.annotation.sources.csv_source", "pymolplugins.dataset.sources.csv_source"),
            ("pymolplugins.annotation.sources.directory", "pymolplugins.dataset.sources.directory"),
            ("pymolplugins.annotation.sources.ssh_source", "pymolplugins.dataset.sources.ssh_source"),
        ]
        for legacy_name, canonical_name in leaf_pairs:
            legacy_mod = importlib.import_module(legacy_name)
            canonical_mod = importlib.import_module(canonical_name)
            self.assertIs(legacy_mod, canonical_mod, f"Shim broke identity: {legacy_name}")

        # Package re-export must retain __path__ and expose identical classes.
        legacy_sources = importlib.import_module("pymolplugins.annotation.sources")
        canonical_sources = importlib.import_module("pymolplugins.dataset.sources")
        self.assertTrue(hasattr(legacy_sources, "__path__"))
        self.assertIs(legacy_sources.CsvDatasetSource, canonical_sources.CsvDatasetSource)
        self.assertIs(legacy_sources.DirectoryDatasetSource, canonical_sources.DirectoryDatasetSource)

        # Command template functions share identity with presentation Layer 1.
        ann_templates = importlib.import_module("pymolplugins.annotation.command_templates")
        self.assertIs(ann_templates.format_commands, format_commands)
        self.assertIs(ann_templates.validate_commands, validate_commands)
        self.assertIs(ann_templates.STEP_FIELDS, STEP_FIELDS)
        self.assertIs(ann_templates.BUCKET_FIELDS, BUCKET_FIELDS)

    def test_unified_sampling_representative_and_joint_strata(self):
        rs = record_set_from_rows(
            [
                {"path": f"/p/{i}.pdb", "group": "G1" if i < 6 else "G2", "score": float(i)}
                for i in range(12)
            ]
        )
        summary = summarize_distribution(rs.entries, "score")
        self.assertEqual(summary["numeric"], 12)
        self.assertEqual(summary["minimum"], 0.0)
        self.assertEqual(summary["maximum"], 11.0)
        selected, records = stratified_sample(
            rs.entries, group_column="group", metric_column="score", per_stratum=1
        )
        self.assertGreater(len(selected), 0)
        self.assertEqual(sum(r["selected"] for r in records), len(selected))

        # Joint quantile stratification (including extreme float64 values) & parity with collections.core
        extreme_cuts = quantile_edges([-1e308, -1e308, 1e308, 1e308], 3)
        self.assertTrue(all(abs(v) <= 1e308 for v in extreme_cuts))

        from pymolplugins.collections import core as collections_core

        rows_a = [{"id": i, "scores": {"s1": float(i), "s2": float(10 - i)}} for i in range(10)]
        rows_b = [{"id": i, "scores": {"s1": float(i), "s2": float(10 - i)}} for i in range(10)]
        specs = [{"name": "s1", "bins": 2}, {"name": "s2", "bins": 2}]
        queues_a, edges_a = make_joint_strata(rows_a, specs, seed=42)
        queues_b, edges_b = collections_core.make_strata(rows_b, specs, seed=42)
        self.assertEqual(edges_a, edges_b)
        self.assertEqual(
            [[r["id"] for r in q] for q in queues_a],
            [[r["id"] for r in q] for q in queues_b],
        )

    def test_filtering_top_per_group_and_score_compilation(self):
        score_fn = compile_cluster_score("ipTM * 2 - pAE / 10", ("ipTM", "pAE"))
        self.assertAlmostEqual(score_fn({"ipTM": "0.8", "pAE": "5"}), 1.1)
        self.assertIsNone(score_fn({"ipTM": "bad", "pAE": "5"}))

        rs = record_set_from_rows(
            [
                {"path": "/p/1.pdb", "cluster": "C1", "score": "0.5"},
                {"path": "/p/2.pdb", "cluster": "C1", "score": "0.9"},
                {"path": "/p/3.pdb", "cluster": "C2", "score": "0.7"},
            ]
        )
        predicate, ranking = compile_view("where:top_per_group(cluster, score)", rs.columns)
        self.assertIsNotNone(ranking)
        chosen = ranking.select([e for e in rs.entries if predicate(e)])
        self.assertEqual([e.source_path for e in chosen], ["/p/2.pdb", "/p/3.pdb"])

    def test_file_annotations_and_dataset_view_helpers(self):
        self.assertEqual(derive_object_name("_1abc.pdb.gz"), "sa_sa_sa_1abc")
        self.assertEqual(derive_object_name("model_a.pdb"), "sa_model_a")
        with tempfile.TemporaryDirectory() as root:
            pdb = Path(root) / "model.pdb"
            pdb.write_text("ATOM      1  CA  ALA A   1       0.000   0.000   0.000\nEND\n", encoding="utf-8")
            annotate_structure_file(str(pdb), "quality", "good")
            self.assertTrue(has_annotation_fast(str(pdb), "quality"))
            self.assertEqual(read_pdb_annotations(str(pdb))["quality"], "good")
            remove_structure_annotation(str(pdb), "quality")
            self.assertFalse(has_annotation_fast(str(pdb), "quality"))

            cif_gz = Path(root) / "model.cif.gz"
            with gzip.open(cif_gz, "wt", encoding="utf-8") as handle:
                handle.write("data_test\n#\n")
            annotate_structure_file(str(cif_gz), "quality", "pass")
            self.assertTrue(has_annotation_fast(str(cif_gz), "quality"))
            self.assertEqual(read_cif_annotations(str(cif_gz))["quality"], "pass")

            export_path = Path(root) / "export.csv"
            write_delimited_rows_atomic(
                str(export_path),
                ["id", "label"],
                [["1", "good"], ["2", "bad"]],
                encoding="utf-8",
            )
            self.assertIn("1,good", export_path.read_text(encoding="utf-8"))

        rs = record_set_from_rows(
            [
                {"path": "/p/a.pdb", "score": "2.0"},
                {"path": "/p/b.pdb", "score": ""},
                {"path": "/p/c.pdb", "score": "10.0"},
            ]
        )
        ordered = sort_entries(rs.entries, column="score", descending=True)
        self.assertEqual([e.source_path for e in ordered], ["/p/c.pdb", "/p/a.pdb", "/p/b.pdb"])
        filtered = filter_and_sort_entries(
            rs.entries, filter_text="where:score >= 2", sort_column="score", sort_descending=False
        )
        self.assertEqual([e.source_path for e in filtered], ["/p/a.pdb", "/p/c.pdb"])
        self.assertEqual(resume_entry_index(filtered, filtered[1].id, 0), 1)
        used = {"a"}
        self.assertEqual(unique_column_name("a", used), "a_2")

    def test_command_templates_and_clustering_path_wiring(self):
        lines = format_commands("show cartoon, {object}\n# comment\ncolor cyan, {candidate}", {"object": "m1"})
        self.assertEqual(lines, [(1, "show cartoon, m1"), (3, "color cyan, m1")])
        validate_commands("show cartoon, {object}", {"good": "color green, {object}"})

        # Ensure remote/ssh.py and annotation/cluster_review.py point to dataset/clustering.py.
        pkg_root = Path(dataset_pkg.__file__).resolve().parents[1]
        self.assertIn(
            '"dataset" / "clustering.py"',
            (pkg_root / "remote" / "ssh.py").read_text(encoding="utf-8"),
        )
        self.assertNotIn(
            "cluster_engine.py",
            (pkg_root / "remote" / "ssh.py").read_text(encoding="utf-8"),
        )
        self.assertNotIn(
            "cluster_engine.py",
            (pkg_root / "annotation" / "cluster_review.py").read_text(encoding="utf-8"),
        )

    def test_collections_core_standalone_subprocess_imports_dataset_sampling(self):
        pkg_root = Path(dataset_pkg.__file__).resolve().parents[1]
        core_path = pkg_root / "collections" / "core.py"
        probe = (
            "import runpy, sys; "
            f"ns = runpy.run_path({str(core_path)!r}, run_name='standalone_core'); "
            "rows = [{'id': i, 'scores': {'s1': float(i)}} for i in range(6)]; "
            "queues, edges = ns['make_strata'](rows, [{'name': 's1', 'bins': 2}], seed=7); "
            "assert len(queues) == 2 and sum(len(q) for q in queues) == 6; "
            "print('OK', len(queues))"
        )
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run(
                [sys.executable, "-I", "-c", probe],
                cwd=cwd,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(
            proc.returncode,
            0,
            f"collections/core.py standalone subprocess failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("OK 2", proc.stdout)

    def test_hot_reload_resolves_legacy_alias_names(self):
        import pymolplugins.annotation.model as legacy_model
        import pymolplugins.dataset.model as canonical_model
        from pymolplugins.host import hot_reload

        self.assertIs(legacy_model, canonical_model)
        before_entry = canonical_model.AnnotationEntry
        reloaded = hot_reload.refresh("annotation.model")
        self.assertEqual(reloaded, ["pymolplugins.dataset.model"])
        self.assertIs(canonical_model.AnnotationEntry, before_entry)
        self.assertIs(canonical_model.Record, before_entry)

    def test_hot_reload_syncs_parent_attribute_on_shim_conversion_and_rollback(self):
        import pymolplugins.annotation as ann_pkg
        import pymolplugins.dataset.path_resolver as canonical_pr
        from pymolplugins.host import hot_reload

        shim_path = Path(ann_pkg.__file__).resolve().parent / "path_resolver.py"
        mod_name = "pymolplugins.annotation.path_resolver"
        orig_sys_mod = sys.modules.get(mod_name)
        orig_parent_attr = getattr(ann_pkg, "path_resolver", None)
        orig_source_entry = hot_reload._sources.get(shim_path)

        try:
            # 1) Simulate a pre-migration live session upgrading to the shim.
            legacy_mod = types.ModuleType(mod_name)
            legacy_mod.__file__ = str(shim_path)
            legacy_mod.__package__ = "pymolplugins.annotation"

            class LegacyRule:
                pass

            LegacyRule.__name__ = "PathMappingRule"
            LegacyRule.__module__ = mod_name
            legacy_mod.PathMappingRule = LegacyRule

            sys.modules[mod_name] = legacy_mod
            setattr(ann_pkg, "path_resolver", legacy_mod)

            reloaded = hot_reload.refresh("annotation.path_resolver")
            self.assertEqual(reloaded, [mod_name])
            self.assertIs(sys.modules[mod_name], canonical_pr)
            self.assertIs(getattr(ann_pkg, "path_resolver"), canonical_pr)

            import pymolplugins.annotation.path_resolver as imported_mod
            from pymolplugins.annotation.path_resolver import PathMappingRule

            self.assertIs(imported_mod, canonical_pr)
            self.assertIs(imported_mod.PathMappingRule, PathMappingRule)
            self.assertIs(PathMappingRule, canonical_pr.PathMappingRule)

            # 2) Verify rollback restores both sys.modules and parent package attribute.
            sys.modules[mod_name] = legacy_mod
            setattr(ann_pkg, "path_resolver", legacy_mod)
            orig_sync = hot_reload._sync_presentation_registries
            import pymolplugins.presentation.registry  # ensure loaded for multi-module refresh

            def _boom(*_args, **_kwargs):
                raise RuntimeError("simulated reload failure")

            hot_reload._sync_presentation_registries = _boom
            try:
                with self.assertRaisesRegex(RuntimeError, "simulated reload failure"):
                    hot_reload.refresh("annotation.path_resolver+presentation.registry")
            finally:
                hot_reload._sync_presentation_registries = orig_sync

            self.assertIs(sys.modules[mod_name], legacy_mod)
            self.assertIs(getattr(ann_pkg, "path_resolver"), legacy_mod)
        finally:
            if orig_sys_mod is None:
                sys.modules.pop(mod_name, None)
            else:
                sys.modules[mod_name] = orig_sys_mod
            if orig_parent_attr is not None:
                setattr(ann_pkg, "path_resolver", orig_parent_attr)
            if orig_source_entry is None:
                hot_reload._sources.pop(shim_path, None)
            else:
                hot_reload._sources[shim_path] = orig_source_entry


if __name__ == "__main__":
    unittest.main()
