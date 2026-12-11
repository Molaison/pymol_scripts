"""Match a picked set of atom or residue sites across review structures."""

from collections import defaultdict
from concurrent.futures import CancelledError
from uuid import uuid4

from pymolplugins.presentation.presets import _indices, residue_interactions
from pymolplugins.scene.signatures import molecule_signature

from .pocket_variants import LIGAND, PRIMARY_HEAVY, PROTEIN


def _atom_indices(api, selection):
    return {index for _, index in api.index(selection)}


def _site(atom, ligands):
    return atom.segi, atom.chain, atom.resi, atom.index in ligands


def _atom_label(atom, ligand):
    return atom.name, atom.symbol, atom.resn if ligand else ""


def _active_indices(api, source):
    selected = api.index("?sele")
    layer = getattr(api.get_wizard(), "layer", None)
    indices = {index for name, index in selected if name == source}
    if (getattr(layer, "source", None) != source or layer.source_hidden
            or layer.source_signature != molecule_signature(api, source)):
        return indices
    for name, index in selected:
        original = layer.copy_indices.get(name, {}).get(index)
        if original is not None:
            indices.add(original)
    if not selected:
        indices = _atom_indices(api, layer.focus_selection)
    return indices


def capture_query(api, source, *, whole_residues, partner, polar, stacking):
    """Freeze the current PyMOL selection as candidate-independent site keys."""
    message = "Select atoms or residues in the current candidate first."
    indices = _active_indices(api, source)
    if not indices:
        raise ValueError(message)
    state = api.get_object_state(source)
    picked = _indices(source, indices)
    scope = f"(byres ({picked})) and not hydro and not solvent"
    atoms = api.get_model(scope, state).atom
    ligands = _atom_indices(api, f"({scope}) and {LIGAND}")
    selected, residues = defaultdict(set), defaultdict(set)
    for atom in atoms:
        key = _site(atom, ligands)
        label = _atom_label(atom, key[-1])
        residues[key].add(label)
        if atom.index in indices:
            selected[key].add(label)
    if not selected:
        raise ValueError(message)
    sites = {key: None if whole_residues or labels == residues[key] else labels for key, labels in selected.items()}
    return {"sites": sites, "partner": partner, "polar": polar, "stacking": stacking}


def interactions_in_row(api, source, query, state=1):
    """Return polar and stacking counts, or None when no selected site maps."""
    scope = f"%{source} and {PRIMARY_HEAVY} and not hydro and not solvent"
    model = api.get_model(scope, state)
    if not model.atom:
        raise ValueError("The structure has no heavy atoms in its first model.")
    ligands = _atom_indices(api, f"({scope}) and {LIGAND}")
    sites = query["sites"]
    selected = set()
    for atom in model.atom:
        key = _site(atom, ligands)
        if key in sites and (sites[key] is None or _atom_label(atom, key[-1]) in sites[key]):
            selected.add(atom.index)
    if not selected:
        return None
    partner = query["partner"]
    if partner == "ligand":
        other = ligands
    elif partner == "protein":
        other = _atom_indices(api, f"({scope}) and {PROTEIN}")
    elif partner == "selection":
        other = selected
    else:
        other = {atom.index for atom in model.atom}
    _, _, polar, salts, stacks = residue_interactions(api, source, model, selected, other, state,
                                                       polar=query["polar"], stacking=query["stacking"])
    return len(polar) + len(salts), len(stacks)


def interactions_in_file(api, path, query):
    name = f"_sa_interaction_{uuid4().hex[:12]}"
    try:
        api.load(path, name, quiet=1, zoom=0)
        return interactions_in_row(api, name, query)
    finally:
        api.delete(name)


def scan_interaction_rows(entries, path_for, settings, query, workers, cancel, progress):
    from .pocket_jobs import WorkerStartupError

    matches, failed = {}, {}
    unmapped = 0
    try:
        for checked, entry in enumerate(entries, 1):
            if cancel.is_set():
                raise CancelledError()
            try:
                path = path_for(entry, cancel)
                result = workers.find_interactions(settings, query, path, cancel)
            except WorkerStartupError:
                raise
            except (OSError, RuntimeError, ValueError) as error:
                if cancel.is_set():
                    raise CancelledError() from error
                failed[entry.id] = str(error) or type(error).__name__
            else:
                if result is None:
                    unmapped += 1
                elif any(result):
                    matches[entry.id] = result
            progress(checked)
    finally:
        workers.close(cancel=cancel.is_set())
    return matches, unmapped, failed
