"""Canonical Layer 1 viewing presets and reversible view-overlay lifecycle."""

from __future__ import annotations

import csv
from functools import partial
from io import StringIO
from itertools import combinations
from string import ascii_letters, digits
from uuid import uuid4
from weakref import WeakKeyDictionary

from pymolplugins.core.parameters import as_bool, as_float
from pymolplugins.scene import molecule_identity
from pymolplugins.presentation.review_camera import camera_fixed

from pymolplugins.interactions.interface_atoms import (
    draw_atom_markers,
    draw_buried_unsatisfied,
    show_interface_sticks,
)
from .contact_network import network_depth, residue_contacts
from .membrane import MembraneNotice, draw_membrane, estimate_membrane
from .reference_style import AppearanceSnapshot, reference_color
from . import registry
from .selections import CandidateCavity, LIPID_SELECTION, POCKET_LIGAND, POCKET_PROTEIN, chain_selection


REVIEW_VIEW_COMMANDS = frozenset(
    {"pp_view", "sa_view_cartoon", "sa_view_interface", "sa_view_membrane", "sa_view_mass"}
)
QUICK_VIEWS = SHOW_PRESETS = registry.SHOW_PRESETS
_OVERVIEW_ALIASES = {
    "cartoon": (False, 0.5, False),
    "surface": (True, 0.25, False),
    "nucleic": (False, 0.5, True),
    "oligomer": (True, 0.65, False),
}
_OVERLAYS = WeakKeyDictionary()
_BASE_STATE = WeakKeyDictionary()
_CAVITY_RENDERER = {}
_REP_NAMES = (
    "lines",
    "sticks",
    "spheres",
    "cartoon",
    "ribbon",
    "surface",
    "mesh",
    "dots",
    "nonbonded",
    "labels",
)
VIEW_DEFAULT_OPTIONS = {
    "mode": "auto",
    "radius": "4",
    "scope": "nearby",
    "target_chain": "auto",
    "binder_chain": "auto",
    "surface": "0",
    "transparency": "0.5",
    "nucleic": "1",
    "cutoff": "",
    "all_interactions": "0",
    "network": "0",
    "backbone": "0",
}


def register_cavity_renderer(prepare_fn, draw_fn) -> None:
    """Register the cavity compute/draw callbacks used by ``execute_review_command``."""
    _CAVITY_RENDERER["prepare"] = prepare_fn
    _CAVITY_RENDERER["draw"] = draw_fn


def loaded_molecules(api, *, exclude=()):
    from .reconciler import active_reconciler_derived

    overlays = (
        set().union(*_OVERLAYS.get(api, {}).values())
        | active_reconciler_derived(api)
        | set(exclude)
    )
    return [
        name
        for name in api.get_names("objects")
        if name not in overlays
        and not name.startswith("_pp_focus_")
        and api.get_type(name) == "object:molecule"
    ]


def encode_review_command(name, *values):
    buffer = StringIO()
    csv.writer(buffer, lineterminator="\n").writerow(values)
    return name + " " + buffer.getvalue().rstrip("\n")


def quick_view_command(view, source, radius=VIEW_DEFAULT_OPTIONS["radius"], mass_chain=None,
                       *, surface_options=None, **interface_options):
    if view == "chain_surface":
        return show_preset_command(view, source, **(surface_options or {}))
    if view == "mass":
        return show_preset_command(view, source, binder_chain=mass_chain)
    if view == "interface":
        return show_preset_command(view, source, radius=radius, **interface_options)
    return show_preset_command(view, source)


def _chain_option(value):
    if value is None or value == "auto":
        return "auto"
    value = str(value)
    return value if value.startswith("chain:") else "chain:" + value


