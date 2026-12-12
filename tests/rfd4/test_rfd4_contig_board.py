"""Offline chain board tests, including real PyMOL selections over HTTP views."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
import tempfile
import time
import unittest

from pymolplugins.rfd4.client import ApiClient, ApiError
from pymolplugins.rfd4.contig_model import (
    build_chain_tracks,
    build_delete_segment_ops,
    build_insert_segment_for_range_ops,
    build_pymol_selection_expr,
    build_range_flag_ops,
    build_range_role_ops,
    build_resize_segment_ops,
)
from pymolplugins.ui.tokens import LIGHT_THEME, DARK_THEME, contrast_ratio
from pymolplugins.rfd4.recipes import build_replace_with_segment_ops
from tests.rfd4.test_rfd4_overhaul import MockStudioServer, SAMPLE_CIF

try:
    from pymol import cmd
    from pymol.Qt import QtCore, QtGui, QtWidgets
    QTest = import_module(QtCore.__name__.split(".")[0] + ".QtTest").QTest
except ImportError:
    QtWidgets = None


# C-alpha trace and heme iron from RCSB PDB 4HHB (chains A and B).
_TRACE = """VAL A 1 20.141 30.469 42.414
LEU A 2 23.773 29.985 41.873
SER A 3 25.913 31.899 44.386
PRO A 4 28.906 33.371 43.168
ALA A 5 31.123 30.854 44.608
ASP A 6 28.883 28.227 42.499
LYS A 7 30.058 30.174 39.521
THR A 8 33.577 29.907 40.396
VAL B 1 15.768 -7.377 41.064
HIS B 2 16.878 -9.200 38.097
LEU B 3 20.285 -8.668 36.472
THR B 4 22.096 -10.826 34.241"""


def sample_records():
    records = [("ATOM", "C", "CA", *line.split()) for line in _TRACE.splitlines()]
    records.insert(4, ("HETATM", "C", "X", "10-20", "A", "900", 30, 32, 43))
    records.append(("HETATM", "FE", "FE", "HEM", "A", "142", 18.362, 18.488, 23.755))
    return records


def structure_view(records):
    """Build a Studio-style indexed mmCIF view, with placeholders in chain order."""
    lines = [SAMPLE_CIF.split("ATOM 1 ")[0].rstrip()]
    placeholders, chains, meta = [], {}, []
    for i, (group, element, atom, name, chain, resi, x, y, z) in enumerate(records):
        lines.append(f"{group} {i + 1} {element} {atom} {name} {chain} {resi} "
                     f"{x} {y} {z} 1.0 20.0 {resi} {chain} 1")
        segment = "-" in name
        meta.append(dict(index=i, chain=chain, res_id=str(resi), res_name=name, atom_name=atom,
                         is_segment=segment, is_polymer=group == "ATOM"))
        if segment:
            lo, hi = map(int, name.split("-"))
            placeholders.append(i + 1)
            chains.setdefault(chain, []).append(dict(kind="segment", atom_indices=[i],
                                                     minimum=lo, maximum=hi))
        elif group == "ATOM":
            items = chains.setdefault(chain, [])
            if not items or items[-1].get("res_id") != resi:
                items.append(dict(kind="residue", res_id=resi, atom_indices=[]))
            items[-1]["atom_indices"].append(i)

    sequence = [dict(chain_id=k, items=v) for k, v in chains.items()]
    view = dict(session_id="sample", revision=1, name="4HHB", placeholder_ids=placeholders,
                atom_ids=list(range(1, len(records) + 1)), cif="\n".join([*lines, "#", ""]),
                structure=dict(atom_count=len(records), chain_ids=list(chains), sequence=sequence))
    return view, meta


class BoardServer(MockStudioServer):
    """Keep the shared mock's HTTP, revision and condition handlers."""

    def __init__(self):
        super().__init__(support_batch=True)
        self.records = sample_records()
        self.edits = []

    def _apply_edit(self, sid, op, payload):
        self.edits.append((op, payload))
        if op == "delete":
            for index in reversed(payload["atom_indices"]):
                del self.records[index]
        if op == "segments":
            anchor = payload["atom_index"]
            chain = self.records[anchor][4]
            name = f"{payload['minimum']}-{payload['maximum']}"
            item = ("HETATM", "C", "X", name, chain, "900", 30, 32, 43)
            self.records.insert(anchor + int(not payload["before"]), item)
        super()._apply_edit(sid, op, payload)

    def _build_view(self, sid):
        response = super()._build_view(sid)
        view, _ = structure_view(self.records)
        response.update({key: view[key] for key in ("atom_ids", "placeholder_ids", "cif")})
        response["structure"].update(view["structure"])
        return response


