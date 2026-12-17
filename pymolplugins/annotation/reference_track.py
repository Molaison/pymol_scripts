"""Per-dataset Review reference and rigid alignment in scene coordinates."""

from dataclasses import dataclass
from pathlib import Path
from typing import Optional
import re
import tempfile
from urllib.request import urlopen
from uuid import uuid4

from pymolplugins.alignment import (
    ReversiblePoseSession as ReversibleAlignment,
    ligand_anchor_pairs,
    ligand_atom_coordinates,
    object_scope as _scope,
    preserve_alignment_selections,
    protein_ca_anchor_pairs as _protein_pairs,
    selection_coordinates as _coordinates,
)
from pymolplugins.core.math3d import apply_matrix, fit_rigid_transform
from pymolplugins.core.pymol_display import display_updates
from pymolplugins.core.windows_paths import windows_long_path
from pymolplugins.presentation import (
    REFERENCE_COLORS as _REFERENCE_COLORS,
    REFERENCE_OVERLAY_TRANSPARENCY as _VIEW_OVERLAY_TRANSPARENCY,
    REFERENCE_VIEW_SETTINGS as _VIEW_SETTINGS,
    AppearanceSnapshot,
    apply_reference_finish,
    normalize_view_color,
    reference_color,
)
from pymolplugins.scene import molecule_identity
from .review_alignment import ReviewAlignment


_PDB_ID = re.compile(r"[1-9][A-Za-z0-9]{3}")
_DIRECTIONS = ("row_to_reference", "reference_to_row")
_SOURCES = ("row", "file", "pdb")
_MODES = ("auto", "protein", "ligand")


def style_reference_overlay(api, name, view, color, action):
    """Draw a reference as translucent context over the candidate's view."""
    from .review_view_presets import review_view_overlays

    apply_reference_finish(
        api,
        name,
        view,
        color,
        overlay_names=review_view_overlays(api, name, action),
        transparency=_VIEW_OVERLAY_TRANSPARENCY,
    )


@dataclass(frozen=True)
class ReferenceView:
    name: str
    label: str
    color: str
    track: Optional["ReferenceTrack"] = None


class FixedReferenceAppearance:
    """Remember the atom appearance and object-level overrides changed by View."""

    def __init__(self, api, view):
        self.view = view
        self._snapshot = AppearanceSnapshot(api, view.name, settings=_VIEW_SETTINGS)
        self.identity = self._snapshot.identity
        self.atoms = self._snapshot.atoms
        self.settings = self._snapshot.settings

    def restore(self, api, name):
        from .review_view_presets import clear_review_view

        self._snapshot.restore(
            api,
            name,
            cleanup=lambda: clear_review_view(api, name, self.view),
        )


def validate_reference_track(raw):
    """Return a normalized JSON object. An empty object turns the track off."""
    if not isinstance(raw, dict):
        raise ValueError("reference_track must be a JSON object")
    if not raw:
        return {}
    fields = {
        "source": "", "value": "", "selection": "", "row_selection": "",
        "direction": "row_to_reference", "mode": "auto",
    }
    if set(raw) - fields.keys() - {"show_in_table", "color"}:
        raise ValueError("Unknown reference track field")
    for name in fields:
        value = raw.get(name, fields[name])
        if not isinstance(value, str) or len(value) > 4096:
            raise ValueError(f"Invalid reference track {name}")
        fields[name] = value.strip()
    source, value = fields["source"], fields["value"]
    if source not in _SOURCES or not value:
        raise ValueError("Choose a CSV row, structure file, or PDB ID")
    if fields["direction"] not in _DIRECTIONS or fields["mode"] not in _MODES:
        raise ValueError("Invalid reference alignment direction or mode")
    color = normalize_view_color(raw.get("color", ""))
    if color:
        fields["color"] = color
    if "show_in_table" in raw:
        if source != "row" or type(raw["show_in_table"]) is not bool:
            raise ValueError("show_in_table must be true or false and applies only to CSV row references")
        if not raw["show_in_table"]:
            fields["show_in_table"] = False
    if source == "pdb":
        if not _PDB_ID.fullmatch(value):
            raise ValueError("Enter a four-character PDB ID")
        fields["value"] = value.upper()
    return fields


