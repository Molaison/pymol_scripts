"""Unit and real-PyMOL tests for Phase 3 Stage 0 POSE alignment & Stage 2 overlay unification."""

from __future__ import annotations

import math
from types import MethodType, SimpleNamespace
import unittest
from unittest import mock

import numpy as np

from pymolplugins.alignment import (
    AlignmentMethod,
    AlignmentResult,
    AlignmentSpec,
    ComparisonAlignmentSpec,
    ComparisonOverlay,
    ReversiblePoseSession,
    apply_alignment,
    bake_object_pose,
    fit_row_vectors,
    ligand_anchor_pairs,
    ligand_atom_coordinates,
    preserve_alignment_selections,
    style_comparison_overlay,
)
from pymolplugins.core.math3d import (
    GeometryError,
    compose_rigid,
    homogeneous_to_ttt,
    ttt_to_homogeneous,
)
from pymolplugins.presentation import (
    SceneReconciler,
    register_builtin_view_handlers,
)
from pymolplugins.scene import (
    CameraPolicy,
    ExternalObjectError,
    ObjectPresentationState,
    ReferenceViewPolicy,
    SceneObject,
    SceneRegistry,
    SceneRole,
    UnregisteredObjectError,
    molecule_identity,
)

try:
    import pymol2
except ImportError:
    pymol2 = None


def _build_helix_pdb(name: str = "A", *, offset=(0.0, 0.0, 0.0), rot_deg: float = 0.0) -> str:
    """Create a deterministic 12-residue poly-ALA/GLY peptide PDB with non-collinear CAs."""
    rad = math.radians(rot_deg)
    c, s = math.cos(rad), math.sin(rad)
    ox, oy, oz = offset
    resnames = ["ALA", "GLY", "VAL", "LEU", "SER", "THR", "ASP", "GLU", "LYS", "ARG", "PHE", "TYR"]
    lines = []
    serial = 1
    for i, resn in enumerate(resnames, 1):
        theta = i * 1.75
        x0 = 2.3 * math.cos(theta)
        y0 = 2.3 * math.sin(theta)
        z0 = 1.5 * i
        # Rotate around Z then translate
        x = c * x0 - s * y0 + ox
        y = s * x0 + c * y0 + oy
        z = z0 + oz
        lines.append(
            f"ATOM  {serial:5d}  CA  {resn} {name}{i:4d}    {x:8.3f}{y:8.3f}{z:8.3f}  1.00 20.00           C  "
        )
        serial += 1
        # Add N and C backbone atoms so PyMOL builds proper polymer/cartoon
        lines.append(
            f"ATOM  {serial:5d}  N   {resn} {name}{i:4d}    {x - 0.8:8.3f}{y - 0.5:8.3f}{z - 0.4:8.3f}  1.00 20.00           N  "
        )
        serial += 1
        lines.append(
            f"ATOM  {serial:5d}  C   {resn} {name}{i:4d}    {x + 0.8:8.3f}{y + 0.5:8.3f}{z + 0.4:8.3f}  1.00 20.00           C  "
        )
        serial += 1
    lines.append("END")
    return "\n".join(lines) + "\n"


def _build_ligand_pdb(offset=(0.0, 0.0, 0.0), rot_deg: float = 0.0) -> str:
    """Create a deterministic 5-atom non-collinear ligand residue."""
    rad = math.radians(rot_deg)
    c, s = math.cos(rad), math.sin(rad)
    ox, oy, oz = offset
    atoms = [
        ("C1", "C", (0.0, 0.0, 0.0)),
        ("C2", "C", (1.5, 0.0, 0.0)),
        ("N1", "N", (0.5, 1.4, 0.2)),
        ("O1", "O", (-0.4, 0.8, 1.3)),
        ("C3", "C", (1.8, 1.1, -0.7)),
    ]
    lines = []
    for idx, (aname, elem, (x0, y0, z0)) in enumerate(atoms, 1):
        x = c * x0 - s * y0 + ox
        y = s * x0 + c * y0 + oy
        z = z0 + oz
        lines.append(
            f"HETATM{idx:5d}  {aname:<3s} LIG L   1    {x:8.3f}{y:8.3f}{z:8.3f}  1.00 20.00          {elem:>2s}  "
        )
    lines.append("END")
    return "\n".join(lines) + "\n"


