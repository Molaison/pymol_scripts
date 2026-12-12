"""Unit and PyMOL+Qt E2E tests for RFD4 toggleable sections, guided recipes, and UX fixes."""

from __future__ import annotations

from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from pymolplugins.rfd4.recipes import (
    CATH_QUICK_PRESETS,
    ROLE_RECIPES,
    build_ligand_binder_ops,
    build_motif_scaffold_ops,
    build_replace_with_segment_ops,
    build_role_recipe_ops,
    remap_index_after_delete,
)


def _make_chain_atoms(chain: str, n_res: int, start_idx: int = 0) -> list[dict]:
    """Create synthetic polymer atoms (N, CA, CB per residue) for pure-Python recipe tests."""
    atoms = []
    idx = start_idx
    for r in range(1, n_res + 1):
        for aname in ("N", "CA", "CB"):
            atoms.append({
                "index": idx,
                "chain": chain,
                "res_id": str(r),
                "ins_code": "",
                "res_name": "ALA",
                "atom_name": aname,
                "is_polymer": True,
                "is_segment": False,
            })
            idx += 1
    return atoms


class TestGuidedRecipesPurePython(unittest.TestCase):
    def test_remap_index_after_delete(self):
        deleted = [1, 3, 4, 9]
        self.assertEqual(remap_index_after_delete(0, deleted), 0)
        self.assertEqual(remap_index_after_delete(2, deleted), 1)
        self.assertEqual(remap_index_after_delete(5, deleted), 2)
        self.assertEqual(remap_index_after_delete(10, deleted), 6)
        with self.assertRaises(ValueError):
            remap_index_after_delete(4, deleted)

    def test_role_recipes_and_schema_filtering(self):
        ops, msg = build_role_recipe_ops("hold_fixed", [0, 1, 1, 2], "residue", 3)
        self.assertEqual(len(ops), 3)
        self.assertEqual([(p["condition"], p["enabled"]) for _, p in ops], [
            ("coordinate", True),
            ("sequence", True),
            ("index", False),
        ])
        self.assertEqual(ops[0][1]["atom_indices"], [0, 1, 2])
        self.assertIn("固定全部", msg)

        # Schema filtering drops hidden/missing conditions
        ops_filtered, _ = build_role_recipe_ops(
            "hold_fixed",
            [0],
            "atom",
            1,
            schema_conditions={"coordinate": {"kind": "mask"}, "index": {"visible": False}},
        )
        self.assertEqual(len(ops_filtered), 1)
        self.assertEqual(ops_filtered[0][1]["condition"], "coordinate")

        ops_bb, _ = build_role_recipe_ops("backbone_only", [0], "residue", 1)
        self.assertEqual([(p["condition"], p["enabled"]) for _, p in ops_bb], [
            ("coordinate", True),
            ("sequence", False),
        ])

    def test_motif_scaffold_indexed_gap_ordering_and_unindexed_sidechains(self):
        # 6 residues on chain A: keep res 2 and res 4 -> gaps: N-term (res1), mid (res3), C-term (res5-6)
        atoms = _make_chain_atoms("A", 6)
        # Select one atom from res 2 (idx 3) and one atom from res 4 (idx 9)
        ops, msg = build_motif_scaffold_ops(atoms, [3, 9], revision=2, spread=0.25)
        self.assertIn("有索引 Motif", msg)

        delete_ops = [p for op, p in ops if op == "delete"]
        self.assertEqual(len(delete_ops), 1)
        deleted = delete_ops[0]["atom_indices"]
        # Kept atoms: res2 (3,4,5) and res4 (9,10,11) -> 6 surviving atoms -> 12 deleted
        self.assertEqual(len(deleted), 12)
        for kept in (3, 4, 5, 9, 10, 11):
            self.assertNotIn(kept, deleted)

        seg_ops = [p for op, p in ops if op == "segments"]
        self.assertEqual(len(seg_ops), 3)
        # Descending remapped anchor indices: res4 last atom (5) before res2 last atom (2) before res2 first atom (0)
        self.assertEqual([s["atom_index"] for s in seg_ops], [5, 2, 0])
        self.assertEqual([s["before"] for s in seg_ops], [False, False, True])

        # Single-residue motif: anchor shared between N-term (before=True) and C-term (before=False)
        ops_single, _ = build_motif_scaffold_ops(atoms, [4], revision=2, spread=0.0)
        segs_single = [p for op, p in ops_single if op == "segments"]
        self.assertEqual(len(segs_single), 2)
        # C-term after-anchor (idx 2, before=False) must precede N-term before-anchor (idx 0, before=True)
        self.assertEqual(segs_single[0]["atom_index"], 2)
        self.assertFalse(segs_single[0]["before"])
        self.assertEqual(segs_single[1]["atom_index"], 0)
        self.assertTrue(segs_single[1]["before"])

        # Unindexed + sidechains_only
        ops_unidx, msg_u = build_motif_scaffold_ops(
            atoms, [4], revision=2, sidechains_only=True, unindexed=True, total_min=50, total_max=80
        )
        self.assertIn("无索引 Motif", msg_u)
        crd_true = [p for op, p in ops_unidx if op == "conditions" and p["condition"] == "coordinate" and p["enabled"]]
        # Only CB (idx 5) of res 2 should have coordinate=True (N=3, CA=4 are backbone)
        self.assertEqual(crd_true[0]["atom_indices"], [5])
        idx_op = [p for op, p in ops_unidx if op == "conditions" and p["condition"] == "index"][0]
        self.assertTrue(idx_op["enabled"])
        seg_u = [p for op, p in ops_unidx if op == "segments"]
        self.assertEqual(len(seg_u), 1)
        self.assertEqual((seg_u[0]["minimum"], seg_u[0]["maximum"]), (50, 80))

    def test_replace_with_segment_internal_and_whole_chain(self):
        atoms = _make_chain_atoms("A", 5, 0) + _make_chain_atoms("B", 2, 15)
        # Replace res 2-3 of chain A (atoms 3..8) and all of chain B (atoms 15..20)
        ops, msg = build_replace_with_segment_ops(atoms, [4, 7, 16, 19], 8, 12)
        self.assertIn("2 段 8–12", msg)
        self.assertEqual(ops[0][0], "delete")
        self.assertEqual(ops[0][1]["atom_indices"], [3, 4, 5, 6, 7, 8, 15, 16, 17, 18, 19, 20])
        seg_ops = [p for op, p in ops if op == "segments"]
        self.assertEqual(len(seg_ops), 2)
        # First segment anchored after res 1 of chain A (atom index 2, unchanged)
        self.assertFalse(seg_ops[0]["new_chain"])
        self.assertEqual(seg_ops[0]["atom_index"], 2)
        self.assertFalse(seg_ops[0]["before"])
        # Second segment recreates chain B as new_chain
        self.assertTrue(seg_ops[1]["new_chain"])
        self.assertEqual(seg_ops[1]["chain_id"], "B")

    def test_design_around_ligand_ignores_water_and_remaps_indices(self):
        atoms = _make_chain_atoms("A", 2, 0)  # 0..5 polymer
        atoms.append({
            "index": 6, "chain": "W", "res_id": "1", "ins_code": "",
            "res_name": "HOH", "atom_name": "O", "is_polymer": False, "is_segment": False,
        })
        atoms.append({
            "index": 7, "chain": "L", "res_id": "1", "ins_code": "",
            "res_name": "ATP", "atom_name": "C1", "is_polymer": False, "is_segment": False,
        })
        atoms.append({
            "index": 8, "chain": "L", "res_id": "1", "ins_code": "",
            "res_name": "ATP", "atom_name": "O1", "is_polymer": False, "is_segment": False,
        })
        ops, msg = build_ligand_binder_ops(
            atoms, revision=1, remove_protein=True, pose_fixed=False, minimum=80, maximum=120, chain_type="polypeptide(D)"
        )
        self.assertIn("ATP", msg)
        self.assertIn("自由姿态", msg)
        self.assertEqual(ops[0], ("delete", {"atom_indices": [0, 1, 2, 3, 4, 5], "close_residue_gaps": False}))
        # After deleting 0..5, water is 0, ATP atoms are 1 and 2!
        self.assertEqual(ops[1][1]["condition"], "sequence")
        self.assertEqual(ops[1][1]["atom_indices"], [1, 2])
        self.assertTrue(ops[1][1]["enabled"])
        self.assertEqual(ops[2][1]["condition"], "coordinate")
        self.assertEqual(ops[2][1]["atom_indices"], [1, 2])
        self.assertFalse(ops[2][1]["enabled"])
        self.assertEqual(ops[3][1]["chain_type"], "polypeptide(D)")
        self.assertEqual((ops[3][1]["minimum"], ops[3][1]["maximum"]), (80, 120))

        with self.assertRaises(ValueError):
            build_ligand_binder_ops(_make_chain_atoms("A", 2), revision=1)


