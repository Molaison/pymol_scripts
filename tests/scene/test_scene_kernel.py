"""Unit tests for the Layer 0 scene kernel (roles, registry, pipeline contracts)."""

from __future__ import annotations

import unittest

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
    TargetScope,
    ViewSpec,
    effective_base_view,
)


class FakePyMOLCmd:
    """Minimal offline PyMOL cmd double for testing SceneRegistry cascades."""

    def __init__(self, names=()):
        self.objects = {name: {"enabled": True, "transforms": []} for name in names}
        self.view = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
        self.events = []

    def get_names(self, selection="all"):
        return list(self.objects.keys())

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
        self.assertEqual(ref.view_policy, ReferenceViewPolicy.INHERIT_PRIMARY)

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

    def test_apply_transform_cascades_to_derived(self):
        api = FakePyMOLCmd(["cand_1", "cand_1_cavity", "cand_1_cavity_label", "ref_1"])
        matrix = [1.0, 0.0, 0.0, 5.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
        moved = self.registry.apply_transform(api, "cand_1", matrix)
        self.assertEqual(moved, ("cand_1", "cand_1_cavity", "cand_1_cavity_label"))
        self.assertEqual(api.objects["cand_1"]["transforms"], [matrix])
        self.assertEqual(api.objects["cand_1_cavity"]["transforms"], [matrix])
        self.assertEqual(api.objects["cand_1_cavity_label"]["transforms"], [matrix])
        self.assertEqual(api.objects["ref_1"]["transforms"], [])

    def test_delete_cascades_children_before_parent(self):
        api = FakePyMOLCmd(["cand_1", "cand_1_cavity", "cand_1_cavity_label", "ref_1"])
        deleted = self.registry.delete(api, "cand_1")
        self.assertEqual(deleted, ("cand_1_cavity_label", "cand_1_cavity", "cand_1"))
        self.assertNotIn("cand_1", api.objects)
        self.assertNotIn("cand_1_cavity", api.objects)
        self.assertNotIn("cand_1_cavity_label", api.objects)
        self.assertNotIn("cand_1", self.registry)
        self.assertNotIn("cand_1_cavity", self.registry)
        self.assertIn("ref_1", self.registry)

    def test_external_object_is_protected_from_mutation_and_delete(self):
        api = FakePyMOLCmd(["user_obj"])
        with self.assertRaises(ExternalObjectError):
            self.registry.delete(api, "user_obj")
        with self.assertRaises(ExternalObjectError):
            self.registry.set_enabled(api, "user_obj", False)
        with self.assertRaises(ExternalObjectError):
            self.registry.apply_transform(api, "user_obj", [0.0] * 16)
        self.assertIn("user_obj", api.objects)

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

    def test_effective_base_view_matrix_across_roles_and_policies(self):
        primary_obj = SceneObject("cand", SceneRole.PRIMARY)
        primary_state = ObjectPresentationState(base_view_id="interface")
        self.assertEqual(
            effective_base_view(primary_obj, primary_state, primary_state, self.views),
            "interface",
        )

        # REFERENCE + INHERIT_PRIMARY + supports_reference=True -> inherits primary view
        ref_inherit = SceneObject(
            "ref_a", SceneRole.REFERENCE, view_policy=ReferenceViewPolicy.INHERIT_PRIMARY
        )
        self.assertEqual(
            effective_base_view(
                ref_inherit,
                ObjectPresentationState(base_view_id="overview"),
                primary_state,
                self.views,
            ),
            "interface",
        )

        # REFERENCE + INHERIT_PRIMARY + supports_reference=False -> None (graceful skip)
        bundle_primary = ObjectPresentationState(base_view_id="bundle_only")
        self.assertIsNone(
            effective_base_view(
                ref_inherit,
                ObjectPresentationState(base_view_id="overview"),
                bundle_primary,
                self.views,
            )
        )

        # REFERENCE + KEEP_OWN -> keeps its own base view regardless of primary
        ref_own = SceneObject(
            "ref_b", SceneRole.REFERENCE, view_policy=ReferenceViewPolicy.KEEP_OWN
        )
        self.assertEqual(
            effective_base_view(
                ref_own,
                ObjectPresentationState(base_view_id="overview"),
                primary_state,
                self.views,
            ),
            "overview",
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

    def test_camera_guard_restores_view_for_never_policy_even_on_error(self):
        api = FakePyMOLCmd()
        initial = api.get_view()
        mutated = (0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0)

        with CameraGuard(api, CameraPolicy.NEVER):
            api.view = mutated
        self.assertEqual(api.get_view(), initial)

        with self.assertRaises(RuntimeError):
            with CameraGuard(api, CameraPolicy.NEVER):
                api.view = mutated
                raise RuntimeError("boom")
        self.assertEqual(api.get_view(), initial)

        # ALLOW leaves camera changes untouched
        with CameraGuard(api, CameraPolicy.ALLOW):
            api.view = mutated
        self.assertEqual(api.get_view(), mutated)

    def test_overlay_spec_defaults_to_primary_only(self):
        spec = OverlaySpec("antibody_cdrs", "Antibody CDRs")
        self.assertEqual(spec.applies_to_roles, frozenset({SceneRole.PRIMARY}))


if __name__ == "__main__":
    unittest.main()