class PureAlignmentContractTests(unittest.TestCase):
    def test_alignment_result_summary_format(self):
        spec = AlignmentSpec(mobile="mob", target="ref", method=AlignmentMethod.KABSCH_PROTEIN.value)
        res = AlignmentResult(
            spec=spec,
            matrix=(1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0),
            rmsd_after=0.1234,
            rmsd_before=4.5,
            matched_atoms=12,
            moved_objects=("mob",),
            unit="Cα",
        )
        self.assertEqual(res.summary(), "12 Cα · RMSD 0.123 Å")

    def test_fit_row_vectors_exact_proper_rotation_and_delegation(self):
        from pymolplugins.annotation.pocket_variants import fit_backbones
        from pymolplugins.collections import core as collections_core

        rng = np.random.default_rng(42)
        ref = rng.normal(size=(25, 3)) * [6.0, 3.0, 1.5]
        q, _ = np.linalg.qr(rng.normal(size=(3, 3)))
        if np.linalg.det(q) < 0:
            q[:, 0] *= -1
        shift_true = np.array([15.0, -22.5, 7.25])
        mob = ref @ q + shift_true

        rot, shift = fit_row_vectors(mob, ref)
        self.assertAlmostEqual(float(np.linalg.det(rot)), 1.0, places=10)
        np.testing.assert_allclose(mob @ rot + shift, ref, atol=1e-10)

        # collections.core.rigid_fit delegates to the same Layer 1 kernel
        c_rot, c_shift = collections_core.rigid_fit(mob, ref)
        np.testing.assert_allclose(c_rot, rot, atol=1e-12)
        np.testing.assert_allclose(c_shift, shift, atol=1e-12)

        # annotation.pocket_variants.fit_backbones delegates to the same kernel
        mob_map = {f"A:{i}": SimpleNamespace(anchor=mob[i]) for i in range(10)}
        ref_map = {f"A:{i}": SimpleNamespace(anchor=ref[i]) for i in range(10)}
        p_rot, p_shift = fit_backbones(mob_map, ref_map)
        np.testing.assert_allclose(mob[:10] @ p_rot + p_shift, ref[:10], atol=1e-10)

        # Degenerate collinear points raise cleanly
        collinear = [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 0.0, 0.0]]
        with self.assertRaises(GeometryError):
            fit_row_vectors(collinear, collinear)
        col_map = {f"A:{i}": SimpleNamespace(anchor=collinear[i]) for i in range(3)}
        with self.assertRaises(ValueError):
            fit_backbones(col_map, col_map)

    def test_ligand_anchor_pairs_validation_and_deterministic_order(self):
        def _atom(name, elem, resi="1"):
            return SimpleNamespace(segi="", chain="L", resi=resi, resn="LIG", name=name, symbol=elem)

        mob = [
            (_atom("O1", "O"), (0.0, 0.0, 1.0)),
            (_atom("C1", "C"), (1.0, 0.0, 0.0)),
            (_atom("N1", "N"), (0.0, 1.0, 0.0)),
            (_atom("DUP", "C"), (2.0, 2.0, 2.0)),
            (_atom("DUP", "C"), (3.0, 3.0, 3.0)),
        ]
        ref = [
            (_atom("N1", "N"), (0.0, 2.0, 0.0)),
            (_atom("C1", "C"), (2.0, 0.0, 0.0)),
            (_atom("O1", "O"), (0.0, 0.0, 2.0)),
        ]
        mapped = ligand_atom_coordinates(mob)
        self.assertNotIn(("DUP", "C"), mapped)
        pairs = ligand_anchor_pairs(mob, ref)
        # Sorted keys: (C1,C), (N1,N), (O1,O)
        self.assertEqual(pairs[0], ((1.0, 0.0, 0.0), (2.0, 0.0, 0.0)))
        self.assertEqual(pairs[1], ((0.0, 1.0, 0.0), (0.0, 2.0, 0.0)))
        self.assertEqual(pairs[2], ((0.0, 0.0, 1.0), (0.0, 0.0, 2.0)))

        with self.assertRaises(ValueError):
            ligand_atom_coordinates([(_atom("C1", "C", "1"), (0, 0, 0)), (_atom("C2", "C", "2"), (1, 0, 0))])

    def test_compatibility_reexports_preserved(self):
        from pymolplugins.annotation import comparison, reference_track

        self.assertIs(reference_track.ReversibleAlignment, ReversiblePoseSession)
        self.assertIs(reference_track.preserve_alignment_selections, preserve_alignment_selections)
        self.assertIs(reference_track.ligand_anchor_pairs, ligand_anchor_pairs)
        self.assertIs(comparison.Overlay, ComparisonOverlay)
        self.assertTrue(issubclass(comparison.ComparisonAlignment, ComparisonAlignmentSpec))

    def test_collections_collinear_and_pocket_ambiguous_rotation_contracts(self):
        from pymolplugins.annotation import pocket_variants, reference_track
        from pymolplugins.collections import core as collections_core

        # Collections rigid_fit supports collinear corresponding points (Audit C #2)
        col_mob = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 0.0, 0.0]])
        col_ref = np.array([[2.0, 3.0, 4.0], [2.0, 4.0, 4.0], [2.0, 5.0, 4.0]])
        rot, shift = collections_core.rigid_fit(col_mob, col_ref)
        self.assertAlmostEqual(float(np.linalg.det(rot)), 1.0, places=10)
        np.testing.assert_allclose(col_mob @ rot + shift, col_ref, atol=1e-10)

        # pocket_variants.fit_backbones rejects rank-1 cross-covariance (Audit C #3)
        x = 3.8 * np.array([[-1.0, -1.0, 0.0], [-1.0, 1.0, 0.0], [1.0, -1.0, 0.0], [1.0, 1.0, 0.0]])
        y = x[[0, 1, 3, 2]]
        mob_map = {f"A:{i}": SimpleNamespace(anchor=x[i]) for i in range(4)}
        ref_map = {f"A:{i}": SimpleNamespace(anchor=y[i]) for i in range(4)}
        with self.assertRaises(ValueError):
            pocket_variants.fit_backbones(mob_map, ref_map)

        # Legacy keyword/optional signatures preserved (Audit C #4)
        pts = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]
        fit = reference_track.fit_rigid_transform(
            mobile=pts, target=pts, weights=[1.0, 1.0, 1.0], degeneracy_tolerance=1e-8
        )
        self.assertAlmostEqual(fit.rmsd_after, 0.0, places=10)

        def _a(name, elem):
            return SimpleNamespace(segi="", chain="L", resi="1", resn="LIG", name=name, symbol=elem)

        sample = [(_a("C1", "C"), (0, 0, 0)), (_a("N1", "N"), (1, 0, 0)), (_a("O1", "O"), (0, 1, 0))]
        pairs = reference_track.ligand_anchor_pairs(rows=sample, refs=sample)
        self.assertEqual(len(pairs), 3)


