"""AST-enforced architectural layer boundary and dependency-direction guards.

See ``docs/architecture_core.md`` for the 3-layer DAG specification.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, Iterable, Set, Tuple
import unittest


ROOT = Path(__file__).resolve().parents[2]
PKG_ROOT = ROOT / "pymolplugins"

LAYER_0_KERNEL = frozenset({"core", "scene"})
LAYER_1_ENGINES = frozenset(
    {
        "alignment",
        "dataset",
        "follow",
        "geometry",
        "grouping",
        "interactions",
        "navigation",
        "presentation",
        "remote",
        "residues",
        "styles",
        "worker",
    }
)
LAYER_2_WORKSPACES = frozenset(
    {
        "annotation",
        "collections",
        "host",
        "rfd4",
        "targets",
        "tasks",
    }
)
KNOWN_PACKAGES = LAYER_0_KERNEL | LAYER_1_ENGINES | LAYER_2_WORKSPACES

# Pure non-UI packages that must NEVER import Qt.
STRICT_NO_QT_PACKAGES = frozenset(
    {"core", "scene", "alignment", "geometry", "presentation", "dataset"}
)

# Frozen legacy cross-layer edges that existed before Phase 1.
# Rules:
#   - NEVER add new entries here; fix the architecture instead.
#   - Removing a legacy dependency must also remove its entry here so this set
#     strictly shrinks toward empty across Phases 2-4.
LEGACY_CROSS_LAYER_RATCHET = frozenset(
    {
        ("collections/plugin.py", "annotation", "workspace->annotation"),
        ("core/parameters.py", "host", "L0->upper"),
        ("host/compare_structures.py", "annotation", "host->annotation"),
        ("host/focus_pocket.py", "annotation", "host->annotation"),
        ("host/focus_view.py", "annotation", "host->annotation"),
        ("host/interactive_focus.py", "annotation", "host->annotation"),
        ("host/plugin.py", "annotation", "host->annotation"),
        ("host/show_presets.py", "annotation", "host->annotation"),
        ("host/wizard.py", "annotation", "host->annotation"),
        ("interactions/contact_queries.py", "annotation", "L1->L2"),
        ("interactions/controller.py", "annotation", "L1->L2"),
        ("navigation/commands.py", "targets", "L1->L2"),
        ("residues/panel.py", "host", "L1->L2"),
        ("residues/presentation.py", "annotation", "L1->L2"),
        ("rfd4/panel.py", "annotation", "workspace->annotation"),
        ("rfd4/session_history.py", "annotation", "workspace->annotation"),
        ("rfd4/tools.py", "annotation", "workspace->annotation"),
        ("styles/qt_plugin.py", "host", "L1->L2"),
        ("targets/batch_review.py", "annotation", "workspace->annotation"),
        ("targets/batch_runner.py", "annotation", "workspace->annotation"),
        ("targets/batch_sources.py", "annotation", "workspace->annotation"),
        ("targets/batch_widgets.py", "annotation", "workspace->annotation"),
    }
)


def _iter_imported_modules(path: Path) -> Iterable[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module:
                yield node.module
            for alias in node.names:
                if node.module:
                    yield f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name


def _is_qt_module(module: str) -> bool:
    parts = module.split(".")
    return any(
        part in {"Qt", "QtCore", "QtGui", "QtWidgets", "PyQt5", "PyQt6", "PySide2", "PySide6"}
        for part in parts
    )


def _collect_cross_layer_violations() -> Set[Tuple[str, str, str]]:
    violations: Set[Tuple[str, str, str]] = set()
    for path in sorted(PKG_ROOT.rglob("*.py")):
        rel = path.relative_to(PKG_ROOT).as_posix()
        if "/" not in rel:
            continue
        src = rel.split("/", 1)[0]
        for module in _iter_imported_modules(path):
            if not module.startswith("pymolplugins."):
                continue
            parts = module.split(".")
            if len(parts) < 2:
                continue
            dst = parts[1]
            if dst == src:
                continue
            if src in LAYER_0_KERNEL and dst not in LAYER_0_KERNEL:
                violations.add((rel, dst, "L0->upper"))
            elif src in LAYER_1_ENGINES and dst in LAYER_2_WORKSPACES:
                violations.add((rel, dst, "L1->L2"))
            elif src == "host" and dst == "annotation":
                violations.add((rel, dst, "host->annotation"))
            elif src in {"collections", "targets", "rfd4"} and dst == "annotation":
                violations.add((rel, dst, "workspace->annotation"))
    return violations


class LayerBoundaryTests(unittest.TestCase):
    def test_architecture_constitution_exists(self):
        doc = ROOT / "docs" / "architecture_core.md"
        self.assertTrue(doc.is_file(), f"Missing architecture spec: {doc}")

    def test_all_subpackages_are_classified_in_layers(self):
        actual = {
            entry.name
            for entry in PKG_ROOT.iterdir()
            if entry.is_dir() and not entry.name.startswith("_")
        }
        unclassified = sorted(actual - KNOWN_PACKAGES)
        self.assertEqual(
            unclassified,
            [],
            f"Unclassified subpackages under pymolplugins/: {unclassified}. "
            "Assign each subpackage to Layer 0, 1, or 2 in test_layer_boundaries.py.",
        )

    def test_scene_kernel_only_depends_on_stdlib_and_core(self):
        scene_dir = PKG_ROOT / "scene"
        self.assertTrue(scene_dir.is_dir())
        forbidden = []
        for path in sorted(scene_dir.rglob("*.py")):
            rel = path.relative_to(PKG_ROOT).as_posix()
            for module in _iter_imported_modules(path):
                if _is_qt_module(module):
                    forbidden.append((rel, module, "qt-import"))
                elif module.startswith("pymolplugins."):
                    dst = module.split(".")[1]
                    if dst not in {"scene", "core"}:
                        forbidden.append((rel, module, "non-kernel-import"))
        self.assertEqual(forbidden, [])

    def test_strict_non_ui_packages_never_import_qt(self):
        qt_violations = []
        for pkg in sorted(STRICT_NO_QT_PACKAGES):
            pkg_dir = PKG_ROOT / pkg
            if not pkg_dir.is_dir():
                continue
            for path in sorted(pkg_dir.rglob("*.py")):
                rel = path.relative_to(PKG_ROOT).as_posix()
                for module in _iter_imported_modules(path):
                    if _is_qt_module(module):
                        qt_violations.append((rel, module))
        self.assertEqual(qt_violations, [])

    def test_cross_layer_imports_never_exceed_ratchet(self):
        actual = _collect_cross_layer_violations()
        new_violations = sorted(actual - LEGACY_CROSS_LAYER_RATCHET)
        stale_ratchet = sorted(LEGACY_CROSS_LAYER_RATCHET - actual)
        self.assertEqual(
            new_violations,
            [],
            "New forbidden cross-layer imports detected (see docs/architecture_core.md):\n"
            + "\n".join(f"  {rel} -> {dst} ({kind})" for rel, dst, kind in new_violations),
        )
        self.assertEqual(
            stale_ratchet,
            [],
            "Resolved legacy violations still listed in LEGACY_CROSS_LAYER_RATCHET; "
            "remove them to tighten the ratchet:\n"
            + "\n".join(f"  {rel} -> {dst} ({kind})" for rel, dst, kind in stale_ratchet),
        )


if __name__ == "__main__":
    unittest.main()
