"""Shared selection primitives and neutral data descriptors for Layer 1 presentation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


LIPID_SELECTION = "resn POPC+POPE+POPG+POPS+DPPC+DPPE+DOPC+DOPE+DOPS+DLPC+DMPC+CHOL+CLR"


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
