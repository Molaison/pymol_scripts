"""Candidate alignment choices shared by first poses and reference tracks."""

from dataclasses import dataclass

from pymolplugins.alignment import (
    COMPARISON_METHODS, ligand_anchor_pairs, matched_atom_pairs, object_scope,
    selection_coordinates,
)


REGIONS = (
    ("Whole protein", "whole"), ("Single chain", "chain"),
    ("Interface · automatic partners", "interface"),
    ("Protein–protein interface", "protein"), ("Ligand pocket", "pocket"),
    ("Ligand", "ligand"), ("Motif / custom selection", "motif"),
)
METHODS = (("Rigid · all matched pairs", "rigid"), *COMPARISON_METHODS)
ATOMS = (("Cα", "ca"), ("Backbone · N, Cα, C, O", "backbone"),
         ("Heavy atoms", "heavy"), ("As selected", "all"))


@dataclass(frozen=True)
class ReviewAlignment:
    region: str = "whole"
    method: str = "rigid"
    atoms: str = "ca"
    chain: str = ""
    mobile: str = ""
    target: str = ""
    radius: float = 4.0

    def __post_init__(self):
        for field, choices in ((self.region, REGIONS), (self.method, METHODS), (self.atoms, ATOMS)):
            if field not in dict(choices).values():
                raise ValueError("Unknown alignment option")
        if not 1 <= self.radius <= 30:
            raise ValueError("Choose a contact distance between 1 and 30 Å")
        for value in (self.mobile, self.target, self.chain):
            if not isinstance(value, str) or any(c in value for c in ";\r\n"):
                raise ValueError("Enter a single selection expression")
        if self.region == "motif" and not self.mobile.strip():
            raise ValueError("Enter the motif selection for the candidate")
        if self.region == "ligand" and (self.atoms != "heavy" or self.method in ("align", "super")):
            raise ValueError("Use heavy atoms and a ligand matching method")

    def selection(self, api, name, *, target=False):
        from pymolplugins.presentation.presets import contact_residues, organic_ligand
        from pymolplugins.presentation.selections import chain_selection

        custom = (self.target or self.mobile) if target else self.mobile
        if self.region == "chain":
            region = chain_selection("object", name, self.chain, api).replace("{object}", "%" + name)
        elif self.region == "motif":
            region = custom
        elif self.region == "ligand":
            region = organic_ligand(name)
            if custom:
                region += f" and ({custom})"
        elif self.region == "whole":
            region = "polymer.protein"
        else:
            mode = {"interface": "auto", "protein": "protein", "pocket": "ligand"}[self.region]
            residues = contact_residues(api, name, mode, self.radius, ligand_filter=custom, protein_only=True)
            region = f"polymer.protein and ({residues})"
        atoms = {"ca": "polymer.protein and name CA", "backbone": "polymer.protein and name N+CA+C+O",
                 "heavy": "not hydro", "all": "all"}[self.atoms]
        return object_scope(name, f"({region}) and ({atoms})")

    def pairs(self, api, owner, reference, row_filter=""):
        mobile = self.selection(api, owner)
        if row_filter:
            mobile += f" and ({row_filter})"
        target = self.selection(api, reference, target=True)
        for label, selection in (("Candidate", mobile), ("Target", target)):
            count = api.count_atoms(selection, state=1)
            if count < 3:
                raise ValueError(f"{label} · {self.region} needs at least 3 atoms (found {count})")
        if self.region == "ligand" and self.method == "rigid":
            return ligand_anchor_pairs(selection_coordinates(api, mobile), selection_coordinates(api, target))
        method = "align" if self.method == "rigid" else self.method
        return matched_atom_pairs(api, mobile, target, owner, reference, method=method,
                                  cycles=0 if self.method == "rigid" else 5)


def saved_alignment(saved):
    """Restore per-dataset options, including the original chain-only format."""
    view = (saved or {}).get("view", {})
    if isinstance(view.get("alignment"), dict):
        try:
            return ReviewAlignment(**view["alignment"])
        except (ValueError, TypeError):
            pass
    chain = view.get("alignment_chain")
    return ReviewAlignment(region="chain", chain=chain) if isinstance(chain, str) else None