def show_preset_command(
    view,
    source,
    mode=VIEW_DEFAULT_OPTIONS["mode"],
    radius=VIEW_DEFAULT_OPTIONS["radius"],
    scope=VIEW_DEFAULT_OPTIONS["scope"],
    target_chain=VIEW_DEFAULT_OPTIONS["target_chain"],
    binder_chain=VIEW_DEFAULT_OPTIONS["binder_chain"],
    surface=VIEW_DEFAULT_OPTIONS["surface"],
    transparency=VIEW_DEFAULT_OPTIONS["transparency"],
    nucleic=VIEW_DEFAULT_OPTIONS["nucleic"],
    cutoff=VIEW_DEFAULT_OPTIONS["cutoff"],
    all_interactions=VIEW_DEFAULT_OPTIONS["all_interactions"],
    network=VIEW_DEFAULT_OPTIONS["network"],
    backbone=VIEW_DEFAULT_OPTIONS["backbone"],
):
    if view not in registry.SHOW_PRESETS and view not in _OVERVIEW_ALIASES:
        raise ValueError("Choose " + ", ".join(registry.SHOW_PRESETS))
    options = ()
    if view == "chain_surface":
        options = (f"transparency={transparency}",)
        if cutoff != "":
            options += (f"cutoff={_contact_cutoff(cutoff)}",)
    if view in ("interface", "mass"):
        options = (
            mode,
            radius,
            scope,
            _chain_option(target_chain),
            _chain_option(binder_chain),
        )
    if view in {"overview", "interface"}:
        if as_bool(surface):
            options += ("surface=1", f"transparency={transparency}")
        if view == "overview" and not as_bool(nucleic):
            options += ("nucleic=0",)
        if view == "interface" and as_bool(all_interactions):
            options += ("all_interactions=1",)
        depth = network_depth(network) if view == "interface" else 0
        if depth:
            options += (f"network={depth}",)
            if as_bool(backbone):
                options += ("backbone=1",)
    return encode_review_command("pp_view", view, source, *options)


def _preset_fields(name, raw):
    values = next(csv.reader([raw], strict=True, skipinitialspace=True))
    if name != "pp_view":
        source, *args = values
        return name.removeprefix("sa_view_"), source, args
    view, source, *options = values
    defaults = dict(VIEW_DEFAULT_OPTIONS)
    keys = tuple(defaults)
    if len(options) > len(keys):
        raise ValueError("Too many display preset options.")
    for index, option in enumerate(options):
        key, separator, value = option.partition("=")
        if separator and key in defaults:
            defaults[key] = value
        else:
            defaults[keys[index]] = option
    surface = defaults["surface"]
    transparency = defaults["transparency"]
    target, binder = defaults["target_chain"], defaults["binder_chain"]
    if view == "chain_surface":
        return view, source, (_surface_alpha(transparency), _contact_cutoff(defaults["cutoff"]))
    if view == "overview":
        return view, source, (as_bool(surface), _surface_alpha(transparency), as_bool(defaults["nucleic"]))
    if view == "interface":
        return view, source, (
            defaults["mode"],
            defaults["radius"],
            defaults["scope"],
            _chain_option(target),
            _chain_option(binder),
            as_bool(surface),
            _surface_alpha(transparency),
            defaults["all_interactions"],
            defaults["network"],
            defaults["backbone"],
        )
    if view == "mass":
        return view, source, (_chain_option(binder), _chain_option(target))
    return view, source, ()


def _surface_alpha(value):
    return as_float(value, minimum=0, maximum=1, name="surface transparency")


def _contact_cutoff(value):
    if value == "":
        return None
    return as_float(value, minimum=0.01, name="interchain contact distance (Å)")


def _chain_arg(source, value, api):
    if value == "auto":
        return None
    if not value.startswith("chain:"):
        raise ValueError("Chain arguments use chain:<ID> or auto")
    return chain_selection("object", source, value[6:], api).replace("{object}", source)


def _source_object(api, source):
    if source not in api.get_names("objects") or any(char in source for char in '"\\\r\n;{}'):
        raise ValueError("Choose a loaded candidate before using this preset")
    if api.get_type(source) == "object:group":
        overlays = set().union(*_OVERLAYS.get(api, {}).values())
        molecules = [
            name
            for name in api.get_object_list(f"%{source}")
            if name not in overlays and api.get_type(name) == "object:molecule"
        ]
        if len(molecules) == 1:
            source = molecules[0]
    if api.get_type(source) != "object:molecule":
        raise ValueError("This preset needs one molecular object within the candidate")
    return source


def organic_ligand(source):
    return f"%{source} and ({POCKET_LIGAND})"


