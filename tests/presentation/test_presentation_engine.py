"""Interaction-matrix, rollback, real-PyMOL, and hot-reload tests for Layer 1 presentation."""

from __future__ import annotations

import unittest

try:
    import pymol2
except Exception:
    pymol2 = None

from pymolplugins.annotation._bundle_skill import acceptance_interface
from pymolplugins.annotation import (
    interface_polar as legacy_interface_polar,
    reference_track,
    review_membrane as legacy_review_membrane,
    review_view_geometry as legacy_review_view_geometry,
    review_view_presets as legacy_review_view_presets,
    view_colors,
)
from pymolplugins.presentation import (
    DEFAULT_OVERLAY_REGISTRY,
    DEFAULT_VIEW_REGISTRY,
    REFERENCE_OVERLAY_TRANSPARENCY,
    AppearanceSnapshot,
    SceneReconciler,
    StructureColorLayer,
    apply_reference_finish,
    interface_atoms,
    interface_polar,
    membrane,
    normalize_view_color,
    presets,
    reference_color,
    register_builtin_view_handlers,
    validate_view_colors,
    view_geometry,
    view_preserves_heteroatom_colors,
    view_supports_reference,
    view_tints_reference_context,
)
from pymolplugins.scene import (
    ExternalObjectError,
    ObjectPresentationState,
    ReferenceViewPolicy,
    SceneObject,
    SceneRegistry,
    SceneRole,
    StaleObjectError,
    UnregisteredObjectError,
    molecule_identity,
)


# Two-chain PDB with close polar contact between chain A (LYS/ASP) and chain B (GLU/ARG)
_TWO_CHAIN_PDB = (
    "ATOM      1  N   LYS A   1       0.000   0.000   0.000  1.00 20.00           N\n"
    "ATOM      2  CA  LYS A   1       1.458   0.000   0.000  1.00 20.00           C\n"
    "ATOM      3  C   LYS A   1       2.009   1.420   0.000  1.00 20.00           C\n"
    "ATOM      4  O   LYS A   1       1.251   2.390   0.000  1.00 20.00           O\n"
    "ATOM      5  CB  LYS A   1       1.986  -0.770  -1.210  1.00 20.00           C\n"
    "ATOM      6  NZ  LYS A   1       3.000  -0.500  -2.000  1.00 20.00           N\n"
    "ATOM      7  N   ALA A   2       3.320   1.520   0.000  1.00 20.00           N\n"
    "ATOM      8  CA  ALA A   2       3.990   2.810   0.000  1.00 20.00           C\n"
    "ATOM      9  C   ALA A   2       5.500   2.680   0.000  1.00 20.00           C\n"
    "ATOM     10  O   ALA A   2       6.100   1.610   0.000  1.00 20.00           O\n"
    "TER\n"
    "ATOM     11  N   GLU B   1       3.000  -0.500  -6.500  1.00 20.00           N\n"
    "ATOM     12  CA  GLU B   1       3.200  -0.500  -5.050  1.00 20.00           C\n"
    "ATOM     13  C   GLU B   1       4.650  -0.500  -4.650  1.00 20.00           C\n"
    "ATOM     14  O   GLU B   1       5.500  -0.500  -5.500  1.00 20.00           O\n"
    "ATOM     15  OE1 GLU B   1       3.000  -0.500  -4.800  1.00 20.00           O\n"
    "ATOM     16  N   GLY B   2       4.950  -0.500  -3.350  1.00 20.00           N\n"
    "ATOM     17  CA  GLY B   2       6.300  -0.500  -2.800  1.00 20.00           C\n"
    "ATOM     18  C   GLY B   2       6.900   0.900  -2.800  1.00 20.00           C\n"
    "ATOM     19  O   GLY B   2       6.200   1.900  -2.800  1.00 20.00           O\n"
    "END\n"
)