@unittest.skipIf(pymol2 is None, "pymol2 is not available")
class RealPyMOLStage0PoseTests(unittest.TestCase):
    def setUp(self):
        self.pymol = pymol2.PyMOL()
        self.pymol.start()
        self.cmd = self.pymol.cmd

    def tearDown(self):
        self.pymol.stop()
        self.pymol = None

    def test_stage0_pose_cascades_to_derived_molecule_and_cgo_without_changing_visuals(self):
        from pymol.cgo import COLOR, SPHERE

        self.cmd.read_pdbstr(_build_helix_pdb(offset=(0.0, 0.0, 0.0), rot_deg=0.0), "ref")
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(14.0, -9.0, 5.0), rot_deg=65.0), "mob")
        self.cmd.read_pdbstr(_build_ligand_pdb(offset=(14.0, -9.0, 5.0), rot_deg=65.0), "mob_lig")
        self.cmd.load_cgo([COLOR, 1.0, 0.0, 0.0, SPHERE, 14.0, -9.0, 5.0, 1.0], "mob_cgo")

        # Give mob a distinct color to prove Stage 0 never touches colors
        self.cmd.color("cyan", "mob")
        colors_before = []
        self.cmd.iterate("mob", "colors_before.append(color)", space={"colors_before": colors_before})
        camera_before = tuple(self.cmd.get_view())

        scene = SceneRegistry()
        scene.register(SceneObject("ref", SceneRole.REFERENCE, owner="test"), api=self.cmd)
        scene.register(SceneObject("mob", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        scene.register_derived("mob_lig", parent="mob", api=self.cmd, owner="test")
        scene.register_derived("mob_cgo", parent="mob", api=self.cmd, owner="test")

        spec = AlignmentSpec(
            mobile="mob",
            target="ref",
            method=AlignmentMethod.KABSCH_PROTEIN.value,
            camera_policy=CameraPolicy.NEVER,
        )
        result = apply_alignment(self.cmd, spec, scene=scene)

        self.assertEqual(result.matched_atoms, 12)
        self.assertLess(result.rmsd_after, 1e-3)
        self.assertIn("mob", result.moved_objects)
        self.assertIn("mob_lig", result.moved_objects)
        self.assertIn("mob_cgo", result.moved_objects)

        # Verify mob actually aligned onto ref in PyMOL world coordinates
        ref_ca = self.cmd.get_coords("ref and name CA", 1)
        mob_ca = self.cmd.get_coords("mob and name CA", 1)
        np.testing.assert_allclose(mob_ca, ref_ca, atol=1e-2)

        # Verify CGO derived object moved via TTT matching the exact rigid matrix
        cgo_ttt = self.cmd.get_object_ttt("mob_cgo", quiet=1)
        self.assertIsNotNone(cgo_ttt)
        cgo_hom = ttt_to_homogeneous(cgo_ttt)
        np.testing.assert_allclose(cgo_hom, result.matrix, atol=1e-4)

        # Verify Stage 0 did NOT alter colors or camera
        colors_after = []
        self.cmd.iterate("mob", "colors_after.append(color)", space={"colors_after": colors_after})
        self.assertEqual(colors_before, colors_after)
        for before, after in zip(camera_before, self.cmd.get_view()):
            self.assertAlmostEqual(before, after, places=5)

    def test_stage0_ligand_alignment_and_external_object_atomic_protection(self):
        self.cmd.read_pdbstr(_build_ligand_pdb(offset=(0.0, 0.0, 0.0), rot_deg=0.0), "ref_lig")
        self.cmd.read_pdbstr(_build_ligand_pdb(offset=(8.0, 4.0, -3.0), rot_deg=45.0), "mob_lig")
        self.cmd.read_pdbstr(_build_ligand_pdb(offset=(1.0, 2.0, 3.0), rot_deg=0.0), "user_ext")

        scene = SceneRegistry()
        scene.register(SceneObject("ref_lig", SceneRole.REFERENCE, owner="test"), api=self.cmd)
        scene.register(SceneObject("mob_lig", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        scene.register(SceneObject("user_ext", SceneRole.EXTERNAL, owner="user"), api=self.cmd)

        mob_coords_before = self.cmd.get_coords("mob_lig", 1).copy()
        # Putting EXTERNAL second in move_targets must fail atomically before moving mob_lig
        bad_spec = AlignmentSpec(
            mobile="mob_lig",
            target="ref_lig",
            method=AlignmentMethod.KABSCH_LIGAND.value,
            mobile_selection="organic",
            target_selection="organic",
            move_targets=("mob_lig", "user_ext"),
        )
        with self.assertRaises(ExternalObjectError):
            apply_alignment(self.cmd, bad_spec, scene=scene)
        np.testing.assert_allclose(self.cmd.get_coords("mob_lig", 1), mob_coords_before, atol=1e-6)

        # Valid ligand alignment succeeds cleanly
        good_spec = AlignmentSpec(
            mobile="mob_lig",
            target="ref_lig",
            method=AlignmentMethod.KABSCH_LIGAND.value,
            mobile_selection="organic",
            target_selection="organic",
        )
        res = apply_alignment(self.cmd, good_spec, scene=scene)
        self.assertEqual(res.matched_atoms, 5)
        self.assertLess(res.rmsd_after, 1e-3)
        np.testing.assert_allclose(self.cmd.get_coords("mob_lig", 1), self.cmd.get_coords("ref_lig", 1), atol=1e-2)

    def test_reversible_pose_session_cascades_scene_derived_and_restores_cleanly(self):
        from pymol.cgo import COLOR, SPHERE

        self.cmd.read_pdbstr(_build_helix_pdb(offset=(0.0, 0.0, 0.0)), "cand")
        self.cmd.load_cgo([COLOR, 0.0, 1.0, 0.0, SPHERE, 0.0, 0.0, 0.0, 1.0], "cand_cavity")
        self.cmd.read_pdbstr(_build_ligand_pdb(offset=(1.0, 1.0, 1.0)), "user_ext")

        scene = SceneRegistry()
        scene.register(SceneObject("cand", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        scene.register_derived("cand_cavity", parent="cand", api=self.cmd, owner="test")
        scene.register(SceneObject("user_ext", SceneRole.EXTERNAL, owner="user"), api=self.cmd)

        orig_coords = self.cmd.get_coords("cand", 1).copy()
        delta = compose_rigid((1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0), (10.0, -5.0, 2.0))
        session = ReversiblePoseSession()
        session.owner = "cand"
        session.delta = delta
        moved = session.move_products(self.cmd, "cand", ("cand", "user_ext"), scene=scene)

        self.assertIn("cand", moved)
        self.assertIn("cand_cavity", moved)
        self.assertNotIn("user_ext", moved)
        self.assertAlmostEqual(self.cmd.get_object_ttt("cand_cavity", quiet=1)[3], 10.0, places=4)

        session.restore_transform(self.cmd)
        np.testing.assert_allclose(self.cmd.get_coords("cand", 1), orig_coords, atol=1e-5)
        self.assertAlmostEqual(self.cmd.get_object_ttt("cand_cavity", quiet=1)[3], 0.0, places=4)

    def test_comparison_alignment_spec_preserves_selections_and_camera(self):
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(0.0, 0.0, 0.0), rot_deg=0.0), "ref_cmp")
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(12.0, 6.0, -4.0), rot_deg=50.0), "mob_cmp")
        self.cmd.select("_align1", "ref_cmp and resi 1", enable=0, quiet=1)
        camera_before = tuple(self.cmd.get_view())

        overlay = ComparisonOverlay(label="mob_cmp", color="marine", name="mob_cmp")
        spec = ComparisonAlignmentSpec(
            reference="ref_cmp",
            method="align",
            mobile_filter="polymer.protein and name CA",
            target_filter="polymer.protein and name CA",
        )
        rmsd = spec.apply(overlay, api=self.cmd)
        self.assertLess(rmsd, 1e-2)
        self.assertNotEqual(overlay.name, "mob_cmp")
        self.assertIn(overlay.name, self.cmd.get_names("objects"))
        # User's pre-existing _align1 selection must be preserved
        self.assertIn("_align1", self.cmd.get_names("selections"))
        self.assertEqual(self.cmd.count_atoms("_align1"), self.cmd.count_atoms("ref_cmp and resi 1"))
        for before, after in zip(camera_before, self.cmd.get_view()):
            self.assertAlmostEqual(before, after, places=5)

    def test_stage2_apply_overlay_role_filtering_and_error_rollback(self):
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(0.0, 0.0, 0.0)), "prim")
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(5.0, 0.0, 0.0)), "ref")
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(10.0, 0.0, 0.0)), "ext")

        scene = SceneRegistry()
        reconciler = register_builtin_view_handlers(SceneReconciler(scene))
        scene.register(SceneObject("prim", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        scene.register(SceneObject("ref", SceneRole.REFERENCE, owner="test"), api=self.cmd)
        scene.register(SceneObject("ext", SceneRole.EXTERNAL, owner="user"), api=self.cmd)

        calls = []

        def _cdr_handler(api, obj, _view):
            calls.append(obj.name)
            api.pseudoatom(f"{obj.name}_cdr_mark", pos=[0, 0, 0], quiet=1)
            return ()

        reconciler.register_overlay_handler("antibody_cdrs", _cdr_handler)

        # Applies to PRIMARY and tracks newly created DERIVED marker
        out_p = reconciler.apply_overlay(self.cmd, "prim", "antibody_cdrs")
        self.assertEqual(out_p.applied_overlays, ("antibody_cdrs",))
        self.assertEqual(out_p.derived_objects, ("prim_cdr_mark",))
        self.assertEqual(calls, ["prim"])

        # Skipped cleanly on REFERENCE (applies_to_roles == {PRIMARY})
        out_r = reconciler.apply_overlay(self.cmd, "ref", "antibody_cdrs")
        self.assertEqual(out_r.applied_overlays, ())
        self.assertEqual(out_r.derived_objects, ())
        self.assertEqual(calls, ["prim"])

        # Refuses EXTERNAL
        with self.assertRaises(ExternalObjectError):
            reconciler.apply_overlay(self.cmd, "ext", "antibody_cdrs")

        # Error rollback removes newly created temp artifact
        def _failing_handler(api, obj, _view):
            api.pseudoatom("temp_fail_artifact", pos=[0, 0, 0], quiet=1)
            raise RuntimeError("boom")

        reconciler.register_overlay_handler("antibody_cdrs", _failing_handler)
        with self.assertRaises(RuntimeError):
            reconciler.apply_overlay(self.cmd, "prim", "antibody_cdrs")
        self.assertNotIn("temp_fail_artifact", self.cmd.get_names("objects"))
        # Earlier valid derived artifact remains intact
        self.assertIn("prim_cdr_mark", self.cmd.get_names("objects"))

    def test_track_reference_reconciled_through_scene_reconciler(self):
        from pymolplugins.annotation import plugin
        from pymolplugins.annotation.reference_track import ReferenceTrack, ReferenceView

        previous_state = plugin.STATE
        try:
            with mock.patch.object(plugin, "cmd", self.cmd):
                plugin.STATE = plugin.AnnotatorState(
                    current_object="candidate",
                    step_context={"candidate": "candidate"},
                )
                self.cmd.read_pdbstr(_build_helix_pdb(offset=(0.0, 0.0, 0.0)), "candidate")
                self.cmd.read_pdbstr(_build_helix_pdb(offset=(4.0, 0.0, 0.0)), "track_ref")

                track = ReferenceTrack()
                track.owner = "candidate"
                track.name = "track_ref"
                track.key = ("csv", "k")
                track.reference_identity = molecule_identity(self.cmd, "track_ref")
                track.protein = True

                panel = SimpleNamespace(
                    _closed=False,
                    _quick_view="overview",
                    _review_preferences={"reference_follows_view": True, "antibody_cdrs": False},
                    _mass_chain=None,
                    _interface_radius="4",
                    _fixed_reference_appearances={},
                    _reference_tracks={("csv", "k"): track},
                    _reference_results={},
                    reference_track_status=mock.MagicMock(),
                )
                for method in (
                    "_fixed_reference_objects",
                    "_restore_fixed_reference_views",
                    "_suspend_reference_tracks",
                    "_restore_view_colors",
                    "_apply_view_colors",
                    "_mark_element_sticks",
                    "_has_fixed_view_colors",
                    "_toggle_reference_view",
                ):
                    setattr(panel, method, MethodType(getattr(plugin.StructureAnnotatorPanel, method), panel))

                camera = tuple(self.cmd.get_view())
                request = ReferenceView("track_ref", "track_ref", "palecyan", track)
                _, _, _, show = plugin.StructureAnnotatorPanel._prepare_reference_view(panel, "candidate", request)
                show(None)

                # Track reference must now be reconciled via panel's SceneReconciler with snapshot + tint
                self.assertTrue(panel._reconciler.has_snapshot("track_ref"))
                for before, after in zip(camera, self.cmd.get_view()):
                    self.assertAlmostEqual(before, after, places=5)

                # Disabling reference view cleans up reconciler snapshot cleanly
                panel._toggle_reference_view(False)
                self.assertFalse(panel._reconciler.has_snapshot("track_ref"))
        finally:
            plugin.STATE = previous_state

    def test_preserve_alignment_selections_never_deletes_object_named_align1(self):
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(0.0, 0.0, 0.0)), "_align1")
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(8.0, 2.0, 0.0), rot_deg=30.0), "mob_a")
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(0.0, 0.0, 0.0)), "ref_a")

        res = apply_alignment(
            self.cmd,
            AlignmentSpec(mobile="mob_a", target="ref_a", method=AlignmentMethod.KABSCH_PROTEIN.value),
        )
        self.assertLess(res.rmsd_after, 1e-2)
        self.assertIn("_align1", self.cmd.get_names("objects"))

    def test_stage0_group_prevalidation_derived_dedup_strict_registry_and_group_anchors(self):
        from pymol.cgo import COLOR, SPHERE

        self.cmd.read_pdbstr(_build_helix_pdb(offset=(0.0, 0.0, 0.0)), "ref")
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(10.0, 0.0, 0.0)), "mob")
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(10.0, 0.0, 0.0)), "kid")
        self.cmd.read_pdbstr(_build_ligand_pdb(offset=(1.0, 1.0, 1.0)), "ext_leaf")
        self.cmd.group("bad_grp", "ext_leaf")
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(10.0, 0.0, 0.0)), "unreg")

        scene = SceneRegistry()
        scene.register(SceneObject("ref", SceneRole.REFERENCE, owner="test"), api=self.cmd)
        scene.register(SceneObject("mob", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        scene.register_derived("kid", parent="mob", api=self.cmd, owner="test")
        scene.register(SceneObject("bad_grp", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        scene.register(SceneObject("ext_leaf", SceneRole.EXTERNAL, owner="user"), api=self.cmd)

        # Native group containing EXTERNAL leaf fails BEFORE mob is moved (Audit A #2)
        mob_before = self.cmd.get_coords("mob", 1).copy()
        with self.assertRaises(ExternalObjectError):
            apply_alignment(
                self.cmd,
                AlignmentSpec(mobile="mob", target="ref", move_targets=("mob", "bad_grp")),
                scene=scene,
            )
        np.testing.assert_allclose(self.cmd.get_coords("mob", 1), mob_before, atol=1e-6)

        # Unregistered object rejected when scene is supplied (Audit A #4)
        with self.assertRaises(UnregisteredObjectError):
            apply_alignment(
                self.cmd,
                AlignmentSpec(mobile="unreg", target="ref"),
                scene=scene,
            )

        # DERIVED listed before parent is transformed ONCE, never twice (Audit A #3)
        res = apply_alignment(
            self.cmd,
            AlignmentSpec(mobile="mob", target="ref", move_targets=("kid", "mob")),
            scene=scene,
        )
        self.assertEqual(res.moved_objects, ("kid", "mob"))
        np.testing.assert_allclose(
            self.cmd.get_coords("kid and name CA", 1),
            self.cmd.get_coords("ref and name CA", 1),
            atol=1e-2,
        )

        # Native group anchor matching + CGO member transform without registry (Audit A #7 & #9)
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(7.0, -3.0, 2.0)), "g_mol")
        self.cmd.load_cgo([COLOR, 1.0, 0.0, 0.0, SPHERE, 7.0, -3.0, 2.0, 1.0], "g_cgo")
        self.cmd.group("move_grp", "g_mol g_cgo")
        res_g = apply_alignment(
            self.cmd,
            AlignmentSpec(mobile="move_grp", target="ref"),
            scene=None,
        )
        self.assertIn("g_mol", res_g.moved_objects)
        self.assertIn("g_cgo", res_g.moved_objects)
        self.assertAlmostEqual(self.cmd.get_object_ttt("g_cgo", quiet=1)[3], -7.0, places=3)

    def test_reversible_session_preserves_user_edits_guards_cgo_type_and_expands_groups(self):
        from pymol.cgo import COLOR, SPHERE

        self.cmd.read_pdbstr(_build_helix_pdb(offset=(0.0, 0.0, 0.0)), "owner")
        self.cmd.load_cgo([COLOR, 0.0, 1.0, 0.0, SPHERE, 0.0, 0.0, 0.0, 1.0], "cav_cgo")
        self.cmd.read_pdbstr(_build_ligand_pdb(offset=(0.0, 0.0, 0.0)), "grp_mol")
        self.cmd.group("prod_grp", "grp_mol")

        delta = compose_rigid((1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0), (10.0, 0.0, 0.0))
        session = ReversiblePoseSession()
        session.owner = "owner"
        session.delta = delta
        moved = session.move_products(self.cmd, "owner", ("owner", "cav_cgo", "prod_grp"))
        self.assertIn("owner", moved)
        self.assertIn("cav_cgo", moved)
        self.assertIn("grp_mol", moved)

        # User manually shifts owner by +1 Å; repeated move_products must NOT re-apply +10 Å (Audit A #5 & C #1)
        self.cmd.translate([1.0, 0.0, 0.0], "owner", camera=0)
        x_after_user = float(self.cmd.get_coords("owner", 1)[0][0])
        session.move_products(self.cmd, "owner", ("owner", "cav_cgo"))
        self.assertAlmostEqual(float(self.cmd.get_coords("owner", 1)[0][0]), x_after_user, places=4)

        # Replace moved CGO with a molecule having identical applied TTT (Audit A #6)
        cgo_ttt = self.cmd.get_object_ttt("cav_cgo", quiet=1)
        self.cmd.delete("cav_cgo")
        self.cmd.copy("cav_cgo", "owner")
        self.cmd.set_object_ttt("cav_cgo", cgo_ttt, quiet=1)
        session.restore_transform(self.cmd)
        # Replaced molecule must retain its TTT and not be reverted to old CGO baseline
        self.assertAlmostEqual(self.cmd.get_object_ttt("cav_cgo", quiet=1)[3], 10.0, places=4)

    def test_apply_overlay_rollback_protects_external_in_new_group_and_restores_atom_cartoon_colors(self):
        self.cmd.read_pdbstr(_build_helix_pdb(offset=(0.0, 0.0, 0.0)), "cand")
        self.cmd.read_pdbstr(_build_ligand_pdb(offset=(5.0, 0.0, 0.0)), "user_ext")

        scene = SceneRegistry()
        reconciler = register_builtin_view_handlers(SceneReconciler(scene))
        scene.register(SceneObject("cand", SceneRole.PRIMARY, owner="test"), api=self.cmd)
        scene.register(SceneObject("user_ext", SceneRole.EXTERNAL, owner="user"), api=self.cmd)

        # P1 repro (Audit B #1): handler creates a new group containing EXTERNAL user_ext then raises
        def _evil_group_handler(api, _obj, _view):
            api.group("tmp_overlay_grp", "user_ext")
            raise RuntimeError("group failure")

        reconciler.register_overlay_handler("antibody_cdrs", _evil_group_handler)
        with self.assertRaises(RuntimeError):
            reconciler.apply_overlay(self.cmd, "cand", "antibody_cdrs")
        self.assertIn("user_ext", self.cmd.get_names("objects"))
        self.assertNotIn("tmp_overlay_grp", self.cmd.get_names("objects"))

        # P2 repro (Audit B #3): partial atom-level cartoon_color mutation rolls back on error
        marine = self.cmd.get_color_index("marine")

        def _partial_cdr_failure(api, _obj, _view):
            api.set("cartoon_color", marine, "%cand and resi 1-4 and name CA")
            raise RuntimeError("mid-draw error")

        reconciler.register_overlay_handler("antibody_cdrs", _partial_cdr_failure)
        with self.assertRaises(RuntimeError):
            reconciler.apply_overlay(self.cmd, "cand", "antibody_cdrs")
        cc_after_fail = {}
        self.cmd.iterate("%cand and resi 1-4 and name CA", "cc[index] = s.cartoon_color", space={"cc": cc_after_fail})
        self.assertTrue(all(v != marine for v in cc_after_fail.values()))

        # Successful atom-level cartoon_color overlay is cleanly undone by restore_object()
        def _good_cdr(api, _obj, _view):
            api.set("cartoon_color", marine, "%cand and resi 1-4 and name CA")
            return ()

        reconciler.register_overlay_handler("antibody_cdrs", _good_cdr)
        reconciler.apply_overlay(self.cmd, "cand", "antibody_cdrs")
        self.assertTrue(reconciler.has_snapshot("cand"))
        self.assertTrue(reconciler.restore_object(self.cmd, "cand"))
        cc_restored = {}
        self.cmd.iterate("%cand and resi 1-4 and name CA", "cc[index] = s.cartoon_color", space={"cc": cc_restored})
        self.assertTrue(all(v != marine for v in cc_restored.values()))


if __name__ == "__main__":
    unittest.main()