def interface_partners(api, source, mode="auto", target=None, binder=None):
    """Resolve partner chains or a pocket around ligands and modified residues."""
    protein = f"%{source} and polymer.protein"
    ligand = organic_ligand(source)
    if mode == "ligand" or (mode == "auto" and binder is None and api.count_atoms(ligand)):
        wall = f"({target}) and ({POCKET_PROTEIN})" if target else f"%{source} and ({POCKET_PROTEIN})"
        pairs = [(wall, ligand)] if api.count_atoms(ligand) and api.count_atoms(wall) else []
        return pairs, ligand
    chains = api.get_chains(protein)
    if len(chains) < 2 or (target is not None and target == binder):
        return [], None
    if target is not None and binder is not None:
        return [(target, binder)], None
    if target or binder:
        chain = target or binder
        return [(chain, f"({protein}) and not ({chain})")], None
    return (
        list(
            combinations(
                (_chain_arg(source, "chain:" + value, api) for value in chains), 2
            )
        ),
        None,
    )


def _contact_sides(first, second, radius):
    left = f"({first}) and not elem H"
    right = f"({second}) and not elem H"
    return f"({left}) within {radius:g} of ({right})", f"({right}) within {radius:g} of ({left})"


def contact_residues(api, source, mode, radius, *, ligand_filter="", protein_only=False,
                     target_chain="auto", binder_chain="auto"):
    """Select whole residues at the interface using the View contact definition."""
    target = _chain_arg(source, target_chain, api)
    binder = _chain_arg(source, binder_chain, api)
    pairs, ligand = interface_partners(api, source, mode, target, binder)
    if not pairs:
        raise ValueError("No protein–ligand pair" if ligand else "No interface partners")
    if ligand_filter and ligand:
        pairs = [(protein, f"({ligand}) and ({ligand_filter})") for protein, ligand in pairs]
    sides = []
    for first, second in pairs:
        left, right = _contact_sides(first, second, float(radius))
        sides.append(f"({left})")
        if not (protein_only and ligand):
            sides.append(f"({right})")
    return "byres (" + " or ".join(sides) + ")"


def focus_candidate(api, source, mode, radius, references=(), *, interface=None):
    """Frame the requested target in the current orientation without changing its style."""
    selection = f"%{source}"
    padding = 5
    if mode == "reference":
        if not references:
            raise ValueError("No visible reference")
        selection = " or ".join(f"%{name}" for name in references)
    elif mode.startswith("chain:"):
        selection = _chain_arg(source, mode, api)
    elif mode == "ligand":
        selection = organic_ligand(source)
        padding = 3
    elif mode in ("interface", "protein", "pocket"):
        source = _source_object(api, source)
        partner_mode = {"interface": "auto", "protein": "protein", "pocket": "ligand"}[mode]
        options = interface or {}
        selection = contact_residues(
            api, source, options.get("mode", partner_mode), radius,
            target_chain=options.get("target_chain", "auto"),
            binder_chain=options.get("binder_chain", "auto"),
        )
    elif mode != "structure":
        raise ValueError("Choose a focus target")
    if not api.count_atoms(selection):
        raise ValueError("No matching atoms")
    api.zoom(selection, padding, state=-1, animate=0)


