"""Review exports use the active table's row identity and path semantics."""

import json
import os
import tempfile
from dataclasses import asdict

from pymolplugins.core.windows_paths import windows_long_path
from pymolplugins.remote.ssh import SshClient, is_ssh_path
from pymolplugins.remote.ssh_worker import publish_annotations
from .path_resolver import PathResolver


def _legacy_table_fingerprint(dataset):
    """Revalidate rows for panels opened before the import fingerprint was retained."""
    from .plugin import CsvDatasetSource, _csv_file_fingerprint

    fingerprint = _csv_file_fingerprint(dataset.source_path)
    current = CsvDatasetSource(
        dataset.source_path, dataset.path_column, id_column=dataset.id_column,
        encoding=dataset.encoding, delimiter=dataset.delimiter, source_base=dataset.source_base,
    ).load()
    if (current.columns != dataset.columns or len(current.entries) != len(dataset.entries)
            or any(a.id != b.id or a.raw_values != b.raw_values
                   for a, b in zip(current.entries, dataset.entries))):
        raise ValueError("Score table changed since import. Reopen the source before syncing.")
    return fingerprint


def _publication_snapshot(store, entries, observed):
    """Read saved labels at one journal revision without changing live bindings."""
    with store._lock:
        store._refresh_if_changed_unlocked()
        if not store._events:
            return None, 0, {}
        rows = {}
        for entry_id, fields in store._by_entry.items():
            if entry_id not in entries:
                continue
            version = store._source_versions.get(entry_id) or observed.get(entry_id)
            if not version and any(token for _, token in fields):
                raise ValueError("A saved structure version could not be verified")
            labels = {name: value for (name, token), value in fields.items()
                      if token == version and name not in store._unversioned_labels}
            if labels:
                rows[entry_id] = (version, labels)
        return store._events[0]["timestamp_utc"], store._last_seq, rows


def sync_annotations(dataset, store, fingerprint, observe):
    """Publish the full saved view, independent of the current table selection."""
    source = dataset.source_path
    try:
        if dataset.source_kind == "csv" and fingerprint is None:
            fingerprint = _legacy_table_fingerprint(dataset)
        entries = {entry.id: entry for entry in dataset.entries}
        pending = store.unbound_entries(store.stored_entry_ids().intersection(entries))
        observed = observe(entries, pending) if pending else {}
        journal, sequence, labels = _publication_snapshot(store, entries, observed)
        if journal is None:
            return
        records = []
        for entry_id in sorted(labels, key=lambda key: entries[key].ordinal):
            entry = entries[entry_id]
            version, values = labels[entry_id]
            records.append({
                "entry_id": entry.id, "row_number": entry.row_number,
                "id_column": dataset.id_column, "id": entry.metadata.get(dataset.id_column, ""),
                "structure_path": entry.metadata.get("relative_path", entry.source_path)
                if dataset.source_kind == "directory" else entry.source_path,
                "source_version": version, "annotations": values,
            })
        snapshot = {
            "journal": journal, "sequence": sequence, "records": records,
            "table": asdict(fingerprint) if fingerprint is not None else None,
            "directory_ids": list(entries) if dataset.source_kind == "directory" else None,
        }
        if is_ssh_path(source):
            return SshClient(source).publish_annotations(snapshot)
        return publish_annotations(windows_long_path(source), snapshot)
    except Exception as exc:
        raise RuntimeError(
            f"Annotations saved in the journal. Could not sync annotations beside {source}: {exc}"
        ) from exc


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