def reference_track_configs(raw):
    """Read the original single object and the ordered list in the same field."""
    if isinstance(raw, dict):
        return [raw] if raw else []
    return raw


def reference_alignment_key(config):
    return tuple(sorted((key, value) for key, value in config.items() if key not in {"show_in_table", "color"}))


def hidden_reference_rows(raw):
    """Return the source row IDs excluded from the candidate view."""
    return frozenset(config["value"] for config in reference_track_configs(raw)
                     if config["source"] == "row" and not config.get("show_in_table", True))


def validate_reference_tracks(raw):
    if isinstance(raw, dict):
        return validate_reference_track(raw)
    if not isinstance(raw, list):
        raise ValueError("reference_track must be a JSON object or an array of references")
    configs = [validate_reference_track(item) for item in raw]
    if any(not config for config in configs):
        raise ValueError("Each reference in the list must have a source")
    hidden = hidden_reference_rows(configs)
    for config in configs:
        if config["source"] == "row" and config["value"] in hidden:
            config["show_in_table"] = False
    if len({reference_alignment_key(config) for config in configs}) != len(configs):
        raise ValueError("The reference list contains a duplicate")
    if sum(config["direction"] == "row_to_reference" for config in configs) > 1:
        raise ValueError("Only one reference can use Row → reference")
    return configs


def parse_pdb_reference(text):
    match = re.fullmatch(r"\s*([1-9][A-Za-z0-9]{3})(?:\s+and\s+(.+?))?\s*", text, re.I)
    if not match:
        raise ValueError("Enter a PDB ID or a selection such as 6FZN and resn 9UY")
    return match[1].upper(), match[2] or ""


def fetch_pdb_reference(pdb_id, cache_dir):
    """Fetch a PDB entry into the Review session cache off the Qt thread."""
    if not _PDB_ID.fullmatch(pdb_id):
        raise ValueError("Invalid PDB ID")
    cache = Path(cache_dir)
    dest = cache / f"reference_{pdb_id.upper()}.cif"
    if not dest.exists():
        with urlopen(f"https://files.rcsb.org/download/{pdb_id.upper()}.cif", timeout=12) as response:
            content = response.read()
        if not content.lstrip().startswith(b"data_"):
            raise ValueError(f"RCSB returned invalid mmCIF for {pdb_id}")
        with tempfile.NamedTemporaryFile(dir=cache, suffix=".cif", delete=False) as handle:
            temporary = Path(handle.name)
        try:
            temporary.write_bytes(content)
            temporary.replace(dest)
        finally:
            temporary.unlink(missing_ok=True)
    return str(dest)


_PROTEIN_CA = "polymer.protein and name CA"


