"""Pure structure-file annotation header I/O (PDB REMARK & mmCIF comment)."""

from __future__ import annotations

import datetime
import gzip
import os
import re
from typing import Dict, Iterator, List

from pymolplugins.core.windows_paths import windows_long_path


OBJECT_PREFIX = "sa"
REMARK_PREFIX = "REMARK 950 PYMOL_ANNOTATOR"


def split_values(values_text: str) -> List[str]:
    """Split comma/semicolon/newline-separated label values with deduplication."""
    tokens = re.split(r"[,;\n\r]+", values_text or "")
    values = [token.strip() for token in tokens if token.strip()]
    deduped = []
    seen = set()
    for value in values:
        if value not in seen:
            seen.add(value)
            deduped.append(value)
    return deduped


def sanitize_token(text: str, fallback: str) -> str:
    sanitized = re.sub(r"[^0-9A-Za-z_]+", "_", (text or "").strip()).strip("_")
    return sanitized or fallback


def normalize_label_key(label_name: str) -> str:
    return sanitize_token(label_name, "label").lower()


def derive_object_name(filename: str, *, prefix: str = OBJECT_PREFIX) -> str:
    """Build a PyMOL-friendly object name from a file path.

    PyMOL hides names that start with '_' in the object panel, so normalize
    everything to an alphanumeric/underscore token that never begins with '_'.
    """
    base_name = os.path.basename(filename)
    lower_name = base_name.lower()
    for ext in (".pdb.gz", ".cif.gz", ".pdb", ".cif"):
        if lower_name.endswith(ext):
            base_name = base_name[: -len(ext)]
            lower_name = lower_name[: -len(ext)]
            break

    starts_with_underscore = base_name.startswith("_")
    sanitized = re.sub(r"[^0-9A-Za-z_]+", "_", base_name).strip("_")

    if not sanitized:
        sanitized = prefix

    if sanitized[0].isdigit():
        sanitized = f"{prefix}_{sanitized}"

    if starts_with_underscore:
        sanitized = f"{prefix}_{sanitized}"

    return f"{prefix}_{sanitized}"


def read_text_file(path: str) -> str:
    resolved = windows_long_path(path)
    if resolved.lower().endswith(".gz"):
        with gzip.open(resolved, "rt", encoding="utf-8", errors="replace", newline="") as fh:
            return fh.read()
    with open(resolved, "rt", encoding="utf-8", errors="replace", newline="") as fh:
        return fh.read()


def iter_text_file_lines(path: str) -> Iterator[str]:
    """Yield decoded structure lines without retaining the complete file."""
    resolved = windows_long_path(path)
    opener = gzip.open if resolved.lower().endswith(".gz") else open
    with opener(
        resolved,
        "rt",
        encoding="utf-8",
        errors="replace",
        newline="",
    ) as handle:
        yield from handle


def write_text_file(path: str, text: str) -> None:
    resolved = windows_long_path(path)
    if resolved.lower().endswith(".gz"):
        with gzip.open(resolved, "wt", encoding="utf-8", newline="") as fh:
            fh.write(text)
        return
    with open(resolved, "wt", encoding="utf-8", newline="") as fh:
        fh.write(text)


def strip_existing_pdb_remark(lines: List[str], label_key: str) -> List[str]:
    prefix = f"{REMARK_PREFIX} {label_key}="
    return [line for line in lines if not line.startswith(prefix)]


def strip_existing_cif_comment(lines: List[str], label_key: str) -> List[str]:
    """Remove existing PYMOL_ANNOTATOR comment for the given label_key."""
    prefix = f"# PYMOL_ANNOTATOR {label_key}="
    return [line for line in lines if not line.startswith(prefix)]


def read_pdb_annotations(path: str) -> Dict[str, str]:
    """Read all PYMOL_ANNOTATOR remarks from a PDB file."""
    result = {}
    pattern = re.compile(
        rf"^{re.escape(REMARK_PREFIX)}\s+([^=\s]+)=(.*?)(?:\s+ts=\S+)?\s*$"
    )
    for line in iter_text_file_lines(path):
        match = pattern.match(line)
        if match:
            result[match.group(1)] = match.group(2)
    return result


def read_cif_annotations(path: str) -> Dict[str, str]:
    """Read all PYMOL_ANNOTATOR comments from a CIF file."""
    result = {}
    pattern = re.compile(
        rf"^#\s*{re.escape(REMARK_PREFIX.split()[-1])}\s+([^=\s]+)=(.*?)(?:\s+ts=\S+)?\s*$"
    )
    for line in iter_text_file_lines(path):
        match = pattern.match(line)
        if match:
            result[match.group(1)] = match.group(2)
    return result