def wait_until(check):
    deadline = time.monotonic() + 8
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError("Timed out waiting for Qt/Studio")
        QTest.qWait(15)
    QtWidgets.QApplication.processEvents()


def connected_panel(server, folder):
    from pymolplugins.rfd4.panel import WorkflowPanel

    settings = QtCore.QSettings(str(folder / "board.ini"), QtCore.QSettings.IniFormat)
    panel = WorkflowPanel(settings=settings, cache_root=folder / "cache", auto_connect=False,
                          token_loader=lambda url: "", token_saver=lambda *_: None)
    panel.resize(620, 860)
    panel.show()
    panel.connect_to(server.url, token=server.token, remember=False)
    wait_until(lambda: panel.api is not None and not panel._busy)
    panel.tabs.setCurrentIndex(1)
    return panel


class TestContigModel(unittest.TestCase):
    def setUp(self):
        records = sample_records()
        records.extend([
            ("HETATM", "C", "X", "25-55", "D", "1", 0, 0, 0),
            ("HETATM", "O", "O", "HOH", "W", "1", 0, 0, 0),
        ])
        self.view, self.meta = structure_view(records)
        self.view["annotations"] = [
            {"name": "sequence", "atom_indices": [0, 1, 5, 6, 13]},
            {"name": "coordinate", "atom_indices": [0, 1, 2, 3, 13]},
            {"name": "hotspot", "values": [{"value": True, "atom_indices": [1, 3]}]},
            {"name": "index", "atom_indices": [5]},
        ]
        self.tracks = build_chain_tracks(self.view, self.meta)
        self.a = self.tracks[0]

    def test_sequence_fallback_and_masks(self):
        self.assertEqual([(t.chain_id, t.kind) for t in self.tracks],
                         [("A", "polymer"), ("B", "polymer"), ("D", "segment_only"), ("A", "ligand")])
        self.assertEqual([b.role or b.kind for b in self.a.blocks],
                         ["fixed", "backbone", "segment", "keep_seq", "free"])
        self.assertEqual(self.a.blocks[0].residue_count, 2)
        self.assertTrue(self.a.blocks[0].has_hotspot)
        self.assertFalse(self.a.residues[0].hotspot)
        self.assertTrue(self.a.residues[1].hotspot)
        self.assertTrue(self.a.blocks[3].has_unindexed)
        self.assertTrue(self.a.residues[4].unindexed)
        ligand = self.tracks[-1].blocks[0]
        self.assertEqual((ligand.res_name, ligand.pose_fixed, ligand.seq_fixed), ("HEM", True, True))
        self.view["structure"].pop("sequence")
        self.assertEqual(self.tracks, build_chain_tracks(self.view, self.meta))
        self.view["structure"]["sequence"] = []
        self.assertEqual(self.tracks, build_chain_tracks(self.view, self.meta))

    def test_realized_segment_owns_all_its_atoms_and_breaks_same_role_block(self):
        items = self.view["structure"]["sequence"][0]["items"]
        items[4]["realized_length"] = 2
        items[4]["atom_indices"] = [4, 5]
        del items[5]
        self.view["annotations"] = []
        t = build_chain_tracks(self.view, self.meta)[0]
        self.assertEqual([b.kind for b in t.blocks], ["polymer", "segment", "polymer"])
        self.assertEqual(t.total_residues, 7)
        self.assertEqual(t.blocks[1].realized_length, 2)
        delete, insert = build_resize_segment_ops(self.meta, t.blocks[1], 2, 3)
        self.assertEqual(delete[1]["atom_indices"], [4, 5])
        self.assertEqual(insert[1]["atom_index"], 4)

    def test_build_role_and_flag_ops(self):
        for role, states in (("fixed", [True, True, False]), ("backbone", [True, False]),
                             ("keep_seq", [False, True]), ("free", [False, False])):
            ops = build_range_role_ops(self.a, 5, 3, role, 10)
            flags = {p["condition"]: p["enabled"] for op, p in ops}
            self.assertEqual(flags, dict(zip(("coordinate", "sequence", "index"), states)))
            for op, payload in ops:
                self.assertEqual((op, payload["atom_indices"], payload["expected_revision"], payload["scope"]),
                                 ("conditions", [3, 5, 6], 10, "residue"))
        schema = {"coordinate": {"kind": "mask"}, "sequence": {"visible": False}}
        ops = build_range_role_ops(self.a, 0, 2, "fixed", 1, schema)
        self.assertEqual([p["condition"] for _, p in ops], ["coordinate"])
        with self.assertRaises(ValueError):
            build_range_flag_ops(self.a, 0, 2, "hotspot", True, 1, schema)
        for key in ("hotspot", "index"):
            op, payload = build_range_flag_ops(self.a, 1, 3, key, False, 2)[0]
            self.assertEqual(op, "conditions")
            self.assertEqual(payload["atom_indices"], [1, 2, 3])
            self.assertFalse(payload["enabled"])
            self.assertEqual(payload["condition"], key)

    def test_insert_resize_and_delete(self):
        for pos, before, anchor in (("before", True, 2), ("after", False, 6)):
            op, payload = build_insert_segment_for_range_ops(self.a, 2, 5, pos, 2, 6)[0]
            self.assertEqual((op, payload["atom_index"], payload["before"]), ("segments", anchor, before))
        seg = self.a.blocks[2]
        self.assertEqual((seg.minimum, seg.maximum, seg.before_anchor_idx, seg.after_anchor_idx), (10, 20, 3, 5))
        delete, insert = build_resize_segment_ops(self.meta, seg, 7, 12)
        self.assertEqual([delete], build_delete_segment_ops(seg))
        self.assertEqual(delete, ("delete", {"atom_indices": [4], "close_residue_gaps": False}))
        self.assertEqual(insert[1]["atom_index"], 4)
        self.assertTrue(insert[1]["before"])
        self.assertEqual((insert[1]["minimum"], insert[1]["maximum"]), (7, 12))
        standalone = self.tracks[2].blocks[0]
        self.assertTrue(standalone.is_standalone_chain)
        new = build_resize_segment_ops(self.meta, standalone, 15, 30, "polypeptide(D)")[1][1]
        self.assertEqual((new["new_chain"], new["chain_id"], new["chain_type"]), (True, "D", "polypeptide(D)"))
        with self.assertRaises(ValueError):
            build_resize_segment_ops(self.meta, seg, 15, 5)

    def test_selection_numbering(self):
        self.assertEqual(build_pymol_selection_expr(self.a, 1, 3), "chain A and resi 2-4")
        self.meta[2].update(res_id="2", ins_code="A")
        self.meta[3].update(res_id="1")
        t = build_chain_tracks({"structure": {}}, self.meta)[0]
        self.assertEqual(t.residues[2].display_label, "2A")
        self.assertEqual(build_pymol_selection_expr(t, 1, 2), "chain A and resi 2+2A")
        self.assertEqual(build_pymol_selection_expr(t, 1, 3, self.view["atom_ids"]), "id 2+3+4")
        with self.assertRaises(ValueError):
            build_pymol_selection_expr(t, 1, 3)

    def test_replacement_respects_existing_segment_and_chain_type(self):
        ops, _ = build_replace_with_segment_ops(self.meta, [5, 6], 8, 10, chain_type="polypeptide(D)")
        self.assertEqual(ops[0][1]["atom_indices"], [5, 6])
        self.assertEqual(ops[1][1]["atom_index"], 4)
        self.assertFalse(ops[1][1]["before"])
        self.assertEqual(ops[1][1]["chain_type"], "polypeptide(D)")
        op, payload = build_insert_segment_for_range_ops(None, 0, 0, "new_chain", 5, 10)[0]
        self.assertEqual(op, "segments")
        self.assertTrue(payload["new_chain"])
        self.assertNotIn("atom_index", payload)

    def test_atomic_replacement_rejects_sequential_fallback(self):
        server = MockStudioServer(support_batch=False).start()
        self.addCleanup(server.stop)
        api = ApiClient(server.url, token=server.token)
        self.addCleanup(api.close)
        sid = api.create_session(name="P1")["session_id"]
        with self.assertRaises(ApiError):
            api.edit_batch(sid, 1, build_resize_segment_ops(self.meta, self.a.blocks[2], 1, 10),
                           require_atomic=True)
        self.assertEqual(server.sessions[sid]["revision"], 1)
        self.assertFalse(any(route.endswith("/edit") for _, route in server.requests))

    def test_palette_contrast(self):
        for theme in (LIGHT_THEME, DARK_THEME):
            for role in ("fixed", "backbone", "keep_seq", "free", "hotspot", "segment", "ligand"):
                self.assertGreaterEqual(contrast_ratio(getattr(theme, "contig_" + role), theme.surface_canvas),
                                        4.5, (theme.name, role))


