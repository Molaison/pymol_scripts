"""Pure dataset view sorting, resume index resolution, and atomic delimited export."""

from __future__ import annotations

import csv
import math
import os
import tempfile
from typing import Callable, List, Optional, Sequence, Tuple

from pymolplugins.core.windows_paths import windows_long_path

from .filtering import compile_view
from .model import AnnotationEntry


def sort_entries(
    entries: Sequence[AnnotationEntry], *, column: str, descending: bool
) -> List[AnnotationEntry]:
    """Sort populated values while keeping missing or non-finite values last."""
    values = list(entries)
    if not column:
        return values
    populated: List[Tuple[object, AnnotationEntry]] = []
    missing: List[AnnotationEntry] = []
    for entry in values:
        value = entry.display_metadata.get(column)
        if value is None:
            value = entry.metadata.get(column, "")
        if value is None or value == "":
            missing.append(entry)
        else:
            populated.append((value, entry))
    try:
        numeric = [(float(value), entry) for value, entry in populated]
    except (TypeError, ValueError):
        numeric = None
    if numeric is not None:
        missing.extend(entry for value, entry in numeric if not math.isfinite(value))
        populated = [(value, entry) for value, entry in numeric if math.isfinite(value)]
    populated.sort(key=lambda item: item[0], reverse=bool(descending))
    return [entry for _value, entry in populated] + missing


def filter_and_sort_entries(
    entries: Sequence[AnnotationEntry],
    *,
    filter_text: str = "",
    sort_column: str = "",
    sort_descending: bool = False,
    hidden_ids: Sequence[str] = (),
    annotations=None,
    source_path_fn: Optional[Callable[[AnnotationEntry], str]] = None,
) -> List[AnnotationEntry]:
    """Filter navigable, error-free entries and apply optional ranking & sort."""
    columns = tuple(entries[0].metadata) if entries else ()
    predicate, ranking = compile_view(filter_text, columns, annotations=annotations)
    hidden = frozenset(hidden_ids)
    get_source_path = source_path_fn or (lambda item: item.resolved_path or item.source_path)
    visible = [
        entry
        for entry in entries
        if entry.id not in hidden
        and entry.is_navigable
        and not entry.error
        and bool(get_source_path(entry))
        and predicate(entry)
    ]
    return sort_entries(
        ranking.select(visible) if ranking else visible,
        column=sort_column,
        descending=sort_descending,
    )


def resume_entry_index(
    entries: Sequence[AnnotationEntry], entry_id: str, index: int
) -> int:
    """Resolve the saved entry ID or bounded fallback ordinal."""
    if not entries:
        return 0
    resume = max(0, min(int(index), len(entries) - 1))
    if entry_id:
        for candidate, entry in enumerate(entries):
            if entry.id == entry_id:
                return candidate
    return resume


def unique_column_name(base: str, used: set) -> str:
    """Return a unique column name not present in *used* and register it."""
    candidate = str(base)
    suffix = 2
    while candidate in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def write_delimited_rows_atomic(
    destination: str,
    header: Sequence[object],
    rows: Sequence[Sequence[object]],
    *,
    encoding: str,
    delimiter: str = ",",
) -> str:
    """Atomically publish one delimited export and preserve an old destination."""
    directory = os.path.dirname(destination) or os.curdir
    os.makedirs(windows_long_path(directory), exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".structure_annotations.",
        suffix=".tmp",
        dir=windows_long_path(directory),
    )
    try:
        with os.fdopen(
            descriptor, "w", newline="", encoding=encoding
        ) as handle:
            writer = csv.writer(handle, delimiter=delimiter)
            writer.writerow(header)
            writer.writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, windows_long_path(destination))
        temporary = ""
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass
    return destination


__all__ = [
    "filter_and_sort_entries",
    "resume_entry_index",
    "sort_entries",
    "unique_column_name",
    "write_delimited_rows_atomic",
]
