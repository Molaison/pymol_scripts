"""Review exports use the active table's row identity and path semantics."""

import json
import os
import tempfile

from pymolplugins.remote.ssh import is_ssh_path
from .path_resolver import PathResolver


def local_path_columns(state, destination, steps, get_profile):
    """Return column indexes and a read-only resolver for cross-directory exports."""
    table = state.csv_path
    if (is_ssh_path(table) or table.startswith(("//", "\\\\"))
            or state.source_base or state.stage_root or state.stage_alias):
        return (), None
    base = os.path.dirname(os.path.abspath(table))
    if os.path.normcase(base) == os.path.normcase(os.path.dirname(destination)):
        return (), None
    names = {state.dataset.path_column}
    if state.reference_column:
        names.add(state.reference_column)
    names.update(step["path_column"] for step in steps
                 if step["type"] == "object" and step["name"] != "candidate")
    columns = [i for i, name in enumerate(state.dataset.columns) if name in names]
    profile = get_profile(state.mapping_profile)
    resolver = PathResolver.from_profile(
        profile, target_format=state.mapping_target_format or profile.get("target_format", "custom"),
        wsl_distribution=state.mapping_wsl_distribution,
    )
    return columns, resolver


def export_path(raw, base, resolver):
    """Use absolute paths because the importer disallows escaping the CSV directory."""
    value = raw.strip()
    if not value or value.startswith(("/", "\\", "~", "$", "%")) or ":" in value:
        return raw
    resolution = resolver.resolve(value, source_base=base, require_exists=False)
    if (resolution.method not in ("csv-relative", "direct") or resolution.matched_rule
            or resolution.rewritten_path != value or not resolution.resolved_path):
        return raw
    expected = os.path.normpath(os.path.join(base, value))
    if os.path.normcase(expected) != os.path.normcase(resolution.resolved_path):
        return raw
    return expected.replace("\\", "/") if os.name == "nt" else expected


def write_labels(destination, dataset, annotations, later, status_key):
    """Write one JSON record per CSV row, with explicit, unique source IDs."""
    if not dataset.id_column:
        raise ValueError("Select a unique Row ID column before exporting labels")
    directory = os.path.dirname(destination)
    os.makedirs(directory, exist_ok=True)
    seen = set()
    fd, temporary = tempfile.mkstemp(dir=directory, prefix=".labels.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            for entry in dataset.entries:
                identity = entry.metadata[dataset.id_column]
                if not identity.strip() or identity in seen:
                    raise ValueError(f"Empty or duplicate {dataset.id_column} at row {entry.row_number}")
                seen.add(identity)
                labels = dict(annotations.get(entry.id, {}))
                labels.pop(status_key, None)
                record = {
                    "schema": "pymolplugins.labels/1", "id_column": dataset.id_column,
                    "id": identity, "entry_id": entry.id, "row_number": entry.row_number,
                    "annotations": labels, "review_status": "later" if entry.id in later else "",
                }
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