class FakePresentationCmd:
    """Offline PyMOL cmd double tracking colors, reps, settings, derived objects, camera."""

    _SETTING_IDS = {
        "cartoon_color": 101,
        "ribbon_color": 102,
        "stick_color": 103,
        "surface_color": 104,
        "line_color": 105,
        "sphere_color": 106,
        "mesh_color": 107,
        "dot_color": 108,
        "cartoon_transparency": 201,
        "stick_transparency": 202,
        "cgo_transparency": 203,
        "transparency": 204,
        "sphere_transparency": 205,
        "cartoon_side_chain_helper": 206,
    }
    _COLOR_IDS = {
        "marine": 10,
        "salmon": 11,
        "yelloworange": 12,
        "skyblue": 13,
        "0x112233": 14,
        "forest": 15,
    }

    def __init__(self, molecules=()):
        self.objects = {}
        self.selections = set()
        for name in molecules:
            self.add_object(name)
        self.view = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
        self.events = []
        self.fail_on_set = None

    def add_object(self, name, obj_type="object:molecule"):
        self.objects[name] = {
            "type": obj_type,
            "enabled": True,
            "properties": {},
            "settings": {},
            "atoms": {1: (5, 1), 2: (5, 1)},  # index -> (color, reps)
            "carbon_color": None,
        }

    def add_selection(self, name):
        self.selections.add(name)

    def setting_index(self, key):
        return self._SETTING_IDS[key]

    def get_names(self, selection="all"):
        if selection == "objects":
            return list(self.objects.keys())
        return list(self.objects.keys()) + sorted(self.selections)

    def get_type(self, name):
        return self.objects[name]["type"]

    def get_property(self, key, name):
        return self.objects[name]["properties"].get(key)

    def set_property(self, key, value, name):
        self.objects[name]["properties"][key] = value

    def get_color_index(self, color):
        return self._COLOR_IDS.get(color, -1)

    def get_object_settings(self, name):
        return [
            (self._SETTING_IDS[k], 0, v)
            for k, v in self.objects[name]["settings"].items()
        ]

    def get_setting_float(self, key, name):
        return float(self.objects[name]["settings"].get(key, 0.0))

    def set(self, key, value, name, quiet=1):
        if self.fail_on_set is not None and self.fail_on_set(name, key, value):
            raise RuntimeError(f"synthetic set failure on {name}.{key}")
        self.objects[name]["settings"][key] = value
        self.events.append(("set", name, key, value))

    def unset(self, key, name, quiet=1):
        self.objects[name]["settings"].pop(key, None)
        self.events.append(("unset", name, key))

    def color(self, color, selection):
        target = selection.split()[0].lstrip("%")
        self.objects[target]["carbon_color"] = color
        self.events.append(("color", target, color))

    def iterate(self, selection, expr, space=None):
        target = selection.lstrip("%")
        for idx, (col, reps) in self.objects[target]["atoms"].items():
            space["atoms"][idx] = (col, reps)

    def alter(self, selection, expr, space=None):
        target = selection.lstrip("%")
        saved = space["atoms"]
        for idx in list(self.objects[target]["atoms"]):
            if idx in saved:
                self.objects[target]["atoms"][idx] = saved[idx]

    def rebuild(self, selection):
        self.events.append(("rebuild", selection))

    def enable(self, name):
        self.objects[name]["enabled"] = True
        self.events.append(("enable", name))

    def disable(self, name):
        self.objects[name]["enabled"] = False
        self.events.append(("disable", name))

    def delete(self, name):
        self.objects.pop(name, None)
        self.selections.discard(name)
        self.events.append(("delete", name))

    def get_view(self):
        return self.view

    def set_view(self, view, animate=0):
        self.view = view
        self.events.append(("set_view", animate))


class PresentationRegistryAndShimTests(unittest.TestCase):
    def test_identity_preserving_compatibility_shims(self):
        self.assertIs(reference_track.molecule_identity, molecule_identity)
        self.assertIs(reference_track.reference_color, reference_color)
        self.assertIs(view_colors.StructureColorLayer, StructureColorLayer)
        self.assertIs(view_colors.normalize_view_color, normalize_view_color)
        self.assertIs(view_colors.validate_view_colors, validate_view_colors)
        self.assertIs(legacy_review_view_presets.SHOW_PRESETS, presets.SHOW_PRESETS)
        self.assertIs(legacy_review_view_presets.draw_review_view, presets.draw_review_view)
        self.assertIs(legacy_review_membrane.MembraneNotice, membrane.MembraneNotice)
        self.assertIs(legacy_review_view_geometry.aromatic_rings, view_geometry.aromatic_rings)
        self.assertIs(
            legacy_interface_polar.capture_interface_polar,
            interface_polar.capture_interface_polar,
        )
        # Portable bundle helper is intentionally self-contained (equal values, separate module)
        self.assertEqual(acceptance_interface.POSITIVE_ATOMS, interface_atoms.POSITIVE_ATOMS)
        self.assertEqual(acceptance_interface.NEGATIVE_ATOMS, interface_atoms.NEGATIVE_ATOMS)
        self.assertIsNot(acceptance_interface.assembly_details, interface_atoms.assembly_details)

    def test_builtin_view_capability_flags(self):
        self.assertTrue(view_supports_reference("overview"))
        self.assertTrue(view_supports_reference("interface"))
        self.assertTrue(view_supports_reference("membrane"))
        self.assertTrue(view_supports_reference("mass"))
        self.assertFalse(view_supports_reference("bundle"))
        self.assertFalse(view_supports_reference("bundle_ligand_pocket"))

        self.assertTrue(view_preserves_heteroatom_colors("interface"))
        self.assertTrue(view_preserves_heteroatom_colors("bundle_ligand_pocket"))
        self.assertFalse(view_preserves_heteroatom_colors("overview"))
        self.assertFalse(view_preserves_heteroatom_colors("membrane"))
        self.assertFalse(view_preserves_heteroatom_colors("mass"))
        self.assertFalse(view_preserves_heteroatom_colors("bundle"))

        self.assertTrue(view_tints_reference_context("overview"))
        self.assertTrue(view_tints_reference_context("interface"))
        self.assertFalse(view_tints_reference_context("membrane"))
        self.assertFalse(view_tints_reference_context("mass"))


