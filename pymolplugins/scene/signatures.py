"""Pure PyMOL molecule state/geometry signature helpers (Layer 0, zero Qt)."""

from __future__ import annotations

from .identity import molecule_identity


def _geometry_signature(api, selection, state):
    get_bonds = getattr(api, "get_bonds", None)
    if get_bonds is not None:
        atoms = []
        api.iterate_state(
            state,
            selection,
            "record((segi, chain, resi, resn, name, elem, alt, formal_charge, vdw))",
            space={"record": atoms.append},
        )
        coords = api.get_coords(selection, state)
        geometry = (tuple(atoms), coords.tobytes() if coords is not None else None)
        return geometry, tuple(get_bonds(selection, state))

    model = api.get_model(selection, state)
    atoms = tuple(
        (
            a.segi,
            a.chain,
            a.resi,
            a.resn,
            a.name,
            a.symbol,
            a.alt,
            a.formal_charge,
            a.vdw,
            tuple(a.coord),
        )
        for a in model.atom
    )
    bonds = tuple((tuple(bond.index), bond.order) for bond in model.bond)
    return atoms, bonds


def molecule_signature(api, name):
    """Return a deterministic content/state signature for a loaded molecule."""
    state = api.get_object_state(name)
    selection = f"%{name}"
    geometry, bonds = _geometry_signature(api, selection, state)
    first = api.get_coords(selection, 1) if state != 1 else None
    return (
        molecule_identity(api, name),
        state,
        geometry,
        bonds,
        first.tobytes() if first is not None else None,
    )


__all__ = ["_geometry_signature", "molecule_signature"]