def parse_review_command(line, api):
    """Resolve and validate a local recipe against the active candidate."""
    name, raw = line.split(None, 1)
    if name not in REVIEW_VIEW_COMMANDS:
        raise ValueError(f"Unknown display command: {name}")
    view, source, args = _preset_fields(name, raw)
    if view in _OVERVIEW_ALIASES:
        args = _OVERVIEW_ALIASES[view]
        view = "overview"
    if view == "overview":
        surface, transparency, nucleic = args
        try:
            source = _source_object(api, source)
        except ValueError:
            if (
                surface
                or source not in api.get_names("objects")
                or api.get_type(source) != "object:group"
            ):
                raise
        return _show_overview, source, (surface, transparency, nucleic)
    source = _source_object(api, source)
    if view == "chain_surface":
        return _show_chain_surface, source, args
    protein = f"%{source} and polymer.protein"
    if not api.count_atoms(protein):
        raise ValueError("This preset requires protein atoms")
    if view == "membrane" and not args:
        return draw_membrane, source, (protein,)
    if view == "mass" and len(args) == 2:
        binder = _chain_arg(source, args[0], api)
        target = _chain_arg(source, args[1], api)
        if binder is None and target is None:
            chains = tuple(
                _chain_arg(source, "chain:" + chain, api)
                for chain in api.get_chains(protein)
            )
            return _show_mass, source, (chains or (protein,),)
        if binder is None:
            raise ValueError("Choose the binder chain")
        if binder is not None and binder == target:
            raise ValueError("Binder and target must be different chains")
        return _show_mass, source, (tuple(filter(None, (binder or protein, target))),)
    if view == "interface" and len(args) in (5, 7, 8, 10):
        mode, radius, scope, target_id, binder_id = args[:5]
        surface, transparency = args[5:7] or (False, 0.5)
        all_interactions = len(args) >= 8 and as_bool(args[7])
        network, backbone = (network_depth(args[8]), as_bool(args[9])) if len(args) == 10 else (0, False)
        if (
            mode not in {"auto", "protein", "ligand"}
            or radius not in {"4", "6"}
            or scope not in {"nearby", "interacting"}
        ):
            raise ValueError(
                "Choose protein or ligand, 4 or 6 Å, and nearby or interacting sidechains"
            )
        target = _chain_arg(source, target_id, api)
        binder = _chain_arg(source, binder_id, api)
        partners, ligand = interface_partners(api, source, mode, target, binder)
        if not partners:
            raise ValueError(
                "Choose a protein with a ligand or modified residue"
                if ligand
                else "Choose two different protein chains"
            )
        return _draw_interface, source, (
            f"%{source} and ({POCKET_PROTEIN})" if ligand else protein,
            partners,
            ligand,
            float(radius),
            scope,
            surface,
            transparency,
            all_interactions,
            network,
            backbone,
        )
    raise ValueError(f"Invalid arguments for {view} preset.")


def execute_review_command(line, api, *, exclusive=False, cavity_runner=None):
    source, action, compute, draw = prepare_review_command(line, api)
    if action in (_show_overview, _show_chain_surface, _draw_interface, _show_mass, draw_membrane):
        capture_review_view_base(api, source)
    followup = draw_review_view(
        api, source, action, draw, compute() if compute else None, exclusive=exclusive
    )
    if isinstance(followup, (str, MembraneNotice)):
        text = followup if isinstance(followup, str) else followup.text
        print(text.translate(str.maketrans({"Å": "A", "–": "-", "·": "|"})))
        return followup
    if isinstance(followup, CandidateCavity):
        prepare_fn = (
            cavity_runner[0]
            if cavity_runner is not None
            else _CAVITY_RENDERER.get("prepare")
        )
        draw_fn = (
            cavity_runner[1]
            if cavity_runner is not None
            else _CAVITY_RENDERER.get("draw")
        )
        if prepare_fn is None or draw_fn is None:
            return followup
        try:
            compute_cav, draw_cav = prepare_fn(api, followup)
            rendered = draw_review_view(api, source, draw_fn, draw_cav, compute_cav())
            print(rendered.status)
        except Exception as error:
            print(f"{followup.title} skipped · {error}")
    return followup


def prepare_review_command(line, api):
    """Capture PyMOL data on the UI thread and return separate compute and draw calls."""
    action, source, args = parse_review_command(line, api)
    if action is _draw_interface:
        contacts, polar_snapshot, scene = _capture_interface(api, source, *args)
        compute = partial(_compute_interface_view, contacts, polar_snapshot)
        return source, action, compute, partial(_draw_interface, api, source, *scene)
    if action is draw_membrane:
        state, calpha, markers, phosphorus, pdb, chains = _capture_membrane(
            api, source, *args
        )
        compute = partial(estimate_membrane, calpha, phosphorus, pdb, chains)
        draw = partial(
            draw_membrane,
            api,
            source,
            *args,
            state,
            calpha,
            markers,
            draw_edges=_cylinders,
        )
        return source, action, compute, draw
    return source, action, None, lambda _: action(api, source, *args)


def review_view_overlays(api, source, action=None):
    return set().union(
        *(
            names
            for (obj, recipe), names in _OVERLAYS.get(api, {}).items()
            if obj == source and (action is None or recipe is action)
        )
    )


def review_view_undoable(api, source):
    if review_view_overlays(api, source):
        return True
    snapshot = _BASE_STATE.get(api, {}).get(source)
    if snapshot is None:
        return False
    return (
        source in (api.get_names("objects") or ())
        and molecule_identity(api, source, create=False) == snapshot.identity
    )


