"""Refresh edited toolkit modules inside the current PyMOL process."""

import ast
import importlib
from pathlib import Path
import sys
from types import FunctionType

# Pin the startup protocol: refresh deliberately skips this module.
from . import RELOAD_PROTOCOL

PACKAGE = "pymolplugins"
ROOT = Path(__file__).resolve().parents[1]

_sources = {}
running = False

# Owners whose current objects represent live data, jobs, windows, singletons,
# or canonical enum/contract identities that must not split across reloads.
_KEEP = {
    "core.exec_checked": ("_PENDING_EXECUTIONS", "ForeachCommandError"),
    "core.parameters": ("_completion_registrar", "_pending_completions"),
    "core.remote_hooks": ("RemoteStaleResultError", "_plip_commit_handler"),
    "core.ui_actions": ("_ACTIONS",),
    "annotation.plugin": ("STATE", "_panel", "StructureAnnotatorPanel"),
    "annotation.review_controller": ("ReviewController", "ScoreController"),
    "annotation.review_widgets": ("ScoreFooter",),
    "annotation.score_headers": ("ScoreProfileHeader",),
    "annotation.score_summary": ("ScoreSummary",),
    "annotation.state": (
        "AnnotatorState",
        "_CsvFileFingerprint",
        "_CsvPreparationCancelled",
        "_CsvRuntimeContext",
        "_MaterializationContext",
        "_ParkedManagedObject",
        "_PreparedCsvLoad",
        "_PreparedCsvPreview",
        "_PreparedDirectoryLoad",
        "_StageCoordinates",
        "_StageOutcome",
        "_StagedPathResolution",
    ),
    "styles.registry": ("_REGISTRY",),
    "scene.roles": (
        "SceneRole",
        "ReferenceViewPolicy",
        "CameraPolicy",
        "SceneObject",
        "TargetScope",
    ),
    "scene.pipeline": (
        "Stage",
        "ViewSpec",
        "OverlaySpec",
        "ObjectPresentationState",
    ),
    "dataset.model": (
        "AnnotationEntry",
        "AnnotationDataset",
        "ColumnSpec",
        "ClusterPartition",
        "Record",
        "RecordSet",
    ),
    "dataset.path_resolver": (
        "PathMappingRule",
        "PathResolverError",
    ),
    "presentation.registry": (
        "DEFAULT_VIEW_REGISTRY",
        "DEFAULT_OVERLAY_REGISTRY",
    ),
    "presentation.reconciler": ("_ACTIVE_DERIVED_BY_API", "SceneReconciler"),
    "presentation.reference_style": ("_VIEW_BASELINES", "AppearanceSnapshot"),
    "presentation.presets": ("_OVERLAYS", "_BASE_STATE", "_CAVITY_RENDERER"),
    "presentation.bundle_view": (
        "_BUNDLE_LEGENDS",
        "BundleViewRequest",
        "BundleMembraneLayer",
        "CavityRender",
    ),
    "ui.collapsible": ("CollapsibleSection",),
    "ui.compare_scene": ("_active", "CompareScene"),
    "ui.interactions": ("_WheelGuardFilter",),
    "ui.panel_style": ("ErrorBanner", "StatusLabel", "ScopeBadge", "InlineFeedbackBar", "ElidedLabel"),
    "ui.tokens": ("ThemeTokens",),
    "ui.ux_widgets": ("ActiveModeChipBar", "InlineJumpBadge", "ShortcutCheatSheetDialog"),
    "host.command_palette": ("_palette_dialog", "CommandPaletteDialog"),
    "host.updater_widgets": ("_controller",),
    "host.compare_structures": ("_dialog",),
    "host.show_presets": ("_dialog", "_SHARED_SCENE", "_SHARED_RECONCILER"),
    "collections.plugin": ("_dialog",),
    "residues.presentation": ("_command_snapshots", "_selections"),
    "remote.ssh": ("_sessions", "_sessions_lock", "_progress_context"),
}


def remember_sources():
    for path in ROOT.rglob("*.py"):
        if path not in _sources:
            _sources[path] = path.read_bytes()