def _has_qt_and_pymol() -> bool:
    try:
        from pymol import cmd  # noqa: F401
        from pymol.Qt import QtWidgets  # noqa: F401
        return True
    except Exception:
        return False


@unittest.skipUnless(_has_qt_and_pymol(), "Requires PyMOL + Qt runtime")
class TestRfd4ToggleSectionsAndWebPortE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from pymol import cmd
        from pymol.Qt import QtWidgets

        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        try:
            cmd.reinitialize()
        except Exception:
            pass

    def test_segmented_control_and_toggle_section(self):
        from pymolplugins.rfd4.ui import ActionChipButton, SegmentedControl, ToggleSection

        seg = SegmentedControl([("原子", "atom"), ("残基", "residue"), ("链", "chain")])
        seen = []
        seg.currentIndexChanged.connect(lambda idx: seen.append((idx, seg.currentData())))
        self.assertEqual(seg.currentData(), "atom")
        seg.setCurrentIndex(2)
        self.assertEqual(seg.currentData(), "chain")
        self.assertEqual(seen[-1], (2, "chain"))
        self.assertEqual(seg.findData("residue"), 1)
        seg.setItemText(0, "单原子")
        self.assertEqual(seg.itemText(0), "单原子")

        sec = ToggleSection("测试分区", expanded=True, columns=2)
        sec.set_badge("2 项")
        self.assertIn("2 项", sec.toggle.text())
        chip = ActionChipButton("动作", sec.body)
        sec.add_chip(chip)
        self.assertTrue(sec.is_expanded())
        sec.set_expanded(False)
        self.assertFalse(sec.is_expanded())
        self.assertFalse(sec.body.isVisible())

    def test_condition_and_operation_editors_toggle_sections_and_drawers(self):
        from pymolplugins.rfd4.editors import ConditionEditor, OperationEditor
        from pymolplugins.rfd4.preview import Layer

        ce = ConditionEditor()
        ce.configure({
            "sequence": {"kind": "mask", "label": "序列固定"},
            "coordinate": {"kind": "mask", "label": "坐标固定"},
            "hotspot": {"kind": "mask", "label": "热点"},
            "cath_label": {"kind": "text", "label": "CATH 折叠"},
            "hbond": {"kind": "enum", "label": "氢键", "values": {"NONE": 0, "DONOR": 1, "ACCEPTOR": 2, "BOTH": 3}},
            "index_group": {"kind": "integer", "group_editor": True, "label": "索引分组"},
        })
        # Zero visible dropdowns at top level of ConditionEditor
        self.assertTrue(ce.category_combo.isHidden())
        self.assertTrue(ce.option_combo.isHidden())
        self.assertTrue(ce._drawer_frame.isHidden())

        # Clicking role recipe emits quickRecipeRequested
        recipes = []
        ce.quickRecipeRequested.connect(recipes.append)
        ce.quick_chips["hold_fixed"].click()
        self.assertEqual(recipes, ["hold_fixed"])

        # Clicking CATH drawer chip opens inline drawer with presets, second click closes it
        cath_btn, _ = ce._drawer_chips["cath_drawer"]
        cath_btn.click()
        self.assertFalse(ce._drawer_frame.isHidden())
        self.assertEqual(ce._key(), "cath_label")
        # Preset button populates text field
        ce._apply_cath_preset("3.20.20", ce._fields["value"], ce._fields["enabled"])
        self.assertEqual(ce._fields["value"].text(), "3.20.20")
        cath_btn.click()
        self.assertTrue(ce._drawer_frame.isHidden())

        # Active selection highlights quick chip
        ce.set_selection_layers([(Layer("sequence", "序列约束", "4 原子", (0, 1, 2, 3), layer_id="seq:1"), 4)])
        self.assertEqual(ce.quick_chips["sequence"].property("active"), "true")
        self.assertEqual(ce.quick_chips["coordinate"].property("active"), "false")

        # OperationEditor overhaul checks
        oe = OperationEditor()
        self.assertTrue(oe.operation_combo.isHidden())
        # Live scope pill feedback for bonds (requires exactly 2 atoms)
        oe.select_mode("bonds")
        oe.set_selection_context(atom_count=5, residue_count=1)
        self.assertEqual(oe.scope_pill.property("tone"), "warn")
        oe.set_selection_context(atom_count=2, residue_count=1)
        self.assertEqual(oe.scope_pill.property("tone"), "good")

        # Residue-friendly segment anchoring + D-peptide support
        oe.select_mode("segments")
        route, body = oe.action([10, 11, 12, 13], "residue", 1)
        self.assertEqual(route, "segments")
        self.assertEqual(body["atom_index"], 10)  # before=True -> first atom
        oe._fields["before"].setCurrentIndex(1)  # before=False -> last atom
        _, body_after = oe.action([10, 11, 12, 13], "residue", 1)
        self.assertEqual(body_after["atom_index"], 13)
        oe._fields["new_chain"].setCurrentIndex(1)
        idx_d = oe._fields["chain_type"].findData("polypeptide(D)")
        self.assertGreaterEqual(idx_d, 0)
        oe._fields["chain_type"].setCurrentIndex(idx_d)
        _, body_d = oe.action([], "residue", 1)
        self.assertEqual(body_d["chain_type"], "polypeptide(D)")

        # Guided workflows build specs cleanly
        oe.select_mode("scaffold_motif")
        self.assertTrue(oe.is_guided_workflow())
        wf_id, params = oe.guided_workflow_spec()
        self.assertEqual(wf_id, "scaffold_motif")
        self.assertFalse(params["unindexed"])

        # Direct 1-click quick op & aux action signals
        qops = []
        auxs = []
        oe.quickOperationRequested.connect(lambda op, p: qops.append(op))
        oe.auxActionRequested.connect(auxs.append)
        oe.quick_ops["segments/collapse"].click()
        self.assertEqual(qops, ["segments/collapse"])
        oe.select_mode("distance-restraints")
        oe._fields["measure_btn"].click()
        self.assertEqual(auxs, ["measure_distance"])

    def test_panel_segmented_controls_batch_recipe_measure_and_view_tools(self):
        from pymol import cmd
        from pymol.Qt import QtCore, QtWidgets
        from pymolplugins.rfd4.panel import WorkflowPanel
        from pymolplugins.rfd4.tools import ViewTools
        from pymolplugins.rfd4.ui import SegmentedControl
        from tests.rfd4.test_rfd4_overhaul import MockStudioServer

        cmd.reinitialize()
        srv = MockStudioServer(backend_ids=("gpu0",), support_batch=True, token="tok-ux").start()

        def wait_until(pred, timeout=8.0):
            deadline = time.monotonic() + timeout
            while not pred():
                QtWidgets.QApplication.processEvents()
                if time.monotonic() > deadline:
                    raise TimeoutError("Timed out waiting for Qt condition")
                time.sleep(0.02)
            QtWidgets.QApplication.processEvents()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                settings = QtCore.QSettings(str(Path(tmp) / "s.ini"), QtCore.QSettings.IniFormat)
                panel = WorkflowPanel(
                    settings=settings,
                    cache_root=Path(tmp) / "cache",
                    token_loader=lambda _u: "",
                    token_saver=lambda _u, _t: None,
                    auto_connect=False,
                )
                try:
                    # Verify dropdown replacements & hidden legacy backend combo
                    for ctrl in (panel.scope, panel.edit_mode, panel.thinking, panel.parse_preset, panel.hydrogen):
                        self.assertIsInstance(ctrl, SegmentedControl)
                    self.assertTrue(panel.backend.isHidden())

                    panel.connect_to(srv.url, token="tok-ux", remember=False, extra_nodes=[], replace_extras=True)
                    wait_until(lambda: panel.api is not None and not panel._busy)

                    panel.import_example()
                    wait_until(lambda: panel.current is not None and not panel._busy)

                    # 1) Execute 1-click Hold Fixed recipe via Protocol 2 edit_batch
                    panel.selection.setText("chain A")
                    panel._on_quick_recipe("hold_fixed")
                    wait_until(lambda: panel.sessions[panel.current]["view"]["revision"] > 1 and "edit" not in panel._busy_domains)
                    batch_calls = [p for m, p in srv.requests if m == "POST" and p.endswith("/edit/batch")]
                    self.assertGreaterEqual(len(batch_calls), 1)

                    # 2) Read current distance (ALA N-CA = 1.458 A) into OperationEditor
                    panel.edit_mode.setCurrentIndex(1)
                    panel.operations.select_mode("distance-restraints")
                    panel.selection.setText("id 1+2")
                    panel._on_aux_action("measure_distance")
                    self.assertAlmostEqual(panel.operations._fields["distance"].value(), 1.458, places=2)

                    # 3) ViewTools geometry measurements (distance & angle) + clear
                    vt = ViewTools(panel)
                    panel.selection.setText("id 1+2")
                    dval = vt.measure_geometry("distance")
                    self.assertAlmostEqual(dval, 1.458, places=2)
                    panel.selection.setText("id 1+2+3")
                    aval = vt.measure_geometry("angle")
                    self.assertIsNotNone(aval)
                    self.assertEqual(vt.meas_list.count(), 2)
                    vt.clear_measurements()
                    self.assertEqual(vt.meas_list.count(), 0)
                    vt.close()

                    # 4) Read-only notice bar appears during local preview and returns cleanly
                    panel._active_local_key = "cand:fake:0"
                    panel._set_ready()
                    self.assertFalse(panel.readonly_notice.isHidden())
                    panel._return_to_active_input()
                    self.assertIsNone(panel._active_local_key)
                    self.assertTrue(panel.readonly_notice.isHidden())
                finally:
                    panel.cleanup_for_close()
                    panel.close()
        finally:
            srv.stop()


if __name__ == "__main__":
    unittest.main()
