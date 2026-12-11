"""Versioned events preserve stable entry IDs and source-specific label histories."""

import json
from pathlib import Path
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pymolplugins.annotation.annotation_store import (
    ANNOTATION_VERSION_SCHEMA, AnnotationStoreError, RowAnnotationStore,
)
from pymolplugins.annotation.review_actions import save_annotations
from pymolplugins.annotation import plugin


class AnnotationVersionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "labels.jsonl"
        self.store = RowAnnotationStore(str(self.path), versioned=True,
                                        unversioned_labels=("review_status",))

    def test_new_version_has_no_old_labels_or_reviewed_snapshot(self):
        store = self.store
        store.bind_source("row", "old")
        store.set("row", "quality", "Keep")
        store.set("row", "review_status", "Later")
        store.bind_source("row", "new")
        self.assertEqual(store.annotations_for("row"), {"review_status": "Later"})
        self.assertEqual(store.snapshot_for_label("quality"), {})
        self.assertEqual(store.export_mapping(), {"row": {"review_status": "Later"}})
        self.assertIsNone(store.get("row", "quality"))
        self.assertEqual(store.annotations_for("row", source_version="old"), {"quality": "Keep"})
        store.set("row", "quality", "Reject")
        store.reload()
        self.assertEqual(store.get("row", "quality"), "Reject")
        store.bind_source("row", "old")
        self.assertEqual(store.get("row", "quality"), "Keep")

    def test_batch_and_single_undo_are_scoped_to_the_recorded_version(self):
        store = self.store
        store.bind_source("row", "old")
        store.set("row", "quality", "Keep")
        event = store.set_many([dict(entry_id="row", label="quality", value="Review"),
                               dict(entry_id="row", label="note", value="old view")])
        store.bind_source("row", "new")
        self.assertIsNone(store.undo(entry_id="row", label="quality"))
        store.set("row", "quality", "Reject")
        store.reload()
        store.undo_batch(event["seq"])
        self.assertEqual(store.annotations_for("row"), {"quality": "Reject"})
        self.assertEqual(store.annotations_for("row", source_version="old"), {"quality": "Keep"})
        store.undo(entry_id="row", label="quality")
        self.assertEqual(store.annotations_for("row"), {})
        self.assertIsNone(store.undo(entry_id="row", label="quality"))
        store.bind_source("row", "old")
        store.remove("row", "quality")
        store.undo(entry_id="row", label="quality")
        self.assertEqual(store.get("row", "quality"), "Keep")
        replay = RowAnnotationStore(str(self.path), versioned=True)
        replay.bind_source("row", "old")
        self.assertEqual(replay.get("row", "quality"), "Keep")
        self.assertTrue(any(event.get("source_version") == "new" for event in replay.history()))

    def test_reopen_rebinds_windows_host_rows_after_the_view_is_reordered(self):
        self.store.bind_source("row", "old")
        self.store.set("row", "quality", "Keep")
        reopened = RowAnnotationStore(str(self.path), versioned=True)
        self.assertEqual(reopened.snapshot_for_label("quality"), {})
        self.assertEqual(reopened.stored_entry_ids(), frozenset({"row"}))

        entry = SimpleNamespace(
            id="row", path_resolution={"provider": "windows-host"},
            source_path="x.pdb", source_kind="csv",
        )
        dataset = SimpleNamespace(entries=[entry])
        panel = SimpleNamespace(
            _closed=False,
            _queue_preload_maintenance=lambda: None,
            _maintenance_timer=SimpleNamespace(start=lambda *_args: None),
            _refresh_status=lambda: None,
            review=SimpleNamespace(refresh=lambda: None),
        )
        previous_state, previous_panel = plugin.STATE, plugin._panel
        plugin.STATE = plugin.AnnotatorState(
            source_mode="csv", files=["x.pdb"], entries=[entry],
            dataset_generation=3, annotation_generation=0,
        )
        plugin.STATE.row_annotation_store = reopened
        plugin._panel = panel
        try:
            with patch.object(plugin, "_observe_annotation_versions",
                              return_value={"row": "old"}), \
                    patch.object(plugin, "_batch_owns_scene", return_value=False), \
                    patch.object(plugin, "_materialization_context", return_value=None), \
                    patch.object(plugin, "_rescan_annotated_indices") as rescan:
                plugin._schedule_annotation_version_check(dataset, reopened)
                plugin.STATE.dataset_generation += 1
                deadline = time.time() + 3
                while time.time() < deadline and not reopened.snapshot_for_label("quality"):
                    plugin._finish_annotation_version_check()
                    time.sleep(0.01)
            self.assertEqual(reopened.snapshot_for_label("quality"), {"row": "Keep"})
            self.assertTrue(rescan.called)
        finally:
            plugin.STATE, plugin._panel = previous_state, previous_panel
            plugin._annotation_version_job = None

    def test_labeled_view_includes_effective_labels_and_excludes_status_only_rows(self):
        self.store.bind_source("matched", "same")
        self.store.bind_source("changed", "old")
        self.store.set("matched", "contact", "Pass")
        self.store.set("changed", "quality", "Keep")
        self.store.set("deferred", plugin.REVIEW_STATUS_LABEL, "Later", source_version=None)
        reopened = RowAnnotationStore(str(self.path), versioned=True,
                                      unversioned_labels=(plugin.REVIEW_STATUS_LABEL,))
        rows = [SimpleNamespace(id=name) for name in ("matched", "changed", "deferred", "unlabeled")]
        observed = {"matched": "same", "changed": "new", "deferred": "unchanged"}
        with patch.object(plugin, "_observe_annotation_versions", return_value=observed) as observe:
            ids, versions = plugin._labeled_view_ids(rows, reopened, None, None)
        self.assertEqual(ids, ("matched",))
        self.assertEqual(versions, observed)
        self.assertEqual(set(observe.call_args.args[2]), {"matched", "changed", "deferred"})
        self.assertEqual(reopened.snapshot_for_label("contact"), {})

    def test_background_refresh_preserves_a_version_bound_by_navigation(self):
        self.store.bind_source("displayed", "on-screen")
        self.assertTrue(plugin._bind_unobserved_annotations(self.store, {"displayed": "stale", "other": "checked"}))
        result = self.store.set("displayed", "quality", "Keep")
        self.assertEqual(result["source_version"], "on-screen")

    def test_compaction_preserves_all_versions_and_legacy_baseline_tombstones(self):
        legacy = RowAnnotationStore(str(self.path), baseline={"row": {"quality": "Legacy", "removed": "x"}})
        legacy.set("row", "note", "unbound")
        legacy.remove("row", "removed")
        legacy.set("row", "quality", "Keep", source_version="old")
        legacy.set("row", "quality", "Reject", source_version="new")
        legacy.compact()
        replay = RowAnnotationStore(str(self.path), baseline={"row": {"quality": "Legacy", "removed": "x"}})
        self.assertEqual(replay.annotations_for("row"), {"quality": "Legacy", "note": "unbound"})
        self.assertEqual(replay.annotations_for("row", source_version="old"), {"quality": "Keep"})
        self.assertEqual(replay.annotations_for("row", source_version="new"), {"quality": "Reject"})
        records = replay.history(include_baseline=True)
        self.assertEqual({item["source_version"] for item in records if "source_version" in item}, {"old", "new"})
        self.assertIsNone(replay.undo())

    def test_legacy_event_is_readable_but_not_bound_to_a_newly_observed_version(self):
        legacy = RowAnnotationStore(str(self.path))
        legacy.set("row", "quality", "Legacy")
        self.store.reload()
        self.assertIsNone(self.store.get("row", "quality"))
        self.store.bind_source("row", "new")
        self.assertEqual(self.store.annotations_for("row"), {})
        self.assertEqual(self.store.annotations_for("row", source_version=None), {"quality": "Legacy"})
        self.assertNotIn("source_version", self.store.history()[0])
        self.store.set("row", "quality", "New review")
        self.assertEqual(self.store.history()[-1]["schema"], ANNOTATION_VERSION_SCHEMA)

    def test_multifield_save_binds_every_change_and_rejects_unobserved_targets_atomically(self):
        fields = [{"name": "quality", "type": "single", "values": ["Keep", "Reject"], "required": True}]
        self.store.bind_source("row", "old")
        with self.assertRaisesRegex(AnnotationStoreError, "Load candidate"):
            save_annotations(self.store, ["row", "not_loaded"], {"quality": "Keep"}, fields)
        self.assertFalse(self.path.exists())
        result = save_annotations(self.store, ["row"], {"quality": "Keep"}, fields)
        self.assertEqual(result["changes"][0]["source_version"], "old")
        self.store.bind_source("row", "new")
        second = save_annotations(self.store, ["row"], {"quality": "Keep"}, fields)
        self.assertEqual(second["status"], "saved")
        self.assertEqual(second["changes"][0]["source_version"], "new")

    def test_batch_resolves_unopened_rows_without_rebinding_the_displayed_version(self):
        fields = [{"name": "quality", "type": "single", "values": ["Keep"], "required": True}]
        self.store.bind_source("displayed", "loaded-version")

        def resolve(entry_ids, *, cancel_event):
            self.assertEqual(entry_ids, ("unopened-one", "unopened-two"))
            return {"unopened-one": "observed-one", "unopened-two": "observed-two"}

        entries = ["displayed", "unopened-one", "unopened-two"]
        result = save_annotations(self.store, entries, {"quality": "Keep"}, fields, resolve_versions=resolve)
        self.assertEqual(
            {item["entry_id"]: item["source_version"] for item in result["changes"]},
            {"displayed": "loaded-version", "unopened-one": "observed-one", "unopened-two": "observed-two"},
        )
        self.assertEqual(len(self.path.read_text().splitlines()), 1)
        self.assertEqual(self.store.snapshot_for_label("quality"), dict.fromkeys(entries, "Keep"))
        self.store.undo_batch(result["seq"])
        self.assertEqual(self.store.snapshot_for_label("quality"), {})

    def test_incomplete_source_check_does_not_commit_or_bind_any_new_row(self):
        fields = [{"name": "quality", "type": "single", "values": ["Keep"], "required": True}]

        def resolve(entry_ids, *, cancel_event):
            raise FileNotFoundError("candidate moved")

        entries = ["unopened-one", "unopened-two"]
        with self.assertRaisesRegex(FileNotFoundError, "candidate moved"):
            save_annotations(self.store, entries, {"quality": "Keep"}, fields, resolve_versions=resolve)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.store.unbound_entries(entries), tuple(entries))

    def test_bind_and_cached_projection_do_no_io_and_change_the_view_revision(self):
        self.store.bind_source("row", "old")
        self.store.set("row", "quality", "Keep")
        with patch("os.stat", side_effect=AssertionError("unexpected I/O")), patch("builtins.open", side_effect=AssertionError("unexpected I/O")):
            revision = self.store.revision(refresh=False)
            self.assertTrue(self.store.bind_source("row", "new"))
            self.assertNotEqual(self.store.revision(refresh=False), revision)
            self.assertFalse(self.store.bind_source("row", "new"))
            self.assertEqual(self.store.annotations_for("row", refresh=False), {})
            self.assertEqual(self.store.snapshot(refresh=False), {})
            self.assertEqual(self.store.snapshot_for_label("quality", refresh=False), {})
            self.assertIsNone(self.store.get("row", "quality", refresh=False))

    def test_invalid_version_event_is_rejected_on_replay(self):
        self.store.bind_source("row", "old")
        self.store.set("row", "quality", "Keep")
        event = json.loads(self.path.read_text())
        event["source_version"] = None
        self.path.write_text(json.dumps(event) + "\n")
        with self.assertRaisesRegex(AnnotationStoreError, "source_version"):
            self.store.reload()


if __name__ == "__main__":
    unittest.main()