def _modules():
    """Yield deduplicated toolkit modules, always preferring canonical module names."""
    by_id = {}
    for name, module in tuple(sys.modules.items()):
        if not (name == PACKAGE or name.startswith(PACKAGE + ".")):
            continue
        filename = getattr(module, "__file__", None)
        if not (filename and filename.endswith(".py")):
            continue
        path = Path(filename).resolve()
        if not path.is_relative_to(ROOT):
            continue
        mid = id(module)
        canonical = getattr(module, "__name__", None) == name
        if mid not in by_id or canonical:
            by_id[mid] = (name, module, path)
    for item in by_id.values():
        yield item


def _assignment_name(node):
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
        if isinstance(target, ast.Name):
            return target.id
    elif isinstance(node, ast.AnnAssign) and node.value is not None:
        if isinstance(node.target, ast.Name):
            return node.target.id
    return None


def _empty_state(node):
    if isinstance(node, ast.Constant):
        return node.value is None
    if isinstance(node, (ast.List, ast.Set)):
        return not node.elts
    return isinstance(node, ast.Dict) and not node.keys


def _prepare(name, module, path, source):
    tree = ast.parse(source, str(path))
    previous = ast.parse(_sources.get(path, source), str(path))
    prior = {_assignment_name(node): node for node in previous.body}
    keep = set(_KEEP.get(name.removeprefix(PACKAGE + "."), ()))
    retained = []
    for node in tree.body:
        # Note: ClassDef in _KEEP is intentionally kept in the AST so exec() builds
        # the updated class; post-exec patching applies method edits in-place onto
        # the preserved class object and restores the canonical class binding.
        var = _assignment_name(node)
        if var in vars(module) and var in prior:
            if var in keep:
                continue
            if _empty_state(node.value) and ast.dump(node) == ast.dump(prior[var]):
                continue
        retained.append(node)
    tree.body = retained
    return compile(tree, str(path), "exec")


def _patch_function(old, new):
    if isinstance(old, FunctionType) and isinstance(new, FunctionType):
        if old.__code__.co_freevars == new.__code__.co_freevars:
            old.__code__ = new.__code__
            old.__defaults__ = new.__defaults__
            old.__kwdefaults__ = new.__kwdefaults__
            old.__annotations__ = new.__annotations__
            old.__doc__ = new.__doc__
            return True
    return False


def _patch_class(old, new):
    # Existing Qt signals hold the old Python methods. Patching compatible
    # functions in place also updates bound callbacks on already-open panels.
    for key, value in vars(new).items():
        original = vars(old).get(key)
        if _patch_function(original, value):
            continue
        if isinstance(value, (staticmethod, classmethod)) and isinstance(original, type(value)):
            _patch_function(original.__func__, value.__func__)
        elif isinstance(value, property) and isinstance(original, property):
            for accessor in ("fget", "fset", "fdel"):
                _patch_function(getattr(original, accessor), getattr(value, accessor))
        elif isinstance(value, FunctionType) and original is None and "__class__" not in value.__code__.co_freevars:
            setattr(old, key, value)


def _dependency_order(edited):
    pending = dict(edited)
    ordered = []
    while pending:
        ready = []
        for name, (module, _, _) in pending.items():
            owners = {
                getattr(value, "__module__", None)
                for value in vars(module).values()
                if isinstance(value, (FunctionType, type))
            }
            if not ((owners & pending.keys()) - {name}):
                ready.append(name)
        for name in ready or [next(iter(pending))]:
            ordered.append((name, *pending.pop(name)))
    return ordered