def clear_review_view(api, source, action=None):
    """Remove the selected view overlays belonging to the given molecule."""
    overlays = _OVERLAYS.get(api, {})
    for key in tuple(overlays):
        if key[0] == source and (action is None or key[1] is action):
            for name in overlays.pop(key):
                api.delete(name)


def capture_review_view_base(api, source):
    """Remember per-atom reps/colors and settings keyed by molecule identity."""
    states = _BASE_STATE.setdefault(api, {})
    if source not in (api.get_names("objects") or ()):
        return
    live_id = molecule_identity(api, source, create=True)
    if live_id is None:
        return
    existing = states.get(source)
    if existing is not None and existing.identity == live_id:
        return
    states[source] = AppearanceSnapshot(api, source).track_view(api)


def _restore_review_view_base(api, source):
    snapshot = _BASE_STATE.get(api, {}).pop(source, None)
    if snapshot is None:
        return False
    return snapshot.restore_view(api)


def undo_review_view(api, source):
    """Clear overlays and restore the object's pre-view per-atom reps and colors."""
    clear_review_view(api, source)
    return _restore_review_view_base(api, source)


def draw_review_view(api, source, action, draw, data, *, exclusive=False):
    existing = set(api.get_names("objects"))
    overlays = _OVERLAYS.setdefault(api, {})
    key = source, action
    try:
        result = draw(data)
    except Exception:
        for name in set(api.get_names("objects")) - existing:
            api.delete(name)
        raise
    if isinstance(result, MembraneNotice) and not result.placed:
        exclusive = False
    old_overlays = set().union(
        *(
            names
            for (obj, recipe), names in overlays.items()
            if obj == source and (exclusive or recipe is action)
        )
    )
    for name in old_overlays & existing:
        api.delete(name)
    current = set(api.get_names("objects"))
    for old in list(overlays):
        if old[0] not in current or not (overlays[old] & current):
            del overlays[old]
    if current - existing:
        overlays[key] = current - existing
    return result


def _indices(source, ids):
    return f"%{source} and index " + "+".join(str(i) for i in sorted(set(ids)))


def _typed_contact_pairs(api, first, second, state, kinds=None):
    from pymolplugins.interactions.contact_queries import (
        find_pairs,
        hydrogen_bond_specs,
        salt_bridge_specs,
    )

    typed = {}
    for kind, specs in (
        ("salt_bridges", salt_bridge_specs(first, second, 4.0)),
        ("polar_contacts", hydrogen_bond_specs(first, second, 3.6)),
    ):
        typed[kind] = {
            tuple(sorted((a[1], b[1])))
            for sel1, sel2, cutoff, mode, *_ in dict.fromkeys(specs)
            for a, b in find_pairs(api, sel1, sel2, cutoff, mode, state)
        }
    typed["polar_contacts"].difference_update(typed["salt_bridges"])
    if kinds is not None:
        return {kind: pairs for kind, pairs in typed.items() if kind in kinds}
    return typed


def _capture_interactions(api, first, second, state):
    models = [api.get_model(selection, state) for selection in (first, second)]
    return _typed_contact_pairs(api, first, second, state), models


def residue_interactions(api, source, model, first_ids, second_ids, state, *, polar=True, stacking=True, kinds=None):
    """Find typed contacts between distinct residues in one coordinate model.

    Args:
        model: Heavy atoms and their bonds, as returned by ``get_model``.
        first_ids: PyMOL atom indices allowed at the first endpoint.
        second_ids: PyMOL atom indices allowed at the second endpoint.
        polar: Check donor–acceptor contacts and salt bridges.
        stacking: Fit complete rings and require an allowed atom in each ring.

    Returns:
        Atom coordinates, contact atom indices, polar pairs, salt pairs and π segments.
    """
    indices = {atom.index for atom in model.atom}
    first, second = first_ids & indices, second_ids & indices
    typed = None
    if polar and first and second:
        typed = _typed_contact_pairs(api, _indices(source, first), _indices(source, second), state, kinds)
    return residue_contacts(model, first, second, typed, stacking)