@unittest.skipUnless(QtWidgets, "Requires PyMOL and Qt")
class TestContigQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def drag(self, widget, start, stop, *, release=True):
        y = widget.height() // 2
        QTest.mousePress(widget, QtCore.Qt.LeftButton, pos=QtCore.QPoint(start, y))
        # Real dispatch with the button down, including on hidden Windows desktops.
        event = QtGui.QMouseEvent(QtCore.QEvent.MouseMove, QtCore.QPointF(stop, y),
                                  QtCore.Qt.NoButton, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier)
        self.app.sendEvent(widget, event)
        if release:
            QTest.mouseRelease(widget, QtCore.Qt.LeftButton, pos=QtCore.QPoint(stop, y))

    def test_handles_pan_clamp_and_dedup(self):
        from pymolplugins.rfd4.contig_bar import DualRangeSlider

        slider = DualRangeSlider()
        self.addCleanup(slider.close)
        slider.resize(420, 30)
        slider.setRange(0, 100)
        slider.setValues(20, 60)
        slider.show()
        self.app.processEvents()
        previews, commits = [], []
        slider.rangeChanged.connect(lambda a, b: previews.append((a, b)))
        slider.rangeCommitted.connect(lambda a, b: commits.append((a, b)))
        x = slider.position
        self.drag(slider, x(20), x(30))
        self.drag(slider, x(60), x(70))
        self.drag(slider, x(50), x(95))
        self.drag(slider, x(80), x(5))
        self.assertEqual(commits, [(30, 60), (30, 70), (60, 100), (0, 40)])
        self.assertEqual(previews, commits)
        self.drag(slider, x(40), x(0))
        self.drag(slider, x(0), x(25))
        self.assertEqual(slider.values(), (0, 25))
        QTest.mouseClick(slider, QtCore.Qt.LeftButton, pos=QtCore.QPoint(x(85), 12))
        self.assertEqual(slider.values(), (0, 85))
        slider.setValues(-50, 300)
        self.assertEqual(slider.values(), (0, 100))
        slider.setRange(1, 1)
        self.assertEqual(slider.values(), (1, 1))

    def board(self):
        from pymolplugins.rfd4.contig_bar import ChainSegmentBoard

        widget = ChainSegmentBoard()
        self.addCleanup(widget.close)
        widget.resize(575, 380)
        widget.show()
        self.assertFalse(widget.pages.isVisible())
        view, meta = structure_view(sample_records())
        view["annotations"] = [{"name": "coordinate", "atom_indices": [0, 1]}]
        widget.set_view(view, meta)
        self.app.processEvents()
        return widget

    def click_block(self, board, row_index, block_index):
        row = board.track_list.rows[row_index]
        QTest.mouseClick(row, QtCore.Qt.LeftButton, pos=row.block_rects()[block_index].center())
        self.app.processEvents()

    def test_click_brush_inspect_and_inline(self):
        board = self.board()
        signals, ops = [], []
        board.rangeCommitted.connect(lambda t, a, b: signals.append((t.chain_id, a, b)))
        board.editRequested.connect(lambda requests, _: ops.extend(requests))
        self.click_block(board, 0, 0)
        self.assertEqual(signals, [("A", 0, 1)])
        self.assertTrue(board.polymer.buttons["backbone"].isChecked())
        row = board.track_list.rows[0]
        rects = row.block_rects()
        self.drag(row, rects[1].right() - 2, rects[0].left() + 2)
        self.assertEqual(signals[-1], ("A", 0, 3))
        self.assertIn("混合", board.polymer.title.text())
        board.polymer.actions["replace"].click()
        self.assertTrue(board.polymer.length.isVisible())
        board.polymer.length.low.setValue(7)
        board.polymer.confirm.click()
        self.assertEqual([op for op, _ in ops], ["delete", "segments"])
        self.assertEqual(ops[-1][1]["minimum"], 7)
        board.polymer.back.click()
        self.click_block(board, 0, 2)
        self.assertEqual(board.mode, "segment")
        inputs = board.inspector.length
        self.drag(inputs.slider, inputs.slider.position(20), inputs.slider.position(29))
        self.assertEqual(inputs.high.value(), 29)
        inputs.low.setValue(12)
        self.assertEqual(inputs.slider.values(), (12, 29))
        board.inspector.apply.click()
        self.assertEqual(ops[-1][1]["maximum"], 29)
        board.inspector.toggle.click()
        self.assertEqual(ops[-1][0], "segments/realize")
        board.inspector.remove.click()
        self.assertEqual(ops[-1][1]["atom_indices"], [4])
        board.inspector.back.click()
        self.assertEqual(signals[-1], ("A", 0, 3))
        self.click_block(board, 2, 0)
        self.assertEqual(board.mode, "ligand")
        board.inspector.fixed.click()
        self.assertEqual(ops[-1][1]["atom_indices"], [13])
        board.inspector.chain_type.setCurrentIndex(1)
        board.inspector.apply.click()
        self.assertEqual(ops[-1][1]["chain_type"], "polypeptide(D)")
        self.assertTrue(ops[-1][1]["new_chain"])
        self.assertEqual(ops[-2][1]["atom_indices"], [13])

    def test_reverse_selection_context_and_multiple_ranges(self):
        board = self.board()
        calls = []
        board.rangeCommitted.connect(lambda *args: calls.append(args))
        board.sync_selection([1, 2, 3])
        self.assertEqual(board.polymer.inputs.slider.values(), (2, 4))
        self.assertFalse(calls)
        view, meta = structure_view(sample_records())
        board.set_view(dict(view, session_id="second"), meta)
        board.sync_selection([9])
        board.set_view(view, meta)
        self.assertEqual(board.polymer.inputs.slider.values(), (2, 4))
        board.sync_selection([1, 3, 10])
        self.assertEqual(board.mode, "multiple")
        self.assertFalse(board.polymer.isVisible())
        board.sync_selection([13])
        self.assertEqual(board.mode, "ligand")
        self.assertFalse(calls)
        board.sync_selection([])
        self.assertEqual(board.mode, "clear")

    def test_author_numbering_and_insertion_code_keyboard_entry(self):
        board = self.board()
        _, meta = structure_view(sample_records())
        meta[0].update(res_id="41")
        meta[1].update(res_id="41", ins_code="A")
        board.set_view({"structure": {}}, meta)
        low = board.polymer.inputs.low
        self.assertEqual(low.text(), "起 41")
        low.lineEdit().selectAll()
        QTest.keyClicks(low.lineEdit(), "41A")
        QTest.keyClick(low.lineEdit(), QtCore.Qt.Key_Return)
        self.assertEqual(board.start_pos, 1)
        self.assertEqual(low.text(), "起 41A")
        self.assertEqual(board.polymer.inputs.slider.low, 2)

    def test_workflow_panel_pymol_http_roundtrip(self):
        cmd.reinitialize()
        server = BoardServer().start()
        self.addCleanup(server.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        panel = connected_panel(server, Path(folder.name))
        self.addCleanup(panel.close)
        panel.import_example()
        wait_until(lambda: panel.current and not panel._busy)
        self.assertIsNone(panel.last_error)
        board = panel.contig_board
        self.assertFalse(panel.advanced_edit_section.isChecked())
        self.assertEqual(len(board.tracks), 3)
        self.assertEqual(cmd.count_atoms(panel.bridge.objects[panel.current]), 14)
        self.click_block(board, 0, 0)
        slider = board.polymer.inputs.slider
        self.drag(slider, slider.position(1), slider.position(2), release=False)
        QTest.qWait(90)
        self.assertEqual(cmd.count_atoms("sele"), 3)
        QTest.mouseRelease(slider, QtCore.Qt.LeftButton, pos=QtCore.QPoint(slider.position(3), 12))
        self.assertEqual(panel.selection.text(), "chain A and resi 3-4")
        self.assertEqual(cmd.count_atoms("sele"), 2)
        for role in ("backbone", "free", "fixed", "hotspot"):
            revision = board.revision
            board.polymer.buttons[role].click()
            wait_until(lambda: "edit" not in panel._busy_domains)
            self.assertIsNone(panel.last_error)
            self.assertGreater(board.revision, revision)
            self.assertEqual((board.start_pos, board.end_pos), (2, 3))
            self.assertTrue(board.polymer.buttons[role].isChecked(), role)
            self.assertEqual(server.edits[-1][1]["atom_indices"], [2, 3])
        self.assertEqual(sum(route.endswith("/edit/batch") for _, route in server.requests), 4)
        self.assertFalse(panel.preview_button.isChecked())
        self.check_panel_selection_and_resize(panel, server)

    def check_panel_selection_and_resize(self, panel, server):
        board = panel.contig_board
        cmd.select("sele", "chain B and resi 2-3")
        wait_until(lambda: board.active_track.chain_id == "B")
        self.assertEqual((board.active_track.chain_id, board.start_pos, board.end_pos), ("B", 1, 2))
        panel.selection.setText("chain A and resi 5-7")
        self.assertEqual((board.start_pos, board.end_pos), (4, 6))
        segment = next(i for i, b in enumerate(board.tracks[0].blocks) if b.kind == "segment")
        self.click_block(board, 0, segment)
        self.assertEqual(board.mode, "segment")
        board.inspector.length.high.setValue(32)
        board.inspector.apply.click()
        wait_until(lambda: "edit" not in panel._busy_domains)
        self.assertIsNone(panel.last_error)
        self.assertEqual([op for op, _ in server.edits[-2:]], ["delete", "segments"])
        self.assertEqual(server.edits[-1][1]["atom_index"], 4)
        self.assertEqual(board.mode, "segment")
        self.assertEqual(board.active_block.maximum, 32)
        self.assertEqual(cmd.count_atoms("sele"), 1)
        panel.resize(420, 800)
        board.inspector.back.click()
        board.polymer.actions["after"].click()
        QTest.qWait(50)
        self.assertEqual(panel.tabs.currentWidget().horizontalScrollBar().maximum(), 0)
        box = board.polymer.chain_type
        option = QtWidgets.QStyleOptionComboBox()
        box.initStyleOption(option)
        style = QtWidgets.QStyle
        field = box.style().subControlRect(style.CC_ComboBox, option, style.SC_ComboBoxEditField, box)
        for i in range(box.count()):
            self.assertGreaterEqual(field.width(), box.fontMetrics().horizontalAdvance(box.itemText(i)) + 4)
        panel.edit_mode.setCurrentIndex(1)
        self.assertTrue(panel.advanced_edit_section.isChecked())
        panel.advanced_edit_section.setChecked(False)
        panel.preview_button.setChecked(True)
        panel.annotation_tree.setCurrentItem(panel.annotation_tree.topLevelItem(0))
        panel.layer_edit_btn.click()
        self.assertTrue(panel.advanced_edit_section.isChecked())
        panel.clear_selection_button.click()
        self.assertEqual(board.mode, "clear")
        self.assertNotIn("sele", cmd.get_names("selections"))
