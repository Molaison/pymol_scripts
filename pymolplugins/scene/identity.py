"""Stable per-molecule identity tokens distinct from reusable PyMOL object names."""

from __future__ import annotations

from typing import Optional
from uuid import uuid4


IDENTITY_PROPERTY_KEY = "_pp_review_identity"


def _is_molecule_object(api, name: str) -> bool:
    """Return True iff ``name`` refers to an actual ``object:molecule`` in PyMOL."""
    if not name:
        return False
    if hasattr(api, "get_type"):
        try:
            return str(api.get_type(name) or "") == "object:molecule"
        except Exception:
            return False
    try:
        return name in set(api.get_names("objects") or ())
    except Exception:
        return False


def molecule_identity(api, name: str, *, create: bool = True) -> Optional[str]:
    """Return a stable lifetime token attached to a PyMOL molecule object.

    Returns ``None`` for non-molecule objects (CGOs, groups, named selections,
    or missing names) so callers never crash with ``CmdException`` or overwrite
    an underlying molecule's property through a selection alias.
    """
    if not _is_molecule_object(api, name):
        return None
    token = api.get_property(IDENTITY_PROPERTY_KEY, name)
    if token is None and create:
        token = uuid4().hex
        api.set_property(IDENTITY_PROPERTY_KEY, token, name)
    return token


def reset_molecule_identity(api, name: str) -> Optional[str]:
    """Mint a brand-new lifetime token on a molecule (e.g. after ``cmd.copy``)."""
    if not _is_molecule_object(api, name):
        return None
    token = uuid4().hex
    api.set_property(IDENTITY_PROPERTY_KEY, token, name)
    return token