def capture_network(api, selection, state, base_contacts, depth, backbone, *, seeds=(), kinds=None):
    """Freeze native contacts on the UI thread and traverse them during geometry computation."""
    selection = f"({selection}) and not hydro"
    model = api.get_model(selection, state)
    ids = {atom.index for atom in model.atom}
    blocked = set()
    if not backbone:
        main_chain = f"({selection}) and polymer.protein and name N+CA+C+O+OXT"
        blocked = {index for _, index in api.index(main_chain)}
    typed = _typed_contact_pairs(api, selection, selection, state, kinds)
    stacking = kinds is None or "pi_stacks" in kinds

    def compute():
        base = base_contacts()
        return residue_contacts(model, ids, ids, typed, stacking, base=base,
                                seeds=base[1].union(seeds), backbone=blocked, depth=depth)

    return compute


def _cylinders(api, source, kind, pairs, color, radius, dash, *, zoom=-1):
    import numpy as np
    from pymol.cgo import CYLINDER

    body = []
    for start, end in pairs:
        start, end = np.asarray(start), np.asarray(end)
        delta = end - start
        count = max(1, round(np.linalg.norm(delta) / dash)) if dash else 1
        for i in range(count):
            a = start + delta * (i / count)
            b = start + delta * ((i + (0.53 if dash else 1)) / count)
            body.extend((CYLINDER, *a, *b, radius, *color, *color))
    if body:
        name = api.get_unused_name(f"{source}_{kind}")
        api.load_cgo([float(value) for value in body], name, zoom=zoom)
        return name


def draw_interface_contacts(api, source, coords, polar, salt, pi_pairs, names):
    polar_segments = ((coords[a], coords[b]) for a, b in sorted(polar))
    salt_segments = ((coords[a], coords[b]) for a, b in sorted(salt))
    return draw_interface_segments(api, source, polar_segments, salt_segments, pi_pairs, names)


def draw_interface_segments(api, source, polar, salt, pi_pairs, names):
    """Draw the same typed contact styles from endpoints in scene coordinates."""
    import numpy as np

    layers = {}
    for kind, pairs, color, radius, dash in (
        ("polar_contacts", polar, (0.12, 0.76, 0.69), 0.06, 0.45),
        ("salt_bridges", salt, (0.91, 0.26, 0.62), 0.13, 1.1),
    ):
        name = _cylinders(api, source, kind, pairs, color, radius, dash, zoom=0)
        if name is not None:
            names.append(name)
            layers[kind] = name
    stacks = ((np.asarray(a), np.asarray(b)) for a, b in pi_pairs)
    name = draw_atom_markers(
        api,
        source,
        "pi_stacks",
        (a + (b - a) * t for a, b in stacks for t in (0, 0.25, 0.5, 0.75, 1)),
        (0.46, 0.51, 1.0),
        0.19,
    )
    if name is not None:
        names.append(name)
        layers["pi_stacks"] = name
    return layers


def _capture_interface(api, source, protein, partners, ligand, radius, scope, surface, transparency,
                       all_interactions, network, backbone):
    from .interface_polar import capture_interface_polar

    state = api.get_object_state(source) or min(api.get_state(), api.count_states(f"%{source}"))
    proximity, snapshots = [], []
    for first, second in partners:
        left, right = _contact_sides(first, second, radius)
        # Freeze the two spatial selections once for contacts, polar capture, and draw.
        left_ids = [atom.index for atom in api.get_model(left, state).atom]
        if not left_ids:
            continue
        right_ids = [atom.index for atom in api.get_model(right, state).atom]
        left = _indices(source, left_ids)
        right = _indices(source, right_ids) if right_ids else "none"
        proximity.append((left, right))
        if not all_interactions:
            snapshots.append(_capture_interactions(api, f"byres ({left})", f"byres ({right})", state))
    if not proximity:
        raise ValueError(f"No interface atoms found within {radius:g} Å")
    focus = "byres (" + " or ".join(f"({part})" for pair in proximity for part in pair) + ")"
    if all_interactions:
        model = api.get_model(focus, state)
        ids = {atom.index for atom in model.atom}
        typed = _typed_contact_pairs(api, focus, focus, state)
        contacts = partial(residue_contacts, model, ids, ids, typed, True)
    else:
        contacts = partial(_compute_interface, snapshots)
    if network:
        contacts = capture_network(api, f"%{source}", state, contacts, network, backbone)
    pocket = ligand is not None and partners[0][0] == protein
    polar_snapshot = capture_interface_polar(api, source, state, focus, partners)
    return contacts, polar_snapshot, (
        protein,
        ligand,
        scope,
        state,
        focus,
        proximity,
        pocket,
        surface,
        transparency,
        network,
    )


