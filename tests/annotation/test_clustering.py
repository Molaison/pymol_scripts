
from collections import Counter
from importlib.util import find_spec
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

from pymolplugins.annotation.cluster_review import compile_cluster_score, rank_clusters
from pymolplugins.dataset.clustering import check_dependencies, run_cluster


class ClusterRankingTests(unittest.TestCase):
    def test_rank_by_expression_and_keep_original_row_ids(self):
        rows = [
            self.row("a", 0, ".9", "4"),
            self.row("b", 1, ".8", "1"),
            self.row("c", 2, ".1", ""),
            self.row("d", 3, ".8", "1"),
            self.row("e", 4, "3", "inf"),
        ]
        assignments = dict(a="one", b="one", c="one", d="one", e="two")
        columns = ("pair.iptm", "RMS deviation")
        score = compile_cluster_score("pair.iptm - 0.1 * `RMS deviation`", columns)
        higher = rank_clusters(reversed(rows), assignments, score)
        self.assertEqual(higher[0].members, ("b", "d", "a", "c"))
        self.assertAlmostEqual(higher[0].score, .7)
        self.assertIsNone(higher[1].score)
        lower = rank_clusters(rows, assignments, score, higher=False)
        self.assertEqual(lower[0].members, ("a", "b", "d", "c"))
        self.assertEqual(rank_clusters(rows, assignments, None)[0].members, ("a", "b", "c", "d"))

    def test_rejects_non_arithmetic_and_unknown_columns(self):
        for expression in ("unknown", "round(score)", "score > 1", "score ** 2", "score[0]", "`score"):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                compile_cluster_score(expression, ("score",))
        score = compile_cluster_score("4 / (score - 1)", ("score",))
        self.assertIsNone(score({"score": "1"}))

    def row(self, identifier, ordinal, iptm, rmsd):
        return SimpleNamespace(id=identifier, ordinal=ordinal, display_name=identifier,
                               metadata={"pair.iptm": iptm, "RMS deviation": rmsd})


def _write_complex(path, residues, ligand_name, ligand_x):
    atoms = [("ATOM", "CA", name, chain, number, insertion, x, "C")
             for name, chain, number, insertion, x in residues]
    atoms.extend(("HETATM", "C1", ligand_name, "Z", number, " ", x, "C")
                 for number, x in enumerate(ligand_x, 1))
    lines = [f"{record:<6}{serial:5d} {atom:^4s} {name:3s} {chain}{number:4d}{insertion}   "
             f"{x:8.3f}{0:8.3f}{0:8.3f}{1:6.2f}{0:6.2f}          {element:>2s}\n"
             for serial, (record, atom, name, chain, number, insertion, x, element) in enumerate(atoms, 1)]
    path.write_text("".join(lines) + "END\n", encoding="ascii")


@unittest.skipUnless(find_spec("gemmi"), "Gemmi is required for pocket coordinates")
class PocketSequenceTests(unittest.TestCase):
    def test_union_insertions_gaps_and_single_linkage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = [("ALA", "A", 10, " ", 0), ("GLY", "A", 20, "A", 20), ("VAL", "B", 10, " ", 40)]
            second = [("ALA", "A", 10, " ", 60), ("GLY", "A", 20, "A", 80), ("VAL", "B", 10, " ", 100)]
            mutated = [("SER", "A", 10, " ", 0), *first[1:]]
            _write_complex(root / "first.pdb", first, "NVP", [1, 41])
            _write_complex(root / "second.pdb", second, "T27", [81])
            _write_complex(root / "mutated.pdb", mutated, "", [])
            _write_complex(root / "gap.pdb", [mutated[0], mutated[2]], "", [])
            entries = ("first", "second", "mutated", "gap", "missing")
            records = [{"id": name, "path": str(root / f"{name}.pdb")} for name in entries]
            request = dict(method="pocket", radius=1, ligand_names="NVP, T27", records=records)
            exact = run_cluster(request)
            self.assertEqual(exact["pocket_positions"], ["A/10", "A/20A", "B/10"])
            self.assertEqual(exact["groups"], dict(first="first", second="first", mutated="mutated", gap="gap"))
            self.assertEqual(set(exact["skipped"]), {"missing"})
            near = run_cluster(dict(request, max_mismatches=1, ligand_names=""))
            self.assertEqual(Counter(near["groups"].values()), {"first": 4})
            with self.assertRaisesRegex(ValueError, "No protein.*ligand contacts"):
                run_cluster(dict(request, ligand_names="ZZZ"))

    def test_dependencies_use_only_gemmi(self):
        available = check_dependencies("pocket", True)
        self.assertTrue(available["ready"])
        self.assertEqual(set(available["available"]), {"gemmi"})
