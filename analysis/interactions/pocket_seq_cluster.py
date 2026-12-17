"""Cluster PyMOL objects by sequence at a shared set of pocket positions."""

from pymol import CmdException, cmd

from collections import defaultdict
from math import isfinite
from pathlib import Path
import sys

import numpy as np

_SCRIPT = globals().get("__script__", globals().get("__file__", ""))
_ROOT = str(Path(_SCRIPT).resolve().parents[2])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from pymolplugins.dataset.clustering import _pocket_assignments


def _heavy_atom_groups(selection, state, ligand_scope):
    groups = defaultdict(list)
    for atom in cmd.get_model(f"({selection}) and not hydro", state=state).atom:
        group = atom.model if ligand_scope == "object" else ""
        groups[group].append(atom)
    return groups


def _contact_atoms(protein_atoms, ligand_atoms, radius):
    protein_xyz = np.asarray([atom.coord for atom in protein_atoms], dtype=float)
    ligand_xyz = np.asarray([atom.coord for atom in ligand_atoms], dtype=float)
    found = np.zeros(len(protein_xyz), dtype=bool)
    radius_squared = radius * radius

    # Screen with bounding boxes, then cap the size of each pairwise array.
    for start in range(0, len(ligand_xyz), 64):
        batch = ligand_xyz[start:start + 64]
        lower, upper = batch.min(axis=0) - radius, batch.max(axis=0) + radius
        inside_box = np.all((protein_xyz >= lower) & (protein_xyz <= upper), axis=1)
        candidates = np.flatnonzero(inside_box & ~found)
        for offset in range(0, len(candidates), 16384):
            indices = candidates[offset:offset + 16384]
            offsets = protein_xyz[indices, None, :] - batch
            distances_squared = np.einsum("ijk,ijk->ij", offsets, offsets)
            found[indices] = np.any(distances_squared <= radius_squared, axis=1)
    return (protein_atoms[index] for index in np.flatnonzero(found))


def _pocket_positions(protein, ligand, radius, state, ligand_scope):
    positions = {}
    proteins = _heavy_atom_groups(protein, state, ligand_scope)
    ligands = _heavy_atom_groups(ligand, state, ligand_scope)
    for group in proteins.keys() & ligands.keys():
        for atom in _contact_atoms(proteins[group], ligands[group], radius):
            positions[atom.segi, atom.chain, atom.resi] = atom.resi_number
    return tuple(sorted(positions, key=lambda key: (key[:2], positions[key], key[2])))


def _pocket_sequences(protein, objects, positions, state):
    position_set = set(positions)
    residues = {name: defaultdict(set) for name in objects}
    present = set()

    def collect(model, segi, chain, resi, resn, oneletter):
        present.add(model)
        position = (segi, chain, resi)
        if position in position_set:
            code = oneletter if oneletter not in {"", "?", "X"} else f"({resn})"
            residues[model][position].add(code)

    cmd.iterate_state(
        state, protein, "collect(model, segi, chain, resi, resn, oneletter)",
        space={"collect": collect},
    )
    missing = sorted(set(objects) - present)
    if missing:
        raise CmdException(f"No selected protein coordinates in state {state}: {', '.join(missing)}")

    sequences = {}
    for name, lookup in residues.items():
        sequence = []
        for position in positions:
            codes = lookup.get(position)
            if codes and len(codes) > 1:
                raise CmdException(f"Conflicting residue identities in {name} at {position}: {sorted(codes)}")
            sequence.append(next(iter(codes)) if codes else "-")
        sequences[name] = tuple(sequence)
    return sequences


def _cluster_sequences(sequences, max_mismatches):
    assignments = _pocket_assignments(sequences, max_mismatches, lambda: None)
    groups = defaultdict(list)
    for name, representative in assignments.items():
        groups[representative].append(name)
    return sorted((sorted(group) for group in groups.values()), key=lambda group: (-len(group), group))


def pocket_seq_cluster(
    selection="enabled", ligand="organic", radius=5.0, max_mismatches=0,
    state=1, ligand_scope="object", quiet=0,
):
    """Cluster objects by Hamming distance over the union of ligand-contact positions.

    Args:
        selection: PyMOL selection of protein atoms to compare.
        ligand: PyMOL selection identifying the small molecules.
        radius: Heavy-atom contact cutoff in Å.
        max_mismatches: Maximum Hamming distance for a single-linkage edge.
        state: Coordinate state used for contacts and sequence extraction.
        ligand_scope: ``object`` pairs ligands with protein in the same object.
            ``scene`` compares across objects with aligned atomic coordinates.
        quiet: Suppress console output when set to 1.

    Returns:
        A dict containing ordered (segi, chain, resi) positions, aligned
        sequence tokens per object, and sorted clusters of object names.
    """
    radius, max_mismatches, state, quiet = float(radius), int(max_mismatches), int(state), int(quiet)
    if not isfinite(radius) or radius <= 0:
        raise CmdException("radius must be a finite positive distance")
    if max_mismatches < 0 or state < 1:
        raise CmdException("max_mismatches must be nonnegative and state must be positive")
    if ligand_scope not in {"object", "scene"}:
        raise CmdException("ligand_scope must be object or scene")

    protein = f"({selection}) and polymer.protein"
    objects = sorted(cmd.get_object_list(protein))
    if not objects:
        raise CmdException("selection contains no protein objects")
    positions = _pocket_positions(protein, ligand, radius, state, ligand_scope)
    if not positions:
        raise CmdException(f"No protein–ligand contacts within {radius:g} Å in state {state} ({ligand_scope} scope)")
    sequences = _pocket_sequences(protein, objects, positions, state)
    clusters = _cluster_sequences(sequences, max_mismatches)
    if not quiet:
        labels = " ".join(f"{segi or '_'}/{chain or '_'}/{resi}" for segi, chain, resi in positions)
        print(f"Pocket positions ({len(positions)})  {labels}")
        for number, members in enumerate(clusters, 1):
            for name in members:
                print(f"Cluster {number}\t{name}\t{''.join(sequences[name])}")
    return {"positions": positions, "sequences": sequences, "clusters": clusters}


cmd.extend("pocket_seq_cluster", pocket_seq_cluster)