def _compute_interface(snapshots):
    from .view_geometry import aromatic_rings, stacking_pairs

    coords, contacts = {}, set()
    polar, salt, pi_pairs = set(), set(), []
    for typed, models in snapshots:
        coords.update({atom.index: atom.coord for model in models for atom in model.atom})
        polar.update(typed["polar_contacts"])
        salt.update(typed["salt_bridges"])
        for start, end, ids1, ids2 in stacking_pairs(
            *(aromatic_rings(model) for model in models)
        ):
            pi_pairs.append((start, end))
            contacts.update(ids1 + ids2)
    for a, b in polar | salt:
        contacts.update((a, b))
    return coords, contacts, polar, salt, pi_pairs


def _compute_interface_view(contacts, polar_snapshot):
    from .interface_polar import find_buried_unsatisfied

    return contacts(), find_buried_unsatisfied(polar_snapshot)


def _draw_interface(
    api, source, protein, ligand, scope, state, focus, proximity, pocket, surface, transparency, network, data
):
    from pymol import util

    (coords, contacts, polar, salt, pi_pairs), buried = data
    endpoints = _indices(source, contacts) if contacts else "none"
    frame = f"({focus}) or (byres ({endpoints}))" if network else focus
    residues = frame if scope == "nearby" else f"byres ({endpoints})"
    buried_atoms = _indices(source, buried) if buried else "none"
    api.show("cartoon", f"%{source} and polymer.protein")
    if ligand is None:
        util.cbc(protein, _self=api)
    api.hide("sticks", protein)
    sticks = show_interface_sticks(
        api, f"({residues}) and ({protein})", endpoints, buried_atoms
    )
    if network:
        extra = f"(byres ({endpoints})) and not polymer.protein and not hydro"
        api.show("sticks", extra)
        api.show("nonbonded", extra)
        util.cnc(extra, _self=api)
    util.cnc(sticks, _self=api)
    if ligand:
        api.show("sticks", ligand)
        api.color("yellow", f"({ligand}) and elem C")
        util.cnc(ligand, _self=api)
    draw_interface_contacts(api, source, coords, polar, salt, pi_pairs, [])
    draw_buried_unsatisfied(api, source, buried.values())
    if surface:
        _surface_overlay(api, source, f"({focus}) and ({protein})", state, transparency, "interface")
    if not camera_fixed.get():
        api.zoom(frame, 5, state=state)
    print(
        f"Interface: {len(polar)} polar contacts, {len(salt)} salt bridges, {len(pi_pairs)} π stacks"
    )
    print(f"Interface: {len(buried)} buried unsatisfied polar atoms (orange spheres)")

    def capture(renderer):
        if pocket:
            return renderer.capture_cavity(api, protein, ligand, state)
        return renderer.capture_interface_cavity(api, source, proximity, state)

    return CandidateCavity(
        "Interface cavity", f"{source}_{uuid4().hex[:12]}", capture, interface=True
    )


def _tmdet_pdb(api, source, protein, state):
    chains = api.get_chains(protein)
    if all(len(chain) == 1 for chain in chains):
        return api.get_pdbstr(protein, state=state), {}
    symbols = ascii_letters + digits
    if len(chains) > len(symbols):
        raise ValueError("Too many chains for local TmDet PDB staging")
    rows = []
    mapping = dict(zip(symbols, chains))
    for symbol, chain in mapping.items():
        selection = _chain_arg(source, "chain:" + chain, api)
        rows.extend(
            line[:21] + symbol + line[22:]
            for line in api.get_pdbstr(selection, state=state).splitlines()
            if line.startswith(("ATOM  ", "HETATM"))
        )
        rows.append("TER")
    return "\n".join(rows + ["END", ""]), mapping


def _capture_membrane(api, source, protein):
    state = api.get_object_state(source)
    calpha = api.get_model(f"({protein}) and name CA", state).atom
    markers = api.get_model(
        f"({protein}) and resn ARG+LYS+TYR+TRP and not elem H", state
    ).atom
    phosphorus = [
        atom.coord
        for atom in api.get_model(f"%{source} and ({LIPID_SELECTION}) and elem P", state).atom
    ]
    try:
        pdb, chains = _tmdet_pdb(api, source, protein, state)
    except ValueError:
        pdb, chains = "", {}
    return state, calpha, markers, phosphorus, pdb, chains


