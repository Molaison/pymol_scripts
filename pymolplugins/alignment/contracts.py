"""Stage 0 POSE alignment specifications, results, and overlay data contracts.

Pure Python data contracts (Layer 1). Must never import Qt or Layer 2 workspaces.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional, Tuple

from pymolplugins.scene.roles import CameraPolicy


OVERLAY_COLORS: Tuple[str, ...] = (
    "marine",
    "salmon",
    "forest",
    "purple",
    "orange",
    "teal",
    "violet",
    "sand",
)

COMPARISON_METHODS: Tuple[Tuple[str, str], ...] = (
    ("Sequence (align)", "align"),
    ("Structure (super)", "super"),
    ("Matching atom IDs (fit)", "fit"),
    ("Atom order (pair_fit)", "pair_fit"),
)


class AlignmentMethod(str, Enum):
    """Canonical Stage 0 rigid-alignment strategies."""

    ALIGN = "align"
    SUPER = "super"
    FIT = "fit"
    PAIR_FIT = "pair_fit"
    KABSCH_PROTEIN = "kabsch_protein"
    KABSCH_LIGAND = "kabsch_ligand"


@dataclass(frozen=True)
class AlignmentSpec:
    """Declarative Stage 0 POSE request: anchor atoms fit a matrix, move targets receive it."""

    mobile: str
    target: str
    method: str = AlignmentMethod.KABSCH_PROTEIN.value
    mobile_selection: str = "polymer.protein and name CA"
    target_selection: str = "polymer.protein and name CA"
    move_targets: Tuple[str, ...] = ()
    state: int = 1
    cascade_derived: bool = True
    camera_policy: CameraPolicy = CameraPolicy.NEVER


@dataclass(frozen=True)
class AlignmentResult:
    """Immutable Stage 0 POSE outcome returned by the alignment engine."""

    spec: AlignmentSpec
    matrix: Tuple[float, ...]
    rmsd_after: float
    rmsd_before: Optional[float] = None
    matched_atoms: int = 0
    moved_objects: Tuple[str, ...] = ()
    unit: str = "atoms"

    def summary(self) -> str:
        return f"{self.matched_atoms} {self.unit} · RMSD {self.rmsd_after:.3f} Å"


@dataclass
class ComparisonOverlay:
    """Session-local display overlay copy used by comparison views."""

    label: str
    color: str
    name: str = ""
    future: object = None
    cancel: object = None