class FirstStructure:
    """Keep the first displayed pose independent of filtering and object eviction."""

    def __init__(self, api, owner, entry_id, alignment=None):
        self.entry_id = entry_id
        self.model = api.get_model(_scope(owner, _PROTEIN_CA), state=1)
        self.full_model = api.get_model(_scope(owner), state=1)
        # A resumed row may have been displayed far from its file coordinates.
        # Keep the snapshot and subsequent fits in the saved camera's frame.
        self.saved_pose = alignment
        if alignment is not None:
            for model in (self.model, self.full_model):
                for atom in model.atom:
                    atom.coord = list(apply_matrix(alignment, atom.coord))
        self.chains = tuple(dict.fromkeys(atom.chain for atom in self.model.atom))

    @staticmethod
    def _anchors(model, label, chain):
        atoms = model.atom
        if chain is not None:
            atoms = [atom for atom in atoms if atom.chain == chain]
            label += f" chain {chain or '(blank)'}"
        if len(atoms) < 3:
            raise ValueError(f"{label} needs at least three protein Cα atoms (found {len(atoms)})")
        return atoms

    def pairs(self, api, owner, options):
        if options.region in ("whole", "chain") and options.method == "rigid" and options.atoms == "ca":
            chain = options.chain if options.region == "chain" else None
            return self._ca_pairs(api, owner, _scope(owner, _PROTEIN_CA), chain)
        with display_updates(api):
            name = f"sa_first_{uuid4().hex}"
            try:
                api.load_model(self.full_model, name, state=1, zoom=0, quiet=1)
                api.disable(name)
                return options.pairs(api, owner, name)
            finally:
                api.delete(name)

    def _ca_pairs(self, api, owner, mobile, chain):
        target = self._anchors(self.model, "First structure", chain)
        atoms = self._anchors(api.get_model(mobile, state=1), "Candidate", chain)
        if len(atoms) == len(target) and all(
            (a.segi, a.chain, a.resi, a.resn, a.alt) == (b.segi, b.chain, b.resi, b.resn, b.alt)
            for a, b in zip(atoms, target)
        ):
            return [(a.coord, b.coord) for a, b in zip(atoms, target)]

        # A different residue order or numbering needs PyMOL's sequence matcher.
        name = f"sa_first_{uuid4().hex}"
        selections = []
        try:
            api.load_model(self.model, name, state=1, zoom=0, quiet=1)
            if chain is None:
                return _protein_pairs(api, mobile, _scope(name, ""), owner, name)
            # The temporary object has its own atom indices. Match exact chain
            # IDs in Python, including blank IDs and chains differing by case.
            loaded = self._anchors(api.get_model(_scope(name, ""), state=1), "First structure", chain)
            for model, anchors in ((owner, atoms), (name, loaded)):
                selection = f"{name}_{len(selections)}"
                selections.append(selection)
                api.select_list(selection, model, [a.index for a in anchors], mode="index", quiet=1)
            return _protein_pairs(api, *selections, owner, name)
        finally:
            for selection in selections:
                api.delete(selection)
            api.delete(name)


class RowReferenceAlignment(ReversibleAlignment):
    """Fit the current candidate to the first pose or an explicit reference."""

    def __init__(self):
        super().__init__()
        self.key = None
        self.summary = ""

    def sync(self, api, owner, reference, products, *, scene=None, center=True, options=None, entry_id=None):
        options = options or ReviewAlignment()
        key = None
        if owner and reference:
            identity = None if isinstance(reference, FirstStructure) else molecule_identity(api, reference)
            target_id = (reference, identity, options)
            key = (owner, molecule_identity(api, owner), entry_id, target_id)
        if key == self.key:
            return
        previous_owner = self.owner
        self.restore_transform(api)
        self.key = None
        self.summary = ""
        if key is None:
            if center and owner and owner == previous_owner:
                api.center(_scope(owner, ""), state=1, origin=0, animate=0)
            return
        first = isinstance(reference, FirstStructure)
        target = _scope(owner if first else reference)
        if first and entry_id == reference.entry_id and reference.saved_pose is not None:
            # The resumed row is the new anchor. Re-fitting two different motif
            # selections on that same row would compound the saved transform.
            matrix = reference.saved_pose
            summary = "Restored first pose"
        else:
            pairs = reference.pairs(api, owner, options) if first else options.pairs(api, owner, reference)
            rows, refs = zip(*pairs)
            fit = fit_rigid_transform(rows, refs)
            matrix = fit.matrix
            summary = f"{len(pairs)} atoms · RMSD {fit.rmsd_after:.3f} Å"
        self.owner, self.delta = owner, matrix
        try:
            self.move_products(api, owner, {owner, *products}, scene=scene)
            if center:
                api.center(target, state=1, origin=0, animate=0)
        except Exception:
            self.restore_transform(api)
            raise
        self.key = key
        self.summary = summary