def _sync_presentation_registries(pres_registry, old_namespace):
    old_view_ids = {spec.id for spec in old_namespace.get("BUILTIN_VIEW_SPECS", ())}
    new_view_specs = tuple(pres_registry.BUILTIN_VIEW_SPECS)
    new_view_ids = {spec.id for spec in new_view_specs}
    for removed_id in old_view_ids - new_view_ids:
        pres_registry.DEFAULT_VIEW_REGISTRY._specs.pop(removed_id, None)
    for spec in new_view_specs:
        pres_registry.DEFAULT_VIEW_REGISTRY.register(spec, replace=True)

    old_overlay_ids = {
        spec.id for spec in old_namespace.get("BUILTIN_OVERLAY_SPECS", ())
    }
    new_overlay_specs = tuple(pres_registry.BUILTIN_OVERLAY_SPECS)
    new_overlay_ids = {spec.id for spec in new_overlay_specs}
    for removed_id in old_overlay_ids - new_overlay_ids:
        pres_registry.DEFAULT_OVERLAY_REGISTRY._specs.pop(removed_id, None)
    for spec in new_overlay_specs:
        pres_registry.DEFAULT_OVERLAY_REGISTRY.register(spec, replace=True)


def _canonical_requested_name(name):
    loaded = sys.modules.get(name)
    if loaded is not None:
        canonical = getattr(loaded, "__name__", None)
        if canonical and (canonical == PACKAGE or canonical.startswith(PACKAGE + ".")):
            return canonical
    return name


