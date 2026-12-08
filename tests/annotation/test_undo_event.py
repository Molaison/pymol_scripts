import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pymolplugins.annotation import plugin
from pymolplugins.annotation.annotation_store import AnnotationStore, AnnotationStoreError


class UndoEventTests(unittest.TestCase):
    def test_undo_event_targets_the_recorded_edit(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = AnnotationStore(Path(temporary) / "annotations.jsonl")
            first = store.set("row", "quality", "Good")
            second = store.set("row", "quality", "Bad")

            with self.assertRaisesRegex(AnnotationStoreError, "not the newest"):
                store.undo_event(first["seq"])
            store.undo_event(second["seq"])

            self.assertEqual(store.annotations_for("row")["quality"], "Good")

    def test_undo_event_routes_a_batch_to_whole_batch_undo(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = AnnotationStore(Path(temporary) / "annotations.jsonl")
            batch = store.set_many([
                {"entry_id": "one", "label": "quality", "value": "Good"},
                {"entry_id": "two", "label": "quality", "value": "Good"},
            ])

            store.undo_event(batch["seq"])

            self.assertEqual(store.annotations_for("one"), {})
            self.assertEqual(store.annotations_for("two"), {})

    def test_groups_mode_undo_uses_the_row_store(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = AnnotationStore(Path(temporary) / "annotations.jsonl")
            store.set("entry-1", "quality", "Good")
            change = store.set("entry-1", "quality", "Bad")
            previous = plugin.STATE
            plugin.STATE = plugin.AnnotatorState(
                source_mode="groups", files=["x.pdb"],
                entries=[SimpleNamespace(id="entry-1", display_name="x.pdb")], index=0,
            )
            plugin.STATE.row_annotation_store = store
            plugin.STATE.undo_history.append({
                "mode": "groups", "seq": change["seq"], "entry_id": "entry-1",
                "label_key": "quality", "prev_value": "Good",
                "path": "x.pdb", "index": 0,
            })
            try:
                with mock.patch.object(plugin, "_rescan_annotated_indices"), \
                        mock.patch.object(plugin, "_navigate_annotation"):
                    plugin.sa_undo()
            finally:
                plugin.STATE = previous

            self.assertEqual(store.annotations_for("entry-1")["quality"], "Good")


if __name__ == "__main__":
    unittest.main()