def has_annotation_fast(path: str, label_key: str) -> bool:
    """Fast check if a structure file has a specific annotation."""
    try:
        resolved = windows_long_path(path)
        lower = resolved.lower()
        pdb_marker = f"{REMARK_PREFIX} {label_key}="
        cif_marker = f"# PYMOL_ANNOTATOR {label_key}="

        if lower.endswith(".gz"):
            with gzip.open(resolved, "rt", encoding="utf-8", errors="replace") as fh:
                content = fh.read(512 * 1024)
                if pdb_marker in content:
                    return True
                if lower.endswith(".cif.gz") and cif_marker in content:
                    return True
                if lower.endswith(".cif.gz"):
                    rest = fh.read()
                    if cif_marker in rest:
                        return True
        else:
            if lower.endswith(".pdb"):
                with open(resolved, "rt", encoding="utf-8", errors="replace") as fh:
                    content = fh.read(256 * 1024)
                    return pdb_marker in content
            with open(resolved, "rt", encoding="utf-8", errors="replace") as fh:
                content = fh.read()
                return cif_marker in content
        return False
    except Exception:
        return False


def write_pdb_annotation(path: str, label_key: str, label_value: str) -> None:
    text = read_text_file(path)
    has_trailing_newline = text.endswith("\n")
    lines = strip_existing_pdb_remark(text.splitlines(keepends=True), label_key)

    timestamp = datetime.datetime.now().isoformat(timespec="seconds")
    remark = f"{REMARK_PREFIX} {label_key}={label_value} ts={timestamp}\n"

    insert_at = len(lines)
    for idx in range(len(lines) - 1, -1, -1):
        stripped = lines[idx].strip()
        if stripped == "END" or stripped == "ENDMDL":
            insert_at = idx
            break
    lines.insert(insert_at, remark)

    out = "".join(lines)
    if has_trailing_newline and not out.endswith("\n"):
        out += "\n"
    write_text_file(path, out)


def write_cif_annotation(path: str, label_key: str, label_value: str) -> None:
    """Write annotation as a CIF comment to avoid breaking strict parsers."""
    text = read_text_file(path)
    has_trailing_newline = text.endswith("\n")
    lines = strip_existing_cif_comment(text.splitlines(keepends=True), label_key)

    timestamp = datetime.datetime.now().isoformat(timespec="seconds")
    comment = f"# PYMOL_ANNOTATOR {label_key}={label_value} ts={timestamp}\n"
    lines.append(comment)

    out = "".join(lines)
    if has_trailing_newline and not out.endswith("\n"):
        out += "\n"
    write_text_file(path, out)


def annotate_structure_file(path: str, label_key: str, label_value: str) -> None:
    lower = path.lower()
    if lower.endswith(".pdb") or lower.endswith(".pdb.gz"):
        write_pdb_annotation(path, label_key, label_value)
        return
    if lower.endswith(".cif") or lower.endswith(".cif.gz"):
        write_cif_annotation(path, label_key, label_value)
        return
    raise ValueError(f"Unsupported file type: {path}")


def remove_structure_annotation(path: str, label_key: str) -> None:
    """Delete a single PYMOL_ANNOTATOR entry from a structure file (used for undo)."""
    text = read_text_file(path)
    has_trailing_newline = text.endswith("\n")
    lines = text.splitlines(keepends=True)
    lower = path.lower()
    if lower.endswith(".pdb") or lower.endswith(".pdb.gz"):
        lines = strip_existing_pdb_remark(lines, label_key)
    elif lower.endswith(".cif") or lower.endswith(".cif.gz"):
        lines = strip_existing_cif_comment(lines, label_key)
    else:
        raise ValueError(f"Unsupported file type: {path}")
    out = "".join(lines)
    if has_trailing_newline and not out.endswith("\n"):
        out += "\n"
    write_text_file(path, out)


__all__ = [
    "OBJECT_PREFIX",
    "REMARK_PREFIX",
    "annotate_structure_file",
    "derive_object_name",
    "has_annotation_fast",
    "iter_text_file_lines",
    "normalize_label_key",
    "read_cif_annotations",
    "read_pdb_annotations",
    "read_text_file",
    "remove_structure_annotation",
    "sanitize_token",
    "split_values",
    "strip_existing_cif_comment",
    "strip_existing_pdb_remark",
    "write_cif_annotation",
    "write_pdb_annotation",
    "write_text_file",
]
