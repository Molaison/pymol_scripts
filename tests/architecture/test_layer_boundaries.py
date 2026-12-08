"""AST-enforced architectural layer boundary, portability, and cycle guards.

See ``docs/architecture_core.md`` for the 3-layer DAG specification.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Set, Tuple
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

# Frozen legacy cross-layer edges at (src_file, dst_module, kind) granularity.
# Rules:
#   - NEVER add new entries here; fix the architecture instead.
#   - Removing a legacy dependency must also remove its entry here so this set
#     strictly shrinks toward empty across Phases 2-4.
LEGACY_CROSS_LAYER_RATCHET = frozenset(
    {
        ("collections/plugin.py", "pymolplugins.annotation.panel_style", "workspace->annotation"),
        ("core/parameters.py", "pymolplugins.host.completion", "L0->upper"),
        ("host/compare_structures.py", "pymolplugins.annotation.compare_scene", "host->annotation"),
        ("host/compare_structures.py", "pymolplugins.annotation.panel_style", "host->annotation"),
        ("host/focus_pocket.py", "pymolplugins.annotation.bundle_view", "host->annotation"),
        ("host/focus_pocket.py", "pymolplugins.annotation.compare_scene", "host->annotation"),
        ("host/focus_pocket.py", "pymolplugins.annotation.panel_style", "host->annotation"),
        ("host/focus_pocket.py", "pymolplugins.annotation.view_controls", "host->annotation"),
        ("host/focus_pocket.py", "pymolplugins.annotation.view_jobs", "host->annotation"),
        ("host/focus_view.py", "pymolplugins.annotation.bundle_view", "host->annotation"),
        ("host/focus_view.py", "pymolplugins.annotation.compare_scene", "host->annotation"),
        ("host/interactive_focus.py", "pymolplugins.annotation.compare_scene", "host->annotation"),
        ("host/plugin.py", "pymolplugins.annotation.plugin", "host->annotation"),
        ("host/show_presets.py", "pymolplugins.annotation.bundle_view", "host->annotation"),
        ("host/show_presets.py", "pymolplugins.annotation.panel_style", "host->annotation"),
        ("host/show_presets.py", "pymolplugins.annotation.view_controls", "host->annotation"),
        ("host/show_presets.py", "pymolplugins.annotation.view_jobs", "host->annotation"),
        ("host/wizard.py", "pymolplugins.annotation.panel_style", "host->annotation"),
        ("navigation/commands.py", "pymolplugins.targets.commands", "L1->L2"),
        ("remote/otp.py", "pymolplugins.annotation.ai_provider", "L1->L2"),
        ("residues/panel.py", "pymolplugins.host.show_presets", "L1->L2"),
        ("rfd4/panel.py", "pymolplugins.annotation.panel_style", "workspace->annotation"),
        ("rfd4/session_history.py", "pymolplugins.annotation.panel_style", "workspace->annotation"),
        ("rfd4/tools.py", "pymolplugins.annotation.panel_style", "workspace->annotation"),
        ("styles/qt_plugin.py", "pymolplugins.host.show_presets", "L1->L2"),
        ("targets/batch_review.py", "pymolplugins.annotation.review_file", "workspace->annotation"),
        ("targets/batch_widgets.py", "pymolplugins.annotation.plugin", "workspace->annotation"),
        ("targets/batch_widgets.py", "pymolplugins.annotation.qt_widgets", "workspace->annotation"),
    }
)

# Package-level strongly connected components after excluding the frozen legacy
# cross-layer ratchet edges. Must strictly shrink toward empty over time.
LEGACY_CLEAN_PACKAGE_CYCLES = frozenset(
    {
        ("host", "rfd4", "targets", "tasks"),
        ("interactions", "presentation", "remote"),
        ("residues", "styles"),
    }
)


def _file_module(path: Path) -> str:
    rel = path.relative_to(PKG_ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(["pymolplugins", *parts])


def _resolve_relative(pkg_parts: List[str], level: int, module: str | None) -> str:
    up = max(0, level - 1)
    if up > len(pkg_parts):
        base: List[str] = []
    elif up:
        base = pkg_parts[: len(pkg_parts) - up]
    else:
        base = list(pkg_parts)
    if module:
        return ".".join([*base, *module.split(".")])
    return ".".join(base)


def _iter_imported_modules(path: Path) -> Iterable[str]:
    mod = _file_module(path)
    is_pkg = path.name == "__init__.py"
    pkg_parts = mod.split(".") if is_pkg else mod.split(".")[:-1]
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    import_module_aliases: Set[str] = {"import_module"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "importlib":
            for alias in node.names:
                if alias.name == "import_module":
                    import_module_aliases.add(alias.asname or alias.name)

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                if node.module:
                    yield _resolve_relative(pkg_parts, node.level, node.module)
                else:
                    for alias in node.names:
                        if alias.name != "*":
                            yield _resolve_relative(pkg_parts, node.level, alias.name)
            elif node.module:
                yield node.module
                if node.module in {"pymolplugins", "pymol"}:
                    for alias in node.names:
                        if alias.name != "*":
                            yield f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.Call):
            fn = node.func
            is_import_module = (
                (isinstance(fn, ast.Attribute) and fn.attr == "import_module")
                or (isinstance(fn, ast.Name) and fn.id in import_module_aliases)
            )
            if not is_import_module:
                continue
            name_node = node.args[0] if node.args else None
            pkg_node = node.args[1] if len(node.args) >= 2 else None
            for kw in node.keywords:
                if kw.arg == "name":
                    name_node = kw.value
                elif kw.arg == "package":
                    pkg_node = kw.value
            if isinstance(name_node, ast.Constant) and isinstance(name_node.value, str):
                arg = name_node.value
                if arg.startswith("."):
                    dots = len(arg) - len(arg.lstrip("."))
                    if isinstance(pkg_node, ast.Constant) and isinstance(pkg_node.value, str):
                        base_parts = pkg_node.value.split(".")
                    else:
                        base_parts = pkg_parts
                    yield _resolve_relative(base_parts, dots, arg[dots:] or None)
                else:
                    yield arg


def _is_qt_module(module: str) -> bool:
    parts = module.split(".")
    return any(
        part
        in {"Qt", "QtCore", "QtGui", "QtWidgets", "PyQt5", "PyQt6", "PySide2", "PySide6"}
        for part in parts
    )


def _collect_cross_layer_violations() -> Set[Tuple[str, str, str]]:
    violations: Set[Tuple[str, str, str]] = set()
    for path in sorted(PKG_ROOT.rglob("*.py")):
        rel = path.relative_to(PKG_ROOT).as_posix()
        src = rel.split("/", 1)[0] if "/" in rel else "__root__"
        for module in _iter_imported_modules(path):
            if not module.startswith("pymolplugins."):
                continue
            parts = module.split(".")
            if len(parts) < 2:
                continue
            dst = parts[1]
            if dst == src or src == "__root__":
                continue
            dst_mod = ".".join(parts[:3]) if len(parts) >= 3 else module
            if src in LAYER_0_KERNEL and dst not in LAYER_0_KERNEL:
                violations.add((rel, dst_mod, "L0->upper"))
            elif src in LAYER_1_ENGINES and dst in LAYER_2_WORKSPACES:
                violations.add((rel, dst_mod, "L1->L2"))
            elif src == "host" and dst == "annotation":
                violations.add((rel, dst_mod, "host->annotation"))
            elif src in {"collections", "targets", "rfd4"} and dst == "annotation":
                violations.add((rel, dst_mod, "workspace->annotation"))
    return violations


def _package_dependency_graph(
    *, exclude_edges: Set[Tuple[str, str]] = frozenset()
) -> Dict[str, Set[str]]:
    graph: Dict[str, Set[str]] = {pkg: set() for pkg in KNOWN_PACKAGES}
    for path in sorted(PKG_ROOT.rglob("*.py")):
        rel = path.relative_to(PKG_ROOT).as_posix()
        if "/" not in rel:
            continue
        src = rel.split("/", 1)[0]
        if src not in KNOWN_PACKAGES:
            continue
        for module in _iter_imported_modules(path):
            if not module.startswith("pymolplugins."):
                continue
            parts = module.split(".")
            if len(parts) < 2:
                continue
            dst = parts[1]
            if dst != src and dst in KNOWN_PACKAGES and (src, dst) not in exclude_edges:
                graph[src].add(dst)
    return graph


def _tarjan_sccs(graph: Dict[str, Set[str]]) -> Set[Tuple[str, ...]]:
    counter = [0]
    indices: Dict[str, int] = {}
    low: Dict[str, int] = {}
    stack: List[str] = []
    on_stack: Set[str] = set()
    sccs: Set[Tuple[str, ...]] = set()

    def strongconnect(node: str) -> None:
        indices[node] = low[node] = counter[0]
        counter[0] += 1
        stack.append(node)
        on_stack.add(node)
        for neighbor in sorted(graph.get(node, ())):
            if neighbor not in indices:
                strongconnect(neighbor)
                low[node] = min(low[node], low[neighbor])
            elif neighbor in on_stack:
                low[node] = min(low[node], indices[neighbor])
        if low[node] == indices[node]:
            component: List[str] = []
            while True:
                member = stack.pop()
                on_stack.remove(member)
                component.append(member)
                if member == node:
                    break
            if len(component) > 1:
                sccs.add(tuple(sorted(component)))

    for vertex in sorted(graph):
        if vertex not in indices:
            strongconnect(vertex)
    return sccs


def _normalized_ast_dump(path: Path) -> str:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(tree.body[0].value, ast.Constant)
        and isinstance(tree.body[0].value.value, str)
    ):
        tree.body = tree.body[1:]
    return ast.dump(tree, include_attributes=False)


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

    def test_root_package_files_never_import_qt(self):
        qt_violations = []
        for path in sorted(PKG_ROOT.glob("*.py")):
            rel = path.relative_to(PKG_ROOT).as_posix()
            for module in _iter_imported_modules(path):
                if _is_qt_module(module):
                    qt_violations.append((rel, module))
        self.assertEqual(qt_violations, [])

    def test_scene_kernel_only_depends_on_stdlib_and_core(self):
        scene_dir = PKG_ROOT / "scene"
        self.assertTrue(scene_dir.is_dir())
        stdlib = set(sys.stdlib_module_names) | {"__future__"}
        forbidden = []
        for path in sorted(scene_dir.rglob("*.py")):
            rel = path.relative_to(PKG_ROOT).as_posix()
            for module in _iter_imported_modules(path):
                top = module.split(".")[0]
                if top in stdlib:
                    continue
                if module.startswith("pymolplugins."):
                    dst = module.split(".")[1]
                    if dst in {"scene", "core"}:
                        continue
                forbidden.append((rel, module))
        self.assertEqual(
            forbidden,
            [],
            "pymolplugins/scene/ must only import Python stdlib or pymolplugins.core:\n"
            + "\n".join(f"  {rel} -> {mod}" for rel, mod in forbidden),
        )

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
            + "\n".join(
                f"  {rel} -> {dst} ({kind})" for rel, dst, kind in new_violations
            ),
        )
        self.assertEqual(
            stale_ratchet,
            [],
            "Resolved legacy violations still listed in LEGACY_CROSS_LAYER_RATCHET; "
            "remove them to tighten the ratchet:\n"
            + "\n".join(
                f"  {rel} -> {dst} ({kind})" for rel, dst, kind in stale_ratchet
            ),
        )

    def test_scene_is_cycle_free_and_package_cycles_never_exceed_ratchet(self):
        legacy_pkg_edges = {
            (src_file.split("/", 1)[0], dst_mod.split(".")[1])
            for src_file, dst_mod, _ in LEGACY_CROSS_LAYER_RATCHET
        }
        raw_graph = _package_dependency_graph(exclude_edges={("core", "host")})
        for comp in _tarjan_sccs(raw_graph):
            self.assertNotIn("scene", comp)

        clean_graph = _package_dependency_graph(exclude_edges=legacy_pkg_edges)
        clean_sccs = _tarjan_sccs(clean_graph)
        for comp in clean_sccs:
            self.assertNotIn("scene", comp)
        self.assertEqual(
            clean_sccs,
            LEGACY_CLEAN_PACKAGE_CYCLES,
            f"Package cycle set changed: actual={sorted(clean_sccs)}",
        )

    def test_portable_bundle_acceptance_interface_matches_layer1_and_imports_standalone(self):
        portable = PKG_ROOT / "annotation" / "_bundle_skill" / "acceptance_interface.py"
        canonical = PKG_ROOT / "presentation" / "interface_atoms.py"
        self.assertTrue(portable.is_file())
        self.assertTrue(canonical.is_file())
        self.assertEqual(
            _normalized_ast_dump(portable),
            _normalized_ast_dump(canonical),
            "Portable acceptance_interface.py drifted from presentation/interface_atoms.py",
        )
        # Verify the portable script imports cleanly without pymolplugins on sys.path.
        probe = (
            "import importlib.util, sys; "
            "sys.path = [p for p in sys.path if 'PymolPlugins' not in p]; "
            f"spec = importlib.util.spec_from_file_location('acceptance_interface', {str(portable)!r}); "
            "mod = importlib.util.module_from_spec(spec); "
            "spec.loader.exec_module(mod); "
            "assert hasattr(mod, 'assembly_details') and hasattr(mod, 'POSITIVE_ATOMS')"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-c", probe],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(
            result.returncode,
            0,
            f"Standalone import of acceptance_interface.py failed:\n{result.stderr}",
        )

    def test_dataset_clustering_script_is_standalone_and_runs_isolated(self):
        script = PKG_ROOT / "dataset" / "clustering.py"
        self.assertTrue(script.is_file())
        # Optional lazy runtime dependency ``gemmi`` is permitted inside functions,
        # but the script must never import ``pymolplugins`` or Qt so it can be
        # executed standalone via runpy / SSH exec().
        allowed = set(sys.stdlib_module_names) | {"__future__", "gemmi"}
        forbidden = [
            mod for mod in _iter_imported_modules(script) if mod.split(".")[0] not in allowed
        ]
        self.assertEqual(
            forbidden,
            [],
            f"dataset/clustering.py must never import pymolplugins or unexpected deps: {forbidden}",
        )
        probe = (
            "import runpy, sys; "
            "sys.path = [p for p in sys.path if 'PymolPlugins' not in p]; "
            f"ns = runpy.run_path({str(script)!r}); "
            "assert callable(ns['run_cluster']) and callable(ns['check_dependencies'])"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-c", probe],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(
            result.returncode,
            0,
            f"Standalone runpy execution of dataset/clustering.py failed:\n{result.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