def refresh(modules=""):
    """Reload edited toolkit source, or explicitly named modules on first use."""
    global running
    requested = {
        _canonical_requested_name(PACKAGE + "." + part.strip().removeprefix(PACKAGE + "."))
        for part in str(modules).split("+")
        if part.strip()
    }
    if running:
        raise RuntimeError("Toolkit reload is already running")
    importlib.invalidate_caches()
    edited = {}
    for name, module, path in _modules():
        if name == __name__:
            continue
        if not path.is_file():
            _sources.pop(path, None)
            if name in requested:
                raise FileNotFoundError(f"Module source file was removed: {path}")
            continue
        source = path.read_bytes()
        if name in requested or source != _sources.get(path, source):
            edited[name] = (module, path, source)

    missing = requested - edited.keys()
    if missing:
        raise ValueError("Modules are not loaded: " + ", ".join(sorted(missing)))
    prepared = [(name, module, path, source, _prepare(name, module, path, source))
                for name, module, path, source in _dependency_order(edited)]
    snapshots = {name: vars(module).copy() for name, module, _, _, _ in prepared}
    sys_module_snapshots = {name: sys.modules.get(name) for name, *_ in prepared}
    parent_attr_snapshots = []
    for name, *_ in prepared:
        if "." in name:
            parent_name, attr_name = name.rsplit(".", 1)
            parent_mod = sys.modules.get(parent_name)
            if parent_mod is not None:
                had_attr = hasattr(parent_mod, attr_name)
                old_attr = getattr(parent_mod, attr_name, None) if had_attr else None
                parent_attr_snapshots.append((parent_mod, attr_name, had_attr, old_attr))
    pres_registry_snapshot = None
    if "pymolplugins.presentation.registry" in edited:
        from pymolplugins.presentation import registry as pres_registry

        pres_registry_snapshot = (
            pres_registry,
            dict(pres_registry.DEFAULT_VIEW_REGISTRY._specs),
            dict(pres_registry.DEFAULT_OVERLAY_REGISTRY._specs),
        )
    from pymol import cmd
    keywords = getattr(cmd, "keyword", {}).copy()
    deferred_class_patches = []
    running = True
    try:
        for name, module, _, _, code in prepared:
            exec(code, vars(module))
            current = sys.modules.get(name)
            if current is not None and current is not module and "." in name:
                parent_name, attr_name = name.rsplit(".", 1)
                parent_mod = sys.modules.get(parent_name)
                if parent_mod is not None:
                    setattr(parent_mod, attr_name, current)
            if current is module or current is None:
                keep = set(_KEEP.get(name.removeprefix(PACKAGE + "."), ()))
                if keep:
                    for key, old in snapshots[name].items():
                        if key not in keep or getattr(old, "__module__", None) != name:
                            continue
                        new = getattr(module, key, None)
                        if (
                            old is not new
                            and isinstance(old, type)
                            and isinstance(new, type)
                            and old.__name__ == new.__name__
                        ):
                            deferred_class_patches.append((old, new))
                            setattr(module, key, old)
        if {"pymolplugins.styles.presets", "pymolplugins.styles.registry"} & edited.keys():
            from pymolplugins.styles import registry
            from pymolplugins.styles.presets import PRESETS, validate_presets

            registry._REGISTRY.presets, registry._REGISTRY.lookup = validate_presets(PRESETS)
        if "pymolplugins.presentation.registry" in edited:
            from pymolplugins.presentation import registry as pres_registry

            _sync_presentation_registries(
                pres_registry, snapshots["pymolplugins.presentation.registry"]
            )
        root_pkg = sys.modules.get(PACKAGE)
        install_hooks = getattr(root_pkg, "_install_default_hooks", None)
        if callable(install_hooks):
            install_hooks()
    except Exception:
        for name, module, _, _, _ in prepared:
            vars(module).clear()
            vars(module).update(snapshots[name])
        for name, prev_mod in sys_module_snapshots.items():
            if prev_mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = prev_mod
        for parent_mod, attr_name, had_attr, old_attr in parent_attr_snapshots:
            if had_attr:
                setattr(parent_mod, attr_name, old_attr)
            elif hasattr(parent_mod, attr_name):
                delattr(parent_mod, attr_name)
        if pres_registry_snapshot is not None:
            pres_mod, old_views, old_overlays = pres_registry_snapshot
            pres_mod.DEFAULT_VIEW_REGISTRY._specs.clear()
            pres_mod.DEFAULT_VIEW_REGISTRY._specs.update(old_views)
            pres_mod.DEFAULT_OVERLAY_REGISTRY._specs.clear()
            pres_mod.DEFAULT_OVERLAY_REGISTRY._specs.update(old_overlays)
        if isinstance(getattr(cmd, "keyword", None), dict):
            cmd.keyword.clear()
            cmd.keyword.update(keywords)
        raise
    finally:
        running = False

    for old, new in deferred_class_patches:
        _patch_class(old, new)

    for name, module, path, source, _ in prepared:
        target = sys.modules.get(name, module)
        keep = set(_KEEP.get(name.removeprefix(PACKAGE + "."), ()))
        shim_rebindings = {}
        for key, old in snapshots[name].items():
            new = getattr(target, key, None)
            if old is new or getattr(old, "__module__", None) != name:
                continue
            if isinstance(old, type) and isinstance(new, type) and old.__name__ == new.__name__:
                _patch_class(old, new)
                if key in keep and target is module:
                    setattr(module, key, old)
                elif target is not module:
                    shim_rebindings[id(old)] = (old, new)
            else:
                _patch_function(old, new)
                if target is not module and isinstance(old, FunctionType) and new is not None:
                    shim_rebindings[id(old)] = (old, new)
        if shim_rebindings:
            for mod_name, mod_obj in tuple(sys.modules.items()):
                if not (mod_name == PACKAGE or mod_name.startswith(PACKAGE + ".")):
                    continue
                if mod_obj is None or mod_obj is module or mod_obj is target:
                    continue
                mod_vars = getattr(mod_obj, "__dict__", None)
                if not isinstance(mod_vars, dict):
                    continue
                for attr_name, attr_val in tuple(mod_vars.items()):
                    replacement = shim_rebindings.get(id(attr_val))
                    if replacement is not None and attr_val is replacement[0]:
                        mod_vars[attr_name] = replacement[1]
        _sources[path] = source

    if "pymolplugins.residues.analysis" in edited:
        from pymolplugins.residues.analysis import clear_cache

        clear_cache()
    return [name for name, *_ in prepared]


def activate():
    """Activate this feature in a session started before pp_reload existed."""
    from . import plugin

    if hasattr(plugin, "pp_reload"):
        return plugin.pp_reload()

    refresh("host.plugin")
    modules = ("host.manifest", "host.help_catalog", "host.plugin",
               "residues.analysis", "residues.commands", "styles.registry")
    loaded = [name for name in modules if PACKAGE + "." + name in sys.modules]
    if loaded:
        refresh("+".join(loaded))
    return plugin.pp_reload()