class ReferenceTrack(ReversibleAlignment):
    """Own the display-only reference and reversible object transforms."""

    def __init__(self, config=None, color=_REFERENCE_COLORS[0]):
        super().__init__()
        self.config = config
        self.color = color
        self.label = ""
        self.name = self.key = None
        self.reference_identity = None
        self.protein = False

    def loaded(self, api, key):
        return (self.key == key and self.name in api.get_names("objects")
                and molecule_identity(api, self.name) == self.reference_identity)

    def suspend(self, api):
        if self.name:
            from .review_view_presets import clear_review_view

            clear_review_view(api, self.name)
        self.restore_transform(api)
        if self.name and self.loaded(api, self.key):
            api.disable(self.name)

    def clear(self, api):
        self.suspend(api)
        if (self.name in api.get_names("objects")
                and molecule_identity(api, self.name) == self.reference_identity):
            api.delete(self.name)
        self.name = self.key = None
        self.reference_identity = None

    def load(self, api, key, path, selection):
        self.clear(api)
        suffix = uuid4().hex
        source = f"sa_reference_source_{suffix}"
        name = f"sa_reference_track_{suffix}"
        try:
            api.load(windows_long_path(path), source, quiet=1, zoom=0)
            scope = _scope(source, selection)
            if api.count_atoms(scope, state=1) == 0:
                raise ValueError("The reference selection matches no atoms")
            api.create(name, scope, 1, 1, zoom=0, quiet=1)
            api.disable(name)
            self.name, self.key = name, key
            self.reference_identity = molecule_identity(api, name)
        except Exception:
            api.delete(name)
            raise
        finally:
            api.delete(source)

    def apply(self, api, owner, config, products, *, scene=None, center=True, options=None):
        self.suspend(api)
        ref_name = self.name
        ref = _scope(ref_name, "")
        protein = config["mode"] == "protein" or (
            config["mode"] == "auto" and api.count_atoms(f"{ref} and polymer.protein and name CA")
        )
        row = _scope(owner, config["row_selection"] or ("polymer.protein" if protein else "organic"))
        api.enable(ref_name)
        try:
            move_row = config["direction"] == "row_to_reference"
            if move_row and options:
                pairs = options.pairs(api, owner, ref_name, config["row_selection"])
            elif protein:
                ca = " and polymer.protein and name CA"
                pairs = _protein_pairs(api, row + ca, ref + ca, owner, ref_name)
            else:
                pairs = ligand_anchor_pairs(_coordinates(api, f"({row}) and not hydro"),
                                            _coordinates(api, f"({ref}) and not hydro"))
            rows, refs = zip(*pairs)
            fit = fit_rigid_transform(rows, refs) if move_row else fit_rigid_transform(refs, rows)
            self.owner, self.delta = owner, fit.matrix
            self.move_products(
                api,
                owner,
                {owner, *products} if move_row else {ref_name},
                scene=scene if move_row else None,
            )
            if not move_row:
                self.delta = None
            elif center:
                api.center(ref, state=1, origin=0, animate=0)
            self.protein = protein
            self.restore_view(api)
        except Exception:
            self.suspend(api)
            raise
        unit = "atoms" if move_row and options else ("Cα" if protein else "heavy atoms")
        return f"{len(pairs)} {unit} · RMSD {fit.rmsd_after:.3f} Å"

    def restore_view(self, api):
        """Restore the track's standard appearance without touching its alignment."""
        from .review_view_presets import clear_review_view

        if not self.loaded(api, self.key):
            return
        clear_review_view(api, self.name)
        ref = _scope(self.name, "")
        for key in _VIEW_SETTINGS:
            api.unset(key, self.name, quiet=1)
        api.hide("everything", ref)
        api.show("cartoon" if self.protein else "sticks", ref + (" and polymer.protein" if self.protein else ""))
        api.color(self.color, ref if self.protein else ref + " and elem C")
        if not self.protein:
            api.set("stick_radius", 0.16, self.name)
            api.set("stick_transparency", 0.25, self.name)