def _show_mass(api, source, chains):
    from pymolplugins.styles.registry import StyleRegistry, _REGISTRY

    registry = _REGISTRY if api is _REGISTRY.cmd else StyleRegistry(api)
    selection = " or ".join(f"({chain})" for chain in chains)
    registry.apply("mass", selection, snapshot=False)
    for chain in chains:
        api.show("cartoon", chain)


def _surface_overlay(api, source, selection, state, transparency, label, *, show=True):
    name = api.get_unused_name(f"{source}_{label}_surface")
    api.create(name, selection, source_state=state, target_state=1, zoom=0)
    api.hide("everything", f"%{name}")
    api.set("transparency", transparency, name)
    if show:
        api.show("surface", f"%{name}")
    return name


def _show_contact_patches(api, names, cutoff):
    """Limit visibility to heavy atoms near a different chain of this object."""
    pool = api.get_unused_name("_pp_chain_heavy")
    patch = api.get_unused_name("_pp_chain_contacts")
    visible = 0
    try:
        # All copies use state 1. Exclude the original and any unrelated scene objects.
        copies = " or ".join(f"%{name}" for name in names)
        api.select(pool, f"({copies}) and not hydro", enable=0)
        for name in names:
            local = f"(%{pool} and %{name})"
            others = f"(%{pool} and not %{name})"
            count = api.select(patch, f"{local} within {cutoff} of {others}", state=1, enable=0)
            if not count:
                api.delete(name)
                continue
            # Keep the rest of the chain in the surface calculation to avoid cut faces.
            api.set("surface_mode", 2, name)
            api.set("surface_proximity", 0, name)
            api.show("surface", f"%{patch}")
            visible += 1
    finally:
        api.delete(patch)
        api.delete(pool)
    return visible


def _show_chain_surface(api, source, transparency, cutoff=None):
    """Calculate each chain's surface in isolation, including its buried faces."""
    state = api.get_object_state(source)
    if cutoff is not None and state == 0:
        state = min(api.get_state(), api.count_states(source))
    indices = {}
    carbon_colors = {}

    def collect(chain, index, elem, color):
        indices.setdefault(chain, []).append(index)
        if elem == "C":
            carbon_colors.setdefault(chain, set()).add(color)

    api.iterate_state(
        state, f"%{source} and not solvent", "collect(chain, index, elem, color)",
        space={"collect": collect},
    )
    if not indices:
        raise ValueError("No non-solvent atoms in the current state.")

    # Keep distinct input palettes. Give uniformly colored chains contrasting faces.
    palettes = {frozenset(colors) for colors in carbon_colors.values()}
    color_by_chain = len(indices) > 1 and len(palettes) <= 1
    selection = api.get_unused_name("_pp_surface_atoms")
    names = []
    for number, (chain, atoms) in enumerate(sorted(indices.items())):
        label = api.get_legal_name(chain) if chain else "blank"
        try:
            # Index lists also handle blank, case-sensitive and multi-character chain IDs.
            api.select_list(selection, source, atoms, mode="index")
            name = _surface_overlay(
                api, source, f"%{selection}", state, transparency, f"chain_{label}",
                show=cutoff is None,
            )
        finally:
            api.delete(selection)
        api.mask(f"%{name}")
        if color_by_chain:
            api.set("surface_color", reference_color(number), name)
        names.append(name)
    visible = len(names) if cutoff is None else _show_contact_patches(api, names, cutoff)
    api.hide("surface", f"%{source}")
    if not visible:
        return f"No interchain contacts within {cutoff:g} Å for {source}."


def _show_overview(api, source, surface, transparency, nucleic):
    from pymol import util

    target = f"%{source}"
    api.hide("everything", target)
    api.show("cartoon", target + " and polymer")
    api.show("sticks", target + " and not polymer and not solvent")
    util.cbc(target, _self=api)
    if nucleic and api.count_atoms(target + " and polymer.nucleic"):
        api.show("sticks", target + " and polymer.nucleic")
        util.cnc(target + " and polymer.nucleic", _self=api)
    if surface:
        _surface_overlay(
            api,
            source,
            target + " and not solvent",
            api.get_object_state(source),
            transparency,
            "overview",
        )
