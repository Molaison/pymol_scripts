"""Refresh edited toolkit modules inside the current PyMOL process."""

import ast
import importlib
from pathlib import Path
import sys
from types import FunctionType

PACKAGE = "pymolplugins"
ROOT = Path(__file__).resolve().parents[1]

_sources = {}
running = False

# Owners whose current objects represent live data, jobs, windows or undo.
_KEEP = {
    "annotation.plugin": ("STATE", "_panel"),
    "styles.registry": ("_REGISTRY",),
    "host.updater_widgets": ("_controller",),
    "host.compare_structures": ("_dialog",),
    "host.show_presets": ("_dialog",),
    "collections.plugin": ("_dialog",),
    "residues.presentation": ("_command_snapshots", "_selections"),
    "remote.ssh": ("_sessions", "_sessions_lock", "_progress_context"),
}


def remember_sources():
    for path in ROOT.rglob("*.py"):
        if path not in _sources:
            _sources[path] = path.read_bytes()


def _modules():
    for name, module in tuple(sys.modules.items()):
        if name == PACKAGE or name.startswith(PACKAGE + "."):
            filename = getattr(module, "__file__", None)
            if filename and filename.endswith(".py"):
                path = Path(filename).resolve()
                if path.is_relative_to(ROOT):
                    yield name, module, path


def _assignment_name(node):
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
        if isinstance(target, ast.Name):
            return target.id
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


def refresh(modules=""):
    """Reload edited toolkit source, or explicitly named modules on first use."""
    global running
    requested = {PACKAGE + "." + part.strip().removeprefix(PACKAGE + ".")
                 for part in str(modules).split("+") if part.strip()}
    if running:
        raise RuntimeError("Toolkit reload is already running")
    importlib.invalidate_caches()
    edited = {}
    for name, module, path in _modules():
        if name == __name__:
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
    from pymol import cmd
    keywords = getattr(cmd, "keyword", {}).copy()
    running = True
    try:
        for name, module, _, _, code in prepared:
            exec(code, vars(module))
        if {"pymolplugins.styles.presets", "pymolplugins.styles.registry"} & edited.keys():
            from pymolplugins.styles import registry
            from pymolplugins.styles.presets import PRESETS, validate_presets

            registry._REGISTRY.presets, registry._REGISTRY.lookup = validate_presets(PRESETS)
    except Exception:
        for name, module, _, _, _ in prepared:
            vars(module).clear()
            vars(module).update(snapshots[name])
        if isinstance(getattr(cmd, "keyword", None), dict):
            cmd.keyword.clear()
            cmd.keyword.update(keywords)
        raise
    finally:
        running = False

    for name, module, path, source, _ in prepared:
        for key, old in snapshots[name].items():
            new = getattr(module, key, None)
            if old is new or getattr(old, "__module__", None) != name:
                continue
            if isinstance(old, type) and isinstance(new, type) and old.__name__ == new.__name__:
                _patch_class(old, new)
            else:
                _patch_function(old, new)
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
    result = plugin.pp_reload("+".join(modules))
    remember_sources()

    from pymol.gui import get_qtwindow
    window = get_qtwindow()
    menus = getattr(window, "menudict", {})
    maintenance = menus.get("PluginQt|PymolPlugins|Maintenance")
    if maintenance is not None:
        for action in maintenance.actions():
            if action.text() == "Reload toolkit":
                action.triggered.disconnect()
                action.triggered.connect(lambda: plugin.pp_reload())
                break
    return result
