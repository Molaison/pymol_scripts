"""In-memory endpoint token cache with legacy disk credential cleanup (zero token disk persistence)."""

from __future__ import annotations

import hashlib
from pathlib import Path
import threading
from typing import Iterable, Optional

_LOCK = threading.Lock()
_MEMORY_TOKENS: dict[str, str] = {}


def _norm_url(url: str) -> str:
    return str(url or "").strip().rstrip("/")


def credentials_dir() -> Path:
    """Return the legacy on-disk credentials directory."""
    return Path.home() / ".pymol" / "rfd4_credentials"


def credential_path(url: str) -> Path:
    """Return the legacy credential file path used by earlier plugin versions."""
    key = hashlib.sha256(_norm_url(url).encode("utf-8")).hexdigest()
    return credentials_dir() / (key + ".bin")


def clear_legacy_token_file(url: str) -> Optional[str]:
    """Remove any legacy credential file on disk for ``url``.

    Returns:
        ``None`` if removed or absent, or an error string if deletion failed.
    """
    norm = _norm_url(url)
    if not norm:
        return None
    path = credential_path(norm)
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        return f"{path}: {exc}"
    return None


def purge_all_legacy_token_files(extra_urls: Iterable[str] = ()) -> list[str]:
    """Delete all legacy ``*.bin`` credential files plus any paths for ``extra_urls``.

    Returns:
        List of error strings for any files that could not be removed (empty when clean).
    """
    errors: list[str] = []
    targets: list[Path] = []
    seen: set[Path] = set()

    cred_dir = credentials_dir()
    try:
        if cred_dir.is_dir():
            for path in sorted(cred_dir.glob("*.bin")):
                if path not in seen:
                    seen.add(path)
                    targets.append(path)
    except OSError as exc:
        errors.append(f"{cred_dir}: {exc}")

    for raw_url in extra_urls or ():
        norm = _norm_url(raw_url)
        if not norm:
            continue
        path = credential_path(norm)
        if path not in seen:
            seen.add(path)
            targets.append(path)

    for path in targets:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            errors.append(f"{path}: {exc}")

    return errors


def load_token(url: str) -> str:
    """Return the in-memory session token for ``url`` (never reads or persists disk tokens)."""
    norm = _norm_url(url)
    if not norm:
        return ""
    with _LOCK:
        return _MEMORY_TOKENS.get(norm, "")


def save_token(url: str, token: str) -> None:
    """Store ``token`` strictly in memory and delete any legacy on-disk credential file."""
    norm = _norm_url(url)
    if not norm:
        return
    # Always purge legacy on-disk credential files — tokens MUST NOT be persisted to disk.
    clear_legacy_token_file(norm)
    clean = str(token or "").strip()
    with _LOCK:
        if clean:
            _MEMORY_TOKENS[norm] = clean
        else:
            _MEMORY_TOKENS.pop(norm, None)


def clear_all_memory_tokens() -> None:
    """Clear all in-memory tokens (used on shutdown/disconnect)."""
    with _LOCK:
        _MEMORY_TOKENS.clear()
