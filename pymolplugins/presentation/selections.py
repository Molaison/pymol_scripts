"""Shared selection primitives and neutral data descriptors for Layer 1 presentation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


LIPID_SELECTION = "resn POPC+POPE+POPG+POPS+DPPC+DPPE+DOPC+DOPE+DOPS+DLPC+DMPC+CHOL+CLR"
_STANDARD_RESIDUES = "ALA+ARG+ASN+ASP+CYS+GLN+GLU+GLY+HIS+ILE+LEU+LYS+MET+PHE+PRO+SER+THR+TRP+TYR+VAL"
# PyMOL can classify a covalently incorporated HETATM residue as protein.
_MODIFIED = f"(byres (polymer.protein and hetatm and name CA and not resn {_STANDARD_RESIDUES}))"
POCKET_LIGAND = f"(organic or {_MODIFIED}) and not solvent and not ({LIPID_SELECTION})"
POCKET_PROTEIN = f"polymer.protein and not ({POCKET_LIGAND})"


@dataclass(frozen=True)
class CandidateCavity:
    """Follow-up cavity calculation request produced by interface or bundle views."""

    title: str
    identity: str
    capture: Callable
    interface: bool = False


def chain_selection(placeholder: str, object_name: str, chain: str, api) -> str:
    """Build a validated PyMOL chain selection template for ``object_name``."""
    if chain is None or chain not in api.get_chains(
        "(%s) and polymer.protein" % object_name
    ):
        raise ValueError("Choose an existing protein chain for " + placeholder)
    if any(char in chain for char in '"\\\r\n;{}'):
        raise ValueError("This chain identifier cannot be used in a command template")
    return '({' + placeholder + '}) and polymer.protein and chain "' + chain + '"'


_chain_selection = chain_selection
