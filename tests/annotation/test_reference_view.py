import unittest
from types import MethodType, SimpleNamespace
from unittest import mock

import pymol2

from pymolplugins.annotation import plugin
from pymolplugins.annotation.reference_track import ReferenceView


class FixedReferenceViewTests(unittest.TestCase):
    def setUp(self):
        self.previous_state = plugin.STATE
        self.pymol = pymol2.PyMOL()
        self.pymol.start()
        self.cmd = self.pymol.cmd
        self.cmd_patch = mock.patch.object(plugin, "cmd", self.cmd)
        self.cmd_patch.start()
        plugin.STATE = plugin.AnnotatorState(
            steps=[
                {"type": "object", "name": "reference", "path_column": "reference_path", "fixed": True},
                {"type": "object", "name": "candidate"},
                {"type": "commands"},
            ],
            reference_column="reference_path",
            current_object="candidate",
            step_context={"reference": "reference", "candidate": "candidate"},
        )
        self.cmd.fragment("ala", "candidate")
        self.cmd.fragment("ala", "reference")

    def tearDown(self):
        self.cmd_patch.stop()
        self.pymol.stop()
        self.pymol = None
        plugin.STATE = self.previous_state

    def panel(self):
        panel = SimpleNamespace(
            _closed=False,
            _quick_view="overview",
            _review_preferences={"reference_follows_view": True, "antibody_cdrs": False},
            _mass_chain=None,
            _interface_radius="4",
            _fixed_reference_appearances={},
            _reference_tracks={},
            _reference_results={},
            _view_jobs=mock.MagicMock(),
            reference_track_status=mock.MagicMock(),
            comparison=SimpleNamespace(
                sync=mock.Mock(),
                pocket=SimpleNamespace(created=False, track=SimpleNamespace(active=False)),
            ),
            interface_cavity_controls=mock.MagicMock(),
            quick_view_buttons={},
            _last_bundle_view=None,
            _clear_antibody_view=mock.Mock(),
        )
        for method in (
            "_fixed_reference_objects", "_fixed_reference_view_recipes", "_reference_track_recipes",
            "_restore_fixed_reference_views", "_suspend_reference_tracks",
            "_restore_view_colors", "_mark_element_sticks", "_has_fixed_view_colors",
            "_view_identity",
        ):
            setattr(panel, method, MethodType(getattr(plugin.StructureAnnotatorPanel, method), panel))
        return panel

    def test_start_candidate_views_adds_fixed_reference_recipe(self):
        panel = self.panel()
        with mock.patch.object(plugin, "_sync_row_reference_alignment", return_value=""), \
                mock.patch.object(plugin, "_bundle_view_for_index", return_value=None):
            plugin.StructureAnnotatorPanel._start_candidate_views(panel)
        recipes = panel._view_jobs.start.call_args.args[1]
        self.assertIn(("candidate", ReferenceView("reference", "reference", "yelloworange")), recipes)

    def test_replacing_a_reference_updates_the_view_identity(self):
        panel = self.panel()
        old_identity = panel._view_identity()
        self.cmd.delete("reference")
        self.cmd.fragment("ala", "reference")
        self.assertNotEqual(panel._view_identity(), old_identity)

    def test_batch_reference_step_named_parent_is_resolved(self):
        plugin.STATE.steps = [
            {"type": "object", "name": "parent", "path_column": "Reference file", "fixed": True},
            {"type": "object", "name": "candidate"},
            {"type": "commands"},
        ]
        plugin.STATE.step_context = {"parent": "reference", "candidate": "candidate"}
        panel = self.panel()
        self.assertEqual(panel._fixed_reference_objects(), [("reference", "parent", "yelloworange")])
        self.assertEqual(plugin._fixed_reference_step_name(), "parent")

    def test_row_alignment_resolves_parent_step_name(self):
        plugin.STATE.reference_auto_align = True
        plugin.STATE.current_object = "candidate"
        plugin.STATE.steps = [
            {"type": "object", "name": "parent", "path_column": "Reference file", "fixed": True},
            {"type": "object", "name": "candidate"},
        ]
        plugin.STATE.step_context = {"parent": "reference", "candidate": "candidate"}
        with mock.patch.object(plugin, "_row_reference_alignment") as alignment:
            plugin._sync_row_reference_alignment()
        alignment.sync.assert_called_once()
        self.assertEqual(alignment.sync.call_args.args[2], "reference")

    def test_fixed_reference_view_styles_the_reference_and_keeps_camera(self):
        panel = self.panel()
        camera = tuple(self.cmd.get_view())
        request = ReferenceView("reference", "reference", "yelloworange")
        source, action, compute, draw = plugin.StructureAnnotatorPanel._prepare_reference_view(
            panel, "candidate", request
        )
        self.assertEqual(source, "reference")
        self.assertIs(action, request)
        self.assertIsNone(compute)
        draw(None)
        colors = []
        self.cmd.iterate("reference and elem C", "colors.append(color)", space={"colors": colors})
        expected = self.cmd.get_color_index("yelloworange")
        self.assertTrue(colors)
        self.assertEqual(set(colors), {expected})
        for before, after in zip(camera, self.cmd.get_view()):
            self.assertAlmostEqual(before, after, places=5)

    def test_restoring_fixed_reference_clears_overlay_appearance(self):
        panel = self.panel()
        request = ReferenceView("reference", "reference", "yelloworange")
        plugin.StructureAnnotatorPanel._prepare_reference_view(panel, "candidate", request)[3](None)
        self.cmd.set("cartoon_transparency", 0.65, "reference")
        self.assertEqual(self.cmd.get_setting_float("cartoon_transparency", "reference"), 0.65)

        panel._restore_fixed_reference_views()

        self.assertEqual(self.cmd.get_setting_float("cartoon_transparency", "reference"), 0.0)
        colors = []
        self.cmd.iterate("reference and elem C", "colors.append(color)", space={"colors": colors})
        self.assertNotEqual(set(colors), {self.cmd.get_color_index("yelloworange")})


if __name__ == "__main__":
    unittest.main()
