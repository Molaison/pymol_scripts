"""Unit and real-PyMOL tests for the Layer 0 scene kernel."""

from __future__ import annotations

import math
import unittest

try:
    import pymol2
except Exception:
    pymol2 = None

from pymolplugins.scene import (
    CameraGuard,
    CameraPolicy,
    CyclicOwnershipError,
    ExternalObjectError,
    ObjectPresentationState,
    OverlaySpec,
    ReferenceViewPolicy,
    SceneError,
    SceneObject,
    SceneRegistry,
    SceneRole,
    Stage,
    StaleObjectError,
    TargetScope,
    UnregisteredObjectError,
    ViewSpec,
    effective_base_view,
    molecule_identity,
    reset_molecule_identity,
)


_TWO_ATOM_PDB = (
    "ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00 20.00           C\n"
    "ATOM      2  CA  GLY A   2       3.800   0.000   0.000  1.00 20.00           C\n"
    "END\n"
)


class FakePyMOLCmd:
    """Minimal offline PyMOL cmd double for testing SceneRegistry cascades."""

    def __init__(self, names=(), types=None):
        types = types or {}
        self.objects = {
            name: {
                "type": types.get(name, "object:molecule"),
                "enabled": True,
                "transforms": [],
                "ttt": None,
                "properties": {},
            }
            for name in names
        }
        self.groups = {}
        self.view = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
        self.events = []

    def get_names(self, selection="all"):
        return list(self.objects.keys())

    def get_type(self, name):
        return self.objects[name]["type"]

    def get_property(self, key, name):
        return self.objects[name]["properties"].get(key)

    def set_property(self, key, value, name):
        self.objects[name]["properties"][key] = value

    def group_members(self, name):
        return list(self.groups.get(name, ()))

    def enable(self, name):
        self.objects[name]["enabled"] = True
        self.events.append(("enable", name))

    def disable(self, name):
        self.objects[name]["enabled"] = False
        self.events.append(("disable", name))

    def delete(self, name):
        del self.objects[name]
        self.events.append(("delete", name))

    def transform_object(self, name, matrix, state=0, homogenous=1):
        self.objects[name]["transforms"].append(list(matrix))
        self.events.append(("transform", name))

    def get_object_ttt(self, name, quiet=1):
        return self.objects[name]["ttt"]

    def set_object_ttt(self, name, matrix, quiet=1):
        self.objects[name]["ttt"] = list(matrix)
        self.events.append(("set_object_ttt", name))

    def get_view(self):
        return self.view

    def set_view(self, view, animate=0):
        self.view = view
        self.events.append(("set_view", animate))


class SceneRoleTests(unittest.TestCase):
    def test_role_defaults(self):
        primary = SceneObject("cand_1", SceneRole.PRIMARY, owner="annotator")
        self.assertEqual(primary.camera_policy, CameraPolicy.ALLOW)
        self.assertIsNone(primary.view_policy)

        ref = SceneObject("ref_1", SceneRole.REFERENCE, owner="annotator")
        self.assertEqual(ref.camera_policy, CameraPolicy.NEVER)
        # view_policy stays None when unset so effective_base_view can fall back to obj_state.reference_policy
        self.assertIsNone(ref.view_policy)

        ext = SceneObject("user_pdb", SceneRole.EXTERNAL)
        self.assertEqual(ext.camera_policy, CameraPolicy.NEVER)
        self.assertIsNone(ext.view_policy)

    def test_derived_requires_parent(self):
        with self.assertRaises(ValueError):
            SceneObject("cavity_mesh", SceneRole.DERIVED)

    def test_external_rejects_camera_allow(self):
        with self.assertRaises(ValueError):
            SceneObject(
                "user_pdb",
                SceneRole.EXTERNAL,
                camera_policy=CameraPolicy.ALLOW,
            )

    def test_self_parent_rejected(self):
        with self.assertRaises(ValueError):
            SceneObject("loop", SceneRole.DERIVED, parent="loop")


class SceneRegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry = SceneRegistry()
        self.registry.register(SceneObject("cand_1", SceneRole.PRIMARY, owner="review"))
        self.registry.register(SceneObject("ref_1", SceneRole.REFERENCE, owner="review"))
        self.registry.register_derived("cand_1_cavity", parent="cand_1", tags=("cavity",))
        self.registry.register_derived(
            "cand_1_cavity_label", parent="cand_1_cavity", tags=("label",)
        )
        self.registry.register_derived("ref_1_plip", parent="ref_1", tags=("plip",))
        self.registry.register(SceneObject("user_obj", SceneRole.EXTERNAL))

    def test_cycle_detection(self):
        self.registry.register(SceneObject("a", SceneRole.OVERLAY, parent="b"))
        with self.assertRaises(CyclicOwnershipError):
            self.registry.register(SceneObject("b", SceneRole.OVERLAY, parent="a"))

    def test_register_derived_rejects_unregistered_or_external_parent(self):
        with self.assertRaises(UnregisteredObjectError):
            self.registry.register_derived("orphan", parent="missing_parent")
        with self.assertRaises(ExternalObjectError):
            self.registry.register_derived("bad_child", parent="user_obj")

    def test_children_of_recursive_and_direct(self):
        direct = [obj.name for obj in self.registry.children_of("cand_1", recursive=False)]
        recursive = [obj.name for obj in self.registry.children_of("cand_1", recursive=True)]
        self.assertEqual(direct, ["cand_1_cavity"])
        self.assertEqual(recursive, ["cand_1_cavity", "cand_1_cavity_label"])

    def test_target_scope_resolution(self):
        scope = TargetScope.for_roles(SceneRole.PRIMARY, owner="review", include_derived=True)
        names = [obj.name for obj in self.registry.resolve_scope(scope)]
        self.assertEqual(names, ["cand_1", "cand_1_cavity", "cand_1_cavity_label"])

        ref_only = TargetScope.for_roles(SceneRole.REFERENCE, owner="review")
        self.assertEqual([obj.name for obj in self.registry.resolve_scope(ref_only)], ["ref_1"])

    def test_set_enabled_cascades_to_derived(self):
        api = FakePyMOLCmd(
            ["cand_1", "cand_1_cavity", "cand_1_cavity_label", "ref_1", "user_obj"]
        )
        toggled = self.registry.set_enabled(api, "cand_1", False)
        self.assertEqual(toggled, ("cand_1", "cand_1_cavity", "cand_1_cavity_label"))
        self.assertFalse(api.objects["cand_1"]["enabled"])
        self.assertFalse(api.objects["cand_1_cavity"]["enabled"])
        self.assertFalse(api.objects["cand_1_cavity_label"]["enabled"])
        self.assertTrue(api.objects["ref_1"]["enabled"])
        self.assertTrue(api.objects["user_obj"]["enabled"])

    def test_apply_transform_cascades_to_derived_and_uses_ttt_for_cgo(self):
        api = FakePyMOLCmd(
            ["cand_1", "cand_1_cavity", "cand_1_cavity_label", "ref_1"],
            types={"cand_1_cavity": "object:cgo"},
        )
        matrix = [1.0, 0.0, 0.0, 5.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
        moved = self.registry.apply_transform(api, "cand_1", matrix)
        self.assertEqual(moved, ("cand_1", "cand_1_cavity", "cand_1_cavity_label"))
        self.assertEqual(api.objects["cand_1"]["transforms"], [matrix])
        # CGO must use set_object_ttt, never transform_object
        self.assertEqual(api.objects["cand_1_cavity"]["transforms"], [])
        self.assertIsNotNone(api.objects["cand_1_cavity"]["ttt"])
        self.assertAlmostEqual(api.objects["cand_1_cavity"]["ttt"][3], 5.0)
        self.assertEqual(api.objects["cand_1_cavity_label"]["transforms"], [matrix])
        self.assertEqual(api.objects["ref_1"]["transforms"], [])

    def test_delete_cascades_only_derived_before_parent(self):
        self.registry.register(
            SceneObject("linked_overlay", SceneRole.OVERLAY, owner="review", parent="cand_1")
        )
        api = FakePyMOLCmd(
            ["cand_1", "cand_1_cavity", "cand_1_cavity_label", "linked_overlay", "ref_1"]
        )
        deleted = self.registry.delete(api, "cand_1")
        self.assertEqual(deleted, ("cand_1_cavity_label", "cand_1_cavity", "cand_1"))
        self.assertNotIn("cand_1", api.objects)
        self.assertNotIn("cand_1_cavity", api.objects)
        self.assertNotIn("cand_1_cavity_label", api.objects)
        # Non-DERIVED child must NOT be deleted by cascade
        self.assertIn("linked_overlay", api.objects)
        self.assertIn("linked_overlay", self.registry)
        self.assertIn("ref_1", self.registry)

    def test_external_and_unregistered_objects_are_protected(self):
        api = FakePyMOLCmd(["user_obj", "stranger"])
        with self.assertRaises(ExternalObjectError):
            self.registry.delete(api, "user_obj")
        with self.assertRaises(ExternalObjectError):
            self.registry.set_enabled(api, "user_obj", False)
        with self.assertRaises(ExternalObjectError):
            self.registry.apply_transform(api, "user_obj", [0.0] * 16)
        with self.assertRaises(UnregisteredObjectError):
            self.registry.delete(api, "stranger")
        with self.assertRaises(UnregisteredObjectError):
            self.registry.set_enabled(api, "stranger", False)
        with self.assertRaises(UnregisteredObjectError):
            self.registry.apply_transform(api, "stranger", [0.0] * 16)
        self.assertIn("user_obj", api.objects)
        self.assertIn("stranger", api.objects)

    def test_native_group_delete_aborts_if_containing_external_or_unmanaged_leaf(self):
        api = FakePyMOLCmd(
            ["grp", "user_obj"],
            types={"grp": "object:group", "user_obj": "object:molecule"},
        )
        api.groups["grp"] = ["user_obj"]
        self.registry.register(SceneObject("grp", SceneRole.PRIMARY, owner="review"))
        with self.assertRaises(ExternalObjectError):
            self.registry.delete(api, "grp")
        self.assertIn("grp", api.objects)
        self.assertIn("user_obj", api.objects)

    def test_stale_replaced_molecule_rejected_on_mutation(self):
        api = FakePyMOLCmd(["live_mol"])
        reg = SceneRegistry()
        reg.register(SceneObject("live_mol", SceneRole.PRIMARY, owner="review"), api=api)
        # Simulate user deleting & reloading a different molecule under the same name
        api.objects["live_mol"]["properties"].clear()
        with self.assertRaises(StaleObjectError):
            reg.set_enabled(api, "live_mol", False)
        with self.assertRaises(StaleObjectError):
            reg.delete(api, "live_mol")

    def test_molecule_identity_requires_molecule_type_and_supports_reset(self):
        api = FakePyMOLCmd(["mol", "mesh"], types={"mesh": "object:cgo"})
        self.assertIsNone(molecule_identity(api, "mesh", create=True))
        token1 = molecule_identity(api, "mol", create=True)
        self.assertIsNotNone(token1)
        token2 = reset_molecule_identity(api, "mol")
        self.assertIsNotNone(token2)
        self.assertNotEqual(token1, token2)
        self.assertEqual(molecule_identity(api, "mol", create=False), token2)

    def test_prune_missing_cleans_orphaned_derived(self):
        api = FakePyMOLCmd(["cand_1_cavity", "cand_1_cavity_label", "ref_1", "ref_1_plip", "user_obj"])
        pruned = self.registry.prune_missing(api, delete_orphaned_derived=True)
        self.assertEqual(set(pruned), {"cand_1", "cand_1_cavity", "cand_1_cavity_label"})
        self.assertNotIn("cand_1_cavity", api.objects)
        self.assertNotIn("cand_1_cavity_label", api.objects)
        self.assertIn("ref_1", self.registry)
        self.assertIn("ref_1_plip", self.registry)

    def test_set_reference_policy_only_allowed_for_reference(self):
        updated = self.registry.set_reference_policy("ref_1", ReferenceViewPolicy.KEEP_OWN)
        self.assertEqual(updated.view_policy, ReferenceViewPolicy.KEEP_OWN)
        with self.assertRaises(SceneError):
            self.registry.set_reference_policy("cand_1", ReferenceViewPolicy.KEEP_OWN)


class PipelineContractTests(unittest.TestCase):
    def setUp(self):
        self.views = {
            "overview": ViewSpec("overview", "Overview", supports_reference=True),
            "interface": ViewSpec(
                "interface",
                "Interface",
                supports_reference=True,
                preserve_heteroatom_colors=True,
            ),
            "bundle_only": ViewSpec(
                "bundle_only",
                "Bundle",
                supports_reference=False,
            ),
        }

    def test_stage_ordering_is_monotonic(self):
        self.assertEqual(
            [Stage.POSE, Stage.BASE_VIEW, Stage.OVERLAY, Stage.FINISH],
            [0, 1, 2, 3],
        )

    def test_effective_base_view_matrix_and_state_policy_fallback(self):
        primary_obj = SceneObject("cand", SceneRole.PRIMARY)
        primary_state = ObjectPresentationState(base_view_id="interface")
        self.assertEqual(
            effective_base_view(primary_obj, primary_state, primary_state, self.views),
            "interface",
        )

        # REFERENCE with view_policy=None falls back to obj_state.reference_policy
        ref_unset = SceneObject("ref_unset", SceneRole.REFERENCE)
        self.assertIsNone(ref_unset.view_policy)
        self.assertEqual(
            effective_base_view(
                ref_unset,
                ObjectPresentationState(
                    base_view_id="overview",
                    reference_policy=ReferenceViewPolicy.KEEP_OWN,
                ),
                primary_state,
                self.views,
            ),
            "overview",
        )
        self.assertEqual(
            effective_base_view(
                ref_unset,
                ObjectPresentationState(
                    base_view_id="overview",
                    reference_policy=ReferenceViewPolicy.INHERIT_PRIMARY,
                ),
                primary_state,
                self.views,
            ),
            "interface",
        )

        # REFERENCE + INHERIT_PRIMARY + supports_reference=False -> None
        ref_inherit = SceneObject(
            "ref_a", SceneRole.REFERENCE, view_policy=ReferenceViewPolicy.INHERIT_PRIMARY
        )
        bundle_primary = ObjectPresentationState(base_view_id="bundle_only")
        self.assertIsNone(
            effective_base_view(
                ref_inherit,
                ObjectPresentationState(base_view_id="overview"),
                bundle_primary,
                self.views,
            )
        )

        # REFERENCE + HIDDEN -> None
        ref_hidden = SceneObject(
            "ref_c", SceneRole.REFERENCE, view_policy=ReferenceViewPolicy.HIDDEN
        )
        self.assertIsNone(
            effective_base_view(
                ref_hidden,
                ObjectPresentationState(base_view_id="overview"),
                primary_state,
                self.views,
            )
        )

        # EXTERNAL -> always None
        ext = SceneObject("user_pdb", SceneRole.EXTERNAL)
        self.assertIsNone(
            effective_base_view(
                ext,
                ObjectPresentationState(base_view_id="overview"),
                primary_state,
                self.views,
            )
        )

    def test_camera_guard_reentrant_stack_and_error_recovery(self):
        api = FakePyMOLCmd()
        initial = api.get_view()
        mid = (0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
        inner = (0.0, 0.0, 1.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0)

        guard = CameraGuard(api, CameraPolicy.NEVER)
        with guard:
            api.view = mid
            with guard:
                api.view = inner
            self.assertEqual(api.get_view(), mid)
        self.assertEqual(api.get_view(), initial)

        with self.assertRaises(RuntimeError):
            with CameraGuard(api, CameraPolicy.NEVER):
                api.view = mid
                raise RuntimeError("boom")
        self.assertEqual(api.get_view(), initial)

        with CameraGuard(api, CameraPolicy.ALLOW):
            api.view = mid
        self.assertEqual(api.get_view(), mid)

    def test_overlay_spec_defaults_to_primary_only(self):
        spec = OverlaySpec("antibody_cdrs", "Antibody CDRs")
        self.assertEqual(spec.applies_to_roles, frozenset({SceneRole.PRIMARY}))


@unittest.skipUnless(pymol2 is not None, "requires real PyMOL runtime")
class RealPyMOLSceneKernelTests(unittest.TestCase):
    def setUp(self):
        self.pm = pymol2.PyMOL()
        self.pm.start()
        self.cmd = self.pm.cmd

    def tearDown(self):
        self.pm.stop()

    def test_cgo_transform_composes_object_ttt_in_real_pymol(self):
        from pymol.cgo import SPHERE

        self.cmd.read_pdbstr(_TWO_ATOM_PDB, "mol1")
        self.cmd.load_cgo([SPHERE, 0.0, 0.0, 0.0, 1.0], "cgo1", zoom=0)

        reg = SceneRegistry()
        reg.register(SceneObject("mol1", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reg.register_derived("cgo1", parent="mol1", api=self.cmd)

        tx = [
            1.0, 0.0, 0.0, 5.0,
            0.0, 1.0, 0.0, 2.0,
            0.0, 0.0, 1.0, -3.0,
            0.0, 0.0, 0.0, 1.0,
        ]
        reg.apply_transform(self.cmd, "mol1", tx)
        ttt1 = self.cmd.get_object_ttt("cgo1")
        self.assertIsNotNone(ttt1)
        self.assertAlmostEqual(ttt1[3], 5.0, places=4)
        self.assertAlmostEqual(ttt1[7], 2.0, places=4)
        self.assertAlmostEqual(ttt1[11], -3.0, places=4)

        # Second transform must compose rather than overwrite
        reg.apply_transform(self.cmd, "mol1", tx)
        ttt2 = self.cmd.get_object_ttt("cgo1")
        self.assertAlmostEqual(ttt2[3], 10.0, places=4)
        self.assertAlmostEqual(ttt2[7], 4.0, places=4)
        self.assertAlmostEqual(ttt2[11], -6.0, places=4)

        # Molecule coordinates also translated by +10, +4, -6
        coords = self.cmd.get_coords("mol1 and index 1", 1)
        self.assertAlmostEqual(float(coords[0][0]), 10.0, places=4)
        self.assertAlmostEqual(float(coords[0][1]), 4.0, places=4)
        self.assertAlmostEqual(float(coords[0][2]), -6.0, places=4)

    def test_native_group_delete_protects_external_leaf_in_real_pymol(self):
        self.cmd.read_pdbstr(_TWO_ATOM_PDB, "managed_mol")
        self.cmd.read_pdbstr(_TWO_ATOM_PDB, "user_ext")
        self.cmd.group("mixed_grp", "managed_mol user_ext")

        reg = SceneRegistry()
        reg.register(SceneObject("mixed_grp", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reg.register(SceneObject("user_ext", SceneRole.EXTERNAL), api=self.cmd)

        with self.assertRaises(ExternalObjectError):
            reg.delete(self.cmd, "mixed_grp")
        self.assertIn("user_ext", self.cmd.get_names("objects"))
        self.assertIn("mixed_grp", self.cmd.get_names("objects"))

    def test_stale_same_name_molecule_and_non_molecule_identity_in_real_pymol(self):
        from pymol.cgo import SPHERE

        self.cmd.read_pdbstr(_TWO_ATOM_PDB, "cand")
        self.cmd.load_cgo([SPHERE, 0.0, 0.0, 0.0, 1.0], "marker", zoom=0)
        self.assertIsNone(molecule_identity(self.cmd, "marker", create=True))

        reg = SceneRegistry()
        reg.register(SceneObject("cand", SceneRole.PRIMARY, owner="test"), api=self.cmd)

        # Replace cand with a fresh molecule under the same name
        self.cmd.delete("cand")
        self.cmd.read_pdbstr(_TWO_ATOM_PDB, "cand")
        with self.assertRaises(StaleObjectError):
            reg.set_enabled(self.cmd, "cand", False)
        with self.assertRaises(StaleObjectError):
            reg.delete(self.cmd, "cand")
        self.assertIn("cand", self.cmd.get_names("objects"))

    def test_molecule_replaced_by_cgo_is_stale_and_protected(self):
        from pymol.cgo import SPHERE

        self.cmd.read_pdbstr(_TWO_ATOM_PDB, "cand")
        reg = SceneRegistry()
        reg.register(SceneObject("cand", SceneRole.PRIMARY, owner="test"), api=self.cmd)

        self.cmd.delete("cand")
        self.cmd.load_cgo([SPHERE, 99.0, 2.0, 3.0, 1.0], "cand", zoom=0)

        with self.assertRaises(StaleObjectError):
            reg.verify_mutable(self.cmd, "cand")
        with self.assertRaises(StaleObjectError):
            reg.delete(self.cmd, "cand")
        self.assertIn("cand", self.cmd.get_names("objects"))

    def test_prune_missing_does_not_delete_stale_derived_via_group_and_is_globally_atomic(self):
        self.cmd.read_pdbstr(_TWO_ATOM_PDB, "parent")
        self.cmd.read_pdbstr(_TWO_ATOM_PDB, "child")
        self.cmd.group("derived_group", "child")

        reg = SceneRegistry()
        reg.register(SceneObject("parent", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reg.register_derived("derived_group", "parent", api=self.cmd)
        reg.register_derived("child", "derived_group", api=self.cmd)

        # Delete parent and replace child with a brand-new molecule under the same name
        self.cmd.delete("parent")
        self.cmd.delete("child")
        self.cmd.pseudoatom("child", pos=[99.0, 2.0, 3.0])
        self.cmd.group("derived_group", "child")

        with self.assertRaises(StaleObjectError):
            reg.prune_missing(self.cmd, delete_orphaned_derived=True)
        self.assertIn("child", self.cmd.get_names("objects"))
        self.assertIn("derived_group", self.cmd.get_names("objects"))

        # Multi-root global atomicity: neither ok nor bad_grp should be deleted if bad_grp fails guard
        self.cmd.reinitialize()
        self.cmd.read_pdbstr(_TWO_ATOM_PDB, "p1")
        self.cmd.read_pdbstr(_TWO_ATOM_PDB, "ok")
        self.cmd.read_pdbstr(_TWO_ATOM_PDB, "p2")
        self.cmd.read_pdbstr(_TWO_ATOM_PDB, "user_ext")
        self.cmd.group("bad_grp", "user_ext")

        reg2 = SceneRegistry()
        reg2.register(SceneObject("p1", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reg2.register_derived("ok", "p1", api=self.cmd)
        reg2.register(SceneObject("p2", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reg2.register_derived("bad_grp", "p2", api=self.cmd)
        reg2.register(SceneObject("user_ext", SceneRole.EXTERNAL), api=self.cmd)

        self.cmd.delete("p1")
        self.cmd.delete("p2")
        with self.assertRaises(ExternalObjectError):
            reg2.prune_missing(self.cmd, delete_orphaned_derived=True)
        self.assertIn("ok", self.cmd.get_names("objects"))
        self.assertIn("p1", reg2)

    def test_nested_external_subgroup_blocks_delete_and_group_transform_moves_once(self):
        self.cmd.group("inner")
        self.cmd.group("outer", "inner")
        reg = SceneRegistry()
        reg.register(SceneObject("outer", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reg.register(SceneObject("inner", SceneRole.EXTERNAL), api=self.cmd)

        with self.assertRaises(ExternalObjectError):
            reg.delete(self.cmd, "outer")
        self.assertIn("inner", self.cmd.get_names("objects"))
        self.assertIn("outer", self.cmd.get_names("objects"))

        # Group transform moves DERIVED member exactly once and rejects EXTERNAL member
        self.cmd.reinitialize()
        self.cmd.pseudoatom("cand", pos=[1.0, 2.0, 3.0])
        self.cmd.group("grp", "cand")
        reg2 = SceneRegistry()
        reg2.register(SceneObject("grp", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        reg2.register_derived("cand", "grp", api=self.cmd)
        tx = [1.0, 0.0, 0.0, 5.0, 0.0, 1.0, 0.0, 2.0, 0.0, 0.0, 1.0, -3.0, 0.0, 0.0, 0.0, 1.0]
        reg2.apply_transform(self.cmd, "grp", tx)
        coords = self.cmd.get_coords("cand", 1)
        self.assertAlmostEqual(float(coords[0][0]), 6.0, places=4)
        self.assertAlmostEqual(float(coords[0][1]), 4.0, places=4)
        self.assertAlmostEqual(float(coords[0][2]), 0.0, places=4)

        # Non-rigid matrix rejected before mutating molecule in mixed molecule/CGO tree
        from pymol.cgo import SPHERE
        from pymolplugins.core.math3d import GeometryError

        self.cmd.load_cgo([SPHERE, 1.0, 2.0, 3.0, 1.0], "cgo_marker", zoom=0)
        reg2.register_derived("cgo_marker", "cand", api=self.cmd)
        scale2 = [2.0, 0.0, 0.0, 0.0, 0.0, 2.0, 0.0, 0.0, 0.0, 0.0, 2.0, 0.0, 0.0, 0.0, 0.0, 1.0]
        with self.assertRaises(GeometryError):
            reg2.apply_transform(self.cmd, "cand", scale2)
        coords_after = self.cmd.get_coords("cand", 1)
        self.assertAlmostEqual(float(coords_after[0][0]), 6.0, places=4)


if __name__ == "__main__":
    unittest.main()
