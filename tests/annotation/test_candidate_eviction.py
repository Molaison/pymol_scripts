import unittest
from types import SimpleNamespace
from unittest import mock

from pymolplugins.annotation import plugin


class CandidateEvictionTests(unittest.TestCase):
    def setUp(self):
        self.previous_state = plugin.STATE
        plugin.STATE = plugin.AnnotatorState(
            source_mode="directory",
            keep_previous=False,
            preload_enabled=False,
            preload_ahead=0,
            index=1,
        )

    def tearDown(self):
        plugin.STATE = self.previous_state

    def test_reorder_keeps_current_candidate_object(self):
        entries = [SimpleNamespace(id=name) for name in ("a", "b", "c")]
        plugin.STATE.entries = entries
        plugin.STATE.files = [f"{entry.id}.pdb" for entry in entries]
        names = [plugin._object_name_for_index(path, index)
                 for index, path in enumerate(plugin.STATE.files)]
        plugin.STATE.managed_objects = list(names)
        existing = set(names)
        deleted = []

        fake_cmd = SimpleNamespace(
            get_names=lambda *_args, **_kwargs: tuple(existing),
            delete=lambda name: (deleted.append(name), existing.discard(name)),
        )
        with mock.patch.object(plugin, "cmd", fake_cmd), \
                mock.patch.object(plugin, "_candidate_bundles", mock.Mock()), \
                mock.patch.object(plugin, "forget_loaded_source"), \
                mock.patch.object(plugin, "_evict_decompressed_except"), \
                mock.patch.object(plugin, "_update_cache_navigation_pins"):
            plugin._evict_unneeded_objects()
            self.assertNotIn(names[1], deleted)
            self.assertIn(names[0], deleted)

            plugin.STATE.entries = [entries[1], entries[0], entries[2]]
            plugin.STATE.files = [f"{entry.id}.pdb" for entry in plugin.STATE.entries]
            plugin.STATE.index = 0
            deleted.clear()
            plugin._evict_unneeded_objects()
            self.assertEqual(
                plugin._object_name_for_index(plugin.STATE.files[0], 0),
                names[1],
            )

        self.assertNotIn(names[1], deleted)
        self.assertIn(names[1], existing)
        self.assertNotIn(names[0], existing)

    def test_reorder_resolves_actual_row_from_stale_object_name(self):
        entries = [SimpleNamespace(id=name) for name in ("a", "b")]
        plugin.STATE.entries = entries
        plugin.STATE.files = [f"{entry.id}.pdb" for entry in entries]
        names = [plugin._object_name_for_index(path, index)
                 for index, path in enumerate(plugin.STATE.files)]
        plugin.STATE.managed_objects = list(names)

        plugin.STATE.entries = [entries[1], entries[0]]
        plugin.STATE.files = [f"{entry.id}.pdb" for entry in plugin.STATE.entries]

        self.assertEqual(plugin._object_name_for_index(plugin.STATE.files[0], 0), names[1])
        self.assertEqual(plugin._get_index_for_object(names[1]), 0)
        self.assertEqual(plugin._get_index_for_object(names[0]), 1)

    def test_digest_collision_between_distinct_files_does_not_reuse_object(self):
        plugin.STATE.entries = [
            SimpleNamespace(id="one"), SimpleNamespace(id="two")
        ]
        plugin.STATE.files = ["m010136.pdb", "m044580.pdb"]
        with mock.patch.object(plugin, "_candidate_digest", return_value="1540a173"):
            first = plugin._object_name_for_index(plugin.STATE.files[0], 0)
            plugin.STATE.managed_objects = [first]
            second = plugin._object_name_for_index(plugin.STATE.files[1], 1)

        self.assertNotEqual(first, second)
        self.assertTrue(second.startswith("sa_00002_m044580_1540a173_load"))

    def test_legacy_object_name_is_reused_and_evicted(self):
        plugin.STATE.entries = [SimpleNamespace(id="a")]
        plugin.STATE.files = ["a.pdb"]
        legacy = "sa_00001_a_662f6808"
        plugin.STATE.managed_objects = [legacy]
        with mock.patch.object(plugin, "_candidate_digest", return_value="662f6808"):
            self.assertEqual(
                plugin._object_name_for_index(plugin.STATE.files[0], 0), legacy
            )

        plugin.STATE.entries = []
        plugin.STATE.files = ["b.pdb"]
        plugin.STATE.index = 0
        deleted = []
        fake_cmd = SimpleNamespace(
            get_names=lambda *_args, **_kwargs: (legacy,),
            delete=lambda name: (deleted.append(name)),
        )
        with mock.patch.object(plugin, "cmd", fake_cmd), \
                mock.patch.object(plugin, "_candidate_bundles", mock.Mock()), \
                mock.patch.object(plugin, "forget_loaded_source"), \
                mock.patch.object(plugin, "_evict_decompressed_except"), \
                mock.patch.object(plugin, "_update_cache_navigation_pins"):
            plugin._evict_unneeded_objects()
        self.assertIn(legacy, deleted)


if __name__ == "__main__":
    unittest.main()