class SceneReconcilerMatrixTests(unittest.TestCase):
    def _build_reconciler(self, cmd):
        scene = SceneRegistry()
        scene.register(SceneObject("cand", SceneRole.PRIMARY, owner="review"), api=cmd)
        scene.register(
            SceneObject(
                "ref_inherit",
                SceneRole.REFERENCE,
                owner="review",
                view_policy=ReferenceViewPolicy.INHERIT_PRIMARY,
            ),
            api=cmd,
        )
        scene.register(
            SceneObject(
                "ref_own",
                SceneRole.REFERENCE,
                owner="review",
                view_policy=ReferenceViewPolicy.KEEP_OWN,
            ),
            api=cmd,
        )
        scene.register(
            SceneObject(
                "ref_hidden",
                SceneRole.REFERENCE,
                owner="review",
                view_policy=ReferenceViewPolicy.HIDDEN,
            ),
            api=cmd,
        )
        scene.register(SceneObject("user_ext", SceneRole.EXTERNAL), api=cmd)

        reconciler = SceneReconciler(scene)

        def make_view_handler(view_id):
            def handler(api, obj, spec):
                api.view = (9.0, 9.0, 9.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
                api.objects[obj.name]["atoms"][1] = (42, 7)
                api.add_selection(f"{obj.name}_{view_id}_sel")
                derived = f"{obj.name}_{view_id}_overlay"
                api.add_object(derived, obj_type="object:cgo")
                return [derived]

            return handler

        for spec in DEFAULT_VIEW_REGISTRY.all_specs():
            reconciler.register_view_handler(spec.id, make_view_handler(spec.id))

        def cdr_handler(api, obj, spec):
            marker = f"{obj.name}_cdr_tag"
            api.add_object(marker, obj_type="object:cgo")
            return [marker]

        reconciler.register_overlay_handler("antibody_cdrs", cdr_handler)
        return scene, reconciler

    def test_full_view_x_role_x_policy_matrix(self):
        for spec in DEFAULT_VIEW_REGISTRY.all_specs():
            with self.subTest(view=spec.id):
                cmd = FakePresentationCmd(
                    ["cand", "ref_inherit", "ref_own", "ref_hidden", "user_ext"]
                )
                initial_camera = cmd.get_view()
                scene, reconciler = self._build_reconciler(cmd)

                states = {
                    "cand": ObjectPresentationState(
                        base_view_id=spec.id,
                        overlays=("antibody_cdrs",),
                        color_override="marine",
                    ),
                    "ref_inherit": ObjectPresentationState(
                        overlays=("antibody_cdrs",),
                    ),
                    "ref_own": ObjectPresentationState(
                        base_view_id="overview",
                    ),
                    "ref_hidden": ObjectPresentationState(
                        base_view_id="overview",
                    ),
                }
                outcomes = reconciler.reconcile_scene(
                    cmd,
                    "cand",
                    states,
                    owner="review",
                    reference_colors={"ref_inherit": "yelloworange", "ref_own": "skyblue"},
                )

                self.assertEqual(outcomes["cand"].applied_view, spec.id)
                self.assertEqual(outcomes["cand"].applied_overlays, ("antibody_cdrs",))
                self.assertIn(f"cand_{spec.id}_overlay", outcomes["cand"].derived_objects)
                # Named selections must NEVER be registered as DERIVED
                self.assertNotIn(f"cand_{spec.id}_sel", outcomes["cand"].derived_objects)
                self.assertIsNone(scene.get(f"cand_{spec.id}_sel"))

                if spec.preserve_heteroatom_colors:
                    self.assertEqual(cmd.objects["cand"]["settings"]["stick_color"], -1)
                else:
                    self.assertEqual(cmd.objects["cand"]["settings"]["stick_color"], 10)

                if spec.supports_reference:
                    self.assertEqual(outcomes["ref_inherit"].applied_view, spec.id)
                    self.assertEqual(outcomes["ref_inherit"].applied_overlays, ())
                    self.assertEqual(
                        cmd.objects["ref_inherit"]["settings"]["cartoon_transparency"],
                        REFERENCE_OVERLAY_TRANSPARENCY,
                    )
                    derived_name = f"ref_inherit_{spec.id}_overlay"
                    self.assertEqual(
                        cmd.objects[derived_name]["settings"]["cgo_transparency"],
                        REFERENCE_OVERLAY_TRANSPARENCY,
                    )
                    if spec.tint_reference_context:
                        self.assertEqual(cmd.objects["ref_inherit"]["carbon_color"], "yelloworange")
                    else:
                        self.assertIsNone(cmd.objects["ref_inherit"]["carbon_color"])
                else:
                    self.assertIsNone(outcomes["ref_inherit"].applied_view)

                self.assertEqual(outcomes["ref_own"].applied_view, "overview")
                self.assertEqual(cmd.objects["ref_own"]["carbon_color"], "skyblue")
                self.assertTrue(outcomes["ref_hidden"].hidden)
                self.assertFalse(cmd.objects["ref_hidden"]["enabled"])
                self.assertNotIn("user_ext", outcomes)
                self.assertEqual(cmd.objects["user_ext"]["settings"], {})

                reconciler.restore_all(cmd)
                self.assertNotIn(f"cand_{spec.id}_overlay", cmd.objects)
                self.assertEqual(cmd.objects["cand"]["atoms"][1], (5, 1))
                self.assertEqual(cmd.objects["ref_own"]["atoms"][1], (5, 1))
                self.assertTrue(cmd.objects["ref_hidden"]["enabled"])
                self.assertNotEqual(initial_camera, cmd.get_view())

    def test_second_reconcile_failure_is_atomic_and_preserves_color_ownership(self):
        cmd = FakePresentationCmd(["cand"])
        scene = SceneRegistry()
        scene.register(SceneObject("cand", SceneRole.PRIMARY, owner="review"), api=cmd)
        reconciler = SceneReconciler(scene)

        def overview_handler(api, obj, spec):
            api.objects[obj.name]["atoms"][1] = (20, 3)
            api.add_object("d_overview", obj_type="object:cgo")
            return ["d_overview"]

        def failing_interface_handler(api, obj, spec):
            api.objects[obj.name]["atoms"][1] = (99, 9)
            api.add_object("d_partial", obj_type="object:cgo")
            raise RuntimeError("interface draw failed")

        reconciler.register_view_handler("overview", overview_handler)
        reconciler.register_view_handler("interface", failing_interface_handler)

        # Reconcile #1 succeeds with marine override and derived object d_overview
        reconciler.reconcile_object(
            cmd,
            "cand",
            ObjectPresentationState(base_view_id="overview", color_override="marine"),
        )
        self.assertIn("d_overview", cmd.objects)
        self.assertEqual(cmd.objects["cand"]["settings"]["cartoon_color"], 10)
        self.assertEqual(cmd.objects["cand"]["atoms"][1], (20, 3))

        # Reconcile #2 fails: d_overview MUST survive, d_partial MUST be deleted,
        # visual state returns to reconcile #1 checkpoint, and original ownership is preserved
        with self.assertRaises(RuntimeError):
            reconciler.reconcile_object(
                cmd,
                "cand",
                ObjectPresentationState(base_view_id="interface", color_override="salmon"),
            )
        self.assertIn("d_overview", cmd.objects)
        self.assertIn("d_overview", scene)
        self.assertNotIn("d_partial", cmd.objects)
        self.assertEqual(cmd.objects["cand"]["atoms"][1], (20, 3))
        self.assertEqual(cmd.objects["cand"]["settings"]["cartoon_color"], 10)

        # Clearing override later MUST still restore original unset cartoon_color!
        reconciler.restore_object(cmd, "cand")
        self.assertNotIn("cartoon_color", cmd.objects["cand"]["settings"])
        self.assertNotIn("d_overview", cmd.objects)
        self.assertEqual(cmd.objects["cand"]["atoms"][1], (5, 1))

    def test_structure_color_layer_apply_is_transactional(self):
        cmd = FakePresentationCmd(["obj_a", "obj_b"])
        layer = StructureColorLayer()
        layer.apply(cmd, {"obj_a": "marine"})
        self.assertEqual(cmd.objects["obj_a"]["settings"]["cartoon_color"], 10)

        # Fail halfway through applying to obj_b after modifying obj_a
        cmd.fail_on_set = lambda name, key, value: name == "obj_b" and key == "stick_color"
        with self.assertRaises(RuntimeError):
            layer.apply(cmd, {"obj_a": "salmon", "obj_b": "forest"})
        cmd.fail_on_set = None

        # obj_a must still be marine, obj_b must have zero leaked settings, ownership intact
        self.assertEqual(cmd.objects["obj_a"]["settings"]["cartoon_color"], 10)
        self.assertEqual(cmd.objects["obj_b"]["settings"], {})
        layer.restore(cmd)
        self.assertEqual(cmd.objects["obj_a"]["settings"], {})

    def test_hidden_to_visible_re_enables_reference(self):
        cmd = FakePresentationCmd(["cand", "ref_a"])
        scene = SceneRegistry()
        scene.register(SceneObject("cand", SceneRole.PRIMARY, owner="review"), api=cmd)
        scene.register(
            SceneObject(
                "ref_a",
                SceneRole.REFERENCE,
                owner="review",
                view_policy=ReferenceViewPolicy.HIDDEN,
            ),
            api=cmd,
        )
        reconciler = SceneReconciler(scene)
        reconciler.register_view_handler("overview", lambda api, obj, spec: None)

        reconciler.reconcile_object(
            cmd,
            "ref_a",
            ObjectPresentationState(),
            primary_state=ObjectPresentationState(base_view_id="overview"),
        )
        self.assertFalse(cmd.objects["ref_a"]["enabled"])

        # Switch HIDDEN -> KEEP_OWN (with no base_view): must re-enable!
        scene.set_reference_policy("ref_a", ReferenceViewPolicy.KEEP_OWN)
        outcome = reconciler.reconcile_object(
            cmd,
            "ref_a",
            ObjectPresentationState(base_view_id=None),
            primary_state=ObjectPresentationState(base_view_id="overview"),
        )
        self.assertFalse(outcome.hidden)
        self.assertTrue(cmd.objects["ref_a"]["enabled"])

    def test_single_color_owner_explicit_override_blocks_reference_tint(self):
        cmd = FakePresentationCmd(["ref_a", "ref_b"])
        scene = SceneRegistry()
        scene.register(
            SceneObject(
                "ref_a",
                SceneRole.REFERENCE,
                owner="review",
                view_policy=ReferenceViewPolicy.INHERIT_PRIMARY,
            ),
            api=cmd,
        )
        scene.register(
            SceneObject(
                "ref_b",
                SceneRole.REFERENCE,
                owner="review",
                view_policy=ReferenceViewPolicy.INHERIT_PRIMARY,
            ),
            api=cmd,
        )
        reconciler = SceneReconciler(scene)
        reconciler.register_view_handler("overview", lambda api, obj, spec: None)

        # ref_a has explicit color_override='marine' -> must NOT be overwritten by yelloworange tint
        reconciler.reconcile_object(
            cmd,
            "ref_a",
            ObjectPresentationState(color_override="marine"),
            primary_state=ObjectPresentationState(base_view_id="overview"),
            reference_color="yelloworange",
        )
        # ref_b has no override -> tinted skyblue, and MUST NOT disturb ref_a's marine color
        reconciler.reconcile_object(
            cmd,
            "ref_b",
            ObjectPresentationState(),
            primary_state=ObjectPresentationState(base_view_id="overview"),
            reference_color="skyblue",
        )
        self.assertEqual(cmd.objects["ref_a"]["settings"]["cartoon_color"], 10)
        self.assertIsNone(cmd.objects["ref_a"]["carbon_color"])
        self.assertEqual(cmd.objects["ref_b"]["settings"]["cartoon_color"], "skyblue")
        self.assertEqual(cmd.objects["ref_b"]["carbon_color"], "skyblue")

    def test_external_and_unregistered_reconcile_raises(self):
        cmd = FakePresentationCmd(["user_ext", "untracked"])
        _, reconciler = self._build_reconciler(cmd)
        with self.assertRaises(ExternalObjectError):
            reconciler.reconcile_object(
                cmd, "user_ext", ObjectPresentationState(base_view_id="overview")
            )
        with self.assertRaises(UnregisteredObjectError):
            reconciler.reconcile_object(
                cmd, "untracked", ObjectPresentationState(base_view_id="overview")
            )

    def test_hot_reload_preserves_scene_enums_and_presentation_registries(self):
        from pymolplugins.host import hot_reload
        from pymolplugins.presentation import registry as pres_registry
        from pymolplugins.scene import roles as scene_roles

        old_role_cls = scene_roles.SceneRole
        old_policy_cls = scene_roles.ReferenceViewPolicy
        old_views = pres_registry.DEFAULT_VIEW_REGISTRY
        old_overlays = pres_registry.DEFAULT_OVERLAY_REGISTRY

        hot_reload.remember_sources()
        hot_reload.refresh("scene.roles+presentation.registry")

        self.assertIs(scene_roles.SceneRole, old_role_cls)
        self.assertIs(scene_roles.ReferenceViewPolicy, old_policy_cls)
        self.assertIs(pres_registry.DEFAULT_VIEW_REGISTRY, old_views)
        self.assertIs(pres_registry.DEFAULT_OVERLAY_REGISTRY, old_overlays)
        self.assertIn("overview", pres_registry.DEFAULT_VIEW_REGISTRY)
        self.assertIn("antibody_cdrs", pres_registry.DEFAULT_OVERLAY_REGISTRY)


@unittest.skipUnless(pymol2 is not None, "requires real PyMOL runtime")
class RealPyMOLPresentationTests(unittest.TestCase):
    def setUp(self):
        self.pm = pymol2.PyMOL()
        self.pm.start()
        self.cmd = self.pm.cmd

    def tearDown(self):
        self.pm.stop()

    def test_real_builtin_handlers_overview_interface_mass_and_baseline_reset(self):
        self.cmd.read_pdbstr(_TWO_CHAIN_PDB, "complex")
        self.cmd.color("green", "complex")
        orig_atoms = {}
        self.cmd.iterate("%complex", "atoms[index] = (color, reps)", space={"atoms": orig_atoms})

        scene = SceneRegistry()
        scene.register(SceneObject("complex", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reconciler = register_builtin_view_handlers(SceneReconciler(scene))

        # 1. overview
        out1 = reconciler.reconcile_object(
            self.cmd, "complex", ObjectPresentationState(base_view_id="overview")
        )
        self.assertEqual(out1.applied_view, "overview")

        # 2. interface (creates polar contact / salt bridge CGO derived objects)
        out2 = reconciler.reconcile_object(
            self.cmd, "complex", ObjectPresentationState(base_view_id="interface")
        )
        self.assertEqual(out2.applied_view, "interface")
        self.assertTrue(len(out2.derived_objects) >= 1)
        for derived in out2.derived_objects:
            self.assertIn(derived, self.cmd.get_names("objects"))
            self.assertEqual(scene.get(derived).role, SceneRole.DERIVED)

        # 3. switch to mass -> must clean interface derived objects and reset baseline first
        out3 = reconciler.reconcile_object(
            self.cmd, "complex", ObjectPresentationState(base_view_id="mass")
        )
        self.assertEqual(out3.applied_view, "mass")
        for old_derived in out2.derived_objects:
            self.assertNotIn(old_derived, self.cmd.get_names("objects"))

        # 4. clear view (base_view_id=None) -> restores original baseline atoms/settings
        out4 = reconciler.reconcile_object(
            self.cmd, "complex", ObjectPresentationState(base_view_id=None)
        )
        self.assertIsNone(out4.applied_view)
        after_atoms = {}
        self.cmd.iterate("%complex", "atoms[index] = (color, reps)", space={"atoms": after_atoms})
        self.assertEqual(after_atoms, orig_atoms)

    def test_chain_surfaces_include_buried_faces_and_restore_original_surface(self):
        cmd = self.cmd
        cmd.read_pdbstr(_TWO_CHAIN_PDB, "complex")
        cmd.show("surface", "%complex")
        cmd.set("dot_solvent", 1)
        combined_area = cmd.get_area("%complex")
        original_view = cmd.get_view()
        command = presets.show_preset_command("chain_surface", "complex", transparency=0.35)
        for _ in range(2):
            presets.execute_review_command(command, cmd, exclusive=True)
            names = presets.review_view_overlays(cmd, "complex")
            self.assertEqual(len(names), 2)
            self.assertEqual(set(cmd.get_names("objects")), names | {"complex"})
            self.assertEqual(presets.loaded_molecules(cmd), ["complex"])
            self.assertEqual(cmd.count_atoms("%complex and rep surface"), 0)
            self.assertGreater(sum(cmd.get_area("%" + n) for n in names), combined_area)
            self.assertEqual({tuple(cmd.get_chains(n)) for n in names}, {("A",), ("B",)})
            for name in names:
                self.assertEqual(cmd.count_atoms("%" + name + " and rep surface"), cmd.count_atoms(name))
                self.assertAlmostEqual(cmd.get_setting_float("transparency", name), 0.35)
        self.assertEqual(cmd.get_view(), original_view)
        self.assertTrue(presets.undo_review_view(cmd, "complex"))
        self.assertEqual(cmd.get_names("objects"), ["complex"])
        self.assertEqual(cmd.count_atoms("%complex and rep surface"), cmd.count_atoms("%complex"))

    def test_chain_surface_cutoff_limits_both_faces_in_one_object(self):
        cmd = self.cmd
        cmd.read_pdbstr(_TWO_CHAIN_PDB, "pair")
        cmd.pseudoatom("pair", chain="Z", pos=[80, 0, 0], elem="C")
        cmd.pseudoatom("unrelated", chain="X", pos=[80, 0, 0], elem="C")
        cmd.pseudoatom("pair", chain="H", pos=[80, 0, 0], elem="H")
        for cutoff, expected in ((3, {"A": 3, "B": 4}), (4.25, {"A": 6, "B": 7}), (1, {})):
            command = presets.show_preset_command("chain_surface", "pair", cutoff=cutoff)
            notice = presets.execute_review_command(command, cmd, exclusive=True)
            names = presets.review_view_overlays(cmd, "pair")
            self.assertEqual(set(cmd.get_names("objects")), names | {"pair", "unrelated"})
            self.assertEqual(cmd.get_names("selections"), [])
            visible = {}
            for name in names:
                chain, = cmd.get_chains(name)
                visible[chain] = cmd.count_atoms(f"%{name} and rep surface")
                # The entire chain still defines the molecular surface around the patch.
                self.assertEqual(cmd.count_atoms(name), cmd.count_atoms(f"%pair and chain {chain}"))
            self.assertEqual(visible, expected)
            if not expected:
                self.assertIn("No interchain contacts", notice)
        self.assertTrue(presets.undo_review_view(cmd, "pair"))
        for invalid in ("0", "-1", "nan", "inf"):
            with self.assertRaises(ValueError):
                presets.parse_review_command(f"pp_view chain_surface,pair,cutoff={invalid}", cmd)

    def test_multi_reference_reconcile_scene_and_hidden_toggle_in_real_pymol(self):
        self.cmd.read_pdbstr(_TWO_CHAIN_PDB, "cand")
        self.cmd.read_pdbstr(_TWO_CHAIN_PDB, "ref1")
        self.cmd.read_pdbstr(_TWO_CHAIN_PDB, "ref2")
        self.cmd.read_pdbstr(_TWO_CHAIN_PDB, "user_ext")

        scene = SceneRegistry()
        scene.register(SceneObject("cand", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        scene.register(
            SceneObject("ref1", SceneRole.REFERENCE, owner="test", view_policy=ReferenceViewPolicy.INHERIT_PRIMARY),
            api=self.cmd,
        )
        scene.register(
            SceneObject("ref2", SceneRole.REFERENCE, owner="test", view_policy=ReferenceViewPolicy.INHERIT_PRIMARY),
            api=self.cmd,
        )
        scene.register(SceneObject("user_ext", SceneRole.EXTERNAL), api=self.cmd)
        reconciler = register_builtin_view_handlers(SceneReconciler(scene))

        states = {
            "cand": ObjectPresentationState(base_view_id="interface", color_override="marine"),
            "ref1": ObjectPresentationState(),
            "ref2": ObjectPresentationState(),
        }
        outcomes = reconciler.reconcile_scene(
            self.cmd,
            "cand",
            states,
            owner="test",
            reference_colors={"ref1": "yelloworange", "ref2": "skyblue"},
        )
        self.assertEqual(outcomes["ref1"].applied_view, "interface")
        self.assertEqual(outcomes["ref2"].applied_view, "interface")
        self.assertAlmostEqual(
            self.cmd.get_setting_float("cartoon_transparency", "ref1"),
            REFERENCE_OVERLAY_TRANSPARENCY,
            places=2,
        )
        self.assertAlmostEqual(
            self.cmd.get_setting_float("cartoon_transparency", "ref2"),
            REFERENCE_OVERLAY_TRANSPARENCY,
            places=2,
        )
        # ref1 keeps its yelloworange cartoon_color after ref2 reconciled!
        self.assertEqual(
            self.cmd.get_setting_text("cartoon_color", "ref1"), "yelloworange"
        )
        self.assertEqual(
            self.cmd.get_setting_text("cartoon_color", "ref2"), "skyblue"
        )

        # Hide ref1 then restore to INHERIT_PRIMARY -> must re-enable in PyMOL
        scene.set_reference_policy("ref1", ReferenceViewPolicy.HIDDEN)
        reconciler.reconcile_object(
            self.cmd,
            "ref1",
            ObjectPresentationState(),
            primary_state=states["cand"],
        )
        self.assertNotIn("ref1", self.cmd.get_names("objects", enabled_only=1))

        scene.set_reference_policy("ref1", ReferenceViewPolicy.INHERIT_PRIMARY)
        reconciler.reconcile_object(
            self.cmd,
            "ref1",
            ObjectPresentationState(),
            primary_state=states["cand"],
            reference_color="yelloworange",
        )
        self.assertIn("ref1", self.cmd.get_names("objects", enabled_only=1))

    def test_same_name_replacement_rejected_until_reregistered_then_refreshes_snapshot(self):
        self.cmd.read_pdbstr(_TWO_CHAIN_PDB, "cand")
        scene = SceneRegistry()
        scene.register(SceneObject("cand", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reconciler = register_builtin_view_handlers(SceneReconciler(scene))

        reconciler.reconcile_object(
            self.cmd, "cand", ObjectPresentationState(base_view_id="overview")
        )
        old_snap = reconciler.snapshot_for("cand")
        self.assertIsNotNone(old_snap)

        # User replaces molecule under the same name
        self.cmd.delete("cand")
        self.cmd.read_pdbstr(_TWO_CHAIN_PDB, "cand")

        # Without re-registering, reconciler must reject stale identity
        with self.assertRaises(StaleObjectError):
            reconciler.reconcile_object(
                self.cmd, "cand", ObjectPresentationState(base_view_id="overview")
            )

        # After re-registering with the new object, snapshot refreshes cleanly
        scene.register(SceneObject("cand", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reconciler.reconcile_object(
            self.cmd, "cand", ObjectPresentationState(base_view_id="overview")
        )
        new_snap = reconciler.snapshot_for("cand")
        self.assertIsNotNone(new_snap)
        self.assertNotEqual(new_snap.identity, old_snap.identity)

    def test_handler_returning_preexisting_user_object_never_claims_or_deletes_it(self):
        self.cmd.read_pdbstr(_TWO_CHAIN_PDB, "cand")
        self.cmd.pseudoatom("user_object", pos=[1.0, 2.0, 3.0])

        scene = SceneRegistry()
        scene.register(SceneObject("cand", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reconciler = SceneReconciler(scene)
        reconciler.register_view_handler("overview", lambda *_: ["user_object"])
        reconciler.register_overlay_handler(
            "antibody_cdrs", lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )

        with self.assertRaises(RuntimeError):
            reconciler.reconcile_object(
                self.cmd,
                "cand",
                ObjectPresentationState(
                    base_view_id="overview", overlays=("antibody_cdrs",)
                ),
            )
        self.assertIn("user_object", self.cmd.get_names("objects"))
        self.assertNotIn("user_object", scene)

        # Even on success, pre-existing unrelated object must not be claimed or deleted on restore
        out = reconciler.reconcile_object(
            self.cmd, "cand", ObjectPresentationState(base_view_id="overview")
        )
        self.assertNotIn("user_object", out.derived_objects)
        reconciler.restore_object(self.cmd, "cand")
        self.assertIn("user_object", self.cmd.get_names("objects"))

    def test_obsolete_derived_cleanup_never_deletes_same_name_user_replacement(self):
        self.cmd.read_pdbstr(_TWO_CHAIN_PDB, "cand")
        scene = SceneRegistry()
        scene.register(SceneObject("cand", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reconciler = SceneReconciler(scene)

        def create_mol_derived(api, obj, spec):
            api.pseudoatom("cand_surface01", pos=[0.0, 0.0, 0.0])
            return ["cand_surface01"]

        reconciler.register_view_handler("overview", create_mol_derived)
        reconciler.register_view_handler("mass", lambda api, obj, spec: None)

        reconciler.reconcile_object(
            self.cmd, "cand", ObjectPresentationState(base_view_id="overview")
        )
        self.assertIn("cand_surface01", self.cmd.get_names("objects"))
        # User deletes cand_surface01 and loads a brand-new user molecule with the same name
        self.cmd.delete("cand_surface01")
        self.cmd.pseudoatom("cand_surface01", pos=[42.0, 0.0, 0.0])
        scene.prune_missing(self.cmd)

        # Switching view must NOT delete the user's replacement molecule!
        reconciler.reconcile_object(
            self.cmd, "cand", ObjectPresentationState(base_view_id="mass")
        )
        self.assertIn("cand_surface01", self.cmd.get_names("objects"))

    def test_preexisting_color_override_does_not_pollute_fresh_baseline(self):
        self.cmd.read_pdbstr(_TWO_CHAIN_PDB, "cand")
        scene = SceneRegistry()
        scene.register(SceneObject("cand", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reconciler = register_builtin_view_handlers(SceneReconciler(scene))

        reconciler.apply_color_overrides(self.cmd, {"cand": "marine"})
        reconciler.reconcile_object(
            self.cmd,
            "cand",
            ObjectPresentationState(base_view_id="overview", color_override="marine"),
        )
        reconciler.restore_color_overrides(self.cmd)
        reconciler.restore_object(self.cmd, "cand")
        self.assertEqual(self.cmd.get_setting_text("cartoon_color", "cand"), "default")

    def test_hidden_symmetrically_restores_original_visibility_and_derived_children(self):
        self.cmd.read_pdbstr(_TWO_CHAIN_PDB, "ref1")
        self.cmd.pseudoatom("ref1_ext_child", pos=[0.0, 0.0, 0.0])
        self.cmd.disable("ref1")

        scene = SceneRegistry()
        scene.register(
            SceneObject(
                "ref1",
                SceneRole.REFERENCE,
                owner="test",
                view_policy=ReferenceViewPolicy.HIDDEN,
            ),
            api=self.cmd,
        )
        scene.register_derived("ref1_ext_child", "ref1", api=self.cmd, owner="other")
        reconciler = SceneReconciler(scene)

        reconciler.reconcile_object(self.cmd, "ref1", ObjectPresentationState())
        self.assertNotIn("ref1", self.cmd.get_names("objects", enabled_only=1))
        self.assertNotIn("ref1_ext_child", self.cmd.get_names("objects", enabled_only=1))

        # Restoring keeps originally-disabled ref1 disabled AND re-enables originally-enabled child
        reconciler.restore_all(self.cmd)
        self.assertNotIn("ref1", self.cmd.get_names("objects", enabled_only=1))
        self.assertIn("ref1_ext_child", self.cmd.get_names("objects", enabled_only=1))

    def test_direct_cli_execute_and_undo_and_loaded_molecules_exclusion(self):
        self.cmd.read_pdbstr(_TWO_CHAIN_PDB, "complex")
        self.cmd.hide("everything", "complex")
        self.cmd.show("lines", "complex")
        self.cmd.color("magenta", "complex")
        before = []
        self.cmd.iterate("complex", "before.append((index, reps, color))", space={"before": before})

        presets.execute_review_command("pp_view interface, complex", self.cmd)
        undone = presets.undo_review_view(self.cmd, "complex")
        after = []
        self.cmd.iterate("complex", "after.append((index, reps, color))", space={"after": after})
        self.assertTrue(undone)
        self.assertEqual(before, after)

        # Reconciler-tracked derived molecule is excluded from loaded_molecules()
        scene = SceneRegistry()
        scene.register(SceneObject("complex", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reconciler = SceneReconciler(scene)
        self.cmd.pseudoatom("complex_membrane_surface01", pos=[0.0, 0.0, 0.0])
        reconciler.track_derived(self.cmd, "complex", ["complex_membrane_surface01"])
        self.assertEqual(presets.loaded_molecules(self.cmd), ["complex"])


if __name__ == "__main__":
    unittest.main()
